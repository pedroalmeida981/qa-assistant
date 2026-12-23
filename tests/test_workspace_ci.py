"""scripts/workspace_ci.py and the workflow templates of docs/workspace/ci/ (plan phase 11; technique-mobile.md §11):
install (private repository only, dry run, secrets never on a command line), check (a dry run of the workflow
against the workspace), the workflow's own steps (batch, write-env, blocked, import-flows) and the templates'
shape (triggers, permissions, standard runners only, no API key, nothing of a project).

python -m unittest discover -s tests   (from the root of qa-assistant)

gh is always a fake; every repository is temporary (test_workspace_git.isolate_git): nothing reaches GitHub.
"""

import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest import mock

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "scripts"), os.path.dirname(os.path.abspath(__file__))]

import workspace_ci as wc
import workspace_git as wg
from apk_kit import make_apk
from test_workspace_git import isolate_git, restore_git
from tracker_kit import JIRA

SLUG = "demo-shop/demo-shop-qa"
CI_DIR = os.path.join(ROOT, "docs", "workspace", "ci")
PROJECT = {"project": "demo-shop", "tracker": "jira", "environments": {"test": "https://shop.demo"},
           "modules": ["mobile"],
           "jira": JIRA,
           "mobile": {"platform": "android", "flows": "flows", "app_id": "com.demoshop.app",
                      "variables": ["SHOP_APP_USER"],
                      "build": {"source": "release build-1.4.0-140", "sha256": "a" * 64, "version": "1.4.0 (140)"}},
           "ci": {"timeout_minutes": 60, "max_turns": 80, "secrets": ["SHOP_APP_USER"],
                  "login": {"mode": "manual-issue", "flow": "flows/_request_link.yaml", "timeout_minutes": 20}}}
USER_EMAIL = "tester@demoshop.example"


def setUpModule():
    isolate_git()


def tearDownModule():
    restore_git()


class FakeGh:
    def __init__(self, visibility="PRIVATE", secrets=(), billing=None, budgets=None):
        self.visibility, self.secrets = visibility, set(secrets)
        self.billing, self.budgets = billing, budgets
        self.calls = []

    def __call__(self, *args, interactive=False):
        self.calls.append((args, interactive))
        ok = SimpleNamespace(returncode=0, stdout="", stderr="")
        fail = SimpleNamespace(returncode=1, stdout="", stderr="HTTP 404")
        if args[:2] == ("repo", "view"):
            return None if self.visibility is None else SimpleNamespace(
                returncode=0, stdout=json.dumps({"visibility": self.visibility}), stderr="")
        if args[:2] == ("secret", "list"):
            return SimpleNamespace(returncode=0, stdout=json.dumps([{"name": n} for n in sorted(self.secrets)]),
                                   stderr="")
        if args[:2] == ("secret", "set"):
            assert interactive, "a secret's value is only ever typed by the user"
            self.secrets.add(args[2])
            return ok
        if args[:2] == ("variable", "set"):
            return ok
        if args[0] == "api" and "billing/usage" in args[1]:
            return fail if self.billing is None else SimpleNamespace(returncode=0, stdout=json.dumps(self.billing),
                                                                     stderr="")
        if args[0] == "api" and "budgets" in args[1]:
            return fail if self.budgets is None else SimpleNamespace(returncode=0, stdout=json.dumps(self.budgets),
                                                                     stderr="")
        raise AssertionError(f"unexpected gh {args}")

    def commands(self, *prefix):
        return [a for a, _ in self.calls if a[:len(prefix)] == prefix]


def git(cwd, *args):
    return subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, check=True).stdout


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = os.path.join(self.tmp.name, "demo-shop")
        os.makedirs(os.path.join(self.ws, "flows"))
        for name in ("TC-MOB-001_login.yaml", "_request_link.yaml"):
            open(os.path.join(self.ws, "flows", name), "w").close()
        self.project()
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        for k in ("GITHUB_OUTPUT", "QA_SECRETS_JSON"):
            os.environ.pop(k, None)
        os.environ["GITHUB_REPOSITORY"] = SLUG

    def tearDown(self):
        self.tmp.cleanup()

    def project(self, **changes):
        with open(os.path.join(self.ws, "project.yaml"), "w", encoding="utf-8") as f:
            yaml.safe_dump({**PROJECT, **changes}, f)

    def run_(self, gh, *args, terminal=False):
        out = io.StringIO()
        with mock.patch.object(wc, "gh", gh), mock.patch.object(wg, "gh", lambda *a: gh(*a)), \
                mock.patch.object(wc, "is_terminal", lambda: terminal), \
                mock.patch.object(wc, "now", lambda: datetime(2026, 9, 29, 12)), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = wc.main([self.ws, *args])
        return code, out.getvalue()


class Install(Base):
    def test_dry_run_writes_nothing_and_lists_the_secrets(self):
        gh = FakeGh(secrets={"CLAUDE_CODE_OAUTH_TOKEN"})
        code, out = self.run_(gh, "install")
        self.assertEqual(code, 0, out)
        self.assertIn(f"repository: {SLUG} (PRIVATE)", out)
        self.assertIn("would copy: mobile.yml -> .github/workflows/qa-mobile.yml (new)", out)
        self.assertIn("secret CLAUDE_CODE_OAUTH_TOKEN: exists", out)
        self.assertIn("secret QA_ASSISTANT_TOKEN: missing", out)
        self.assertIn("secret SHOP_APP_USER: missing", out)
        self.assertFalse(os.path.exists(os.path.join(self.ws, ".github")))
        self.assertEqual(gh.commands("secret", "set") + gh.commands("variable", "set"), [])

    def test_yes_copies_the_templates_and_the_user_types_the_secrets(self):
        gh = FakeGh()
        code, out = self.run_(gh, "install", "--yes", terminal=True)
        self.assertEqual(code, 0, out)
        for name, dest in wc.TEMPLATES.items():
            with open(os.path.join(CI_DIR, name), "rb") as a, open(os.path.join(self.ws, dest), "rb") as b:
                self.assertEqual(a.read(), b.read())
        sets = gh.commands("secret", "set")
        self.assertEqual([c[2] for c in sets], ["CLAUDE_CODE_OAUTH_TOKEN", "QA_ASSISTANT_TOKEN", "SHOP_APP_USER"])
        for c in sets:
            self.assertEqual(c[3:], ("--repo", SLUG))             # the name only: never a value
        self.assertTrue(all(interactive for a, interactive in gh.calls if a[:2] == ("secret", "set")))

    def test_outside_a_terminal_the_commands_are_printed_for_the_user(self):
        gh = FakeGh()
        code, out = self.run_(gh, "install", "--yes")
        self.assertEqual(code, 0, out)
        self.assertIn(f"to run by the user, in a terminal: gh secret set SHOP_APP_USER --repo {SLUG}", out)
        self.assertIn("no secret is set here", out)
        self.assertEqual(gh.commands("secret", "set"), [])

    def test_stdin_from_nul_on_windows_sets_no_secret(self):
        # the 11.8 pilot: an agent's shell on Windows, stdin from NUL (isatty() True), stdout a tty-like stream
        gh = FakeGh()
        out = TtyOut()
        with mock.patch.object(sys, "stdin", Stream(True)), mock.patch.object(wc, "WINDOWS", True), \
                mock.patch.object(wc, "_windows_console", lambda s: False), \
                mock.patch.object(wc, "gh", gh), mock.patch.object(wg, "gh", lambda *a: gh(*a)), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = wc.main([self.ws, "install", "--yes"])
        self.assertEqual(code, 0, out.getvalue())
        self.assertEqual(gh.commands("secret", "set"), [])
        self.assertIn(f"gh secret set SHOP_APP_USER --repo {SLUG}", out.getvalue())

    def test_only_a_private_repository(self):
        for vis, extra, code in [("PUBLIC", ("--i-confirm-private",), 1), ("INTERNAL", (), 1), (None, (), 1),
                                 (None, ("--i-confirm-private",), 0)]:
            with self.subTest(vis=vis, extra=extra):
                self.assertEqual(self.run_(FakeGh(visibility=vis), "install", *extra)[0], code)

    def test_no_ci_section_or_an_invalid_one(self):
        proj = dict(PROJECT)
        del proj["ci"]
        with open(os.path.join(self.ws, "project.yaml"), "w", encoding="utf-8") as f:
            yaml.safe_dump(proj, f)
        self.assertEqual(self.run_(FakeGh(), "install")[0], 2)
        self.project(ci={"runner": "ubuntu-24.04-8core"})
        code, out = self.run_(FakeGh(), "install")
        self.assertEqual(code, 2)
        self.assertIn("ci.runner", out)


