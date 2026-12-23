#!/usr/bin/env python3
"""Tests for page_weight.py (stdlib unittest, no external network).

Run: python3 -m unittest discover -s skills/page-weight-roast/scripts -p 'test_*.py'
A local ThreadingHTTPServer on 127.0.0.1 serves a small fixture site. "localhost" on the same port stands in
for a third-party host, since its registrable domain differs from 127.0.0.1.
"""
import base64
import gzip
import io
import json
import os
import sys
import tempfile
import threading
import unittest
import xml.etree.ElementTree as ET
import zlib
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import page_weight as pw  # noqa: E402

PRETTY_JS = ("// helper module\nfunction add(a, b) {\n    // add two numbers\n    return a + b;\n}\n" * 60).encode()
MINI_JS = ("var a=1;" * 400).encode()
FONT_CSS = b"""/* fonts */
@font-face { font-family: X; src: url(font.woff) format("woff"), url(font.woff2) format("woff2"); }
@font-face { font-family: X; src: url(cyrillic.woff2) format("woff2"); unicode-range: U+0400-045F; }
body { font-family: X; }
"""


def page(port):
    return ("""<!doctype html><html><head>
<link rel="stylesheet" href="/style.css">
<link rel="preload" href="/hero.webp" as="image">
<script src="/blocking.js"></script>
<script src="/deferred.js" defer></script>
<script src="http://localhost:%d/tracker.js" async></script>
<script>window.inline = 1;</script>
<style>@font-face { font-family: Y; src: url(/inline.woff2) format("woff2"); }
@font-face { font-family: "Unused JA"; src: url(/ja.woff2) format("woff2"); }
:lang(ja) p { font-family: "Unused JA"; }</style>
</head><body>
<noscript><img src="http://localhost:%d/pixel.gif"></noscript>
<img src="/small.jpg" srcset="/small.jpg 400w, /big.jpg 1600w" width="10" height="10">
<picture><source srcset="/pic.avif 1x, /pic2x.avif 2x" type="image/avif"><img src="/pic.jpg"></picture>
<img src="/a.png" width="1" height="1"><img src="/below.png" width="1" height="1">
<img src="/lazy.png" loading="lazy" width="1" height="1" style="font-family: Y">
<img src="/my photo.png" loading="lazy" width="1" height="1"><img src="/café.png" loading="lazy" width="1" height="1">
<iframe src="https://www.youtube.com/embed/xyz"></iframe>
<script src="/short.js" defer></script>
</body></html>""" % (port, port)).encode()


class Handler(BaseHTTPRequestHandler):
    routes = {}    # path -> (status, content type, body, gzip?)
    seen = []

    def do_GET(self):
        Handler.seen.append((self.headers.get("Host"), self.path, dict(self.headers)))
        status, ctype, body, gz = Handler.routes.get(self.path, (404, "text/html", b"nope", False))
        if body == "TRUNCATE":
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", "5000")
            self.end_headers()
            self.wfile.write(b"x" * 10)
            self.wfile.flush()
            self.close_connection = True
            return
        if callable(body):
            body = body(self.server.server_address[1])
        if gz and "gzip" in (self.headers.get("Accept-Encoding") or ""):
            body = gzip.compress(body)
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        if gz:
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def fixture_routes():
    return {
        "/": (200, "text/html; charset=utf-8", page, True),
        "/style.css": (200, "text/css", b"@import url('/more.css');\n@import \"/more.css\";\nbody{margin:0}", False),
        "/more.css": (200, "text/css", FONT_CSS, True),
        "/font.woff2": (200, "font/woff2", b"F" * 3000, False),
        "/font.woff": (200, "font/woff", b"W" * 4000, False),
        "/cyrillic.woff2": (200, "font/woff2", b"C" * 5000, False),
        "/blocking.js": (200, "application/javascript", PRETTY_JS, False),   # uncompressed + unminified
        "/deferred.js": (200, "application/javascript", MINI_JS, True),
        "/tracker.js": (200, "application/javascript", b"x" * 900, False),
        "/hero.webp": (200, "image/webp", b"R" * 1000, False),
        "/small.jpg": (200, "image/jpeg", b"s" * 100, False),
        "/big.jpg": (200, "image/jpeg", b"B" * 50000, False),
        "/pic2x.avif": (200, "image/avif", b"A" * 2000, False),
        "/a.png": (200, "image/png", b"P" * 100, False),
        "/below.png": (200, "image/png", b"P" * 30000, False),
        "/lazy.png": (200, "image/png", b"L" * 100, False),
        "/inline.woff2": (200, "font/woff2", b"I" * 700, False),
        "/my%20photo.png": (200, "image/png", b"S" * 10, False),
        "/caf%C3%A9.png": (200, "image/png", b"E" * 10, False),
        "/short.js": (200, "application/javascript", "TRUNCATE", False),  # promises 5000 bytes, sends 10, closes
    }


class ServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.port = cls.srv.server_address[1]
        cls.base = "http://127.0.0.1:%d" % cls.port

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def setUp(self):
        Handler.routes = fixture_routes()
        Handler.seen = []

    def run_site(self, **kw):
        assets, info = pw.crawl(self.base + "/", **kw)
        return pw.analyze(assets, info), info

    def paths(self):
        return [p for _, p, _ in Handler.seen]

    def run_main(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = pw.main(list(args))
        return code, out.getvalue(), err.getvalue()

    # --- discovery
    def test_discovers_direct_assets_and_css_refs(self):
        self.run_site()
        p = self.paths()
        for want in ["/", "/style.css", "/more.css", "/font.woff2", "/blocking.js", "/deferred.js", "/tracker.js",
                     "/hero.webp", "/big.jpg", "/pic2x.avif", "/a.png", "/below.png", "/lazy.png",
                     "/inline.woff2", "/my%20photo.png", "/caf%C3%A9.png"]:
            self.assertIn(want, p)

    def test_srcset_fetches_only_largest_candidate(self):
        self.run_site()
        self.assertIn("/big.jpg", self.paths())
        self.assertNotIn("/small.jpg", self.paths())
        self.assertNotIn("/pic.jpg", self.paths())      # <picture> source wins over the fallback <img>

    def test_font_face_prefers_woff2_and_skips_non_latin_subsets(self):
        self.run_site()
        self.assertNotIn("/font.woff", self.paths())
        self.assertNotIn("/cyrillic.woff2", self.paths())

    def test_unused_font_face_not_fetched(self):
        d, _ = self.run_site()
        self.assertNotIn("/ja.woff2", self.paths())
        self.assertIn("/inline.woff2", self.paths())
        self.assertEqual(d["unused_font_faces_skipped"], 1)

    def test_duplicate_import_fetched_once_and_iframe_not_fetched(self):
        d, _ = self.run_site()
        self.assertEqual(self.paths().count("/more.css"), 1)
        self.assertFalse(any("youtube" in (h or "") for h, _, _ in Handler.seen))
        self.assertEqual(d["iframes"], ["https://www.youtube.com/embed/xyz"])

    def test_noscript_images_not_fetched(self):
        self.run_site()
        self.assertNotIn("/pixel.gif", self.paths())

    def test_one_broken_body_does_not_crash_the_run(self):
        d, _ = self.run_site()
        bad = [f for f in d["failed"] if f["url"].endswith("/short.js")]
        self.assertEqual(len(bad), 1)
        self.assertGreater(d["requests"], 10)

    def test_headers_sent(self):
        self.run_site()
        hdrs = {p: h for _, p, h in Handler.seen}
        self.assertIn(pw.TOOL, hdrs["/"]["User-Agent"])
        self.assertEqual(hdrs["/"]["Accept-Encoding"], "gzip, deflate")
        self.assertIn("image/avif", hdrs["/big.jpg"]["Accept"])

    # --- byte accounting and compression
    def test_byte_accounting_compressed_vs_raw(self):
        d, _ = self.run_site()
        home = gzip.compress(page(self.port))
        self.assertEqual(d["by_type"]["html"]["raw"], len(page(self.port)))
        self.assertAlmostEqual(d["by_type"]["html"]["transfer"], len(home), delta=20)  # gzip header mtime
        self.assertEqual(d["by_type"]["img"]["transfer"], 1000 + 50000 + 2000 + 100 + 30000 + 100 + 20)
        self.assertEqual(d["by_type"]["font"]["transfer"], 3000 + 700)
        self.assertGreater(d["raw_bytes"], d["transfer_bytes"])
        self.assertEqual(d["requests"], 16)

    def test_missing_compression_flagged_first_party_only(self):
        d, _ = self.run_site()
        urls = [x["url"] for x in d["uncompressed"]]
        self.assertTrue(any(u.endswith("/blocking.js") for u in urls))
        self.assertFalse(any(u.endswith("/deferred.js") or "tracker" in u for u in urls))
        self.assertIn("compression", [f["id"] for f in d["fixes"]])

    def test_unminified_and_legacy_images(self):
        d, _ = self.run_site()
        self.assertEqual([x["url"].rsplit("/", 1)[1] for x in d["unminified"]], ["blocking.js"])
        self.assertEqual(sorted(x["url"].rsplit("/", 1)[1] for x in d["legacy_images"]), ["below.png", "big.jpg"])
        webp = next(f for f in d["fixes"] if f["id"] == "modern-images")
        self.assertEqual(webp["saves_bytes"], int(80000 * pw.SAVE["webp"]))

    # --- html heuristics
    def test_render_blocking_and_lazy(self):
        d, _ = self.run_site()
        self.assertEqual([u.rsplit("/", 1)[1] for u in d["render_blocking"]], ["blocking.js"])
        self.assertEqual(d["blocking_stylesheets"], 1)
        self.assertEqual([x["url"].rsplit("/", 1)[1] for x in d["images_not_lazy"]], ["below.png"])
        self.assertEqual(len(d["images_missing_dimensions"]), 1)  # the <picture> img
        self.assertEqual(d["inline_script_bytes"], len("window.inline = 1;"))

    def test_third_party_by_registrable_domain(self):
        d, _ = self.run_site()
        others = [x["domain"] for x in d["third_parties"].get("other", [])]
        self.assertEqual(others, ["localhost"])
        self.assertEqual(d["third_parties"]["social"][0]["domain"], "youtube.com")  # from the iframe
        self.assertEqual(d["third_party_domains"], 2)
        self.assertEqual(d["third_party_bytes"], 900)

    # --- budgets and failures
    def test_request_cap(self):
        d, info = self.run_site(max_requests=4)
        self.assertEqual(len(Handler.seen), 4)
        self.assertEqual(info["requests"], 4)
        self.assertTrue(d["skipped"])

    def test_capped_run_says_plus(self):
        d, _ = self.run_site(max_requests=4)
        self.assertEqual(pw.req_label(d), "%d+" % d["requests"])
        self.assertIn("%d+" % d["requests"], pw.svg_card(d))

    def test_byte_cap(self):
        _, info = self.run_site(max_mb=0.01)
        self.assertLessEqual(info["downloaded"], 10000)

    def test_unreachable_and_errors(self):
        Handler.routes["/"] = (500, "text/html", b"boom", False)
        with self.assertRaises(pw.Unreachable):
            pw.crawl(self.base + "/")
        with self.assertRaises(ValueError):
            pw.crawl("ftp://example.com/")
        code, _, err = self.run_main("http://127.0.0.1:1/")
        self.assertEqual(code, 2)
        self.assertIn("error", err)

    def test_broken_asset_listed_as_failed(self):
        Handler.routes["/big.jpg"] = (404, "text/html", b"gone", False)
        d, _ = self.run_site()
        self.assertEqual(d["by_type"]["img"]["transfer"], 1000 + 2000 + 100 + 30000 + 100 + 20)
        self.assertEqual(sorted((f["url"].rsplit("/", 1)[1], f["error"][:11]) for f in d["failed"]),
                         [("big.jpg", "HTTP 404"), ("short.js", "read failed")])

    # --- cli
    def test_json_shape(self):
        code, out, _ = self.run_main(self.base + "/", "--json")
        self.assertEqual(code, 0)
        d = json.loads(out)
        for k in ("score", "verdict", "transfer_bytes", "raw_bytes", "requests", "by_type", "heaviest",
                  "third_parties", "third_party_domains", "render_blocking", "fixes", "roasts", "median",
                  "blind_spots", "penalties", "estimated_savings_bytes"):
            self.assertIn(k, d)
        self.assertNotIn("body", json.dumps(d["heaviest"]))
        self.assertLessEqual(len(d["heaviest"]), 10)
        self.assertEqual(d["heaviest"][0]["transfer"], 50000)

    def test_text_md_and_svg_outputs(self):
        code, out, _ = self.run_main(self.base + "/")
        self.assertEqual(code, 0)
        self.assertIn("Score ", out)
        self.assertIn("Blind spots", out)
        code, out, _ = self.run_main(self.base + "/", "--md")
        self.assertIn("| Fix | Est. saving | Detail |", out)
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "c.svg")
            code, out, _ = self.run_main(self.base + "/", "--svg", path, "--hide-domain")
            self.assertEqual(code, 0)
            with open(path, encoding="utf-8") as fh:
                svg = fh.read()
            ET.fromstring(svg)
            self.assertIn("my site", svg)
            self.assertNotIn("127.0.0.1", svg)
            code, _, _ = self.run_main(self.base + "/", "--svg", os.path.join(tmp, "no", "dir.svg"))
            self.assertEqual(code, 1)

    def test_cli_arg_errors(self):
        self.assertEqual(self.run_main()[0], 2)
        self.assertEqual(self.run_main(self.base + "/", "--from-har", "x.har")[0], 2)
        self.assertEqual(self.run_main(self.base + "/", "--max-requests", "0")[0], 2)


