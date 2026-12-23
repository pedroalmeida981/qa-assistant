"""
Reconciled totals and an audit of a workspace's run logs, for /qa-report and /checkpoint (skills-spec.md §5). Read only.

    python scripts/qa_report.py <workspace> totals [--batch NAME ...] [--since YYYY-MM-DD] [--platform P]
                                                   [--plan batches/<name>.yaml ...] [--json] [--output FILE]
    python scripts/qa_report.py <workspace> audit [--batch NAME ...] [--since YYYY-MM-DD] [--json]
    python scripts/qa_report.py <workspace> report [--batch NAME ...] [--since YYYY-MM-DD] [--platform P]
                                                   [--plan batches/<name>.yaml ...] [--name STEM]

Where a result belongs:
- its PLATFORM: the run block's "platform"; otherwise the first pattern of `report.platforms` in project.yaml that
  matches the batch's name ({ios: ["batch_ios*"], android: ["batch_2026*"]}); otherwise `unknown`. Never guessed.
- its BUILD: the run block's "build", otherwise `unknown` (never the current build, never counted in a build).
- an item (or run block) with "applies": "<batch>" records that batch's execution in the workbook, perhaps under
  another status decided later: it is not an execution, needs no ts, and never competes for the current result; the
  execution stays current and is marked applied, and both statuses are shown when they differ.

totals
- Per platform, the CURRENT result of each case is its newest one (by "ts"; on the same "ts", a result whose item or
  run block declares "revision_of" wins, then the batch applied later; a tie that nothing decides is listed as
  ambiguous; the file's modification time never decides); the older ones are HISTORICAL. Each current result says
  whether its batch is applied, so a recent result not applied yet is visible. Builds are grouped by version and code
  (`pt.app 1.0.0 (23)` and `1.0.0 (23)` are one build). The output is short; --detail lists each retest. A case run
  more than once on a platform counts once in the totals and is listed as a RETEST. Totals per platform and build add
  up to the number of cases of that platform (the denominator), and the output says so ("reconciled").
- Platforms are never added into one percentage: each one has its own denominator.
- With --plan, the cases planned with no result on that platform are listed as NOT RUN (coverage still missing), also
  when the platform of --platform has no result at all.
- What is not in the numbers is said: a run log that cannot be read (cut, not JSON, not UTF-8) and, with --since, the
  results without ts. A JSON file of runs/ that is not a run log is skipped. --since keeps an "applies" item (it has no
  ts by rule) when the execution it records is in scope.
- A percentage is 100% or 0% only when it is exact (299 of 300 is ">99%").

report
- Writes exports/<stem>.summary.md and exports/<stem>.technical.md from the same run logs, totals and audit. With
  quarantines in the workspace (memory/quarantine.json), both end with a "Quarantine" section in the same scope (the
  batches, --since and --platform): the cases left out by each run log's plan (outside the run counts), the known
  failures and the retests (counted in the totals as recorded) and the QA's decisions pending (scripts/quarantine.py
  report_logs). With --platform, the audit and the exit code are of that platform's batches only; a batch with no known
  platform is named as left out. A scope with no quarantine data has no such section. Each file is rewritten whole: running the same
  report again gives the same files, never a second section.

audit
- Per batch: Question still open, a case repeated, evidence named that does not exist, results without evidence,
  bugs proposed ("proposed": true) waiting for review, a run block without build, and whether the batch was applied
  (the workbook of the batch by excel.workbooks, or tracker/sent/; `unknown` when that cannot be read, and unknown
  counts as NOT applied), and results without ts. A run log that cannot be read, or an item with no `tc`, is something
  to fix: its results are in no total.

Exit codes: 0 done (audit: nothing to fix) · 1 audit: something to fix before applying · 2 usage or configuration
"""

from __future__ import annotations

import argparse
import fnmatch
import glob
import json
import os
import re
import sys
from collections import Counter, defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "scripts")]

import output
import worktree_evidence
from common import (
    BUILD_PARTS,
    OutsideWorkspace,
    ProjectError,
    atomic_write,
    defect_priority_problem,
    evidence_local,
    read_project,
    ts_key,
    workspace_path,
    yaml_problem,
)

EVIDENCE = re.compile(r"evidence/[^\s'\"(),;]+\.(?:png|jpe?g|mp4|mov|json|txt|xml|log)", re.IGNORECASE)
UNKNOWN = "unknown"


class UsageError(Exception):
    """Usage or configuration (code 2)."""


def run_log_dir(workspace: str, proj: dict) -> str:
    return os.path.join(workspace, str(proj.get("run_log") or "runs/").strip("/\\"))


def batch_name(path: str) -> str:
    return os.path.splitext(os.path.basename(path))[0]


def is_flow_report(doc: dict) -> bool:
    """Whether a file of runs/ is the raw report of run_mobile.py (what Maestro said, by `case`), not a run log (the
    results recorded, by `tc`): it is the source of a batch, never a batch to fix or to apply."""
    results = [r for r in doc["results"] if isinstance(r, dict)]
    return "target" in doc and "run" not in doc and all("suggested_status" in r and "tc" not in r for r in results)


def _read_log(path: str) -> tuple[object, str]:
    """(content, "") of a JSON file of runs/, or (None, why it cannot be read). The reason never quotes the file."""
    try:
        with open(path, encoding="utf-8-sig") as f:
            doc = json.load(f)
    except json.JSONDecodeError as e:
        return None, f"not valid JSON (line {e.lineno}, column {e.colno}: {e.msg})"
    except UnicodeDecodeError as e:
        return None, f"not UTF-8 text (byte {e.start})"
    except (OSError, ValueError, RecursionError) as e:
        return None, getattr(e, "strerror", None) or type(e).__name__
    if (isinstance(doc, dict) and "results" in doc and not isinstance(doc["results"], list)) or \
            (not isinstance(doc, dict) and os.path.basename(path).startswith("batch_")):
        return None, "not a run log: `results` is not a list" if isinstance(doc, dict) else "not a run log: it is not a map"
    return doc, ""


def unreadable_logs(workspace: str, proj: dict | None = None) -> list[tuple[str, str]]:
    """(path relative to the workspace, reason) of each JSON file of the run log folder that cannot be read. Its
    results are in no total, so whoever counts says it. A readable file that is not a run log is not listed."""
    if proj is None:
        try:
            proj = read_project(workspace)
        except (OSError, ValueError):       # the default folder still answers
            proj = {}
    out = []
    for path in sorted(glob.glob(os.path.join(run_log_dir(workspace, proj), "*.json"))):
        reason = _read_log(path)[1]
        if reason:
            out.append((os.path.relpath(path, workspace).replace(os.sep, "/"), reason))
    return out


