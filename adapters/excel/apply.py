"""
Applies a batch (run log) to a workspace's workbook, in one step
(technique-excel.md section 1; plan, task 2.3):

    load -> apply_batch -> regenerate_active_defects -> save_if_clean -> recalc

The configuration comes from the `excel:` section of the workspace's project.yaml.

    python -m adapters.excel.apply <workspace> <batch.json>
        [--label "[2026-09-23, batch 01]"] [--reported-by "..."] [--no-recalc]
        [--now 2026-09-23T14:03:00]   (fixed dates written; technique-excel.md section 1)
        [--dry-run [--json]]          (simulation: the same pipeline on a temporary copy; nothing written)
        [--expect <token>]            (apply only if nothing changed since the dry run that printed the token)

The dry run (technique-excel.md section 1.1) routes, validates and transforms exactly as the apply, on a copy of the
target workbook in a temporary folder, then lists every cell that would change (before -> after), the counts per
status, the new defects, the row of the control sheet and the problems. Values that only hold the instant of the
application are marked "at apply time". It ends with a preview token `v2-...` (batch, project.yaml, workbooks and the options that change what is written:
--label, --reported-by or the configured reporter, --no-recalc, --now): a later `--expect <token>` refuses to apply,
before writing, when any of them changed since. The real clock is not in the token: the cells that take the instant
of the apply are marked "at apply time" in the dry run. A token from before this rule (without `v2-`) is refused:
repeat the dry run.

Exit codes:
  0  applied and saved (or batch already applied before: nothing changes)
  2  cross-check with problems: original untouched, result in <name>.REVIEWED.xlsx
  3  saved, but the recalculation failed (review before calling it done)
  4  invalid batch or configuration, or batch already applied with another content:
     nothing was written (see the list of problems)
  5  saved and recalculated, but the workbook's summary does not match the direct
     count (summary; technique-excel.md section 5): fix the formulas
With --dry-run the same codes say what the apply would do; nothing is ever written (the original workbook, the run
log and the memory are untouched; the temporary copy is removed even on error).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import tempfile
import zipfile
from datetime import datetime, timedelta

import openpyxl
from openpyxl.utils import get_column_letter
from openpyxl.utils.exceptions import InvalidFileException

from .base import (
    REPORTED_BY_DEFAULT,
    WORKBOOK_ENV,
    ConfigError,
    ExcelAdapter,
    InvalidBatch,
    explicit_workbook,
    read_batch,
    route_workbook,
    workbook_config,
    workbook_files,
)
from .package import refusal, write_warnings
from .writing import EXIT_CROSS_CHECK, fence, recalculate, shell_word

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "scripts"))
from common import (
    OutsideWorkspace,
    ProjectError,
    WorkspaceBusy,
    atomic_write,
    read_project,
    workspace_lock,
    workspace_path,
)


def _resolve(workspace: str, path: str, what: str = "batch") -> str:
    if os.path.exists(path):
        return path
    alt = os.path.join(workspace, path)
    if os.path.exists(alt):
        return alt
    raise FileNotFoundError(f"{what} not found: {path} (nor in {alt})")


def _project(workspace: str) -> dict:
    try:
        return read_project(workspace)
    except (OSError, ProjectError) as e:
        raise ConfigError(f"project.yaml could not be read ({e}). Nothing was written.") from None


def _sha(path: str) -> str:
    if not os.path.isfile(path):
        return "missing"
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


TOKEN_VERSION = "v2"
NEEDS_TOKEN = ("a write needs --expect <token> of the dry run the user approved (technique-excel.md section 1.2; "
               "destination resolved: {where}): run --dry-run, show it, and write with its token. Nothing was written.")


def effective_reported_by(proj: dict, reported_by: str | None) -> str:
    """The reporter the apply writes in new defects: the option, else `excel.defects.reported_by`, else the default."""
    excel = proj.get("excel") if isinstance(proj.get("excel"), dict) else {}
    defects = excel.get("defects") if isinstance(excel.get("defects"), dict) else {}
    return str(reported_by or defects.get("reported_by") or REPORTED_BY_DEFAULT)


def route_for(workspace: str, proj: dict, batch_id: str, doc: dict, workbook: str | None = None, environ=None):
    """The destination of a batch (technique-excel.md section 1.2): an explicit path (`--workbook`, else $QA_WORKBOOK),
    validated (inside the workspace, existing, a workbook) and never ignored, else the batch's route. Raises ConfigError
    for an invalid explicit path; a contradiction with the project's rule comes back as the route's problem."""
    explicit, _source = explicit_workbook(workspace, workbook, environ)
    run = doc.get("run") if isinstance(doc.get("run"), dict) else None
    route = route_workbook(proj, batch_id, run, environ={WORKBOOK_ENV: explicit} if explicit else {},
                           workspace=workspace)
    if explicit and route.source.startswith("$") and (workbook or "").strip():
        problem = route.problem
        if problem:         # the rule's text names the variable; say the option that was really given
            problem = (problem.replace(f"${WORKBOOK_ENV}=", "--workbook ")
                       .replace(f"unset {WORKBOOK_ENV}", "drop --workbook"))
        route = type(route)(route.file, "--workbook", route.platform, problem)
    return route


def preview_token(workspace: str, batch_path: str, proj: dict | None = None, label: str | None = None,
                  reported_by: str | None = None, recalc: bool = True, now: datetime | None = None,
                  keep_previous: bool = False, target: str | None = None) -> str:
    """What a dry run saw, as `v2-<hash>`: the batch file, project.yaml and every declared workbook (the target and the
    ones checked for "applied elsewhere"), plus what the options change in the cells written: the label (as given; the
    default label is a marker, its date is the apply's own), the reporter actually written (option or configured
    default), whether the workbook is recalculated, and a fixed date (`--now`). The real clock is NOT part of it: the
    seconds that pass never invalidate a preview; the cells that take the instant of the apply are the ones the dry run
    marks "at apply time". Any other change gives another token. A token without the `v2-` prefix is from before this
    rule and covered less: it is refused and the dry run is repeated. `--keep-previous` changes the notes written, so it
    is part of the token when given (and only then: a token without it is the same as before).
    From 13.11.2026 the token also names the destination resolved (`target`: its workspace-relative path and its
    content; technique-excel.md section 1.2), so a preview of one workbook never authorises another, even with the same
    content. Without `target` it is the batch's route (no explicit path)."""
    proj = _project(workspace) if proj is None else proj
    if target is None:
        batch_id = os.path.splitext(os.path.basename(batch_path))[0]
        try:
            doc = read_batch(batch_path)
        except (OSError, ValueError, InvalidBatch):
            doc = {}
        target = route_for(workspace, proj, batch_id, doc, environ={}).file
    parts = [("batch", os.path.splitext(os.path.basename(batch_path))[0]), ("batch content", _sha(batch_path)),
             ("project.yaml", _sha(os.path.join(workspace, "project.yaml")))]
    for file in sorted(set(workbook_files(proj))):
        parts.append((file, _sha(os.path.join(workspace, file))))
    parts += [("label", label if label else "<default: [date of the apply, batch]>"),
              ("reported_by", effective_reported_by(proj, reported_by)),
              ("recalc", bool(recalc)),
              ("now", now.isoformat() if now else "<clock of the apply>")]
    if keep_previous:
        parts.append(("keep_previous", True))
    full = os.path.realpath(os.path.join(workspace, target)) if target else ""
    parts += [("target", os.path.relpath(full, os.path.realpath(workspace)).replace(os.sep, "/") if target else ""),
              ("target content", _sha(full) if target else "missing")]
    return f"{TOKEN_VERSION}-" + hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:16]


