"""
Validates a workspace's project.yaml (methodology.md sections 4 and 4.1; plan,
task 3.4): base fields, the URL of each environment, modules from the closed
list, the section of each active module, module URLs inside the declared
environments (never production), the device and emulator keys of mobile: (plan 9.2, 9.3),
Excel (when tracker: excel), the jira: / azure_devops: section (when tracker: jira
/ azure-devops; plan 10.1: required keys, https URLs, .env variable names, every
status mapped or skip, Question never mapped, the closed list of Azure DevOps
outcomes), the optional ci: section (plan 11.0: a standard runner only, limits,
ci.secrets as .env variable names, the login mode and its helper flow), the dashboard: section and, in a workspace with
git, the .gitignore of the files with secrets (warning) and the protection of
history/ in .claude/settings.json (warning). In a workspace that is a git
repository of its own (plan 9.4, through scripts/workspace_git.py): .env
tracked or a public remote (with gh installed) are problems; no remote, commits
not pushed, .env.example missing a variable of project.yaml and tracked files
over 50 MB are warnings.

    python scripts/validate_project.py <workspace> [--environment [--strict]]

--environment (methodology 12.3; plan 9.5) also checks this computer, one line
per tool, `[ok|missing] <tool>: <detail or how to install it>`: always git, the
Python version of pyproject.toml, .env with every name of .env.example and of
project.yaml (names only, never a value) and the skills in sync with the global
copy (sync_skills.py's comparison, read only); tracker excel: LibreOffice (as
the recalculation finds it); functional-web/exploratory: Node.js (Playwright
MCP); accessibility: qa-audit importable and its browser downloaded; mobile:
maestro, and for android adb and emulator (as setup_emulator.py finds them),
with mobile.input driver the companion driver on the device (installed and
its service on, read with adb; plan 11.7) — the serial and the input as the
device scripts take them, QA_MOBILE_SERIAL / QA_MOBILE_INPUT over project.yaml
(a runner sets them to its emulator and adb: no driver; plan 11.8) — for ios xcrun, for an app
mobile.build.source. Nothing is started nor installed. A missing tool is a
warning (exit 0) unless --strict.

With a tickets: section, also how /analyze-ticket can read each source (a token
set in .env, or a logged-in browser). With the optional specs: section
(technique-specs.md), its keys are checked and one line says where the
specification is (a private location only by the NAME of its .env variable);
without it nothing of this is checked or shown. Read only; never changes anything. Problems
prevent calling the onboarding done; warnings are shown to the user.

A value of the wrong type is a problem, never a crash: one broken project.yaml
must not stop the list of projects (workspace_select.py).

Exit codes: 0 no problems (there may be warnings) · 1 problems (or, with
--strict, a missing tool) · 2 no project.yaml or usage
"""

from __future__ import annotations

import argparse
import glob
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
import unicodedata
from urllib.parse import SplitResult, urlsplit

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "scripts")]

import approvals
import workspace_git as wg
import workspace_identity

from adapters.tickets import config as tickets_config
from adapters.tracker import config as tracker_config

# closed list (methodology 4.1): module -> (own section, required fields in it)
MODULES = {
    "functional-web": (None, ()),
    "exploratory": (None, ()),
    "api": ("api", ("base_url",)),
    "accessibility": ("accessibility", ("pages",)),
    "mobile": ("mobile", ("platform", "flows")),
}
TRACKERS = ("excel", "azure-devops", "jira", "linear")
# excel is checked here; jira (plan 10.2) and azure-devops (plan 10.3) through adapters/tracker/config.py; linear
# (16.11.2026) needs a Linear source in tickets: and has no write adapter (methodology 4.2)


PRODUCTION = {"prod", "production", "producao", "produccion"}


def split_url(url) -> SplitResult:
    """urlsplit that answers an empty URL for one that cannot be read (`https://[shop`), instead of an exception."""
    try:
        return urlsplit(str(url or "").strip())
    except ValueError:
        return SplitResult("", "", "", "", "")


def environment_of(url: str, environments: dict) -> str | None:
    """Name of the declared environment that contains the URL (same scheme and host, path below). With one environment
    inside another (`/prod` under the test site), the longest path decides, whatever the order they are written in."""
    u = split_url(url)
    found, depth = None, -1
    for name, base in environments.items():
        b = split_url(base)
        if b.netloc and (u.scheme, u.netloc.lower()) == (b.scheme, b.netloc.lower()):
            path = b.path.rstrip("/")
            if len(path) > depth and (not path or u.path == path or u.path.startswith(path + "/")):
                found, depth = name, len(path)
    return found


def is_production(name) -> bool:
    """Whether an environment's name says production: `prod` or `production` as a whole word (`prod-eu`, `ShopProd`).
    A pre or non before it says the contrary (`preprod`, `pre-prod`, `non-prod`), and `product` is another word."""
    text = re.sub(r"([a-z])([A-Z])", r"\1 \2", str(name))
    text = "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c)).lower()
    words = re.findall(r"[a-z]+", text)
    return any(w in PRODUCTION and (i == 0 or words[i - 1] not in ("pre", "non", "not")) for i, w in enumerate(words))


def usable(proj: dict) -> tuple[dict, list[str]]:
    """(project.yaml without the values of a wrong type that the checks go into, a problem for each): `modules` as a
    list of texts, and the sections of the modules as maps."""
    out, problems = dict(proj), []
    modules = proj.get("modules") or []
    if not isinstance(modules, list) or not all(isinstance(m, str) for m in modules):
        problems.append(f"modules must be a list of names (methodology 4.1), e.g. [{', '.join(list(MODULES)[:2])}]")
        modules = [m for m in modules if isinstance(m, str)] if isinstance(modules, list) else []
    out["modules"] = modules
    for section in sorted({s for s, _ in MODULES.values() if s}):
        value = proj.get(section)
        if value is not None and not isinstance(value, dict):
            problems.append(f"{section}: must be a map (methodology 4.1)")
            out[section] = {}
    a = out.get("accessibility") or {}
    for key, kind, what in (("login", dict, "a map"), ("pages", list, "a list")):
        if a.get(key) is not None and not isinstance(a[key], kind):
            problems.append(f"accessibility.{key} must be {what} (technique-accessibility.md)")
            out["accessibility"] = a = {**a, key: None}
    return out, problems


def module_urls(proj: dict, modules: list) -> list[tuple[str, str]]:
    out = []
    if "api" in modules and (proj.get("api") or {}).get("base_url"):
        out.append(("api.base_url", proj["api"]["base_url"]))
    if "accessibility" in modules:
        a = proj.get("accessibility") or {}
        if (a.get("login") or {}).get("url"):
            out.append(("accessibility.login.url", a["login"]["url"]))
        out += [(f"accessibility.pages[{p.get('name')}]", p["url"])
                for p in a.get("pages") or [] if isinstance(p, dict) and p.get("url")]
    return out


