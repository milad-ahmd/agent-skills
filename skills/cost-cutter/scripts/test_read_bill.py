import csv
import gzip
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from decimal import Decimal

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import read_bill as rb  # noqa: E402

SAMPLE = os.path.join(HERE, "fixtures", "focus_sample.csv")  # real FOCUS 1.0 rows, see fixtures/README.md
COLS = ["BilledCost", "EffectiveCost", "BillingCurrency", "ChargeCategory", "ChargeClass", "ChargePeriodStart",
        "ChargePeriodEnd", "BillingPeriodStart", "ServiceProviderName", "ServiceName", "ServiceCategory",
        "SubAccountName", "RegionId", "ResourceId", "ResourceName", "Tags", "CommitmentDiscountId",
        "CommitmentDiscountName", "CommitmentDiscountStatus"]


def bill(rows, cols=COLS):
    out = []
    for r in rows:
        d = dict.fromkeys(cols, "")
        d.update(r)
        out.append({k: v for k, v in d.items() if k in cols})
    return out


def usage(month, service, cost, day="10", **kw):
    nxt = rb.next_month(month)
    r = {"BilledCost": str(cost), "EffectiveCost": str(cost), "BillingCurrency": "USD", "ChargeCategory": "Usage",
         "ChargePeriodStart": "%s-%s 00:00:00" % (month, day), "ChargePeriodEnd": nxt + " 00:00:00",
         "BillingPeriodStart": month + "-01 00:00:00", "ServiceProviderName": "AWS", "ServiceName": service,
         "ServiceCategory": "Compute", "ResourceId": "i-1", "Tags": '{"team": "web"}'}
    r.update(kw)
    return r


def r6(*values):
    return tuple(round(v, 6) for v in values)  # sqlite3 printf('%.6f') rounding


def run(rows, basis="billed"):
    return rb.analyse(iter(bill(rows)), basis)["currencies"]


class RealSample(unittest.TestCase):
    """Expected numbers come from sqlite3 over the same CSV, not from this script."""

    @classmethod
    def setUpClass(cls):
        cls.r = rb.analyse(rb.read([SAMPLE]))["currencies"]

    def test_totals_match_sqlite(self):
        usd = self.r["USD"]
        self.assertEqual(usd["rows"], 262)
        self.assertEqual(r6(usd["billed"], usd["effective"], usd["spend"]),
                         r6(Decimal("-15.380776"), Decimal("-19.320036"), Decimal("18.534880")))

    def test_credits_are_listed_apart_from_services(self):
        usd = self.r["USD"]
        self.assertEqual(usd["breakdowns"]["service"][0]["name"], "Microsoft · Virtual Machines")
        self.assertEqual(r6(usd["breakdowns"]["service"][0]["cost"]), r6(Decimal("10.263753")))
        self.assertTrue(all(i["share"] <= 1 for i in usd["breakdowns"]["service"]))
        self.assertIn(("Credit", r6(Decimal("-32.388917"))), [(c["name"], r6(c["cost"])) for c in usd["charges"]])

    def test_lowercase_values_count_as_the_same(self):
        names = [c["name"] for c in self.r["USD"]["charges"]]
        self.assertEqual(len(names), len(set(names)))  # "usage" folded into "Usage"

    def test_untagged_share(self):
        u = self.r["USD"]["untagged"]
        self.assertEqual(r6(u["cost"], u["of"]), r6(Decimal("0.275983"), Decimal("16.200326")))

    def test_rows_with_no_currency_are_kept_apart(self):
        self.assertEqual(self.r["(no currency)"]["rows"], 4)

    def test_unused_row_with_zero_cost_is_not_a_finding(self):
        self.assertEqual(self.r["USD"]["findings"], [])

    def test_month_long_tax_rows_do_not_make_the_sampled_month_complete(self):
        usd = self.r["USD"]  # the 6 real Tax rows span September; the sampled daily rows stop before its last day
        self.assertEqual([(m["month"], m["complete"]) for m in usd["months"]],
                         [("2024-03", False), ("2024-09", False), ("2024-10", False)])
        self.assertIsNone(usd["compared"])


