#!/usr/bin/env python3
"""Map every API route with its authentication, roles and rate limiting, then flag broken access control.
Stdlib only, read-only: it never imports, executes or writes anything it reads.

Usage: python3 audit_routes.py [path] [--json | --md | --csv] [--no-table] [--fail-on LEVEL] [--allowlist FILE]
  path         project root (default: .)
  --allowlist  routes the user confirmed are meant to be public (default: <path>/.api-auth-public).
               One per line: `[METHOD] /path`, `*` wildcards, `#` comments. Any param syntax matches any other.
  --fail-on    lowest severity that makes the exit code 1: critical|high|medium|low|info (default: medium)
  --json/--md/--csv  machine output: full JSON, markdown route inventory, or CSV route table
  --no-table   text mode: print findings only

Exit codes: 0 nothing at or above --fail-on · 1 findings at or above it · 2 no routes found

Frameworks: Express, Fastify, Koa, Next.js route handlers, NestJS, FastAPI, Flask, Django/DRF, ASP.NET Core
(controllers and minimal APIs), Spring (best effort). Everything is pattern matching on source text, so
auth wired up in ways it doesn't recognise shows as `none` or `unknown`. A clean run proves nothing:
static analysis can't show that authorization is correct, only where it is visibly missing.
"""
import argparse
import bisect
import csv
import fnmatch
import io
import json
import os
import re
import sys
from collections import Counter, defaultdict

SEV = ["critical", "high", "medium", "low", "info"]
ICON = {"critical": "🔴", "high": "🟠", "medium": "🟡", "low": "🔵", "info": "⚪"}
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "env", "vendor", "__pycache__", "dist", "build", "bin", "obj",
             ".next", "out", "target", "coverage", ".nuxt", ".svelte-kit", "site-packages", ".tox", "migrations"}
EXTS = {".js", ".mjs", ".cjs", ".ts", ".mts", ".cts", ".jsx", ".tsx", ".py", ".cs", ".java", ".kt"}
MAX_BYTES = 2_000_000
TEST_PATH = re.compile(r"(?i)(^|/)(tests?|__tests__|__mocks__|specs?|e2e|fixtures?|testdata|[^/]*\.tests?|[^/]*tests)(/|$)"
                       r"|\.(test|spec|stories)\.[cm]?[jt]sx?$|(^|/)test_[^/]*\.py$|_tests?\.py$|(^|/)conftest\.py$|tests?\.cs$")
WRITE = {"POST", "PUT", "PATCH", "DELETE", "ANY"}

# --- name classification (heuristics, tune with the "unclassified" list the report prints) ---------
NOT_AUTH = re.compile(r"(?i)csrf|cors|helmet|valid|body|json|parse|logger|logging|compress|multer|upload|cache|static|morgan|swagger|i18n")
PUBLIC_RX = re.compile(r"(?i)^@?(public|is_?public|allow_?anonymous|anonymous|skip_?auth|no_?auth|unprotected|public_?route|allow_?any|"
                       r"permit_?all|login_not_required|optional_?auth\w*|auth_?optional|unauthenticated)$")
RL_RX = re.compile(r"(?i)rate_?limit|limiter|throttl|slow_?down|brute|ratelimit")
ROLE_RX = re.compile(r"(?i)role|permission|perms?\b|admin|authori[sz]|polic(y|ies)|ability|casl|\bacl\b|rbac|is_?staff|superuser|"
                     r"privilege|has_?scope|require_?scope|claim|staff_member")
AUTH_RX = re.compile(r"(?i)auth|jwt|login_?required|logged_?in|session|passport|bearer|protect|require_?(user|login|session)|"
                     r"current_?(user|token|account|principal)|guard|clerk|firebase|cognito|api_?key|principal|oauth|is_?authenticated|"
                     r"ensure_?(auth|logged|user)|verify_?(token|jwt|user|session|auth|access|key)|access_?token|_token\b|token_required|"
                     r"signed_?in|keycloak|supabase|okta|auth0|check_?token|tokens?_?check|validate_?token")
SKIP_THROTTLE = re.compile(r"(?i)^skip_?throttle$|^disable_?rate_?limiting$")


def classify(name):
    """'public' | 'rl' | 'role' | 'auth' | None for a middleware / guard / decorator / attribute name."""
    base = name.split("(")[0].strip().lstrip("@")
    if PUBLIC_RX.match(base.split(".")[-1]):
        return "public"
    if SKIP_THROTTLE.match(base.split(".")[-1]):
        return None
    if RL_RX.search(base):
        return "rl"
    if NOT_AUTH.search(base) and not re.search(r"(?i)auth|jwt|guard", base):
        return None
    if ROLE_RX.search(base):
        return "role"
    if AUTH_RX.search(base):
        return "auth"
    return None


# --- paths and words ------------------------------------------------------------------------------
PARAM_RX = re.compile(r":(\w+)\??|\{\*{0,2}(\w+)(?::[^}]*)?\??\}|<(?:\w+:)?(\w+)>|\[\.{0,3}(\w+)\]|\(\?P<(\w+)>[^)]*\)")
ID_NAME = re.compile(r"(?i)(^|_)(id|pk|uuid|guid|slug|key)$|[a-z](Id|ID|Uuid|Key)$")


def path_params(p):
    return [next(g for g in m.groups() if g) for m in PARAM_RX.finditer(p or "")]


def id_params(p):
    return [x for x in path_params(p) if ID_NAME.search(x)]


def norm_path(p):
    p = PARAM_RX.sub("{}", p or "/").lower()
    p = re.sub(r"/+", "/", "/" + p.strip("/^$"))
    return p if p == "/" else p.rstrip("/")


def join(*parts):
    out = "/".join(x.strip("/") for x in parts if x and x.strip("/"))
    return "/" + out


def words(s):
    s = PARAM_RX.sub(" ", s or "")
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", s)
    return re.findall(r"[a-z0-9]+", s.lower())


AUTH_FLOW = {"login", "logon", "signin", "signup", "register", "registration", "logout", "signout", "token", "tokens", "refresh",
             "otp", "password", "passwords", "passwd", "forgot", "reset", "verify", "verification", "confirm", "callback", "oauth",
             "sso", "saml", "oidc", "webhook", "webhooks", "health", "healthz", "ready", "readiness", "live", "liveness", "metrics",
             "ping", "status", "version", "docs", "swagger", "openapi", "magic", "2fa", "mfa", "totp", "captcha", "csrf", "public"}
RL_WORDS = {"login", "logon", "signin", "signup", "register", "registration", "password", "passwords", "passwd", "forgot",
            "reset", "otp", "2fa", "mfa", "totp", "verify", "verification", "magic", "passcode"}
RL_PUBLIC_WORDS = RL_WORDS | {"token", "tokens", "refresh"}  # "tokens" is often a resource name once you are signed in
RL_SIGNED_IN_WORDS = {"login", "logon", "signin", "password", "passwords", "passwd", "reset", "otp", "2fa", "mfa", "totp", "passcode"}  # still guessable after login
SENSITIVE = {"admin", "admins", "user", "users", "account", "accounts", "profile", "payment", "payments", "billing", "invoice",
             "invoices", "order", "orders", "export", "exports", "delete", "remove", "download", "report", "reports", "internal",
             "debug", "config", "settings", "secret", "secrets", "key", "keys", "patient", "patients", "customer", "customers",
             "transaction", "transactions", "wallet", "refund", "refunds", "upload", "backup", "impersonate", "member", "members"}
ADMIN_STRONG = {"admin", "admins", "superuser", "backoffice", "sudo", "impersonate", "sysadmin", "internal"}
ADMIN_WRITE = {"manage", "management", "roles", "permissions", "tenants"}


STEMS = ("login", "signin", "signup", "password", "otp", "oauth", "webhook", "hook", "callback", "logout", "passcode")


def has_phrase(ws, wanted):
    joined = {a + b for a, b in zip(ws, ws[1:])}
    if (set(ws) | joined) & wanted:
        return True
    # glued words such as `loginwithcode` or `resetpassword`
    return any(s in w for w in ws for s in STEMS if s in wanted or (s in ("hook", "webhook", "callback") and "webhook" in wanted))


# --- source helpers -------------------------------------------------------------------------------
STR_C = re.compile(r"//|/\*|[\"'`]")
STR_PY = re.compile(r"#|'''|\"\"\"|['\"]")


def end_str(t, i, verbatim=False):
    q, j, n = t[i], i + 1, len(t)
    while j < n:
        c = t[j]
        if c == "\\" and not verbatim:
            j += 2
            continue
        if c == q:
            if verbatim and j + 1 < n and t[j + 1] == q:
                j += 2
                continue
            return j + 1
        if c == "\n" and q != "`" and not verbatim:
            return j
        j += 1
    return n


def blank(s):
    return re.sub(r"[^\n]", " ", s)


def strip_comments(t, py=False):
    out, i, n = [], 0, len(t)
    rx = STR_PY if py else STR_C
    while i < n:
        m = rx.search(t, i)
        if not m:
            out.append(t[i:])
            break
        k, tok = m.start(), m.group()
        out.append(t[i:k])
        if tok in ("//", "#"):
            j = t.find("\n", k)
            j = n if j < 0 else j
            out.append(" " * (j - k))
        elif tok == "/*":
            j = t.find("*/", k + 2)
            j = n if j < 0 else j + 2
            out.append(blank(t[k:j]))
        elif tok in ("'''", '"""'):
            j = t.find(tok, k + 3)
            j = n if j < 0 else j + 3
            out.append(t[k:j])
        else:
            j = end_str(t, k, verbatim=not py and k > 0 and t[k - 1] == "@")
            out.append(t[k:j])
        i = j
    return "".join(out)


BAL = re.compile(r"[()\[\]{}\"'`]")


def close_of(t, i, end=None):
    """Index just past the bracket matching t[i] (string-aware)."""
    depth, j, n = 0, i, len(t) if end is None else end
    while j < n:
        m = BAL.search(t, j, n)
        if not m:
            return n
        c, k = m.group(), m.start()
        if c in "\"'`":
            j = end_str(t, k, k > 0 and t[k - 1] == "@")
            continue
        depth += 1 if c in "([{" else -1
        if depth == 0:
            return k + 1
        j = k + 1
    return n


def split_args(s):
    out, cur, i, n = [], 0, 0, len(s)
    while i < n:
        c = s[i]
        if c in "([{":
            i = close_of(s, i)
            continue
        if c in "\"'`":
            i = end_str(s, i)
            continue
        if c == ",":
            out.append(s[cur:i].strip())
            cur = i + 1
        i += 1
    tail = s[cur:].strip()
    return [x for x in out + [tail] if x]


STR_LIT = re.compile(r"""^\s*(?:r|f|rf|fr|u|b)?(["'`])(.*?)\1\s*$""", re.S)


def lit(s):
    m = STR_LIT.match(s or "")
    return m.group(2) if m else None


def strings_in(s):
    return [m.group(2) for m in re.finditer(r"""(["'`])((?:\\.|(?!\1).)*)\1""", s or "")]


class Src:
    def __init__(self, path, rel, raw):
        self.path, self.rel = path, rel
        self.ext = os.path.splitext(path)[1].lower()
        self.py = self.ext == ".py"
        self.raw = raw
        self.text = strip_comments(raw, self.py)
        self.nl = [m.start() for m in re.finditer("\n", self.text)]

    def line(self, idx):
        return bisect.bisect_left(self.nl, idx) + 1


def segments(t, start, end):
    """Top-level statements of a brace language between start and end: (seg_start, block_start|None, seg_end)."""
    i = seg = start
    rx = re.compile(r"[;{(\[\"'`]")
    while i < end:
        m = rx.search(t, i, end)
        if not m:
            break
        c, k = m.group(), m.start()
        if c == ";":
            yield seg, None, k + 1
            seg = i = k + 1
        elif c == "{":
            e = close_of(t, k, end)
            yield seg, k, e
            seg = i = e
        elif c in "([":
            i = close_of(t, k, end)
        else:
            i = end_str(t, k, k > 0 and t[k - 1] == "@")
    if t[seg:end].strip():
        yield seg, None, end


