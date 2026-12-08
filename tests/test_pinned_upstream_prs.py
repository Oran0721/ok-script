"""Regression tests for PR #140, closed upstream without review.

#140 makes WGC usable on Windows 10 19041-20347 by probing the capture
activation factory instead of rejecting the whole build range. This fork pins
the commit, so the test lives here to catch a rebase or merge dropping it.

The companion pinned fix (PR #139, scheduled-task wake settings) is already
covered by tests/test_windows_schedule_xml.py from that same commit.
"""

import unittest
from unittest.mock import Mock, patch

import ok.util.window as window


def _fake_rotypes(factory_error=None):
    """Build the ok.rotypes module set windows_graphics_available() imports."""

    def factory(_name):
        if factory_error is not None:
            raise factory_error
        return Mock()

    return {
        'ok.rotypes': Mock(idldsl=Mock()),
        'ok.rotypes.roapi': Mock(GetActivationFactory=factory),
        'ok.rotypes.Windows': Mock(),
        'ok.rotypes.Windows.Graphics': Mock(),
        'ok.rotypes.Windows.Graphics.Capture': Mock(IGraphicsCaptureItemInterop=Mock()),
    }


def _available(build, factory_error=None):
    with patch.object(window, 'WINDOWS_BUILD_NUMBER', build), \
            patch.dict('sys.modules', _fake_rotypes(factory_error)):
        return window.windows_graphics_available()


class TestBorderedWgcProbe(unittest.TestCase):
    """PR #140: builds below 20348 must still be allowed to use WGC.

    Upstream rejects them before probing anything, which locked Windows 10
    19041-20347 out of WGC while the UI still reported WGC as selected.
    """

    def test_build_19045_is_allowed(self):
        # The machine this fork exists for.
        self.assertTrue(_available(19045))

    def test_every_build_in_the_bordered_range_is_allowed(self):
        for build in (19041, 19042, 19645, 20347):
            with self.subTest(build=build):
                self.assertTrue(_available(build))

    def test_borderless_builds_still_allowed(self):
        for build in (20348, 22631, 26100):
            with self.subTest(build=build):
                self.assertTrue(_available(build))

    def test_build_below_minimum_is_still_rejected(self):
        for build in (7601, 10240, 17763, 19040):
            with self.subTest(build=build):
                self.assertIsNone(_available(build))

    def test_missing_factory_degrades_instead_of_raising(self):
        # Both sides of the 20348 boundary must degrade, not raise.
        self.assertFalse(_available(19045, factory_error=RuntimeError('no factory')))
        self.assertFalse(_available(22631, factory_error=RuntimeError('no factory')))


if __name__ == '__main__':
    unittest.main()
