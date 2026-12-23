"""Several engines in one run (docs/qa-audit.md §21): the comparison, the engine list and the combined exit code.
No browser: runs are fakes with pages and findings."""

import contextlib
import io
import json
import os
import tempfile
import types
import unittest
from unittest import mock

from qa_audit import cli
from qa_audit.core import compatibility, config
from qa_audit.core.findings import Evidence, Finding

SITE = "https://shop.example"


def page(path, status=200, audited=True, error=""):
    return types.SimpleNamespace(url=SITE + path, status=status, audited=audited, error=error)


def finding(path, module="accessibility", check="axe/image-alt", selector="img", status="problem"):
    return Finding(module=module, check=check, title=f"title {check}", status=status, severity="medium",
                   url=SITE + path, element={"selector": selector, "snippet": "<img>"},
                   evidence=[Evidence(kind="html", value="<img>")])


def run(pages, findings):
    return types.SimpleNamespace(pages=pages, findings=findings)


class Compare(unittest.TestCase):
    def test_same_results_everywhere_no_difference(self):
        same = [finding("/a")]
        runs = {"chromium": run([page("/"), page("/a")], same), "firefox": run([page("/"), page("/a/")], same)}
        self.assertEqual(compatibility.compare(runs), [])

    def test_a_finding_in_one_engine_only(self):
        runs = {"chromium": run([page("/a")], [finding("/a")]),
                "firefox": run([page("/a")], []),
                "webkit": run([page("/a")], [finding("/a")])}
        diffs = compatibility.compare(runs)
        self.assertEqual(len(diffs), 1)
        d = diffs[0]
        self.assertEqual((d.module, d.check, d.status, d.severity), ("compatibility", "engine-difference",
                                                                     "needs-human", "info"))
        self.assertEqual(d.actual, "present in: chromium, webkit; absent in: firefox")
        self.assertEqual(d.element["selector"], "img")

    def test_pages_found_audited_or_answered_differently(self):
        runs = {"chromium": run([page("/"), page("/only-here"), page("/x", status=200), page("/e")], []),
                "firefox": run([page("/"), page("/x", status=404, audited=False, error="HTTP 404"),
                                page("/e", audited=False, error="timeout")], [])}
        titles = sorted(d.title for d in compatibility.compare(runs))
        self.assertEqual(titles, ["Different HTTP status per engine", "Page audited in some engines only",
                                  "Page audited in some engines only", "Page visited in some engines only"])

    def test_findings_on_pages_not_audited_everywhere_are_not_compared_twice(self):
        runs = {"chromium": run([page("/e")], [finding("/e")]),
                "firefox": run([page("/e", audited=False, error="timeout")], [])}
        self.assertEqual([d.title for d in compatibility.compare(runs)], ["Page audited in some engines only"])

    def test_performance_and_visual_baselines_are_not_compatibility(self):
        runs = {"chromium": run([page("/")], [finding("/", module="performance", check="cls", selector=""),
                                              finding("/", module="visual", check="visual-diff", selector="")]),
                "firefox": run([page("/")], [])}
        self.assertEqual(compatibility.compare(runs), [])
        runs["chromium"].findings.append(finding("/", module="visual", check="viewport-overflow", selector=""))
        self.assertEqual(len(compatibility.compare(runs)), 1)       # the visual overflow checks are compared

    def test_one_engine_nothing_to_compare(self):
        self.assertEqual(compatibility.compare({"chromium": run([page("/")], [finding("/")])}), [])


class Engines(unittest.TestCase):
    def test_parse_and_validate(self):
        self.assertEqual(config.parse_engines("firefox"), "firefox")
        self.assertEqual(config.parse_engines("chromium, webkit"), ["chromium", "webkit"])
        self.assertEqual(config.engines(config.build(None, {"browser": {"engine": "all"}})),
                         ["chromium", "firefox", "webkit"])
        self.assertEqual(config.engines(config.build()), ["chromium"])
        for bad in (["chromium", "chromium"], ["chromium", "edge"], [], "ie"):
            with self.subTest(bad=bad), self.assertRaises(config.ConfigError):
                config.build(None, {"browser": {"engine": bad}})

    def test_manual_login_is_refused_with_several_engines(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "auth.yaml")
            with open(path, "w", encoding="utf-8") as f:
                f.write("auth: {method: manual, login_url: /login, success_url: /account}\n")
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                code = cli.main([SITE, "--config", path, "--browser", "chromium,firefox", "--no-color"])
        self.assertEqual(code, 2)
        self.assertIn("storage-state", err.getvalue())


