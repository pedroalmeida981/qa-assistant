# QA Assistant

[![CI](https://github.com/palmeida98/qa-assistant/actions/workflows/ci.yml/badge.svg)](https://github.com/palmeida98/qa-assistant/actions/workflows/ci.yml)
[![qa-audit](https://github.com/palmeida98/qa-assistant/actions/workflows/qa-audit.yml/badge.svg)](https://github.com/palmeida98/qa-assistant/actions/workflows/qa-audit.yml)

**An AI-assisted QA workflow where the agent does the repetitive work and a person approves every write.**

Nine [Claude Code](https://claude.com/claude-code) skills, backed by tested Python scripts and adapters, take a QA engineer
from a ticket to a traceable report: analyse it, plan by risk, run the approved cases on web, mobile or API, investigate
the failures, and publish results to Excel, Jira (Xray) or Azure DevOps, only after a preview has been reviewed.

[The problem](#the-problem) · [How it works](#how-it-works) · [Try it](#try-it-in-five-minutes) ·
[The nine skills](#the-nine-skills) · [Web audit engine](#qa-audit-the-web-audit-engine) ·
[Engineering](#engineering-highlights) · [What is verified](#what-is-verified-and-what-is-not)

## At a glance

| | |
|---|---|
| **What it is** | A QA framework for Claude Code, plus `qa-audit`, a standalone website audit engine |
| **Size** | About 44,000 lines of Python in the product and about as many in its tests; 9 skills |
| **Tests** | 2,600+ unit tests, integration tests on real browsers, a golden test for the Excel writer |
| **Integrations** | Excel, Jira + Xray, Azure DevOps (Test Plans and Boards), Linear (read only), Playwright, Maestro, axe-core, GitHub Actions |
| **Status** | Proof of concept, used by its author on real projects (figures of December 2026) |

## The problem

An AI agent can click through an app and say "it works". For QA that is not enough. A result has to point to an approved
case, the build it ran on and the evidence that shows it. A failure has to be checked against existing bugs before a new
one is opened. And the team's workbook or tracker must never be changed by a guess.

QA Assistant turns those rules into code and contracts:

| Rule | How it is enforced |
|---|---|
| **Every result is traceable** | Recorded against a case of the project's library, with build, environment, time and evidence. An unknown case ID is refused; a result without a build is never counted as the current build |
| **Statuses are honest** | Pass, Fail, N/A, Blocked and Not run follow written decision rules. A doubt is a `Question` to be answered before any report. A missing tool makes a case Blocked, never passed |
| **A person approves every write** | Adapters do a dry run by default. A changed batch, workbook or configuration makes a reviewed preview stale, and it is refused |
| **New bugs are proposals** | A bug stays `proposed`, and every adapter refuses it, until it is approved |
| **Client data stays private** | This repository holds only method and code. Each project lives in its own private workspace, and commit hooks block secrets and client names |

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

The skills are the judgement layer: Markdown contracts that say what to read, what to run and when to stop and ask.
Everything that must be exact is deterministic Python underneath, so it can be tested.

```mermaid
flowchart TB
    U["QA engineer"] <--> S["9 skills<br/>contracts and procedures"]
    S --> C["Scripts<br/>run log · approvals · preflight · guards"]
    S --> E["Execution<br/>Playwright · Maestro · API · qa-audit"]
    C --> AD["Adapters<br/>Excel · Jira/Xray · Azure DevOps · ticket readers"]
    C --> WS[("Private project workspace<br/>cases · runs · evidence")]
    E --> WS
```

## Try it in five minutes

You need `git` and Python 3.12 or later. Nothing here touches a real system: it works on a temporary copy of a fictional
workspace ([`examples/demo`](examples/demo), a shop on public practice sites).

```bash
git clone https://github.com/palmeida98/qa-assistant.git && cd qa-assistant
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt

WORK="$(mktemp -d)/demo" && cp -R examples/demo "$WORK"
python scripts/workspace_select.py preflight --skill run-tests --workspace "$WORK"
```

The preflight names the project, checks its configuration and prints one `Route:` per kind of test. A route whose tool is
missing is reported, and its cases would be Blocked, never skipped.

The skills drive the next commands inside a Claude Code session; here you run them by hand.

**1. Read a ticket twice.** The second read says what changed since the first.

```bash
python -m adapters.tickets "$WORK" ingest "$WORK/tickets/bundle_check1.json" --now 2026-11-02T10:00:00
python -m adapters.tickets "$WORK" ingest "$WORK/tickets/bundle_check2.json" --now 2026-11-05T16:00:00
```

```text
Check 20261105-160000: outcome complete, conclusion changes, 2 ticket(s), 4 change(s), ...
  1001 [root] changes, 3 change(s)
  1002 [child] changes, 1 change(s)
```

**2. Plan a batch and record a pass and a failure.** The failure carries a bug that is still a proposal.

```bash
mkdir -p "$WORK/batches"
printf 'module: functional-web\nrun:\n  environment: test\ncases: [TC-CHK-002, TC-LOGIN-004]\n' \
  > "$WORK/batches/batch_poc01.yaml"
python scripts/run_log.py "$WORK" plan poc01 batches/batch_poc01.yaml

python scripts/run_log.py "$WORK" add poc01 TC-CHK-002 Pass "Remove took the product out; the cart badge went to 0" \
  --environment test --build 1.4.0 --mode "manual: fictional example"
cat > "$WORK/bug.json" <<'JSON'
{"title": "Login without password shows no error", "area": "Login", "priority": "Medium", "severity": "Low",
 "role": "standard_user", "related_tc": "TC-LOGIN-004", "proposed": true,
 "description": "Expected: an error says the password is required. Observed: no message."}
JSON
python scripts/run_log.py "$WORK" add poc01 TC-LOGIN-004 Fail "No message without a password" --new-defect "$WORK/bug.json"
```

**3. Preview the write.** The proposed bug is refused (exit 4) and nothing is written.

```bash
python -m adapters.excel.apply "$WORK" runs/batch_poc01.json --dry-run --no-recalc
```

```text
DRY RUN batch_poc01: nothing is written to the workbook
PROBLEM: item 2 (TC-LOGIN-004): the new_defect is still a proposal ("proposed") -- the user approves it by removing
"proposed" (or drops it) before the batch is applied (methodology 9.4)
```

**4. Approve the bug, preview again, read the totals.**

```bash
python -c 'import json,sys; p=sys.argv[1]; d=json.load(open(p)); d.pop("proposed"); json.dump(d, open(p, "w"))' "$WORK/bug.json"
python scripts/run_log.py "$WORK" add poc01 TC-LOGIN-004 Fail "No message without a password" \
  --new-defect "$WORK/bug.json" --replace
python -m adapters.excel.apply "$WORK" runs/batch_poc01.json --dry-run --no-recalc
python scripts/qa_report.py "$WORK" totals
```

```text
Changes: 45 cell(s): Login 3 · Checkout 2 · Defects 11 · Active Defects 22 · _qa_batches 7
Statuses and totals: change in Login, Checkout
New defects: BUG-4
Apply, after approving THAT review: python -m adapters.excel.apply ... --expect v2-<token>
```

The workbook is still byte for byte the same. Only `--expect <token>` writes, and it is refused if the batch, the workbook
or `project.yaml` changed since the preview. A longer version, run as a test, is in
[docs/demo-walkthrough.md](docs/demo-walkthrough.md).

## The nine skills

| Skill | What it does | Writes |
|---|---|---|
| [`/project-context`](.claude/skills/project-context/SKILL.md) | Set up or resume a workspace: state, decisions, blockers, next actions | `CLAUDE.md`, `project.yaml`, `context.md` |
| [`/analyze-ticket`](.claude/skills/analyze-ticket/SKILL.md) | Read a ticket in Azure DevOps, Jira or Linear and say what changed | `memory/`, never the tracker |
| [`/plan-tests`](.claude/skills/plan-tests/SKILL.md) | Coverage by requirement and platform, reuse of cases, batches | `analysis/`, `batches/` |
| [`/run-tests`](.claude/skills/run-tests/SKILL.md) | Run approved cases (web, mobile, API, accessibility) with evidence | `runs/`, `evidence/` |
| [`/playwright-tests`](.claude/skills/playwright-tests/SKILL.md) | Write and run Playwright specs for web cases and record their results | `e2e/`, `runs/`, `evidence/` |
| [`/maestro-tests`](.claude/skills/maestro-tests/SKILL.md) | Write and run Maestro flows for mobile cases and record their results | `flows/`, `runs/`, `evidence/` |
| [`/manage-bugs`](.claude/skills/manage-bugs/SKILL.md) | Investigate failures, search duplicates, propose bugs for one review | proposals in the run log |
| [`/qa-report`](.claude/skills/qa-report/SKILL.md) | Audit the run logs; reconciled totals per platform and build | a report on request |
| [`/checkpoint`](.claude/skills/checkpoint/SKILL.md) | Save the session; apply a batch only after you confirm it | `context.md` |

To use them, install the skills into Claude Code, then open a session in a project workspace and ask in plain language:

```bash
python scripts/sync_skills.py              # preview: each skill is same / different / missing; writes nothing
python scripts/sync_skills.py --apply      # copies the skills to ~/.claude/skills/
python scripts/workspace_init.py <project> # a new private project folder (a dry run without --yes)
```

For mobile, Android runs on an emulator or a device and iOS only on a simulator.

## `qa-audit`: the web audit engine

A standalone command-line tool in the same repository. Point it at a site and it discovers the pages, runs its modules,
keeps the evidence and writes a report.

```bash
./scripts/install.sh                        # virtual environment, package and Chromium
.venv/bin/qa-audit https://your-site.example --report html
```

| Module | Finds |
|---|---|
| Accessibility | WCAG 2.1 A/AA issues (axe-core), keyboard traps, focus visibility, reflow at 320 px, and the manual checks left to do |
| Security | Passive only: HTTPS/TLS, security headers, cookie flags, mixed content, version disclosure |
| Performance | TTFB, FCP, LCP and CLS against the web.dev thresholds |
| Functional | Broken links and resources, JavaScript errors, redirect chains, form hygiene |
| Visual | Screenshots per viewport against baselines, horizontal overflow |

![HTML report of qa-audit: passed checks, problems, warnings, severity counts and results per module](docs/assets/qa-audit-report.png)

*A real report, produced on the project's own local test site, which is full of deliberate defects.*

It is not a certification, a penetration test or field performance data, and what it cannot decide is marked
`needs-human`. **Only audit sites you own or are authorized to test.**
[User guide](docs/qa-audit-guide.md) · [specification](docs/qa-audit.md)

## Engineering highlights

- **Specification first.** Behaviour is written in Markdown, then coded, then tested. Contract tests check that each
  skill names every document and script it uses, so documentation cannot drift silently.
- **Safe writes.** Preview tokens tie an approval to exact content; writes are read back; a repeated batch has no effect;
  an interrupted tracker send resumes without duplicates.
- **Guards.** A destructive-command hook, a narrow server that is the only path for agent-driven Azure DevOps comments,
  attachments and bugs, and commit hooks for secrets and client names.
- **Untrusted input stays data.** Ticket text, page content and tool output are never treated as instructions.
- **Measured choices.** Driving the browser through the Playwright CLI instead of its MCP server returned 2,927
  characters instead of 16,333 on the same 12-step flow, with much less tool schema in context. If the agent reads every
  snapshot, the two are about equal ([details](docs/technique-browser.md)).
- **Adversarial review.** A whole-project audit in December 2026 ended with two independent reviews of the fixes: 24 more
  findings, each with a regression test ([changelog](CHANGELOG.md)).

**Stack:** Python 3.12, Claude Code skills, openpyxl, Playwright and its CLI, axe-core, Maestro, Jira/Xray and Azure DevOps
REST APIs, unittest, ruff, pre-commit, detect-secrets, GitHub Actions.

## What is verified, and what is not

| Area | State |
|---|---|
| Excel | Used on real projects |
| Azure DevOps: guarded comments, attachments and bug creation | Used on one real project |
| Azure DevOps: the other writes; Jira + Xray | Tested against fakes only, not on a real instance |
| Linear | Read only |
| Web | The Playwright CLI route was piloted in a real workspace |
| Mobile | Maestro validated on an Android emulator and in a real project's batch. No iOS result is claimed: it failed to start on the simulator used |
| CI | Lint, secret scan, Excel golden and the unit suite on Linux; `qa-audit` on Chromium. macOS is checked locally; Windows is not |
| Agent behaviour | Barely evaluated: whether an agent follows a skill in a real session has three minimal rounds recorded |

Details: [tracker validation](docs/tracker-validation.md) · [CI](docs/ci.md) · [skill evaluations](docs/skills-evals.md)

## Repository layout

```text
qa-assistant/              this repository (public, no client data)
  .claude/skills/          the nine skills
  scripts/                 the tested scripts the skills call
  adapters/                Excel, Jira/Xray and Azure DevOps writers (dry run first) and the ticket readers
  src/qa_audit/            the web audit engine
  docs/                    methodology, techniques, procedures, workspace templates, plan
  examples/demo/           the fictional workspace
  tests/                   unit and integration tests

<root>/<project>/          one folder per project, outside this repository
  repo/                    the private git workspace, where Claude Code is opened
  _tools/ _dados/ _arquivo/   integrations, real data and archive that never go to git
```

Run the tests with:

```bash
pip install -r requirements.txt pillow==12.3.0
python -m unittest discover -s tests
```

## Documentation

[Index](docs/README.md) · [skills guide](docs/skills-guide.md) · [methodology](docs/methodology.md) ·
[shared rules](docs/procedures/rules.md) · [workspace setup](docs/workspace/setup.md) · [changelog](CHANGELOG.md) ·
[contributing](CONTRIBUTING.md)

## Author and licence

Designed and built by [Pedro Almeida](https://github.com/palmeida98), with Claude Code as the coding agent.

Proprietary: publicly viewable for demonstration, not open source ([LICENSE](LICENSE)). Real projects, credentials,
evidence and results live in private workspaces, never in this repository.
