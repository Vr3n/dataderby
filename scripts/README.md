# Operator scripts

| Script | Purpose |
|---|---|
| `benchmark_phase0.py` | Repeatable Phase 0 synthetic 250-match benchmark; with `--production-duckdb <path>` copies the production DuckDB to a temp dir and replays its standings snapshots through the Phase 0 contract. Never modifies the source DB. |
