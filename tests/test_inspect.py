"""Inspecting a workbook for the onboarding (adapters/excel/inspect.py;
technique-excel.md section 0): detects cases, defects and the active view only by
the relations between the sheets, with no predefined names.

python -m unittest discover -s tests   (from the root of qa-assistant)
"""

import contextlib
import io
import os
import sys
import tempfile
import unittest
import warnings

import openpyxl
from openpyxl.workbook.defined_name import DefinedName
from openpyxl.worksheet.datavalidation import DataValidation

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from adapters.excel.base import _CONTROL_HEADERS
from adapters.excel.inspect import common_token_prefix, propose
from adapters.excel.inspect import main as inspect_main

STATUSES = ["To run", "Passed", "Failed"]


def workbook(path, defects, view, title_in_view=True):
    """Cases TC-SHOP-001..006; `defects` and `view` are lists of (id, status, case)."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Shop"
    ws.append(["ID", "Title", "State", "Actual Result"])
    for i in range(1, 7):
        ws.append([f"TC-SHOP-{i:03d}", f"Case {i}", STATUSES[i % 3], None])
    dv = DataValidation(type="list", formula1='"' + ",".join(STATUSES) + '"')
    dv.add("C2:C200")
    ws.add_data_validation(dv)

    d = wb.create_sheet("Register")
    d.append(["ID", "Summary", "Situation", "Case", "Gravity"])
    for bid, st, case in defects:
        d.append([bid, f"Problem {bid}", st, case, "High" if bid.endswith(("1", "3")) else "Low"])

    v = wb.create_sheet("Open")
    if title_in_view:
        v.append(["Open defects (generated)"])
        v.append([None])
    v.append(["ID", "Summary", "Situation", "Case", "Gravity"])
    for bid, st, case in view:
        v.append([bid, f"Problem {bid}", st, case, "High" if bid.endswith(("1", "3")) else "Low"])
    wb.save(path)


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "plan.xlsx")

    def tearDown(self):
        self.tmp.cleanup()


class Inspect(Fixture):
    def test_cases_detected_by_the_validation_list(self):
        defs = [("D-1", "Open", "TC-SHOP-001"), ("D-2", "Closed", "TC-SHOP-002"),
                ("D-3", "Open", "TC-SHOP-003")]
        workbook(self.path, defs, [d for d in defs if d[1] == "Open"])
        cfg, _ = propose(self.path)
        self.assertEqual(cfg["cases"]["sheets"], {"TC-SHOP-": "Shop"})
        self.assertEqual(cfg["cases"]["columns"]["id"], "ID")
        self.assertEqual(cfg["cases"]["columns"]["status"], "State")
        self.assertEqual(cfg["cases"]["statuses"], STATUSES)

    def test_the_case_fields_are_proposed_from_headers_in_any_language(self):
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Chat"
        ws.append(["ID", "Titre", "Profil", "Préconditions", "Étapes", "Résultat attendu", "État", "Remarques"])
        for i in range(1, 7):
            ws.append([f"TC-SHOP-{i:03d}", f"Case {i}", "user", "a session", "1. Send", "it is shown",
                       STATUSES[i % 3], None])
        dv = DataValidation(type="list", formula1='"' + ",".join(STATUSES) + '"')
        dv.add("G2:G200")
        ws.add_data_validation(dv)
        wb.save(self.path)
        cfg, _ = propose(self.path)
        self.assertEqual(cfg["cases"]["columns"]["status"], "État")
        self.assertEqual(cfg["cases"]["fields"], {"title": "Titre", "expected": "Résultat attendu",
                                                  "steps": "Étapes", "preconditions": "Préconditions",
                                                  "role": "Profil"})

    def test_view_with_fewer_ids_than_the_register(self):
        defs = [("D-1", "Open", "TC-SHOP-001"), ("D-2", "Closed", "TC-SHOP-002"),
                ("D-3", "Open", "TC-SHOP-003")]
        workbook(self.path, defs, [d for d in defs if d[1] == "Open"])
        cfg, _ = propose(self.path)
        self.assertEqual(cfg["defects"]["sheet"], "Register")
        self.assertEqual(cfg["defects"]["id_format"], "D-{n}")
        self.assertEqual(cfg["defects"]["columns"]["case"], "Case")
        self.assertEqual(cfg["active_view"]["sheet"], "Open")
        self.assertEqual(cfg["active_view"]["header_row"], 3)

    def test_every_defect_open_view_equal_to_the_register(self):
        # new project: no closed defect, the view has the same IDs as the register.
        # Before, each one was a "view" of the other and the defects sheet got no proposal.
        defs = [("D-1", "Open", "TC-SHOP-001"), ("D-2", "Open", "TC-SHOP-002"),
                ("D-3", "Open", "TC-SHOP-004")]
        workbook(self.path, defs, defs)
        cfg, notes = propose(self.path)
        self.assertEqual(cfg["defects"]["sheet"], "Register")
        self.assertEqual(cfg["defects"]["columns"]["case"], "Case")
        self.assertEqual(cfg["active_view"]["sheet"], "Open")
        self.assertFalse([n for n in notes if "candidate views" in n])
        # the status column, with a single value, is among the options; the related case column is not
        st = cfg["defects"]["columns"]["status"]
        self.assertIn("'Situation'", st)
        self.assertNotIn("'Case'", st)

    def test_same_ids_without_a_tie_break_is_left_to_confirm(self):
        defs = [("D-1", "Open", "TC-SHOP-001"), ("D-2", "Open", "TC-SHOP-002")]
        workbook(self.path, defs, defs, title_in_view=False)
        cfg, _ = propose(self.path)
        self.assertTrue(str(cfg["defects"]["sheet"]).startswith("CONFIRM"))
        self.assertIn("Register", cfg["defects"]["sheet"])
        self.assertIn("Open", cfg["defects"]["sheet"])

    def test_the_adapters_control_sheet_is_ignored_also_with_the_old_name(self):
        defs = [("D-1", "Open", "TC-SHOP-001"), ("D-2", "Closed", "TC-SHOP-002")]
        workbook(self.path, defs, [defs[0]])
        wb = openpyxl.load_workbook(self.path)
        wb.create_sheet("_qa_lotes").append(["hash", "aplicado_em", "etiqueta", "itens", "defeitos_novos", "lote_id"])
        wb.save(self.path)
        cfg, notes = propose(self.path)
        self.assertTrue(any("_qa_lotes" in n and "ignored" in n for n in notes), notes)
        self.assertEqual(cfg["defects"]["sheet"], "Register")

    def test_never_saves_the_workbook(self):
        defs = [("D-1", "Open", "TC-SHOP-001")]
        workbook(self.path, defs, defs)
        before = os.path.getmtime(self.path), os.path.getsize(self.path)
        propose(self.path)
        self.assertEqual((os.path.getmtime(self.path), os.path.getsize(self.path)), before)


class TokenPrefix(unittest.TestCase):
    """The longest prefix of the IDs, cut at a separator. Audit finding D-05: it used os.path.commonprefix, deprecated in
    Python 3.15 (and a path function for what is not a path)."""

    def test_the_prefix_is_cut_at_a_separator(self):
        self.assertEqual(common_token_prefix(["TC-SHOP-001", "TC-SHOP-002", "TC-SHOP-130"]), "TC-SHOP-")
        self.assertEqual(common_token_prefix(["TC-SHOP-001", "TC-SHIP-002"]), "TC-")
        self.assertEqual(common_token_prefix(["A_1", "A_2"]), "A_")
        self.assertEqual(common_token_prefix(["v1.2", "v1.3"]), "v1.")

    def test_no_separator_and_no_ids(self):
        self.assertEqual(common_token_prefix(["ABC1", "ABC2"]), "")
        self.assertEqual(common_token_prefix([]), "")
        self.assertEqual(common_token_prefix(["TC-1"]), "TC-")
        self.assertEqual(common_token_prefix(["TC-1", "TC-1"]), "TC-")

    def test_one_id_inside_another(self):
        self.assertEqual(common_token_prefix(["TC-SHOP-", "TC-SHOP-001"]), "TC-SHOP-")

    def test_no_deprecation_warning(self):
        with warnings.catch_warnings():
            warnings.simplefilter("error", DeprecationWarning)
            common_token_prefix(["TC-SHOP-001", "TC-SHOP-002"])


class SheetsAsPeopleKeepThem(Fixture):
    """Common shapes of a real workbook that broke the inspection or were lost from its proposal (audit of 23.12.2026)."""

    def book(self, change):
        defs = [("D-1", "Open", "TC-SHOP-001"), ("D-2", "Closed", "TC-SHOP-002"), ("D-3", "Open", "TC-SHOP-003")]
        workbook(self.path, defs, [d for d in defs if d[1] == "Open"])
        wb = openpyxl.load_workbook(self.path)
        change(wb)
        wb.save(self.path)
        return propose(self.path)

    def validation(self, formula, name=None):
        def change(wb):
            ws = wb.create_sheet("Lists")
            for r, status in enumerate(STATUSES, 1):
                ws.cell(r, 1).value = status
            if name:
                wb.defined_names[name] = DefinedName(name, attr_text="Lists!$A$1:$A$3")
            shop = wb["Shop"]
            shop.data_validations.dataValidation = []
            dv = DataValidation(type="list", formula1=formula)
            dv.add("C2:C200")
            shop.add_data_validation(dv)
        return self.book(change)

    def test_lists_of_a_whole_column_and_a_defined_name_are_read(self):
        for formula, name in (("Lists!$A:$A", None), ("'Lists'!$A$1:$A$3", None), ("Statuses", "Statuses")):
            with self.subTest(formula=formula):
                self.assertEqual(self.validation(formula, name)[0]["cases"]["statuses"], STATUSES)

    def test_a_list_that_cannot_be_read_is_said(self):
        for formula in ("OFFSET(Lists!$A$1,0,0,3,1)", "[1]Lists!$A$1:$A$3", "Missing"):
            with self.subTest(formula=formula):
                notes = self.validation(formula)[1]
                self.assertTrue(any("could not be read" in n and formula in n for n in notes), notes)

    def test_two_sheets_with_one_prefix_are_both_in_the_proposal(self):
        def change(wb):
            ws = wb.create_sheet("Cart")
            ws.append(["ID", "Title", "State"])
            for i in range(50, 56):
                ws.append([f"TC-SHOP-{i:03d}", f"Case {i}", STATUSES[i % 3]])
        cfg, notes = self.book(change)
        self.assertEqual(sorted(cfg["cases"]["sheets"].values()), ["Cart", "Shop"])
        self.assertTrue(any(n.startswith("WARNING") and "same prefix 'TC-SHOP-'" in n for n in notes), notes)

    def test_a_sheet_with_a_repeated_id_is_named_with_it(self):
        _, notes = self.book(lambda wb: wb["Shop"].__setitem__("A3", "TC-SHOP-001"))
        self.assertTrue(any("'Shop'" in n and "repeated values (TC-SHOP-001)" in n for n in notes), notes)

    def test_a_module_column_is_not_proposed_as_a_field_the_adapter_refuses(self):
        cfg, _ = self.book(lambda wb: wb["Shop"].__setitem__("E1", "Module"))
        self.assertNotIn("module", cfg["cases"].get("fields", {}))

    def test_a_file_that_is_not_a_workbook_is_said(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "a.xlsx")
            with open(path, "w", encoding="utf-8") as f:
                f.write("not a workbook")
            for given in (path, d, path + ".missing"):
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    self.assertEqual(inspect_main([given]), 2)
                self.assertIn("cannot be read as a workbook", err.getvalue())

    def test_a_control_sheet_of_an_earlier_version_with_another_name_is_recognised(self):
        def change(wb):
            ws = wb.create_sheet("_history")
            ws.append(_CONTROL_HEADERS[:6])
            ws.append(["a-1", "2026-11-08", "[x]", 1, "", "batch_a"])
        self.assertIn("sheet '_history': the adapter's batch control -- ignored", self.book(change)[1])


if __name__ == "__main__":
    unittest.main()
