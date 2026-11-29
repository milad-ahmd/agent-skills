#!/usr/bin/env python3
"""Read a PostgreSQL EXPLAIN (ANALYZE, BUFFERS) plan and list what the database actually did wrong.

    python3 read_plan.py plan.json            # FORMAT JSON (best) or the default text format
    psql -XqAt -c "EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) select ..." | python3 read_plan.py
    python3 read_plan.py plan.txt --json      # findings as JSON

It reads a plan from a file or stdin. It never connects to a database or runs a query.

Findings, each with a confidence level:
  repeated-scan   a sequential scan executed many times (a subplan or the inner side of a loop)
  filter-discards a scan read many rows and its filter threw away nearly all of them
  misestimate     the planner's row estimate is 10x or more off, at the node where it first goes wrong
  sort-spill      a sort did not fit in work_mem and sorted on disk
  hash-spill      a hash join's hash table was split into batches on disk
  hashagg-spill   a hash aggregate spilled to disk
  heap-fetches    an index-only scan still visited the table for many rows
Plus "where the time went": the nodes with the most time of their own.

Rows, time and "Rows Removed" are per-loop averages in EXPLAIN, so they are multiplied by loops;
under parallel workers, time is wall-clock per worker and is not. Thresholds (10x, 10,000 rows,
90%) are this script's heuristics, not PostgreSQL rules.

Cannot see: MySQL, SQLite or other engines; table sizes, indexes and schema (it only knows what
the plan shows); whether a finding is worth fixing for this workload. Plain EXPLAIN without
ANALYZE has estimates only, so it gives no findings and says so.

Exit code: 0, or 2 if the input is not a plan it can read. Python 3.9+, stdlib only.
"""
import argparse
import json
import re
import sys

MISESTIMATE_RATIO = 10
MISESTIMATE_MIN_ROWS = 1000
FILTER_MIN_REMOVED = 10000
FILTER_MIN_SHARE = 0.9
REPEAT_MIN_LOOPS = 10
REPEAT_MIN_ROWS = 100000
HEAP_FETCH_MIN = 1000
HEAP_FETCH_SHARE = 0.1
EARLY_STOP = ("Limit",)  # children of these may stop before reading everything, so fewer rows than estimated is expected


def node(label, relation=None):
    return {"label": label, "relation": relation, "parallel": False, "plan_rows": None, "rows": None, "loops": None,
            "time": None, "removed": 0, "filter": None, "sort_disk_kb": 0, "batches": 1, "agg_batches": 1, "agg_disk_kb": 0,
            "heap_fetches": None, "join": "", "sub": "", "cte": None, "children": []}


# ---------- JSON format ----------

AGG = {"Hashed": "HashAggregate", "Sorted": "GroupAggregate", "Mixed": "MixedAggregate"}


def from_json(p):
    t = p["Node Type"]
    label = AGG.get(p.get("Strategy"), t) if t == "Aggregate" else t
    rel = p.get("Relation Name") or p.get("CTE Name")
    if rel and p.get("Alias") and p["Alias"] != rel:
        rel += " " + p["Alias"]
    if p.get("Index Name"):  # same wording as the text format: "using idx on rel", or "on idx" for a bitmap index scan
        label += (" using " if rel else " on ") + p["Index Name"]
    n = node(("Parallel " if p.get("Parallel Aware") else "") + label + (" on " + rel if rel else ""), rel)
    n["parallel"] = bool(p.get("Parallel Aware"))
    n["plan_rows"] = p.get("Plan Rows")
    n["rows"] = p.get("Actual Rows")
    n["loops"] = p.get("Actual Loops")
    n["time"] = p.get("Actual Total Time")
    n["removed"] = p.get("Rows Removed by Filter", 0)
    n["filter"] = p.get("Filter")
    n["join"] = (p.get("Join Type") or "") + " " + t
    if p.get("Sort Space Type") == "Disk":
        n["sort_disk_kb"] = p.get("Sort Space Used", 0)
    for w in p.get("Workers", []):
        if w.get("Sort Space Type") == "Disk":
            n["sort_disk_kb"] += w.get("Sort Space Used", 0)
    n["batches"] = p.get("Hash Batches", 1)
    n["agg_batches"] = p.get("HashAgg Batches", 1)
    n["agg_disk_kb"] = p.get("Disk Usage", 0)
    n["heap_fetches"] = p.get("Heap Fetches")
    name = p.get("Subplan Name") or ""
    n["sub"] = name if name.startswith("CTE ") else p.get("Parent Relationship") if p.get("Parent Relationship") in ("InitPlan", "SubPlan") else ""
    n["cte"] = p.get("CTE Name")
    n["children"] = [from_json(c) for c in p.get("Plans", [])]
    return n


