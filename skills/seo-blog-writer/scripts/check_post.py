#!/usr/bin/env python3
"""Check an SEO blog post draft in Markdown: headings, meta title and description, keyword
placement, JSON-LD schema, FAQ schema against the visible FAQ, image alt text and placeholder links.

    python3 check_post.py post.md
    python3 check_post.py post.md --keyword "best running shoes"
    cat post.md | python3 check_post.py - --json

It finds the meta title and description in YAML front matter (meta_title, seo_title or title;
meta_description or description) or in labelled lines such as "Meta title: ..." or
"**Meta description:** ...". JSON-LD is read from <script type="application/ld+json"> blocks,
```json-ld fences, and ```json fences that contain "@context" or "@type". Text inside code
fences is not checked as prose.

Findings:
  h1-count                 not exactly one H1 ("# ...") in the post
  heading-skip             a heading jumps more than one level down, such as H2 to H4
  meta-title-missing       no meta title found
  meta-title-long          meta title over 60 characters (heuristic, this skill's brief)
  meta-description-missing no meta description found
  meta-description-long    meta description over 155 characters (heuristic, this skill's brief)
  keyword-missing          (--keyword) the keyword is not in the meta title, H1, first 100 words
                           or meta description
  schema-invalid-json      a JSON-LD block does not parse as JSON
  schema-context           a JSON-LD object has no @context with schema.org
  schema-type              a JSON-LD object has no @type
  schema-faq               an FAQPage without mainEntity Questions that have a name and an
                           acceptedAnswer Answer with text
  faq-mismatch             a question in the FAQPage schema that is not in the visible FAQ
                           section, or the other way round
  image-no-alt             an image with empty alt text
  placeholder-link         a link with no text, or to "", "#", example.com or a placeholder URL

The output also gives the word count and reading time at 238 words per minute (heuristic: an
average silent reading pace for non-fiction). Google publishes no fixed character limit for
titles or descriptions: it truncates by pixel width and may rewrite both. The 60 and 155
character limits are this skill's brief, not a Google rule.

Cannot see: whether the content is helpful, accurate or original; search intent; keyword
stuffing; how Google will render the snippet; whether linked pages exist; whether images are
compressed; whether the site is eligible for FAQ rich results. That is the agent's job.

Exit code: 0, or 2 if the input is empty. Python 3.9+, stdlib only.
"""
import argparse
import json
import re
import sys

TITLE_MAX = 60
DESCRIPTION_MAX = 155
INTRO_WORDS = 100
READING_WPM = 238

WORD = re.compile(r"[A-Za-z0-9]+(?:['’][A-Za-z]+)?")
HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
FENCE = re.compile(r"^\s*(`{3,}|~{3,})\s*([\w+-]*)")
LABEL = re.compile(r"^\s*(?:[-*]\s+)?[*_]*(meta title|seo title|title tag|meta description)[*_]*\s*:[*_]*\s*(.*)$", re.I)
SCRIPT_LD = re.compile(r"<script[^>]*type=[\"']application/ld\+json[\"'][^>]*>(.*?)</script>", re.I | re.S)
IMAGE = re.compile(r"!\[([^\]]*)\]\(([^)]*)\)")
IMG_TAG = re.compile(r"<img\b[^>]*>", re.I)
LINK = re.compile(r"(?<!!)\[([^\]]*)\]\(([^)]*)\)")
PLACEHOLDER_URL = re.compile(r"^(#|url|link|todo|tbd|xxx|https?://(www\.)?example\.(com|org|net)\b.*|"
                             r"(www\.)?example\.(com|org|net)\b.*)$", re.I)
FAQ_HEADING = re.compile(r"\b(faqs?|frequently asked questions)\b", re.I)
TITLE_KEYS = ("meta_title", "seo_title", "title")
DESCRIPTION_KEYS = ("meta_description", "description")


