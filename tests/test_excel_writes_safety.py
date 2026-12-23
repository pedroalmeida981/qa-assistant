"""Excel writes with the guarantees the apply already had (phase 17.3): `add_cases --expect` bound to its dry run and to
the workspace's lock, the final recalculation put in place in one step, and `apply --keep-previous` (the result a case
already had stays in its notes). adapters/excel/add_cases.py, recalc.py, apply.py and base.py.

Everything is fictional (the golden fixture's workbook, a temporary workspace); LibreOffice is never run.

python -m unittest discover -s tests   (from the root of qa-assistant)
"""

import contextlib
import copy
import hashlib
import io
import json
import os
import re
import stat
import sys
import tempfile
import unittest
import warnings
import zipfile
from datetime import datetime
from unittest import mock

import openpyxl
import yaml
from openpyxl.cell.rich_text import CellRichText, TextBlock
from openpyxl.cell.text import InlineFont

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "scripts"), os.path.join(ROOT, "tests"), os.path.join(ROOT, "tests", "golden")]

import workspace_kit as kit
from build_fixture import build

from adapters.excel import ExcelAdapter, InvalidBatch, package, recalc
from adapters.excel import add_cases as ac
from adapters.excel import add_columns as co
from adapters.excel import annotate as an
from adapters.excel import apply as ap
from adapters.excel.base import ConfigError

with open(os.path.join(ROOT, "adapters", "excel", "example.yaml"), encoding="utf-8") as _f:
    CFG = yaml.safe_load(_f)
NOW = datetime(2026, 11, 8, 19, 43, 0)
NEW_CASES = {"cases": [{"id": "TC-SHOP-005", "title": "Remove item from cart"},
                       {"id": "TC-ADMIN-005", "title": "Archive users"}]}


