# QA Assistant

[![CI](https://github.com/pedroalmeida981/qa-assistant/actions/workflows/ci.yml/badge.svg)](https://github.com/pedroalmeida981/qa-assistant/actions/workflows/ci.yml)
![Python 3.12](https://img.shields.io/badge/python-3.12-blue)
![Claude Code skills](https://img.shields.io/badge/Claude%20Code-9%20skills-orange)

**An AI-assisted QA framework that lets an agent do the repetitive test work while keeping the rules a QA engineer cannot
give up: every result traceable, every status honest, and nothing written to the team's workbook or tracker until a person
approves the exact preview.**

Nine [Claude Code](https://claude.com/claude-code) skills and the tested Python scripts behind them cover the work of a QA
engineer who works from tickets: analyse a ticket, plan by risk, run the approved cases (web, mobile, API, accessibility),
review the failures, report, and save the session.

> **Portfolio copy.** This repository is a snapshot (27 November 2026, v0.2.0 of the audit engine) of a framework I designed
> and built on my own and use on real client projects. Client workspaces, credentials, evidence and results were never part
> of it. **License:** proprietary, publicly viewable but not open source ([LICENSE](LICENSE)).

## My role

Sole author: product idea, methodology, architecture, code, tests, CI and documentation. I am a QA engineer; I built this to
answer a practical question: *how far can an AI agent take day-to-day QA without losing the traceability and the human
control that make a QA result trustworthy?* The framework was piloted and refined on real projects (mobile apps on Android
and iOS, and a web app), each in its own private workspace.

## Highlights

| | |
|---|---|
| **Scope** | 9 skills · 44 scripts · tracker adapters for Excel, Jira + Xray, Azure DevOps and Linear · a standalone website audit engine (`qa-audit`) |
| **Size** | ~74,000 lines of Python · 2,150+ automated tests (unit, integration, an Excel golden) · ~430 commits in the development history over 10 weeks (this copy is one snapshot commit) |
| **Quality gates** | GitHub Actions (lint, secret scan, golden, full suite on Linux with LibreOffice, clean install, Chromium audit, on-demand Playwright e2e) · pre-commit hooks that block secrets and client names |
| **Automation** | Playwright specs (web) and Maestro flows (mobile) generated and maintained by the agent, deterministic once approved |
| **Safety** | Dry run by default on every write · preview tokens that expire when anything changes · bugs are proposals until approved · destructive-command guard · redaction of secrets in evidence |

## Used on real projects

Each project is a private workspace next to the framework; none of its data is here. What the real use covered:

- **A mobile app (Android, and iOS on a simulator)** whose requirements are read from Azure DevOps: the agent analyses each
  PBI, plans batches, drives the app and records one result per case with the observed build; Maestro flows automate the
  approved cases on an Android emulator; results go to an Excel workbook only after a dry run and an approved preview token;
  bugs are created in Azure DevOps through a write guard, unassigned, one reviewed batch at a time.
- **A second mobile app with payments (Stripe test mode)**: Maestro flows for paid-event creation and ticket purchase, with
  the business rules nobody had defined kept as `Question` instead of invented, and a final report for the team.
- **A web app**: Playwright specs (locators discovered with the Playwright CLI), manual scripted sessions where a person must
  log in, real bank statements kept outside the repository, and a shared status page for the dev team.

What the real use taught me, and what changed in the framework because of it: media evidence stays out of git, with hashes in
a manifest; the Maestro files that echo environment values are redacted after every run; iOS support was narrowed to a
simulator after a physical-device path proved unreliable; and a "doubt becomes a `Question`" rule replaced guessing.

## Status and limits

Proof of concept, final state of this snapshot on 27 November 2026: CI green (lint, secret scan, Excel golden, the whole unit
suite, the audit engine on Chromium). Not verified, and said so: the Jira + Xray writes and the other Azure DevOps writes were
tested with fakes only; Linear is read only; Windows is not checked; whether an agent follows a skill in a real session was
evaluated in three minimal rounds, one run per scenario; iOS is supported only on a simulator, and the Maestro start on the
iOS simulator used failed, so no iOS result is claimed. Details: [docs/tracker-validation.md](docs/tracker-validation.md),
[docs/ci.md](docs/ci.md), [docs/skills-evals.md](docs/skills-evals.md).

## What it shows

- **Designing guardrails for an AI agent**, not just prompting it: written contracts per skill (`SKILL.md`), a preflight
  that checks each contract against the code and the tools present, and a "Blocked, never skipped" rule when a tool is missing.
- **QA methodology turned into code**: traceability to case, build and evidence; reconciled totals per platform and build;
  duplicate search before any new bug; status decision rules with an explicit `Question` state.
- **Safe integration with team tools**: every adapter prepares a dry run with a reviewable preview; only that reviewed
  token writes, and a stale preview is refused.
- **Privacy by design**: the framework holds method and code only; each project lives in its own private git repository
  next to it, found at run time and never copied in.
- **Engineering discipline**: a measured comparison of the Playwright CLI against the Playwright MCP on the same flow,
  pilots recorded before claims, and a "what is verified" section that says what is *not* verified.

## How it works

```mermaid
flowchart LR
    T["Ticket<br/>Azure DevOps · Jira · Linear"] -->|read only| A["/analyze-ticket<br/>criteria, changes, risks"]
    A --> P["/plan-tests<br/>reuse cases, propose new ones,<br/>batches by risk"]
    P --> R["/run-tests<br/>web · mobile · API · a11y"]
    R --> L[("Run log<br/>result + build + evidence")]
    L --> B["/manage-bugs<br/>duplicate search,<br/>bug proposals"]
    B --> D{"Dry run<br/>you review the exact preview"}
    L --> D
    D -->|approved| W["Workbook or tracker"]
    L --> Q["/qa-report<br/>reconciled totals per build"]
```

1. **Analyse.** A ticket is read without writing to the tracker; the second read says what changed since the last one.
2. **Plan.** Existing cases are reused first; new ones are proposals until approved; batches are ordered to reuse logins
   and state without losing coverage.
3. **Run.** The agent drives the browser, a mobile device, an API or an accessibility audit and writes each result to a
   run log (JSON) in the workspace, with its evidence.
4. **Approve.** Failures become bug proposals. A dry run lists every change it would make, with a token; only that
   reviewed token (Excel) or `--yes` after the dry run (Jira, Azure DevOps) writes, and a stale preview is refused.
5. **Report.** Totals are reconciled per platform and build from the run logs, not from memory.

**Built with:** Python 3.12, Claude Code skills (Markdown contracts), openpyxl, Playwright (and its CLI), axe-core, Maestro (mobile),
the Jira/Xray and Azure DevOps REST APIs, GitHub Actions.

## Quick start

You need `git` and Python 3.12 or later. Nothing below touches a real system: it works on a temporary copy of the fictional
demo workspace ([`examples/demo`](examples/demo), a shop on public practice sites).

```bash
git clone https://github.com/pedroalmeida981/qa-assistant.git && cd qa-assistant
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt

WORK="$(mktemp -d)/demo" && cp -R examples/demo "$WORK"
python scripts/workspace_select.py preflight --skill run-tests --workspace "$WORK"
```

The preflight prints `Project: demo-saucedemo [demo] (valid)` and one `Route:` per kind of test. A route whose tool is
missing (here, the accessibility engine) is reported, and its cases would be Blocked, never skipped.

## Example: from a ticket to an approved write

The skills drive these scripts in a Claude Code session; here you run them by hand, in the same `$WORK`.

```bash
# 1. Analyse the ticket: two reads of the same fictional PBI; the second reports what changed
python -m adapters.tickets "$WORK" ingest "$WORK/tickets/bundle_check1.json" --now 2026-11-02T10:00:00
python -m adapters.tickets "$WORK" ingest "$WORK/tickets/bundle_check2.json" --now 2026-11-05T16:00:00

# 2. Plan: a batch of library cases, recorded before any result
mkdir -p "$WORK/batches"
printf 'module: functional-web\nrun:\n  environment: test\ncases: [TC-CHK-002, TC-LOGIN-004]\n' \
  > "$WORK/batches/batch_poc01.yaml"
python scripts/run_log.py "$WORK" plan poc01 batches/batch_poc01.yaml

# 3. Run: one pass, and one failure with a bug that stays a proposal until you approve it
python scripts/run_log.py "$WORK" add poc01 TC-CHK-002 Pass "Remove took the product out; the cart badge went to 0" \
  --environment test --build 1.4.0 --mode "manual: fictional example"
cat > "$WORK/bug.json" <<'JSON'
{"title": "Login without password shows no error", "area": "Login", "priority": "Medium", "severity": "Low",
 "role": "standard_user", "related_tc": "TC-LOGIN-004", "proposed": true,
 "description": "Expected: an error says the password is required. Observed: no message."}
JSON
python scripts/run_log.py "$WORK" add poc01 TC-LOGIN-004 Fail "No message without a password" --new-defect "$WORK/bug.json"

# 4. Prepare the write: a dry run. It refuses the proposed bug (exit 4) and writes nothing
python -m adapters.excel.apply "$WORK" runs/batch_poc01.json --dry-run --no-recalc

# 5. You approve the bug (drop "proposed"), record it again, and review the new dry run
python -c 'import json,sys; p=sys.argv[1]; d=json.load(open(p)); d.pop("proposed"); json.dump(d, open(p, "w"))' "$WORK/bug.json"
python scripts/run_log.py "$WORK" add poc01 TC-LOGIN-004 Fail "No message without a password" \
  --new-defect "$WORK/bug.json" --replace
python -m adapters.excel.apply "$WORK" runs/batch_poc01.json --dry-run --no-recalc
python scripts/qa_report.py "$WORK" totals
```

The last dry run lists every cell it would change (in `runs/batch_poc01.dryrun.md`) and prints a preview token `v2-…`. The
workbook stays byte for byte the same. Only `--expect <token>` writes, and it is refused if the batch, the workbook or
`project.yaml` changed since the preview. A longer walkthrough, run as a test, is in
[docs/demo-walkthrough.md](docs/demo-walkthrough.md).

## The QA flow

Install the skills into Claude Code, then open a session in a project workspace and ask in plain language or by name:

```bash
python scripts/sync_skills.py              # preview: each skill is same / different / missing; writes nothing
python scripts/sync_skills.py --apply      # copies the skills to ~/.claude/skills/ and records this checkout as their source
python scripts/workspace_select.py where   # which framework, Python and skill copy a session will use
```

| Skill | What it does | Writes |
|---|---|---|
| [`/project-context`](.claude/skills/project-context/SKILL.md) | Set up or resume a workspace: state, decisions, blockers, next actions | `CLAUDE.md`, `project.yaml`, `context.md` |
| [`/analyze-ticket`](.claude/skills/analyze-ticket/SKILL.md) | Read a ticket in Azure DevOps, Jira or Linear and say what changed | `memory/`, never the tracker |
| [`/plan-tests`](.claude/skills/plan-tests/SKILL.md) | Coverage by requirement and platform, reuse of cases, batches | `analysis/`, `batches/` |
| [`/run-tests`](.claude/skills/run-tests/SKILL.md) | Run approved cases (mobile, web, API, accessibility) with evidence | `runs/`, `evidence/` |
| [`/playwright-tests`](.claude/skills/playwright-tests/SKILL.md) | Write and run Playwright specs (level N2) for web cases, discovering locators with the Playwright CLI, and record their results | `e2e/`, `runs/`, `evidence/` |
| [`/maestro-tests`](.claude/skills/maestro-tests/SKILL.md) | Write and run Maestro flows (level N2) for mobile cases and record their results | `flows/`, `runs/`, `evidence/` |
| [`/manage-bugs`](.claude/skills/manage-bugs/SKILL.md) | Investigate failures, search duplicates, propose bugs for one review | proposals in the run log |
| [`/qa-report`](.claude/skills/qa-report/SKILL.md) | Audit the run logs; reconciled totals per platform and build | a report on request |
| [`/checkpoint`](.claude/skills/checkpoint/SKILL.md) | Save the session; apply a batch only after you confirm it | `context.md` |

Each skill starts with a preflight that checks its contract against the code and the tools present. A project can add its
own skills in its workspace; they are documented there.

For mobile, Android runs on an emulator or a device and iOS only on a simulator.

## Layout

The framework and the projects are kept apart: this repository holds method and code; each project is a private git
repository of its own, found by the skills at run time and never copied into the framework.

```text
qa-assistant/                    this repository (public, no client data)
  .claude/skills/<skill>/        the nine skills (SKILL.md contracts), synced to ~/.claude/skills/
  scripts/                       the tested scripts the skills call (run_log, workspace_*, run_mobile, pw_cli, …)
  adapters/                      Excel, Jira/Xray and Azure DevOps writers (dry run first) and the ticket readers
  src/qa_audit/                  the standalone website audit engine
  docs/                          methodology, techniques, procedures, workspace templates, plan
  examples/demo/                 a fictional workspace used by the quick start, the tests and the CI
  tests/                         the unit and integration suite

<root>/<project>/                one folder per project, outside this repository (e.g. ~/workspaces/shop/)
  repo/                          the workspace: a private git repository, where Claude Code is opened
    CLAUDE.md  project.yaml  context.md
    memory/  analysis/  batches/  runs/  evidence/  workbook/ or tracker/
    e2e/ (Playwright)  flows/ (Maestro)  history/ (immutable)  archive/
  _tools/                        project integrations that never go to git (MCP launchers, token guards)
  _dados/                        the project's real data, when it has some (optional)
  _arquivo/                      the one archive outside git, with an INDICE.md (optional)
```

`python scripts/workspace_init.py <project>` creates a project folder (a dry run without `--yes`) and
`python scripts/workspace_select.py list` shows the projects under the root. Details:
[technique-workspaces.md](docs/technique-workspaces.md) §4.2.

## What you approve

- **Every write.** Workbook and tracker adapters do a dry run by default. The Excel apply needs the reviewed preview token;
  Jira and Azure DevOps need `--yes` after their dry run. A stale preview is refused.
- **Every new bug.** It is recorded as `proposed` and every adapter refuses it until you approve it.
- **Commits, pushes and skill syncs.** No skill does them as a side effect.
- **A project's stricter rules win** over these defaults (`CLAUDE.md` and what it imports).

## What is verified

- **Excel:** used on real projects. **Azure DevOps** guarded comments, attachments and bug creation: used on one real
  project. **Jira + Xray** and the other Azure DevOps writes: tested with fakes only. **Linear:** read only. Details:
  [docs/tracker-validation.md](docs/tracker-validation.md).
- **CI:** lint, secret scan, the Excel golden and the whole unit suite on Linux with LibreOffice, a clean install on `main`,
  and the audit engine on Chromium when it changes. The demo's Playwright specs run on demand in `demo-e2e` (green on
  27.11.2026: 4 specs). macOS is checked locally; Windows is not. Details: [docs/ci.md](docs/ci.md).
- **Mobile and web tools:** Maestro was validated on an Android emulator and in a real project's batch (27.11.2026); on iOS
  it failed to start on the simulator used, so no iOS result is claimed. The Playwright CLI door (`scripts/pw_cli.py`) was
  piloted in a real workspace and measured against the MCP ([technique-browser.md](docs/technique-browser.md) §16).
- **Barely evaluated:** whether an agent follows a skill in a real session. Three minimal rounds are recorded, one run per
  scenario; the rest is prepared, not run ([docs/skills-evals.md](docs/skills-evals.md)).

The repository also contains `qa-audit`, a standalone website audit engine (accessibility, keyboard, passive security,
performance): [guide](docs/qa-audit-guide.md).

## Documentation

[Index](docs/README.md) · [skills guide](docs/skills-guide.md) · [methodology](docs/methodology.md) ·
[shared rules](docs/procedures/rules.md) · [workspace setup](docs/workspace/setup.md) ·
[development plan](docs/development-plan.md) · [changelog](CHANGELOG.md)

## Contact

Pedro Almeida · [github.com/pedroalmeida981](https://github.com/pedroalmeida981)