def _named(name: str, names: list[str]) -> bool:
    return name in names or name.removeprefix("batch_") in names


def load_batches(workspace: str, proj: dict, names: list[str] | None = None, since: str | None = None) -> list[dict]:
    """The run logs of the workspace (one per batch), oldest first. A file that is not a run log is skipped; one that
    cannot be read is too, and unreadable_logs names it. `since` keeps the executions on or after that date and the
    items that record one of them in the workbook ("applies": they have no ts of their own)."""
    folder = run_log_dir(workspace, proj)
    out, recent = [], set()
    for path in sorted(glob.glob(os.path.join(folder, "*.json"))):
        name = batch_name(path)
        wanted = not names or _named(name, names)
        if not wanted and not since:
            continue
        doc, reason = _read_log(path)
        if reason and wanted and names:
            raise UsageError(f"{os.path.relpath(path, workspace)} cannot be read: {reason}")
        if not isinstance(doc, dict) or not isinstance(doc.get("results"), list) or is_flow_report(doc):
            continue
        batch = {"name": name, "path": path, "written": os.path.getmtime(path),
                 "run": doc.get("run") if isinstance(doc.get("run"), dict) else {},
                 "mode": doc.get("mode") if isinstance(doc.get("mode"), str) else None,
                 "derived_from": doc.get("derived_from") if isinstance(doc.get("derived_from"), dict) else None,
                 "plan": doc.get("plan") if isinstance(doc.get("plan"), str) else None,
                 "results": [r for r in doc["results"] if isinstance(r, dict) and r.get("tc")]}
        batch["without_case"] = len(doc["results"]) - len(batch["results"])
        if since:
            recent |= {(name, str(r["tc"])) for r in batch["results"]
                       if not applies_of(batch, r) and ts_key(r.get("ts")) >= since}
        if wanted:
            out.append(batch)
    if since:
        for b in out:
            b["results"] = [r for r in b["results"] if ts_key(r.get("ts")) >= since
                            or (applies_of(b, r), str(r["tc"])) in recent]
        out = [b for b in out if b["results"]]
    if names:
        found = {b["name"] for b in out} | {b["name"].removeprefix("batch_") for b in out}
        missing = [n for n in names if n not in found]
        if missing:
            raise UsageError(f"no run log for: {', '.join(missing)} (in {os.path.relpath(folder, workspace)}/)")
    return out


def scope_warnings(workspace: str, proj: dict, names: list[str] | None = None, since: str | None = None) -> list[str]:
    """What this scope asked for and the numbers do not have: run logs that cannot be read (a batch named with --batch
    is an error instead) and, with `since`, results without ts."""
    lines = []
    bad = [] if names else unreadable_logs(workspace, proj)
    if bad:
        lines.append(f"{len(bad)} run log(s) cannot be read and are in none of these numbers: "
                     + "; ".join(f"{path} ({reason})" for path, reason in bad))
    undated = sum(1 for b in load_batches(workspace, proj, names) for r in b["results"]
                  if not r.get("ts") and not applies_of(b, r)) if since else 0
    if undated:
        lines.append(f"{undated} result(s) without ts are left out by --since (nothing says when they were run)")
    return lines


def platform_of(batch: dict, proj: dict) -> str:
    value = str((batch.get("run") or {}).get("platform") or "").strip().lower()
    if value:
        return value
    rules = ((proj.get("report") or {}).get("platforms") or {}) if isinstance(proj.get("report"), dict) else {}
    for platform, patterns in rules.items():
        for pattern in [patterns] if isinstance(patterns, str) else patterns or []:
            if fnmatch.fnmatch(batch["name"], str(pattern)):
                return str(platform).lower()
    return UNKNOWN


def applies_of(batch: dict, result: dict) -> str:
    """The batch whose execution this item records in the workbook ("applies": "<batch>" on the item or the run
    block), or ''. Such an item is not an execution: it has no execution time of its own and never competes for the
    current result."""
    link = result.get("applies") or (batch.get("run") or {}).get("applies") or ""
    if isinstance(link, dict):
        link = link.get("batch") or ""
    return str(link).strip()


def build_of(batch: dict) -> str:
    return str((batch.get("run") or {}).get("build") or "").strip() or UNKNOWN


def build_key(build: str) -> str:
    """One label per build however it was written (`pt.app 1.0.0 (23)`, `1.0.0 (23)`, `1.0.0 (code 23)`): the version
    and the code when both are there (common.same_build), the text otherwise."""
    m = BUILD_PARTS.search(build or "")
    return f"{m.group(1)} ({m.group(2)})" if m else (build or UNKNOWN)


def is_question(status) -> bool:
    return str(status or "").strip().casefold().startswith("question")


def is_unknown(applied) -> bool:
    """An application that could not be read is not an application (audit 06.11.2026)."""
    return isinstance(applied, str) and applied.startswith(UNKNOWN)


def revision_target(batch: dict, result: dict):
    """(batch, case) a result revises ("revision_of": {"batch", "tc"}, or the older plain batch name), or None."""
    link = result.get("revision_of") or (batch.get("run") or {}).get("revision_of")
    if isinstance(link, dict) and link.get("batch"):
        return str(link["batch"]), str(link.get("tc") or result.get("tc"))
    if isinstance(link, str) and link.strip():
        return link.strip(), str(result.get("tc"))
    return None


def _item(batches: list[dict], name: str, case: str):
    for b in batches:
        if b["name"] == name:
            for r in b["results"]:
                if str(r.get("tc")) == case:
                    return b, r
    return None, None


