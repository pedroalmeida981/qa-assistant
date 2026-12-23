"""Batch validation in the Excel adapter (technique-excel.md section 4).

python -m unittest discover -s tests   (from the root of qa-assistant)
Does not need LibreOffice: never recalculates.
"""

import copy
import json
import os
import sys
import tempfile
import unittest

import openpyxl
import yaml
from openpyxl.styles import Font
from openpyxl.worksheet.formula import ArrayFormula
from openpyxl.worksheet.table import Table

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "tests", "golden")]

from build_fixture import build

from adapters.excel import ExcelAdapter, InvalidBatch, load_batch
from adapters.excel.base import ConfigError, batch_hash

with open(os.path.join(ROOT, "adapters", "excel", "example.yaml"), encoding="utf-8") as _f:
    CFG = yaml.safe_load(_f)


def item(tc="TC-SHOP-001", status="Pass", **extra):
    return {"tc": tc, "status": status, "actual_result": "obs", "new_defect": None, **extra}


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        build(os.path.join(self.tmp.name, CFG["file"]))
        self.ad = ExcelAdapter.from_dict(copy.deepcopy(CFG), base_dir=self.tmp.name)
        self.ad.load()

    def tearDown(self):
        self.tmp.cleanup()

    def refused(self, batch, fragment):
        """The batch is refused, with `fragment` in the message, and the workbook stays the same."""
        before = self.ad.progress_summary()
        with self.assertRaises(InvalidBatch) as cm:
            self.ad.apply_batch(batch)
        self.assertIn(fragment, str(cm.exception))
        self.assertEqual(self.ad.progress_summary(), before)
        self.assertEqual(self.ad.applied_batches(), [])


class ValidateBatch(Fixture):
    def test_valid_batch(self):
        self.assertEqual(self.ad.validate_batch([item(), item("TC-ACCOUNT-001", "Fail")]), [])

    def test_empty(self):
        self.refused([], "empty batch")

    def test_status_outside_the_vocabulary(self):
        self.refused([item(status="Passed")], "status 'Passed'")

    def test_a_proposed_defect_is_never_applied(self):
        # plan 11.6 (methodology 9.4): the user approves a remote run's bug by removing "proposed" in the PR
        new = {"title": "Coupon accepted", "severity": "High", "priority": "P2"}
        self.refused([item(status="Fail", new_defect={**new, "proposed": True})], 'still a proposal ("proposed")')
        self.assertEqual(self.ad.validate_batch([item(status="Fail", new_defect={**new, "proposed": False})]), [])

    def test_a_question_must_be_resolved(self):
        self.refused([item(status="Question")], "resolve the Question")

    def test_without_status(self):
        self.refused([{"tc": "TC-SHOP-001"}], "'status' is missing")

    def test_case_does_not_exist(self):
        self.refused([item("TC-NONE-999")], "the case does not exist")

    def test_repeated_case(self):
        self.refused([item(), item(status="Fail")], "case repeated")

    def test_bug_does_not_exist(self):
        self.refused([item(status="Fail", bug="BUG-999")], "bug 'BUG-999'")

    def test_priority_outside_the_list(self):
        self.refused([item(status="Fail", new_defect={"title": "t", "priority": "P9"})], "priority")

    def test_invalid_status_does_not_write_the_valid_items(self):
        self.refused([item("TC-SHOP-003", "Pass"), item(status="xx")], "status 'xx'")

    def test_an_existing_bug_adds_a_note(self):
        r = self.ad.apply_batch([item("TC-SHOP-004", "Fail", bug="BUG-1")], label="[t]")
        self.assertEqual(r["new_defects"], [])
        row = next(x for x in self.ad.case_rows()["Shop"] if x["ID"] == "TC-SHOP-004")
        self.assertEqual(row["Status"], "Fail")
        notes = row["Notes"]
        self.assertTrue(str(notes).endswith("[t] Linked defect: BUG-1."), notes)

    def test_extra_keys_are_ignored(self):
        self.assertEqual(self.ad.validate_batch([item(ts="2026-09-24T10:00:00", note="x")]), [])


