"""python -m adapters.tracker (technique-jira-xray.md sections 2.2-2.5; plan 10.1): dry run by default and --yes,
the exit codes, the record of what was sent (same content: no request; other content: exit 4; incomplete: continue),
the ID cache, the stub back-ends and the redaction of what is printed. A fake back-end over the fake transport, in
temporary Demo Shop workspaces. No network.

python -m unittest discover -s tests   (from the root of qa-assistant)
"""

import json
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "scripts"), os.path.dirname(os.path.abspath(__file__))]

from tracker_kit import (
    ENV,
    PROJECT,
    FakeJira,
    Workspace,
    readback_response,
    resolve_response,
    results,
    write_response,
)

from adapters.tracker import cli
from adapters.tracker.errors import ConfigError, InvalidInput
from adapters.tracker.record import (
    IdCache,
    SentRecord,
    read_cases,
    safe_path,
    write_cases,
)
from adapters.tracker.testing import FakeTransport

BATCH = results(("DS-1", "Pass"), ("DS-2", "Fail"), ("DS-3", "Blocked"))


class Cli(unittest.TestCase):
    def setUp(self):
        self.ws = Workspace()
        self.addCleanup(self.ws.cleanup)
        self.lines = []

    def run_cli(self, *args, responses=(), fail_at=None, backend=FakeJira):
        self.fake = FakeTransport(list(responses), fail_at=fail_at)
        self.lines = []
        code = cli.main([self.ws.path, *args], backend=backend, transport=self.fake, sleep=lambda s: None,
                        printer=self.lines.append)
        return code

    @property
    def out(self):
        return "\n".join(self.lines)

    def send_responses(self, n, differences=()):
        return [resolve_response()] + [write_response(i) for i in range(1, n + 1)] + [readback_response(differences)]

    # -- dry run and --yes ------------------------------------------------------------------------------------------

    def test_dry_run_prints_the_plan_and_writes_nothing(self):
        path = self.ws.batch("batch_20260928_01", BATCH)
        code = self.run_cli("apply", path, responses=[resolve_response()])
        self.assertEqual(code, 1)
        self.assertEqual(self.fake.writes(), [])
        self.assertIn("dry run: nothing was sent", self.out)
        self.assertIn("POST /fake/results — DS-1: PASSED", self.out)
        self.assertIn("DS-3 (Blocked): mapped to skip", self.out)
        self.assertFalse(self.ws.exists("tracker/sent/batch_20260928_01.json"))

    def test_yes_sends_records_each_write_and_reads_back(self):
        path = self.ws.batch("batch_20260928_01", BATCH)
        self.assertEqual(self.run_cli("apply", path, "--yes", "--now", "2026-09-28T12:00:00",
                                      responses=self.send_responses(2)), 0)
        self.assertEqual([r.json() for r in self.fake.writes()], [{"tc": "DS-1"}, {"tc": "DS-2"}])
        rec = self.ws.read_json("tracker/sent/batch_20260928_01.json")
        self.assertTrue(rec["complete"])
        self.assertEqual(rec["tracker"], "jira")
        self.assertEqual([(w["case"], w["id"], w["at"]) for w in rec["writes"]],
                         [("DS-1", "run-1", "2026-09-28T12:00:00"), ("DS-2", "run-2", "2026-09-28T12:00:00")])
        expected = "DS-3 (Blocked): mapped to skip in jira.results.statuses — stays only in the run log"
        self.assertEqual(rec["not_sent"], [expected])
        self.assertEqual(self.fake.left, 0)

    def test_the_same_batch_again_makes_no_request(self):
        path = self.ws.batch("batch_20260928_01", BATCH)
        self.run_cli("apply", path, "--yes", responses=self.send_responses(2))
        for extra in ((), ("--yes",)):
            with self.subTest(extra=extra):
                self.assertEqual(self.run_cli("apply", path, *extra), 0)
                self.assertEqual(self.fake.requests, [])
                self.assertIn("Already sent with the same content", self.out)

    def test_the_same_name_with_another_content_is_exit_4(self):
        path = self.ws.batch("batch_20260928_01", BATCH)
        self.run_cli("apply", path, "--yes", responses=self.send_responses(2))
        self.ws.batch("batch_20260928_01", results(("DS-1", "Fail"), ("DS-2", "Fail")))
        self.assertEqual(self.run_cli("apply", path, "--yes"), 4)
        self.assertEqual(self.fake.requests, [])
        self.assertIn("ANOTHER content", self.out)

    def test_an_interrupted_send_continues_without_duplicates(self):
        path = self.ws.batch("batch_20260928_01", BATCH)
        # request 3 (the 2nd write) has no answer: exit 3, the record keeps the 1st write
        code = self.run_cli("apply", path, "--yes", responses=self.send_responses(2), fail_at=3)
        self.assertEqual(code, 3)
        rec = self.ws.read_json("tracker/sent/batch_20260928_01.json")
        self.assertFalse(rec["complete"])
        self.assertEqual([w["case"] for w in rec["writes"]], ["DS-1"])
        # the same command again sends only what is missing
        code = self.run_cli("apply", path, "--yes", responses=[resolve_response(), write_response(2),
                                                               readback_response()])
        self.assertEqual(code, 0)
        self.assertEqual([r.json() for r in self.fake.writes()], [{"tc": "DS-2"}])
        self.assertIn("continuing an incomplete send", self.out)
        rec = self.ws.read_json("tracker/sent/batch_20260928_01.json")
        self.assertEqual(([w["case"] for w in rec["writes"]], rec["complete"]), (["DS-1", "DS-2"], True))

    def test_a_read_back_difference_is_exit_5_and_not_resent(self):
        path = self.ws.batch("batch_20260928_01", BATCH)
        code = self.run_cli("apply", path, "--yes",
                            responses=self.send_responses(2, ["DS-2: FAILED sent, PASSED read back"]))
        self.assertEqual(code, 5)
        self.assertIn("do NOT send again blindly", self.out)
        self.assertEqual(self.run_cli("apply", path, "--yes"), 0)   # complete: nothing sent again
        self.assertEqual(self.fake.requests, [])

    def test_a_conflict_while_resolving_is_exit_2_with_no_write(self):
        path = self.ws.batch("batch_20260928_01", BATCH)
        code = self.run_cli("apply", path, "--yes", responses=[{"status": 404, "json": {"errorMessages": ["x"]}}])
        self.assertEqual(code, 2)
        self.assertEqual(self.fake.writes(), [])
        self.assertIn("NOTHING SENT", self.out)

    def test_everything_not_sent_is_exit_0(self):
        path = self.ws.batch("batch_20260928_02", results(("DS-3", "Blocked"), ("DS-4", "N/A")))
        self.assertEqual(self.run_cli("apply", path, responses=[resolve_response()]), 0)
        self.assertIn("DS-4 (N/A): unmapped", self.out)
        self.assertIn("Nothing to send", self.out)

    # -- what is left when a send stops ------------------------------------------------------------------------------

    def record(self, name="batch_20260928_01"):
        return self.ws.read_json(f"tracker/sent/{name}.json")

    def test_an_error_after_a_confirmed_write_is_exit_3_partial(self):
        for status in (400, 404, 412):
            with self.subTest(status=status):
                name = f"batch_{status}"
                path = self.ws.batch(name, BATCH)
                refused = {"request": {"method": "POST", "path": "/fake/results"}, "status": status,
                           "json": {"errorMessages": ["no"]}}
                code = self.run_cli("apply", path, "--yes", responses=[resolve_response(), write_response(1), refused])
                self.assertEqual(code, 3, self.out)
                self.assertIn("PARTIAL: 1 write(s) confirmed", self.out)
                self.assertNotIn("NOTHING SENT", self.out)
                self.assertFalse(self.record(name)["complete"])
        # nothing confirmed: the documented code, and nothing was sent
        path = self.ws.batch("batch_first", BATCH)
        refused = {"request": {"method": "POST", "path": "/fake/results"}, "status": 412, "json": {}}
        self.assertEqual(self.run_cli("apply", path, "--yes", responses=[resolve_response(), refused]), 2)
        self.assertIn("NOTHING SENT", self.out)

    def test_a_read_back_that_did_not_finish_is_done_by_the_next_run(self):
        path = self.ws.batch("batch_20260928_01", BATCH)
        cut = [resolve_response(), write_response(1), write_response(2), {"status": 500}]
        self.assertEqual(self.run_cli("apply", path, "--yes", responses=cut), 3)
        self.assertEqual((self.record()["complete"], self.record()["read_back"]), (True, "pending"))
        # nothing is sent again: only the reads, and the difference is seen
        code = self.run_cli("apply", path, "--yes",
                            responses=[resolve_response(), readback_response(["DS-2: FAILED sent, PASSED read back"])])
        self.assertEqual((code, self.fake.writes()), (5, []))
        self.assertEqual(self.record()["read_back"], "differs")
        self.assertEqual((self.run_cli("apply", path, "--yes"), self.fake.requests), (0, []))

    def test_a_record_from_before_read_back_was_kept_is_already_sent(self):
        path = self.ws.batch("batch_20260928_01", BATCH)
        self.run_cli("apply", path, "--yes", responses=self.send_responses(2))
        rec = self.record()
        self.assertEqual(rec.pop("read_back"), "ok")
        self.ws.file("tracker/sent/batch_20260928_01.json", rec)
        self.assertEqual((self.run_cli("apply", path, "--yes"), self.fake.requests), (0, []))
        self.assertIn("Already sent", self.out)

    def test_an_open_record_with_nothing_left_to_send_is_closed_after_a_read_back(self):
        """The last write was confirmed and the run stopped there: --yes still has the record and the read back to do."""
        path = self.ws.batch("batch_20260928_01", BATCH)
        self.run_cli("apply", path, "--yes", responses=self.send_responses(2))
        rec = self.record()
        rec["complete"] = False
        self.ws.file("tracker/sent/batch_20260928_01.json", rec)
        self.assertEqual(self.run_cli("apply", path, responses=[resolve_response()]), 1)
        self.assertIn("--yes", self.out)
        code = self.run_cli("apply", path, "--yes", responses=[resolve_response(), readback_response(["DS-1: differs"])])
        self.assertEqual((code, self.fake.writes()), (5, []))
        self.assertTrue(self.record()["complete"])

    # -- one writer at a time -------------------------------------------------------------------------------------------

    def test_a_send_waits_for_the_other_writer_and_a_dry_run_does_not(self):
        import threading

        from common import workspace_lock
        path = self.ws.batch("batch_20260928_01", BATCH)
        held, release = threading.Event(), threading.Event()

        def other():
            with workspace_lock(self.ws.path):
                held.set()
                release.wait(20)
        t = threading.Thread(target=other)
        t.start()
        try:
            self.assertTrue(held.wait(10))
            with mock.patch.dict(os.environ, {"QA_LOCK_WAIT": "0.1"}):
                self.assertEqual(self.run_cli("apply", path, "--yes"), 3)
                self.assertEqual(self.fake.requests, [])
                self.assertIn("another process is writing this workspace", self.out)
                self.assertEqual(self.run_cli("apply", path, responses=[resolve_response()]), 1)
        finally:
            release.set()
            t.join()
        self.assertEqual(self.run_cli("apply", path, "--yes", responses=self.send_responses(2)), 0)
        self.assertFalse(self.ws.exists(".qa-assistant.lock"))

    # -- files that cannot be read ----------------------------------------------------------------------------------------

    def test_a_broken_file_of_the_workspace_is_exit_4_and_named(self):
        path = self.ws.batch("batch_20260928_01", BATCH)
        for rel, content in (("tracker/sent/batch_20260928_01.json", '{"hash": "x'),
                             ("tracker/sent/batch_20260928_01.json", "[]"),
                             ("tracker/sent/batch_20260928_01.json", '{"writes": ["x"]}')):
            with self.subTest(rel=rel, content=content):
                self.ws.file(rel, content)
                self.assertEqual(self.run_cli("apply", path, "--yes"), 4)
                self.assertIn("batch_20260928_01.json", self.out)
                self.assertEqual(self.fake.requests, [])
        for content in ("tracker: [", "- a list", "tracker: jira\n\tx: 1\n"):
            with self.subTest(project=content):
                self.ws.file("project.yaml", content)
                self.assertEqual(self.run_cli("check"), 4)
                self.assertIn("project.yaml", self.out)

    def test_a_value_of_the_wrong_type_is_a_problem_of_the_batch(self):
        items = results(("DS-1", "Pass"), ("DS-2", "Pass"))
        items[0]["status"] = ["Pass"]
        items[1].update(bug="DS-50", bug_status={"a": 1}, new_defect={
            "title": "t", "expected": "e", "observed": "o", "priority": {"a": 1}})
        path = self.ws.batch("typed", items, run={"environment": ["test"], "build": "1"})
        self.assertEqual(self.run_cli("apply", path), 4)
        for part in ("status ['Pass']", "run.environment ['test']", "bug_status {'a': 1}", "priority of the new_defect"):
            self.assertIn(part, self.out)

    # -- exit 4 before any request ------------------------------------------------------------------------------

    def test_question_and_invalid_batches_make_no_request(self):
        for name, items in (("q", results(("DS-1", "Question"))), ("typo", results(("DS-1", "Passed"))),
                            ("empty", [])):
            with self.subTest(batch=name):
                self.assertEqual(self.run_cli("apply", self.ws.batch(name, items)), 4)
                self.assertEqual(self.fake.requests, [])
                self.assertIn("nothing resolved nor sent", self.out)

    def test_a_proposed_bug_is_never_sent(self):
        # plan 11.6 (methodology 9.4): a remote run proposes; only the user's edit in the pull request approves
        new = {"title": "Expired coupon accepted", "expected": "refused", "observed": "accepted"}
        for proposed, code in ((True, 4), ("yes", 4), (False, 1)):
            with self.subTest(proposed=proposed):
                items = results(("DS-1", "Fail"))
                items[0]["new_defect"] = {**new, "proposed": proposed}
                got = self.run_cli("apply", self.ws.batch(f"p_{proposed}", items), responses=[resolve_response()])
                self.assertEqual(got, code, self.out)
                if code == 4:
                    self.assertIn('still a proposal ("proposed")', self.out)
                    self.assertEqual(self.fake.requests, [])

    def test_a_missing_credential_is_exit_4_after_the_input_is_checked(self):
        self.ws.env({k: v for k, v in ENV.items() if k != "DS_JIRA_TOKEN"})
        self.assertEqual(self.run_cli("apply", self.ws.batch("b", BATCH)), 4)
        self.assertIn("DS_JIRA_TOKEN", self.out)
        self.assertEqual(self.fake.requests, [])
        self.assertEqual(self.run_cli("check"), 4)

    def test_an_invalid_configuration_is_exit_4(self):
        self.ws.project({**PROJECT, "jira": {**PROJECT["jira"], "site": "http://demo-shop.atlassian.net"}})
        self.assertEqual(self.run_cli("check"), 4)
        self.assertIn("jira.site", self.out)

    def test_both_back_ends_are_built_and_a_stub_says_which_task_builds_it(self):
        # jira (plan 10.2) and azure-devops (plan 10.3) are the real back-ends; a back-end marked not implemented is
        # still refused with exit 4, after the configuration and the input were checked
        from adapters.azure_devops import AzureDevOpsAdapter
        from adapters.jira import JiraAdapter
        self.assertIs(cli.backend_class("jira"), JiraAdapter)
        self.assertIs(cli.backend_class("azure-devops"), AzureDevOpsAdapter)

        class Stub(FakeJira):
            implemented = False
        with mock.patch.dict(cli.BACKENDS, {"jira": (__name__, "Stub")}),                 mock.patch.object(sys.modules[__name__], "Stub", Stub, create=True):
            self.assertEqual(self.run_cli("apply", self.ws.batch("b", BATCH), backend=None), 4)
        self.assertIn("not implemented yet (plan 10.2)", self.out)
        self.assertEqual(self.fake.requests, [])

    def test_a_direction_the_back_end_lacks_is_exit_4(self):
        path = self.ws.file("draft.json", {"title": "Expired coupon accepted", "observed": "accepted"})
        self.assertEqual(self.run_cli("bug-search", path), 4)
        self.assertIn("bug-search is not implemented yet (plan 10.2)", self.out)
        self.assertEqual(self.run_cli("bug-search", self.ws.file("bad.json", {"area": "Checkout"})), 4)
        self.assertIn("at least 'observed' or 'title'", self.out)

    def test_export_cases_validates_before_the_back_end(self):
        bad = self.ws.file("new_cases.json", {"cases": [{"id": "TC-1", "title": "Coupon"}]})
        self.assertEqual(self.run_cli("export-cases", bad), 4)
        good = self.ws.file("new_cases2.json", {"cases": [{"id": "NEW-1", "title": "Coupon"}]})
        self.assertEqual(self.run_cli("export-cases", good), 4)
        self.assertIn("export-cases is not implemented yet", self.out)

    # -- output, recording -------------------------------------------------------------------------------------

    def test_nothing_printed_has_a_credential(self):
        class Leaky(FakeJira):
            leak = True
        path = self.ws.batch("batch_20260928_01", BATCH)
        self.assertEqual(self.run_cli("apply", path, responses=[resolve_response()], backend=Leaky), 1)
        self.assertIn("«DS_JIRA_TOKEN»", self.out)
        for value in ENV.values():
            self.assertNotIn(value, self.out)

    def test_record_saves_redacted_exchanges(self):
        self.assertEqual(self.run_cli("check", "--record", responses=[{"json": {"accountId": "a1"}}]), 0)
        folder = os.path.join(self.ws.path, "tracker", "recordings")
        (run,) = os.listdir(folder)
        with open(os.path.join(folder, run, "0001.json"), encoding="utf-8") as f:
            text = f.read()
        self.assertIn("/rest/api/3/myself", text)
        for value in ENV.values():
            self.assertNotIn(value, text)