class Months(unittest.TestCase):
    def test_movers_compare_the_last_two_complete_months(self):
        rows = [usage("2026-08", "EC2", 100), usage("2026-09", "EC2", 400), usage("2026-09", "S3", 50),
                usage("2026-10", "EC2", 5, ChargePeriodEnd="2026-10-03 00:00:00")]  # October is partial
        c = run(rows)["USD"]
        self.assertEqual(c["compared"], ["2026-08", "2026-09"])
        self.assertEqual([(m["name"], m["change"]) for m in c["movers"]], [("AWS · EC2", 300), ("AWS · S3", 50)])
        self.assertFalse(c["months"][-1]["complete"])

    def test_credits_that_end_show_as_a_mover(self):
        rows = [usage("2026-08", "EC2", 100), usage("2026-08", "EC2", -80, ChargeCategory="Credit"),
                usage("2026-09", "EC2", 100)]
        movers = run(rows)["USD"]["movers"]
        self.assertEqual([(m["name"], m["change"]) for m in movers], [("Credit", 80)])

    def test_a_month_long_tax_row_does_not_make_a_partial_month_complete(self):
        rows = [usage("2026-08", "EC2", 100, ChargePeriodStart="2026-08-31 00:00:00"),
                usage("2026-09", "EC2", 50, ChargePeriodStart="2026-09-02 00:00:00", ChargePeriodEnd="2026-09-03 00:00:00"),
                usage("2026-09", "EC2", 5, ChargeCategory="Tax", ChargePeriodStart="2026-09-01 00:00:00")]
        c = run(rows)["USD"]
        self.assertEqual([m["complete"] for m in c["months"]], [True, False])
        self.assertIsNone(c["compared"])

    def test_monthly_rows_only_still_count_as_complete(self):
        rows = [usage("2026-08", "EC2", 100, ChargePeriodStart="2026-08-01 00:00:00"),
                usage("2026-09", "EC2", 150, ChargePeriodStart="2026-09-01 00:00:00")]
        self.assertEqual(run(rows)["USD"]["compared"], ["2026-08", "2026-09"])

    def test_december_rolls_into_next_year(self):
        self.assertEqual(rb.next_month("2026-12"), "2027-01-01")

    def test_effective_basis_groups_by_charge_period(self):
        rows = [usage("2026-08", "EC2", 100, BillingPeriodStart="2026-09-01 00:00:00")]
        self.assertEqual(run(rows)["USD"]["months"][0]["month"], "2026-09")
        self.assertEqual(run(rows, "effective")["USD"]["months"][0]["month"], "2026-08")


class Findings(unittest.TestCase):
    def test_unused_commitment(self):
        rows = [usage("2026-09", "EC2", 70, CommitmentDiscountName="sp-1", CommitmentDiscountStatus="Used"),
                usage("2026-09", "Savings Plans", 0, EffectiveCost="30", ResourceId="",
                      CommitmentDiscountName="sp-1", CommitmentDiscountStatus="unused")]
        f = run(rows)["USD"]["findings"]
        self.assertEqual([(x["kind"], x["confidence"], x["unused"], x["share"]) for x in f],
                         [("unused-commitment", "high", Decimal(30), 0.3)])


    def test_commitments_with_the_same_name_stay_apart(self):
        rows = [usage("2026-09", "RI", 0, EffectiveCost="10", CommitmentDiscountId="ri-1", CommitmentDiscountName="prod",
                      CommitmentDiscountStatus="Unused"),
                usage("2026-09", "RI", 0, EffectiveCost="5", CommitmentDiscountId="ri-2", CommitmentDiscountName="prod",
                      CommitmentDiscountStatus="Unused")]
        f = run(rows)["USD"]["findings"]
        self.assertEqual([x["commitment"] for x in f], ["prod (ri-1)", "prod (ri-2)"])

    def test_top_does_not_cut_charge_categories(self):
        rows = [usage("2026-09", "EC2", 10), usage("2026-09", "EC2", 1, ChargeCategory="Tax"),
                usage("2026-09", "EC2", -2, ChargeCategory="Credit")]
        self.assertEqual(len(rb.analyse(iter(bill(rows)), top=1)["currencies"]["USD"]["charges"]), 3)

    def test_unused_under_a_cent_is_noise(self):
        rows = [usage("2026-09", "EC2", 0, EffectiveCost="0.001", CommitmentDiscountName="sp-1", CommitmentDiscountStatus="Unused")]
        self.assertEqual(run(rows)["USD"]["findings"], [])


