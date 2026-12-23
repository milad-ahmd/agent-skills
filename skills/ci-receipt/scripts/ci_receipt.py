#!/usr/bin/env python3
"""Print a repo's GitHub Actions bill as a shop receipt: billable minutes and list-price dollars per
workflow and runner, wasted minutes (cancelled, re-run, duplicate push+PR, superseded), the slowest and
flakiest jobs, queue time, and the cheapest fixes with minutes saved. Stdlib only, read-only.

Usage: python3 ci_receipt.py [--repo owner/name] [--days 30] [--limit N] [--from-json FILE]
                             [--save-json FILE] [--rate SKU=USD ...] [--json | --md]
                             [--svg card.svg [--square] [--theme dark|light] [--no-credit]]
  --repo R        owner/name (default: the repo `gh repo view` finds in the current directory)
  --days N        runs created in the last N days (default 30)
  --limit N       fetch at most N workflow runs, newest first (default 100). Each run costs one more
                  API call for its jobs (about 2-3 seconds), so a busy repo is sampled: the receipt
                  prints the window it actually covers
  --from-json F   read runs from a file saved by --save-json instead of calling GitHub
  --save-json F   also save the fetched runs (only the fields used: no logins, no emails)
  --rate SKU=USD  override a per-minute rate, e.g. --rate macos=0.08 --rate unknown=0.006 (repeatable)
  --json / --md   every number as JSON, or a short markdown summary, on stdout
  --svg FILE      a receipt-shaped card (--square: on a 1080x1080 canvas)

Data comes from `gh api -i` (REST): /actions/runs?created=>=DATE, then /runs/{id}/jobs?filter=all,
which lists the jobs of every attempt. Fetching stops early, keeping what it has, when fewer than
100 requests remain in the rate-limit hour.

Exit codes: 0 receipt written
            1 gh missing or failed, bad input file, bad --rate, or an output file could not be written
            2 no completed runs in the period
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import re
import subprocess
import sys
from collections import Counter, defaultdict
from xml.sax.saxutils import escape

# USD per minute, list price. Source: https://docs.github.com/en/billing/reference/actions-runner-pricing
# (read 23 December 2026). "GitHub rounds the minutes and partial minutes each job uses up to the
# nearest whole minute." Override any key with --rate KEY=USD.
RATES_AS_OF = "2026-12-23"
RATES = {
    "linux_slim": 0.002, "linux": 0.006, "linux_arm": 0.005,
    "windows": 0.010, "windows_arm": 0.010, "macos": 0.062,
    # larger runners
    "linux_4_core": 0.012, "linux_8_core": 0.022, "linux_16_core": 0.042, "linux_32_core": 0.082,
    "linux_64_core": 0.162, "linux_96_core": 0.252,
    "windows_4_core": 0.022, "windows_8_core": 0.042, "windows_16_core": 0.082, "windows_32_core": 0.162,
    "windows_64_core": 0.322, "windows_96_core": 0.552,
    "macos_l": 0.077, "macos_xl": 0.102,
    "self_hosted": 0.0,   # self-hosted runners are not billed by GitHub
    "unknown": 0.0,       # custom labels we cannot map; priced at 0 unless --rate unknown=X
}
STANDARD = {"linux_slim", "linux", "linux_arm", "windows", "windows_arm", "macos"}  # free on public repos
LABEL_NAMES = {"linux_slim": "Linux 1-core", "linux": "Linux 2-core", "linux_arm": "Linux arm64",
               "windows": "Windows 2-core", "windows_arm": "Windows arm64", "macos": "macOS",
               "macos_l": "macOS 12-core", "macos_xl": "macOS M2 Pro", "self_hosted": "self-hosted",
               "unknown": "unknown label"}
PER_PAGE = 100
MIN_REMAINING = 100
WASTE_ORDER = ("rerun", "cancelled", "duplicate", "superseded")  # each minute lands in one bucket
WIDTH = 48
CREDIT = "github.com/milad-ahmd/agent-skills"


# ---------------------------------------------------------------- fetching

class GhError(Exception):
    pass


def gh(*args):
    try:
        r = subprocess.run(["gh", *args], capture_output=True, text=True, encoding="utf-8", errors="replace")
    except OSError:
        raise GhError("gh not found: install GitHub CLI (https://cli.github.com) and run `gh auth login`")
    if r.returncode:
        msg = (r.stderr or r.stdout).strip().splitlines()
        raise GhError("gh %s failed: %s" % (" ".join(args[:2]), msg[-1] if msg else "exit %d" % r.returncode))
    return r.stdout


def api(path):
    """`gh api -i PATH` -> (json body, remaining requests or None)."""
    out = gh("api", "-i", path)
    head, sep, body = out.replace("\r\n", "\n").partition("\n\n")
    if not sep:
        head, body = "", out
    remaining = None
    for line in head.splitlines():
        k, _, v = line.partition(":")
        if k.strip().lower() == "x-ratelimit-remaining" and v.strip().isdigit():
            remaining = int(v.strip())
    try:
        return json.loads(body), remaining
    except ValueError:
        raise GhError("gh api %s returned something that is not JSON" % path)


def default_repo():
    return gh("repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner").strip()


def slim_job(j):
    return {k: j.get(k) for k in ("id", "name", "run_attempt", "status", "conclusion", "created_at",
                                  "started_at", "completed_at", "labels", "runner_name")} | {
        "steps": [{k: s.get(k) for k in ("name", "conclusion", "started_at", "completed_at")}
                  for s in j.get("steps") or []]}


def slim_run(r):
    msg = ((r.get("head_commit") or {}).get("message") or "").split("\n")[0][:120]
    return {k: r.get(k) for k in ("id", "name", "workflow_id", "path", "event", "status", "conclusion",
                                  "head_sha", "head_branch", "run_attempt", "created_at", "updated_at",
                                  "run_started_at")} | {
        "head_repo": (r.get("head_repository") or {}).get("id"), "commit_title": msg, "jobs": []}


def fetch(repo, since, limit, log=None):
    """Newest-first completed-or-not runs created on or after `since`, each with every attempt's jobs."""
    log = log or sys.stderr
    meta = {"api_calls": 0, "total_count": None, "stopped": None}

    def call(path):
        data, rem = api(path)
        meta["api_calls"] += 1
        meta["remaining"] = rem
        return data, rem

    info, rem = call("repos/%s" % repo)
    doc = {"repo": repo, "private": bool(info.get("private")), "default_branch": info.get("default_branch"),
           "since": since.isoformat(), "fetched_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
           "rates_as_of": RATES_AS_OF, "runs": []}
    runs, page = [], 1
    try:
        while len(runs) < limit:
            if rem is not None and rem < MIN_REMAINING:
                meta["stopped"] = "rate limit: %d requests left" % rem
                break
            data, rem = call("repos/%s/actions/runs?created=%%3E%%3D%s&per_page=%d&page=%d"
                             % (repo, since.isoformat(), PER_PAGE, page))
            meta["total_count"] = data.get("total_count")
            batch = data.get("workflow_runs") or []
            runs += batch[:limit - len(runs)]
            if len(batch) < PER_PAGE:
                break
            page += 1
        for r in runs:
            if rem is not None and rem < MIN_REMAINING:
                meta["stopped"] = "rate limit: %d requests left after %d runs" % (rem, len(doc["runs"]))
                break
            run, jpage = slim_run(r), 1
            while True:
                data, rem = call("repos/%s/actions/runs/%s/jobs?filter=all&per_page=%d&page=%d"
                                 % (repo, r["id"], PER_PAGE, jpage))
                jobs = data.get("jobs") or []
                run["jobs"] += [slim_job(j) for j in jobs]
                if len(jobs) < PER_PAGE:
                    break
                jpage += 1
            doc["runs"].append(run)
            if len(doc["runs"]) % 25 == 0:
                print("ci_receipt: %d/%d runs fetched" % (len(doc["runs"]), len(runs)), file=log)
    except GhError as e:
        if not doc["runs"]:
            raise
        meta["stopped"] = "fetch failed after %d runs (%s)" % (len(doc["runs"]), e)  # keep what we have
    if meta["stopped"]:
        print("ci_receipt: stopping early, " + meta["stopped"], file=log)
    elif (meta["total_count"] or 0) > len(doc["runs"]):
        meta["stopped"] = "fetched the newest %d of %d runs" % (len(doc["runs"]), meta["total_count"])
    doc["fetch"] = meta
    return doc


