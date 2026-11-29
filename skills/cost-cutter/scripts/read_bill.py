#!/usr/bin/env python3
"""Read a FOCUS cost export and show where the money went, from the bill alone.

    python3 read_bill.py focus.csv                  # CSV, or .csv.gz; several files for a split export
    python3 read_bill.py part-*.csv.gz --cost effective --top 15
    python3 read_bill.py focus.csv --json

FOCUS is the FinOps Foundation's open format for cloud bills; AWS, Azure, Google Cloud and Oracle
can export it. This reads the export only; it never connects to a cloud account.

It shows, per billing currency (currencies are never added together):
  totals      Billed Cost (the invoice) and Effective Cost (amortized), and the gap between them
  spend       usage and purchases by service, service category, sub account, region and resource,
              before credits, tax and adjustments, which are listed on their own
  months      the total per month and what moved most between the last two complete months
              (a month is complete when its hourly or daily charges run to the month's last day)
  tags        the share of resource spend with no tags
Findings, each with a confidence level:
  unused-commitment  commitment discounts (reservations, savings plans, committed use) paid for and
                     not used: rows with CommitmentDiscountStatus "Unused"

--cost billed (default) ranks by BilledCost and groups months by BillingPeriodStart; --cost
effective ranks by EffectiveCost and groups by ChargePeriodStart. NULL and empty values are nulls,
and Usage/usage are the same value, as real exports differ.

Cannot see: idle or oversized resources (a bill has no utilization data; use the cloud's own
advisor or metrics), whether a price is good, or exports that are not FOCUS (an AWS Cost Explorer
CSV, a classic GCP billing export). Passing two snapshots of the same month counts it twice.

Exit code: 0, or 2 if a file is not a FOCUS cost export. Python 3.9+, stdlib only.
"""
import argparse
import csv
import gzip
import json
import sys
from collections import defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation

REQUIRED = ("BilledCost", "EffectiveCost", "BillingCurrency", "ChargeCategory", "ChargePeriodStart",
            "ChargePeriodEnd", "BillingPeriodStart", "ServiceName")
SPEND = ("usage", "purchase")  # credits, tax and adjustments are shown apart, so shares stay under 100%
DIMENSIONS = ("service", "category", "account", "region", "resource")
ZERO = Decimal(0)
BOM = chr(0xFEFF)
csv.field_size_limit(2 ** 31 - 1)  # Tags can be long


def val(row, col):
    v = (row.get(col) or "").strip()
    return None if v.lower() in ("", "null") else v


def money(row, col):
    v = val(row, col)
    return Decimal(v) if v else ZERO


def read(paths):
    for path in paths:
        opener = gzip.open if path.endswith(".gz") else open
        f = sys.stdin if path == "-" else opener(path, "rt", encoding="utf-8-sig", newline="")
        try:
            r = csv.DictReader(f)
            if r.fieldnames and r.fieldnames[0].startswith(BOM):  # stdin keeps the byte-order mark
                r.fieldnames[0] = r.fieldnames[0][1:]
            missing = [c for c in REQUIRED if c not in (r.fieldnames or [])]
            if missing:
                raise ValueError("%s is not a FOCUS cost export (missing %s)" % (path, ", ".join(missing)))
            yield from r
        finally:
            if f is not sys.stdin:
                f.close()


def days_between(a, b):
    try:
        return (date.fromisoformat(b) - date.fromisoformat(a)).days
    except ValueError:
        return None