def gitignore_warnings(workspace: str, proj: dict, modules: list) -> list[str]:
    """Files with secrets or project data that the workspace's git must ignore
    (methodology section 4, step 4). Only in a workspace inside a git repository."""
    if not wg.inside_repository(workspace):
        return []
    files = ([".env"] + ([".api-session.env"] if "api" in modules else [])
             + (["dashboard.html"] if proj.get("tracker") == "excel" else []))
    missing = [f for f in files if wg.git(workspace, "check-ignore", "-q", "--no-index", f).returncode != 0]
    return [f"{f} is not in the workspace's .gitignore (it has secrets or project data)" for f in missing]


def portable_checks(workspace: str, proj: dict) -> tuple[list[str], list[str]]:
    """The workspace as a repository of its own with a private remote (methodology 4, step 4, and 12.3; plan 9.4),
    through scripts/workspace_git.py. .env tracked or a public remote: problems; the rest: warnings."""
    problems, warnings = [], []
    if not wg.inside_repository(workspace):
        return problems, warnings
    problems += [f"{name} is tracked by git: `git rm --cached {name}` (and change the credentials if it was ever pushed)"
                 for name in wg.secrets_tracked(workspace)]
    if not wg.own_repository(workspace):
        return problems, warnings
    missing = wg.missing_example_variables(workspace, proj)
    if missing:
        where = ".env.example" if os.path.isfile(os.path.join(workspace, ".env.example")) else \
            ".env.example (it does not exist)"
        warnings.append(f"{where} misses variables of project.yaml: {', '.join(missing)} (scripts/workspace_git.py "
                        "<workspace> init adds them)")
    big = wg.large_files(workspace)
    if big:
        warnings.append("tracked files over 50 MB: " + ", ".join(f"{p} ({wg.size_mb(n)})" for p, n in big))
    url = wg.remote_url(workspace)
    if not url:
        warnings.append("the workspace's git has no remote: it cannot be continued on another computer "
                        "(workspace_git.py <workspace> remote --create OWNER/NAME, private)")
        return problems, warnings
    vis, why = wg.visibility(url)
    url = wg.shown(url)         # a credential in the URL stays out of every message
    pending = wg.unpushed(workspace)
    if pending:
        warnings.append(f"{len(pending)} commit(s) not pushed to {url} (push only with the user's approval: "
                        "workspace_git.py <workspace> push)")
    if vis == "PUBLIC":
        problems.append(f"the workspace's remote {url} is PUBLIC: it holds the project's data; make it private")
    elif vis == "INTERNAL":
        warnings.append(f"the workspace's remote {url} is INTERNAL (visible to the whole organisation), not private")
    elif vis is None and why != "gh is not installed" and why != "not a GitHub remote":
        warnings.append(f"the visibility of the remote {url} could not be confirmed ({why})")
    return problems, warnings


PACKAGE = re.compile(r"[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*)+")


def is_texts(v) -> bool:
    return isinstance(v, list) and all(isinstance(x, str) and x.strip() for x in v)


def mobile_target(proj: dict) -> tuple[list[str], list[str]]:
    """The keys of mobile: that scripts/setup_emulator.py reads (plan 9.2: avd, image, build, permissions) and
    those that scripts/device.py reads (plan 9.3: serial, send_label, ignore_labels, evidence_batch, browser;
    plan 11.7: input)."""
    m = proj.get("mobile")
    if not isinstance(m, dict):
        return [], []
    problems, warnings = [], []
    if m.get("serial") is not None and not (isinstance(m["serial"], str) and re.fullmatch(r"\S+", m["serial"])):
        problems.append(f"mobile.serial {m['serial']!r}: a device serial as a quoted text, e.g. \"emulator-5554\"")
    if m.get("input") is not None and m["input"] not in ("adb", "driver"):
        problems.append(f"mobile.input {m['input']!r}: adb (the default) or driver (the companion driver for a "
                        "device that refuses input injection, technique-mobile.md §1.2)")
    label = m.get("send_label")
    if label is not None and not ((isinstance(label, str) and label.strip()) or (is_texts(label) and label)):
        problems.append("mobile.send_label must be a text or a list of texts (the send control's label)")
    if m.get("ignore_labels") is not None and not is_texts(m["ignore_labels"]):
        problems.append("mobile.ignore_labels must be a list of texts (the app's chrome dropped from `send`)")
    batch = m.get("evidence_batch")
    if batch is not None and not (isinstance(batch, str) and re.fullmatch(r"[A-Za-z0-9._-]+", batch)
                                  and batch.strip(".")):
        problems.append(f"mobile.evidence_batch {batch!r}: a folder name as a quoted text (letters, digits, "
                        "'.', '_', '-'), e.g. \"20260928\"")
    if m.get("browser") is not None and not (isinstance(m["browser"], str) and PACKAGE.fullmatch(m["browser"])):
        problems.append(f"mobile.browser {m['browser']!r}: an Android package name, e.g. com.android.chrome")
    if m.get("avd") is not None and not (isinstance(m["avd"], str) and re.fullmatch(r"[A-Za-z0-9._-]+", m["avd"])):
        problems.append(f"mobile.avd {m['avd']!r}: an AVD name (letters, digits, '.', '_', '-')")
    if m.get("image") is not None and not (isinstance(m["image"], str) and m["image"].startswith("system-images;")
                                           and m["image"].count(";") == 3):
        problems.append(f"mobile.image {m['image']!r}: expected system-images;android-<n>;<tag>;<abi>")
    build = m.get("build")
    if build is not None:
        if not isinstance(build, dict):
            problems.append("mobile.build must be a map {source, sha256}")
        else:
            if not isinstance(build.get("source") or "", str):
                problems.append("mobile.build.source must be a text (where the build comes from)")
            if not isinstance(build.get("version") or "", str):
                problems.append("mobile.build.version must be a quoted text, e.g. \"1.4.0 (140)\"")
            sha = build.get("sha256")
            if sha in (None, ""):
                warnings.append("mobile.build.sha256 is missing: setup_emulator.py cannot check the build it "
                                "installs")
            elif not (isinstance(sha, str) and re.fullmatch(r"[0-9a-fA-F]{64}", sha)):
                problems.append("mobile.build.sha256 must be 64 hexadecimal characters")
    perms = m.get("permissions")
    if perms is not None:
        if not isinstance(perms, dict) or set(perms) - {"grant", "revoke"}:
            problems.append("mobile.permissions must be a map with 'grant' and/or 'revoke' (lists)")
        else:
            lists = {k: perms.get(k) or [] for k in ("grant", "revoke")}
            for k, v in lists.items():
                if not isinstance(v, list) or not all(isinstance(x, str) and x for x in v):
                    problems.append(f"mobile.permissions.{k} must be a list of permission names")
            if all(isinstance(v, list) for v in lists.values()):
                both = sorted(set(lists["grant"]) & set(lists["revoke"]))
                if both:
                    problems.append(f"mobile.permissions: {both} both granted and revoked")
    return problems, warnings