# ---------------------------------------------------------------- billing

def ts(s):
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00")) if s else None


def sku(labels):
    """Map a job's runs-on labels to a RATES key."""
    ls = [str(x).lower() for x in labels or []]
    if "self-hosted" in ls:
        return "self_hosted"
    for l in ls:
        m = re.search(r"(linux|ubuntu|windows)\D*?(\d+)[-_ ]?cores?\b", l)
        if m:
            key = "%s_%s_core" % ("windows" if m.group(1) == "windows" else "linux", m.group(2))
            if key in RATES:
                return key
        if l == "ubuntu-slim":
            return "linux_slim"
        if re.fullmatch(r"ubuntu-(latest|\d\d\.\d\d)-arm", l):
            return "linux_arm"
        if re.fullmatch(r"ubuntu-(latest|\d\d\.\d\d)", l):
            return "linux"
        if re.fullmatch(r"windows-\d+-arm", l):
            return "windows_arm"
        if re.fullmatch(r"windows-(latest|\d{4})", l):
            return "windows"
        if re.fullmatch(r"macos-(latest|\d+)-xlarge", l):
            return "macos_xl"
        if re.fullmatch(r"macos-(latest|\d+)-large", l):
            return "macos_l"
        if re.fullmatch(r"macos-(latest|\d+)(-intel)?", l):
            return "macos"
    return "unknown"


