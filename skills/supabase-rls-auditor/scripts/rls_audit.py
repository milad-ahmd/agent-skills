#!/usr/bin/env python3
"""Find row-level-security holes in a Supabase / Postgres project. Stdlib only, read-only, offline.

Usage: python3 rls_audit.py [path] [--schemas public,api] [--json | --md] [--fail-on LEVEL]
  path       project root, directory or single .sql file (default: .)
  --schemas  schemas exposed through the Data API (default: [api] schemas from supabase/config.toml, else public)
  --fail-on  lowest severity that makes the exit code 1: critical|high|medium|low|info (default: never fail)

SQL: every *.sql file. Files under a migrations/ folder are replayed first, in file-name order (Supabase names
them by timestamp), then the other .sql files (schema dumps, seed.sql) in path order. Only the final state is
judged, so a later `enable row level security`, `drop policy` or `drop table` changes the verdict.
Code: .js/.ts/.jsx/.tsx/.mjs/.cjs/.vue/.svelte/.astro/.html/.json/.dart/.swift/.kt files and .env* files are
read for service-role keys that reach the browser or the app bundle.

Exit codes: 0 nothing at or above --fail-on · 1 findings at or above it · 2 no .sql or code files found

Parser limits (a clean run is not a proof):
  - It splits statements on top-level `;`, honouring -- and /* */ comments, '...' and E'...' strings,
    "quoted identifiers" and $tag$ dollar quotes. Function bodies are opaque, except DO blocks, whose
    plain DDL statements are replayed. A DO block that builds `enable row level security` with EXECUTE
    marks the tables that exist at that point as "maybe enabled" (reported medium, not critical).
  - Unqualified names resolve to the schema from the last `set search_path` in the file, else public.
  - It never connects to a database, so tables created from the dashboard and never dumped are invisible.
It never prints a full key: JWTs and secret keys are shown redacted.
"""
import argparse
import base64
import json
import os
import re
import sys

SEV = ["critical", "high", "medium", "low", "info"]
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "vendor", "__pycache__", "dist", "build", ".next", ".nuxt",
             ".svelte-kit", ".output", ".vercel", ".cache", "coverage", "target", ".turbo", ".expo", "Pods"}
CODE_EXT = (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".vue", ".svelte", ".astro", ".html", ".json",
            ".dart", ".swift", ".kt")
MOBILE_EXT = (".dart", ".swift", ".kt")
PUBLIC_PREFIX = r"(?:NEXT_PUBLIC_|VITE_|REACT_APP_|EXPO_PUBLIC_|NUXT_PUBLIC_|GATSBY_|PUBLIC_)"
PUBLIC_SECRET_VAR = re.compile(r"\b" + PUBLIC_PREFIX + r"\w*(?:SERVICE_?ROLE|SUPABASE\w*SECRET)\w*", re.I)
SERVICE_VAR = re.compile(r"\b\w*SERVICE_?ROLE(?:_?KEY)?\w*\b|\bSUPABASE_SECRET_KEY\b")
JWT = re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{10,}")
SB_SECRET = re.compile(r"\bsb_secret_[A-Za-z0-9_-]{16,}")
SERVER_SEGMENTS = {"api", "server", "servers", "functions", "scripts", "script", "migrations", "supabase", "backend",
                   "workers", "worker", "cron", "jobs", "edge", "admin-server", "trigger", "seed", "tests", "test",
                   "__tests__", "e2e"}
SERVER_FILE = re.compile(r"(^|[./+])(route|middleware|proxy|server|actions?|instrumentation)\.[cm]?[jt]sx?$"
                         r"|\.server\.[cm]?[jt]sx?$|^\+server\.[jt]s$|^\+page\.server\.[jt]s$|^\+layout\.server\.[jt]s$"
                         r"|\.(test|spec)\.[cm]?[jt]sx?$|(^|\.)config\.[cm]?[jt]s$")
SENSITIVE = re.compile(r"(?i)e_?mail|phone|token|secret|password|passwd|ssn|birth|dob|salary|iban|card|api_?key|address|"
                       r"ip_addr|stripe|invite_code")
REF = "https://supabase.com/docs/guides/database/postgres/row-level-security"
LINT = "https://supabase.com/docs/guides/database/database-advisors?lint="

# rule id -> (default severity, title, reference)
RULES = {
    "rls-disabled": ("critical", "Table in an exposed schema has RLS disabled", LINT + "0013_rls_disabled_in_public"),
    "policies-without-rls": ("critical", "Policies exist but RLS was never enabled", LINT + "0007_policy_exists_rls_disabled"),
    "permissive-write-policy": ("high", "Write policy allows every row", LINT + "0024_permissive_rls_policy"),
    "public-read-policy": ("low", "Read policy returns every row", REF),
    "user-metadata-in-policy": ("high", "Policy trusts user_metadata, which users can edit", LINT + "0015_rls_references_user_metadata"),
    "security-definer-view": ("high", "View bypasses RLS of the tables it reads", LINT + "0010_security_definer_view"),
    "auth-users-exposed": ("critical", "View in an exposed schema reads auth.users", LINT + "0002_auth_users_exposed"),
    "security-definer-search-path": ("medium", "SECURITY DEFINER function without a fixed search_path", LINT + "0011_function_search_path_mutable"),
    "public-bucket": ("medium", "Storage bucket is public", "https://supabase.com/docs/guides/storage/buckets/fundamentals"),
    "rls-enabled-no-policy": ("info", "RLS enabled with no policies (API sees no rows)", LINT + "0008_rls_enabled_no_policy"),
    "service-role-in-client": ("critical", "Service-role key reachable from browser or app code", "https://supabase.com/docs/guides/api/api-keys"),
    "service-role-key-committed": ("high", "Service-role key hardcoded in the repo", "https://supabase.com/docs/guides/api/api-keys"),
}


# --- tokenizer ------------------------------------------------------------------------------------------------
class Tok:
    __slots__ = ("kind", "val", "pos")

    def __init__(self, kind, val, pos):
        self.kind, self.val, self.pos = kind, val, pos  # kind: word | qident | str | dollar | num | op

    def __repr__(self):
        return f"{self.kind}:{self.val}"


