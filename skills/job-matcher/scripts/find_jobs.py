#!/usr/bin/env python3
"""Find open jobs that fit a resume on companies' public job boards, ranked, with a gap list per job.

    python3 find_jobs.py --resume resume.txt --role "backend engineer" \\
        --companies greenhouse:stripe,lever:spotify,ashby:linear [--location Berlin] [--remote]
    python3 find_jobs.py ... --companies companies.txt --top 20 --json | --md | --csv > tracker.csv

--resume     plain text or Markdown. Convert PDF/DOCX to text first; this script will not read them.
--companies  a file (one ats:slug per line, # comments, commas allowed) or a comma list.
             ats is greenhouse, lever or ashby; slug is the board name in the company's careers URL
             (boards.greenhouse.io/<slug>, jobs.lever.co/<slug>, jobs.ashbyhq.com/<slug>).

It calls only the official, unauthenticated job-board APIs these vendors publish for showing a
company's openings: Greenhouse Job Board API, Lever Postings API and Ashby Posting API. Calls run
one at a time with a 20 s timeout and a User-Agent naming this tool. Responses are cached for 1 hour
(--cache DIR, default a folder in the system temp dir). A wrong slug (404) or a failed board is
reported on stderr and skipped. It never logs in, never touches LinkedIn, Indeed or other job
sites, and never applies to anything.

Per job: score 0-100, matched skills, missing skills (the gaps), location, remote, salary (only
when the API gives it), URL, and posted date.

Score: a heuristic, not a hiring prediction. WEIGHTS below holds the formula:
  title      share of the --role words found in the job title ("back-end" == "backend")
  skills     share of the job's vocabulary skills that the resume also has (0.5 if it names none)
  location   1 if a --location place (comma list, whole-word, case-insensitive) or --remote matches, 0.5 for a remote job when you only gave a
             --location, 1 when you gave neither
  seniority  1 at your level, minus 0.5 per level apart. Your level comes from a seniority word in
             --role, else from "N years" in the resume
Filters: jobs whose title shares no --role word are dropped. So are jobs with location fit 0. Boards
write places their own way ("San Francisco, CA" with no country), so a country alone can miss city-only
listings: list the cities too.
Skills come from VOCAB (a curated tech and soft-skill list) only. Capitalised tool names in the resume
(FastAPI, gRPC, 3-5 letter acronyms...) count as extra matches when a job mentions them, never as gaps.

Cannot see: whether a skill is required or nice-to-have (all listed skills count equally);
synonyms outside VOCAB; years per skill; visa, clearance or language requirements; boards on other
ATSs (Workday, SmartRecruiters, iCIMS...); Greenhouse salaries (its list endpoint has no pay data,
and this script does not fetch every job one by one). "Go" matches only when capitalised, so a
sentence starting with "Go" can count as the language.

Exit code: 0, or 2 on bad input or when no job could be fetched from any board.
Python 3.9+, stdlib only.
"""
import argparse
import csv
import html
import io
import json
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

UA = "job-matcher/1.0 (open-source agent skill; reads public job-board APIs)"
CACHE_TTL = 3600
TIMEOUT = 20
URLS = {
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{}/jobs?content=true",
    "lever": "https://api.lever.co/v0/postings/{}?mode=json",
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/{}?includeCompensation=true",
}
SLUG_RX = re.compile(r"^[A-Za-z0-9._-]+$")

# The whole scoring formula. Heuristic weights, sum 1.0, score = 100 * sum(weight * part).
WEIGHTS = {"title": 0.30, "skills": 0.45, "location": 0.15, "seniority": 0.10}
NO_SKILLS_IN_JOB = 0.5  # neutral, so a job that lists no skills cannot score full coverage
REMOTE_WHEN_LOCATION_GIVEN = 0.5  # remote jobs are often limited to some countries