class TtyOut(io.StringIO):
    def isatty(self):
        return True


class Stream:
    """A stand-in for sys.stdin / sys.stdout: what isatty() answers and a file descriptor."""

    def __init__(self, tty, fd=0):
        self.tty, self.fd = tty, fd

    def isatty(self):
        return self.tty

    def fileno(self):
        return self.fd


class IsTerminal(unittest.TestCase):
    def check(self, stdin, stdout, platform, console=None):
        with mock.patch.object(sys, "stdin", stdin), mock.patch.object(sys, "stdout", stdout), \
                mock.patch.object(wc, "WINDOWS", platform == "win32"), \
                mock.patch.object(wc, "_windows_console", console or (lambda s: True)):
            return wc.is_terminal()

    def test_a_real_console(self):
        self.assertTrue(self.check(Stream(True), Stream(True, 1), "win32"))
        self.assertTrue(self.check(Stream(True), Stream(True, 1), "linux"))

    def test_nul_or_a_pipe_on_windows_is_not_a_terminal(self):
        # NUL is a character device: isatty() True, but GetConsoleMode fails on it, as on a pipe
        self.assertFalse(self.check(Stream(True), Stream(True, 1), "win32", lambda s: False))
        self.assertFalse(self.check(Stream(True), Stream(True, 1), "win32", lambda s: s.fd != 0))
        self.assertFalse(self.check(Stream(False), Stream(True, 1), "win32"))

    def test_stdout_must_be_a_terminal_too(self):
        self.assertFalse(self.check(Stream(True), Stream(False, 1), "linux"))
        self.assertFalse(self.check(Stream(True), io.StringIO(), "linux"))
        self.assertFalse(self.check(None, Stream(True, 1), "linux"))

    def test_windows_console_asks_get_console_mode(self):
        for ok in (1, 0):
            with self.subTest(ok=ok):
                kernel32 = mock.Mock()
                kernel32.GetConsoleMode.return_value = ok
                ctypes_ = SimpleNamespace(c_uint32=lambda: 0, byref=lambda x: x,
                                          windll=SimpleNamespace(kernel32=kernel32))
                msvcrt_ = SimpleNamespace(get_osfhandle=lambda fd: 1000 + fd)
                with mock.patch.dict(sys.modules, {"ctypes": ctypes_, "msvcrt": msvcrt_}):
                    self.assertEqual(wc._windows_console(Stream(True, 0)), bool(ok))
                self.assertEqual(kernel32.GetConsoleMode.call_args[0][0], 1000)
        with mock.patch.dict(sys.modules, {"msvcrt": None}):              # not Windows: no msvcrt
            self.assertFalse(wc._windows_console(Stream(True, 0)))

    @unittest.skipUnless(sys.platform == "win32", "the NUL device of Windows")
    def test_the_real_nul_device_is_not_a_console(self):
        with open(os.devnull) as nul:
            self.assertTrue(nul.isatty())                  # what Python says (the bug)
            self.assertFalse(wc._windows_console(nul))     # what the console API says


class Check(Base):
    def installed(self):
        gh = FakeGh(secrets={"CLAUDE_CODE_OAUTH_TOKEN", "QA_ASSISTANT_TOKEN", "SHOP_APP_USER"})
        self.assertEqual(self.run_(gh, "install", "--yes")[0], 0)
        return gh

    def test_everything_in_place(self):
        gh = self.installed()
        os.makedirs(os.path.join(self.ws, "batches"))
        with open(os.path.join(self.ws, "batches", "chat-smoke.yaml"), "w", encoding="utf-8") as f:
            f.write("cases: [TC-MOB-001, TC-MOB-002]\n")
        gh.billing = {"usageItems": [{"product": "actions", "unitType": "Minutes", "grossQuantity": 312,
                                      "netAmount": 0}]}
        code, out = self.run_(gh, "check", "--batch", "chat-smoke")
        self.assertEqual(code, 0, out)
        self.assertIn("batch chat-smoke: 2 case(s), 1 with a flow", out)
        self.assertIn("Actions this month: 312 minutes used", out)
        self.assertIn("cannot be read through the API", out)                # a user account: no budgets API

    def test_problems(self):
        gh = self.installed()
        with open(os.path.join(self.ws, ".github", "workflows", "qa-mobile.yml"), "a", encoding="utf-8") as f:
            f.write("# edited by hand\n")
        gh.secrets.discard("SHOP_APP_USER")
        os.remove(os.path.join(self.ws, "flows", "_request_link.yaml"))
        self.project(mobile={**PROJECT["mobile"], "build": {"source": "Downloads folder"}})
        gh.billing = {"usageItems": [{"unitType": "Minutes", "grossQuantity": 2100, "netAmount": 0.8}]}
        gh.budgets = {"budgets": [{"budget_product_sku": "actions", "budget_amount": 10,
                                   "prevent_further_usage": False}]}
        code, out = self.run_(gh, "check", "--batch", "nothing-planned")
        self.assertEqual(code, 1)
        for needle in ("differs from the template", "secrets missing: SHOP_APP_USER", "ci.login.flow",
                       "not a release", "neither a planned batch", "0.80 billed", "no Actions budget of 0"):
            self.assertIn(needle, out)

    def test_not_installed(self):
        code, out = self.run_(FakeGh(), "check")
        self.assertEqual(code, 1)
        self.assertIn("is not installed", out)


