# Sources

These are the sources behind each rule in `scripts/audit_routes.py` and each fix in `SKILL.md`. Every URL in the first two tables was fetched in December 2026. The OWASP project pages now redirect from `owasp.org/API-Security/...` to `api-security.owasp.org/...`, and the links below use the new address.

## OWASP

| Rule / advice | Source |
|---|---|
| `idor-risk`: check on every endpoint that takes a client-supplied id that the caller may act on that record. Write authorization tests and block deploys when they fail. | API1:2023 Broken Object Level Authorization: https://api-security.owasp.org/editions/2023/en/0xa1-broken-object-level-authorization |
| `unauthenticated`, `no-rate-limit` on login and reset: protect auth endpoints, and treat forgot/reset-password endpoints like login (brute force, rate limiting, lockout) | API2:2023 Broken Authentication: https://api-security.owasp.org/editions/2023/en/0xa2-broken-authentication |
| `no-rate-limit` on OTP and SMS: throttle password recovery and OTP validation. The page's scenario is a forgot-password flow that sends paid SMS. | API4:2023 Unrestricted Resource Consumption: https://api-security.owasp.org/editions/2023/en/0xa4-unrestricted-resource-consumption |
| `no-role-check`, `inconsistent`, `public-sensitive`: deny by default, admin functions inherit an admin base controller, review every endpoint | API5:2023 Broken Function Level Authorization: https://api-security.owasp.org/editions/2023/en/0xa5-broken-function-level-authorization |
| Deny by default, validate permissions on every request, unit and integration tests for authorization logic | OWASP Authorization Cheat Sheet: https://cheatsheetseries.owasp.org/cheatsheets/Authorization_Cheat_Sheet.html |

## Framework behaviour the script models

| Behaviour | Source |
|---|---|
| ASP.NET Core MVC: `[AllowAnonymous]` bypasses authorization. On a controller it makes the framework ignore every `[Authorize]` on that controller and its actions. | https://learn.microsoft.com/en-us/aspnet/core/mvc/security/authorization/simple |
| ASP.NET Core: endpoints without authorization metadata need no authorization unless a fallback policy is set. `[Authorize]` with no policy uses the default policy (authenticated user). | https://learn.microsoft.com/en-us/aspnet/core/security/authorization/simple |
| ASP.NET Core: `FallbackPolicy` / `SetFallbackPolicy` for global authentication, `RequireAuthorization`, and named policies (`[Authorize(Policy=...)]`, which is how custom `AuthorizeAttribute` subclasses such as `HasPermission` usually work) | https://learn.microsoft.com/en-us/aspnet/core/security/authorization/policies |
| ASP.NET Core rate limiting: `AddRateLimiter`, `GlobalLimiter`, `RequireRateLimiting`, `[EnableRateLimiting]`, and `[DisableRateLimiting]`, which overrides both | https://learn.microsoft.com/en-us/aspnet/core/performance/rate-limit |
| NestJS: `@UseGuards` at controller or method scope, a global guard via `{ provide: APP_GUARD, useClass }`, and roles via `Reflector` metadata | https://docs.nestjs.com/guards |
| NestJS: `ThrottlerGuard` as `APP_GUARD`, `@Throttle`, `@SkipThrottle` | https://docs.nestjs.com/security/rate-limiting |
| NestJS: the authentication page now describes an `AuthenticationModule` that registers a global guard, plus a `@Public()` decorator. The script also detects the older hand-written `SetMetadata(IS_PUBLIC_KEY)` pattern. | https://docs.nestjs.com/security/authentication |
| FastAPI: `FastAPI(dependencies=[...])` applies to every path operation | https://fastapi.tiangolo.com/tutorial/dependencies/global-dependencies/ |
| FastAPI: `APIRouter(prefix, dependencies)` and `include_router(..., dependencies=...)` apply to every route in the router | https://fastapi.tiangolo.com/tutorial/bigger-applications/ |
| Django: `login_required`, `LoginRequiredMixin`, `LoginRequiredMiddleware` + `login_not_required` | https://docs.djangoproject.com/en/stable/topics/auth/default/ |
| DRF: `DEFAULT_PERMISSION_CLASSES` defaults to `AllowAny`. `permission_classes` on a view overrides it. | https://www.django-rest-framework.org/api-guide/permissions/ |
| Flask-Login: `login_required` | https://flask-login.readthedocs.io/en/latest/ |
| Express: middleware runs as a series in registration order. This is why routes registered before `app.use(auth)` are public. | https://expressjs.com/en/guide/using-middleware.html |
| Next.js: `middleware` is renamed `proxy` (v16). `config.matcher` uses path-to-regexp and full regex, and is anchored to the start of the path. Auth should also be checked inside handlers. | https://nextjs.org/docs/app/api-reference/file-conventions/proxy |
| Spring Security: `authorizeHttpRequests` rules are evaluated in order and the first match wins. `permitAll`, `authenticated`, `anyRequest()`. | https://docs.spring.io/spring-security/reference/servlet/authorization/authorize-http-requests.html |

## Heuristics (this skill's own judgement, not a standard)

- **Name classification.** A middleware, guard, decorator or attribute counts as auth, role, rate limit or public when its *name* matches the regexes at the top of the script (for example `auth|jwt|guard|current_user`, `role|permission|admin|authorize|policy`, `limiter|throttle`, `public|allow_anonymous|skip_auth`). A check with an unusual name is missed, which is why the report lists unrecognised names.
- **Custom ASP.NET attributes.** Classes derived from `AuthorizeAttribute`, directly or through another such class, count as authorization. One with arguments, or whose class sets `Policy`/`Roles`, counts as a role/permission check. A bare subclass with no arguments counts as login-only. Action filters whose names contain owner/scope/tenant/access/resource count as ownership checks for `idor-risk`.
- **IDOR.** The id parameter must appear in a data-access call in the handler body (`findById`, `findOne`, `FindAsync`, `get_object_or_404`, `execute(...)`, ...). The finding fires only when nothing in the body mentions the user, owner, tenant, claims or principal. Confidence is `low` when the call goes through a `*Service`. Admin routes that require a role are skipped, because they reach every tenant by design.
- **Sensitive, admin-style, auth-flow and rate-limit word lists** (`SENSITIVE`, `ADMIN_STRONG`, `ADMIN_WRITE`, `AUTH_FLOW`, `RL_WORDS`, `RL_PUBLIC_WORDS`, `RL_SIGNED_IN_WORDS`) are this skill's choice. So is matching words inside glued names such as `loginwithcode`.
- **`inconsistent` thresholds.** For auth: at least 2 sibling writes and at least half of them require it. For roles: at least 2 sibling writes and 60% of them name a role.
- **Fastify hooks** are treated as applying to every route in the file, whatever the order. **Express mounts** follow the first mount found when a router is mounted more than once.
- **Django ViewSets** are expanded to the default list and detail routes. Extra `@action` routes are not listed.

## Not checked against a primary source

- express-rate-limit, Flask-Limiter (`default_limits`), slowapi, django-ratelimit and Spring rate-limit annotations are recognised by name only. Their docs were not fetched.
- Koa (`@koa/router` `prefix`, `koa-jwt` `.unless`) and Fastify (`preHandler`, `onRequest`, `register(..., { prefix })`) behaviour is modelled from common usage. Their docs were not fetched this session.
- Kotlin Spring controllers are parsed with the Java patterns and are untested.