def billable_minutes(job):
    """Per-job, rounded up to the next whole minute. Skipped, never-started or unfinished jobs bill 0."""
    s, c = ts(job.get("started_at")), ts(job.get("completed_at"))
    if job.get("conclusion") == "skipped" or not job.get("runner_name") or not s or not c or c <= s:
        return 0
    return math.ceil((c - s).total_seconds() / 60.0)


def pctile(xs, p):
    """Nearest-rank percentile."""
    xs = sorted(xs)
    return xs[max(0, math.ceil(p / 100.0 * len(xs)) - 1)] if xs else None


def r2(x):
    return round(x, 2) if x is not None else None


def base_name(name):
    return re.sub(r"\s*\(.*\)\s*$", "", name or "")


INSTALL = re.compile(r"\b(install|dependencies|deps|npm ci|yarn|pnpm|pip|poetry|bundle|restore|cargo fetch|go mod)\b", re.I)


def compute(doc, rates=None, now=None):
    rates = dict(RATES, **(rates or {}))
    now = now or ts(doc.get("fetched_at")) or dt.datetime.now(dt.timezone.utc)
    private, default_branch = doc.get("private", True), doc.get("default_branch")
    runs = [r for r in doc.get("runs", []) if r.get("status") == "completed"]
    jobs = []  # flat billed jobs with run context
    for r in runs:
        seen, seen_key, rjobs = set(), set(), []
        for j in sorted(r.get("jobs") or [], key=lambda j: (j.get("run_attempt") or 1, j.get("id") or 0)):
            # a job carried into a later attempt by "re-run failed jobs" keeps its timestamps: bill it once
            key = (j.get("name"), j.get("started_at"), j.get("completed_at"))
            if j.get("id") in seen or (j.get("started_at") and key in seen_key):
                continue
            seen.add(j.get("id"))
            seen_key.add(key)
            k = sku(j.get("labels"))
            m = billable_minutes(j)
            rjobs.append({"run": r, "job": j, "name": j.get("name") or "?", "attempt": j.get("run_attempt") or 1,
                          "sku": k, "minutes": m, "usd": m * rates.get(k, 0.0), "waste": None})
        r["_jobs"] = rjobs
        jobs += rjobs

    # --- waste, in WASTE_ORDER; a minute already tagged is never tagged again
    flaky = defaultdict(lambda: {"runs": 0, "minutes": 0})
    for r in runs:
        last = max([x["attempt"] for x in r["_jobs"]] or [1])
        by_name = defaultdict(list)
        for x in r["_jobs"]:
            by_name[x["name"]].append(x)
        for name, xs in by_name.items():
            xs.sort(key=lambda x: x["attempt"])
            for i, x in enumerate(xs):
                if x["attempt"] < last and any(y["attempt"] > x["attempt"] for y in xs[i + 1:]):
                    x["waste"] = "rerun"
            fails = [x for x in xs if x["job"].get("conclusion") in ("failure", "timed_out")]
            if fails and xs[-1]["job"].get("conclusion") == "success" and xs[-1]["attempt"] > fails[0]["attempt"]:
                key = "%s / %s" % (r.get("name") or r.get("path"), name)
                flaky[key]["runs"] += 1
                flaky[key]["minutes"] += sum(x["minutes"] for x in fails)
    for x in jobs:
        if not x["waste"] and x["job"].get("conclusion") == "cancelled":
            x["waste"] = "cancelled"
    pairs = defaultdict(dict)  # (workflow, sha) -> event -> run
    for r in runs:
        if r.get("event") in ("push", "pull_request"):
            pairs[(r.get("workflow_id"), r.get("head_sha"))].setdefault(r["event"], r)
    dup_runs = set()
    for evs in pairs.values():
        if len(evs) == 2:
            cheaper = min(evs.values(), key=lambda r: (sum(x["minutes"] for x in r["_jobs"]), r["event"] == "push"))
            dup_runs.add(cheaper["id"])
            for x in cheaper["_jobs"]:
                x["waste"] = x["waste"] or "duplicate"
    lanes = defaultdict(list)  # same workflow + event + head repo + branch
    for r in runs:
        if r.get("head_branch") and r.get("head_branch") != default_branch:
            lanes[(r.get("workflow_id"), r.get("event"), r.get("head_repo"), r["head_branch"])].append(r)
    superseded_by_wf = Counter()
    for lane in lanes.values():
        lane.sort(key=lambda r: r["created_at"])
        for older, newer in zip(lane, lane[1:]):
            if older.get("head_sha") == newer.get("head_sha") or older.get("conclusion") == "cancelled":
                continue
            cut = ts(newer["created_at"])
            if cut >= ts(older.get("updated_at") or older["created_at"]):
                continue
            for x in older["_jobs"]:
                if not x["waste"] and x["minutes"] and ts(x["job"].get("completed_at")) and ts(x["job"]["completed_at"]) > cut:
                    x["waste"] = "superseded"
                    superseded_by_wf[older.get("path") or older.get("name")] += x["minutes"]

    # --- totals
    total_min = sum(x["minutes"] for x in jobs)
    total_usd = sum(x["usd"] for x in jobs)
    larger_usd = sum(x["usd"] for x in jobs if x["sku"] not in STANDARD)
    due = total_usd if private else larger_usd
    by_runner = defaultdict(lambda: {"minutes": 0, "usd": 0.0, "jobs": 0})
    by_wf = defaultdict(lambda: {"minutes": 0, "usd": 0.0, "runs": set(), "wasted_minutes": 0})
    waste = {k: {"minutes": 0, "usd": 0.0, "jobs": 0} for k in WASTE_ORDER}
    for x in jobs:
        b = by_runner[x["sku"]]
        b["minutes"] += x["minutes"]
        b["usd"] += x["usd"]
        b["jobs"] += 1
        w = by_wf[x["run"].get("path") or x["run"].get("name") or "?"]
        w["minutes"] += x["minutes"]
        w["usd"] += x["usd"]
        w["runs"].add(x["run"]["id"])
        w["name"] = x["run"].get("name") or ""
        if x["waste"]:
            waste[x["waste"]]["minutes"] += x["minutes"]
            waste[x["waste"]]["usd"] += x["usd"]
            waste[x["waste"]]["jobs"] += 1
            w["wasted_minutes"] += x["minutes"]
    wasted_min = sum(v["minutes"] for v in waste.values())

    # --- durations and queue
    dur = defaultdict(list)
    queue = []
    for x in jobs:
        j = x["job"]
        s, c, cr = ts(j.get("started_at")), ts(j.get("completed_at")), ts(j.get("created_at"))
        if x["minutes"] and s and cr:
            queue.append(max(0.0, (s - cr).total_seconds() / 60.0))
        if j.get("conclusion") == "success" and s and c:
            dur["%s / %s" % (x["run"].get("name") or x["run"].get("path"), x["name"])].append((c - s).total_seconds() / 60.0)
    slowest = sorted(({"job": k, "runs": len(v), "p50_min": r2(pctile(v, 50)), "p90_min": r2(pctile(v, 90))}
                      for k, v in dur.items()), key=lambda d: -d["p90_min"])[:8]

    created = [ts(r["created_at"]) for r in runs]
    partial = bool((doc.get("fetch") or {}).get("stopped"))
    start = min(created) if (partial and created) else ts(doc["since"] + "T00:00:00Z") if doc.get("since") else min(created, default=now)
    end = max(created, default=now) if partial else now
    days = max((end - start).total_seconds() / 86400.0, 1 / 24.0)
    s = {
        "repo": doc.get("repo"), "private": private, "default_branch": default_branch,
        "rates_as_of": RATES_AS_OF,
        "window": {"from": start.date().isoformat(), "to": end.date().isoformat(), "days": round(days, 2),
                   "partial": partial, "note": (doc.get("fetch") or {}).get("stopped")},
        "runs": len(runs), "jobs": len(jobs),
        "billable_minutes": total_min, "list_usd": r2(total_usd), "amount_due_usd": r2(due),
        "amount_due_note": None if private else "list price; public repos pay $0 on standard runners"
                           + ("" if not larger_usd else " (larger runners are still billed)"),
        "projected_30d": {"minutes": round(total_min * 30 / days), "list_usd": r2(total_usd * 30 / days),
                          "reliable": days >= 3},
        "by_runner": sorted(({"sku": k, "label": LABEL_NAMES.get(k, k.replace("_", " ")), "minutes": v["minutes"],
                              "jobs": v["jobs"], "rate": rates.get(k, 0.0),
                              "multiplier": r2(rates.get(k, 0.0) / rates["linux"]) if rates.get("linux") else None,
                              "usd": r2(v["usd"]), "standard": k in STANDARD}
                             for k, v in by_runner.items() if v["minutes"]), key=lambda d: (-d["usd"], -d["minutes"])),
        "by_workflow": sorted(({"workflow": k, "name": v["name"], "runs": len(v["runs"]), "minutes": v["minutes"],
                                "usd": r2(v["usd"]), "wasted_minutes": v["wasted_minutes"]}
                               for k, v in by_wf.items()), key=lambda d: (-d["usd"], -d["minutes"])),
        "waste": dict({k: dict(v, usd=r2(v["usd"])) for k, v in waste.items()},
                      total_minutes=wasted_min, total_pct=round(100.0 * wasted_min / total_min, 1) if total_min else 0.0),
        "flaky": sorted(({"job": k, "runs": v["runs"], "rerun_minutes": v["minutes"]} for k, v in flaky.items()),
                        key=lambda d: (-d["runs"], -d["rerun_minutes"]))[:8],
        "slowest": slowest,
        "queue_min": {"p50": r2(pctile(queue, 50)), "p90": r2(pctile(queue, 90)), "total": r2(sum(queue))},
        "unknown_labels": sorted({",".join(x["job"].get("labels") or []) for x in jobs if x["sku"] == "unknown" and x["minutes"]})[:10],
    }
    s["fixes"] = fixes(s, jobs, runs, superseded_by_wf, rates)
    for r in runs:
        r.pop("_jobs", None)
    return s


