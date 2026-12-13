"""Web plugin: search the web and read pages.

Protocol: one JSON request line on stdin, one JSON reply line on stdout.
Logs go to stderr. Standard library only.
"""
import html
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
TIMEOUT = 8          # seconds per HTTP request
MAX_BYTES = 2_000_000  # never read more than this from a page
OUTPUT_LIMIT = 3800  # core cuts output at 4000 chars


def log(*a):
    print("[web]", *a, file=sys.stderr, flush=True)


def strip_tags(s):
    s = re.sub(r"<[^>]+>", "", s or "")
    return re.sub(r"\s+", " ", html.unescape(s)).strip()


def http_get(url, data=None, headers=None):
    h = {"User-Agent": UA, "Accept-Language": "en-US,en;q=0.8"}
    h.update(headers or {})
    req = urllib.request.Request(url, data=data, headers=h)
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        raw = r.read(MAX_BYTES)
        ctype = r.headers.get("Content-Type", "")
        charset = r.headers.get_content_charset() or "utf-8"
        final_url = r.geturl()
    try:
        text = raw.decode(charset, "replace")
    except LookupError:
        text = raw.decode("utf-8", "replace")
    return text, ctype, final_url


def unwrap_ddg(href):
    """DuckDuckGo wraps links as //duckduckgo.com/l/?uddg=<real url>."""
    href = html.unescape(href)
    q = urllib.parse.parse_qs(urllib.parse.urlparse(href).query)
    url = q.get("uddg", [href])[0]
    if url.startswith("//"):
        url = "https:" + url
    return url


def is_ad(url):
    return "duckduckgo.com/y.js" in url or "ad_domain=" in url or "/aclick" in url


# ---------- search backends ----------

def ddg_html(query, n):
    data = urllib.parse.urlencode({"q": query}).encode()
    page, _, _ = http_get("https://html.duckduckgo.com/html/", data=data)
    links = re.findall(r'<a[^>]*class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', page, re.S)
    snippets = re.findall(r'class="result__snippet"[^>]*>(.*?)</a>', page, re.S)
    out = []
    for i, (href, title) in enumerate(links):
        url = unwrap_ddg(href)
        if is_ad(url):
            continue
        out.append({"title": strip_tags(title),
                    "snippet": strip_tags(snippets[i]) if i < len(snippets) else "",
                    "url": url})
        if len(out) >= n:
            break
    return out


def ddg_lite(query, n):
    data = urllib.parse.urlencode({"q": query}).encode()
    page, _, _ = http_get("https://lite.duckduckgo.com/lite/", data=data)
    # Each result: <a ... class='result-link' href="...">title</a> ... <td class='result-snippet'>...</td>
    links = re.findall(r'<a[^>]*href=["\']([^"\']+)["\'][^>]*class=["\']result-link["\'][^>]*>(.*?)</a>'
                       r'|<a[^>]*class=["\']result-link["\'][^>]*href=["\']([^"\']+)["\'][^>]*>(.*?)</a>',
                       page, re.S)
    snippets = re.findall(r'<td[^>]*class=["\']result-snippet["\'][^>]*>(.*?)</td>', page, re.S)
    out = []
    for i, m in enumerate(links):
        href, title = (m[0], m[1]) if m[0] else (m[2], m[3])
        url = unwrap_ddg(href)
        if is_ad(url):
            continue
        out.append({"title": strip_tags(title),
                    "snippet": strip_tags(snippets[i]) if i < len(snippets) else "",
                    "url": url})
        if len(out) >= n:
            break
    return out


def brave(query, n, key):
    url = "https://api.search.brave.com/res/v1/web/search?" + urllib.parse.urlencode({"q": query, "count": n})
    body, _, _ = http_get(url, headers={"Accept": "application/json", "X-Subscription-Token": key})
    data = json.loads(body)
    return [{"title": strip_tags(x.get("title", "")),
             "snippet": strip_tags(x.get("description", "")),
             "url": x.get("url", "")}
            for x in data.get("web", {}).get("results", [])[:n]]