# canonical skill -> aliases (case-insensitive unless listed in CASE_SENSITIVE)
VOCAB = {
    # languages
    "Python": ["python"], "JavaScript": ["javascript", "js", "ecmascript"], "TypeScript": ["typescript"],
    "Java": ["java"], "Kotlin": ["kotlin"], "Scala": ["scala"], "Go": ["golang", "Go"], "Rust": ["rust"],
    "C++": ["c++", "cpp"], "C#": ["c#"], "Ruby": ["ruby"], "PHP": ["php"], "Swift": ["swift"],
    "Objective-C": ["objective-c"], "Elixir": ["elixir"], "Haskell": ["haskell"], "Clojure": ["clojure"],
    "SQL": ["sql"], "Bash": ["bash", "shell scripting"], "Dart": ["dart"], "Lua": ["lua"],
    # web and frameworks
    "React": ["react", "react.js", "reactjs"], "React Native": ["react native"], "Vue": ["vue", "vue.js"],
    "Angular": ["angular"], "Svelte": ["svelte"], "Next.js": ["next.js", "nextjs"], "Node.js": ["node.js", "nodejs"],
    "Express": ["express.js", "expressjs"], "Django": ["django"], "Flask": ["flask"], "FastAPI": ["fastapi"],
    "Rails": ["Rails", "ruby on rails"], "Spring": ["spring boot", "spring framework"], ".NET": [".net", "asp.net", "dotnet"],
    "Laravel": ["laravel"], "GraphQL": ["graphql"], "REST": ["restful", "rest api", "rest apis"], "gRPC": ["grpc"],
    "HTML": ["html"], "CSS": ["css", "sass", "tailwind"], "Flutter": ["flutter"],
    # data
    "PostgreSQL": ["postgresql", "postgres"], "MySQL": ["mysql"], "MongoDB": ["mongodb", "mongo"],
    "Redis": ["redis"], "Elasticsearch": ["elasticsearch", "opensearch"], "Cassandra": ["cassandra"],
    "DynamoDB": ["dynamodb"], "Kafka": ["kafka"], "RabbitMQ": ["rabbitmq"], "Spark": ["spark", "pyspark"],
    "Airflow": ["airflow"], "dbt": ["dbt"], "Snowflake": ["snowflake"], "BigQuery": ["bigquery"],
    "Hadoop": ["hadoop"], "ETL": ["etl", "elt"], "Data modeling": ["data modeling", "data modelling"],
    "Pandas": ["pandas"], "NumPy": ["numpy"],
    # ML / AI
    "Machine learning": ["machine learning", "ml"], "Deep learning": ["deep learning"], "PyTorch": ["pytorch"],
    "TensorFlow": ["tensorflow"], "scikit-learn": ["scikit-learn", "sklearn"], "LLMs": ["llm", "llms", "large language models"],
    "NLP": ["nlp", "natural language processing"], "Computer vision": ["computer vision"],
    "Statistics": ["statistics", "statistical"], "A/B testing": ["a/b testing", "experimentation"],
    # cloud and infra
    "AWS": ["aws", "amazon web services"], "GCP": ["gcp", "google cloud"], "Azure": ["azure"],
    "Docker": ["docker", "containers"], "Kubernetes": ["kubernetes", "k8s"], "Terraform": ["terraform"],
    "Ansible": ["ansible"], "CI/CD": ["ci/cd", "continuous integration", "continuous delivery"],
    "GitHub Actions": ["github actions"], "Jenkins": ["jenkins"], "Linux": ["linux", "unix"],
    "Microservices": ["microservices", "microservice"], "Distributed systems": ["distributed systems"],
    "Observability": ["observability", "prometheus", "grafana", "datadog", "opentelemetry"],
    "Serverless": ["serverless", "lambda"], "Networking": ["networking", "tcp/ip"],
    "Security": ["security", "appsec", "oauth"], "Git": ["git"],
    # practice
    "Testing": ["unit testing", "test automation", "tdd", "integration testing"], "System design": ["system design"],
    "API design": ["api design", "apis"], "Agile": ["agile", "scrum", "kanban"], "Performance": ["performance tuning", "profiling"],
    "Product analytics": ["product analytics", "mixpanel", "amplitude"], "Figma": ["figma"],
    # soft skills
    "Leadership": ["leadership", "led a team", "team lead"], "Mentoring": ["mentoring", "mentorship", "mentor"],
    "Communication": ["communication", "written communication"], "Stakeholder management": ["stakeholder management", "stakeholders"],
    "Cross-functional collaboration": ["cross-functional"], "Ownership": ["ownership"],
    "Project management": ["project management"], "Hiring": ["interviewing candidates", "hiring engineers", "built the team"],
}
CASE_SENSITIVE = {"Go", "Rails"}  # shortcut: "Go" at a sentence start still matches; add context rules if it misfires
_EDGE_L, _EDGE_R = r"(?<![A-Za-z0-9+#.])", r"(?![A-Za-z0-9+#])"  # \b breaks on C++, C#, .NET, Node.js