def norm(s):
    s = re.sub(r"^\s*(q|question)\s*[:.]\s*", "", s.strip().lower())
    return " ".join(re.sub(r"[^a-z0-9]+", " ", s).split())


def clean(s):
    return s.strip().strip("*_`").strip().strip("\"'“”").strip()


def parse(text):
    """Split the post into front matter, meta fields, headings, prose lines and JSON-LD blocks."""
    lines = text.splitlines()
    front = {}
    if lines and lines[0].strip() == "---":
        for i in range(1, len(lines)):
            if lines[i].strip() in ("---", "..."):
                for l in lines[1:i]:
                    m = re.match(r"^([A-Za-z_][\w-]*)\s*:\s*(.*)$", l)
                    if m:
                        front[m.group(1).lower().replace("-", "_")] = clean(m.group(2))
                lines = [""] * (i + 1) + lines[i + 1:]
                break
    # script blocks are blanked out, keeping line numbers
    body = "\n".join(lines)
    blocks = [(m.group(1), body.count("\n", 0, m.start()) + 1) for m in SCRIPT_LD.finditer(body)]
    body = SCRIPT_LD.sub(lambda m: "\n" * m.group(0).count("\n"), body)

    meta, headings, prose = {}, [], []
    fence, lang, buf, start = None, "", [], 0
    for n, line in enumerate(body.splitlines(), 1):
        m = FENCE.match(line)
        if fence:
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence) and not m.group(2):
                content = "\n".join(buf)
                if lang in ("json-ld", "jsonld", "ld+json") or (lang == "json" and re.search(r'"@(context|type)"', content)):
                    blocks.append((content, start))
                fence = None
            else:
                buf.append(line)
            continue
        if m:
            fence, lang, buf, start = m.group(1), m.group(2).lower(), [], n + 1
            continue
        lm = LABEL.match(line)
        if lm:
            key = "description" if "description" in lm.group(1).lower() else "title"
            meta.setdefault(key, clean(lm.group(2)))
            continue
        hm = HEADING.match(line)
        if hm:
            headings.append((len(hm.group(1)), hm.group(2).strip(), n))
        prose.append((n, line))

    title = meta.get("title") or next((front[k] for k in TITLE_KEYS if front.get(k)), None)
    desc = meta.get("description") or next((front[k] for k in DESCRIPTION_KEYS if front.get(k)), None)
    return {"title": title, "description": desc, "headings": headings, "prose": prose, "jsonld": blocks}


def words_of(line):
    line = IMAGE.sub(" ", line)
    line = LINK.sub(lambda m: " " + m.group(1) + " ", line)
    line = re.sub(r"<[^>]+>|https?://\S+", " ", line)
    return WORD.findall(line)


def visible_faq(headings, prose):
    """Questions in the first FAQ section: deeper headings, bold lines or "Q:" lines."""
    sec = next((h for h in headings if FAQ_HEADING.search(h[1])), None)
    if not sec:
        return None
    level, _, line_no = sec
    end = next((n for lv, _, n in headings if n > line_no and lv <= level), float("inf"))
    qs = []
    for n, line in prose:
        if not line_no < n < end:
            continue
        hm = HEADING.match(line)
        s = line.strip()
        if hm:
            qs.append(hm.group(2).strip())
        elif re.fullmatch(r"(\*\*|__)(.+?)\1:?", s) or re.match(r"^(\*\*|__)?(q|question)\s*[:.]", s, re.I):
            qs.append(clean(re.sub(r"^(\*\*|__)?(q|question)\s*[:.]\s*", "", s, flags=re.I)))
    return qs


def types_of(obj):
    t = obj.get("@type")
    return t if isinstance(t, list) else [t] if t else []


