"""results.json: the complete run, machine-readable."""

from __future__ import annotations

import json

from . import write_text


def write(result, path: str) -> None:
    write_text(path, json.dumps(result.to_dict(), ensure_ascii=False, indent=2, default=str) + "\n")
