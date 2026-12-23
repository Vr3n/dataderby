# Phase 0 hardening: strict contracts, failure boundaries, post-match scheduling

**Status:** complete
**Date:** 2026-12-22
**Decision:** `docs/adr/0001-local-only-sqlite-duckdb.md`
**Input:** `plans/WhoScored V1 Phase 0 Hardening Brief.html` + owner clarification 2026-12-22 (post-match only, extra-time aware scheduling)

## Goal

Close the Swarm 4 correctness and operational findings on the offline local-only
core before wiring the live Patchright fetcher: strict payload contracts (F1),
failure classification and post-commit safety (F2), a supported failed-job
requeue path (F3), fixed-width UTC kickoff normalization and cwd-independent raw
paths (F4), separated counters with post-match extra-time scheduling (H3,
updated by owner clarification), decoupled match/standings payloads (H4), and
explicit single-writer lock/exit-code/status behavior (OPS-1). Also capture
repeatable performance and storage metrics to compare against the existing
production data.

## What changed

| File | Change | Why |
|---|---|---|
| `sql/001_sqlite_ops.sql` | Replaced `attempts` with `fetch_attempts`, `parse_attempts`, `extra_time_checks`; kept WAL, status CHECK, due index | Separate fetch retries, parse retries, and post-match extra-time reschedules |
| `src/dataderby/models.py` | `extra="forbid"` on all models; `schema_version: Literal[1]`; `MatchPayload.players` min_length=1; removed standings from `MatchPayload`; added `StandingsRow` + `StandingsPayload` with `MIN_STANDINGS_ROWS=10` and unique-team validation | Reject empty/drifted payloads before landing and prevent partial standings wiping a league slice |
| `src/dataderby/timeutil.py` | Strict fixed-width UTC seconds formatter/parser (`YYYY-MM-DDTHH:MM:SSZ`), rejects naive/invalid timestamps | Deterministic lexical ordering of kickoff and scheduling timestamps |
| `src/dataderby/settings.py` | Absolute resolved `data_dir`; `max_parse_attempts=3`, `parse_retry_backoff_seconds=60`, `full_time_minutes=90`, `half_time_minutes=15`, `post_match_buffer_minutes=5`, `max_extra_time_checks=3`, `worker_lock_path`, `initial_post_match_offset_minutes` | Centralize Phase 0 policy and path independence |
| `src/dataderby/ops.py` | Atomic transitions for fetch/parse/defer counters; normalize kickoff UTC; initial `next_check_at = kickoff + 110 min`; `retry_parse`, `fail_parse`, `reschedule_extra_time`, `mark_match_timeout`, `requeue`, `requeue_all_failed`, terminal guards, `list_failed_jobs`; legacy v0.1 schema detection; hardened COMMIT/ROLLBACK | Implement Phase 0 state machine and safe operator recovery |
| `src/dataderby/bronze.py` | `land_raw(data_dir, ...)` returns absolute + POSIX relative path; strict validator runs before writing; `resolve_raw_path` resolves against `data_dir` and blocks traversal/absolute paths | cwd-independent raw evidence and validation before Bronze |
| `src/dataderby/analytics.py` | `upsert_match` touches only `player_match_stats`; new `upsert_standings` for validated full-table `StandingsPayload`; commit wrapper with rollback preserving original exception; `failure_counts` excludes `extra_time_wait`, `stale_lease`, `manual_requeue` | Decouple match/standings, harden transactions, keep operational codes out of failure metrics |
| `src/dataderby/pipeline.py` | Permanent vs transient parse error classification; parse retry budget; split DuckDB COMMIT / SQLite `mark_parsed` boundary (bookkeeping failure leaves `fetched`, never `failed`); post-match `not_finished` scheduling from extra minutes/phases; cap → `match_timeout`; OS `worker_lock` around `run_due` | F2/F3/H3/OPS-1 correctness and crash recovery |
| `src/dataderby/cli.py` | `requeue --match-id ...` / `--all-failed`; lock contention exit 5 with clear message; non-zero exit on terminal failures; status JSON `failed_jobs` with `last_error`; invalid kickoff/missing payload dir exit 4 | Operator recovery and truthful CLI feedback |
| `tests/test_models.py`, `test_timeutil.py`, `test_ops.py`, `test_bronze_landing.py`, `test_analytics.py`, `test_pipeline_local.py`, `test_cli_local.py`, `test_settings.py` | New/updated trap and fault-injection tests; 77 tests total | Pin every Phase 0 contract and failure boundary |
| `scripts/benchmark_phase0.py`, `scripts/README.md` | Repeatable synthetic 250-match benchmark + optional read-only production standings replay (copies DB to temp) | Track performance/storage for production comparison |
| `docs/reports/v1-phase0-hardening.md` | This report | Required documentation + evidence |
| `README.md`, `docs/reports/README.md`, `docs/reports/v1-local-architecture.md`, `docs/design/project-structure.md` | Updated status, index, deviations/test matrix, layout | Keep docs consistent with implemented Phase 0 |
| `docs/adr/0001-local-only-sqlite-duckdb.md`, `docs/research/whoscored-source-contract.md`, `docs/reports/v1-local-review.html`, `docs/reports/v1-beginner-visual-primer.html`, `docs/reports/v1-phase0-hardening-field-guide.html`, `docs/reports/v1-napkin-math.md` | Post-match/extra-time scheduling clarification; Phase 0 plan/field guide alignment | Supersede the brief's 24-live-deferral policy per owner clarification |