def check_schema(blocks, findings):
    """Validate JSON-LD blocks; return the FAQPage question names, or None if there is no FAQPage."""
    faq = None
    for raw, line in blocks:
        try:
            data = json.loads(raw)
        except ValueError as e:
            findings.append({"kind": "schema-invalid-json", "line": line, "error": str(e),
                             "fix": "fix the JSON syntax (quotes, commas, brackets)"})
            continue
        tops = data if isinstance(data, list) else [data]
        for top in tops:
            if not isinstance(top, dict):
                continue
            if "schema.org" not in json.dumps(top.get("@context", "")):
                findings.append({"kind": "schema-context", "line": line,
                                 "fix": 'add "@context": "https://schema.org"'})
            nodes = top["@graph"] if isinstance(top.get("@graph"), list) else [top]
            for obj in (o for o in nodes if isinstance(o, dict)):
                if not types_of(obj):
                    findings.append({"kind": "schema-type", "line": line,
                                     "fix": 'add "@type", such as "FAQPage" or "Article"'})
                if "FAQPage" not in types_of(obj):
                    continue
                faq = faq or []
                items = obj.get("mainEntity")
                items = items if isinstance(items, list) else [items] if items else []
                if not items:
                    findings.append({"kind": "schema-faq", "line": line, "text": "FAQPage has no mainEntity",
                                     "fix": "add a mainEntity list of Question objects"})
                for q in items:
                    ok = isinstance(q, dict) and "Question" in types_of(q) and q.get("name")
                    a = q.get("acceptedAnswer") if isinstance(q, dict) else None
                    a = a[0] if isinstance(a, list) and a else a
                    if not ok or not (isinstance(a, dict) and "Answer" in types_of(a) and a.get("text")):
                        findings.append({"kind": "schema-faq", "line": line,
                                         "text": str(q.get("name") if isinstance(q, dict) else q)[:120],
                                         "fix": 'each item needs "@type": "Question", a "name", and an '
                                                '"acceptedAnswer" of "@type": "Answer" with "text"'})
                    if isinstance(q, dict) and q.get("name"):
                        faq.append(str(q["name"]))
    return faq


def analyse(text, keyword=None):
    if not text.strip():
        return {"words": 0, "reading_minutes": 0, "findings": [], "error": "input is empty"}
    p = parse(text)
    findings = []

    h1s = [h for h in p["headings"] if h[0] == 1]
    if len(h1s) != 1:
        findings.append({"kind": "h1-count", "count": len(h1s),
                         "fix": "use exactly one H1 (the on-page title); make the others H2"})
    prev = None
    for level, txt, n in p["headings"]:
        if prev and level > prev + 1:
            findings.append({"kind": "heading-skip", "text": "H%d to H%d: %s" % (prev, level, txt[:100]), "line": n,
                             "fix": "use H%d here, or add the missing level above it" % (prev + 1)})
        prev = level

    for key, label, limit in (("title", "meta-title", TITLE_MAX), ("description", "meta-description", DESCRIPTION_MAX)):
        val = p[key]
        if not val:
            findings.append({"kind": label + "-missing",
                             "fix": 'add a "%s:" line or front matter field' % label.replace("-", " ").capitalize()})
        elif len(val) > limit:
            findings.append({"kind": label + "-long", "chars": len(val), "limit": limit, "text": val,
                             "fix": "shorten to %d characters or fewer, keyword early" % limit})

    body_words, intro = 0, []
    for n, line in p["prose"]:
        w = words_of(HEADING.sub(r"\2", line))
        body_words += len(w)
        if not HEADING.match(line) and len(intro) < INTRO_WORDS:
            intro.extend(w)

    if keyword:
        kw = norm(keyword)
        places = {"meta title": p["title"], "H1": h1s[0][1] if h1s else "",
                  "first %d words" % INTRO_WORDS: " ".join(intro[:INTRO_WORDS]), "meta description": p["description"]}
        missing = [k for k, v in places.items() if not v or (" %s " % kw) not in " %s " % norm(v)]
        if missing:
            findings.append({"kind": "keyword-missing", "keyword": keyword, "where": missing,
                             "fix": "work the keyword in naturally; don't stuff it"})

    faq_schema = check_schema(p["jsonld"], findings)
    if faq_schema is not None:
        visible = visible_faq(p["headings"], p["prose"]) or []
        vis_n = {norm(q) for q in visible}
        sch_n = {norm(q) for q in faq_schema}
        for q in faq_schema:
            if norm(q) not in vis_n:
                findings.append({"kind": "faq-mismatch", "text": "in schema, not on the page: " + q[:100],
                                 "fix": "add it to the visible FAQ section, or remove it from the schema"})
        for q in visible:
            if norm(q) not in sch_n:
                findings.append({"kind": "faq-mismatch", "text": "on the page, not in schema: " + q[:100],
                                 "fix": "add it to the FAQPage schema with the same wording"})

    for n, line in p["prose"]:
        for m in IMAGE.finditer(line):
            if not m.group(1).strip():
                findings.append({"kind": "image-no-alt", "line": n, "text": m.group(2)[:100],
                                 "fix": "describe the image in the alt text"})
        for tag in IMG_TAG.findall(line):
            if not re.search(r"\balt\s*=\s*([\"'])\s*\S.*?\1", tag, re.I):
                findings.append({"kind": "image-no-alt", "line": n, "text": tag[:100],
                                 "fix": "add alt=\"...\" describing the image"})
        for m in LINK.finditer(line):
            url = m.group(2).strip().split(" ")[0] if m.group(2).strip() else ""
            if not m.group(1).strip() or not url or PLACEHOLDER_URL.match(url.strip("<>")):
                findings.append({"kind": "placeholder-link", "line": n, "text": m.group(0)[:100],
                                 "fix": "give the link descriptive text and a real URL, or remove it"})

    minutes = max(1, round(body_words / READING_WPM)) if body_words else 0
    return {"words": body_words, "reading_minutes": minutes, "wpm": READING_WPM,
            "meta_title": p["title"], "meta_description": p["description"], "findings": findings}


