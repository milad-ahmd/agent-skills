# Sources

What each number and check in `scripts/page_weight.py` rests on. Each URL was confirmed to resolve in December 2026.

**The score is heuristic.** The penalties and caps in `SCORING`, the verdict tiers and the savings factors in `SAVE` are this skill's own judgement, not a standard, and they do not reproduce Lighthouse or any other tool's score.

| Claim or check | Source |
|---|---|
| Median home page 2,862 KB desktop / 2,559 KB mobile (Figures 14.1 and 14.7: "2.86 MB on desktop and 2.56 MB on mobile"); median 80 requests desktop / 75 mobile; July 2025 crawl. One sentence in the same chapter gives 2,362 KB for mobile; the figures and summary say 2,559 KB, which is used here. The score uses only the desktop numbers | HTTP Archive Web Almanac 2025, Page Weight: https://almanac.httparchive.org/en/2025/page-weight |
| Third-party prevalence and categories (context for the category map) | HTTP Archive Web Almanac 2025, Third Parties: https://almanac.httparchive.org/en/2025/third-parties |
| Render-blocking scripts in `<head>`; `async`/`defer`/`type=module` don't block | Chrome Lighthouse, Eliminate render-blocking resources: https://developer.chrome.com/docs/lighthouse/performance/render-blocking-resources · MDN `<script>`: https://developer.mozilla.org/en-US/docs/Web/HTML/Reference/Elements/script |
| Stylesheets block rendering | web.dev, Render-blocking CSS: https://web.dev/articles/critical-rendering-path/render-blocking-css |
| WebP is "usually on the magnitude of a 25-35% reduction in filesize" vs JPEG/PNG (the 30% estimate) | web.dev, Use WebP images: https://web.dev/articles/serve-images-webp · Lighthouse, Serve images in modern formats: https://developer.chrome.com/docs/lighthouse/performance/uses-webp-images · web.dev, AVIF: https://web.dev/learn/images/avif |
| `loading="lazy"` for offscreen images, not for the hero | web.dev, Browser-level image lazy loading: https://web.dev/articles/browser-level-image-lazy-loading · Lighthouse, Defer offscreen images: https://developer.chrome.com/docs/lighthouse/performance/offscreen-images |
| Images without `width`/`height` cause layout shift | web.dev, Optimize Cumulative Layout Shift: https://web.dev/articles/optimize-cls |
| `srcset` width (`w`) and density (`x`) descriptors; `<picture>` sources | MDN `<img>`: https://developer.mozilla.org/en-US/docs/Web/HTML/Reference/Elements/img · MDN Responsive images: https://developer.mozilla.org/en-US/docs/Web/HTML/Guides/Responsive_images |
| `rel=preload` and its `as` / `imagesrcset` attributes | MDN: https://developer.mozilla.org/en-US/docs/Web/HTML/Reference/Attributes/rel/preload |
| `@font-face` `unicode-range`: browsers download a face only when the page uses a character in its range | MDN: https://developer.mozilla.org/en-US/docs/Web/CSS/Reference/At-rules/@font-face/unicode-range |
| Text compression for HTML/CSS/JS | Lighthouse, Enable text compression: https://developer.chrome.com/docs/lighthouse/performance/uses-text-compression · MDN `Accept-Encoding`: https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Accept-Encoding |
| Minify JavaScript/CSS | Lighthouse, Minify JavaScript: https://developer.chrome.com/docs/lighthouse/performance/unminified-javascript |
| Third-party loading strategies | web.dev, Efficiently load third-party JavaScript: https://web.dev/articles/efficiently-load-third-party-javascript |
| HAR format (`log.entries`, `response.content.size`, `bodySize`) | W3C HAR draft: https://w3c.github.io/web-performance/specs/HAR/Overview.html · Chrome DevTools Network reference (Export HAR, `_transferSize`): https://developer.chrome.com/docs/devtools/network/reference |

## Not from a primary source (this skill's own heuristics)

- Savings factors: compression 70% of raw text, minify 20% of transfer. Typical, not measured per file.
- "Below the fold" means any `<img>` after the first three in document order.
- Unminified: 2 KB+, 40+ lines, average line under 120 chars, 18%+ whitespace, and indentation on 30%+ of lines or 10+ comments.
- Thresholds: 20 KB for a legacy image to matter, 1.4 KB for compression to matter, more than 4 font files or 300 KB of fonts.
- Registrable domain: last two labels, three under a short built-in list of two-part suffixes (no Public Suffix List). Own-CDN rule: the page's site name (4+ letters) inside the other site's name.
- A `@font-face` counts only if its family name appears in a CSS rule whose selector has no `lang` in it (so `html[lang=ja]` fonts on an English page are skipped). `<noscript>` images are skipped, as a JS-enabled browser never loads them.
- `scripts/third_parties.tsv` is self-written and small. Unlisted vendors fall into "other".
- Sizes are decimal (1 KB = 1,000 bytes), matching the Almanac's own "2,862 KB = 2.86 MB".
