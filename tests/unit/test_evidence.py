"""Run folder: protected from Git, unique, cleanable (docs/qa-audit.md §7); redaction."""

import datetime as dt
import os
import tempfile
import unittest
from unittest import mock

from qa_audit.core.evidence import RunFolder
from qa_audit.core.privacy import REDACTED, Redactor


class Folder(unittest.TestCase):
    def test_root_gets_a_gitignore_that_ignores_everything(self):
        with tempfile.TemporaryDirectory() as tmp:
            RunFolder(os.path.join(tmp, "qa-output"))
            with open(os.path.join(tmp, "qa-output", ".gitignore"), encoding="utf-8") as f:
                lines = [x.strip() for x in f if x.strip() and not x.startswith("#")]
        self.assertEqual(lines, ["*"])

    def test_two_runs_in_the_same_second_do_not_collide(self):
        now = dt.datetime(2026, 9, 25, 8, 50, 0)
        with tempfile.TemporaryDirectory() as tmp:
            a, b = RunFolder(tmp, now=now), RunFolder(tmp, now=now)
            self.assertNotEqual(a.path, b.path)
            self.assertTrue(a.path.endswith("2026-09-25_085000"))

    def test_evidence_names_are_safe_and_relative(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = RunFolder(tmp)
            path, rel = run.new_file("screenshots", "https://shop.example/a?b=<c>", "png")
            self.assertTrue(rel.startswith("screenshots/0001_https-shop-example-a-b-c"))
            self.assertTrue(os.path.isdir(os.path.dirname(path)))
            run.cleanup()
            self.assertFalse(os.path.exists(run.path))


class Redaction(unittest.TestCase):
    def test_secret_headers_and_values(self):
        r = Redactor({"SHOP_TOKEN": "abc123"})
        h = r.headers({"Set-Cookie": "sid=1", "Authorization": "Bearer x", "X-Debug": "token abc123"})
        self.assertEqual(h["Set-Cookie"], REDACTED)
        self.assertEqual(h["Authorization"], REDACTED)
        self.assertEqual(h["X-Debug"], "token «SHOP_TOKEN»")


class RootFolder(unittest.TestCase):
    def test_a_root_whose_gitignore_lets_files_through_gets_one_in_the_run_folder(self):
        for text, protected in (("*.log\n", False), ("*\n!keep.txt\n", False), ("# all\n*\n", True)):
            with self.subTest(text=text), tempfile.TemporaryDirectory() as tmp:
                with open(os.path.join(tmp, ".gitignore"), "w", encoding="utf-8") as f:
                    f.write(text)
                run = RunFolder(tmp)
                with open(os.path.join(tmp, ".gitignore"), encoding="utf-8") as f:
                    self.assertEqual(f.read(), text)                       # the person's file is left alone
                own = os.path.join(run.path, ".gitignore")
                self.assertEqual(os.path.isfile(own), not protected)
                if not protected:
                    with open(own, encoding="utf-8") as f:
                        self.assertIn("*", f.read().split())

    def test_home_is_expanded(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"HOME": tmp, "USERPROFILE": tmp}):
            self.assertEqual(os.path.dirname(RunFolder("~/audits").path), os.path.join(tmp, "audits"))


class RedactedForms(unittest.TestCase):
    """A secret is found as typed, percent-encoded (a URL) and HTML-escaped (a snippet)."""

    def test_encoded_values(self):
        r = Redactor({"USER": "some.one+qa@example.com", "PASS": "a&b c/é"})
        for text in ("some.one+qa@example.com", "?u=some.one%2Bqa%40example.com", "?u=some.one%2bqa%40example.com",
                     "/some.one+qa%40example.com/"):
            with self.subTest(text=text):
                self.assertIn("«USER»", r.text(text))
                self.assertNotIn("example.com", r.text(text))
        for text in ("a&b c/é", "a%26b+c%2F%C3%A9", "a%26b%20c/%c3%a9", "a&amp;b c/é"):
            with self.subTest(text=text):
                self.assertEqual(r.text(f"[{text}]"), "[«PASS»]")

    def test_a_url_keeps_its_own_host(self):
        # a short user name can also be the name of the environment: the host is the person's own target
        r = Redactor({"USER": "demo"})
        self.assertEqual(r.url("https://demo.shop.example/u/demo?x=demo"), "https://demo.shop.example/u/«USER»?x=«USER»")
        self.assertEqual(r.url("demo page"), "«USER» page")
        self.assertNotIn("demo", r.url("https://demo:" + "a/b#1" + "@example.com/x"))


if __name__ == "__main__":
    unittest.main()
