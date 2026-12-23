"""The runner without a browser: redaction of everything a run keeps (docs/qa-audit.md §20), modules that fail
(§2, §10) and the crawler's address handling (§5)."""

import json
import logging
import os
import tempfile
import types
import unittest
from unittest import mock

from qa_audit.browser import discovery, session
from qa_audit.core import config, runner
from qa_audit.core.findings import Evidence, Finding
from qa_audit.core.module import AuditModule
from qa_audit.core.privacy import Redactor
from qa_audit.reports import write_all

SITE = "https://shop.example"
USER, PASS = "some.one@example.com", "not-a-real-one"
ENV = {"SHOP_QA_USER": USER, "SHOP_QA_PASS": PASS}


class FakeSession:
    engine, version, user_agent = "chromium", "1", "ua"
    blocked = redirected_out = ()

    def __init__(self, cfg, run, target):
        self.target = target

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None

    def close(self, keep_trace):
        return None


class Module(AuditModule):
    title, id_prefix = "Fake", "FAK"

    def __init__(self, name, on_page=None, finalize=None, not_run_check=""):
        self.name, self._page, self._finalize = name, on_page, finalize
        self.not_run_check = not_run_check

    def on_page(self, page, info, ctx):
        if self._page:
            self._page(info, ctx)

    def finalize(self, ctx):
        if self._finalize:
            self._finalize(ctx)


def audit(tmp, mods, pages, target=SITE + "/", crawl=None, events=None, moved_to=None,
          **over):
    """runner.run with a crawler that 'visits' the given pages."""
    class FakeCrawler:
        def __init__(self, s, cfg, start, on_page=None, log=None, redactor=None, expired=None):
            self.on_page, self.log = on_page, log
            s.target = discovery.normalize(moved_to or start)      # as the start page's navigation does

        def run(self):
            result = crawl or discovery.CrawlResult()
            for p in pages:
                self.log(f"visit {p.url}")
                p.audited = True
                self.on_page(None, p)
                result.pages.append(p)
            return result

    cfg = config.build(None, config.deep_merge({"output": {"directory": tmp}, "evidence": {"screenshots": "off"}},
                                               over))
    progress = (lambda event, **d: events.append((event, d))) if events is not None else None
    with (mock.patch.object(discovery, "Crawler", FakeCrawler), mock.patch.dict(os.environ, ENV),
          mock.patch("qa_audit.core.auth.login", return_value="logged in (form) at /account")):
        return runner.run(target, cfg, mods, progress=progress, session_factory=FakeSession)


def info(path, **over):
    return discovery.PageInfo(url=SITE + path, depth=0, **{"final_url": SITE + path, "status": 200, **over})