def next_month(m):
    y, mo = int(m[:4]), int(m[5:7])
    return "%04d-%02d-01" % (y + mo // 12, mo % 12 + 1)


def currency_state():
    return {"rows": 0, "bad_rows": 0, "billed": ZERO, "effective": ZERO, "first": None, "last": None,
            "providers": set(), "groups": {d: defaultdict(lambda: ZERO) for d in DIMENSIONS},
            "charges": defaultdict(lambda: ZERO), "months": defaultdict(lambda: defaultdict(lambda: ZERO)),
            "month_end": {}, "short_end": {}, "resource_spend": ZERO, "untagged": ZERO, "corrections": 0,
            "commit": defaultdict(lambda: {"used": ZERO, "unused": ZERO})}


def analyse(rows, basis="billed", top=10):
    cost_col, period_col = ("BilledCost", "BillingPeriodStart") if basis == "billed" else ("EffectiveCost", "ChargePeriodStart")
    state = defaultdict(currency_state)
    for row in rows:
        s = state[val(row, "BillingCurrency") or "(no currency)"]
        s["rows"] += 1
        try:
            billed, effective = money(row, "BilledCost"), money(row, "EffectiveCost")
        except InvalidOperation:
            s["bad_rows"] += 1
            continue
        cost = billed if basis == "billed" else effective
        s["billed"] += billed
        s["effective"] += effective
        start, end = (val(row, "ChargePeriodStart") or "")[:10], (val(row, "ChargePeriodEnd") or "")[:10]
        if start:
            s["first"] = min(s["first"] or start, start)
            s["last"] = max(s["last"] or start, start)
        charge = (val(row, "ChargeCategory") or "?").capitalize()
        s["charges"][charge] += cost
        provider = val(row, "ServiceProviderName") or val(row, "ProviderName") or "?"  # ProviderName before FOCUS 1.3
        s["providers"].add(provider)
        service = "%s · %s" % (provider, val(row, "ServiceName") or "?")
        month = (val(row, period_col) or "?")[:7]
        s["months"][month][service if charge.lower() in SPEND else charge] += cost  # credits that end show up as a mover
        s["month_end"][month] = max(s["month_end"].get(month, ""), end)
        if start and end and days_between(start, end) <= 1:  # hourly or daily rows; a month-long tax row says nothing
            s["short_end"][month] = max(s["short_end"].get(month, ""), end)
        if (val(row, "ChargeClass") or "").lower() == "correction":
            s["corrections"] += 1
        status = (val(row, "CommitmentDiscountStatus") or "").lower()
        if status in ("used", "unused"):
            c = s["commit"][val(row, "CommitmentDiscountId") or val(row, "CommitmentDiscountName") or "?"]
            c["name"] = val(row, "CommitmentDiscountName") or c.get("name")
            c[status] += effective  # an unused commitment is amortized cost: Effective, not Billed
        if charge.lower() not in SPEND:
            continue
        resource, name = val(row, "ResourceId"), val(row, "ResourceName")
        keys = {"service": service, "category": val(row, "ServiceCategory") or "?",
                "account": val(row, "SubAccountName") or val(row, "SubAccountId") or "(none)",
                "region": val(row, "RegionId") or val(row, "RegionName") or "(none)",
                "resource": (name + " (" + resource + ")" if name and name != resource else resource) if resource else None}
        for d, k in keys.items():
            if k:
                s["groups"][d][k] += cost
        if resource and "Tags" in row:  # Google Cloud's export has x_Tags instead, so no Tags means unknown, not untagged
            s["resource_spend"] += cost
            tags = val(row, "Tags")
            if not tags or tags.replace(" ", "") == "{}":
                s["untagged"] += cost
    if not state:
        raise ValueError("no rows")
    return {"basis": basis, "cost_column": cost_col, "period_column": period_col,
            "currencies": {c: summarise(s, top) for c, s in sorted(state.items())}}


def ranked(d, total, top):
    items = sorted(d.items(), key=lambda kv: -abs(kv[1]))[:top]
    return [{"name": k, "cost": v, "share": float(v / total) if total else None} for k, v in items]


def summarise(s, top):
    spend = sum((v for k, v in s["charges"].items() if k.lower() in SPEND), ZERO)
    ends = {m: s["short_end"].get(m) or s["month_end"][m] for m in s["months"]}  # monthly-only exports fall back to every row
    months = [{"month": m, "cost": sum(s["months"][m].values(), ZERO), "through": ends[m],
               "complete": m != "?" and ends[m] >= next_month(m)} for m in sorted(s["months"])]
    out = {"rows": s["rows"], "bad_rows": s["bad_rows"], "corrections": s["corrections"],
           "first_day": s["first"], "last_day": s["last"], "providers": sorted(s["providers"]),
           "billed": s["billed"], "effective": s["effective"], "spend": spend,
           "breakdowns": {d: ranked(s["groups"][d], spend, top) for d in DIMENSIONS},
           "charges": ranked(s["charges"], spend, len(s["charges"])),  # all of them, so the list adds up to the bill
           "months": months, "compared": None, "movers": [], "untagged": None, "findings": []}
    full = [m["month"] for m in months if m["complete"]]
    if len(full) >= 2:
        out["compared"] = full[-2:]
        a, b = s["months"][full[-2]], s["months"][full[-1]]
        deltas = {k: b.get(k, ZERO) - a.get(k, ZERO) for k in set(a) | set(b)}
        out["movers"] = [{"name": k, "before": a.get(k, ZERO), "after": b.get(k, ZERO), "change": v}
                         for k, v in sorted(deltas.items(), key=lambda kv: -abs(kv[1]))[:top] if v]
    if s["resource_spend"]:
        out["untagged"] = {"cost": s["untagged"], "of": s["resource_spend"], "share": float(s["untagged"] / s["resource_spend"])}
    for cid, c in sorted(s["commit"].items(), key=lambda kv: -kv[1]["unused"]):
        label = c["name"] + " (" + cid + ")" if c.get("name") and c["name"] != cid else cid
        if round(c["unused"], 2) > 0:  # under a cent is rounding noise (seen in Microsoft's sample export)
            whole = c["used"] + c["unused"]
            share = float(c["unused"] / whole) if whole > 0 else None
            out["findings"].append({
                "kind": "unused-commitment", "confidence": "high", "commitment": label, "unused": c["unused"], "share": share,
                "message": "%s: %s paid for and not used (%s of what this commitment cost in the export)"
                           % (label, fmt(c["unused"]), pct(share))})
    return out


def fmt(d):
    return "{:,.2f}".format(d)


def pct(x):
    if x is None:
        return "?"
    return "<1%" if 0 < x < 0.005 else "{:.0%}".format(x)


def short(name, width=100):
    return name if len(name) <= width else name[:width - 1] + "…"


def render(r):
    lines = []
    for cur, c in r["currencies"].items():
        lines.append("Bill in %s: %d rows, %s to %s, %s" % (cur, c["rows"], c["first_day"], c["last_day"], ", ".join(c["providers"])))
        lines.append("  Billed Cost (invoice)       %s" % fmt(c["billed"]))
        lines.append("  Effective Cost (amortized)  %s   gap %s" % (fmt(c["effective"]), fmt(c["billed"] - c["effective"])))
        lines.append("  Usage and purchases         %s   ranked by %s" % (fmt(c["spend"]), r["cost_column"]))
        if c["bad_rows"]:
            lines.append("  %d rows had a cost that is not a number and were skipped." % c["bad_rows"])
        if c["corrections"]:
            lines.append("  %d rows correct an earlier, closed billing period." % c["corrections"])
        for d, title in (("service", "Services"), ("category", "Service categories"), ("account", "Sub accounts"),
                         ("region", "Regions"), ("resource", "Resources")):
            if c["breakdowns"][d]:
                lines.append("\n%s (share of usage and purchases)" % title)
                lines += ["  %14s  %4s  %s" % (fmt(i["cost"]), pct(i["share"]), short(i["name"])) for i in c["breakdowns"][d]]
        lines.append("\nCharge categories")
        lines += ["  %14s  %s" % (fmt(i["cost"]), i["name"]) for i in c["charges"]]
        lines.append("\nMonths (by %s)" % r["period_column"])
        lines += ["  %s  %14s  %s" % (m["month"], fmt(m["cost"]), "complete" if m["complete"] else "partial, data through " + (m["through"] or "?"))
                  for m in c["months"]]
        if c["compared"]:
            lines.append("\nBiggest changes, %s to %s (complete months)" % tuple(c["compared"]))
            lines += ["  %14s  %s (%s to %s)" % (("+" if m["change"] > 0 else "") + fmt(m["change"]), short(m["name"]), fmt(m["before"]), fmt(m["after"]))
                      for m in c["movers"]] or ["  no change"]
        else:
            lines.append("  Fewer than two complete months, so no month-to-month comparison.")
        if c["untagged"]:
            u = c["untagged"]
            lines.append("\nUntagged: %s of %s resource spend (%s) has no tags" % (fmt(u["cost"]), fmt(u["of"]), pct(u["share"])))
        lines.append("\nFindings")
        lines += ["  [%s] %s: %s" % (f["confidence"], f["kind"], f["message"]) for f in c["findings"]] or \
                 ["  none: no unused commitment discounts in this export"]
        lines.append("")
    lines.append("A bill can't show idle or oversized resources; check those in the cloud's own advisor or metrics.")
    return "\n".join(lines)


def to_json(o):
    if isinstance(o, Decimal):
        return float(round(o, 6))
    raise TypeError(type(o))


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], epilog=__doc__.split("\n\n", 1)[1],
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("files", nargs="*", help="FOCUS CSV or .csv.gz files; - or nothing reads stdin")
    p.add_argument("--cost", choices=("billed", "effective"), default="billed", help="column to rank by (default billed)")
    p.add_argument("--top", type=int, default=10, help="rows per breakdown (default 10)")
    p.add_argument("--json", action="store_true", help="print JSON")
    a = p.parse_args(argv)
    try:
        r = analyse(read(a.files or ["-"]), a.cost, a.top)
    except (ValueError, OSError, csv.Error, UnicodeDecodeError) as e:
        print("can't read this as a FOCUS cost export: %s" % e, file=sys.stderr)
        return 2
    print(json.dumps(r, indent=2, default=to_json) if a.json else render(r))
    return 0


if __name__ == "__main__":
    sys.exit(main())