DOLLAR_TAG = re.compile(r"\$([A-Za-z_][A-Za-z0-9_]*)?\$")


def tokenize(sql):
    """Tokens with source offsets. Words are lower-cased; quoted identifiers keep their case."""
    out, i, n = [], 0, len(sql)
    while i < n:
        c = sql[i]
        if c.isspace():
            i += 1
        elif sql.startswith("--", i):
            j = sql.find("\n", i)
            i = n if j < 0 else j
        elif sql.startswith("/*", i):
            depth, i = 1, i + 2
            while i < n and depth:
                if sql.startswith("/*", i):
                    depth, i = depth + 1, i + 2
                elif sql.startswith("*/", i):
                    depth, i = depth - 1, i + 2
                else:
                    i += 1
        elif c == "'" or (c in "eE" and sql.startswith("'", i + 1)):
            esc = c != "'"
            j = i + (2 if esc else 1)
            buf = []
            while j < n:
                if esc and sql[j] == "\\":
                    buf.append(sql[j:j + 2])
                    j += 2
                elif sql[j] == "'":
                    if sql.startswith("''", j):
                        buf.append("'")
                        j += 2
                    else:
                        j += 1
                        break
                else:
                    buf.append(sql[j])
                    j += 1
            out.append(Tok("str", "".join(buf), i))
            i = j
        elif c == '"':
            j, buf = i + 1, []
            while j < n:
                if sql.startswith('""', j):
                    buf.append('"')
                    j += 2
                elif sql[j] == '"':
                    j += 1
                    break
                else:
                    buf.append(sql[j])
                    j += 1
            out.append(Tok("qident", "".join(buf), i))
            i = j
        elif c == "$" and DOLLAR_TAG.match(sql, i):
            tag = DOLLAR_TAG.match(sql, i).group(0)
            end = sql.find(tag, i + len(tag))
            end = n if end < 0 else end
            out.append(Tok("dollar", sql[i + len(tag):end], i))
            i = end + len(tag)
        elif c.isalpha() or c == "_":
            m = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*").match(sql, i)
            out.append(Tok("word", m.group(0).lower(), i))
            i = m.end()
        elif c.isdigit():
            m = re.compile(r"\d+(\.\d+)?").match(sql, i)
            out.append(Tok("num", m.group(0), i))
            i = m.end()
        else:
            two = sql[i:i + 2]
            if two in ("->", "::", "<>", "!=", ">=", "<=", "||"):
                if sql.startswith("->>", i):
                    two = "->>"
                out.append(Tok("op", two, i))
                i += len(two)
            else:
                out.append(Tok("op", c, i))
                i += 1
    return out


def statements(toks):
    cur = []
    for t in toks:
        if t.kind == "op" and t.val == ";":
            if cur:
                yield cur
            cur = []
        else:
            cur.append(t)
    if cur:
        yield cur


def is_w(t, *words):
    return t is not None and t.kind == "word" and t.val in words


def ident(t):
    return t is not None and t.kind in ("word", "qident")


def at(toks, i):
    return toks[i] if 0 <= i < len(toks) else None


def qname(toks, i, default):
    """Read [schema.]name at i. Returns ((schema, name), next index) or (None, i)."""
    if not ident(at(toks, i)):
        return None, i
    a = toks[i].val
    if at(toks, i + 1) is not None and toks[i + 1].kind == "op" and toks[i + 1].val == "." and ident(at(toks, i + 2)):
        return (a, toks[i + 2].val), i + 3
    return (default, a), i + 1


def skip_words(toks, i, *words):
    while is_w(at(toks, i), *words):
        i += 1
    return i


def paren_end(toks, i):
    """toks[i] is '('. Return the index of its matching ')'."""
    depth = 0
    for j in range(i, len(toks)):
        if toks[j].kind == "op" and toks[j].val == "(":
            depth += 1
        elif toks[j].kind == "op" and toks[j].val == ")":
            depth -= 1
            if depth == 0:
                return j
    return len(toks) - 1


def is_op(t, v):
    return t is not None and t.kind == "op" and t.val == v


def fmt_name(key):
    s, n = key

    def q(x):
        return x if re.fullmatch(r"[a-z_][a-z0-9_]*", x) else '"' + x.replace('"', '""') + '"'
    return f"{q(s)}.{q(n)}"


# --- project state replay -------------------------------------------------------------------------------------
class State:
    def __init__(self, schemas):
        self.schemas = schemas
        self.tables = {}      # key -> dict(file, line, rls(True/False/"maybe"), policies{name: p}, cols, revoked set, grants)
        self.views = {}       # key -> dict(file, line, invoker, refs, text)
        self.funcs = {}       # (key) -> dict(file, line, secdef, search_path, sig)
        self.buckets = {}     # id -> dict(file, line, public)
        self.orphan_policies = []

    # helpers
    def table(self, key):
        return self.tables.get(key)


