"""
The door to the Playwright CLI (`@playwright/cli`) for a workspace (technique-browser.md §16).

    python scripts/pw_cli.py check <workspace>
    python scripts/pw_cli.py run <workspace> [--batch NAME] [--session NAME] [--allow-eval] -- <playwright-cli args>

`check` reports whether the CLI is installed in `<workspace>/e2e/node_modules` at the version `web.cli_version` of
project.yaml pins (exit 0 ready, 1 not ready). It never installs: an install is a download, the user approves it.

`run` runs one CLI command from `<workspace>/e2e` with the CLI that is installed there (never `npx`, so a command can
never fetch `@latest`), and:

- puts it in the workspace's own session (`-s=qa-<project>-<id>`, `id` from the folder's full path; `--session` changes
  the name), with the browser profile in memory: `--persistent`, `show --host`, `install` and `kill-all` are refused;
- refuses `run-code` and `eval` (arbitrary code in the page) unless `--allow-eval` says the user approved it;
- replaces `{{NAME}}` in the arguments with the value of NAME from the workspace's `.env`, so the assistant types a
  credential's name and never reads its value; a NAME that is not in `.env` stops the command;
- redacts every `.env` secret in the output (common.Redactor) and in the file the command writes, also one the caller
  names with `--filename`;
- gives `snapshot`, `screenshot` and `pdf` a name in `<workspace>/evidence/<batch>/cli/` (`NNN-<command>.<ext>`), and
  prints the path to hand to `run_log.py add --evidence`.

Exit codes: 0 the command ran, 1 not ready, or the CLI failed or did not end in TIMEOUT_S seconds, 2 refused or wrong usage.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import common
from pw_cli_rules import BIN, PACKAGE, command_of, refusal

FILE_COMMANDS = {"snapshot": "md", "screenshot": "png", "pdf": "pdf"}
PLACEHOLDER = re.compile(r"\{\{([A-Za-z_][A-Za-z0-9_]*)\}\}")
TIMEOUT_S = 600       # a command answers in seconds: past this it hangs (`show` keeps the dashboard open and has no limit)
SESSION_FLAG = re.compile(r"^(-s(=.*)?|--session(=.*)?)$")


def web_settings(proj: dict) -> dict:
    web = proj.get("web")
    return web if isinstance(web, dict) else {}


def e2e_dir(workspace: str) -> str:
    return os.path.join(workspace, "e2e")


def binary(workspace: str) -> str | None:
    name = BIN + (".cmd" if os.name == "nt" else "")
    path = os.path.join(e2e_dir(workspace), "node_modules", ".bin", name)
    return path if os.path.exists(path) else None


def installed_version(workspace: str) -> str | None:
    path = os.path.join(e2e_dir(workspace), "node_modules", *PACKAGE.split("/"), "package.json")
    try:
        with open(path, encoding="utf-8") as f:
            return str(json.load(f).get("version") or "") or None
    except (OSError, ValueError):
        return None


def readiness(workspace: str, proj: dict) -> tuple[bool, str]:
    """Whether `run` can start, and what to do when it cannot (nothing is installed here)."""
    pinned = web_settings(proj).get("cli_version")
    if not pinned:
        return False, "web.cli_version is missing in project.yaml: pin an exact version (technique-browser.md §16.1)"
    found = installed_version(workspace)
    if not found or not binary(workspace):
        return False, (f"{PACKAGE}@{pinned} is not installed in {e2e_dir(workspace)}: ask the user, then "
                       f"`cd e2e && npm install -D {PACKAGE}@{pinned}` and `npx playwright install chromium`")
    if found != str(pinned):
        return False, f"{PACKAGE} {found} is installed but project.yaml pins {pinned}: install the pinned version"
    return True, f"{PACKAGE} {found}"


def fill_placeholders(args: list[str], env: dict[str, str]) -> tuple[list[str], list[str]]:
    """`{{NAME}}` -> the value of NAME in .env. Returns the arguments and the names that are not in .env."""
    missing: list[str] = []

    def one(m: re.Match) -> str:
        name = m.group(1)
        if name not in env:
            missing.append(name)
            return m.group(0)
        return env[name]

    return [PLACEHOLDER.sub(one, a) for a in args], sorted(set(missing))


def session_name(workspace: str) -> str:
    """The workspace's own CLI session. The standard folder is <project>/repo/, so the folder's name alone would be the
    same for every project, and with it the browser and its login: the project's name, and an id of the full path."""
    path = os.path.realpath(workspace)
    name = os.path.basename(path)
    if name.casefold() == "repo":
        name = os.path.basename(os.path.dirname(path))
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:24].strip("-")
    return f"qa-{slug or 'workspace'}-{hashlib.sha256(path.casefold().encode('utf-8')).hexdigest()[:8]}"


def with_session(args: list[str], session: str) -> list[str]:
    if any(SESSION_FLAG.match(a) for a in args):
        return list(args)
    return [f"-s={session}", *args]


def next_name(folder: str, command: str, ext: str) -> str:
    n = 1
    if os.path.isdir(folder):
        nums = [int(m.group(1)) for f in os.listdir(folder) if (m := re.match(r"(\d{3})-", f))]
        n = max(nums, default=0) + 1
    return os.path.join(folder, f"{n:03d}-{command}.{ext}")