class Input(unittest.TestCase):
    def test_currencies_are_never_added(self):
        rows = [usage("2026-09", "EC2", 10), usage("2026-09", "EC2", 20, BillingCurrency="EUR")]
        r = run(rows)
        self.assertEqual((r["USD"]["billed"], r["EUR"]["billed"]), (10, 20))

    def test_null_spellings_and_bad_numbers(self):
        rows = [usage("2026-09", "EC2", 10, Tags="NULL", ResourceName="null"), usage("2026-09", "EC2", "n/a")]
        c = run(rows)["USD"]
        self.assertEqual((c["bad_rows"], c["untagged"]["share"]), (1, 1.0))
        self.assertEqual(c["breakdowns"]["resource"][0]["name"], "i-1")

    def test_no_tags_column_means_unknown_not_untagged(self):
        cols = [c for c in COLS if c != "Tags"]
        r = rb.analyse(iter(bill([usage("2026-09", "EC2", 10)], cols)))
        self.assertIsNone(r["currencies"]["USD"]["untagged"])

    def write(self, text, suffix=".csv", encoding="utf-8"):
        f = tempfile.NamedTemporaryFile("wb", suffix=suffix, delete=False)
        data = text.encode(encoding)
        f.write(gzip.compress(data) if suffix.endswith(".gz") else data)
        f.close()
        self.addCleanup(os.remove, f.name)
        return f.name

    def csv_text(self, rows):
        out = io.StringIO()
        w = csv.DictWriter(out, COLS)
        w.writeheader()
        w.writerows(bill(rows))
        return out.getvalue()

    def test_bom_and_gzip_are_read(self):
        text = self.csv_text([usage("2026-09", "EC2", 10)])
        for path in (self.write(text, encoding="utf-8-sig"), self.write(text, ".csv.gz")):
            with self.subTest(path):
                self.assertEqual(rb.analyse(rb.read([path]))["currencies"]["USD"]["billed"], 10)

    def test_split_export_is_summed(self):
        a = self.write(self.csv_text([usage("2026-09", "EC2", 10)]))
        b = self.write(self.csv_text([usage("2026-09", "EC2", 5)]))
        self.assertEqual(rb.analyse(rb.read([a, b]))["currencies"]["USD"]["billed"], 15)

    def test_cost_explorer_csv_is_rejected(self):
        path = self.write('"Service","EC2-Instances($)","S3($)"\n"Service total","123.4","5.6"\n')
        err = io.StringIO()
        with redirect_stderr(err), redirect_stdout(io.StringIO()):
            self.assertEqual(rb.main([path]), 2)
        self.assertIn("missing BilledCost", err.getvalue())

    def test_cli_text_and_json(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(rb.main([SAMPLE]), 0)
        self.assertIn("Billed Cost (invoice)", out.getvalue())
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(rb.main([SAMPLE, "--json", "--cost", "effective", "--top", "3"]), 0)
        r = json.loads(out.getvalue())
        self.assertEqual((r["cost_column"], len(r["currencies"]["USD"]["breakdowns"]["service"])), ("EffectiveCost", 3))


if __name__ == "__main__":
    unittest.main()
