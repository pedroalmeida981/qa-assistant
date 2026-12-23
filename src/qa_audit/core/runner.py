"""Orchestration (docs/qa-audit.md §3): discovery -> module hooks on every page -> finalize -> reports."""

from __future__ import annotations

import copy
import dataclasses
import datetime as dt
import logging
import os
import traceback
from urllib.parse import urljoin

from .. import __version__
from . import auth
from .config import ConfigError, validate_url
from .evidence import RunFolder
from .findings import CheckTally, Evidence, Finding, assign_ids, sort_key, summarize
from .privacy import Redactor


class AuditError(RuntimeError):
    """The audit stopped on an unexpected exception (exit code 4). The message is redacted; log_path has the details."""

    def __init__(self, message: str, log_path: str):
        super().__init__(message)
        self.log_path = log_path


class RunContext:
    """What a module sees: configuration, run folder and the reporting calls."""

    def __init__(self, cfg: dict, run: RunFolder, log: logging.Logger):
        self.cfg, self.run, self.log = cfg, run, log
        self.findings: list[Finding] = []
        self.tally = CheckTally()
        self.errors: list[dict] = []
        self.notes: list[str] = []
        self.metrics: list[dict] = []
        self.session = None      # browser session (set by the runner)
        self.pages = []          # PageInfo of the pages visited so far
        self.crawl = None        # CrawlResult, set before the modules' finalize
        self._state: dict[str, dict] = {}

    def state(self, module: str) -> dict:
        """Per-run scratch space of a module (module instances are shared between runs)."""
        return self._state.setdefault(module, {})

    def module_config(self, name: str) -> dict:
        return self.cfg["modules"].get(name) or {}

    def add_finding(self, finding: Finding) -> None:
        self.findings.append(finding)

    def add_metric(self, module: str, url: str, name: str, value, unit: str = "", threshold: str = "",
                   result: str = "measured", source: str = "") -> None:
        """One observed value for the metrics table (docs/qa-audit.md §17). value None means not available."""
        self.metrics.append({"module": module, "url": url, "metric": name, "value": value, "unit": unit,
                             "threshold": threshold, "result": result, "source": source})

    def passed(self, module: str, n: int = 1) -> None:
        self.tally.add(module, n)

    def screenshot(self, target, label: str, full_page: bool = False, timeout_ms: int = 5000) -> Evidence | None:
        """Screenshot of a page or a locator into screenshots/; None if screenshots are off or it fails."""
        if self.cfg["evidence"]["screenshots"] == "off":
            return None
        path, rel = self.run.new_file("screenshots", label, "png")
        try:
            if full_page:
                target.screenshot(path=path, full_page=True, timeout=timeout_ms)
            else:
                target.screenshot(path=path, timeout=timeout_ms)
        except Exception as e:  # noqa: BLE001 - evidence is best effort; the finding keeps its text evidence
            self.log.warning("screenshot %s failed: %s", label, e)
            return None
        return Evidence(kind="screenshot", path=rel, label=label)


class RunResult:
    def __init__(self, **kw):
        self.__dict__.update(kw)

    def to_dict(self) -> dict:
        return {
            "tool": {"name": "qa-audit", "version": __version__},
            "target": self.target,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "duration_s": self.duration_s,
            "browser": self.browser,
            "modules": self.modules,
            "summary": self.summary,
            "crawl": self.crawl,
            "pages": [p.to_dict() for p in self.pages],
            "findings": [f.to_dict() for f in self.findings],
            "metrics": self.metrics,
            "manual_checks": self.manual_checks,
            "errors": self.errors,
            "notes": self.notes,
            "config": self.config,
            "run_folder": self.run_folder,
        }


class _RedactingFormatter(logging.Formatter):
    """Credentials never reach run.log, whatever part of the record carries them (§20)."""

    def __init__(self, redactor: Redactor):
        super().__init__("%(asctime)s %(levelname)s %(message)s")
        self._redactor = redactor

    def format(self, record):
        return self._redactor.text(super().format(record))