class Replayer:
    def __init__(self, state):
        self.st = state

    def run_file(self, rel, text):
        self.rel, self.text, self.default = rel, text, "public"
        self.run_tokens(tokenize(text))

    def run_tokens(self, toks):
        for stmt in statements(toks):
            try:
                self.stmt(stmt)
            except (IndexError, AttributeError):
                pass  # unparseable statement: ignore rather than guess

    def line(self, t):
        return self.text.count("\n", 0, t.pos) + 1

    def src(self, toks, a, b):
        """Source text from toks[a] to toks[b] inclusive, whitespace collapsed."""
        if a > b or a >= len(toks):
            return ""
        end_tok = toks[b]
        end = end_tok.pos + max(len(end_tok.val), 1) + (2 if end_tok.kind in ("str", "qident") else 0)
        return re.sub(r"\s+", " ", self.text[toks[a].pos:end]).strip()

    def stmt(self, t):
        w = t[0].val if t[0].kind == "word" else ""
        if w == "set" and is_w(at(t, 1), "search_path") or (w == "set" and is_w(at(t, 1), "local", "session") and is_w(at(t, 2), "search_path")):
            vals = [x.val for x in t if x.kind in ("word", "qident", "str") and x.val not in ("set", "local", "session", "search_path", "to")]
            vals = [v.split(",")[0].strip().strip('"') for v in vals if v]
            if vals and vals[0] not in ("", "pg_catalog", "$user"):
                self.default = vals[0]
        elif w == "create":
            self.create(t)
        elif w == "alter":
            self.alter(t)
        elif w == "drop":
            self.drop(t)
        elif w == "grant" or w == "revoke":
            self.grant(t, w)
        elif w == "insert" and is_w(at(t, 1), "into"):
            self.insert(t)
        elif w == "update":
            self.update(t)
        elif w == "do":
            body = next((x for x in t if x.kind in ("dollar", "str")), None)
            if body is not None:
                self.do_block(body)

    # DO $$ ... $$: replay plain DDL inside, and note dynamic RLS enabling
    def do_block(self, body):
        inner = Replayer(self.st)
        inner.rel, inner.default = self.rel, self.default
        inner.text = self.text
        base = body.pos + self.text[body.pos:].find(body.val) if body.val else body.pos
        toks = tokenize(body.val)
        for x in toks:
            x.pos += base
        for stmt in statements(toks):
            for k, x in enumerate(stmt):
                if is_w(x, "create", "alter", "drop", "grant", "revoke") and (k == 0 or is_w(stmt[k - 1], "begin", "then", "else", "loop")):
                    inner.text = self.text
                    try:
                        inner.stmt(stmt[k:])
                    except (IndexError, AttributeError):
                        pass
                    break
        dynamic = any(x.kind == "str" and re.search(r"(?i)enable\s+row\s+level\s+security", x.val) for x in toks)
        if dynamic and any(is_w(x, "execute") for x in toks):
            for v in self.st.tables.values():
                if v["rls"] is False:
                    v["rls"] = "maybe"
                    v["rls_line"] = (self.rel, self.line(body))

    def create(self, t):
        i = 1
        i = skip_words(t, i, "or", "replace", "unlogged", "global", "local", "temporary", "temp", "recursive")
        if is_w(at(t, i), "table"):
            if is_w(at(t, i - 1), "temporary", "temp"):
                return
            self.create_table(t, i + 1)
        elif is_w(at(t, i), "view"):
            self.create_view(t, i + 1)
        elif is_w(at(t, i), "policy"):
            self.create_policy(t, i + 1)
        elif is_w(at(t, i), "function", "procedure"):
            self.create_function(t, i + 1)

    def create_table(self, t, i):
        ine = is_w(at(t, i), "if")
        i = skip_words(t, i, "if", "not", "exists")
        key, j = qname(t, i, self.default)
        if key is None:
            return
        cols, refs_auth = [], None
        if is_op(at(t, j), "("):
            end = paren_end(t, j)
            depth, start = 0, True
            for k in range(j + 1, end):
                x = t[k]
                if is_op(x, "("):
                    depth += 1
                elif is_op(x, ")"):
                    depth -= 1
                elif depth == 0 and is_op(x, ","):
                    start = True
                    continue
                elif depth == 0 and start and ident(x) and not is_w(x, "constraint", "primary", "unique", "foreign", "check", "exclude", "like"):
                    cols.append(x.val)
                if depth == 0 and start and ident(x):
                    start = False
                if is_w(x, "references") and is_w(at(t, k + 1), "auth") and cols and refs_auth is None:
                    refs_auth = cols[-1]
        prev = self.st.tables.get(key)
        if prev and ine:
            return
        self.st.tables[key] = {"file": self.rel, "line": self.line(t[0]), "rls": False, "rls_line": None,
                               "policies": prev["policies"] if prev else {}, "cols": cols, "owner_col": refs_auth,
                               "revoked": set(), "grants": []}

    def create_view(self, t, i):
        key, j = qname(t, i, self.default)
        if key is None:
            return
        if is_op(at(t, j), "("):
            j = paren_end(t, j) + 1
        invoker = False
        if is_w(at(t, j), "with") and is_op(at(t, j + 1), "("):
            end = paren_end(t, j + 1)
            invoker = self.invoker_opt(t[j + 2:end], False)
            j = end + 1
        refs = set()
        for k in range(j, len(t)):
            if ident(t[k]) and is_op(at(t, k + 1), ".") and ident(at(t, k + 2)):
                refs.add((t[k].val, t[k + 2].val))
            elif ident(t[k]) and is_w(at(t, k - 1), "from", "join") and not is_op(at(t, k + 1), "."):
                refs.add((self.default, t[k].val))
        self.st.views[key] = {"file": self.rel, "line": self.line(t[0]), "invoker": invoker, "refs": refs}

    @staticmethod
    def invoker_opt(opts, current):
        for k, x in enumerate(opts):
            if is_w(x, "security_invoker"):
                v = opts[k + 2] if is_op(at(opts, k + 1), "=") and k + 2 < len(opts) else None
                return v is None or str(v.val).lower() in ("true", "on", "1", "yes")
        return current

    def create_policy(self, t, i):
        if not ident(at(t, i)):
            return
        name = t[i].val
        if not is_w(at(t, i + 1), "on"):
            return
        key, j = qname(t, i + 2, self.default)
        p = {"name": name, "cmd": "all", "roles": ["public"], "using": None, "check": None, "restrictive": False,
             "file": self.rel, "line": self.line(t[0])}
        self.policy_clauses(t, j, p)
        tab = self.st.tables.get(key)
        if tab is None:
            tab = self.st.tables[key] = {"file": None, "line": None, "rls": False, "rls_line": None, "policies": {},
                                         "cols": [], "owner_col": None, "revoked": set(), "grants": []}
        tab["policies"][name] = p

    def policy_clauses(self, t, j, p):
        while j < len(t):
            x = t[j]
            if is_w(x, "as") and is_w(at(t, j + 1), "permissive", "restrictive"):
                p["restrictive"] = t[j + 1].val == "restrictive"
                j += 2
            elif is_w(x, "for") and is_w(at(t, j + 1), "all", "select", "insert", "update", "delete"):
                p["cmd"] = t[j + 1].val
                j += 2
            elif is_w(x, "to"):
                roles, j = [], j + 1
                while ident(at(t, j)) and not is_w(t[j], "using", "with"):
                    roles.append(t[j].val.lower())
                    j += 1
                    if is_op(at(t, j), ","):
                        j += 1
                p["roles"] = roles
            elif is_w(x, "using") and is_op(at(t, j + 1), "("):
                end = paren_end(t, j + 1)
                p["using"] = self.src(t, j + 2, end - 1)
                j = end + 1
            elif is_w(x, "with") and is_w(at(t, j + 1), "check") and is_op(at(t, j + 2), "("):
                end = paren_end(t, j + 2)
                p["check"] = self.src(t, j + 3, end - 1)
                j = end + 1
            elif is_w(x, "rename") and is_w(at(t, j + 1), "to") and ident(at(t, j + 2)):
                p["rename"] = t[j + 2].val
                j += 3
            else:
                j += 1

    def create_function(self, t, i):
        key, j = qname(t, i, self.default)
        if key is None or not is_op(at(t, j), "("):
            return
        end = paren_end(t, j)
        sig = self.src(t, j + 1, end - 1) if end > j + 1 else ""
        header = [x for x in t[end + 1:] if x.kind != "dollar"]
        secdef = any(is_w(x, "definer") and is_w(at(header, k - 1), "security") for k, x in enumerate(header))
        sp = any(is_w(x, "set") and is_w(at(header, k + 1), "search_path") for k, x in enumerate(header))
        self.st.funcs[key] = {"file": self.rel, "line": self.line(t[0]), "secdef": secdef, "search_path": sp, "sig": sig}

    def alter(self, t):
        if is_w(at(t, 1), "table"):
            i = skip_words(t, 2, "if", "exists", "only")
            key, j = qname(t, i, self.default)
            if key is None:
                return
            words = [x.val if x.kind == "word" else "" for x in t]
            tab = self.st.tables.get(key)
            for k in range(j, len(t) - 3):
                if words[k] in ("enable", "disable") and words[k + 1:k + 4] == ["row", "level", "security"]:
                    if tab is None:
                        tab = self.st.tables[key] = {"file": None, "line": None, "rls": False, "rls_line": None,
                                                     "policies": {}, "cols": [], "owner_col": None, "revoked": set(), "grants": []}
                    tab["rls"] = words[k] == "enable"
                    tab["rls_line"] = (self.rel, self.line(t[k]))
            if tab is not None and is_w(at(t, j), "rename") and is_w(at(t, j + 1), "to") and ident(at(t, j + 2)):
                self.st.tables[(key[0], t[j + 2].val)] = self.st.tables.pop(key)
            elif tab is not None and is_w(at(t, j), "set") and is_w(at(t, j + 1), "schema") and ident(at(t, j + 2)):
                self.st.tables[(t[j + 2].val, key[1])] = self.st.tables.pop(key)
        elif is_w(at(t, 1), "view"):
            i = skip_words(t, 2, "if", "exists")
            key, j = qname(t, i, self.default)
            v = self.st.views.get(key)
            if v is None:
                return
            if is_w(at(t, j), "set") and is_op(at(t, j + 1), "("):
                v["invoker"] = self.invoker_opt(t[j + 2:paren_end(t, j + 1)], v["invoker"])
            elif is_w(at(t, j), "reset") and any(is_w(x, "security_invoker") for x in t[j:]):
                v["invoker"] = False
            elif is_w(at(t, j), "rename") and is_w(at(t, j + 1), "to") and ident(at(t, j + 2)):
                self.st.views[(key[0], t[j + 2].val)] = self.st.views.pop(key)
        elif is_w(at(t, 1), "policy"):
            if not ident(at(t, 2)) or not is_w(at(t, 3), "on"):
                return
            key, j = qname(t, 4, self.default)
            tab = self.st.tables.get(key)
            p = tab and tab["policies"].get(t[2].val)
            if not p:
                return
            p["line"], p["file"] = self.line(t[0]), self.rel
            self.policy_clauses(t, j, p)
            if p.get("rename"):
                tab["policies"][p.pop("rename")] = tab["policies"].pop(t[2].val)
        elif is_w(at(t, 1), "function", "procedure"):
            key, j = qname(t, 2, self.default)
            f = self.st.funcs.get(key)
            if f is None:
                return
            for k in range(j, len(t)):
                if is_w(t[k], "set") and is_w(at(t, k + 1), "search_path"):
                    f["search_path"] = True
                elif is_w(t[k], "reset") and is_w(at(t, k + 1), "search_path", "all"):
                    f["search_path"] = False
                elif is_w(t[k], "security") and is_w(at(t, k + 1), "invoker"):
                    f["secdef"] = False
                elif is_w(t[k], "security") and is_w(at(t, k + 1), "definer"):
                    f["secdef"] = True

    def drop(self, t):
        kind = t[1].val if ident(at(t, 1)) else ""
        if kind == "policy":
            i = skip_words(t, 2, "if", "exists")
            if ident(at(t, i)) and is_w(at(t, i + 1), "on"):
                key, _ = qname(t, i + 2, self.default)
                tab = self.st.tables.get(key)
                if tab:
                    tab["policies"].pop(t[i].val, None)
            return
        if kind not in ("table", "view", "function", "procedure"):
            return
        i = skip_words(t, 2, "if", "exists")
        store = {"table": self.st.tables, "view": self.st.views}.get(kind, self.st.funcs)
        while i < len(t):
            key, j = qname(t, i, self.default)
            if key is None:
                break
            store.pop(key, None)
            if is_op(at(t, j), "("):
                j = paren_end(t, j) + 1
            if not is_op(at(t, j), ","):
                break
            i = j + 1

    def grant(self, t, w):
        on = next((k for k, x in enumerate(t) if is_w(x, "on")), None)
        tgt = next((k for k, x in enumerate(t) if is_w(x, "to" if w == "grant" else "from")), None)
        if on is None or tgt is None or tgt < on:
            return
        privs = {x.val for x in t[1:on] if x.kind == "word"}
        roles = {x.val.lower() for x in t[tgt + 1:] if ident(x)}
        i = skip_words(t, on + 1, "table")
        if is_w(at(t, i), "all", "sequence", "sequences", "function", "functions", "schema", "routine", "routines"):
            return
        keys = []
        while i < tgt:
            key, j = qname(t, i, self.default)
            if key is None:
                break
            keys.append(key)
            i = j + 1 if is_op(at(t, j), ",") else tgt
        for key in keys:
            tab = self.st.tables.get(key)
            if tab is None:
                continue
            hit = roles & {"anon", "authenticated", "public"}
            if w == "revoke" and privs & {"all", "select"}:
                tab["revoked"] |= hit | ({"anon", "authenticated"} if "public" in hit else set())
            elif w == "grant" and "anon" in hit | ({"anon"} if "public" in hit else set()):
                tab["revoked"] -= {"anon"}
                tab["grants"].append((self.rel, self.line(t[0]), " ".join(sorted(privs))))
            elif w == "grant" and "authenticated" in hit:
                tab["revoked"] -= {"authenticated"}

    def insert(self, t):
        key, j = qname(t, 2, self.default)
        if key != ("storage", "buckets") or not is_op(at(t, j), "("):
            return
        end = paren_end(t, j)
        cols = [x.val for x in t[j + 1:end] if ident(x)]
        k = end + 1
        if not is_w(at(t, k), "values"):
            return
        k += 1
        while is_op(at(t, k), "("):
            e = paren_end(t, k)
            vals, cur, depth = [], [], 0
            for x in t[k + 1:e]:
                if is_op(x, "("):
                    depth += 1
                elif is_op(x, ")"):
                    depth -= 1
                if depth == 0 and is_op(x, ","):
                    vals.append(cur)
                    cur = []
                else:
                    cur.append(x)
            vals.append(cur)
            row = dict(zip(cols, vals))
            bid = row.get("id") or row.get("name")
            if bid and bid[0].kind == "str":
                pub = row.get("public")
                self.st.buckets[bid[0].val] = {"file": self.rel, "line": self.line(t[0]),
                                               "public": bool(pub) and is_w(pub[0], "true")}
            k = e + 1
            if is_op(at(t, k), ","):
                k += 1

    def update(self, t):
        key, j = qname(t, 1, self.default)
        if key != ("storage", "buckets") or not is_w(at(t, j), "set"):
            return
        pub = next((t[k + 2] for k in range(j, len(t) - 2) if is_w(t[k], "public") and is_op(t[k + 1], "=")), None)
        ids = [t[k + 2].val for k in range(j, len(t) - 2) if is_w(t[k], "id", "name") and is_op(t[k + 1], "=") and t[k + 2].kind == "str"]
        if pub is None:
            return
        for bid in ids:
            self.st.buckets[bid] = {"file": self.rel, "line": self.line(t[0]), "public": is_w(pub, "true")}