def _skill_rx(aliases):
    ci = [re.escape(a) for a in aliases if a not in CASE_SENSITIVE]
    cs = [re.escape(a) + "(?!-)" for a in aliases if a in CASE_SENSITIVE]  # "Go-To-Market" is not Go
    parts = ([f"(?i:{'|'.join(ci)})"] if ci else []) + cs
    return re.compile(_EDGE_L + "(?:" + "|".join(parts) + ")" + _EDGE_R)


SKILL_RX = {name: _skill_rx(al) for name, al in VOCAB.items()}
TOOL_RX = re.compile(r"(?<![A-Za-z0-9])(?:[A-Z][a-z0-9]+[A-Z][A-Za-z0-9]*|[a-z]+[A-Z][A-Za-z0-9]*|[A-Z]{3,5}[0-9]*)(?![A-Za-z0-9])")
TOOL_IGNORE = {"CV", "USA", "US", "UK", "EU", "CEO", "CTO", "VP", "BSc", "MSc", "PhD", "BA", "MA", "MBA", "GPA", "TBD", "LLC", "INC", "IT", "HR", "PM",
               "API", "APIs", "SDK", "SaaS", "B2B", "B2C", "KPI", "KPIs", "OKR", "OKRs", "ROI", "MVP", "PDF", "FAQ"}

LEVELS = [  # (level, regex) checked in order; "mid" (2) is the default
    (6, r"\b(director|head of|vp)\b"), (5, r"\b(principal|distinguished)\b"), (4, r"\b(staff|lead)\b"),
    (3, r"\b(senior|sr\.?)\b"), (0, r"\b(intern|internship)\b"), (1, r"\b(junior|jr\.?|entry[- ]level|graduate|new grad)\b"),
]
ROLE_STOP = {"and", "or", "of", "the", "a", "an", "for", "in", "at", "to", "senior", "sr", "junior", "jr", "staff",
             "lead", "principal", "intern", "mid", "level", "ii", "iii", "i"}


def warn(msg):
    print(f"job-matcher: {msg}", file=sys.stderr)


# ---------- fetching ----------

