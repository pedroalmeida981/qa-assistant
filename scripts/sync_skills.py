"""
Syncs the repository's skills (.claude/skills/) with the global copy
(~/.claude/skills/), which is the one Claude Code loads in the workspaces: a
workspace lives outside this repository and does not see its project skills.

    python scripts/sync_skills.py           (only checks; never writes)
    python scripts/sync_skills.py --apply   (copies from the repository to the global copy)

The source of truth is always the repository: the global copy never comes back
here. Differences only in line endings (CRLF/LF) do not count. Global skills
that do not exist in the repository (from other sources) are ignored. An old
name of this framework (plan 8.11, version 1) is removed by --apply only when its
SKILL.md is the one the record says this framework installed (the same hash), and
only that file: other files of the folder stay. Without that proof the folder is
kept and said. A skill folder or SKILL.md that is a link is never written through
nor removed, and its content is not compared.

--apply also writes .qa-assistant-source.json next to the copies: the checkout
they came from (root, branch, commit), so a skill finds the code that matches it
(technique-workspaces.md section 9). It refuses a skill whose requires-modules or
requires-scripts are not in this checkout, and only SKILL.md is ever copied. It
never merges anything: --apply from a worktree or a branch other than main is refused unless --allow-worktree is given.

Exit codes: 0 in sync (or copied with --apply) · 1 differences to apply ·
2 no skills in the repository, or a skill whose code is not in this checkout
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SOURCE = os.path.join(ROOT, ".claude", "skills")
TARGET = os.path.join(os.path.expanduser("~"), ".claude", "skills")
RECORD = ".qa-assistant-source.json"
DEFAULT_BRANCHES = ("main", "master")
# the framework's skills that no longer exist, removed from the global copy by --apply: before the translation (plan
# 8.11), and version 1 (replaced by the eight skills of docs/skills-spec.md on 2026-11-06)
RETIRED = ("onboarding-projeto", "analisar-funcionalidade", "gerar-casos", "planear-lote", "executar-lote",
           "registar-bug", "fim-sessao", "painel", "testar-api", "auditar-acessibilidade", "testar-mobile",
           "project-onboarding", "analyze-tickets", "analyze-feature", "generate-cases", "plan-batch", "run-batch",
           "test-api", "audit-accessibility", "test-mobile", "log-bug", "end-session", "dashboard")
# what an installed skill's content depends on, looked at for changes not committed
CONTENT = (".claude/skills", "docs", "scripts", "adapters")


def _text(path: str) -> str | None:
    if not os.path.isfile(path):
        return None
    with open(path, encoding="utf-8-sig") as f:
        return f.read().replace("\r\n", "\n")


def _linked(target: str, name: str) -> bool:
    folder = os.path.join(target, name)
    return os.path.islink(folder) or os.path.islink(os.path.join(folder, "SKILL.md"))


def compare(source: str = SOURCE, target: str = TARGET, record: dict | None = None) -> dict[str, str]:
    """{skill: "same" | "different" | "missing" | "linked" | "retired" | "foreign"} for each repository skill, plus
    the retired names still in the global copy. A link is never written through ("linked"). A retired name is removed
    only when this framework's record says it installed it ("retired"); otherwise it is another source's ("foreign")
    and is kept (audit 06.11.2026: a skill of another origin with an old name was deleted). The proof is the hash of the
    installed SKILL.md: the name alone is not one, the user may have made a skill with it since."""
    state = {}
    for name in sorted(os.listdir(source)):
        src = os.path.join(source, name, "SKILL.md")
        if not os.path.isfile(src):
            continue
        if _linked(target, name):
            state[name] = "linked"
            continue
        copy = _text(os.path.join(target, name, "SKILL.md"))
        state[name] = "missing" if copy is None else ("same" if copy == _text(src) else "different")
    installed = (record or {}).get("skills")
    installed = installed if isinstance(installed, dict) else {}
    for name in RETIRED:
        path = os.path.join(target, name, "SKILL.md")
        if name not in state and (os.path.isfile(path) or _linked(target, name)):
            ours = not _linked(target, name) and installed.get(name) == skill_hash(path)
            state[name] = "retired" if ours else "foreign"
    return state


def pending(state: dict[str, str]) -> list[str]:
    """The skills --apply would change: not the ones already the same, nor a link or another origin's skill."""
    return [n for n, st in state.items() if st not in ("same", "linked", "foreign")]


def in_sync(state: dict[str, str]) -> str:
    """"9 skill(s) in sync", with the links apart: their content is not compared."""
    linked = [n for n, st in state.items() if st == "linked"]
    return (f"{sum(st == 'same' for st in state.values())} skill(s) in sync"
            + (f" ({len(linked)} link(s) not compared: {', '.join(linked)})" if linked else ""))


