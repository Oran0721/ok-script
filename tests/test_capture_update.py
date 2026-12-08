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
            self.assertIsNone(capture_update.get_win_graphics_capture(None, object(), object()))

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
                        {'capture_method': ['WGC', 'BitBlt']}, capture, object())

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
                {'capture_method': ['WGC', 'BitBlt']}, capture, object())

        self.assertIs(fallback, result)
        self.assertEqual(123, capture.last_start_failure_key)
        capture.close.assert_called_once()
        capture.get_frame_for_probe.assert_not_called()


class FakeHwndWindow:
    """Window stand-in that publishes its handle only after ``appear_after`` polls."""

    def __init__(self, hwnd=4242, appear_after=0):
        self._hwnd = hwnd
        self.appear_after = appear_after
        self.exists = True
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
    back to BitBlt for its entire duration with only a stray warning in a log.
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
        # Handle shows up on the 5th poll: previously a guaranteed fallback.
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

    def test_missing_handle_times_out_and_releases_the_candidate(self):
        result, capture, clock = self._run(FakeHwndWindow(appear_after=10 ** 9))

        self.assertIsNone(result)
        self.assertEqual(0, capture.started)
        capture.close.assert_called_once()

    def test_timeout_still_falls_back_to_bitblt(self):
        hwnd_window = FakeHwndWindow(appear_after=10 ** 9)
        clock = FakeClock()
        capture = FakeWGC()
        fallback = Mock()

        def get_capture(existing, target, hwnd, exit_event):
            if target is type(capture):
                capture.bind(hwnd)
                return capture
            return fallback

        with patch.object(capture_update, 'windows_graphics_available', return_value=True), \
                patch.object(capture_update, 'WindowsGraphicsCaptureMethod', type(capture)), \
                patch.object(capture_update, 'get_capture', side_effect=get_capture), \
                patch.object(capture_update.time, 'time', clock.time), \
                patch.object(capture_update.time, 'monotonic', clock.monotonic), \
                patch.object(capture_update.time, 'sleep', clock.sleep):
            result = capture_update.update_capture_method(
                {'capture_method': ['WGC', 'BitBlt_RenderFull']}, None, hwnd_window)

        self.assertIs(fallback, result)
        self.assertEqual(0, capture.started)


class TestWgcBuildGate(unittest.TestCase):
    """Windows 10 builds below 20348 must still be allowed to use WGC."""

    def _available(self, build, factory_error=None):
        import ok.util.window as window

        def factory(_name):
            if factory_error is not None:
                raise factory_error
            return Mock()

        fake_api = Mock()
        fake_api.GetActivationFactory = factory
        fake_capture_module = Mock()
        fake_capture_module.IGraphicsCaptureItemInterop = Mock()

        with patch.object(window, 'WINDOWS_BUILD_NUMBER', build), \
                patch.dict('sys.modules', {
                    'ok.rotypes': Mock(idldsl=Mock()),
                    'ok.rotypes.roapi': fake_api,
                    'ok.rotypes.Windows': Mock(),
                    'ok.rotypes.Windows.Graphics': Mock(),
                    'ok.rotypes.Windows.Graphics.Capture': fake_capture_module,
                }):
            return window.windows_graphics_available()

    def test_build_19045_is_allowed(self):
        # The machine this fork exists for: Win10 19045, upstream returned None.
        self.assertTrue(self._available(19045))

    def test_all_supported_builds_allowed_regardless_of_border_support(self):
        for build in (19041, 19045, 20348, 22631, 26100):
            with self.subTest(build=build):
                self.assertTrue(self._available(build))

    def test_build_below_minimum_is_rejected(self):
        self.assertFalse(self._available(17763))

    def test_missing_factory_reports_unavailable_instead_of_raising(self):
        self.assertFalse(self._available(19045, factory_error=RuntimeError('no factory')))


if __name__ == '__main__':
    unittest.main()