def render(r):
    t, d = r["meta_title"], r["meta_description"]
    out = ["Words: %d · reading time about %d min at %d words per minute" % (r["words"], r["reading_minutes"], r["wpm"]),
           "Meta title: %s · meta description: %s" % (
               "%d/%d chars" % (len(t), TITLE_MAX) if t else "missing",
               "%d/%d chars" % (len(d), DESCRIPTION_MAX) if d else "missing")]
    if not r["findings"]:
        out.append("No findings.")
    for f in r["findings"]:
        detail = {k: v for k, v in f.items() if k not in ("kind", "fix")}
        if "where" in detail:
            detail = '"%s" not in %s' % (detail["keyword"], ", ".join(detail["where"]))
        elif "text" in detail:
            extra = " (%d chars)" % detail["chars"] if "chars" in detail else ""
            where = "line %d: " % detail["line"] if "line" in detail else ""
            detail = '%s"%s"%s' % (where, detail["text"], extra)
        else:
            detail = ", ".join("%s %s" % (k, v) for k, v in detail.items()) or "not found"
        out.append("- %s: %s. Fix: %s" % (f["kind"], detail, f["fix"]))
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Check an SEO blog post draft in Markdown.")
    ap.add_argument("path", nargs="?", default="-", help="post file, or - for stdin")
    ap.add_argument("--keyword", help="primary keyword to look for in title, H1, intro and meta description")
    ap.add_argument("--json", action="store_true", help="print findings as JSON")
    a = ap.parse_args(argv)
    text = sys.stdin.read() if a.path == "-" else open(a.path, encoding="utf-8").read()
    r = analyse(text, a.keyword)
    if r.get("error"):
        print("check_post: " + r["error"], file=sys.stderr)
        return 2
    print(json.dumps(r, indent=2, ensure_ascii=False) if a.json else render(r))
    return 0


if __name__ == "__main__":
    sys.exit(main())