def fixes(s, jobs, runs, superseded_by_wf, rates):
    """Each fix: minutes it would save in the window, list-price dollars, and how sure we are."""
    out = []
    avg = (s["list_usd"] / s["billable_minutes"]) if s["billable_minutes"] else 0.0
    w = s["waste"]

    def add(fix, minutes, usd, how, basis):
        if minutes >= 5 or usd >= 1:
            out.append({"fix": fix, "minutes_saved": int(round(minutes)), "usd_saved": r2(usd), "how": how, "basis": basis})

    if w["superseded"]["minutes"]:
        top = ", ".join(k for k, _ in superseded_by_wf.most_common(3))
        add("Cancel superseded runs", w["superseded"]["minutes"], w["superseded"]["usd"],
            "add `concurrency: {group: ${{ github.workflow }}-${{ github.head_ref || github.ref }}, "
            "cancel-in-progress: true}` to " + top, "measured: runs still going when a newer commit on the same branch started")
    if w["duplicate"]["minutes"]:
        add("Stop double runs on push + pull_request", w["duplicate"]["minutes"], w["duplicate"]["usd"],
            "limit `on: push` to `branches: [%s]` so PR branches only run the pull_request event" % (s["default_branch"] or "main"),
            "measured: same workflow ran for push and pull_request on the same commit")
    if s["flaky"]:
        mins = sum(f["rerun_minutes"] for f in s["flaky"])
        add("Fix or quarantine flaky jobs", mins, mins * avg,
            "start with " + s["flaky"][0]["job"], "measured: failed, then passed on a re-run of the same commit")
    install, cached_jobs = 0.0, 0
    install_usd = 0.0
    for x in jobs:
        steps = x["job"].get("steps") or []
        if any("cache" in (st.get("name") or "").lower() for st in steps):
            cached_jobs += 1
            continue
        for st in steps:
            a, b = ts(st.get("started_at")), ts(st.get("completed_at"))
            if a and b and INSTALL.search(st.get("name") or "") and "setup-" not in (st.get("name") or ""):
                m = (b - a).total_seconds() / 60.0
                install += m
                install_usd += m * rates.get(x["sku"], 0.0)
    add("Cache dependencies", install * 0.5, install_usd * 0.5,
        "use the `cache:` input of actions/setup-node, setup-python, setup-java or setup-go, or actions/cache",
        "heuristic: half of %.0f min spent in install steps of jobs with no cache step" % install)
    docs_min = docs_usd = 0
    for x in jobs:
        if re.match(r"(docs?|readme|typo)\b|chore\(docs?\)", x["run"].get("commit_title") or "", re.I):
            docs_min += x["minutes"]
            docs_usd += x["usd"]
    add("Skip CI for docs-only changes", docs_min, docs_usd,
        "add `paths-ignore: ['**.md', 'docs/**']` to push and pull_request triggers (required checks then stay "
        "Pending: use a no-op job of the same name or skip inside the job)",
        "heuristic: runs whose commit title starts with docs/readme/typo")
    groups = defaultdict(lambda: {"variants": set(), "pr_minutes": 0, "pr_usd": 0.0})
    for x in jobs:
        if "(" in x["name"]:
            g = groups[(x["run"].get("path"), base_name(x["name"]))]
            g["variants"].add(x["name"])
            if x["run"].get("event") == "pull_request":
                g["pr_minutes"] += x["minutes"]
                g["pr_usd"] += x["usd"]
    for (wf, name), g in sorted(groups.items(), key=lambda kv: -kv[1]["pr_minutes"]):
        n = len(g["variants"])
        if n >= 6:
            keep = 1 - 2.0 / n
            add("Trim the %s matrix on PRs" % name, g["pr_minutes"] * keep, g["pr_usd"] * keep,
                "run 2 representative combinations on pull_request, the full %d on the default branch" % n,
                "heuristic: PR minutes of a %d-way matrix cut to 2" % n)
            break
    # only macOS legs of a matrix that also runs on Linux: a job named for Apple targets may need the Mac
    linux_legs = {(x["run"]["id"], base_name(x["name"])) for x in jobs if x["sku"].startswith("linux")}
    mac = [x for x in jobs if x["sku"].startswith("macos") and (x["run"]["id"], base_name(x["name"])) in linux_legs]
    mac_min = sum(x["minutes"] for x in mac)
    mac_usd = sum(x["usd"] for x in mac)
    if mac_min and s["list_usd"] and mac_usd / s["list_usd"] >= 0.25:
        mult = rates["macos"] / rates["linux"] if rates.get("linux") else 0
        add("Cut macOS legs of cross-OS matrices", 0, mac_usd - mac_min * rates["linux"],
            "run the macOS leg on the default branch or nightly only, or drop it if nothing is Mac-specific",
            "heuristic: %d macOS min (%.0f%% of the bill, %.1fx the Linux rate) in matrices that also run on Linux; "
            "dollars if they ran on Linux instead" % (mac_min, 100 * mac_usd / s["list_usd"], mult))
    return sorted(out, key=lambda f: (-f["usd_saved"], -f["minutes_saved"]))