def apply(state: dict[str, str], source: str = SOURCE, target: str = TARGET) -> list[str]:
    done = []
    for name in pending(state):
        if state[name] == "retired":
            folder = os.path.join(target, name)
            os.remove(os.path.join(folder, "SKILL.md"))     # the only file ever installed
            try:
                os.rmdir(folder)
                done.append(f"{name} (removed)")
            except OSError:         # not empty: the rest is the user's
                done.append(f"{name} (SKILL.md removed, other files kept)")
        else:
            os.makedirs(os.path.join(target, name), exist_ok=True)
            shutil.copyfile(os.path.join(source, name, "SKILL.md"), os.path.join(target, name, "SKILL.md"))
            done.append(name)
    return done


# --- a skill's contract: its frontmatter, the single source (technique-workspaces.md section 8) -----------------------

def skill_doc(path: str) -> dict:
    """The frontmatter of a SKILL.md ({} when it has none)."""
    import yaml
    text = _text(path)
    m = re.match(r"^---\n(.*?)\n---\n", text or "", re.DOTALL)
    doc = yaml.safe_load(m.group(1)) if m else None
    return doc if isinstance(doc, dict) else {}


def listed(doc: dict, key: str) -> list[str]:
    """A comma-separated value of the skill's metadata, as a list."""
    value = (doc.get("metadata") or {}).get(key)
    return [x.strip() for x in str(value or "").split(",") if x.strip()]


def module_exists(root: str, dotted: str) -> bool:
    """A module of the framework in this checkout, looked at as files: nothing is imported."""
    rel = os.path.join(*dotted.split("."))
    return any(os.path.isfile(os.path.join(root, *base, rel, "__init__.py")) or
               os.path.isfile(os.path.join(root, *base, rel + ".py")) for base in ((), ("src",)))


def missing_code(root: str, doc: dict) -> list[str]:
    """What a skill says it needs and this checkout does not have: modules, scripts and documents of docs/."""
    return ([f"module {m}" for m in listed(doc, "requires-modules") if not module_exists(root, m)]
            + [f"script {s}" for s in listed(doc, "requires-scripts") if not os.path.isfile(os.path.join(root, s))]
            + [f"document docs/{d}" for d in listed(doc, "requires-docs")
               if not os.path.isfile(os.path.join(root, "docs", *d.split("/")))])