def parse_json(text):
    doc = json.loads(text)
    doc = doc[0] if isinstance(doc, list) else doc
    return from_json(doc["Plan"]), doc.get("Execution Time"), doc.get("Planning Time")


# ---------- text format ----------

NODE = re.compile(r"^(?P<arrow>\s*->\s+)?(?P<label>[A-Z][^(]*?)\s*"
                  r"(?:\(cost=[\d.]+\.\.[\d.]+ rows=(?P<prows>\d+) width=\d+\))?\s*"
                  r"(?:\((?:actual (?:time=[\d.]+\.\.(?P<time>[\d.]+) )?rows=(?P<rows>[\d.]+) loops=(?P<loops>\d+)|(?P<never>never executed))\))?\s*$")
PLAN_WORD = re.compile(r"^\s*(?=[A-Z])[A-Za-z ]*?(Scan|Join|Loop|Aggregate|Sort|Result|Limit|Append|Hash|Materialize|Gather|Unique|"
                       r"WindowAgg|Group|SetOp|Memoize|Insert|Update|Delete|Merge|ProjectSet|LockRows)\b[^:]*$")
SUBPLAN = re.compile(r"^(\s*)(SubPlan|InitPlan|CTE (\S+))")


def parse_text(text):
    root, stack, last, execution, planning = None, [], None, None, None  # stack: (indent, node, subplan marker)
    numbered = re.search(r"\((?:cost=|actual |never executed)", text)  # EXPLAIN (COSTS OFF) has none: the first line is the root
    for raw in text.splitlines():
        line = raw.rstrip()
        if not line.strip():
            continue
        m = re.match(r"\s*(Planning|Execution) Time: ([\d.]+) ms", line)
        if m:
            if m.group(1) == "Execution":
                execution = float(m.group(2))
            else:
                planning = float(m.group(2))
            continue
        s = SUBPLAN.match(line)
        if s and root is not None and "->" not in line:
            indent = len(s.group(1))
            while stack and stack[-1][0] >= indent:
                stack.pop()
            marker = "CTE " + s.group(3) if s.group(3) else s.group(2)
            stack.append((indent, stack[-1][1] if stack else root, marker))
            continue
        m = NODE.match(line)
        is_node = m and (m.group("arrow") or root is None) and (
            m.group("prows") or m.group("rows") or m.group("never") or (not numbered and (m.group("arrow") or PLAN_WORD.search(line))))
        if is_node:
            label = m.group("label").strip()
            rel = re.search(r" on (\S+(?: \S+)?)$", label)
            n = node(label, rel.group(1) if rel else None)
            n["parallel"] = label.startswith("Parallel ")
            n["plan_rows"] = int(m.group("prows")) if m.group("prows") else None
            if m.group("rows"):
                n["rows"], n["loops"] = float(m.group("rows")), int(m.group("loops"))
                n["time"] = float(m.group("time")) if m.group("time") else None
            elif m.group("never"):
                n["loops"] = 0
            n["join"] = label
            if label.startswith("CTE Scan on "):
                n["cte"] = label.split()[3]
            indent = len(m.group("arrow")) - len(m.group("arrow").lstrip()) if m.group("arrow") else -1
            while stack and stack[-1][0] >= indent:
                stack.pop()
            if root is None:
                root = n
            elif not stack:
                raise ValueError("line %r is indented less than the plan's first node" % line.strip())
            else:
                parent_indent, parent, marker = stack[-1]
                n["sub"] = marker or ""
                parent["children"].append(n)
            stack.append((indent, n, ""))
            last = n
            continue
        if last is None:
            continue
        d = line.strip()
        if d.startswith("Rows Removed by Filter:"):
            last["removed"] = float(d.split(":")[1])
        elif d.startswith("Filter:"):
            last["filter"] = d.split(":", 1)[1].strip()
        elif "Sort Method: external merge" in d or ("Sort Method:" in d and "Disk:" in d):
            last["sort_disk_kb"] += int(re.search(r"Disk: (\d+)kB", d).group(1))
        elif d.startswith("Buckets:"):
            b = re.search(r"Batches: (\d+)", d)
            last["batches"] = int(b.group(1)) if b else 1
        elif "Disk Usage:" in d and "Batches:" in d:
            last["agg_batches"] = int(re.search(r"Batches: (\d+)", d).group(1))
            last["agg_disk_kb"] = int(re.search(r"Disk Usage: (\d+)kB", d).group(1))
        elif d.startswith("Heap Fetches:"):
            last["heap_fetches"] = int(d.split(":")[1])
    if root is None:
        raise ValueError("no plan nodes found")
    return root, execution, planning


