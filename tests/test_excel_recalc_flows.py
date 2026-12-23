"""The Excel write paths with the real recalculation (LibreOffice), through the commands the skills call.

Moved here from the tests of the retired local interface (plan phase 16): what they protected was shared logic, not the
interface. Approved cases are added through `adapters.excel.add_cases` (a dry run, then the write, then refused as
a repeat), and a batch is applied through `adapters.excel.apply` (a dry run with a preview token, a stale token refused, the
write with `--expect`, a second apply refused) with the workbook recalculated, on the fixture workbook of the Excel golden
(fictional Demo Shop). Skipped without LibreOffice, so the CI runs it in the `golden` job.

python -m unittest tests.test_excel_recalc_flows   (from the root of qa-assistant)
"""

import contextlib
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import unittest
from unittest import mock

import openpyxl

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "scripts"), os.path.join(ROOT, "tests")]

import workspace_kit as kit

from adapters.excel import ExcelAdapter, recalc
from adapters.excel import apply as ap
from adapters.excel import reconcile as rec
from adapters.excel.recalc import find_soffice

NEW = {"cases": [{"id": "TC-SHOP-005", "title": "Pay with an expired card", "expected": "The payment is refused",
                  "role": "customer", "steps": [{"action": "Add an item", "data": None, "expected": None},
                                                {"action": "Pay", "data": None, "expected": None}]}]}


def soffice() -> bool:
    try:
        return bool(find_soffice())
    except FileNotFoundError:
        return False


def sha(path: str) -> str:
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


TOKEN = re.compile(r"\b(v[12]-[0-9a-f]{16})\b")


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = kit.workspace()
        self.addCleanup(self.tmp.cleanup)
        self.ws = self.tmp.name
        self.book = os.path.join(self.ws, kit.EXCEL["file"])

    def run_(self, *args):
        return subprocess.run([sys.executable, *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
                              check=False)


@unittest.skipUnless(soffice(), "needs LibreOffice (the workbook's recalculation)")
class RecalculatedWrites(Fixture):
    def test_approved_cases_are_added_once_through_the_adapter(self):
        path = os.path.join(self.ws, "cases_new.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(NEW, f)
        before = sha(self.book)
        dry = self.run_("-m", "adapters.excel.add_cases", self.ws, path, "--dry-run")
        self.assertEqual(dry.returncode, 0, dry.stdout + dry.stderr)
        self.assertEqual(sha(self.book), before)                                  # a dry run writes nothing
        refused = self.run_("-m", "adapters.excel.add_cases", self.ws, path)    # no token: nothing is written
        self.assertEqual(refused.returncode, 4, refused.stdout + refused.stderr)
        self.assertEqual(sha(self.book), before)
        token = TOKEN.findall(dry.stdout)[-1]
        done = self.run_("-m", "adapters.excel.add_cases", self.ws, path, "--expect", token)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        ad = ExcelAdapter.from_project(self.ws)
        ad.load()
        self.assertEqual(ad.case_rows()["Shop"][-1]["ID"], "TC-SHOP-005")
        again = self.run_("-m", "adapters.excel.add_cases", self.ws, path, "--expect", token)   # the same file again
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)                     # changes nothing
        ad = ExcelAdapter.from_project(self.ws)
        ad.load()
        self.assertEqual([r["ID"] for r in ad.case_rows()["Shop"]].count("TC-SHOP-005"), 1)

    def test_a_batch_is_applied_with_the_preview_token_and_only_once(self):
        def add(*args):
            r = self.run_("scripts/run_log.py", self.ws, "add", "b1", *args)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

        add("TC-SHOP-001", "Pass", "ok", "--environment", "test", "--build", "1.0")
        add("TC-SHOP-002", "Pass", "ok")
        defect = os.path.join(self.ws, "defect.json")
        with open(defect, "w", encoding="utf-8") as f:
            json.dump({"title": "Coupon ignored", "area": "Checkout", "priority": "P3", "severity": "Low",
                       "related_tc": "TC-SHOP-003",
                       "description": "Expected: a discount. Observed: none."}, f)
        add("TC-SHOP-003", "Fail", "no discount", "--new-defect", defect)
        batch = os.path.join("runs", "batch_b1.json")
        before = sha(self.book)
        preview = self.run_("-m", "adapters.excel.apply", self.ws, batch, "--dry-run", "--detail")
        self.assertEqual(preview.returncode, 0, preview.stdout + preview.stderr)
        self.assertEqual(sha(self.book), before)
        token = next(line.split()[2] for line in preview.stdout.splitlines() if line.startswith("Preview token:"))
        stale = self.run_("-m", "adapters.excel.apply", self.ws, batch, "--expect", "0" * 16)
        self.assertNotEqual(stale.returncode, 0)                                  # a stale or unknown preview
        self.assertEqual(sha(self.book), before)
        done = self.run_("-m", "adapters.excel.apply", self.ws, batch, "--expect", token)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        ad = ExcelAdapter.from_project(self.ws)
        ad.load()
        status = ad.cfg["cases"]["columns"]["status"]
        by_id = {r["ID"]: r[status] for r in ad.case_rows()["Shop"]}
        self.assertEqual((by_id["TC-SHOP-001"], by_id["TC-SHOP-002"], by_id["TC-SHOP-003"]), ("Pass", "Pass", "Fail"))
        written = sha(self.book)
        again = self.run_("-m", "adapters.excel.apply", self.ws, batch)             # again without a token: refused
        self.assertEqual(again.returncode, 4, again.stdout + again.stderr)
        self.assertEqual(sha(self.book), written)
        repeat = self.run_("-m", "adapters.excel.apply", self.ws, batch, "--dry-run", "--detail")
        self.assertIn("already applied", repeat.stdout)
        again = self.run_("-m", "adapters.excel.apply", self.ws, batch, "--expect", TOKEN.findall(repeat.stdout)[-1])
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)                 # the same batch: no effect
        self.assertEqual(sha(self.book), written)


