"""qa-audit check (docs/qa-audit.md §22): argument validation, tab choice and exit codes. No browser and no
Playwright (the CI unit job does not install it): connecting is tested in tests/integration (CheckOpenPage)."""

import contextlib
import io
import json
import os
import tempfile
import types
import unittest
from unittest import mock

from qa_audit import cli
from qa_audit.core import check
from qa_audit.core.findings import Finding

from .helpers import fake_playwright


class Validation(unittest.TestCase):
    def test_cdp_only_on_loopback(self):
        for ok in ("http://127.0.0.1:9222", "http://localhost:9222", "ws://[::1]:9222/devtools/browser/x"):
            with self.subTest(ok=ok):
                self.assertEqual(check.validate_cdp(ok), ok)
        for bad in ("http://10.0.0.5:9222", "http://shop.example:9222", "file:///tmp/x", "127.0.0.1:9222"):
            with self.subTest(bad=bad), self.assertRaises(check.CheckUsageError):
                check.validate_cdp(bad)

    def test_checks_axe_always_the_others_opt_in(self):
        self.assertEqual(check.parse_checks("axe"), ["axe"])
        self.assertEqual(check.parse_checks("axe, keyboard,reflow"), ["axe", "keyboard", "reflow"])
        self.assertEqual(check.parse_checks(""), ["axe"])
        for bad in ("keyboard", "axe,security", "performance"):
            with self.subTest(bad=bad), self.assertRaises(check.CheckUsageError):
                check.parse_checks(bad)

    def test_most_recent_matching_tab(self):
        pages = [types.SimpleNamespace(url=u) for u in ("https://shop.example/cart", "https://shop.example/checkout",
                                                        "https://shop.example/checkout?step=2")]
        self.assertIs(check.pick_page(pages, r"/checkout"), pages[2])
        self.assertIsNone(check.pick_page(pages, r"/account"))

    def test_exit_code_only_with_fail_on(self):
        result = {"findings": [{"status": "problem", "severity": "medium"}]}
        self.assertEqual(check.exit_code(result, "none"), 0)
        self.assertEqual(check.exit_code(result, "high"), 0)
        self.assertEqual(check.exit_code(result, "medium"), 1)


class Cli(unittest.TestCase):
    def run_cli(self, argv):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            code = cli.main(["check", *argv])
        return code, err.getvalue()

    def test_remote_cdp_is_a_usage_error(self):
        code, err = self.run_cli(["--cdp", "http://192.168.1.20:9222", "--page-url", "x", "--label", "a"])
        self.assertEqual(code, 2)
        self.assertIn("loopback", err)


class Outcome(unittest.TestCase):
    """What a check says when the page breaks it, or when there is nothing to redact; the browser is a fake."""

    def check(self, on_page, *argv, env=None):
        page = types.SimpleNamespace(url="https://shop.example/pay?u=someone%40example.com", frames=[1])
        browser = types.SimpleNamespace(contexts=[types.SimpleNamespace(pages=[page])])
        pw = types.SimpleNamespace(chromium=types.SimpleNamespace(connect_over_cdp=lambda url, timeout: browser),
                                   stop=lambda: None)
        out, err = io.StringIO(), io.StringIO()
        with (tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, env or {}),
              fake_playwright(lambda: types.SimpleNamespace(start=lambda: pw)),
              mock.patch("qa_audit.modules.accessibility.module.MODULE.on_page", on_page),
              contextlib.redirect_stdout(out), contextlib.redirect_stderr(err)):
            code = cli.main(["check", "--cdp", "http://127.0.0.1:9222", "--page-url", "/pay", "--label", "pay",
                             "--output", tmp, *argv])
            folder = os.path.join(tmp, next(d for d in os.listdir(tmp) if d.startswith("check_")))
            files = {}
            for name in ("check.json", "check.md", os.path.join("logs", "run.log")):
                if os.path.isfile(os.path.join(folder, name)):
                    with open(os.path.join(folder, name), encoding="utf-8") as f:
                        files[os.path.basename(name)] = f.read()
        return code, files, err.getvalue()

    def test_an_exception_on_the_page_is_exit_4_never_1(self):
        def broken(page, info, ctx):
            raise TypeError("planted for someone@example.com")
        code, files, err = self.check(broken, "--redact-env", "SHOP_USER", env={"SHOP_USER": "someone@example.com"})
        self.assertEqual(code, 4)
        self.assertEqual(len(err.strip().splitlines()), 1, err)
        self.assertIn("could not be completed: TypeError: planted for «SHOP_USER»", err)
        self.assertIn("run.log", err)
        self.assertIn("Traceback", files["run.log"])
        self.assertNotIn("someone@example.com", files["run.log"])

    def test_rules_that_did_not_run_fail_a_gate_only(self):
        def not_run(page, info, ctx):
            ctx.add_finding(Finding(module="accessibility", check="axe-not-run", title="t", status="needs-human",
                                    severity="info", url=info.url))
        self.assertEqual(self.check(not_run)[0], 0)
        code, _, err = self.check(not_run, "--fail-on", "high")
        self.assertEqual(code, 4)
        self.assertIn("did not run", err)

    def test_redact_env_covers_the_address_and_names_a_variable_that_is_not_set(self):
        with mock.patch.dict(os.environ):
            os.environ.pop("SHOP_TYPO", None)
            code, files, err = self.check(lambda *a: None, "--redact-env", "SHOP_USER", "--redact-env", "SHOP_TYPO",
                                          env={"SHOP_USER": "someone@example.com"})
        self.assertEqual(code, 0)
        self.assertIn("SHOP_TYPO", err)
        self.assertIn("SHOP_TYPO", " ".join(json.loads(files["check.json"])["notes"]))
        self.assertIn("u=«SHOP_USER»", files["check.json"])


if __name__ == "__main__":
    unittest.main()