class WorkflowSteps(Base):
    def outputs(self):
        with open(os.environ["GITHUB_OUTPUT"], encoding="utf-8") as f:
            return dict(line.split("=", 1) for line in f.read().splitlines())

    def test_batch_from_a_plan_or_case_ids_split_by_mode(self):
        os.environ["GITHUB_OUTPUT"] = os.path.join(self.tmp.name, "out")
        os.makedirs(os.path.join(self.ws, "batches"))
        with open(os.path.join(self.ws, "batches", "chat-smoke.yaml"), "w", encoding="utf-8") as f:
            f.write("cases: [TC-MOB-001, TC-MOB-002, TC-MOB-001]\n")
        code, out = self.run_(FakeGh(), "batch", "--input", "chat-smoke", "--mode", "both", "--run-id", "4242")
        self.assertEqual(code, 0, out)
        o = self.outputs()
        self.assertEqual((o["name"], o["run_log"], o["branch"]), ("chat-smoke", "batch_chat-smoke_r4242",
                                                                  "run/chat-smoke-4242"))
        self.assertEqual((o["cases"], o["flow_cases"], o["agent_cases"]),
                         ("TC-MOB-001 TC-MOB-002", "TC-MOB-001", "TC-MOB-002"))
        self.assertEqual((o["login"], o["max_turns"]), ("manual-issue", "80"))
        with open(os.path.join(self.ws, "runs", "batch_chat-smoke_r4242.json"), encoding="utf-8") as f:
            log = json.load(f)
        self.assertEqual(log["run"], {"environment": "test", "build": "1.4.0 (140)"})
        self.assertEqual(log["results"], [])
        self.assertEqual(log["plan"], "batches/chat-smoke.yaml")        # the plan recorded before any result
        for mode, flows, agent in [("flows", "TC-MOB-001", ""), ("conversational", "", "TC-MOB-001 TC-MOB-002")]:
            os.remove(os.environ["GITHUB_OUTPUT"])
            self.run_(FakeGh(), "batch", "--input", "TC-MOB-001, TC-MOB-002", "--mode", mode, "--run-id", "7")
            o = self.outputs()
            self.assertEqual((o["name"], o["flow_cases"], o["agent_cases"]), ("adhoc", flows, agent), mode)
        with open(os.path.join(self.ws, "runs", "batch_adhoc_r7.json"), encoding="utf-8") as f:
            self.assertNotIn("plan", json.load(f))                      # case IDs: no plan, as before
        self.assertEqual(self.run_(FakeGh(), "batch", "--input", "rm -rf", "--run-id", "7")[0], 2)
        self.assertEqual(self.run_(FakeGh(), "batch", "--input", "TC-MOB-001", "--mode", "x", "--run-id", "7")[0], 2)

    def test_write_env_takes_only_ci_secrets_and_never_prints_a_value(self):
        os.environ["QA_SECRETS_JSON"] = json.dumps({"SHOP_APP_USER": USER_EMAIL, "CLAUDE_CODE_OAUTH_TOKEN": "x" * 40,
                                                    "github_token": "y" * 40})
        code, out = self.run_(FakeGh(), "write-env")
        self.assertEqual(code, 0, out)
        with open(os.path.join(self.ws, ".env"), encoding="utf-8") as f:
            self.assertEqual(f.read(), f"SHOP_APP_USER={USER_EMAIL}\n")
        self.assertNotIn(USER_EMAIL, out)
        os.environ["QA_SECRETS_JSON"] = json.dumps({"OTHER": "z"})
        code, out = self.run_(FakeGh(), "write-env")
        self.assertEqual(code, 2)
        self.assertIn("SHOP_APP_USER", out)

    @unittest.skipUnless(shutil.which("git"), "no git")
    def test_write_env_refuses_when_env_is_not_ignored(self):
        git(self.ws, "init", "-q")
        os.environ["QA_SECRETS_JSON"] = json.dumps({"SHOP_APP_USER": USER_EMAIL})
        self.assertEqual(self.run_(FakeGh(), "write-env")[0], 1)
        self.assertFalse(os.path.exists(os.path.join(self.ws, ".env")))
        with open(os.path.join(self.ws, ".gitignore"), "w", encoding="utf-8") as f:
            f.write(".env\n")
        self.assertEqual(self.run_(FakeGh(), "write-env")[0], 0)

    def test_blocked_and_import_flows(self):
        os.makedirs(os.path.join(self.ws, "tracker"), exist_ok=True)           # the library the results are checked against
        with open(os.path.join(self.ws, "tracker", "cases.json"), "w", encoding="utf-8") as f:
            json.dump({"cases": [{"id": "TC-MOB-001", "title": "x"}, {"id": "TC-MOB-002", "title": "y"}]}, f)
        self.run_(FakeGh(), "batch", "--input", "TC-MOB-001 TC-MOB-002", "--run-id", "9")
        code, out = self.run_(FakeGh(), "blocked", "--run-log", "batch_adhoc_r9", "--cases", "TC-MOB-001",
                              "TC-MOB-002", "--reason", "login: no link in time")
        self.assertEqual(code, 0, out)
        report = os.path.join(self.tmp.name, "flows.json")
        with open(report, "w", encoding="utf-8") as f:
            json.dump({"target": "android: emulator-5554", "results": [
                {"case": "TC-MOB-001", "flow": "TC-MOB-001_login.yaml", "suggested_status": "Pass", "message": ""},
                {"case": None, "flow": "x.yaml", "suggested_status": "Blocked", "message": "no case"}]}, f)
        self.assertEqual(self.run_(FakeGh(), "import-flows", "--run-log", "batch_adhoc_r9", "--report", report)[0], 0)
        with open(os.path.join(self.ws, "runs", "batch_adhoc_r9.json"), encoding="utf-8") as f:
            results = {r["tc"]: r for r in json.load(f)["results"]}
        self.assertEqual(results["TC-MOB-001"]["status"], "Pass")
        self.assertIn("flow TC-MOB-001_login.yaml on android: emulator-5554", results["TC-MOB-001"]["actual_result"])
        self.assertEqual(results["TC-MOB-002"]["status"], "Blocked")
        self.assertEqual(self.run_(FakeGh(), "import-flows", "--run-log", "batch_adhoc_r9", "--report", "none")[0], 2)