def apply(workspace: str, batch_path: str, label: str | None = None,
          reported_by: str | None = None, recalc: bool = True,
          now: datetime | None = None, expect: str | None = None, keep_previous: bool = False,
          workbook: str | None = None, require_token: bool = False) -> int:
    batch_path = _resolve(workspace, batch_path)
    batch_id = os.path.splitext(os.path.basename(batch_path))[0]
    proj = _project(workspace)
    doc = read_batch(batch_path)
    route = route_for(workspace, proj, batch_id, doc, workbook)
    if route.problem:
        raise ConfigError(f"{route.problem}. Nothing was written.")
    try:
        # one writer at a time: two applies at once corrupted the workbook (audit 06.11.2026)
        with workspace_lock(workspace):
            if require_token and expect is None:
                raise ConfigError(NEEDS_TOKEN.format(where=os.path.realpath(os.path.join(workspace, route.file))))
            if expect is not None:
                if not str(expect).startswith(TOKEN_VERSION + "-"):
                    raise ConfigError(f"the preview {expect} is from before the token covered --label, --reported-by, "
                                      "--now and --no-recalc: it cannot authorise this apply. Run --dry-run again and "
                                      "review it. Nothing was written.")
                current = preview_token(workspace, batch_path, proj, label, reported_by, recalc, now, keep_previous,
                                        target=route.file)
                if current != expect:
                    raise ConfigError(f"the preview {expect} is out of date or of another destination (now {current} "
                                      f"for {os.path.realpath(os.path.join(workspace, route.file))}): the batch, "
                                      "project.yaml, a workbook, the destination or an option (--label, --reported-by, "
                                      "--now, --no-recalc) changed since the dry run. Run --dry-run again and review it. "
                                      "Nothing was written.")
            skipped: list[str] = []
            elsewhere = _applied_elsewhere(workspace, proj, batch_id, route.file, skipped)
            for line in skipped:
                print(f"Warning: {line}")
            if elsewhere:
                raise ConfigError(f"{batch_id} was already applied to {elsewhere}, not to {route.file} where it "
                                  "belongs now: review it before applying again. Nothing was written.")
            return _apply(workspace, batch_path, batch_id, label, reported_by, recalc, now, route,
                          keep_previous=keep_previous)
    except WorkspaceBusy as e:
        raise ConfigError(str(e)) from None


