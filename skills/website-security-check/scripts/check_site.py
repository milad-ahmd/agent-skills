#!/usr/bin/env python3
"""Grade a website you own or are authorised to test, A+ to F, from passive low-volume checks. Stdlib only.

Usage: check_site.py URL [--json | --md] [--svg card.svg] [--theme dark|light] [--no-credit] [--show-domain]

What it sends: ordinary GET/HEAD requests a browser could make, at most MAX_REQUESTS in total, each with a
10 s timeout and a User-Agent naming this tool. No fuzzing, no payloads, no crawling. It requests the URL
given (following up to 5 redirects on the same host or its www./bare twin), the http:// version once to
see whether it redirects, one random path as a soft-404 baseline, a fixed list of well-known exposed-file
paths at the site root, and /.well-known/security.txt. Probe redirects are never followed.

It never prints the contents of an exposed file or a cookie value: only the path, status and size.

Exit codes: 0 report written (whatever the grade) · 2 invalid URL, or the site could not be reached.
"""
from __future__ import annotations

import argparse
import http.client
import json
import re
import secrets
import socket
import ssl
import sys
import time
import urllib.parse
from html.parser import HTMLParser
from xml.sax.saxutils import escape

TOOL = "website-security-check"
UA = "%s/1.0 (+https://github.com/milad-ahmd/agent-skills; passive check by the site owner)" % TOOL
TIMEOUT = 10
MAX_REQUESTS = 25
MAX_REDIRECTS = 5
BODY_CAP = 512 * 1024   # main page
PROBE_CAP = 64 * 1024   # exposed-file probes
CERT_WARN_DAYS = 21
HSTS_MIN = 15552000     # 180 days

# Heuristic grade formula (documented in SKILL.md). Each distinct finding id deducts its severity's points
# once, however many cookies or URLs it covers; the score maps to a letter; caps then limit the letter.
GRADING = {
    "start": 100,
    "points": {"critical": 40, "high": 15, "medium": 8, "low": 3, "info": 0},
    "letters": [(95, "A+"), (85, "A"), (70, "B"), (55, "C"), (40, "D"), (0, "F")],
    "caps": {  # finding id -> best letter possible while it is present
        "exposed-git": "F", "exposed-env": "F", "exposed-wp-config-backup": "F", "exposed-svn": "F",
        "cert-invalid": "F", "cert-expired": "F", "no-https": "D", "tls-old": "C", "http-no-redirect": "B",
        "exposed-backup": "D", "exposed-server-status": "C", "exposed-phpinfo": "C",
    },
}
ORDER = ["critical", "high", "medium", "low", "info"]
LETTERS = [l for _, l in GRADING["letters"]]


def finding(fid, severity, title, detail, fix=""):
    return {"id": fid, "severity": severity, "title": title, "detail": detail, "fix": fix}


# ---------------------------------------------------------------- network

class Unreachable(Exception):
    pass


class Client:
    """Every request goes through fetch(), which enforces the request budget, timeout and User-Agent."""

    def __init__(self, max_requests=MAX_REQUESTS, timeout=TIMEOUT):
        self.max, self.timeout, self.count, self.log = max_requests, timeout, 0, []
        # Sticky after the first failure, so probes still run on a site with a bad cert or old TLS.
        self.verify, self.legacy = True, False

    def fetch(self, url, method="GET", cap=PROBE_CAP):
        if self.count >= self.max:
            raise RuntimeError("request budget of %d used up" % self.max)
        self.count += 1
        u = urllib.parse.urlsplit(url)
        path = (u.path or "/") + ("?" + u.query if u.query else "")
        if u.scheme == "https":
            ctx = ssl.create_default_context()
            if not self.verify:
                ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
            if self.legacy:  # only to *detect* TLS 1.0/1.1; some OpenSSL builds refuse it regardless
                ctx.minimum_version = ssl.TLSVersion.TLSv1
                try:
                    ctx.set_ciphers("DEFAULT:@SECLEVEL=0")
                except ssl.SSLError:
                    pass
            conn = http.client.HTTPSConnection(u.hostname, u.port or 443, timeout=self.timeout, context=ctx)
        else:
            conn = http.client.HTTPConnection(u.hostname, u.port or 80, timeout=self.timeout)
        self.log.append("%s %s" % (method, url))
        try:
            conn.request(method, path, headers={"User-Agent": UA, "Accept": "*/*", "Connection": "close"})
            tls = None
            if u.scheme == "https":  # read before getresponse(), which drops conn.sock on Connection: close
                tls = {"version": conn.sock.version(), "cert": conn.sock.getpeercert() if self.verify else None}
            resp = conn.getresponse()
            body = b"" if method == "HEAD" else resp.read(cap)
            return {"url": url, "status": resp.status, "headers": resp.headers, "body": body, "tls": tls}
        finally:
            conn.close()