def with_evidence_name(args: list[str], folder: str) -> tuple[list[str], str | None]:
    """Adds --filename for a command that writes a file, unless the caller named one."""
    command = command_of(args)
    ext = FILE_COMMANDS.get(command)
    if not ext or any(a == "--filename" or a.startswith("--filename=") for a in args):
        return list(args), None
    if command == "screenshot":
        for a in args:
            if a.startswith("--type="):
                ext = {"jpeg": "jpg"}.get(a.split("=", 1)[1], a.split("=", 1)[1])
    path = next_name(folder, command, ext)
    return [*args, f"--filename={path}"], path


def named_file(args: list[str], cwd: str) -> str | None:
    """The file the caller named with --filename (relative to the folder the CLI runs from)."""
    for i, a in enumerate(args):
        value = a.split("=", 1)[1] if a.startswith("--filename=") else args[i + 1] if a == "--filename" and i + 1 < len(args) else ""
        if value:
            return os.path.join(cwd, value)
    return None


def redact_file(path: str, redactor: common.Redactor, text_file: bool = False) -> None:
    if not (text_file or path.endswith((".md", ".txt", ".json", ".yml", ".yaml"))) or not os.path.isfile(path):
        return
    with open(path, encoding="utf-8", errors="replace") as f:
        text = f.read()
    clean = redactor.text(text)
    if clean != text:
        common.atomic_write(path, clean)


def run(workspace: str, args: list[str], batch: str | None, session: str | None, allow_eval: bool,
        runner=subprocess.run) -> int:
    proj = common.read_project(workspace)
    ok, why = readiness(workspace, proj)
    if not ok:
        print(f"NOT READY: {why}", file=sys.stderr)
        return 1
    problem = refusal(args, allow_eval)
    if problem:
        print(f"REFUSED: {problem}", file=sys.stderr)
        return 2
    env = common.read_workspace_env(workspace)
    args, missing = fill_placeholders(args, env)
    if missing:
        print(f"REFUSED: {', '.join('{{' + n + '}}' for n in missing)} not in the workspace's .env "
              "(the name only, never the value)", file=sys.stderr)
        return 2
    name = session or session_name(workspace)
    batch = batch or datetime.date.today().strftime("cli_%Y-%m-%d")
    folder = common.workspace_path(workspace, "evidence", batch, "cli")
    given = named_file(args, e2e_dir(workspace))
    args, saved = with_evidence_name(args, folder)
    if saved:
        os.makedirs(folder, exist_ok=True)
    cmd = [binary(workspace), *with_session(args, name)]
    command = command_of(args)
    try:
        done = runner(cmd, cwd=e2e_dir(workspace), capture_output=True, text=True, encoding="utf-8", errors="replace",
                      timeout=None if command == "show" else TIMEOUT_S)
    except subprocess.TimeoutExpired:       # its text has the command, credentials included: not shown
        print(f"`{BIN} {command}` did not end in {TIMEOUT_S} seconds and was stopped: close the session (`close`) and "
              "try once more; if it repeats, the case is Blocked (tool)", file=sys.stderr)
        return 1
    except OSError as e:
        print(f"NOT READY: the CLI in {e2e_dir(workspace)} does not start ({type(e).__name__})", file=sys.stderr)
        return 1
    redactor = common.Redactor(env)
    for stream, out in ((done.stdout, sys.stdout), (done.stderr, sys.stderr)):
        if stream:
            out.write(redactor.text(stream))
    if saved and os.path.isfile(saved):
        redact_file(saved, redactor)
        print(f"Evidence: {os.path.relpath(saved, workspace)}")
    if given:
        redact_file(given, redactor, text_file=command == "snapshot")
    return 0 if done.returncode == 0 else 1


def check(workspace: str) -> int:
    proj = common.read_project(workspace)
    ok, why = readiness(workspace, proj)
    print(("READY: " if ok else "NOT READY: ") + why)
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    rest: list[str] = []
    if "--" in argv:
        cut = argv.index("--")
        argv, rest = argv[:cut], argv[cut + 1:]
    ap = argparse.ArgumentParser(description="Playwright CLI door of a workspace")
    sub = ap.add_subparsers(dest="action", required=True)
    c = sub.add_parser("check", help="is the pinned CLI installed in <workspace>/e2e")
    c.add_argument("workspace")
    r = sub.add_parser("run", help="run one CLI command: pw_cli.py run <workspace> [options] -- <command ...>")
    r.add_argument("workspace")
    r.add_argument("--batch", help="evidence/<batch>/cli/ (default cli_<today>)")
    r.add_argument("--session", help="CLI session name (default: the workspace's own, qa-<project>-<id>)")
    r.add_argument("--allow-eval", action="store_true", help="the user approved run-code / eval")
    args = ap.parse_args(argv)
    workspace = os.path.abspath(args.workspace)
    if args.action == "run" and not rest:
        print("usage: pw_cli.py run <workspace> -- <playwright-cli command ...>", file=sys.stderr)
        return 2
    try:
        if args.action == "check":
            return check(workspace)
        return run(workspace, rest, args.batch, args.session, args.allow_eval)
    except common.OutsideWorkspace as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 2
    except UnicodeDecodeError:
        print(f"NOT READY: the .env of {workspace} is not UTF-8 text", file=sys.stderr)
        return 1
    except (FileNotFoundError, common.ProjectError) as e:
        print(f"NOT READY: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    for _s in (sys.stdout, sys.stderr):
        _s.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