def _applied_elsewhere(workspace: str, proj: dict, batch_id: str, own: str, skipped: list | None = None) -> str | None:
    """The other declared workbook whose control sheet already lists this batch, or None. A workbook that cannot be
    read does not stop this apply (its own apply reports it) but is named in `skipped`, for the output: whether the batch
    is there is not known. The batch's own workbook is checked by apply_batch."""
    excel = proj.get("excel") if isinstance(proj.get("excel"), dict) else {}

    def full(x):
        return os.path.normcase(os.path.abspath(os.path.join(workspace, x)))
    for file in workbook_files(proj):
        if full(file) == full(own) or not os.path.isfile(os.path.join(workspace, file)):
            continue
        try:
            other = ExcelAdapter(workbook_config(excel, file), base_dir=workspace)
            other.wb = openpyxl.load_workbook(other.path, read_only=False, data_only=True)
            if any(b.get("batch_id") == batch_id for b in other.applied_batches()):
                return file
        except Exception as e:      # noqa: BLE001 - unreadable: not this check's verdict, but said
            if skipped is not None:
                skipped.append(f"{file} could not be read ({type(e).__name__}): whether {batch_id} was already applied "
                               "there was not checked")
            continue
    return None


def _apply(workspace: str, batch_path: str, batch_id: str, label: str | None, reported_by: str | None,
           recalc: bool, now: datetime | None, route, target: str | None = None, report: dict | None = None,
           log=print, keep_previous: bool = False) -> int:
    """The one pipeline of the apply and of the dry run. `target`: the dry run's temporary copy (an absolute path)
    instead of the workbook; `report` collects what the dry run shows; `log` prints (quiet in --json)."""
    ad = ExcelAdapter.from_project(workspace, file=route.file)
    ad.now = now
    report = report if report is not None else {}
    if not os.path.isfile(ad.path):
        raise ConfigError(f"the workbook {route.file} ({route.source}) does not exist: build it with the project's "
                          "builder first. Nothing was written.")
    try:
        ad.load()
    except (KeyError, ValueError, OSError, zipfile.BadZipFile, InvalidFileException) as e:
        raise ConfigError(f"the workbook {route.file} ({route.source}) could not be read ({type(e).__name__}: "
                          f"{e}). Nothing was written.") from None
    if not target:
        ad.check_writable()
        for w in ad.write_warnings():
            log(f"Warning: {w}")
    if target:          # the dry run: the same adapter and configuration, on the copy
        ad.cfg["file"] = target
        ad.load()
    log(f"Platform: {route.platform or 'not declared (only workbook)'}; workbook from {route.source}")
    before = ad.progress_summary()
    doc = read_batch(batch_path)
    batch = doc["results"]
    label = label or f"[{ad._now().date().isoformat()}, {batch_id}]"
    report.update({"workbook": route.file, "platform": route.platform, "source": route.source,
                   "items": len(batch), "counts_before": before})

    log(f"Workbook: {route.file if target else ad.path}")
    log(f"Batch: {batch_path} ({len(batch)} items)")
    r = ad.apply_batch(batch, label=label, reported_by=reported_by, batch_id=batch_id,
                       identity=doc.get("translated_from"), run=doc.get("run") if isinstance(doc.get("run"), dict) else None,
                       keep_previous=keep_previous)
    if not r["applied"]:
        report["already_applied"] = r["reason"]
        if recalc and ad.needs_recalc():        # the first apply was saved and its recalculation did not finish
            report["recalc_pending"] = True
            log(f"Nothing applied: {r['reason']}. The formulas have no calculated value (the recalculation did not "
                "finish): recalculating.")
            return recalculate(ad, report, log)
        log(f"Nothing applied: {r['reason']}. The workbook was not changed.")
        return 0
    report["new_defects"] = r["new_defects"]
    report["replaced_results"] = r.get("replaced_results", [])
    if r["new_defects"]:
        log("New defects:", ", ".join(r["new_defects"]))

    v = ad.regenerate_active_defects()
    if v.get("total_open") is not None:
        log(f"Active view: {v['total_open']} open, {v['closed']} closed, by severity {v['by_severity']}")

    out = ad.save_if_clean()
    if not out["saved_original"]:
        report["cross_check"] = out["problems"]
        log(f"\nCross-check: {len(out['problems'])} problem(s) -- ORIGINAL UNTOUCHED.")
        if not target:
            log(f"Result saved separately in: {out['file']}")
        for p in out["problems"]:
            log(" -", p)
        return EXIT_CROSS_CHECK
    log("Cross-check: 0 problems." + ("" if target else " Saved."))

    rc_code = recalculate(ad, report, log) if recalc else 0

    after = ad.progress_summary()
    report["counts_after"] = after
    log("\nBefore -> after (direct count per sheet):")
    for sheet in after:
        log(f"  {sheet}: {before.get(sheet)} -> {after[sheet]}")
    return rc_code