def search(args):
    query = str(args.get("query") or "").strip()
    if not query:
        raise ValueError("query is required")
    try:
        n = int(args.get("max_results") or 5)
    except (TypeError, ValueError):
        n = 5
    n = max(1, min(8, n))

    key = os.environ.get("BRAVE_API_KEY", "").strip()
    results, errors = [], []
    backends = [("brave", lambda: brave(query, n, key))] if key else []
    backends += [("duckduckgo", lambda: ddg_html(query, n)),
                 ("duckduckgo-lite", lambda: ddg_lite(query, n))]
    for name, fn in backends:
        try:
            results = fn()
            log(f"{name}: {len(results)} results")
            if results:
                break
        except Exception as e:  # try the next backend
            log(f"{name} failed: {e}")
            errors.append(f"{name}: {e}")
    if not results:
        if errors and len(errors) == len(backends):
            raise RuntimeError("search failed (" + "; ".join(errors) + ")")
        return "No results found."

    lines = []
    for i, r in enumerate(results):
        snippet = r["snippet"]
        if len(snippet) > 220:
            snippet = snippet[:217].rstrip() + "..."
        lines.append(f"{i + 1}. {r['title']}\n   {snippet}\n   {r['url']}")
    return "\n".join(lines)[:OUTPUT_LIMIT]


# ---------- page reading ----------

def html_to_text(page):
    page = re.sub(r"(?is)<!--.*?-->", " ", page)
    page = re.sub(r"(?is)<(script|style|noscript|svg|template|iframe|head)\b.*?</\1\s*>", " ", page)
    page = re.sub(r"(?is)<(nav|footer)\b.*?</\1\s*>", " ", page)
    page = re.sub(r"(?i)<(br|/p|/div|/li|/h[1-6]|/tr|/section|/article)\b[^>]*>", "\n", page)
    page = re.sub(r"<[^>]+>", " ", page)
    page = html.unescape(page)
    page = re.sub(r"[ \t\r\f\v ]+", " ", page)
    page = re.sub(r" *\n[ \n]*", "\n", page)
    return page.strip()


def read_page(args):
    url = str(args.get("url") or "").strip()
    if not url:
        raise ValueError("url is required")
    if urllib.parse.urlparse(url).scheme.lower() not in ("http", "https"):
        raise ValueError("only http:// and https:// URLs are allowed")
    try:
        max_chars = int(args.get("max_chars") or 3000)
    except (TypeError, ValueError):
        max_chars = 3000
    max_chars = max(200, min(OUTPUT_LIMIT, max_chars))

    try:
        body, ctype, final_url = http_get(url, headers={"Accept": "text/html,text/plain;q=0.9,*/*;q=0.5"})
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP {e.code} {e.reason} for {url}")
    ctype = ctype.lower()
    if "html" in ctype or (not ctype and "<html" in body[:2000].lower()):
        m = re.search(r"(?is)<title[^>]*>(.*?)</title>", body)
        title = strip_tags(m.group(1)) if m else ""
        text = html_to_text(body)
        if title and not text.startswith(title):
            text = title + "\n" + text
    elif ctype.startswith("text/") or "json" in ctype or "xml" in ctype:
        text = re.sub(r"[ \t]+", " ", body).strip()
    else:
        raise ValueError(f"unsupported content type: {ctype or 'unknown'}")
    if not text:
        return f"(no readable text at {final_url})"
    if len(text) > max_chars:
        text = text[:max_chars].rstrip() + " ..."
    return text


TOOLS = {"search": search, "read_page": read_page}


def main():
    raw = sys.stdin.buffer.readline().decode("utf-8", "replace").strip()
    req_id = None
    try:
        try:
            req = json.loads(raw) if raw else None
        except json.JSONDecodeError as e:
            raise ValueError(f"bad JSON request: {e.msg}")
        if not isinstance(req, dict):
            raise ValueError("request must be a JSON object like {\"id\":1,\"tool\":\"search\",\"args\":{...}}")
        req_id = req.get("id")
        tool = req.get("tool")
        if tool not in TOOLS:
            raise ValueError(f"unknown tool {tool!r} (available: {', '.join(TOOLS)})")
        args = req.get("args") or {}
        if not isinstance(args, dict):
            raise ValueError("args must be a JSON object")
        reply = {"id": req_id, "ok": True, "output": TOOLS[tool](args)}
    except Exception as e:  # report every failure to the assistant
        log(f"error: {type(e).__name__}: {e}")
        msg = str(e) if isinstance(e, (ValueError, RuntimeError)) else f"{type(e).__name__}: {e}"
        reply = {"id": req_id, "ok": False, "error": msg}
    sys.stdout.write(json.dumps(reply) + "\n")
    sys.stdout.flush()


if __name__ == "__main__":
    main()