class Workspace(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = self.tmp.name
        self.xlsx = os.path.join(self.ws, CFG["file"])
        build(self.xlsx)
        self.proj = {"project": "demo-shop", "environments": {"test": "https://shop.demo"}, "tracker": "excel",
                     "excel": copy.deepcopy(CFG)}
        self.save_project()
        os.makedirs(os.path.join(self.ws, "cases"))
        self.write_cases()

    def tearDown(self):
        self.tmp.cleanup()

    def save_project(self):
        with open(os.path.join(self.ws, "project.yaml"), "w", encoding="utf-8") as f:
            yaml.safe_dump(self.proj, f)

    def write_cases(self, data=NEW_CASES, name="cases_01.json"):
        with open(os.path.join(self.ws, "cases", name), "w", encoding="utf-8") as f:
            json.dump(data, f)
        return "cases/" + name

    def sha(self, path):
        with open(path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()

    def run_cli(self, module, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = module.main([self.ws, *args])
        return code, out.getvalue()

    def ids(self, sheet="Shop"):
        ws = openpyxl.load_workbook(self.xlsx)[sheet]
        return [ws.cell(r, 1).value for r in range(2, ws.max_row + 1) if ws.cell(r, 1).value]


class AddCasesToken(Workspace):
    def dry(self, *extra):
        code, out = self.run_cli(ac, "cases/cases_01.json", "--dry-run", "--detail", "--no-recalc", *extra)
        self.assertEqual(code, 0, out)
        token = next(line.split()[2] for line in out.splitlines() if line.startswith("Preview token:"))
        return token, out

    def add(self, token, *extra):
        return self.run_cli(ac, "cases/cases_01.json", "--no-recalc", "--expect", token, *extra)

    def test_the_dry_run_prints_a_token_and_writes_nothing(self):
        before = self.sha(self.xlsx)
        token, out = self.dry()
        self.assertTrue(token.startswith("v1-"))
        self.assertIn(f"add with --expect {token}", out)
        self.assertEqual(self.sha(self.xlsx), before)

    def test_the_add_with_the_token_writes_and_a_repeat_with_it_is_harmless(self):
        token, _ = self.dry()
        code, out = self.add(token)
        self.assertEqual(code, 0, out)
        self.assertIn("TC-SHOP-005", self.ids())
        after = self.sha(self.xlsx)
        code, out = self.add(token)                         # the workbook changed, but the cases are already added
        self.assertEqual(code, 0, out)
        self.assertIn("cases already added", out)
        self.assertEqual(self.sha(self.xlsx), after)

    def test_a_changed_cases_file_is_refused_and_nothing_is_written(self):
        token, _ = self.dry()
        before = self.sha(self.xlsx)
        self.write_cases({"cases": [{"id": "TC-SHOP-005", "title": "Remove item from the cart"}]})
        code, out = self.add(token)
        self.assertEqual(code, 4)
        self.assertIn("out of date", out)
        self.assertIn("Nothing was written", out)
        self.assertEqual(self.sha(self.xlsx), before)

    def test_a_changed_workbook_is_refused(self):
        token, _ = self.dry()
        wb = openpyxl.load_workbook(self.xlsx)
        wb["Shop"]["B2"] = "edited by someone else"
        wb.save(self.xlsx)
        before = self.sha(self.xlsx)
        code, out = self.add(token)
        self.assertEqual(code, 4)
        self.assertIn("out of date", out)
        self.assertEqual(self.sha(self.xlsx), before)
        self.assertNotIn("TC-SHOP-005", self.ids())

    def test_a_changed_project_file_is_refused(self):
        token, _ = self.dry()
        self.proj["project"] = "another-name"
        self.save_project()
        before = self.sha(self.xlsx)
        self.assertEqual(self.add(token)[0], 4)
        self.assertEqual(self.sha(self.xlsx), before)

    def test_another_option_is_another_token(self):
        token, _ = self.dry()
        code, out = self.run_cli(ac, "cases/cases_01.json", "--expect", token)        # recalculation on: not the preview
        self.assertEqual(code, 4)
        self.assertIn("out of date", out)
        code, out = self.add(token, "--label", "[another label]")
        self.assertEqual(code, 4)

    def test_a_token_of_another_command_and_expect_with_the_dry_run_are_refused(self):
        before = self.sha(self.xlsx)
        code, out = self.add("v2-0123456789abcdef")
        self.assertEqual(code, 4)
        self.assertIn("not a token of this command", out)
        code, out = self.run_cli(ac, "cases/cases_01.json", "--dry-run", "--expect", "v1-x")
        self.assertEqual(code, 4)
        self.assertIn("goes with the real add", out)
        self.assertEqual(self.sha(self.xlsx), before)

    def test_without_a_token_the_add_is_refused_and_writes_nothing(self):
        # 13.11.2026 (technique-excel.md section 1.2): from the command line a write needs the approved preview's token
        before = self.sha(self.xlsx)
        code, out = self.run_cli(ac, "cases/cases_01.json", "--no-recalc")
        self.assertEqual(code, 4, out)
        self.assertIn("needs --expect", out)
        self.assertNotIn("TC-ADMIN-005", self.ids("Admin"))
        self.assertEqual(self.sha(self.xlsx), before)

    def test_a_token_does_not_authorise_cases_that_are_invalid_now(self):
        token, _ = self.dry()
        self.run_cli(ac, "cases/cases_01.json", "--no-recalc")                         # added without it
        self.write_cases({"cases": [{"id": "TC-SHOP-005", "title": "Remove item from cart"}]}, "cases_02.json")
        code, _ = self.run_cli(ac, "cases/cases_02.json", "--no-recalc", "--expect", token)
        self.assertEqual(code, 4)

    def test_another_writer_holding_the_workspace_blocks_the_add_and_the_dry_run_does_not_need_it(self):
        import workspace_kit as kit
        token, _ = self.dry()
        before = self.sha(self.xlsx)
        with mock.patch.dict(os.environ, {"QA_LOCK_WAIT": "0.2"}), kit.held_by_another_writer(self.ws):
            code, out = self.add(token)
            self.assertEqual(code, 4)
            self.assertIn("Nothing was written", out)
            self.assertEqual(self.dry()[0], token)                  # a dry run reads only
        self.assertEqual(self.sha(self.xlsx), before)


class RecalcInPlace(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "a.xlsx")
        with open(self.path, "wb") as f:
            f.write(b"original")

    def tearDown(self):
        self.tmp.cleanup()

    def read(self):
        with open(self.path, "rb") as f:
            return f.read()

    def leftovers(self):
        return [n for n in os.listdir(self.tmp.name) if n != "a.xlsx"]

    @staticmethod
    def recalculated(p, timeout):
        with open(p, "wb") as f:
            f.write(b"recalculated")

    def test_the_recalculated_file_replaces_the_workbook_and_leaves_nothing_behind(self):
        with mock.patch.object(recalc, "_recalc_libreoffice", self.recalculated):
            r = recalc.recalc_safe(self.path)
        self.assertTrue(r["ok"])
        self.assertEqual((self.read(), self.leftovers()), (b"recalculated", []))

    def test_a_replace_that_fails_leaves_the_original_and_no_half_copy(self):
        with mock.patch.object(recalc, "_recalc_libreoffice", self.recalculated), \
                mock.patch.object(recalc.os, "replace", side_effect=OSError("disk error")):
            r = recalc.recalc_safe(self.path)
        self.assertFalse(r["ok"])
        self.assertIn("could not be put in place", r["error"])
        self.assertEqual((self.read(), self.leftovers()), (b"original", []))

    def test_a_copy_that_stops_in_the_middle_leaves_the_original_and_no_half_copy(self):
        real = recalc.shutil.copy
        calls = []

        def copy_then_fail(src, dst, *a, **k):
            calls.append(dst)
            if len(calls) == 1:                         # the first copy: the workbook to the temporary folder
                return real(src, dst, *a, **k)
            with open(dst, "wb") as f:                  # the second: half of the recalculated file, then a failure
                f.write(b"recalc")
            raise OSError("copy interrupted")

        with mock.patch.object(recalc, "_recalc_libreoffice", self.recalculated), \
                mock.patch.object(recalc.shutil, "copy", copy_then_fail):
            r = recalc.recalc_safe(self.path)
        self.assertFalse(r["ok"])
        self.assertEqual((self.read(), self.leftovers()), (b"original", []))


class KeepPrevious(Workspace):
    """The result a case already had stays in its notes when a batch replaces it."""

    def batch(self, name, results):
        os.makedirs(os.path.join(self.ws, "runs"), exist_ok=True)
        path = os.path.join(self.ws, "runs", name + ".json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"run": {"environment": "test", "build": "1.4.0 (140)"}, "results": results}, f)
        return path

    def result(self, status, text, case="TC-SHOP-001", ts="2026-11-08T19:20:00"):
        # a result that REPLACES an earlier one is a new execution (another time): the same time would be its correction
        return {"tc": case, "status": status, "actual_result": text, "ts": ts}

    def apply(self, path, *extra):
        return kit.run_approved(ap.main, [self.ws, path, "--no-recalc", "--now", NOW.isoformat(), *extra],
                                dry_extra=("--detail",))

    def cells(self, case="TC-SHOP-001"):
        ad = ExcelAdapter.from_project(self.ws)
        ad.load()
        for rows in ad.case_rows().values():
            for row in rows:
                if str(row.get("ID")).strip() == case:
                    return row
        raise AssertionError(case)

    def first_result(self):
        code, out = self.apply(self.batch("batch_a_01", [self.result("Fail", "first result")]))
        self.assertEqual(code, 0, out)

    def test_the_previous_status_and_result_are_kept_in_the_notes(self):
        self.first_result()
        code, out = self.apply(self.batch("batch_a_02", [self.result("Pass", "second result", ts="2026-11-08T20:30:00")]), "--keep-previous")
        self.assertEqual(code, 0, out)
        row = self.cells()
        self.assertEqual((row["Status"], row["Actual Result"]), ("Pass", "second result"))
        self.assertIn("Previous result (Fail): first result", row["Notes"])

    def test_without_the_option_the_previous_result_is_not_kept(self):
        self.first_result()
        self.apply(self.batch("batch_a_02", [self.result("Pass", "second result", ts="2026-11-08T20:30:00")]))
        self.assertNotIn("Previous result", str(self.cells()["Notes"]))

    def test_nothing_is_kept_when_there_was_no_result_or_it_is_the_same(self):
        path = self.batch("batch_a_01", [self.result("Pass", "same text", "TC-SHOP-002")])
        self.assertEqual(self.apply(path, "--keep-previous")[0], 0)                    # no previous result
        self.apply(self.batch("batch_a_02", [self.result("Pass", "same text", "TC-SHOP-002")]), "--keep-previous")
        self.assertNotIn("Previous result", str(self.cells("TC-SHOP-002")["Notes"]))

    def test_it_needs_the_notes_column_and_refuses_before_writing(self):
        self.proj["excel"]["cases"]["columns"].pop("notes")
        self.save_project()
        path = self.batch("batch_a_01", [self.result("Pass", "x")])
        before = self.sha(self.xlsx)
        code, out = self.run_cli(ap, path, "--no-recalc", "--now", NOW.isoformat(), "--keep-previous", "--dry-run",
                                 "--detail")
        self.assertEqual(code, 4)
        self.assertIn("needs the notes column", out)
        code, out = self.apply(path, "--keep-previous")            # the preview refused: no token, nothing written
        self.assertEqual(code, 4)
        self.assertEqual(self.sha(self.xlsx), before)
        res = ap.dry_run(self.ws, path, recalc=False, now=NOW, keep_previous=True)
        self.assertTrue(any("notes column" in p for p in res["problems"]))

    def test_the_option_is_part_of_the_token_and_without_it_the_token_is_as_before(self):
        path = self.batch("batch_a_01", [self.result("Pass", "x")])
        plain = ap.preview_token(self.ws, path, now=NOW)
        self.assertEqual(ap.preview_token(self.ws, path, now=NOW, keep_previous=False), plain)
        self.assertNotEqual(ap.preview_token(self.ws, path, now=NOW, keep_previous=True), plain)

    def test_the_dry_run_shows_the_option_and_the_token_authorises_the_apply(self):
        self.first_result()
        path = self.batch("batch_a_02", [self.result("Pass", "second result", ts="2026-11-08T20:30:00")])
        code, out = self.run_cli(ap, path, "--dry-run", "--detail", "--no-recalc", "--now", NOW.isoformat(), "--keep-previous")
        self.assertEqual(code, 0, out)
        self.assertIn("the previous result of each case kept in its notes", out)
        self.assertTrue(any(line.lstrip().startswith("Shop!") and "Previous result" in line for line in out.splitlines()),
                        out)
        token = next(line.split()[2] for line in out.splitlines() if line.startswith("Preview token:"))
        code, out = self.apply(path, "--keep-previous", "--expect", token)
        self.assertEqual(code, 0, out)
        code, out = self.apply(self.batch("batch_a_03", [self.result("Fail", "third", ts="2026-11-08T21:40:00")]), "--expect", token)
        self.assertEqual(code, 4)                                       # another batch, and no option: another token

    def test_the_adapter_refuses_a_missing_notes_column_with_a_problem_list(self):
        cfg = copy.deepcopy(CFG)
        cfg["cases"]["columns"].pop("notes")
        ad = ExcelAdapter.from_dict(cfg, base_dir=self.ws)
        ad.load()
        with self.assertRaises(InvalidBatch) as ctx:
            ad.apply_batch([self.result("Pass", "x")], keep_previous=True)
        self.assertIn("--keep-previous", str(ctx.exception))


X14 = (b'<extLst><ext xmlns:x14="http://schemas.microsoft.com/office/spreadsheetml/2009/9/main" '
       b'uri="{CCE6A557-97BC-4b89-ADB6-D9C93CAAB3DF}"><x14:dataValidations '
       b'xmlns:xm="http://schemas.microsoft.com/office/excel/2006/main" count="1"><x14:dataValidation type="list">'
       b'<x14:formula1><xm:f>Summary!$A$2:$A$4</xm:f></x14:formula1><xm:sqref>C2:C20</xm:sqref></x14:dataValidation>'
       b'</x14:dataValidations></ext></extLst>')
DRAWING = (b'<xdr:wsDr xmlns:xdr="http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing" '
           b'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><xdr:absoluteAnchor><xdr:pos x="0" y="0"/>'
           b'<xdr:ext cx="1" cy="1"/><xdr:sp macro="" textlink=""><xdr:nvSpPr><xdr:cNvPr id="2" name="Box"/><xdr:cNvSpPr/>'
           b'</xdr:nvSpPr><xdr:spPr/></xdr:sp><xdr:clientData/></xdr:absoluteAnchor></xdr:wsDr>')
RELS = b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">%s</Relationships>'
OFFICE = b"http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def patch_package(path, change):
    """Rewrites the parts of an .xlsx: `change` gets {name: bytes}."""
    with zipfile.ZipFile(path) as z:
        parts = {n: z.read(n) for n in z.namelist()}
    change(parts)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in parts.items():
            z.writestr(name, data)


def with_objects(parts):
    """What openpyxl drops in the sheet Shop: a list validation of the newer format and a text box."""
    parts["xl/worksheets/sheet1.xml"] = parts["xl/worksheets/sheet1.xml"].replace(
        b"</worksheet>", b'<drawing xmlns:r="' + OFFICE + b'" r:id="rId1"/>' + X14 + b"</worksheet>")
    parts["xl/worksheets/_rels/sheet1.xml.rels"] = RELS % (
        b'<Relationship Id="rId1" Type="' + OFFICE + b'/drawing" Target="../drawings/drawing1.xml"/>')
    parts["xl/drawings/drawing1.xml"] = DRAWING
    parts["[Content_Types].xml"] = parts["[Content_Types].xml"].replace(
        b"</Types>", b'<Override PartName="/xl/drawings/drawing1.xml" '
                     b'ContentType="application/vnd.openxmlformats-officedocument.drawing+xml"/></Types>')


class TheFileItself(Workspace):
    """The workbook as a file: macros, what a save loses, open in Excel, a link, permissions (audit of 23.12.2026)."""

    def batch(self, name="batch_a_01"):
        os.makedirs(os.path.join(self.ws, "runs"), exist_ok=True)
        with open(os.path.join(self.ws, "runs", name + ".json"), "w", encoding="utf-8") as f:
            json.dump({"run": {"environment": "test", "build": "1.4.0 (140)"}, "results": [
                {"tc": "TC-SHOP-001", "status": "Fail", "actual_result": "observed", "ts": "2026-11-08T19:20:00"}]}, f)
        return f"runs/{name}.json"

    def writers(self):
        """(module, arguments) of the write commands, each valid for the fixture."""
        with open(os.path.join(self.ws, "notes.json"), "w", encoding="utf-8") as f:
            json.dump({"annotations": [{"case": "TC-SHOP-001", "note": "under review"}]}, f)
        with open(os.path.join(self.ws, "columns.json"), "w", encoding="utf-8") as f:
            json.dump({"columns": [{"header": "PBI", "field": "pbi_id"}]}, f)
        return [(ap, self.batch()), (ac, "cases/cases_01.json"), (an, "notes.json"), (co, "columns.json")]

    def dry(self, module, path, *extra):
        code, out = self.run_cli(module, path, "--dry-run", "--no-recalc", *extra)
        return code, out, (re.findall(r"\bv[12]-[0-9a-f]{16}\b", out) or [None])[-1]

    def test_a_macro_workbook_is_never_written_and_says_how_to_go_on(self):
        name = "plan.xlsm"
        os.rename(self.xlsx, os.path.join(self.ws, name))
        self.proj["excel"]["file"] = name
        self.save_project()
        before = self.sha(os.path.join(self.ws, name))
        for module, path in self.writers():
            for args in (("--dry-run",), ("--expect", "v1-0123456789abcdef")):
                with self.subTest(module=module.__name__, args=args):
                    code, out = self.run_cli(module, path, "--no-recalc", *args)
                    self.assertEqual(code, 4, out)
                    if args == ("--dry-run",) or module is an:
                        self.assertIn("Save a copy as .xlsx", out)
        self.assertFalse(recalc.recalc_safe(os.path.join(self.ws, name))["ok"])
        self.assertEqual(self.sha(os.path.join(self.ws, name)), before)
        ExcelAdapter.from_project(self.ws).load()                       # reading still works

    def test_what_the_save_does_not_keep_is_in_every_preview_and_write(self):
        patch_package(self.xlsx, with_objects)
        for module, path in self.writers():
            with self.subTest(module=module.__name__):
                before = self.sha(self.xlsx)
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore")                     # openpyxl's own notice of the extension
                    code, out, token = self.dry(module, path)
                    self.assertEqual(code, 0, out)
                    self.assertIn("in 'Shop': 1 list or data validation(s) in the newer format", out)
                    self.assertIn("in 'Shop': 1 shape(s) or text box(es)", out)
                    self.assertEqual(self.sha(self.xlsx), before)
                    code, out = self.run_cli(module, path, "--no-recalc", "--expect", token)
                    self.assertEqual(code, 0, out)
                    self.assertIn("in 'Shop': 1 shape(s) or text box(es)", out)
                    self.assertNotIn("Warning", self.dry(ap, self.batch("batch_b_01"))[1])       # gone: said only once
                    build(self.xlsx)
                    patch_package(self.xlsx, with_objects)
        review = os.path.join(self.ws, "runs", "batch_a_01.dryrun.md")
        with open(review, encoding="utf-8") as f:
            self.assertIn("## Warnings to read before approving", f.read())

    def test_a_text_with_a_part_formatted_is_named(self):
        wb = openpyxl.load_workbook(self.xlsx)
        wb["Shop"]["B3"] = CellRichText("plain ", TextBlock(InlineFont(b=True), "bold"))
        wb.save(self.xlsx)
        self.assertEqual(package.not_kept(self.xlsx), [
            "'Shop': the format of a part of the text in 1 cell(s) (B3); the text stays"])

    def test_a_plain_workbook_has_nothing_to_say_and_a_broken_one_never_raises(self):
        self.assertEqual(package.write_warnings(self.xlsx), [])
        with open(self.xlsx, "wb") as f:
            f.write(b"x")
        self.assertIn("could not check", package.not_kept(self.xlsx)[0])

    def test_a_workbook_open_in_excel_or_libreoffice_is_not_written(self):
        tokens = {}
        for module, path in self.writers():
            tokens[path] = self.dry(module, path)[2]
        before = self.sha(self.xlsx)
        for name in ("~$" + CFG["file"], ".~lock." + CFG["file"] + "#"):
            lock = os.path.join(self.ws, name)
            with open(lock, "w", encoding="utf-8"):
                pass
            for module, path in self.writers():
                with self.subTest(module=module.__name__, lock=name):
                    code, out, _ = self.dry(module, path)
                    self.assertEqual(code, 0, out)
                    self.assertIn("the write is refused until it is closed", out)
                    code, out = self.run_cli(module, path, "--no-recalc", "--expect", tokens[path])
                    self.assertEqual(code, 4, out)
                    self.assertIn("close the workbook", out)
                    self.assertIn("can be deleted", out)
            os.remove(lock)
        self.assertEqual(self.sha(self.xlsx), before)

    def test_a_workbook_saved_by_someone_else_meanwhile_is_kept(self):
        ad = ExcelAdapter.from_project(self.ws)
        ad.load()
        ad.wb["Shop"]["B2"] = "ours"
        with open(self.xlsx, "ab") as f:
            f.write(b"theirs")
        with self.assertRaises(ConfigError) as cm:
            ad.save()
        self.assertIn("changed while it was being written", str(cm.exception))
        with open(self.xlsx, "rb") as f:
            self.assertTrue(f.read().endswith(b"theirs"))
        self.assertEqual([n for n in os.listdir(self.ws) if n.endswith(".xlsx")], [CFG["file"]])

    def test_a_change_during_the_recalculation_is_kept(self):
        def slow(p, timeout):
            with open(self.xlsx, "wb") as f:
                f.write(b"theirs")
        with mock.patch.object(recalc, "_recalc_libreoffice", slow):
            r = recalc.recalc_safe(self.xlsx)
        self.assertFalse(r["ok"])
        with open(self.xlsx, "rb") as f:
            self.assertEqual(f.read(), b"theirs")

    def test_the_same_adapter_can_save_twice(self):
        ad = ExcelAdapter.from_project(self.ws)
        ad.load()
        ad.save()
        with mock.patch.object(recalc, "_recalc_libreoffice", lambda p, timeout: open(p, "ab").close()):
            self.assertTrue(ad.recalc()["ok"])
        ad.save()

    @unittest.skipIf(os.name == "nt", "links and permissions of POSIX")
    def test_a_link_stays_a_link_and_the_real_file_is_written_with_its_permissions(self):
        os.makedirs(os.path.join(self.ws, "synced"))
        real = os.path.join(self.ws, "synced", "real.xlsx")
        os.rename(self.xlsx, real)
        os.chmod(real, 0o664)
        os.symlink(os.path.join("synced", "real.xlsx"), self.xlsx)
        code, out, token = self.dry(ap, self.batch())
        self.assertEqual(code, 0, out)
        self.assertIn(f"is a link: the file written is {os.path.realpath(real)}", out)
        code, out = self.run_cli(ap, self.batch(), "--no-recalc", "--expect", token)
        self.assertEqual(code, 0, out)
        self.assertTrue(os.path.islink(self.xlsx))
        self.assertEqual(openpyxl.load_workbook(real)["Shop"]["C2"].value, "Fail")
        self.assertEqual(stat.S_IMODE(os.stat(real).st_mode), 0o664)
        with mock.patch.object(recalc, "_recalc_libreoffice", lambda p, timeout: None):
            self.assertTrue(recalc.recalc_safe(self.xlsx)["ok"])
        self.assertTrue(os.path.islink(self.xlsx))
        self.assertEqual(stat.S_IMODE(os.stat(real).st_mode), 0o664)


if __name__ == "__main__":
    unittest.main()
