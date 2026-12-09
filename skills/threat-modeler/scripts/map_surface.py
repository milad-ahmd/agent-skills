#!/usr/bin/env python3
"""Inventory a repo's attack surface from its source code, with file:line for every item.

    python3 map_surface.py [path]              # text summary (default path: .)
    python3 map_surface.py . --json > surface.json
    python3 map_surface.py . --mermaid         # starter data-flow diagram with trust boundaries
    python3 map_surface.py . --diff surface.json   # what was added or removed since that earlier --json run

It only reads files. It never imports, executes or connects to anything, and it never prints a
configuration value: environment variables, connection strings and .env entries are reported by
NAME only, and outbound URLs by host only (no credentials, path or query string).

What it lists (kind: what counts):
  route       HTTP endpoints: Express/Fastify/Koa/Hono-style app.get('/x'), Next.js app/**/route.ts
              exports and pages/api files, NestJS @Controller+@Get, FastAPI/Flask decorators, Django
              path()/re_path(), ASP.NET [Route]+[HttpGet] controllers and app.MapGet minimal APIs,
              Spring @RequestMapping+@GetMapping, Go net/http HandleFunc and gin/echo/chi, Rails routes.rb
  graphql     schema files and type Query/Mutation/Subscription, GraphQL server setup
  websocket   ws/socket.io servers, NestJS gateways, SignalR MapHub, FastAPI/Go/Rails/Java websocket endpoints
  job         queue consumers and scheduled work: cron, BullMQ/Celery/Sidekiq/Hangfire, Kafka/RabbitMQ/SQS
              listeners, .NET hosted services, Spring @Scheduled
  upload      file upload handlers: multer, busboy, formidable, UploadFile, request.files, IFormFile...
  egress      outbound HTTP calls (SSRF-relevant): requests/httpx/urllib, axios/fetch/got, HttpClient,
              RestTemplate/WebClient, Go http.Get/NewRequest, Net::HTTP/Faraday. A URL that is not a
              string literal is reported as "dynamic URL": those are the ones to check for SSRF
  datastore   ORM models (Django, SQLAlchemy, Mongoose, Prisma, TypeORM, Sequelize, EF Core DbSet, JPA,
              GORM, ActiveRecord), connection-string keys and DB-looking env var names
  auth        auth mechanisms: JWT libraries, sessions, OAuth/OIDC, passport, NextAuth, [Authorize],
              Spring Security, Django/Flask login, Devise, NestJS guards, password hashing
  config      environment variable and configuration key NAMES, plus .env* files (names only)
  sdk         third-party SDKs: Stripe, AWS, Azure, GCP, OpenAI, Anthropic, Twilio, SendGrid, Firebase...
              from import lines and dependency manifests (package.json, requirements.txt, pyproject.toml,
              go.mod, Gemfile, *.csproj, pom.xml, build.gradle)

Heuristics (this script's, not any standard's): one regex per line, gated by file extension; route
paths must be string literals; tests, fixtures, vendored and build folders are skipped; files over
1 MB and minified files are skipped. The same item in the same file is listed once.

Cannot see: routes built at runtime or from string variables, Flask blueprint and Django include()
prefixes, ASP.NET [Route] inherited from a base controller, [action] tokens and MapGroup prefixes,
Rails `resources` expanded into actions, Go router groups, individual code-first GraphQL
operations (one item per resolver file), which fetch() calls run in a browser rather than the server,
middleware order, whether a given route actually
enforces auth (this is an inventory, not a verdict), infrastructure (gateways, WAFs, network
policy), and anything in languages other than JS/TS, Python, C#, Java/Kotlin, Go and Ruby.

Exit codes: 0 ok · 2 not a directory, nothing found (without --diff), or an unreadable --diff file.
Python 3.9+, stdlib only.
"""
import argparse
import json
import os
import re
import sys
from collections import Counter, OrderedDict