# ----------------------------------------------------------------------
# Dry run (technique-excel.md section 1.1)
# ----------------------------------------------------------------------

def _values(path: str) -> dict:
    wb = openpyxl.load_workbook(path, data_only=False)
    try:
        return {(ws.title, c.coordinate): c.value for ws in wb.worksheets for c in ws._cells.values()}
    finally:
        wb.close()


def _formula_form(cell) -> str | None:
    """A formula without the quotes and spaces a recalculation may add or drop around sheet names, or None. A text that
    only begins with `=` (an observed result) is not a formula."""
    v = cell.value if cell is not None and cell.data_type == "f" else None
    if isinstance(v, str):
        return v.replace("'", "").replace(" ", "").upper()
    return None


def _cell_diff(original: str, simulated: str, row_case: dict, timed_cells: set) -> tuple[list[dict], int]:
    """Every cell whose stored value differs (formulas compared as formulas), sheet by sheet, with the case of its row
    when the row is a case, and whether its value depends on the instant of the application (`timed_cells`: the cells
    a second transformation at another instant wrote differently; never guessed from a date in the text). A formula
    only rewritten by the recalculation (same formula, other quoting) is counted apart, not listed."""
    a = openpyxl.load_workbook(original, data_only=False)
    b = openpyxl.load_workbook(simulated, data_only=False)
    out, rewritten = [], 0
    try:
        old_sheets = {ws.title: ws for ws in a.worksheets}
        for ws_new in b.worksheets:
            name, ws_old = ws_new.title, old_sheets.get(ws_new.title)
            cells_new, cells_old = ws_new._cells, ws_old._cells if ws_old is not None else {}
            for r, c in sorted(set(cells_new) | set(cells_old)):    # only the cells that exist, not a whole rectangle
                cell_new, cell_old = cells_new.get((r, c)), cells_old.get((r, c))
                new = cell_new.value if cell_new is not None else None
                old = cell_old.value if cell_old is not None else None
                form = _formula_form(cell_new)
                if new == old and (form is None) == (_formula_form(cell_old) is None):
                    continue
                if form is not None and form == _formula_form(cell_old):
                    rewritten += 1
                    continue
                where = f"{get_column_letter(c)}{r}"
                out.append({"sheet": name, "cell": where, "case": row_case.get((name, r)), "before": old, "after": new,
                            "at_apply_time": (name, where) in timed_cells})
        for name in a.sheetnames:
            if name not in b.sheetnames:
                out.append({"sheet": name, "cell": None, "case": None, "before": "(sheet)", "after": None,
                            "at_apply_time": False})
    finally:
        a.close()
        b.close()
    return out, rewritten


