"""robots.txt rules (docs/qa-audit.md §5), as RFC 9309 defines them. Pure logic, no browser.

Python's urllib.robotparser knows no wildcards and lets the first matching rule win, so a site's own rules were
read as "allowed". No regular expression is built from the file: a hostile pattern costs linear time.
"""

from __future__ import annotations

import re
from urllib.parse import quote, urlsplit

AGENT = "qa-audit"
MAX_CHARS = 512 * 1024            # the RFC asks for at least 500 KiB; the rest of a longer file is not read
_TOKEN = re.compile(r"\*|[A-Za-z_-]+")
_ESCAPE = re.compile(r"%([0-9A-Fa-f]{2})")
_UNRESERVED = re.compile(r"[A-Za-z0-9._~-]")


def _canonical(text: str) -> str:
    """One spelling per path: other characters percent-encoded, needless escapes undone, %2f as %2F."""
    def undo(m: re.Match) -> str:
        c = chr(int(m.group(1), 16))
        return c if _UNRESERVED.fullmatch(c) else m.group(0).upper()
    return _ESCAPE.sub(undo, quote(text, safe="%/:?#[]@!$&'()*+,;=~", errors="replace"))


def _matches(pattern: str, path: str) -> bool:
    anchored = pattern.endswith("$")
    first, *rest = (pattern[:-1] if anchored else pattern).split("*")
    if not path.startswith(first):
        return False
    pos = len(first)
    if not rest:
        return not anchored or pos == len(path)
    last = rest.pop() if anchored else ""
    for piece in rest:
        pos = path.find(piece, pos)
        if pos < 0:
            return False
        pos += len(piece)
    return not anchored or (len(path) - len(last) >= pos and path.endswith(last))


class Robots:
    def __init__(self, text: str, agent: str = AGENT):
        self._sitemaps: list[str] = []
        groups: dict[str, list[tuple[str, bool]]] = {}       # agent -> [(pattern, allow)]
        agents: list[str] = []                               # the agents of the group being read
        rules_seen = False
        for raw in text[:MAX_CHARS].lstrip("\ufeff").splitlines():
            key, colon, value = raw.split("#", 1)[0].partition(":")
            key, value = key.strip().lower(), value.strip()
            if not colon:
                continue
            if key == "user-agent":
                if rules_seen:
                    agents, rules_seen = [], False
                token = _TOKEN.match(value)
                if token:
                    agents.append(token.group(0).lower())
                    groups.setdefault(agents[-1], [])
            elif key in ("allow", "disallow"):
                rules_seen = True
                if value:                                    # an empty Disallow forbids nothing
                    for a in agents:
                        groups[a].append((_canonical(value), key == "allow"))
            elif key == "sitemap" and value:
                self._sitemaps.append(value)
        self._rules = groups.get(agent.lower(), groups.get("*", []))

    def allowed(self, url: str) -> bool:
        """The longest matching rule decides; Allow wins a tie; no match means allowed."""
        p = urlsplit(url)
        path = _canonical((p.path or "/") + ("?" + p.query if p.query else ""))
        best, allow = -1, True
        for pattern, allows in self._rules:
            size = len(pattern)
            if (size > best or (size == best and allows)) and _matches(pattern, path):
                best, allow = size, allows
        return allow

    def site_maps(self) -> list[str]:
        return list(self._sitemaps)
