# Sources

What `scripts/check_post.py` relies on. Add a row here before adding a finding.

| Rule | Source and what it says |
|---|---|
| Exactly one H1 (`h1-count`) | Heuristic. Google says it doesn't require a fixed number of H1s. One H1 as the on-page title is this skill's outline rule (H1 → H2/H3) and keeps the document outline clear |
| No skipped heading levels (`heading-skip`) | Heuristic, from accessible-document practice: headings should form a nested outline. Not a ranking rule |
| Meta title ≤ 60 characters (`meta-title-*`) | This skill's brief (Section 2). Heuristic: Google publishes no character limit for title links. It truncates by pixel width and may rewrite the title. See Google Search Central, "Influencing your title links in search results" (https://developers.google.com/search/docs/appearance/title-link) |
| Meta description ≤ 155 characters (`meta-description-*`) | This skill's brief (Section 2). Heuristic: Google publishes no length limit, truncates snippets to fit the device, and may write its own snippet from the page. See Google Search Central, "Control your snippets in search results" (https://developers.google.com/search/docs/appearance/snippet) |
| Keyword in title, H1, first 100 words and meta description (`keyword-missing`) | This skill's own rules (Sections 3 and 4: answer the query in the first 100 words; keyword in title, H1, intro and meta description). Heuristic: a placement checklist, not a Google rule. The script checks presence only, not stuffing |
| JSON-LD parses and has `@context` schema.org and `@type` (`schema-*`) | Google Search Central, "Introduction to structured data markup" (https://developers.google.com/search/docs/appearance/structured-data/intro-structured-data): JSON-LD is the recommended format and uses schema.org types. The script checks syntax and these two keys only; use Google's Rich Results Test for full validation |
| FAQPage needs Question items with `name` and an `acceptedAnswer` Answer with `text` (`schema-faq`) | Google Search Central, "FAQ (FAQPage) structured data" (https://developers.google.com/search/docs/appearance/structured-data/faqpage): lists these as required properties |
| Schema questions match the visible FAQ (`faq-mismatch`) | Same FAQPage page: the FAQ content in the markup must be visible to users on the page. Matching ignores case and punctuation; the script reads questions from headings, bold lines or "Q:" lines under a heading with "FAQ" or "Frequently asked questions" |
| Images need alt text (`image-no-alt`) | Google Search Central, "Image SEO best practices" (https://developers.google.com/search/docs/appearance/google-images): use descriptive alt text. Also an accessibility requirement (WCAG non-text content) |
| No empty or placeholder links (`placeholder-link`) | Google Search Central, "Link best practices" (https://developers.google.com/search/docs/crawling-indexing/links-crawlable): links need a real `href` and descriptive anchor text. The `#`, `example.com` and `url`/`todo` patterns are this script's heuristic for draft leftovers |
| Reading time at 238 words per minute | Heuristic. An average silent reading pace for non-fiction in English, from Brysbaert (2019), "How many words do we read per minute? A review and meta-analysis of reading rate", Journal of Memory and Language. Real readers vary |
