#!/usr/bin/env python3
"""Tests for check_site.py (stdlib unittest, no external network).

Run: python3 -m unittest discover -s skills/website-security-check/scripts -p 'test_*.py'
A local ThreadingHTTPServer on 127.0.0.1 serves crafted responses per test. TLS logic is tested on
cert dicts shaped like ssl.SSLSocket.getpeercert().
"""
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import xml.etree.ElementTree as ET
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import check_site as cs  # noqa: E402

CANARY = "zx81-canary-value-q7"  # stands in for a secret inside exposed files; must never be printed
def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


ENV_BODY = ("APP_NAME=demo\nDB_HOST=10.0.0.5\nCANARY_VALUE=%s\n" % CANARY).encode()


class Handler(BaseHTTPRequestHandler):
    routes = {}      # path -> (status, [(header, value)], body bytes)
    fallback = (404, [("Content-Type", "text/html")], b"<html>not found</html>")
    seen = []

    def _send(self, with_body):
        Handler.seen.append((self.command, self.path, self.headers.get("User-Agent")))
        path = self.path
        if path.startswith("/wsc-baseline-"):
            path = "*baseline*"
        status, headers, body = Handler.routes.get(path, Handler.fallback)
        self.send_response(status)
        for k, v in headers:
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if with_body:
            self.wfile.write(body)

    def do_GET(self):
        self._send(True)

    def do_HEAD(self):
        self._send(False)

    def log_message(self, *a):
        pass


GOOD_HEADERS = [("Content-Type", "text/html"), ("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'"),
                ("X-Content-Type-Options", "nosniff"), ("Referrer-Policy", "strict-origin-when-cross-origin"),
                ("Permissions-Policy", "camera=()")]


class ServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = "http://127.0.0.1:%d" % cls.srv.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def setUp(self):
        Handler.routes = {"/": (200, GOOD_HEADERS, b"<html><title>Home</title></html>")}
        Handler.fallback = (404, [("Content-Type", "text/html")], b"<html>not found</html>")
        Handler.seen = []

    def run_check(self, path="/"):
        return cs.check(self.base + path)

    def ids(self, r):
        return {f["id"] for f in r["findings"]}

    def run_main(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cs.main(list(args))
        return code, out.getvalue(), err.getvalue()

    # --- end to end over plain HTTP
    def test_plain_http_site_gets_no_https_and_cap(self):
        r = self.run_check()
        self.assertIn("no-https", self.ids(r))
        self.assertIn(r["grade"], ("D", "F"))
        self.assertNotIn("hsts-missing", self.ids(r))  # HSTS only applies over HTTPS

    def test_git_head_detected_and_caps_to_f(self):
        Handler.routes["/.git/HEAD"] = (200, [("Content-Type", "text/plain")], b"ref: refs/heads/main\n")
        r = self.run_check()
        self.assertIn("exposed-git", self.ids(r))
        self.assertEqual(r["grade"], "F")
        self.assertIn("exposed-git", r["capped_by"] + [f["id"] for f in r["findings"]])

    def test_soft_404_does_not_flag(self):
        # every path answers 200 with the same HTML page: nothing is really exposed
        page = b"<!doctype html><html><body>Welcome</body></html>"
        Handler.fallback = (200, [("Content-Type", "text/html")], page)
        r = self.run_check()
        self.assertFalse([i for i in self.ids(r) if i.startswith("exposed-")])

    def test_soft_404_that_echoes_signature_does_not_flag(self):
        # a catch-all that returns the same text for every path, even one matching a signature
        Handler.fallback = (200, [("Content-Type", "text/plain")], b"ref: refs/heads/main\n")
        r = self.run_check()
        self.assertNotIn("exposed-git", self.ids(r))

    def test_env_detected_but_contents_never_printed(self):
        Handler.routes["/.env"] = (200, [("Content-Type", "text/plain")], ENV_BODY)
        r = self.run_check()
        self.assertIn("exposed-env", self.ids(r))
        self.assertEqual(r["grade"], "F")
        with tempfile.TemporaryDirectory() as d:
            svg = os.path.join(d, "c.svg")
            outputs = [self.run_main(self.base + "/", *a)[1] for a in ([], ["--json"], ["--md"], ["--svg", svg])]
            outputs.append(read(svg))
        for o in outputs:
            self.assertNotIn(CANARY, o)
            self.assertNotIn("10.0.0.5", o)
        self.assertIn(str(len(ENV_BODY)), json.dumps(r))  # size is reported

    def test_env_html_page_not_flagged(self):
        Handler.routes["/.env"] = (200, [("Content-Type", "text/html")], b"<html>A=1\nB=2\n</html>")
        self.assertNotIn("exposed-env", self.ids(self.run_check()))

    def test_ds_store_magic(self):
        Handler.routes["/.DS_Store"] = (200, [("Content-Type", "application/octet-stream")], b"\x00\x00\x00\x01Bud1" + b"\x00" * 20)
        self.assertIn("exposed-ds-store", self.ids(self.run_check()))

    def test_backup_head_only(self):
        Handler.routes["/backup.sql"] = (200, [("Content-Type", "application/sql")], b"-- dump " + CANARY.encode())
        r = self.run_check()
        self.assertIn("exposed-backup", self.ids(r))
        self.assertIn(("HEAD", "/backup.sql"), [(m, p) for m, p, _ in Handler.seen])
        self.assertNotIn(("GET", "/backup.sql"), [(m, p) for m, p, _ in Handler.seen])

    def test_directory_listing(self):
        Handler.routes["/"] = (200, GOOD_HEADERS, b"<html><head><title>Index of /</title></head></html>")
        self.assertIn("directory-listing", self.ids(self.run_check()))

    def test_probe_redirect_not_followed(self):
        Handler.routes["/.git/HEAD"] = (302, [("Location", "/")], b"")
        self.assertNotIn("exposed-git", self.ids(self.run_check()))
        self.assertEqual(sum(1 for _, p, _ in Handler.seen if p == "/.git/HEAD"), 1)

    def test_security_txt_present_and_valid(self):
        Handler.routes["/.well-known/security.txt"] = (200, [("Content-Type", "text/plain")],
                                                       b"Contact: mailto:sec@example.com\nExpires: 2999-01-01T00:00:00Z\n")
        self.assertFalse({"security-txt-missing", "security-txt-no-expires"} & self.ids(self.run_check()))

    def test_request_budget_and_user_agent(self):
        r = self.run_check()
        self.assertLessEqual(r["requests"], cs.MAX_REQUESTS)
        self.assertEqual(r["requests"], len(Handler.seen))
        self.assertTrue(all(ua == cs.UA for _, _, ua in Handler.seen))
        self.assertIn("website-security-check", cs.UA)

    def test_budget_enforced(self):
        c = cs.Client(max_requests=2)
        c.fetch(self.base + "/")
        c.fetch(self.base + "/")
        with self.assertRaises(RuntimeError):
            c.fetch(self.base + "/")

    def test_redirect_to_other_host_not_followed(self):
        Handler.routes["/"] = (301, [("Location", "http://other.invalid/")], b"")
        r = self.run_check()
        self.assertTrue(any("another host" in n for n in r["notes"]))
        self.assertFalse(any("other.invalid" in p for _, p, _ in Handler.seen))

    def test_cookie_values_never_printed(self):
        Handler.routes["/"] = (200, GOOD_HEADERS + [("Set-Cookie", "sessionid=%s; Path=/" % CANARY)], b"<html></html>")
        code, out, _ = self.run_main(self.base + "/", "--json")
        self.assertEqual(code, 0)
        self.assertNotIn(CANARY, out)
        self.assertIn("cookie-session-no-httponly", out)

    # --- CLI
    def test_cli_exit_codes(self):
        self.assertEqual(self.run_main("ftp://example.com")[0], 2)
        self.assertEqual(self.run_main("not a url")[0], 2)
        self.assertEqual(self.run_main("http://127.0.0.1:1/")[0], 2)  # nothing listens on port 1
        self.assertEqual(self.run_main(self.base + "/")[0], 0)

    def test_card_hides_domain_by_default(self):
        with tempfile.TemporaryDirectory() as d:
            svg = os.path.join(d, "c.svg")
            self.run_main(self.base + "/", "--svg", svg)
            text = read(svg)
            ET.fromstring(text)  # valid XML
            self.assertNotIn("127.0.0.1", text)
            self.assertIn("my site", text)
            self.assertIn(cs.CREDIT, text)
            _, _, err = self.run_main(self.base + "/", "--svg", svg, "--show-domain", "--no-credit", "--theme", "light")
            text = read(svg)
            self.assertIn("127.0.0.1", text)
            self.assertNotIn(cs.CREDIT, text)
            self.assertIn("warning", err)  # no-https is critical, domain is shown


class PureTest(unittest.TestCase):
    def ids(self, fs):
        return {f["id"] for f in fs}

    def test_hsts_rules(self):
        self.assertIn("hsts-missing", self.ids(cs.header_findings({})))
        fs = self.ids(cs.header_findings({"strict-transport-security": "max-age=300"}))
        self.assertTrue({"hsts-short", "hsts-no-subdomains"} <= fs)
        ok = self.ids(cs.header_findings({"strict-transport-security": "max-age=31536000; includeSubDomains; preload"}))
        self.assertFalse({"hsts-missing", "hsts-short", "hsts-no-subdomains"} & ok)

    def test_csp_weak_vs_nonce(self):
        weak = cs.header_findings({"content-security-policy": "default-src 'self'; script-src 'self' 'unsafe-inline' 'unsafe-eval'"})
        f = [x for x in weak if x["id"] == "csp-weak"][0]
        self.assertEqual(f["severity"], "low")
        self.assertIn("unsafe-eval", f["title"])
        nonce = cs.header_findings({"content-security-policy": "script-src 'nonce-abc' 'unsafe-inline'"})
        self.assertNotIn("csp-weak", self.ids(nonce))
        self.assertIn("csp-weak", self.ids(cs.header_findings({"content-security-policy": "script-src *"})))

    def test_frame_protection(self):
        self.assertIn("framing-allowed", self.ids(cs.header_findings({})))
        self.assertNotIn("framing-allowed", self.ids(cs.header_findings({"x-frame-options": "DENY"})))
        self.assertNotIn("framing-allowed", self.ids(cs.header_findings({"content-security-policy": "frame-ancestors 'self'"})))

    def test_version_leak(self):
        self.assertIn("version-leak", self.ids(cs.header_findings({"server": "nginx/1.18.0"})))
        self.assertNotIn("version-leak", self.ids(cs.header_findings({"server": "cloudflare"})))

    def test_cookie_parsing(self):
        name, attrs = cs.parse_cookie("sid=abc=def; Expires=Wed, 21 Oct 2026 07:28:00 GMT; Secure; HttpOnly; SameSite=Lax")
        self.assertEqual(name, "sid")
        self.assertEqual(attrs["samesite"], "Lax")
        self.assertIn("secure", attrs)
        self.assertNotIn("abc", json.dumps(attrs))
        fs = self.ids(cs.cookie_findings(["theme=dark", "auth_token=x; SameSite=None"]))
        self.assertTrue({"cookie-no-secure", "cookie-session-no-httponly", "cookie-no-httponly",
                         "cookie-samesite-none-insecure", "cookie-no-samesite"} <= fs)
        self.assertEqual(cs.cookie_findings(["sid=1; Secure; HttpOnly; SameSite=Strict"]), [])

    def test_mixed_content(self):
        html = '<script src="http://cdn.example/x.js"></script><link rel="stylesheet" href="https://ok/a.css"><img src="http://x/y.png">'
        fs = cs.mixed_content(html)
        self.assertEqual(len(fs), 1)
        self.assertIn("1 script", fs[0]["title"])
        self.assertEqual(cs.mixed_content('<iframe src="https://x"></iframe>'), [])

    def test_tls_cert_dicts(self):
        now = time.time()
        later = time.strftime("%b %d %H:%M:%S %Y GMT", time.gmtime(now + 200 * 86400))
        soon = time.strftime("%b %d %H:%M:%S %Y GMT", time.gmtime(now + 5 * 86400))
        past = time.strftime("%b %d %H:%M:%S %Y GMT", time.gmtime(now - 3 * 86400))
        cert = {"subjectAltName": (("DNS", "*.example.com"), ("DNS", "example.com")), "notAfter": later}
        self.assertEqual(cs.tls_findings("www.example.com", "TLSv1.3", cert, now=now), [])
        self.assertIn("cert-invalid", self.ids(cs.tls_findings("a.b.example.com", "TLSv1.3", cert, now=now)))
        self.assertIn("cert-expiring", self.ids(cs.tls_findings("example.com", "TLSv1.2", dict(cert, notAfter=soon), now=now)))
        self.assertIn("cert-expired", self.ids(cs.tls_findings("example.com", "TLSv1.2", dict(cert, notAfter=past), now=now)))
        self.assertIn("tls-old", self.ids(cs.tls_findings("example.com", "TLSv1.1", cert, now=now)))
        self.assertIn("cert-invalid", self.ids(cs.tls_findings("example.com", None, None, "Hostname mismatch")))

    def test_security_txt(self):
        self.assertIn("security-txt-missing", self.ids(cs.security_txt_findings(404, b"", "text/html")))
        self.assertIn("security-txt-no-expires", self.ids(cs.security_txt_findings(200, b"Contact: x", "text/plain")))
        self.assertIn("security-txt-expired", self.ids(cs.security_txt_findings(200, b"Contact: x\nExpires: 2001-01-01T00:00:00Z", "text/plain")))

    def test_grade_formula_and_caps(self):
        f = lambda i, s: cs.finding(i, s, "t", "d")  # noqa: E731
        self.assertEqual(cs.grade([]), (100, "A+", []))
        self.assertEqual(cs.grade([f("a", "low"), f("a", "low")])[:2], (97, "A+"))  # same id deducts once
        self.assertEqual(cs.grade([f("x", "medium"), f("y", "medium")])[:2], (84, "B"))
        score, letter, capped = cs.grade([f("exposed-git", "critical")])
        self.assertEqual((score, letter, capped), (60, "F", ["exposed-git"]))
        self.assertEqual(cs.grade([f("http-no-redirect", "high")])[1], "B")  # 85 would be A, capped to B


class TlsCaptureTest(unittest.TestCase):
    def test_tls_info_read_before_response(self):
        """getresponse() drops conn.sock on Connection: close, so TLS details must be read before it."""
        from unittest import mock

        class Conn:
            def __init__(self, *a, **k):
                self.sock = mock.Mock(version=lambda: "TLSv1.3", getpeercert=lambda: {"notAfter": "x"})

            def request(self, *a, **k):
                pass

            def getresponse(self):
                self.sock = None
                return mock.Mock(status=200, headers={}, read=lambda n: b"")

            def close(self):
                pass

        with mock.patch.object(cs.http.client, "HTTPSConnection", Conn):
            r = cs.Client().fetch("https://example.test/")
        self.assertEqual(r["tls"]["version"], "TLSv1.3")
        self.assertEqual(r["tls"]["cert"], {"notAfter": "x"})

    def test_bad_cert_keeps_probing_unverified(self):
        from unittest import mock
        calls = []

        def fake_fetch(self, url, method="GET", cap=cs.PROBE_CAP):
            calls.append((url, self.verify))
            if self.verify:
                err = cs.ssl.SSLCertVerificationError("certificate verify failed")
                err.verify_message = "certificate has expired"
                raise err
            body = b"ref: refs/heads/main\n" if url.endswith("/.git/HEAD") else b"<html></html>"
            st = 200 if url.endswith(("/", "/.git/HEAD")) else 404
            return {"url": url, "status": st, "headers": cs.http.client.HTTPMessage(), "body": body,
                    "tls": {"version": "TLSv1.2", "cert": None}}

        with mock.patch.object(cs.Client, "fetch", fake_fetch):
            r = cs.check("https://example.test/")
        ids = {f["id"] for f in r["findings"]}
        self.assertTrue({"cert-expired", "exposed-git"} <= ids)
        self.assertEqual(r["grade"], "F")


if __name__ == "__main__":
    unittest.main()