def revision_links(batches: list[dict], proj: dict) -> tuple[dict, set, dict]:
    """Checks every resolution of a Question that points to another batch ("revision_of": {"batch", "tc"} with a
    "resolution"). Returns (superseded, valid, problems):
    - superseded {(batch, case): resolver batch}: the Questions a VALID resolution took the place of: they stay in the
      history but are neither a retest nor an older execution;
    - valid: the (batch, case) of the resolutions that passed every check;
    - problems {(batch, case): why}: a link that does not hold is shown by the audit and changes NOTHING in the totals
      (it hides no result and gets no advantage in a tie).
    A link holds when its target exists, is a Question of the same case on the same platform, is not itself a resolution
    or revision, is in another batch, and no other resolution claims the same target."""
    claims: dict[tuple[str, str], list[tuple[str, str]]] = defaultdict(list)
    problems: dict[tuple[str, str], str] = {}
    for b in batches:
        for r in b["results"]:
            if not isinstance(r.get("resolution"), dict) or not (target := revision_target(b, r)):
                continue
            key, case = (b["name"], str(r["tc"])), str(r["tc"])
            link = r.get("revision_of")
            tb, tr = _item(batches, *target)
            if isinstance(link, dict) and str(link.get("tc") or case) != case:
                why = f"revision_of names another case ({link.get('tc')})"
            elif target[0] == b["name"]:
                why = "revision_of points to its own batch"
            elif tr is None:
                why = f"revision_of points to a result that does not exist ({target[0]}/{target[1]})"
            elif not is_question(tr.get("status")):
                why = f"the result it resolves is {tr.get('status')!r}, not a Question ({target[0]})"
            elif isinstance(tr.get("resolution"), dict) or tr.get("revision_of"):
                why = f"the result it resolves is itself a resolution or revision ({target[0]})"
            elif platform_of(tb, proj) != platform_of(b, proj):
                why = (f"it is read as {platform_of(b, proj)} and the Question of {target[0]} as "
                       f"{platform_of(tb, proj)}: the batch name must match report.platforms")
            else:
                claims[(target[0], target[1])].append(key)
                continue
            problems[key] = why
    superseded, valid = {}, set()
    for target, keys in claims.items():
        if len(keys) == 1:
            superseded[target] = keys[0][0]
            valid.add(keys[0])
        else:
            for key in keys:
                problems[key] = f"{target[1]} of {target[0]} is resolved more than once ({', '.join(k[0] for k in keys)})"
    return superseded, valid, problems


def _executions(runs: list[dict]) -> list[dict]:
    """The runs of a case that are executions of their own: a result superseded by its revision is the same
    observation, counted once (by the revision)."""
    return [r for r in runs if not r.get("superseded")]


def planned_cases(workspace: str, plans: list[str]) -> list[str]:
    import yaml
    cases: list[str] = []
    for rel in plans:
        path = os.path.join(workspace, rel) if not os.path.isabs(rel) else rel
        try:
            with open(path, encoding="utf-8-sig") as f:
                doc = yaml.safe_load(f) or {}
        except OSError as e:
            raise UsageError(f"plan {rel} cannot be read: {e}") from e
        except (ValueError, yaml.YAMLError) as e:
            raise UsageError(f"plan {rel} is not valid YAML: {yaml_problem(e)}") from None
        listed = doc.get("cases") if isinstance(doc, dict) else None
        if not isinstance(doc, dict) or not isinstance(listed or [], list):
            raise UsageError(f"plan {rel}: expected a map with `cases: [ID, ...]` (batches/<name>.yaml)")
        for c in listed or []:
            if str(c) not in cases:
                cases.append(str(c))
    return cases


def totals(workspace: str, proj: dict, batches: list[dict], platform: str | None = None,
           plan: list[str] | None = None) -> dict:
    per_platform: dict[str, list[tuple[str, dict, dict]]] = defaultdict(list)
    applications: dict[tuple[str, str], list[dict]] = defaultdict(list)
    view = _applied_view(workspace, proj)
    for b in batches:
        where = view(b["name"], b.get("run"))
        m = re.search(r" on (\S+)$", str(where or ""))
        b["applied_at"] = m.group(1) if m and not is_unknown(where) else ""
        b["applied"] = "unknown" if is_unknown(where) else ("yes" if where else "no")
        p = platform_of(b, proj)
        if platform and p != platform:
            continue
        for r in b["results"]:
            link = applies_of(b, r)
            if link:            # the record of an earlier execution in the workbook, not an execution of its own
                applications[(p, str(r["tc"]))].append({"source": link, "batch": b["name"], "status": r.get("status"),
                                                        "applied": b["applied"], "applied_at": b["applied_at"]})
                continue
            per_platform[p].append((ts_key(r.get("ts")), b, r))
    superseded, valid_links, _ = revision_links(load_batches(workspace, proj), proj)
    if platform and plan and platform not in per_platform:
        per_platform[platform] = []         # planned and never run there: its cases are listed, not left out
    report = {"platforms": {}, "rule": "the newest result per case and platform is current (by ts; on the same "
              "instant, a result that declares revision_of the other wins, then the batch applied later; a tie with "
              "nothing to decide it is listed as ambiguous); the older ones are historical; platforms are never "
              "added into one percentage"}
    for p, items in sorted(per_platform.items()):
        # never the file's modification time: touching a file changed which result was current (audit 06.11.2026)
        def revises(b, r):
            link = r.get("revision_of") or (b.get("run") or {}).get("revision_of")
            if isinstance(r.get("resolution"), dict) and isinstance(link, dict):
                return 1 if (b["name"], str(r["tc"])) in valid_links else 0     # a link that does not hold wins nothing
            return 1 if link else 0
        items.sort(key=lambda x: (x[0], revises(x[1], x[2]), str(x[1].get("applied_at") or ""), x[1]["name"]))
        by_case: dict[str, list] = defaultdict(list)
        for ts, b, r in items:
            by_case[str(r["tc"])].append({"batch": b["name"], "build": build_of(b), "status": r.get("status"),
                                          "ts": str(r.get("ts") or ""),
                                          "superseded": (b["name"], str(r["tc"])) in superseded,
                                          "applied": b.get("applied", "no"), "_order": (ts, revises(b, r),
                                                                                       str(b.get("applied_at") or ""))})
        ambiguous = sorted(case for case, runs in by_case.items()
                           if len(runs) > 1 and runs[-1]["_order"] == runs[-2]["_order"]
                           and runs[-1]["status"] != runs[-2]["status"])
        for runs in by_case.values():
            for r in runs:
                r.pop("_order", None)
        current = {case: runs[-1] for case, runs in by_case.items()}
        # an item that `applies` an execution records it in the workbook (possibly under another status, a decision
        # taken later): the execution stays the current result with its own time; the application is said apart
        applied_as = {}
        for (pp, case), apps in applications.items():
            if pp != p or case not in current:
                continue
            cur = current[case]
            # the record of the current execution comes last and wins over the record of an older one, whatever the names
            for a in sorted(apps, key=lambda x: (x["source"] == cur["batch"], x["applied"] == "yes")):
                if a["source"] == cur["batch"]:
                    if a["applied"] == "yes" and cur["applied"] != "yes":
                        cur["applied"] = "yes"
                    applied_as[case] = {"execution": f"{cur['status']} ({cur['batch']}, {cur['ts'] or 'no ts'})",
                                        "applied": f"{a['status']} ({a['batch']}, applied "
                                                   f"{a['applied_at'] or a['applied']})",
                                        "same_status": str(a["status"]) == str(cur["status"])}
                else:
                    applied_as[case] = {"execution": f"{cur['status']} ({cur['batch']}, {cur['ts'] or 'no ts'})",
                                        "applied": f"{a['status']} ({a['batch']}) records {a['source']}, not the "
                                                   "current execution", "same_status": False, "stale": True}
        by_build: dict[str, Counter] = defaultdict(Counter)
        for cur in current.values():
            by_build[build_key(cur["build"])][str(cur["status"])] += 1
        status_total = Counter(str(c["status"]) for c in current.values())
        denominator = len(current)
        entry = {
            "cases": denominator,
            "statuses": dict(sorted(status_total.items())),
            "by_build": {build: {"cases": sum(c.values()), "statuses": dict(sorted(c.items()))}
                         for build, c in sorted(by_build.items())},
            "retests": {case: runs for case, runs in sorted(by_case.items()) if len(_executions(runs)) > 1},
            "historical_results": sum(max(len(_executions(r)) - 1, 0) for r in by_case.values()),
            "resolved_questions": {case: [r["batch"] for r in runs if r["superseded"]]
                                   for case, runs in sorted(by_case.items()) if any(r["superseded"] for r in runs)},
            "batches": sorted({b["name"] for _, b, _ in items}),
            "current_applied": sum(1 for c in current.values() if c["applied"] == "yes"),
            "current_not_applied": sorted(c for c, v in current.items() if v["applied"] == "no"),
            "current_application_unknown": sorted(c for c, v in current.items() if v["applied"] == "unknown"),
            "without_ts": sorted({str(r["tc"]) for ts, _, r in items if not ts}),
            "ambiguous_order": ambiguous,
            "applied_as": dict(sorted(applied_as.items())),
            "unknown_build": sorted(c for c, v in current.items() if build_key(v["build"]) == UNKNOWN),
        }
        entry["reconciled"] = (sum(status_total.values()) == denominator ==
                               sum(v["cases"] for v in entry["by_build"].values()))
        if plan:
            entry["planned"] = len(plan)
            entry["not_run"] = [c for c in plan if c not in current]
            entry["run_of_planned"] = len(plan) - len(entry["not_run"])
        report["platforms"][p] = entry
    if plan and not report["platforms"]:
        report["planned"] = list(plan)      # no result at all: every planned case is still not run
    return report