class PureTest(unittest.TestCase):
    def test_site_of(self):
        self.assertEqual(pw.site_of("www.example.com"), "example.com")
        self.assertEqual(pw.site_of("a.b.example.co.uk"), "example.co.uk")
        self.assertEqual(pw.site_of("me.github.io"), "me.github.io")
        self.assertEqual(pw.site_of("127.0.0.1"), "127.0.0.1")

    def test_classify_subdomains_and_longest_match(self):
        self.assertEqual(pw.classify("www.googletagmanager.com")[0], "tag-manager")
        self.assertEqual(pw.classify("static.hotjar.com")[0], "session-replay")
        self.assertEqual(pw.classify("connect.facebook.net")[0], "ads")
        self.assertEqual(pw.classify("www.facebook.com")[0], "social")
        self.assertEqual(pw.classify("fonts.gstatic.com"), ("fonts-cdn", "Google Fonts"))  # beats gstatic.com
        self.assertEqual(pw.classify("cdn.weird-vendor.io"), ("other", "weird-vendor.io"))
        self.assertNotEqual(pw.classify("notgoogle-analytics.com")[0], "analytics")

    def test_category_map_is_well_formed(self):
        cats = {c for c, _ in pw.CATEGORIES.values()}
        self.assertLessEqual(cats, set(pw.CATEGORY_LABEL) - {"other"})
        self.assertGreater(len(pw.CATEGORIES), 100)

    def test_same_owner(self):
        self.assertTrue(pw.same_owner("stripecdn.com", "stripe.com"))
        self.assertFalse(pw.same_owner("hotjar.com", "stripe.com"))
        self.assertFalse(pw.same_owner("abcd.com", "ab.com"))   # short names never match by substring
        self.assertFalse(pw.is_third("cdn.stripecdn.com", "stripe.com"))
        self.assertTrue(pw.is_third("static.smartlook.com", "smart.com"))  # a map hit beats the own-CDN rule
        self.assertFalse(pw.is_third("img.example.com", "example.com"))

    def test_inline_style_and_noscript_parsing(self):
        p = pw.parse_html("<head><style>@import url(a.css);</style></head><body>"
                          "<noscript><img src=n.gif></noscript><img src=y.png></body>")
        self.assertEqual(pw.css_refs("".join(p.inline_css))[0], ["a.css"])
        self.assertEqual([i["src"] for i in p.imgs], ["y.png"])

    def test_resolve_percent_encodes(self):
        self.assertEqual(pw.resolve("https://a.com/", "my photo.png"), "https://a.com/my%20photo.png")
        self.assertEqual(pw.resolve("https://a.com/", "a%20b.png?x=1&y=2"), "https://a.com/a%20b.png?x=1&y=2")

    def test_largest_candidate(self):
        self.assertEqual(pw.largest_candidate("a.jpg 400w, b.jpg 1600w, c.jpg 800w"), "b.jpg")
        self.assertEqual(pw.largest_candidate("a.jpg, b.jpg 2x, c.jpg 1.5x"), "b.jpg")
        self.assertEqual(pw.largest_candidate("only.jpg"), "only.jpg")
        self.assertEqual(pw.largest_candidate("/img?w=1,2 400w, /img?w=3 900w"), "/img?w=3")
        cf = "/cdn-cgi/image/width=400,format=auto/a.jpg 400w, /cdn-cgi/image/width=800,format=auto/a.jpg 800w"
        self.assertEqual(pw.largest_candidate(cf), "/cdn-cgi/image/width=800,format=auto/a.jpg")
        self.assertEqual(pw.largest_candidate("/c/w_800,f_auto/x.jpg 2x,/c/w_400,f_auto/x.jpg 1x"), "/c/w_800,f_auto/x.jpg")

    def test_kind_of(self):
        self.assertEqual(pw.kind_of("text/javascript; charset=utf-8", "/x"), "js")
        self.assertEqual(pw.kind_of("application/octet-stream", "/f.woff2"), "font")
        self.assertEqual(pw.kind_of("", "/x.mjs?v=1"), "js")
        self.assertEqual(pw.kind_of("text/plain", "/x", "css"), "css")
        self.assertEqual(pw.kind_of("image/svg+xml", "/x"), "img")

    def test_css_refs(self):
        imports, fonts = pw.css_refs("/* @import 'no.css'; */ @import url(a.css); @import 'b.css' screen;" + FONT_CSS.decode())
        self.assertEqual(imports, ["a.css", "b.css"])
        self.assertEqual(fonts, [("x", "font.woff2")])
        _, fonts = pw.css_refs("@font-face{src:url(data:font/woff2;base64,AA) format('woff2'), url(x.ttf)}"
                               "@font-face{src:url(l.woff2);unicode-range:U+0000-00FF,U+0131}")
        self.assertEqual([u for _, u in fonts], ["x.ttf", "l.woff2"])

    def test_used_families_ignores_lang_rules_and_font_face(self):
        used = pw.used_families(["@font-face{font-family:'Zen JA';src:url(z.woff2)}"
                                 "html[lang=ja] body{font-family:'Zen JA'} body{font-family:\"Brand Sans\",sans-serif}"
                                 "@media (min-width:1px){h1{font:700 2em Display}}"])
        self.assertIn("brand sans", used)
        self.assertIn("display", used)
        self.assertNotIn("zen ja", used)

    def test_render_blocking_rules(self):
        p = pw.parse_html('<head><script src="a.js"></script><script src="b.js" async></script>'
                          '<script type="module" src="c.js"></script></head><body><script src="d.js"></script>')
        blocking = [s["src"] for s in p.scripts if s["in_head"] and not (s["async"] or s["defer"] or s["module"])]
        self.assertEqual(blocking, ["a.js"])

    def test_looks_unminified(self):
        self.assertTrue(pw.looks_unminified(PRETTY_JS.decode()))
        self.assertFalse(pw.looks_unminified(MINI_JS.decode()))
        self.assertFalse(pw.looks_unminified("a=1;\n" * 30))

    def test_inflate(self):
        raw = b"hello " * 100
        self.assertEqual(pw.inflate(gzip.compress(raw), "gzip"), raw)
        self.assertEqual(pw.inflate(zlib.compress(raw), "deflate"), raw)
        self.assertEqual(pw.inflate(zlib.compress(raw)[2:-4], "deflate"), raw)   # raw deflate
        self.assertIsNone(pw.inflate(b"\x00\x01", "br"))
        self.assertEqual(pw.inflate(raw, ""), raw)
        bomb = gzip.compress(b"\0" * (pw.INFLATE_CAP + 1000))
        self.assertEqual(len(pw.inflate(bomb, "gzip")), pw.INFLATE_CAP)

    def test_resolve(self):
        self.assertEqual(pw.resolve("https://a.com/x/", "../y.js#z"), "https://a.com/y.js")
        self.assertIsNone(pw.resolve("https://a.com/", "data:image/png;base64,AA"))
        self.assertIsNone(pw.resolve("https://a.com/", "javascript:void(0)"))
        self.assertEqual(pw.resolve("https://a.com/x/", "https://cdn.com/assets/./a/../b.webp"), "https://cdn.com/assets/b.webp")
        self.assertEqual(pw.resolve("https://a.com/x/", "/"), "https://a.com/")
        self.assertEqual(pw.resolve("https://a.com/x/", "./"), "https://a.com/x/")


