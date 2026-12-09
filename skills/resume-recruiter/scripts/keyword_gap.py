#!/usr/bin/env python3
"""Compare a resume with one or more job postings: which posting terms the resume has, hides or lacks.

    python3 keyword_gap.py resume.md jd.txt
    python3 keyword_gap.py resume.md jd.txt --top 40 --json
    cat jd.txt | python3 keyword_gap.py resume.md -
    python3 keyword_gap.py resume.md jd.txt --min-count 2   # only terms the postings use twice or more

Terms are single words and two-word phrases from the postings. Tokens keep technical spelling:
"C++", "C#", "Node.js", ".NET", "CI/CD". "Python/Go" is split into two words; a short keep-list
("CI/CD", "UI/UX", "TCP/IP", "A/B" ...) stays whole. Words in the stopword list, generic posting words
("experience", "team", "ability", "requirements") and bare numbers are dropped. A two-word phrase
is two neighbouring kept words: it never spans punctuation, a line break or a dropped word, so
"design, and build" gives no phrase. Words are compared after folding case and a plural "s".

Each term gets a status:
  missing   not in the resume
  present   in the resume, on a bullet or sentence line
  buried    in the resume, but only on short list-like lines (a skills list, a heading): a recruiter
            skimming the experience won't see it in context

Terms are ranked by how often the postings use them. Counts are word matches, not meaning: synonyms
("k8s" and "Kubernetes") are separate terms, and a term can be present with a different meaning.
Every threshold is this script's heuristic; see references/sources.md.

Exit code: 0, or 2 if the resume or the postings have no words. Python 3.9+, stdlib only.
"""
import argparse
import json
import re
import sys
from collections import Counter

DEFAULT_TOP = 30
MIN_COUNT = 1
CONTEXT_LINE_WORDS = 8  # heuristic: a line with 8+ words is a sentence or bullet, not a list item

STOPWORDS = set("""a about above after again against all also am an and any are as at be because been before being
below between both but by can could did do does doing down during each either etc few for from further had has have
having he her here hers him his how i if in into is it its itself just let may me might more most must my no nor not
now of off on once only or other our ours out over own per same shall she should so some such than that the their
theirs them then there these they this those through to too under until up upon us very via was we were what when
where which while who whom why will with within without would you your yours yourself""".split())
# words every posting uses that say nothing about the role
POSTING_NOISE = set("""ability able about apply applicant applicants benefits best bonus candidate candidates closely
company competitive culture day degree environment equal etc excellent experience experienced familiarity familiar
great help ideal including job join knowledge like looking new opportunity plus position preferred related required
requirements responsibilities responsible role salary skills strong team teams understanding using well work working
world year years e.g i.e and/or""".split())
DROP = STOPWORDS | POSTING_NOISE

TOKEN = re.compile(r"(?<![\w.+#])\.?[A-Za-z][A-Za-z0-9]*(?:[+#]+|(?:[./][A-Za-z0-9]+)+)*")
BREAK = re.compile(r"[,;:()\[\]{}!?|\"“”•·]|\.(?=\s|$)|\s[-–—]\s|\n")


KEEP_SLASH = {"ci/cd", "ui/ux", "tcp/ip", "a/b", "i/o", "pl/sql", "b2b/b2c"}


def split_slash(tok):
    """"Python/Go" is two skills; "CI/CD" is one."""
    return [tok] if "/" not in tok or tok.lower() in KEEP_SLASH else [t for t in tok.split("/") if t]


def norm(tok):
    """Fold case and a plain plural "s", so "APIs" matches "API"."""
    t = tok.lower()
    return t[:-1] if len(t) > 3 and t.isalnum() and t.endswith("s") and not t.endswith(("ss", "us")) else t


def chunks(text):
    """Pieces of text with no punctuation or line break inside, as lists of raw tokens."""
    return [[p for t in TOKEN.findall(c) for p in split_slash(t)] for c in BREAK.split(text)]


def terms(text):
    """Counter of normalised terms (words and two-word phrases), plus the most common spelling of each."""
    counts, spell = Counter(), {}
    for toks in chunks(text):
        keep = [(norm(t), t) for t in toks]
        for i, (n, raw) in enumerate(keep):
            if n in DROP or len(n) < 2 and n not in ("c", "r"):
                continue
            counts[n] += 1
            spell.setdefault(n, Counter())[raw] += 1
            if i + 1 < len(keep):
                n2, raw2 = keep[i + 1]
                if n2 not in DROP and (len(n2) > 1 or n2 in ("c", "r")):
                    key = n + " " + n2
                    counts[key] += 1
                    spell.setdefault(key, Counter())[raw + " " + raw2] += 1
    return counts, {k: v.most_common(1)[0][0] for k, v in spell.items()}


def analyse(resume, postings, top=DEFAULT_TOP, min_count=MIN_COUNT):
    jd_counts, spell = terms(postings)
    if not jd_counts or not TOKEN.search(resume):
        return {"error": "the resume or the postings have no words"}
    in_context, anywhere = Counter(), Counter()
    for line in resume.splitlines():
        c, _ = terms(line)
        anywhere.update(c)
        if len(TOKEN.findall(line)) >= CONTEXT_LINE_WORDS:
            in_context.update(c)
    ranked = sorted((t for t, n in jd_counts.items() if n >= min_count), key=lambda t: (-jd_counts[t], t))[:top]
    rows = []
    for t in ranked:
        status = "present" if in_context[t] else "buried" if anywhere[t] else "missing"
        rows.append({"term": spell[t], "postings_count": jd_counts[t], "resume_count": anywhere[t], "status": status})
    summary = Counter(r["status"] for r in rows)
    return {"terms": rows, "missing": summary["missing"], "buried": summary["buried"], "present": summary["present"]}


def render(r):
    out = ["%d terms · %d missing · %d buried · %d present" % (
        len(r["terms"]), r["missing"], r["buried"], r["present"])]
    for status in ("missing", "buried", "present"):
        rows = [x for x in r["terms"] if x["status"] == status]
        if rows:
            out.append("\n%s (term: count in postings%s)" % (status.title(), "" if status == "missing" else " / in resume"))
            for x in rows:
                extra = "" if status == "missing" else " / %d" % x["resume_count"]
                out.append("  %s: %d%s" % (x["term"], x["postings_count"], extra))
    return "\n".join(out)


def read(path):
    if path == "-":
        return sys.stdin.read()
    with open(path, encoding="utf-8") as f:
        return f.read()


def main(argv=None):
    ap = argparse.ArgumentParser(description="Compare a resume with job postings: missing, buried and present terms.")
    ap.add_argument("resume", help="resume text or Markdown file, or - for stdin")
    ap.add_argument("postings", help="job posting text (one or more pasted together), or - for stdin")
    ap.add_argument("--top", type=int, default=DEFAULT_TOP, help="how many posting terms to rank (default 30)")
    ap.add_argument("--min-count", type=int, default=MIN_COUNT, help="skip terms the postings use fewer times")
    ap.add_argument("--json", action="store_true", help="print the result as JSON")
    a = ap.parse_args(argv)
    if a.resume == "-" and a.postings == "-":
        ap.error("only one input can be stdin")
    if a.top <= 0 or a.min_count <= 0:
        ap.error("--top and --min-count must be positive")
    r = analyse(read(a.resume), read(a.postings), a.top, a.min_count)
    if r.get("error"):
        print("keyword_gap: " + r["error"], file=sys.stderr)
        return 2
    print(json.dumps(r, indent=2, ensure_ascii=False) if a.json else render(r))
    return 0


if __name__ == "__main__":
    sys.exit(main())
