"""Functional checks as pure functions (docs/qa-audit.md §18). No browser, no network."""

import types
import unittest

from qa_audit.browser.discovery import CrawlResult, PageInfo
from qa_audit.core import config, runner
from qa_audit.modules.functional import checks
from qa_audit.modules.functional.module import MODULE

OWN = "https://shop.example"


class Resources(unittest.TestCase):
    def test_own_third_party_and_aborted(self):
        failed = [
            {"url": f"{OWN}/img/a.png", "status": 404, "type": "image"},
            {"url": f"{OWN}/img/a.png", "status": 404, "type": "image"},              # same URL once
            {"url": "https://cdn.example/lib.js", "error": "net::ERR_NAME_NOT_RESOLVED", "type": "script"},
            {"url": f"{OWN}/api/poll", "error": "net::ERR_ABORTED", "type": "fetch"},    # cancelled, not broken
            {"url": "https://ads.example/x", "error": "blockedbyclient", "type": "script"},  # --block-third-party
            {"url": "data:image/png;base64,AA", "error": "x"},
        ]
        own, third = checks.resource_failures(failed, OWN)
        self.assertEqual([r["url"] for r in own], [f"{OWN}/img/a.png"])
        self.assertEqual([r["url"] for r in third], ["https://cdn.example/lib.js"])
        self.assertEqual(checks.describe_failure(own[0]), f"{OWN}/img/a.png (image): HTTP 404")


class Console(unittest.TestCase):
    def test_load_errors_are_left_to_broken_resource(self):
        msgs = ["Failed to load resource: the server responded with a status of 404", "TypeError: x is undefined"]
        self.assertEqual(checks.console_errors(msgs), ["TypeError: x is undefined"])


class Forms(unittest.TestCase):
    def test_email_fields(self):
        forms = [{"action": f"{OWN}/news", "fields": [
            {"tag": "input", "type": "text", "name": "email", "label": "", "pattern": "", "autocomplete": ""},
            {"tag": "input", "type": "text", "name": "contact", "label": "Your e-mail", "pattern": "",
             "autocomplete": ""},
            {"tag": "input", "type": "text", "name": "x", "label": "", "pattern": "", "autocomplete": "email"},
            {"tag": "input", "type": "email", "name": "email2", "label": "", "pattern": "", "autocomplete": ""},
            {"tag": "input", "type": "text", "name": "mail_email", "label": "", "pattern": ".+@.+",
             "autocomplete": ""},
            {"tag": "input", "type": "hidden", "name": "email_hash", "label": "", "pattern": "",
             "autocomplete": ""},
            {"tag": "input", "type": "text", "name": "city", "label": "City", "pattern": "", "autocomplete": ""},
        ]}]
        self.assertEqual([f["name"] for f in checks.email_fields_without_validation(forms)],
                         ["email", "contact", "x"])


class Links(unittest.TestCase):
    def test_status(self):
        self.assertIsNone(checks.link_status_check(200))
        self.assertIsNone(checks.link_status_check(301))
        self.assertEqual(checks.link_status_check(404), "broken-link")
        self.assertEqual(checks.link_status_check(503), "broken-link-server-error")
        self.assertIsNone(checks.link_status_check(None))


class Configuration(unittest.TestCase):
    def test_defaults_are_safe(self):
        cfg = MODULE.default_config()
        self.assertEqual(cfg["forms"], [])
        self.assertFalse(cfg["check_external_links"])
        self.assertEqual(MODULE.validate_config(cfg), [])

    def test_bad_form_entries(self):
        problems = MODULE.validate_config({"forms": [{"page": "("}, {"page": "/x", "selector": "form",
                                                                     "fields": ["a"]}], "max_link_checks": -1})
        self.assertEqual(len(problems), 3)


class LinkReport(unittest.TestCase):
    """The links of a finished crawl judged with a fake HTTP client: {(method, path): status or exception}."""

    def audit(self, pages, answers):
        self.asked = []

        def ask(url, method="GET", **kw):
            path = url[len(OWN):]
            self.asked.append((method, path))
            status = answers.get((method, path), 200)
            if isinstance(status, Exception):
                raise status
            return types.SimpleNamespace(status=status, url=url, headers={})

        client = types.SimpleNamespace(fetch=ask)
        from qa_audit.browser.session import Session
        cfg = config.build(None, {"crawl": {"delay_ms": 0}}, module_defaults={"functional": MODULE.default_config()})
        ctx = runner.RunContext(cfg, None, None)
        ctx.session = Session(cfg, None, OWN + "/")
        ctx.session.request = lambda: client
        ctx.crawl = CrawlResult(pages=pages)
        MODULE.finalize(ctx)
        return {f.check: f for f in ctx.findings}

    def page(self, path, links=(), **over):
        over = {"status": 200, "audited": True, **over}
        return PageInfo(url=OWN + path, depth=0, final_url=OWN + path, links=[OWN + x for x in links], **over)

    def test_every_page_that_links_to_a_broken_address_is_counted_and_a_comma_is_kept(self):
        found = self.audit([self.page("/", ["/a,b"]), self.page("/x,y", ["/a,b", "/gone"])],
                           {(m, p): 404 for m in ("HEAD", "GET") for p in ("/a,b", "/gone")})
        f = found["broken-link"]
        self.assertEqual(f.actual, "2 occurrence(s) on 2 page(s)")
        self.assertEqual(f.url, OWN + "/")
        self.assertEqual(f.description, f"Pages: {OWN}/, {OWN}/x,y")
        self.assertIn(f"{OWN}/a,b: HTTP 404; linked from {OWN}/, {OWN}/x,y", f.evidence[0].value)

    def test_a_head_refused_with_any_error_is_asked_again_with_get(self):
        for status in (403, 404, 405, 500, 501):
            with self.subTest(status=status):
                self.assertEqual(self.audit([self.page("/", ["/doc"])], {("HEAD", "/doc"): status}), {})
                self.assertEqual(self.asked, [("HEAD", "/doc"), ("GET", "/doc")])
        self.assertEqual(self.audit([self.page("/", ["/doc"])], {}), {})
        self.assertEqual(self.asked, [("HEAD", "/doc")])

    def test_a_download_or_an_empty_answer_is_not_a_broken_link(self):
        from qa_audit.browser.discovery import NOT_A_PAGE
        start = self.page("/", ["/export", "/ping"])
        known = self.page("/export", status=200, audited=False, error=NOT_A_PAGE)
        unknown = self.page("/ping", status=None, audited=False, error=NOT_A_PAGE)
        self.assertEqual(self.audit([start, known, unknown], {("HEAD", "/ping"): 204}), {})
        self.assertEqual(self.asked, [("HEAD", "/ping")])
        gone = self.audit([start, known, unknown], {("HEAD", "/ping"): 404, ("GET", "/ping"): 404})
        self.assertIn("/ping: HTTP 404", gone["broken-link"].evidence[0].value)


if __name__ == "__main__":
    unittest.main()