@unittest.skipUnless(soffice(), "needs LibreOffice (the workbook's recalculation)")
class CalculatedValues(Fixture):
    """The calculated values of the workbook after a write that failed, a repeat and a reconcile (audit of 23.12.2026)."""

    def batch(self):
        path = os.path.join(self.ws, "runs", "batch_a.json")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"run": {"environment": "test", "build": "1.0"}, "results": [
                {"tc": "TC-SHOP-001", "status": "Fail", "actual_result": "= 3 items, expected 4",
                 "ts": "2026-11-08T19:20:00"}]}, f)
        return "runs/batch_a.json"

    def main(self, module, *args):
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(out):
            return module.main([self.ws, *args]), out.getvalue()

    def value(self, sheet, where):
        return openpyxl.load_workbook(self.book, data_only=True)[sheet][where].value

    def contents(self):
        """{cell: (type, value)} with content. LibreOffice may write a formula with other quotes around a sheet name
        (Shop!A2, 'Shop'!A2): the same formula, so formulas are compared without quotes and spaces."""
        return {(ws.title, c.coordinate): (c.data_type, re.sub(r"[' ]", "", c.value) if c.data_type == "f" else c.value)
                for ws in openpyxl.load_workbook(self.book) for row in ws.iter_rows() for c in row if c.value is not None}

    def test_a_repeat_after_a_failed_recalculation_recalculates_and_applies_nothing_twice(self):
        batch = self.batch()
        token = TOKEN.findall(self.main(ap, batch, "--dry-run")[1])[-1]
        with mock.patch.object(recalc, "_recalc_libreoffice", side_effect=RuntimeError("no LibreOffice")):
            code, out = self.main(ap, batch, "--expect", token)
        self.assertEqual(code, 3, out)
        self.assertIsNone(self.value("Summary", "B2"))
        code, out = self.main(ap, batch, "--dry-run")
        self.assertEqual(code, 0, out)
        self.assertIn("only recalculates them", out)
        code, out = self.main(ap, batch, "--expect", TOKEN.findall(out)[-1])
        self.assertEqual(code, 0, out)
        self.assertEqual(self.value("Summary", "B2"), 4)
        self.assertEqual(self.value("Shop", "D2"), "= 3 items, expected 4")
        ad = ExcelAdapter.from_project(self.ws)
        ad.load()
        self.assertEqual(len(ad.applied_batches()), 1)

    def test_a_reconcile_leaves_the_calculated_values(self):
        batch = self.batch()
        self.main(ap, batch, "--expect", TOKEN.findall(self.main(ap, batch, "--dry-run")[1])[-1])
        ad = ExcelAdapter.from_project(self.ws)
        ad.load()
        ctl = ad.wb["_qa_batches"]
        keys = [c.value for c in ctl[1]].index("result_keys") + 1
        ctl.cell(2, keys).value = None
        ad.save()
        os.rename(os.path.join(self.ws, batch), os.path.join(self.ws, "restored.json"))
        code, out = self.main(rec, "batch_a", "--from", "restored.json", "--dry-run")
        self.assertEqual(code, 0, out)
        before = self.contents()
        code, out = self.main(rec, "batch_a", "--from", "restored.json", "--expect", TOKEN.findall(out)[-1])
        self.assertEqual(code, 0, out)
        self.assertEqual(self.value("Summary", "B2"), 4)
        after = self.contents()
        self.assertEqual([k for k in sorted(set(before) | set(after)) if before.get(k) != after.get(k)],
                         [("_qa_batches", ctl.cell(2, keys).coordinate)])        # nothing else changed its meaning


if __name__ == "__main__":
    unittest.main()
