# V1 local-only rewrite: SQLite WAL + DuckDB + local Bronze

**Status:** complete
**Date:** 2026-12-22
**Decision:** `docs/adr/0001-local-only-sqlite-duckdb.md`
**Input:** `plans/WhoScored V1 Architecture Specification.html`

## Goal

Reset the repository to a clean local-only V1 implementation of the approved
WhoScored architecture: one worker, immutable local Bronze raw payloads, SQLite
WAL operational state with an append-only transition log, and DuckDB analytical
tables written by idempotent natural-key upserts. The reset removes the legacy
fixture-calendar, Dagster, season-snapshot, proxy, and cloud-oriented material
so the new implementation is the only pipeline in the tree. Done means the
local pipeline is executable, crash-safe at every cross-database boundary,
tested, and documented; live Patchright match-page acquisition is the explicit
next step.

## What changed

| File | Change | Why |
|---|---|---|
| `sql/001_sqlite_ops.sql` | New `scrape_jobs` + `scrape_job_events` schema, WAL, status check, due index | Operational state is one row per match plus immutable transition history |
| `sql/002_duckdb_analytics.sql` | New `player_match_stats`, `standings_snapshots`, `v_latest_standings` | Analytics schema follows the spec's natural keys with source-prefixed identifiers |
| `src/dataderby/ops.py` | New `OpsStore`: enqueue, claim, stale-lease reset, fetched/parsed/retry/defer/fail transitions | Every transition and its event share one `BEGIN IMMEDIATE` transaction |
| `src/dataderby/bronze.py` | New atomic `.tmp` → `fsync` → `os.replace` landing, SHA-256, gate/JSON validation, verified read | Raw is immutable evidence and safe against truncated writes |
| `src/dataderby/analytics.py` | New `AnalyticsStore`: literal multi-row upserts, explicit BEGIN/COMMIT/ROLLBACK, read-only SQLite attach, failure counts | Idempotent writes committed before SQLite advances to `parsed`; avoids per-value parameter binding cost |
| `src/dataderby/models.py` | New Pydantic payload contracts | Validate request bodies and canonical payload shape |
| `src/dataderby/pipeline.py` | New `process_one`, `run_due`, `DirectoryFetcher`, `FetchResult`, parse-and-commit recovery | Implements the spec's crash boundaries and live/retry/fail policy with an injectable fetcher |
| `src/dataderby/settings.py`, `timeutil.py` | New typed paths/retry policy and UTC helpers | Explicit configuration; fixed-width UTC timestamps for SQLite ordering |
| `src/dataderby/cli.py`, `__main__.py`, `main.py` | New local CLI: `init`, `enqueue`, `status`, `process` | Operator surface for offline/replay verification; live adapter plugs into the same `Fetcher` seam |
| `tests/test_ops.py`, `test_bronze_landing.py`, `test_analytics.py`, `test_pipeline_local.py`, `test_settings.py`, `test_cli_local.py` | 34 new tests | Pin transitions, atomicity, idempotency/pruning, crash recovery, validation, CLI |
| `pyproject.toml`, `uv.lock` | Removed Dagster, Dagster webserver, curl-cffi; kept DuckDB, Patchright, Pydantic | Unwanted orchestration/legacy dependencies removed; lock updated |
| `.github/workflows/ci.yml` | Updated stale lock.py comment; types step runs full `uv run mypy`; gates remain format/lint/types/tests on Ubuntu + Windows | CI matches the new tree |
| `.gitattributes` | Updated comment on `*.sql text eol=lf` | Keep SQL byte-identical across Windows/Linux |
| `README.md`, `docs/README.md`, `docs/design/project-structure.md`, `docs/research/whoscored-source-contract.md` | Rewritten/distilled for local V1 | New operator entry point; preserve hard-won source contract |
| `docs/reports/v1-napkin-math.md`, `v1-local-summary.md`, `docs/adr/0001-local-only-sqlite-duckdb.md` | New napkin math, one-page summary, local-only ADR | Required documentation and capacity findings |
| Legacy tracked files (old `src/`, `tests/`, `sql/`, `scripts/`, `experiments/`, `plans/`, `config/`, old docs/decks/fixtures) | Removed from tree (still in git history at `98c37b6`) | Clean slate; old work recoverable from history |
| 23 untracked legacy files (medallion/proxy/silver reports, SQL 010–013, code/tests, field guide) | Archived to `C:\Users\Viren\AppData\Local\Temp\opencode\dataderby-pre-v1-archive` then removed | Untracked work is not in git history; archive preserves it before deletion |