## Design decisions

- **Post-match only (owner clarification, supersedes brief H3 live deferral policy).** Never scrape a live match. Initial `next_check_at = kickoff + 90' play + 15' half-time + 5' buffer` (110 minutes; configurable). If the page reports not finished, read extra-time minutes (`90+4` → 4) or phase (`extra_time` → 30 min, `penalties` → 15 min), schedule `next_check_at = now + remaining + buffer`, increment `extra_time_checks` only, and roll back the claim's `fetch_attempts`. Cap at 3 reschedules; the next unfinished check marks `failed` with `match_timeout`. No 10-minute live polling loop.
- **Strict contracts before Bronze and during parse.** `MatchPayload`/`StandingsPayload` reject extra fields, missing/wrong `schema_version`, empty players, partial standings (<10 rows), duplicate teams, and non-finite values. Strict validation runs before `land_raw` and again from verified raw bytes during parse.
- **Failure classification.** `ValidationError`/payload `ValueError`/checksum mismatch fail immediately; DuckDB IO/transaction errors, SQLite operational errors, `OSError`, and timeouts are transient parse retries up to `max_parse_attempts=3` with exponential backoff while staying `fetched`. Unknown/constraint errors fail loudly.
- **Post-commit safety.** Once DuckDB `COMMIT` succeeds, a failure in `ops.mark_parsed` returns `parse_bookkeeping_pending` and leaves the job `fetched`; it never calls `mark_failed`. Restart re-upserts idempotently and finishes `mark_parsed`.
- **Standings decoupling.** Match parsing never touches `standings_snapshots`. Standings only enter through `AnalyticsStore.upsert_standings(StandingsPayload, ...)`, which deletes and replaces one validated full-table `(competition, season, snapshot_date)` slice.
- **Explicit single-writer lock.** `data_dir/.worker.lock` is acquired non-blocking with stdlib OS locking (`msvcrt` on Windows, `fcntl` on POSIX) around `run_due`; contention raises `WorkerLocked` and CLI exits 5 without opening/touching DuckDB.
- **Legacy v0.1 ops schema is rejected.** If an existing `ops.sqlite3` has the old `attempts` column, `OpsStore` raises a clear RuntimeError instructing backup/rebuild instead of silently running against a stale schema.

