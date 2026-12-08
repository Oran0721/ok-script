import time

from ok.util.logger import Logger
from ok.util.window import windows_graphics_available

from ok.device.capture_methods import bitblt
from ok.device.capture_methods.bitblt import BitBltCaptureMethod, ForegroundBitBltCaptureMethod
from ok.device.capture_methods.desktop_duplication import DesktopDuplicationCaptureMethod
from ok.device.capture_methods.windows_graphics import WindowsGraphicsCaptureMethod
from ok.device.capture_methods.windows_graphics_hdr import WindowsGraphicsCaptureHDRMethod
from ok.task.exceptions import CaptureBusyException

logger = Logger.get_logger(__name__)

WGC_FIRST_FRAME_TIMEOUT = 1.5
# HwndWindow publishes the target handle from its own 0.2s polling thread.
# Callers that switch the capture target as soon as a window appears reach WGC
# before that thread has published the handle, so get_capture_hwnd() returns 0
# and WGC bails out ("no valid hwnd"). That failure used to be sticky for the
# whole run: the caller fell straight through to BitBlt and never re-probed,
# which is why lock-screen child-session runs silently lost WGC.
# Wait a bounded moment for the handle instead of deciding the backend by skew.
WGC_HWND_WAIT_TIMEOUT = 3.0
WGC_HWND_POLL_INTERVAL = 0.05
# On a machine where the WGC factory probe succeeds, do not give up the backend
# because the handle was momentarily late. A silently dropped WGC costs every
# remaining frame of the run, while waiting costs only the time until the
# handle appears. This project pins ok-script precisely because this machine
# can run WGC, so the bias is "keep WGC".
# The retry count is finite on purpose: the task must never hang forever when
# the window genuinely never appears.
WGC_HWND_STICKY = True
WGC_HWND_MAX_ROUNDS = 60
# Same reasoning for the two post-handle failures below. A start failure or a
# missing first frame on a machine where the factory probe succeeds is almost
# always transient (frame pool still warming up, target window being recreated
# by the launcher). Retry instead of handing the run to BitBlt.
WGC_STICKY_START_ROUNDS = 10
WGC_STICKY_FIRST_FRAME_TIMEOUT = 3.0
WGC_STICKY_RETRY_INTERVAL = 0.2


def _window_handle_imminent(hwnd):
    """Report whether a target window exists but its handle is not published yet.

    ``HwndWindow`` resolves windows on a polling thread, so "window exists" and
    "handle published" are momentarily different states -- that gap is the race
    worth waiting out.

    "Window does not exist at all" is a completely different state, and waiting
    there is harmful: it blocks the task that is supposed to launch the game.
    Distinguish them so the sticky wait only covers the race.

    Args:
        hwnd: The ``HwndWindow`` being resolved.

    Returns:
        True when the window is known to exist, so a handle is imminent.
    """
    if getattr(hwnd, 'hwnd', 0):
        return True
    if getattr(hwnd, 'exists', False):
        return True
    return False


def _wait_for_capture_hwnd(capture_method, hwnd):
    """Wait briefly for the target window handle.

    A late handle is a scheduling artefact, not evidence that WGC cannot run, so
    a handle that is about to appear is waited for instead of falling back to
    BitBlt on the first timeout.

    The wait must NOT engage while the target window simply does not exist yet:
    the launcher has not started the game, or the game is still booting. In that
    situation there is nothing to wait for, and blocking here would delay the
    task that is supposed to start the game in the first place.

    Args:
        capture_method: Candidate WGC capture method bound to ``hwnd``.
        hwnd: The ``HwndWindow`` whose handle WGC needs.

    Returns:
        True when a handle is available or when there is nothing to wait for;
        False when a handle was expected but never appeared.
    """
    if hwnd is None:
        return True
    if not _window_handle_imminent(hwnd):
        # No target window yet: let the caller fall through to its normal
        # selection (which will pick WGC again once the window exists).
        logger.debug('WGC handle wait skipped: target window does not exist yet')
        return False
    attempt = 0
    while True:
        attempt += 1
        deadline = time.monotonic() + WGC_HWND_WAIT_TIMEOUT
        waiting_logged = False
        while True:
            if capture_method.get_capture_hwnd():
                if waiting_logged:
                    logger.info('WGC target window handle became available')
                return True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            if not waiting_logged:
                logger.info('WGC waiting for target window handle')
                waiting_logged = True
            time.sleep(min(WGC_HWND_POLL_INTERVAL, remaining))
        if not WGC_HWND_STICKY or attempt >= WGC_HWND_MAX_ROUNDS:
            logger.warning(
                f'WGC target window handle still unavailable after '
                f'{WGC_HWND_WAIT_TIMEOUT}s x {attempt} attempt(s): {hwnd}')
            return False
        # Sticky: the window may still be materialising. Log once per round and
        # keep waiting rather than silently falling back to BitBlt.
        logger.warning(
            f'WGC target window handle unavailable after {WGC_HWND_WAIT_TIMEOUT}s '
            f'(attempt {attempt}/{WGC_HWND_MAX_ROUNDS}); staying on WGC instead of '
            f'falling back to BitBlt: {hwnd}')