def lead_decorators(t, i, end, csharp):
    """Parse leading @Deco(args) / [Attr(args), ...] at t[i:]. Returns ([(name, args)], index after them)."""
    out = []
    while True:
        m = re.compile(r"\s*").match(t, i, end)
        i = m.end()
        if i >= end:
            break
        if csharp and t[i] == "[":
            j = close_of(t, i, end)
            for part in split_args(t[i + 1:j - 1]):
                am = re.match(r"(?:\w+\s*:\s*)?([\w.]+)\s*(?:<[^()]*>)?\s*(\((.*)\))?\s*$", part, re.S)
                if am:
                    out.append((am.group(1).split(".")[-1], am.group(3) or ""))
            i = j
        elif not csharp and t[i] == "@" and not t.startswith("@interface", i):
            am = re.compile(r"@([\w.]+)\s*").match(t, i, end)
            if not am:
                break
            i = am.end()
            args = ""
            if i < end and t[i] == "(":
                j = close_of(t, i, end)
                args, i = t[i + 1:j - 1], j
            out.append((am.group(1), args))
        else:
            break
    return out, i


SIG = re.compile(r"(\w+)\s*(?:<[^(){};]*>)?\s*\(")


def member(t, s, b, e, csharp):
    """A class member segment -> dict(decos, name, params, body, at) or None if not a method."""
    decos, i = lead_decorators(t, s, e, csharp)
    stop = b if b is not None else e
    m = SIG.search(t, i, stop)
    if not m or re.search(r"=>|=(?!=)", t[i:m.start()]):
        return None
    if m.group(1) in ("if", "for", "while", "switch", "catch", "using", "return", "new", "lock"):
        return None
    p0 = m.end() - 1
    p1 = close_of(t, p0, e)
    return {"decos": decos, "name": m.group(1), "params": t[p0 + 1:p1 - 1], "body": t[p1:e], "at": m.start(1)}


def classes(t, start=0, end=None, csharp=False):
    """Yield class dicts: name, decos, base, body_start, body_end, at."""
    end = len(t) if end is None else end
    for s, b, e in segments(t, start, end):
        if b is None:  # bodyless declaration: `public sealed class X : AuthorizeAttribute;`
            cm = re.search(r"\b(?:class|record)\s+(\w+)", t[s:e])
            if cm:
                decos, _ = lead_decorators(t, s, s + cm.start(), csharp)
                bm = re.match(r"\s*(?:\([^)]*\))?\s*(?:extends\s+|:\s*)([\w.]+)", t[s + cm.end():e])
                yield {"name": cm.group(1), "decos": decos, "base": bm.group(1).split(".")[-1] if bm else "",
                       "head": t[s:e], "body_start": e, "body_end": e, "at": s + cm.start(1)}
            continue
        head = t[s:b]
        if csharp and re.search(r"\bnamespace\b", head) and not re.search(r"\b(class|record)\b", head):
            yield from classes(t, b + 1, e - 1, csharp)
            continue
        cm = re.search(r"\b(?:class|record)\s+(\w+)", head)
        if not cm:
            continue
        decos, _ = lead_decorators(t, s, s + cm.start(), csharp)
        rest = head[cm.end():]
        rest = re.sub(r"^\s*<[^{}]*?>", "", rest)
        if rest.lstrip().startswith("("):
            k = rest.index("(")
            rest = rest[close_of(rest, k):]
        bm = re.match(r"\s*(?:extends\s+|:\s*)([\w.]+)", rest)
        yield {"name": cm.group(1), "decos": decos, "base": bm.group(1).split(".")[-1] if bm else "",
               "head": head, "body_start": b + 1, "body_end": e - 1, "at": s + cm.start(1)}


def py_defs(src):
    """Python defs/classes with decorators: list of dicts (kind, name, indent, decos, params, body, line, cls, bases)."""
    t = src.text
    out, pending, stack = [], [], []
    rx = re.compile(r"^([ \t]*)(@[\w.]+|(?:async[ \t]+)?def[ \t]+(\w+)|class[ \t]+(\w+))", re.M)
    last_end = 0
    for m in rx.finditer(t):
        if m.start() < last_end:
            continue
        ind = len(m.group(1).expandtabs())
        if pending and t[pending[-1][3]:m.start()].strip():
            pending = []
        if m.group(2).startswith("@"):
            j = m.end()
            args = ""
            if j < len(t) and t[j] == "(":
                k = close_of(t, j)
                args, j = t[j + 1:k - 1], k
            pending.append((m.group(2)[1:], args, src.line(m.start()), j))
            last_end = j
            continue
        name = m.group(3) or m.group(4)
        kind = "def" if m.group(3) else "class"
        j = m.end()
        params = ""
        if j < len(t) and t[j] == "(":
            k = close_of(t, j)
            params, j = t[j + 1:k - 1], k
        colon = t.find(":", j)
        nl = t.find("\n", colon if colon >= 0 else j)
        nl = len(t) if nl < 0 else nl
        # body = following lines indented deeper than the def
        bend = nl
        for lm in re.finditer(r"\n([ \t]*)(\S)", t[nl:]):
            if len(lm.group(1).expandtabs()) <= ind:
                bend = nl + lm.start()
                break
        else:
            bend = len(t)
        while stack and stack[-1]["indent"] >= ind:
            stack.pop()
        d = {"kind": kind, "name": name, "indent": ind, "decos": [(p[0], p[1]) for p in pending], "params": params,
             "body": t[nl:bend], "line": src.line(m.start(2)), "cls": stack[-1]["name"] if stack and stack[-1]["kind"] == "class" else None,
             "bases": params if kind == "class" else "", "src": src}
        out.append(d)
        if kind == "class":
            stack.append(d)
        pending = []
    return out


# --- route model ----------------------------------------------------------------------------------
def new_route(fw, method, path, src, line, handler="", group=""):
    return {"framework": fw, "method": method.upper(), "path": path or "/", "file": src.rel, "line": line,
            "handler": handler, "group": group or src.rel, "auth": "none", "via": [], "roles": [], "public_via": "",
            "rate_limit": False, "rl_via": "", "ids": [], "body": None, "owner_hint": False, "allowlisted": False, "notes": []}


def add_flag(r, kind, name):
    name = re.sub(r"\s+", " ", name).strip()[:80]
    if kind == "public":
        if r["auth"] != "required" or not r["via"]:
            r["auth"], r["public_via"] = "public", name
    elif kind == "rl":
        r["rate_limit"], r["rl_via"] = True, r["rl_via"] or name
    elif kind in ("auth", "role"):
        if r["auth"] != "public":
            r["auth"] = "required"
        if name not in r["via"]:
            r["via"].append(name)
        if kind == "role" and name not in r["roles"]:
            r["roles"].append(name)


# reads of the current principal only: a 401 on a wrong password is not an auth check
INLINE_AUTH = re.compile(r"if\s*\(\s*!\s*(?:await\s+)?(?:req|request|ctx\.state|ctx|session)\??\.(?:user|session\??\.user|auth)\b|"
                         r"\.isAuthenticated\(\)|getServerSession\(|\bauth\(\)|getToken\(|\bcurrentUser\(|getAuth\(|\.getSession\(|"
                         r"auth\.getUser\(|verifyToken\(|jwt\.verify\(|User\.Identity\.IsAuthenticated|user\.is_authenticated|"
                         r"current_user\.is_authenticated|get_jwt_identity\(|verify_jwt_in_request\(")
SECRET_CHECK = re.compile(r"(?i)verify_?\w*signature|signature_?valid|validate_?\w*signature|constructEvent\(|compare_digest\(|"
                          r"timingSafeEqual\(|FixedTimeEquals\(|Headers\.TryGetValue\([^)]*(Key|Secret|Signature|Token)|"
                          r"headers\[['\"][\w-]*(signature|secret|api-key|token)['\"]\]|x-hub-signature|stripe-signature|webhooks?\.verify\(")
INLINE_ROLE = re.compile(r"(?i)\b(?:role|roles|is_?admin|is_?superuser|is_?staff|has_?perm\w*|permission\w*|IsInRole)\b")
OWN_RX = re.compile(r"(?i)\b(?:user_?id|owner\w*|tenant\w*|org(?:anization)?_?id|account_?id|current_?user|req\.user|request\.user|"
                    r"ctx\.state\.user|User\.Identity|User\.FindFirst|ClaimTypes|GetUserId|created_?by|auth\.uid|session\.user|"
                    r"principal|claims|user\.(?:id|_id|sub|user_?id)|me\b|IAuthorizationService|AuthorizeAsync|can_access|"
                    r"check_?(?:object_)?perm\w*|has_object_permission|scope\w*)")
LOAD_RX = re.compile(r"\b(?:findById|findByPk|findOne|findUnique|findUniqueOrThrow|findFirst|findFirstOrThrow|findOneBy|findOneOrFail|"
                     r"findByIdAndUpdate|findByIdAndDelete|findByIdAndRemove|findOneAndUpdate|findOneAndDelete|deleteOne|updateOne|"
                     r"update|delete|destroy|get_object_or_404|get_or_404|first_or_404|FindAsync|FirstOrDefaultAsync|FirstOrDefault|"
                     r"SingleOrDefaultAsync|SingleOrDefault|SingleAsync|FirstAsync|Find|findAllById|getReferenceById|getById|GetByIdAsync|"
                     r"GetById|get|filter|filter_by|where|Where|query|execute|\$queryRaw)\s*\(")
DELEGATE = re.compile(r"\b(?:Send|Dispatch|Query|Command|Publish|execute|send)\w*\s*\(|dispatcher\.|mediator\.|_mediator\.|_sender\.")


def idor_check(r):
    """Set r['idor'] = (confidence, why) or r['idor_skip'] = reason. Only reads the handler's own text."""
    if not r["ids"] or r["owner_hint"]:
        return
    body = r["body"]
    if not body:
        r["idor_skip"] = "handler body not found"
        return
    names = [x for x in r["ids"]]
    found = None
    for m in LOAD_RX.finditer(body):
        args_end = close_of(body, m.end() - 1)
        call = body[m.end():args_end]
        recv = body[max(0, m.start() - 60):m.start()]
        if any(re.search(r"\b%s\b" % re.escape(n), call) for n in names) or \
                any(re.search(r"\b(?:params|query|args|kwargs|path_params)\b[.\[\s\"']*%s" % re.escape(n), call) for n in names):
            found = (m, recv)
            break
    if not found:
        r["idor_skip"] = "delegated" if DELEGATE.search(body) or re.search(r"(?i)service|repository|repo\b|handler", body) else "no visible load"
        return
    if OWN_RX.search(body):
        return
    m, recv = found
    via_service = re.search(r"(?i)service\w*\s*[.?]*\s*$|Service\.\s*$", recv)
    r["idor"] = ("low" if via_service else "medium",
                 "loads `%s(...%s...)` with no visible check against the current user or tenant%s" %
                 (m.group(0).rstrip("( "), names[0], " (inside a service call: the service may check)" if via_service else ""))


# --- discovery ------------------------------------------------------------------------------------
def discover(root):
    out = []
    for d, dirs, files in os.walk(root):
        dirs[:] = sorted(x for x in dirs if x not in SKIP_DIRS and not x.startswith("."))
        for f in sorted(files):
            p = os.path.join(d, f)
            rel = os.path.relpath(p, root).replace(os.sep, "/")
            if os.path.splitext(f)[1].lower() not in EXTS or TEST_PATH.search(rel) or f.endswith(".d.ts") or f.endswith(".min.js"):
                continue
            try:
                if os.path.getsize(p) > MAX_BYTES:
                    continue
                with open(p, encoding="utf-8", errors="replace") as fh:
                    out.append(Src(p, rel, fh.read()))
            except OSError:
                continue
    return out


# --- ASP.NET Core ---------------------------------------------------------------------------------
HTTP_ATTR = re.compile(r"^Http(Get|Post|Put|Patch|Delete|Head|Options)$")
CS_IGNORE = re.compile(r"^(Http\w+|Route|ApiController|Produces\w*|Consumes|From\w+|ApiExplorerSettings|NonAction|Obsolete|"
                       r"ProducesResponseType|SwaggerOperation|Description|Tags|EndpointSummary|ResponseCache|RequestSizeLimit|"
                       r"DisableRequestSizeLimit|ValidateAntiForgeryToken|IgnoreAntiforgeryToken|ApiVersion|MapToApiVersion|Area|"
                       r"EnableCors|DisableCors|RequestFormLimits|ServiceFilter|TypeFilter|Required|DebuggerStepThrough)$")