def clean(text):
    """Strip psql decoration: the QUERY PLAN header, the dashes, '(N rows)' and '+' continuations."""
    lines = [ln for ln in text.splitlines() if not re.match(r"^\s*(QUERY PLAN|-+|\(\d+ rows?\))\s*$", ln)]
    lines = [re.sub(r"\s*\+$", "", ln) for ln in lines]
    if all(ln.startswith(" ") for ln in lines if ln.strip()):  # psql's aligned format indents every line by one space
        lines = [ln[1:] for ln in lines]
    return "\n".join(lines)


def parse(text):
    text = clean(text)
    s = text.strip()
    if s.startswith("[") or s.startswith("{"):
        return parse_json(s) + ("json",)
    return parse_text(text) + ("text",)


# ---------- findings ----------

def walk(n, ancestors=()):
    yield n, ancestors
    for c in n["children"]:
        yield from walk(c, ancestors + (n,))


def fmt(x):
    return "{:,}".format(int(round(x)))


def ratio(n):
    if n["rows"] is None or n["plan_rows"] is None or not n["loops"]:
        return 1.0
    est, act = max(n["plan_rows"], 1), max(n["rows"], 1)
    return act / est if act >= est else -est / act


def misestimated(n):
    r = ratio(n)
    return abs(r) >= MISESTIMATE_RATIO and max(n["plan_rows"] or 0, n["rows"] or 0) >= MISESTIMATE_MIN_ROWS


def where(n):
    return n["label"] + (" (filter: %s)" % n["filter"] if n["filter"] else "")


def findings(root):
    out = []

    def add(kind, conf, n, msg):
        out.append({"kind": kind, "confidence": conf, "node": n["label"], "message": msg})

    for n, anc in walk(root):
        if not n["loops"]:
            continue  # plain EXPLAIN, or never executed
        loops, rows = n["loops"], n["rows"] or 0
        scanned = (rows + n["removed"]) * loops
        is_seq = "Seq Scan" in n["label"]
        if is_seq and not n["parallel"] and loops >= REPEAT_MIN_LOOPS and scanned >= REPEAT_MIN_ROWS:
            add("repeated-scan", "high", n, "%s ran %s times and read about %s rows in all%s."
                % (where(n), fmt(loops), fmt(scanned), ", inside a subplan" if n["sub"] or any(a["sub"] for a in anc) else ""))
        elif n["removed"] * loops >= FILTER_MIN_REMOVED and n["removed"] / (n["removed"] + rows) >= FILTER_MIN_SHARE:
            add("filter-discards", "high" if is_seq else "medium", n, "%s read about %s rows and its filter discarded %s (%.1f%%), returning %s."
                % (where(n), fmt(scanned), fmt(n["removed"] * loops), 100.0 * n["removed"] / (n["removed"] + rows), fmt(rows * loops)))
        if misestimated(n) and not any(misestimated(c) and (ratio(c) > 0) == (ratio(n) > 0) for c in n["children"]):
            r = ratio(n)
            if r > 0:
                add("misestimate", "high", n, "%s: the planner expected %s rows per loop and got %s (%dx more). Plans above it were chosen for the smaller number."
                    % (where(n), fmt(n["plan_rows"]), fmt(rows), r))
            elif not any(a["label"].startswith(EARLY_STOP) or "Merge" in a["join"] or "Semi" in a["join"] or "Anti" in a["join"] for a in anc):
                add("misestimate", "medium", n, "%s: the planner expected %s rows per loop and got %s (%dx fewer)."
                    % (where(n), fmt(n["plan_rows"]), fmt(rows), -r))
        if n["sort_disk_kb"]:
            add("sort-spill", "high", n, "%s sorted %s kB on disk (external merge, all workers): it did not fit in work_mem."
                % (n["label"], fmt(n["sort_disk_kb"])))
        if n["batches"] > 1:
            add("hash-spill", "high", n, "%s split its hash table into %d batches on disk: it did not fit in work_mem (times hash_mem_multiplier)."
                % (n["label"], n["batches"]))
        if n["agg_batches"] > 1 or n["agg_disk_kb"]:
            add("hashagg-spill", "high", n, "%s spilled to disk (%d batches, %s kB): its groups did not fit in work_mem (times hash_mem_multiplier)."
                % (n["label"], n["agg_batches"], fmt(n["agg_disk_kb"])))
        hf = n["heap_fetches"]
        if hf and hf >= HEAP_FETCH_MIN and hf >= HEAP_FETCH_SHARE * max(rows * loops, 1):
            add("heap-fetches", "medium", n, "%s still fetched %s rows from the table for %s rows returned: the visibility map is not up to date for those pages."
                % (n["label"], fmt(hf), fmt(rows * loops)))
    return out