def update_capture_method(config, capture_method, hwnd, exit_event=None, selected_method=None):
    try:
        method_preferences = config.get('capture_method', [])
        if selected_method and selected_method in method_preferences:
            method_preferences = [selected_method] + [m for m in method_preferences if m != selected_method]

        for method_name in method_preferences:
            if method_name == 'WGC':
                if win_graphic := get_win_graphics_capture(capture_method, hwnd, exit_event):
                    logger.info(f'use WGC capture')
                    return win_graphic
            elif method_name == 'WGC_HDR':
                if win_graphic := get_win_graphics_capture(capture_method, hwnd, exit_event, hdr=True):
                    logger.info('use WGC_HDR capture')
                    return win_graphic
            elif method_name in ('BitBlt', 'BitBlt_RenderFull'):
                bitblt.render_full = (method_name == 'BitBlt_RenderFull')
                logger.info(f'use {method_name} capture render_full: {bitblt.render_full}')

                if bitblt_capture := get_capture(capture_method, BitBltCaptureMethod, hwnd, exit_event):
                    return bitblt_capture
            elif method_name in ('ForegroundBitBlt', 'Foreground BitBlt', 'Foreground', 'LosslessScaling', 'Lossless Scaling'):
                if foreground_capture := get_capture(capture_method, ForegroundBitBltCaptureMethod, hwnd, exit_event):
                    logger.info(f'use {method_name} capture')
                    return foreground_capture
            elif method_name == 'DXGI':
                if dxgi_capture := get_capture(capture_method, DesktopDuplicationCaptureMethod, hwnd, exit_event):
                    return dxgi_capture

        return None
    except Exception as e:
        logger.error(f'update_capture_method exception, return None: {e}')
        return None

def get_win_graphics_capture(capture_method, hwnd, exit_event, hdr=False):
    if not windows_graphics_available():
        return None

    target_method = WindowsGraphicsCaptureHDRMethod if hdr else WindowsGraphicsCaptureMethod
    # HDR inherits SDR's lifecycle, but must not be reused when switching
    # back to SDR: the frame pool and CPU pixel formats are different.
    if not hdr and isinstance(capture_method, WindowsGraphicsCaptureHDRMethod):
        capture_method.close()
        capture_method = None
    capture_method = get_capture(capture_method, target_method, hwnd, exit_event)

    # Wait for the handle before starting, otherwise WGC reports "no valid
    # hwnd" and the caller drops to BitBlt for the rest of the run.
    if not _wait_for_capture_hwnd(capture_method, hwnd):
        if isinstance(capture_method, WindowsGraphicsCaptureMethod):
            capture_method.close()
        return None

    try:
        started = capture_method.start_or_stop()
    except CaptureBusyException:
        # A concurrent request already owns this WGC instance. That is evidence
        # of active use, not a startup failure. Keep WGC selected and let the
        # normal caller retry.
        logger.debug('WGC startup validation deferred because capture is busy')
        return capture_method

    if started:
        try:
            if _capture_can_produce_frame(capture_method, WGC_FIRST_FRAME_TIMEOUT):
                return capture_method
        except CaptureBusyException:
            # Do not close or cache a WGC instance merely because another
            # caller occupied its request lock for the probe interval.
            logger.debug('WGC first-frame probe deferred because capture is busy')
            return capture_method

    # Startup failed, or the first-frame probe produced nothing. On a machine
    # where WGC is known to work both are usually transient, so retry before
    # giving the run to BitBlt. WGC_HWND_STICKY=False restores upstream
    # behaviour (one attempt, then fall back).
    if WGC_HWND_STICKY:
        for round_index in range(1, WGC_STICKY_START_ROUNDS + 1):
            logger.warning(
                f'WGC start/first-frame failed (round {round_index}/{WGC_STICKY_START_ROUNDS}); '
                f'retrying instead of falling back to BitBlt')
            time.sleep(WGC_STICKY_RETRY_INTERVAL)
            try:
                retried_started = capture_method.start_or_stop()
            except CaptureBusyException:
                return capture_method
            if retried_started:
                try:
                    if _capture_can_produce_frame(
                            capture_method, WGC_STICKY_FIRST_FRAME_TIMEOUT):
                        logger.info('WGC recovered on retry')
                        return capture_method
                except CaptureBusyException:
                    return capture_method

    # Only genuine, repeated startup failure reaches this point.
    if isinstance(capture_method, WindowsGraphicsCaptureMethod):
        capture_hwnd = capture_method.get_capture_hwnd()
        if capture_hwnd:
            capture_method.last_start_failure_key = capture_hwnd
            capture_method.last_start_failure_time = time.time()
        capture_method.close()

    return None


def _capture_can_produce_frame(capture_method, timeout):
    deadline = time.monotonic() + max(0.0, float(timeout))

    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            logger.warning(f'{capture_method.get_name()} did not produce a frame within {timeout}s')
            return False

        try:
            frame = capture_method.get_frame_for_probe(remaining)
        except CaptureBusyException:
            # Preserve the distinction for get_win_graphics_capture(): a busy
            # WGC must not be closed, cached as failed, or replaced by BitBlt.
            raise
        except Exception as e:
            logger.warning(f'{capture_method.get_name()} did not produce a frame: {e}')
            return False

        if frame is not None:
            return True

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            logger.warning(f'{capture_method.get_name()} did not produce a frame within {timeout}s')
            return False

        time.sleep(min(0.05, remaining))

def get_capture(capture_method, target_method, hwnd, exit_event):
    if not isinstance(capture_method, target_method):
        if capture_method is not None:
            capture_method.close()
        capture_method = target_method(hwnd)
    capture_method.hwnd_window = hwnd
    capture_method.exit_event = exit_event
    return capture_method
