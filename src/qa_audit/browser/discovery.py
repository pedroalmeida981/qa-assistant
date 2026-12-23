"""Same-origin discovery (docs/qa-audit.md §5).

Safety (risk 3): pages are only reached by GET navigation to <a href> targets on the start origin. The crawler
never clicks, types or submits. Trap-looking URLs (logout, delete, …) and non-HTML resources are never visited.
"""

from __future__ import annotations

import re
import time
from collections import deque
from dataclasses import asdict, dataclass, field
from urllib.parse import urljoin, urlsplit, urlunsplit

from ..core.privacy import Redactor
from . import sitemap as sitemap_mod
from .robots import Robots
from .session import origin, url_host

BUILTIN_EXCLUDE = (r"log[-_]?out|sign[-_]?out|log[-_]?off|delete|remove|destroy|unsubscribe|deactivate|cancel")
NON_HTML = re.compile(
    r"\.(pdf|zip|gz|tgz|rar|7z|tar|exe|msi|dmg|apk|jpe?g|png|gif|webp|avif|svg|ico|bmp|tiff?|mp3|mp4|m4a|avi|mov|"
    r"wmv|webm|ogg|wav|flac|docx?|xlsx?|pptx?|odt|ods|csv|xml|json|txt|rss|atom|woff2?|ttf|otf|css|js)$",
    re.IGNORECASE)

# The page can shadow what it is asked for: a form field named "action" hides form.action, an image named "title" hides
# document.title. Those are read through the prototypes; attribute values are used only when they are text.
COLLECT_JS = """() => {
  const get = (proto, name, el) => Object.getOwnPropertyDescriptor(proto, name).get.call(el);
  const all = sel => [...Document.prototype.querySelectorAll.call(document, sel)];
  const attr = (el, name) => Element.prototype.getAttribute.call(el, name);
  const text = v => typeof v === 'string' ? v : '';
  const vis = el => { const r = Element.prototype.getBoundingClientRect.call(el); const s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };
  const labelOf = el => {
    if (el.labels && el.labels.length) return el.labels[0].innerText.trim();
    return attr(el, 'aria-label') || '';
  };
  const base = get(Node.prototype, 'baseURI', document), links = [], invalidLinks = [];
  for (const a of all('a[href]')) {       // also an <a> inside an SVG, whose .href is an object
    const raw = attr(a, 'href');
    try { links.push(new URL(raw, base).href); } catch (e) { invalidLinks.push(raw.slice(0, 200)); }
  }
  return {
    title: text(get(Document.prototype, 'title', document)),
    lang: attr(get(Document.prototype, 'documentElement', document), 'lang') || '',
    links, invalidLinks: invalidLinks.slice(0, 50),
    forms: all('form').map(f => ({
      method: (attr(f, 'method') || 'get').toLowerCase(),
      action: text(get(HTMLFormElement.prototype, 'action', f)),
      fields: [...get(HTMLFormElement.prototype, 'elements', f)].filter(e => e.name || e.id).map(e => ({
        tag: e.tagName.toLowerCase(), type: e.type || '', name: e.name || e.id,
        required: !!e.required, label: labelOf(e), pattern: attr(e, 'pattern') || '',
        autocomplete: attr(e, 'autocomplete') || '' })) })),
    interactive: all('a[href], button, input:not([type=hidden]), select, textarea, [role=button], [role=link], ' +
                     '[tabindex]').filter(vis).length,
    iframes: all('iframe, frame').length,
    metaCsp: all('meta[http-equiv]')
      .filter(m => m.httpEquiv.toLowerCase() === 'content-security-policy').map(m => m.content),
    passwordFields: all('input[type=password]').length,
    insecureRefs: location.protocol !== 'https:' ? [] : [
      ...all('script[src], iframe[src], frame[src], embed[src], object[data], link[rel~=stylesheet][href]')
        .map(e => ({tag: e.tagName.toLowerCase(), url: text(e.src) || text(e.href) || text(e.data), active: true})),
      ...all('img[src], audio[src], video[src], source[src], input[type=image][src]')
        .map(e => ({tag: e.tagName.toLowerCase(), url: text(e.src), active: false})),
    ].filter(r => r.url.startsWith('http:')).slice(0, 50),
  };
}"""
TIMING_JS = "() => { const n = performance.getEntriesByType('navigation')[0]; return n ? n.toJSON() : {}; }"
# a link that answers with a file to save, or with nothing (204), never becomes a page: not a broken link
NOT_A_PAGE = "not an HTML page (a download or an empty answer)"
NO_PAGE = re.compile(r"Download is starting|ERR_ABORTED|NS_BINDING_ABORTED|Frame load interrupted|204 No Content",
                     re.IGNORECASE)


