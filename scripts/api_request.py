"""
One HTTP request with redacted evidence (technique-api.md; plan, task 3.1).

Replaces {{VARIABLE}} (URL, headers, body) with the values of the workspace's
.env and of the API session, makes the request and prints the evidence as JSON
with the secrets redacted: authentication headers, JSON keys with token /
password / secret / api_key in the name, and the literal value of any .env
variable, of an environment variable the request uses (or whose name says it is
a secret) and of a session secret. No secret reaches the output.

    python scripts/api_request.py <workspace> <METHOD> <url|path>
        [-H "Name: value"]... [--json '{...}' | --json-file f.json]
        [--expected 201] [--save field=NAME]... [--save-secret field=NAME]...
        [--output runs/evidence/<case>.json] [--timeout 30]

- A relative path uses api.base_url from project.yaml. In Git Bash (Windows)
  write it without the leading slash (booking/1): the shell converts /booking
  into a Windows path before the script sees it.
- --save / --save-secret keep a field of the JSON response (e.g. token,
  bookingid, 0.bookingid) in <workspace>/.api-session.env, for the following
  requests to use {{NAME}}. Secrets are always redacted in the output.
  .api-session.env must be in the workspace's .gitignore.
- A redirect (3xx) is the response: it is not followed, so no credential goes to
  another host. "redirect" says where it points (host and path, no query).
- Once the request was sent the evidence is always written, also when a field of
  --save does not exist ("not_saved" says why).

Exit codes:
  0  request made (and, with --expected, same status code)
  1  request made, but the status code differs from --expected, or a field was not saved
  2  invalid usage or configuration (nothing was requested)
  3  no response, or not a complete one (timeout, connection refused, DNS, TLS): Blocked by environment
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime

from common import (
    REDACTED,
    SECRET_HEADERS,
    OutsideWorkspace,
    ProjectError,
    Redactor,
    atomic_write,
    env_quoted,
    read_env,
    read_project,
    read_workspace_env,
    sensitive_name,
    variable_names,
    workspace_path,
)

SESSION = ".api-session.env"
PLACEHOLDER = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")


class UsageError(Exception):
    """Invalid usage or configuration (code 2)."""


class _NotFollowed(urllib.request.HTTPRedirectHandler):
    """A 3xx is the response. urllib would repeat the request, Authorization and Cookie included, on another host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


OPENER = urllib.request.build_opener(_NotFollowed)


def read_session(workspace: str) -> tuple[dict[str, str], set[str]]:
    """Saved values and the set of those that are secrets (lines '#secret NAME')."""
    path = os.path.join(workspace, SESSION)
    values = read_env(path)
    secrets = set()
    if os.path.isfile(path):
        with open(path, encoding="utf-8") as f:
            secrets = {m.group(1) for m in re.finditer(r"^#secret (\w+)$", f.read(), re.MULTILINE)}
    return values, secrets


def save_session(workspace: str, name: str, value: str, secret: bool) -> None:
    values, secrets = read_session(workspace)
    values[name] = value
    (secrets.add if secret else secrets.discard)(name)
    atomic_write(workspace_path(workspace, SESSION), "".join([       # whole or not at all, and readable only by its owner
        "# qa-assistant API session (scripts/api_request.py) -- NOT for git\n",
        *(f"#secret {k}\n" for k in sorted(secrets)), *(f"{k}={env_quoted(v)}\n" for k, v in values.items())]))


def substitute(text: str, vars_: dict[str, str]) -> str:
    def swap(m):
        if m.group(1) not in vars_:
            raise UsageError(f"variable {{{{{m.group(1)}}}}} not defined in .env nor in the API session")
        return vars_[m.group(1)]
    return PLACEHOLDER.sub(swap, text)


def field(obj, path: str):
    """'token', 'booking.firstname', '0.bookingid'."""
    for part in path.split("."):
        if isinstance(obj, list) and part.isdigit() and int(part) < len(obj):
            obj = obj[int(part)]
        elif isinstance(obj, dict) and part in obj:
            obj = obj[part]
        else:
            raise KeyError(f"field '{path}' does not exist in the response")
    return obj


