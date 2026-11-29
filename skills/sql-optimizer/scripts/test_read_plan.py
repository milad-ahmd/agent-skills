import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import read_plan as rp  # noqa: E402

FIX = os.path.join(HERE, "fixtures")  # real plans from PostgreSQL 17 on pgbench data, JSON and text from separate runs


def load(name):
    with open(os.path.join(FIX, name), encoding="utf-8") as f:
        return rp.analyse(f.read())


def kinds(r):
    return sorted((f["kind"], f["confidence"]) for f in r["findings"])


class RealPlans(unittest.TestCase):
    def expect(self, base, expected):
        for ext in ("json", "text"):
            path = base + "." + ext
            if os.path.exists(os.path.join(FIX, path)):
                with self.subTest(path):
                    self.assertEqual(kinds(load(path)), expected)

    def test_healthy_plans_have_no_findings(self):
        for base in ("healthy_pk", "healthy_join"):
            self.expect(base, [])

    def test_limit_stops_early_without_a_false_misestimate(self):
        self.expect("limit_early", [])  # Seq Scan expected 1,000,000 rows, Limit took 10

    def test_parallel_seq_scan_filter(self):
        self.expect("seqscan_filter", [("filter-discards", "high")])
        r = load("seqscan_filter.text")
        self.assertIn("999,999", r["findings"][0]["message"])  # 333,333 per loop x 3 loops

    def test_index_scan_filter_is_medium(self):
        self.expect("index_filter", [("filter-discards", "medium")])

    def test_spills(self):
        self.expect("sort_spill", [("sort-spill", "high")])
        self.expect("hash_spill", [("hash-spill", "high")])
        self.expect("hashagg_spill", [("hashagg-spill", "high")])

    def test_sort_spill_counts_every_worker(self):
        self.assertIn("104,904 kB", load("sort_spill.text")["findings"][0]["message"])  # 36,760 + 34,728 + 33,416

    def test_misestimate_reported_once_where_it_starts(self):
        for ext in ("json", "text"):
            f = load("stale_stats." + ext)["findings"]
            self.assertEqual(len(f), 1)
            self.assertIn("Bitmap Index Scan on events_kind_idx", f[0]["node"])

    def test_repeated_scan_in_subplan(self):
        self.expect("subplan", [("repeated-scan", "high")])
        self.assertIn("inside a subplan", load("subplan.text")["findings"][0]["message"])

    def test_heap_fetches(self):
        self.expect("heap_fetches", [("heap-fetches", "medium")])

    def test_cte_time_goes_to_its_scan(self):
        for ext in ("json", "text"):
            r = load("cte_initplan." + ext)
            self.assertLessEqual(sum(h["share"] for h in r["hotspots"]), 1.0)
            self.assertTrue(r["hotspots"][0]["node"].startswith("CTE Scan on big"))

    def test_plain_explain_has_no_analyze_data(self):
        r = load("plain.text")
        self.assertFalse(r["analyzed"])
        self.assertEqual(r["findings"], [])

    def test_psql_aligned_output_is_cleaned(self):
        self.assertEqual(load("psql_aligned.json.txt")["format"], "json")
        r = load("psql_aligned.text.txt")
        self.assertEqual((r["format"], kinds(r)), ("text", [("repeated-scan", "high")]))


TEXT = """Nested Loop  (cost=0.00..10.00 rows=5 width=8) (actual time=0.010..0.020 rows=0 loops=1)
  ->  Seq Scan on a  (cost=0.00..1.00 rows=5 width=4) (actual time=0.005..0.006 rows=0 loops=1)
  ->  Index Scan using b_pkey on b  (cost=0.15..1.00 rows=1 width=4) (never executed)
        Index Cond: (id = a.id)
Planning Time: 0.1 ms
Execution Time: 0.05 ms
"""


class Synthetic(unittest.TestCase):
    def test_never_executed_node_is_parsed_and_skipped(self):
        root, _, _ = rp.parse_text(TEXT)
        self.assertEqual(root["children"][1]["loops"], 0)
        self.assertEqual(rp.findings(root), [])

    def test_postgres_18_fractional_rows(self):
        text = TEXT.replace("rows=0 loops=1)\n  ->  Seq", "rows=0.50 loops=1)\n  ->  Seq")
        root, _, _ = rp.parse_text(text)
        self.assertEqual(root["rows"], 0.5)

    def test_costs_off_plan_parses_with_subplans(self):
        text = (" Result\n   InitPlan 1\n     ->  Limit\n           ->  Index Only Scan Backward using t_pkey on t\n"
                "                 Index Cond: (id IS NOT NULL)\n")
        r = rp.analyse(text)
        self.assertFalse(r["analyzed"])
        root, _, _ = rp.parse_text(rp.clean(text))
        limit = root["children"][0]
        self.assertEqual((limit["label"], limit["sub"]), ("Limit", "InitPlan"))
        self.assertEqual(limit["children"][0]["label"], "Index Only Scan Backward using t_pkey on t")

    def test_non_plan_text_is_rejected(self):
        with self.assertRaises(ValueError):
            rp.analyse("hello\nthis is not a plan\n")

    def test_small_misestimates_are_ignored(self):
        n = rp.node("Seq Scan on t")
        n.update(plan_rows=5, rows=90, loops=1)  # 18x, but under 1,000 rows
        self.assertFalse(rp.misestimated(n))

    def test_overestimate_under_limit_is_skipped_but_elsewhere_reported(self):
        child = rp.node("Seq Scan on t")
        child.update(plan_rows=100000, rows=10, loops=1, time=1.0)
        top = rp.node("Limit")
        top.update(plan_rows=10, rows=10, loops=1, time=1.0, children=[child])
        self.assertEqual(rp.findings(top), [])
        top["label"] = "Aggregate"
        top["join"] = "Aggregate"
        self.assertEqual([f["confidence"] for f in rp.findings(top)], ["medium"])


class Cli(unittest.TestCase):
    def test_json_output_and_bad_input(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(rp.main([os.path.join(FIX, "hash_spill.json"), "--json"]), 0)
        self.assertEqual(json.loads(out.getvalue())["findings"][0]["kind"], "hash-spill")
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as f:
            f.write("ERROR:  relation \"orders\" does not exist\nLINE 1: select * from orders\n")
        try:
            with redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
                self.assertEqual(rp.main([f.name]), 2)
        finally:
            os.remove(f.name)


if __name__ == "__main__":
    unittest.main()