@dataclass
class PageInfo:
    url: str
    depth: int
    final_url: str = ""
    status: int | None = None
    redirects: list[str] = field(default_factory=list)
    content_type: str = ""
    title: str = ""
    lang: str = ""
    headers: dict = field(default_factory=dict)          # redacted (core/privacy.py)
    links: list[str] = field(default_factory=list)       # same-origin, normalized
    external_links: list[str] = field(default_factory=list)
    forms: list[dict] = field(default_factory=list)
    interactive_count: int = 0
    iframes: int = 0
    meta_csp: list[str] = field(default_factory=list)
    password_fields: int = 0
    insecure_refs: list[dict] = field(default_factory=list)   # http:// resources referenced by an https:// page
    tls: dict = field(default_factory=dict)                   # protocol, issuer, subjectName, validFrom, validTo
    console_errors: list[str] = field(default_factory=list)   # console.error messages
    page_errors: list[str] = field(default_factory=list)      # uncaught exceptions
    failed_requests: list[dict] = field(default_factory=list)
    timing: dict = field(default_factory=dict)
    error: str = ""
    audited: bool = False     # modules ran on it
    error_status_audited: bool = False   # a listed page answering 4xx, audited with crawl.audit_error_pages (§5)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class CrawlResult:
    pages: list[PageInfo] = field(default_factory=list)
    skipped: list[dict] = field(default_factory=list)    # {"url", "reason"}
    not_visited: int = 0                                   # left in the queue at max_pages
    robots: str = "not checked"
    sitemap: str = "off"                                   # crawl.sitemap (docs/qa-audit.md §5.1)
    session_expired: str = ""                              # URL where the logged-in session ended (§20)


class TargetUnreachable(RuntimeError):
    """The start URL could not be loaded (exit code 3)."""


def normalize(url: str) -> str:
    """One spelling per address. ValueError when it is not one (e.g. a port that is no number)."""
    p = urlsplit(url)
    scheme, host = p.scheme.lower(), url_host(p)
    port = p.port
    netloc = host + (f":{port}" if port and port != {"http": 80, "https": 443}.get(scheme) else "")
    return urlunsplit((scheme, netloc, p.path or "/", p.query, ""))


def exclusion_reason(url: str, patterns: list[re.Pattern]) -> str:
    p = urlsplit(url)
    if p.scheme not in ("http", "https"):
        return f"scheme {p.scheme}"
    target = p.path + ("?" + p.query if p.query else "")
    for pat in patterns:
        m = pat.search(target)
        if m:
            return f"excluded: matches '{m.group(0)}'"
    if NON_HTML.search(p.path):
        return "not an HTML page"
    return ""