# --- verdicts ---------------------------------------------------------------------------------------------------
def norm_expr(e):
    s = re.sub(r"\s+", "", (e or "").lower())
    s = s.replace("select", "").replace("(", "").replace(")", "")
    s = s.replace("::text", "").replace('"', "")
    return s


ALWAYS = {"true", "1=1", "'t'", "'true'"}
ANY_USER = {"auth.role='authenticated'", "auth.uidisnotnull", "auth.jwtisnotnull", "auth.uid<>null",
            "current_user='authenticated'", "auth.jwt->>'role'='authenticated'"}


def allows_all(expr, table_key):
    """'all' if the expression is always true, 'users' if true for any signed-in user, else None."""
    s = norm_expr(expr)
    if s in ALWAYS:
        return "all"
    if s in ANY_USER:
        return "users"
    if table_key == ("storage", "objects") and re.fullmatch(r"bucket_id='[^']*'", s):
        return "all"
    return None


def finding(rule, file, line, obj, message, why, fix, severity=None):
    sev, title, ref = RULES[rule]
    return {"severity": severity or sev, "rule": rule, "title": title, "file": file, "line": line, "object": obj,
            "message": message, "why": why, "fix": fix, "reference": ref}


def owner_hint(tab):
    if tab and tab.get("owner_col"):
        return tab["owner_col"]
    for c in (tab or {}).get("cols", []):
        if c in ("user_id", "owner_id", "profile_id", "created_by", "author_id", "account_id"):
            return c
    return "<owner_column>"


