#!/usr/bin/env python3
"""Blocks commits that contain client/company names from the personal denylist.
The list lives in ~/.qa-denylist.txt (one entry per line), outside the repository;
QA_DENYLIST points to another list (used in the tests).

Checks the path of each file and its text. Office and OpenDocument files (.xlsx,
.docx, .docm, .ods, ...) are compressed ZIPs: the text is read from inside, otherwise
a client workbook would pass unseen. Any other ZIP, gzip or tar is opened too,
recognised by its content and not by its name, and so is a file inside another.
Accents match in both Unicode forms; UTF-16 and cp1252 text is read; a term that
Office splits over several runs, or writes with entities, is put together again.

Two kinds of entry, both case-insensitive; lines starting with # are comments:
- `acme corp`       a plain entry matches anywhere, also inside a longer word (the original behaviour, unchanged).
- `word:shopx`      a whole-word entry matches only where the term is not touched by a letter or a digit on either
                    side. Hyphen, underscore, dot, slash, spaces and other punctuation are separators, so it
                    matches `shopx`, `SHOPX.`, `(shopx)`, `shopx-sim-q1`, `qa_shopx_id`, `shopx/shopx`, but not
                    `shopxes`, `bigshopx` or `KEY_SHOPXY`. Use it for a short name that is also part of common words.
                    A term with spaces (`word:shopx ledger`) is matched as written, single spaces included.
                    `word:` with nothing after it is a broken list (exit 4).

What it never does: report as clean what it did not inspect, or print the terms of the list. A match names the
term's line in the list ("term at line 3 of the list"), so the log of a hook or of a CI step never carries them.

- No list (missing, empty, or only comments): nothing is checked and it says so ("NOT CONFIGURED: client names
  were NOT checked"). A public clone has no list, so the default is exit 0; it is exit 3 when the check is
  required: with --require, with QA_DENYLIST_REQUIRE=1, or with `git config --global qa-assistant.denylistRequired
  true` (the owner's setting, which the hooks of every checkout then honour).
- A list that cannot be read or decoded is a failure (exit 4), required or not: the owner has a list and it did
  not work.
- A file that should be inspected and cannot be (unreadable, a corrupt or encrypted Office file) is a failure
  (exit 4). So is one that passes a limit (MAX_BYTES once decompressed, MAX_NESTING archives inside each other,
  MAX_MEMBERS): "NOT INSPECTED".
- A file whose format this check cannot read (PDF, legacy .doc/.xls/.ppt, 7z, rar, xz, bz2, zstd), alone or inside an
  archive, has its name checked and is listed as "content NOT inspected" in the summary. A path that is not a regular
  file is listed as skipped.

    python scripts/check_denylist.py [--require] <file> ...
Exit codes: 0 clean (or not configured, not required) - 1 a term was found - 3 not configured and required -
            4 the list or a file could not be inspected
"""
import gzip
import html
import io
import os
import re
import subprocess
import sys
import tarfile
import unicodedata
import zipfile
import zlib
from collections.abc import Iterator
from pathlib import Path

DENYLIST_PATH = Path(os.environ.get("QA_DENYLIST") or Path.home() / ".qa-denylist.txt")
# must be a ZIP: anything else under these names is a corrupt or encrypted file. Any other ZIP is recognised by its content
OFFICE_ZIP = {".xlsx", ".xlsm", ".xlsb", ".xltx", ".xltm", ".xlam", ".docx", ".docm", ".dotx", ".dotm", ".pptx", ".pptm",
              ".potx", ".potm", ".ppsx", ".ppsm", ".ods", ".odt", ".odp", ".odg", ".zip"}
NOT_READABLE_FORMATS = {".pdf", ".doc", ".xls", ".ppt"}     # the name is checked; the content is not inspected
NOT_READABLE_START = (b"%PDF", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", b"7z\xbc\xaf\x27\x1c", b"Rar!\x1a\x07", b"\xfd7zXZ\x00",
                      b"BZh", b"\x28\xb5\x2f\xfd")