def percent(n: int, d: int) -> str:
    """The rounded percentage; 100% and 0% only when exact, so one Fail in 300 is never "0%"."""
    if not d:
        return "n/a"
    text = f"{(100 * n / d):.0f}%"
    if text == "100%" and n < d:
        return ">99%"
    return "<1%" if text == "0%" and n > 0 else text


def _first(items: list[str], limit: int) -> str:
    return ", ".join(items[:limit]) + (f" … (+{len(items) - limit})" if len(items) > limit else "")


def render_totals(report: dict, scope: str, detail: bool = False) -> str:
    lines = [f"# QA totals — {scope}", "", f"Rule: {report['rule']}.", ""]
    if report.get("warnings"):
        lines += [f"WARNING: {w}" for w in report["warnings"]] + [""]
    if not report["platforms"]:
        lines.append("No result in this scope.")
    if report.get("planned"):
        lines.append(f"- Planned: {len(report['planned'])}; with a result: 0; not run: {len(report['planned'])}")
        lines.append("  - Not run: " + ", ".join(report["planned"]))
    for p, e in report["platforms"].items():
        lines.append(f"## Platform: {p}")
        if not e["cases"]:
            lines += ["- No result on this platform: not tested.",
                      f"- Planned: {e['planned']}; with a result: 0; not run: {len(e['not_run'])}",
                      "  - Not run: " + ", ".join(e["not_run"]), ""]
            continue
        lines.append(f"- Cases with a current result: {e['cases']} (denominator of every percentage below)")
        for status, n in e["statuses"].items():
            lines.append(f"  - {status}: {n} ({percent(n, e['cases'])} of {e['cases']})")
        lines.append("- By build of the current result:")
        for build, b in e["by_build"].items():
            parts = ", ".join(f"{s} {n}" for s, n in b["statuses"].items())
            lines.append(f"  - {build}: {b['cases']} case(s) — {parts}")
        lines.append(f"- Reconciled (statuses = builds = cases): {'yes' if e['reconciled'] else 'NO'}")
        lines.append(f"- Current results applied to the workbook or tracker: {e['current_applied']} of {e['cases']}; "
                     f"not applied yet: {len(e['current_not_applied'])}; application unknown: "
                     f"{len(e['current_application_unknown'])}")
        if e["current_not_applied"]:
            lines.append("  - From a batch not recorded as applied (the workbook may show the same status through "
                         "another batch, or an older one; compare before applying): "
                         + _first(e["current_not_applied"], 30))
        if e.get("unknown_build"):
            lines.append(f"- Build unknown (no build in the run block; never counted as any build): "
                         f"{len(e['unknown_build'])} case(s)")
        for case, a in (e.get("applied_as") or {}).items():
            if a.get("stale"):
                lines.append(f"- {case}: execution {a['execution']}; the workbook record {a['applied']}")
            elif not a["same_status"]:
                lines.append(f"- {case}: execution {a['execution']}; applied as {a['applied']} (a later decision; "
                             "the execution keeps its own status and time)")
        if e["without_ts"]:
            lines.append(f"- WARNING: {len(e['without_ts'])} case(s) have a result without ts, ordered as the oldest: "
                         + _first(e["without_ts"], 20))
        if e["ambiguous_order"]:
            lines.append(f"- WARNING: same instant, different status and nothing to say which is newer (set "
                         f"revision_of on the correction): {', '.join(e['ambiguous_order'])}")
        lines.append(f"- Historical results (older runs of the same cases): {e['historical_results']}")
        if e["retests"] and detail:
            lines.append(f"- Retests ({len(e['retests'])} case(s)):")
            for case, runs in e["retests"].items():
                lines.append("  - " + case + ": " + " → ".join(f"{r['status']} ({r['build']}, {r['batch']})" for r in runs))
        elif e["retests"]:
            lines.append(f"- Retests: {len(e['retests'])} case(s) (the sequence of each: --detail)")
        if "planned" in e:
            lines.append(f"- Planned: {e['planned']}; with a result: {e['run_of_planned']} "
                         f"({percent(e['run_of_planned'], e['planned'])} of {e['planned']}); not run: {len(e['not_run'])}")
            if e["not_run"]:
                lines.append("  - Not run: " + ", ".join(e["not_run"]))
        lines.append(f"- Batches: {len(e['batches'])}" + (f" ({', '.join(e['batches'])})" if detail else
                                                            " (names: --detail)"))
        lines.append("")
    if UNKNOWN in report["platforms"]:
        lines.append("Note: results of platform `unknown` have no run.platform and match no `report.platforms` rule of "
                     "project.yaml; they are not counted in any other platform.")
    return "\n".join(lines).rstrip() + "\n"