SCHEMA_VERSION = 1
KINDS = OrderedDict([
    ("route", "HTTP routes"), ("graphql", "GraphQL"), ("websocket", "WebSockets"), ("job", "Queues and scheduled jobs"),
    ("upload", "File uploads"), ("egress", "Outbound HTTP (SSRF-relevant)"), ("datastore", "Data stores"),
    ("auth", "Auth mechanisms"), ("config", "Config and secret sources (names only)"), ("sdk", "Third-party SDKs"),
])
SKIP_DIRS = {
    ".git", ".hg", ".svn", "node_modules", "venv", ".venv", "env", "vendor", "dist", "build", "out", "bin", "obj",
    "__pycache__", "target", ".next", ".nuxt", ".svelte-kit", ".turbo", "coverage", ".tox", ".mypy_cache",
    ".pytest_cache", ".idea", ".vscode", "migrations", "test", "tests", "__tests__", "spec", "e2e", "fixtures",
    "__mocks__", "testdata", "cypress", "playwright",
}
TEST_FILE = re.compile(r"(\.(test|spec|e2e)\.[jt]sx?$|^test_.*\.py$|_test\.(py|go)$|Tests?\.cs$|Test\.(java|kt)$|_spec\.rb$|\.min\.js$)")
MAX_BYTES = 1_000_000
JS, PY, CS, JAVA, GO, RB = (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"), (".py",), (".cs",), (".java", ".kt"), (".go",), (".rb",)
CODE = JS + PY + CS + JAVA + GO + RB
METHODS = "get|post|put|patch|delete|options|head|all"
S = r"""['"`]"""  # string delimiter
LIT = r"""['"`](?P<p>/[^'"`\s]*)['"`]"""  # a route path literal: must start with /

# (kind, framework, extensions, regex). Named groups: m = method, p = path, d = detail. First match per line per kind wins.
RULES = [
    # ---- routes
    ("route", "express/koa/fastify", JS, r"\b(?:app|server|fastify|\w*[Rr]outer|routes?)\.(?P<m>" + METHODS + r")\(\s*" + LIT),
    ("route", "fastify", JS, r"\.route\(\s*\{[^}]*method:\s*" + S + r"(?P<m>\w+)" + S + r"[^}]*url:\s*" + LIT),
    ("route", "fastapi/flask", PY, r"^\s*@\w+\.(?P<m>get|post|put|patch|delete|options|head|api_route|route)\(\s*['\"](?P<p>/[^'\"]*|)['\"]"),
    ("route", "django", PY, r"(?<![\w.])(?:re_)?path\(\s*r?['\"](?P<p>[^'\"]*)['\"]\s*,"),
    ("route", "aspnet-minimal", CS, r"\.Map(?P<m>Get|Post|Put|Patch|Delete|Methods)\(\s*@?\"(?P<p>[^\"]*)\""),
    ("route", "go", GO, r"\.(?:HandleFunc|Handle)\(\s*\"(?:(?P<m>[A-Z]+)\s+)?(?P<p>/[^\"]*)\""),
    ("route", "gin/echo/chi", GO, r"\.(?P<m>GET|POST|PUT|PATCH|DELETE|Get|Post|Put|Patch|Delete)\(\s*\"(?P<p>/[^\"]*)\""),
    ("route", "rails", RB, r"^\s*(?P<m>get|post|put|patch|delete|match|resources|resource|root)\b[\s(]*['\":]?(?P<p>[\w/:.\-{}*]*)"),
    # ---- graphql
    ("graphql", "schema", JS + PY + CS + JAVA + GO + RB + (".graphql", ".gql"), r"\b(?:extend\s+)?type\s+(?P<d>Query|Mutation|Subscription)\b(?!\s*(?:struct|interface)\b)[^={;]*\{"),
    ("graphql", "server", CODE, r"\b(?P<d>ApolloServer|graphqlHTTP|createYoga|GraphQLModule|AddGraphQLServer|MapGraphQL|strawberry\.Schema|graphene\.Schema|GraphQLView|gqlgen|GraphQL::Schema)\b"),
    ("graphql", "resolver", JS + JAVA, r"@(?P<d>Resolver|QueryMapping|MutationMapping)\b"),
    # ---- websockets
    ("websocket", "ws/socket.io", JS, r"(?P<d>new\s+WebSocket(?:Server|\.Server)|socket\.io|io\.on\(\s*['\"]connection|@WebSocketGateway|@SubscribeMessage)"),
    ("websocket", "signalr", CS, r"(?P<d>MapHub<\w+>|UseWebSockets|AcceptWebSocketAsync)"),
    ("websocket", "python", PY, r"(?P<d>@\w+\.websocket|WebsocketConsumer|AsyncWebsocketConsumer|flask_sock|websockets\.serve)"),
    ("websocket", "go", GO, r"(?P<d>websocket\.Upgrader|websocket\.Accept)"),
    ("websocket", "java", JAVA, r"(?P<d>@ServerEndpoint|@MessageMapping|WebSocketHandler)"),
    ("websocket", "rails", RB, r"(?P<d>ActionCable::Channel|ApplicationCable::Channel)"),
    # ---- jobs
    ("job", "node", JS, r"(?P<d>@Cron\b|@Interval\b|@Processor\b|cron\.schedule|new\s+CronJob|new\s+Worker\(|\.process\(\s*['\"]|consumer\.(?:run|subscribe)|channel\.consume|agenda\.define)"),
    ("job", "python", PY, r"(?P<d>@(?:\w+\.)?task\b|@shared_task|@periodic_task|BlockingScheduler|BackgroundScheduler|KafkaConsumer|basic_consume)"),
    ("job", "dotnet", CS, r"(?P<d>:\s*BackgroundService\b|IHostedService\b|RecurringJob\.AddOrUpdate|BackgroundJob\.Enqueue|ServiceBusProcessor|IConsumer<|\[FunctionName|TimerTrigger|QueueTrigger)"),
    ("job", "java", JAVA, r"(?P<d>@Scheduled|@KafkaListener|@RabbitListener|@SqsListener|@JmsListener)"),
    ("job", "go", GO, r"(?P<d>cron\.New\(|\.AddFunc\(|kafka\.NewReader)"),
    ("job", "ruby", RB, r"(?P<d>Sidekiq::Worker|Sidekiq::Job|<\s*ApplicationJob)"),
    # ---- uploads
    ("upload", "node", JS, r"(?P<d>multer|busboy|formidable|express-fileupload|\.single\(\s*['\"]|\.array\(\s*['\"]|FileInterceptor|request\.formData\(\))"),
    ("upload", "python", PY, r"(?P<d>UploadFile|request\.files|request\.FILES|FileField|ImageField)"),
    ("upload", "dotnet", CS, r"(?P<d>IFormFile(?:Collection)?|MultipartReader)"),
    ("upload", "java", JAVA, r"(?P<d>MultipartFile)"),
    ("upload", "go", GO, r"(?P<d>FormFile\(|ParseMultipartForm|MultipartForm\()"),
    ("upload", "ruby", RB, r"(?P<d>has_one_attached|has_many_attached|mount_uploader)"),
    # ---- egress (the URL argument is classified separately, see egress_target)
    ("egress", "python", PY, r"\b(?P<d>requests\.(?:get|post|put|patch|delete|head|request)|httpx\.(?:get|post|put|patch|delete|request)|urlopen|aiohttp\.ClientSession)\(\s*(?P<a>[^,)]*)"),
    ("egress", "node", JS, r"(?<![\w])(?P<d>(?<!\.)fetch|axios(?:\.(?:get|post|put|patch|delete|request|create))?|\w*[Hh]ttpService\.(?:get|post|put|patch|delete|request)|(?<!\.)(?:got|ky|needle|superagent))\(\s*(?P<a>[^,)]*)"),
    ("egress", "dotnet", CS, r"\b(?P<d>\w*(?:[Cc]lient|[Hh]ttp)\w*\.(?:Get|Post|Put|Patch|Delete|Send)(?:Async|StringAsync|FromJsonAsync|AsJsonAsync)|new\s+HttpClient|AddHttpClient|new\s+RestClient)\(\s*(?P<a>[^,)]*)"),
    ("egress", "java", JAVA, r"\b(?P<d>restTemplate\.\w+|RestTemplate|WebClient\.(?:create|builder)|HttpClient\.newHttpClient|OkHttpClient)\(\s*(?P<a>[^,)]*)"),
    ("egress", "go", GO, r"\b(?P<d>http\.(?:Get|Post|Head|PostForm|NewRequest(?:WithContext)?))\(\s*(?P<a>[^)]*)"),
    ("egress", "ruby", RB, r"\b(?P<d>Net::HTTP\.\w+|HTTParty\.\w+|Faraday\.new|RestClient\.\w+)\(?\s*(?P<a>[^,)]*)"),
    # ---- datastores (code side; env names and connection strings are handled in scan_file)
    ("datastore", "django/sqlalchemy", PY, r"class\s+(?P<d>\w+)\((?:models\.Model|db\.Model|Base|DeclarativeBase|SQLModel)\b"),
    ("datastore", "mongoose/sequelize", JS, r"(?:mongoose\.model|\.define)\(\s*['\"](?P<d>\w+)['\"]"),
    ("datastore", "typeorm", JS + JAVA, r"@Entity\b(?:\(\s*['\"](?P<d>\w+)['\"])?"),
    ("datastore", "prisma", (".prisma",), r"^\s*model\s+(?P<d>\w+)\s*\{"),
    ("datastore", "efcore", CS, r"DbSet<(?P<d>\w+)>"),
    ("datastore", "gorm", GO, r"(?P<d>gorm\.Open|sql\.Open|mongo\.Connect|redis\.NewClient)"),
    ("datastore", "activerecord", RB, r"class\s+(?P<d>\w+)\s*<\s*(?:ApplicationRecord|ActiveRecord::Base)"),
    ("datastore", "client", JS + PY + CS + JAVA, r"\b(?P<d>MongoClient|createPool|createConnection|new\s+Pool\(|createClient\(|new\s+Redis\(|PrismaClient|create_engine|psycopg2?\.connect|pymongo|UseSqlServer|UseNpgsql|UseMySql|UseSqlite|UseCosmos|ConnectionMultiplexer)"),
    # ---- auth
    ("auth", "jwt", CODE, r"(?P<d>jsonwebtoken|\bjose\b|jwt\.(?:verify|decode|sign|encode)|PyJWT|golang-jwt|JwtBearer|AddJwtBearer|JwtSecurityTokenHandler|io\.jsonwebtoken|ruby-jwt|@nestjs/jwt)"),
    ("auth", "session", CODE, r"(?P<d>express-session|cookie-session|iron-session|SessionMiddleware|AddSession\(|UseSession\(|AddCookie\(|gorilla/sessions)"),
    ("auth", "oauth/oidc", CODE, r"(?P<d>passport(?:-[\w-]+)?|next-auth|NextAuth|@auth/\w+|@clerk/\w+|auth0|@supabase/auth|firebase-admin/auth|AddOpenIdConnect|AddMicrosoftIdentityWebApi|AddGoogle\(|OAuth2PasswordBearer|authlib|oauth2\.Config|omniauth|spring-security-oauth2|oauth2Login)"),
    ("auth", "framework", CODE, r"(?P<d>\[Authorize\b[^\]]*\]|\[AllowAnonymous\]|AddAuthentication|AddAuthorization|RequireAuthorization|@PreAuthorize|@Secured|SecurityFilterChain|@login_required|login_required|flask_login|django\.contrib\.auth|IsAuthenticated|devise|has_secure_password|before_action\s+:authenticate\w*|@UseGuards|AuthGuard|getServerSession|withAuth|requireAuth)"),
    ("auth", "password-hash", CODE, r"(?P<d>bcrypt|argon2|scrypt|PasswordHasher|passlib|BCryptPasswordEncoder)"),
    # ---- config (names only: the groups below capture identifiers, never values)
    ("config", "env", JS, r"process\.env(?:\.(?P<d>[A-Za-z_]\w*)|\[\s*['\"](?P<d2>\w+)['\"])|import\.meta\.env\.(?P<d3>\w+)"),
    ("config", "env", PY, r"(?:os\.environ(?:\.get)?[\[(]\s*|os\.getenv\(\s*|env\(\s*|config\(\s*)['\"](?P<d>[A-Z][A-Z0-9_]+)['\"]"),
    ("config", "env", CS, r"(?:GetEnvironmentVariable\(\s*\"(?P<d>\w+)\"|Configuration\[\s*\"(?P<d2>[\w:]+)\"|GetConnectionString\(\s*\"(?P<d3>\w+)\"|GetValue<\w+>\(\s*\"(?P<d4>[\w:]+)\"|GetSection\(\s*\"(?P<d5>[\w:]+)\")"),
    ("config", "env", JAVA, r"(?:System\.getenv\(\s*\"(?P<d>\w+)\"|@Value\(\s*\"\$\{(?P<d2>[\w.\-]+))"),
    ("config", "env", GO, r"os\.(?:Getenv|LookupEnv)\(\s*\"(?P<d>\w+)\""),
    ("config", "env", RB, r"ENV(?:\.fetch\(\s*|\[\s*)['\"](?P<d>\w+)['\"]"),
]
SDKS = [  # (name, regex) matched only on import/require/using/package lines
    ("Stripe", r"\bstripe\b|Stripe\."), ("AWS", r"aws-sdk|@aws-sdk/|\bboto3\b|\bbotocore\b|Amazon\.|aws-sdk-go|software\.amazon\.awssdk"),
    ("Azure", r"@azure/|\bazure\.|Azure\.|com\.azure"), ("Google Cloud", r"@google-cloud/|google\.cloud|Google\.Cloud|cloud\.google\.com"),
    ("Firebase", r"firebase"), ("OpenAI", r"\bopenai\b|OpenAI"), ("Anthropic", r"anthropic|Anthropic"),
    ("Twilio", r"twilio|Twilio"), ("SendGrid", r"sendgrid|SendGrid"), ("Mailgun", r"mailgun"), ("Resend", r"\bresend\b"),
    ("Slack", r"@slack/|slack_sdk|SlackNet"), ("PayPal", r"paypal|PayPal"), ("Supabase", r"supabase"),
    ("Sentry", r"sentry|Sentry"), ("Algolia", r"algolia"), ("Cloudinary", r"cloudinary"), ("Pusher", r"\bpusher\b"),
]
IMPORT_LINE = re.compile(r"^\s*(?:import\b|from\s+\S+\s+import\b|using\s+[\w.]+\s*;|require\b|\"[\w./@-]+\"\s*$|[\w$]+\s*=\s*require\(|const\s+.*=\s*require\(|.*\brequire\()")
# auth names are library words: whole words only, so `passportNumber` or `scryptHash` do not count
COMPILED = [(k, fw, exts, re.compile(r"(?<![\w$])(?:%s)(?!\w)" % rx if k == "auth" else rx)) for k, fw, exts, rx in RULES]
SDK_RX = [(n, re.compile(rx)) for n, rx in SDKS]
DB_NAME = re.compile(r"(DATABASE|_DB\b|^DB_|DB_URL|DSN|MONGO|POSTGRES|PG_?(HOST|URL|DATABASE)|MYSQL|REDIS|SQL|CONNECTION_?STRING|ELASTIC|DYNAMO|COSMOS|SUPABASE_URL)", re.I)
ENV_FILE = re.compile(r"^\.env(\..+)?$")
ENV_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=")
NEXT_APP_METHOD = re.compile(r"export\s+(?:async\s+)?(?:function|const)\s+(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\b")
COMMENT = re.compile(r"^\s*(//|/\*|\*|#(?!\[))")
ATTR_LINE = re.compile(r"^\s*(\[|@|$)")
PREFIX_RX = re.compile(r"""(?:\[Route\(\s*@?"([^"]*)"|@RequestMapping\(\s*(?:value\s*=\s*|path\s*=\s*)?"([^"]*)"|@Controller\(\s*['"]([^'"]*)['"])""")
MANIFESTS = {"package.json", "requirements.txt", "pyproject.toml", "go.mod", "Gemfile", "pom.xml", "build.gradle", "build.gradle.kts"}
# a dependency entry, not a "name"/"description" field: "pkg": "^1", pkg==1, Include="Pkg", gem 'x', <artifactId>, go module path
DEP_LINE = re.compile(r"""^\s*(?:"(?!name"|description"|version"|main"|author"|homepage"|license")[@\w./-]+"\s*:\s*"|[\w.-]+\s*(?:[=<>~!]=|>|<|$|\[)|<PackageReference\s|gem\s|<artifactId>|implementation\s|[\w.-]+/[\w./-]+\s+v\d)""")
ONLY_IN = {"django": "urls.py", "rails": "routes.rb"}  # route rules that only make sense in one file


def egress_target(arg):
    """Host of a literal URL, or 'dynamic URL'. Never returns credentials, path or query."""
    arg = (arg or "").strip()
    m = re.match(r"""^[f]?['"`]\s*(https?|wss?)://([^/'"`?#\s]*)""", arg)
    if m:
        if "{" in m.group(2) or "$" in m.group(2):
            return "dynamic URL"
        host = m.group(2).rsplit("@", 1)[-1]  # drop user:password@
        # anything but name[:port] means the URL did not split cleanly (a password with / ? #): print nothing from it
        return host if re.fullmatch(r"[A-Za-z0-9.-]+(:\d+)?", host) else "unparsed URL"
    if re.match(r"""^[f]?['"`]/""", arg):
        return "relative URL"
    return "dynamic URL" if arg else ""


def mermaid_label(s):
    """Quote-safe Mermaid label: entity codes for the characters that break flowchart syntax."""
    out = str(s)
    for ch, code in (("&", "#amp;"), ('"', "#quot;"), ("<", "#lt;"), (">", "#gt;"), ("|", "#124;"),
                     ("[", "#91;"), ("]", "#93;"), ("{", "#123;"), ("}", "#125;"), ("`", "#96;")):
        out = out.replace(ch, code)
    return '"' + out.replace("\n", " ") + '"'


def join_path(prefix, path):
    return "/" + "/".join(x.strip("/") for x in (prefix or "", path or "") if x.strip("/"))


def next_route(rel):
    """("app"|"pages", path) for a Next.js app/**/route.(js|ts) or pages/api/** file, else None."""
    parts = rel.split("/")
    for i, p in enumerate(parts[:-1]):  # app/ or pages/ may sit under src/ or a monorepo package
        base, ext = os.path.splitext(parts[-1])
        if ext not in JS:
            return None
        if p == "app" and base == "route":
            segs = [s for s in parts[i + 1:-1] if not (s.startswith("(") and s.endswith(")")) and not s.startswith("@")]
            return "app", "/" + "/".join(segs)
        if p == "pages" and i + 1 < len(parts) - 1 and parts[i + 1] == "api":
            return "pages", "/" + "/".join(parts[i + 1:-1] + ([] if base == "index" else [base]))
    return None


def add(items, seen, kind, fw, rel, line, detail, method=""):
    key = (kind, method.upper(), detail, rel)
    if detail and key not in seen:
        seen.add(key)
        items.append({"kind": kind, "framework": fw, "method": method.upper(), "detail": detail, "file": rel, "line": line})


def scan_env_file(text, rel, items, seen):
    for i, line in enumerate(text.splitlines(), 1):
        m = ENV_LINE.match(line)
        if m and not line.lstrip().startswith("#"):
            name = m.group(1)
            add(items, seen, "datastore" if DB_NAME.search(name) else "config", "dotenv", rel, i, name)


def scan_json_config(text, rel, items, seen):
    """appsettings*.json: report ConnectionStrings keys by name. Never reads the values out."""
    try:
        data = json.loads(re.sub(r"^\s*//.*$", "", text, flags=re.M))
    except ValueError:
        return
    cs = data.get("ConnectionStrings") if isinstance(data, dict) else None
    if isinstance(cs, dict):
        lines = text.splitlines()
        for name in cs:
            ln = next((i for i, l in enumerate(lines, 1) if '"%s"' % name in l), 1)
            add(items, seen, "datastore", "connection-string", rel, ln, "ConnectionStrings:" + name)


def scan_code(text, rel, ext, items, seen):
    route_prefix, pending = "", None  # pending = (path, line) of a [Route]/@RequestMapping/@Controller not yet attached
    nxt = next_route(rel)
    fname = rel.rsplit("/", 1)[-1]
    if nxt and nxt[0] == "pages":
        add(items, seen, "route", "nextjs", rel, 1, nxt[1], "ANY")
    lines = text.splitlines()
    for i, line in enumerate(lines, 1):
        if COMMENT.match(line):
            continue
        # a decorator/attribute split over lines, e.g. @Get(\n  'long/path'): read the next line with it
        joined = line + lines[i].strip() if line.rstrip().endswith("(") and i < len(lines) else line
        # class-level prefixes: ASP.NET [Route] / Spring @RequestMapping / NestJS @Controller right above a class
        if ext in CS + JAVA + JS:
            m = PREFIX_RX.search(line)
            if m:
                pending = (next(g for g in m.groups() if g is not None), i)
                continue
            c = re.search(r"\bclass\s+(\w+)", line)
            if c:
                name = re.sub(r"Controller$", "", c.group(1))
                route_prefix = (pending[0] if pending else "").replace("[controller]", name)
                pending = None
            elif pending and not ATTR_LINE.match(line):  # the [Route] was on a method with no [Http*] verb
                if ext not in JS:
                    add(items, seen, "route", "aspnet" if ext in CS else "spring", rel, pending[1], join_path(route_prefix, pending[0]), "ANY")
                pending = None
        if ext in CS:
            m = re.search(r"""\[Http(Get|Post|Put|Patch|Delete|Head|Options)(?:\(\s*@?"([^"]*)"\s*[,)])?""", joined)
            if m:
                path = join_path(pending[0], m.group(2) or "") if pending else (m.group(2) or "")
                if path.startswith("~/"):  # ~/ overrides the controller prefix
                    path, base = path[1:], ""
                else:
                    base = route_prefix
                add(items, seen, "route", "aspnet", rel, i, join_path(base, path), m.group(1))
                pending = None
        if ext in JAVA:
            m = re.search(r"""@(Get|Post|Put|Patch|Delete)Mapping(?:\(\s*(?:value\s*=\s*|path\s*=\s*)?\{?\s*"([^"]*)")?""", joined)
            if m:
                add(items, seen, "route", "spring", rel, i, join_path(route_prefix, m.group(2) or ""), m.group(1))
        if ext in JS:
            m = re.search(r"""@(Get|Post|Put|Patch|Delete|All|Options|Head)\(\s*(?:['"]([^'"]*)['"]|\))""", joined)
            if m:
                add(items, seen, "route", "nestjs", rel, i, join_path(route_prefix, m.group(2) or ""), m.group(1))
            if nxt and nxt[0] == "app":
                m = NEXT_APP_METHOD.search(line)
                if m:
                    add(items, seen, "route", "nextjs", rel, i, nxt[1], m.group(1))
        for kind, fw, exts, rx in COMPILED:
            if ext not in exts or (fw in ONLY_IN and fname != ONLY_IN[fw]):
                continue
            m = rx.search(line)
            if not m:
                continue
            g = m.groupdict()
            if kind == "route":
                method = g.get("m") or ""
                method = "ANY" if method.lower() in ("route", "api_route", "all", "match", "handlefunc", "handle", "methods") else method
                path = g.get("p") or ""
                if fw == "django":
                    path = "/" + path
                path = path or "/"
                if fw == "rails":
                    if method in ("resources", "resource"):
                        method, path = method.upper(), path.lstrip(":")
                    elif method == "root":
                        path = "/"
                    if not path:
                        continue
                add(items, seen, kind, fw, rel, i, path, method or "ANY")
            elif kind == "egress":
                target = egress_target(g.get("a"))
                if g["d"] == "fetch" and target == "relative URL":
                    continue  # browser code calling its own API: not egress from the server
                add(items, seen, kind, fw, rel, i, g["d"].strip() + (" -> " + target if target else ""))
            elif kind == "config":
                name = next((v for k, v in g.items() if k.startswith("d") and v), None)
                if name:
                    add(items, seen, "datastore" if DB_NAME.search(name) else "config", "env", rel, i, name)
            else:
                d = next((v for k, v in g.items() if k.startswith("d") and v), None) or fw
                add(items, seen, kind, fw, rel, i, re.sub(r"\s+", " ", d.strip())[:80])
        if IMPORT_LINE.match(line):
            for name, rx in SDK_RX:
                if rx.search(line):
                    add(items, seen, "sdk", "import", rel, i, name)


def iter_files(root):
    for d, dirs, files in os.walk(root):
        dirs[:] = sorted(x for x in dirs if x not in SKIP_DIRS and not x.startswith(".") and not x.endswith((".Tests", ".Test", ".egg-info")))
        for f in sorted(files):
            yield os.path.join(d, f), f


def scan(root):
    items, seen, nfiles = [], set(), 0
    for path, name in iter_files(root):
        ext = os.path.splitext(name)[1].lower()
        env_file = bool(ENV_FILE.match(name))
        json_cfg = name.lower().startswith("appsettings") and ext == ".json"
        manifest = name in MANIFESTS or ext == ".csproj"
        if not (env_file or json_cfg or manifest or ext in CODE + (".graphql", ".gql", ".prisma")) or TEST_FILE.search(name):
            continue
        try:
            if os.path.getsize(path) > MAX_BYTES:
                continue
            with open(path, encoding="utf-8", errors="replace") as fh:
                text = fh.read()
        except OSError:
            continue
        nfiles += 1
        rel = os.path.relpath(path, root).replace(os.sep, "/")
        if env_file:
            scan_env_file(text, rel, items, seen)
        elif manifest:
            for i, line in enumerate(text.splitlines(), 1):
                if DEP_LINE.search(line):
                    for sdk, rx in SDK_RX:
                        if rx.search(line):
                            add(items, seen, "sdk", "manifest", rel, i, sdk)
        elif json_cfg:
            scan_json_config(text, rel, items, seen)
        else:
            scan_code(text, rel, ext, items, seen)
    return {"schema": SCHEMA_VERSION, "root": os.path.basename(os.path.abspath(root)), "files_scanned": nfiles,
            "counts": {k: sum(1 for x in items if x["kind"] == k) for k in KINDS}, "items": items}


def item_key(x):
    return (x["kind"], x.get("method", ""), x["detail"], x["file"])  # no line number: edits elsewhere shift lines


def describe(x):
    return ("%s %s" % (x["method"], x["detail"]) if x.get("method") else x["detail"]) + "  [%s]  %s:%s" % (x["framework"], x["file"], x["line"])


def render_text(res, limit=40):
    out = ["Attack surface of %s (%d files scanned)" % (res["root"], res["files_scanned"]),
           "Counts: " + ", ".join("%s %d" % (k, res["counts"][k]) for k in KINDS), ""]
    for kind, title in KINDS.items():
        xs = [x for x in res["items"] if x["kind"] == kind]
        if not xs:
            continue
        out.append("%s (%d)" % (title, len(xs)))
        if kind in ("config", "sdk", "auth"):  # many repeats: group by name, one location shown
            groups = OrderedDict()
            for x in xs:
                groups.setdefault(x["detail"], []).append(x)
            rows = ["  %s  (%d place%s, first %s:%s)" % (n, len(g), "" if len(g) == 1 else "s", g[0]["file"], g[0]["line"]) for n, g in groups.items()]
        else:
            rows = ["  " + describe(x) for x in xs]
        out += rows[:limit] + (["  ... %d more (use --json)" % (len(rows) - limit)] if len(rows) > limit else []) + [""]
    dyn = sum(1 for x in res["items"] if x["kind"] == "egress" and x["detail"].endswith("dynamic URL"))
    if dyn:
        out.append("Outbound calls with a non-literal URL (check each for SSRF): %d" % dyn)
    out.append("Inventory only: it does not say whether any route enforces auth or validates input. "
               "Cannot see runtime-built routes, router prefixes, gateways or infrastructure.")
    return "\n".join(out)


def render_mermaid(res):
    c = res["counts"]
    ids = {}

    def node(key, label, shape="[%s]"):
        ids[key] = "n%d" % (len(ids) + 1)
        return "    %s%s" % (ids[key], shape % mermaid_label(label))

    lines = ["flowchart LR", '  subgraph internet["Untrusted: internet"]', node("client", "Client / browser", "([%s])"), "  end",
             '  subgraph app["Trust boundary: %s"]' % mermaid_label(res["root"]).strip('"')]
    entry = []
    for k, label in (("route", "HTTP API (%d routes)"), ("graphql", "GraphQL (%d)"), ("websocket", "WebSocket (%d)"), ("upload", "Upload handlers (%d)")):
        if c.get(k):
            lines.append(node(k, label % c[k]))
            entry.append(k)
    if c.get("job"):
        lines.append(node("job", "Workers / jobs (%d)" % c["job"]))
    if c.get("auth"):
        auth = sorted({x["detail"] for x in res["items"] if x["kind"] == "auth"})
        lines.append(node("auth", "Auth: " + ", ".join(auth[:4]) + (" ..." if len(auth) > 4 else "")))
    lines.append("  end")
    stores = sorted({x["detail"] for x in res["items"] if x["kind"] == "datastore"})
    if stores:
        lines += ['  subgraph data["Trust boundary: data stores"]', node("db", "Data (%d models / connections): %s" % (len(stores), ", ".join(stores[:4]) + (" ..." if len(stores) > 4 else "")), "[(%s)]"), "  end"]
    ext = sorted({x["detail"] for x in res["items"] if x["kind"] == "sdk"} |
                 {x["detail"].split(" -> ")[-1] for x in res["items"] if x["kind"] == "egress" and " -> " in x["detail"]
                  and not x["detail"].endswith(("dynamic URL", "relative URL", "unparsed URL"))})
    dyn = any(x["detail"].endswith("dynamic URL") for x in res["items"] if x["kind"] == "egress")
    if ext or dyn:
        lines.append('  subgraph third["Untrusted: third parties"]')
        for e in ext[:8]:
            lines.append(node("x:" + e, e))
        if dyn:
            lines.append(node("dyn", "Any URL (dynamic outbound calls)"))
        lines.append("  end")
    for k in entry:
        lines.append("  %s -->|request| %s" % (ids["client"], ids[k]))
    src = [ids[k] for k in entry + ["job"] if k in ids] or [ids["client"]]
    if "db" in ids:
        lines += ["  %s -->|read/write| %s" % (s, ids["db"]) for s in src]
    for key, nid in ids.items():
        if key.startswith("x:") or key == "dyn":
            lines.append("  %s -->|outbound| %s" % (src[0], nid))
    return "\n".join(lines)


def render_diff(res, base):
    old = {item_key(x): x for x in base.get("items", [])}
    new = {item_key(x): x for x in res["items"]}
    added = [new[k] for k in new if k not in old]
    removed = [old[k] for k in old if k not in new]
    out = ["Surface diff: %d added, %d removed (matched on kind, method, name and file; line moves ignored)" % (len(added), len(removed))]
    for title, xs, sign in (("Added", added, "+"), ("Removed", removed, "-")):
        if xs:
            out.append("")
            out.append(title + ":")
            for kind in KINDS:
                out += ["  %s %-9s %s" % (sign, kind, describe(x)) for x in xs if x["kind"] == kind]
    if added:
        out += ["", "Threat-model every added route, upload, egress call and auth change before shipping."]
    return "\n".join(out), {"added": added, "removed": removed}


def main(argv=None):
    ap = argparse.ArgumentParser(description="Inventory a repo's attack surface (read-only, names only, never values).")
    ap.add_argument("path", nargs="?", default=".")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--json", action="store_true", help="full inventory as JSON (save it to diff against later)")
    g.add_argument("--mermaid", action="store_true", help="starter data-flow diagram with trust boundaries")
    ap.add_argument("--diff", metavar="BASE_JSON", help="compare against an earlier --json run")
    a = ap.parse_args(argv)
    if not os.path.isdir(a.path):
        print("Not a directory: %s" % a.path, file=sys.stderr)
        return 2
    res = scan(a.path)
    if a.diff:
        try:
            with open(a.diff, encoding="utf-8") as fh:
                base = json.load(fh)
            if not isinstance(base, dict) or not isinstance(base.get("items"), list):
                raise ValueError("no items list")
        except (OSError, ValueError) as e:
            print("Cannot read --diff file %s: %s" % (a.diff, e), file=sys.stderr)
            return 2
        text, data = render_diff(res, base)
        print(json.dumps(data, indent=2) if a.json else text)
        return 0
    if not res["items"]:
        print("No attack surface found in %s (%d files scanned). Unsupported framework or language?" % (a.path, res["files_scanned"]), file=sys.stderr)
        return 2
    print(json.dumps(res, indent=2) if a.json else render_mermaid(res) if a.mermaid else render_text(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
