import unittest
from unittest.mock import Mock, patch

import ok.device.capture_methods.update as capture_update
from ok.task.exceptions import CaptureBusyException


class FakeClock:
    def __init__(self):
        self.value = 0
        self.sleeps = []

    def time(self):
        return self.value

    def monotonic(self):
        return self.value

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.value += seconds


class FakeCapture:
    def __init__(self, frames):
        self.frames = list(frames)

    def get_frame_for_probe(self, timeout):
        if self.frames:
            return self.frames.pop(0)
        return None

    def get_name(self):
        return 'FakeCapture'


def _existing_window():
    """A window that exists, for tests that should not exercise the wait path."""
    window = Mock()
    window.hwnd = 1
    window.exists = True
    window.hwnds = []
    return window


class TestCaptureUpdate(unittest.TestCase):
    def test_capture_can_produce_frame_retries_until_frame_arrives(self):
        clock = FakeClock()
        capture = FakeCapture([None, object()])

        with patch.object(capture_update.time, 'monotonic', clock.monotonic), \
                patch.object(capture_update.time, 'sleep', clock.sleep):
            self.assertTrue(capture_update._capture_can_produce_frame(capture, 1.0))

    def test_capture_can_produce_frame_times_out(self):
        clock = FakeClock()
        capture = FakeCapture([])

        with patch.object(capture_update.time, 'monotonic', clock.monotonic), \
                patch.object(capture_update.time, 'sleep', clock.sleep):
            self.assertFalse(capture_update._capture_can_produce_frame(capture, 0.1))

    def test_wgc_without_first_frame_is_closed_and_rejected(self):
        class FakeWGC:
            def __init__(self):
                self.last_start_failure_key = None
                self.last_start_failure_time = 0
                self.close = Mock()

            def start_or_stop(self):
                return True

            def get_capture_hwnd(self):
                return 123

            def get_frame_for_probe(self, timeout):
                return None

            def get_name(self):
                return 'WGC'

        clock = FakeClock()
        fake_wgc = FakeWGC()

        with patch.object(capture_update, 'windows_graphics_available', return_value=True), \
                patch.object(capture_update, 'WindowsGraphicsCaptureMethod', FakeWGC), \
                patch.object(capture_update, 'get_capture', return_value=fake_wgc), \
                patch.object(capture_update.time, 'time', clock.time), \
                patch.object(capture_update.time, 'monotonic', clock.monotonic), \
                patch.object(capture_update.time, 'sleep', clock.sleep):
            self.assertIsNone(capture_update.get_win_graphics_capture(None, _existing_window(), object()))

        self.assertEqual(123, fake_wgc.last_start_failure_key)
        self.assertGreaterEqual(fake_wgc.last_start_failure_time, 0)
        fake_wgc.close.assert_called_once()

    def test_busy_capture_probe_propagates_busy(self):
        capture = FakeCapture([])
        capture.get_frame_for_probe = Mock(side_effect=CaptureBusyException('busy'))

        with self.assertRaises(CaptureBusyException):
            capture_update._capture_can_produce_frame(capture, 1.0)

    def test_capture_probe_passes_remaining_budget(self):
        clock = FakeClock()
        capture = FakeCapture([None, object()])
        capture.get_frame_for_probe = Mock(wraps=capture.get_frame_for_probe)

        with patch.object(capture_update.time, 'monotonic', clock.monotonic), \
                patch.object(capture_update.time, 'sleep', clock.sleep):
            self.assertTrue(capture_update._capture_can_produce_frame(capture, 0.1))

        self.assertEqual([unittest.mock.call(0.1), unittest.mock.call(0.05)],
                         capture.get_frame_for_probe.call_args_list)

    def test_busy_wgc_stays_selected_without_fallback_or_failure_cache(self):
        for busy_operation in ('start_or_stop', 'get_frame_for_probe'):
            with self.subTest(busy_operation=busy_operation):
                capture = Mock(spec=capture_update.WindowsGraphicsCaptureMethod)
                capture.last_start_failure_key = None
                capture.last_start_failure_time = 0
                capture.start_or_stop.return_value = True
                getattr(capture, busy_operation).side_effect = CaptureBusyException('busy')
                fallback = Mock()

                def get_capture(existing, target, hwnd, exit_event):
                    if target is capture_update.WindowsGraphicsCaptureMethod:
                        return capture
                    return fallback

                with patch.object(capture_update, 'windows_graphics_available', return_value=True), \
                        patch.object(capture_update, 'get_capture', side_effect=get_capture) as select:
                    result = capture_update.update_capture_method(
                        {'capture_method': ['WGC', 'BitBlt']}, capture, _existing_window())

                self.assertIs(capture, result)
                self.assertEqual(1, select.call_count)
                capture.close.assert_not_called()
                self.assertIsNone(capture.last_start_failure_key)
                self.assertEqual(0, capture.last_start_failure_time)

    def test_failed_wgc_start_is_cached_closed_and_falls_back(self):
        capture = Mock(spec=capture_update.WindowsGraphicsCaptureMethod)
        capture.start_or_stop.return_value = False
        capture.get_capture_hwnd.return_value = 123
        fallback = object()

        with patch.object(capture_update, 'windows_graphics_available', return_value=True), \
                patch.object(capture_update, 'get_capture', side_effect=[capture, fallback]):
            result = capture_update.update_capture_method(
                {'capture_method': ['WGC', 'BitBlt']}, capture, _existing_window())

        self.assertIs(fallback, result)
        self.assertEqual(123, capture.last_start_failure_key)
        capture.close.assert_called_once()
        capture.get_frame_for_probe.assert_not_called()


