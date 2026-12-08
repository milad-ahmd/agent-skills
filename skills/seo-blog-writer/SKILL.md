---
name: seo-blog-writer
description: Researches and writes helpful, SEO-optimized blog articles with keyword intent, meta description, FAQ and schema. Use when the user asks to write a blog post, article or guide, do SEO content, rank for a keyword on Google, or get blog traffic.
---

# SEO Blog Writer

Content that ranks because it is the most helpful answer to the search.

## 1. Research

- **Primary keyword + intent**: informational, commercial, transactional or navigational. Match the format that is already ranking (guide, listicle, comparison, tutorial).
- Analyse the top results (with a search or browser tool if available, otherwise from the user's input): their headings, depth, angle, and **gaps** they miss.
- Collect secondary keywords, related questions (People Also Ask) and entities.
- **E-E-A-T**: ask for first-hand experience, data, examples, author credentials and screenshots that only this brand can provide.

## 2. Brief and outline (get approval before writing)

```text
Title (≤ 60 chars, keyword early) ×3 options
Meta description (≤ 155 chars, benefit + keyword) ×2
URL slug: /short-keyword-slug
H1 → H2/H3 outline with intent of each section and target word count
Unique angle / information gain: what we add that others don't
```

## 3. Write

- Answer the query in the **first 100 words**, then go deeper.
- Short paragraphs, descriptive headings, lists, tables and examples. Write at an 8th–10th grade reading level.
- Use keywords naturally, never stuffed. Cover the topic completely.
- Add an **FAQ section** built from real questions, 3–5 **internal link** suggestions and 2–3 authoritative **external sources**.
- Suggest images with alt text, and FAQ or Article **JSON-LD schema**.
- End with a clear CTA that matches the search intent.

## 4. Optimise

A checklist covering: the keyword in the title, H1, intro, one H2, the slug and the meta description; images compressed with alt text; internal links; scannability; and a freshness date.

## 5. Check the draft with the script

Save the post to a file and run:

```bash
python3 scripts/check_post.py post.md
python3 scripts/check_post.py post.md --keyword "primary keyword"
```

It reads the meta title and description from front matter (`meta_title`, `meta_description`) or from `Meta title:` / `Meta description:` lines. It reports the word count and reading time, and these findings: `h1-count` (not exactly one H1), `heading-skip` (such as H2 to H4), `meta-title-missing` / `meta-title-long` (over 60 characters), `meta-description-missing` / `meta-description-long` (over 155 characters), `keyword-missing` (with `--keyword`: not in the title, H1, first 100 words or meta description), `schema-invalid-json`, `schema-context`, `schema-type`, `schema-faq` (JSON-LD problems), `faq-mismatch` (FAQPage schema and the visible FAQ don't ask the same questions), `image-no-alt` and `placeholder-link` (empty, `#` or example.com links).

Fix what it flags, run it again, and give the user the word count and reading time it prints. The length limits are this skill's heuristics, not Google rules. It can't tell whether the post is helpful, accurate or original; that is still your job. Thresholds and sources: [references/sources.md](references/sources.md).

## Rules

- No invented statistics, quotes or sources. Mark anything uncertain `[VERIFY]` and cite real sources.
- No AI filler phrases ("In today's digital landscape", "delve", "it's important to note").
- Write in the brand's voice. Ask for samples.
- Output Markdown, ready for the user's CMS (WordPress, Ghost, Webflow, MDX).
