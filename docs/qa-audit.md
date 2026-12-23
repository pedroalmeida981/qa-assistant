# qa-audit — automated audit engine

> Specification of the `qa-audit` engine (plan phase 8). Written before the code (methodology §15).
> Universal: every example uses fictional targets (`example.com`, `new-project.example`, a local test site).

---

## 0. What it is

`qa-audit` is a command-line engine that audits a website given only its URL:

```bash
qa-audit https://new-project.example
qa-audit https://new-project.example --type accessibility
```

It discovers pages, runs the selected QA modules, stores evidence in a local output folder and writes a report.
It stores nothing about the audited target outside that output folder, and sends nothing anywhere except to
the target itself.

It lives **alongside** the workspace layer (methodology, skills, Excel adapter; `docs/methodology.md`):

| Layer | Use it for |
|---|---|
| `qa-audit` (this document) | A first, automated pass over any site: discovery, accessibility, and later functional, performance, security and visual checks. No project setup needed. |
| Workspace layer (`/project-context`, `/run-tests`, …) | A real project: designed test cases, roles, tracker, checkpoints. |

A workspace skill may call `qa-audit`: `/run-tests` runs it through `scripts/audit_a11y.py`, which
translates the workspace's `accessibility:` section into an engine configuration (`docs/technique-accessibility.md` §2).

---

## 1. Installation

```bash
git clone <qa-assistant repository>
cd qa-assistant
pip install -e .                              # Python >= 3.12
python -m playwright install chromium         # add firefox / webkit if needed
qa-audit doctor
```

Dependencies have exact versions in `pyproject.toml` (`playwright`, `pyyaml`; `pillow` as the `visual` extra).
The browsers are the only download, and only at install time.

---

## 2. Command line

```text
qa-audit <url> [options]      audit a target
qa-audit doctor               check the environment (exit 0 ok · 1 something required is missing)
qa-audit version              print the version
qa-audit baselines [--delete HOST|all] [--baseline-dir DIR]   list or delete stored visual baselines (§19)
qa-audit login <url> --config FILE [--browser ENGINE]      log in once and save the session (§20)
qa-audit sessions [--delete HOST|all] [--sessions-dir DIR]  list or delete saved sessions (§20)
qa-audit check --cdp URL --page-url REGEX --label NAME     audit a page another tool has open (§22)
```

`python -m qa_audit <command>` is the same command: it works when the `qa-audit` launcher of pip points at a Python that is no longer installed (a launcher is bound to the interpreter that installed it).

| Option | Default | Meaning |
|---|---|---|
| `--type LIST` | `full` | Comma-separated module names, or `full` (every available module that applies to the target, except `visual`, which stores screenshots between runs and runs only when named, §19). Unknown or not-yet-available names are a usage error (exit 2) listing what exists. |
| `--browser ENGINE` | `chromium` | `chromium`, `firefox` or `webkit`; a comma-separated list, or `all`, runs one audit per engine and compares them (§21). |
| `--headed` | off | Show the browser window. |
| `--viewport WxH` | `1440x900` | Viewport size. |
| `--device NAME` | none | Playwright device descriptor (e.g. `"iPhone 15"`); overrides the viewport. |
| `--max-pages N` | `20` | Maximum pages to visit. |
| `--depth N` | `2` | Maximum link depth from the start URL (0 = start page only). |
| `--delay-ms N` | `500` | Pause between page visits. |
| `--exclude REGEX` | see §5 | Extra URL pattern never visited (repeatable). |
| `--screenshots MODE` | `on-problem` | `off`, `on-problem`, `all`. |
| `--video` | off | Record video of every page (sensitive, §7). |
| `--trace MODE` | `off` | `off`, `on`, `retain-on-problem` (sensitive, §7). |
| `--report LIST` | `html,json,csv,md` | Report formats. The terminal summary is always printed. |
| `--output DIR` | `./qa-output` | Output root. |
| `--cleanup` | off | Delete the run folder after printing the summary. |
| `--config FILE` | none | YAML configuration (§4). |
| `--fail-on SEVERITY` | `high` | Exit 1 if a problem at or above this severity exists; `none` ignores the findings (an audit that could not be completed is still exit 4). |
| `--ignore-https-errors` | off | Audit a site whose certificate the browser rejects (e.g. a self-signed staging certificate); the report notes it, and the certificate's trust is then not judged. |
| `--allow-submit` | off | Let the functional module submit the forms **listed in the configuration** (§6, §18); forms found by discovery are never submitted. |
| `--baseline-dir DIR` | `~/.qa-audit/baselines` | Where visual baselines are kept (§19); never inside the output folder. |
| `--update-baseline` | off | Replace the visual baselines with this run's screenshots (after reviewing the differences). |
| `--block-third-party` | off | Block every request the page makes outside the target origin (§8). |
| `--sitemap` | off | Also queue the pages listed in the site's sitemap (§5.1). |
| `--no-robots` | off | Ignore `robots.txt` (`crawl.respect_robots: false`, §5). |
| `--no-color` | auto | Plain terminal output (also `NO_COLOR`). |

Exit codes: `0` ok · `1` problems at or above `--fail-on` · `2` usage or configuration error ·
`3` target unreachable or login failed · `4` the audit could not be completed.

Exit 4 never says anything about the site. It means one of:

- the browser could not start (run `qa-audit doctor`);
- an internal error: one line on stderr, with the details in the run's `logs/run.log`, or on stderr too with the
  environment variable `QA_AUDIT_DEBUG=1`;
- a module failed on every audited page, or while finishing: its checks are missing, so "no problems" would be false.
  The reports are written, and the terminal and the notes name the module. This is exit 4 with `--fail-on none` too;
- the automated rules of a module ran on no page (`axe-not-run`, §11) and `--fail-on` is not `none`: the gate asked
  for cannot be judged.

When problems at or above `--fail-on` were found as well, `1` wins; the output still names the module that failed. A
module that failed on **some** pages does not change the exit code: the notes and the terminal say on how many.

Login is configured in the configuration file (`auth:`, §20), not on the command line.

---