## Design decisions

- **SQLite owns lifecycle, DuckDB owns analytics.** No two-phase commit: the
  DuckDB upsert commits first, then SQLite records `parsed`. A crash between
  them leaves `fetched`, which restart re-parses from verified raw bytes.
- **`fetched` is a resumable work state.** `claim_next_due` returns fetched
  jobs for parsing before claiming pending jobs for fetching, so a crash never
  triggers a second network request.
- **Stale leases are recoverable, not fatal.** `in_progress` older than 10
  minutes resets to `pending` with a `stale_lease` event, so a killed browser
  does not strand a match forever.
- **Retries, post-match extra-time reschedules, and failures are distinct.**
  A match that is not finished at the expected-end check returns to `pending`
  with `next_check_at` computed from the displayed extra-time minutes (no live
  polling); retryable errors back off exponentially and fail at
  `max_attempts`; permanent failures go terminal.
- **Raw is validated before landing and checksum-verified on read.** Invalid
  JSON/HTML gate payloads never create Bronze files; parse failures after
  landing keep raw evidence for audit/replay.
- **Bulk inserts use escaped literal multi-row SQL, not per-value bindings.**
  Pre-reset benchmarks measured ~2.5 s for a 20×62 parameterised insert vs
  ~27 ms as literals; the analytics store follows that lesson while testing
  escaping and rejecting non-finite floats.
- **Scoped overwrite, not blind upsert.** Inside the DuckDB transaction the
  match's player rows and each payload standings day-slice are deleted before
  insertion, so a corrected payload that drops a player/team does not leave
  stale rows behind. Same-key retries remain idempotent.
- **Optional SQLite attach.** The worker reads ops via stdlib `sqlite3`; the
  DuckDB `sqlite` extension is only used for read-only reporting and is loaded
  with auto-install disabled (tests skip if the extension is not cached).
- **Source-prefixed identifiers.** The spec's `match_id`/`player_id`/etc. are
  implemented as `whoscored_*` per repository naming rule; semantics unchanged.
- **Local only.** Architecture B (R2/Cloud Run/MotherDuck) is rejected in ADR
  0001; no cloud code or config remains.

### Rejected alternatives

- **Keep the old season-snapshot pipeline alongside the new one.** Two grains
  and two schemas in one tree would confuse the rewrite; git history and the
  distilled source contract preserve the knowledge.
- **A single SQLite transaction spanning both databases.** Impossible without
  two-phase commit; the spec's idempotent-upsert-first ordering is simpler and
  testable.
- **Mark `parsed` before DuckDB commit.** Would lose rows on a crash and
  require manual reconciliation; rejected.
- **Use DuckDB `ATTACH sqlite` as the operational store.** Keeps SQLite as the
  single writer for ops; DuckDB attaches read-only for reporting only.
- **Implement a full live Patchright match parser in this change.** Source
  access is session-bound and the payload shape needs a live probe; the core
  pipeline is verified with injected fetchers and the CLI's directory fetcher
  so the fetch adapter can be added without changing state/transaction code.

## Test matrix

