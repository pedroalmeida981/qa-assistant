"""
What a change to the automated cases of a workspace can hide (procedures/rules.md §19). Read only.

    python scripts/spec_guard.py <workspace> check [--base REF] [--json] [FILE ...]
    python scripts/spec_guard.py <workspace> changed [--base REF]

The files are the Playwright specs of `<workspace>/e2e/` (`*.spec.ts`, `*.spec.js`, `node_modules/` left out) and
`playwright.config.*`, and the Maestro flows of `mobile.flows` in project.yaml (`*.yaml`; helpers `_*.yaml` are read
for weakening but not for a missing assertion). Each is compared with its version at the workspace's git base
(`--base`, default `HEAD`); a file that is new, or a workspace that is not a git repository or has no commit yet, is
compared with nothing. A `--base` that does not exist is wrong usage. Comments are not read as code.

`check` lists, per file, the findings a fresh-context review must justify:

- `assertion-removed`: an assertion of the base, with all its lines, is no longer there (removed or changed);
- `file-removed`: a spec, config or flow of the base is no longer there (deleted or renamed: the new name counts as new);
- `no-assertion`: a Playwright test with no `expect`, or a flow whose last step is not an assertion;
- `skip-added`: `test.skip`, `.fixme`, `.only`, `test.fail` or `optional: true` added;
- `timeout-raised`: a timeout value added or raised (`timeout:`, `setTimeout(`);
- `retries-raised`: a `retries:` value added or raised;
- `fixed-wait`: `waitForTimeout(` added;
- `soft-assertion`: `expect.soft(` added.

`changed` prints the new and changed files, one per line, relative to the workspace: the ones that run three times
before their first result is recorded (a deleted file is only a finding of `check`: it cannot run).

Exit codes: 0 nothing found (check) or listed (changed); 1 findings to review; 2 wrong usage.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from common import ProjectError, read_project

NOT_OURS = ("node_modules", "test-results", "playwright-report")
PW_ASSERT = re.compile(r"\bexpect(?:\.(?:soft|poll))?\s*\(")
FLOW_ASSERT = re.compile(r"^\s*-\s*(assert\w*|extendedWaitUntil)\b")
PW_SKIP = re.compile(r"\btest(?:\.describe)?\.(?:skip|fixme|only|fail)\s*\(|\.only\s*\(")
FLOW_SKIP = re.compile(r"\boptional\s*:\s*true\b")
TIMEOUT = re.compile(r"(?:\btimeout\s*:\s*|setTimeout\s*\(\s*)([\d_]+(?:\s*\*\s*[\d_]+)*)")
RETRIES = re.compile(r"\bretries\s*:\s*[^,\n]*?(\d+)")
FIXED_WAIT = re.compile(r"\bwaitForTimeout\s*\(")
SOFT = re.compile(r"\bexpect\.soft\s*\(")
PW_TEST = re.compile(r"(?<![\w.])test\s*\(\s*([\"'`])(.*?)\1")


class UsageError(Exception):
    pass


def _numbers(pattern: re.Pattern, text: str) -> list[int]:
    """The values, a product such as `60 * 1000` worked out."""
    return [math.prod(int(n.replace("_", "")) for n in m.group(1).split("*")) for m in pattern.finditer(text)]


def _literal_end(text: str, i: int) -> int:
    """The end of the string, template or regular expression that starts at `i`; `i` when none does."""
    quote = text[i]
    if quote == "/":
        k = i - 1
        while k >= 0 and text[k] in " \t\r\n":
            k -= 1
        if k >= 0 and text[k] not in "(,=:[!&|?{};>":      # after a value it is a division
            return i
    elif quote not in "'\"`":
        return i
    j, in_class = i + 1, False
    while j < len(text):
        c = text[j]
        if c == "\\":
            j += 2
            continue
        if c == "\n" and quote != "`":
            return i if quote == "/" else j
        if quote == "/" and c in "[]":
            in_class = c == "["
        elif c == quote and not in_class:
            return j + 1
        j += 1
    return len(text)


def _code(text: str, kind: str) -> str:
    """The text without its comments: a commented-out assertion checks nothing. The lines stay where they are."""
    if kind == "flow":
        return "\n".join("" if line.lstrip().startswith("#") else line for line in text.split("\n"))
    out, i = [], 0
    while i < len(text):
        if text.startswith("//", i):
            end = text.find("\n", i)
            i = len(text) if end < 0 else end
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            end = len(text) if end < 0 else end + 2
            out.append("\n" * text.count("\n", i, end) or " ")
            i = end
        else:
            end = max(_literal_end(text, i), i + 1)
            out.append(text[i:end])
            i = end
    return "".join(out)


def _closed(text: str, i: int) -> int:
    """The position after the bracket that closes the one at `i`; the end of the line when nothing closes it."""
    depth, j = 0, i
    while j < len(text):
        if text[j] in "([{":
            depth += 1
        elif text[j] in ")]}":
            depth -= 1
            if not depth:
                return j + 1
        j = max(_literal_end(text, j), j + 1)
    end = text.find("\n", i)
    return len(text) if end < 0 else end


CHAIN = re.compile(r"\s*\??\.\s*\w+\s*(\()?")


def _assertions(text: str, kind: str) -> list[str]:
    """Each assertion whole, on one line: a Playwright `expect(...)` with its chain up to the end of its last line, a
    Maestro command with the lines indented below it."""
    out = []
    if kind == "flow":
        lines = text.split("\n")
        for i, line in enumerate(lines):
            if not FLOW_ASSERT.match(line):
                continue
            dash, end = len(line) - len(line.lstrip()), i + 1
            while end < len(lines) and (not lines[end].strip() or len(lines[end]) - len(lines[end].lstrip()) > dash):
                end += 1
            out.append(" ".join(" ".join(lines[i:end]).split()))
        return out
    pos = 0
    while m := PW_ASSERT.search(text, pos):
        end = _closed(text, m.end() - 1)
        while c := CHAIN.match(text, end):
            end = _closed(text, c.end() - 1) if c.group(1) else c.end()
        start, pos = text.rfind("\n", 0, m.start()) + 1, text.find("\n", end)
        pos = len(text) if pos < 0 else pos
        out.append(" ".join(text[start:pos].split()))
    return out


def _lines(pattern: re.Pattern, text: str) -> list[str]:
    return [" ".join(line.split()) for line in text.splitlines() if pattern.search(line)]


def _raised(before: list[int], after: list[int]) -> list[int]:
    """The values of `after` above every value of `before`; all of them when `before` has none (added)."""
    top = max(before, default=None)
    return [v for v in after if top is None or v > top]


def _added_lines(pattern: re.Pattern, before: str, after: str) -> list[str]:
    old = _lines(pattern, before)
    out = []
    for line in _lines(pattern, after):
        if line in old:
            old.remove(line)
        else:
            out.append(line)
    return out


def playwright_tests_without_assertion(text: str) -> list[str]:
    """The titles of the tests whose body (up to the next test) has no `expect(`."""
    found = list(PW_TEST.finditer(text))
    out = []
    for i, m in enumerate(found):
        end = found[i + 1].start() if i + 1 < len(found) else len(text)
        if not PW_ASSERT.search(text[m.end():end]):
            out.append(m.group(2))
    return out


def flow_ends_without_assertion(text: str) -> bool:
    """Whether the last command of a flow (after its `---` header) is not an assertion."""
    body = text.split("\n---", 1)[1] if "\n---" in text or text.startswith("---") else text
    commands = [line for line in body.splitlines() if re.match(r"^-\s*\S", line)]
    return bool(commands) and not FLOW_ASSERT.match(commands[-1])


def findings(before: str, after: str, kind: str, helper: bool = False) -> list[dict]:
    """What the change from `before` to `after` can hide. `kind` is "playwright", "config" or "flow"."""
    out: list[dict] = []

    def add(rule: str, detail: str) -> None:
        out.append({"rule": rule, "detail": detail})

    before, after = _code(before, kind), _code(after, kind)
    if kind != "config":
        kept = _assertions(after, kind)
        for line in _assertions(before, kind):
            if line in kept:
                kept.remove(line)
            else:
                add("assertion-removed", line)
    if kind == "playwright":
        for title in playwright_tests_without_assertion(after):
            add("no-assertion", title)
    elif kind == "flow" and not helper and flow_ends_without_assertion(after):
        add("no-assertion", "the last step is not an assertion")
    skip = FLOW_SKIP if kind == "flow" else PW_SKIP
    for line in _added_lines(skip, before, after):
        add("skip-added", line)
    # in Playwright 0 is no limit at all, the longest one; in a flow it is only zero milliseconds
    longest = 0 if kind == "flow" else math.inf
    for value in _raised([v or longest for v in _numbers(TIMEOUT, before)], [v or longest for v in _numbers(TIMEOUT, after)]):
        add("timeout-raised", "0 (no limit)" if value == math.inf else str(value))
    for value in _raised(_numbers(RETRIES, before), _numbers(RETRIES, after)):
        add("retries-raised", str(value))
    if kind != "flow":
        for line in _added_lines(FIXED_WAIT, before, after):
            add("fixed-wait", line)
        for line in _added_lines(SOFT, before, after):
            add("soft-assertion", line)
    return out


def kind_of(rel: str) -> str:
    name = os.path.basename(rel)
    if name.startswith("playwright.config."):
        return "config"
    return "flow" if name.endswith((".yaml", ".yml")) else "playwright"


def files(workspace: str) -> list[str]:
    """The specs, the Playwright config and the flows of the workspace, relative to it."""
    out = []
    e2e = os.path.join(workspace, "e2e")
    if os.path.isdir(e2e):
        for root, dirs, names in os.walk(e2e):
            dirs[:] = [d for d in dirs if d not in NOT_OURS]
            for n in names:
                if re.search(r"\.spec\.[jt]s$", n) or (root == e2e and n.startswith("playwright.config.")):
                    out.append(os.path.relpath(os.path.join(root, n), workspace))
    flows = flows_folder(workspace)
    if flows and os.path.isdir(os.path.join(workspace, flows)):
        for root, _, names in os.walk(os.path.join(workspace, flows)):
            out += [os.path.relpath(os.path.join(root, n), workspace) for n in names if n.endswith((".yaml", ".yml"))]
    return sorted(out)


def flows_folder(workspace: str) -> str | None:
    """`mobile.flows`; None without a project.yaml (only e2e/ is read). UsageError when project.yaml cannot be read:
    its flows would be left out in silence."""
    try:
        proj = read_project(workspace)
    except FileNotFoundError:
        return None
    except (ProjectError, OSError) as e:
        raise UsageError(str(e)) from None
    mobile = proj.get("mobile") if isinstance(proj.get("mobile"), dict) else {}
    return str(mobile.get("flows") or "") or None


def _git(workspace: str, *args: str) -> subprocess.CompletedProcess | None:
    """The answer of git, read as UTF-8 in any locale; None when git is not installed."""
    try:
        return subprocess.run(["git", "-C", workspace, *args], capture_output=True, encoding="utf-8", errors="replace",
                              env={**os.environ, "LC_ALL": "C"}, check=False)
    except FileNotFoundError:
        return None


def base_commit(workspace: str, base: str) -> str | None:
    """The commit of `base`; None when there is nothing to compare with (no git, no repository, no commit yet).
    UsageError when the repository has no such base: compared with nothing, a removed assertion would not show."""
    if base.startswith("-"):
        raise UsageError(f"--base {base}: not a git revision")
    r = _git(workspace, "rev-parse", "--verify", "--quiet", f"{base}^{{commit}}")
    if r is None:
        return None
    if r.returncode == 0:
        return r.stdout.strip()
    repo = _git(workspace, "rev-parse", "--git-dir")
    if repo.returncode != 0:
        if "not a git repository" in repo.stderr:
            return None
        raise UsageError(f"git cannot read the repository of {workspace}: {repo.stderr.strip()}")
    if base == "HEAD":
        return None
    raise UsageError(f"--base {base}: no such commit in this repository (fetch it, or check the name)")


def base_text(workspace: str, rel: str, base: str | None) -> str | None:
    """The file at the git base, or None when it is not there (a new file, or no base)."""
    if base is None:
        return None
    r = _git(workspace, "show", f"{base}:./{rel.replace(os.sep, '/')}")
    return r.stdout if r is not None and r.returncode == 0 else None


def removed(workspace: str, commit: str | None) -> list[str]:
    """The specs, the config and the flows of the base that are no longer in the workspace."""
    if commit is None:
        return []
    r = _git(workspace, "ls-tree", "-r", "--name-only", "-z", commit)
    if r is None or r.returncode != 0:
        raise UsageError(f"git cannot list the files of {commit[:12]}: {r.stderr.strip() if r else 'git is missing'}")
    flows = flows_folder(workspace)
    prefix = os.path.normpath(flows).replace(os.sep, "/") + "/" if flows else None

    def ours(rel: str) -> bool:
        parts = rel.split("/")
        if parts[0] == "e2e" and not set(parts) & set(NOT_OURS) and (
                re.search(r"\.spec\.[jt]s$", rel) or (len(parts) == 2 and parts[1].startswith("playwright.config."))):
            return True
        return bool(prefix) and rel.endswith((".yaml", ".yml")) and (prefix == "./" or rel.startswith(prefix))

    return sorted(rel for rel in r.stdout.split("\0")
                  if rel and ours(rel) and not os.path.isfile(os.path.join(workspace, rel)))


def _read(path: str) -> str:
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read()


def changed(workspace: str, base: str) -> list[str]:
    """The new and changed files. UsageError when `base` does not exist (base_commit)."""
    commit = base_commit(workspace, base)
    return [rel for rel in files(workspace) if base_text(workspace, rel, commit) != _read(os.path.join(workspace, rel))]


def check(workspace: str, base: str, only: list[str] | None = None) -> dict[str, list[dict]]:
    commit = base_commit(workspace, base)
    report: dict[str, list[dict]] = {}
    if not only:
        report = {rel: [{"rule": "file-removed", "detail": "in the base, no longer here (deleted or renamed)"}]
                  for rel in removed(workspace, commit)}
    for rel in only or files(workspace):
        path = os.path.join(workspace, rel)
        if not os.path.isfile(path):
            raise UsageError(f"{rel}: not a file of the workspace")
        before = base_text(workspace, rel, commit) or ""
        found = findings(before, _read(path), kind_of(rel), helper=os.path.basename(rel).startswith("_"))
        if found:
            report[rel] = found
    return report


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[1].strip(),
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("workspace")
    sub = ap.add_subparsers(dest="command", required=True)
    c = sub.add_parser("check", help="list what a change can hide")
    c.add_argument("files", nargs="*", help="files relative to the workspace (default: every spec and flow)")
    c.add_argument("--base", default="HEAD", help="git base of the comparison (default HEAD)")
    c.add_argument("--json", action="store_true")
    g = sub.add_parser("changed", help="list the new and changed specs and flows")
    g.add_argument("--base", default="HEAD")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    workspace = os.path.abspath(args.workspace)
    if not os.path.isdir(workspace):
        print(f"{args.workspace}: not a folder", file=sys.stderr)
        return 2
    try:
        if args.command == "changed":
            for rel in changed(workspace, args.base):
                print(rel)
            return 0
        only = [os.path.relpath(os.path.abspath(f), workspace) if os.path.isabs(f) else f for f in args.files]
        report = check(workspace, args.base, only or None)
    except UsageError as e:
        print(str(e), file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    elif not report:
        print("nothing found: no file or assertion removed, no test without one, no skip, timeout, retry or wait added")
    else:
        for rel, found in report.items():
            for f in found:
                print(f"{rel}: {f['rule']}: {f['detail']}")
        print("review: procedures/rules.md section 19 (each finding justified by the case, or the case is a Question)")
    return 1 if report else 0


if __name__ == "__main__":
    for _s in (sys.stdout, sys.stderr):
        _s.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