def sql_findings(st):
    out = []
    exposed = set(st.schemas)
    for key, tab in st.tables.items():
        name = fmt_name(key)
        in_api = key[0] in exposed
        pols = list(tab["policies"].values())
        where = (tab["file"], tab["line"]) if tab["file"] else (pols[0]["file"], pols[0]["line"]) if pols else (None, None)
        if where[0] is None:
            continue
        own = owner_hint(tab)
        cond = f"(select auth.uid()) = {own}"
        if in_api and tab["rls"] is not True:
            rev = tab["revoked"]
            grants = "; explicitly granted to anon at " + ", ".join(f"{f}:{ln}" for f, ln, _ in tab["grants"][:2]) if tab["grants"] else ""
            if tab["rls"] == "maybe":
                sev, who = "medium", "anyone with the anon key"
                extra = f" A DO block at {tab['rls_line'][0]}:{tab['rls_line'][1]} may enable RLS dynamically; confirm in the dashboard."
            else:
                sev, extra = ("low" if {"anon", "authenticated"} <= rev else "high" if "anon" in rev else None), ""
                who = "signed-in users" if "anon" in rev else "anyone with the anon key"
                if sev == "low":
                    who = "only roles you granted explicitly"
            fix = (f"alter table {name} enable row level security;\n"
                   f"create policy \"{key[1]}_select_own\" on {name} for select to authenticated\n"
                   f"  using ({cond});")
            if pols:
                out.append(finding("policies-without-rls", *where, name,
                                   f"{name} has {len(pols)} policies but RLS is not enabled, so none of them apply",
                                   f"Policies are ignored until RLS is on: {who} can read, change and delete every row "
                                   f"through the REST API{grants}.{extra}",
                                   f"alter table {name} enable row level security;", sev))
            else:
                out.append(finding("rls-disabled", *where, name, f"{name} is in the API schema and RLS is not enabled",
                                   f"{who[0].upper() + who[1:]} can read, change and delete every row of {name} through the "
                                   f"REST API (GET/PATCH/DELETE /rest/v1/{key[1]}){grants}.{extra}", fix, sev))
            continue
        if in_api and tab["rls"] is True and not pols:
            out.append(finding("rls-enabled-no-policy", *where, name, f"{name} has RLS on and no policies",
                               "Deny-all for anon and authenticated: the API returns no rows. Fine for server-only tables; "
                               "if the app reads it from the browser, add a policy.",
                               f"-- only if the browser needs it:\ncreate policy \"{key[1]}_select_own\" on {name} for select "
                               f"to authenticated\n  using ({cond});"))
        if not (in_api or key == ("storage", "objects")) or tab["rls"] is not True:
            continue
        for p in pols:
            if p["restrictive"]:
                continue
            roles = set(p["roles"])
            if not roles & {"public", "anon", "authenticated"}:
                continue
            anon = bool(roles & {"public", "anon"})
            pq = f'"{p["name"]}"'
            if key == ("storage", "objects"):
                b = re.search(r"bucket_id\s*=\s*'([^']*)'", " ".join(x for x in (p["using"], p["check"]) if x))
                cond = (f"bucket_id = '{b.group(1) if b else '<bucket>'}' "
                        "and (storage.foldername(name))[1] = (select auth.uid()::text)")
            meta = " ".join(x for x in (p["using"], p["check"]) if x)
            if re.search(r"user_metadata|raw_user_meta_data", meta, re.I):
                out.append(finding("user-metadata-in-policy", p["file"], p["line"], f"{name} policy {pq}",
                                   f"policy {pq} on {name} decides access from user_metadata",
                                   "Any signed-in user can change their own user_metadata with supabase.auth.updateUser(), "
                                   "so they can give themselves whatever role or tenant this policy checks.",
                                   f"-- store the claim in app_metadata (only the service role can write it) or a table:\n"
                                   f"drop policy {pq} on {name};\ncreate policy {pq} on {name} for {p['cmd']} to authenticated\n"
                                   f"  using ((auth.jwt() -> 'app_metadata' ->> 'role') = 'admin');"))
            if p["cmd"] == "select":
                kind = allows_all(p["using"], key)
                if kind:
                    who = "anyone with the anon key" if anon and kind == "all" else "any signed-in user"
                    hot = sorted({c for c in tab["cols"] + [key[1]] if SENSITIVE.search(c)})
                    note = (f"Columns such as {', '.join(hot[:4])} look private." if hot else
                            "Fine for public data; a leak if rows hold emails, phone numbers or anything private.")
                    out.append(finding("public-read-policy", p["file"], p["line"], f"{name} policy {pq}",
                                       (f"{who} can list and read every file in bucket {cond.split(chr(39))[1]}" if key == ("storage", "objects") else f"{who} can read every row of {name}"),
                                       f"Policy {pq} is {p['using']!r} for {', '.join(sorted(roles))}. {note}",
                                       f"-- if rows are private:\ndrop policy {pq} on {name};\ncreate policy {pq} on {name} "
                                       f"for select to authenticated\n  using ({cond});",
                                       "medium" if hot else None))
                continue
            # the clause that picks which rows: USING for existing rows, WITH CHECK (falls back to USING) for inserts
            clause, expr = ("with check", p["check"] if p["check"] is not None else p["using"]) if p["cmd"] == "insert" \
                else ("using", p["using"])
            kind = allows_all(expr, key)
            if not kind:
                continue
            exprs = [(clause, expr)]
            everyone = anon and kind == "all"
            who = "anyone with the anon key" if everyone else "any signed-in user"
            verb = {"insert": "insert any row into", "update": "change every row of", "delete": "delete every row of",
                    "all": "read, change and delete every row of"}[p["cmd"]]
            if p["cmd"] == "insert":
                sev = "medium" if everyone else "low"
                verb = "upload files to any path in" if key == ("storage", "objects") else \
                    f"insert rows with any values (including another user's {own}) into"
            else:
                sev = "critical" if everyone else "high"
            check = f" with check ({cond})" if p["cmd"] in ("all", "update", "insert") else ""
            using = f" using ({cond})" if p["cmd"] != "insert" else ""
            out.append(finding("permissive-write-policy", p["file"], p["line"], f"{name} policy {pq}",
                               f"{who} can {verb} {name}",
                               f"Policy {pq} ({p['cmd'].upper()} to {', '.join(sorted(roles))}) is "
                               f"{' / '.join(f'{c} ({x})' for c, x in exprs if x)}, which does not tie rows to the caller.",
                               f"drop policy {pq} on {name};\ncreate policy {pq} on {name} for {p['cmd']} to authenticated\n "
                               f"{using}{check};", sev))
    for key, v in st.views.items():
        if key[0] not in exposed or v["invoker"]:
            continue
        name = fmt_name(key)
        fix = f"alter view {name} set (security_invoker = on);  -- Postgres 15+"
        if ("auth", "users") in v["refs"]:
            out.append(finding("auth-users-exposed", v["file"], v["line"], name, f"view {name} exposes auth.users",
                               "The view runs as its owner and sits in the API schema, so anon and authenticated users can "
                               "read emails and other auth.users columns through /rest/v1/" + key[1] + ".",
                               fix + f"\n-- or move it out of the API: alter view {name} set schema private;\n"
                               f"revoke all on {name} from anon, authenticated;"))
            continue
        rls_refs = sorted(fmt_name(r) for r in v["refs"] if st.tables.get(r, {}).get("rls") is True)
        if rls_refs:
            out.append(finding("security-definer-view", v["file"], v["line"], name,
                               f"view {name} ignores RLS on {', '.join(rls_refs)}",
                               "Views run with their owner's rights (postgres) unless security_invoker is set, so every row "
                               f"of {rls_refs[0]} is readable through /rest/v1/{key[1]} even though the table has policies.",
                               fix))
    for key, f in st.funcs.items():
        if key[0] in exposed and f["secdef"] and not f["search_path"]:
            name = fmt_name(key)
            out.append(finding("security-definer-search-path", f["file"], f["line"], f"{name}({f['sig']})",
                               f"SECURITY DEFINER function {name} has no fixed search_path",
                               "It runs as its owner and bypasses RLS. Without a pinned search_path, a role that can create "
                               "objects in a schema on the path can shadow a table or function it calls. It is also callable "
                               f"by anon via POST /rest/v1/rpc/{key[1]} unless EXECUTE is revoked (advisor lint 0028).",
                               f"alter function {name}({f['sig']}) set search_path = '';\n"
                               f"-- then schema-qualify every table in the body (public.x, auth.users)\n"
                               f"-- and, if browsers must not call it: revoke execute on function {name}({f['sig']}) from anon, public;"))
    for bid, b in st.buckets.items():
        if b["public"]:
            out.append(finding("public-bucket", b["file"], b["line"], f"storage bucket '{bid}'",
                               f"storage bucket '{bid}' is public",
                               "Anyone who has or guesses a file's URL can download it without signing in, and storage.objects "
                               "policies do not apply to those downloads. Fine for avatars and marketing images, not for "
                               "documents, invoices or uploads.",
                               f"update storage.buckets set public = false where id = '{bid}';\n"
                               f"-- then serve files with supabase.storage.from('{bid}').createSignedUrl(path, 60)"))
    return out