def dry_run(workspace: str, batch_path: str, label: str | None = None, reported_by: str | None = None,
            recalc: bool = True, now: datetime | None = None, keep_previous: bool = False,
            workbook: str | None = None) -> dict:
    """The simulation: the result dict (`code` is the exit code the apply would give). Nothing in the workspace is
    written; the temporary folder goes away even on error."""
    batch_path = _resolve(workspace, batch_path)
    batch_id = os.path.splitext(os.path.basename(batch_path))[0]
    fixed_now = now             # only an explicit --now enters the token; the clock does not
    now = now or datetime.now().replace(microsecond=0)
    res = {"batch": batch_id, "dry_run": True, "problems": [], "cells": [], "code": 4, "now": now.isoformat()}
    proj = _project(workspace)
    try:
        doc = read_batch(batch_path)
    except InvalidBatch as e:
        res["problems"] = list(e.problems)
        return res
    try:
        route = route_for(workspace, proj, batch_id, doc, workbook)
    except ConfigError as e:
        res["problems"].append(str(e).replace(" Nothing was written.", ""))
        return res
    res.update({"workbook": route.file, "platform": route.platform, "source": route.source,
                "workbook_path": os.path.realpath(os.path.join(workspace, route.file)) if route.file else None})
    if route.problem:
        res["problems"].append(route.problem)
        return res
    tmp = tempfile.mkdtemp(prefix="qa-dry-run-")
    try:
        try:
            with workspace_lock(workspace):         # a consistent snapshot: no apply writes while we copy
                res["token"] = preview_token(workspace, batch_path, proj, label, reported_by, recalc, fixed_now,
                                             keep_previous, target=route.file)
                res["options"] = {"label": label or "<default: [date of the apply, batch]>",
                                  "reported_by": effective_reported_by(proj, reported_by), "recalc": bool(recalc),
                                  "now": fixed_now.isoformat() if fixed_now else "<clock of the apply>",
                                  "keep_previous": bool(keep_previous)}
                res["warnings"] = []
                elsewhere = _applied_elsewhere(workspace, proj, batch_id, route.file, res["warnings"])
                if elsewhere:
                    res["problems"].append(f"{batch_id} was already applied to {elsewhere}, not to {route.file} "
                                           "where it belongs now")
                    return res
                original = os.path.join(workspace, route.file)
                if not os.path.isfile(original):
                    res["problems"].append(f"the workbook {route.file} ({route.source}) does not exist")
                    return res
                if refusal(original):
                    res["problems"].append(refusal(original))
                    return res
                res["warnings"] += write_warnings(original)
                work = os.path.join(tmp, os.path.basename(route.file))
                shutil.copy2(original, work)
                snapshot = os.path.join(tmp, "before" + os.path.splitext(route.file)[1])
                shutil.copy2(original, snapshot)
        except WorkspaceBusy as e:
            res["problems"].append(str(e))
            return res
        report: dict = {}
        lines: list[str] = []
        try:
            code = _apply(workspace, batch_path, batch_id, label, reported_by, recalc, now, route,
                          target=work, report=report, log=lambda *a: lines.append(" ".join(str(x) for x in a)),
                          keep_previous=keep_previous)
        except InvalidBatch as e:
            res["problems"] += list(e.problems)
            return res
        except ConfigError as e:
            res["problems"].append(str(e).replace(" Nothing was written.", ""))
            return res
        except (KeyError, ValueError, OSError, zipfile.BadZipFile, InvalidFileException) as e:
            res["problems"].append(f"the workbook {route.file} could not be read ({type(e).__name__}: {e})")
            return res
        res.update(report)
        res["code"] = code
        res["log"] = lines
        if "already_applied" not in report:
            if code == 2:       # the dry run never keeps a REVIEWED file; the diff is of what would be saved
                reviewed = os.path.splitext(work)[0] + ".REVIEWED" + os.path.splitext(work)[1]
                if os.path.isfile(reviewed):
                    work = reviewed
            ad = ExcelAdapter.from_project(workspace, file=route.file)
            ad.cfg["file"] = snapshot
            ad.load()
            id_col = ad.cfg["cases"]["columns"]["id"]
            row_case = {(sheet, row["_row"]): str(row.get(id_col)).strip()
                        for sheet, rows in ad.case_rows().items() for row in rows}
            # the cells that hold the instant: the same transformation at another instant, compared cell by cell
            other = os.path.join(tmp, "other" + os.path.splitext(route.file)[1])
            shutil.copy2(snapshot, other)
            later = now + timedelta(days=367, hours=1, minutes=1, seconds=1)
            _apply(workspace, batch_path, batch_id, label, reported_by, False, later, route, target=other,
                   report={}, log=lambda *a: None, keep_previous=keep_previous)
            first, second = _values(work), _values(other)
            timed = {k for k in set(first) | set(second) if first.get(k) != second.get(k)}
            res["cells"], res["formulas_rewritten"] = _cell_diff(snapshot, work, row_case, timed)
        return res
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _short(v, n: int = 70) -> str:
    t = "" if v is None else str(v).replace("\n", " / ")
    return repr(t[:n] + ("…" if len(t) > n else ""))