class ExitCode(unittest.TestCase):
    """The worst of the runs; 4 only when no engine starts; 3 when the target was reached nowhere."""

    def many(self, outcomes: dict):
        def fake(target, cfg, modules, console, err, run_name=None):
            code, label, findings = outcomes[run_name]
            if code in (3, 4):
                return code, None, {}, label
            result = types.SimpleNamespace(pages=[page("/")], findings=findings, summary={"by_status": {}},
                                           browser={"version": "1"})
            return code, result, {"html": "x"}, label
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(cli, "_audit_one", side_effect=fake), \
                contextlib.redirect_stdout(io.StringIO()):
            code = cli.main([SITE, "--browser", ",".join(outcomes), "--output", tmp, "--delay-ms", "0",
                             "--report", "json", "--no-color"])
            folders = os.listdir(tmp)
            run_dir = os.path.join(tmp, next(f for f in folders if not f.startswith(".")))
            return code, sorted(os.listdir(run_dir))

    def test_worst_of_the_runs(self):
        problem = [Finding(module="security", check="x", title="t", status="problem", severity="high", url=SITE + "/",
                           evidence=[Evidence(kind="text", value="v")])]
        code, files = self.many({"chromium": (0, "audited", []), "firefox": (1, "audited", problem)})
        self.assertEqual(code, 1)
        self.assertIn("compatibility.json", files)

    def test_no_engine_started_is_4_unreachable_everywhere_is_3(self):
        self.assertEqual(self.many({"chromium": (4, "browser could not start", []),
                                    "webkit": (4, "browser could not start", [])})[0], 4)
        self.assertEqual(self.many({"chromium": (3, "target unreachable", []),
                                    "webkit": (4, "browser could not start", [])})[0], 3)

    def test_some_engines_failing_do_not_hide_the_others(self):
        self.assertEqual(self.many({"chromium": (0, "audited", []), "webkit": (4, "browser could not start", [])})[0],
                         0)


class RedirectedPages(unittest.TestCase):
    def test_findings_on_the_final_address_of_a_redirected_page_are_compared(self):
        def moved():
            p = page("/old")
            p.final_url = SITE + "/new"
            return p
        runs = {"chromium": run([moved()], [finding("/new")]), "firefox": run([moved()], [])}
        diffs = compatibility.compare(runs)
        self.assertEqual([(d.url, d.actual) for d in diffs],
                         [(SITE + "/new", "present in: chromium; absent in: firefox")])


class EngineFailures(unittest.TestCase):
    """An engine whose audit breaks does not stop the others, and is never read as a clean audit (§21 point 5)."""

    def many(self, outcomes: dict):
        """(exit code, {engine: row of compatibility.json}, stderr); an outcome is an exception or
        (code, findings, modules)."""
        def fake(target, cfg, modules, console, err, run_name=None):
            outcome = outcomes[run_name]
            if isinstance(outcome, Exception):
                raise outcome
            code, findings, rows = outcome
            return code, types.SimpleNamespace(pages=[page("/")], findings=findings, summary={"by_status": {}},
                                               browser={"version": "1"}, modules=rows), {}, "audited"
        err = io.StringIO()
        with (tempfile.TemporaryDirectory() as tmp, mock.patch.object(cli, "_audit_one", side_effect=fake),
              contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err)):
            code = cli.main([SITE, "--browser", ",".join(outcomes), "--output", tmp, "--delay-ms", "0",
                             "--report", "json", "--no-color"])
            run_dir = os.path.join(tmp, next(f for f in os.listdir(tmp) if not f.startswith(".")))
            with open(os.path.join(run_dir, "compatibility.json"), encoding="utf-8") as f:
                return code, {e["engine"]: e for e in json.load(f)["engines"]}, err.getvalue()

    def test_an_exception_in_one_engine(self):
        code, rows, err = self.many({"chromium": RuntimeError("planted"), "firefox": (0, [], [])})
        self.assertEqual(code, 4)
        self.assertIn("internal error", rows["chromium"]["result"])
        self.assertEqual(rows["firefox"]["result"], "audited")
        self.assertIn("planted", err)

    def test_problems_win_over_a_module_that_completed_no_page(self):
        problem = [Finding(module="security", check="x", title="t", status="problem", severity="high", url=SITE + "/",
                           evidence=[Evidence(kind="text", value="v")])]
        failed = [{"name": "accessibility", "title": "Accessibility", "failed": True}]
        self.assertEqual(self.many({"chromium": (4, [], failed), "firefox": (1, problem, [])})[0], 1)
        self.assertEqual(self.many({"chromium": (4, [], failed), "firefox": (0, [], [])})[0], 4)


if __name__ == "__main__":
    unittest.main()