def _logger(run: RunFolder, redactor: Redactor | None = None) -> logging.Logger:
    log = logging.getLogger(f"qa_audit.run.{id(run)}")
    log.setLevel(logging.INFO)
    log.propagate = False
    h = logging.FileHandler(os.path.join(run.sub("logs"), "run.log"), encoding="utf-8", errors="backslashreplace")
    h.setFormatter(_RedactingFormatter(redactor or Redactor()))
    log.addHandler(h)
    return log


def close_log(log: logging.Logger) -> None:
    for h in list(log.handlers):
        h.close()
        log.removeHandler(h)


def _redact(ctx: RunContext, crawl, redactor: Redactor, listed: dict[str, str] | None = None) -> None:
    """Credentials never reach a report: every text the run keeps goes through the redactor (§20). listed: the
    addresses the person wrote (start URL, crawl.pages) as they must appear, so a listed page can be found again."""
    listed = listed or {}
    # what the engine itself wrote: a user name such as "high" or "fake" must not change a status or a file path
    fixed = {"id", "module", "check", "status", "severity", "confidence", "kind", "path"}

    def clean(value):
        if isinstance(value, str):
            return listed[value] if value in listed else redactor.url(value)
        if isinstance(value, list):
            return [clean(x) for x in value]
        if isinstance(value, dict):
            return {k: clean(v) for k, v in value.items()}
        if dataclasses.is_dataclass(value):
            for f in dataclasses.fields(value):
                if f.name not in fixed:
                    setattr(value, f.name, clean(getattr(value, f.name)))
        return value

    for f in ctx.findings:
        clean(f)
    ctx.notes[:] = clean(ctx.notes)
    for row in (*ctx.errors, *ctx.metrics):
        row.update({k: clean(row[k]) for k in ("url", "message", "value") if k in row})
    if crawl is not None:
        for p in crawl.pages:
            clean(p)
        crawl.skipped[:] = clean(crawl.skipped)
        crawl.session_expired = clean(crawl.session_expired)
        crawl.robots, crawl.sitemap = clean(crawl.robots), clean(crawl.sitemap)


def _redacted_config(cfg, redactor: Redactor):
    if isinstance(cfg, str):
        return redactor.url(cfg)
    if isinstance(cfg, list):
        return [_redacted_config(x, redactor) for x in cfg]
    if isinstance(cfg, dict):
        return {k: _redacted_config(v, redactor) for k, v in cfg.items()}
    return copy.copy(cfg)


def _completion(m, ctx: RunContext, failed_pages: set, finalize_failed: bool) -> dict:
    """Did the module do its work? {"failed": it completed on no page, "not_run": its automated rules ran on none}.
    Anything less than every page is said in the report's notes (§2, §10)."""
    pages = {p.url for p in ctx.pages}
    final = {p.final_url or p.url: p.url for p in ctx.pages}
    not_run = {final.get(f.url, f.url) for f in ctx.findings
               if m.not_run_check and f.module == m.name and f.check == m.not_run_check}
    failed = finalize_failed or bool(pages and pages <= failed_pages)
    if finalize_failed:
        ctx.notes.append(f"{m.name}: failed while finishing; its results are missing or incomplete (logs/run.log)")
    elif failed:
        ctx.notes.append(f"{m.name}: failed on every audited page; its checks are missing from this report "
                         "(logs/run.log)")
    elif failed_pages:
        ctx.notes.append(f"{m.name}: failed on {len(failed_pages)} of {len(pages)} audited page(s); its checks are "
                         "missing there (logs/run.log)")
    none_ran = bool(not_run) and pages <= not_run | failed_pages
    if none_ran:
        ctx.notes.append(f"{m.name}: its automated rules ran on no page ({m.not_run_check})")
    elif not_run:
        ctx.notes.append(f"{m.name}: its automated rules did not run on {len(not_run)} of {len(pages)} audited "
                         f"page(s) ({m.not_run_check})")
    return {"failed": failed, "not_run": none_ran}


