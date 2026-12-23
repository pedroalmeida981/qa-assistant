"""
What a workbook file holds that a save would lose, and whether it can be written now (technique-excel.md sections 1.2
and 2.1). Read only: it opens the .xlsx package (a zip) and never changes it.

- `refusal(path)`: why this workbook is never written (a macro workbook), or None.
- `lock_file(path)`: the lock file Excel or LibreOffice leaves next to an open workbook, or None.
- `not_kept(path)`: what openpyxl drops when it saves the file, one line per kind and sheet. openpyxl says nothing about
  most of it, and a list of changed cells cannot show it.
- `put_in_place(new, path, seen)`: the one way a written workbook takes the place of the old one.
- `restore_links(original, converted)`: the targets of the external links, as they were before a recalculation in
  a temporary folder.
"""
from __future__ import annotations

import contextlib
import hashlib
import html
import importlib.util
import os
import posixpath
import re
import shutil
import tempfile
import time
import zipfile
from urllib.parse import unquote
from xml.etree import ElementTree

MACRO_EXTENSION = ".xlsm"
_REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
# what a sheet's own XML holds under the 2009+ extensions, which openpyxl does not read
_SHEET_PARTS = ((rb"<x14:dataValidation[\s>]", "list or data validation(s) in the newer format (e.g. a list on another sheet)"),
                (rb"<x14:conditionalFormatting[\s>]", "conditional format(s) in the newer format"),
                (rb"<x14:sparklineGroup[\s>]", "group(s) of sparklines"),
                (rb"<x14:slicer[\s>]", "slicer list(s)"))
_SHAPE = re.compile(rb"<(?:\w+:)?(?:sp|grpSp|cxnSp)[\s>]")
_PICTURE = re.compile(rb"<(?:\w+:)?pic[\s>]")
_FALLBACK = re.compile(rb"<mc:Fallback>.*?</mc:Fallback>|<mc:Fallback\s*/>", re.DOTALL)
_CELL = re.compile(rb"<c\s([^>]*[^/>])>(.*?)</c>", re.DOTALL)       # a self-closed cell is empty
_LINK_TARGET = re.compile(rb'(\bTarget=")([^"]*)(")')


def refusal(path: str) -> str | None:
    """A macro workbook is never written: openpyxl and the recalculation would remove its macros."""
    if os.path.splitext(os.path.realpath(path))[1].lower() == MACRO_EXTENSION or \
            os.path.splitext(path)[1].lower() == MACRO_EXTENSION:
        return (f"{os.path.basename(path)} is a macro workbook (.xlsm): a write would remove its macros, so it is only "
                "read. Save a copy as .xlsx in Excel, use that copy as the QA workbook (excel.file or excel.workbooks in "
                "project.yaml) and run the dry run again")
    return None


def lock_file(path: str) -> str | None:
    """The lock file of a workbook that is open: `~$<name>` (Excel) or `.~lock.<name>#` (LibreOffice), next to the path
    given or next to the real file when the path is a link."""
    for place in dict.fromkeys((os.path.abspath(path), os.path.realpath(path))):
        folder, name = os.path.split(place)
        for lock in (f"~${name}", f".~lock.{name}#"):
            if os.path.exists(os.path.join(folder, lock)):
                return os.path.join(folder, lock)
    return None


def _rels(z: zipfile.ZipFile, part: str) -> dict:
    """{id: (type, absolute part name)} of a part's relationships ({} when it has none)."""
    folder, name = posixpath.split(part)
    try:
        root = ElementTree.fromstring(z.read(f"{folder}/_rels/{name}.rels"))
    except KeyError:
        return {}
    out = {}
    for rel in root:
        target = rel.get("Target") or ""
        if rel.get("TargetMode") != "External":
            target = posixpath.normpath(posixpath.join("/", folder, target)).lstrip("/")
        out[rel.get("Id")] = (rel.get("Type") or "", target)
    return out


