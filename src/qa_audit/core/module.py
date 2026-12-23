"""The contract every audit module implements (docs/qa-audit.md §10)."""

from __future__ import annotations

import inspect
import os
from typing import ClassVar

import yaml


class AuditModule:
    name = ""                  # used by --type; lowercase, e.g. "accessibility"
    title = ""                 # shown in the terminal and reports
    description = ""
    id_prefix = ""             # finding ids, e.g. "ACC" -> ACC-001
    requires_browser = True
    # modules run on each page in this order: ones that only read the page first (performance measures an untouched
    # page), ones that interact with it (Tab key, viewport changes) last
    order = 50
    in_full = True             # False: runs only when asked for by name (docs/qa-audit.md §2, §19)
    manual_checks: ClassVar[list[dict]] = []   # [{"id", "title", "how", "references"}], listed in the report, never "done"
    disclaimer = ""            # shown with the module's results
    # the check that says "my automated rules could not run on this page"; on every page, --fail-on cannot pass (§2)
    not_run_check = ""

    @property
    def package_dir(self) -> str:
        return os.path.dirname(inspect.getfile(type(self)))

    def default_config(self) -> dict:
        path = os.path.join(self.package_dir, "config.yaml")
        if not os.path.isfile(path):
            return {}
        with open(path, encoding="utf-8") as f:
            return yaml.safe_load(f) or {}

    def validate_config(self, cfg: dict) -> list[str]:
        """Problems in this module's configuration (modules.<name>); any makes the run a usage error (exit 2)."""
        return []

    def applicable(self, ctx) -> tuple[bool, str]:
        """(applies, reason) — used by --type full to skip modules that make no sense for the target."""
        return True, ""

    def on_page(self, page, info, ctx) -> None:
        """Called once per visited page while it is loaded (page: Playwright Page; info: PageInfo)."""

    def finalize(self, ctx) -> None:
        """Called after the crawl."""