def _evidence(item: dict) -> list[str]:
    ev = item.get("evidence")
    named = [ev] if isinstance(ev, str) else [e for e in ev or [] if isinstance(e, str)]
    return list(dict.fromkeys(named + EVIDENCE.findall(str(item.get("actual_result") or ""))))


def _invalid_marks(item: dict) -> dict:
    """{path: reason} of the evidence a result marks invalid (`run_log.py attach --invalid`): kept on file, not proof."""
    return {str(m.get("path")): str(m.get("reason") or "no reason written")
            for m in item.get("evidence_invalid") or [] if isinstance(m, dict) and m.get("path")}


def _evidence_state(workspace: str, item: dict) -> dict:
    """The evidence of one result in three apart lists: `valid` (named, present, not marked invalid), `invalid` ((path,
    reason): marked, whether or not the file is still there) and `missing` (named, not marked, not on disk). A pattern
    counts as present when it matches a file. A path written whole is looked for in this workspace (evidence_local): the
    worktree it names may be gone, or go."""
    marks = _invalid_marks(item)
    out = {"valid": [], "invalid": [], "missing": []}
    for e in _evidence(item):
        if e in marks:
            out["invalid"].append((e, marks[e]))
            continue
        full = os.path.join(workspace, evidence_local(workspace, e))
        found = glob.glob(full) if any(c in e for c in "*?[") else os.path.exists(full)
        out["valid" if found else "missing"].append(e)
    return out


def _applied_in(workspace: str, excel: dict, file: str) -> dict | str:
    """{batch_id: applied_at} of one workbook's control sheet, read only; a str says why it could not be read."""
    try:
        from adapters.excel import ExcelAdapter
        from adapters.excel.base import workbook_config
        ad = ExcelAdapter(workbook_config(excel, file), base_dir=workspace)
        ad.load()
        return {str(b.get("batch_id")): b.get("applied_at") for b in ad.applied_batches()}
    except Exception as e:      # noqa: BLE001 - any failure to read means "unknown", never "not applied"
        return str(e) or type(e).__name__


def _applied_view(workspace: str, proj: dict):
    """A function name -> where it was applied (str), None (not applied) or UNKNOWN (with the reason). Each workbook is
    read once. `excel.workbooks` of project.yaml sends some batches to another workbook ({name: {file, batches}})."""
    tracker = proj.get("tracker")
    if tracker in ("jira", "azure-devops"):
        return lambda name, run=None: (f"sent (tracker/sent/{name}.json)"
                                       if os.path.isfile(os.path.join(workspace, "tracker", "sent", f"{name}.json")) else None)
    if tracker != "excel" or not isinstance(proj.get("excel"), dict):
        return lambda name, run=None: f"{UNKNOWN} (tracker {tracker!r})"
    from adapters.excel.base import route_workbook
    cache: dict[str, dict | str] = {}

    def view(name: str, run: dict | None = None):
        # the same rule as the apply, never $QA_WORKBOOK; a route that stops is "unknown" (counts as not applied)
        route = route_workbook(proj, name, run if isinstance(run, dict) else None, environ={}, workspace=workspace)
        if route.problem:
            return f"{UNKNOWN} ({route.problem})"
        file = route.file
        if not file:
            return f"{UNKNOWN} (no workbook for it)"
        if file not in cache:
            cache[file] = _applied_in(workspace, proj["excel"], file)
        done = cache[file]
        if isinstance(done, str):
            return f"{UNKNOWN} (the workbook {file} could not be read: {done})"
        return f"applied to {file} on {done[name]}" if name in done else None
    return view


def _pass_words(proj: dict) -> set[str]:
    words = {"Pass", "Passou"}
    try:
        from run_log import project_status
        words.add(project_status(proj, "pass"))
    except Exception:      # noqa: BLE001, S110 - a project with no word for Pass keeps the two usual ones
        pass
    return words


def _shared_with_applied(all_batches: list[dict], view, name: str) -> dict:
    """{case: why} of the results of batch `name` that the apply would refuse (plan Q1): applied from another batch, or the
    correction of an execution already applied (same case and time, another status or text) with no `revision_of` link to
    the batch that applied it. Empty when the adapter is not available (a project that is not an Excel one)."""
    try:
        from adapters.excel.base import execution_key, result_key
    except ImportError:
        return {}
    by_result: dict = {}
    by_exec: dict = {}
    mine = next((b for b in all_batches if b["name"] == name), None)
    for b in all_batches:
        if b["name"] == name:
            continue
        done = view(b["name"], b.get("run"))
        if done and not is_unknown(done):
            for r in b["results"]:
                if isinstance(r, dict):
                    by_result.setdefault(result_key(r), b["name"])
                    if execution_key(r):
                        by_exec.setdefault(execution_key(r), b["name"])
    out = {}
    for r in (mine or {}).get("results", []):
        if not isinstance(r, dict):
            continue
        tc, ek = str(r.get("tc")), execution_key(r)
        if result_key(r) in by_result:
            out[tc] = by_result[result_key(r)]
        elif ek and ek in by_exec:
            link = r.get("revision_of")
            if not (isinstance(link, dict) and link.get("batch") == by_exec[ek]):
                out[tc] = f"{by_exec[ek]} (same execution, another status or text, no revision link)"
    return out