# the GitHub-hosted STANDARD Linux runners (free minutes); any other label is a larger (paid) or self-hosted runner
STANDARD_RUNNER = re.compile(r"ubuntu-(latest|\d{2}\.04)")
# secrets the workflow itself needs: never .env variables, so never in ci.secrets
WORKFLOW_SECRETS = ("CLAUDE_CODE_OAUTH_TOKEN", "QA_ASSISTANT_TOKEN", "GITHUB_TOKEN", "ANTHROPIC_API_KEY")
LOGIN_MODES = ("manual-issue", "none")
HOST = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)+")
GITHUB_LOGIN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?")


def positive_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v > 0


CLI_VERSION = re.compile(r"\d+\.\d+\.\d+")


def web_section(proj: dict) -> tuple[list[str], list[str]]:
    """The optional web: section (docs/technique-browser.md §16): web.driver says how the agent drives the browser
    (mcp, the default, cli, or claude: the session's own browser) and web.cli_version pins the exact @playwright/cli of <workspace>/e2e."""
    web = proj.get("web")
    if web is None:
        return [], []
    if not isinstance(web, dict):
        return ["web: must be a map {driver, cli_version} (technique-browser.md §16)"], []
    problems, warnings = [], []
    extra = sorted(str(k) for k in set(web) - {"driver", "cli_version"})
    if extra:
        warnings.append(f"web: unknown key(s) {extra} (known: ['cli_version', 'driver'])")
    driver = web.get("driver", "mcp")
    if driver not in ("mcp", "cli", "claude"):
        problems.append(f"web.driver {driver!r}: mcp (the default), cli or claude")
    version = web.get("cli_version")
    if version is not None and not (isinstance(version, str) and CLI_VERSION.fullmatch(version)):
        problems.append(f"web.cli_version {version!r}: an exact version as a quoted text, e.g. \"0.1.25\" "
                        "(never ^, ~ or latest)")
    if driver == "cli" and version is None:
        problems.append("web.driver is cli but web.cli_version is missing: pin the version of @playwright/cli")
    if not ({"functional-web", "exploratory"} & set(proj.get("modules") or [])) and web:
        warnings.append("web: filled in, but neither 'functional-web' nor 'exploratory' is in 'modules'")
    return problems, warnings


def ci_section(workspace: str, proj: dict) -> tuple[list[str], list[str]]:
    """The optional ci: section (remote execution on a GitHub Actions runner; plan 11.0, technique-mobile.md §11.5):
    a standard runner only (no paid larger runner), limits as positive integers, ci.secrets as names of .env
    variables of project.yaml (never a workflow secret), the login mode and its helper flow."""
    ci = proj.get("ci")
    if ci is None:
        return [], []
    if not isinstance(ci, dict):
        return ["ci: must be a map (technique-mobile.md §11.5)"], []
    problems, warnings = [], []
    known = {"runner", "timeout_minutes", "max_turns", "secrets", "login"}
    extra = sorted(str(k) for k in set(ci) - known)
    if extra:
        warnings.append(f"ci: unknown key(s) {extra} (known: {sorted(known)})")
    if "mobile" not in (proj.get("modules") or []):
        warnings.append("ci: filled in, but the module 'mobile' is not in 'modules' (remote execution runs mobile "
                        "batches)")
    runner = ci.get("runner", "ubuntu-24.04")
    if not (isinstance(runner, str) and STANDARD_RUNNER.fullmatch(runner)):
        problems.append(f"ci.runner {runner!r}: only a GitHub-hosted standard runner (ubuntu-24.04, ubuntu-22.04, "
                        "ubuntu-latest); larger runners are paid and self-hosted ones are not the workspace's CI")
    timeout = ci.get("timeout_minutes", 60)
    if not (positive_int(timeout) and timeout <= 360):
        problems.append(f"ci.timeout_minutes {timeout!r}: whole minutes, from 1 to 360 (GitHub's job limit)")
        timeout = 60
    if not positive_int(ci.get("max_turns", 150)):
        problems.append(f"ci.max_turns {ci.get('max_turns')!r}: a positive whole number")
    secrets = ci.get("secrets") or []
    if not (isinstance(secrets, list) and all(isinstance(x, str) and VARIABLE.fullmatch(x) for x in secrets)):
        problems.append("ci.secrets must be a list of .env variable NAMES (never values), e.g. [SHOP_APP_USER]")
    else:
        from common import variable_names
        reserved = sorted(set(secrets) & set(WORKFLOW_SECRETS))
        if reserved:
            problems.append(f"ci.secrets: {reserved} are the workflow's own secrets, not .env variables: take them "
                            "out (docs/workspace/ci/README.md)")
        unknown = sorted(set(secrets) - set(variable_names(proj)) - set(WORKFLOW_SECRETS))
        if unknown:
            warnings.append(f"ci.secrets: {unknown} are not variables project.yaml refers to (a *_var key or a "
                            "'variables' list): the runner would write them to .env for nothing")
    login = ci.get("login") or {}
    if not isinstance(login, dict):
        problems.append("ci.login must be a map {mode, flow, timeout_minutes}")
        return problems, warnings
    mode = login.get("mode", "none")
    if mode not in LOGIN_MODES:
        problems.append(f"ci.login.mode {mode!r}: one of {list(LOGIN_MODES)}")
    login_timeout = login.get("timeout_minutes", 30)
    if not positive_int(login_timeout):
        problems.append(f"ci.login.timeout_minutes {login_timeout!r}: a positive whole number")
    elif mode == "manual-issue" and login_timeout >= timeout:
        problems.append(f"ci.login.timeout_minutes ({login_timeout}) must be shorter than ci.timeout_minutes "
                        f"({timeout})")
    hosts = login.get("hosts") or []
    if not (isinstance(hosts, list) and all(isinstance(h, str) and HOST.fullmatch(h) for h in hosts)):
        problems.append("ci.login.hosts must be a list of host names, e.g. [auth.demoshop.example] (no scheme, no "
                        "path)")
    user = login.get("user")
    if user not in (None, "") and not (isinstance(user, str) and GITHUB_LOGIN.fullmatch(user)):
        problems.append(f"ci.login.user {user!r}: a GitHub login")
    if login.get("screen_text") is not None and not isinstance(login["screen_text"], str):
        problems.append("ci.login.screen_text must be a text")
    if mode == "manual-issue":
        flow = login.get("flow")
        if not (isinstance(flow, str) and flow.strip()):
            problems.append("ci.login.mode is manual-issue but ci.login.flow is empty: the helper flow that asks for "
                            "the link (e.g. flows/_request_link.yaml)")
        else:
            if not os.path.basename(flow).startswith("_"):
                problems.append(f"ci.login.flow {flow!r}: a helper flow's name starts with '_' (e.g. "
                                "flows/_request_link.yaml), so it is never taken for a case")
            if not os.path.isfile(os.path.join(workspace, flow)):
                warnings.append(f"ci.login.flow {flow} does not exist in the workspace yet")
    return problems, warnings