def print_dry_run(res: dict) -> None:
    print(f"DRY RUN of {res['batch']} -- nothing is written.")
    pending = already_text(res)
    if res.get("workbook"):
        print(f"Target: {res['workbook']} (platform: {res.get('platform') or 'not declared'}; from {res.get('source')})")
        if res.get("workbook_path"):
            print(f"Target, absolute path: {res['workbook_path']}")
    if res.get("options"):
        o = res["options"]
        print(f"Options covered by the token: label {o['label']!r}, reported by {o['reported_by']!r}, recalculation "
              f"{'on' if o['recalc'] else 'off'}, date {o['now']}"
              + (", the previous result of each case kept in its notes" if o.get("keep_previous") else ""))
    if res.get("problems"):
        print("\nProblems that stop the apply:")
        for p in res["problems"]:
            print(" -", p)
    if res.get("warnings"):
        print("\nWarnings to read before approving:")
        for w in res["warnings"]:
            print(" -", w)
    if pending:
        print(f"\n{pending}")
    if res.get("cells"):
        print(f"\nCells that would change ({len(res['cells'])}):")
        for c in res["cells"]:
            where = f"{c['sheet']}!{c['cell']}" + (f" ({c['case']})" if c.get("case") else "")
            after = ("<at apply time> " if c["at_apply_time"] else "") + _short(c["after"])
            print(f"  {where}: {_short(c['before'])} -> {after}")
    if res.get("formulas_rewritten"):
        print(f"  (+ {res['formulas_rewritten']} formula(s) only rewritten by the recalculation, same meaning)")
    if res.get("new_defects"):
        print("\nNew defects:", ", ".join(res["new_defects"]))
    if res.get("cross_check"):
        print("\nCross-check problems (the apply would leave the original untouched):")
        for p in res["cross_check"]:
            print(" -", p)
    if res.get("counts_after"):
        print("\nCounts per sheet, before -> after:")
        for sheet, after in res["counts_after"].items():
            before = (res.get("counts_before") or {}).get(sheet)
            mark = "" if before == after else "   (changes)"
            print(f"  {sheet}: {before} -> {after}{mark}")
    if res.get("recalc"):
        print(f"Recalculation of the copy: {res['recalc']}")
    if res.get("summary_problems"):
        print("Summary vs direct count would differ:")
        for p in res["summary_problems"]:
            print(" -", p)
    if not res.get("problems"):
        print(f"\nThe apply would exit with code {res['code']}. Values marked <at apply time> take the instant of the "
              "real apply (the date of the notes' label, the application time in the control sheet, the report date of "
              "new defects, the date in the active view's summary): they are not part of the preview token, so this "
              "preview can be applied later. To approve exact values, give the same --now to this dry run and to the "
              "apply.")
    if res.get("token"):
        print(f"Preview token: {res['token']}  (apply with --expect {res['token']}: refused if anything changed since)")


def already_text(res: dict) -> str | None:
    """What a dry run says of a batch already applied (None when it is not)."""
    if not res.get("already_applied"):
        return None
    return f"Already applied: {res['already_applied']}. " + (
        "Its formulas have no calculated value (the recalculation did not finish): applying again only recalculates them."
        if res.get("recalc_pending") else "Applying would change nothing.")