def audit(workspace: str, proj: dict, batches: list[dict], names: list[str] | None = None) -> dict:
    """The audit of these batches. Without `names` (a scope of every run log), the ones that cannot be read are
    problems too: `unreadable`, [path, reason]."""
    view = _applied_view(workspace, proj)
    every = load_batches(workspace, proj)
    superseded, _, bad_links = revision_links(every, proj)   # all of them, not a filter
    pass_words = _pass_words(proj)
    unreadable = [] if names else unreadable_logs(workspace, proj)
    out = {"batches": [], "problems": len(unreadable), "unreadable": [list(x) for x in unreadable]}
    trees = worktree_evidence.checkouts(workspace)
    for b in batches:
        counts = Counter(str(r["tc"]) for r in b["results"])
        repeated = sorted(c for c, n in counts.items() if n > 1)
        questions = sorted(str(r["tc"]) for r in b["results"] if is_question(r.get("status"))
                           and (b["name"], str(r["tc"])) not in superseded)
        resolved = sorted(str(r["tc"]) for r in b["results"] if isinstance(r.get("resolution"), dict)
                          and not revision_target(b, r))
        resolved += sorted(f"{r['tc']} (in {superseded[(b['name'], str(r['tc']))]})" for r in b["results"]
                           if (b["name"], str(r["tc"])) in superseded)
        dangling = sorted(f"{r['tc']}: {bad_links[(b['name'], str(r['tc']))]}" for r in b["results"]
                          if (b["name"], str(r["tc"])) in bad_links)
        without_ts = sorted(str(r["tc"]) for r in b["results"] if not r.get("ts") and not applies_of(b, r))
        proposed = sorted(str(r["tc"]) for r in b["results"]
                          if isinstance(r.get("new_defect"), dict) and r["new_defect"].get("proposed"))
        no_priority = sorted(str(r["tc"]) for r in b["results"] if isinstance(r.get("new_defect"), dict)
                             and defect_priority_problem(proj, r["new_defect"]))
        missing, without, invalid, no_valid = [], [], [], []
        counts_ev = {"valid": 0, "invalid": 0, "missing": 0}
        for r in b["results"]:
            state = _evidence_state(workspace, r)
            if not (state["valid"] or state["invalid"] or state["missing"]):
                without.append(str(r["tc"]))
            for kind in counts_ev:
                counts_ev[kind] += len(state[kind])
            missing += [f"{r['tc']}: {e}" for e in state["missing"]]
            invalid += [f"{r['tc']}: {e} ({why})" for e, why in state["invalid"]]
            if state["invalid"] and not state["valid"] and not state["missing"]:
                no_valid.append(str(r["tc"]))
        in_worktrees = worktree_evidence.elsewhere(workspace, [m.split(": ", 1)[1] for m in missing], trees)
        # run from a worktree, the ignored captures of the older batches are in the main checkout: kept, not missing
        in_main = sorted(p for p, tree in in_worktrees.items() if tree == trees[0])
        in_worktrees = {p: tree for p, tree in in_worktrees.items() if tree != trees[0]}
        moved = [m for m in missing if m.split(": ", 1)[1] in in_main]
        missing = [m for m in missing if m not in moved]
        counts_ev["missing"] -= len(moved)
        counts_ev["valid"] += len(moved)
        from run_log import proof_gaps
        passes = [r for r in b["results"] if str(r.get("status")) in pass_words]
        proof_problems = sorted(f"{r['tc']}: {'; '.join(proof_gaps(r))}" for r in passes if proof_gaps(r))
        no_proof_class = sorted(str(r["tc"]) for r in passes if not isinstance(r.get("proof"), dict))
        absence_seen = sorted(f"{r['tc']}: {'; '.join(r['proof']['absent_observed'])}" for r in passes
                              if isinstance(r.get("proof"), dict) and r["proof"].get("absent_observed"))
        applied = view(b["name"], b.get("run"))
        shared = _shared_with_applied(every, view, b["name"]) if not (applied and not is_unknown(applied)) else {}
        entry = {"batch": b["name"], "platform": platform_of(b, proj), "build": build_of(b), "mode": b.get("mode"),
                 "results": len(b["results"]), "without_case": b.get("without_case", 0),
                 "applied": applied if applied else "no",
                 "questions": questions, "repeated": repeated, "missing_evidence": missing,
                 "without_evidence": without, "invalid_evidence": invalid, "without_valid_evidence": no_valid,
                 "evidence_counts": counts_ev, "proposed_bugs": proposed, "without_ts": without_ts,
                 "resolved": resolved, "invalid_revisions": dangling, "bugs_without_priority": no_priority,
                 "proof_problems": proof_problems, "pass_without_proof_class": no_proof_class,
                 "absence_observed": absence_seen,
                 "derived_from": b.get("derived_from") if isinstance(b.get("derived_from"), dict) else None,
                 "already_applied_elsewhere": shared, "missing_in_worktrees": in_worktrees,
                 "evidence_in_main_checkout": in_main}
        settled = bool(applied) and not is_unknown(applied)     # unknown is not applied (audit 06.11.2026)
        # an item with no case beside real results is a result lost; a file with none at all may be of another tool
        entry["to_fix"] = bool(repeated or missing or dangling or no_valid or shared
                               or (entry["without_case"] and b["results"] and not settled)
                               or ((questions or proposed or no_priority or proof_problems) and not settled))
        out["problems"] += int(entry["to_fix"])
        out["batches"].append(entry)
    import ac_coverage
    known = [e["platform"] for e in out["batches"] if e["platform"] != UNKNOWN]
    try:
        out["ac_coverage"] = ac_coverage.audit_maps(workspace, known)
    except Exception as e:          # noqa: BLE001 - the criteria coverage never stops the audit of the batches
        out["ac_coverage"] = {"maps": [], "unreadable": [f"{type(e).__name__}: {e}"]}
    return out


def _audit_flags(e: dict) -> list[tuple[str, bool]]:
    """(text, needs_a_decision) of one batch: what the audit found. The flags that need a decision or an action are
    never dropped by the short mode."""
    flags: list[tuple[str, bool]] = []
    if e.get("without_case"):
        flags.append((f"{e['without_case']} item(s) with no `tc`: in no total", True))
    if e["questions"]:
        flags.append((f"Question open: {', '.join(e['questions'])}", True))
    if e.get("resolved"):
        flags.append((f"Question resolved (decision recorded, observation kept): {', '.join(e['resolved'])}", False))
    if e.get("invalid_revisions"):
        flags.append((f"resolution that does not hold (it changes no total): {'; '.join(e['invalid_revisions'])}", True))
    if e["repeated"]:
        flags.append((f"case repeated: {', '.join(e['repeated'])}", True))
    if e["missing_evidence"]:
        flags.append((f"evidence named but missing: {'; '.join(e['missing_evidence'])}", True))
    if e.get("missing_in_worktrees"):
        trees = sorted(set(e["missing_in_worktrees"].values()))
        text = (f"{len(e['missing_in_worktrees'])} of the missing file(s) exist in another checkout ({', '.join(trees)}) "
                "and would be lost with it: scripts/worktree_evidence.py <workspace> --yes copies them to the main checkout")
        flags.append((text, True))
    if e.get("evidence_in_main_checkout"):
        flags.append((f"{len(e['evidence_in_main_checkout'])} evidence file(s) are in the main checkout, not in this worktree", False))
    if e.get("invalid_evidence"):
        flags.append((f"evidence marked invalid (kept on file, not proof of the result): {'; '.join(e['invalid_evidence'])}",
                      True))
    if e.get("without_valid_evidence"):
        flags.append((f"result(s) whose only evidence is invalid: {', '.join(e['without_valid_evidence'])}", True))
    if e.get("bugs_without_priority"):
        flags.append(("bug(s) waiting for the user's priority decision (the project requires one): "
                      + ", ".join(e["bugs_without_priority"]), True))
    if e["proposed_bugs"]:
        flags.append((f"bugs proposed, to review: {', '.join(e['proposed_bugs'])}", True))
    if e.get("proof_problems"):
        flags.append((f"Pass without the proof its case requires: {'; '.join(e['proof_problems'])}", True))
    if e.get("absence_observed"):
        flags.append((f"absence observed directly (not a comparison): {'; '.join(e['absence_observed'])}", False))
    if e.get("already_applied_elsewhere"):
        shared = "; ".join(f"{c} in {b}" for c, b in sorted(e["already_applied_elsewhere"].items()))
        flags.append((f"result(s) already applied from another batch or corrected without a revision link (applying this batch would be refused): {shared}", True))
    if e.get("derived_from"):
        d = e["derived_from"]
        n = len(d.get("cases") or [])
        flags.append((f"partial batch derived from {d.get('batch')} ({n} case(s); the original is kept)", False))
    if e.get("pass_without_proof_class"):
        n = len(e["pass_without_proof_class"])
        text = (f"{n} Pass result(s) without a proof classification (recorded before it existed or without it: "
                "kept as they are, never rewritten)")
        flags.append((text, False))
    if e["build"] == UNKNOWN:
        flags.append(("no build in the run block", True))
    if e["without_evidence"]:
        flags.append((f"{len(e['without_evidence'])} result(s) without evidence named", True))
    if not e.get("mode") and e["applied"] == "no" and e["results"]:
        flags.append(("no mode recorded: how it was run is not known (never filled in by guess)", True))
    if e.get("without_ts"):
        flags.append((f"result(s) without ts (cannot be ordered against other runs): {', '.join(e['without_ts'])}",
                      True))
    return flags