VARIABLE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
HISTORY_RULE = re.compile(r"^Edit\((/|\./)?history/\*\*\)$")


def mcp_warnings(workspace: str) -> list[str]:
    """The workspace's Playwright MCP (.mcp.json), when it exists: fixed version, --secrets .env and --isolated
    (technique-browser.md sections 1 and 3; lessons of the pilot of 25.09.2026)."""
    path = os.path.join(workspace, ".mcp.json")
    if not os.path.isfile(path):
        return []
    try:
        with open(path, encoding="utf-8-sig") as f:
            servers = (json.load(f) or {}).get("mcpServers") or {}
    except (OSError, ValueError, AttributeError) as e:
        return [f".mcp.json unreadable: {e}"]
    if not isinstance(servers, dict):
        return [".mcp.json: mcpServers must be a map {name: {command, args}}"]
    warnings = []
    for name, srv in servers.items():
        args = (srv.get("args") or []) if isinstance(srv, dict) else None
        if not isinstance(args, list):
            warnings.append(f".mcp.json ({name}): expected {{command, args: [...]}}")
            continue
        args = [str(a) for a in args]
        package = next((a for a in args if a.startswith("@playwright/mcp")), None)
        if package is None:
            continue
        if not re.fullmatch(r"@playwright/mcp@\d+\.\d+\.\d+", package):
            warnings.append(f".mcp.json ({name}): {package} without a fixed version (technique-browser.md "
                            "section 1: never @latest)")
        if "--secrets" not in args or args[args.index("--secrets") + 1:args.index("--secrets") + 2] != [".env"]:
            warnings.append(f".mcp.json ({name}): --secrets .env is missing (the assistant must not read the "
                            "credentials; technique-browser.md section 3)")
        if "--isolated" not in args:
            warnings.append(f".mcp.json ({name}): --isolated is missing (with the persistent profile clicks get "
                            "lost; technique-browser.md section 1)")
    return warnings


def history_protected(workspace: str) -> bool:
    """The workspace's .claude/settings.json (or settings.local.json) forbids editing history/**."""
    for name in ("settings.json", "settings.local.json"):
        path = os.path.join(workspace, ".claude", name)
        if not os.path.isfile(path):
            continue
        try:
            with open(path, encoding="utf-8-sig") as f:
                deny = ((json.load(f) or {}).get("permissions") or {}).get("deny") or []
        except (OSError, ValueError, AttributeError):
            continue
        if isinstance(deny, list) and any(HISTORY_RULE.match(str(r).strip()) for r in deny):
            return True
    return False


def rebuild_rule_warnings(workspace: str) -> list[str]:
    """Plan 10.6: a workspace's CLAUDE.md that still says to rebuild the workbook with the demo's rebuild_workbook.py
    (a rule of before 8.11; that script only builds the demo's workbook), without a script of its own."""
    path = os.path.join(workspace, "CLAUDE.md")
    try:
        with open(path, encoding="utf-8-sig") as f:
            text = f.read()
    except (OSError, UnicodeDecodeError):
        return []
    if "rebuild_workbook" not in text or os.path.exists(os.path.join(workspace, "rebuild_workbook.py")):
        return []
    return [("CLAUDE.md mentions rebuild_workbook.py, which only builds the demo's workbook (since plan 8.11): approved "
             "cases go in with `python -m adapters.excel.add_cases` (technique-excel.md section 4.1); update the rule")]


# the optional source of the functional specification (technique-specs.md): absent, nothing is checked or shown
SPEC_KINDS = ("artifact", "git", "export")
SPEC_KEYS = ("kind", "location", "location_var", "ref", "index", "global_rules", "divergences", "divergence_prefixes",
             "changelog", "rule_id")


def specs_section(proj: dict) -> tuple[list[str], list[str]]:
    """The specs: section, when there is one: its kind, exactly one location (a place, or the NAME of the .env
    variable that holds a private one), the divergence prefixes and the rule id pattern. No other file is opened."""
    specs = proj.get("specs")
    if specs is None:
        return [], []
    if not isinstance(specs, dict):
        return ["specs: expected a map (technique-specs.md section 1)"], []
    from common import VARIABLE_NAME
    problems, warnings = [], []
    unknown = sorted(str(k) for k in specs if k not in SPEC_KEYS)
    if unknown:
        warnings.append(f"specs: unknown key(s) {unknown} (known: {list(SPEC_KEYS)})")
    if specs.get("kind") not in SPEC_KINDS:
        problems.append(f"specs.kind must be one of {list(SPEC_KINDS)}")
    location = str(specs.get("location") or "").strip()
    variable = str(specs.get("location_var") or "").strip()
    if bool(location) == bool(variable):
        problems.append("specs: give exactly one of location (a place that can be committed) and location_var (the "
                        "NAME of the .env variable that holds a private location)")
    elif variable and not VARIABLE_NAME.fullmatch(variable):
        problems.append(f"specs.location_var must be the NAME of a .env variable (e.g. SHOP_SPEC_URL), not {variable!r}")
    elif location and specs.get("kind") == "artifact":
        warnings.append("specs.location: a link written in project.yaml is committed with the workspace; a private "
                        "one belongs in .env, named by specs.location_var")
    if not str(specs.get("index") or "").strip():
        warnings.append("specs.index is empty: the specification of a ticket is found from its index "
                        "(technique-specs.md section 2)")
    prefixes = specs.get("divergence_prefixes")
    if prefixes is not None and not (isinstance(prefixes, list) and all(isinstance(x, str) and x for x in prefixes)):
        problems.append("specs.divergence_prefixes must be a list of texts, e.g. [DIV-M-, DIV-S-]")
    if specs.get("rule_id"):
        try:
            re.compile(str(specs["rule_id"]))
        except re.error as e:
            problems.append(f"specs.rule_id is not a valid regular expression: {e}")
    return problems, warnings


