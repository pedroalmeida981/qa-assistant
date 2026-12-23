"""Configuration (docs/qa-audit.md §4).

Precedence: built-in defaults < each module's config.yaml < --config file < command-line options.
A configuration file never holds credentials: a secret-looking key with a literal value is refused.
"""

from __future__ import annotations

import copy
import os
import re
from urllib.parse import urlsplit

import yaml

ENGINES = ("chromium", "firefox", "webkit")


def parse_engines(text: str):
    """--browser: one engine (a string, as before), several (a list) or "all" (docs/qa-audit.md §21)."""
    items = [x.strip().lower() for x in text.split(",") if x.strip()]
    return items[0] if len(items) == 1 else items


def engines(cfg: dict) -> list[str]:
    """The engines of browser.engine, in order. ValueError for anything but known, distinct engines."""
    e = (cfg.get("browser") or {}).get("engine")
    items = list(ENGINES) if e == "all" else [e] if isinstance(e, str) else e
    if not isinstance(items, list) or not items or not all(isinstance(x, str) for x in items):
        raise ValueError(f"browser.engine must be one of {', '.join(ENGINES)}, a list of them, or 'all'")
    bad = [x for x in items if x not in ENGINES]
    if bad:
        raise ValueError(f"browser.engine: unknown engine(s) {', '.join(bad)} (use {', '.join(ENGINES)} or 'all')")
    if len(set(items)) != len(items):
        raise ValueError("browser.engine lists an engine twice")
    return items
SCREENSHOT_MODES = ("off", "on-problem", "all")
TRACE_MODES = ("off", "on", "retain-on-problem")
REPORT_FORMATS = ("html", "json", "csv", "md")
FAIL_ON = ("critical", "high", "medium", "low", "info", "none")

DEFAULTS: dict = {
    "browser": {
        "engine": "chromium",
        "headless": True,
        "viewport": {"width": 1440, "height": 900},
        "device": None,
        "timeout_ms": 30000,
        "ignore_https_errors": False,
    },
    "crawl": {
        "max_pages": 20,
        "max_depth": 2,
        "delay_ms": 500,
        "respect_robots": True,
        "exclude": [],
        "pages": [],
        "follow_links": True,
        "audit_error_pages": False,
        "sitemap": False,
    },
    "network": {"block_third_party": False},
    "evidence": {
        "screenshots": "on-problem",
        "max_element_screenshots": 5,
        "video": False,
        "trace": "off",
    },
    "output": {
        "directory": "qa-output",
        "formats": list(REPORT_FORMATS),
        "cleanup": False,
    },
    "fail_on": "high",
    "safety": {"allow_submit": False},
    "auth": None,
    "modules": {},
}

# a key that names a secret; "<name>_env" (the name of an environment variable) is allowed
SECRET_KEY = re.compile(r"(^|_)pass(word|wd)?$|secret|token|api[_-]?key|apikey|authorization|cookie|credential",
                        re.IGNORECASE)


class ConfigError(ValueError):
    """Invalid configuration or usage (exit code 2)."""


def deep_merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if v is None and isinstance(out.get(k), dict):
            continue                   # a section whose lines are all commented out: the defaults stay
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def find_literal_secrets(obj, path: str = "") -> list[str]:
    """Paths of secret-looking keys that carry a literal value (docs/qa-audit.md §4)."""
    found = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            p = f"{path}.{k}" if path else str(k)
            key = str(k)
            literal = v not in (None, "", False) and not isinstance(v, (dict, list))
            if SECRET_KEY.search(key) and not key.lower().endswith("_env") and literal:
                found.append(p)
            found.extend(find_literal_secrets(v, p))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            found.extend(find_literal_secrets(v, f"{path}[{i}]"))
    return found


def load_file(path: str) -> dict:
    if not os.path.isfile(path):
        raise ConfigError(f"configuration file not found: {path}")
    try:
        with open(path, encoding="utf-8-sig") as f:
            data = yaml.safe_load(f) or {}
    except OSError as e:
        raise ConfigError(f"{path}: cannot be read: {e.strerror or e}") from e
    except UnicodeDecodeError as e:
        raise ConfigError(f"{path}: the file is not UTF-8 text; save it with UTF-8 encoding") from e
    except (yaml.YAMLError, ValueError) as e:      # ValueError: e.g. a date that does not exist
        # where and why, never the line itself: it can hold a secret
        mark = getattr(e, "problem_mark", None)
        why = getattr(e, "problem", None) or (str(e) if not isinstance(e, yaml.YAMLError) else "syntax error")
        raise ConfigError(f"{path}: invalid YAML" + (f" at line {mark.line + 1}" if mark else "") + f": {why}") from None
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: the configuration must be a mapping")
    secrets = find_literal_secrets(data)
    if secrets:
        raise ConfigError(f"{path}: credentials are not allowed in configuration files ({', '.join(secrets)}); "
                          "name an environment variable instead (e.g. pass_env: SHOP_ADMIN_PASS)")
    return data


def validate_url(url: str) -> str:
    """The target URL, normalized (no fragment). ConfigError if it is not http(s) with a host."""
    try:
        parts = urlsplit((url or "").strip())
        if "@" in parts.netloc:
            raise ConfigError("the target URL carries a user name or password: remove it (the engine would print it "
                              "in the reports and never use it); a login is configured under auth: "
                              "(docs/qa-audit.md §20)")
        _ = parts.port                  # read here: a bad port only fails when it is asked for
        valid = parts.scheme in ("http", "https") and bool(parts.hostname)
    except ConfigError:
        raise
    except ValueError:                  # a port that is no number, a broken IPv6 address
        valid = False
    if not valid:
        shown = repr(url) if "@" not in (url or "") else "(not shown: it may carry a password)"
        raise ConfigError(f"invalid target URL {shown}: expected http:// or https:// with a host")
    return parts._replace(fragment="").geturl()


