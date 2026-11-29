# Sources

What `scripts/read_plan.py` relies on, checked against the PostgreSQL 17 documentation (postgresql.org, November 2026). Add a row here before adding a finding.

## How EXPLAIN numbers are read

| Rule | Source and what it says |
|---|---|
| Rows and time are per loop | https://www.postgresql.org/docs/17/using-explain.html (14.1.2): when a node runs more than once, `loops` is the number of executions and "the actual time and rows values shown are averages per-execution"; multiply by loops for the total. Checked on a real plan: a parallel seq scan over 1,000,000 rows shows `Rows Removed by Filter: 333333` with `loops=3`, so "Rows Removed" is per loop too |
| Parallel time is not multiplied | Seen in real plans: under Gather, each worker's per-loop time is wall-clock that overlaps the others, so the script uses it as-is. Marked "approximate" in the output |
| LIMIT stops children early | Same page (14.1.1): costs and row estimates assume the node runs to completion, but "a node's parent node might stop short of reading all available rows (see the LIMIT example)". The script therefore never reports "fewer rows than estimated" under a Limit, a Merge Join, or a semi or anti join |
| Rows Removed by Filter | Same page: the line "only appears when at least one scanned row ... is rejected by the filter condition" |
| Estimates come from statistics | https://www.postgresql.org/docs/17/planner-stats.html: the planner estimates from `pg_class.reltuples`/`relpages` and the samples `ANALYZE` takes |
| Sorts and hashes spill past work_mem | https://www.postgresql.org/docs/17/runtime-config-resource.html: `work_mem` is the memory a sort or hash table uses "before writing to temporary disk files"; hash-based operations may use `work_mem × hash_mem_multiplier` (default 2.0) |
| Heap fetches in an index-only scan | https://www.postgresql.org/docs/17/indexes-index-only-scans.html: the scan checks the visibility map bit for each heap page; "if it's not set, the heap entry must be visited" |
| EXPLAIN options and ANALYZE runs the query | https://www.postgresql.org/docs/17/sql-explain.html |

## Thresholds (this script's heuristics, not PostgreSQL rules)

| Finding | Threshold |
|---|---|
| misestimate | 10× or more off, on a node with at least 1,000 rows estimated or actual; reported only where it starts (not on every parent it spreads to) |
| filter-discards | 10,000 or more rows removed in all, and 90% or more of the rows read |
| repeated-scan | a non-parallel seq scan with 10 or more loops reading 100,000 or more rows in all |
| heap-fetches | 1,000 or more heap fetches, and at least 10% of the rows returned |

## How it was tested

- 14 plans captured from PostgreSQL 17 on pgbench data (scale 10), JSON and text: healthy lookups and joins give no findings; each induced problem (dropped index, `work_mem = 64kB`, stale statistics, a correlated subquery, updates without VACUUM) gives its own finding and no other. These are the fixtures in `scripts/fixtures/`.
- All 421 plans in PostgreSQL's own regression test outputs (`src/test/regress/expected/` for explain, aggregates, partition_prune, subselect, with and incremental_sort, REL_17_STABLE): every `->` line became a node, no crashes, no findings.