def _sheets(z: zipfile.ZipFile) -> list[tuple[str, str]]:
    """(sheet name, part) of every worksheet."""
    rels = _rels(z, "xl/workbook.xml")
    root = ElementTree.fromstring(z.read("xl/workbook.xml"))
    out = []
    for el in root.iter():
        if el.tag.rpartition("}")[2] == "sheet":
            kind, part = rels.get(el.get(_REL), ("", ""))
            if kind.endswith("/worksheet"):
                out.append((el.get("name") or "?", part))
    return out


def _rich_strings(z: zipfile.ZipFile) -> set[int]:
    """The shared strings with a part of the text formatted on its own."""
    try:
        data = z.read("xl/sharedStrings.xml")
    except KeyError:
        return set()
    return {n for n, si in enumerate(re.findall(rb"<si>(.*?)</si>|<si\s*/>", data, re.DOTALL)) if b"<rPr>" in si}


def _rich_cells(xml: bytes, rich: set[int]) -> list[str]:
    out = []
    if not rich and b"<is>" not in xml:
        return out
    for attrs, body in _CELL.findall(xml):
        inline = b"<is>" in body and b"<rPr>" in body
        value = re.search(rb"<v>(\d+)</v>", body) if b't="s"' in attrs else None
        if inline or (value and int(value.group(1)) in rich):
            ref = re.search(rb'\br="([A-Z]+\d+)"', attrs)
            out.append(ref.group(1).decode() if ref else "?")
    return out


def _drawing_losses(z: zipfile.ZipFile, part: str) -> tuple[int, int]:
    """(shapes and text boxes, pictures that cannot be kept) of a drawing. Charts are kept; pictures only when Pillow is
    installed and can read their format."""
    try:
        xml = _FALLBACK.sub(b"", z.read(part))
    except KeyError:
        return 0, 0
    pictures = len(_PICTURE.findall(xml))
    if importlib.util.find_spec("PIL") is not None:
        pictures = sum(1 for kind, target in _rels(z, part).values()
                       if kind.endswith("/image") and target.lower().endswith((".emf", ".wmf", ".svg")))
    return len(_SHAPE.findall(xml)), pictures


def _sheet_losses(z: zipfile.ZipFile, part: str, rich: set[int]) -> list[str]:
    xml = z.read(part)
    out = [f"{n} {what}" for pattern, what in _SHEET_PARTS if (n := len(re.findall(pattern, xml)))]
    shapes = pictures = threads = 0
    for kind, target in _rels(z, part).values():
        if kind.endswith("/drawing"):
            s, p = _drawing_losses(z, target)
            shapes, pictures = shapes + s, pictures + p
        elif kind.endswith("/threadedComment"):
            threads += 1
    if shapes:
        out.append(f"{shapes} shape(s) or text box(es)")
    if pictures:
        out.append(f"{pictures} picture(s)")
    if threads:
        out.append("the threads of its comments (they stay as plain notes)")
    cells = _rich_cells(xml, rich)
    if cells:
        shown = ", ".join(cells[:5]) + (", ..." if len(cells) > 5 else "")
        out.append(f"the format of a part of the text in {len(cells)} cell(s) ({shown}); the text stays")
    return out


def not_kept(path: str) -> list[str]:
    """What the next save of this workbook loses, one line per sheet and kind ([] = nothing known). A check that cannot
    be made says so: it never stops a write that worked before."""
    try:
        with zipfile.ZipFile(path) as z:
            rich = _rich_strings(z)
            return [f"'{name}': {what}" for name, part in _sheets(z) for what in _sheet_losses(z, part, rich)]
    except (OSError, KeyError, ValueError, zipfile.BadZipFile, ElementTree.ParseError) as e:
        return [f"could not check what the save keeps ({type(e).__name__}): compare the workbook by eye after the write"]


def write_warnings(path: str) -> list[str]:
    """What the user should know before approving a write to this workbook (shown by every dry run and every write)."""
    out = []
    if os.path.islink(path):
        out.append(f"{os.path.basename(path)} is a link: the file written is {os.path.realpath(path)}")
    lock = lock_file(path)
    if lock:
        out.append(f"the workbook looks open ({lock} exists): the write is refused until it is closed")
    return out + [f"the save does not keep, in {line}" for line in not_kept(path)]


