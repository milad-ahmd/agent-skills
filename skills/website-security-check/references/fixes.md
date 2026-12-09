# Fixes by platform

One block per stack. Keep only the lines for headers the check reported missing, and adapt the CSP to what the site actually loads. Test CSP changes with `Content-Security-Policy-Report-Only` first.

The starting values used below:

```
Strict-Transport-Security: max-age=31536000; includeSubDomains
Content-Security-Policy: default-src 'self'; frame-ancestors 'self'
X-Content-Type-Options: nosniff
Referrer-Policy: strict-origin-when-cross-origin
Permissions-Policy: camera=(), microphone=(), geolocation=()
```

## nginx

```nginx
server {
    listen 80;
    server_name example.com www.example.com;
    return 301 https://$host$request_uri;
}

server {
    listen 443 ssl;
    server_name example.com;
    ssl_protocols TLSv1.2 TLSv1.3;
    server_tokens off;
    autoindex off;

    add_header Strict-Transport-Security "max-age=31536000; includeSubDomains" always;
    add_header Content-Security-Policy "default-src 'self'; frame-ancestors 'self'" always;
    add_header X-Content-Type-Options "nosniff" always;
    add_header Referrer-Policy "strict-origin-when-cross-origin" always;
    add_header Permissions-Policy "camera=(), microphone=(), geolocation=()" always;

    location ~ /\.(?!well-known) { deny all; }   # .git, .env, .svn, .DS_Store
}
```

`add_header` in a `location` block replaces every header inherited from `server`, so repeat them there or keep them only at one level. Reload with `nginx -t && nginx -s reload`.

## Apache (mod_headers)

```apache
<VirtualHost *:80>
    ServerName example.com
    Redirect permanent / https://example.com/
</VirtualHost>

# in the :443 VirtualHost or .htaccess
Header always set Strict-Transport-Security "max-age=31536000; includeSubDomains"
Header always set Content-Security-Policy "default-src 'self'; frame-ancestors 'self'"
Header always set X-Content-Type-Options "nosniff"
Header always set Referrer-Policy "strict-origin-when-cross-origin"
Header always set Permissions-Policy "camera=(), microphone=(), geolocation=()"
Header unset X-Powered-By
Options -Indexes
RedirectMatch 404 "/\.(git|svn|env|DS_Store)(/|$)"
```

`ServerTokens Prod` and `ServerSignature Off` go in the main server config, not `.htaccess`. Needs `a2enmod headers` on Debian and Ubuntu.

## Caddy

Caddy gets certificates and redirects HTTP to HTTPS by itself.

```caddy
example.com {
    header {
        Strict-Transport-Security "max-age=31536000; includeSubDomains"
        Content-Security-Policy "default-src 'self'; frame-ancestors 'self'"
        X-Content-Type-Options "nosniff"
        Referrer-Policy "strict-origin-when-cross-origin"
        Permissions-Policy "camera=(), microphone=(), geolocation=()"
        -Server
    }
    @hidden path /.git/* /.env /.svn/* /.DS_Store
    respond @hidden 404
}
```

## Cloudflare

- **SSL/TLS > Edge Certificates:** turn on *Always Use HTTPS*, set *Minimum TLS Version* to 1.2, and enable *HTTP Strict Transport Security (HSTS)* there.
- **Rules > Transform Rules > Modify Response Header:** add the other headers with *Set static*.
- Cloudflare Pages: use a `_headers` file, in the same format as Netlify's below.

## Netlify (`_headers` in the publish folder)

```
/*
  Strict-Transport-Security: max-age=31536000; includeSubDomains
  Content-Security-Policy: default-src 'self'; frame-ancestors 'self'
  X-Content-Type-Options: nosniff
  Referrer-Policy: strict-origin-when-cross-origin
  Permissions-Policy: camera=(), microphone=(), geolocation=()
```

Or in `netlify.toml`:

```toml
[[headers]]
  for = "/*"
  [headers.values]
    Content-Security-Policy = "default-src 'self'; frame-ancestors 'self'"
    X-Content-Type-Options = "nosniff"
    Referrer-Policy = "strict-origin-when-cross-origin"
    Permissions-Policy = "camera=(), microphone=(), geolocation=()"
```

## Vercel (`vercel.json`)

```json
{
  "headers": [
    {
      "source": "/(.*)",
      "headers": [
        { "key": "Content-Security-Policy", "value": "default-src 'self'; frame-ancestors 'self'" },
        { "key": "X-Content-Type-Options", "value": "nosniff" },
        { "key": "Referrer-Policy", "value": "strict-origin-when-cross-origin" },
        { "key": "Permissions-Policy", "value": "camera=(), microphone=(), geolocation=()" }
      ]
    }
  ]
}
```

Vercel and Netlify already serve HTTPS with HSTS on their own domains. Check with a rerun before adding it.

## Express (helmet)

```js
const helmet = require("helmet");
app.use(helmet());   // CSP, HSTS, nosniff, X-Frame-Options SAMEORIGIN, Referrer-Policy no-referrer; removes X-Powered-By
app.use((req, res, next) => {   // helmet does not set Permissions-Policy
  res.setHeader("Permissions-Policy", "camera=(), microphone=(), geolocation=()");
  next();
});
```

Set cookies with `{ secure: true, httpOnly: true, sameSite: "lax" }` (for example in `express-session`'s `cookie` option). Behind a proxy, add `app.set("trust proxy", 1)` so `secure` cookies are sent.

## Next.js (`next.config.js`)

```js
module.exports = {
  async headers() {
    return [
      {
        source: "/:path*",
        headers: [
          { key: "Strict-Transport-Security", value: "max-age=31536000; includeSubDomains" },
          { key: "Content-Security-Policy", value: "default-src 'self'; frame-ancestors 'self'" },
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
          { key: "Permissions-Policy", value: "camera=(), microphone=(), geolocation=()" },
        ],
      },
    ];
  },
  poweredByHeader: false,
};
```

Next.js inline scripts need `'unsafe-inline'` or a nonce set in middleware. Start with Report-Only.

## GitHub Pages and other hosts without header control

Response headers can't be set. What still works, in each page's `<head>`:

```html
<meta http-equiv="Content-Security-Policy" content="default-src 'self'">
<meta name="referrer" content="strict-origin-when-cross-origin">
```

A meta CSP ignores `frame-ancestors`, and HSTS can't be set from HTML. For full control, use a custom domain behind Cloudflare. For `security.txt`, the file must be at the root of the host: on `user.github.io` it lives in the `user.github.io` repo as `.well-known/security.txt`. Jekyll skips dot folders, so add `include: [".well-known"]` to `_config.yml` or add a `.nojekyll` file.

## security.txt

```
Contact: mailto:security@example.com
Expires: 2027-12-31T23:59:59Z
```

RFC 9116 requires `Contact` and `Expires` and recommends an `Expires` date less than a year ahead.