def review_text(workspace: str, batch_path: str, res: dict, proj: dict, command: str) -> str:
    """The complete review of a dry run, as Markdown: the token and everything it covers (the options, the SHA-256 of
    the batch, of project.yaml and of every declared workbook), the problems and warnings, EVERY cell with its complete
    value before and after (no cut), the counts and the command. Written from the same result the token was computed
    from, so the file and the token describe the same content and options."""
    o = res.get("options") or {}
    out = [f"# Dry run of {res['batch']}: complete review", "",
           ("Nothing was written to the workbook. This file is replaced by the next dry run of the same batch; the token "
            "below says which one it describes."), "", "## What the token covers", "",
           f"- **Token: `{res.get('token', '-')}`**: the apply with `--expect` is refused, writing nothing, if any of this changes",
           f"- Target: `{res.get('workbook')}` (platform: {res.get('platform') or 'not declared'}; from {res.get('source')})",
           f"- Target, absolute path: `{res.get('workbook_path')}` (SHA-256 `{_sha(res['workbook_path']) if res.get('workbook_path') else '-'}`)",
           (f"- Options: label {o.get('label')!r}, reported by {o.get('reported_by')!r}, recalculation "
            f"{'on' if o.get('recalc') else 'off'}, date {o.get('now')}, previous result kept in the notes: "
            f"{'yes' if o.get('keep_previous') else 'no'}"),
           f"- SHA-256 of the batch ({os.path.basename(batch_path)}): `{_sha(batch_path)}`",
           f"- SHA-256 of project.yaml: `{_sha(os.path.join(workspace, 'project.yaml'))}`"]
    out += [f"- SHA-256 of `{f}`: `{_sha(os.path.join(workspace, f))}`" for f in sorted(set(workbook_files(proj)))]
    if res.get("problems"):
        out += ["", "## Problems that stop the apply", ""] + [f"- {p}" for p in res["problems"]]
    if res.get("warnings"):
        out += ["", "## Warnings to read before approving", ""] + [f"- {w}" for w in res["warnings"]]
    if res.get("already_applied"):
        out += ["", f"## {already_text(res)}"]
    if res.get("replaced_results"):
        out += ["", "## Warning: earlier results replaced", "",
                (f"The batch replaces the result text of {len(res['replaced_results'])} case(s): "
                 f"{', '.join(res['replaced_results'])}. The workbook keeps only the new text; the earlier one stays in "
                 "git and in the run logs. `--keep-previous` keeps it in the case's notes.")]
    for key, title in (("cross_check", "Cross-check problems (the apply would leave the original untouched)"),
                       ("summary_problems", "Summary versus direct count would differ")):
        if res.get(key):
            out += ["", f"## {title}", ""] + [f"- {p}" for p in res[key]]
    cells = res.get("cells") or []
    out += ["", f"## Cells that would change ({len(cells)})", ""]
    by_sheet: dict = {}
    for c in cells:
        by_sheet.setdefault(c["sheet"], []).append(c)
    for sheet, items in by_sheet.items():
        out += [f"### {sheet}: {len(items)}", ""]
        for c in items:
            where = f"{c['sheet']}!{c['cell']}" + (f" ({c['case']})" if c.get("case") else "")
            out += [f"- `{where}`" + ("  *(takes the instant of the apply: not part of the token)*" if c["at_apply_time"] else ""),
                    "", "  before:", "", fence(c["before"]), "", "  after:", "", fence(c["after"]), ""]
    if res.get("counts_after"):
        out += ["## Counts per sheet, before → after", ""]
        for sheet, after in res["counts_after"].items():
            before = (res.get("counts_before") or {}).get(sheet)
            out.append(f"- {sheet}: {before} → {after}" + ("" if before == after else "  (changes)"))
    if res.get("new_defects"):
        out += ["", "## New defects", "", ", ".join(res["new_defects"])]
    out += ["", "## Command (only after the user approves THIS review)", "", fence(command), ""]
    return "\n".join(out)


def write_review(workspace: str, batch_path: str, res: dict, proj: dict, command: str) -> str:
    """Writes `runs/<batch>.dryrun.md` and returns its path relative to the workspace."""
    path = workspace_path(workspace, "runs", f"{res['batch']}.dryrun.md")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    atomic_write(path, review_text(workspace, batch_path, res, proj, command))
    return os.path.relpath(path, workspace)


def apply_command(workspace: str, a, token: str | None) -> str:
    """The exact command of the real apply, with the options the dry run had."""
    parts = ["python -m adapters.excel.apply", shell_word(workspace), shell_word(a.batch)]
    if getattr(a, "workbook", None):
        parts += ["--workbook", shell_word(a.workbook)]
    if a.label:
        parts += ["--label", shell_word(a.label)]
    if a.reported_by:
        parts += ["--reported-by", shell_word(a.reported_by)]
    if a.no_recalc:
        parts.append("--no-recalc")
    if a.now:
        parts += ["--now", a.now.isoformat()]
    if a.keep_previous:
        parts.append("--keep-previous")
    parts += ["--expect", token or "<token>"]
    return " ".join(parts)


