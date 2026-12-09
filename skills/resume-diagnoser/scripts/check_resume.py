#!/usr/bin/env python3
"""Check a resume's plain text for measurable ATS and screening problems: missing standard sections,
contact details, date formats, unquantified or long bullets, first-person pronouns, layout that
parses badly, and length.

    python3 check_resume.py resume.md
    python3 check_resume.py resume.txt --json
    cat resume.md | python3 check_resume.py -
    python3 check_resume.py resume.md --max-pages 1 --max-bullet-words 25

Input is text or Markdown, such as the text copied out of a PDF or DOCX. A heading is a Markdown
"#" or "##" line, a short line in capitals with no comma or digit, or a short line ending in ":".
"###" lines are treated as job or project lines, not sections.

Findings:
  missing-section      no Experience, Education or Skills heading under a name an ATS will recognise
  nonstandard-heading  a heading that is not a common section name ("My Journey", "Toolbox")
  no-email / no-phone  no email address or phone number anywhere (the values are never printed)
  mixed-date-formats   more than one date style, e.g. "Jan 2021" and "03/2022"
  unclear-date         a season or a 2-digit year ("Summer 2019", "'19") instead of a month and year
  date-order           a range whose end is before its start
  few-numbers          under 50% of bullets contain a digit (needs 3 or more bullets)
  long-bullet          a bullet over 30 words
  first-person         "I", "me", "my", "mine" or "myself" ("I" only as a capital word, so "CI" and "i.e." don't count)
  table                a Markdown or HTML table
  columns              3 or more lines with a run of 4+ spaces or a tab between text: a column layout
  image                a Markdown or HTML image
  symbols              icon or emoji characters, which many parsers drop or garble
  too-long             estimated over 2 pages at 500 words per page

Every threshold is this script's heuristic, not a rule of any ATS product; see references/sources.md.
It cannot see headers, footers, text boxes, fonts or the file type, and it cannot judge whether a
line is any good: that is the agent's job.

Exit code: 0, or 2 if there is no text to check. Python 3.9+, stdlib only.
"""
import argparse
import json
import re
import sys
import unicodedata

WORDS_PER_PAGE = 500  # heuristic: a dense one-page resume holds roughly 400-600 words
MAX_PAGES = 2
MAX_BULLET_WORDS = 30
MIN_NUMBER_SHARE = 0.5
MIN_BULLETS_FOR_SHARE = 3
COLUMN_LINES = 3
HEADING_MAX_WORDS = 5

SECTIONS = {
    "experience": ["experience", "work experience", "professional experience", "employment",
                   "employment history", "work history", "career history", "relevant experience"],
    "education": ["education", "education and training", "academic background", "qualifications"],
    "skills": ["skills", "technical skills", "core skills", "key skills", "core competencies",
               "competencies", "technologies", "tools and technologies", "skills and tools"],
}
OPTIONAL = ["summary", "professional summary", "profile", "objective", "about", "projects",
            "personal projects", "certifications", "certificates", "licenses and certifications",
            "awards", "honors", "honours", "publications", "volunteering", "volunteer experience",
            "languages", "interests", "contact", "references", "leadership", "achievements", "courses",
            "training", "patents", "open source", "activities"]
KNOWN = {n for names in SECTIONS.values() for n in names} | set(OPTIONAL)

EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
PHONE = re.compile(r"(?<![\w/])\+?\d[\d ().-]{7,}\d(?![\w/])")
WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9+#.'’/-]*")
BULLET_MARKS = "-*•·▪◦–●○■□➢➤►✓✔"
BULLET = re.compile(r"^\s*(?:[%s]|\d{1,2}[.)])\s+(.*)" % re.escape(BULLET_MARKS))
PRONOUN = re.compile(r"\bI\b|\b[Mm](?:e|y|ine|yself)\b")  # not "ME" (a state code) or "i.e."
NOT_ICONS = set(BULLET_MARKS) | set("®™©°")
MONTHS = "jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec"
MONTH_NUM = {m: i + 1 for i, m in enumerate(MONTHS.replace("|sept", "").split("|"))}
MONTH_NUM["sept"] = 9
# one date: "Jan 2021", "January 2021", "01/2021", "2021-01", "2021"
DATE = re.compile(r"(?i)\b(?:(?P<mon>%s)[a-z]*\.?\s+(?P<y1>(?:19|20)\d\d)|(?P<m2>0?[1-9]|1[0-2])/(?P<y2>(?:19|20)\d\d)"
                  r"|(?P<y3>(?:19|20)\d\d)-(?P<m3>0[1-9]|1[0-2])\b|(?P<y4>(?:19|20)\d\d))\b" % MONTHS)