def fake(total, requests=10, tp=0, blocking=0, uncompressed=0, fixes=()):
    return {"transfer_bytes": total, "requests": requests, "third_party_domains": tp,
            "render_blocking": ["x"] * blocking, "uncompressed": [{}] * uncompressed, "fixes": list(fixes)}


class ScoreTest(unittest.TestCase):
    def test_light_page_scores_100(self):
        self.assertEqual(pw.score_of(fake(500000))[0], 100)

    def test_heavier_scores_lower(self):
        scores = [pw.score_of(fake(n * 1000000, requests=n * 30))[0] for n in (1, 3, 6, 12)]
        self.assertEqual(scores, sorted(scores, reverse=True))
        self.assertGreater(scores[0] - scores[-1], 40)

    def test_caps(self):
        s, pen = pw.score_of(fake(10 ** 9, requests=10 ** 4, tp=500, blocking=50, uncompressed=50,
                                  fixes=[{"id": "minify", "saves_bytes": 10 ** 8}]))
        self.assertEqual(pen, {"weight": 40, "requests": 15, "third_party": 20, "render_blocking": 12,
                               "uncompressed": 8, "savable": 5})
        self.assertEqual(s, 0)

    def test_median_at_median_costs_ten(self):
        _, pen = pw.score_of(fake(pw.MEDIAN["desktop_bytes"]))
        self.assertEqual(pen["weight"], 10)


