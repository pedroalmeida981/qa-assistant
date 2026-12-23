"""
What `_arquivo/` holds that nobody wrote down (technique-workspaces.md §4.2). Read only: it never deletes.

    python scripts/archive_check.py <workspace> [--days 30]

Lists every top-level item of `<project folder>/_arquivo/` that has no row in `_arquivo/INDICE.md` and is older than
--days: the candidates to delete, with their size. A row is for the name in its first cell (several with a comma; a path
inside a folder keeps the folder). An item with a row is kept until its `Delete after` date has passed (a `YYYY-MM-DD`
in the last cell; no date, or one that does not exist, keeps it); a date anywhere else says nothing, and the rest of the
index is free text. Exit codes: 0 listed, 2 the workspace is not the repo/ folder of a project folder.
"""
from __future__ import annotations

import argparse
import datetime
import os
import re
import sys
import unicodedata

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


def size(path: str) -> int:
    if os.path.isfile(path) or os.path.islink(path):
        return os.lstat(path).st_size
    return sum(os.lstat(os.path.join(d, f)).st_size for d, _, files in os.walk(path) for f in files)


def _name(text: str) -> str:
    """A name to compare: an index typed on another computer may keep é in two characters."""
    return unicodedata.normalize("NFC", text)


def index_rows(path: str) -> list[tuple[set[str], set[str], list[str]]]:
    """[(the items a row is for, the folders it names something inside of, the dates of its last cell)]."""
    if not os.path.isfile(path):
        return []
    with open(path, encoding="utf-8-sig", errors="replace") as f:
        lines = [line.strip() for line in f if line.lstrip().startswith("|")]
    out = []
    for line in lines:
        cells = [c.strip() for c in re.split(r"(?<!\\)\|", line.strip("|"))]
        whole = _name(cells[0].strip("`").strip()).removeprefix("./").removeprefix("_arquivo/").rstrip("/")
        names, inside = {whole}, set()
        for part in cells[0].split(","):
            part = _name(part.strip().strip("`").strip()).removeprefix("./").removeprefix("_arquivo/").rstrip("/")
            (inside if "/" in part else names).add(part.split("/")[0])
        out.append((names, inside, DATE.findall(cells[-1]) if len(cells) > 1 else []))
    return out


def _date(text: str) -> datetime.date | None:
    try:
        return datetime.date.fromisoformat(text)
    except ValueError:
        return None


def candidates(archive: str, today: datetime.date, days: int) -> list[tuple[str, int, str]]:
    rows = index_rows(os.path.join(archive, "INDICE.md"))
    out = []
    for name in sorted(os.listdir(archive)):
        if name == "INDICE.md" or name.startswith("."):
            continue
        path = os.path.join(archive, name)
        mine = [dates for names, _, dates in rows if _name(name) in names]
        if mine:
            dates = [_date(d) for row in mine for d in row]
            if dates and None not in dates and max(dates) < today:
                out.append((name, size(path), f"index date {max(dates)} has passed"))
            continue
        if any(_name(name) in inside for _, inside, _ in rows):
            continue
        age = (today - datetime.date.fromtimestamp(os.lstat(path).st_mtime)).days
        if age > days:
            out.append((name, size(path), f"not in INDICE.md, {age} days old"))
    return out


def invalid_dates(archive: str) -> list[str]:
    """The `Delete after` dates that do not exist: their items are kept, and someone has to correct the row."""
    return [f"{', '.join(sorted(names | inside))}: {d} is not a date" for names, inside, dates
            in index_rows(os.path.join(archive, "INDICE.md")) for d in dates if _date(d) is None]


def main(argv: list[str] | None = None, today: datetime.date | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("workspace")
    ap.add_argument("--days", type=int, default=30)
    a = ap.parse_args(argv)
    ws = os.path.abspath(a.workspace)
    if os.path.basename(ws) != "repo":
        print("STOP: the workspace must be the repo/ folder of a project folder (technique-workspaces.md §4.2)")
        return 2
    archive = os.path.join(os.path.dirname(ws), "_arquivo")
    if not os.path.isdir(archive):
        print("no _arquivo/ beside the workspace: nothing to check")
        return 0
    found = candidates(archive, today or datetime.date.today(), a.days)
    for name, nbytes, why in found:
        print(f"candidate: {name}  {nbytes / 1048576:.1f} MB  ({why})")
    for problem in invalid_dates(archive):
        print(f"WARNING: INDICE.md, {problem}: the item is kept; correct the row")
    print(f"{len(found)} candidate(s) to delete; nothing was deleted")
    return 0


if __name__ == "__main__":
    # on Windows, output read through a pipe (e.g. Claude Code) came in cp1252 and accents arrived garbled
    for _s in (sys.stdout, sys.stderr):
        _s.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
