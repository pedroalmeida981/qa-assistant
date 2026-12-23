"""The review gate of `run_log.py add` (procedures/rules.md section 19, eval 25 of 11.12.2026): in a `flows` batch, a
case whose spec or flow is new or changed is recorded only after `runs/<batch>_review.md` names it; a Question is
always allowed; `--review-waived "<why>"` records it marked; other modes and untouched cases are not gated.

python -m unittest discover -s tests   (from the root of qa-assistant)
"""

import contextlib
import io
import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "scripts"), os.path.join(ROOT, "tests")]

import run_log as rl
import workspace_kit as kit

CASE = "TC-SHOP-001"
OTHER = "TC-SHOP-002"


class ReviewGate(unittest.TestCase):
    def setUp(self):
        self.tmp = kit.workspace()
        self.ws = self.tmp.name
        os.makedirs(os.path.join(self.ws, "e2e", "specs"))
        with open(os.path.join(self.ws, "e2e", "specs", "shop.spec.ts"), "w", encoding="utf-8") as f:
            f.write(f"test('{CASE} checkout', async () => {{ await expect(page).toHaveURL(/done/); }});\n")

    def tearDown(self):
        self.tmp.cleanup()

    def cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = rl.main([self.ws, *args])
        return rc, out.getvalue() + err.getvalue()

    def add(self, case=CASE, status="Pass", mode="flows: Playwright specs", *extra):
        return self.cli("add", "g1", case, status, "observed", "--mode", mode, *extra)

    def review(self, text):
        os.makedirs(os.path.join(self.ws, "runs"), exist_ok=True)
        with open(os.path.join(self.ws, "runs", "g1_review.md"), "w", encoding="utf-8") as f:
            f.write(text)

    def results(self):
        with open(os.path.join(self.ws, "runs", "batch_g1.json"), encoding="utf-8") as f:
            return json.load(f)["results"]

    def test_a_new_spec_without_a_review_is_refused_and_nothing_is_written(self):
        rc, out = self.add()
        self.assertNotEqual(rc, 0)
        self.assertIn("g1_review.md", out)
        self.assertIn("nothing was written", out)
        self.assertFalse(os.path.exists(os.path.join(self.ws, "runs", "batch_g1.json")))

    def test_a_review_that_names_the_case_lets_the_result_in(self):
        self.review(f"# Review\n\n{CASE}: AGREE\n")
        rc, out = self.add()
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.results()[0]["status"], "Pass")

    def test_a_review_that_names_another_case_does_not(self):
        self.review(f"{CASE}1: AGREE\n")
        rc, _ = self.add()
        self.assertNotEqual(rc, 0)

    def test_a_review_that_is_not_utf_8_names_nobody(self):
        self.review("")
        with open(os.path.join(self.ws, "runs", "g1_review.md"), "wb") as f:
            f.write(b"\xff\xfe" + CASE.encode("utf-16-le"))
        rc, out = self.add()
        self.assertEqual(rc, 1, out)
        self.assertIn("nothing was written", out)

    def test_a_question_is_always_allowed(self):
        rc, out = self.add(status="Question")
        self.assertEqual(rc, 0, out)

    def test_waived_records_the_reason_on_the_result(self):
        rc, out = self.add(CASE, "Pass", "flows: Playwright specs", "--review-waived", "no tool to start a reviewer")
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.results()[0]["review_waived"], "no tool to start a reviewer")

    def test_a_case_whose_spec_is_not_touched_is_not_gated(self):
        rc, out = self.add(OTHER)
        self.assertEqual(rc, 0, out)

    def test_other_modes_are_not_gated(self):
        rc, out = self.add(CASE, "Pass", "conversational: generated answers")
        self.assertEqual(rc, 0, out)

    def test_an_unchanged_spec_is_not_gated(self):
        import subprocess
        for cmd in (["init", "-q"], ["add", "."], ["-c", "user.name=t", "-c", "user.email=t@example.com",
                                                   "commit", "-q", "-m", "base"]):
            subprocess.run(["git", "-C", self.ws, *cmd], check=True, capture_output=True)
        rc, out = self.add()
        self.assertEqual(rc, 0, out)


if __name__ == "__main__":
    unittest.main()