class Agent(Base):
    """plan 11.5: the prompt and the checks after the agent."""

    def test_the_prompt_is_the_installed_template_filled_in(self):
        def posix(p):                       # the agent's tool rules match the text: forward slashes, also on Windows
            return os.path.abspath(p).replace("\\", "/")

        self.assertEqual(self.run_(FakeGh(), "prompt", "--run-log", "adhoc_r9", "--cases", "TC-MOB-001")[0], 2)
        self.assertEqual(self.run_(FakeGh(), "install", "--yes")[0], 0)
        code, out = self.run_(FakeGh(), "prompt", "--run-log", "adhoc_r9", "--cases", "TC-MOB-001", "TC-MOB-002")
        self.assertEqual(code, 0, out)
        self.assertTrue(out.startswith("/run-tests\n"))                     # the skill, expanded by claude -p
        self.assertNotRegex(out, r"\{\{[a-z_]+\}\}")
        for needle in ("Cases, in this order: TC-MOB-001 TC-MOB-002", "runs/batch_adhoc_r9.json",
                       "--batch batch_adhoc_r9", f"python {posix(ROOT)}/scripts/run_log.py {posix(self.ws)} add batch_adhoc_r9",
                       "Limits: 80 turns", '"proposed": true', "Never apply", "runs/batch_adhoc_r9.summary.md",
                       "The login is done."):
            self.assertIn(needle, out)
        # a pipeline check (input login: skip): the agent is told not to log in and to mark Blocked
        code, out = self.run_(FakeGh(), "prompt", "--run-log", "adhoc_r9", "--cases", "TC-MOB-001",
                              "--login", "skipped")
        self.assertEqual(code, 0, out)
        self.assertIn("login was SKIPPED", out)
        self.assertNotIn("The login is done.", out)

    def post(self, results, evidence=b"screen text"):
        with open(os.path.join(self.ws, ".env"), "w", encoding="utf-8") as f:
            f.write(f"SHOP_APP_USER={USER_EMAIL}\nSHORT=ab\n")
        os.makedirs(os.path.join(self.ws, "runs"), exist_ok=True)
        os.makedirs(os.path.join(self.ws, "evidence", "batch_adhoc_r9"), exist_ok=True)
        with open(os.path.join(self.ws, "runs", "batch_adhoc_r9.json"), "w", encoding="utf-8") as f:
            json.dump({"run": {"environment": "test", "build": "1.4.0 (140)"}, "results": results}, f)
        with open(os.path.join(self.ws, "evidence", "batch_adhoc_r9", "TC-MOB-002_t1.png"), "wb") as f:
            f.write(evidence)
        report = os.path.join(self.tmp.name, "post.json")
        code, out = self.run_(FakeGh(), "post-check", "--run-log", "adhoc_r9", "--report", report)
        with open(report, encoding="utf-8") as f:
            return code, out, json.load(f)

    def test_a_value_of_env_in_a_file_to_commit_stops_everything(self):
        for evidence in (USER_EMAIL.encode("utf-8"), b"\x89PNG" + USER_EMAIL.encode("utf-16-le")):
            with self.subTest(evidence=evidence[:6]):
                code, out, report = self.post([{"tc": "TC-MOB-001", "status": "Pass", "actual_result": "ok"}],
                                              evidence)
                self.assertEqual(code, 1)
                self.assertFalse(report["safe"])
                self.assertEqual(report["leaks"], ["evidence/batch_adhoc_r9/TC-MOB-002_t1.png: SHOP_APP_USER"])
                self.assertIn("safe=false", out)
                self.assertNotIn(USER_EMAIL, out + json.dumps(report))

    def test_new_defects_are_proposals_and_the_run_log_is_validated_without_applying(self):
        results = [{"tc": "DS-1", "status": "Pass", "actual_result": "ok"},
                   {"tc": "DS-2", "status": "Fail", "actual_result": "wrong answer",
                    "new_defect": {"title": "Wrong total", "expected": "12", "observed": "21"}},
                   {"tc": "DS-3", "status": "Question", "actual_result": "is 2 the limit?"},
                   {"tc": "DS-4", "status": "Passed", "actual_result": "?"}]
        code, out, report = self.post(results)
        self.assertEqual(code, 0, out)
        self.assertTrue(report["safe"])
        self.assertEqual(report["proposed_added"], ["DS-2"])
        with open(os.path.join(self.ws, "runs", "batch_adhoc_r9.json"), encoding="utf-8") as f:
            self.assertIs(json.load(f)["results"][1]["new_defect"]["proposed"], True)
        self.assertEqual(len(report["problems"]), 1, report["problems"])     # Question is not a problem here
        self.assertIn("'Passed'", report["problems"][0])
        self.assertEqual(report["files"], ["evidence/batch_adhoc_r9/TC-MOB-002_t1.png", "runs/batch_adhoc_r9.json"])
        self.assertIn("safe=true", out)
        self.assertFalse(os.path.exists(os.path.join(self.ws, "tracker", "sent")))   # nothing sent


class Review(Base):
    """plan 11.6: the pull request's body."""

    def test_the_body_has_the_totals_the_proposed_bugs_the_questions_and_the_limits(self):
        self.assertEqual(self.run_(FakeGh(), "install", "--yes")[0], 0)
        os.makedirs(os.path.join(self.ws, "runs"))
        log = {"mode": "both: remote run 4242 (technique-mobile.md §11)",
               "run": {"environment": "test", "build": "1.4.0 (140)"},
               "remote": {"run_id": "4242", "batch": "chat", "cases": ["TC-MOB-001", "TC-MOB-002", "TC-MOB-003",
                                                                       "TC-MOB-004"]},
               "results": [{"tc": "TC-MOB-001", "status": "Pass", "actual_result": "ok"},
                           {"tc": "TC-MOB-002", "status": "Fail", "actual_result": "wrong total",
                            "evidence": ["evidence/batch_chat_r4242/TC-MOB-002_t1.png"],
                            "new_defect": {"title": "Wrong total in the cart", "expected": "12", "observed": "21",
                                           "proposed": True}},
                           {"tc": "TC-MOB-003", "status": "Question", "actual_result": "Is 2 the limit?"}]}
        with open(os.path.join(self.ws, "runs", "batch_chat_r4242.json"), "w", encoding="utf-8") as f:
            json.dump(log, f)
        with open(os.path.join(self.ws, "runs", "batch_chat_r4242.summary.md"), "w", encoding="utf-8") as f:
            f.write("TC-MOB-004 not run: out of turns.\n")
        agent, checks = os.path.join(self.tmp.name, "claude.json"), os.path.join(self.tmp.name, "checks.json")
        with open(agent, "w", encoding="utf-8") as f:
            json.dump({"num_turns": 80, "subtype": "error_max_turns", "result": "..."}, f)
        with open(checks, "w", encoding="utf-8") as f:
            json.dump({"safe": True, "files": ["a", "b"], "proposed_added": ["TC-MOB-002"],
                       "problems": ["item 9: x"]}, f)
        os.environ["GITHUB_RUN_ID"] = "4242"
        started = str(datetime(2026, 9, 29, 11, 25).timestamp())
        code, out = self.run_(FakeGh(), "pr-body", "--run-log", "chat_r4242", "--build", "build-1.4.0-140",
                              "--branch", "run/chat-4242", "--started", started, "--agent", agent, "--checks", checks)
        self.assertEqual(code, 0, out)
        self.assertNotRegex(out, r"\{\{[a-z_]+\}\}")
        for needle in ("## QA run: chat (4242)", "Build **build-1.4.0-140** · environment `test` · both",
                       "Time: 35 of 60 minutes · agent turns: 80 (error_max_turns) of 80",
                       f"https://github.com/{SLUG}/actions/runs/4242", "| Fail | 1 |", "| Question | 1 |",
                       "| Not run | 1 (TC-MOB-004) |",
                       ("- **Wrong total in the cart** — case TC-MOB-002: expected 12 → observed 21 · evidence: "
                        f"[TC-MOB-002_t1.png](https://github.com/{SLUG}/blob/run/chat-4242/evidence/batch_chat_r4242/"
                        "TC-MOB-002_t1.png)"), "- **TC-MOB-003**: Is 2 the limit?",
                       "- 2 file(s) committed; no value of .env in them", "- run log: item 9: x",
                       "TC-MOB-004 not run: out of turns.", "`runs/batch_chat_r4242.json`"):
            self.assertIn(needle, out)