def hotspots(root, top=3):
    """Exclusive time per node. Under parallel workers the per-loop time is wall-clock, so it is not multiplied by loops.
    A CTE runs as its CTE Scan pulls rows, so its time is taken off the CTE Scan, not off the node it hangs under."""
    spots = []

    def inclusive(n, parallel):
        return (n["time"] or 0) * (1 if parallel else (n["loops"] or 0))

    ctes = {n["sub"][4:]: inclusive(n, False) for n, _ in walk(root) if n["sub"].startswith("CTE ")}

    def visit(n, parallel):
        p = parallel or n["parallel"] or n["label"].startswith("Gather")
        own = inclusive(n, parallel or n["parallel"]) - sum(inclusive(c, p or c["parallel"]) for c in n["children"] if not c["sub"].startswith("CTE "))
        own -= ctes.get(n["cte"], 0) if n["cte"] else 0
        spots.append((max(own, 0.0), n["label"]))
        for c in n["children"]:
            visit(c, p)

    if root["time"] is None or (root["time"] or 0) < 1:  # under a millisecond there is nothing worth ranking
        return []
    visit(root, False)
    return sorted(spots, key=lambda s: -s[0])[:top]


def analyse(text):
    root, execution, planning, fmt_name = parse(text)
    analyzed = any(n["loops"] is not None for n, _ in walk(root))
    total = execution or (root["time"] or 0)
    spots = [{"ms": round(ms, 3), "share": round(ms / total, 3) if total else None, "node": label}
             for ms, label in hotspots(root) if ms > 0 and (not total or ms / total >= 0.01)]  # under 1% is noise
    return {"format": fmt_name, "analyzed": analyzed, "execution_ms": execution, "planning_ms": planning,
            "hotspots": spots, "findings": findings(root) if analyzed else []}


def render(r):
    lines = []
    if not r["analyzed"]:
        lines.append("No ANALYZE data: this plan has estimates only. Run EXPLAIN (ANALYZE, BUFFERS) to see what really happened"
                     " (it runs the query; wrap writes in BEGIN ... ROLLBACK).")
        return "\n".join(lines)
    head = "Execution %s ms" % r["execution_ms"] if r["execution_ms"] is not None else "No Execution Time line"
    lines.append(head + (", planning %s ms" % r["planning_ms"] if r["planning_ms"] is not None else "") + " (%s plan)" % r["format"])
    if r["hotspots"]:
        lines.append("Where the time went (own time, approximate):")
        for h in r["hotspots"]:
            share = "%3d%%" % round(100 * h["share"]) if h["share"] is not None else "   ?"
            lines.append("  %s %10.1f ms  %s" % (share, h["ms"], h["node"]))
    if not r["findings"]:
        lines.append("No findings: no spills, no repeated or wasteful scans, no 10x misestimates.")
    for f in r["findings"]:
        lines.append("%-6s %-15s %s" % (f["confidence"].upper(), f["kind"], f["message"]))
    return "\n".join(lines)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], epilog=__doc__.split("\n\n", 1)[1],
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("file", nargs="?", help="plan file; - or nothing reads stdin")
    p.add_argument("--json", action="store_true", help="print JSON")
    a = p.parse_args(argv)
    if a.file and a.file != "-":
        with open(a.file, encoding="utf-8") as f:
            text = f.read()
    else:
        text = sys.stdin.read()
    try:
        r = analyse(text)
    except (ValueError, KeyError, TypeError) as e:
        print("not a PostgreSQL EXPLAIN plan this can read: %s" % e, file=sys.stderr)
        return 2
    print(json.dumps(r, indent=2) if a.json else render(r))
    return 0


if __name__ == "__main__":
    sys.exit(main())
