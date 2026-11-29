# Sources

What `scripts/read_bill.py` relies on. It was checked against the FOCUS specification v1.4 (github.com/FinOps-Open-Cost-and-Usage-Spec/FOCUS_Spec, tag `v1.4`) and the providers' export docs in November 2026. Add a row here before adding a finding.

## How the bill is read

| Rule | Source and what it says |
|---|---|
| Billed Cost is the invoice | FOCUS `BilledCost`: the cost "as invoiced by the invoice issuer in a given billing period"; the sum per invoice must match the invoice within a rounding tolerance |
| Effective Cost is amortized | FOCUS `EffectiveCost`: includes "amortized portions of prepayments", and is 0 on a purchase that covers other charges. The two totals can differ, so the script prints both and never works out one from the other. In the FinOps sample they differ by 512.32 USD, and some anonymized rows break the equal-cost rule (Standard usage with BilledCost 0.0000008 and EffectiveCost 0) |
| Months follow the matching period | `BilledCost` belongs to a billing period (`BillingPeriodStart`), `EffectiveCost` to a charge period (`ChargePeriodStart`). In the FinOps sample, 37 rows were charged in September and billed in October |
| Charge categories | FOCUS `ChargeCategory`: Usage, Purchase, Tax, Credit, Adjustment. Credits are their own rows, so the script lists them apart from services, and shares are of usage and purchases |
| Corrections | FOCUS `ChargeClass` "Correction": a change to "a previously closed billing period". The script counts these rows |
| Unused commitments | FOCUS `CommitmentDiscountStatus`: "Unused" when "the charge represents the unused portion" of a commitment discount. The script reports Effective Cost for these, because a prepaid commitment's unused part has Billed Cost 0 |
| Tags | FOCUS `Tags`: a JSON object, which may be null. Untagged share is counted only over rows with a `ResourceId`, since tax and credits can't be tagged |
| Provider column | `ServiceProviderName` from FOCUS 1.3; `ProviderName` was removed in 1.4. The script reads either |
| Currencies | Every cost column "MUST be denominated in the BillingCurrency"; the script never adds different currencies |
| AWS export | docs.aws.amazon.com/cur/latest/userguide/table-dictionary-focus-1-2-aws.md ("FOCUS 1.2 with AWS columns") and dataexports-create-standard.html (file formats: Parquet, gzip text/csv, zip text/csv) |
| Azure export | learn.microsoft.com/azure/cost-management-billing/dataset-schema/cost-usage-details-focus: versions 1.0-preview, 1.0, 1.0r2 and 1.2-preview; 1.0r2 adds seconds to dates; `CommitmentDiscountStatus` is "Currently null/empty" in 1.2-preview, so the finding can't fire there |
| Google Cloud export | docs.cloud.google.com/billing/docs/how-to/export-data-bigquery-tables/focus-export: a BigQuery table, in Preview. Per its conformance notes, tags are in `x_Tags` and commitment status isn't provided, so the script reports no untagged share when there is no `Tags` column |

## Choices (this script's, not FOCUS rules)

| Choice | Why |
|---|---|
| A month is complete when its charges run to the next month's first day (`ChargePeriodEnd`) | So a partial current month is never compared with a full one. This works for hourly, daily and monthly rows |
| Movers compare the last two complete months | Fewer than two complete months means no comparison |
| Unused commitments under one cent are ignored | Microsoft's sample has an unused amount of 0.001 USD |
| `NULL`, `null` and empty are all null; enum values are case-insensitive | Both occur in the FinOps sample (`usage`, `standard`, `NULL`, `""`) |

## How it was tested

- **FinOps Foundation FOCUS 1.0 sample**: anonymized real AWS, Azure, Google Cloud and Oracle data, CC BY 4.0, from github.com/FinOps-Open-Cost-and-Usage-Spec/FOCUS-Sample-Data.
  - The 1,000, 10,000 and 100,000 row files all read without errors.
  - Totals, the top service, credits and untagged spend for the 100,000 rows matched sqlite3 queries over the same CSV.
  - The fixture `scripts/fixtures/focus_sample.csv` is 266 unchanged rows of it, with expected numbers taken from sqlite3.
- **Microsoft's Azure FOCUS 1.0 sample export**: `EA-Cost-FOCUS_1.0.csv` in github.com/microsoft/finops-toolkit, MIT licence, 204 MB with 135,272 rows. It read in 2.6 s using 14 MB of memory. Totals, unused and used commitments, untagged spend and the top service matched sqlite3.
- **Synthetic only**: these real samples each cover a single month and have no unused commitment worth a cent. So month-to-month changes, the unused-commitment finding and several currencies in one file are tested on small hand-made bills in `test_read_bill.py`.