@unittest.skipUnless(shutil.which("git"), "no git")
class ApplyMerged(Base):
    """plan 11.6: after the merge, each run log added or changed is applied, or refused and named."""

    def setUp(self):
        super().setUp()
        self.project(tracker="excel", excel={"file": "demo.xlsx"})
        with open(os.path.join(self.ws, "demo.xlsx"), "w", encoding="utf-8") as f:
            f.write("workbook v1")
        self.remote = os.path.join(self.tmp.name, "remote.git")
        git(self.tmp.name, "init", "-q", "--bare", "--initial-branch=main", self.remote)
        git(self.ws, "init", "-q", "--initial-branch=main")
        git(self.ws, "add", "-A")
        git(self.ws, "commit", "-q", "-m", "base")
        git(self.ws, "remote", "add", "origin", self.remote)
        git(self.ws, "push", "-q", "-u", "origin", "main")
        self.before = git(self.ws, "rev-parse", "HEAD").strip()
        os.makedirs(os.path.join(self.ws, "runs"))
        new = {"title": "Wrong total", "expected": "12", "observed": "21"}
        for name, items in [("batch_a_r1", [{"tc": "TC-MOB-001", "status": "Pass", "actual_result": "ok"}]),
                            ("batch_b_r1", [{"tc": "TC-MOB-002", "status": "Fail", "actual_result": "x",
                                             "new_defect": {**new, "proposed": True}}]),
                            ("batch_c_r1", [{"tc": "TC-MOB-003", "status": "Question", "actual_result": "?"}])]:
            with open(os.path.join(self.ws, "runs", f"{name}.json"), "w", encoding="utf-8") as f:
                json.dump({"results": items}, f)
        with open(os.path.join(self.ws, "runs", "batch_a_r1.summary.md"), "w", encoding="utf-8") as f:
            f.write("summary\n")
        git(self.ws, "add", "-A")
        git(self.ws, "commit", "-q", "-m", "merge run/a-1")
        git(self.ws, "push", "-q", "origin", "main")
        self.after = git(self.ws, "rev-parse", "HEAD").strip()
        self.applied = []

    def adapter(self, workspace, tracker, path):
        self.applied.append((tracker, os.path.basename(path)))
        with open(os.path.join(workspace, "demo.xlsx"), "w", encoding="utf-8") as f:
            f.write("workbook v2")
        return 0, "Cross-check: 0 problems. Saved."

    def gh(self):
        comments = []

        def fake(*args, interactive=False):
            if args[0] == "api" and args[1].endswith("/pulls"):
                return SimpleNamespace(returncode=0, stdout=json.dumps([{"number": 7}]), stderr="")
            if args[:2] == ("pr", "comment"):
                comments.append(args)
                return SimpleNamespace(returncode=0, stdout="", stderr="")
            raise AssertionError(args)
        return fake, comments

    def test_only_the_clean_run_log_is_applied_the_others_are_named(self):
        fake, comments = self.gh()
        with mock.patch.object(wc, "run_adapter", self.adapter):
            code, out = self.run_(fake, "apply-merged", "--before", self.before, "--after", self.after)
        self.assertEqual(code, 1, out)
        self.assertEqual(self.applied, [("excel", "batch_a_r1.json")])
        self.assertIn('`runs/batch_b_r1.json`: NOT APPLIED -- TC-MOB-002: the new_defect still has "proposed"', out)
        self.assertIn("`runs/batch_c_r1.json`: NOT APPLIED -- TC-MOB-003: still Question", out)
        self.assertEqual(git(self.remote, "log", "-1", "--format=%s", "main").strip(),
                         "QA apply: batch_a_r1.json, batch_b_r1.json, batch_c_r1.json")
        self.assertEqual(git(self.remote, "show", "main:demo.xlsx"), "workbook v2")
        self.assertEqual(comments[0][2], "7")
        self.assertIn("applied -- Cross-check: 0 problems. Saved.", comments[0][comments[0].index("--body") + 1])

    def test_an_adapter_failure_is_not_committed_as_success_and_nothing_merged_is_nothing_to_do(self):
        fake, _ = self.gh()
        with mock.patch.object(wc, "run_adapter", lambda *a: (4, "NOTHING APPLIED -- invalid batch")):
            code, out = self.run_(fake, "apply-merged", "--before", self.before, "--after", self.after)
        self.assertEqual(code, 1)
        self.assertIn("adapter exit 4 -- NOTHING APPLIED -- invalid batch", out)
        with mock.patch.object(wc, "run_adapter", self.adapter):
            code, out = self.run_(fake, "apply-merged", "--before", self.after, "--after", self.after)
        self.assertEqual((code, self.applied), (0, []))
        self.assertIn("nothing to apply", out)

    def test_a_first_push_reads_the_commit_itself(self):
        fake, _ = self.gh()
        with mock.patch.object(wc, "run_adapter", self.adapter):
            self.run_(fake, "apply-merged", "--before", "0" * 40, "--after", self.after)
        self.assertEqual(self.applied, [("excel", "batch_a_r1.json")])


class Templates(unittest.TestCase):
    """The templates hold nothing of a project and only use what is free."""

    def load(self, name):
        with open(os.path.join(CI_DIR, name), encoding="utf-8") as f:
            return f.read()

    def test_mobile_workflow_shape(self):
        text = self.load("mobile.yml")
        wf = yaml.safe_load(text)
        trigger = wf.get("on", wf.get(True))                           # YAML 1.1 reads `on` as true
        self.assertEqual(set(trigger), {"workflow_dispatch"})
        self.assertEqual(set(trigger["workflow_dispatch"]["inputs"]), {"batch", "build", "mode", "login"})
        self.assertEqual(trigger["workflow_dispatch"]["inputs"]["login"]["default"], "issue")
        self.assertEqual(trigger["workflow_dispatch"]["inputs"]["mode"]["options"], ["conversational", "flows", "both"])
        self.assertEqual(wf["permissions"], {"contents": "write", "pull-requests": "write", "issues": "write"})
        self.assertEqual(wf["jobs"]["plan"]["runs-on"], "ubuntu-24.04")
        self.assertEqual(wf["jobs"]["run"]["runs-on"], "${{ needs.plan.outputs.runner }}")
        self.assertIn("fromJSON(needs.plan.outputs.timeout)", wf["jobs"]["run"]["timeout-minutes"])
        self.assertIn(r"^ubuntu-(latest|[0-9]{2}\.04)$", text)            # the same rule as validate_project.py
        # plan 11.8: the emulator and adb over a project's physical phone and companion driver, for the whole job,
        # and the emulator step checks that the serial is the emulator that booted
        run = wf["jobs"]["run"]
        self.assertEqual({k: run["env"][k] for k in ("QA_MOBILE_SERIAL", "QA_MOBILE_INPUT")},
                         {"QA_MOBILE_SERIAL": "emulator-5554", "QA_MOBILE_INPUT": "adb"})
        names = [step.get("name", "") for step in run["steps"]]
        # the 11.8 pilot: disk freed before the SDK, never the Android SDK itself
        free = run["steps"][names.index("Free disk space")]
        self.assertLess(names.index("Free disk space"), names.index("Android SDK, Maestro and KVM"))
        self.assertNotIn("android", free["run"].lower())
        # the 11.8 pilot: a diagnostics artifact on every run, never the workspace's .env
        diag = run["steps"][names.index("Diagnostics")]
        self.assertEqual(diag["if"], "always()")
        self.assertNotIn(".env", diag["with"]["path"])
        login = run["steps"][names.index("Login through an issue (the owner pastes the link)")]
        self.assertIn("inputs.login != 'skip'", login["if"])
        pr = run["steps"][names.index("Pull request (run/<batch>-<run id>; never main)")]
        self.assertIn("no result in the run log", pr["run"])
        emulator = run["steps"][names.index("The emulator (cold boot, no GPU)")]
        self.assertIn('-s "$QA_MOBILE_SERIAL" get-state', emulator["run"])
        self.assertLess(names.index("The environment (a missing tool stops the run)"), names.index(emulator["name"]))
        self.assertFalse(any("QA_MOBILE_" in str(step.get("env", {})) for step in run["steps"]))  # never per step
        for runner, ok in [("ubuntu-24.04", True), ("ubuntu-latest", True), ("ubuntu-24.04-4core", False),
                           ("self-hosted", False)]:
            self.assertEqual(bool(re.fullmatch(r"ubuntu-(latest|[0-9]{2}\.04)", runner)), ok)

    def test_templates_use_only_free_services_and_no_project_data(self):
        for name in sorted(os.listdir(CI_DIR)):
            if name == "README.md":                                    # the settings, with Demo Shop examples
                continue
            text = self.load(name)
            with self.subTest(template=name):
                self.assertNotIn("ANTHROPIC_API_KEY", text.replace("never an API key", ""))
                self.assertNotRegex(text.lower(), r"demoshop|demo-shop|shop\.demo")
                secrets = set(re.findall(r"secrets\.([A-Z_]+)", text))
                self.assertLessEqual(secrets, {"CLAUDE_CODE_OAUTH_TOKEN", "QA_ASSISTANT_TOKEN"})

    def test_every_script_the_workflows_call_exists_with_its_subcommand(self):
        for name in sorted(os.listdir(CI_DIR)):
            if not name.endswith(".yml"):
                continue
            text = self.load(name)
            for script in set(re.findall(r"\$QA/scripts/([a-z_]+\.py)", text)):
                self.assertTrue(os.path.isfile(os.path.join(ROOT, "scripts", script)), script)
            parser_help = io.StringIO()
            for sub in set(re.findall(r"workspace_ci\.py\" \"\$WS\" ([a-z-]+)", text)):
                with self.subTest(template=name, subcommand=sub), contextlib.redirect_stdout(parser_help), \
                        self.assertRaises(SystemExit) as e:
                    wc.main([ROOT, sub, "--help"])
                self.assertEqual(e.exception.code, 0)