_ONE = re.sub(r"\?P<\w+>", "?:", DATE.pattern[4:])  # DATE without "(?i)" and group names, to use twice
RANGE = re.compile(r"(?i)(?P<a>%s)\s*(?:-|–|—|to|until)\s*(?P<b>%s|present|current|now|today)\b" % (_ONE, _ONE))
UNCLEAR = re.compile(r"(?i)\b(spring|summer|fall|autumn|winter)\s+(?:19|20)\d\d\b|['’]\d\d\b")
TABLE_ROW = re.compile(r"^\s*\|.*\|\s*$")
COLUMN_GAP = re.compile(r"\S(?: {4,}|\t+)\S")
IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)|<img\b", re.I)


def date_style(m):
    """(style, (year, month)) for one DATE match; month is 0 for a year alone."""
    if m.group("mon"):
        word = re.match(r"[A-Za-z]+", m.group(0)).group(0).lower()
        style = "may" if word == "may" else "month-name" if len(word) == 3 or word == "sept" else "full-month-name"
        return style, (int(m.group("y1")), MONTH_NUM[m.group("mon").lower()])
    if m.group("m2"):
        return "MM/YYYY", (int(m.group("y2")), int(m.group("m2")))
    if m.group("y3"):
        return "YYYY-MM", (int(m.group("y3")), int(m.group("m3")))
    return "year-only", (int(m.group("y4")), 0)


def heading_name(line):
    """The normalised heading text if this line looks like a section heading, else None."""
    s = line.strip()
    if s.startswith("###"):
        return None  # a job or project line under a section, not a section
    md = s.startswith("#")
    s = s.lstrip("#").strip().strip("*_").strip().rstrip(":").strip()
    if not s or len(s.split()) > HEADING_MAX_WORDS or BULLET.match(line) or EMAIL.search(s):
        return None
    letters = [c for c in s if c.isalpha()]
    caps = len(letters) >= 3 and all(c.isupper() for c in letters) and not re.search(r"[,\d|]", s)
    colon = line.strip().endswith(":") and not re.search(r"[.,;]", s)
    if md or caps or colon:
        return re.sub(r"\s+", " ", re.sub(r"[^a-z ]", " ", s.lower().replace("&", "and"))).strip()
    return None