def spec_source(workspace: str, proj: dict) -> tuple[bool, str, str]:
    """(found, "spec source", detail): where the skills find the specification. A private location is shown only by
    its variable's NAME, never its value; the source itself is not read here (whether it opens is seen when reading)."""
    specs = proj.get("specs") if isinstance(proj.get("specs"), dict) else {}
    kind, index = specs.get("kind") or "?", specs.get("index") or "no index"
    variable = str(specs.get("location_var") or "").strip()
    if variable:
        from common import read_env
        if not read_env(os.path.join(workspace, ".env")).get(variable):
            return False, "spec source", (f"{kind}: .env misses {variable}, the private location of the specification "
                                          f"(fill it {VALUES_FROM}); the rules cannot be read from the source until then")
        return True, "spec source", (f"{kind}, location in .env {variable} (value not shown), index {index}; whether it "
                                     "opens is seen when reading")
    location = str(specs.get("location") or "").strip()
    if kind == "export":
        found = os.path.isdir(os.path.join(workspace, location))
        return found, "spec source", (f"export {location}, index {index}: a dated copy, its currency against the source "
                                      "is not confirmed" if found else f"export {location} does not exist in the workspace")
    return bool(location), "spec source", f"{kind} {location}, index {index}; whether it opens is seen when reading"


def linear_tracker_problems(proj: dict) -> tuple[list[str], list[str]]:
    """tracker: linear (methodology 4.2): Linear is where the team keeps its issues, read through a Linear source of
    tickets: (technique-tickets.md 4.4), which it needs. There is no write adapter: nothing is written to Linear by the
    framework; results, cases and bugs are passed by hand, each after the user's approval."""
    tickets = proj.get("tickets") if isinstance(proj.get("tickets"), dict) else {}
    sources = tickets.get("sources") if isinstance(tickets.get("sources"), dict) else {}
    if not any(isinstance(s, dict) and s.get("service") == "linear" for s in sources.values()):
        return [("tracker: linear needs a Linear source in tickets.sources (service: linear; "
                 "docs/technique-tickets.md section 4.4)")], []
    return [], [("tracker: linear has no write adapter: the run logs stay the source and results, cases and bugs are "
                 "passed to Linear by hand, each after the user's approval (methodology 4.2)")]


def base_problems(proj: dict) -> tuple[list[str], list[str]]:
    """What project.yaml alone says: the fields, environments, tracker, tickets and modules. No other file is opened
    and no tool or service is asked, so a list of projects can use it (technique-workspaces.md section 4)."""
    warnings: list[str] = []
    proj, problems = usable(proj)

    for field in ("project", "tracker", "bug_format"):
        if not proj.get(field):
            problems.append(f"field '{field}' is empty")
    environments = proj.get("environments") or {}
    if not environments:
        problems.append("'environments' is empty: at least the test environment is needed")
    elif not isinstance(environments, dict):
        problems.append("'environments' must be a map name -> URL")
        environments = {}
    for name, url in environments.items():
        parts = split_url(url)
        if not str(url or "").strip():
            problems.append(f"environment '{name}' without a URL")
        elif parts.scheme not in ("http", "https") or not parts.netloc:
            problems.append(f"environment '{name}': {url!r} is not an http(s):// URL")
    if proj.get("tracker") and proj["tracker"] not in TRACKERS:
        problems.append(f"tracker {proj['tracker']!r} outside {list(TRACKERS)}")
    elif proj.get("tracker") in tracker_config.SECTIONS:
        p, w = tracker_config.validate_section(proj)
        problems += p
        warnings += w
    elif proj.get("tracker") == "linear":
        p, w = linear_tracker_problems(proj)
        problems += p
        warnings += w
    p, w = tickets_config.validate_section(proj)
    problems += p
    warnings += w
    p, w = specs_section(proj)
    problems += p
    warnings += w
    problems += workspace_identity.problems(proj)     # technique-workspaces.md 4.1: optional block
    problems += approvals.policy_problems(proj)        # procedures/approvals.md: optional policy
    if proj.get("quarantine") is not None:
        # procedures/quarantine.md: only the words of the report; the register itself is memory/quarantine.json
        qs = proj.get("quarantine")
        if not isinstance(qs, dict) or set(qs) - {"excluded_label"} or not isinstance(qs.get("excluded_label", ""), str):
            problems.append("quarantine: expected {excluded_label: \"<words after the pending status>\"} "
                            "(procedures/quarantine.md)")
    if proj.get("write_guard") is not None:
        # bugs created through scripts/ado_write_guard.py: the same validation the guard runs at startup
        import ado_write_guard
        wg = proj.get("write_guard")
        if not isinstance(wg, dict) or set(wg) - {"bugs"}:
            problems.append("write_guard: expected {bugs: {...}} (technique-ado-write-guard.md, «Final preview of a "
                            "bug's fields»)")
        else:
            try:
                ado_write_guard.load_bug_config(wg.get("bugs"))
            except ado_write_guard.ConfigError as e:
                problems.append(f"write_guard.bugs: {e}")
    if proj.get("resolved_bugs") not in (None, "remove", "archive"):
        problems.append("resolved_bugs must be 'remove' or 'archive'")
    if proj.get("evidence") not in (None, "text", "text+screenshot"):
        problems.append("evidence must be 'text' or 'text+screenshot'")
    report = proj.get("report")
    if report is not None:
        # /qa-report: which batches belong to which platform (scripts/qa_report.py); never guessed from the results
        platforms = report.get("platforms") if isinstance(report, dict) else None
        if not isinstance(report, dict) or not isinstance(platforms, dict) or not all(
                isinstance(v, str) or (isinstance(v, list) and all(isinstance(x, str) for x in v))
                for v in platforms.values()):
            problems.append("report: expected {platforms: {<platform>: [<batch name pattern>, ...]}}")
        elif set(report) - {"platforms"}:
            warnings.append(f"report: unknown key(s) {sorted(str(k) for k in set(report) - {'platforms'})} (known: ['platforms'])")

    import output
    problems += output.validate(proj.get("output"))         # what the scripts print (scripts/output.py)

    modules = proj["modules"]
    if not modules:
        problems.append("'modules' is empty: choose from the list in methodology 4.1")
    outside = [m for m in modules if m not in MODULES]
    if outside:
        problems.append(f"modules outside the closed list (methodology 4.1): {outside}; valid: {list(MODULES)}")
    for m in modules:
        section, required = MODULES.get(m, (None, ()))
        if section:
            s = proj.get(section) or {}
            missing = [c for c in required if not s.get(c)]
            if missing:
                problems.append(f"module '{m}' is active but the section {section}: does not have {missing}")
    for m, (section, required) in MODULES.items():
        # all: a field with a default value in the template (e.g. mobile.flows) does not count as filled in
        if section and m not in modules and all((proj.get(section) or {}).get(c) for c in required):
            warnings.append(f"section {section}: filled in, but the module '{m}' is not in 'modules'")

    # URLs of the active modules: only from declared environments, never production (technique-browser.md section 2)
    for url_field, url in module_urls(proj, modules):
        env = environment_of(url, environments)
        if env is None:
            problems.append(f"{url_field} ({url}) outside the environments declared in 'environments'")
        elif is_production(env):
            problems.append(f"{url_field} ({url}) points to the environment '{env}' (production?)")

    p, w = mobile_target(proj)
    problems += p
    warnings += w
    p, w = web_section(proj)
    problems += p
    warnings += w
    return problems, warnings