def base_url(workspace: str) -> str | None:
    """api.base_url of the workspace's project.yaml; None without it, or without the file."""
    return _base_url_of(_project(workspace))


def _project(workspace: str) -> dict:
    try:
        return read_project(workspace)
    except FileNotFoundError:
        return {}
    except ProjectError as e:
        raise UsageError(str(e)) from None


def _base_url_of(proj: dict) -> str | None:
    api = proj.get("api") or {}
    if not isinstance(api, dict):
        raise UsageError("the api section of the workspace's project.yaml is not a map of keys")
    return str(api.get("base_url") or "").rstrip("/") or None


def sendable(url: str) -> str:
    """The URL as it goes on the wire: accents and spaces percent-encoded, a host with accents in its ASCII form."""
    if re.search(r"[\x00-\x1f\x7f]", url):
        raise UsageError("the URL has a control character")
    try:
        parts = urllib.parse.urlsplit(url)
        host = parts.netloc if parts.netloc.isascii() else parts.netloc.encode("idna").decode("ascii")
        if not parts.hostname:
            raise ValueError
        _ = parts.port
    except ValueError:                                  # the value itself may be a secret: not shown
        raise UsageError("the URL has no valid host or port") from None
    safe = "%/:?#[]@!$&'()*+,;=~|^{}\"<>\\`"               # only what cannot be sent changes
    return urllib.parse.urlunsplit((parts.scheme, host, *(urllib.parse.quote(p, safe=safe) for p in parts[2:])))


def location(url: str, target: str) -> dict:
    """Where a 3xx points: scheme, host and path. Its query may carry a code or a token."""
    try:
        to = urllib.parse.urlsplit(urllib.parse.urljoin(url, target))
    except ValueError:
        return {"to": "(the Location header is not a valid address)", "followed": False, "other_host": None}
    here = urllib.parse.urlsplit(url)
    host = to.netloc.rpartition("@")[2]
    return {"to": f"{to.scheme}://{host}{to.path}", "followed": False,
            "other_host": (to.scheme, host.lower()) != (here.scheme, here.netloc.rpartition("@")[2].lower())}


def leaves(value) -> list[str]:
    """The texts inside a value of the response: a secret saved from an object is each of them."""
    if isinstance(value, dict):
        return [x for v in value.values() for x in leaves(v)]
    if isinstance(value, list):
        return [x for v in value for x in leaves(v)]
    return [] if value is None or isinstance(value, bool) else [str(value)]


def save_arguments(a) -> list[tuple[str, str, bool]]:
    """(field, NAME, secret) of --save and --save-secret, checked before the request."""
    out = []
    for g, secret in [(g, False) for g in a.save] + [(g, True) for g in a.save_secret]:
        path, sep, name = g.partition("=")
        if not sep or not path or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
            raise UsageError(f"--save expects field=NAME -- {g!r}")
        out.append((path, name, secret))
    return out


