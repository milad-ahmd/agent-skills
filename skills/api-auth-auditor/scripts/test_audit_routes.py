#!/usr/bin/env python3
"""Tests for audit_routes.py (stdlib unittest). Each test writes a tiny synthetic project to a temp dir.

Run: python3 -m unittest discover -s skills/api-auth-auditor/scripts -p 'test_*.py'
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
from audit_routes import build, classify, id_params, norm_path, strip_comments  # noqa: E402

SCRIPT = os.path.join(HERE, "audit_routes.py")


class Proj:
    def __init__(self, files):
        self.files = files

    def __enter__(self):
        self.tmp = tempfile.TemporaryDirectory()
        for rel, text in self.files.items():
            p = os.path.join(self.tmp.name, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w") as fh:
                fh.write(textwrap.dedent(text))
        return self.tmp.name

    def __exit__(self, *a):
        self.tmp.cleanup()


def scan(files):
    with Proj(files) as root:
        routes, findings, report, _ = build(root)
        return routes, findings, report


def route(routes, method, path):
    hits = [r for r in routes if r["method"] == method and r["path"] == path]
    assert hits, f"{method} {path} not in {[(r['method'], r['path']) for r in routes]}"
    return hits[0]


def rules(findings, method=None, path=None):
    return sorted({f["rule"] for f in findings if (method is None or f["method"] == method) and (path is None or f["path"] == path)})


class Helpers(unittest.TestCase):
    def test_id_params_across_syntaxes(self):
        self.assertEqual(id_params("/u/:userId/x/{id:int}/<int:pk>/[slug]/{name}"), ["userId", "id", "pk", "slug"])

    def test_norm_path_treats_param_syntaxes_alike(self):
        self.assertEqual(norm_path("/Users/:id/"), norm_path("/users/{user_id}"))

    def test_classify(self):
        self.assertEqual(classify("requireAuth"), "auth")
        self.assertEqual(classify("requireRole('admin')"), "role")
        self.assertEqual(classify("loginLimiter"), "rl")
        self.assertEqual(classify("Public"), "public")
        self.assertIsNone(classify("validate"))
        self.assertIsNone(classify("csrfProtection"))

    def test_comments_are_blanked_but_lines_kept(self):
        s = strip_comments("a // [Authorize]\n/* [AllowAnonymous]\n */ b \"// keep\"")
        self.assertNotIn("Authorize", s)
        self.assertIn("// keep", s)
        self.assertEqual(s.count("\n"), 2)


class Express(unittest.TestCase):
    def test_routes_before_auth_middleware_are_public(self):
        routes, fs, _ = scan({"app.js": """
            const express = require('express');
            const app = express();
            app.post('/api/orders', createOrder);
            app.use(requireAuth);
            app.post('/api/invoices', createInvoice);
        """})
        before, after = route(routes, "POST", "/api/orders"), route(routes, "POST", "/api/invoices")
        self.assertEqual(before["auth"], "none")
        self.assertIn("registered before requireAuth", before["notes"][0])
        self.assertEqual(after["auth"], "required")
        hit = [f for f in fs if f["path"] == "/api/orders"][0]
        self.assertEqual((hit["rule"], hit["severity"], hit["confidence"]), ("unauthenticated", "high", "high"))

    def test_router_mount_with_auth_and_prefix(self):
        routes, fs, _ = scan({
            "app.js": """
                const express = require('express');
                const users = require('./routes/users');
                const app = express();
                app.use('/api/users', authenticate, users);
            """,
            "routes/users.js": """
                const router = require('express').Router();
                router.delete('/:id', requireRole('admin'), remove);
                router.put('/:id', update);
                module.exports = router;
            """})
        d = route(routes, "DELETE", "/api/users/:id")
        self.assertEqual(d["auth"], "required")
        self.assertIn("requireRole('admin')", d["roles"])
        self.assertEqual(route(routes, "PUT", "/api/users/:id")["auth"], "required")

    def test_unmounted_router_is_unknown_not_none(self):
        routes, fs, _ = scan({"routes/x.js": """
            const router = require('express').Router();
            router.post('/things', createThing);
            module.exports = router;
        """})
        self.assertEqual(route(routes, "POST", "/things")["auth"], "unknown")
        self.assertFalse([f for f in fs if f["rule"] == "unauthenticated"])

    def test_rate_limit_on_login(self):
        routes, fs, _ = scan({"app.js": """
            const express = require('express');
            const app = express();
            app.post('/auth/login', loginLimiter, login);
            app.post('/auth/signup', signup);
        """})
        self.assertTrue(route(routes, "POST", "/auth/login")["rate_limit"])
        self.assertEqual(rules(fs, "POST", "/auth/signup"), ["no-rate-limit", "unauthenticated"])
        self.assertNotIn("no-rate-limit", rules(fs, "POST", "/auth/login"))
        low = [f for f in fs if f["path"] == "/auth/signup" and f["rule"] == "unauthenticated"][0]
        self.assertEqual(low["severity"], "low")  # signup is public by design

    def test_idor_both_sides(self):
        routes, fs, _ = scan({"app.js": """
            const express = require('express');
            const app = express();
            app.use(requireAuth);
            app.get('/notes/:id', async (req, res) => {
              const note = await Note.findById(req.params.id);
              res.json(note);
            });
            app.get('/docs/:id', async (req, res) => {
              const doc = await Doc.findOne({ _id: req.params.id, owner: req.user.id });
              res.json(doc);
            });
        """})
        self.assertEqual(rules(fs, "GET", "/notes/:id"), ["idor-risk"])
        self.assertEqual([f["confidence"] for f in fs if f["path"] == "/notes/:id"], ["medium"])
        self.assertEqual(rules(fs, "GET", "/docs/:id"), [])

    def test_unless_paths_are_public(self):
        routes, _, _ = scan({"app.js": """
            const express = require('express');
            const app = express();
            app.use(jwt({ secret }).unless({ path: ['/health'] }));
            app.get('/health', ok);
            app.get('/me', me);
        """})
        self.assertEqual(route(routes, "GET", "/health")["auth"], "public")
        self.assertEqual(route(routes, "GET", "/me")["auth"], "required")

    def test_fastify_prehandler_and_hook(self):
        routes, _, _ = scan({"server.js": """
            const fastify = require('fastify')();
            fastify.get('/a', { preHandler: [fastify.authenticate] }, async () => 1);
            fastify.post('/b', async () => 2);
        """})
        self.assertEqual(route(routes, "GET", "/a")["auth"], "required")
        self.assertEqual(route(routes, "POST", "/b")["auth"], "none")

    def test_signature_checked_webhook_is_low(self):
        _, fs, _ = scan({"app.js": """
            const express = require('express');
            const app = express();
            app.post('/billing/events', (req, res) => {
              const evt = stripe.webhooks.constructEvent(req.body, req.headers['stripe-signature'], secret);
              res.sendStatus(200);
            });
        """})
        self.assertEqual([(f["rule"], f["severity"]) for f in fs], [("unauthenticated", "low")])

    def test_route_chain_and_koa_prefix(self):
        routes, _, _ = scan({
            "a.js": """
                const express = require('express');
                const app = express();
                app.route('/books/:id').get(getBook).put(requireAuth, putBook);
            """,
            "k.js": """
                const Router = require('@koa/router');
                const router = new Router({ prefix: '/v2' });
                router.post('/items', jwtAuth, create);
                app.use(router.routes());
            """})
        self.assertEqual(route(routes, "GET", "/books/:id")["auth"], "none")
        self.assertEqual(route(routes, "PUT", "/books/:id")["auth"], "required")
        self.assertEqual(route(routes, "POST", "/v2/items")["auth"], "required")

    def test_unresolved_router_named_auth_is_not_auth_middleware(self):
        routes, _, _ = scan({"app.js": """
            const express = require('express');
            const authRoutes = require('@/routes/auth');
            const app = express();
            app.use(authRoutes);
            app.post('/x', handler);
        """})
        self.assertEqual(route(routes, "POST", "/x")["auth"], "none")

    def test_admin_console_idor_not_reported(self):
        _, fs, _ = scan({"app.js": """
            const express = require('express');
            const app = express();
            app.delete('/admin/tenants/:id', requireAuth, requireRole('superadmin'), async (req, res) => {
              await Tenant.deleteOne({ _id: req.params.id });
            });
        """})
        self.assertNotIn("idor-risk", rules(fs))


class Nest(unittest.TestCase):
    CTRL = """
        import { Controller, Get, Post, Delete, Param, UseGuards } from '@nestjs/common';
        @Controller('projects')
        @UseGuards(JwtAuthGuard)
        export class ProjectsController {
          @Get(':id')
          findOne(@Param('id') id: string) {
            return this.prisma.project.findUnique({ where: { id } });
          }
          @Public()
          @Get()
          list() { return []; }
          @Delete(':id')
          @Roles('admin')
          remove(@Param('id') id: string) { return this.svc.remove(id); }
        }
    """

    def test_class_guard_method_public_and_roles(self):
        routes, fs, _ = scan({"src/projects.controller.ts": self.CTRL})
        self.assertEqual(route(routes, "GET", "/projects/:id")["auth"], "required")
        self.assertEqual(route(routes, "GET", "/projects")["auth"], "public")
        self.assertIn("@Roles('admin')", route(routes, "DELETE", "/projects/:id")["roles"][0])
        self.assertEqual(rules(fs, "GET", "/projects/:id"), ["idor-risk"])

    def test_global_app_guard_and_custom_public_decorator(self):
        routes, fs, _ = scan({
            "src/app.module.ts": "providers: [{ provide: APP_GUARD, useClass: AuthGuard }, { provide: APP_GUARD, useClass: ThrottlerGuard }]",
            "src/skip.ts": "export const Anon = () => SetMetadata(IS_PUBLIC_KEY, true);",
            "src/a.controller.ts": """
                @Controller('a')
                export class AController {
                  @Post('save') save() {}
                  @Anon() @Post('ping') ping() {}
                  @SkipThrottle() @Post('login') login() {}
                }
            """})
        self.assertEqual(route(routes, "POST", "/a/save")["auth"], "required")
        self.assertTrue(route(routes, "POST", "/a/save")["rate_limit"])
        self.assertEqual(route(routes, "POST", "/a/ping")["auth"], "public")
        self.assertFalse(route(routes, "POST", "/a/login")["rate_limit"])
        self.assertIn("no-rate-limit", rules(fs, "POST", "/a/login"))

    def test_inconsistent_sibling_write(self):
        _, fs, _ = scan({"src/b.controller.ts": """
            @Controller('b')
            export class BController {
              @UseGuards(JwtAuthGuard) @Post('one') one() {}
              @UseGuards(JwtAuthGuard) @Put('two') two() {}
              @Delete('three') three() {}
            }
        """})
        self.assertEqual(rules(fs, "DELETE", "/b/three"), ["inconsistent"])

    def test_authguard_call_form_and_composed_decorator(self):
        routes, _, _ = scan({
            "src/auth.decorator.ts": """
                export function Auth(...roles: Role[]) {
                  return applyDecorators(SetMetadata('roles', roles), UseGuards(JwtGuard, RolesGuard));
                }
            """,
            "src/c.controller.ts": """
                @Controller('c')
                export class CController {
                  @UseGuards(AuthGuard('jwt')) @Get('one') one() {}
                  @Auth(Role.Admin) @Post('two') two() {}
                }
            """})
        self.assertEqual(route(routes, "GET", "/c/one")["via"], ["@UseGuards(AuthGuard('jwt'))"])
        self.assertEqual(route(routes, "POST", "/c/two")["roles"], ["@Auth(Role.Admin)"])

    def test_roles_guard_without_roles_is_not_a_role_check(self):
        routes, fs, _ = scan({"src/d.controller.ts": """
            @Controller('admin')
            @UseGuards(JwtAuthGuard, RolesGuard)
            export class DController {
              @Post('purge') purge() {}
            }
        """})
        r = route(routes, "POST", "/admin/purge")
        self.assertEqual((r["auth"], r["roles"]), ("required", []))
        self.assertIn("no-role-check", rules(fs, "POST", "/admin/purge"))

    def test_roles_decorator_without_guard_does_nothing(self):
        routes, _, _ = scan({"src/e.controller.ts": """
            @Controller('e')
            export class EController {
              @Roles('admin') @Delete('x') x() {}
            }
        """})
        r = route(routes, "DELETE", "/e/x")
        self.assertEqual((r["auth"], r["roles"]), ("none", []))
        self.assertIn("no guard in scope", r["notes"][0])

    def test_global_roles_guard_alone_is_not_auth(self):
        routes, _, _ = scan({
            "src/app.module.ts": "providers: [{ provide: APP_GUARD, useClass: RolesGuard }]",
            "src/f.controller.ts": """
                @Controller('f')
                export class FController {
                  @Post('open') open() {}
                  @Roles('admin') @Post('closed') closed() {}
                }
            """})
        self.assertEqual(route(routes, "POST", "/f/open")["auth"], "none")
        self.assertEqual(route(routes, "POST", "/f/closed")["auth"], "required")


class AspNet(unittest.TestCase):
    ATTR = """
        namespace App.Attributes;
        public class HasPermissionAttribute : AuthorizeAttribute
        {
            public HasPermissionAttribute(params string[] p) => Policy = string.Join(",", p);
        }
        public sealed class SignedInOnlyAttribute : AuthorizeAttribute;
    """

    def test_inherited_authorize_custom_permission_and_allow_anonymous(self):
        routes, fs, report = scan({
            "Api/Attributes/HasPermissionAttribute.cs": self.ATTR,
            "Api/Base/BaseAuthController.cs": """
                [Authorize]
                [ApiController]
                public abstract class BaseAuthController(IUserContext u) : ControllerBase { }
            """,
            "Api/Controllers/InvoicesController.cs": """
                /// <summary>[AllowAnonymous] in a doc comment must not count</summary>
                [Route("api/v1/[controller]")]
                public class InvoicesController(IMediator d, IUserContext u)
                    : BaseAuthController(u)
                {
                    [HttpGet("{id:int}")]
                    [HasPermission(Perms.InvoicesView)]
                    [ProducesResponse<IReadOnlyList<InvoiceDto>>]
                    public async Task<IActionResult> Get(int id, CancellationToken ct) => Ok(await d.Query(new GetInvoice(id), ct));

                    [HttpPost]
                    [HasPermission(Perms.InvoicesCreate)]
                    public IActionResult Create() => Ok();

                    [HttpPut("{id:int}")]
                    [HasPermission(Perms.InvoicesEdit)]
                    public IActionResult Update(int id) => Ok();

                    [HttpDelete("{id:int}")]
                    public IActionResult Delete(int id) => Ok();

                    [HttpGet("names")]
                    [SignedInOnly]
                    public IActionResult Names() => Ok();

                    [AllowAnonymous]
                    [HttpGet("public-summary")]
                    public IActionResult Summary() => Ok();
                }
            """})
        self.assertIn("HasPermission", report["custom_authz_attributes"])
        g = route(routes, "GET", "/api/v1/Invoices/{id:int}")
        self.assertEqual(g["auth"], "required")
        self.assertTrue(g["roles"][0].startswith("[HasPermission]"))
        self.assertIn("[Authorize] on BaseAuthController", g["via"])
        names = route(routes, "GET", "/api/v1/Invoices/names")
        self.assertEqual((names["auth"], names["roles"]), ("required", []))  # no-arg subclass: login only
        self.assertEqual(route(routes, "GET", "/api/v1/Invoices/public-summary")["auth"], "public")
        self.assertEqual(rules(fs, "DELETE", "/api/v1/Invoices/{id:int}"), ["inconsistent"])
        self.assertEqual(rules(fs, "GET", "/api/v1/Invoices/{id:int}"), [])  # mediator call: not analysed

    def test_controller_allow_anonymous_overrides_action_authorize(self):
        routes, _, _ = scan({"C/OpenController.cs": """
            [AllowAnonymous]
            [Route("open")]
            public class OpenController : ControllerBase
            {
                [Authorize(Roles = "Admin")]
                [HttpPost("x")]
                public IActionResult X() => Ok();
            }
        """})
        r = route(routes, "POST", "/open/x")
        self.assertEqual((r["auth"], r["roles"]), ("public", []))

    def test_global_fallback_policy_and_rate_limiting(self):
        routes, fs, _ = scan({
            "Program.cs": """
                builder.Services.AddAuthorization(o => o.FallbackPolicy = new AuthorizationPolicyBuilder().RequireAuthenticatedUser().Build());
                builder.Services.AddRateLimiter(o => o.AddFixedWindowLimiter("otp", x => {}));
                var g = app.MapGroup("/admin").RequireAuthorization("Admin");
                g.MapDelete("/users/{id}", (int id) => Results.Ok());
                app.MapPost("/login", (Creds c) => Results.Ok()).AllowAnonymous();
                app.MapPost("/otp", (Creds c) => Results.Ok()).AllowAnonymous().RequireRateLimiting("otp");
            """,
            "C/AccountController.cs": """
                [Route("api/account")]
                public class AccountController : ControllerBase
                {
                    [HttpPost("reset-password")]
                    [EnableRateLimiting("otp")]
                    public IActionResult Reset() => Ok();
                    [HttpPost("save")]
                    public IActionResult Save() => Ok();
                }
            """})
        self.assertEqual(route(routes, "POST", "/api/account/save")["via"], ["FallbackPolicy"])
        self.assertTrue(route(routes, "POST", "/api/account/reset-password")["rate_limit"])
        d = route(routes, "DELETE", "/admin/users/{id}")
        self.assertEqual((d["auth"], d["roles"]), ("required", ['.RequireAuthorization("Admin")']))
        self.assertEqual(route(routes, "POST", "/login")["auth"], "public")
        self.assertIn("no-rate-limit", rules(fs, "POST", "/login"))
        self.assertNotIn("no-rate-limit", rules(fs, "POST", "/otp"))

    def test_ownership_filter_attribute_suppresses_idor(self):
        routes, fs, report = scan({
            "A/RequiresOwnerScopeAttribute.cs": "public sealed class RequiresOwnerScopeAttribute(string k) : Attribute, IAsyncActionFilter { }",
            "C/DocsController.cs": """
                [Authorize]
                [Route("docs")]
                public class DocsController(AppDb db) : ControllerBase
                {
                    [HttpGet("{id}")]
                    public async Task<IActionResult> Get(int id) => Ok(await db.Docs.FindAsync(id));
                    [HttpGet("scoped/{id}")]
                    [RequiresOwnerScope("doc")]
                    public async Task<IActionResult> Scoped(int id) => Ok(await db.Docs.FindAsync(id));
                }
            """})
        self.assertIn("RequiresOwnerScope", report["ownership_attributes"])
        self.assertEqual(rules(fs, "GET", "/docs/{id}"), ["idor-risk"])
        self.assertEqual(rules(fs, "GET", "/docs/scoped/{id}"), [])

    def test_shared_secret_in_controller_helper_downgrades(self):
        _, fs, _ = scan({"C/HookController.cs": """
            [AllowAnonymous]
            [Route("internal/hooks")]
            public class HookController : ControllerBase
            {
                [HttpPost("notify")]
                public IActionResult Notify() => IsCaller() ? Ok() : NotFound();
                private bool IsCaller() => Request.Headers.TryGetValue("X-Service-Key", out var k) && CryptographicOperations.FixedTimeEquals(a, b);
            }
        """})
        self.assertEqual([(f["rule"], f["severity"]) for f in fs], [("unauthenticated", "low")])

    def test_rate_limit_disabled_on_action(self):
        routes, _, _ = scan({"C/AuthController.cs": """
            [EnableRateLimiting("auth")]
            [Route("auth")]
            public class AuthController : ControllerBase
            {
                [HttpPost("login")] public IActionResult Login() => Ok();
                [DisableRateLimiting] [HttpPost("logout")] public IActionResult Logout() => Ok();
            }
        """})
        self.assertTrue(route(routes, "POST", "/auth/login")["rate_limit"])
        self.assertFalse(route(routes, "POST", "/auth/logout")["rate_limit"])


class Python(unittest.TestCase):
    def test_fastapi_router_dependencies_and_alias(self):
        routes, fs, _ = scan({
            "app/deps.py": "CurrentUser = Annotated[User, Depends(get_current_user)]\n",
            "app/main.py": """
                from fastapi import FastAPI, Depends
                from app.routers import items, admin
                app = FastAPI()
                app.include_router(items.router, prefix="/items")
                app.include_router(admin.router, prefix="/admin", dependencies=[Depends(require_admin)])
            """,
            "app/routers/items.py": """
                from fastapi import APIRouter
                router = APIRouter()
                @router.get("/{item_id}")
                def read(item_id: int, user: CurrentUser, db: Session):
                    return db.get(Item, item_id)
                @router.post("/")
                def create(body: ItemIn):
                    return body
            """,
            "app/routers/admin.py": """
                from fastapi import APIRouter
                router = APIRouter()
                @router.delete("/users/{user_id}")
                def delete_user(user_id: int):
                    pass
            """})
        r = route(routes, "GET", "/items/{item_id}")
        self.assertEqual((r["auth"], r["via"]), ("required", ["CurrentUser"]))
        self.assertEqual(rules(fs, "GET", "/items/{item_id}"), ["idor-risk"])
        self.assertEqual(route(routes, "POST", "/items")["auth"], "none")
        a = route(routes, "DELETE", "/admin/users/{user_id}")
        self.assertEqual((a["auth"], a["roles"]), ("required", ["Depends(require_admin)"]))

    def test_fastapi_unincluded_router_is_unknown(self):
        routes, _, _ = scan({"svc/r.py": """
            from fastapi import APIRouter
            router = APIRouter(prefix="/x")
            @router.post("/y")
            def y(): pass
        """})
        self.assertEqual(route(routes, "POST", "/x/y")["auth"], "unknown")

    def test_flask_login_required_and_before_request(self):
        routes, fs, _ = scan({
            "app.py": """
                from flask import Flask, Blueprint
                app = Flask(__name__)
                admin = Blueprint('admin', __name__, url_prefix='/admin')
                @admin.before_request
                def gate():
                    if not current_user.is_authenticated:
                        abort(401)
                @app.route('/profile', methods=['POST'])
                @login_required
                def profile(): pass
                @app.route('/feedback', methods=['POST'])
                def feedback(): pass
                @admin.route('/stats')
                def stats(): pass
            """})
        self.assertEqual(route(routes, "POST", "/profile")["auth"], "required")
        self.assertEqual(route(routes, "POST", "/feedback")["auth"], "none")
        self.assertEqual(route(routes, "GET", "/admin/stats")["auth"], "required")
        self.assertIn("no-role-check", rules(fs, "GET", "/admin/stats"))

    def test_django_drf_defaults_and_view_overrides(self):
        routes, fs, _ = scan({
            "proj/settings.py": "REST_FRAMEWORK = {'DEFAULT_PERMISSION_CLASSES': ['rest_framework.permissions.IsAuthenticated']}\n",
            "proj/urls.py": """
                from django.urls import path, include
                urlpatterns = [path('api/', include('shop.urls'))]
            """,
            "shop/urls.py": """
                from django.urls import path
                from rest_framework.routers import DefaultRouter
                from . import views
                router = DefaultRouter()
                router.register(r'orders', views.OrderViewSet)
                urlpatterns = [
                    path('ping/', views.PingView.as_view()),
                    path('legacy/<int:pk>/', views.legacy),
                    path('', include(router.urls)),
                ]
            """,
            "shop/views.py": """
                class OrderViewSet(viewsets.ModelViewSet):
                    queryset = Order.objects.all()
                class PingView(APIView):
                    permission_classes = [AllowAny]
                    def post(self, request): pass
                def legacy(request, pk):
                    return get_object_or_404(Order, pk=pk)
            """})
        self.assertEqual(route(routes, "DELETE", "/api/orders/{pk}")["auth"], "required")
        self.assertEqual(route(routes, "POST", "/api/ping")["auth"], "public")
        self.assertEqual(route(routes, "ANY", "/api/legacy/<int:pk>")["auth"], "none")
        self.assertIn("idor-risk", rules(fs, "GET", "/api/orders/{pk}"))


class NextAndSpring(unittest.TestCase):
    def test_next_route_handlers_and_middleware_matcher(self):
        routes, fs, _ = scan({
            "middleware.ts": """
                import { NextResponse } from 'next/server';
                export async function middleware(req) { const t = await getToken({ req }); }
                export const config = { matcher: ['/api/private/:path*'] };
            """,
            "app/api/private/report/route.ts": "export async function GET() { return Response.json({}) }",
            "app/api/(shop)/cart/[id]/route.ts": "export async function DELETE(req, { params }) { return Response.json({}) }",
            "app/api/me/route.ts": "export async function POST() { const s = await getServerSession(); }",
        })
        self.assertEqual(route(routes, "GET", "/api/private/report")["auth"], "required")
        self.assertEqual(route(routes, "DELETE", "/api/cart/[id]")["auth"], "none")
        self.assertEqual(route(routes, "POST", "/api/me")["via"], ["in-handler check"])
        self.assertIn("unauthenticated", rules(fs, "DELETE", "/api/cart/[id]"))

    def test_spring_preauthorize_and_filter_chain(self):
        routes, _, _ = scan({
            "src/Sec.java": """
                class Sec { SecurityFilterChain f(HttpSecurity http) {
                  http.authorizeHttpRequests(a -> a.requestMatchers("/public/**").permitAll().anyRequest().authenticated());
                } }
            """,
            "src/UserController.java": """
                @RestController
                @RequestMapping("/users")
                public class UserController {
                  @PreAuthorize("hasRole('ADMIN')")
                  @DeleteMapping("/{id}")
                  public void delete(@PathVariable Long id) {}
                  @GetMapping("/me")
                  public User me() { return null; }
                }
            """,
            "src/PublicController.java": """
                @RestController
                @RequestMapping("/public")
                public class PublicController { @GetMapping("/info") public String info() { return ""; } }
            """})
        self.assertEqual(route(routes, "DELETE", "/users/{id}")["roles"], ["@PreAuthorize(hasRole('ADMIN'))"])
        self.assertEqual(route(routes, "GET", "/users/me")["via"], ["SecurityFilterChain authenticated"])
        self.assertEqual(route(routes, "GET", "/public/info")["auth"], "public")


class AllowlistAndCli(unittest.TestCase):
    FILES = {"app.js": """
        const express = require('express');
        const app = express();
        app.post('/api/contact', contact);
        app.get('/admin/export', exportAll);
    """}

    def run_cli(self, root, *args):
        r = subprocess.run([sys.executable, SCRIPT, root, *args], capture_output=True, text=True)
        return r.returncode, r.stdout, r.stderr

    def test_allowlist_file_silences_confirmed_public_routes(self):
        files = dict(self.FILES)
        files[".api-auth-public"] = "# confirmed with the team\nPOST /api/contact\n/admin/*\n"
        routes, fs, _ = scan(files)
        self.assertTrue(route(routes, "POST", "/api/contact")["allowlisted"])
        self.assertEqual(fs, [])

    def test_json_and_exit_codes(self):
        with Proj(self.FILES) as root:
            code, out, _ = self.run_cli(root, "--json")
            d = json.loads(out)
            self.assertEqual(code, 1)
            self.assertEqual(d["summary"]["routes"], 2)
            self.assertEqual(d["by_rule"], {"unauthenticated": 1, "public-sensitive": 1})
            self.assertNotIn("body", d["routes"][0])
            code, _, _ = self.run_cli(root, "--fail-on", "critical")
            self.assertEqual(code, 0)

    def test_md_csv_and_text(self):
        with Proj(self.FILES) as root:
            _, md, _ = self.run_cli(root, "--md")
            self.assertIn("| POST | `/api/contact` | NO |", md)
            _, out, _ = self.run_cli(root, "--csv")
            self.assertTrue(out.startswith("method,path,auth"))
            self.assertIn("unauthenticated", out)
            _, txt, _ = self.run_cli(root)
            self.assertIn("METHOD", txt)
            self.assertIn("can't prove authorization is correct", txt)

    def test_no_routes_exits_2(self):
        with Proj({"README.md": "nothing"}) as root:
            self.assertEqual(self.run_cli(root)[0], 2)

    def test_tests_and_vendor_dirs_skipped(self):
        routes, _, _ = scan({
            "tests/app.test.js": "const express = require('express'); const app = express(); app.post('/x', h);",
            "node_modules/lib/index.js": "const express = require('express'); const app = express(); app.post('/y', h);",
        })
        self.assertEqual(routes, [])

    def test_read_only(self):
        with Proj(self.FILES) as root:
            before = sorted(os.listdir(root))
            self.run_cli(root, "--json")
            self.assertEqual(sorted(os.listdir(root)), before)


if __name__ == "__main__":
    unittest.main()