def _evidence_line(e: dict) -> str:
    c = e.get("evidence_counts") or {}
    return f"evidence: {c.get('valid', 0)} valid · {c.get('invalid', 0)} invalid · {c.get('missing', 0)} missing"


def render_audit(report: dict, detail: bool = True) -> str:
    """The complete audit (detail) or a summary: a count line, then every batch that needs something, with the flags that
    need a decision or an action in full, and the batches with nothing to say counted, not listed."""
    lines = [f"FIX {path}: cannot be read, its results are in no total: {reason}"
             for path, reason in report.get("unreadable") or []]
    summary_clean = 0
    for e in report["batches"]:
        flags = _audit_flags(e)
        mark = "FIX " if e["to_fix"] else "    "
        kind = str(e.get("mode") or "").partition(":")[0].strip()
        head = (f"{mark}{e['batch']} [{e['platform']}, {e['build']}{', ' + kind if kind else ''}] {e['results']} "
                f"result(s), applied: {e['applied']}")
        if detail:
            shown = [t for t, _m in flags] + ([_evidence_line(e)] if any(e.get("evidence_counts", {}).values()) else [])
            lines.append(head + "".join(f"\n       - {f}" for f in shown))
            continue
        needs = [t for t, must in flags if must]
        if not needs and not e["to_fix"]:
            summary_clean += 1
            continue
        lines.append(head + "".join(f"\n       - {t}" for t in needs))
    if not detail:
        n = len(report["batches"])
        lines.insert(0, f"AUDIT {n} batch(es): {report['problems']} to fix · {summary_clean} with nothing that needs "
                        "a decision (every batch and flag: --detail)")
    if detail and report.get("ac_coverage") is not None:
        import ac_coverage
        lines += ac_coverage.audit_lines(report["ac_coverage"])
    lines.append(f"{report['problems']} batch(es) to fix before applying" if report["problems"] else
                 "nothing to fix: every batch is consistent (applying still needs the user's confirmation)")
    return "\n".join(lines) + "\n"


def render_summary(report: dict, audit_report: dict, scope: str, technical: str | None = None) -> str:
    """The short report for the team: what was run, the results per platform and build, what is open and what needs a
    decision. Everything in it is also in the technical report; nothing is rounded into a better picture."""
    lines = [f"# QA summary — {scope}", ""]
    if report.get("warnings"):
        lines += [f"**WARNING**: {w}" for w in report["warnings"]] + [""]
    if not report["platforms"]:
        lines.append("No result in this scope.")
    if report.get("planned"):
        lines.append(f"Planned: {len(report['planned'])}; with a result: 0; not run: {len(report['planned'])} "
                     f"({_first(report['planned'], 10)})")

    def planned(e: dict) -> list[str]:
        return [f"  Planned: {e['planned']}; with a result: {e['run_of_planned']}; not run: {len(e['not_run'])}"
                + (f" ({_first(e['not_run'], 10)})" if e["not_run"] else "")] if "planned" in e else []

    for p, e in report["platforms"].items():
        if not e["cases"]:
            lines += [f"- **{p}**: no result: not tested.", *planned(e)]
            continue
        counts = " · ".join(f"{n} {s}" for s, n in e["statuses"].items())
        builds = ", ".join(f"{b} ({v['cases']})" for b, v in e["by_build"].items())
        lines.append(f"- **{p}**: {e['cases']} case(s) with a current result: {counts}. Builds: {builds}.")
        lines.append(f"  Applied to the workbook or tracker: {e['current_applied']} of {e['cases']}"
                     + (f"; not applied: {_first(e['current_not_applied'], 10)}" if e["current_not_applied"] else "")
                     + (f"; application unknown: {len(e['current_application_unknown'])} (the workbook or tracker could "
                        "not say)" if e["current_application_unknown"] else "")
                     + ("" if e["reconciled"] else ". **Totals do not reconcile: see the technical report**"))
        if e.get("unknown_build"):
            lines.append(f"  Build unknown (never counted as any build): {len(e['unknown_build'])} case(s)")
        lines += planned(e)
        if e["ambiguous_order"]:
            lines.append("  WARNING: same instant, different status, nothing says which is newer: "
                         + ", ".join(e["ambiguous_order"]))
    lines += ["", "## Open and to decide", ""]
    open_items = []
    for b in audit_report["batches"]:
        open_items += [f"{b['batch']}: {t}" for t, must in _audit_flags(b) if must]
    nothing = "- Nothing open: every batch is consistent (applying still needs the user's confirmation)."
    lines += [f"- {x}" for x in open_items] or [nothing]
    counts_ev = Counter()
    for b in audit_report["batches"]:
        counts_ev.update(b.get("evidence_counts") or {})
    lines.append("")
    lines.append(f"Evidence: {counts_ev['valid']} valid · {counts_ev['invalid']} marked invalid (kept on file, not proof) "
                 f"· {counts_ev['missing']} named but missing.")
    if technical:
        lines += ["", f"Complete data, every case and every flag: `{technical}`."]
    return "\n".join(lines).rstrip() + "\n"


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="python scripts/qa_report.py", description="Reconciled totals and an audit of "
                                 "the run logs. Read only.")
    ap.add_argument("workspace")
    sub = ap.add_subparsers(dest="command", required=True)
    for name in ("totals", "audit", "report"):
        p = sub.add_parser(name)
        p.add_argument("--batch", action="append", help="a batch, with or without the batch_ prefix (repeatable)")
        p.add_argument("--since", help="results with ts on or after this date (YYYY-MM-DD)")
        p.add_argument("--json", action="store_true")
        if name == "audit":
            output.add_flags(p)
        if name == "report":
            p.add_argument("--plan", action="append", help="batches/<name>.yaml: the cases planned (repeatable)")
            p.add_argument("--name", help="file stem under exports/ (default: qa_report_<date>)")
            p.add_argument("--platform")
        if name == "totals":
            p.add_argument("--platform")
            p.add_argument("--plan", action="append", help="batches/<name>.yaml: the cases planned (repeatable)")
            p.add_argument("--output", help="write the report to this file, inside the workspace (e.g. exports/x.md)")
            p.add_argument("--detail", action="store_true", help="list each retest's sequence and the batch names")
    return ap