class Crawler:
    def __init__(self, session, cfg: dict, start_url: str, on_page=None, log=None, redactor: Redactor | None = None,
                 expired: re.Pattern | None = None):
        self.s, self.cfg = session, cfg
        self.start = normalize(start_url)
        self.on_page = on_page or (lambda page, info: None)
        self.log = log or (lambda msg: None)
        self.redactor = redactor or Redactor()
        c = cfg["crawl"]
        self.patterns = [re.compile(BUILTIN_EXCLUDE, re.IGNORECASE)] + \
                        [re.compile(p, re.IGNORECASE) for p in c.get("exclude") or []]
        self.robots: Robots | None = None
        self.audited_urls: dict[str, str] = {}      # final URL -> the requested URL that audited it
        self.expired = expired                     # login page pattern: reaching it means the session ended
        self.stop = False
        self._invalid_links: list[str] = []         # of the page just visited: not addresses, so never visited
        # the pages the person listed (start URL and crawl.pages): only these may be audited despite a 4xx (§5)
        self.listed = {self.start} | {normalize(urljoin(self.start, p)) for p in c.get("pages") or []}

    # --- robots.txt ------------------------------------------------------------------------------------------
    def _load_robots(self, result: CrawlResult) -> None:
        if not self.cfg["crawl"].get("respect_robots", True):
            result.robots = "ignored (configuration)"
            return
        url = origin(self.s.target) + "/robots.txt"
        try:
            resp, final = self.s.get_on_origin(url)
            text = resp.body().decode("utf-8", "replace") if resp.status == 200 else ""
        except Exception as e:  # noqa: BLE001 - a missing robots.txt never stops the audit
            result.robots = f"unavailable ({type(e).__name__})"
            return
        if origin(final) != origin(self.s.target):
            result.robots = "none (redirected outside the target origin)"
            return
        if resp.status != 200:
            result.robots = f"none (HTTP {resp.status})"
            return
        self.robots = Robots(text)
        result.robots = "respected"

    def _disallowed(self, url: str) -> bool:
        return self.robots is not None and not self.robots.allowed(url)

    # --- sitemap (§5.1) --------------------------------------------------------------------------------------
    def _queue_sitemap(self, result: CrawlResult, queue: deque, seen: set) -> None:
        target = origin(self.s.target)
        declared = self.robots.site_maps() if self.robots is not None else []
        sitemaps = declared or [target + "/sitemap.xml"]       # made absolute, and checked, by collect

        def fetch(url):
            resp, final = self.s.get_on_origin(url)
            return resp.status, final, resp.body() if resp.status == 200 else b""

        urls, result.sitemap, skipped = sitemap_mod.collect(fetch, sitemaps, target)
        result.skipped += skipped
        for raw in urls:
            n = normalize(urljoin(self.start, raw))
            if n in seen:
                continue
            seen.add(n)
            reason = exclusion_reason(n, self.patterns)
            if not reason and origin(n) != target:
                reason = "sitemap entry outside the target origin"
            if not reason and self.expired is not None and self.expired.search(n):
                reason = "login page"
            if not reason and self._disallowed(n):
                reason = "disallowed by robots.txt"
            if reason:
                result.skipped.append({"url": n, "reason": reason})
            else:
                queue.append((n, 1))

    # --- crawl -----------------------------------------------------------------------------------------------
    def run(self) -> CrawlResult:
        c = self.cfg["crawl"]
        result = CrawlResult()
        queue: deque[tuple[str, int]] = deque([(self.start, 0)])
        seen = {self.start}
        for page_url in c.get("pages") or []:
            # explicit pages (docs/qa-audit.md §5), visited right after the start URL, in order
            n = normalize(urljoin(self.start, page_url))
            reason = exclusion_reason(n, self.patterns)   # listed or not, a logout link is never visited
            if origin(n) != origin(self.start):
                result.skipped.append({"url": n, "reason": "crawl.pages entry outside the target origin"})
            elif reason:
                result.skipped.append({"url": n, "reason": reason})
            elif n not in seen:
                seen.add(n)
                queue.append((n, 0))
        first = True
        while queue and len(result.pages) < c["max_pages"] and not self.stop:
            url, depth = queue.popleft()
            if not first and c["delay_ms"]:
                time.sleep(c["delay_ms"] / 1000)
            info = self._visit(url, depth, first)
            if first:
                first = False
                self._load_robots(result)
                if c.get("sitemap"):
                    self._queue_sitemap(result, queue, seen)
            result.pages.append(info)
            for link in self._invalid_links:
                if link not in seen:
                    seen.add(link)
                    result.skipped.append({"url": link, "reason": sitemap_mod.INVALID_URL})
            if self.stop:
                result.session_expired = info.url
                break
            if not info.audited or not c.get("follow_links", True):
                continue
            for link in info.links:
                if link in seen:
                    continue
                seen.add(link)
                reason = exclusion_reason(link, self.patterns)
                if not reason and self.expired is not None and self.expired.search(link):
                    reason = "login page"
                if not reason and self._disallowed(link):
                    reason = "disallowed by robots.txt"
                if not reason and depth + 1 > c["max_depth"]:
                    reason = "beyond max depth"
                if reason:
                    result.skipped.append({"url": link, "reason": reason})
                else:
                    queue.append((link, depth + 1))
        result.not_visited = len(queue)
        return result

    def _visit(self, url: str, depth: int, is_start: bool) -> PageInfo:
        info = PageInfo(url=url, depth=depth)
        self._invalid_links = []
        answered: list[int] = []                   # status of the navigation itself, known even when no page loads
        self.log(f"visit {url}")
        page = self.s.new_page()
        page.on("console", lambda m: info.console_errors.append(m.text[:500]) if m.type == "error" else None)
        page.on("pageerror", lambda e: info.page_errors.append(str(e)[:500]))
        page.on("requestfailed", lambda r: info.failed_requests.append(
            {"url": r.url, "error": (r.failure or "")[:200], "type": r.resource_type}))

        def on_response(r):
            if not answered and not 300 <= r.status < 400 and self._is_navigation_of(page, r):
                answered.append(r.status)
                if is_start:
                    # before its resources are requested: with --block-third-party they belong to the origin the
                    # start URL redirected to. Only this first navigation can move the target (§8)
                    self.s.retarget(r.url)
            if r.status >= 400 and r.request.resource_type != "document":
                info.failed_requests.append({"url": r.url, "status": r.status, "type": r.request.resource_type})
        page.on("response", on_response)
        try:
            try:
                ready = self._read(page, url, is_start, info, answered)
            except TargetUnreachable:
                raise
            except Exception as e:
                first = str(e).splitlines()[0] if str(e) else ""
                info.error = f"the page could not be read: {type(e).__name__}: {first}"[:300]
                self.log(f"{url}: {info.error}")
                if is_start:
                    raise TargetUnreachable(f"{url}: {info.error}") from e
                return info
            if ready:
                info.audited = True
                self.audited_urls[info.final_url] = url
                self.on_page(page, info)
            return info
        finally:
            page.close()

    def _read(self, page, url: str, is_start: bool, info: PageInfo, answered: list[int]) -> bool:
        """Load the page into info; True when it is content to audit, else info.error says why not."""
        from playwright.sync_api import Error as PWError

        try:
            resp = page.goto(url, wait_until="load")
        except PWError as e:
            info.error = str(e).splitlines()[0][:300]
            if NO_PAGE.search(info.error) and (not answered or answered[0] < 400):
                info.error, info.status = NOT_A_PAGE, answered[0] if answered else None
            if is_start:
                hint = ""
                if "NS_ERROR_FAILURE" in info.error and url.startswith("https:"):
                    hint = (" (this Firefox cannot open HTTPS here, typically Windows application control "
                            "blocking its cryptography; run 'qa-audit doctor', use --browser chromium)")
                raise TargetUnreachable(f"{url}: {info.error}{hint}") from e
            return False
        if resp is None:
            info.error = "no response"
            if is_start:
                raise TargetUnreachable(f"{url}: no response")
            return False
        try:
            page.wait_for_load_state("networkidle", timeout=5000)
        except PWError:
            pass    # long-polling pages never go idle; "load" already happened
        info.final_url = normalize(page.url)
        info.status = resp.status
        chain, r = [], resp.request.redirected_from
        while r is not None:
            chain.insert(0, r.url)
            r = r.redirected_from
        info.redirects = chain
        headers = resp.all_headers()
        # a response served from the cache can come without Content-Type (seen in CI on Linux): ask the page
        info.content_type = headers.get("content-type", "") or page.evaluate("() => document.contentType")
        info.headers = self.redactor.headers(headers)
        listed_4xx = (400 <= resp.status < 500 and self.cfg["crawl"].get("audit_error_pages")
                      and url in self.listed)
        if listed_4xx:
            # e.g. a single-page application whose server answers 404 to a deep link and renders it anyway
            info.error_status_audited = True
        if is_start:
            if resp.status >= 400 and not listed_4xx:
                raise TargetUnreachable(f"{url}: HTTP {resp.status}")
            if origin(info.final_url) != origin(self.start):
                self.log(f"start page redirected to {info.final_url}; auditing that origin")
            self.s.retarget(info.final_url)
        elif origin(info.final_url) != origin(self.s.target):
            info.error = f"redirected outside the target origin to {info.final_url}"
            return False
        elif resp.status >= 400 and not listed_4xx:
            # reported as a broken link (functional); an error page is not audited as content
            info.error = f"HTTP {resp.status}"
            return False
        if self.expired is not None and self.expired.search(info.final_url):
            # sent back to the login page: the session ended (docs/qa-audit.md §20)
            if is_start:
                raise TargetUnreachable(f"{url}: redirected to the login page right after logging in")
            info.error = "session expired: redirected to the login page"
            self.stop = True
            return False
        if info.final_url in self.audited_urls:
            # e.g. a redirect to a page already audited: every module would repeat its work on it
            info.error = f"same page as {self.audited_urls[info.final_url]}"
            return False
        if "html" not in info.content_type.lower():
            if is_start:
                raise TargetUnreachable(f"{url}: not an HTML page ({info.content_type or 'no content type'})")
            info.error = f"not an HTML page ({info.content_type or 'no content type'})"
            return False
        self._collect(page, resp, info)
        return True

    @staticmethod
    def _is_navigation_of(page, response) -> bool:
        from playwright.sync_api import Error as PWError

        try:
            return response.request.is_navigation_request() and response.request.frame == page.main_frame
        except PWError:         # the frame of an early request is not known yet
            return False

    def _collect(self, page, resp, info: PageInfo) -> None:
        """What the modules and the crawl need from the loaded page."""
        from playwright.sync_api import Error as PWError

        data = page.evaluate(COLLECT_JS)
        info.title, info.lang = data["title"], data["lang"]
        info.forms, info.interactive_count, info.iframes = data["forms"], data["interactive"], data["iframes"]
        info.meta_csp, info.password_fields = data["metaCsp"], data["passwordFields"]
        info.insecure_refs = data["insecureRefs"]
        try:
            info.tls = resp.security_details() or {}
        except PWError:
            info.tls = {}
        own = origin(self.s.target)
        links, external = [], []
        self._invalid_links = list(dict.fromkeys(data["invalidLinks"]))
        for href in data["links"]:
            if not href.lower().startswith(("http://", "https://")):
                continue
            try:
                n = normalize(href)
                (links if origin(n) == own else external).append(n)
            except ValueError:      # the browser accepts it, Python does not
                self._invalid_links.append(href[:200])
        info.links = list(dict.fromkeys(links))
        info.external_links = list(dict.fromkeys(external))
        try:
            info.timing = page.evaluate(TIMING_JS)
        except PWError:             # a page that replaced window.performance
            info.timing = {}