# --- client / key scan ------------------------------------------------------------------------------------------
def b64json(seg):
    try:
        return json.loads(base64.urlsafe_b64decode(seg + "=" * (-len(seg) % 4)))
    except (ValueError, UnicodeDecodeError):
        return None


def jwt_role(token):
    """(role, iss) from an unverified JWT payload, or (None, None)."""
    parts = token.split(".")
    p = b64json(parts[1]) if len(parts) == 3 else None
    return (p.get("role"), p.get("iss")) if isinstance(p, dict) else (None, None)


def redact(v):
    return v[:10] + "…" + "(redacted)"


def find_pkg(path, root, cache):
    d = os.path.dirname(os.path.abspath(path))
    root = os.path.abspath(root)
    while True:
        if d in cache:
            return cache[d]
        pj = os.path.join(d, "package.json")
        if os.path.isfile(pj):
            try:
                with open(pj, encoding="utf-8", errors="replace") as f:
                    data = json.load(f)
                deps = set((data.get("dependencies") or {})) | set((data.get("devDependencies") or {}))
            except (ValueError, OSError, AttributeError):
                deps = set()
            cache[d] = (d, deps)
            return cache[d]
        if d == root or os.path.dirname(d) == d:
            cache[d] = (None, set())
            return cache[d]
        d = os.path.dirname(d)