def other_workbooks_problems(workspace: str, proj: dict) -> list[str]:
    """The workbooks of `excel.workbooks` that do not open with the configuration: nothing could be applied to them, and
    the reports would say `unknown` for every batch of theirs."""
    import build_dashboard

    from adapters.excel import ConfigError, ExcelAdapter
    from adapters.excel.base import workbook_patterns
    out = []
    for key, file, _patterns in workbook_patterns(proj.get("excel") or {}):
        try:
            ExcelAdapter.from_project(workspace, file=file).load()
        except (ConfigError, *build_dashboard.UNREADABLE) as e:
            out.append(f"excel.workbooks.{key} ({file}): {e or type(e).__name__}")
    return out


def validate(workspace: str) -> tuple[list[str], list[str]]:
    from common import duplicate_keys, env_inline_comments, read_project
    proj = read_project(workspace)
    problems, warnings = base_problems(proj)
    proj = usable(proj)[0]
    problems += [f"project.yaml: the key {k} is written twice and only the last one counts: join the two blocks"
                 for k in duplicate_keys(workspace)]
    modules = proj["modules"]
    p, w = ci_section(workspace, proj)
    problems += p
    warnings += w
    warnings += gitignore_warnings(workspace, proj, modules)
    warnings += [f"{n} in .env has ` #` in an unquoted value: read as a comment. If it is part of the value, put the "
                 "value in quotes" for n in env_inline_comments(os.path.join(workspace, ".env"))]
    try:
        p, w = portable_checks(workspace, proj)
    except wg.Failed as e:
        p, w = [], [f"the workspace's git could not be read: {e}"]
    problems += p
    warnings += w
    warnings += mcp_warnings(workspace)
    if not history_protected(workspace):
        warnings.append("history/ is not protected: Edit(/history/**) is missing from permissions.deny in the "
                        "workspace's .claude/settings.json (copy <qa>/docs/workspace/settings.json; methodology "
                        "section 13)")

    if proj.get("tracker") == "excel":
        warnings += rebuild_rule_warnings(workspace)
        import build_dashboard

        from adapters.excel import ConfigError, ExcelAdapter
        try:
            ad = ExcelAdapter.from_project(workspace)
            ad.load()
        except (ConfigError, *build_dashboard.UNREADABLE) as e:
            problems.append(f"excel: {e or type(e).__name__}")
        else:
            problems += other_workbooks_problems(workspace, proj)
            cc = ad.cross_check()
            if cc:
                warnings.append(f"excel: the workbook has {len(cc)} cross-check problem(s) (e.g. {cc[0]})")
            unmapped = [f for f in ("title", "expected") if not (ad.cfg["cases"].get("fields") or {}).get(f)]
            if unmapped:
                warnings.append(f"excel.cases.fields does not map {' nor '.join(unmapped)}: add-cases cannot find "
                                "duplicates without the title, and the runs read these "
                                "columns only when their header is recognised (technique-excel.md 4.1)")
            dashboard = proj.get("dashboard")
            try:
                types = build_dashboard.status_types(list(ad.cfg["cases"]["statuses"]), dashboard)
                build_dashboard.check_not_run(types, ad.cfg)
            except ValueError as e:
                problems.append(f"dashboard: {e}")
            if not dashboard or (isinstance(dashboard, dict) and not dashboard.get("states")):
                warnings.append("dashboard.states is empty: the dashboard treats the 1st status as pending and the "
                                "others as neutral")
    return problems, warnings


# --- the environment: the tools this computer needs for the workspace (methodology 12.3; plan 9.5) ------------
# The doors to the machine: the tests replace them. Each one only looks; nothing is started nor installed.

def which(name: str) -> str | None:
    return shutil.which(name)


def java_ready() -> tuple[bool, str]:
    """Whether the Java that Maestro needs answers (common.java_ready)."""
    from common import java_ready as _java_ready
    return _java_ready()


def python_version() -> tuple[int, ...]:
    return tuple(sys.version_info[:3])


def soffice() -> str | None:
    """LibreOffice, found the way the adapter's recalculation finds it."""
    from adapters.excel.recalc import find_soffice
    try:
        return find_soffice()
    except FileNotFoundError:
        return None


def android_tools() -> dict:
    """adb and emulator, found the way scripts/setup_emulator.py finds them (the SDK folders, then the PATH)."""
    import setup_emulator
    return setup_emulator.find_tools()


DRIVER_PACKAGE = "io.qaassistant.driver"


def driver_on_device(adb: str, serial: str | None) -> tuple[bool, str]:
    """(usable, detail) of the companion driver on the device, read only: the package installed and its service in
    enabled_accessibility_services (both readable without the vendor's security option)."""
    def ask(*args):
        try:
            r = subprocess.run([adb, *(["-s", serial] if serial else []), *args], capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=20, check=False)
        except (OSError, subprocess.TimeoutExpired):
            return None
        return r.stdout if r.returncode == 0 else None
    help_ = "technique-mobile.md §1.2 (python scripts/build_driver.py --push)"
    packages = ask("shell", "pm", "list", "packages", DRIVER_PACKAGE)
    if packages is None:
        return False, f"no device answered{f' ({serial})' if serial else ''}: connect it, then {help_}"
    if f"package:{DRIVER_PACKAGE}" not in packages.split():
        return False, f"not installed on the device: {help_}"
    services = ask("shell", "settings", "get", "secure", "enabled_accessibility_services") or ""
    if f"{DRIVER_PACKAGE}/" not in services:
        return False, f"installed, but its accessibility service is off: {help_}"
    return True, "installed and its service on (device.py check pings it)"


def ios_simulator_ready() -> tuple[bool, str, str]:
    """(ready, "ios-simulator", detail): what an iOS case needs on this machine, Maestro with its Java (the simulator
    path of technique-mobile.md §1.5). Whether a simulator is booted is checked by run_mobile.py when the run starts."""
    exe = which("maestro")
    if not exe:
        return (False, "ios-simulator", ("install the Maestro CLI (https://maestro.mobile.dev; it needs Java 17+): "
                                         "iOS cases run on a simulator through Maestro flows"))
    java, detail = java_ready()
    if not java:
        return (False, "ios-simulator", f"{exe}, but {detail}")
    return (True, "ios-simulator", f"Maestro at {exe}; boot a simulator and pass its UDID to run_mobile.py --serial")


