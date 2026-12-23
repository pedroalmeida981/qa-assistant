"""Redaction of secrets in text evidence (docs/qa-audit.md §7).

Traces and videos cannot be redacted (binary, page content): they are off by default. Everything textual the
engine writes (headers, logs) goes through here first.
"""

from __future__ import annotations

import html
import re

REDACTED = "«redacted»"
SECRET_HEADERS = {"authorization", "proxy-authorization", "cookie", "set-cookie", "x-api-key", "api-key",
                  "x-auth-token", "x-csrf-token", "x-xsrf-token"}
_URL = re.compile(r"(https?://[^/?#\s]*)(\S*)", re.IGNORECASE)


def _pattern(value: str) -> re.Pattern:
    """The value as typed, percent-encoded in a URL (any character, either case) or escaped in HTML."""
    out = []
    for c in value:
        if c.isascii() and c.isalnum():
            out.append(c)
            continue
        forms = [re.escape(c), "(?i:" + "".join(f"%{b:02x}" for b in c.encode("utf-8", "surrogatepass")) + ")"]
        if c == " ":
            forms.append(r"\+")
        if html.escape(c) != c:
            forms.append(re.escape(html.escape(c)))
            if c in "'\"":
                forms.append("&#39;" if c == "'" else "&#34;")
        out.append("(?:" + "|".join(sorted(forms, key=len, reverse=True)) + ")")
    return re.compile("".join(out))


class Redactor:
    """Redacts secret headers by name and known secret values (e.g. credentials from the environment)."""

    def __init__(self, secret_values: dict[str, str] | None = None):
        # longest first, so a secret that contains another is replaced whole
        self.values = sorted(((v, k) for k, v in (secret_values or {}).items() if v), key=lambda x: -len(x[0]))
        self._patterns = [(_pattern(v), f"«{k}»") for v, k in self.values]

    def text(self, s: str) -> str:
        for pattern, label in self._patterns:
            s = pattern.sub(lambda m, label=label: label, s)
        return s

    def url(self, s: str) -> str:
        """An address: its scheme and host are kept (the person's own target: a short user name such as "demo" is
        often part of it), the rest is redacted. Anything else is redacted as text."""
        m = _URL.fullmatch(s)
        # an "@" anywhere: a password typed with "/" or "#" puts the rest of the login after the host
        return m.group(1) + self.text(m.group(2)) if m and "@" not in s else self.text(s)

    def headers(self, h: dict) -> dict:
        return {k: (REDACTED if k.lower() in SECRET_HEADERS else self.text(str(v))) for k, v in h.items()}