def har(entries, pages=None):
    return {"log": {"version": "1.2", "pages": pages or [], "entries": entries}}


def entry(url, mime, size, transfer, status=200, text=None, b64=False, enc=""):
    content = {"size": size, "mimeType": mime}
    if text is not None:
        content["text"] = base64.b64encode(text.encode()).decode() if b64 else text
        if b64:
            content["encoding"] = "base64"
    return {"request": {"url": url}, "response": {
        "status": status, "headers": [{"name": "Content-Encoding", "value": enc}] if enc else [],
        "content": content, "bodySize": -1, "_transferSize": transfer}}


class HarTest(unittest.TestCase):
    def load(self, data):
        with tempfile.NamedTemporaryFile("w", suffix=".har", delete=False) as fh:
            json.dump(data, fh)
        self.addCleanup(os.unlink, fh.name)
        return pw.analyze(*pw.from_har(fh.name))

    def test_har_parsing(self):
        html = '<head><script src="/a.js"></script></head><body></body>'
        d = self.load(har([
            entry("https://shop.example.com/", "text/html", 5000, 1500, text=html, enc="br"),
            entry("https://shop.example.com/a.js", "application/javascript", 90000, 30000, enc="gzip"),
            entry("https://www.googletagmanager.com/gtm.js", "text/javascript", 300000, 100000, enc="br"),
            entry("https://cdn.example.com/hero.png", "image/png", 400000, 400000, text="iVBOR", b64=True),
            entry("data:image/png;base64,AAAA", "image/png", 4, 0),
            entry("https://blocked.ads.example.net/x.js", "", 0, 0, status=0),
        ]))
        self.assertEqual(d["mode"], "har")
        self.assertEqual(d["host"], "shop.example.com")
        self.assertEqual(d["requests"], 4)
        self.assertEqual(d["transfer_bytes"], 1500 + 30000 + 100000 + 400000)
        self.assertEqual(d["raw_bytes"], 5000 + 90000 + 300000 + 400000)
        self.assertEqual(d["third_parties"]["tag-manager"][0]["domain"], "googletagmanager.com")
        self.assertEqual([u.rsplit("/", 1)[1] for u in d["render_blocking"]], ["a.js"])
        self.assertEqual(len(d["legacy_images"]), 1)              # cdn.example.com is first party
        self.assertEqual(len(d["failed"]), 1)
        self.assertIn("Disable cache", d["blind_spots"][0])

    def test_har_without_html_body(self):
        d = self.load(har([entry("https://a.com/", "text/html", 100, 100)]))
        self.assertTrue(any("no HTML body" in b for b in d["blind_spots"]))

    def test_bad_har(self):
        with tempfile.NamedTemporaryFile("w", suffix=".har", delete=False) as fh:
            fh.write("{not json")
        self.addCleanup(os.unlink, fh.name)
        with self.assertRaises(ValueError):
            pw.from_har(fh.name)
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(pw.main(["--from-har", fh.name]), 2)


class SvgTest(unittest.TestCase):
    D = {"score": 41, "verdict": "This page needs a gym membership.", "host": "example.com", "transfer_bytes": 6800000,
         "requests": 123, "third_party_domains": 23, "vs_median": 2.38, "mode": "fetch", "skipped": []}

    def test_valid_and_sized(self):
        for square, size in ((False, ("1200", "630")), (True, ("1080", "1080"))):
            root = ET.fromstring(pw.svg_card(self.D, square=square))
            self.assertEqual((root.get("width"), root.get("height")), size)

    def test_contents_and_options(self):
        svg = pw.svg_card(self.D, theme="light")
        for want in ("example.com", "6.80 MB", "123", "23", "41", "2.4x"):
            self.assertIn(want, svg)
        self.assertIn(pw.CREDIT, svg)
        hidden = pw.svg_card(dict(self.D, host="a&b<c>.com"), hide_domain=True, credit=False)
        self.assertNotIn("a&amp;b", hidden)
        self.assertNotIn(pw.CREDIT, hidden)
        ET.fromstring(pw.svg_card(dict(self.D, host="a&b<c>.com")))  # escaped


if __name__ == "__main__":
    unittest.main()