def aspnet(srcs, report):
    cs = [s for s in srcs if s.ext == ".cs"]
    if not cs:
        return []
    allcls, authz, owner = {}, set(), set()
    for s in cs:
        for c in classes(s.text, csharp=True):
            c["src"] = s
            allcls.setdefault(c["name"], c)
    # attribute classes: anything derived from AuthorizeAttribute is authz; filters with scope/owner names check ownership
    changed = True
    while changed:
        changed = False
        for n, c in allcls.items():
            base = c["base"].replace("Attribute", "")
            nn = n.replace("Attribute", "") if n.endswith("Attribute") else n
            if n.endswith("Attribute") and nn not in authz and (base == "Authorize" or base in authz or
                                                                re.search(r"IAsync?AuthorizationFilter", c["head"])):
                authz.add(nn)
                changed = True
    for n, c in allcls.items():
        nn = n[:-9] if n.endswith("Attribute") else n
        if n.endswith("Attribute") and re.search(r"(?i)owner|scope|tenant|access|resource", nn) and \
                re.search(r"IAsync?ActionFilter|IAsync?AuthorizationFilter|ActionFilterAttribute|TypeFilterAttribute", c["head"]):
            owner.add(nn)
    report["custom_authz_attributes"] = sorted(authz)
    report["ownership_attributes"] = sorted(owner)
    prog = "\n".join(s.text for s in cs if re.search(r"Add(Controllers|Authorization|RateLimiter)|Map(Controllers|Get|Post|Group)", s.text))
    glob_auth = None
    if re.search(r"new\s+AuthorizeFilter\b", prog):
        glob_auth = "global AuthorizeFilter"
    elif re.search(r"FallbackPolicy\s*=|SetFallbackPolicy\s*\(", prog):
        glob_auth = "FallbackPolicy"
    elif re.search(r"MapControllers\(\)[^;]*\.RequireAuthorization\(", prog):
        glob_auth = "MapControllers().RequireAuthorization()"
    glob_rl = None
    if re.search(r"GlobalLimiter\s*=", prog):
        glob_rl = "GlobalLimiter"
    elif re.search(r"MapControllers\(\)[^;]*\.RequireRateLimiting\(", prog):
        glob_rl = "MapControllers().RequireRateLimiting()"
    report["globals"] += [x for x in (glob_auth, glob_rl) if x]

    def chain(c, seen=()):
        out, cur = [], c
        while cur and cur["name"] not in seen:
            out.append(cur)
            seen = seen + (cur["name"],)
            cur = allcls.get(cur["base"])
        return out

    def sets_policy(n):
        c = allcls.get(n + "Attribute") or allcls.get(n)
        if not c:
            return True  # unknown custom attribute named *Permission/*Authorize: assume it checks something
        return bool(re.search(r"\b(Policy|Roles)\s*=", c["src"].text[c["at"]:c["body_end"] + 1]))

    def is_authz(n):
        return n == "Authorize" or n in authz or re.search(r"(Authorize|Permission|Permissions|Polic(y|ies)|Roles?)$", n) and n != "AllowAnonymous"

    routes = []
    for name, c in allcls.items():
        ch = chain(c)
        if not (name.endswith("Controller") or any(x["base"] in ("Controller", "ControllerBase") for x in ch) or
                any(d[0] == "ApiController" for x in ch for d in x["decos"])):
            continue
        s, t = c["src"], c["src"].text
        cdecos = [(d, x["name"]) for x in ch for d in x["decos"]]
        tpl = next((lit(d[1].split(",")[0]) or "" for d, _ in cdecos if d[0] == "Route"), "")
        ctrl = name[:-10] if name.endswith("Controller") else name
        for seg in segments(t, c["body_start"], c["body_end"]):
            mb = member(t, *seg, csharp=True)
            if not mb:
                continue
            verbs = [(HTTP_ATTR.match(d[0]).group(1), d[1]) for d in mb["decos"] if HTTP_ATTR.match(d[0])]
            verbs += [(v, "") for d in mb["decos"] if d[0] == "AcceptVerbs" for v in strings_in(d[1])]
            if not verbs:
                continue
            mroute = next((lit(split_args(d[1])[0]) if d[1] else "" for d in mb["decos"] if d[0] == "Route"), None)
            for verb, vargs in verbs:
                atpl = lit(split_args(vargs)[0]) if vargs and split_args(vargs) and lit(split_args(vargs)[0]) is not None else None
                atpl = atpl if atpl is not None else (mroute or "")
                path = atpl[1:] if atpl.startswith("~/") else (atpl if atpl.startswith("/") else join(tpl, atpl))
                path = path.replace("[controller]", ctrl).replace("[action]", mb["name"]).replace("[area]", "{area}")
                r = new_route("aspnet", verb, join(path), s, s.line(mb["at"]), f"{name}.{mb['name']}", group=name)
                r["ids"] = id_params(path)
                r["ids"] += [m.group(1) for m in re.finditer(r"\[FromQuery[^\]]*\]\s*[\w<>?,\s]+?\s(\w+)\s*[,)=]", mb["params"] + ")")
                             if ID_NAME.search(m.group(1))]
                r["body"] = mb["body"]
                r["ctx"] = t[c["body_start"]:c["body_end"]]  # helper methods of the controller, for signature/secret checks
                mdecos = [(d, "action") for d in mb["decos"]]
                alld = mdecos + cdecos
                anon = next((w for d, w in alld if d[0] == "AllowAnonymous"), None)
                for d, where in alld:
                    if d[0] == "AllowAnonymous" or CS_IGNORE.match(d[0]):
                        continue
                    label = f"[{d[0]}]" + ("" if where == "action" else f" on {where}")
                    if d[0] in ("EnableRateLimiting",):
                        if not any(x[0] == "DisableRateLimiting" for x in mb["decos"]):
                            add_flag(r, "rl", label)
                    elif d[0] in owner:
                        r["owner_hint"] = True
                    elif is_authz(d[0]):
                        has_roles = re.search(r"\b(Roles|Policy)\s*=", d[1]) or (d[0] != "Authorize" and (d[1].strip() or sets_policy(d[0])))
                        add_flag(r, "role" if has_roles else "auth", label + (f"({d[1].strip()[:50]})" if d[1].strip() and has_roles else ""))
                    elif d[0] != "DisableRateLimiting":
                        report["unclassified"][d[0]] += 1
                if anon:  # MVC: [AllowAnonymous] bypasses every [Authorize] on the action and its controller
                    r["auth"], r["public_via"], r["via"], r["roles"] = "public", "[AllowAnonymous]" + ("" if anon == "action" else f" on {anon}"), [], []
                elif r["auth"] == "none" and glob_auth:
                    add_flag(r, "auth", glob_auth)
                if glob_rl and not r["rate_limit"] and not any(x[0] == "DisableRateLimiting" for x in mb["decos"]):
                    add_flag(r, "rl", glob_rl)
                if r["auth"] == "none" and INLINE_AUTH.search(mb["body"] or ""):
                    add_flag(r, "auth", "in-handler check")
                routes.append(r)
    # minimal APIs
    for s in cs:
        t = s.text
        if not re.search(r"\.Map(Get|Post|Put|Patch|Delete|Group|Methods)\s*\(", t):
            continue
        groups = {}
        for m in re.finditer(r"(?:var|RouteGroupBuilder)\s+(\w+)\s*=\s*(\w+)\s*\.MapGroup\(\s*\"([^\"]*)\"\s*\)([^;]*);", t):
            parent = groups.get(m.group(2), {"prefix": "", "flags": []})
            flags = list(parent["flags"]) + minimal_flags(m.group(4))
            groups[m.group(1)] = {"prefix": join(parent["prefix"], m.group(3)), "flags": flags}
        for m in re.finditer(r"\b(\w+)\s*\.Map(Get|Post|Put|Patch|Delete)\s*\(\s*\"([^\"]*)\"", t):
            start = m.start()
            st_end = t.find(";", m.end())
            p = m.end() - len(m.group(3)) - 2
            p = t.rfind("(", 0, p + 1)
            close = close_of(t, p)
            stmt = t[start:max(st_end, close)]
            g = groups.get(m.group(1), {"prefix": "", "flags": []})
            path = join(g["prefix"], m.group(3))
            r = new_route("aspnet-minimal", m.group(2), path, s, s.line(start), "lambda", group=s.rel + ":" + m.group(1))
            r["ids"] = id_params(path)
            r["body"] = t[p:close]
            for kind, label in g["flags"] + minimal_flags(t[close:max(st_end, close)]):
                add_flag(r, kind, label)
            if r["auth"] == "none" and glob_auth == "FallbackPolicy":
                add_flag(r, "auth", glob_auth)
            if glob_rl == "GlobalLimiter" and not r["rate_limit"]:
                add_flag(r, "rl", glob_rl)
            routes.append(r)
    return routes


def minimal_flags(chain_text):
    out = []
    for m in re.finditer(r"\.(RequireAuthorization|AllowAnonymous|RequireRateLimiting|DisableRateLimiting)\s*\(([^)]*)\)", chain_text):
        n, a = m.group(1), m.group(2).strip()
        if n == "RequireAuthorization":
            out.append(("role" if a else "auth", f".RequireAuthorization({a[:40]})"))
        elif n == "AllowAnonymous":
            out.append(("public", ".AllowAnonymous()"))
        elif n == "RequireRateLimiting":
            out.append(("rl", f".RequireRateLimiting({a[:40]})"))
    return out


# --- NestJS ---------------------------------------------------------------------------------------
NEST_VERB = re.compile(r"^(Get|Post|Put|Patch|Delete|All|Options|Head)$")
NEST_IGNORE = re.compile(r"^(Controller|Get|Post|Put|Patch|Delete|All|Options|Head|Body|Param|Query|Req|Res|Headers|HttpCode|Header|"
                         r"Api\w+|UsePipes|UseInterceptors|UseFilters|Version|Redirect|Render|Sse|Injectable|SerializeOptions|"
                         r"Inject|Optional|Ip|HostParam|Session|UploadedFiles?|Next)$")