def fetch_board(ats, slug, cache_dir):
    """Parsed JSON for one board, from cache when fresher than CACHE_TTL. None (and a warning) on failure."""
    path = os.path.join(cache_dir, f"{ats}-{slug}.json")
    if os.path.exists(path) and time.time() - os.path.getmtime(path) < CACHE_TTL:
        try:
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            pass  # unreadable cache: fetch again
    req = urllib.request.Request(URLS[ats].format(slug), headers={"User-Agent": UA, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            data = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:  # error bodies differ per vendor (Ashby's is plain text), so never parse them
        e.close()
        if e.code == 404:
            warn(f"{ats}:{slug} not found (404). Check the slug in the company's careers URL.")
        elif e.code == 429:
            warn(f"{ats}:{slug} rate limited (429). Try again later.")
        else:
            warn(f"{ats}:{slug} HTTP {e.code}, skipped.")
        return None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        warn(f"{ats}:{slug} unreachable ({getattr(e, 'reason', e)}), skipped.")
        return None
    except ValueError:
        warn(f"{ats}:{slug} did not return JSON, skipped.")
        return None
    try:
        os.makedirs(cache_dir, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f)
    except OSError as e:
        warn(f"cache not written ({e}); continuing without it")
    return data


# ---------- normalising the three API shapes ----------

def strip_html(s):
    s = html.unescape(s or "")  # Greenhouse sends entity-escaped HTML
    s = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", s)
    s = re.sub(r"<[^>]+>", " ", s)
    return re.sub(r"\s+", " ", html.unescape(s)).strip()


def _job(company, ats, title, location, remote, text, url, salary, posted):
    return {"company": company, "ats": ats, "title": (title or "").strip(), "location": location or "",
            "remote": bool(remote), "text": text, "url": url or "", "salary": salary or "", "posted": posted or ""}


def norm_greenhouse(slug, data):
    out = []
    for j in (data or {}).get("jobs", []):
        loc = (j.get("location") or {}).get("name", "")
        out.append(_job(j.get("company_name") or slug, "greenhouse", j.get("title"), loc, "remote" in loc.lower(),
                        strip_html(j.get("content")), j.get("absolute_url"), "",
                        (j.get("first_published") or j.get("updated_at") or "")[:10]))
    return out


def norm_lever(slug, data):
    out = []
    for p in data if isinstance(data, list) else []:
        cat = p.get("categories") or {}
        locs = cat.get("allLocations") or ([cat["location"]] if cat.get("location") else [])
        loc = " | ".join(locs)
        parts = [p.get("descriptionPlain") or strip_html(p.get("description"))]
        parts += [f"{li.get('text', '')}: {strip_html(li.get('content'))}" for li in p.get("lists") or []]
        parts.append(p.get("additionalPlain") or "")
        sr, salary = p.get("salaryRange") or {}, ""
        if sr.get("min") is not None and sr.get("max") is not None:
            salary = f"{sr.get('currency', '')} {sr['min']:,}-{sr['max']:,} {sr.get('interval', '')}".strip()
        posted = ""
        if isinstance(p.get("createdAt"), (int, float)):  # epoch ms; observed live, not in Lever's docs
            posted = datetime.fromtimestamp(p["createdAt"] / 1000, timezone.utc).strftime("%Y-%m-%d")
        out.append(_job(slug, "lever", p.get("text"), loc, p.get("workplaceType") == "remote" or "remote" in loc.lower(),
                        " ".join(parts), p.get("hostedUrl"), salary, posted))
    return out


def norm_ashby(slug, data):
    out = []
    for j in (data or {}).get("jobs", []):
        if j.get("isListed") is False:  # unlisted jobs are meant to be reached by direct link only
            continue
        locs = [j.get("location") or ""] + [s.get("location", "") for s in j.get("secondaryLocations") or []]
        c = j.get("compensation") or {}
        salary = ""
        if j.get("shouldDisplayCompensationOnJobPostings", True) is not False:  # respect the company's choice
            salary = c.get("scrapeableCompensationSalarySummary") or c.get("compensationTierSummary") or ""
        out.append(_job(slug, "ashby", j.get("title"), " | ".join(x for x in locs if x),
                        j.get("isRemote") or j.get("workplaceType") == "Remote",
                        j.get("descriptionPlain") or strip_html(j.get("descriptionHtml")),
                        j.get("jobUrl"), salary, (j.get("publishedAt") or "")[:10]))
    return out


NORM = {"greenhouse": norm_greenhouse, "lever": norm_lever, "ashby": norm_ashby}


# ---------- matching ----------

def vocab_skills(text):
    return {name for name, rx in SKILL_RX.items() if rx.search(text)}


def resume_profile(text):
    tools = {t for t in TOOL_RX.findall(text) if t not in TOOL_IGNORE}
    vocab = vocab_skills(text)
    lower_vocab = {v.lower() for v in vocab}
    return {"skills": vocab, "tools": {t for t in tools if t.lower() not in lower_vocab}, "level": None, "text": text}


def level_of(text):
    t = (text or "").lower()
    for lvl, rx in LEVELS:
        if re.search(rx, t):
            return lvl
    return None


def level_from_years(text):
    yrs = [int(n) for n in re.findall(r"(\d{1,2})\+?\s*(?:years|yrs)", text or "", re.I)]
    if not yrs:
        return None
    y = max(yrs)
    return 1 if y < 2 else 2 if y < 5 else 3 if y < 8 else 4


def title_words(s):
    s = re.sub(r"\b(back|front|full)[\s-]+(end|stack)\b", r"\1\2", (s or "").lower())
    return [w for w in re.findall(r"[a-z0-9+#.]+", s) if w not in ROLE_STOP]


def location_fit(job, location, remote):
    if not location and not remote:
        return 1.0
    if remote and job["remote"]:
        return 1.0
    places = [x.strip() for x in (location or "").split(",") if x.strip()]
    if any(re.search(r"(?<![A-Za-z])" + re.escape(x) + r"(?![A-Za-z])", job["location"], re.I) for x in places):
        return 1.0
    if location and not remote and job["remote"]:
        return REMOTE_WHEN_LOCATION_GIVEN
    return 0.0


def score_job(job, prof, role, location, remote, my_level):
    rw = set(title_words(role))
    tw = set(title_words(job["title"]))
    title = len(rw & tw) / len(rw) if rw else 1.0
    jskills = vocab_skills(job["title"] + " " + job["text"])
    matched = sorted(jskills & prof["skills"])
    missing = sorted(jskills - prof["skills"])
    skills = len(matched) / len(jskills) if jskills else NO_SKILLS_IN_JOB
    extra = sorted(t for t in prof["tools"] if re.search(r"(?<![A-Za-z0-9])" + re.escape(t) + r"(?![A-Za-z0-9])", job["text"]))
    loc = location_fit(job, location, remote)
    jl = level_of(job["title"])
    jl = 2 if jl is None else jl
    sen = max(0.0, 1 - 0.5 * abs(jl - my_level)) if my_level is not None else 1.0
    parts = {"title": title, "skills": skills, "location": loc, "seniority": sen}
    total = round(100 * sum(WEIGHTS[k] * v for k, v in parts.items()))
    r = {k: v for k, v in job.items() if k != "text"}
    r.update(score=total, parts={k: round(v, 2) for k, v in parts.items()}, matched=matched + extra, missing=missing)
    return r


def rank(jobs, resume_text, role, location=None, remote=False):
    prof = resume_profile(resume_text)
    my_level = level_of(role)
    if my_level is None:
        my_level = level_from_years(resume_text)
    out = []
    for j in jobs:
        r = score_job(j, prof, role, location, remote, my_level)
        if r["parts"]["title"] > 0 and r["parts"]["location"] > 0:
            out.append(r)
    out.sort(key=lambda r: (-r["score"], r["company"], r["title"]))
    return out


# ---------- input ----------

def parse_companies(arg):
    raw = arg
    if os.path.isfile(arg):
        with open(arg, encoding="utf-8") as f:
            raw = "\n".join(line.split("#", 1)[0] for line in f)
    items = [x.strip() for x in re.split(r"[,\n]", raw) if x.strip()]
    out = []
    for it in items:
        ats, _, slug = it.partition(":")
        ats, slug = ats.strip().lower(), slug.strip()
        if ats not in URLS or not SLUG_RX.match(slug):
            raise ValueError(f"bad company entry {it!r}: use ats:slug with ats one of {', '.join(URLS)}")
        out.append((ats, slug))
    if not out:
        raise ValueError("no companies given")
    return out


def read_resume(path):
    if path.lower().endswith((".pdf", ".docx", ".doc", ".odt", ".rtf")):
        raise ValueError(f"{path} is not plain text. Convert it to .txt or .md first.")
    with open(path, encoding="utf-8", errors="replace") as f:
        text = f.read()
    if len(text.strip()) < 30:
        raise ValueError(f"{path} looks empty")
    return text


# ---------- output ----------

COLS = ["rank", "score", "company", "title", "location", "remote", "salary", "posted", "url", "matched", "missing"]
TRACKER = ["status", "applied_on", "notes"]


def _row(i, r):
    return [i, r["score"], r["company"], r["title"], r["location"], "yes" if r["remote"] else "", r["salary"],
            r["posted"], r["url"], ", ".join(r["matched"]), ", ".join(r["missing"])]


def _cell(v):
    v = str(v)
    return "'" + v if v[:1] in ("=", "+", "-", "@") else v  # API text goes into a spreadsheet: block formulas


def to_csv(rows):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(COLS + TRACKER)
    for i, r in enumerate(rows, 1):
        w.writerow([_cell(v) for v in _row(i, r)] + ["", "", ""])
    return buf.getvalue()


def to_md(rows):
    out = ["| # | Score | Company | Title | Location | Salary | Posted | Matched | Gaps |", "|---:|---:|---|---|---|---|---|---|---|"]
    esc = lambda s: str(s).replace("|", "\\|")
    for i, r in enumerate(rows, 1):
        title = f"[{esc(r['title'])}]({r['url']})" if r["url"] else esc(r["title"])
        loc = esc(r["location"]) + (" (remote)" if r["remote"] and "remote" not in r["location"].lower() else "")
        out.append(f"| {i} | {r['score']} | {esc(r['company'])} | {title} | {loc} | {esc(r['salary']) or '-'} | {r['posted'] or '-'}"
                   f" | {esc(', '.join(r['matched'][:8])) or '-'} | {esc(', '.join(r['missing'][:8])) or '-'} |")
    return "\n".join(out)


def to_text(rows, n_fetched, n_boards, n_passed):
    out = [f"{n_fetched} jobs fetched from {n_boards} boards; {n_passed} passed the role/location filters; {len(rows)} shown."
           " Score is a heuristic (see --help)."]
    for i, r in enumerate(rows, 1):
        out.append(f"\n{i:>2}. [{r['score']:>3}] {r['title']} at {r['company']}")
        out.append(f"     {r['location'] or 'location n/a'}{' · remote' if r['remote'] else ''}"
                   f"{' · ' + r['salary'] if r['salary'] else ''}{' · posted ' + r['posted'] if r['posted'] else ''}")
        out.append(f"     matched: {', '.join(r['matched']) or '-'}")
        out.append(f"     gaps:    {', '.join(r['missing']) or '-'}")
        out.append(f"     {r['url']}")
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Rank open jobs from public ATS job boards against a resume.",
                                 epilog="Full notes: read the docstring at the top of this file.")
    ap.add_argument("--resume", required=True, help="resume as .txt or .md")
    ap.add_argument("--role", required=True, help='target role, e.g. "senior backend engineer"')
    ap.add_argument("--companies", required=True, help="file or comma list of ats:slug")
    ap.add_argument("--location", help='comma list of places as boards write them, e.g. "Berlin,Germany"')
    ap.add_argument("--remote", action="store_true", help="remote jobs fit")
    ap.add_argument("--top", type=int, default=10, help="how many to show (default 10)")
    ap.add_argument("--cache", default=os.path.join(tempfile.gettempdir(), "job-matcher-cache"), help="cache dir (1 hour)")
    fmt = ap.add_mutually_exclusive_group()
    fmt.add_argument("--json", action="store_true")
    fmt.add_argument("--md", action="store_true")
    fmt.add_argument("--csv", action="store_true", help="tracker CSV with status/applied_on/notes columns")
    a = ap.parse_args(argv)
    if a.top < 1:
        warn("--top must be at least 1")
        return 2
    try:
        companies = parse_companies(a.companies)
        resume = read_resume(a.resume)
    except (ValueError, OSError) as e:
        warn(str(e))
        return 2
    jobs, ok = [], 0
    for ats, slug in companies:
        data = fetch_board(ats, slug, a.cache)
        if data is not None:
            ok += 1
            jobs += NORM[ats](slug, data)
    if not jobs:
        warn("no jobs fetched from any board" + (" (boards answered but list no open jobs)" if ok else ""))
        return 2
    ranked = rank(jobs, resume, a.role, a.location, a.remote)
    rows = ranked[: a.top]
    if a.json:
        print(json.dumps({"fetched": len(jobs), "boards_ok": ok, "boards": len(companies), "passed_filters": len(ranked), "weights": WEIGHTS, "jobs": rows}, indent=2))
    elif a.md:
        print(to_md(rows))
    elif a.csv:
        sys.stdout.write(to_csv(rows))
    else:
        print(to_text(rows, len(jobs), ok, len(ranked)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