SSR = {"next", "nuxt", "@sveltejs/kit", "@remix-run/node", "@remix-run/react", "astro", "@angular/ssr", "gatsby",
       "@tanstack/react-start", "react-router"}
SPA = {"vite", "react-scripts", "expo", "react-native", "@vue/cli-service", "parcel"}


def classify(path, text, root, cache):
    """'client', 'server' or 'unknown' for a code file."""
    rel = os.path.relpath(path, root).replace(os.sep, "/")
    parts = rel.lower().split("/")
    base = parts[-1]
    head = text[:400].lstrip()
    if re.match(r"""^(['"])use server\1""", head) or re.search(r"""import\s+['"]server-only['"]""", text):
        return "server"
    if set(parts[:-1]) & SERVER_SEGMENTS or SERVER_FILE.search(base) or base.endswith(".d.ts"):
        return "server"
    if re.match(r"""^(['"])use client\1""", head):
        return "client"
    if base.endswith(MOBILE_EXT) or base.endswith((".vue", ".svelte", ".html")):
        return "client"
    if "public" in parts[:-1]:
        return "client"
    pkg_dir, deps = find_pkg(path, root, cache)
    if deps & SPA and not deps & SSR:
        if "src" in parts or "app" in parts or "components" in parts or deps & {"expo", "react-native"}:
            return "client"
    return "unknown"


def code_findings(files, root):
    out, cache = [], {}
    for path in files:
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                text = f.read()
        except OSError:
            continue
        rel = os.path.relpath(path, root).replace(os.sep, "/")
        base = os.path.basename(path)
        is_env = base.startswith(".env")
        is_example = is_env and re.search(r"example|sample|template|dist", base)
        kind = "env" if is_env else classify(path, text, root, cache)

        def ln(pos):
            return text.count("\n", 0, pos) + 1
        for m in PUBLIC_SECRET_VAR.finditer(text):
            out.append(finding("service-role-in-client", rel, ln(m.start()), m.group(0),
                               f"{m.group(0)} puts a server-only Supabase key in a public env variable",
                               "Bundlers inline every variable with this prefix into the JavaScript sent to browsers. Anyone "
                               "can read it from the bundle, and the service-role key bypasses every RLS policy.",
                               f"# rename to a server-only variable (no public prefix) and use it only in server code\n"
                               f"SUPABASE_SERVICE_ROLE_KEY=<from the dashboard>\n# then rotate the old key: Dashboard > "
                               f"Project Settings > API keys"))
            break
        tokens = [(m, "jwt") for m in JWT.finditer(text)] + [(m, "sb") for m in SB_SECRET.finditer(text)]
        for m, tkind in tokens:
            if tkind == "jwt":
                role, iss = jwt_role(m.group(0))
                if role != "service_role" or iss == "supabase-demo":
                    continue  # anon keys are meant to be public; supabase-demo is the local CLI default key
            line_text = text[text.rfind("\n", 0, m.start()) + 1:text.find("\n", m.start())]
            public_env = is_env and re.search(r"\b" + PUBLIC_PREFIX, line_text)
            if is_env and not public_env and not is_example:
                continue  # a server env file is where this key belongs; env-secrets-guard checks it is gitignored
            what = "service_role JWT" if tkind == "jwt" else "sb_secret_ key"
            if kind == "client" or public_env:
                out.append(finding("service-role-in-client", rel, ln(m.start()), redact(m.group(0)),
                                   f"hardcoded {what} in browser/app code",
                                   "Anyone who opens the app can extract this key, and it bypasses every RLS policy: full "
                                   "read, write and delete on every table and bucket.",
                                   "Rotate the key now (Dashboard > Project Settings > API keys), use the anon/publishable "
                                   "key in the client, and move privileged calls to a server route or Edge Function."))
            else:
                out.append(finding("service-role-key-committed", rel, ln(m.start()), redact(m.group(0)),
                                   f"hardcoded {what} in {'an example env file' if is_example else 'a committed file'}",
                                   "Anyone with read access to the repo (or its history) gets a key that bypasses RLS.",
                                   "Rotate the key (Dashboard > Project Settings > API keys) and read it from "
                                   "process.env.SUPABASE_SERVICE_ROLE_KEY on the server instead."))
        if kind == "client":
            m = SERVICE_VAR.search(text)
            if m and not PUBLIC_SECRET_VAR.search(text):
                out.append(finding("service-role-in-client", rel, ln(m.start()), m.group(0),
                                   f"client-side file references {m.group(0)}",
                                   "This file ships to the browser. If the bundler fills in this value the key is public; if "
                                   "not, the code silently runs with no key. Either way privileged calls belong on the server.",
                                   "Move the call that needs the service role to a server route, server action or Edge "
                                   "Function, and use the anon/publishable key in the browser.", "high"))
    return out