def analyse(text, max_pages=MAX_PAGES, max_bullet_words=MAX_BULLET_WORDS):
    lines = text.splitlines()
    words = len(WORD.findall(text))
    if not words:
        return {"words": 0, "findings": [], "error": "no text found"}
    findings = []

    headings = [h for h in (heading_name(l) for l in lines) if h]
    for section, names in SECTIONS.items():
        if not any(h in names for h in headings):
            findings.append({"kind": "missing-section", "section": section,
                             "fix": "add a heading named \"%s\"" % names[0].title()})
    for n, h in enumerate(headings):
        if h not in KNOWN and n > 0:  # the first heading is usually the candidate's name
            findings.append({"kind": "nonstandard-heading", "text": h,
                             "fix": "rename it to a standard section name, e.g. Experience, Skills, Projects"})

    phones = [m.group(0) for m in PHONE.finditer(EMAIL.sub(" ", text))]
    # 10-15 digits, and not a date range such as "2019-01 - 2021-03"
    phone = any(10 <= sum(c.isdigit() for c in p) <= 15 and not RANGE.search(p) for p in phones)
    contact = {"email": bool(EMAIL.search(text)), "phone": phone}
    if not contact["email"]:
        findings.append({"kind": "no-email", "fix": "put an email address in the body text near the top, not in a header"})
    if not contact["phone"]:
        findings.append({"kind": "no-phone", "fix": "add a phone number near the top, unless the user chose to leave it out"})

    styles = {}
    for m in DATE.finditer(text):
        st, _ = date_style(m)
        if st not in ("year-only", "may"):  # "May" reads the same in both month styles
            styles[st] = styles.get(st, 0) + 1
    if len(styles) > 1:
        findings.append({"kind": "mixed-date-formats", "styles": styles,
                         "fix": "use one style everywhere, e.g. \"Jan 2021 - Mar 2023\""})
    for m in UNCLEAR.finditer(text):
        findings.append({"kind": "unclear-date", "text": m.group(0),
                         "fix": "use a month and a 4-digit year"})
    for m in RANGE.finditer(text):
        b_m = DATE.match(m.group("b"))
        if not b_m:
            continue  # "Present"
        a, b = date_style(DATE.match(m.group("a")))[1], date_style(b_m)[1]
        if (b < a) if a[1] and b[1] else (b[0] < a[0]):  # compare months only when both have one
            findings.append({"kind": "date-order", "text": m.group(0), "fix": "check the dates: the end is before the start"})

    bullets = [(i + 1, BULLET.match(l).group(1)) for i, l in enumerate(lines) if BULLET.match(l)]
    with_num = sum(1 for _, b in bullets if re.search(r"\d", b))
    share = round(with_num / len(bullets), 2) if bullets else None
    if len(bullets) >= MIN_BULLETS_FOR_SHARE and share < MIN_NUMBER_SHARE:
        findings.append({"kind": "few-numbers", "share": share, "bullets": len(bullets),
                         "fix": "add a measured result (number, %, money, scale) to more bullets"})
    for n, b in bullets:
        c = len(WORD.findall(b))
        if c > max_bullet_words:
            findings.append({"kind": "long-bullet", "line": n, "words": c, "text": b[:100],
                             "fix": "cut to one or two lines: result, measure, action"})

    pron = [(i + 1, m.group(0)) for i, l in enumerate(lines) for m in PRONOUN.finditer(l)]
    if pron:
        findings.append({"kind": "first-person", "count": len(pron), "lines": sorted({n for n, _ in pron})[:10],
                         "fix": "drop the pronoun and start with the verb: \"Led ...\", not \"I led ...\""})

    if sum(1 for l in lines if TABLE_ROW.match(l)) >= 2 or re.search(r"<table\b", text, re.I):
        findings.append({"kind": "table", "fix": "replace the table with plain lines; many parsers read cells out of order"})
    body = [BULLET.match(l).group(1) if BULLET.match(l) else l.strip() for l in lines]
    col = [i + 1 for i, l in enumerate(body) if COLUMN_GAP.search(l) and not TABLE_ROW.match(lines[i])]
    if len(col) >= COLUMN_LINES:
        findings.append({"kind": "columns", "lines": col[:10],
                         "fix": "use a single column; side-by-side text is often read across both columns"})
    if IMAGE.search(text):
        findings.append({"kind": "image", "fix": "remove images and skill graphics; parsers cannot read them"})
    sym = sorted({c for c in text if unicodedata.category(c) == "So" and c not in NOT_ICONS})
    if sym:
        findings.append({"kind": "symbols", "chars": "".join(sym[:20]),
                         "fix": "replace icons with words (\"Email:\", \"Phone:\")"})

    pages = round(words / WORDS_PER_PAGE, 1)
    if pages > max_pages:
        findings.append({"kind": "too-long", "pages": pages, "limit": max_pages,
                         "fix": "cut to %d pages: drop old or unrelated roles first" % max_pages})

    return {"words": words, "pages": pages, "bullets": len(bullets), "bullets_with_numbers": share,
            "headings": headings, "contact": contact, "findings": findings}


def render(r):
    share = "n/a" if r["bullets_with_numbers"] is None else "%d%%" % round(r["bullets_with_numbers"] * 100)
    out = ["Words: %d · about %.1f pages at %d words per page · %d bullets, %s with a number" % (
        r["words"], r["pages"], WORDS_PER_PAGE, r["bullets"], share),
        "Contact: email %s, phone %s" % tuple("found" if r["contact"][k] else "missing" for k in ("email", "phone"))]
    if not r["findings"]:
        out.append("No findings.")
    for f in r["findings"]:
        detail = ", ".join("%s %s" % (k, v) for k, v in f.items() if k not in ("kind", "fix"))
        out.append("- %s%s. Fix: %s" % (f["kind"], ": " + detail if detail else "", f["fix"]))
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Check a resume's text for ATS and screening problems.")
    ap.add_argument("path", nargs="?", default="-", help="resume text or Markdown file, or - for stdin")
    ap.add_argument("--max-pages", type=float, default=MAX_PAGES, help="page limit (default 2)")
    ap.add_argument("--max-bullet-words", type=int, default=MAX_BULLET_WORDS, help="bullet word limit (default 30)")
    ap.add_argument("--json", action="store_true", help="print the result as JSON")
    a = ap.parse_args(argv)
    if a.max_pages <= 0 or a.max_bullet_words <= 0:
        ap.error("limits must be positive")
    if a.path == "-":
        text = sys.stdin.read()
    else:
        with open(a.path, encoding="utf-8") as f:
            text = f.read()
    r = analyse(text, a.max_pages, a.max_bullet_words)
    if r.get("error"):
        print("check_resume: " + r["error"], file=sys.stderr)
        return 2
    print(json.dumps(r, indent=2, ensure_ascii=False) if a.json else render(r))
    return 0


if __name__ == "__main__":
    sys.exit(main())