## 3. Architecture

```text
src/qa_audit/
├── cli.py              argument parsing, subcommands, exit codes
├── core/
│   ├── config.py       defaults < module config.yaml < --config file < command line
│   ├── findings.py     Finding, Evidence, severities, statuses (§9)
│   ├── evidence.py     run folder, screenshots, logs, cleanup (§7)
│   ├── privacy.py      redaction of secrets in evidence
│   ├── registry.py     module discovery: built-in packages + entry points "qa_audit.modules"
│   ├── runner.py       discovery -> module hooks per page -> finalize -> reports
│   └── console.py      terminal output (UTF-8, colours only on a TTY)
├── browser/
│   ├── session.py      engine abstraction (chromium / firefox / webkit), viewport, device, video, trace
│   ├── discovery.py    same-origin crawl (§5)
│   ├── robots.py       robots.txt rules, RFC 9309 (§5)
│   └── sitemap.py      sitemap discovery (§5.1)
├── modules/
│   └── <name>/         one folder per module (§10)
└── reports/            terminal, json, csv, markdown, html
```

`core` never imports Playwright at module import time; unit tests run without browsers.

---

## 4. Configuration

Precedence: built-in defaults < each module's `config.yaml` < `--config` file < command-line options.

```yaml
browser:
  engine: chromium
  headless: true
  viewport: {width: 1440, height: 900}
  device: null
  timeout_ms: 30000
  ignore_https_errors: false
crawl:
  max_pages: 20
  max_depth: 2
  delay_ms: 500
  respect_robots: true
  exclude: []                 # added to the built-in exclusions (§5)
  pages: []                   # explicit pages, visited first (§5)
  follow_links: true          # false: only the start URL and crawl.pages
  audit_error_pages: false    # true: the start URL and crawl.pages are audited even when they answer 4xx (§5)
  sitemap: false              # true: pages listed in the site's sitemap are queued too (§5.1)
network:
  block_third_party: false
evidence:
  screenshots: on-problem
  max_element_screenshots: 5  # per finding
  video: false
  trace: "off"
output:
  directory: ./qa-output
  formats: [html, json, csv, md]
  cleanup: false
fail_on: high
safety:
  allow_submit: false        # §6: also needs the form listed under modules.functional.forms
modules:
  accessibility:
    tags: [wcag2a, wcag2aa, wcag21a, wcag21aa]
```

**No credentials in configuration files.** A key whose name looks like a secret (`password`, `passwd`,
`secret`, `token`, `api_key`, `apikey`, `authorization`, `cookie`) with a literal value is a configuration error
(exit 2). Credentials, when login exists (§12), come from environment variables named in the file
(`pass_env: SHOP_ADMIN_PASS`) or from a hidden terminal prompt. A target URL with a user name or password in it
(`https://user:…@host`) is refused for the same reason.

Every section and value is checked before the browser starts: a wrong type or an unreadable file is exit 2 with the
name of the key or the file and the line, never its content. A section left empty (every line commented out) keeps the
defaults.

---

## 5. Discovery

1. Validate the URL: `http` or `https`, with a host. Anything else is a usage error.
2. Fetch `robots.txt` (when `respect_robots`) through the same browser context and user agent. Its rules are read as
   RFC 9309 defines: the group of `qa-audit`, else the group of `*`; the longest matching rule decides and `Allow` wins
   a tie; `*` and a final `$` are wildcards. A `robots.txt` that redirects to another origin is not followed there and
   counts as none.
3. Visit the start URL; if it cannot be loaded, exit 3.
4. For each visited page record: requested and final URL, HTTP status, redirect chain, title, `lang`,
   response headers, links, forms (method, action, fields with name/type/required/label), interactive element
   count, console errors, failed requests, and timing.
5. Queue links breadth-first while under `max_pages` and `max_depth`.
6. With `crawl.pages` (a list of URLs or paths on the target origin), those pages are visited first, in order,
   after the start URL; `crawl.follow_links: false` visits only them (the start URL and the list).
7. A page answering 4xx or 5xx is not audited as content, and a start URL answering one stops the audit (exit 3).
   `crawl.audit_error_pages: true` (off by default) is the one exception, for single-page applications whose server
   answers 404 to a deep link and renders the page anyway: the pages **listed** (the start URL and `crawl.pages`)
   that answer **4xx** are audited as content, and the report notes each one with its status; the functional
   module reports them as `error-status-served` (§18), not as broken links. Pages found by following links, and 5xx
   answers, are never audited that way.
8. With `crawl.sitemap: true` (or `--sitemap`), the pages listed in the site's sitemap are queued too (§5.1).
9. A link that answers with a download or an empty answer (`204`) is recorded as "not an HTML page", not as a broken
   link. A link that is not a valid address (e.g. a template placeholder left in the page) is recorded as skipped.
   A page whose own scripts prevent reading it is recorded with the error, and the crawl goes on.

**Safety rules (risk 3):**

- Pages are only reached with `GET` navigation to `<a href>` targets, `crawl.pages` entries and, when enabled,
  sitemap entries. The crawler never clicks, never types, never submits a form.
- Only the start URL's origin (scheme + host + port) is visited. External links are recorded, never requested.
- Built-in exclusions (case-insensitive, on the URL path and query): `logout`, `log-out`, `signout`,
  `sign-out`, `logoff`, `delete`, `remove`, `destroy`, `unsubscribe`, `deactivate`, `cancel`, plus
  `javascript:`, `mailto:`, `tel:` links and non-HTML resources (`.pdf`, `.zip`, images, media, office files).
- Disallowed paths in `robots.txt` are skipped (recorded as skipped, not as findings). The start URL and the pages
  listed in `crawl.pages` are visited even when `robots.txt` disallows them, because the person named them.
- `delay_ms` between visits; one page at a time.

**User agent (risk 4):** the engine's default user agent with ` qa-audit/<version>` appended, so site
owners can identify the traffic.

### 5.1 Sitemap discovery

Pages that no link points to (landing pages, old campaigns) are only found through the sitemap. Off by default
(`crawl.sitemap: false`), so existing audits do not change; `--sitemap` or `crawl.sitemap: true` turns it on.

