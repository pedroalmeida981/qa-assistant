"""
What the five write commands share (apply, add_cases, add_columns, annotate, reconcile; technique-excel.md section 1.2):
the end of a write (save, recalculate, compare the summary), the repeat of a write whose recalculation did not finish,
the text of a printed command and of a block of a review file.
"""
from __future__ import annotations

import os
import re

from .base import ExcelAdapter, InvalidBatch

EXIT_CROSS_CHECK, EXIT_RECALC, EXIT_SUMMARY = 2, 3, 5


def worst(codes) -> int:
    """The exit code of several writes: the most serious (2 not saved, 3 not recalculated, 5 summary), 0 when none."""
    codes = set(codes)
    return next((c for c in (EXIT_CROSS_CHECK, EXIT_RECALC, EXIT_SUMMARY) if c in codes), 0)


def shell_word(value) -> str:
    """A value as one word of a command to copy. Double quotes when they are enough (every shell reads them, Windows
    included); single quotes when the text has a character that is special inside double quotes."""
    text = str(value)
    windows = os.name == "nt"
    if re.fullmatch(r"[\w@%+=:,./-]+" if not windows else r"[\w@+=:,./\\-]+", text):
        return text
    if not re.search(r'["$`!\n]' if windows else r'["$`!\\\n]', text):
        return f'"{text}"'
    return "'" + text.replace("'", "'\"'\"'") + "'"


def fence(text) -> str:
    """A block of a review file: its fence is longer than any run of ~ in the text, so the text cannot close it."""
    body = "" if text is None else str(text)
    longest = max((len(m) for m in re.findall(r"~+", body)), default=0)
    mark = "~" * max(3, longest + 1)
    return f"{mark}\n{body}\n{mark}"


def warning_lines(ad: ExcelAdapter) -> list[str]:
    return [f"Warning: {w}" for w in ad.write_warnings()]


def check_name(ad: ExcelAdapter, file_id: str) -> None:
    """For a dry run: a file name already recorded with another content is refused by the write, so also here."""
    row = next((x for x in ad.applied_batches() if x.get("batch_id") == file_id), None)
    if row:
        raise InvalidBatch([(f"'{file_id}' was already written at {row['applied_at']} with a DIFFERENT content (the file was "
                            "edited after being written): new content goes in a new file, with another name")])


def recalculate(ad: ExcelAdapter, report: dict | None = None, log=print) -> int:
    """Recalculates the saved workbook and compares its summary with the direct count: 0, 3 or 5."""
    report = report if report is not None else {}
    rc = ad.recalc()
    report["recalc"] = "OK" if rc["ok"] else f"FAILED -- {rc['error']}"
    log(f"Recalculation ({rc['mechanism']}):", report["recalc"])
    if not rc["ok"]:
        log("The workbook is saved, but its formulas have no calculated value: fix the cause and run the same dry run and "
            "write again; nothing is written twice, only the recalculation is done.")
        return EXIT_RECALC
    vr = ad.check_summary()
    if vr["checked"] and vr["problems"]:
        report["summary_problems"] = vr["problems"]
        log(f"\nSummary vs direct count: {len(vr['problems'])} difference(s) -- fix the summary's FORMULAS:")
        for p in vr["problems"]:
            log(" -", p)
        return EXIT_SUMMARY
    if vr["checked"]:
        log("Summary vs direct count: it matches.")
    elif ad.cfg.get("summary"):
        log(f"Summary not checked: {vr['reason']}.")
    return 0


def save_and_recalculate(ad: ExcelAdapter, recalc: bool, saved: str = "Cross-check: 0 problems. Saved.") -> int:
    """The end of a write: cross-check, save, recalculate, summary. 0, 2 (original untouched), 3 or 5."""
    out = ad.save_if_clean()
    if not out["saved_original"]:
        print(f"\nCross-check: {len(out['problems'])} problem(s) -- ORIGINAL UNTOUCHED.")
        print(f"Result saved separately in: {out['file']}")
        for p in out["problems"]:
            print(" -", p)
        return EXIT_CROSS_CHECK
    print(saved)
    return recalculate(ad) if recalc else 0


def repeat(ad: ExcelAdapter, reason: str, recalc: bool, dry_run: bool = False) -> int:
    """Something already written is asked for again: nothing is written twice. When the formulas have no calculated value
    (the recalculation of the first time failed), only the recalculation is done."""
    if not (recalc and ad.needs_recalc()):
        print(f"{reason}. The workbook was not changed." if not dry_run else f"{reason}. A write would change nothing.")
        return 0
    if dry_run:
        print(f"{reason}. Its formulas have no calculated value (the recalculation did not finish): running the same "
              "command without --dry-run only recalculates them.")
        return 0
    print(f"{reason}. Its formulas have no calculated value (the recalculation did not finish): recalculating.")
    return recalculate(ad)
