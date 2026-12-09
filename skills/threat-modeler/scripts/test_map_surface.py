#!/usr/bin/env python3
"""Tests for map_surface.py (stdlib unittest, no network).

Run: python3 -m unittest discover -s skills/threat-modeler/scripts -p 'test_*.py'
Each test writes a tiny synthetic project to a temp dir. CANARY is a fake configuration value
assembled at runtime and planted in env files, connection strings and URLs; it must never appear
in any output mode.
"""
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import map_surface as ms  # noqa: E402

SCRIPT = os.path.join(HERE, "map_surface.py")
CANARY = "Zq7" + "canary" + "Vx9"


def write(root, files):
    for rel, body in files.items():
        p = os.path.join(root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(textwrap.dedent(body))


def run(root, *args):
    return subprocess.run([sys.executable, SCRIPT, root, *args], capture_output=True, encoding="utf-8", timeout=60)


class Project(unittest.TestCase):
    files = {}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        write(self.root, self.files)
        self.res = ms.scan(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def found(self, kind):
        return {(x["method"], x["detail"]) if kind == "route" else x["detail"] for x in self.res["items"] if x["kind"] == kind}


class ExpressNode(Project):
    files = {
        "src/server.js": """
            const express = require('express');
            const multer = require('multer');
            const Stripe = require('stripe');
            const jwt = require('jsonwebtoken');
            const app = express();
            const userRouter = express.Router();
            app.get('/health', (req, res) => res.send('ok'));
            userRouter.post('/users/:id/avatar', upload.single('file'), h);
            app.set('env', 'x'); app.get('env');
            // app.get('/commented-out', h)
            const r = await axios.get(req.query.url);
            await fetch('https://user:""" + CANARY + """@api.partner.example/v1?key=""" + CANARY + """');
            await fetch('/api/local');
            const res = await this.httpService.post(cfg.webhookUrl, body);
            const client = axios.create({ baseURL: base });
            refetch(x); this.fetch(y);
            const db = process.env.DATABASE_URL;
            const key = process.env['STRIPE_SECRET_KEY'];
            cron.schedule('0 * * * *', job);
            const wss = new WebSocketServer({ port: 8080 });
        """,
        "src/server.test.js": "app.get('/only-in-tests', h);\n",
        "node_modules/x/index.js": "app.get('/vendored', h);\n",
    }

    def test_routes_and_methods(self):
        self.assertEqual(self.found("route"), {("GET", "/health"), ("POST", "/users/:id/avatar")})

    def test_non_path_get_and_comments_ignored(self):
        self.assertNotIn(("GET", "env"), self.found("route"))
        self.assertNotIn(("GET", "/commented-out"), self.found("route"))

    def test_tests_and_vendored_skipped(self):
        self.assertFalse({x["file"] for x in self.res["items"]} & {"src/server.test.js", "node_modules/x/index.js"})

    def test_egress_host_only_and_dynamic(self):
        eg = self.found("egress")
        self.assertIn("axios.get -> dynamic URL", eg)
        self.assertIn("fetch -> api.partner.example", eg)
        self.assertIn("httpService.post -> dynamic URL", eg)
        self.assertTrue(any(e.startswith("axios.create") for e in eg))
        self.assertFalse(any(e.startswith(("refetch", "this.fetch")) for e in eg))
        self.assertFalse(any("local" in e for e in eg), "relative fetch is not server egress")

    def test_other_kinds(self):
        self.assertIn("DATABASE_URL", self.found("datastore"))
        self.assertIn("STRIPE_SECRET_KEY", self.found("config"))
        self.assertIn("Stripe", self.found("sdk"))
        self.assertIn("jsonwebtoken", self.found("auth"))
        self.assertTrue(self.found("upload") and self.found("job") and self.found("websocket"))

    def test_line_numbers(self):
        h = next(x for x in self.res["items"] if x["detail"] == "/health")
        self.assertEqual((h["file"], h["line"]), ("src/server.js", 8))

    def test_canary_absent_everywhere(self):
        for args in ([], ["--json"], ["--mermaid"]):
            out = run(self.root, *args)
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertNotIn(CANARY, out.stdout + out.stderr)


class NextAndNest(Project):
    files = {
        "src/app/(shop)/api/orders/[id]/route.ts": "export async function GET(req) {}\nexport const POST = async () => {}\n",
        "pages/api/webhooks/stripe.ts": "export default function handler(req, res) {}\n",
        "pages/api/index.ts": "export default function handler(req, res) {}\n",
        "app/page.tsx": "export default function Page() {}\n",
        "src/users.controller.ts": """
            @Controller('users')
            @UseGuards(AuthGuard('jwt'))
            export class UsersController {
              @Get(':id')
              find() {}
              @Post()
              create() {}
              @Get(
                'reports/:year/export.csv',
              )
              report() {}
            }
        """,
    }

    def test_next_routes(self):
        r = self.found("route")
        self.assertIn(("GET", "/api/orders/[id]"), r)
        self.assertIn(("POST", "/api/orders/[id]"), r)
        self.assertIn(("ANY", "/api/webhooks/stripe"), r)
        self.assertIn(("ANY", "/api"), r)
        self.assertFalse(any(x["file"] == "app/page.tsx" for x in self.res["items"]))

    def test_nest_prefix(self):
        r = self.found("route")
        self.assertIn(("GET", "/users/:id"), r)
        self.assertIn(("POST", "/users"), r)
        self.assertIn(("GET", "/users/reports/:year/export.csv"), r, "decorator split over lines")
        self.assertIn("@UseGuards", self.found("auth"))


class PythonApps(Project):
    files = {
        "api/main.py": """
            import os, requests, boto3
            from fastapi import FastAPI, UploadFile
            from fastapi.security import OAuth2PasswordBearer
            app = FastAPI()
            @app.get("/items/{item_id}")
            def item(item_id): ...
            @app.post("/upload")
            def up(f: UploadFile): ...
            @app.websocket("/ws")
            async def ws(s): ...
            def call(u):
                return requests.get(u, timeout=5)
            KEY = os.environ.get("OPENAI_API_KEY")
            @celery.task
            def job(): ...
        """,
        "web/views.py": """
            from flask import Flask
            @bp.route("/login", methods=["POST"])
            def login(): ...
            p = os.path("x", y)
        """,
        "shop/urls.py": "urlpatterns = [path('orders/<int:pk>/', views.order), re_path(r'^legacy/$', views.legacy)]\n",
        "shop/models.py": "from django.db import models\nclass Order(models.Model):\n    pass\n",
        "shop/other.py": "path('not-a-route/', x)\n",
    }

    def test_routes(self):
        r = self.found("route")
        for want in [("GET", "/items/{item_id}"), ("POST", "/upload"), ("ANY", "/login"), ("ANY", "/orders/<int:pk>/")]:
            self.assertIn(want, r)
        self.assertFalse(any(d == "/not-a-route/" for _, d in r), "django path() only counts in urls.py")

    def test_kinds(self):
        self.assertIn("requests.get -> dynamic URL", self.found("egress"))
        self.assertIn("Order", self.found("datastore"))
        self.assertIn("OPENAI_API_KEY", self.found("config"))
        self.assertIn("AWS", self.found("sdk"))
        self.assertIn("OAuth2PasswordBearer", self.found("auth"))
        self.assertTrue(self.found("websocket") and self.found("job") and self.found("upload"))


class AspNet(Project):
    files = {
        "Api/Controllers/PatientsController.cs": """
            using Microsoft.AspNetCore.Authorization;
            using Stripe;
            namespace Api.Controllers;
            [ApiController]
            [Route("api/[controller]")]
            [Authorize(Roles = "Admin")]
            public class PatientsController : ControllerBase
            {
                [HttpGet("{id:int}")]
                public IActionResult Get(int id) => Ok();
                [HttpPost]
                [AllowAnonymous]
                public IActionResult Create(IFormFile file) => Ok();
                [Route("export")]
                [HttpGet]
                public IActionResult Export() => Ok();
                [HttpDelete("~/admin/purge")]
                public IActionResult Purge() => Ok();
                public async Task<string> Call() => await _httpClient.GetStringAsync(url);
                public async Task<Patient> Load(int id) => await _repo.GetAsync(id);
            }
        """,
        "Api/Program.cs": """
            var builder = WebApplication.CreateBuilder(args);
            builder.Services.AddAuthentication().AddJwtBearer();
            builder.Services.AddDbContext<Db>(o => o.UseSqlServer(builder.Configuration.GetConnectionString("Main")));
            var app = builder.Build();
            app.MapGet("/ping", () => "pong");
            app.MapHub<ChatHub>("/hubs/chat");
        """,
        "Api/Data/Db.cs": "public class Db : DbContext { public DbSet<Patient> Patients { get; set; } }\n",
        "Api/appsettings.json": '{\n  // comment\n  "ConnectionStrings": {\n    "Main": "Server=db;Password=' + CANARY + '"\n  }\n}\n',
        "Api.Tests/PatientsTests.cs": '[HttpGet("/in-test-project")]\n',
    }

    def test_controller_routes(self):
        r = self.found("route")
        for want in [("GET", "/api/Patients/{id:int}"), ("POST", "/api/Patients"), ("GET", "/api/Patients/export"),
                     ("DELETE", "/admin/purge"), ("GET", "/ping")]:
            self.assertIn(want, r)
        self.assertNotIn(("GET", "/in-test-project"), r)

    def test_kinds(self):
        a = self.found("auth")
        self.assertTrue({"[AllowAnonymous]", "AddJwtBearer"} <= a and any(x.startswith("[Authorize") for x in a))
        self.assertIn("MapHub<ChatHub>", self.found("websocket"))
        self.assertTrue({"Patient", "ConnectionStrings:Main", "UseSqlServer"} <= self.found("datastore"))
        self.assertIn("IFormFile", self.found("upload"))
        self.assertTrue(any(e.startswith("_httpClient.GetStringAsync") for e in self.found("egress")))
        self.assertFalse(any("_repo" in e for e in self.found("egress")), "repository GetAsync is not HTTP")

    def test_connection_string_value_never_read(self):
        self.assertNotIn(CANARY, json.dumps(self.res))


class SpringGoRails(Project):
    files = {
        "src/main/java/App.java": """
            @RestController
            @RequestMapping("/api/v1")
            public class OrderController {
                @GetMapping("/orders/{id}")
                public Order get() { return null; }
                @PostMapping(value = "/orders")
                public Order create() { return null; }
                @Scheduled(cron = "0 0 * * * *")
                public void nightly() {}
            }
        """,
        "main.go": """
            package main
            import "github.com/stripe/stripe-go"
            func main() {
                http.HandleFunc("/healthz", h)
                r.GET("/users/:id", h)
                resp, _ := http.Get(target)
                dsn := os.Getenv("POSTGRES_DSN")
            }
        """,
        "config/routes.rb": "Rails.application.routes.draw do\n  resources :invoices\n  post 'webhooks/stripe', to: 'hooks#stripe'\n  root 'home#index'\nend\n",
        "app/models/invoice.rb": "class Invoice < ApplicationRecord\nend\n",
        "lib/tasks/x.rb": "get 'not-routes'\n",
    }

    def test_routes(self):
        r = self.found("route")
        for want in [("GET", "/api/v1/orders/{id}"), ("POST", "/api/v1/orders"), ("ANY", "/healthz"), ("GET", "/users/:id"),
                     ("RESOURCES", "invoices"), ("POST", "webhooks/stripe"), ("ROOT", "/")]:
            self.assertIn(want, r)
        self.assertFalse(any(d == "not-routes" for _, d in r))

    def test_kinds(self):
        self.assertIn("http.Get -> dynamic URL", self.found("egress"))
        self.assertTrue({"POSTGRES_DSN", "Invoice"} <= self.found("datastore"))
        self.assertIn("Stripe", self.found("sdk"))
        self.assertIn("@Scheduled", self.found("job"))


class EnvAndGraphQL(Project):
    files = {
        ".env": "# local\nDATABASE_URL=postgres://app:" + CANARY + "@db/app\nexport SESSION_SECRET=" + CANARY + "\n",
        ".env.example": "REDIS_URL=\n",
        "schema.graphql": "type Query {\n  me: User\n}\ntype Mutation {\n  pay(amount: Int!): Receipt\n}\n",
    }

    def test_env_names_only(self):
        self.assertTrue({"DATABASE_URL", "REDIS_URL"} <= self.found("datastore"))
        self.assertIn("SESSION_SECRET", self.found("config"))
        self.assertNotIn(CANARY, json.dumps(self.res))
        self.assertNotIn(CANARY, ms.render_text(self.res) + ms.render_mermaid(self.res))

    def test_graphql(self):
        self.assertEqual(self.found("graphql"), {"Query", "Mutation"})


class Helpers(unittest.TestCase):
    def test_egress_target(self):
        self.assertEqual(ms.egress_target("'https://u:p@host.example:8443/a?b=c'"), "host.example:8443")
        self.assertEqual(ms.egress_target("`https://${host}/x`"), "dynamic URL")
        self.assertEqual(ms.egress_target("url"), "dynamic URL")
        self.assertEqual(ms.egress_target("f\"https://api.example/{x}\""), "api.example")
        self.assertEqual(ms.egress_target("'https://u:pa/ss@host.example/'"), "unparsed URL")

    def test_mermaid_label_escapes(self):
        lab = ms.mermaid_label('GET /a/{id}|<b>"x"[y]`')
        self.assertTrue(lab.startswith('"') and lab.endswith('"'))
        for ch in '{}|<>[]`':
            self.assertNotIn(ch, lab)
        self.assertEqual(lab.count('"'), 2)

    def test_join_path(self):
        self.assertEqual(ms.join_path("api/", "/x"), "/api/x")
        self.assertEqual(ms.join_path("", ""), "/")


class EdgeCases(Project):
    files = {
        "go/main.go": 'package main\nfunc main() {\n\tmux.HandleFunc("POST /items/{id}", h)\n}\ntype Subscription struct {\n\tID int\n}\n',
        "py/api.py": '@router.get("")\ndef root(): ...\n',
        "cs/Person.cs": "public class Person { public string passportNumber { get; set; } }\n",
        "js/ws.js": "const s = new Server(httpServer, { cors: { origin: secretOrigin } });\n",
        "js/types.ts": "export type Subscription = { id: string }\n",
        "package.json": '{\n  "name": "openai-demo",\n  "dependencies": {\n    "stripe": "^14.0.0",\n    "@aws-sdk/client-s3": "^3.0.0"\n  }\n}\n',
        "requirements.txt": "openai==1.2.0\n",
        "Api/Api.csproj": '<Project>\n  <ItemGroup>\n    <PackageReference Include="Twilio" Version="7.0.0" />\n  </ItemGroup>\n</Project>\n',
    }

    def test_go_122_method_pattern(self):
        self.assertIn(("POST", "/items/{id}"), self.found("route"))

    def test_fastapi_empty_path(self):
        self.assertIn(("GET", "/"), self.found("route"))

    def test_false_positives_avoided(self):
        self.assertFalse(self.found("auth"), "passportNumber is not passport")
        self.assertFalse(self.found("graphql"), "Go structs and TS type aliases are not GraphQL")
        self.assertFalse(any("secretOrigin" in json.dumps(x) for x in self.res["items"]), "no raw constructor args")

    def test_manifest_sdks(self):
        sdks = {(x["detail"], x["file"]) for x in self.res["items"] if x["kind"] == "sdk"}
        self.assertTrue({("Stripe", "package.json"), ("AWS", "package.json"), ("OpenAI", "requirements.txt"), ("Twilio", "Api/Api.csproj")} <= sdks)
        self.assertNotIn(("OpenAI", "package.json"), sdks, "the package name field is not a dependency")


class Mermaid(Project):
    files = {"Svc/Program.cs": 'app.MapGet("/a/{id}", h);\nvar x = await httpClient.GetAsync(target);\n',
             "Svc/Models.cs": "public DbSet<Thing> Things { get; set; }\n",
             "proj|weird/.keep": ""}

    def test_diagram(self):
        out = run(self.root, "--mermaid")
        self.assertEqual(out.returncode, 0, out.stderr)
        d = out.stdout
        self.assertTrue(d.startswith("flowchart LR"))
        self.assertIn("Trust boundary", d)
        self.assertIn("-->|request|", d)
        self.assertIn("-->|read/write|", d)
        self.assertIn("Any URL (dynamic outbound calls)", d)
        self.assertEqual(d.count("subgraph"), d.count("\n  end"))


class DiffAndCli(unittest.TestCase):
    def test_diff_added_removed_ignores_line_moves(self):
        with tempfile.TemporaryDirectory() as root:
            write(root, {"app.js": "app.get('/a', h);\napp.get('/b', h);\n"})
            base = os.path.join(root, "..", os.path.basename(root) + "-base.json")
            with open(base, "w") as fh:
                fh.write(run(root, "--json").stdout)
            try:
                write(root, {"app.js": "\n\napp.get('/a', h);\napp.post('/c', h);\n"})
                out = run(root, "--diff", base)
                self.assertEqual(out.returncode, 0, out.stderr)
                self.assertIn("1 added, 1 removed", out.stdout)
                self.assertIn("+ route", out.stdout)
                self.assertIn("POST /c", out.stdout)
                self.assertIn("GET /b", out.stdout)
                data = json.loads(run(root, "--diff", base, "--json").stdout)
                self.assertEqual([x["detail"] for x in data["added"]], ["/c"])
            finally:
                os.remove(base)

    def test_bad_diff_file(self):
        with tempfile.TemporaryDirectory() as root:
            write(root, {"app.js": "app.get('/a', h);\n", "bad.json": "[1,2]"})
            self.assertEqual(run(root, "--diff", os.path.join(root, "bad.json")).returncode, 2)
            self.assertEqual(run(root, "--diff", os.path.join(root, "missing.json")).returncode, 2)

    def test_exit_codes(self):
        with tempfile.TemporaryDirectory() as root:
            write(root, {"README.md": "# nothing\n"})
            self.assertEqual(run(root).returncode, 2)
            self.assertEqual(run(os.path.join(root, "README.md")).returncode, 2)

    def test_text_output(self):
        with tempfile.TemporaryDirectory() as root:
            write(root, {"app.js": "app.get('/a', h);\nconst u = process.env.API_TOKEN;\nconst v = process.env.API_TOKEN;\n"})
            out = run(root)
            self.assertEqual(out.returncode, 0)
            self.assertIn("GET /a  [express/koa/fastify]  app.js:1", out.stdout)
            self.assertIn("API_TOKEN  (1 place, first app.js:2)", out.stdout)
            self.assertIn("Inventory only", out.stdout)


if __name__ == "__main__":
    unittest.main()