def nest(srcs, report):
    ts = [s for s in srcs if s.ext in (".ts", ".js", ".mts") and "@Controller" in s.text]
    if not ts:
        return []
    alljs = "\n".join(s.text for s in srcs if s.ext in (".ts", ".js", ".mts"))
    glob = []
    for m in re.finditer(r"provide\s*:\s*APP_GUARD\s*,\s*use(?:Class|Existing)\s*:\s*(\w+)", alljs):
        glob.append(m.group(1))
    for m in re.finditer(r"useGlobalGuards\(([^)]*)\)", alljs):
        glob += re.findall(r"new\s+(\w+)|(\w+)", m.group(1)) and [x for x in re.findall(r"\b([A-Z]\w+)", m.group(1))]
    public_names = {"Public", "AllowAnonymous", "SkipAuth", "IsPublic", "NoAuth", "Anonymous", "Unprotected", "PublicRoute"}
    for m in re.finditer(r"export\s+const\s+(\w+)\s*=\s*\([^)]*\)\s*(?::\s*\w+\s*)?=>\s*SetMetadata\(\s*([\w'\"-]+)", alljs):
        if re.search(r"(?i)public|skip|anonym|no_?auth|unprotect", m.group(2) + m.group(1)):
            public_names.add(m.group(1))
    composed = {}
    for m in re.finditer(r"export\s+(?:function|const)\s+(\w+)\s*(?:=\s*)?\([^)]*\)[^{]*?(?:=>)?\s*\{?[^{}]*?applyDecorators\(", alljs):
        seg = alljs[m.end():close_of(alljs, m.end() - 1)]
        gm = re.findall(r"UseGuards\(([^)]*)\)", seg)
        if gm:
            composed[m.group(1)] = ", ".join(gm)
    report["nest_public_decorators"] = sorted(public_names)
    gl_auth = [g for g in glob if classify(g) == "auth"]
    gl_role = [g for g in glob if classify(g) == "role"]  # a roles guard alone lets requests without @Roles through
    gl_rl = [g for g in glob if classify(g) == "rl"]
    for g in (gl_auth, gl_role, gl_rl):
        if g:
            report["globals"].append("APP_GUARD " + ", ".join(g))
    routes = []
    for s in ts:
        t = s.text
        for c in classes(t):
            ctl = next((d for d in c["decos"] if d[0] == "Controller"), None)
            if not ctl:
                continue
            a = split_args(ctl[1])
            prefix = ""
            if a:
                prefix = lit(a[0]) if lit(a[0]) is not None else (re.search(r"path\s*:\s*['\"`]([^'\"`]*)", a[0]) or [None, ""])[1]
            for seg in segments(t, c["body_start"], c["body_end"]):
                mb = member(t, *seg, csharp=False)
                if not mb:
                    continue
                verbs = [(d[0], d[1]) for d in mb["decos"] if NEST_VERB.match(d[0])]
                for verb, vargs in verbs:
                    va = split_args(vargs)
                    sub = lit(va[0]) if va and lit(va[0]) is not None else ""
                    path = join(prefix or "", sub)
                    r = new_route("nestjs", "ANY" if verb == "All" else verb, path, s, s.line(mb["at"]), f"{c['name']}.{mb['name']}", group=c["name"])
                    r["ids"] = id_params(path) + [x for x in re.findall(r"@Query\(\s*['\"](\w+)['\"]", mb["params"]) if ID_NAME.search(x)]
                    r["body"] = mb["body"]
                    if re.search(r"@(?:CurrentUser|User|AuthUser|GetUser|ReqUser|Auth)\w*\(", mb["params"]):
                        r["body"] = (r["body"] or "") + "\n/*param*/"
                        if re.search(r"(?i)\b(user|currentUser|authUser)\b[^,)]*", mb["params"]) and \
                                re.search(r"(?i)\b(user|currentUser|authUser|me)\??\.(id|_id|sub|userId|tenantId|orgId)", mb["body"] or ""):
                            r["owner_hint"] = True
                    decos = [(d, "") for d in mb["decos"]] + [(d, f" on {c['name']}") for d in c["decos"]]
                    skip_th, public, auth_g, role_g, role_d = False, None, [], [], []
                    for d, where in decos:
                        n, args = d[0], d[1].strip()
                        if NEST_IGNORE.match(n):
                            continue
                        if n in public_names:
                            public = public or f"@{n}(){where}"
                        elif n == "SkipThrottle":
                            skip_th = not re.search(r"false", d[1])
                        elif n == "UseGuards":
                            for g in re.findall(r"([A-Z]\w*)(?:\(\s*['\"](\w+)['\"]\s*\))?", d[1]):
                                gname = g[0] + (f"('{g[1]}')" if g[1] else "")
                                k = classify(g[0]) or ("auth" if g[1] else None)
                                if re.search(r"(?i)owner|ownership|tenant|polic|abilit|casl", g[0]):
                                    r["owner_hint"] = True
                                if k == "rl":
                                    add_flag(r, "rl", f"@UseGuards({gname}){where}")
                                elif k == "role" and re.search(r"(?i)auth|jwt|session|token|passport|cognito|firebase|clerk", g[0]):  # e.g. AdminJwtAuthGuard: authenticates and checks the role
                                    auth_g.append(f"@UseGuards({gname}){where}")
                                    role_d.append(f"@UseGuards({gname}){where}")
                                elif k == "role":
                                    role_g.append(f"@UseGuards({gname}){where}")
                                elif k:
                                    auth_g.append(f"@UseGuards({gname}){where}")
                                else:
                                    report["unclassified"][g[0]] += 1
                        elif n in composed:
                            kinds = {classify(x) for x in re.findall(r"([A-Z]\w*)", composed[n])}
                            (auth_g if "auth" in kinds else role_g).append(f"@{n}{where}")
                            if args:
                                role_d.append(f"@{n}({args[:40]}){where}")
                        elif n == "Throttle":
                            add_flag(r, "rl", f"@Throttle{where}")
                        else:
                            k = classify(n)
                            if k == "role" and args:
                                role_d.append(f"@{n}({args[:40]}){where}")
                            elif k in ("auth", "role"):
                                auth_g.append(f"@{n}({args[:40]}){where}")
                            elif k == "rl":
                                add_flag(r, "rl", f"@{n}{where}")
                            else:
                                report["unclassified"][n] += 1
                    guards = auth_g + role_g + gl_auth + gl_role
                    if public:
                        add_flag(r, "public", public)
                    else:
                        for v in auth_g:
                            add_flag(r, "auth", v)
                        if not auth_g and gl_auth:
                            add_flag(r, "auth", "APP_GUARD " + gl_auth[0])
                        if role_d and guards:  # a roles guard refuses anonymous callers once roles are set
                            for v in role_d:
                                add_flag(r, "role", v)
                            for v in role_g:
                                if v not in r["via"]:
                                    r["via"].append(v)
                        elif role_d:
                            r["notes"].append("role decorator present but no guard in scope reads it")
                    if gl_rl and not skip_th and not r["rate_limit"]:
                        add_flag(r, "rl", "APP_GUARD " + gl_rl[0])
                    if skip_th and r["rl_via"].startswith("APP_GUARD"):
                        r["rate_limit"], r["rl_via"] = False, ""
                    if r["auth"] == "none" and INLINE_AUTH.search(mb["body"] or ""):
                        add_flag(r, "auth", "in-handler check")
                    routes.append(r)
    return routes


# --- Express / Fastify / Koa ----------------------------------------------------------------------
JS_FW = re.compile(r"""(?:require\(\s*|from\s+)['"](express|fastify|koa|@koa/router|koa-router|express-promise-router|hono)['"]|FastifyInstance|FastifyPluginAsync""")
JS_EXT = (".js", ".mjs", ".cjs", ".ts", ".mts", ".cts")
JS_VERB = "get|post|put|patch|delete|del|all|head|options"


def resolve_js(base_file, spec):
    if not spec.startswith("."):
        return None
    b = os.path.normpath(os.path.join(os.path.dirname(base_file), spec))
    for cand in [b] + [b + e for e in JS_EXT] + [os.path.join(b, "index" + e) for e in JS_EXT]:
        if os.path.isfile(cand):
            return os.path.normpath(cand)
    if b.endswith(".js"):
        for e in (".ts", ".mts"):
            if os.path.isfile(b[:-3] + e):
                return b[:-3] + e
    return None


def js_imports(s):
    out = {}
    for m in re.finditer(r"(?:const|let|var)\s+(\w+)\s*=\s*require\(\s*['\"]([^'\"]+)['\"]\s*\)", s.text):
        out[m.group(1)] = m.group(2)
    for m in re.finditer(r"(?:const|let|var)\s*\{([^}]*)\}\s*=\s*require\(\s*['\"]([^'\"]+)['\"]\s*\)", s.text):
        for part in m.group(1).split(","):
            nm = part.split(":")[-1].strip()
            if nm:
                out[nm] = m.group(2)
    for m in re.finditer(r"import\s+(?:(\w+)\s*,?\s*)?(?:\{([^}]*)\})?\s*(?:\*\s+as\s+(\w+))?\s*from\s*['\"]([^'\"]+)['\"]", s.text):
        if m.group(1):
            out[m.group(1)] = m.group(4)
        if m.group(3):
            out[m.group(3)] = m.group(4)
        for part in (m.group(2) or "").split(","):
            nm = part.split(" as ")[-1].strip()
            if nm:
                out[nm] = m.group(4)
    return out


def js_func_body(t, name):
    m = re.search(r"(?:function\s+%s\s*\(|\b%s\s*[:=]\s*(?:async\s+)?(?:function\b[^(]*)?\(|^\s*(?:(?:public|private|static|async)\s+)*%s\s*\()" %
                  (re.escape(name), re.escape(name), re.escape(name)), t, re.M)
    if not m:
        return None
    p = t.find("(", m.end() - 1)
    q = close_of(t, p)
    b = t.find("{", q)
    if b < 0 or b - q > 200:
        return None
    return t[b:close_of(t, b)]