def parse_viewport(text: str) -> dict:
    m = re.fullmatch(r"(\d{2,5})x(\d{2,5})", (text or "").strip().lower())
    if not m:
        raise ConfigError(f"invalid viewport {text!r}: expected WIDTHxHEIGHT, e.g. 1440x900")
    return {"width": int(m.group(1)), "height": int(m.group(2))}


def build(file_path: str | None = None, overrides: dict | None = None, module_defaults: dict | None = None) -> dict:
    """The effective configuration. module_defaults: {module name: its config.yaml}."""
    cfg = copy.deepcopy(DEFAULTS)
    cfg["modules"] = deep_merge(cfg["modules"], module_defaults or {})
    if file_path:
        cfg = deep_merge(cfg, load_file(file_path))
    cfg = deep_merge(cfg, overrides or {})
    for section, key in (("browser", "timeout_ms"), ("evidence", "max_element_screenshots")):
        value = cfg[section].get(key) if isinstance(cfg[section], dict) else None
        if isinstance(value, str) and value.strip().isdecimal():
            cfg[section][key] = int(value)            # "30000" in quotes
    validate(cfg)
    return cfg


def _number(value, low: int = 0) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value >= low


def _valid_address(text: str) -> bool:
    try:
        _ = urlsplit(text).port
        return True
    except ValueError:
        return False


def validate(cfg: dict) -> None:
    sections = [k for k, v in DEFAULTS.items() if isinstance(v, dict)]
    problems = [f"{k} must be a mapping of options" for k in sections if not isinstance(cfg.get(k), dict)]
    if not problems:
        problems = [f"modules.{k} must be a mapping of options" for k, v in cfg["modules"].items()
                    if v is not None and not isinstance(v, dict)]
    if problems:
        raise ConfigError("; ".join(problems))
    b, c, e, o = cfg["browser"], cfg["crawl"], cfg["evidence"], cfg["output"]
    try:
        engines(cfg)
    except ValueError as ex:
        problems.append(str(ex))
    vp = b.get("viewport")
    if not (isinstance(vp, dict) and isinstance(vp.get("width"), int) and isinstance(vp.get("height"), int)):
        problems.append("browser.viewport needs integer width and height, e.g. {width: 1440, height: 900}")
    if not _number(b.get("timeout_ms")):
        problems.append("browser.timeout_ms must be a number of milliseconds, e.g. 30000")
    if b.get("device") is not None and not isinstance(b["device"], str):
        problems.append("browser.device must be the name of a Playwright device")
    if not _number(e.get("max_element_screenshots")):
        problems.append("evidence.max_element_screenshots must be a number >= 0")
    if not isinstance(o.get("directory"), str) or not o["directory"]:
        problems.append("output.directory must be a folder")
    for key, lo in (("max_pages", 1), ("max_depth", 0), ("delay_ms", 0)):
        if not isinstance(c.get(key), int) or c[key] < lo:
            problems.append(f"crawl.{key} must be an integer >= {lo}")
    if not isinstance(c.get("exclude"), list):
        problems.append("crawl.exclude must be a list of regular expressions")
    elif not all(isinstance(x, str) for x in c["exclude"]):
        problems.append("crawl.exclude: each regular expression must be text (put a number in quotes)")
    else:
        for pat in c["exclude"]:
            try:
                re.compile(pat)
            except re.error as ex:
                problems.append(f"crawl.exclude: invalid regular expression {pat!r}: {ex}")
    if not isinstance(c.get("pages"), list) or not all(isinstance(x, str) and x for x in c["pages"]):
        problems.append("crawl.pages must be a list of URLs or paths")
    else:
        problems += [f"crawl.pages: {x!r} is not a valid URL" for x in c["pages"] if not _valid_address(x)]
    if not isinstance(c.get("follow_links"), bool):
        problems.append("crawl.follow_links must be true or false")
    if not isinstance(c.get("audit_error_pages"), bool):
        problems.append("crawl.audit_error_pages must be true or false")
    if not isinstance(c.get("sitemap"), bool):
        problems.append("crawl.sitemap must be true or false")
    if e.get("screenshots") not in SCREENSHOT_MODES:
        problems.append(f"evidence.screenshots must be one of {', '.join(SCREENSHOT_MODES)}")
    if str(e.get("trace")) not in TRACE_MODES:
        problems.append(f"evidence.trace must be one of {', '.join(TRACE_MODES)}")
    formats = o.get("formats")
    bad = [str(f) for f in formats if f not in REPORT_FORMATS] if isinstance(formats, list) else []
    if not isinstance(formats, list):
        problems.append(f"output.formats must be a list (available: {', '.join(REPORT_FORMATS)})")
    if bad:
        problems.append(f"output.formats: unknown {', '.join(bad)} (available: {', '.join(REPORT_FORMATS)})")
    if not isinstance((cfg.get("safety") or {}).get("allow_submit"), bool):
        problems.append("safety.allow_submit must be true or false")
    if cfg.get("fail_on") not in FAIL_ON:
        problems.append(f"fail_on must be one of {', '.join(FAIL_ON)}")
    if problems:
        raise ConfigError("; ".join(problems))