# ---------------------------------------------------------------- output

def money(v):
    return "$%.2f" % (v or 0)


def two_col(left, right):
    room = WIDTH - len(right) - 1
    return left[:room].ljust(room) + " " + right


def center(t):
    return t[:WIDTH].center(WIDTH).rstrip()


def mins(m):
    return "{:,} min".format(int(m))


def barcode(seed):
    bars = "".join("|" * (1 + ord(c) % 3) + " " for c in seed)
    return (bars or "| || |||")[:WIDTH - 6]


def receipt(s, card=False):
    eq, dash = "=" * WIDTH, "-" * WIDTH
    win = s["window"]
    out = [eq, center("GITHUB ACTIONS RECEIPT"), center(s["repo"] or "this repo"),
           center("%s to %s (%s)" % (win["from"], win["to"], span(win["days"]))),
           center("%d runs  %d jobs" % (s["runs"], s["jobs"])), dash]
    wfs = s["by_workflow"][:5 if card else 10]
    for w in wfs:
        out.append(two_col("%s x%d" % (w["workflow"].split("/")[-1], w["runs"]), "%s %s" % (mins(w["minutes"]), money(w["usd"]))))
    if len(s["by_workflow"]) > len(wfs):
        out.append(center("... and %d more workflows" % (len(s["by_workflow"]) - len(wfs))))
    out.append(dash)
    for r in s["by_runner"]:
        mult = "" if r["multiplier"] is None else " x%s" % ("%.1f" % r["multiplier"]).replace(".0", "")
        out.append(two_col("%s%s @%s" % (r["label"], mult, ("%.3f" % r["rate"]).rstrip("0").rstrip(".") if r["rate"] else "0"),
                           "%s %s" % (mins(r["minutes"]), money(r["usd"]))))
    out.append(dash)
    w = s["waste"]
    out.append(two_col("WASTED  %.0f%%" % w["total_pct"], mins(w["total_minutes"])))
    for k, label in (("cancelled", "  cancelled"), ("rerun", "  re-run attempts"), ("duplicate", "  push+PR twins"),
                     ("superseded", "  superseded")):
        if w[k]["minutes"]:
            out.append(two_col(label, "%s %s" % (mins(w[k]["minutes"]), money(w[k]["usd"]))))
    out.append(dash)
    out.append(two_col("SUBTOTAL", mins(s["billable_minutes"])))
    out.append(two_col("TOTAL (list price)", money(s["list_usd"])))
    p = s["projected_30d"]
    if p["reliable"] and abs(win["days"] - 30) > 0.5:
        out.append(two_col("  projected per 30 days", money(p["list_usd"])))
    out.append(two_col("AMOUNT DUE", money(s["amount_due_usd"])))
    if s["amount_due_note"]:
        out += ["  list price; public repos pay $0", "  on standard runners"]
        if s["amount_due_usd"]:
            out.append("  (larger runners are still billed)")
    if win["partial"]:
        out.append(("  sample: " + (win["note"] or ""))[:WIDTH])
    if s["unknown_labels"]:
        out.append(("  unpriced labels: " + "; ".join(s["unknown_labels"]))[:WIDTH])
    out.append(dash)
    if s["slowest"]:
        out.append(two_col("SLOWEST JOBS", "p50 / p90"))
        for j in s["slowest"][:3 if card else 5]:
            out.append(two_col("  " + j["job"].split(" / ", 1)[-1], "%s / %s" % (dur(j["p50_min"]), dur(j["p90_min"]))))
    if s["flaky"]:
        out.append("FLAKY (failed, passed on re-run)")
        for f in s["flaky"][:3]:
            out.append(two_col("  " + f["job"].split(" / ", 1)[-1], "x%d" % f["runs"]))
    q = s["queue_min"]
    if q["p50"] is not None:
        out.append(two_col("QUEUE WAIT", "%s / %s" % (dur(q["p50"]), dur(q["p90"]))))
    if s["fixes"]:
        out += [dash, "CHEAPEST FIXES"]
        for n, f in enumerate(s["fixes"][:3 if card else 6], 1):
            out.append(two_col("%d. %s" % (n, f["fix"]), "-" + (mins(f["minutes_saved"]) if f["minutes_saved"] else money(f["usd_saved"]))))
    out += [dash, center("THANK YOU FOR WAITING ON CI"), center("rates as of %s, list price" % s["rates_as_of"]),
            "", center(barcode(s["repo"] or "ci")), eq]
    return out