def locked(path: str) -> str | None:
    """Why the workbook cannot be written now, because it is open, or None."""
    lock = lock_file(path)
    if not lock:
        return None
    return (f"{os.path.basename(path)} looks open in Excel or LibreOffice ({lock} exists): close the workbook and run the "
            "same command again. If it is not open anywhere, that file was left by a crash and can be deleted")


# ----------------------------------------------------------------------
# Putting a written workbook in place
# ----------------------------------------------------------------------

class Changed(RuntimeError):
    """The workbook was opened or changed by someone else since it was read: nothing was replaced."""


def digest(path: str) -> str:
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def put_in_place(new: str, path: str, seen: str | None = None) -> None:
    """`new` (a file in the folder of the real workbook) takes the place of `path` in one step, with the permissions the
    old file had. A link is followed: the real file is replaced and the link stays. With `seen` (the digest of the
    workbook when it was read) it refuses to replace a file that changed since, or that was opened meanwhile."""
    real = os.path.realpath(path)
    if os.path.exists(real):
        shutil.copymode(real, new)
        if seen is not None:
            busy = locked(path)
            if busy:
                raise Changed(busy)
            if digest(real) != seen:
                raise Changed(f"{path} changed while it was being written (saved by another program): its new content was "
                              "kept and this write was dropped. Run the dry run again")
    for n in range(20):         # Windows: a reader holding the file for a moment
        try:
            os.replace(new, real)
            return
        except PermissionError:
            if n == 19:
                raise
            time.sleep(0.05)


# ----------------------------------------------------------------------
# External links after a recalculation in a temporary folder
# ----------------------------------------------------------------------

def _link_targets(path: str) -> dict:
    """{part: raw target} of the external links of a workbook."""
    out = {}
    with zipfile.ZipFile(path) as z:
        for name in z.namelist():
            if name.startswith("xl/externalLinks/_rels/"):
                found = _LINK_TARGET.search(z.read(name))
                if found:
                    out[name] = found.group(2)
    return out


def _absolute(target: bytes, folder: str) -> str:
    """The file a raw link target names, seen from `folder`; the text itself for a web address."""
    text = unquote(html.unescape(target.decode("utf-8")))
    if text.startswith("file:"):
        text = re.sub(r"^file:/*", "/", text)
    elif re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]+:", text):
        return text
    return os.path.normpath(os.path.join(folder, text.replace("\\", "/")))


def restore_links(original: str, converted: str) -> None:
    """LibreOffice writes a relative link of the workbook as a path to the temporary folder it worked in, which is gone
    afterwards. Every link of `converted` that names the same file as one of `original` gets the target it had."""
    try:
        before = _link_targets(original)
    except zipfile.BadZipFile:      # not a workbook: the recalculation itself says so
        return
    if not before:
        return
    folders = {os.path.dirname(os.path.abspath(original)), os.path.dirname(os.path.realpath(original))}
    known = {_absolute(raw, folder): raw for raw in before.values() for folder in folders}
    changes = {}
    for part, raw in _link_targets(converted).items():
        want = known.get(_absolute(raw, "/"))       # LibreOffice climbs to the root first: ../../../var/...
        if want is not None and want != raw:
            changes[part] = want
    if not changes:
        return
    fd, tmp = tempfile.mkstemp(suffix=".xlsx", dir=os.path.dirname(os.path.abspath(converted)))
    os.close(fd)
    try:
        with zipfile.ZipFile(converted) as src, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as dst:
            for item in src.infolist():
                data = src.read(item.filename)
                if item.filename in changes:
                    data = _LINK_TARGET.sub(lambda m, new=changes[item.filename]: m.group(1) + new + m.group(3), data, count=1)
                dst.writestr(item, data)
        os.replace(tmp, converted)
    finally:
        with contextlib.suppress(OSError):
            os.remove(tmp)
