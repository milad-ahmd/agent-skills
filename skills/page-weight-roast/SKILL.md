---
name: page-weight-roast
description: Weighs a public web page (page weight, size in MB, requests, third-party scripts, trackers) against the HTTP Archive median: score, roast, fixes with bytes saved, share card. Use when asked why a page is heavy, bloated or loads too many scripts.
---

# Page Weight Roast

"Your landing page weighs 6.8 MB and loads 23 third-party scripts." Measure one page's bytes and requests, roast the numbers, then give the fixes in order of bytes saved. Every joke needs a number from the script behind it.

This is about bytes and requests only. Point elsewhere for: copy, headlines and conversion (`landing-page-roaster`), security headers, TLS and cookies (`website-security-check`), how the page looks (`ui-taste`, `distinctive-frontend`), accessibility (`a11y-fixer`).

## 1. Get the URL, and say what will be fetched

Any public page is fine to weigh: it fetches only what a browser loading that page would fetch. Still:

- Weigh only the URL the user gives. No crawling, no other pages of the site, no link following.
- Never raise `--max-requests` or `--max-mb` for a site the user doesn't run.
- The card shows the domain by default (it's the user's public site). Pass `--hide-domain` if they'd rather it read "my site", and always for someone else's site.

## 2. Run it

```bash
python3 scripts/page_weight.py https://example.com/
python3 scripts/page_weight.py https://example.com/ --json          # every asset list and number, for follow-ups
python3 scripts/page_weight.py https://example.com/ --md            # table for an issue or PR
python3 scripts/page_weight.py https://example.com/ --svg card.svg  # 1200x630 card, dark theme
python3 scripts/page_weight.py https://example.com/ --svg card.svg --square --theme light --no-credit --hide-domain
python3 scripts/page_weight.py --from-har page.har                  # DevTools export, for JS-heavy pages
```

What it sends: one GET for the page (redirects followed), then one GET per directly referenced asset: `<script src>`, stylesheets, `<img>` (the largest `srcset` candidate; a `<picture>` source beats its fallback), `preload`/`modulepreload` links (`<noscript>` images skipped), then `@import` from linked and inline CSS (two levels), then `@font-face` fonts whose family some non-language-specific CSS rule uses (woff2 preferred, non-Latin `unicode-range` subsets skipped). Iframes are listed, never fetched. One asset that fails (404, timeout, cut-off body) is listed under failed and the run goes on. Defaults: at most 150 requests and 25 MB downloaded, 6 in parallel, 15 s timeout, a User-Agent naming the tool, browser-like `Accept` headers (so CDNs that negotiate WebP/AVIF answer as they would to a browser) and `Accept-Encoding: gzip, deflate` so it can report compressed and raw sizes. Images and fonts with a `Content-Length` are counted from the header without downloading the body.

What it reports:

| Area | How |
|---|---|
| Weight | transfer bytes (compressed body) and raw bytes, split JS/CSS/img/font/html, heaviest 10 assets |
| vs median | HTTP Archive Web Almanac 2025 median home page: 2,862 KB and 80 requests desktop, 2,559 KB and 75 mobile |
| Third parties | other registrable domains (own CDNs like `stripecdn.com` for `stripe.com` count as first party), grouped by `scripts/third_parties.tsv`: analytics, ads, tag managers, chat, A/B testing, session replay, social embeds, fonts/CDN, consent, other |
| Render-blocking | `<script src>` in `<head>` without `async`, `defer` or `type=module`; blocking stylesheets counted |
| Images | legacy JPEG/PNG/GIF over 20 KB (first party), `<img>` without width+height, images after the first three without `loading="lazy"` (fold heuristic) |
| Text | first-party HTML/CSS/JS over 1.4 KB sent without compression; unminified JS/CSS (heuristic: short lines, 18%+ whitespace, indentation or comments) |

