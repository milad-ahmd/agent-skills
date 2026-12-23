#!/usr/bin/env python3
"""Weigh one public web page (or a DevTools HAR export): bytes, requests, third parties, the fixes. Stdlib only.

Usage: page_weight.py URL | --from-har FILE [--max-requests N] [--max-mb N] [--json | --md]
                      [--svg card.svg [--square] [--theme dark|light] [--no-credit] [--hide-domain]]

What it sends: one GET for the URL (redirects followed by urllib) and one GET per asset the HTML references
directly: scripts, stylesheets, <img> src or the largest srcset candidate, preload/modulepreload links, then
@import stylesheets and @font-face fonts (Latin subsets only) from that CSS. Iframes are listed, never fetched.
No crawling, no links followed, no JS run. At most --max-requests requests (default 150) and --max-mb
downloaded bytes (default 25); a User-Agent naming this tool and a 15 s timeout on each. It asks for
gzip/deflate (not br, which the stdlib cannot decode) so it can compare compressed and raw sizes. Images and
fonts with a Content-Length are counted from the header and their bodies are not downloaded.

Exit codes: 0 report written · 1 the SVG could not be written · 2 invalid URL or HAR, or the page could not
be fetched.
"""
from __future__ import annotations

import argparse
import base64
import http.client
import json
import os
import re
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
import zlib
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from xml.sax.saxutils import escape