def span(days):
    return "%.0f hours" % (days * 24) if days < 2 else ("%.1f days" % days).replace(".0 ", " ")


def dur(m):
    if m is None:
        return "n/a"
    if m < 1:
        return "%ds" % round(m * 60)
    if m < 90:
        return ("%.1fm" % m).replace(".0m", "m")
    return ("%.1fh" % (m / 60)).replace(".0h", "h")


def fixes_text(s):
    if not s["fixes"]:
        return []
    out = ["", "CHEAPEST FIXES (minutes saved in this window)"]
    for n, f in enumerate(s["fixes"], 1):
        saved = "-%s, " % mins(f["minutes_saved"]) if f["minutes_saved"] else ""
        out.append("%d. %s: %s-%s list price" % (n, f["fix"], saved, money(f["usd_saved"])))
        out.append("   do:  " + f["how"])
        out.append("   why: " + f["basis"])
    return out


def markdown(s):
    w, win = s["waste"], s["window"]
    out = ["## CI receipt: %s" % s["repo"], "",
           "**%s list price** for %s billable minutes across %d runs, %s to %s." % (
               money(s["list_usd"]), "{:,}".format(s["billable_minutes"]), s["runs"], win["from"], win["to"]), ""]
    if s["amount_due_note"]:
        out += ["Amount due: %s (%s)." % (money(s["amount_due_usd"]), s["amount_due_note"]), ""]
    out.append("- Wasted: %s (%.0f%%): cancelled %s, re-runs %s, push+PR twins %s, superseded %s" % (
        mins(w["total_minutes"]), w["total_pct"], mins(w["cancelled"]["minutes"]), mins(w["rerun"]["minutes"]),
        mins(w["duplicate"]["minutes"]), mins(w["superseded"]["minutes"])))
    if s["slowest"]:
        j = s["slowest"][0]
        out.append("- Slowest job: %s (p50 %s, p90 %s)" % (j["job"], dur(j["p50_min"]), dur(j["p90_min"])))
    if s["flaky"]:
        out.append("- Flaky jobs: %d (top: %s, %d re-runs)" % (len(s["flaky"]), s["flaky"][0]["job"], s["flaky"][0]["runs"]))
    out.append("- Queue wait: p50 %s, p90 %s" % (dur(s["queue_min"]["p50"]), dur(s["queue_min"]["p90"])))
    if s["fixes"]:
        out += ["", "### Cheapest fixes", ""] + ["- **%s**: -%s (%s). %s" % (f["fix"], mins(f["minutes_saved"]), money(f["usd_saved"]), f["how"])
                                                  for f in s["fixes"]]
    if win["partial"]:
        out += ["", "_Sample: %s._" % win["note"]]
    return "\n".join(out)