def express(srcs, root, report):
    files = [s for s in srcs if s.ext in JS_EXT and (JS_FW.search(s.text) or re.search(r"\bexpress\.Router\(|\bRouter\(\)", s.text))]
    if not files:
        return []
    by_path = {os.path.normpath(s.path): s for s in srcs if s.ext in JS_EXT}
    info = {}
    for s in files:
        t = s.text
        imports = js_imports(s)
        recv = {}
        for m in re.finditer(r"(?:const|let|var)\s+(\w+)\s*=\s*(?:await\s+)?(new\s+)?([\w.]+)\s*\(([^()]*)\)", t):
            callee = m.group(3)
            if re.search(r"^(express|fastify|Fastify|Koa|Hono)$", callee):
                recv[m.group(1)] = {"kind": "app", "prefix": ""}
            elif re.search(r"(^|\.)Router$|^KoaRouter$|^PromiseRouter$|^createRouter$", callee):
                pm = re.search(r"prefix\s*:\s*['\"`]([^'\"`]*)", m.group(4))
                recv[m.group(1)] = {"kind": "router", "prefix": pm.group(1) if pm else ""}
        for m in re.finditer(r"(?:const|let|var)\s+(\w+)\s*=\s*require\(\s*['\"](express|fastify|koa)['\"]\s*\)\s*\(", t):
            recv[m.group(1)] = {"kind": "app", "prefix": ""}
        for nm in ("app", "router", "fastify", "server", "instance", "routes", "api", "r"):
            if re.search(r"\b%s\s*\.\s*(?:%s|use|route|register|addHook)\s*\(" % (nm, JS_VERB), t) and nm not in recv:
                recv[nm] = {"kind": "router", "prefix": ""}
        info[os.path.normpath(s.path)] = {"src": s, "imports": imports, "recv": recv, "events": [], "mounts_in": []}
    # events: use / addHook / register / routes, in source order
    for fp, inf in info.items():
        s, t = inf["src"], inf["src"].text
        names = "|".join(map(re.escape, inf["recv"])) or "$^"
        for m in re.finditer(r"\b(%s)\s*\.\s*(use|addHook|register|route|%s)\s*\(" % (names, JS_VERB), t):
            p = m.end() - 1
            args = split_args(t[p + 1:close_of(t, p) - 1])
            inf["events"].append((m.start(), m.group(1), m.group(2), args, close_of(t, p)))
    # mounts: X.use('/p', mw..., routerRef) / fastify.register(plugin, {prefix})
    for fp, inf in info.items():
        s = inf["src"]
        active = defaultdict(list)
        for idx, rv, kind, args, end in inf["events"]:
            if kind not in ("use", "register", "addHook"):
                continue
            prefix = "/"
            rest = list(args)
            if kind == "addHook":
                if args and re.search(r"onRequest|preHandler|preValidation|preParsing", args[0]):
                    for a in args[1:]:
                        k = classify(re.sub(r"\(.*", "", a, flags=re.S))
                        if k:
                            active[rv].append((idx, "/", k, re.sub(r"\(.*", "", a, flags=re.S).strip()[:50], [], "hook"))
                continue
            if kind == "register":
                pm = re.search(r"prefix\s*:\s*['\"`]([^'\"`]*)", " ".join(args[1:]))
                prefix = pm.group(1) if pm else "/"
                rest = args[:1]
            elif args and lit(args[0]) is not None:
                prefix, rest = lit(args[0]), args[1:]
            elif args and args[0].startswith("["):
                prefix, rest = (strings_in(args[0]) or ["/"])[0], args[1:]
            mws, target = [], None
            for a in rest:
                a0 = a.strip()
                rm = re.match(r"require\(\s*['\"]([^'\"]+)['\"]\s*\)", a0)
                im = re.match(r"(?:await\s+)?import\(\s*['\"]([^'\"]+)['\"]\s*\)", a0)
                bm = re.match(r"(\w+)(?:\.routes\(\)|\.router|\.default)?$", a0)
                spec = rm.group(1) if rm else im.group(1) if im else (inf["imports"].get(bm.group(1)) if bm else None)
                if spec and resolve_js(fp, spec) in info:
                    target = ("file", resolve_js(fp, spec))
                elif bm and bm.group(1) in inf["recv"] and inf["recv"][bm.group(1)]["kind"] == "router" and bm.group(1) != rv:
                    target = ("local", bm.group(1))
                elif bm and (re.search(r"(?i)(router|routes|routing|controller|api)$", bm.group(1)) or
                             (spec or "").startswith((".", "@/", "~/", "src/"))):
                    continue  # a router we could not follow (alias, factory): it is not middleware, so don't credit its name
                else:
                    unless = strings_in(a0[a0.find(".unless("):]) if ".unless(" in a0 else []
                    nm = re.sub(r"\(.*", "", a0, flags=re.S).strip()
                    k = classify(nm)
                    if k:
                        mws.append((k, nm[:50], unless))
                    elif nm and re.match(r"^[\w.]+$", nm):
                        report["unclassified"][nm] += 1
            if target:
                inherited = [(k, n, u) for (i2, pf, k, n, u, _) in active[rv] if i2 < idx and prefix.startswith(pf.rstrip("/") or "/")]
                inf.setdefault("mount_out", []).append((idx, rv, prefix, mws + inherited, target))
            else:
                for k, n, u in mws:
                    active[rv].append((idx, prefix, k, n, u, "use"))
        inf["active"] = active
    # propagate mounts to children
    for fp, inf in info.items():
        for idx, rv, prefix, mws, (kind, tgt) in inf.get("mount_out", []):
            if kind == "file":
                info[tgt]["mounts_in"].append({"parent": fp, "recv": rv, "prefix": prefix, "mws": mws, "line": inf["src"].line(idx)})
            else:
                inf.setdefault("local_mounts", {})[tgt] = {"parent": fp, "recv": rv, "prefix": prefix, "mws": mws, "line": inf["src"].line(idx)}

    def chain_of(fp, recv_kind_app, seen=()):
        """(resolved, prefix, mws) walking mounts up to an app."""
        if recv_kind_app:
            return True, "", []
        inf = info[fp]
        if not inf["mounts_in"] or fp in seen:
            return False, "", []
        mi = inf["mounts_in"][0]
        pinf = info[mi["parent"]]
        parent_app = pinf["recv"].get(mi["recv"], {}).get("kind") == "app"
        ok, pre, mws = chain_of(mi["parent"], parent_app, seen + (fp,))
        pmws = [(k, n, u) for (i2, pf, k, n, u, how) in pinf["active"].get(mi["recv"], []) if how == "hook"]
        return ok, join(pre, mi["prefix"]), mws + pmws + mi["mws"]

    routes = []
    for fp, inf in info.items():
        s, t = inf["src"], inf["src"].text
        for idx, rv, kind, args, end in inf["events"]:
            entries = []
            if kind in JS_VERB.split("|"):
                if not args or (lit(args[0]) is None and not args[0].startswith("[")):
                    continue
                paths = [lit(args[0])] if lit(args[0]) is not None else strings_in(args[0])
                for p in paths:
                    entries.append(("ANY" if kind == "all" else "DELETE" if kind == "del" else kind.upper(), p, args[1:]))
            elif kind == "route":
                if args and lit(args[0]) is not None:  # router.route('/p').get(...).post(...)
                    p, j = lit(args[0]), end
                    while True:
                        cm = re.compile(r"\s*\.\s*(%s)\s*\(" % JS_VERB).match(t, j)
                        if not cm:
                            break
                        q = cm.end() - 1
                        e2 = close_of(t, q)
                        entries.append((cm.group(1).upper(), p, split_args(t[q + 1:e2 - 1])))
                        j = e2
                elif args and args[0].startswith("{"):  # fastify.route({ method, url, preHandler, handler })
                    o = args[0]
                    um = re.search(r"url\s*:\s*['\"`]([^'\"`]*)", o)
                    mm = re.search(r"method\s*:\s*(\[[^\]]*\]|['\"]\w+['\"])", o)
                    if um:
                        for mth in strings_in(mm.group(1)) if mm else ["ANY"]:
                            entries.append((mth.upper(), um.group(1), [o]))
            for method, p, rest in entries:
                rinfo = inf["recv"].get(rv, {"kind": "router", "prefix": ""})
                is_app = rinfo["kind"] == "app"
                local = inf.get("local_mounts", {}).get(rv)
                if local:
                    pi = inf["recv"].get(local["recv"], {}).get("kind") == "app"
                    ok, pre, mws = chain_of(fp, pi)
                    ok, pre = (True, join(pre, local["prefix"])) if pi else (ok, join(pre, local["prefix"]))
                    mws = mws + local["mws"] + [(k, n, u) for (i2, pf, k, n, u, how) in inf["active"].get(local["recv"], [])
                                                if i2 < t.find(local["recv"]) or how == "hook"]
                else:
                    ok, pre, mws = chain_of(fp, is_app)
                full = join(pre, rinfo["prefix"], p)
                r = new_route("express" if "fastify" not in t.lower() else "fastify", method, full, s, s.line(idx),
                              group=f"{s.rel}:{rv}")
                r["ids"] = id_params(p) + [x for x in re.findall(r"req\.query\.(\w+)", " ".join(rest)) if ID_NAME.search(x)]
                handler = rest[-1] if rest else ""
                mids = rest[:-1]
                if handler.startswith("{"):  # fastify options object
                    for key in ("onRequest", "preHandler", "preValidation", "preParsing"):
                        km = re.search(key + r"\s*:\s*(\[[^\]]*\]|[\w.]+(?:\([^)]*\))?)", handler)
                        if km:
                            mids += split_args(km.group(1).strip("[]"))
                    hm = re.search(r"handler\s*:\s*([\w.]+)", handler)
                    handler = hm.group(1) if hm else handler
                if mids and mids[0].startswith("{") and len(rest) >= 2:
                    o = mids[0]
                    for key in ("onRequest", "preHandler", "preValidation"):
                        km = re.search(key + r"\s*:\s*(\[[^\]]*\]|[\w.]+(?:\([^)]*\))?)", o)
                        if km:
                            mids += split_args(km.group(1).strip("[]"))
                for a in mids:
                    if a.startswith("{"):
                        continue
                    nm = re.sub(r"\(.*", "", a, flags=re.S).strip()
                    k = classify(nm)
                    if k == "role" or (k is None and re.search(r"(?i)^(can|permit|allow|requires?)\w*$", nm) and "(" in a):
                        add_flag(r, "role", a.strip()[:50])
                    elif k:
                        add_flag(r, k, a.strip()[:50])
                    elif nm:
                        report["unclassified"][nm] += 1
                for k, n, unless in mws:
                    if unless and any(fnmatch.fnmatch(norm_path(full), norm_path(u).replace("{}", "*")) or norm_path(u) == norm_path(full) for u in unless):
                        add_flag(r, "public", f"{n}.unless")
                        continue
                    add_flag(r, k, n + " (mount)")
                later_auth = None
                for (i2, pf, k, n, u, how) in inf["active"].get(rv, []):
                    if not (full.startswith(join(pre, pf)) or pf == "/"):
                        continue
                    if how == "hook" or i2 < idx:
                        if u and any(norm_path(x) == norm_path(full) for x in u):
                            add_flag(r, "public", f"{n}.unless")
                        else:
                            add_flag(r, k, f"{rv}.use({n})" if how == "use" else f"addHook({n})")
                    elif k in ("auth", "role") and not later_auth:
                        later_auth = (n, s.line(i2))
                # handler body
                body = None
                if re.search(r"=>|function\b", handler):
                    body = handler
                else:
                    hm = re.match(r"(?:\w+\.)*?(\w+)\.(\w+)$|(\w+)$", handler.strip())
                    if hm:
                        obj, fn = (hm.group(1), hm.group(2)) if hm.group(2) else (None, hm.group(3))
                        body = js_func_body(t, fn)
                        if body is None and obj and obj in inf["imports"]:
                            tf = resolve_js(fp, inf["imports"][obj])
                            if tf and tf in by_path:
                                body = js_func_body(by_path[tf].text, fn)
                        elif body is None and fn in inf["imports"]:
                            tf = resolve_js(fp, inf["imports"][fn])
                            if tf and tf in by_path:
                                body = js_func_body(by_path[tf].text, fn)
                        r["handler"] = handler.strip()[:60]
                r["body"] = body
                if r["auth"] == "none" and body and INLINE_AUTH.search(body):
                    add_flag(r, "auth", "in-handler check")
                if r["auth"] == "none":
                    if later_auth:
                        r["notes"].append(f"registered before {later_auth[0]} (line {later_auth[1]}), so the auth middleware does not run for it")
                    elif not ok:
                        r["auth"] = "unknown"
                        r["notes"].append("router mount not found: auth added where it is mounted is not visible")
                routes.append(r)
    return routes


# --- Next.js --------------------------------------------------------------------------------------
def nextjs(srcs, report):
    routes, mw = [], None
    for s in srcs:
        if re.search(r"(^|/)(src/)?(middleware|proxy)\.(ts|js|mjs)$", s.rel) and re.search(r"next/server|NextResponse|matcher", s.text):
            mw = s
    mw_auth, matchers = False, None
    if mw:
        mw_auth = bool(re.search(r"(?i)auth|getToken|session|clerk|jwt|verify|cookies\.get|login|supabase", mw.text))
        mm = re.search(r"matcher\s*:\s*(\[[\s\S]*?\]|'[^']*'|\"[^\"]*\")", mw.text)
        matchers = strings_in(mm.group(1)) if mm else None
        if mw_auth:
            report["globals"].append(f"{mw.rel} (matcher: {', '.join(matchers) if matchers else 'all paths'})")

    def mw_covers(path):
        if not mw_auth:
            return False
        if not matchers:
            return True
        for pat in matchers:
            rx = re.sub(r":\w+\*", ".*", pat)
            rx = re.sub(r":\w+\+", ".+", rx)
            rx = re.sub(r":\w+\?", "[^/]*", rx)
            rx = re.sub(r":\w+", "[^/]+", rx)
            try:
                if re.match("^" + rx + "(/.*)?$", path):
                    return True
            except re.error:
                return True
        return False

    for s in srcs:
        m = re.search(r"(?:^|/)(?:src/)?app/(.*?)/?route\.(?:ts|js|tsx|jsx|mjs)$", s.rel)
        pm = re.search(r"(?:^|/)(?:src/)?pages/(api/.*?)(?:/index)?\.(?:ts|js|tsx|jsx|mjs)$", s.rel)
        if not (m or pm):
            continue
        raw = (m.group(1) if m else pm.group(1))
        segs = [x for x in raw.split("/") if x and not (x.startswith("(") and x.endswith(")")) and not x.startswith("@")]
        path = "/" + "/".join(segs)
        found = []
        if m:
            for fm in re.finditer(r"export\s+(?:async\s+)?function\s+(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\s*\(", s.text):
                b = s.text.find("{", close_of(s.text, s.text.find("(", fm.end() - 1)))
                found.append((fm.group(1), fm.start(), s.text[b:close_of(s.text, b)] if b >= 0 else ""))
            for fm in re.finditer(r"export\s+const\s+(GET|POST|PUT|PATCH|DELETE)\s*=\s*([\w.]+)?", s.text):
                found.append((fm.group(1), fm.start(), s.text[fm.end():fm.end() + 3000]))
            for fm in re.finditer(r"export\s*\{([^}]*)\}", s.text):
                for v in re.findall(r"\bas\s+(GET|POST|PUT|PATCH|DELETE)\b", fm.group(1)):
                    found.append((v, fm.start(), s.text))
        elif re.search(r"export\s+default", s.text):
            methods = sorted(set(re.findall(r"req\.method\s*===?\s*['\"](\w+)['\"]", s.text))) or ["ANY"]
            for v in methods:
                found.append((v, s.text.find("export default"), s.text))
        for verb, idx, body in found:
            r = new_route("nextjs", verb, path, s, s.line(idx), verb, group=s.rel)
            r["ids"] = id_params(path)
            r["body"] = body
            wrapper = re.search(r"\b(with\w*Auth\w*|auth)\s*\(", body[:200] if body else "")
            if wrapper:
                add_flag(r, "auth", wrapper.group(1) + "()")
            if mw_covers(path):
                add_flag(r, "auth", f"{mw.rel} matcher")
            if r["auth"] == "none" and body and INLINE_AUTH.search(body):
                add_flag(r, "auth", "in-handler check")
            if r["auth"] == "required" and body and INLINE_ROLE.search(body):
                add_flag(r, "role", "in-handler role check")
            if body and re.search(r"(?i)ratelimit|rate_limit|limiter\.", body):
                add_flag(r, "rl", "in-handler limiter")
            routes.append(r)
    return routes


# --- Python: FastAPI / Flask / Django -------------------------------------------------------------
PY_VERB = {"get", "post", "put", "patch", "delete", "head", "options", "api_route", "route", "websocket"}