### Rejected alternatives

- **Keep the brief's 24-live-deferral/10-minute polling loop.** Explicitly superseded by the owner: no live scraping; unfinished matches reschedule from displayed extra time.
- **Partial standings upsert or overwrite without full-table validation.** Rejected because a match-sized standings payload would prune unrelated league rows.
- **Broad catch-all marking parse errors failed.** Rejected because transient DuckDB locks and post-commit SQLite bookkeeping errors would corrupt state.
- **Implicit DuckDB file lock as the only concurrency guard.** Rejected; explicit OS lock gives clean exit 5 and avoids touching DuckDB.
- **Store absolute raw paths.** Rejected; relative POSIX paths resolved against absolute `data_dir` survive working-directory changes and OS differences.
- **Migrate old v0.1 ops DB automatically in Phase 0.** No production ingestion exists on the new ops schema; rejecting legacy schema with a clear message avoids silent data loss. Legacy production `dataderby.duckdb`/`fixtures.sqlite3` are separate old-grain artifacts and were only inspected via copies.

## Test matrix

| Test area | Pins |
|---|---|
| `tests/test_models.py` (10) | Valid match/standings; empty players, unknown field on payload/player, missing/wrong schema_version, NaN measure; complete table accepted; partial table, extra field, duplicate team, missing required row field rejected |
| `tests/test_timeutil.py` (5) | Fixed-width UTC seconds; offsets normalize; naive/invalid rejected; round-trip |
| `tests/test_ops.py` (18) | WAL/busy_timeout/foreign_keys/new columns; idempotent enqueue + initial post-match schedule; mixed-offset chronological order; invalid/naive kickoff rejected; claim ordering/fetched priority/parse backoff; stale lease; extra-time reschedule rollback + counter; match timeout; parse retry/fail counters; fetch retry/failure; requeue one/all + resets + `manual_requeue`; non-failed/unknown rejected; terminal guards; legacy schema rejected |
| `tests/test_bronze_landing.py` (7) | Atomic landing + relative POSIX path; gate/invalid JSON rejected; strict validator before write; no overwrite; checksum verify; cwd-independent resolve + traversal/absolute rejection; atomic replace |
| `tests/test_analytics.py` (9) | Schema idempotent; match upsert idempotent + pruning; match never touches standings; standings slice replace/prune; latest view; COMMIT failure rollback preserves original exception; failure_counts excludes operational codes; literal escaping; unknown table |
| `tests/test_pipeline_local.py` (18) | Valid flow; crash after fetched resumes parse; crash after DuckDB commit idempotent; post-commit mark_parsed failure stays fetched and recovers; transient parse retry/success; retry exhaustion; extra-time reschedule 90+4 → +9 min; extra-time phase 30+buffer; cap → `match_timeout`; invalid payload rejected before Bronze; checksum failure keeps raw; fetch backoff/max attempts; stale reset + queue; different cwd resolves raw; worker lock contention; directory fetcher classification |
| `tests/test_cli_local.py` (6) | init/enqueue/process/status JSON; terminal failure exit 1 + `failed_jobs`/`last_error`; requeue specific/all; lock held exit 5; missing payload dir exit 4; invalid kickoff exit 4 |
| `tests/test_settings.py` (4) | Absolute derived paths + worker lock; post-match defaults (90+15+5=110, parse=3, extra=3); invalid policy rejected; frozen |

Deliberately not tested in Phase 0: live Patchright scraping/DOM parsing/browser lifecycle (Phase 1 non-goal), actual HTTP 403/429 behavior, and multi-hour scheduled operation. Those remain Phase 1 integration work.

## Evidence

### Verification gates (exact)

```text
$ uv run ruff format --check
35 files already formatted

$ uv run ruff check
All checks passed!

$ uv run mypy
Success: no issues found in 20 source files

$ uv run mypy main.py
Success: no issues found in 1 source file

$ uv run pytest -q
77 passed in 10.54s

$ uv lock --check
Resolved 22 packages in 1ms

$ uv sync --frozen
Checked 22 packages in 3ms
```