class Redaction(unittest.TestCase):
    AUTH = {"method": "form", "login_url": "/login", "username_env": "SHOP_QA_USER",  # noqa: RUF012
            "pass_env": "SHOP_QA_PASS", "success_url": "/account"}

    def test_credentials_reach_no_file_of_the_run(self):
        quoted = "some.one%40example.com"

        def on_page(i, ctx):
            ctx.log.info("saw %s", USER)
            ctx.add_metric("fake", i.url, "TTFB", 1)
            ctx.add_finding(Finding(module="fake", check="c", title=USER, status="problem", severity="high", url=i.url,
                                    evidence=[Evidence(kind="text", value=PASS)]))

        page = info(f"/u/{quoted}", redirects=[f"{SITE}/?u={quoted}"], links=[f"{SITE}/u/{USER}"],
                    external_links=[f"https://cdn.example/?p={PASS}"], meta_csp=[USER],
                    forms=[{"action": f"{SITE}/?u={quoted}", "fields": [{"name": USER, "label": USER}]}],
                    failed_requests=[{"url": f"{SITE}/a.js?p={PASS}"}], insecure_refs=[{"url": f"http://x/?p={PASS}"}])
        crawl = discovery.CrawlResult(skipped=[{"url": f"{SITE}/?u={quoted}", "reason": f"excluded: {USER}"}],
                                      session_expired=f"{SITE}/login?u={quoted}")
        with tempfile.TemporaryDirectory() as tmp:
            r = audit(tmp, [Module("fake", on_page)], [page], crawl=crawl, auth=self.AUTH,
                      modules={"fake": {"note": USER}})
            write_all(r, ["html", "json", "csv", "md"])
            seen = 0
            for folder, _, files in os.walk(r.run_folder):
                for name in files:
                    with open(os.path.join(folder, name), encoding="utf-8-sig") as f:
                        text = f.read()
                    seen += 1
                    for value in (USER, quoted, PASS):
                        with self.subTest(file=name, value=value):
                            self.assertNotIn(value, text)
        self.assertGreaterEqual(seen, 6)

    def test_a_page_the_person_listed_keeps_its_address_and_so_do_its_findings(self):
        # scripts/audit_a11y.py finds each page of project.yaml, and its findings, by address
        def on_page(i, ctx):
            ctx.add_finding(Finding(module="fake", check="c", title="t", status="needs-human", severity="info",
                                    url=i.final_url))
        with tempfile.TemporaryDirectory() as tmp:
            r = audit(tmp, [Module("fake", on_page)], [info(f"/u/{USER}")], auth=self.AUTH)
            self.assertNotIn(USER, r.pages[0].url)
            listed = audit(tmp, [Module("fake", on_page)], [info(f"/u/{USER}")], target=f"{SITE}/u/{USER}",
                           auth=self.AUTH)
        self.assertEqual({listed.pages[0].url, listed.pages[0].final_url, listed.findings[0].url},
                         {f"{SITE}/u/{USER}"})

    def test_the_log_is_redacted_as_it_is_written(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = types.SimpleNamespace(sub=lambda name: tmp)
            log = runner._logger(run, Redactor({"PASS": PASS}))
            log.warning("typed %s in %s \ud83d", PASS, {"p": PASS})
            for h in list(log.handlers):
                h.close()
                log.removeHandler(h)
            with open(os.path.join(tmp, "run.log"), encoding="utf-8") as f:
                text = f.read()
        self.assertIn("typed «PASS» in {'p': '«PASS»'}", text)
        self.assertIsInstance(log, logging.Logger)


class FailingModules(unittest.TestCase):
    def rows(self, module, n=2, **over):
        self.events = []
        with tempfile.TemporaryDirectory() as tmp:
            r = audit(tmp, [module], [info(f"/{i}") for i in range(n)], events=self.events, **over)
        self.done = next(d for e, d in self.events if e == "module_done")
        return r, r.modules[0]

    def test_failing_on_every_page_is_failed_and_on_one_is_not(self):
        def always(i, ctx):
            raise TypeError("planted")

        def once(i, ctx):
            if i.url.endswith("/0"):
                raise TypeError("planted")
        r, row = self.rows(Module("fake", always))
        self.assertEqual((row["failed"], row["errors"], self.done["failed"], self.done["errors"]), (True, 2, True, 2))
        self.assertTrue(any("fake: failed on every audited page" in n for n in r.notes), r.notes)
        r, row = self.rows(Module("fake", once))
        self.assertFalse(row["failed"])
        self.assertTrue(any("fake: failed on 1 of 2 audited page(s)" in n for n in r.notes), r.notes)

    def test_failing_at_the_end_is_failed(self):
        def end(ctx):
            raise TypeError("planted")
        self.assertTrue(self.rows(Module("fake", finalize=end))[1]["failed"])

    def test_rules_that_ran_on_no_page(self):
        def skipped(i, ctx):
            ctx.add_finding(Finding(module="fake", check="rules-not-run", title="t", status="needs-human",
                                    severity="info", url=i.url))
        r, row = self.rows(Module("fake", skipped, not_run_check="rules-not-run"))
        self.assertEqual((row["failed"], row["not_run"]), (False, True))
        self.assertTrue(any("fake: its automated rules ran on no page" in n for n in r.notes), r.notes)
        self.assertFalse(self.rows(Module("fake", skipped))[1]["not_run"])

    def test_an_unexpected_exception_is_logged_and_named(self):
        with tempfile.TemporaryDirectory() as tmp:
            crawl = mock.Mock(side_effect=ZeroDivisionError("planted"))
            with (mock.patch.object(discovery, "Crawler", crawl), self.assertRaises(runner.AuditError) as cm):
                runner.run(SITE, config.build(None, {"output": {"directory": tmp}}), [], session_factory=FakeSession)
            self.assertIn("ZeroDivisionError: planted", str(cm.exception))
            with open(cm.exception.log_path, encoding="utf-8") as f:
                self.assertIn("Traceback", f.read())


class Addresses(unittest.TestCase):
    def test_normalize(self):
        self.assertEqual(discovery.normalize("http://[::1]:8080/a#x"), "http://[::1]:8080/a")
        self.assertEqual(discovery.normalize("HTTPS://Shop.Example:443"), "https://shop.example/")
        with self.assertRaises(ValueError):
            discovery.normalize("http://shop.example:{port}/")
        self.assertEqual(session.origin("http://[::1]:8080/a"), "http://[::1]:8080")
        self.assertEqual(session.origin("https://[::1]:443/a"), "https://[::1]")

    def test_no_redirect_note_when_only_the_slash_was_added(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = audit(tmp, [], [info("/")], target=SITE)
            moved = audit(tmp, [], [info("/")], target=SITE, moved_to="https://www.shop.example/")
        self.assertFalse([n for n in r.notes if "redirected" in n], r.notes)
        self.assertIn("the start URL redirected; audited origin: https://www.shop.example/", moved.notes)

    def test_requests_stop_where_a_redirect_leaves_the_origin(self):
        hops = {f"{SITE}/a": f"{SITE}/b", f"{SITE}/b": "https://cdn.example/c", f"{SITE}/loop": "/loop"}
        asked = []

        def fetch(url, method, max_redirects, timeout):
            asked.append(url)
            self.assertEqual(max_redirects, 0)
            return types.SimpleNamespace(status=302 if url in hops else 200, headers={"location": hops.get(url, "")})
        s = session.Session(config.build(), None, SITE + "/")
        s.request = lambda: types.SimpleNamespace(fetch=fetch)
        resp, url = s.get_on_origin(f"{SITE}/a")
        self.assertEqual((resp.status, url, asked), (302, "https://cdn.example/c", [f"{SITE}/a", f"{SITE}/b"]))
        self.assertEqual(s.get_on_origin(f"{SITE}/ok")[0].status, 200)
        with self.assertRaisesRegex(RuntimeError, "more than 3 redirects"):
            s.get_on_origin(f"{SITE}/loop")


class ResultsFile(unittest.TestCase):
    def test_failed_and_not_run_are_in_results_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = audit(tmp, [Module("fake")], [info("/")])
            with open(write_all(r, ["json"])["json"], encoding="utf-8") as f:
                row = json.load(f)["modules"][0]
        self.assertEqual((row["failed"], row["not_run"]), (False, False))


if __name__ == "__main__":
    unittest.main()