class BatchEditedAfterBeingApplied(unittest.TestCase):
    """technique-excel.md section 5: the hash only recognises equal content; the batch_id
    prevents a batch edited after being applied from duplicating notes and defects."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        build(os.path.join(self.tmp.name, CFG["file"]))
        self.ad = ExcelAdapter.from_dict(copy.deepcopy(CFG), base_dir=self.tmp.name)
        self.ad.load()
        self.batch = [item("TC-ACCOUNT-001", "Fail", new_defect={"title": "Failure", "priority": "P1"})]

    def tearDown(self):
        self.tmp.cleanup()

    def defects(self):
        return [v for _, v in self.ad._defect_rows()[2]]

    def test_an_edited_batch_with_the_same_id_is_refused(self):
        self.assertEqual(self.ad.apply_batch(self.batch, batch_id="batch_01")["new_defects"], ["BUG-4"])
        before = self.defects()
        edited = copy.deepcopy(self.batch)
        edited[0]["actual_result"] = "typo fixed"
        with self.assertRaises(InvalidBatch) as cm:
            self.ad.apply_batch(edited, batch_id="batch_01")
        self.assertIn("DIFFERENT content", str(cm.exception))
        self.assertEqual(self.defects(), before)
        self.assertEqual(len(self.ad.applied_batches()), 1)

    def test_same_content_with_another_id_changes_nothing(self):
        self.ad.apply_batch(self.batch, batch_id="batch_01")
        r = self.ad.apply_batch(copy.deepcopy(self.batch), batch_id="copy")
        self.assertFalse(r["applied"])
        self.assertEqual(self.defects(), ["BUG-1", "BUG-2", "BUG-3", "BUG-4"])

    def test_a_correction_batch_with_another_id_is_accepted(self):
        first = [{**self.batch[0], "ts": "2026-11-07T10:00:00"}]
        self.ad.apply_batch(first, batch_id="batch_01")
        # a correction is a later execution (its own time of execution); without a time it would be ambiguous (plan Q1)
        correction = [item("TC-ACCOUNT-001", "Fail", actual_result="typo fixed", bug="BUG-4", ts="2026-11-07T11:00:00")]
        r = self.ad.apply_batch(correction, batch_id="batch_01_correction")
        self.assertTrue(r["applied"])
        self.assertEqual(r["new_defects"], [])

    def test_an_old_control_sheet_gets_batch_id(self):
        ws = self.ad.wb.create_sheet(CFG["batch_control"]["sheet"])
        ws.append(["hash", "applied_at", "label", "items", "new_defects"])
        ws.append(["abc", "2026-09-01T10:00:00", "[old]", 1, ""])
        # an old row with no batch id has no run log to rebuild its results from: it is UNVERIFIABLE and the apply is
        # blocked (plan Q1, 10.11.2026); the control sheet is still extended with the new columns when it is written
        with self.assertRaises(InvalidBatch) as ctx:
            self.ad.apply_batch(self.batch, batch_id="batch_01")
        self.assertIn("(no batch id) applied at 2026-09-01T10:00:00", str(ctx.exception.args[0]))
        self.ad._control_ws(create=True)
        self.assertEqual(ws.cell(1, 6).value, "batch_id")
        self.assertEqual([x.get("batch_id") for x in self.ad.applied_batches()], [None])

    def test_a_control_sheet_from_before_the_translation_is_read_and_extended(self):
        # headers written by the adapter before plan 8.11: workbook data, never rewritten
        ws = self.ad.wb.create_sheet(CFG["batch_control"]["sheet"])
        ws.append(["hash", "aplicado_em", "etiqueta", "itens", "defeitos_novos", "lote_id"])
        ws.append([batch_hash([]), "2026-09-01T10:00:00", "[old]", 1, "", "lote_01"])      # the hash of the (empty) run log below
        os.makedirs(os.path.join(self.tmp.name, "runs"))
        with open(os.path.join(self.tmp.name, "runs", "lote_01.json"), "w", encoding="utf-8") as f:
            json.dump({"results": []}, f)               # the run log the old row is rebuilt from
        self.assertEqual(self.ad.applied_batches()[0]["applied_at"], "2026-09-01T10:00:00")
        with self.assertRaises(InvalidBatch):                      # same id, other content
            self.ad.apply_batch(self.batch, batch_id="lote_01")
        self.ad.apply_batch(self.batch, batch_id="batch_02")
        self.assertEqual([c.value for c in ws[1]], ["hash", "aplicado_em", "etiqueta", "itens", "defeitos_novos",
                                                     "lote_id", "result_keys"])      # the old headers stay, the new column is added
        self.assertEqual([x["batch_id"] for x in self.ad.applied_batches()], ["lote_01", "batch_02"])

    def test_the_identity_of_a_converted_batch_is_its_original_hash(self):
        r = self.ad.apply_batch(self.batch, batch_id="lote_01", identity="hash-of-the-original")
        self.assertTrue(r["applied"])
        self.assertEqual(self.ad.applied_batches()[0]["hash"], "hash-of-the-original")
        again = self.ad.apply_batch(self.batch, batch_id="lote_01", identity="hash-of-the-original")
        self.assertFalse(again["applied"])


class ReadBatch(unittest.TestCase):
    def write(self, content, encoding="utf-8"):
        fd, path = tempfile.mkstemp(suffix=".json")
        os.close(fd)
        self.addCleanup(os.remove, path)
        with open(path, "w", encoding=encoding) as f:
            f.write(content)
        return path

    def test_accepts_a_bom(self):
        path = self.write(json.dumps({"results": [item()]}), encoding="utf-8-sig")
        self.assertEqual(load_batch(path)[0]["tc"], "TC-SHOP-001")

    def test_wrong_format_has_a_clear_message(self):
        path = self.write('{"case": "X", "result": "Fail"}')
        with self.assertRaises(InvalidBatch) as cm:
            load_batch(path)
        self.assertIn('"results"', str(cm.exception))

    def test_a_batch_from_before_the_translation_says_how_to_convert_it(self):
        path = self.write(json.dumps({"resultados": [{"tc": "TC-SHOP-001", "estado": "Pass"}]}))
        with self.assertRaises(InvalidBatch) as cm:
            load_batch(path)
        self.assertIn("migrate_workspace.py", str(cm.exception))


class Sheets(Fixture):
    """What a batch writes in the sheets of a workbook as people keep it (audit of 23.12.2026)."""

    def setUp(self):
        super().setUp()
        self.path = os.path.join(self.tmp.name, CFG["file"])

    def reload(self, change=None):
        if change:
            wb = openpyxl.load_workbook(self.path)
            change(wb)
            wb.save(self.path)
        self.ad.load()

    def cell(self, sheet, where):
        return self.ad.wb[sheet][where]

    def test_a_text_that_begins_like_a_formula_or_an_error_stays_text(self):
        new = {"title": "=IMPORTXML(1)", "description": "#N/A", "priority": "P1"}
        self.ad.apply_batch([item(status="Fail", actual_result="= 3 items shown, expected 4", new_defect=new),
                             item("TC-SHOP-002", actual_result="#N/A"), item("TC-ADMIN-001", actual_result="=1+1")])
        self.ad.regenerate_active_defects()
        self.ad.save()
        self.ad.load()
        for sheet, where, text in (("Shop", "D2", "= 3 items shown, expected 4"), ("Shop", "D3", "#N/A"),
                                   ("Defects", "B5", "=IMPORTXML(1)"), ("Defects", "C5", "#N/A")):
            cell = self.cell(sheet, where)
            self.assertEqual((cell.value, cell.data_type), (text, "s"), where)
        view = [c for row in self.ad.wb["Open Defects"].iter_rows(min_row=4) for c in row if c.value == "=IMPORTXML(1)"]
        self.assertEqual([c.data_type for c in view], ["s"])

    def test_a_number_or_a_date_keeps_its_type(self):
        self.ad.apply_batch([item(actual_result=3)])
        self.assertEqual((self.cell("Shop", "D2").value, self.cell("Shop", "D2").data_type), (3, "n"))

    def test_a_text_longer_than_a_cell_is_refused_and_names_the_length(self):
        self.refused([item(actual_result="x" * 40000)], "40000 characters")
        self.refused([item(actual_result="\U0001F600" * 16384)], "32768 characters")     # Excel counts UTF-16 units
        self.assertEqual(self.ad.validate_batch([item(actual_result="x" * 32767)]), [])

    def test_notes_that_would_no_longer_fit_are_refused_and_name_the_cell(self):
        self.reload(lambda wb: wb["Shop"].__setitem__("E2", "n" * 32760))
        self.refused([item(status="Fail", new_defect={"title": "t", "priority": "P1"})], "'Shop'!E2")

    def test_values_a_cell_cannot_hold_are_refused(self):
        self.refused([item(actual_result="\x1b[31mred")], "control character (U+001B")
        self.refused([item(actual_result=["a"])], "'actual_result' is a list")
        self.refused([item(actual_result=float("nan"))], "is nan")
        self.refused([item(status="Fail", new_defect={"title": {"a": 1}, "priority": "P1"})], "new_defect.title is a dict")

    def test_a_merged_result_cell_is_refused(self):
        self.reload(lambda wb: wb["Shop"].merge_cells("D2:D3"))
        self.refused([item("TC-SHOP-002")], "'Shop'!D3 is inside a merged range")

    def test_the_row_of_a_new_defect_must_be_empty(self):
        defect = [item(status="Fail", new_defect={"title": "t", "priority": "P1"})]
        self.reload(lambda wb: wb["Defects"].__setitem__("B5", "LEGEND: agreed with the client"))
        self.refused(defect, "'Defects' row 5 is not empty (B5: 'LEGEND")

        def formatted(wb):
            wb["Defects"]["B5"] = None
            wb["Defects"]["B5"].font = Font(bold=True)
            wb["Defects"]["G5"] = "New"             # the initial status, filled in beforehand
        self.reload(formatted)
        self.assertEqual(self.ad.apply_batch(defect)["new_defects"], ["BUG-4"])

    def test_a_column_prepared_for_the_rows_to_come_is_empty(self):
        def array(ws, r):
            ws[f"K{r}"] = ArrayFormula(f"K{r}", f"=SUM(A{r}:B{r})")
        fills = {"unticked": lambda ws, r: ws.__setitem__(f"K{r}", False), "blank": lambda ws, r: ws.__setitem__(f"K{r}", " "),
                 "numbered": lambda ws, r: ws.__setitem__(f"K{r}", r - 1), "same": lambda ws, r: ws.__setitem__(f"K{r}", "Medium"),
                 "formula": lambda ws, r: ws.__setitem__(f"K{r}", f"=A{r}&1" if r != 4 else "by hand"), "array": array}
        for name, fill in fills.items():
            for last in (5, 12):            # the prepared rows end right here, or go on
                if name == "formula" and last == 5:
                    continue                # one formula alone, under a cell written by hand: nothing says what it is
                with self.subTest(name, last=last):
                    self.tearDown()
                    self.setUp()
                    self.reload(lambda wb, fill=fill, last=last: (wb["Defects"].__setitem__("K1", "Extra"),
                                                                  [fill(wb["Defects"], r) for r in range(2, last + 1)]))
                    done = self.ad.apply_batch([item(status="Fail", new_defect={"title": "t", "priority": "P1"})])
                    self.assertEqual(done["new_defects"], ["BUG-4"])

    def test_a_total_under_the_register_is_still_refused(self):
        def total(wb):
            wb["Defects"]["K5"] = "=COUNTA(A2:A4)"
        self.reload(total)
        self.refused([item(status="Fail", new_defect={"title": "t", "priority": "P1"})], "'Defects' row 5 is not empty (K5")

    def test_a_repeated_header_is_refused_only_when_the_configuration_uses_it(self):
        self.reload(lambda wb: (wb["Shop"].__setitem__("H1", "Comment"), wb["Shop"].__setitem__("I1", "Comment")))
        with self.assertRaises(ConfigError) as cm:
            self.reload(lambda wb: wb["Shop"].__setitem__("J1", "Status"))
        self.assertIn("'Shop': the header 'Status' appears 2 times", str(cm.exception))

    def test_a_formula_column_of_the_defects_is_a_reference_in_the_view(self):
        def change(wb):
            ws = wb["Defects"]
            ws["K1"] = "Age"
            for r in range(2, 5):
                ws[f"K{r}"] = f'=A{r}&"-age"'
            wb["Open Defects"]["H3"] = "Age"
        self.reload(change)
        self.ad.regenerate_active_defects()
        ws = self.ad.wb["Open Defects"]
        rows = {ws.cell(r, 1).value: ws.cell(r, 8).value for r in range(4, ws.max_row + 1)}
        self.assertEqual(rows, {"BUG-1": "='Defects'!K2", "BUG-3": "='Defects'!K4"})

    def test_the_view_keeps_its_style_after_a_time_with_no_open_defect(self):
        status = {r: self.cell("Defects", f"G{r}").value for r in range(2, 5)}
        for r in status:
            self.cell("Defects", f"G{r}").value = "Resolved"
        self.ad.regenerate_active_defects()
        for r, value in status.items():
            self.cell("Defects", f"G{r}").value = value
        self.ad.regenerate_active_defects()
        self.assertTrue(self.cell("Open Defects", "A4").font.bold)
        self.assertTrue(self.cell("Open Defects", "A5").font.bold)

    def test_a_merged_range_in_the_rows_of_the_view_does_not_hide_a_value(self):
        self.reload(lambda wb: wb["Open Defects"].merge_cells("A5:B5"))
        self.ad.regenerate_active_defects()
        self.assertEqual(self.ad.wb["Open Defects"].merged_cells.ranges, set())
        self.assertIsNotNone(self.cell("Open Defects", "B5").value)

    def test_an_excel_table_grows_with_the_new_defect(self):
        self.reload(lambda wb: wb["Defects"].add_table(Table(displayName="Bugs", ref="A1:J4")))
        self.ad.apply_batch([item(status="Fail", new_defect={"title": "t", "priority": "P1"})])
        self.assertEqual(self.ad.wb["Defects"].tables["Bugs"].ref, "A1:J5")

    def test_a_file_that_is_not_a_workbook_is_a_configuration_error(self):
        with open(self.path, "wb") as f:
            f.write(b"not a workbook")
        with self.assertRaises(ConfigError) as cm:
            self.ad.load()
        self.assertIn("could not be read (BadZipFile", str(cm.exception))

    def test_an_excel_section_with_a_wrong_type_is_a_configuration_error(self):
        cfg = copy.deepcopy(CFG)
        cfg["cases"] = ["Shop"]
        with self.assertRaises(ConfigError):
            ExcelAdapter.from_dict(cfg, base_dir=self.tmp.name)

    def test_an_unreadable_run_log_is_not_called_missing(self):
        os.makedirs(os.path.join(self.tmp.name, "runs"))
        with open(os.path.join(self.tmp.name, "runs", "batch_01.json"), "w", encoding="utf-8") as f:
            f.write("{")
        detail = self.ad.row_origin({"batch_id": "batch_01", "hash": "x"})["detail"]
        self.assertIn(os.path.join("runs", "batch_01.json") + " could not be read (JSONDecodeError)", detail)

    def test_a_batch_of_hundreds_of_results_leaves_its_keys_to_the_run_log(self):
        self.ad._record_write(hash="h", batch_id="big", result_keys="k" * 40000)
        self.assertIsNone(self.ad.applied_batches()[-1]["result_keys"])


if __name__ == "__main__":
    unittest.main()