**Score**, from `SCORING` in the script: 100 minus capped penalties. Weight: 20 points per median-multiple above half the desktop median, at most 40 (the median page loses 10). Requests: 10 per median-multiple above half the median count, at most 15. Third-party domains: 2 each beyond 2, at most 20. Render-blocking head scripts: 3 each, at most 12. Uncompressed first-party text files: 2 each, at most 8. Savable image and minify bytes: 1 per 100 KB, at most 5. The output prints the penalty breakdown. It is a heuristic scale, not Lighthouse.

**Estimated savings** (heuristics, see `references/sources.md`): compression 70% of raw text, WebP 30% of legacy image bytes (web.dev: 25-35%), minify 20%. Lazy-loading bytes are *deferred*, not removed. Third-party bytes are "up to", if a vendor is cut.

Exit codes: `0` report written · `1` SVG not written · `2` invalid URL or HAR, or the page itself failed (network error or HTTP 4xx/5xx).

## 3. Deliver the roast

Read the output first. Check the `other / unclassified` third parties: one may be the user's own CDN or API. Say so and leave it out of the roast.

1. Score and verdict, exactly as printed, then weight, requests and third-party domains against the median.
2. 3-5 roast lines, worst first. Start from the script's `Roast` lines and keep every number exact, one per line: "One img file, hero.jpg, weighs 1.19 MB on its own. That's 42% of the median *entire page*."
3. One honest compliment the numbers support (everything compressed, no render-blocking scripts, under the median).

Tone: a friendly roast of the page, never of the people who built it. No guessing about the team or the budget.

If the page is light, say so plainly and don't invent material.

## 4. The fix list

From `fixes`, biggest estimated saving first, each with the bytes and the concrete change for the user's stack (ask, or read the repo):

- **Compression:** gzip/Brotli in nginx (`gzip on; gzip_types ...`), Apache `mod_deflate`, or the host's setting; most CDNs do it with one toggle.
- **Modern images:** WebP/AVIF via `<picture>` or the framework's image component (`next/image`, Astro `<Image>`), or the CDN's auto-format; also resize the heaviest images to the size they're shown.
- **Render-blocking:** add `defer` to head scripts that don't need to run before first paint.
- **Lazy-load and dimensions:** `loading="lazy"` below the fold (never on the hero image), `width`/`height` on every `<img>`.
- **Fonts:** fewer weights, woff2, subsetting, `font-display: swap`.
- **Third parties:** list each vendor with its bytes and category and ask which ones someone actually uses. Load the rest after interaction or drop them. Tag managers often hide many more scripts; a HAR shows them.

Offer to make the change when the code is in the repo. Show the diff first, then rerun the script and give before and after.

## 5. Card and caption (optional)

The card shows the score, MB, request count, third-party domains and the domain (or "my site" with `--hide-domain`). Give the path and one caption with real numbers:

> My homepage was 6.8 MB with 23 third-party domains. Now it's 1.9 MB. Same page, fewer passengers.

## Blind spots (say them when they matter)

- A static fetch runs no JavaScript. Trackers and SPA chunks injected by scripts are missed, so a React/Vue/Next SPA or a tag-manager-heavy page reads light. For the real number: DevTools, Network tab, tick "Disable cache", reload, then "Export HAR" and run `--from-har`.
- CSS background images and video are not fetched. Fonts used only from JS-injected styles are missed. `srcset` counts the largest candidate (a high-density desktop worst case).
- Sizes are bodies only (no headers). It doesn't request Brotli, so a Brotli site really transfers a little less.
- Servers may send a browser, a phone or another country a different page. The request budget may stop a very heavy page early: the request count then reads `150+` and the weight is a lower bound.

## Do not

- Crawl, follow links, or fetch anything but the given page and its direct assets. Never raise the budget for a site the user doesn't run.
- Invent, round up or "improve" a number, or roast something the script didn't measure.
- Present the savings estimates or the score as measurements. They are heuristics.
- Make timing claims (LCP, TBT) from this data: it measures bytes, not milliseconds.