if __name__ == "__main__":
    unittest.main()


class FilesToCommit(unittest.TestCase):
    """The 11.8 pilot: post-check counted every file of runs/ and evidence/ (1135), not the run's own."""

    def test_only_new_or_changed_files_in_a_repository(self):
        with tempfile.TemporaryDirectory() as ws:
            def git(*args):
                return subprocess.run(["git", "-C", ws, "-c", "user.name=t", "-c", "user.email=t@t", *args],
                                      capture_output=True, check=True)
            git("init", "-q")
            os.makedirs(os.path.join(ws, "runs"))
            os.makedirs(os.path.join(ws, "evidence", "old"))
            for rel in ("runs/old.json", "evidence/old/a.png", "context.md"):
                with open(os.path.join(ws, rel), "w", encoding="utf-8") as f:
                    f.write("old")
            git("add", "-A")
            git("commit", "-q", "-m", "history")
            os.makedirs(os.path.join(ws, "evidence", "new"))
            for rel in ("runs/new.json", "evidence/new/b.png", "context.md"):
                with open(os.path.join(ws, rel), "w", encoding="utf-8") as f:
                    f.write("new")
            self.assertEqual(wc.files_to_commit(ws), ["context.md", "evidence/new/b.png", "runs/new.json"])


class PlanCheckedBeforeTheRun(Base):
    """Step «Resolve the batch» (workspace_ci.py batch) checks a planned batch before the run log, the step's outputs
    and any case: a decision of the QA missing or out of date for the run's platform, build and environment, or two own
    plans with decisions, stop the workflow there (14.11.2026). A list of case IDs runs as before."""

    def setUp(self):
        super().setUp()
        os.environ["GITHUB_OUTPUT"] = os.path.join(self.tmp.name, "out")
        os.makedirs(os.path.join(self.ws, "batches"))
        os.makedirs(os.path.join(self.ws, "memory"))
        entry = {"id": "Q-1", "bug": "BUG-9", "cases": ["TC-MOB-002"], "platforms": ["android"], "builds": [],
                 "environments": ["test"], "reason": "known failure", "exit": "a build with the fix",
                 "status": "active", "history": [], "decided_by": "QA", "decided_at": "2026-11-14", "decision_ref": "x"}
        with open(os.path.join(self.ws, "memory", "quarantine.json"), "w", encoding="utf-8") as f:
            json.dump({"entries": {"Q-1": entry}}, f)

    def outputs(self):
        with open(os.environ["GITHUB_OUTPUT"], encoding="utf-8") as f:
            return dict(line.split("=", 1) for line in f.read().splitlines())

    def plan(self, name, data):
        with open(os.path.join(self.ws, "batches", f"{name}.yaml"), "w", encoding="utf-8") as f:
            yaml.safe_dump(data, f)

    def batch(self, text):
        return self.run_(FakeGh(), "batch", "--input", text, "--mode", "both", "--run-id", "4242")

    def nothing_started(self, name):
        self.assertFalse(os.path.exists(os.path.join(self.ws, "runs", f"batch_{name}_r4242.json")))
        self.assertFalse(os.path.exists(os.environ["GITHUB_OUTPUT"]))           # no flow_cases / agent_cases

    def test_a_covered_case_without_the_qas_decision_stops_before_the_run_log_and_the_outputs(self):
        self.plan("chat-q", {"cases": ["TC-MOB-001", "TC-MOB-002"]})
        code, out = self.batch("chat-q")
        self.assertEqual(code, 1, out)
        self.assertIn("REFUSED: batch chat-q (platform android, build 1.4.0 (140), environment test)", out)
        self.assertIn("TC-MOB-002: covered by quarantine Q-1", out)
        self.nothing_started("chat-q")

    def test_a_decision_that_no_longer_holds_for_the_run_stops_too(self):
        self.plan("chat-old", {"cases": ["TC-MOB-001"], "excluded": [{"case": "TC-MOB-002", "quarantine": "Q-1"}],
                               "run": {"platform": "android", "build": "1.3.0 (130)", "environment": "test"}})
        with open(os.path.join(self.ws, "memory", "quarantine.json"), encoding="utf-8") as f:
            reg = json.load(f)
        reg["entries"]["Q-1"]["builds"] = ["1.3.0 (130)"]                       # the run's build is 1.4.0 (140)
        with open(os.path.join(self.ws, "memory", "quarantine.json"), "w", encoding="utf-8") as f:
            json.dump(reg, f)
        code, out = self.batch("chat-old")
        self.assertEqual(code, 1, out)
        self.assertIn("no active quarantine covers it in this context", out)
        self.nothing_started("chat-old")

    def test_a_plan_with_the_qas_decision_runs_and_records_its_plan(self):
        self.plan("chat-ok", {"cases": ["TC-MOB-001"], "excluded": [{"case": "TC-MOB-002", "quarantine": "Q-1"}]})
        code, out = self.batch("chat-ok")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.outputs()["cases"], "TC-MOB-001")
        with open(os.path.join(self.ws, "runs", "batch_chat-ok_r4242.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["plan"], "batches/chat-ok.yaml")

    def test_two_own_plans_with_decisions_are_never_chosen_silently(self):
        self.plan("batch_chat-dup", {"cases": ["TC-MOB-001"], "excluded": [{"case": "TC-MOB-002", "quarantine": "Q-1"}]})
        self.plan("chat-dup", {"cases": ["TC-MOB-001", "TC-MOB-002"], "retest": [{"case": "TC-MOB-002",
                                                                                 "quarantine": "Q-1"}]})
        for text in ("chat-dup", "batch_chat-dup"):
            code, out = self.batch(text)
            self.assertEqual(code, 1, out)
            self.assertIn("batches/batch_chat-dup.yaml (excluded) and batches/chat-dup.yaml (retest)", out)
            self.nothing_started(text.removeprefix("batch_"))
            self.assertFalse(os.path.exists(os.path.join(self.ws, "runs", f"batch_{text}_r4242.json")))

    def test_a_list_of_case_ids_runs_as_before(self):
        code, out = self.batch("TC-MOB-001, TC-MOB-002")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.outputs()["name"], "adhoc")

    def test_the_workflow_runs_no_execution_step_after_a_failed_resolve(self):
        with open(os.path.join(CI_DIR, "mobile.yml"), encoding="utf-8") as f:
            steps = yaml.safe_load(f)["jobs"]["run"]["steps"]
        names = [s.get("name") or s.get("uses") for s in steps]
        resolve = names.index("Resolve the batch")
        for s in steps[resolve + 1:]:
            cond = str(s.get("if") or "")
            if "always()" in cond:          # after a failure only the checks guarded by the batch's success, and logs
                self.assertTrue("steps.batch.outcome == 'success'" in cond or "steps.post.outputs.safe" in cond
                                or s.get("name") == "Diagnostics", s.get("name"))
            else:                           # without always(), GitHub runs a step only when every earlier one passed
                self.assertNotIn("failure()", cond, s.get("name"))
        execution = [n for n in names[resolve + 1:] if n in ("Maestro flows", "Claude Code headless (conversational mode)")]
        self.assertEqual(len(execution), 2)


ODD = 'fic"tio&nal<pass>çã9'           # JSON and XML write it in another way than .env


class Hardening(Base):
    """Production audit, December 2026: what reaches the artifact, the run log and the pull request."""

    def write(self, *parts, text=""):
        path = os.path.join(*parts)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path

    # --- the diagnostics artifact (Maestro writes every MAESTRO_<VAR> in clear text)

    def maestro_folder(self):
        folder = os.path.join(self.tmp.name, "home", "tests")
        self.write(self.ws, ".env", text=f"SHOP_APP_USER={USER_EMAIL}\nSHOP_P={ODD}\n")
        self.write(folder, "2026", "commands.json", text=json.dumps({"MAESTRO_SHOP_P": ODD, "MAESTRO_SHOP_APP_USER": USER_EMAIL}))
        self.write(folder, "2026", "maestro.log", text=f"typed {ODD} and {USER_EMAIL}")
        self.write(folder, "2026", "shot.png", text="pixels")
        self.write(folder, "2026", "report.bin", text=f"other {USER_EMAIL}")
        return folder

    def test_the_diagnostics_copy_has_no_value_of_env_and_the_original_stays(self):
        folder, to = self.maestro_folder(), os.path.join(self.tmp.name, "rt", "maestro-tests")
        code, out = self.run_(FakeGh(), "redact-diagnostics", "--from", folder, "--to", to)
        self.assertEqual(code, 0, out)
        self.assertEqual(sorted(os.listdir(os.path.join(to, "2026"))), ["commands.json", "maestro.log", "shot.png"])
        self.assertIn("report.bin", out)                    # not a text file and it holds a value: left out, named
        for name in ("commands.json", "maestro.log"):
            with open(os.path.join(to, "2026", name), encoding="utf-8") as f:
                text = f.read()
            self.assertIn("«SHOP_P»", text)
            self.assertNotIn(USER_EMAIL, text)
            self.assertNotIn("tio", text)
        self.assertNotIn(USER_EMAIL, out)
        with open(os.path.join(folder, "2026", "maestro.log"), encoding="utf-8") as f:
            self.assertIn(USER_EMAIL, f.read())

    def test_a_redaction_that_fails_leaves_no_copy(self):
        import run_mobile
        folder, to = self.maestro_folder(), os.path.join(self.tmp.name, "rt", "maestro-tests")
        with mock.patch.object(run_mobile, "redact_tree", side_effect=OSError("disk full")):
            code, out = self.run_(FakeGh(), "redact-diagnostics", "--from", folder, "--to", to)
        self.assertEqual(code, 1, out)
        self.assertFalse(os.path.exists(to))
        self.assertEqual(self.run_(FakeGh(), "redact-diagnostics", "--from", folder + "x", "--to", to)[0], 0)   # nothing ran

    def test_the_agents_own_result_is_redacted_in_place_and_stays_json(self):
        folder, to = self.maestro_folder(), os.path.join(self.tmp.name, "rt", "maestro-tests")
        result = self.write(self.tmp.name, "claude.json", text=json.dumps({"subtype": "success", "result": f"typed {ODD}"}))
        # also when Maestro never ran, and a result that is not there is no error
        code, out = self.run_(FakeGh(), "redact-diagnostics", "--from", folder + "x", "--to", to, "--file", result,
                              "--file", result + ".none")
        self.assertEqual(code, 0, out)
        with open(result, encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"subtype": "success", "result": "typed «SHOP_P»"})
        import run_mobile
        with mock.patch.object(run_mobile.FormsRedactor, "text", side_effect=OSError("no space")):
            code, out = self.run_(FakeGh(), "redact-diagnostics", "--from", folder + "x", "--to", to, "--file", result)
        self.assertIn("left out: claude.json", out)
        self.assertFalse(os.path.exists(result))

    def test_a_planned_batch_that_cannot_be_read_is_a_usage_error(self):
        for data in (b"cases: [TC-MOB-001]\ncreated: 2026-02-30\n", b"cases: [TC-MOB-001] # \xe7\xe3\xff\n", b"cases: [\n"):
            path = os.path.join(self.ws, "batches", "broken.yaml")
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as f:
                f.write(data)
            with self.assertRaisesRegex(wc.UsageError, "batches/broken.yaml is not valid YAML"):
                wc.resolve_batch(self.ws, "broken")

    def test_the_workflow_uploads_only_the_redacted_copy(self):
        with open(os.path.join(CI_DIR, "mobile.yml"), encoding="utf-8") as f:
            steps = yaml.safe_load(f)["jobs"]["run"]["steps"]
        names = [x.get("name", "") for x in steps]
        redact = next(i for i, x in enumerate(steps) if "redact-diagnostics" in x.get("run", ""))
        self.assertIn("always()", steps[redact]["if"])
        self.assertIn('--file "$RUNNER_TEMP/claude.json"', steps[redact]["run"])
        self.assertLess(redact, names.index("Diagnostics"))
        self.assertNotIn(".maestro", steps[names.index("Diagnostics")]["with"]["path"])
        self.assertIn("maestro-tests", steps[names.index("Diagnostics")]["with"]["path"])

    def test_an_escaped_value_of_env_in_a_file_to_commit_is_found(self):
        self.write(self.ws, ".env", text=f"SHOP_P={ODD}\n")
        for text in (json.dumps({"x": ODD}, ensure_ascii=False), "<a>" + ODD.replace("&", "&amp;").replace("<", "&lt;") + "</a>",
                     '<a b="' + ODD.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;") + '"/>'):
            self.write(self.ws, "runs", "x.json", text=text)
            self.assertEqual(wc.leaks(self.ws, ["runs/x.json"]), ["runs/x.json: SHOP_P"], text)

    # --- the build that really runs

    def test_the_run_log_says_the_build_that_runs_when_it_is_not_the_declared_one(self):
        apk = os.path.join(self.tmp.name, "b.apk")
        make_apk(apk, package="com.demoshop.app", version_name="1.5.0", version_code=151)
        self.run_(FakeGh(), "batch", "--input", "TC-MOB-001", "--run-id", "9")
        path = os.path.join(self.ws, "runs", "batch_adhoc_r9.json")
        code, out = self.run_(FakeGh(), "build-check", "--run-log", "batch_adhoc_r9", "--apk", apk)
        self.assertEqual(code, 0, out)
        self.assertIn("warning: the APK to install is com.demoshop.app 1.5.0 (151)", out)
        with open(path, encoding="utf-8") as f:
            log = json.load(f)
        self.assertEqual(log["run"], {"environment": "test", "build": "1.5.0 (151)"})
        # results already there belong to the build they were seen on
        log["run"]["build"], log["results"] = "1.4.0 (140)", [{"tc": "TC-MOB-001", "status": "Pass", "actual_result": "ok"}]
        self.write(path, text=json.dumps(log))
        self.assertEqual(self.run_(FakeGh(), "build-check", "--run-log", "batch_adhoc_r9", "--apk", apk)[0], 0)
        with open(path, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["run"]["build"], "1.4.0 (140)")

    # --- .env, project.yaml and the pull request's body

    def test_a_secret_of_several_lines_is_refused_by_name(self):
        os.environ["QA_SECRETS_JSON"] = json.dumps({"SHOP_APP_USER": "first-half\nsecond-half"})
        code, out = self.run_(FakeGh(), "write-env")
        self.assertEqual(code, 2)
        self.assertIn("SHOP_APP_USER", out)
        self.assertNotIn("half", out)
        self.assertFalse(os.path.exists(os.path.join(self.ws, ".env")))
        os.environ["QA_SECRETS_JSON"] = json.dumps({"SHOP_APP_USER": USER_EMAIL + "\n"})     # pasted with its line end
        self.assertEqual(self.run_(FakeGh(), "write-env")[0], 0)

    def test_a_project_yaml_or_a_batch_that_is_not_yaml_is_a_usage_error(self):
        self.write(self.ws, "batches", "smoke.yaml", text="cases: [")
        code, out = self.run_(FakeGh(), "batch", "--input", "smoke", "--run-id", "9")
        self.assertEqual(code, 2, out)
        self.assertIn("smoke.yaml", out)
        self.write(self.ws, "project.yaml", text="ci: [")
        for args in (("batch", "--input", "TC-MOB-001", "--run-id", "9"), ("write-env",),
                     ("blocked", "--run-log", "batch_x", "--cases", "TC-MOB-001", "--reason", "x")):
            with self.subTest(command=args[0]):
                code, out = self.run_(FakeGh(), *args)
                self.assertEqual(code, 2, out)
                self.assertIn("project.yaml", out)

    def test_the_body_fits_githubs_limit_and_an_evidence_link_with_spaces_works(self):
        self.assertEqual(self.run_(FakeGh(), "install", "--yes")[0], 0)
        item = {"tc": "TC-MOB-001", "status": "Fail", "actual_result": "x", "evidence": ["evidence/b/shot (1) ção.png"],
                "new_defect": {"title": "Wrong total", "expected": "1", "observed": "2", "proposed": True}}
        self.write(self.ws, "runs", "batch_chat_r1.json", text=json.dumps(
            {"run": {"environment": "test", "build": "1"}, "remote": {"run_id": "1", "batch": "chat"}, "results": [item]}))
        self.write(self.ws, "runs", "batch_chat_r1.summary.md", text="ç🙂" * 60000)
        code, out = self.run_(FakeGh(), "pr-body", "--run-log", "chat_r1", "--branch", "run/chat-1")
        self.assertEqual(code, 0)
        self.assertLessEqual(len(out.encode("utf-16-le")) // 2, 65536)
        self.assertIn("[shot (1) ção.png](https://github.com/demo-shop/demo-shop-qa/blob/run/chat-1/evidence/b/"
                      "shot%20%281%29%20%C3%A7%C3%A3o.png)", out)
        self.assertIn("runs/batch_chat_r1.summary.md", out)                    # where the rest is
        self.assertIn("Review the run log `runs/batch_chat_r1.json`", out)     # the end of the template is kept


@unittest.skipIf(sys.platform == "win32", "the bash blocks of a Linux runner")
class MobileBlocks(unittest.TestCase):
    """The shell blocks of mobile.yml, run with bash and fake tools."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        with open(os.path.join(CI_DIR, "mobile.yml"), encoding="utf-8") as f:
            self.steps = yaml.safe_load(f)["jobs"]["run"]["steps"]

    def step(self, start):
        return next(x for x in self.steps if x.get("name", "").startswith(start))

    def sh(self, script, **env):
        bindir = os.path.join(self.tmp.name, "bin")
        os.makedirs(bindir, exist_ok=True)
        python = os.path.join(bindir, "python")
        if not os.path.exists(python):
            os.symlink(sys.executable, python)
        return subprocess.run(["bash", "-e", "-c", script], capture_output=True, text=True, check=False, timeout=60,
                              env={**os.environ, "PATH": bindir + os.pathsep + os.environ["PATH"],
                                   "RUNNER_TEMP": self.tmp.name, **env})

    def test_an_agent_that_failed_turns_the_job_red_and_a_limit_does_not(self):
        last = self.steps[-1]
        self.assertIn("always()", last["if"])
        self.assertIn("steps.agent.outputs.exit", last["if"])
        self.assertIn("124 = the time left ran out", self.step("Claude Code headless")["run"])
        result = os.path.join(self.tmp.name, "claude.json")
        for code, doc, ok in (("0", '{"subtype": "success"}', True), ("124", "", True), ("137", "", True),
                              ("1", '{"subtype": "error_max_turns"}', True), ("1", "", False),
                              ("1", '{"subtype": "success", "is_error": true}', False), ("127", None, False)):
            with self.subTest(code=code, doc=doc):
                if doc is None:
                    os.remove(result)
                else:
                    with open(result, "w", encoding="utf-8") as f:
                        f.write(doc)
                r = self.sh(last["run"], CODE=code)
                self.assertEqual(r.returncode == 0, ok, r.stdout + r.stderr)
                self.assertEqual("::error::" in r.stdout, not ok)

    def test_a_second_attempt_of_a_run_has_its_own_run_id(self):
        qa = os.path.join(self.tmp.name, "qa", "scripts")
        os.makedirs(qa)
        with open(os.path.join(qa, "workspace_ci.py"), "w", encoding="utf-8") as f:
            f.write("import sys\nprint(sys.argv[sys.argv.index('--run-id') + 1])\n")
        for attempt, expected in (("1", "4242"), ("2", "4242-2")):
            r = self.sh(self.step("Resolve the batch")["run"], QA=os.path.dirname(qa), WS="ws", BATCH_INPUT="x", MODE="both",
                        GITHUB_RUN_ID="4242", GITHUB_RUN_ATTEMPT=attempt)
            self.assertEqual(r.stdout.strip(), expected, r.stderr)
        self.assertIn("github.run_attempt", self.step("Diagnostics")["with"]["name"])

    def test_the_reason_of_a_blocked_login_does_not_guess_the_cause(self):
        self.assertNotIn("no link was pasted", self.step("No login")["run"])