class Records(unittest.TestCase):
    def setUp(self):
        self.ws = Workspace()
        self.addCleanup(self.ws.cleanup)

    def test_states(self):
        r = SentRecord(self.ws.path, "batch_1", "h1", "jira")
        self.assertEqual(r.state(), "new")
        r.add("bug", "DS-2", key="DS-200")
        r2 = SentRecord(self.ws.path, "batch_1", "h1", "jira")
        self.assertEqual((r2.state(), r2.find("bug", "DS-2")[0]["key"]), ("incomplete", "DS-200"))
        r2.finish()
        self.assertEqual(SentRecord(self.ws.path, "batch_1", "h1", "jira").state(), "complete")
        with self.assertRaises(InvalidInput):
            SentRecord(self.ws.path, "batch_1", "h2", "jira").state()
        with self.assertRaises(InvalidInput):
            SentRecord(self.ws.path, "batch_1", "h1", "azure-devops").state()
        with self.assertRaises(InvalidInput):
            SentRecord(self.ws.path, "../history/x", "h1", "jira")

    def test_never_under_history(self):
        self.assertTrue(safe_path(self.ws.path, "sent", "b.json").endswith(os.path.join("tracker", "sent", "b.json")))
        link = os.path.join(self.ws.path, "tracker")
        os.makedirs(os.path.join(self.ws.path, "history"))
        try:
            os.symlink(os.path.join(self.ws.path, "history"), link, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("symbolic links not available here")
        with self.assertRaises(ConfigError):
            safe_path(self.ws.path, "sent", "b.json")

    def test_the_id_cache_and_the_cases(self):
        ids = IdCache(self.ws.path, "jira")
        ids.set("TC-SHOP-001", key="DS-123", id="10123")
        ids.save()
        self.assertEqual(IdCache(self.ws.path, "jira").get("TC-SHOP-001"), {"key": "DS-123", "id": "10123"})
        with self.assertRaises(ConfigError):
            IdCache(self.ws.path, "azure-devops")
        write_cases(self.ws.path, "jira", [{"id": "DS-123", "title": "Expired coupon refused"}],
                    [{"case": "DS-123", "flag": "no steps"}])
        doc = read_cases(self.ws.path)
        self.assertEqual((doc["cases"][0]["id"], doc["flags"][0]["flag"]), ("DS-123", "no steps"))

    def test_a_broken_cache_names_the_file(self):
        for name, content in (("ids.yaml", "cases: ["), ("ids.yaml", "- a"), ("ids.yaml", "cases: [1]"),
                              ("ids.yaml", "cases: {TC-1: 5}"), ("cases.json", "{"), ("cases.json", "[]")):
            with self.subTest(name=name, content=content):
                self.ws.file(f"tracker/{name}", content)
                with self.assertRaises(ConfigError) as e:
                    IdCache(self.ws.path, "jira") if name == "ids.yaml" else read_cases(self.ws.path)
                self.assertIn(name, str(e.exception))
                self.assertIn("import-cases", str(e.exception))
        for content in ("", "cases:\n", "tracker: jira\ncases: {TC-1: }\n"):    # an empty one is only empty
            self.ws.file("tracker/ids.yaml", content)
            IdCache(self.ws.path, "jira")

    def test_the_record_is_redacted(self):
        from adapters.tracker.http import SecretRedactor
        r = SentRecord(self.ws.path, "b", "h", "jira", SecretRedactor({"DS_JIRA_TOKEN": "fictional-value-111"}))
        r.add("comment", "DS-1", text="saw fictional-value-111 in the page")
        with open(r.path, encoding="utf-8") as f:
            text = f.read()
        self.assertNotIn("fictional-value-111", text)
        self.assertEqual(json.loads(text)["writes"][0]["text"], "saw «DS_JIRA_TOKEN» in the page")


if __name__ == "__main__":
    unittest.main()
