"""The key of the keyboard walk (docs/qa-audit.md, "Keyboard"): no browser, a fake page."""

import types
import unittest
from unittest import mock

from qa_audit.modules.accessibility import checks


def page(engine):
    browser = types.SimpleNamespace(browser_type=types.SimpleNamespace(name=engine)) if engine else None
    return types.SimpleNamespace(context=types.SimpleNamespace(browser=browser))


class TabKey(unittest.TestCase):
    def test_only_webkit_on_macos_needs_option(self):
        for platform, engine, key in (("darwin", "webkit", "Alt+Tab"), ("darwin", "chromium", "Tab"), ("darwin", "firefox", "Tab"),
                                      ("linux", "webkit", "Tab"), ("win32", "webkit", "Tab"), ("darwin", None, "Tab")):
            with self.subTest(platform=platform, engine=engine), mock.patch.object(checks.sys, "platform", platform):
                self.assertEqual(checks.tab_key(page(engine)), key)


if __name__ == "__main__":
    unittest.main()