def py_module_file(srcs_py, mod, from_file=None):
    if mod.startswith(".") and from_file:
        lvl = len(mod) - len(mod.lstrip("."))
        base = os.path.dirname(from_file)
        for _ in range(lvl - 1):
            base = os.path.dirname(base)
        mod_path = os.path.join(base, *[x for x in mod.lstrip(".").split(".") if x])
        for cand in (mod_path + ".py", os.path.join(mod_path, "__init__.py")):
            if cand in srcs_py:
                return cand
        return None
    tail = os.path.join(*mod.split("."))
    for p in srcs_py:
        if p.endswith(os.sep + tail + ".py") or p.endswith(os.sep + os.path.join(tail, "__init__.py")):
            return p
    return None


def deps_flags(text, aliases):
    out = []
    for m in re.finditer(r"\b(Depends|Security)\(\s*([\w.]+)?(.*?)\)", text or "", re.S):
        nm = m.group(2) or ""
        k = classify(nm)
        if m.group(1) == "Security" or re.search(r"scopes\s*=", m.group(3) or ""):
            k = "role" if re.search(r"scopes\s*=\s*\[\s*['\"]", m.group(3) or "") else (k or "auth")
        if k:
            out.append((k, f"{m.group(1)}({nm})"))
    for a, (k, label) in aliases.items():
        if re.search(r":\s*%s\b" % re.escape(a), text or ""):
            out.append((k, a))
    return out


def python(srcs, report):
    py = [s for s in srcs if s.py]
    if not py:
        return []
    by_path = {s.path: s for s in py}
    defs = {s.path: py_defs(s) for s in py}
    alltext = "\n".join(s.text for s in py)
    routes = []
    # FastAPI dependency aliases: CurrentUser = Annotated[User, Depends(get_current_user)]
    aliases = {}
    for m in re.finditer(r"^(\w+)\s*(?::\s*\w+\s*)?=\s*Annotated\[(.*?)\]\s*$", alltext, re.M):
        fl = deps_flags(m.group(2), {})
        if fl:
            aliases[m.group(1)] = (fl[0][0], m.group(1))
    # FastAPI apps/routers
    fa_files = [s for s in py if re.search(r"\b(FastAPI|APIRouter)\s*\(", s.text)]
    app_deps, includes = [], defaultdict(list)
    for s in fa_files:
        for m in re.finditer(r"(\w+)\s*=\s*FastAPI\(", s.text):
            args = s.text[m.end() - 1:close_of(s.text, m.end() - 1)]
            app_deps += deps_flags(args[args.find("dependencies"):] if "dependencies" in args else "", aliases)
        imports = {}
        for m in re.finditer(r"from\s+([\w.]+)\s+import\s+\(?([\w\s,]+?)\)?\s*$", s.text, re.M):
            for part in m.group(2).split(","):
                bits = part.split(" as ")
                if bits[0].strip():
                    imports[(bits[-1]).strip()] = (m.group(1), bits[0].strip())
        for m in re.finditer(r"\b(\w+)\.include_router\(", s.text):
            p = m.end() - 1
            args = split_args(s.text[p + 1:close_of(s.text, p) - 1])
            if not args:
                continue
            ref = args[0]
            pre = next((lit(a.split("=", 1)[1]) for a in args[1:] if a.startswith("prefix")), "") or ""
            dps = deps_flags(" ".join(a for a in args[1:] if a.startswith("dependencies")), aliases)
            parts = ref.split(".")
            target, var = None, parts[-1]
            if len(parts) >= 2 and parts[0] in imports:
                mod, obj = imports[parts[0]]
                target = py_module_file(by_path, mod + "." + obj, s.path) or py_module_file(by_path, mod, s.path)
            elif parts[0] in imports:
                mod, obj = imports[parts[0]]
                var = obj
                target = py_module_file(by_path, mod, s.path)
            elif len(parts) == 1:
                target = s.path
            if target:
                includes[(target, var)].append({"parent": s.path, "recv": m.group(1), "prefix": pre, "flags": dps})
    routers = {}
    for s in fa_files:
        for m in re.finditer(r"(\w+)\s*=\s*(FastAPI|APIRouter)\(", s.text):
            args = s.text[m.end() - 1:close_of(s.text, m.end() - 1)]
            pm = re.search(r"prefix\s*=\s*['\"]([^'\"]*)", args)
            routers[(s.path, m.group(1))] = {"kind": m.group(2), "prefix": pm.group(1) if pm else "",
                                             "flags": deps_flags(args[args.find("dependencies"):] if "dependencies" in args else "", aliases)}

    def router_chain(key, seen=()):
        info = routers.get(key)
        if not info:
            return False, "", []
        if info["kind"] == "FastAPI":
            return True, "", []
        inc = includes.get(key)
        if not inc or key in seen:
            return False, info["prefix"], info["flags"]
        i = inc[0]
        ok, pre, fl = router_chain((i["parent"], i["recv"]), seen + (key,))
        return ok, join(pre, i["prefix"], info["prefix"]), fl + i["flags"] + info["flags"]

    # Flask globals
    fl_before = {}
    for s in py:
        for d in defs[s.path]:
            for dn, _ in d["decos"]:
                bm = re.match(r"(\w+)\.before_(?:app_)?request$", dn)
                if bm and re.search(r"(?i)login|auth|current_user|jwt|token|abort\(\s*40[13]|session\[", d["body"]):
                    fl_before[bm.group(1)] = f"{bm.group(1)}.before_request({d['name']})"
        for m in re.finditer(r"(\w+)\.before_request\(\s*(\w+)\s*\)", s.text):
            fl_before[m.group(1)] = f"{m.group(1)}.before_request({m.group(2)})"
    fl_prefix = {}
    for s in py:
        for m in re.finditer(r"(\w+)\s*=\s*Blueprint\(([^)]*)\)", s.text):
            pm = re.search(r"url_prefix\s*=\s*['\"]([^'\"]*)", m.group(2))
            fl_prefix[m.group(1)] = pm.group(1) if pm else ""
        for m in re.finditer(r"register_blueprint\(\s*([\w.]+)[^)]*?url_prefix\s*=\s*['\"]([^'\"]*)", s.text):
            fl_prefix[m.group(1).split(".")[-1]] = m.group(2)
    flask_rl = bool(re.search(r"Limiter\([^)]*default_limits", alltext, re.S))
    if flask_rl:
        report["globals"].append("Flask-Limiter default_limits")
    if app_deps:
        report["globals"].append("FastAPI(dependencies=...)")
    for s in py:
        for d in defs[s.path]:
            if d["kind"] != "def":
                continue
            for dn, dargs in d["decos"]:
                dm = re.match(r"(\w+)\.(\w+)$", dn)
                if not dm or dm.group(2) not in PY_VERB:
                    continue
                a = split_args(dargs)
                path = lit(a[0]) if a and lit(a[0]) is not None else None
                if path is None:
                    pa = next((lit(x.split("=", 1)[1]) for x in a if re.match(r"path\s*=", x)), None)
                    if pa is None:
                        continue
                    path = pa
                rv, verb = dm.group(1), dm.group(2)
                is_flask = verb == "route" or ("flask" in s.text.lower() and (s.path, rv) not in routers)
                if verb in ("route", "api_route"):
                    mm = re.search(r"methods\s*=\s*[\[(]([^\])]*)", dargs)
                    methods = [x.upper() for x in strings_in(mm.group(1))] if mm else (["GET"] if verb == "route" else ["ANY"])
                elif verb == "websocket":
                    methods = ["WS"]
                else:
                    methods = [verb.upper()]
                if is_flask:
                    full = join(fl_prefix.get(rv, ""), path)
                    ok, flags = True, []
                    if rv in fl_before:
                        flags.append(("auth", fl_before[rv]))
                    if "app" in fl_before and rv != "app":
                        flags.append(("auth", fl_before["app"]))
                else:
                    ok, pre, flags = router_chain((s.path, rv))
                    flags = flags + app_deps
                    full = join(pre, path)
                for method in methods:
                    r = new_route("flask" if is_flask else "fastapi", method, full, s, d["line"], d["name"], group=f"{s.rel}:{rv}")
                    r["ids"] = id_params(path)
                    if not is_flask:
                        for pm in re.finditer(r"\b(\w+)\s*:\s*(?:int|str|UUID|uuid\.UUID)\b(?!\s*=\s*(?:Depends|Path|Body))", d["params"]):
                            if ID_NAME.search(pm.group(1)) and pm.group(1) not in r["ids"]:
                                r["ids"].append(pm.group(1))
                    r["body"] = d["body"]
                    for k, label in flags + deps_flags(dargs, aliases) + deps_flags(d["params"], aliases):
                        add_flag(r, k, label)
                    for on, oargs in d["decos"]:
                        if on == dn:
                            continue
                        k = classify(on)
                        if k == "role" and on.endswith("login_required"):
                            k = "auth"
                        if on.endswith("limit") or on.endswith("exempt") and "limiter" in on:
                            k = "rl" if on.endswith("limit") else None
                        if k:
                            add_flag(r, k, f"@{on}" + (f"({oargs.strip()[:40]})" if oargs.strip() else ""))
                        elif not re.match(r"^(\w+\.)?(route|get|post|put|patch|delete|doc|expect|response|marshal\w*|cache\w*|"
                                          r"cross_origin|csrf\.exempt|staticmethod|classmethod|wraps|retry|log\w*)$", on):
                            report["unclassified"][on] += 1
                    if flask_rl and is_flask and not r["rate_limit"] and not any(on.endswith("exempt") for on, _ in d["decos"]):
                        add_flag(r, "rl", "Flask-Limiter default_limits")
                    if re.search(r"\b(user|current_user|me)\.(id|tenant_id|org_id|account_id)\b", d["body"]):
                        r["owner_hint"] = bool(OWN_RX.search(d["body"]))
                    if r["auth"] == "none" and INLINE_AUTH.search(d["body"]):
                        add_flag(r, "auth", "in-handler check")
                    if r["auth"] == "none" and not ok:
                        r["auth"] = "unknown"
                        r["notes"].append("router include not found: dependencies added where it is included are not visible")
                    routes.append(r)
    routes += django(py, defs, by_path, report)
    return routes


DRF_BASE = re.compile(r"APIView|ViewSet|GenericAPIView|(List|Create|Retrieve|Update|Destroy)\w*APIView")