THEMES = {"light": dict(bg="#e9e6dd", paper="#fbfaf5", edge="#d6d3c4", ink="#222222"),
          "dark": dict(bg="#111318", paper="#1c1f27", edge="#2e3240", ink="#ececec")}


def svg(lines, theme="light", square=False):
    t = THEMES[theme]
    lh, cw, pad = 17, 7.8, 22
    w = int(WIDTH * cw + 2 * pad)
    h = int(len(lines) * lh + 2 * pad + 10)
    side = max(1080, w + 80, h + 80)
    W, H = (side, side) if square else (w, h + 4)
    ox, oy = (W - w) // 2 if square else 0, (H - h) // 2 if square else 0
    teeth = " ".join("%d,%d" % (x, h - (6 if (x // 10) % 2 else 0)) for x in range(w, -1, -10))
    # no-break spaces: some renderers ignore xml:space and would collapse the receipt's columns
    rows = "\n".join('<text x="%d" y="%d">%s</text>' % (pad, pad + 12 + n * lh, escape(line).replace(" ", "\u00a0"))
                     for n, line in enumerate(lines))
    bg = '<rect width="%d" height="%d" fill="%s"/>\n' % (W, H, t["bg"]) if square else ""
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="0 0 %d %d" xml:space="preserve">\n'
            '<title>GitHub Actions receipt</title>\n%s<g transform="translate(%d,%d)">\n'
            '<polygon points="0,0 %d,0 %s" fill="%s" stroke="%s"/>\n'
            '<g font-family="ui-monospace, Menlo, Consolas, monospace" font-size="13" fill="%s">\n%s\n</g>\n</g>\n</svg>\n'
            ) % (W, H, W, H, bg, ox, oy, w, teeth, t["paper"], t["edge"], t["ink"], rows)


# ---------------------------------------------------------------- main

def parse_rates(items):
    out = {}
    for it in items or []:
        k, sep, v = it.partition("=")
        try:
            if not sep or float(v) < 0:
                raise ValueError
            out[k.strip()] = float(v)
        except ValueError:
            raise ValueError("bad --rate %r: use SKU=USD per minute, e.g. macos=0.062 (keys: %s)" % (it, ", ".join(RATES)))
    return out


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter,
                                epilog="Exit codes: 0 receipt written, 1 gh/input/write error, 2 no completed runs")
    p.add_argument("--repo")
    p.add_argument("--days", type=int, default=30)
    p.add_argument("--limit", type=int, default=100)
    p.add_argument("--from-json")
    p.add_argument("--save-json")
    p.add_argument("--rate", action="append", metavar="SKU=USD")
    fmt = p.add_mutually_exclusive_group()
    fmt.add_argument("--json", action="store_true")
    fmt.add_argument("--md", action="store_true")
    p.add_argument("--svg")
    p.add_argument("--square", action="store_true", help="put the receipt on a 1080x1080 canvas")
    p.add_argument("--theme", choices=sorted(THEMES), default="light")
    p.add_argument("--no-credit", action="store_true", help="leave the \"made with agent-skills\" lines off the card")
    a = p.parse_args(argv)
    try:
        rates = parse_rates(a.rate)
    except ValueError as e:
        print("ci_receipt: %s" % e, file=sys.stderr)
        return 1
    since = dt.date.today() - dt.timedelta(days=a.days)
    try:
        if a.from_json:
            with open(a.from_json, encoding="utf-8") as fh:
                doc = json.load(fh)
            if not isinstance(doc, dict) or not isinstance(doc.get("runs"), list):
                raise ValueError("expected an object with a \"runs\" list, as written by --save-json")
            if a.repo:
                doc["repo"] = a.repo
        else:
            doc = fetch(a.repo or default_repo(), since, a.limit)
    except GhError as e:
        print("ci_receipt: %s" % e, file=sys.stderr)
        return 1
    except (OSError, ValueError) as e:
        print("ci_receipt: could not read runs from %s: %s" % (a.from_json, e), file=sys.stderr)
        return 1
    if a.save_json and not a.from_json:
        try:
            with open(a.save_json, "w", encoding="utf-8") as fh:
                json.dump(doc, fh)
        except OSError as e:
            print("could not write %s: %s" % (a.save_json, e), file=sys.stderr)
            return 1
    try:
        s = compute(json.loads(json.dumps(doc)), rates)
    except (KeyError, TypeError, ValueError, AttributeError) as e:
        print("ci_receipt: malformed run data: %s" % e, file=sys.stderr)
        return 1
    if not s["runs"]:
        print("ci_receipt: no completed workflow runs in %s since %s" % (s["repo"], doc.get("since")), file=sys.stderr)
        return 2
    if a.svg:
        lines = receipt(s, card=True)
        if not a.no_credit:
            lines += ["", center("made with"), center(CREDIT)]
        try:
            with open(a.svg, "w", encoding="utf-8") as fh:
                fh.write(svg(lines, a.theme, a.square))
        except OSError as e:
            print("could not write %s: %s" % (a.svg, e), file=sys.stderr)
            return 1
    if a.json:
        print(json.dumps(s, indent=2))
    elif a.md:
        print(markdown(s))
    else:
        print("\n".join(receipt(s) + fixes_text(s)))
        if a.svg:
            print("\nreceipt card written to " + a.svg)
    return 0


if __name__ == "__main__":
    sys.exit(main())