# ---------------------------------------------------------------- pure checks (unit-tested)

def host_matches(cert, host):
    """Hostname check against subjectAltName DNS names (single left-most wildcard label)."""
    names = [v for k, v in cert.get("subjectAltName", ()) if k == "DNS"]
    host = host.lower().rstrip(".")
    for n in names:
        n = n.lower().rstrip(".")
        if n == host:
            return True
        if n.startswith("*.") and "." in host and host.split(".", 1)[1] == n[2:]:
            return True
    return False


def tls_findings(host, version=None, cert=None, error=None, now=None):
    """version: ssl.SSLSocket.version(); cert: getpeercert() dict; error: verification error text."""
    out = []
    if error:
        fid = "cert-expired" if "expired" in error.lower() else "cert-invalid"
        out.append(finding(fid, "critical", "TLS certificate is not trusted",
                           "Browsers will show a warning: %s" % error,
                           "Install a valid certificate for this hostname (e.g. Let's Encrypt) with the full chain."))
    if version and version not in ("TLSv1.2", "TLSv1.3"):
        out.append(finding("tls-old", "high", "Old TLS version negotiated (%s)" % version,
                           "TLS 1.0 and 1.1 are deprecated (RFC 8996).", "Allow only TLS 1.2 and 1.3."))
    if cert:
        if not host_matches(cert, host) and not error:
            out.append(finding("cert-invalid", "critical", "Certificate does not match the hostname",
                               "No subjectAltName covers %s." % host, "Reissue the certificate including this hostname."))
        if cert.get("notAfter"):
            days = int((ssl.cert_time_to_seconds(cert["notAfter"]) - (now or time.time())) // 86400)
            if days < 0:
                out.append(finding("cert-expired", "critical", "Certificate has expired",
                                   "Expired %d days ago." % -days, "Renew it and automate renewal."))
            elif days < CERT_WARN_DAYS:
                out.append(finding("cert-expiring", "medium", "Certificate expires in %d days" % days,
                                   "Renewal should normally happen 30 days ahead.",
                                   "Check that automatic renewal (certbot, ACME client, host) is working."))
    return out


def csp_directives(value):
    d = {}
    for part in value.split(";"):
        bits = part.strip().split()
        if bits and bits[0].lower() not in d:
            d[bits[0].lower()] = [b for b in bits[1:]]
    return d


def header_findings(headers, https=True):
    """headers: any mapping with case-insensitive .get() (http.client.HTTPMessage, or a dict in lower case)."""
    get = lambda k: headers.get(k) if not isinstance(headers, dict) else headers.get(k.lower())  # noqa: E731
    out = []
    hsts = get("Strict-Transport-Security")
    if https:
        if not hsts:
            out.append(finding("hsts-missing", "high", "No Strict-Transport-Security header",
                               "Browsers can still be downgraded to plain HTTP on the first visit.",
                               "Strict-Transport-Security: max-age=31536000; includeSubDomains"))
        else:
            m = re.search(r"max-age\s*=\s*\"?(\d+)", hsts, re.I)
            age = int(m.group(1)) if m else 0
            if age < HSTS_MIN:
                out.append(finding("hsts-short", "medium", "HSTS max-age is short (%d s)" % age,
                                   "Under 180 days (15552000 s) protects only recent visitors.",
                                   "Raise max-age to 31536000 (one year)."))
            if "includesubdomains" not in hsts.lower():
                out.append(finding("hsts-no-subdomains", "low", "HSTS lacks includeSubDomains",
                                   "Subdomains can still be reached over HTTP.",
                                   "Add includeSubDomains once every subdomain serves HTTPS."))
    csp = get("Content-Security-Policy")
    d = csp_directives(csp) if csp else {}
    if not csp:
        extra = " (a Report-Only policy is set, which enforces nothing)" if get("Content-Security-Policy-Report-Only") else ""
        out.append(finding("csp-missing", "medium", "No Content-Security-Policy",
                           "No browser-enforced limit on where scripts may load from%s." % extra,
                           "Start with a policy that fits the site, e.g. default-src 'self'; then test and tighten."))
    else:
        src = d.get("script-src", d.get("default-src"))
        weak = []
        if src is not None:
            low = [s.lower() for s in src]
            has_nonce = any(s.startswith(("'nonce-", "'sha256-", "'sha384-", "'sha512-")) for s in low)
            if "'unsafe-inline'" in low and not has_nonce:  # a nonce or hash makes CSP2+ browsers ignore it
                weak.append("'unsafe-inline'")
            if "'unsafe-eval'" in low:
                weak.append("'unsafe-eval'")
            if any(s in ("*", "http:", "https:", "data:") for s in low):
                weak.append("wildcard or scheme-only sources")
        else:
            weak.append("no script-src or default-src")
        if weak:
            out.append(finding("csp-weak", "low", "CSP allows %s for scripts" % ", ".join(weak),
                               "The policy is present but weaker against injected scripts.",
                               "Replace inline scripts with nonces or hashes and drop broad sources."))
    if (get("X-Content-Type-Options") or "").strip().lower() != "nosniff":
        out.append(finding("nosniff-missing", "low", "X-Content-Type-Options: nosniff not set",
                           "Browsers may MIME-sniff responses.", "X-Content-Type-Options: nosniff"))
    xfo = (get("X-Frame-Options") or "").strip().upper()
    if "frame-ancestors" not in d and xfo not in ("DENY", "SAMEORIGIN"):
        out.append(finding("framing-allowed", "medium", "Page can be framed by other sites",
                           "No CSP frame-ancestors and no X-Frame-Options: clickjacking is possible.",
                           "Content-Security-Policy: frame-ancestors 'self' (or X-Frame-Options: DENY)"))
    rp = (get("Referrer-Policy") or "").strip().lower()
    if not rp:
        out.append(finding("referrer-policy-missing", "low", "No Referrer-Policy",
                           "Modern browsers default to strict-origin-when-cross-origin; setting it makes that explicit.",
                           "Referrer-Policy: strict-origin-when-cross-origin"))
    elif "unsafe-url" in rp or rp.endswith("no-referrer-when-downgrade"):
        out.append(finding("referrer-policy-weak", "low", "Referrer-Policy sends full URLs (%s)" % rp,
                           "Paths and query strings leak to other sites.", "Referrer-Policy: strict-origin-when-cross-origin"))
    if not get("Permissions-Policy"):
        out.append(finding("permissions-policy-missing", "low", "No Permissions-Policy",
                           "Browser features (camera, geolocation...) are not explicitly turned off.",
                           "Permissions-Policy: camera=(), microphone=(), geolocation=()"))
    for h in ("Server", "X-Powered-By", "X-AspNet-Version"):
        v = get(h)
        if v and re.search(r"\d+\.\d+", v):
            out.append(finding("version-leak", "low", "%s header reveals a version" % h,
                               "%s: %s helps attackers match known CVEs." % (h, v[:60]),
                               "Hide it (nginx: server_tokens off; Apache: ServerTokens Prod; Express: helmet)."))
    return out


SESSIONISH = re.compile(r"sess|sid|auth|token|jwt|login|remember|csrf|xsrf", re.I)


def parse_cookie(set_cookie):
    """Return (name, {attr_lower: value}). The cookie value is dropped on purpose and never kept."""
    parts = [p.strip() for p in set_cookie.split(";")]
    name = parts[0].split("=", 1)[0].strip()
    attrs = {}
    for p in parts[1:]:
        k, _, v = p.partition("=")
        if k:
            attrs[k.strip().lower()] = v.strip()
    return name, attrs


def cookie_findings(set_cookies, https=True):
    no_secure, no_httponly_sess, no_httponly, no_samesite, none_insecure = [], [], [], [], []
    for sc in set_cookies:
        name, a = parse_cookie(sc)
        if https and "secure" not in a:
            no_secure.append(name)
        if "httponly" not in a:
            (no_httponly_sess if SESSIONISH.search(name) else no_httponly).append(name)
        ss = a.get("samesite", "").lower()
        if not ss:
            no_samesite.append(name)
        elif ss == "none" and "secure" not in a:
            none_insecure.append(name)
    out = []
    j = lambda names: ", ".join(sorted(set(names))[:6])  # noqa: E731
    if no_secure:
        out.append(finding("cookie-no-secure", "medium", "Cookies without Secure: %s" % j(no_secure),
                           "They can be sent over plain HTTP.", "Add the Secure attribute."))
    if no_httponly_sess:
        out.append(finding("cookie-session-no-httponly", "medium",
                           "Session-looking cookies without HttpOnly: %s" % j(no_httponly_sess),
                           "Injected scripts could read them.", "Add HttpOnly unless JavaScript must read the cookie."))
    if no_httponly:
        out.append(finding("cookie-no-httponly", "info", "Cookies without HttpOnly: %s" % j(no_httponly),
                           "Fine if JavaScript needs them (e.g. a theme or consent cookie).", "Add HttpOnly if scripts don't read it."))
    if none_insecure:
        out.append(finding("cookie-samesite-none-insecure", "medium", "SameSite=None without Secure: %s" % j(none_insecure),
                           "Browsers reject these cookies.", "Add Secure, or use SameSite=Lax."))
    if no_samesite:
        out.append(finding("cookie-no-samesite", "low", "Cookies without SameSite: %s" % j(no_samesite),
                           "Browser defaults vary.", "Set SameSite=Lax (or Strict) explicitly."))
    return out


class _Refs(HTMLParser):
    def __init__(self):
        super().__init__()
        self.refs = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in ("script", "iframe") and a.get("src"):
            self.refs.append((tag, a["src"]))
        elif tag == "link" and a.get("href") and "stylesheet" in (a.get("rel") or "").lower():
            self.refs.append(("stylesheet", a["href"]))


def mixed_content(html):
    p = _Refs()
    try:
        p.feed(html)
    except Exception:  # malformed HTML: report what was parsed
        pass
    hits = [(t, u) for t, u in p.refs if u.strip().lower().startswith("http://")]
    if not hits:
        return []
    return [finding("mixed-content", "medium", "%d script/style/iframe URL(s) use http://" % len(hits),
                    "Browsers block these on an HTTPS page, e.g. %s %s" % (hits[0][0], hits[0][1][:80]),
                    "Change them to https:// (or protocol-relative to the same host).")]


def security_txt_findings(status, body, content_type, now=None):
    if status != 200 or "html" in (content_type or "").lower() or not re.search(rb"(?im)^contact:", body or b""):
        return [finding("security-txt-missing", "low", "No /.well-known/security.txt",
                        "Researchers have no published way to report a problem (RFC 9116).",
                        "Publish Contact: and Expires: lines at /.well-known/security.txt")]
    m = re.search(rb"(?im)^expires:\s*(\S+)", body)
    if not m:
        return [finding("security-txt-no-expires", "low", "security.txt has no Expires field",
                        "RFC 9116 requires Expires.", "Add Expires: <ISO 8601 date under a year ahead>")]
    try:
        exp = time.mktime(time.strptime(m.group(1).decode()[:19], "%Y-%m-%dT%H:%M:%S"))
    except ValueError:
        return [finding("security-txt-no-expires", "low", "security.txt Expires is not a valid date",
                        "RFC 9116 wants an ISO 8601 date-time.", "Expires: 2027-12-31T23:59:59Z")]
    if exp < (now or time.time()):
        return [finding("security-txt-expired", "low", "security.txt has expired",
                        "Its Expires date is in the past.", "Update Expires: to a date under a year ahead.")]
    return []


def grade(findings):
    """Return (score, letter, cap_reasons). Heuristic: see GRADING."""
    seen = {}
    for f in findings:
        seen.setdefault(f["id"], f["severity"])
    score = max(0, GRADING["start"] - sum(GRADING["points"][s] for s in seen.values()))
    by_score = next(l for t, l in GRADING["letters"] if score >= t)
    caps = [(GRADING["caps"][i], i) for i in seen if i in GRADING["caps"]]
    letter = max([by_score] + [c for c, _ in caps], key=LETTERS.index)
    return score, letter, sorted(i for c, i in caps if c == letter != by_score)


# ---------------------------------------------------------------- exposed files

def _not_html(r):
    ct = (r["headers"].get("Content-Type") or "").lower()
    return "html" not in ct and not r["body"].lstrip()[:15].lower().startswith((b"<!doctype", b"<html"))


SIGS = {  # GET probes: status 200 + content signature + not identical to the random-path baseline
    "/.git/HEAD": ("exposed-git", "critical", lambda r: re.match(rb"(ref: refs/|[0-9a-f]{40}\s*$)", r["body"]) is not None),
    "/.env": ("exposed-env", "critical", lambda r: _not_html(r) and len(re.findall(rb"(?m)^\s*[A-Z][A-Z0-9_]*\s*=", r["body"])) >= 2),
    "/.DS_Store": ("exposed-ds-store", "medium", lambda r: r["body"][:8] == b"\x00\x00\x00\x01Bud1"),
    "/wp-config.php.bak": ("exposed-wp-config-backup", "critical", lambda r: b"DB_NAME" in r["body"] or b"<?php" in r["body"][:200]),
    "/server-status": ("exposed-server-status", "high", lambda r: b"Apache Server Status" in r["body"]),
    "/phpinfo.php": ("exposed-phpinfo", "high", lambda r: b"phpinfo()" in r["body"] or b"PHP Version" in r["body"]),
    "/.svn/entries": ("exposed-svn", "critical", lambda r: _not_html(r) and re.match(rb"\d+\s*\n", r["body"]) is not None),
}
HEAD_PROBES = ["/backup.zip", "/backup.sql"]  # HEAD only: status + content type, never downloaded
WHAT = {
    "exposed-git": "the whole source history (and any secrets ever committed) can be downloaded",
    "exposed-env": "environment variables, usually credentials",
    "exposed-ds-store": "a macOS folder index that lists file names",
    "exposed-wp-config-backup": "a WordPress config backup with database credentials",
    "exposed-server-status": "Apache's live request status page",
    "exposed-phpinfo": "the full PHP configuration",
    "exposed-svn": "Subversion metadata",
    "exposed-backup": "a backup archive or SQL dump",
}


def exposed_findings(client, origin, baseline):
    out = []
    base_body = baseline["body"] if baseline and baseline["status"] == 200 else None
    for path, (fid, sev, sig) in SIGS.items():
        r = client.fetch(origin + path)
        if r["status"] == 200 and sig(r) and r["body"] != base_body and not (base_body is not None and sig(baseline)):
            size = r["headers"].get("Content-Length") or (str(len(r["body"])) + ("+" if len(r["body"]) >= PROBE_CAP else ""))
            out.append(finding(fid, sev, "%s is publicly reachable" % path,
                               "HTTP 200, %s bytes: %s. Contents not shown." % (size, WHAT[fid]),
                               "Block it at the web server or remove it from the web root; rotate anything it contained."))
    base_ct = (baseline["headers"].get("Content-Type") or "").split(";")[0].lower() if baseline else ""
    for path in HEAD_PROBES:
        r = client.fetch(origin + path, method="HEAD")
        ct = (r["headers"].get("Content-Type") or "").split(";")[0].lower()
        if r["status"] == 200 and "html" not in ct and not (baseline and baseline["status"] == 200 and ct == base_ct):
            out.append(finding("exposed-backup", "high", "%s is publicly reachable" % path,
                               "HTTP 200 to HEAD, %s, %s bytes: %s. Not downloaded."
                               % (ct or "no content type", r["headers"].get("Content-Length", "unknown"), WHAT["exposed-backup"]),
                               "Delete it from the web root and keep backups outside it."))
    return out


# ---------------------------------------------------------------- orchestration

def twin_hosts(host):
    return {host, host[4:] if host.startswith("www.") else "www." + host}


def validate(url):
    u = urllib.parse.urlsplit(url.strip())
    if u.scheme not in ("http", "https") or not u.hostname:
        raise ValueError("give a full http:// or https:// URL, e.g. https://example.com/")
    try:
        u.port
    except ValueError as e:
        raise ValueError(str(e))
    return u


def check(url, client=None, now=None):
    u = validate(url)
    client = client or Client()
    host = u.hostname
    findings, notes = [], []
    https_given = u.scheme == "https"

    # 1. does plain HTTP redirect to HTTPS?
    http_url = urllib.parse.urlunsplit(("http", u.netloc, u.path or "/", u.query, ""))
    http_redirect, http_reachable = None, True
    if https_given:
        try:
            r = client.fetch(http_url, cap=0)
            loc = r["headers"].get("Location") or ""
            http_redirect = r["status"] in (301, 302, 307, 308) and urllib.parse.urljoin(http_url, loc).startswith("https://")
        except (OSError, http.client.HTTPException):
            http_reachable = False
            notes.append("Port 80 did not answer, so there is no HTTP-to-HTTPS redirect to check.")

    # 2. the page itself, following redirects on the same host (or its www twin)
    tls_error, tls = None, None
    cur, resp = urllib.parse.urlunsplit(u._replace(fragment="")), None
    for _ in range(MAX_REDIRECTS + 1):
        resp = None
        while resp is None:  # at most one retry per kind: unverified cert, then legacy TLS
            try:
                resp = client.fetch(cur, cap=BODY_CAP)
            except ssl.SSLCertVerificationError as e:
                if not client.verify:
                    raise Unreachable("TLS handshake with %s failed: %s" % (cur, e))
                tls_error = getattr(e, "verify_message", None) or str(e)
                client.verify = False
            except ssl.SSLError as e:
                if client.legacy:
                    raise Unreachable("TLS handshake with %s failed: %s" % (cur, e))
                client.legacy = True
            except (OSError, http.client.HTTPException, RuntimeError) as e:
                raise Unreachable("could not reach %s: %s" % (cur, e))
        if resp["tls"]:
            tls = resp["tls"]
        if resp["status"] in (301, 302, 303, 307, 308) and resp["headers"].get("Location"):
            nxt = urllib.parse.urljoin(cur, resp["headers"]["Location"])
            n = urllib.parse.urlsplit(nxt)
            if cur.startswith("http://") and nxt.startswith("https://") and n.hostname in twin_hosts(host):
                http_redirect = True if http_redirect is None else http_redirect
            if n.hostname not in twin_hosts(host) or n.scheme not in ("http", "https"):
                notes.append("Redirects to another host (%s); checked the redirect response only. "
                             "Rerun on that URL if you own it." % n.hostname)
                break
            cur = nxt
            continue
        break
    final = urllib.parse.urlsplit(resp["url"])
    is_https = final.scheme == "https"

    # 3. HTTPS and TLS
    if not is_https:
        findings.append(finding("no-https", "critical", "Site is served over plain HTTP",
                                "Everything, including cookies and form data, travels unencrypted.",
                                "Get a free certificate (Let's Encrypt, or the host's built-in HTTPS) and redirect HTTP to HTTPS."))
    else:
        if https_given and http_reachable and not http_redirect:
            findings.append(finding("http-no-redirect", "high", "http:// does not redirect to https://",
                                    "Visitors who type the bare domain stay on plain HTTP.",
                                    "Return a 301 from http:// to the same https:// URL."))
        findings += tls_findings(final.hostname, (tls or {}).get("version"), (tls or {}).get("cert"), tls_error, now)
        if not tls:
            notes.append("TLS details could not be read, so certificate expiry and version were not checked.")

    # 4. headers, cookies, mixed content on the final response
    findings += header_findings(resp["headers"], is_https)
    findings += cookie_findings(resp["headers"].get_all("Set-Cookie") or [], is_https)
    if is_https:
        findings += mixed_content(resp["body"].decode("utf-8", "replace"))

    # 5. exposed files at the site root, against a random-path baseline (soft-404 guard)
    origin = "%s://%s" % (final.scheme, final.netloc)
    try:
        baseline = client.fetch(origin + "/wsc-baseline-" + secrets.token_hex(8))
    except (OSError, http.client.HTTPException):
        baseline = None
    try:
        findings += exposed_findings(client, origin, baseline)
        root = resp if (final.path or "/") == "/" else client.fetch(origin + "/")
        if root["status"] == 200 and re.search(rb"<title>\s*Index of /", root["body"][:4096], re.I):
            findings.append(finding("directory-listing", "medium", "Directory listing is on at /",
                                    "Anyone can browse the file list.", "nginx: autoindex off; Apache: Options -Indexes"))
        st = client.fetch(origin + "/.well-known/security.txt")
        findings += security_txt_findings(st["status"], st["body"], st["headers"].get("Content-Type"), now)
    except (OSError, http.client.HTTPException, RuntimeError) as e:
        notes.append("Some file checks did not finish: %s" % e)

    findings.sort(key=lambda f: ORDER.index(f["severity"]))
    score, letter, capped_by = grade(findings)
    return {"url": url, "final_url": resp["url"], "status": resp["status"], "host": host,
            "tls_version": (tls or {}).get("version"), "score": score, "grade": letter, "capped_by": capped_by,
            "findings": findings, "notes": notes, "requests": client.count,
            "formula": "heuristic: 100 minus points per distinct finding %s; caps %s"
                       % (GRADING["points"], GRADING["caps"])}


# ---------------------------------------------------------------- output

ICON = {"critical": "CRIT", "high": "HIGH", "medium": "MED ", "low": "LOW ", "info": "INFO"}


def as_text(r):
    out = ["Website security check: %s" % r["final_url"],
           "Grade %s (score %d/100)%s" % (r["grade"], r["score"],
                                          " - capped by " + ", ".join(r["capped_by"]) if r["capped_by"] else ""),
           "TLS: %s" % (r["tls_version"] or "none (plain HTTP or not read)"), ""]
    for f in r["findings"]:
        out.append("[%s] %s" % (ICON[f["severity"]], f["title"]))
        out.append("       %s" % f["detail"])
        if f["fix"]:
            out.append("       fix: %s" % f["fix"])
    if not r["findings"]:
        out.append("No findings.")
    for n in r["notes"]:
        out.append("note: " + n)
    out.append("")
    out.append("%d requests. Grade is a heuristic, not a penetration test." % r["requests"])
    return "\n".join(out)


def as_md(r):
    out = ["# Website security check: %s" % r["grade"], "",
           "**%s** scored %d/100%s." % (r["final_url"], r["score"],
                                       " (capped by %s)" % ", ".join(r["capped_by"]) if r["capped_by"] else ""), "",
           "| Severity | Finding | Fix |", "|---|---|---|"]
    out += ["| %s | %s | %s |" % (f["severity"], f["title"].replace("|", "\\|"), f["fix"].replace("|", "\\|"))
            for f in r["findings"]]
    out += [""] + ["> " + n for n in r["notes"]]
    out.append("_Heuristic grade from %d passive requests, not a penetration test._" % r["requests"])
    return "\n".join(out)


THEMES = {
    "dark": {"bg": "#111318", "panel": "#1c1f27", "fg": "#f4f4f5", "muted": "#a1a1aa"},
    "light": {"bg": "#faf7f2", "panel": "#efe9df", "fg": "#18181b", "muted": "#52525b"},
}
GRADE_COLOR = {"A+": "#16a34a", "A": "#22c55e", "B": "#84cc16", "C": "#eab308", "D": "#f97316", "F": "#ef4444"}
FONT = "Inter, 'Helvetica Neue', Arial, sans-serif"
CREDIT = "made with github.com/milad-ahmd/agent-skills"


def fit(s, n):
    return s if len(s) <= n else s[: n - 1].rstrip() + "\u2026"


def svg_card(r, theme="dark", show_domain=False, credit=True):
    t = THEMES[theme]
    label = r["host"] if show_domain else "my site"
    el = ['<rect width="1200" height="630" fill="%s"/>' % t["bg"],
          '<rect x="0" y="0" width="12" height="630" fill="%s"/>' % GRADE_COLOR[r["grade"]]]

    def text(x, y, body, size, color, weight="400", anchor="start"):
        el.append('<text x="%d" y="%d" font-size="%d" font-weight="%s" fill="%s" text-anchor="%s">%s</text>'
                  % (x, y, size, weight, color, anchor, escape(body)))

    text(60, 80, "WEBSITE SECURITY CHECK", 24, t["muted"], "700")
    text(60, 130, fit(label, 40), 40, t["fg"], "800")
    el.append('<rect x="60" y="170" width="300" height="300" rx="28" fill="%s"/>' % t["panel"])
    text(210, 375, r["grade"], 180, GRADE_COLOR[r["grade"]], "900", "middle")
    text(210, 440, "score %d/100" % r["score"], 26, t["muted"], "400", "middle")
    top = [f for f in r["findings"] if f["severity"] != "info"][:3]
    text(420, 210, "Top issues" if top else "No issues found", 30, t["fg"], "700")
    for i, f in enumerate(top):
        y = 270 + i * 70
        el.append('<circle cx="432" cy="%d" r="8" fill="%s"/>' % (y - 9, GRADE_COLOR["F"] if f["severity"] in ("critical", "high") else GRADE_COLOR["C"]))
        text(452, y, fit(f["title"], 46), 26, t["fg"])
    text(60, 580, "HTTPS, TLS, headers, cookies, exposed files  \u00b7  passive check, heuristic grade", 20, t["muted"])
    if credit:
        el.append('<text x="1160" y="44" font-size="16" fill="#71717a" text-anchor="end">%s</text>' % CREDIT)
    title = "Website security grade %s for %s" % (r["grade"], label)
    return ('<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="630" viewBox="0 0 1200 630" '
            'font-family="%s">\n<title>%s</title>\n%s\n</svg>\n' % (escape(FONT, {'"': "&quot;"}), escape(title), "\n".join(el)))


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                epilog="Exit codes: 0 report written, 2 invalid URL or unreachable site.")
    p.add_argument("url")
    fmt = p.add_mutually_exclusive_group()
    fmt.add_argument("--json", action="store_true")
    fmt.add_argument("--md", action="store_true")
    p.add_argument("--svg", metavar="FILE", help="also write a 1200x630 grade card")
    p.add_argument("--theme", choices=sorted(THEMES), default="dark")
    p.add_argument("--no-credit", action="store_true", help="leave the \"made with agent-skills\" line off the card")
    p.add_argument("--show-domain", action="store_true", help="put the domain on the card (default: \"my site\")")
    a = p.parse_args(argv)
    try:
        r = check(a.url)
    except ValueError as e:
        print("error: %s" % e, file=sys.stderr)
        return 2
    except Unreachable as e:
        print("error: %s" % e, file=sys.stderr)
        return 2
    if a.svg:
        with open(a.svg, "w", encoding="utf-8") as fh:
            fh.write(svg_card(r, a.theme, a.show_domain, not a.no_credit))
        if a.show_domain and any(f["severity"] in ("critical", "high") for f in r["findings"]):
            print("warning: the card names the domain while critical/high issues are open; fix them before sharing it.",
                  file=sys.stderr)
    print(json.dumps(r, indent=2) if a.json else as_md(r) if a.md else as_text(r))
    return 0


if __name__ == "__main__":
    sys.exit(main())