ZIP_START = (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")
MAX_BYTES = 100 * 1024 * 1024       # decompressed, per file given to the check
MAX_NESTING = 5                     # archives inside archives
MAX_MEMBERS = 20_000
# markup inside one paragraph or cell: removed. Any other tag separates, so two cells never make a term together
INLINE_TAGS = {"r", "t", "span", "prooferr", "bookmarkstart", "bookmarkend", "hyperlink", "ins", "del", "deltext",
               "smarttag", "lastrenderedpagebreak", "commentrangestart", "commentrangeend", "s"}
# the name has a limit and an end: a long run of letters after a "<" is read once, not once per letter
TAG = re.compile(r"<(/?)(?:[\w.-]{1,64}:)?([\w.-]{1,64})(?![\w.-])[^<>]*?(/?)>")
TRUTHY = {"1", "true", "yes", "on"}


class DenylistUnreadable(Exception):
    """The list exists and could not be read or decoded."""


class LimitReached(Exception):
    """The file is larger, once decompressed, or more nested than this check inspects."""


def folded(text: str) -> str:
    """The form in which the terms and the text are compared: lower case, accents composed (macOS writes them apart)."""
    return unicodedata.normalize("NFC", text.lower())


WORD_PREFIX = "word:"


class Term:
    """One entry of the list: a plain substring, or a whole word (`word:` prefix). Never printed."""

    def __init__(self, text: str, whole_word: bool = False):
        self.text = text
        self.whole_word = whole_word
        # a letter or a digit next to the term makes it part of a longer word; anything else is a separator
        self.pattern = re.compile(rf"(?<![^\W_]){re.escape(text)}(?![^\W_])", re.IGNORECASE) if whole_word else None

    def found_in(self, lower_text: str) -> bool:
        return bool(self.pattern.search(lower_text)) if self.pattern else self.text in lower_text

    def mask(self, value: str, replacement: str) -> str:
        if self.pattern:
            return self.pattern.sub(replacement, value)
        return re.sub(re.escape(self.text), replacement, value, flags=re.IGNORECASE)


def parse_entry(line: str) -> Term:
    entry = folded(line.strip())
    if entry.startswith(WORD_PREFIX):
        word = entry[len(WORD_PREFIX):].strip()
        if not word:
            raise ValueError("a whole-word entry without a term")
        return Term(word, whole_word=True)
    return Term(entry)


def load_denylist():
    """(terms, why): terms is [(line number, Term)]; why says what was wrong with a list with no terms."""
    if not DENYLIST_PATH.exists():
        return [], "missing"
    try:
        lines = DENYLIST_PATH.read_text(encoding="utf-8-sig").splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        raise DenylistUnreadable(type(exc).__name__) from exc
    terms = []
    for n, line in enumerate(lines, 1):
        if not line.strip() or line.strip().startswith("#"):
            continue
        try:
            terms.append((n, parse_entry(line)))
        except ValueError as exc:
            raise DenylistUnreadable(f"line {n}: {exc}") from exc
    return terms, ("" if terms else "empty")


def required(args) -> bool:
    if "--require" in args or os.environ.get("QA_DENYLIST_REQUIRE", "").strip().lower() in TRUTHY:
        return True
    try:
        out = subprocess.run(["git", "config", "--get", "qa-assistant.denylistRequired"], capture_output=True,
                             text=True, check=False, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return out.strip().lower() in TRUTHY


def decoded(data: bytes) -> Iterator[str]:
    """The text of some bytes, in every encoding it may have: a term must be found in one of them."""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        yield data.decode("utf-16", errors="ignore")
        yield data.decode("utf-8", errors="ignore")         # the two bytes alone do not make it UTF-16
        return
    try:
        text = data.decode("utf-8-sig")
        if "\0" not in text:
            yield text
            return
    except UnicodeDecodeError:
        yield data.decode("cp1252", errors="replace")
    yield data.decode("utf-8", errors="ignore")
    if b"\0" in data:           # UTF-16 with no mark, or strings inside a binary record (.xlsb): they start anywhere
        yield data.decode("utf-16-le", errors="ignore")
        yield data[1:].decode("utf-16-le", errors="ignore")


def without_markup(text: str) -> str:
    """The text of an XML part as a person reads it: the runs of a paragraph joined, everything else apart."""
    in_properties = False           # <w:rPr>...</w:rPr>: the format of a run, between the pieces of a word

    def replaced(m: re.Match) -> str:
        nonlocal in_properties
        closes, name, empty = m.group(1), m.group(2).lower(), m.group(3)
        if name == "rpr":
            in_properties = not closes and not empty
            return ""
        return "" if in_properties or name in INLINE_TAGS else "\n"

    return html.unescape(TAG.sub(replaced, text))


def texts(name: str, data: bytes, not_read: list[str], budget: list[int], nesting: int = 0) -> Iterator[str]:
    """Every text in a file's bytes, archives opened. `not_read` gets the names of the parts in a format this check
    cannot read. Raises LimitReached, or the error of a broken archive."""
    suffix = os.path.splitext(name)[1].lower()
    if suffix in NOT_READABLE_FORMATS or data.startswith(NOT_READABLE_START):
        not_read.append(name)
        if b"\0" not in data:       # a text that only starts like one of them is still a text
            yield from decoded(data)
        return
    is_zip = data.startswith(ZIP_START) or suffix in OFFICE_ZIP
    is_gzip = data.startswith(b"\x1f\x8b")
    is_tar = data[257:262] == b"ustar"
    if not (is_zip or is_gzip or is_tar):
        for text in decoded(data):
            yield text
            if text.lstrip("\ufeff \t\r\n").startswith("<"):
                yield html.unescape(text)
                yield without_markup(text)
        return
    if nesting >= MAX_NESTING:
        raise LimitReached(f"more than {MAX_NESTING} archives inside each other")

    def read(stream) -> bytes:
        content = stream.read(budget[0] + 1)
        budget[0] -= len(content)
        if budget[0] < 0:
            raise LimitReached(f"more than {MAX_BYTES // 1024 // 1024} MB once decompressed")
        return content

    def count() -> None:
        budget[1] -= 1
        if budget[1] < 0:
            raise LimitReached(f"more than {MAX_MEMBERS} files inside")

    if is_zip:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            yield from decoded(z.comment)
            for info in z.infolist():
                count()
                yield info.filename
                yield from decoded(info.comment)
                if not info.is_dir():
                    with z.open(info) as stream:
                        content = read(stream)
                    yield from texts(info.filename, content, not_read, budget, nesting + 1)
    elif is_gzip:
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as stream:
            content = read(stream)
        yield from texts(name.removesuffix(".gz"), content, not_read, budget, nesting + 1)
    else:
        with tarfile.open(fileobj=io.BytesIO(data)) as t:
            for info in t:
                count()
                yield info.name
                stream = t.extractfile(info) if info.isfile() else None
                if stream:
                    yield from texts(info.name, read(stream), not_read, budget, nesting + 1)


def masked(filename: str, denylist) -> str:
    """The path as it may be shown: a term inside a file name is replaced, so the log never carries it."""
    filename = unicodedata.normalize("NFC", filename)
    for lineno, term in denylist:
        filename = term.mask(filename, f"<term {lineno}>")
    return filename


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    files = [a for a in args if a != "--require"]
    must = required(args)
    try:
        denylist, why = load_denylist()
    except DenylistUnreadable as exc:
        print(f"denylist UNREADABLE ({exc} reading the list): client names were NOT checked", file=sys.stderr)
        return 4
    if not denylist:
        print(f"denylist NOT CONFIGURED (the list is {why}): client names were NOT checked"
              + (" -- required here, so this is a failure" if must else ""), file=sys.stderr)
        return 3 if must else 0

    found = False
    checked = 0
    unverified, name_only, skipped = [], [], []
    for filename in files:
        path = Path(filename)
        if not path.is_file():
            skipped.append(filename)
            continue
        name = folded(filename.replace("\\", "/"))
        for lineno, term in denylist:
            if term.found_in(name):
                print(f"BLOCKED: a term (line {lineno} of the list) is in the name/path {masked(filename, denylist)}")
                found = True
        parts, matches = [], set()
        try:
            for text in texts(path.name, path.read_bytes(), parts, [MAX_BYTES, MAX_MEMBERS]):
                lower = folded(text)
                matches.update(lineno for lineno, term in denylist if lineno not in matches and term.found_in(lower))
        except LimitReached as exc:
            unverified.append((filename, f"NOT INSPECTED to the end: {exc}"))
        except (OSError, zipfile.BadZipFile, tarfile.TarError, zlib.error, EOFError, RuntimeError, NotImplementedError,
                ValueError) as exc:
            # not read, not clean: said apart from a match, and it fails the check
            unverified.append((filename, type(exc).__name__))
        else:
            if parts:
                inside = [p for p in parts if p != path.name]
                name_only.append((filename, inside))
            checked += parts != [path.name]
        for lineno in sorted(matches):
            print(f"BLOCKED: a term (line {lineno} of the list) found in {masked(filename, denylist)}")
            found = True

    for filename, why in unverified:
        print(f"NOT VERIFIED: {masked(filename, denylist)} could not be read ({why}); its content was NOT checked", file=sys.stderr)
    for filename, inside in name_only:
        what = f"{masked(filename, denylist)}{' > ' + masked(', '.join(inside[:5]), denylist) if inside else ''}"
        more = f" and {len(inside) - 5} more" if len(inside) > 5 else ""
        print(f"content NOT inspected: {what}{more} (format this check cannot read; its name was checked)", file=sys.stderr)
    for filename in skipped:
        print(f"skipped: {masked(filename, denylist)} is not a regular file (deleted, a link or a folder)", file=sys.stderr)

    if found:
        print("\nCommit refused: remove these references before continuing.")
        return 1
    if unverified:
        print("\nCommit refused: a file could not be inspected, so it cannot be called clean.", file=sys.stderr)
        return 4
    extra = f" ({len(name_only)} name-only, {len(skipped)} skipped)" if name_only or skipped else ""
    print(f"denylist: {len(denylist)} term(s) checked in {checked} file(s){extra}: clean")
    return 0


if __name__ == "__main__":
    # on Windows, output read through a pipe (e.g. Claude Code) came in cp1252 and accents arrived garbled
    for _s in (sys.stdout, sys.stderr):
        _s.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
