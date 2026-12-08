"""Regression tests for ok-script issue #143.

When a configured capture backend is dropped for hardware/OS reasons, the
filtered list used to be thrown away: the config, the UI and the docs still
said WGC while BitBlt actually ran, and not one log line said so. That made
the real backend invisible and misled anyone (including AI agents) reading the
config to reason about capture behaviour.
"""

import unittest

from ok import _filter_capture_methods


class TestFilterCaptureMethods(unittest.TestCase):
    """The pure split behind the effective-capture-method write-back."""

    def test_wgc_kept_when_available(self):
        available, removed = _filter_capture_methods(
            ['WGC', 'BitBlt_RenderFull'], lambda: True)
        self.assertEqual(['WGC', 'BitBlt_RenderFull'], available)
        self.assertEqual([], removed)

    def test_wgc_removed_when_unavailable(self):
        available, removed = _filter_capture_methods(
            ['WGC', 'BitBlt_RenderFull'], lambda: False)
        self.assertEqual(['BitBlt_RenderFull'], available)
        self.assertEqual(['WGC'], removed)

    def test_wgc_hdr_is_treated_as_wgc(self):
        available, removed = _filter_capture_methods(
            ['WGC_HDR', 'BitBlt'], lambda: False)
        self.assertEqual(['BitBlt'], available)
        self.assertEqual(['WGC_HDR'], removed)

    def test_non_wgc_backends_never_probe(self):
        calls = []

        def probe():
            calls.append(1)
            return False

        available, removed = _filter_capture_methods(
            ['BitBlt', 'DXGI', 'ForegroundBitBlt'], probe)
        self.assertEqual(['BitBlt', 'DXGI', 'ForegroundBitBlt'], available)
        self.assertEqual([], removed)
        # A backend that cannot be unavailable must not trigger the probe.
        self.assertEqual([], calls)

    def test_order_is_preserved(self):
        available, removed = _filter_capture_methods(
            ['WGC', 'BitBlt', 'WGC_HDR', 'DXGI'], lambda: False)
        self.assertEqual(['BitBlt', 'DXGI'], available)
        self.assertEqual(['WGC', 'WGC_HDR'], removed)

    def test_everything_removed_reports_empty_fallback(self):
        # When nothing survives, the caller must still be able to say so
        # instead of silently keeping a backend that never ran.
        available, removed = _filter_capture_methods(['WGC'], lambda: False)
        self.assertEqual([], available)
        self.assertEqual(['WGC'], removed)

    def test_empty_config_is_a_no_op(self):
        available, removed = _filter_capture_methods([], lambda: False)
        self.assertEqual([], available)
        self.assertEqual([], removed)


if __name__ == '__main__':
    unittest.main()