def quarantine_section(ws: str, proj: dict, batches: list[dict], platform: str | None = None) -> dict | None:
    """The quarantine section of the reports (scripts/quarantine.py report_logs), in the report's own scope: the batches
    loaded (names and --since already applied) and --platform. None when that scope has no quarantine data: a project
    without quarantines, or a scope they do not touch, keeps its reports exactly as before."""
    import quarantine
    logs = [(b["name"], {"run": b["run"], "plan": b.get("plan"), "results": b["results"]}) for b in batches]
    r = quarantine.report_logs(ws, proj, logs, platform=(platform or "").lower() or None, proposed_in_scope=True)
    if not quarantine.has_data(r):
        return None
    return {"report": r, "technical": quarantine.render_markdown(r), "summary": quarantine.render_markdown(r, brief=True)}


def _report(ws: str, proj: dict, batches: list[dict], a, plan) -> int:
    """Writes the two reports under exports/: `<name>.summary.md` (short) and `<name>.technical.md` (complete), from the same
    run logs and audit; which of them is in `output.reports` of project.yaml (both by default). Nothing else is written."""
    from datetime import date
    cfg = output.settings(proj)
    stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", a.name or f"qa_report_{date.today():%Y%m%d}")
    scope = ", ".join(filter(None, [f"batches {', '.join(a.batch)}" if a.batch else "all run logs",
                                    f"since {a.since}" if a.since else "", f"platform {a.platform}" if a.platform else "",
                                    f"plan {', '.join(a.plan)}" if a.plan else ""]))
    platform = (a.platform or "").lower() or None
    tot = totals(ws, proj, batches, platform, plan)
    tot["warnings"] = scope_warnings(ws, proj, a.batch, a.since)
    no_platform = [b["name"] for b in batches if platform_of(b, proj) == UNKNOWN] if platform not in (None, UNKNOWN) else []
    if no_platform:
        tot["warnings"].append(f"no known platform, so not in this report: {', '.join(no_platform)} (run.platform, or a "
                               "`report.platforms` rule of project.yaml)")
    aud = audit(ws, proj, [b for b in batches if platform in (None, platform_of(b, proj))], a.batch)
    quar = quarantine_section(ws, proj, batches, a.platform)
    wanted = cfg["reports"]
    tech_rel = f"exports/{stem}.technical.md"
    written = []
    if "technical" in wanted:
        text = render_totals(tot, scope, True) + "\n## Audit\n\n" + render_audit(aud, True)
        reviews = sorted(f for f in os.listdir(os.path.join(ws, "runs")) if f.endswith(".dryrun.md")) \
            if os.path.isdir(os.path.join(ws, "runs")) else []
        if reviews:
            text += "\n## Dry-run review files present\n\n" + "\n".join(f"- runs/{f}" for f in reviews) + "\n"
        if quar:
            text += "\n" + quar["technical"]
        path = workspace_path(ws, tech_rel)
        atomic_write(path, text)
        written.append(os.path.relpath(path, ws))
    if "summary" in wanted:
        path = workspace_path(ws, f"exports/{stem}.summary.md")
        summary = render_summary(tot, aud, scope, tech_rel if "technical" in wanted else None)
        if quar:
            summary += "\n" + quar["summary"]
        atomic_write(path, summary)
        written.append(os.path.relpath(path, ws))
    for w in written:
        print(f"written: {w}")
    return 1 if aud["problems"] else 0


def main(argv=None) -> int:
    a = parser().parse_args(argv)
    ws = os.path.abspath(a.workspace)
    try:
        try:
            proj = read_project(ws)
        except (FileNotFoundError, ProjectError) as e:
            raise UsageError(str(e)) from e
        if a.since and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", a.since):
            raise UsageError(f"--since: expected YYYY-MM-DD, got {a.since!r}")
        batches = load_batches(ws, proj, a.batch, a.since)
        if a.command == "audit":
            report = audit(ws, proj, batches, a.batch)
            cfg = output.settings(proj, output.cli_choice(a))
            print(json.dumps(report, ensure_ascii=False, indent=1) if a.json
                  else render_audit(report, not output.is_brief(cfg)), end="")
            return 1 if report["problems"] else 0
        plan = planned_cases(ws, a.plan) if a.plan else None
        if a.command == "report":
            return _report(ws, proj, batches, a, plan)
        report = totals(ws, proj, batches, (a.platform or "").lower() or None, plan)
        report["warnings"] = scope_warnings(ws, proj, a.batch, a.since)
        scope = ", ".join(filter(None, [f"batches {', '.join(a.batch)}" if a.batch else "all run logs",
                                        f"since {a.since}" if a.since else "", f"platform {a.platform}" if a.platform
                                        else "", f"plan {', '.join(a.plan)}" if a.plan else ""]))
        text = (json.dumps(report, ensure_ascii=False, indent=1) + "\n" if a.json
                else render_totals(report, scope, a.detail or bool(a.output)))
        if a.output:
            path = workspace_path(ws, a.output)
            atomic_write(path, text)
            print(f"written: {os.path.relpath(path, ws)}")
        else:
            print(text, end="")
        return 0
    except (UsageError, OutsideWorkspace) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    for _s in (sys.stdout, sys.stderr):
        _s.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