| Test | Pins |
|---|---|
| `test_ops.py` | WAL + idempotent schema; enqueue once; post-match initial schedule; UTC kickoff ordering; fetched parse priority/backoff; stale lease reset + event; extra-time reschedule/timeout; parse retry/fail counters; retry/fail; requeue one/all + `manual_requeue`; invalid/terminal transitions raise; legacy schema rejected |
| `test_bronze_landing.py` | Atomic write + relative POSIX path + SHA-256 + no temp leftovers; gate/invalid JSON rejected; strict validator before writing; no overwrite; checksum tamper detection; cwd-independent path resolve/traversal guard; atomic replace |
| `test_analytics.py` | Idempotent schema; match upsert insert/update/prune; match never touches standings; standings day-slice replace/prune; latest standings view; COMMIT failure rollback preserving original exception; operational codes excluded from failure counts; literal escaping/validation; unknown table guard |
| `test_pipeline_local.py` | Full valid flow; crash after fetched re-parses without refetch; crash after DuckDB commit re-upserts idempotently; post-commit `mark_parsed` failure stays fetched and recovers; transient parse retry/exhaustion; extra-time reschedule (90+4 → +9 min) and cap → `match_timeout`; invalid payload rejected before landing; checksum failure keeps raw; retry backoff/max attempts; stale reset + queue; cwd-independent raw path; worker lock contention; directory fetcher classification |
| `test_cli_local.py` | `init`, idempotent `enqueue`, `process`, JSON `status`; requeue specific/all; terminal failure exit 1 + `failed_jobs`; lock contention exit 5; missing payload dir/invalid kickoff exit 4 |
| `test_models.py` | Strict `MatchPayload`/`StandingsPayload` traps: empty players, extra fields, schema version, NaN, partial/duplicate standings |
| `test_timeutil.py` | Fixed-width UTC seconds formatting, offset normalization, naive/invalid rejection |
| `test_settings.py` | Absolute derived paths, worker lock path, post-match defaults, invalid policy validation, frozen model |

Phase 0 hardening (2026-12-22) expanded this matrix to **77 tests**; see
[`v1-phase0-hardening.md`](v1-phase0-hardening.md) for the full test matrix and
evidence.

Deliberately not tested: live WhoScored network/browser behavior (no live
adapter yet), Patchright session lifecycle, and long-running multi-hour
schedules. Those belong to the live-fetch integration test/runbook.

## Evidence

The block below records the original v0.1 scaffold snapshot (34 tests). Phase 0
hardening evidence is in [`v1-phase0-hardening.md`](v1-phase0-hardening.md)
(77 tests, production baseline, and benchmark metrics).

```text
$ uv run ruff format --check
30 files already formatted

$ uv run ruff check
All checks passed!

$ uv run mypy
Success: no issues found in 18 source files

$ uv run mypy main.py
Success: no issues found in 1 source file

$ uv run pytest -q
34 passed in 4.60s

Synthetic local micro-benchmark (250 matches x 22 players + 20 standings,
compact JSON, temp dir): 19.93 s total = 79.7 ms/match end-to-end including
Bronze write + SQLite events + DuckDB upserts; ops DB 192 KB, DuckDB 1.32 MB,
Bronze 1.55 MB. This validates that DB write latency is negligible next to
the 10-20 s network budget; it is not a real HTML-size measurement.
```

Cleanup evidence: `git ls-files` retains only `.gitattributes`,
`.github/workflows/ci.yml`, `.gitignore`, `.python-version`, `AGENTS.md`,
`README.md`, `docs/reports/TEMPLATE.md`, `docs/slides/RULES.md`, `main.py`,
`pyproject.toml`, `uv.lock`; the new spec and new scaffold are untracked/new.
23 untracked legacy files + `uncommitted-tracked.patch` + status snapshot are
in the local archive path above. No ignored `data/` or cache files were touched.

## Deviations and open items

- **Phase 1.0 read-only probe completed 2026-12-22** — see
  [`v1-phase1.0-probe.md`](v1-phase1.0-probe.md). It measured real match HTML
  1,414,895 B / `matchCentreData` 1,081,950 B (gzip 138 KB / 92.6 KB), confirmed
  no `xg`/`xa` keys, observed `statusCode=6` on a finished match, confirmed
  slugless `/Matches/{id}/Live/`, and captured 20-row Overall standings.
  Corrected plan constraints before Phase 1.1: initial check kickoff + 125 min,
  structured status + fixed 10-min deferral, raw-source HTML in live Bronze,
  and Overall-only standings. Core Phase 0 defaults remain 110 min /
  extra-minute scheduling until Phase 1.1 updates them.