1. Where: the `Sitemap:` lines of `robots.txt` (when it was read, §5 step 2), else `/sitemap.xml`. Only sitemaps on
   the target origin are fetched, through the same browser context and user agent as `robots.txt`; a sitemap
   elsewhere is recorded as skipped and never requested, and one that redirects to another origin is not followed.
2. What is read: `urlset` files and one level of `sitemapindex` (at most 10 sitemap files), at most 5 MB per file
   and 5000 URLs in total; compressed sitemaps (`.gz`) are skipped with the reason. A file with a `<!DOCTYPE` or
   `<!ENTITY` is refused (entity expansion and external entities; sitemaps never need them), as is anything that is
   not a sitemap.
3. Queue: after the start URL and `crawl.pages`, in the sitemap's order, at depth 1, with every rule of §5 (built-in
   exclusions, `crawl.exclude`, `robots.txt`, the login page, same origin, `max_pages`). With
   `crawl.follow_links: false` the sitemap's pages are still visited (the option was asked for); the links on them
   are not followed.
4. The report records what happened (`crawl.sitemap` in `results.json`, and a note): e.g. `read: 12 URLs from
   /sitemap.xml`, `none (HTTP 404)`, `refused: DOCTYPE`. A missing or unreadable sitemap never stops the audit, and an
   entry that is not a valid URL is only skipped.

---

## 6. Destructive actions

Nothing in the engine submits forms, clicks buttons, creates accounts, sends messages, pays, or changes data by
default. The only exception is explicit and double: `--allow-submit` on the command line (or `safety.allow_submit`)
**and** the form listed under `modules.functional.forms` with its test data (§18). A form found by discovery alone
is never submitted, with or without the option. Test data should be recognisable and fictional (e.g. prefixed
`QA-AUTO-`), and only in a test environment.

---

## 7. Evidence and output

```text
qa-output/
├── .gitignore                    "*": nothing in here can be committed by accident
└── 2026-09-25_085000/
    ├── screenshots/
    ├── videos/                   only with --video
    ├── traces/                   only with --trace
    ├── logs/run.log
    ├── results.json
    ├── results.csv
    ├── report.md
    └── report.html
```

Risk 5 (evidence holds sensitive data):

- The output root always gets a `.gitignore` containing `*`, so a run inside any Git repository never stages
  evidence. A `.gitignore` that already exists there is never changed: when it lets files through, each run folder
  gets its own. The `qa-assistant` repository also ignores `qa-output/`, and a guard test fails if any tracked path
  sits under a `qa-output/` folder.
- Traces and videos store page content, cookies and tokens and cannot be redacted inside their files: both are
  off by default, and the terminal warns when they are on.
- `--cleanup` deletes the run folder after the summary is printed.
- Text evidence (logs, headers) goes through the redactor (`core/privacy.py`): `Authorization`, `Cookie`,
  `Set-Cookie` and API-key headers become `«redacted»`. Known secret values (§20) are replaced as typed,
  percent-encoded or HTML-escaped.
- Reports are written in one step: an interrupted run leaves no half-written file.

---

## 8. Privacy and network

Risk 6. By default the engine:

- has **no telemetry, analytics or uploads** of any kind;
- makes requests only to the target origin (`robots.txt`, sitemaps, pages, link checks), and does not follow a
  redirect of its own requests out of it. The page itself loads its own third-party resources, exactly as a visitor's
  browser would; `--block-third-party` blocks them (and records what was blocked), at the cost of an audit that no
  longer matches what visitors see. When the start URL redirects to another origin (e.g. to `www`), that origin becomes
  the target from the first page on; nothing else moves it. One limit: the browser follows a **redirect** of the
  site's own resource to a third party without asking, so it cannot be blocked; the report counts those;
- ships axe-core inside the package (§11): nothing is fetched from a CDN;
- writes self-contained HTML reports: inline CSS, no external resources, and a Content-Security-Policy
  `default-src 'none'` meta tag so the report cannot load anything even if audited content slipped through
  escaping;
- escapes every string taken from the audited site before putting it in a report;
- launches browsers with Playwright's defaults, which disable background networking, component updates, sync
  and metrics in Chromium, and data reporting and connectivity checks in Firefox; the engine adds Firefox
  preferences for telemetry, captive-portal detection and safe browsing, and for application, add-on and media
  plugin updates, remote settings, push and search updates (the recording-proxy test caught Firefox contacting
  Mozilla's update server about a minute into a run).

An integration test runs the browser through a recording proxy and fails if any request, from the page or the
browser itself, goes anywhere but the local test site.

Any future feature that needs an external service must be opt-in, off by default, and documented here.

---

## 9. Findings, severity and the evidence rule

Risk 2 (false positives). A finding is one of:

| Status | Meaning | Evidence |
|---|---|---|
| `problem` | A rule is violated and the engine can show it. | **Required** — refused without it |
| `warning` | Likely an issue, but context can make it acceptable. | **Required** |
| `needs-human` | The engine cannot decide; a person must check. | Optional |

A check with no finding on a page counts as **passed**.

Each finding has a `confidence` (`high`, `medium`, `low`) and fields: `id`, `module`, `check`, `title`,
`status`, `severity`, `url`, `element` (selector and HTML snippet), `description`, `steps`, `expected`,
`actual`, `evidence`, `recommendation`, `references`.

Severity (conservative; a module may only use the levels its README justifies):

| Severity | Used when |
|---|---|
| `critical` | Blocks core use of the site for **all** users, or exposes secrets or personal data. Never assigned by an automated heuristic alone. |
| `high` | Blocks a task for a group of users (e.g. a form a screen-reader user cannot complete). |
| `medium` | Significant degradation or a clear standard violation with a workaround. |
| `low` | Minor issue or best-practice deviation. |
| `info` | Observation, no action implied. |

The terminal and report show counts per status and severity.

---

## 10. Modules

A module is a folder in `src/qa_audit/modules/`:

```text
modules/<name>/
├── README.md       goal, prerequisites, configuration, checks, severities, output, limits
├── config.yaml     defaults (merged under modules.<name>)
├── module.py       MODULE = <AuditModule subclass instance>
└── checks.py       the checks (optional split)
```

```python
class AuditModule:
    name = "accessibility"          # used by --type
    title = "Accessibility"
    requires_browser = True

    def applicable(self, ctx) -> tuple[bool, str]: ...   # (applies, reason) for --type full
    def on_page(self, page, info, ctx) -> None: ...      # called once per visited page, page is live
    def finalize(self, ctx) -> None: ...                 # after the crawl
    manual_checks: list[dict] = []                       # human checklist shown in the report
    not_run_check = "axe-not-run"   # the check that says "my automated rules did not run on this page" (§2)
```

Modules run on each page in ascending `order`: modules that only read the page first (performance measures an
untouched page), modules that interact with it (Tab key, viewport changes) last. Modules report through
`ctx.add_finding(...)`, `ctx.passed(...)` and `ctx.add_metric(...)`, and may reject their configuration with
`validate_config` (exit 2 before the audit starts). Every visited page is loaded once
and shared by all modules (one visit per page, polite to the target).

An exception in a module never stops the others or the crawl: it goes to `errors` in `results.json` and to `run.log`.
The module's row in `results.json` has `failed` (it completed on no page) and `not_run` (its automated rules ran on
none); §2 says what they do to the exit code.