def request(a) -> tuple[int, dict]:
    to_save = save_arguments(a)
    try:
        env = read_workspace_env(a.workspace)
        session, session_secrets = read_session(a.workspace)
    except UnicodeDecodeError:
        raise UsageError(f"the .env or {SESSION} of the workspace is not UTF-8 text") from None
    proj = _project(a.workspace)
    if a.json_file:
        try:
            with open(a.json_file, encoding="utf-8-sig") as f:
                a.json = f.read()
        except (OSError, UnicodeDecodeError) as e:
            raise UsageError(f"--json-file {a.json_file} cannot be read ({type(e).__name__})") from None

    vars_ = {**os.environ, **env, **session}
    named = variable_names(proj)
    # redact by value: everything from .env (Redactor tells flags from secrets), the session's secrets always, and of
    # the environment what this request uses, what project.yaml names and what is a secret by its name
    used = {m for text in (a.url, a.json or "", *a.H) for m in PLACEHOLDER.findall(text)}
    by_value = {k: v for k, v in os.environ.items() if k in used or k in named or sensitive_name(k)}
    by_value.update(env)
    by_value.update({k: session[k] for k in session_secrets if k in session})
    sensitive = {*named, *session_secrets}
    red = Redactor(by_value, sensitive=sensitive)

    url = substitute(a.url, vars_)
    if re.match(r"^[A-Za-z]:[/\\]", url):
        # Git Bash (MSYS) converts arguments such as /booking into C:/Program Files/Git/booking
        raise UsageError(f"the path arrived converted by the shell ({red.text(url)}): write the path without the "
                         "leading slash (booking/1) or run with MSYS_NO_PATHCONV=1")
    if not re.match(r"^https?://", url):  # path relative to api.base_url, with or without a leading slash
        base = _base_url_of(proj)
        if not base:
            raise UsageError(f"relative path ({red.text(url)}) without api.base_url in the workspace's project.yaml")
        url = base + "/" + url.lstrip("/")

    headers = {}
    for h in a.H:
        name, sep, value = h.partition(":")
        if not sep:
            raise UsageError(f"header without ':' -- {h!r}")
        value = substitute(value.strip(), vars_)
        try:
            value.encode("latin-1")
        except UnicodeEncodeError:
            raise UsageError(f"the value of the header {name.strip()!r} has a character HTTP headers cannot carry") from None
        if re.search(r"[\r\n]", value) or not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", name.strip()):
            raise UsageError(f"the header {name.strip()!r} is not valid (its name, or a line break in its value)")
        headers[name.strip()] = value
    body = None
    if a.json is not None:
        body = substitute(a.json, vars_)
        try:
            json.loads(body)
        except ValueError as e:
            raise UsageError(f"invalid --json: {e}") from None
        headers.setdefault("Content-Type", "application/json")
    headers.setdefault("Accept", "application/json")

    try:
        req = urllib.request.Request(sendable(url), data=body.encode("utf-8") if body is not None else None,
                                     headers=headers, method=a.method.upper())
    except ValueError:
        raise UsageError(f"the URL is not valid: {red.text(url)}") from None
    evid = {"ts": datetime.now().isoformat(timespec="seconds"), "request": {}}

    def sent() -> dict:
        return {"method": a.method.upper(), "url": red.text(url), "headers": red.headers(headers),
                "body": red.body(body, a.max_body)}

    t0 = time.perf_counter()
    cut = ""
    try:
        try:
            answer = OPENER.open(req, timeout=a.timeout)
        except urllib.error.HTTPError as e:  # 3xx/4xx/5xx: it is a response, not an environment failure
            answer = e
        with answer as r:
            status, headers_r = getattr(r, "status", None) or r.code, dict(r.headers)
            try:
                data = r.read()
            except http.client.IncompleteRead as e:
                data, cut = e.partial, f"incomplete response: {len(e.partial)} byte(s) received, more were announced"
        text = data.decode("utf-8", errors="replace")
    except http.client.InvalidURL:
        raise UsageError(f"the URL is not valid: {red.text(url)}") from None
    except (OSError, http.client.HTTPException) as e:       # URLError and a timeout are OSError
        evid["request"] = sent()
        evid["error"] = f"no response: {red.text(str(getattr(e, 'reason', e)) or type(e).__name__)}"
        return 3, evid
    elapsed = round((time.perf_counter() - t0) * 1000)

    # what is saved is read first: a value saved as a secret is hidden in this same evidence
    values, not_saved = [], {}
    unread = {name for _, name, secret in to_save if secret} if cut else set()      # secrets that may be in the body, not read
    if to_save and not cut:
        try:
            data = json.loads(text)
        except (ValueError, RecursionError):
            data, not_saved = None, {name: "the response is not JSON" for _, name, _ in to_save}
        for path, name, secret in to_save if not not_saved else ():
            try:
                found = field(data, path)
            except KeyError as e:
                not_saved[name] = e.args[0]
                continue
            value = found if isinstance(found, str) else json.dumps(found, ensure_ascii=False)
            if secret:
                old = by_value.pop(name, None)              # the value it had may be in the request
                by_value.update({f"{name} (before)": old} if old else {})
                pieces = {name: value} if isinstance(found, str) else {
                    f"{name}{f' {n}' if n else ''}": leaf for n, leaf in enumerate(leaves(found))}
                by_value.update(pieces)
                sensitive |= {*pieces, f"{name} (before)"}
            if re.search(r"[\r\n]", value):
                not_saved[name] = f"field '{path}' has a line break: {SESSION} keeps one line per value"
            else:
                values.append((name, value, secret))
        red = Redactor(by_value, sensitive=sensitive)
        unread = {name for path, name, secret in to_save if secret and name in not_saved and name not in by_value}

    evid["request"] = sent()
    target = next((v for k, v in headers_r.items() if k.lower() == "location"), None)
    if target is not None:
        there = location(url, target)
        headers_r = {k: (there["to"] if k.lower() == "location" else v) for k, v in headers_r.items()}
        if 300 <= status < 400:
            evid["redirect"] = {**there, "to": red.text(there["to"])}
    evid["response"] = {"status": status, "time_ms": elapsed,
                        "headers": red.headers({k: v for k, v in headers_r.items()
                                                if k.lower() in {"content-type", "location"}
                                                or k.lower() in SECRET_HEADERS}),
                        "body": f"(not shown: {', '.join(sorted(unread))} could not be read from it, and it may hold the secret)"
                        if unread and text else red.body(text, a.max_body)}
    if cut:
        evid["error"] = cut
        return 3, evid

    if to_save:
        evid["saved"] = {}
        for name, value, secret in values:
            try:
                save_session(a.workspace, name, value, secret)
            except (OSError, ValueError) as e:
                not_saved[name] = f"{SESSION} could not be written ({type(e).__name__})"
                continue
            evid["saved"][name] = f"{REDACTED} ({len(value)} characters)" if secret else red.text(value)
        if not_saved:
            evid["not_saved"] = not_saved

    if a.expected is not None:
        evid["expected"] = a.expected
        evid["matches"] = status == a.expected
    return (1 if not_saved or not evid.get("matches", True) else 0), evid


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="HTTP request with redacted evidence (technique-api.md).")
    ap.add_argument("workspace")
    ap.add_argument("method")
    ap.add_argument("url")
    ap.add_argument("-H", action="append", default=[], metavar="'Name: value'")
    ap.add_argument("--json")
    ap.add_argument("--json-file")
    ap.add_argument("--expected", type=int)
    ap.add_argument("--save", action="append", default=[], metavar="field=NAME")
    ap.add_argument("--save-secret", action="append", default=[], metavar="field=NAME")
    ap.add_argument("--output", help="also write the evidence to this JSON file (inside the workspace)")
    ap.add_argument("--timeout", type=float, default=30)
    ap.add_argument("--max-body", type=int, default=4000)
    a = ap.parse_args(argv)
    try:
        target = workspace_path(a.workspace, a.output) if a.output else None   # refused before the request is made
        rc, evid = request(a)
    except (UsageError, OutsideWorkspace) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2
    out = json.dumps(evid, ensure_ascii=False, indent=1).encode("utf-8", "backslashreplace").decode("utf-8")
    print(out)
    if target:
        try:
            atomic_write(target, out + "\n")
        except OSError as e:
            print(f"ERROR: the request was made and {a.output} could not be written ({type(e).__name__}): keep the "
                  "evidence printed above", file=sys.stderr)
            return rc or 1
    return rc


if __name__ == "__main__":
    # on Windows, output read through a pipe (e.g. Claude Code) came in cp1252 and accents arrived garbled
    for _s in (sys.stdout, sys.stderr):
        _s.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