No new dependencies were added; `pyproject.toml`/`uv.lock` remain at 22 resolved packages.

### Performance and storage metrics

Repeatable benchmark command:

```text
uv run python scripts/benchmark_phase0.py --production-duckdb data/dataderby.duckdb
```

**Phase 0 synthetic workload** — 250 matches × 22 players = 5,500 player rows
through enqueue → Bronze atomic landing → SQLite events → DuckDB upsert →
`parsed` (temp directory):

| Metric | Phase 0 result | Previous local pre-Phase 0 synthetic run |
|---|---:|---:|
| Elapsed | 16.67 s | 19.93 s |
| Per match | 66.68 ms | 79.73 ms |
| Player rows | 5,500 | 5,500 |
| Ops DB | 176,128 B (176 KB) | 196,608 B (192 KB) |
| Analytics DB | 798,720 B (799 KB) | 1,323,008 B (1.32 MB, included 20 standings rows/match) |
| Bronze | 591,250 B (591 KB) | 1,547,000 B (1.55 MB, included standings JSON) |
| Total temp footprint | 1,566,098 B (1.57 MB) | 3,066,616 B (3.07 MB) |

The per-match write path is ~67 ms, negligible against the 10–20 s network
budget. The previous run included standings in each match payload; Phase 0's
smaller match payload/Bronze is expected.

**Production baseline (read-only copy of existing `data/`, untouched):**

| Asset | Size / rows |
|---|---:|
| Total `data/` | 147,830,882 B (147.83 MB) across 5,147 files |
| `data/dataderby.duckdb` | 21,508,096 B (21.51 MB); 25 tables/views |
| Old DuckDB facts | 135 `competition_snapshot`, 3,023 `fact_team_snapshot`, 1,800 `fact_standings_snapshot`, 295 stages/teams dims 348, 210 ingestion runs, 2,430 raw captures, 4,144 fixtures, 12 competitions |
| `data/fixtures.sqlite3` | 1,937,408 B (1.94 MB); 12 competitions, 4,144 fixtures |
| `data/raw/` | 110,227,228 B (110.23 MB) across 4,860 files |
| `data/live-audit*`, `silver`, `fixtures`, `logs`, `dagster` | 6.57 MB / 5.42 MB / 46 KB / 1.43 MB / 73 KB / 620 KB |

**Production standings replay through Phase 0 contract** (copied production
DuckDB → `StandingsPayload` → `upsert_standings`; source never modified):

| Metric | Result |
|---|---:|
| Source production DuckDB | 21,508,096 B |
| Source standings rows | 1,800 |
| Validated snapshots | 89 (snapshots with a league table; 18–36 rows each) |
| Distinct competition/season/day slices | 89 |
| Rows after daily upsert | 1,800 |
| Elapsed | 2.085 s |
| Per snapshot | 23.42 ms |
| New Phase 0 analytics DB | 798,720 B (799 KB) |

All production standings snapshots passed `StandingsPayload` validation
(minimum 18 rows ≥ `MIN_STANDINGS_ROWS=10`), proving the full-table contract
accepts real production shapes while rejecting the partial-match case. The old
production artifacts are a different grain (stage/team snapshots) and were not
mutated or migrated.

## Deviations and open items

- **Phase 1.0 probe corrections (2026-12-22):** after the read-only probe
  (`v1-phase1.0-probe.md`) the plan was corrected: initial check becomes
  kickoff + **125 min** (was 110), unfinished matches use structured
  `matchCentreData` status + fixed 10-minute deferral (not DOM extra-time
  strings), live Bronze stores raw source HTML before parsing, and V1 standings
  remain Overall-only. The current Phase 0 defaults (110 min, extra-minute
  scheduling, canonical-payload Bronze) remain until Phase 1.1 updates the core
  and tests; no Phase 1.1 code was written during the probe.