def uncommitted(root: str) -> list[str] | None:
    """The files under CONTENT with changes not committed (modified, added or untracked), as git names them; None
    without git. So the record never presents the commit as the whole content installed."""
    import subprocess
    try:
        r = subprocess.run(["git", "--no-optional-locks", "-C", root, "status", "--porcelain", "--untracked-files=all",
                            "--", *CONTENT], capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode != 0:
        return None
    return sorted({line[3:].strip().strip('"') for line in r.stdout.splitlines() if len(line) > 3})


def skill_hash(path: str) -> str:
    return hashlib.sha256((_text(path) or "").encode("utf-8")).hexdigest()[:16]


# --- the record of where the copies came from ----------------------------------------------------------------------

def read_record(target: str = TARGET) -> dict | None:
    try:
        with open(os.path.join(target, RECORD), encoding="utf-8") as f:
            doc = json.load(f)
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


def same_path(a, b) -> bool:
    if not (a and b):
        return False
    try:
        return os.path.samefile(a, b)       # the case typed does not matter where the file system ignores it
    except OSError:
        return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


def source_record(root: str = ROOT, source: str = SOURCE) -> dict:
    from common import git_state, main_checkout
    main = main_checkout(root)
    changed = uncommitted(root)
    names = sorted(n for n in os.listdir(source) if os.path.isfile(os.path.join(source, n, "SKILL.md")))
    return {"root": os.path.realpath(root), "main_checkout": os.path.realpath(main), "worktree": not same_path(root, main),
            **git_state(root), "synced_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "skills": {name: skill_hash(os.path.join(source, name, "SKILL.md")) for name in names},
            # None = git could not say; [] = the content is exactly the commit
            "uncommitted": changed,
            "uncommitted_skills": None if changed is None else
            [n for n in names if any(c.startswith(f".claude/skills/{n}/") or c in (".claude/skills/", ".claude/")
                                     for c in changed)]}


def write_record(target: str, record: dict) -> None:
    os.makedirs(target, exist_ok=True)
    path = os.path.join(target, RECORD)
    if os.path.islink(path):
        raise SystemExit(f"ERROR: {path} is a link: not written (replace it by a file)")
    from common import atomic_write
    atomic_write(path, json.dumps(record, ensure_ascii=False, indent=1))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Syncs .claude/skills/ with ~/.claude/skills/.")
    ap.add_argument("--apply", action="store_true", help="copy the different or missing skills, remove retired ones, "
                                                         "and record this checkout as their source")
    ap.add_argument("--allow-worktree", action="store_true",
                    help="allow --apply from a worktree or a branch other than main (the workspaces then run this "
                         "checkout's code until the next sync, and removing the worktree leaves the skills without a source)")
    ap.add_argument("--target", default=TARGET, help="folder of the global skills (default ~/.claude/skills)")
    a = ap.parse_args(argv)
    if not os.path.isdir(SOURCE):
        print(f"ERROR: {SOURCE} does not exist: this checkout has no skills (git -C {ROOT} status, or use the "
              "checkout that has them)", file=sys.stderr)
        return 2
    state = compare(SOURCE, a.target, read_record(a.target))
    if not any(st not in ("retired", "foreign") for st in state.values()):
        print(f"ERROR: no skill in {SOURCE}", file=sys.stderr)
        return 2
    for name, st in state.items():
        note = {"linked": " (a link: not touched; replace it by hand if it should be a copy)",
                "foreign": " (an old name of this framework, but the record does not show it installed this SKILL.md: "
                           "kept; if you do not want it, remove the folder by hand)"}.get(st, "")
        print(f"{st:9}  {name}{note}")
    to_sync = pending(state)
    if not a.apply:
        record = read_record(a.target)
        if record and not same_path(record.get("root"), ROOT):
            print(f"note: the global copy was last synced from {record.get('root')} "
                  f"(branch {record.get('branch')}, commit {record.get('commit')}), not from this checkout")
        if not to_sync:
            print(f"{in_sync(state)} with {a.target}")
            return 0
        print(f"{len(to_sync)} skill(s) to sync: run with --apply")
        return 1
    return _apply(state, a.target, a.allow_worktree)


def _apply(state: dict[str, str], target: str, allow_worktree: bool = False) -> int:
    try:
        broken = {n: missing_code(ROOT, skill_doc(os.path.join(SOURCE, n, "SKILL.md"))) for n, st in state.items()
                  if st not in ("retired", "foreign")}
    except ImportError as e:
        print(f"ERROR: {e}: run `pip install -r requirements.txt` first (nothing was copied)", file=sys.stderr)
        return 2
    broken = {n: m for n, m in broken.items() if m}
    if broken:
        for name, missing in broken.items():
            print(f"ERROR: {name} needs {', '.join(missing)}, not in this checkout ({ROOT})", file=sys.stderr)
        print("Nothing was copied: an installed skill must find its code.", file=sys.stderr)
        return 2
    record = source_record()
    if not allow_worktree and (record["worktree"] or (record["branch"] and record["branch"] not in DEFAULT_BRANCHES)):
        print(f"ERROR: {ROOT} is a worktree or on branch {record['branch']!r}, not the main checkout on "
              "main or master: the installed skills would depend on a folder that is removed with the "
              "worktree. Nothing was copied. Merge to main and sync from the main checkout, or pass --allow-worktree "
              "if this is on purpose.", file=sys.stderr)
        return 2
    done = apply(state, SOURCE, target)
    # record["skills"] (name and hash) is the proof a later retirement needs. A list of every name installed over time
    # is not kept: it made a skill the user created later, with a retired name, look like ours
    write_record(target, record)
    print(f"applied to {target}: {', '.join(done)}" if done else f"{in_sync(state)} with {target}")
    print(f"recorded as their source: {record['root']} (branch {record['branch']}, commit {record['commit']}"
          f"{', uncommitted changes' if record['dirty'] else ''})")
    if record.get("uncommitted"):
        print(f"content installed = commit {record['commit']} PLUS {len(record['uncommitted'])} file(s) not committed "
              f"(skills: {', '.join(record['uncommitted_skills']) or 'none'}): " + ", ".join(record["uncommitted"][:12])
              + (" ..." if len(record["uncommitted"]) > 12 else ""))
    elif record.get("uncommitted") is None:
        print("note: git could not say whether there are changes not committed; the commit may not be the whole content")
    if record["worktree"] or (record["branch"] and record["branch"] not in DEFAULT_BRANCHES):
        print("warning: --allow-worktree: this is a worktree or another branch: the workspaces run this checkout's code until the next "
              "sync; nothing was merged")
    return 0


if __name__ == "__main__":
    # on Windows, output read through a pipe (e.g. Claude Code) came in cp1252 and accents arrived garbled
    for _s in (sys.stdout, sys.stderr):
        _s.reconfigure(encoding="utf-8", errors="replace")
    sys.path.insert(0, os.path.join(ROOT, "scripts"))
    sys.exit(main())