# --- discovery and main -----------------------------------------------------------------------------------------
def discover(root):
    sql, code = [], []
    if os.path.isfile(root):
        return ([root], []) if root.endswith(".sql") else ([], [root])
    for d, dirs, files in os.walk(root):
        dirs[:] = sorted(x for x in dirs if x not in SKIP_DIRS)
        for f in sorted(files):
            p = os.path.join(d, f)
            if f.endswith(".sql"):
                sql.append(p)
            elif (f.endswith(CODE_EXT) and not f.endswith((".min.js", "package-lock.json")) and f != "tsconfig.json") or f.startswith(".env"):
                code.append(p)
    mig = sorted((p for p in sql if "/migrations/" in p.replace(os.sep, "/")), key=lambda p: (os.path.dirname(p), os.path.basename(p)))
    rest = [p for p in sql if p not in set(mig)]
    return mig + rest, code


def config_schemas(root):
    p = os.path.join(root if os.path.isdir(root) else os.path.dirname(root), "supabase", "config.toml")
    try:
        with open(p, encoding="utf-8") as f:
            text = f.read()
    except OSError:
        return None
    m = re.search(r"^\[api\][^\[]*?^\s*schemas\s*=\s*\[([^\]]*)\]", text, re.M | re.S)
    if not m:
        return None
    # storage and graphql_public are platform-managed (Supabase enables RLS on storage.objects itself)
    vals = [v for v in re.findall(r"""["']([^"']+)["']""", m.group(1)) if v not in ("graphql_public", "storage")]
    return vals or None


def audit(root, schemas=None):
    schemas = schemas or config_schemas(root) or ["public"]
    sql, code = discover(root)
    base = root if os.path.isdir(root) else os.path.dirname(root) or "."
    st = State(schemas)
    for t in ("objects", "buckets"):  # created by Supabase with RLS already enabled
        st.tables[("storage", t)] = {"file": None, "line": None, "rls": True, "rls_line": None, "policies": {},
                                     "cols": ["bucket_id", "owner_id"], "owner_col": "owner_id", "revoked": set(), "grants": []}
    rp = Replayer(st)
    for p in sql:
        try:
            with open(p, encoding="utf-8", errors="replace") as f:
                rp.run_file(os.path.relpath(p, base).replace(os.sep, "/"), f.read())
        except (OSError, RecursionError):
            continue
    found = sql_findings(st) + code_findings(code, base)
    found.sort(key=lambda f: (SEV.index(f["severity"]), f["file"], f["line"]))
    stats = {"sql_files": len(sql), "code_files": len(code), "tables": sum(1 for k, v in st.tables.items() if v["file"] and k[0] in schemas),
             "schemas": schemas}
    return found, stats


def text_report(found, stats):
    counts = {k: sum(f["severity"] == k for f in found) for k in SEV}
    out = [f"supabase-rls-auditor: {len(found)} findings · {stats['tables']} tables in {', '.join(stats['schemas'])} · "
           f"{stats['sql_files']} .sql files, {stats['code_files']} code files"
           + (" (" + ", ".join(f"{n} {k}" for k, n in counts.items() if n) + ")" if found else "")]
    for f in found:
        out += ["", f"{f['severity'].upper():8} {f['rule']}  {f['file']}:{f['line']}  [{f['object']}]",
                f"  {f['message']}", f"  why: {f['why']}", "  fix:"] + ["    " + x for x in f["fix"].splitlines()] + [f"  ref: {f['reference']}"]
    return "\n".join(out)


def md_report(found, stats):
    out = ["# Supabase RLS audit", "",
           f"{len(found)} findings · {stats['tables']} tables in `{', '.join(stats['schemas'])}` · {stats['sql_files']} SQL files", "",
           "| Severity | Rule | Where | Object | Issue |", "|---|---|---|---|---|"]
    for f in found:
        out.append(f"| {f['severity']} | `{f['rule']}` | `{f['file']}:{f['line']}` | `{f['object']}` | {f['message'].replace('|', '/')} |")
    for f in found:
        out += ["", f"## {f['severity'].upper()}: {f['message']}", "", f"`{f['file']}:{f['line']}`. {f['why']}", "",
                "```sql", f["fix"], "```"]
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Static row-level-security audit for Supabase projects.")
    ap.add_argument("path", nargs="?", default=".")
    ap.add_argument("--schemas", help="comma-separated exposed schemas (default: supabase/config.toml, else public)")
    fmt = ap.add_mutually_exclusive_group()
    fmt.add_argument("--json", action="store_true")
    fmt.add_argument("--md", action="store_true")
    ap.add_argument("--fail-on", choices=SEV, help="exit 1 when a finding is at or above this severity")
    a = ap.parse_args(argv)
    schemas = [s.strip() for s in a.schemas.split(",") if s.strip()] if a.schemas else None
    found, stats = audit(a.path, schemas)
    if not stats["sql_files"] and not stats["code_files"]:
        print("supabase-rls-auditor: no .sql or code files found", file=sys.stderr)
        return 2
    if a.json:
        print(json.dumps({"stats": stats, "counts": {k: sum(f["severity"] == k for f in found) for k in SEV},
                          "findings": found}, indent=2))
    elif a.md:
        print(md_report(found, stats))
    else:
        print(text_report(found, stats))
    if a.fail_on and any(SEV.index(f["severity"]) <= SEV.index(a.fail_on) for f in found):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