class FakeHwndWindow:
    """Window stand-in that publishes its handle only after ``appear_after`` polls."""

    def __init__(self, hwnd=4242, appear_after=0, exists=True, hwnds=None):
        self._hwnd = hwnd
        self.appear_after = appear_after
        self.exists = exists
        self.hwnds = hwnds or []
        self.polls = 0

    def next_hwnd(self):
        """Advance one poll and return the handle visible to WGC."""
        self.polls += 1
        return self._hwnd if self.polls > self.appear_after else 0


class FakeWGC:
    def __init__(self, first_frame=True):
        self.last_start_failure_key = None
        self.last_start_failure_time = 0
        self.close = Mock()
        self.started = 0
        self.probed_hwnd = 0
        self._first_frame = first_frame

    def bind(self, hwnd_window):
        self.hwnd_window = hwnd_window

    def get_capture_hwnd(self):
        hwnd = self.hwnd_window.next_hwnd()
        if hwnd:
            self.probed_hwnd = hwnd
        return hwnd

    def start_or_stop(self):
        self.started += 1
        return True

    def get_frame_for_probe(self, timeout):
        return object() if self._first_frame else None

    def get_name(self):
        return 'WGC'


class TestWgcHwndReadiness(unittest.TestCase):
    """The target handle arrives from another thread; WGC must wait for it.

    A run that started WGC before HwndWindow published the handle used to fall
    back to BitBlt for its entire duration. In sticky mode it keeps waiting
    instead, bounded by WGC_HWND_MAX_ROUNDS so a task can never hang.
    """

    def _run(self, hwnd_window, first_frame=True):
        clock = FakeClock()
        capture = FakeWGC(first_frame=first_frame)

        def get_capture(existing, target, hwnd, exit_event):
            capture.bind(hwnd)
            return capture

        with patch.object(capture_update, 'windows_graphics_available', return_value=True), \
                patch.object(capture_update, 'WindowsGraphicsCaptureMethod', type(capture)), \
                patch.object(capture_update, 'get_capture', side_effect=get_capture), \
                patch.object(capture_update.time, 'time', clock.time), \
                patch.object(capture_update.time, 'monotonic', clock.monotonic), \
                patch.object(capture_update.time, 'sleep', clock.sleep):
            result = capture_update.get_win_graphics_capture(None, hwnd_window, object())
        return result, capture, clock

    def test_waits_for_late_handle_instead_of_dropping_to_bitblt(self):
        result, capture, clock = self._run(FakeHwndWindow(appear_after=4))

        self.assertIs(capture, result)
        self.assertEqual(1, capture.started)
        capture.close.assert_not_called()
        self.assertGreaterEqual(capture.probed_hwnd, 1)
        self.assertTrue(clock.sleeps)

    def test_handle_available_immediately_starts_without_waiting(self):
        result, capture, clock = self._run(FakeHwndWindow(hwnd=99))

        self.assertIs(capture, result)
        self.assertEqual(1, capture.started)
        self.assertEqual(1, capture.hwnd_window.polls)
        self.assertEqual([], clock.sleeps)

    def test_handle_later_than_one_wait_round_is_still_recovered(self):
        # Beyond a single WGC_HWND_WAIT_TIMEOUT window: sticky mode retries.
        result, capture, clock = self._run(FakeHwndWindow(appear_after=100))

        self.assertIs(capture, result)
        self.assertEqual(1, capture.started)
        capture.close.assert_not_called()

    def test_gives_up_after_max_rounds_so_a_task_never_hangs(self):
        result, capture, clock = self._run(FakeHwndWindow(appear_after=10 ** 9))

        self.assertIsNone(result)
        self.assertEqual(0, capture.started)
        capture.close.assert_called_once()
        self.assertAlmostEqual(
            capture_update.WGC_HWND_WAIT_TIMEOUT * capture_update.WGC_HWND_MAX_ROUNDS,
            clock.value,
        )

    def test_sticky_can_be_disabled_back_to_a_single_timeout(self):
        with patch.object(capture_update, 'WGC_HWND_STICKY', False):
            result, capture, clock = self._run(FakeHwndWindow(appear_after=10 ** 9))

        self.assertIsNone(result)
        self.assertAlmostEqual(capture_update.WGC_HWND_WAIT_TIMEOUT, clock.value)

    def test_no_wait_when_the_window_does_not_exist_at_all(self):
        # The game has not launched yet: waiting here would block the very task
        # that starts it, so the wait must be skipped entirely.
        window = FakeHwndWindow(hwnd=0, appear_after=0, exists=False)

        result, capture, clock = self._run(window)

        self.assertIsNone(result)
        self.assertEqual(0, capture.started)
        self.assertEqual([], clock.sleeps)
        self.assertEqual(0, window.polls)

    def test_waits_when_the_window_exists_but_handle_is_unpublished(self):
        # The race worth waiting out: window is known, handle not published yet.
        window = FakeHwndWindow(appear_after=4, exists=True)

        result, capture, clock = self._run(window)

        self.assertIs(capture, result)
        self.assertTrue(clock.sleeps)


