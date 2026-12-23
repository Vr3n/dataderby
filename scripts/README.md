# Operator scripts

| Script | Purpose |
|---|---|
| `eval_v1.py` | Deterministic 13-check V1 eval lever. Creates fresh SQLite/DuckDB stores under `--out`, exercises lifecycle, identity, analytics, metrics, worker artifact and live parser/replay contracts, and writes `eval_report.json`. Exits non-zero on any failed check. |
| `benchmark_phase0.py` | Repeatable synthetic 250-match benchmark; with `--production-duckdb <path>` copies the production DuckDB to a temp dir and replays its standings snapshots through the current contract. Never modifies the source DB. |

The earlier demo scripts (`mock_phase1.py`, `live_phase1_run.py`) were removed
after their production-relevant parsers and live fetch seam moved into
`src/dataderby/`. They remain in git history at commit `c4c175d` for historical
reports; production code must not import from `scripts/`.