def django(py, defs, by_path, report):
    urls = [s for s in py if "urlpatterns" in s.text]
    if not urls:
        return []
    alltext = "\n".join(s.text for s in py)
    rf = re.search(r"DEFAULT_PERMISSION_CLASSES['\"]\s*:\s*[\[(]([^\])]*)", alltext)
    drf_default = None
    if rf:
        cls = re.findall(r"([\w.]+)['\"]", rf.group(1)) or re.findall(r"([\w.]+)", rf.group(1))
        names = [c.split(".")[-1] for c in cls]
        if names and not all(n == "AllowAny" for n in names):
            drf_default = ("role" if any(n not in ("IsAuthenticated", "IsAuthenticatedOrReadOnly") for n in names) else "auth",
                           "DEFAULT_PERMISSION_CLASSES " + ",".join(names))
            report["globals"].append(drf_default[1])
    login_mw = bool(re.search(r"LoginRequiredMiddleware", alltext))
    if login_mw:
        report["globals"].append("LoginRequiredMiddleware")
    drf_rl = bool(re.search(r"DEFAULT_THROTTLE_CLASSES", alltext))
    if drf_rl:
        report["globals"].append("DEFAULT_THROTTLE_CLASSES")
    index = defaultdict(list)
    for p, ds in defs.items():
        for d in ds:
            if d["cls"] is None:
                index[d["name"]].append(d)
    # include graph
    entries, included = defaultdict(list), {}
    for s in urls:
        t = s.text
        routers = {}
        for m in re.finditer(r"(\w+)\.register\(\s*r?['\"]([^'\"]*)['\"]\s*,\s*([\w.]+)", t):
            routers.setdefault(m.group(1), []).append((m.group(2), m.group(3), s.line(m.start())))
        for m in re.finditer(r"\b(path|re_path|url)\(", t):
            p = m.end() - 1
            args = split_args(t[p + 1:close_of(t, p) - 1])
            if len(args) < 2 or lit(args[0]) is None:
                continue
            route, target = lit(args[0]), args[1]
            im = re.match(r"include\(\s*(?:\(\s*)?['\"]([\w.]+)['\"]", target)
            rm = re.match(r"include\(\s*(\w+)\.urls", target)
            if im:
                f = py_module_file(by_path, im.group(1))
                if f:
                    included[f] = (s.path, route)
            elif rm and rm.group(1) in routers:
                for pre, vs, ln in routers[rm.group(1)]:
                    entries[s.path].append((join(route, pre), vs, ln, "viewset"))
            else:
                entries[s.path].append((route, target, s.line(m.start()), "view"))
        if re.search(r"urlpatterns\s*\+=\s*\w+\.urls", t):
            for rname, regs in routers.items():
                for pre, vs, ln in regs:
                    entries[s.path].append((pre, vs, ln, "viewset"))

    def prefix(f, seen=()):
        if f not in included or f in seen:
            return ""
        parent, route = included[f]
        return join(prefix(parent, seen + (f,)), route)

    routes = []
    for f, es in entries.items():
        s = by_path[f]
        pre = prefix(f)
        for route, target, ln, kind in es:
            route_clean = re.sub(r"^\^|\$$", "", route)
            path = join(pre, route_clean)
            name = re.sub(r"\.as_view\(.*", "", target, flags=re.S).split(".")[-1].strip()
            d = next(iter(sorted(index.get(name, []), key=lambda x: "views" not in x["src"].rel)), None)
            if kind == "viewset":
                ro = d is not None and "ReadOnly" in d["bases"]
                rows = [("GET", path, False)] + ([] if ro else [("POST", path, False)])
                rows += [("GET", join(path, "{pk}"), True)] + ([] if ro else [("PUT", join(path, "{pk}"), True),
                                                                              ("PATCH", join(path, "{pk}"), True),
                                                                              ("DELETE", join(path, "{pk}"), True)])
            elif d is not None and d["kind"] == "class":
                ms = [x["name"].upper() for x in defs[d["src"].path] if x["cls"] == d["name"] and x["name"] in ("get", "post", "put", "patch", "delete")]
                rows = [(m, path, False) for m in (ms or ["ANY"])]
            else:
                am = next((a for n, a in (d["decos"] if d else []) if n in ("api_view", "require_http_methods")), None)
                ms = [x.upper() for x in strings_in(am)] if am else []
                if d and any(n == "require_POST" for n, _ in d["decos"]):
                    ms = ["POST"]
                rows = [(m, path, False) for m in (ms or ["ANY"])]
            for method, p, detail in rows:
                r = new_route("django", method, p, s, ln, name, group=name)
                r["ids"] = id_params(p)
                if d is None:
                    r["auth"] = "unknown"
                    r["notes"].append(f"view {name} not found")
                    routes.append(r)
                    continue
                r["file"], r["line"] = d["src"].rel, d["line"]
                body = d["body"]
                if d["kind"] == "class":
                    r["body"] = body
                    is_drf = bool(DRF_BASE.search(d["bases"]))
                    pc = re.search(r"permission_classes\s*=\s*[\[(]([^\])]*)", body)
                    if pc:
                        names = re.findall(r"(\w+)", pc.group(1))
                        for n in names:
                            if n == "AllowAny":
                                add_flag(r, "public", "AllowAny")
                            elif n in ("IsAuthenticated", "IsAuthenticatedOrReadOnly"):
                                if n.endswith("ReadOnly") and method == "GET":
                                    add_flag(r, "public", n)
                                else:
                                    add_flag(r, "auth", n)
                            else:
                                add_flag(r, "role", n)
                    elif is_drf and drf_default:
                        add_flag(r, *drf_default)
                    for b in re.findall(r"(\w+Mixin)", d["bases"]):
                        k = classify(b)
                        if k:
                            add_flag(r, "role" if "Permission" in b or "UserPassesTest" in b else "auth", b)
                    for n, a in d["decos"]:
                        if n == "method_decorator":
                            k = classify(a.split(",")[0])
                            if k:
                                add_flag(r, "auth" if "login" in a else k, f"@method_decorator({a.split(',')[0].strip()})")
                    if re.search(r"throttle_classes\s*=", body):
                        add_flag(r, "rl", "throttle_classes")
                    elif is_drf and drf_rl:
                        add_flag(r, "rl", "DEFAULT_THROTTLE_CLASSES")
                    if re.search(r"def\s+get_queryset[\s\S]*?request\.user", body) or "request.user" in body:
                        r["owner_hint"] = True
                    elif detail or r["ids"]:
                        if re.search(r"queryset\s*=|get_object|objects\.(get|filter)", body):
                            r["idor"] = ("medium" if re.search(r"queryset\s*=\s*\w+\.objects\.all\(\)", body) else "low",
                                         "detail view loads by pk from a queryset that is not filtered by request.user")
                else:
                    r["body"] = body
                    for n, a in d["decos"]:
                        k = classify(n)
                        if n == "permission_classes":
                            for pn in re.findall(r"(\w+)", a):
                                if pn == "AllowAny":
                                    add_flag(r, "public", "AllowAny")
                                elif pn.startswith("IsAuthenticated"):
                                    add_flag(r, "auth", pn)
                                else:
                                    add_flag(r, "role", pn)
                        elif n in ("ratelimit", "throttle_classes"):
                            add_flag(r, "rl", "@" + n)
                        elif n in ("login_required",):
                            add_flag(r, "auth", "@login_required")
                        elif n == "login_not_required":
                            add_flag(r, "public", "@login_not_required")
                        elif k:
                            add_flag(r, k, "@" + n)
                    if r["auth"] == "none" and any(n == "api_view" for n, _ in d["decos"]) and drf_default:
                        add_flag(r, *drf_default)
                if r["auth"] == "none" and login_mw:
                    add_flag(r, "auth", "LoginRequiredMiddleware")
                if r["auth"] == "none" and INLINE_AUTH.search(body or ""):
                    add_flag(r, "auth", "in-handler check")
                routes.append(r)
    return routes


# --- Spring (best effort) -------------------------------------------------------------------------
SPRING_VERB = re.compile(r"^(Get|Post|Put|Patch|Delete|Request)Mapping$")


def ant_rx(p):
    p = re.sub(r"\{[^}]*\}", "\0", p)
    p = re.escape(p).replace(r"\*\*", ".*").replace(r"\*", "[^/]*").replace("\0", "[^/]+").replace("\\\0", "[^/]+")
    return re.compile("^" + p + "$")


def spring(srcs, report):
    jv = [s for s in srcs if s.ext in (".java", ".kt")]
    if not jv:
        return []
    rules, any_rule = [], None
    for s in jv:
        if not re.search(r"SecurityFilterChain|HttpSecurity", s.text):
            continue
        for m in re.finditer(r"(requestMatchers|antMatchers|mvcMatchers|anyRequest)\s*\(([^)]*)\)\s*\.\s*(\w+)\s*\(([^)]*)\)", s.text):
            pats = strings_in(m.group(2))
            verb = re.search(r"HttpMethod\.(\w+)", m.group(2))
            if m.group(1) == "anyRequest":
                any_rule = any_rule or (m.group(3), m.group(4))
                rules.append(([".*"], None, m.group(3), m.group(4)))
            else:
                rules.append((pats, verb.group(1) if verb else None, m.group(3), m.group(4)))
    if rules:
        report["globals"].append("SecurityFilterChain (%d rules)" % len(rules))
    routes = []
    for s in jv:
        if not re.search(r"@(Rest)?Controller\b", s.text):
            continue
        t = s.text
        for c in classes(t):
            if not any(d[0] in ("RestController", "Controller") for d in c["decos"]):
                continue
            rm = next((d for d in c["decos"] if d[0] == "RequestMapping"), None)
            prefix = (strings_in(rm[1]) or [""])[0] if rm else ""
            for seg in segments(t, c["body_start"], c["body_end"]):
                mb = member(t, *seg, csharp=False)
                if not mb:
                    continue
                for d in mb["decos"]:
                    vm = SPRING_VERB.match(d[0])
                    if not vm:
                        continue
                    verb = vm.group(1).upper()
                    if verb == "REQUEST":
                        mm = re.search(r"RequestMethod\.(\w+)", d[1])
                        verb = mm.group(1) if mm else "ANY"
                    sub = (strings_in(d[1]) or [""])[0]
                    path = join(prefix, sub)
                    r = new_route("spring", verb, path, s, s.line(mb["at"]), f"{c['name']}.{mb['name']}", group=c["name"])
                    r["ids"] = id_params(path)
                    r["body"] = mb["body"]
                    if "@AuthenticationPrincipal" in mb["params"] and OWN_RX.search(mb["body"]):
                        r["owner_hint"] = True
                    for dd, where in [(x, "") for x in mb["decos"]] + [(x, f" on {c['name']}") for x in c["decos"]]:
                        if dd[0] in ("PreAuthorize", "Secured", "RolesAllowed", "PostAuthorize"):
                            expr = " ".join(strings_in(dd[1]))
                            if re.search(r"permitAll", expr):
                                add_flag(r, "public", f"@{dd[0]}(permitAll){where}")
                            elif re.search(r"has\w*(Role|Authority|Permission)|@\w+\.", expr) or dd[0] != "PreAuthorize":
                                add_flag(r, "role", f"@{dd[0]}({expr[:40]}){where}")
                                if re.search(r"#\w+|principal|authentication\.", expr):
                                    r["owner_hint"] = True
                            else:
                                add_flag(r, "auth", f"@{dd[0]}({expr[:40]}){where}")
                        elif re.search(r"RateLimit", dd[0]):
                            add_flag(r, "rl", f"@{dd[0]}{where}")
                    if r["auth"] == "none":
                        for pats, mverb, action, arg in rules:
                            if mverb and mverb != verb:
                                continue
                            if any(p == ".*" or ant_rx(p).match(path) for p in pats):
                                if action == "permitAll":
                                    add_flag(r, "public", "SecurityFilterChain permitAll")
                                elif action in ("authenticated", "fullyAuthenticated"):
                                    add_flag(r, "auth", "SecurityFilterChain authenticated")
                                elif action != "denyAll":
                                    add_flag(r, "role", f"SecurityFilterChain {action}({arg[:30]})")
                                break
                    routes.append(r)
    return routes


# --- allowlist, findings, output ------------------------------------------------------------------
def load_allowlist(path):
    rules = []
    if path and os.path.isfile(path):
        with open(path, encoding="utf-8", errors="replace") as fh:
            for ln in fh:
                ln = ln.split("#", 1)[0].strip()
                if not ln:
                    continue
                parts = ln.split(None, 1)
                if len(parts) == 2 and re.match(r"^[A-Z*]+$", parts[0]):
                    rules.append((parts[0], norm_path(parts[1])))
                else:
                    rules.append(("*", norm_path(ln)))
    return rules


def allowlisted(r, rules):
    p = norm_path(r["path"])
    return any((m in ("*", "ANY") or m == r["method"]) and (fnmatch.fnmatchcase(p, pat) or p == pat) for m, pat in rules)


def F(sev, rule, r, msg, conf, why, fix):
    return {"severity": sev, "rule": rule, "confidence": conf, "method": r["method"], "path": r["path"], "file": r["file"],
            "line": r["line"], "handler": r["handler"], "message": msg, "why": why, "fix": fix}


def needs_rl(r, ws):
    wanted = RL_SIGNED_IN_WORDS if r["auth"] == "required" else RL_PUBLIC_WORDS
    return r["method"] in WRITE and has_phrase(ws, wanted) and not r["rate_limit"] and not r["roles"]