def print_dry_run_brief(res: dict, cfg: dict, review: str, command: str) -> None:
    """A short card of a dry run: the target, how many cells change and where, what needs a decision, the review file
    and the command. Problems, warnings and the command are never dropped; `--detail` prints every cell."""
    import output
    lines: list[tuple[str, bool]] = [(f"DRY RUN {res['batch']}: nothing is written to the workbook", False)]
    lines += [(f"PROBLEM: {p}", True) for p in res.get("problems") or []]
    lines += [(f"Warning: {w}", True) for w in res.get("warnings") or []]
    if res.get("already_applied"):
        lines.append((already_text(res), True))
    if res.get("workbook"):
        # the destination in full and the token are never cut (technique-excel.md section 1.2)
        lines.append((f"Target: {res.get('workbook_path') or res['workbook']} ({res.get('platform') or 'platform not declared'})"
                      + (f" · token {res['token']}" if res.get("token") else ""), True))
    cells = res.get("cells") or []
    if cells:
        per: dict = {}
        for c in cells:
            per[c["sheet"]] = per.get(c["sheet"], 0) + 1
        lines.append((f"Changes: {len(cells)} cell(s): " + " · ".join(f"{s} {n}" for s, n in per.items()), False))
        moved = [s for s, after in (res.get("counts_after") or {}).items()
                 if (res.get("counts_before") or {}).get(s) != after]
        lines.append(("Statuses and totals: " + (f"change in {', '.join(moved)}" if moved else "unchanged"), False))
    if res.get("new_defects"):
        lines.append((f"New defects: {', '.join(res['new_defects'])}", False))
    if res.get("replaced_results"):
        ids = res["replaced_results"]
        lines.append(((f"Warning: the batch replaces the earlier result text of {len(ids)} case(s) "
                       f"({', '.join(ids[:5])}{'…' if len(ids) > 5 else ''}); the workbook keeps only the new one "
                       "(--keep-previous keeps the old in the notes)"), True))
    lines += [(f"Cross-check: {p}", True) for p in res.get("cross_check") or []]
    lines += [(f"Summary vs direct count: {p}", True) for p in res.get("summary_problems") or []]
    lines.append((f"Review (every value before → after, options, hashes, token): {review}", True))
    if not res.get("problems") and (not res.get("already_applied") or res.get("recalc_pending")):
        lines.append((f"Apply, after approving THAT review: {command}", True))
    for text in output.fit(lines, cfg["max_lines"], "--detail", cfg["max_cols"]):
        print(text)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Applies a batch to a workspace's workbook")
    ap.add_argument("workspace")
    ap.add_argument("batch")
    ap.add_argument("--label", help="text before this session's notes (default: [date, batch name])")
    ap.add_argument("--reported-by", help="reporter of new defects (default: excel.defects.reported_by, "
                                          "or 'Automated QA')")
    ap.add_argument("--no-recalc", action="store_true")
    ap.add_argument("--now", type=datetime.fromisoformat, metavar="YYYY-MM-DDTHH:MM:SS",
                    help="instant used in every date written, instead of the clock (rebuilds)")
    ap.add_argument("--dry-run", action="store_true",
                    help="simulate on a temporary copy: what would change, nothing written (technique-excel.md 1.1)")
    ap.add_argument("--json", action="store_true", help="with --dry-run: the result as JSON")
    ap.add_argument("--keep-previous", action="store_true",
                    help="keep the result a case already had (and its status) in the case's notes when this batch "
                         "replaces it: nothing is lost in the workbook (needs the notes column)")
    ap.add_argument("--expect", metavar="TOKEN",
                    help="the preview token of the dry run the user approved: needed to write; refused when the batch, "
                         "project.yaml, a workbook, the destination or an option changed")
    ap.add_argument("--workbook", metavar="PATH",
                    help="an explicit destination inside the workspace (instead of $QA_WORKBOOK); never ignored: refused "
                         "when invalid or when it contradicts the batch's route (technique-excel.md 1.2)")
    import output
    output.add_flags(ap)
    a = ap.parse_args(argv)
    if a.json and not a.dry_run:
        ap.error("--json goes with --dry-run")
    if a.dry_run and a.expect:
        ap.error("--expect goes with the real apply")
    try:
        if a.dry_run:
            res = dry_run(a.workspace, a.batch, a.label, a.reported_by, not a.no_recalc, a.now, a.keep_previous,
                          workbook=a.workbook)
            cfg = output.settings(_project(a.workspace), output.cli_choice(a))
            if a.json:
                print(json.dumps(res, ensure_ascii=False, indent=1, default=str))
            elif output.is_brief(cfg) and cfg["detail_files"]:
                command = apply_command(a.workspace, a, res.get("token"))
                review = write_review(a.workspace, _resolve(a.workspace, a.batch), res, _project(a.workspace), command)
                print_dry_run_brief(res, cfg, review, command)
            else:
                print_dry_run(res)
            return 4 if res["problems"] else res["code"]
        return apply(a.workspace, a.batch, a.label, a.reported_by, not a.no_recalc, a.now, a.expect, a.keep_previous,
                     workbook=a.workbook, require_token=True)
    except (InvalidBatch, ConfigError, ProjectError, OutsideWorkspace, FileNotFoundError) as e:
        print(f"\nNOTHING APPLIED -- {e}", file=sys.stderr)
        return 4


if __name__ == "__main__":
    # on Windows, output read through a pipe (e.g. Claude Code) came in cp1252 and accents arrived garbled
    for _s in (sys.stdout, sys.stderr):
        _s.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
