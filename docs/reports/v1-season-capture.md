# Season capture + fixture discovery: standings, feed checkpoints and monthly discovery

**Status:** implemented on `feat/v1-season-capture`; awaiting review
**Date:** 2026-12-23
**Base:** `feat/v1-live-data` (PR #17), on `feat/v1-live-adapter` (PR #16) and `feat/v1-production` (PR #15)
**Design:** [`docs/design/project-structure.md`](../design/project-structure.md)

## Goal

Close the remaining live-ingestion gap before the December live run: discover
finished fixtures for a month, enqueue them, capture rendered standings pages
and season-stat feeds into gzipped Bronze, and resume feed parsing from SQLite
checkpoints without re-fetching. All parsing and capture orchestration stays in
reusable `src/dataderby` modules; medium-specific data lives in Bronze and
DuckDB.

## What changed

| File | Change | Why |
|---|---|---|
| `src/dataderby/capture.py` | Added `StandingsCaptureRequest/Result`, `SeasonFeedRequest/Result`, `CaptureFetcher` protocol, `capture_standings` and `capture_season_feed` | One reusable capture service for standings + season feeds with Bronze and checkpoint semantics |
| `src/dataderby/bronze.py` | Added `validate_nonempty_bytes` and `land_named_gzip_raw` (safe relative path, validation before write, atomic write, stored-hash verification) | Standings and feed Bronze artifacts use deterministic source-scoped directories outside match HTML |
| `sql/001_sqlite_ops.sql` | Added `season_feed_checkpoints` table with key `(snapshot_date, stage_id, feed_kind, field, filter_key, named_state)` and `pending/fetched/done` states | Crash-safe feed resume and idempotent completed captures |
| `src/dataderby/ops.py` | Added `SeasonFeedCheckpoint` plus start/get/mark-fetched/mark-done methods | Operational state remains owned by `OpsStore` in SQLite |
| `src/dataderby/live_fetch.py` | Added `fetch_feed_bytes` in-page same-origin feed fetch; temporary `/statisticsfeed/` route allowance reset in `finally`; gate detection | Season feeds require browser session cookies and XMLHttpRequest header |
| `src/dataderby/whoscored_parse.py` | Added `FixtureMatch` + `parse_finished_fixtures_for_month` supporting embedded hypernova JSON and anchor-markup fallback; filters month + finished status, dedupes/sorts | Discovers all finished matches for a month from EPL-style and La Liga fixtures pages |
| `src/dataderby/cli.py` | Added `capture-standings`, `capture-season`, `discover-fixtures` commands | Operator entry points for standings, season feeds and monthly enqueueing |
| `tests/test_capture.py` | Offline capture tests: standings Bronze/upsert, all 3 feed kinds, Bronze resume after failed upsert, done idempotency, non-200/empty/gate handling | Pins capture contracts without network |
| `tests/test_live_fetch_capture.py` | Offline feed-fetch tests using fake page/routes: credentials script, gate errors, flag reset, route blocking/allowance | Pins live fetch safety without launching browser |
| `tests/test_capture_cli.py` | Fake live fetcher CLI tests for standings, team xG, cached replay, HTTP failures and feed URL builders | Pins operator surface |
| `tests/test_fixture_discovery.py` | JSON + anchor fixture parsing tests, month/finished filters, dedupe/sort, error paths, CLI enqueue/non-200 tests | Pins fixture discovery offline |
| `scripts/eval_v1.py` | Added `standings_capture_bronze_and_upsert` and `season_feed_checkpoint_resume` checks | Eval lever now covers capture + Bronze resume (15 checks total) |
| `docs/design/project-structure.md` | Added `capture.py` to source map | Keeps structure gate current |

## Design decisions and rejected alternatives

- **Capture service separate from fetcher and analytics.** `capture.py` owns
  orchestration: fetch → validate/parse → land gzipped Bronze → upsert. The
  fetcher owns browser/HTTP; `AnalyticsStore` owns DuckDB transactions;
  `OpsStore` owns SQLite checkpoints. Rejected: doing capture inside CLI or
  fetcher classes.
- **Checkpoint key is the logical feed slice, not the URL.** Replays with the
  same snapshot date/stage/feed scope return the cached result; a fetched
  checkpoint resumes from the hash-verified Bronze artifact without a second
  network call.
- **Raw bytes landed before parsing.** Feed payloads are JSON-validated before
  landing, stored as `.json.gz`, then read back with SHA-256 verification for
  parsing. A failed parse/upsert leaves the checkpoint `fetched`, so retry
  reads Bronze rather than refetching.
- **Fixture parser prefers structured JSON then falls back to EPL anchor HTML.**
  The embedded `tournamentfixtures` JSON is authoritative for modern pages
  (La Liga verified 33 December matches); anchor fallback keeps the EPL
  fixtures shape working.
- **No new script.** All operator behavior is a CLI subcommand; structure gates
  keep `scripts/` at two active scripts.
- **Source-prefixed names and ISO text timestamps** continue across new tables
  and artifacts.

## Test and eval matrix

| Check | What it pins | What it does not pin |
|---|---|---|
| `tests/test_capture.py` | Standings Bronze + DuckDB upsert; team_xg/player_xg/player_summary upserts; fetch→land→upsert failure leaves `fetched`; resume uses Bronze with zero refetch; done cached; non-200/empty/gate errors | Live browser/network |
| `tests/test_live_fetch_capture.py` | In-page fetch script uses credentials/header; 403 gate; evaluate exception; flag reset; route blocking/allowance | Real Patchright session |
| `tests/test_capture_cli.py` | `capture-standings`/`capture-season` CLI output, DB rows, cached replay, HTTP failures, feed URL construction | Live network |
| `tests/test_fixture_discovery.py` | Hypernova JSON parsing, anchor fallback, month/finished filtering, dedupe/sort, CLI enqueue and non-200 failure | Real live fixtures drift |
| `scripts/eval_v1.py` checks 14–15 | End-to-end standings capture Bronze/upsert and team-xG checkpoint resume | Live provider behavior |
| `tests/test_repository_structure.py` | No zombie scripts/orphans; capture module documented | Module internals |

## Evidence

```text
$ uv run ruff format --check
69 files already formatted

$ uv run ruff check
All checks passed!

$ uv run mypy
Success: no issues found in 36 source files

$ uv run pytest -q
142 passed

$ uv run python -X utf8 scripts/eval_v1.py --out C:/Users/Viren/AppData/Local/Temp/opencode/v1_eval
... 15/15 checks passed ...
all_passed=True
```

Local fixture verification of `parse_finished_fixtures_for_month`:
La Liga probe `fixtures_la-liga.html` → **33** December 2026 finished matches
(1994095 2026-12-02 Real Sociedad 0-4 Real Madrid through 1993957 2026-12-21
Athletic Club 2-1 Real Betis); January query returned 0; anchor fallback also
returned 33 with date-header kickoff estimates.

## Open items

- **Live December run is complete** (73 EPL + La Liga matches parsed, standings for
  both leagues, 5 of 6 season feeds; La Liga team xG stayed `pending` after a
  provider soft-404). See
  [`v1-live-december-run.md`](v1-live-december-run.md) for counts, integrity
  findings and production-reliability gaps.
- **Feed season scope presets.** CLI takes explicit feed kind/field/filter/state
  and builds URL; running all 6 player xG states + team xG states is an operator
  loop over commands, not yet a single bulk command.
- **No in-place retry marker for failed feed parse attempts count** beyond
  `fetched` checkpoint state; raw evidence is preserved for retry.
- **Retry/backoff on `GateError`** for capture commands is not implemented yet;
  the live run exposed intermittent 200 soft-404 HTML on team-xG feeds which
  gate detection rejected correctly but left pending for manual retry.

## Risks and mitigations

| Risk | Mitigation |
|---|---|
| Feed parse fails after network call | Raw JSON is Bronze-landed and checkpoint stays `fetched`; retry parses Bronze without refetch |
| Duplicate feed capture | Checkpoint key + `done` cached result; row slices deleted/replaced per source/snapshot/stage/field/filter |
| Bad HTML/JSON pollutes Bronze | Validation/parsing before landing; empty/HTTP errors raise before checkpoint done |
| Route blocker breaks feed fetch | Temporary allow flag reset in `finally`; tests cover exceptions |
| Fixture markup changes | Structured JSON preferred; anchor fallback tested; parser fails loudly with clear ValueError |
| New module/script pollution | Capture logic in `src/dataderby/capture.py`; no new scripts; structure gate enforces map/allowlist |

## Reviewer checklist

- [ ] Review `capture.py` checkpoint/resume flow and Bronze paths.
- [ ] Confirm `season_feed_checkpoints` schema/methods preserve existing ops behavior.
- [ ] Review `fetch_feed_bytes` credentials/route-allow/reset behavior.
- [ ] Review `parse_finished_fixtures_for_month` JSON + anchor fallback and month filter.
- [ ] Run `uv run pytest -q` and `uv run python scripts/eval_v1.py`.
- [ ] Run live December EPL + La Liga dry run and inspect metrics/artifacts.

## References

- `src/dataderby/capture.py`, `src/dataderby/bronze.py`, `src/dataderby/ops.py`
- `src/dataderby/live_fetch.py`, `src/dataderby/whoscored_parse.py`, `src/dataderby/cli.py`
- `sql/001_sqlite_ops.sql`, `scripts/eval_v1.py`
- `tests/test_capture.py`, `tests/test_capture_cli.py`, `tests/test_live_fetch_capture.py`, `tests/test_fixture_discovery.py`
- [`v1-live-match-data.md`](v1-live-match-data.md), [`repository-structure-hygiene.md`](repository-structure-hygiene.md)