def wda_reachable(url: str | None = None) -> tuple[bool, str, str]:
    """(answers, "ios-wda", detail): one GET of WebDriverAgent's /status, 3 seconds at most. Reads only; nothing is
    started or changed on the iPhone (technique-mobile.md §1.5)."""
    import urllib.request

    from common import WDA_URL_DEFAULT, WDA_URL_ENV
    base = (os.environ.get(WDA_URL_ENV, "").strip() or str(url or "") or WDA_URL_DEFAULT).rstrip("/")
    try:
        with urllib.request.urlopen(base + "/status", timeout=3) as r:
            ready = (json.loads(r.read().decode("utf-8", "replace")).get("value") or {}).get("ready", True)
        return (bool(ready), "ios-wda", f"answering at {base}" if ready else f"at {base} but not ready: restart it")
    except Exception:       # noqa: BLE001 - any failure is "not answering"
        return (False, "ios-wda", (f"not answering at {base}: connect the iPhone by USB, start WebDriverAgent "
                                   "(signed, not expired) and `iproxy 8100 8100` (technique-mobile.md §1.5)"))


def qa_audit_installed() -> bool:
    return importlib.util.find_spec("qa_audit") is not None


def playwright_browsers() -> set[str] | None:
    """The Playwright engines downloaded on this computer (the folders `qa-audit doctor` looks in; nothing is
    started). None when qa-audit is not importable."""
    try:
        from qa_audit.doctor import _browser_dirs
    except ImportError:
        return None
    found = set()
    for d in _browser_dirs():
        if d and os.path.isdir(d):
            for engine in ("chromium", "firefox", "webkit"):
                if glob.glob(os.path.join(d, f"{engine}-*")) or glob.glob(os.path.join(d, f"{engine}_*-*")):
                    found.add(engine)
    return found


def skills_state() -> dict[str, str]:
    """scripts/sync_skills.py's comparison (read only) of .claude/skills/ with the global copy and its record."""
    import sync_skills
    return sync_skills.compare(sync_skills.SOURCE, sync_skills.TARGET, sync_skills.read_record(sync_skills.TARGET))


def required_python() -> tuple[int, ...]:
    """The minimum of `requires-python` in pyproject.toml (3.12 when it cannot be read)."""
    try:
        with open(os.path.join(ROOT, "pyproject.toml"), "rb") as f:
            spec = tomllib.load(f)["project"]["requires-python"]
        return tuple(int(x) for x in re.search(r">=\s*(\d+(?:\.\d+)*)", spec).group(1).split("."))
    except (OSError, KeyError, AttributeError, ValueError, tomllib.TOMLDecodeError):
        return (3, 12)


VALUES_FROM = "from your own secret store (never from a chat, a log or the repository)"


def env_check(workspace: str, proj: dict, ci: bool = False) -> tuple[bool, str]:
    """.env has every name of .env.example and of project.yaml (with ci: only those of ci.secrets, the ones a runner
    gets). Only names are ever shown, never a value."""
    from common import read_env, variable_names
    if ci:
        needed = sorted(str(x) for x in ((proj.get("ci") or {}).get("secrets") or []))
    else:
        needed = sorted(set(read_env(os.path.join(workspace, ".env.example"))) | set(variable_names(proj)))
    if not needed:
        return True, "no variable needed (.env.example and project.yaml name none)"
    path = os.path.join(workspace, ".env")
    if not os.path.isfile(path):
        start = ("copy .env.example to .env" if os.path.isfile(os.path.join(workspace, ".env.example"))
                 else "create .env")
        return False, f"it does not exist: {start} and fill {', '.join(needed)} {VALUES_FROM}"
    env = read_env(path)
    absent = [n for n in needed if n not in env]
    empty = [n for n in needed if n in env and not env[n]]
    if not absent and not empty:
        return True, f"the {len(needed)} variable(s) of .env.example and project.yaml are set (values not shown)"
    parts = ([f"misses {', '.join(absent)}"] if absent else []) + \
        ([f"without a value: {', '.join(empty)}"] if empty else [])
    return False, (f"{'; '.join(parts)} — only the cases that use them are blocked (the rest can run); fill them "
                   f"{VALUES_FROM}")