class FlakyWGC(FakeWGC):
    """Fails the first ``fail_start`` starts, then succeeds."""

    def __init__(self, fail_start=0, frames_after=0, **kwargs):
        super().__init__(**kwargs)
        self.fail_start = fail_start
        self.frames_after = frames_after
        self.frame_calls = 0

    def start_or_stop(self):
        self.started += 1
        return self.started > self.fail_start

    def get_frame_for_probe(self, timeout):
        self.frame_calls += 1
        if self.frame_calls <= self.frames_after:
            return None
        return object()


class TestStickyRecovery(unittest.TestCase):
    """Start failures and empty first frames are retried, not handed to BitBlt.

    On a host whose factory probe succeeds both are transient: the frame pool is
    still warming up, or the launcher is recreating the target window.
    """

    def _run(self, capture):
        clock = FakeClock()

        def get_capture(existing, target, hwnd, exit_event):
            capture.bind(hwnd)
            return capture

        with patch.object(capture_update, 'windows_graphics_available', return_value=True), \
                patch.object(capture_update, 'WindowsGraphicsCaptureMethod', type(capture)), \
                patch.object(capture_update, 'get_capture', side_effect=get_capture), \
                patch.object(capture_update.time, 'time', clock.time), \
                patch.object(capture_update.time, 'monotonic', clock.monotonic), \
                patch.object(capture_update.time, 'sleep', clock.sleep):
            result = capture_update.get_win_graphics_capture(
                None, FakeHwndWindow(hwnd=77), object())
        return result, capture, clock

    def test_transient_start_failure_is_retried_until_it_succeeds(self):
        result, capture, clock = self._run(FlakyWGC(fail_start=3))

        self.assertIs(capture, result)
        capture.close.assert_not_called()
        self.assertEqual(4, capture.started)

    def test_empty_first_frame_is_retried_until_a_frame_arrives(self):
        # First two start+probe rounds yield no frame, the third produces one.
        result, capture, clock = self._run(FlakyWGC(frames_after=2))

        self.assertIs(capture, result)
        capture.close.assert_not_called()

    def test_persistent_failure_eventually_falls_back(self):
        result, capture, clock = self._run(FlakyWGC(fail_start=10 ** 9))

        self.assertIsNone(result)
        capture.close.assert_called_once()
        # Bounded: it retried, but not forever.
        self.assertLessEqual(capture.started, capture_update.WGC_STICKY_START_ROUNDS + 1)

    def test_retry_can_be_disabled(self):
        with patch.object(capture_update, 'WGC_HWND_STICKY', False):
            result, capture, clock = self._run(FlakyWGC(fail_start=3))

        self.assertIsNone(result)
        self.assertEqual(1, capture.started)


if __name__ == '__main__':
    unittest.main()