- **Live Patchright adapter / scheduler remains Phase 1.** Phase 0 stays
  offline-only; `DirectoryFetcher` and injected fetchers exercise the core.
  The post-match extra-time scheduling contract is implemented in the core;
  the live fetcher must extract displayed extra time / phase and return
  `FetchResult(kind="not_finished", extra_minutes=..., phase=...)`.
- **Brief H3 live-deferral policy is superseded** by owner clarification
  2026-12-22 (no live scraping; post-match only; `extra_time_checks` cap 3 →
  `match_timeout`). The brief file itself was left as historical input; ADR,
  source contract, review, primer, field guide, and this report record the
  clarification.
- **Standings completeness floor** is `MIN_STANDINGS_ROWS = 10`; production
  observed 18–36 rows. Tighten with expected team counts when the competition
  registry is wired in Phase 1.
- **No standings CLI command in Phase 0.** `AnalyticsStore.upsert_standings`
  is the API; the Phase 1 live adapter will call it for full-table payloads.
- **Legacy local `ops.sqlite3`** with `attempts` is rejected with a clear
  error; no production data used the new ops schema yet. Existing old-grain
  production `dataderby.duckdb`/`fixtures.sqlite3` remain untouched.
- **`max_attempts`** remains the fetch retry cap (default 5); parse retries use
  `max_parse_attempts` (default 3); extra-time reschedules use
  `max_extra_time_checks` (default 3).

## Risks and mitigations

| Risk | Mitigation |
|---|---|
| Live fetcher returns wrong extra-time minutes/phase | Phase 1 probe + tests; default fallback is buffer-only reschedule; cap 3 → `match_timeout`; no polling loop |
| Partial standings payload wipes league | Strict `StandingsPayload` min 10 rows + unique teams + separate `upsert_standings`; match path cannot touch standings |
| Post-commit SQLite failure marks committed data failed | Split boundary + fault-injection test; leaves `fetched`, recovers idempotently |
| Concurrent scheduled runs overlap | Explicit `.worker.lock`; lock contention exits 5 before touching DuckDB |
| Old local ops DB schema mismatch | Detected and rejected with backup/rebuild instruction |
| Performance regression vs production baseline | `scripts/benchmark_phase0.py` reproducible metrics; per-match ~67 ms and production standings replay ~23 ms/snapshot recorded |

## Reviewer checklist

- [x] F1 strict contracts + validation before Bronze and during parse.
- [x] F2 failure classification, parse retry budget, post-commit safety, rollback.
- [x] F3 requeue one/all + terminal guards + CLI.
- [x] F4 fixed-width UTC kickoff + absolute `data_dir` + relative POSIX raw paths.
- [x] H3 (updated) separate counters + post-match extra-time scheduling + cap + failure_counts filter.
- [x] H4 decoupled `MatchPayload` / `StandingsPayload`; match never touches standings.
- [x] OPS-1 busy_timeout/foreign_keys, OS lock, exit codes, status failed_jobs.
- [x] All required trap/fault tests added; 77 tests pass.
- [x] Performance/storage metrics captured and production data tested via read-only copy.
- [x] No live scraping, cloud code, or new dependencies added.
- [x] Docs updated: report, index, README, architecture deviations, structure.

## References

- Brief: `plans/WhoScored V1 Phase 0 Hardening Brief.html`
- Field guide: `docs/reports/v1-phase0-hardening-field-guide.html`
- Review: `docs/reports/v1-local-review.html`
- Napkin math: `docs/reports/v1-napkin-math.md`
- ADR: `docs/adr/0001-local-only-sqlite-duckdb.md`
- Source contract: `docs/research/whoscored-source-contract.md`
- Benchmark: `scripts/benchmark_phase0.py`
