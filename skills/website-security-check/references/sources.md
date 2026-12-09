# Sources

Every check in `scripts/check_site.py` and the source it follows. Each URL was confirmed to resolve in December 2026.

**The grade formula is heuristic.** The points, letter thresholds and caps in `GRADING` are this skill's own judgement. They are not a standard and do not reproduce any other scanner's grade.

| Check | Source |
|---|---|
| Security headers overall | OWASP Secure Headers Project: https://owasp.org/www-project-secure-headers/ · OWASP HTTP Headers Cheat Sheet: https://cheatsheetseries.owasp.org/cheatsheets/HTTP_Headers_Cheat_Sheet.html |
| Strict-Transport-Security | RFC 6797: https://www.rfc-editor.org/rfc/rfc6797 · MDN: https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Strict-Transport-Security |
| HSTS preload requirements (max-age ≥ 31536000, includeSubDomains, preload, valid cert, same-host HTTP→HTTPS redirect) | https://hstspreload.org/ |
| Content-Security-Policy, `frame-ancestors`, nonces and hashes overriding `'unsafe-inline'` | MDN: https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Content-Security-Policy |
| X-Content-Type-Options | MDN: https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/X-Content-Type-Options |
| X-Frame-Options | MDN: https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/X-Frame-Options |
| Referrer-Policy (browser default strict-origin-when-cross-origin) | MDN: https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Referrer-Policy |
| Permissions-Policy | MDN: https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Permissions-Policy |
| Cookies: Secure, HttpOnly, SameSite, SameSite=None needs Secure | MDN: https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Set-Cookie |
| Mixed content | MDN: https://developer.mozilla.org/en-US/docs/Web/Security/Mixed_content |
| TLS 1.0 and 1.1 deprecated | RFC 8996: https://www.rfc-editor.org/rfc/rfc8996 |
| security.txt: Contact and Expires required | RFC 9116: https://www.rfc-editor.org/rfc/rfc9116 |

## Platform docs behind references/fixes.md

| Platform | Doc |
|---|---|
| nginx `add_header` | https://nginx.org/en/docs/http/ngx_http_headers_module.html |
| Apache `mod_headers` | https://httpd.apache.org/docs/current/mod/mod_headers.html |
| Caddy `header` | https://caddyserver.com/docs/caddyfile/directives/header |
| Cloudflare response header rules | https://developers.cloudflare.com/rules/transform/response-header-modification/ |
| Netlify `_headers` / `netlify.toml` | https://docs.netlify.com/routing/headers/ |
| Vercel `vercel.json` headers | https://vercel.com/docs/project-configuration |
| helmet (defaults; it does not set Permissions-Policy) | https://helmetjs.github.io/ |
| Next.js `headers()` | https://nextjs.org/docs/app/api-reference/config/next-config-js/headers |

## Not checked against a primary source

- `.DS_Store` signature `00 00 00 01 42 75 64 31` ("Bud1"): from community reverse-engineering of the format. Apple does not document it.
- `.svn/entries` starting with a format-number line: this matches Subversion 1.6 and earlier, and later versions keep a stub. A newer working copy exposes `.svn/wc.db`, which this check does not probe.
- The 21-day certificate warning and the 180-day (15552000 s) HSTS floor are this skill's thresholds, not standards.