def environment(workspace: str, proj: dict, ci: bool = False) -> list[tuple[bool, str, str]]:
    """(found, tool, detail or how to install it) for what this computer needs to work on the workspace: always
    git, Python, .env and the skills; then per tracker and active module. Missing tools are warnings unless
    --strict. ci: a runner of the workspace's CI (.env holds only ci.secrets)."""
    out = []
    add = out.append
    exe = which("git")
    add((bool(exe), "git", exe or "install git (https://git-scm.com/downloads); the workspace is a git repository"))
    have, need = python_version(), required_python()
    add((have >= need, "python", f"{'.'.join(map(str, have))} (qa-assistant needs >= {'.'.join(map(str, need))})"
         + ("" if have >= need else ": install a newer Python, then `pip install -e .` again")))
    ok, detail = env_check(workspace, proj, ci)
    add((ok, ".env", detail))
    try:
        import sync_skills
        state = skills_state()
        pending = sync_skills.pending(state)        # its own rule: a link or the user's own skill is never pending
        add((not pending, "skills", f"{sync_skills.in_sync(state)} with the global copy" if not pending else
             f"{len(pending)} skill(s) differ from the global copy ({', '.join(pending)}): "
             "python scripts/sync_skills.py --apply"))
    except OSError as e:
        add((False, "skills", f"cannot compare with the global copy ({e}): python scripts/sync_skills.py"))

    modules = proj.get("modules") or []
    if proj.get("tracker") == "excel":
        mechanism = (((proj.get("excel") or {}).get("recalc") or {}).get("mechanism")) or "libreoffice"
        if mechanism == "excel-com":
            add((True, "recalculation", "excel-com (desktop Excel on Windows; LibreOffice not needed)"))
        elif ci:
            # the run job never applies its run log: apply.yml installs LibreOffice and applies it after the merge
            add((True, "recalculation", "not on this runner: qa-apply.yml installs LibreOffice and applies "
                 + "the run log after the merge"))
        else:
            exe = soffice()
            add((bool(exe), "libreoffice", exe or "the workbook's recalculation needs it: install LibreOffice "
                 "(e.g. `winget install TheDocumentFoundation.LibreOffice`, `apt install libreoffice-calc`, "
                 "`brew install --cask libreoffice`)"))
    if {"functional-web", "exploratory"} & set(modules):
        exe = which("node")
        add((bool(exe), "node", exe or "the Playwright MCP runs with npx: install Node.js 22+ (https://nodejs.org)"))
        if (proj.get("web") or {}).get("driver") == "cli":
            import pw_cli
            ok, detail = pw_cli.readiness(workspace, proj)
            add((ok, "playwright-cli", detail))
    if "accessibility" in modules:
        installed = qa_audit_installed()
        add((installed, "qa-audit", "importable" if installed else
             "pip install -e . (from the root of qa-assistant), then qa-audit doctor"))
        engine = str((proj.get("accessibility") or {}).get("browser") or "chromium")
        engines = playwright_browsers() if installed else None
        if engines is None:
            add((False, f"browser {engine}", ("unknown until qa-audit is installed; then "
                                              f"python -m playwright install {engine} and qa-audit doctor")))
        else:
            add((engine in engines, f"browser {engine}",
                 "downloaded (qa-audit doctor starts it and checks it)" if engine in engines else
                 f"python -m playwright install {engine}, then qa-audit doctor"))
    if "mobile" in modules:
        m = proj.get("mobile") or {}
        platform = str(m.get("platform") or "")
        ios_section = m.get("ios") if isinstance(m.get("ios"), dict) else None
        exe = which("maestro")
        try:
            from common import mobile_target as _mt
            input_now = _mt(m)[1] if platform == "android" else None
        except ValueError:
            input_now = None
        if exe:
            java, detail = java_ready()
            add((java, "maestro", exe if java else f"{exe}, but {detail}"))
        elif platform == "android" and input_now == "adb":
            add((False, "maestro", ("install the Maestro CLI (https://maestro.mobile.dev; it needs Java 17+): "
                                    "mobile.input adb runs the flows with it")))
        elif platform == "ios":     # the iOS verdict is the ios-simulator line below (technique-mobile.md §1.5)
            add((True, "maestro", "not installed; the iOS simulator needs it: see the ios-simulator line"))
        else:       # the Android driver needs no Maestro (technique-mobile.md §1.2)
            add((True, "maestro", ("not installed; not needed by this target (input "
                                   f"{input_now}); only the Maestro flows (mobile.flows, emulator) need it")))
        if platform == "android":
            tools = android_tools()
            sdk = ("install the Android SDK (Android Studio or the command-line tools) and set ANDROID_HOME; then "
                   f"python scripts/setup_emulator.py {workspace} --dry-run")
            add((bool(tools.get("adb")), "adb", tools.get("adb") or sdk))
            from common import mobile_target
            try:
                target, input_ = mobile_target(m)       # QA_MOBILE_SERIAL / QA_MOBILE_INPUT over project.yaml
            except ValueError as e:
                target, input_ = mobile_target(m, input_="adb")[0], None
                add((False, "mobile input", str(e)))
            if input_ == "driver":
                usable, detail = (driver_on_device(tools["adb"], target) if tools.get("adb")
                                  else (False, "needs adb"))
                add((usable, "android-driver", detail))
            serial = str(target or "")
            if serial and not serial.startswith("emulator-"):
                add((True, "emulator", f"not needed: the target is the device {serial}"))
            else:
                add((bool(tools.get("emulator")), "emulator", tools.get("emulator") or sdk))
        if platform == "ios" or ios_section is not None:
            exe = which("xcrun")
            add((bool(exe), "xcrun", exe or "iOS needs macOS with Xcode (xcode-select --install)"))
            # iOS runs on a simulator through Maestro (decision of 27.11.2026, technique-mobile.md §1.5); WebDriverAgent
            # (a physical iPhone) is checked only for a project that keeps that path by setting mobile.ios.wda_url
            if (ios_section or {}).get("wda_url"):
                add(wda_reachable(ios_section["wda_url"]))
            else:
                add(ios_simulator_ready())
        if platform in ("android", "ios"):
            build = m.get("build") if isinstance(m.get("build"), dict) else {}
            source = str(build.get("source") or "").strip()
            add((bool(source), "build", (f"not in git; get it from mobile.build.source ({source})"
                                         + (": python scripts/workspace_build.py <workspace> fetch"
                                            if source.startswith("release ") else "")
                                         + (", checked against mobile.build.sha256" if build.get("sha256") else "")
                                         if source else "mobile.build.source is not set: write where the build "
                                         "comes from (the build is never committed)")))
    if proj.get("tickets"):
        out += ticket_sources(workspace)
    if isinstance(proj.get("specs"), dict):
        out.append(spec_source(workspace, proj))
    return out


def ticket_sources(workspace: str) -> list[tuple[bool, str, str]]:
    """How /analyze-ticket can read each source: a token set in .env (names only), or a logged-in session."""
    try:
        config = tickets_config.load(workspace)
    except tracker_config.ConfigError as e:
        return [(False, "tickets", str(e))]
    out = []
    for source in config.sources.values():
        tool = f"ticket source {source.id}"
        if source.access != "api":
            out.append((True, tool, (f"{source.service} through a logged-in browser (technique-tickets.md 4.3): "
                                    "whether a session is open is seen when reading")))
            continue
        missing = [n for n, ok in tickets_config.credentials_state(config, source).items() if not ok]
        out.append((not missing, tool, f"{source.service} through its API, credentials set (values not shown); "
                                       "configuration only, access not confirmed: python -m adapters.tickets "
                                       "<workspace> sources --online"
                     if not missing else f"{source.service}: .env misses {', '.join(missing)}: {VALUES_FROM}"))
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Validates a workspace's project.yaml.")
    ap.add_argument("workspace")
    ap.add_argument("--environment", action="store_true",
                    help="also check the tools this computer needs for the workspace's modules (methodology 12.3)")
    ap.add_argument("--strict", action="store_true", help="with --environment: a missing tool gives exit 1")
    ap.add_argument("--ci", action="store_true", help="with --environment, on a runner of the workspace's CI: .env "
                                                      "needs only the names of ci.secrets")
    a = ap.parse_args(argv)
    if (a.strict or a.ci) and not a.environment:
        ap.error("--strict and --ci only apply with --environment")
    if not os.path.isfile(os.path.join(a.workspace, "project.yaml")):
        hint = (": the workspace is from before the translation, convert it with scripts/migrate_workspace.py"
                if os.path.isfile(os.path.join(a.workspace, "projeto.yaml")) else "")
        print(f"ERROR: no project.yaml in {a.workspace}{hint}", file=sys.stderr)
        return 2
    from common import ProjectError, read_project
    try:
        problems, warnings = validate(a.workspace)
    except ProjectError as e:       # nothing else can be checked
        print(f"PROBLEM: {e}\n1 problem(s), 0 warning(s)")
        return 1
    for p in problems:
        print(f"PROBLEM: {p}")
    for w in warnings:
        print(f"warning: {w}")
    print(f"{len(problems)} problem(s), {len(warnings)} warning(s)")
    if not a.environment:
        return 1 if problems else 0
    checks = environment(a.workspace, usable(read_project(a.workspace))[0], a.ci)
    for ok, tool, detail in checks:
        print(f"[{'ok' if ok else 'missing'}] {tool}: {detail}")
    missing = sum(1 for ok, _, _ in checks if not ok)
    print(f"environment: {missing} missing" + ("" if not missing else
          " (problems with --strict)" if a.strict else " (warnings; --strict makes them problems)"))
    return 1 if problems or (a.strict and missing) else 0


if __name__ == "__main__":
    # on Windows, output read through a pipe (e.g. Claude Code) came in cp1252 and accents arrived garbled
    for _s in (sys.stdout, sys.stderr):
        _s.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