TOOL = "page-weight-roast"
UA = "Mozilla/5.0 (compatible; %s/1.0; +https://github.com/milad-ahmd/agent-skills)" % TOOL
TIMEOUT = 15
MAX_REQUESTS = 150
MAX_MB = 25
WORKERS = 6
# Browser-like Accept per asset type, so CDNs that negotiate WebP/AVIF answer as they would to a browser.
ACCEPT = {"html": "text/html,application/xhtml+xml,*/*;q=0.8", "css": "text/css,*/*;q=0.1",
          "img": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8"}
INFLATE_CAP = 50 * 1024 * 1024   # never inflate one response past this (decompression bombs)
HERE = os.path.dirname(os.path.abspath(__file__))

# HTTP Archive Web Almanac 2025, Page Weight chapter (July 2025 crawl): median home page.
# The chapter writes 2,862 KB as 2.86 MB, so sizes here are decimal (1 KB = 1,000 bytes).
MEDIAN = {"source": "HTTP Archive Web Almanac 2025", "desktop_bytes": 2862000, "mobile_bytes": 2559000,
          "desktop_requests": 80, "mobile_requests": 75}

# Heuristic score (documented in SKILL.md): start at 100, subtract capped penalties.
SCORING = {
    "weight": (20, 40),        # 20 points per median-multiple above 0.5x the median weight, at most 40
    "requests": (10, 15),      # 10 points per median-multiple above 0.5x the median request count, at most 15
    "third_party": (2, 20),    # 2 per third-party domain beyond the first 2, at most 20
    "render_blocking": (3, 12),  # 3 per render-blocking <head> script, at most 12
    "uncompressed": (2, 8),    # 2 per first-party text asset sent without compression, at most 8
    "savable": (1, 5),         # 1 per 100 KB of estimated savings from images/minify, at most 5
}
VERDICTS = [(90, "Featherweight. Suspiciously fast."), (75, "Lean, with a snack habit."),
            (55, "Heavier than it needs to be."), (35, "This page needs a gym membership."),
            (0, "This page has its own gravity.")]
# Savings estimates (heuristic; sources in references/sources.md).
SAVE = {"gzip": 0.70, "webp": 0.30, "minify": 0.20}
TEXT_KINDS = {"html", "css", "js"}
TEXT_CT = re.compile(r"text/|javascript|json|xml|svg", re.I)
LEGACY_IMG = re.compile(r"image/(jpeg|jpg|png|gif|bmp)|\.(jpe?g|png|gif|bmp)$", re.I)
TWO_PART_SUFFIXES = {"co.uk", "org.uk", "ac.uk", "gov.uk", "com.au", "net.au", "org.au", "co.nz", "co.jp",
                     "co.in", "com.br", "com.mx", "co.za", "com.tr", "com.cn", "co.kr",
                     "github.io", "vercel.app", "netlify.app", "pages.dev", "herokuapp.com", "web.app"}
CATEGORY_LABEL = {"analytics": "analytics", "ads": "ads", "tag-manager": "tag managers", "chat": "chat widgets",
                  "ab-testing": "A/B testing", "session-replay": "session replay", "social": "social embeds",
                  "fonts-cdn": "fonts/CDN", "consent": "consent banners", "other": "other / unclassified"}
BLIND_SPOTS = [
    "A static fetch runs no JavaScript: anything a script injects (most trackers, SPA chunks, lazy images) is "
    "missed. Export a HAR from DevTools and use --from-har for the real total.",
    "CSS background images and video are not fetched. @font-face fonts are fetched only when their family "
    "appears in a CSS rule without a lang selector; fonts used only from JS-injected styles are missed.",
    "Sizes are response bodies only (no headers, no TLS); br responses are not requested, so real transfer on a "
    "Brotli-serving site is a little smaller.",
    "srcset counts the largest candidate (a high-density desktop worst case); a phone downloads less.",
    "One fetch from one place with a tool User-Agent: servers may send different pages to browsers, mobile, "
    "or other countries.",
]


class Unreachable(Exception):
    pass


# ---------------------------------------------------------------- pure helpers (unit-tested)

def load_categories(path=os.path.join(HERE, "third_parties.tsv")):
    rows = {}
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            if line.strip() and not line.startswith("#"):
                domain, cat, name = line.rstrip("\n").split("\t")
                rows[domain.lower()] = (cat, name)
    return rows


CATEGORIES = load_categories()


def site_of(host):
    """Registrable domain, heuristically: the last two labels, three under a known two-part suffix."""
    host = (host or "").lower().strip(".")
    if re.fullmatch(r"[\d.]+|\[.*\]", host):
        return host
    parts = host.split(".")
    n = 3 if ".".join(parts[-2:]) in TWO_PART_SUFFIXES else 2
    return ".".join(parts[-n:])


def same_owner(site, page_site):
    """Heuristic own-CDN check: stripecdn.com belongs to stripe.com (page name of 4+ letters inside the site)."""
    name = page_site.split(".")[0]
    return site == page_site or (len(name) >= 4 and name in site.split(".")[0])


def is_third(host, page_site):
    """Another registrable domain. The own-CDN rule applies only to hosts the category map doesn't know,
    so a page on shop.com still counts Shopify as a third party."""
    site = site_of(host)
    if site == page_site:
        return False
    return classify(host)[0] != "other" or not same_owner(site, page_site)


def classify(host):
    """(category, name) from the longest matching domain in the map, else ("other", site)."""
    host = (host or "").lower()
    best = None
    for domain, val in CATEGORIES.items():
        if (host == domain or host.endswith("." + domain)) and (best is None or len(domain) > len(best[0])):
            best = (domain, val)
    return best[1] if best else ("other", site_of(host))


def kind_of(content_type, url, hint=""):
    ct = (content_type or "").split(";")[0].strip().lower()
    if "javascript" in ct or "ecmascript" in ct:
        return "js"
    if ct == "text/css":
        return "css"
    if ct.startswith("image/"):
        return "img"
    if ct.startswith("font/") or "font" in ct:
        return "font"
    if ct in ("text/html", "application/xhtml+xml"):
        return "html"
    ext = os.path.splitext(urllib.parse.urlsplit(url).path)[1].lower()
    for k, exts in (("js", ".js .mjs"), ("css", ".css"), ("img", ".png .jpg .jpeg .gif .webp .avif .svg .ico .bmp"),
                    ("font", ".woff2 .woff .ttf .otf .eot")):
        if ext and ext in exts.split():
            return k
    return hint if hint in ("js", "css", "img", "font", "html") else "other"


def largest_candidate(srcset):
    """URL of the largest srcset candidate: by width descriptor, else density, else the first."""
    best, best_key = None, None
    # split on ", " or on a comma right after a descriptor; commas inside URLs (Cloudinary, cdn-cgi) survive
    for cand in re.split(r",\s+|(?<=\d[wx]),", srcset.strip()):
        bits = cand.strip().split()
        if not bits:
            continue
        d = bits[1].lower() if len(bits) > 1 else "1x"
        try:
            key = (1, float(d[:-1])) if d.endswith("w") else (0, float(d[:-1]) if d.endswith("x") else 1.0)
        except ValueError:
            key = (0, 1.0)
        if best_key is None or key > best_key:
            best, best_key = bits[0].rstrip(","), key
    return best


class PageParser(HTMLParser):
    """Collects the assets an HTML page references directly, plus the facts the heuristics need."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.in_head, self.base = True, None
        self.scripts, self.styles, self.preloads, self.imgs, self.iframes = [], [], [], [], []
        self.inline_script_bytes = 0
        self.inline_css, self.style_attrs = [], []
        self._picture, self._pic_src, self._in_script, self._in_style, self._noscript = False, None, False, False, 0

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        if a.get("style"):
            self.style_attrs.append(a["style"])
        if tag == "body" or (self.in_head and tag in ("div", "main", "header", "section", "h1", "p", "img")):
            self.in_head = False
        if tag == "base" and a.get("href") and self.base is None:
            self.base = a["href"]
        elif tag == "script":
            self._in_script = not a.get("src")
            if a.get("src"):
                self.scripts.append({"src": a["src"], "async": "async" in a, "defer": "defer" in a,
                                     "module": a.get("type", "").lower() == "module", "in_head": self.in_head})
        elif tag == "link":
            rel = a.get("rel", "").lower().split()
            if "stylesheet" in rel and a.get("href") and "alternate" not in rel:
                self.styles.append({"href": a["href"], "in_head": self.in_head, "media": a.get("media", "")})
            elif ("preload" in rel or "modulepreload" in rel) and a.get("href"):
                self.preloads.append({"href": a["href"], "as": "js" if "modulepreload" in rel else
                                      {"script": "js", "style": "css", "image": "img", "font": "font"}.get(
                                          a.get("as", "").lower(), "other"),
                                      "srcset": a.get("imagesrcset", "")})
        elif tag == "picture":
            self._picture, self._pic_src = True, None
        elif tag == "source" and self._picture and a.get("srcset") and self._pic_src is None:
            self._pic_src = largest_candidate(a["srcset"])
        elif tag == "noscript":
            self._noscript += 1
        elif tag == "style":
            self._in_style = True
        elif tag == "img" and not self._noscript:  # a JS-enabled browser never loads <noscript> images
            src = (self._pic_src if self._picture and self._pic_src else None) or \
                (largest_candidate(a["srcset"]) if a.get("srcset") else None) or a.get("src") or a.get("data-src")
            self.imgs.append({"src": src or "", "width": "width" in a, "height": "height" in a,
                              "lazy": a.get("loading", "").lower() == "lazy", "index": len(self.imgs)})
        elif tag == "iframe" and a.get("src"):
            self.iframes.append(a["src"])

    def handle_endtag(self, tag):
        if tag == "head":
            self.in_head = False
        elif tag == "picture":
            self._picture = False
        elif tag == "script":
            self._in_script = False
        elif tag == "style":
            self._in_style = False
        elif tag == "noscript":
            self._noscript = max(0, self._noscript - 1)

    def handle_data(self, data):
        if self._in_style:
            self.inline_css.append(data)
        if self._in_script:
            self.inline_script_bytes += len(data.encode("utf-8", "replace"))


def parse_html(html):
    p = PageParser()
    try:
        p.feed(html)
        p.close()
    except Exception:  # malformed markup: keep whatever was collected
        pass
    return p


def _covers_latin(unicode_range):
    for part in unicode_range.split(","):
        m = re.match(r"\s*U\+([0-9A-F?]+)(?:-([0-9A-F]+))?", part.strip(), re.I)
        if not m:
            continue
        lo = int(m.group(1).replace("?", "0"), 16)
        hi = int(m.group(2), 16) if m.group(2) else int(m.group(1).replace("?", "F"), 16)
        if lo <= 0x61 <= hi:
            return True
    return False


def css_refs(css):
    """(imports, fonts) referenced by a stylesheet. Fonts: one (family, URL) per @font-face (woff2 preferred),
    skipping faces whose unicode-range leaves out basic Latin, which a Latin page would not download."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    imports = re.findall(r"""@import\s+(?:url\(\s*)?["']?([^"')\s;]+)""", css, re.I)
    fonts = []
    for block in re.findall(r"@font-face\s*\{([^}]*)\}", css, re.I):
        ur = re.search(r"unicode-range\s*:\s*([^;]+)", block, re.I)
        if ur and not _covers_latin(ur.group(1)):
            continue
        urls = re.findall(r"""url\(\s*["']?([^"')]+)["']?\s*\)(?:\s*format\(\s*["']?([\w-]+))?""", block, re.I)
        urls = [(u, f) for u, f in urls if not u.startswith("data:")]
        fam = re.search(r"font-family\s*:\s*([^;]+)", block, re.I)
        if urls:
            fonts.append((fam.group(1).strip().strip("'\"").lower() if fam else "",
                          next((u for u, f in urls if f.lower() == "woff2" or u.lower().endswith(".woff2")), urls[0][0])))
    return imports, fonts


def used_families(css_texts):
    """Lower-cased text of every CSS rule a browser could apply on this page: @font-face blocks and rules
    with a lang selector (html[lang=ja], :lang(ko)) left out. A face whose family is absent is never used."""
    out = []
    for css in css_texts:
        css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
        css = re.sub(r"@font-face\s*\{[^}]*\}", "", css, flags=re.I)
        for sel, body in re.findall(r"([^{}]*)\{([^{}]*)\}", css):
            if "lang" not in sel.lower():
                out.append(body.lower())
    return "\n".join(out)


def looks_unminified(text):
    """Heuristic: 2 KB+, 40+ short lines, 18%+ whitespace, and indentation or comments on many lines.
    Minified files sit near 1-5% whitespace; bundler output with module line breaks sits near 14%."""
    if len(text) < 2048:
        return False
    lines = text.count("\n") + 1
    if lines < 40 or len(text) / lines > 120 or len(re.findall(r"\s", text)) / len(text) < 0.18:
        return False
    indented = len(re.findall(r"\n[ \t]{2,}\S", text))
    comments = len(re.findall(r"/\*|^\s*//", text, re.M))
    return indented / lines > 0.3 or comments > 10


def inflate(body, encoding):
    """Raw (decoded) bytes for gzip/deflate bodies; None when the encoding can't be decoded here."""
    enc = (encoding or "").lower().strip()
    if not enc or enc == "identity":
        return body
    if enc not in ("gzip", "x-gzip", "deflate"):
        return None
    for wbits in (47, -15):  # 47: auto-detect gzip or zlib header; -15: raw deflate
        try:
            d = zlib.decompressobj(wbits)
            return d.decompress(body, INFLATE_CAP)
        except zlib.error:
            continue
    return None


def resolve(base, ref):
    ref = (ref or "").strip()
    if not ref or ref.startswith(("data:", "blob:", "javascript:", "about:", "#", "mailto:")):
        return None
    u = urllib.parse.urlsplit(urllib.parse.quote(urllib.parse.urljoin(base, ref), safe=":/?#[]@!$&'()*+,;=%~"))
    if u.scheme not in ("http", "https"):
        return None
    out = []  # remove dot segments like a browser does, even in absolute URLs (urljoin leaves /./ there)
    for seg in u.path.split("/"):
        if seg == "..":
            if len(out) > 1:
                out.pop()
        elif seg != ".":
            out.append(seg)
    path = "/".join(out) + ("/" if u.path.endswith(("/.", "/..")) else "")
    return urllib.parse.urlunsplit((u.scheme, u.netloc, path or "/", u.query, ""))


def validate(url):
    u = urllib.parse.urlsplit(url or "")
    if u.scheme not in ("http", "https") or not u.hostname:
        raise ValueError("expected an http(s) URL, got %r" % url)
    return url


# ---------------------------------------------------------------- fetching (fetch mode only)

class Fetcher:
    """Every request goes through get(), which enforces the request and byte budgets."""

    def __init__(self, max_requests=MAX_REQUESTS, max_bytes=MAX_MB * 1000000, timeout=TIMEOUT):
        self.max, self.max_bytes, self.timeout = max_requests, max_bytes, timeout
        self.count, self.downloaded, self.lock = 0, 0, threading.Lock()
        self.opener = urllib.request.build_opener()

    def get(self, url, want_body=True, hint=""):
        with self.lock:
            if self.count >= self.max or self.downloaded >= self.max_bytes:
                return None  # budget used up: caller records it as skipped
            self.count += 1
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": ACCEPT.get(hint, "*/*"),
                                                   "Accept-Encoding": "gzip, deflate"})
        try:
            resp = self.opener.open(req, timeout=self.timeout)
        except urllib.error.HTTPError as e:
            resp = e
        except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as e:
            return {"url": url, "error": str(getattr(e, "reason", e))[:200], "hint": hint}
        try:
            return self._read(resp, url, want_body, hint)
        except (http.client.HTTPException, OSError, ValueError) as e:  # timeout or reset mid-body
            return {"url": url, "error": "read failed: %s" % str(e)[:180], "hint": hint}
        finally:
            resp.close()

    def _read(self, resp, url, want_body, hint):
        h = resp.headers
        enc = (h.get("Content-Encoding") or "").lower()
        cl = h.get("Content-Length", "")
        body, truncated = b"", False
        if not want_body and cl.isdigit():
            transfer = int(cl)
        else:
            chunks = []
            while True:
                with self.lock:
                    room = self.max_bytes - self.downloaded
                if room <= 0:
                    truncated = True
                    break
                chunk = resp.read(min(65536, room))
                if not chunk:
                    break
                chunks.append(chunk)
                with self.lock:
                    self.downloaded += len(chunk)
            body = b"".join(chunks)
            transfer = len(body)
            if cl.isdigit() and not truncated and transfer < int(cl):
                raise ValueError("body ended at %d of %s bytes" % (transfer, cl))
        raw_body = inflate(body, enc) if body else None
        raw = len(raw_body) if raw_body is not None else (transfer if not enc else None)
        return {"url": url, "final_url": resp.geturl(), "status": getattr(resp, "status", None) or resp.getcode(),
                "content_type": h.get("Content-Type", ""), "encoding": enc, "transfer": transfer, "raw": raw,
                "body": raw_body if raw_body is not None else b"", "truncated": truncated, "hint": hint}


def decode(b):
    return b.decode("utf-8", "replace") if b else ""


def crawl(url, max_requests=MAX_REQUESTS, max_mb=MAX_MB, timeout=TIMEOUT):
    """Fetch the page and its directly referenced assets. Returns (assets, page_info)."""
    validate(url)
    f = Fetcher(max_requests, int(max_mb * 1000000), timeout)
    doc = f.get(url, True, "html")
    if not doc or doc.get("error"):
        raise Unreachable("could not fetch %s: %s" % (url, (doc or {}).get("error", "budget")))
    if doc["status"] >= 400:
        raise Unreachable("%s answered HTTP %s" % (url, doc["status"]))
    html = decode(doc["body"])
    p = parse_html(html)
    base = resolve(doc["final_url"], p.base) or doc["final_url"]
    queue = []
    for s in p.scripts:
        queue.append((resolve(base, s["src"]), "js"))
    for s in p.styles:
        queue.append((resolve(base, s["href"]), "css"))
    for pl in p.preloads:
        queue.append((resolve(base, largest_candidate(pl["srcset"]) if pl["srcset"] else pl["href"]), pl["as"]))
    for im in p.imgs:
        queue.append((resolve(base, im["src"]), "img"))
    css_texts = ["\n".join(p.inline_css), "x{%s}" % ";".join(p.style_attrs)]
    imports, faces = css_refs(css_texts[0])  # inline <style>: next/font, inlined critical CSS
    queue += [(resolve(base, i), "css") for i in imports]
    faces = [(fam, resolve(base, x)) for fam, x in faces]
    seen, assets, skipped = {url, doc["final_url"]}, [dict(doc, hint="html")], []
    unused_fonts, fonts_done = 0, False
    with ThreadPoolExecutor(WORKERS) as pool:
        for rnd in range(4):  # html refs, CSS @imports (two levels), then the fonts the CSS actually uses
            if rnd == 3 or not any(u and u not in seen for u, _ in queue):
                if fonts_done:
                    break
                fonts_done = True
                used = used_families(css_texts)
                queue = [(u, "font") for fam, u in faces if not fam or fam in used]
                unused_fonts = len({u for fam, u in faces if fam and fam not in used})
                faces = []
            todo = []
            for u, hint in queue:
                if u and u not in seen:
                    seen.add(u)
                    todo.append((u, hint))
            if not todo:
                break
            results = list(pool.map(lambda t: f.get(t[0], t[1] not in ("img", "font"), t[1]), todo))
            queue = []
            for (u, hint), r in zip(todo, results):
                if r is None:
                    skipped.append(u)
                    continue
                assets.append(r)
                if not r.get("error") and kind_of(r["content_type"], u, hint) == "css":
                    css_texts.append(decode(r["body"]))
                    imports, found = css_refs(css_texts[-1])
                    queue += [(resolve(r["final_url"], i), "css") for i in imports]
                    faces += [(fam, resolve(r["final_url"], x)) for fam, x in found]
    info = {"url": url, "final_url": doc["final_url"], "html": html, "parser": p, "base": base,
            "skipped": skipped, "unused_fonts": unused_fonts, "requests": f.count, "downloaded": f.downloaded,
            "budget": {"max_requests": max_requests, "max_mb": max_mb}, "mode": "fetch"}
    return assets, info


# ---------------------------------------------------------------- HAR mode

def from_har(path):
    try:
        with open(path, encoding="utf-8-sig") as fh:
            log = json.load(fh)["log"]
        entries = log["entries"]
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise ValueError("not a readable HAR file: %s" % e)
    assets, html, page_url = [], "", None
    for e in entries:
        req, resp = e.get("request", {}), e.get("response", {})
        u = req.get("url", "")
        if not u.startswith(("http://", "https://")):
            continue
        content = resp.get("content", {}) or {}
        headers = {h.get("name", "").lower(): h.get("value", "") for h in resp.get("headers", [])}
        raw = content.get("size") if isinstance(content.get("size"), int) and content.get("size") >= 0 else None
        transfer = resp.get("_transferSize")
        if not isinstance(transfer, int) or transfer < 0:
            transfer = resp.get("bodySize") if isinstance(resp.get("bodySize"), int) and resp.get("bodySize") >= 0 else (raw or 0)
        text = content.get("text") or ""
        body = b""
        if text:
            try:
                body = base64.b64decode(text) if content.get("encoding") == "base64" else text.encode("utf-8")
            except ValueError:
                body = b""
        ct = content.get("mimeType") or headers.get("content-type", "")
        a = {"url": u, "final_url": u, "status": resp.get("status"), "content_type": ct,
             "encoding": headers.get("content-encoding", "").lower(), "transfer": transfer, "raw": raw,
             "body": body, "truncated": False, "hint": ""}
        if resp.get("status") == 0 and not transfer:
            a["error"] = "blocked or failed in the browser"
        if page_url is None and kind_of(ct, u) == "html" and 200 <= (resp.get("status") or 0) < 300:
            page_url, html = u, decode(body)
        assets.append(a)
    if not assets:
        raise ValueError("HAR has no http(s) entries")
    page_url = page_url or assets[0]["url"]
    p = parse_html(html)
    info = {"url": page_url, "final_url": page_url, "html": html, "parser": p, "base": page_url, "skipped": [],
            "requests": len(assets), "downloaded": None, "budget": None, "mode": "har"}
    return assets, info


# ---------------------------------------------------------------- analysis (unit-tested)

def fmt_bytes(n):
    if n is None:
        return "?"
    if n >= 1000000:
        return ("%.2f MB" if n < 10000000 else "%.1f MB") % (n / 1000000.0)
    if n >= 1000:
        return "%d KB" % round(n / 1000.0)
    return "%d B" % n


def req_label(d):
    return "%d%s" % (d["requests"], "+" if d["skipped"] else "")


def times(m):
    return "<0.1x" if m < 0.1 else "%.1fx" % m


def score_of(d):
    pen = {}
    per, cap = SCORING["weight"]
    pen["weight"] = min(cap, max(0.0, (d["transfer_bytes"] / MEDIAN["desktop_bytes"] - 0.5) * per))
    per, cap = SCORING["requests"]
    pen["requests"] = min(cap, max(0.0, (d["requests"] / MEDIAN["desktop_requests"] - 0.5) * per))
    per, cap = SCORING["third_party"]
    pen["third_party"] = min(cap, max(0, d["third_party_domains"] - 2) * per)
    per, cap = SCORING["render_blocking"]
    pen["render_blocking"] = min(cap, len(d["render_blocking"]) * per)
    per, cap = SCORING["uncompressed"]
    pen["uncompressed"] = min(cap, len(d["uncompressed"]) * per)
    per, cap = SCORING["savable"]
    savable = sum(x["saves_bytes"] or 0 for x in d["fixes"] if x["id"] in ("modern-images", "minify"))
    pen["savable"] = min(cap, (savable // 100000) * per)
    pen = {k: round(v, 1) for k, v in pen.items()}
    return max(0, min(100, int(round(100 - sum(pen.values()))))), pen


def analyze(assets, info):
    page_host = urllib.parse.urlsplit(info["final_url"]).hostname or ""
    page_site = site_of(page_host)
    p = info["parser"]
    rows = []
    for a in assets:
        host = urllib.parse.urlsplit(a["url"]).hostname or ""
        k = "html" if a.get("hint") == "html" else kind_of(a.get("content_type"), a["url"], a.get("hint", ""))
        rows.append(dict(a, kind=k, host=host, third=is_third(host, page_site)))
    ok = [r for r in rows if not r.get("error")]
    total = sum(r["transfer"] or 0 for r in ok)
    raw_total = sum(r["raw"] or 0 for r in ok if r["raw"] is not None)
    by_type = {}
    for r in ok:
        t = by_type.setdefault(r["kind"], {"requests": 0, "transfer": 0, "raw": 0})
        t["requests"] += 1
        t["transfer"] += r["transfer"] or 0
        t["raw"] += r["raw"] or 0
    heaviest = [{"url": r["url"], "kind": r["kind"], "transfer": r["transfer"], "third_party": r["third"]}
                for r in sorted(ok, key=lambda r: -(r["transfer"] or 0))[:10]]
    tp = {}
    for r in rows:
        if r["third"]:
            cat, name = classify(r["host"])
            dom = tp.setdefault(cat, {}).setdefault(site_of(r["host"]), {"domain": site_of(r["host"]), "name": name,
                                                                         "requests": 0, "transfer": 0})
            dom["requests"] += 1
            dom["transfer"] += r["transfer"] or 0
    third_parties = {cat: sorted(v.values(), key=lambda x: -x["transfer"]) for cat, v in sorted(tp.items())}
    tp_domains = sum(len(v) for v in third_parties.values())
    tp_bytes = sum(r["transfer"] or 0 for r in ok if r["third"])
    for src in p.iframes:  # iframes are listed, never fetched; their domains still count
        u = resolve(info["base"], src)
        if u:
            h = urllib.parse.urlsplit(u).hostname or ""
            if is_third(h, page_site):
                cat, name = classify(h)
                lst = third_parties.setdefault(cat, [])
                if not any(x["domain"] == site_of(h) for x in lst):
                    lst.append({"domain": site_of(h), "name": name, "requests": 0, "transfer": 0, "iframe": True})
                    tp_domains += 1
    render_blocking = [resolve(info["base"], s["src"]) or s["src"] for s in p.scripts
                       if s["in_head"] and not (s["async"] or s["defer"] or s["module"])]
    blocking_css = sum(1 for s in p.styles if s["in_head"] and s["media"].lower() not in ("print",))
    no_dims = [im["src"] for im in p.imgs if im["src"] and not (im["width"] and im["height"])]
    by_url = {r["url"]: r for r in ok}
    not_lazy = []
    for im in p.imgs:  # heuristic fold: the first 3 <img> in document order count as above the fold
        if im["index"] >= 3 and not im["lazy"] and im["src"]:
            u = resolve(info["base"], im["src"])
            not_lazy.append({"url": u or im["src"], "transfer": (by_url.get(u) or {}).get("transfer")})
    uncompressed = [{"url": r["url"], "raw": r["raw"]} for r in ok
                    if not r["third"] and (r["kind"] in TEXT_KINDS or TEXT_CT.search(r.get("content_type") or ""))
                    and r["kind"] not in ("font",) and not r["encoding"] and (r["raw"] or 0) > 1400
                    and (r.get("status") or 200) < 300]
    unminified = [{"url": r["url"], "transfer": r["transfer"]} for r in ok
                  if not r["third"] and r["kind"] in ("js", "css") and r["body"] and not r.get("truncated")
                  and looks_unminified(decode(r["body"]))]
    legacy = [{"url": r["url"], "transfer": r["transfer"]} for r in ok
              if not r["third"] and r["kind"] == "img" and (r["transfer"] or 0) > 20000 and LEGACY_IMG.search(
                  r["content_type"].split(";")[0] if (r.get("content_type") or "").startswith("image/")
                  else urllib.parse.urlsplit(r["url"]).path)]
    fonts = by_type.get("font", {"requests": 0, "transfer": 0})
    fixes = []

    def fix(fid, title, detail, saves=None):
        fixes.append({"id": fid, "title": title, "detail": detail, "saves_bytes": int(saves) if saves else saves})

    if uncompressed:
        fix("compression", "Turn on gzip or Brotli for text assets",
            "%d first-party text files are sent uncompressed (%s raw)." % (
                len(uncompressed), fmt_bytes(sum(x["raw"] for x in uncompressed))),
            sum(x["raw"] for x in uncompressed) * SAVE["gzip"])
    if legacy:
        fix("modern-images", "Serve WebP or AVIF instead of JPEG/PNG/GIF",
            "%d first-party images over 20 KB use a legacy format (%s)." % (
                len(legacy), fmt_bytes(sum(x["transfer"] for x in legacy))),
            sum(x["transfer"] for x in legacy) * SAVE["webp"])
    if unminified:
        fix("minify", "Minify JavaScript and CSS",
            "%d first-party JS/CSS files look unminified (heuristic)." % len(unminified),
            sum(x["transfer"] or 0 for x in unminified) * SAVE["minify"])
    if render_blocking:
        fix("render-blocking", "Add defer (or async) to scripts in <head>",
            "%d scripts in <head> block rendering until they download and run." % len(render_blocking))
    if not_lazy:
        deferred = sum(x["transfer"] or 0 for x in not_lazy)
        fix("lazy-load", "Add loading=\"lazy\" to below-the-fold images",
            "%d images after the first three have no loading=\"lazy\"; %s could wait until scrolled to "
            "(deferred, not removed)." % (len(not_lazy), fmt_bytes(deferred)), deferred)
    if no_dims:
        fix("dimensions", "Give images width and height",
            "%d <img> tags lack width/height, so the layout jumps as they load." % len(no_dims))
    if fonts["requests"] > 4 or fonts["transfer"] > 300000:
        fix("fonts", "Cut font files: fewer weights, subset, woff2",
            "%d font files, %s." % (fonts["requests"], fmt_bytes(fonts["transfer"])))
    if tp_bytes:
        fix("third-parties", "Audit third-party scripts and drop the ones nobody reads",
            "%d third-party domains cost %s; removal saves up to that." % (tp_domains, fmt_bytes(tp_bytes)), tp_bytes)
    d = {
        "tool": TOOL, "mode": info["mode"], "url": info["url"], "final_url": info["final_url"], "host": page_host,
        "requests": len(ok), "failed": [{"url": r["url"], "error": r.get("error") or "HTTP %s" % r["status"]} for r in rows
                   if r.get("error") or (r.get("status") or 0) >= 400],
        "transfer_bytes": total, "raw_bytes": raw_total, "by_type": by_type, "heaviest": heaviest,
        "third_parties": third_parties, "third_party_domains": tp_domains, "third_party_bytes": tp_bytes,
        "render_blocking": render_blocking, "blocking_stylesheets": blocking_css,
        "images_missing_dimensions": no_dims, "images_not_lazy": not_lazy, "uncompressed": uncompressed,
        "unminified": unminified, "legacy_images": legacy, "iframes": p.iframes,
        "inline_script_bytes": p.inline_script_bytes, "skipped": info["skipped"],
        "unused_font_faces_skipped": info.get("unused_fonts", 0), "budget": info["budget"],
        "fixes": fixes, "median": MEDIAN,
        "vs_median": round(total / MEDIAN["desktop_bytes"], 2), "blind_spots": list(BLIND_SPOTS),
    }
    if info["mode"] == "har":
        d["blind_spots"][0] = ("HAR mode counts what the browser loaded; cached responses count 0 bytes, so export "
                               "with 'Disable cache' ticked. HTML checks need the document's content in the HAR.")
        if not info["html"]:
            d["blind_spots"].append("The HAR had no HTML body, so render-blocking, lazy-loading and image-dimension "
                                    "checks were skipped.")
    d["score"], d["penalties"] = score_of(d)
    d["verdict"] = next(v for s, v in VERDICTS if d["score"] >= s)
    d["roasts"] = roasts(d)
    d["estimated_savings_bytes"] = sum(x["saves_bytes"] or 0 for x in fixes if x["id"] not in ("third-parties", "lazy-load"))
    return d


def roasts(d):
    out = []
    mult = d["vs_median"]
    if mult >= 1.2:
        out.append("Your page weighs %s, %.1fx the median home page (%s, %s). It is not a page, it is a download."
                   % (fmt_bytes(d["transfer_bytes"]), mult, fmt_bytes(MEDIAN["desktop_bytes"]), MEDIAN["source"]))
    elif mult <= 0.3:
        out.append("%s total. The median home page is %.0fx heavier. Show-off."
                   % (fmt_bytes(d["transfer_bytes"]), 1 / max(mult, 0.01)))
    if d["heaviest"] and (d["heaviest"][0]["transfer"] or 0) > 500000:
        h = d["heaviest"][0]
        name = os.path.basename(urllib.parse.urlsplit(h["url"]).path) or h["url"]
        out.append("One %s file, %s, weighs %s on its own." % (h["kind"], name[:40], fmt_bytes(h["transfer"])))
    if d["third_party_domains"] >= 5:
        cats = [CATEGORY_LABEL[c] for c in d["third_parties"] if c != "other"]
        out.append("%d third-party domains%s. Your visitors came for the page, not the entourage." % (
            d["third_party_domains"], " (" + ", ".join(cats[:4]) + ")" if cats else ""))
    if len(d["third_parties"].get("tag-manager", [])) and len(d["third_parties"].get("analytics", [])) >= 2:
        out.append("A tag manager plus %d analytics vendors: everyone is measuring, nobody is loading."
                   % len(d["third_parties"]["analytics"]))
    if d["render_blocking"]:
        out.append("%d scripts in <head> make the browser wait before it paints a single pixel." % len(d["render_blocking"]))
    if d["uncompressed"]:
        out.append("%d text files ship uncompressed, like mailing a pillow without vacuum-packing it."
                   % len(d["uncompressed"]))
    if d["requests"] >= MEDIAN["desktop_requests"] * 1.5:
        out.append("%s requests before anything runs. The median page makes %d." % (req_label(d), MEDIAN["desktop_requests"]))
    if d["legacy_images"]:
        out.append("%d images still in JPEG/PNG/GIF. WebP has been in every major browser for years."
                   % len(d["legacy_images"]))
    f = d["by_type"].get("font", {})
    if f.get("requests", 0) > 4:
        out.append("%d font files. Typography is great; a font buffet is not." % f["requests"])
    return out[:6]


# ---------------------------------------------------------------- output

def report(d):
    out = ["Page weight roast: %s" % d["final_url"], "Score %d/100: %s" % (d["score"], d["verdict"]), "",
           "Weight   %s transferred (%s raw), %s the %s median home page (%s desktop / %s mobile)" % (
               fmt_bytes(d["transfer_bytes"]), fmt_bytes(d["raw_bytes"]), times(d["vs_median"]), MEDIAN["source"],
               fmt_bytes(MEDIAN["desktop_bytes"]), fmt_bytes(MEDIAN["mobile_bytes"])),
           "Requests %s (median %d desktop / %d mobile)%s" % (
               req_label(d), MEDIAN["desktop_requests"], MEDIAN["mobile_requests"],
               ", %d failed" % len(d["failed"]) if d["failed"] else ""),
           "Split    " + "  ".join("%s %s (%d)" % (k, fmt_bytes(v["transfer"]), v["requests"])
                                   for k, v in sorted(d["by_type"].items(), key=lambda kv: -kv[1]["transfer"])),
           "Third parties: %d domains, %s" % (d["third_party_domains"], fmt_bytes(d["third_party_bytes"])), ""]
    for cat, doms in d["third_parties"].items():
        out.append("  %-22s %s" % (CATEGORY_LABEL.get(cat, cat), ", ".join(
            "%s%s" % (x["domain"], " (iframe)" if x.get("iframe") else " %s" % fmt_bytes(x["transfer"])) for x in doms)))
    out += ["", "Heaviest assets:"]
    out += ["  %8s  %-4s %s%s" % (fmt_bytes(h["transfer"]), h["kind"], h["url"][:100], "  [3rd party]" if h["third_party"] else "")
            for h in d["heaviest"]]
    out += ["", "Roast:"] + ["  - " + r for r in d["roasts"] or ["Nothing to roast. Annoyingly lean."]]
    out += ["", "Fixes (estimated savings are heuristics):"]
    for f in d["fixes"]:
        out.append("  - %s%s" % (f["title"], "  [~%s]" % fmt_bytes(f["saves_bytes"]) if f["saves_bytes"] else ""))
        out.append("      %s" % f["detail"])
    if not d["fixes"]:
        out.append("  none")
    if d["iframes"]:
        out += ["", "Iframes (listed, not fetched): " + ", ".join(d["iframes"][:8])]
    if d["skipped"]:
        out += ["", "Budget reached: %d assets not fetched (raise --max-requests/--max-mb only for your own site)."
                % len(d["skipped"])]
    out += ["", "Score: 100 - " + " - ".join("%s %s" % (k, v) for k, v in d["penalties"].items() if v)
            if any(d["penalties"].values()) else "Score: 100, no penalties"]
    out += ["Blind spots:"] + ["  - " + b for b in d["blind_spots"]]
    return "\n".join(out) + "\n"


def markdown(d):
    out = ["# Page weight roast: %d/100" % d["score"], "", "**%s** - %s" % (d["final_url"], d["verdict"]), "",
           "| Metric | Value | Median (%s) |" % MEDIAN["source"], "|---|---|---|",
           "| Transfer | %s (%s) | %s desktop |" % (fmt_bytes(d["transfer_bytes"]), times(d["vs_median"]), fmt_bytes(MEDIAN["desktop_bytes"])),
           "| Requests | %s | %d desktop |" % (req_label(d), MEDIAN["desktop_requests"]),
           "| Third-party domains | %d (%s) | |" % (d["third_party_domains"], fmt_bytes(d["third_party_bytes"])),
           "", "| Fix | Est. saving | Detail |", "|---|---|---|"]
    out += ["| %s | %s | %s |" % (f["title"], fmt_bytes(f["saves_bytes"]) if f["saves_bytes"] else "-",
                                  f["detail"].replace("|", "\\|")) for f in d["fixes"]]
    out += ["", "_Static fetch of one page; heuristic score. JS-injected requests are not counted unless a HAR is used._"]
    return "\n".join(out) + "\n"


THEMES = {"dark": dict(bg="#111318", panel="#1c1f27", fg="#f4f4f5", muted="#a1a1aa", accent="#ff5a36"),
          "light": dict(bg="#ffffff", panel="#f4f4f5", fg="#18181b", muted="#52525b", accent="#e0401f")}
FONT = "Inter, 'Helvetica Neue', Arial, sans-serif"
CREDIT = "made with github.com/milad-ahmd/agent-skills"


def score_color(s):
    return "#16a34a" if s >= 75 else "#eab308" if s >= 55 else "#f97316" if s >= 35 else "#ef4444"


def fit(s, n):
    return s if len(s) <= n else s[: n - 1].rstrip() + "\u2026"


def svg_card(d, theme="dark", square=False, hide_domain=False, credit=True):
    t = THEMES[theme]
    W, H = (1080, 1080) if square else (1200, 630)
    label = "my site" if hide_domain else d["host"]
    el = ['<rect width="%d" height="%d" fill="%s"/>' % (W, H, t["bg"]),
          '<rect x="0" y="0" width="12" height="%d" fill="%s"/>' % (H, score_color(d["score"]))]

    def text(x, y, body, size, color, weight="400", anchor="start"):
        el.append('<text x="%d" y="%d" font-size="%d" font-weight="%s" fill="%s" text-anchor="%s">%s</text>'
                  % (x, y, size, weight, color, anchor, escape(body)))

    text(60, 72, "PAGE WEIGHT ROAST", 24, t["accent"], "700")
    text(60, 128, fit(label, 40), 40, t["fg"], "800")
    py, ph = (165, 300) if not square else (175, 330)
    el.append('<rect x="60" y="%d" width="340" height="%d" rx="28" fill="%s"/>' % (py, ph, t["panel"]))
    text(230, py + ph // 2 + 40, str(d["score"]), 150, score_color(d["score"]), "900", "middle")
    text(230, py + ph - 30, "score / 100", 24, t["muted"], "400", "middle")
    stats = [(fmt_bytes(d["transfer_bytes"]), "page weight, %s the median" % times(d["vs_median"])),
             (req_label(d), "requests"),
             (str(d["third_party_domains"]), "third-party domains")]
    sx, sy, gap = (450, 225, 95) if not square else (60, 590, 110)
    for i, (big, small) in enumerate(stats):
        y = sy + i * gap
        text(sx, y, big, 56, t["fg"], "800")
        text(sx + (len(big) * 33 + 24), y - 4, small, 26, t["muted"])
    vy = py + ph + 60 if not square else sy + 3 * gap + 20
    text(60, vy, fit(d["verdict"], 60), 30, t["accent"], "700")
    text(60, H - 30, fit("vs %s median home page: %s, %d requests  \u00b7  %s" % (
        MEDIAN["source"], fmt_bytes(MEDIAN["desktop_bytes"]), MEDIAN["desktop_requests"],
        "browser HAR" if d["mode"] == "har" else "static fetch, no JS run"), 110), 18, t["muted"])
    if credit:
        text(W - 40, 44, CREDIT, 16, t["muted"], anchor="end")
    title = "Page weight roast for %s: %d/100, %s, %s requests" % (label, d["score"], fmt_bytes(d["transfer_bytes"]),
                                                                   req_label(d))
    return ('<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="0 0 %d %d" '
            'font-family="%s">\n<title>%s</title>\n%s\n</svg>\n'
            % (W, H, W, H, escape(FONT, {'"': "&quot;"}), escape(title), "\n".join(el)))


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                epilog="Exit codes: 0 report written, 1 SVG not written, 2 invalid input or unreachable.")
    p.add_argument("url", nargs="?")
    p.add_argument("--from-har", metavar="FILE", help="read a DevTools HAR export instead of fetching")
    p.add_argument("--max-requests", type=int, default=MAX_REQUESTS)
    p.add_argument("--max-mb", type=float, default=MAX_MB)
    fmt = p.add_mutually_exclusive_group()
    fmt.add_argument("--json", action="store_true")
    fmt.add_argument("--md", action="store_true")
    p.add_argument("--svg", metavar="FILE", help="also write a 1200x630 card")
    p.add_argument("--square", action="store_true", help="1080x1080 card instead of 1200x630")
    p.add_argument("--theme", choices=sorted(THEMES), default="dark")
    p.add_argument("--no-credit", action="store_true", help="leave the \"made with agent-skills\" line off the card")
    p.add_argument("--hide-domain", action="store_true", help="show \"my site\" on the card instead of the domain")
    a = p.parse_args(argv)
    if bool(a.url) == bool(a.from_har):
        print("error: give a URL or --from-har FILE (not both)", file=sys.stderr)
        return 2
    if a.max_requests < 1 or a.max_mb <= 0:
        print("error: --max-requests and --max-mb must be positive", file=sys.stderr)
        return 2
    try:
        assets, info = from_har(a.from_har) if a.from_har else crawl(a.url, a.max_requests, a.max_mb)
    except (ValueError, Unreachable) as e:
        print("error: %s" % e, file=sys.stderr)
        return 2
    d = analyze(assets, info)
    if a.svg:
        try:
            with open(a.svg, "w", encoding="utf-8") as fh:
                fh.write(svg_card(d, a.theme, a.square, a.hide_domain, not a.no_credit))
        except OSError as e:
            print("could not write %s: %s" % (a.svg, e), file=sys.stderr)
            return 1
    if a.json:
        print(json.dumps(d, indent=2))
    else:
        sys.stdout.write(markdown(d) if a.md else report(d))
        if a.svg:
            print("\ncard written to " + a.svg)
    return 0


if __name__ == "__main__":
    sys.exit(main())