External modules register through the `qa_audit.modules` entry point group; the core needs no change.

| Module | Status |
|---|---|
| `accessibility` | Available (§11) |
| `security` | Available, passive only (§16) |
| `performance` | Available (§17) |
| `functional` | Available (§18) |
| `visual` | Available (§19) |

---

## 11. Accessibility module

Automated checks:

- **axe-core** (version pinned, file shipped in `modules/accessibility/vendor/`). It is injected as a `<script>`
  element and runs in the page's own realm; the result comes back as JSON text through an attribute of `<html>`,
  removed afterwards. Playwright `evaluate` runs in a separate realm, which fails in Firefox (X-ray wrappers hide
  axe's functions); it is only the fallback when the page's Content-Security-Policy blocks inline scripts
  (Chromium does not apply the page CSP to `evaluate`). When both fail, the page gets a `needs-human` finding
  `axe-not-run`. Default tags: WCAG 2.0 and 2.1, A and AA.
  - `violations` → `problem`, one finding per rule per page with up to 5 affected elements (selector, snippet,
    element screenshot).
  - `incomplete` → `needs-human`.
  - `references`: the WCAG criteria of the rule (`WCAG 1.4.3`), the WCAG version and level of each of its axe
    tags (`wcag2aa` → `WCAG 2.0 AA`, `wcag22aa` → `WCAG 2.2 AA`) and the rule's help page. A rule outside WCAG
    (e.g. `best-practice`, only when that tag is configured) has neither criteria nor levels.
  - Severity from axe impact: `critical` → `high`, `serious` → `medium`, `moderate` and `minor` → `low`.
    Never `critical` (§9).
- **Keyboard** (engine's own): tabs through up to 40 stops; a focus that stays on one element for three Tabs
  while tabbable elements follow it is a keyboard trap (`warning`, `high`) — at the last element it is the end of
  the page (Firefox headless keeps the focus there). Focus visibility (WCAG 2.4.7): an element whose outline,
  box-shadow, border, background, colour and text decoration change when focused passes; for the others the
  pixels decide: a screenshot of the element's box plus `keyboard.focus_margin` px (8), taken right after Tab and
  again blurred (transitions finished, caret hidden), identical in both states is `focus-not-visible` (`problem`,
  `medium`, confidence high, both screenshots as evidence), different passes (a ring drawn by a pseudo-element or a
  parent). Where the pixels cannot decide (no size, outside the viewport, an area that keeps changing on its own)
  the element stays `focus-visible` (`needs-human`, confidence low). Only Tab is pressed (Option+Tab in WebKit on macOS, where Tab alone skips links and buttons, as in
  Safari); the focus and the scroll
  are put back where they were at the end of the walk.
- **Reflow** (WCAG 1.4.10): at 320 CSS px wide, horizontal scrolling of the page is a `warning`, `medium`, with a
  screenshot; data tables and maps can legitimately scroll.
- Frames are not scanned inside; a page with iframes gets a `needs-human` note.

Manual checks (always listed, never marked as done): screen reader announcement of key flows, quality of
alternative texts, captions and transcripts, text resize to 200 %, meaning conveyed only by colour or sound,
error identification and suggestions, consistent navigation and identification, timing and motion.

Every accessibility report states: **an automated audit finds only part of the WCAG issues and is not a
conformance certification.**

---

## 12. Planned

- Active security checks, always opt-in, only with an explicit, recorded authorization per target; not started
  until there is a concrete need (user decision, 26.09.2026).

Decided against (26.09.2026): scripted user flows in the engine (a `flows:` section with clicks and typing). The
engine keeps never clicking; flows live in the workspace's Playwright specs, and the states they reach are audited
with `qa-audit check` (§22).

---

## 13. Platform notes

Risk 7.

- **WebKit on Windows** can be blocked by Windows application control (Smart App Control / WDAC): its bundled
  `libEGL.dll` is refused and Playwright reports it as a missing library. `qa-audit doctor` shows the engine as
  unavailable with that hint; use another engine locally. CI runs all three engines on Linux. Smart App Control
  decides by cloud reputation, so the block can disappear later without any change here (seen on 25.09.2026:
  WebKit and Firefox blocked in the morning, working in the afternoon); run `doctor` again rather than assuming.
- **Firefox (Playwright build, Windows with application control)**: the browser's cryptography is broken:
  `crypto.getRandomValues` throws `OperationError`, and **no HTTPS page loads** (`NS_ERROR_FAILURE`). `doctor` tests
  the browser's cryptography and flags it; an HTTPS start page that fails this way says so. Use Chromium there.
  On plain HTTP pages, `crypto.getRandomValues` still throws even in the page's
  realm. Only when the native call fails, the accessibility module installs a `Math.random` substitute while axe
  runs (axe uses it for internal ids) and restores the original; the report notes it.
- The Bash sandbox of some agent environments refuses to spawn the browser process (`spawn UNKNOWN`); `doctor`
  names it. Run from a normal terminal.
- Video needs Playwright's `ffmpeg` (`python -m playwright install ffmpeg`); `doctor` checks it.
- The terminal output is UTF-8 on every platform; symbols fall back to ASCII when the console cannot print them.

---

## 14. Maintenance of the bundled axe-core

Risk 9. `vendor/axe.yaml` records the version, the npm tarball URL, the npm integrity hash and the SHA-256 of
`axe.min.js`. `python scripts/update_axe.py <version>` downloads the tarball, checks npm's integrity hash,
extracts `axe.min.js` and its licence (MPL-2.0), and rewrites the manifest. Its two checksum lines carry
detect-secrets' inline allowlist pragma, its line-level marker for false positives (public hashes, not secrets;
no file is excluded from the scan), and a guard test fails if that marker appears on any other line of the
repository. `.gitattributes` keeps Git from converting the line endings of `vendor/` (a CRLF checkout would break
the hash). A unit test fails if the file and the
manifest disagree (hash or version). Updating axe is its own commit, with the accessibility integration tests
passing.

---

## 15. Tests of the engine

| Folder | What | Runner |
|---|---|---|
| `tests/unit/` | config, findings, registry, reports, CLI parsing, privacy, axe manifest | `python -m unittest discover -s tests` (with the rest of the framework) |
| `tests/integration/` | the real engine against the local test site, per browser | `python -m unittest discover -s tests/integration` |
| `tests/fixtures/site/` | a small static site with planted defects and trap links (logout, delete, a POST form) | served on `127.0.0.1` by the tests |

The integration tests assert, among others: planted accessibility defects are found and clean pages have no
problems; no trap link is requested and no form is posted; no request leaves `127.0.0.1` (recording proxy);
reports are written, escaped and self-contained; `--cleanup` removes the run folder.
Engines: `QA_AUDIT_TEST_ENGINES` (default `chromium,firefox`; CI adds `webkit`). An engine that cannot start is
skipped with the reason. The CI runs one job per engine in parallel (`qa-audit (chromium|firefox|webkit)`, gathered
in the `qa-audit` status): the Chromium job runs the whole discovery, so the tests that are not per engine run there,
and then the cross-engine comparison with the three engines; the Firefox and WebKit jobs select their own classes
with `-k Firefox` and `-k Webkit`.

---

## 16. Security module (passive)

`--type security`. **Passive only**: it reads what the audit already received (response headers, cookies the site
set, the pages' HTML, the TLS details of the connection). The one extra request is a single `GET` of the start URL
over `http://` when the target is `https://`, to see whether it redirects to HTTPS. No payloads, no probing of
paths (`/.git/`, `/admin`), no fuzzing, no scanning: those belong to future opt-in modules.

Header checks are made on every audited page and reported **once per check**, listing the affected pages, so a
site-wide missing header is one finding, not twenty. Cookie values are never read into the results: only names and
flags.

| Check | When | Status · severity |
|---|---|---|
| `not-https` | the target is served over `http://` | problem · **high** when a page has a password field, else medium |
| `form-to-http` | an `https://` page has a form whose action is `http://` | problem · high |
| `mixed-content-active` | an `https://` page references `http://` scripts, stylesheets, frames or objects | problem · medium |
| `mixed-content-passive` | … `http://` images, audio or video | warning · low |
| `http-not-redirected` | `http://` start URL answers without redirecting to `https://` | warning · medium |
| `tls-old-protocol` | TLS 1.1 or older | problem · high |
| `tls-cert-expiring` | the certificate expires within 14 days, or has expired (the title says so) | warning · medium |
| `hsts-missing`, `hsts-short` | `https://` without `Strict-Transport-Security`, or `max-age` under 180 days | warning · low |
| `csp-missing` | no `Content-Security-Policy` header or meta tag | warning · low |
| `csp-unsafe` | `script-src` (or `default-src`) allows `'unsafe-inline'` without nonce or hash, `'unsafe-eval'`, or `*` | warning · low |
| `clickjacking` | neither `X-Frame-Options` nor CSP `frame-ancestors` limits who can frame the page. `frame-ancestors` decides when both exist, as in browsers; `*`, `http:` and `https:` limit nothing | warning · low (medium on pages with a password field) |
| `nosniff-missing` | no `X-Content-Type-Options: nosniff` | warning · low |
| `version-disclosure` | `Server`, `X-Powered-By`, `X-AspNet-Version` or `X-AspNetMvc-Version` carry a version number | warning · low |
| `cookie-not-secure` | an `https://` site sets a cookie without `Secure` | problem · medium |
| `cookie-samesite-none-insecure` | `SameSite=None` **declared in a `Set-Cookie` header**, without `Secure` | problem · medium |
| `cookie-samesite-unset` | no `SameSite` declared in a `Set-Cookie` header, or the cookie was set by JavaScript (its attributes are not visible): what the browser does depends on the browser | needs-human · info |
| `cookie-session-not-httponly` | a cookie whose name looks like a session or token (`sess`, `sid`, `auth`, `token`, `jwt`, `login`) without `HttpOnly` | warning · medium (confidence medium: the name is a heuristic) |

Only cookies of the target's own domain are judged; third-party cookies belong to their owners. Thresholds come
from the OWASP Secure Headers Project and HTTP Strict Transport Security guidance (`max-age` of at least 180 days;
a year recommended) and are configurable under `modules.security`. A header check that passes on every page counts
as passed once per page.

With `--ignore-https-errors` the certificate's trust is not judged (the browser accepted it only because it was
told to), and the report says so; its protocol and expiry date are still checked.

---

## 17. Performance module

`--type performance`. Risk 8 (measurements are noisy): every measured value is shown in a **metrics table**
(observed metric · threshold · result); a value becomes a finding only above a threshold, and the finding is a
`warning` with confidence `medium`, because it is **one lab measurement** from the auditing machine, while the
reference thresholds are meant for field data at the 75th percentile of real users.

Measured on every audited page, in the browser, with the Navigation Timing, Paint Timing, Largest Contentful Paint,
Layout Instability and Resource Timing APIs (no extra requests):

| Metric | Default threshold (good / poor) | Source |
|---|---|---|
| TTFB (`responseStart`) | 800 ms / 1800 ms | web.dev, *Time to First Byte* |
| FCP | 1800 ms / 3000 ms | web.dev, *First Contentful Paint* |
| LCP | 2500 ms / 4000 ms | web.dev, *Largest Contentful Paint* |
| CLS (session windows, until the measurement) | 0.1 / 0.25 | web.dev, *Cumulative Layout Shift* |
| DNS, connection, TLS, DOMContentLoaded, load | none: measured only | — |
| requests, transferred KB, JavaScript KB, image KB, CSS KB | none: measured only | — |
| console errors | none: measured only (findings belong to `functional`) | — |

Result: `good` (≤ good), `needs-improvement` (≤ poor) → warning · low, `poor` (> poor) → warning · medium. A
threshold can be replaced in `modules.performance.thresholds`, either with `{good, poor}` or with a single number (a
budget: above it → warning · low, result `over-budget`); `null` means measured only. One finding per metric, listing
the pages above the threshold.

Limits, stated in the report: the first page is measured with a cold cache and later pages may reuse cached
resources; LCP and CLS are only available where the engine implements them (CLS: Chromium; LCP: Chromium, Firefox and
WebKit 26) and are reported as `n/a` elsewhere, never estimated; CLS covers only the shifts before the measurement
(after `load` and network idle); sizes of cross-origin resources without `Timing-Allow-Origin` read as 0 and the
total is marked partial.

---

## 18. Functional module

`--type functional`. Generic checks that need no knowledge of the application, all non-destructive by default.

| Check | What | Status · severity |
|---|---|---|
| `broken-link` | a same-origin link answers 4xx | problem · medium |
| `error-status-served` | a page listed with `crawl.audit_error_pages` answers 4xx but renders content (e.g. a single-page application's deep link): bookmarks, monitoring and search engines see an error | warning · low |
| `broken-link-server-error` | a same-origin link answers 5xx | problem · high |
| `broken-external-link` | an external link fails (only with `check_external_links: true`) | warning · low |
| `broken-resource` | a same-origin image, script, stylesheet or fetch of an audited page fails (4xx/5xx or network error) | problem · medium |
| `broken-resource-third-party` | the same for another origin | warning · low |
| `js-exception` | an uncaught JavaScript exception on a page | warning · medium |
| `console-error` | `console.error` messages (resource-load errors excluded: they are `broken-resource`) | warning · low |
| `redirect-chain` | a link reaches its page through 3 or more redirects | warning · low |
| `form-email-type` | a field named or labelled as an e-mail is not `type=email` and has no `pattern` (accepts any text in the browser) | warning · low · confidence medium |
| `form-submit-failed` | a **listed** form, submitted with `--allow-submit`, answers 4xx (medium) or 5xx (high) or throws | problem |
| `form-submit-no-navigation` | a listed form was submitted but nothing navigated (e.g. a script handles it) | needs-human |

Pages that answer 4xx/5xx are reported here as broken links and are not audited as content by any module (the
one exception is a listed page with `crawl.audit_error_pages`, §5, reported as `error-status-served`). A page linking
to itself is not its own referrer.

Links: every same-origin link seen on the audited pages is judged. Visited pages give their status directly; links
the crawl did not visit (beyond depth or `max_pages`, or non-HTML such as PDFs) are checked with `HEAD` (falling
back to `GET` when `HEAD` answers any error, since many servers refuse `HEAD` with a 403, 404 or 500), at most `max_link_checks` (default 50), with the crawl delay between them.
Links excluded by the safety rules (§5) or disallowed by `robots.txt` are **never** requested. External links are
not requested unless `check_external_links: true` (it sends traffic to third parties). Each finding lists the
broken URLs with the pages that link to them, and counts all those pages. A link that redirects to another origin
works; the other origin is not requested. Aborted requests (navigation away, `--block-third-party`) are not
failures.

Listed forms (`--allow-submit` required):

```yaml
modules:
  functional:
    forms:
      - page: "/contact"                 # regular expression on the URL of an audited page
        selector: "form#contact"         # the form
        fields: {name: "QA-AUTO Test", message: "QA-AUTO automated check"}
        fields_env: {email: SHOP_TEST_EMAIL}   # values from environment variables
```

The form is filled and submitted once, in its own tab, on the first audited page whose URL matches; the result is
the response to the navigation that follows. Literal secrets are refused in the configuration (§4): use
`fields_env`.

---

## 19. Visual module

`--type visual` (needs Pillow: `pip install -e .[visual]`; without it `--type visual` is a usage error). **Not part
of `full`** (decision of 26.09.2026, after the first real use): it keeps screenshots of the audited site, logged-in
pages included, in the home folder between runs, so it runs only when named (`--type visual`, or in a list such as
`--type accessibility,visual`).

For every audited page and every configured viewport (default: desktop 1440×900, tablet 768×1024, mobile 390×844)
the module takes a full-page screenshot with animations disabled and the text caret hidden, after web fonts are
ready, masking the configured selectors (`mask`, for clocks, carousels, ads), and compares it with the **baseline**
of the same page, viewport and engine.

| Check | When | Status · severity |
|---|---|---|
| `visual-diff` | more than `max_diff_ratio` of the pixels (default 0.1 %) differ from the baseline by more than `tolerance` (default 16 of 255 per channel) | needs-human · medium: a change is not a bug until a person says so |
| `visual-size-changed` | the page's rendered size changed | needs-human · low |
| `horizontal-overflow` | at a viewport, the page is wider than the viewport | warning · medium (tablet, mobile) · low (desktop) |
| `viewport-meta-missing` | no `<meta name="viewport">` (mobile browsers render a zoomed-out desktop page) | warning · low |

Evidence of a difference: the baseline, the current screenshot and a diff image (changed pixels in red over a faded
baseline), all copied into the run folder so the report stands alone. A metrics row per page and viewport gives the
share of changed pixels (`baseline created`, `unchanged`, `changed`).

**Baselines** (§7): the first run of a page/viewport/engine creates its baseline and reports nothing for it. They
live in `~/.qa-audit/baselines/<host_port>/<engine>/<viewport>/` (or `--baseline-dir`), **outside the output folder
and any repository**; the root gets a `.gitignore` with `*`. They are screenshots of the audited site: `--cleanup`
does not delete them (they must survive between runs); `qa-audit baselines` lists them and
`qa-audit baselines --delete <host>` (or `all`) removes them. `--update-baseline` replaces them after a reviewed
change. The report says where they are.

The file is named after the page's path and query. When that name cannot say them exactly (`/shop/shoes` and
`/shop-shoes` would share one, and so would `/Help` and `/help` on some disks), a short hash is added:
`shop-shoes-1a2b3c4d.png`. A baseline an earlier version stored under the plain name is used and renamed when it can
only belong to one known page; otherwise a new baseline is created, and the report says which happened. A baseline that
is no longer a readable image makes the module fail on that page (§10), with the file and the way out
(`--update-baseline`) in the message.

Screenshots taller than `max_height` (default 8000 px) are cut there. The viewport is restored after the module
runs; it runs after the modules that only read the page and before accessibility (whose keyboard walk leaves
focus rings on screen).

---

## 20. Authentication

Pages behind a login are audited after one login at the start of the run, in the same browser context (the
session's cookies are shared by every page). Configured under `auth:`; without it, the audit is anonymous.

```yaml
auth:
  method: form                      # form | manual | storage-state
  login_url: /login                 # absolute, or a path on the target origin
  username_env: SHOP_QA_USER        # form: names of environment variables, never values (§4)
  pass_env: SHOP_QA_PASS
  # username_selector / pass_selector / submit_selector: optional; detected otherwise
  success_url: "/account"           # regular expression on the URL after login ...
  # success_selector: "#logout"     # ... or a CSS selector that appears after login (one of the two is required)
  # expired_url: "/login"           # optional; default: exactly the page of login_url
  # manual_timeout_s: 300
```

| Method | What happens |
|---|---|
| `form` | Opens `login_url`, fills the user and password fields (detected: the first visible `input[type=password]`, the visible text/e-mail field before it in the same form, the form's submit button; or the configured selectors), submits **once**, and waits for the success check. |
| `manual` | For Active Directory, second factors or CAPTCHAs: the browser opens **visibly** (headless is overridden), the terminal asks the person to log in, and the audit waits up to `manual_timeout_s` for the success check. The engine types nothing. |
| `storage-state` | Reuses a session saved earlier by `qa-audit login` (below): the browser context starts with its cookies and local storage, and **nothing is submitted** during the audit. |

Rules:

- **One attempt.** A failed login (success check not met within the timeout) stops the audit with exit 3 and is
  never retried, so a shared account is not locked.
- **The success check must mean something.** A `success_url` that already matches the page that opens **before** the
  login (e.g. `login_url` redirects to `/account/login` and `success_url` is `/account`) would call every login a
  success: it is refused before anything is typed, with the advice to use `success_selector`.
- **The login is the only form the engine submits without `--allow-submit`**, and only because it is configured.
  Logout-style links stay excluded (§5), so the crawl does not end the session.
- **Session expiry.** A page whose final URL matches `expired_url` (default: the login page itself, not a page whose
  address only ends the same way) after the login means
  the session ended: the crawl stops, the page is not audited, and the report says so.
- **Credentials.** Values are read from the environment at run time and never written anywhere: the redactor
  replaces them (username and password) in every text the engine writes — findings, evidence, page data, addresses,
  file names and logs —, also when percent-encoded or HTML-escaped. So are the `fields_env` values of listed forms
  (§18), from six characters on: a shorter one would redact ordinary text. Two exceptions, for the user name only: the
  scheme and host of an address, and the addresses the person listed (the start URL and `crawl.pages`), stay as
  written.
  Traces are refused together with `auth` (they record what is typed); screenshots and videos can show the
  logged-in user's data, as any page content can.
- **Configuration errors are exit 2 before the browser starts**: unknown method, `form` without `username_env` /
  `pass_env`, neither `success_url` nor `success_selector`, invalid regular expressions, environment variables
  not set, `auth` with `evidence.trace`.

### 20.1 Saved sessions (`storage-state`)

A login that needs a person (Active Directory, a second factor) should not be repeated before every audit. The
session is saved once and reused until it expires:

```yaml
auth:
  method: storage-state
  login_method: manual              # how `qa-audit login` creates the session: manual (default) | form
  login_url: https://staging.shop.example/login
  success_selector: "#user-menu"    # checked by `qa-audit login`; one of success_url / success_selector
  # state_file: ~/somewhere/shop.json   # default: ~/.qa-audit/sessions/<host>.json
  # username_env / pass_env: only with login_method: form
```

1. `qa-audit login <url> --config FILE` performs the `login_method` login exactly as §20 describes (one attempt,
   success check, a visible browser for `manual`), then saves the browser's storage state (cookies and local
   storage) to `state_file` and exits: nothing is audited and no output folder is created. Exit codes: `0` saved ·
   `2` configuration error · `3` login failed · `4` browser could not start.
2. An audit with `method: storage-state` starts the browser context from that file and does not log in. If the
   start URL lands on the login page (`expired_url`, default the page of `login_url`), the saved session has
   expired: exit 3 with a hint to run `qa-audit login` again. A page that lands there later stops the crawl, as in
   §20. The report notes the file's age.

The state file holds live session cookies: it is a credential.

- It is never written or read inside the output folder or inside a Git working tree (configuration error, exit 2),
  so it cannot be committed or shipped with a report. The default folder `~/.qa-audit/sessions/` gets a
  `.gitignore` containing `*`; on Linux and macOS the file is created readable by its owner only (`0600`).
- A missing file is a configuration error (exit 2) that names the `qa-audit login` command to create it.
- Every cookie value of the state (six characters or more) goes to the redactor: it is replaced by
  `«cookie:NAME»` in everything the engine writes, like the credentials of `form`.
- Traces stay refused with `auth` (§20).
- `qa-audit sessions` lists the saved sessions (host, age, size) in the default folder or `--sessions-dir`;
  `--delete HOST|all` removes them. Deleting a session does not log it out on the server.

---

## 21. Several engines in one run (compatibility)

`--browser chromium,firefox,webkit` (or `--browser all`, or `browser.engine` as a list in the configuration) runs
the same audit once per engine and compares the results. With one engine nothing changes: same folder, reports and
exit codes as before.

1. **Runs.** One complete audit per engine (discovery, modules, reports), one after the other, with the same
   configuration; each engine discovers on its own, since the pages found can differ. `delay_ms` applies between
   pages and between engines. The target receives the traffic once per engine; the report says so.
2. **Output.** One run folder, `qa-output/<date_time>/`, with one sub-folder per engine (`chromium/`, `firefox/`,
   …) holding that engine's usual reports, and the compatibility reports at its root: `compatibility.json`,
   `compatibility.md`, `compatibility.html` (the formats asked for with `--report`).
3. **What is a difference.**
   - A finding (module, check, page, element selector) present in some engines and not in others.
   - A page visited or audited in some engines and not in others, or answering a different HTTP status.

   Each difference becomes a finding `compatibility/engine-difference` with status `needs-human` and severity `info`:
   a difference is not a defect by itself (one engine can be right and the others wrong). Its evidence names the
   engines where it appears and where it does not.
4. **Not differences.** Performance findings and metrics (§17): timings differ between engines and between runs, and
   an engine may not measure a metric (`n/a`), so a threshold crossed in one engine only is noise, not
   compatibility. Notes the engine records about an engine (e.g. the Firefox `crypto.getRandomValues` substitute,
   §13). Visual baseline comparisons (`visual-diff`, `visual-size-changed`), whose baselines are already per engine
   (§19); the visual module's overflow checks are compared.
5. **Engines that cannot start, or fail with an internal error.** Recorded in the compatibility report; the other
   engines still run.
6. **Login.** `form` logs in once per engine (one attempt each): the account receives one login per engine, and the
   report says how many. `manual` is refused with several engines (exit 2), because the person would have to log in
   once per engine; the message suggests `storage-state` (§20.1), whose saved session works in every engine.
7. **Exit code.** The worst of the runs: `1` if any engine has problems at or above `--fail-on`; `3` if the target
   is unreachable (or the login fails) in every engine that started; `4` when no engine starts, or when an engine
   that started could not complete its audit (§2) and none found such problems. An engine that does not start beside
   one that completes does not change the code. A target
   unreachable in some engines only is recorded as a difference. Compatibility differences are `needs-human` and
   never change the exit code. `--cleanup` removes the whole run folder.

---

## 22. Auditing a page another tool has open (`qa-audit check`)

Some states exist only after an interaction: step 2 of a checkout, an error message, an open dialog. The engine never
clicks (§5, §6), so it cannot reach them; a Playwright test (the workspace's N2 specs, `docs/technique-browser.md`
§13) can. `qa-audit check` audits the page that test has open, in the state it is in, without touching it.

```text
qa-audit check --cdp http://127.0.0.1:9222 --page-url REGEX --label NAME
               [--checks axe|axe,keyboard,reflow] [--output DIR] [--fail-on SEVERITY]
               [--redact-env NAME ...] [--screenshots off|on-problem|all]
```

1. **Connection.** Chrome DevTools Protocol (`connect_over_cdp`) to the test's browser, which must be launched with
   `--remote-debugging-port`. Chromium and Chrome only (Firefox and WebKit have no CDP endpoint). `--cdp` must be a
   loopback address (`127.0.0.1`, `localhost`, `::1`): a debugging port gives full control of the browser.
2. **Page.** The open tab whose URL matches `--page-url` (the most recent one if several match). No tab matching is
   exit 3. The engine does not navigate, reload, click or type; when it finishes it disconnects and leaves the
   browser, its contexts and its pages as they were.
3. **Checks.** Accessibility only (§11), on the page as it is. By default only axe-core, which reads the page. The
   keyboard walk (it presses Tab, moving the focus) and the reflow check (it resizes the viewport, then restores
   it) change the state in the middle of a flow, so they run only when asked for (`--checks axe,keyboard,reflow`);
   the walk puts the focus and the scroll back at the end, but the page has seen focus and blur events in between,
   and the report notes it. Security, performance, functional and visual checks need the
   engine's own navigation (responses, timings, baselines) and are not available here.
4. **Output.** A run folder `check_<label>_<date_time>/` under `--output` (default `./qa-output`, which ignores
   itself in Git) with `check.json`, `check.md` and, per `--screenshots`, element screenshots. Findings, evidence,
   severities and the evidence rule are those of §9 and §11.
5. **Redaction.** The values of the environment variables named with `--redact-env` (e.g. the credentials the test
   typed) are replaced by `«NAME»` in everything written, as with `auth` (§20). A name that is not set in the
   environment cannot be redacted: stderr and the report's notes say which.
6. **Exit codes.** `0` ok · `1` problems at or above `--fail-on` (default `none`: a check records, the test decides)
   · `2` usage error (e.g. `--cdp` not on loopback) · `3` CDP unreachable or no tab matching · `4` the check could not
   be completed (the reason is on stderr, the details in `logs/run.log`), or axe did not run and `--fail-on` is not
   `none`.

The workspace side is a TypeScript helper, `tools/playwright/qa-audit.ts`: `await auditState(page,
"checkout-error", { failOn: "high" })` runs `qa-audit check` for the page's current URL, attaches the report to the
test's result and fails the test only when `failOn` asks for it. The Playwright configuration adds
`--remote-debugging-port=<QA_AUDIT_CDP_PORT>` to Chromium's launch arguments.