def findings_for(routes):
    out = []
    groups = defaultdict(list)
    for r in routes:
        groups[(r["group"])].append(r)
    for r in routes:
        if r["allowlisted"]:
            if needs_rl(r, words(r["path"] + " " + r["handler"])):
                out.append(F("medium", "no-rate-limit", r, "credential or code endpoint has no visible rate limit", "medium",
                             "Login, signup, reset and OTP endpoints can be brute-forced or used to send paid SMS/email without a limit (OWASP API2, API4).",
                             "Add a per-IP and per-account limit (express-rate-limit, @Throttle, [EnableRateLimiting], django-ratelimit, slowapi) or confirm the gateway does it."))
            continue
        ws = words(r["path"])
        hw = words(r["handler"])
        flow = has_phrase(ws + hw, AUTH_FLOW)
        if r["auth"] in ("none", "public") and SECRET_CHECK.search((r["body"] or "") + (r.get("ctx") or "")):
            out.append(F("low", "unauthenticated", r, "no auth middleware, but the handler checks a signature or shared secret; confirm it runs before any side effect",
                         "medium", "Webhooks and service-to-service calls authenticate with a signature or shared key instead of a user session.",
                         "Keep the check first in the handler, compare in constant time, and add the route to .api-auth-public."))
            continue
        siblings = [x for x in groups[r["group"]] if x is not r and x["method"] in WRITE]
        if r["auth"] == "none" and r["method"] in WRITE:
            sib_auth = [x for x in siblings if x["auth"] == "required"]
            note = (" " + r["notes"][0]) if r["notes"] else ""
            if flow:
                out.append(F("low", "unauthenticated", r, "state-changing route with no auth; looks like an intended public auth/infra endpoint" + note,
                             "low", "Login, signup, webhooks and health checks are public by design. Confirm, then add it to .api-auth-public.",
                             "If intended: add `%s %s` to .api-auth-public. Webhooks: verify the provider's signature." % (r["method"], r["path"])))
            elif len(sib_auth) >= 2 and len(sib_auth) >= len(siblings) / 2:
                out.append(F("high", "inconsistent", r, "write route has no auth while %d of %d sibling writes in %s require it%s" %
                             (len(sib_auth), len(siblings), r["group"].split(":")[0], note), "high" if r["notes"] else "medium",
                             "One forgotten guard on a controller where the rest are protected is the classic broken-access-control bug (OWASP API5).",
                             "Add the same auth the siblings use, or better, move auth to the controller/router level so new routes inherit it."))
            else:
                out.append(F("high", "unauthenticated", r, "state-changing route with no visible authentication" + note,
                             "high" if r["notes"] and "registered before" in r["notes"][0] else "medium",
                             "Anyone who can reach the server can call it (OWASP API2/API5).",
                             "Require auth globally (deny by default) and allowlist the few public routes; or add the guard/middleware to this route."))
        elif r["auth"] in ("none", "public") and not flow and (set(ws) | set(hw)) & SENSITIVE:
            explicit = r["auth"] == "public"
            out.append(F("medium" if explicit else "high", "public-sensitive", r,
                         "public route touches %s%s" % (", ".join(sorted((set(ws) | set(hw)) & SENSITIVE)),
                                                       f" (marked public by {r['public_via']})" if explicit else " and has no visible auth"),
                         "medium" if explicit else "medium",
                         "Reads of user, payment, export or admin data without auth leak data at scale (OWASP API1/API3/API5).",
                         "Require auth here, or confirm it is meant to be public and add it to .api-auth-public."))
        gw = set(ws) | set(words(r["group"]))
        if r["auth"] == "required" and not r["roles"] and (gw & ADMIN_STRONG or (r["method"] in WRITE and set(ws) & ADMIN_WRITE) or
                                                            (r["method"] == "DELETE" and set(ws) & {"user", "users", "accounts"})):
            out.append(F("medium", "no-role-check", r, "admin-style route requires login but no role or permission", "medium",
                         "Any signed-in user, including a self-registered one, can call admin functions (OWASP API5).",
                         "Add a role/permission check (Roles/Policy, @Roles + RolesGuard, permission_classes, HasPermission...)."))
        if r["auth"] == "required" and not r["roles"] and r["method"] in WRITE:
            sib_roles = [x for x in siblings if x["roles"]]
            if len(sib_roles) >= 2 and len(sib_roles) >= len(siblings) * 0.6:
                out.append(F("medium", "inconsistent", r, "write route requires login only, while %d of %d sibling writes in %s also check a role/permission" %
                             (len(sib_roles), len(siblings), r["group"].split(":")[0]), "medium",
                             "When every other write on a controller names a permission, the one without is usually a forgotten check (OWASP API5).",
                             "Add the permission the siblings use, or document why any signed-in user may call it."))
        # an endpoint that needs a role is an admin operation, not a credential guess target
        if needs_rl(r, ws + hw):
            out.append(F("medium", "no-rate-limit", r, "credential or code endpoint has no visible rate limit", "medium",
                         "Login, signup, reset and OTP endpoints can be brute-forced or used to send paid SMS/email without a limit (OWASP API2, API4).",
                         "Add a per-IP and per-account limit (express-rate-limit, @Throttle, [EnableRateLimiting], django-ratelimit, slowapi) or confirm the gateway does it."))
        admin_route = r["roles"] and (set(ws) | set(words(r["group"]))) & ADMIN_STRONG
        if r["auth"] != "none" and r.get("idor") and not admin_route:  # admin consoles reach every tenant by design
            conf, why = r["idor"]
            out.append(F("medium", "idor-risk", r, f"id route {why}", conf,
                         "If ids are guessable, one user can read or change another user's record by editing the URL (OWASP API1 BOLA).",
                         "Scope the query to the caller (where id = :id AND owner_id = :currentUser / tenant), or check ownership and return 404. Read the handler before reporting."))
    return out


def build(root, allowlist_path=None):
    srcs = discover(root)
    report = {"globals": [], "unclassified": Counter()}
    routes = []
    for fn in (aspnet, nest, nextjs, spring):
        routes += fn(srcs, report)
    routes += express(srcs, root, report)
    routes += python(srcs, report)
    rules = load_allowlist(allowlist_path or os.path.join(root, ".api-auth-public"))
    for r in routes:
        r["allowlisted"] = allowlisted(r, rules)
        if r["allowlisted"] and r["auth"] != "required":
            r["auth"], r["public_via"] = "public", r["public_via"] or ".api-auth-public"
        if "idor" not in r:
            idor_check(r)
    seen, uniq = set(), []
    for r in routes:
        k = (r["method"], r["path"], r["file"], r["line"])
        if k not in seen:
            seen.add(k)
            uniq.append(r)
    uniq.sort(key=lambda r: (r["path"], r["method"]))
    return uniq, findings_for(uniq), report, len(rules)


def public_row(r):
    return {k: r[k] for k in ("method", "path", "auth", "via", "roles", "public_via", "rate_limit", "rl_via", "ids", "file", "line",
                              "handler", "framework", "allowlisted", "notes")}


def auth_cell(r):
    if r["auth"] == "required":
        return "yes"
    if r["auth"] == "public":
        return "public"
    return "?" if r["auth"] == "unknown" else "NO"


def via_cell(r):
    return r["public_via"] if r["auth"] == "public" else ", ".join(r["via"])


def main():
    ap = argparse.ArgumentParser(description="Map API routes and flag broken access control (read-only).")
    ap.add_argument("path", nargs="?", default=".")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--json", action="store_true")
    g.add_argument("--md", action="store_true")
    g.add_argument("--csv", action="store_true")
    ap.add_argument("--no-table", action="store_true")
    ap.add_argument("--fail-on", default="medium", choices=SEV)
    ap.add_argument("--allowlist")
    a = ap.parse_args()
    if not os.path.isdir(a.path):
        print(f"Not a directory: {a.path}", file=sys.stderr)
        sys.exit(2)
    routes, fs, report, n_allow = build(a.path, a.allowlist)
    if not routes:
        print("No API routes found (looked for Express/Fastify/Koa, Next.js, NestJS, FastAPI, Flask, Django, ASP.NET Core, Spring).", file=sys.stderr)
        sys.exit(2)
    fs.sort(key=lambda x: (SEV.index(x["severity"]), x["rule"], x["path"]))
    counts = {s: sum(1 for x in fs if x["severity"] == s) for s in SEV}
    by_rule = Counter(x["rule"] for x in fs)
    auth_counts = Counter(r["auth"] for r in routes)
    skipped = Counter(r.get("idor_skip") for r in routes if r.get("idor_skip"))
    summary = {"routes": len(routes), "auth": dict(auth_counts), "frameworks": dict(Counter(r["framework"] for r in routes)),
               "globals": report["globals"], "allowlist_rules": n_allow, "id_routes_not_analysed": dict(skipped),
               "unclassified": report["unclassified"].most_common(20)}
    if a.json:
        print(json.dumps({"summary": summary, "counts": counts, "by_rule": dict(by_rule), "routes": [public_row(r) for r in routes],
                          "findings": fs}, indent=2))
    elif a.csv:
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["method", "path", "auth", "via", "roles", "rate_limit", "id_params", "file", "line", "handler", "findings"])
        fmap = defaultdict(list)
        for x in fs:
            fmap[(x["method"], x["path"], x["file"], x["line"])].append(x["rule"])
        for r in routes:
            w.writerow([r["method"], r["path"], r["auth"], via_cell(r), ";".join(r["roles"]), r["rl_via"] if r["rate_limit"] else "",
                        ";".join(r["ids"]), r["file"], r["line"], r["handler"], ";".join(fmap[(r["method"], r["path"], r["file"], r["line"])])])
        print(buf.getvalue(), end="")
    elif a.md:
        print(f"# API route inventory\n\n{len(routes)} routes · " + " · ".join(f"{v} {k}" for k, v in auth_counts.items()))
        if report["globals"]:
            print("\nGlobal mechanisms seen: " + "; ".join(f"`{x}`" for x in report["globals"]))
        print("\n| Method | Path | Auth | How | Roles / permissions | Rate limit | Handler |\n|---|---|---|---|---|---|---|")
        for r in routes:
            cell = lambda s: str(s).replace("|", "\\|")
            print(f"| {r['method']} | `{cell(r['path'])}` | {auth_cell(r)} | {cell(via_cell(r))} | {cell(', '.join(r['roles']))} | "
                  f"{cell(r['rl_via']) if r['rate_limit'] else ''} | {cell(r['file'])}:{r['line']} |")
        if fs:
            print("\n## Findings\n\n| Severity | Rule | Confidence | Route | Detail |\n|---|---|---|---|---|")
            for x in fs:
                print(f"| {x['severity']} | {x['rule']} | {x['confidence']} | `{x['method']} {x['path']}` | {x['message'].replace('|', '/')} |")
        print("\n_Static analysis: shows where authorization is visibly missing, not that it is correct._")
    else:
        print(f"🔐 {len(routes)} routes · " + " · ".join(f"{k} {v}" for k, v in sorted(auth_counts.items())) +
              (f" · allowlist {n_allow} rule(s)" if n_allow else ""))
        if report["globals"]:
            print("   global: " + "; ".join(report["globals"]))
        if not a.no_table:
            print(f"\n{'METHOD':<7} {'PATH':<48} {'AUTH':<6} {'HOW':<34} {'ROLES':<24} {'RL':<3} LOCATION")
            for r in routes:
                print(f"{r['method']:<7} {r['path'][:48]:<48} {auth_cell(r):<6} {via_cell(r)[:34]:<34} {', '.join(r['roles'])[:24]:<24} "
                      f"{'yes' if r['rate_limit'] else '-':<3} {r['file']}:{r['line']}")
        explained = set()
        for x in fs:
            print(f"\n{ICON[x['severity']]} {x['severity'].upper():<7} {x['rule']:<16} ({x['confidence']} confidence) {x['method']} {x['path']}")
            print(f"    {x['message']}")
            print(f"    at {x['file']}:{x['line']}" + (f" ({x['handler']})" if x["handler"] else ""))
            if x["rule"] not in explained:
                explained.add(x["rule"])
                print(f"    why: {x['why']}\n    fix: {x['fix']}")
        print("\n" + (", ".join(f"{v} {k}" for k, v in counts.items() if v) or "✅ No findings.") +
              ("  [" + ", ".join(f"{v} {k}" for k, v in by_rule.items()) + "]" if fs else ""))
        if skipped:
            print("id routes not checked for IDOR: " + ", ".join(f"{v} {k}" for k, v in skipped.items()) + " (read those handlers yourself)")
        if report["unclassified"]:
            print("unrecognised guards/middleware/attributes on routes: " +
                  ", ".join(f"{n}×{c}" for n, c in report["unclassified"].most_common(12)))
        print("Static analysis can't prove authorization is correct; it shows where it is visibly missing.")
    sys.exit(1 if any(SEV.index(x["severity"]) <= SEV.index(a.fail_on) for x in fs) else 0)


if __name__ == "__main__":
    main()