- **Phase 0 hardening completed 2026-12-22** - see
  [`v1-phase0-hardening.md`](v1-phase0-hardening.md). Strict payload contracts,
  failure classification, parse retry, post-commit safety, requeue, UTC/path
  independence, post-match extra-time scheduling, standings decoupling, and
  single-writer lock are implemented and tested (77 tests). The live
  Patchright adapter and scheduler remain the Phase 1 gate.
- **Live fetch adapter not yet wired.** `DirectoryFetcher` is the offline/replay
  fetcher; the next step is a Patchright adapter that loads the match page,
  extracts `matchCentreData`, maps players/standings into `MatchPayload`, and
  returns `FetchResult` (live/retryable/failed/valid). The state machine and
  crash boundaries do not need to change.
- **Spec's bare column names became `whoscored_*`** per repository rule (see
  ADR 0001).
- **Standings upsert key is daily** `(competition, season, snapshot_date,
  team_id)`; multiple same-day observations overwrite to the latest observed
  values, matching the spec's dated snapshot grain. If every scrape must be
  preserved, add `observed_at` to the key in V2.
- **Cloud Architecture B** is intentionally not implemented.
- **Post-match scheduling (Phase 1.0 correction 2026-12-22):** we do not scrape
  live matches. Initial check at kickoff + 125 minutes; if structured
  `matchCentreData` status is not full-time, defer fixed 10 minutes up to cap 3
  → `match_timeout`. No DOM clock scraping or live polling loop. Phase 1.1 will
  update the current Phase 0 defaults (110 min / extra-minute scheduling) to
  this corrected rule.
- **DuckDB `TIMESTAMPTZ` Python fetch needs `pytz`.** Writes and SQL work;
  Python read paths should `CAST(col AT TIME ZONE 'UTC' AS VARCHAR)` or ask
  before adding `pytz`. The connection sets `TimeZone = 'UTC'`.
- **Pre-reset untracked `src/dataderby/bronze.py`** was overwritten by the new
  module before archiving; its design/behavior is recorded in the archived
  `docs/reports/bronze-unification-p0-p2.md`. All other untracked legacy files
  were archived before removal.

## Risks and mitigations

| Risk | Mitigation |
|---|---|
| Live source is session-bound and anti-bot gated | Single headed Patchright worker, 1.2 s+ pacing, bounded retries, live defer, stale lease reset; fetch policy restated in ADR 0001 |
| Disk growth from ~1.2 MB HTML pages | Budget 3.0–3.75 GB raw / 0.60–0.94 GB gz per season; compress Bronze or store extracted JSON only after measuring; thresholds in napkin report |
| Browser stall pushes weekend burst past 10 min | Treat 10 min as target not guarantee; monitor p95 per match, retry/gate rate; 3-hour window is ample |
| SQLite event growth under retries | Indexed events, watch >10 events/match and >8 MB/season; WAL checkpoint before backup |
| DuckDB row grain widens unexpectedly | Keep player-grain schema explicit; measure after CHECKPOINT/close; add event table only with a declared grain |
| Raw loss | Raw is the backup; copy `data/bronze/` plus checksums; DuckDB rebuildable |
| Match not ended at expected time | Parse displayed extra-time minutes and reschedule next post-match scrape; cap at 3 checks → `match_timeout`; no live polling |
| DuckDB extension not available offline | Worker uses stdlib SQLite; reporting attach is optional and tests skip when the extension is not cached |

## Reviewer checklist

- [x] The behaviour is tested at the level it lives.
- [x] Existing legacy tests were removed only as part of the approved reset;
      new tests cover the new contract.
- [x] Configuration and paths are explicit, not assumed.
- [x] Errors map to statuses/error codes and events.
- [x] Index and links are updated.
- [x] Untracked legacy work archived before deletion.
- [x] No ignored `data/` or secrets touched.

## References

- Architecture input: `plans/WhoScored V1 Architecture Specification.html`
- Napkin math: `docs/reports/v1-napkin-math.md`
- Summary: `docs/reports/v1-local-summary.md`
- ADR: `docs/adr/0001-local-only-sqlite-duckdb.md`
- Source contract: `docs/research/whoscored-source-contract.md`
- Pre-reset history: `98c37b6`; archive: `C:\Users\Viren\AppData\Local\Temp\opencode\dataderby-pre-v1-archive`