def run(target: str, cfg: dict, modules: list, progress=None, session_factory=None,
        run_name: str | None = None) -> RunResult:
    """Audit target. progress(event, **data) receives: page, module_done, discovery_done.

    session_factory(cfg, run, target) -> Session is injectable for tests (e.g. a recording proxy)."""
    from ..browser.discovery import Crawler, TargetUnreachable, normalize
    from ..browser.session import BrowserError, Session

    progress = progress or (lambda event, **data: None)
    modules = sorted(modules, key=lambda m: m.order)          # readers first, page-changing modules last
    target = validate_url(target)
    started = dt.datetime.now()
    run_folder = RunFolder(cfg["output"]["directory"], now=started, name=run_name)
    secrets = auth.secrets(cfg, target=target)
    redactor = Redactor(secrets)
    run_folder.redact = redactor.text
    log = _logger(run_folder, redactor)
    log.info("qa-audit %s target %s modules %s", __version__, target, [m.name for m in modules])
    ctx = RunContext(cfg, run_folder, log)
    shots = cfg["evidence"]["screenshots"]
    factory = session_factory or (lambda c, r, t: Session(c, r, t))
    failed_pages: dict[str, set] = {m.name: set() for m in modules}

    def on_page(page, info):
        ctx.pages.append(info)
        progress("page", url=redactor.url(info.url), n=len(ctx.pages))
        before = len(ctx.findings)
        for m in modules:
            try:
                m.on_page(page, info, ctx)
            except Exception as e:  # noqa: BLE001 - one module failing on one page never stops the audit
                failed_pages[m.name].add(info.url)
                ctx.errors.append({"module": m.name, "url": info.url, "message": f"{type(e).__name__}: {e}"})
                log.error("module %s failed on %s:\n%s", m.name, info.url, traceback.format_exc())
        new_problems = [f for f in ctx.findings[before:] if f.status in ("problem", "warning")]
        if shots == "all" or (shots == "on-problem" and new_problems):
            ev = ctx.screenshot(page, f"page {info.url}", full_page=True)
            if ev:
                for f in new_problems:
                    f.evidence.append(ev)

    session = factory(cfg, run_folder, target)
    try:
        with session:
            ctx.session = session
            expired = None
            if auth.logs_in(cfg):
                progress("auth_start", method=cfg["auth"]["method"])
                done = auth.login(session, cfg, target, progress=progress)
                log.info("auth: %s", done)
                ctx.notes.append(f"auth: {done}; one attempt")
                progress("auth_done", detail=done)
            elif auth.configured(cfg):
                # storage-state (§20.1): the context started from the saved session; nothing is submitted
                path = auth.state_path(cfg, target)
                done = f"saved session from qa-audit login ({auth.state_age(path)} old); no login submitted"
                log.info("auth: %s", done)
                ctx.notes.append(f"auth: {done}")
                progress("auth_done", detail=done)
            if auth.configured(cfg):
                expired = auth.expired_pattern(cfg, target)
            try:
                crawl = Crawler(session, cfg, target, on_page=on_page, log=log.info, redactor=redactor,
                                expired=expired).run()
            except TargetUnreachable as e:
                saved = (cfg.get("auth") or {}).get("method") == "storage-state"
                if saved and "login page" in str(e):
                    raise TargetUnreachable(f"{e}: the saved session has expired; run qa-audit login {target} "
                                            "--config <file> again (docs/qa-audit.md §20.1)") from e
                raise
            if cfg["crawl"].get("sitemap"):
                ctx.notes.append(f"sitemap: {crawl.sitemap}")
            if crawl.session_expired:
                ctx.notes.append(f"auth: the session ended at {crawl.session_expired}; the crawl stopped there")
            for p in crawl.pages:
                if p.error_status_audited and p.audited:
                    ctx.notes.append(f"crawl.audit_error_pages: {p.url} answered HTTP {p.status} and was audited "
                                     "as content")
            ctx.crawl = crawl
            progress("discovery_done", pages=len(crawl.pages), skipped=len(crawl.skipped))
            module_rows = []
            for m in modules:
                finalize_failed = False
                try:
                    m.finalize(ctx)
                except Exception as e:  # noqa: BLE001
                    finalize_failed = True
                    ctx.errors.append({"module": m.name, "url": "", "message": f"{type(e).__name__}: {e}"})
                    log.error("module %s finalize failed:\n%s", m.name, traceback.format_exc())
                mine = [f for f in ctx.findings if f.module == m.name]
                done = _completion(m, ctx, failed_pages[m.name], finalize_failed)
                errors = sum(1 for e in ctx.errors if e["module"] == m.name)
                module_rows.append({"name": m.name, "title": m.title, "passed": ctx.tally.passed.get(m.name, 0),
                                    "findings": len(mine), "disclaimer": m.disclaimer, "errors": errors, **done})
                progress("module_done", module=m, findings=len(mine), errors=errors, **done)
            has_problems = any(f.status == "problem" for f in ctx.findings)
            trace_mode = str(cfg["evidence"]["trace"])
            trace = session.close(keep_trace=trace_mode == "on" or (trace_mode == "retain-on-problem" and has_problems))
            if cfg["browser"].get("ignore_https_errors"):
                ctx.notes.append("--ignore-https-errors: certificate errors were ignored; certificate trust was not "
                                 "judged")
            if session.blocked:
                ctx.notes.append(f"{len(session.blocked)} third-party requests were blocked (--block-third-party)")
            if session.redirected_out:
                ctx.notes.append(f"{len(session.redirected_out)} request(s) to the site were redirected to a third party "
                                 "and could not be blocked (docs/qa-audit.md §8)")
            browser = {"engine": session.engine, "version": session.version, "user_agent": session.user_agent,
                       "headless": cfg["browser"]["headless"], "viewport": cfg["browser"]["viewport"],
                       "device": cfg["browser"]["device"]}
            audited_target = session.target
    except (TargetUnreachable, auth.AuthError, BrowserError, ConfigError):
        raise
    except Exception as e:
        log.error("the audit stopped:\n%s", traceback.format_exc())
        first = str(e).splitlines()[0] if str(e) else ""
        raise AuditError(redactor.text(f"{type(e).__name__}: {first}"),
                         os.path.join(run_folder.path, "logs", "run.log")) from e
    finally:
        close_log(log)

    if normalize(audited_target) != normalize(target):
        ctx.notes.append(f"the start URL redirected; audited origin: {audited_target}")
    if redactor.values:
        # a user name may be part of an address the person listed: it stays, the password and cookies never do
        user = (cfg.get("auth") or {}).get("username_env")
        others = Redactor({k: v for k, v in secrets.items() if k != user})
        written = [target, *(urljoin(target, p) for p in cfg["crawl"]["pages"])]
        listed = {a: others.url(a) for u in written for a in (u, normalize(u))}
        _redact(ctx, crawl, redactor, listed)
        target = listed[target]
        cfg = _redacted_config(cfg, redactor)
    findings = sorted(ctx.findings, key=sort_key)
    assign_ids(findings, {m.name: m.id_prefix for m in modules})
    finished = dt.datetime.now()
    notes = list(ctx.notes)
    if trace:
        notes.append(f"trace kept: {run_folder.rel(trace)} (contains page content and cookies)")
    return RunResult(
        target=target,
        started_at=started.isoformat(timespec="seconds"),
        finished_at=finished.isoformat(timespec="seconds"),
        duration_s=round((finished - started).total_seconds(), 1),
        browser=browser,
        modules=module_rows,
        summary=summarize(findings, ctx.tally),
        crawl={"pages": len(crawl.pages), "skipped": crawl.skipped, "not_visited": crawl.not_visited,
               "robots": crawl.robots, "sitemap": crawl.sitemap, "session_expired": crawl.session_expired},
        pages=crawl.pages,
        findings=findings,
        metrics=ctx.metrics,
        manual_checks={m.name: list(m.manual_checks) for m in modules if m.manual_checks},
        errors=ctx.errors,
        notes=notes,
        config=cfg,
        run_folder=run_folder.path,
        run=run_folder,
    )
