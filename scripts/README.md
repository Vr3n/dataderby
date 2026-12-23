# Operator scripts

| Script | Purpose |
|---|---|
| `eval_v1.py` | Deterministic 15-check V1 eval lever. Creates fresh SQLite/DuckDB stores under `--out`, exercises lifecycle, identity, analytics, metrics, worker artifact, live parser/replay and capture/checkpoint contracts, and writes `eval_report.json`. Exits non-zero on any failed check. |
| `benchmark_phase0.py` | Repeatable synthetic 250-match benchmark; with `--production-duckdb <path>` copies the production DuckDB to a temp dir and replays its standings snapshots through the current contract. Never modifies the source DB. |

The earlier demo scripts (`mock_phase1.py`, `live_phase1_run.py`) were removed
after their production-relevant parsers and live fetch seam moved into
`src/dataderby/`. They remain in git history at commit `c4c175d` for historical
reports; production code must not import from `scripts/`.

## Adding or changing a script

`scripts/` is an allowlisted operator surface, not a place for new modules.
Before adding a script:

1. Check whether the job belongs as a `dataderby` subcommand or a module in
   `src/dataderby/` instead. Reusable logic always belongs in `src/`.
2. Add the filename to `README` above and to `ALLOWED_SCRIPTS` in
   `tests/test_repository_structure.py`.
3. Expose `main()` and an `if __name__ == "__main__"` guard.
4. Run `uv run pytest -q tests/test_repository_structure.py` and the full
   quality gates.

Deleting a script means removing it from both places, migrating any still-used
logic into `src/dataderby/`, and updating doc links in the same commit.
