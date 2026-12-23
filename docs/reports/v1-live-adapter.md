# V1 live adapter: Patchright fetch, raw HTML Bronze and offline-testable parsers

**Status:** implemented on `feat/v1-live-adapter`; awaiting review
**Date:** 2026-12-23
**Base:** `feat/v1-production` (PR #15); core implementation report:
`docs/reports/v1-production-implementation.md`
**HTML companion:** `docs/reports/v1-production-implementation.html`

## Goal

Move the proven live WhoScored flow out of demo scripts and behind the core
pipeline seam. A due match job must fetch one live match page through a single
paced Patchright/Edge session, land the raw HTML as gzipped Bronze evidence,
parse `matchCentreData` into the canonical `MatchPayload`, and commit DuckDB
before SQLite marks the job `parsed`. Parsing and replay must be testable
offline, with no browser or network in automated tests.

## What changed

| File | Change | Why |
|---|---|---|
| `src/dataderby/whoscored_feeds.py` | Added production URL builders + JSON parsers for team xG, player xG and player Summary season feeds | Preserves proven feed parsing after removing demo scripts; pure and offline-testable |
| `src/dataderby/whoscored_parse.py` | Added strict pure parsers: brace-matched `matchCentreData` extraction, structured status detection, live match HTML → `MatchPayload`, rendered standings DOM → `StandingsPayload` with evidence metadata | Parser layer is offline-testable and never touches SQLite/DuckDB |
| `src/dataderby/live_fetch.py` | Added `LiveFetcherConfig`, gate detection, retry-after parsing, `classify_match_page_response`, and lazy `LiveWhoScoredFetcher` with route aborts, pacing, DOM capture and `capture_page_html` | One real browser session behind the existing `Fetcher` protocol; gate/429/403/5xx/schema-drift classifications are explicit |
| `src/dataderby/bronze.py` | Added `land_gzip_raw` for gzipped raw HTML under `bronze/whoscored/match_id=<id>/<utc>.html.gz`; validates uncompressed bytes before landing; stores stored-bytes SHA-256 | Live Bronze keeps raw source HTML evidence; crash recovery reads the exact stored file |
| `src/dataderby/pipeline.py` | `FetchResult.payload_format` (`json`/`html`); live HTML path validates before landing, gzip-compresses raw HTML, parses `.html.gz` on first pass and crash-resume; JSON replay path unchanged | Preserves the existing crash-safe contract (`fetched` resumes parsing without refetching) |
| `src/dataderby/cli.py` | `dataderby process --live` (mutually exclusive with `--payload-dir`), closes live fetcher in `finally`, still writes per-run metrics artifact | Operators can run live matches through the same worker/metrics path |
| `src/dataderby/settings.py` | Added explicit live settings: `live_edge_path`, `live_pause_seconds`, `live_wait_ms` | Browser/pacing choices are configuration, not hidden constants |
| `src/dataderby/identity.py` | Added `PROVIDER_PRIORITY = (WHOSCORED, FOTMOB, SOFASCORE)` with a clear comment that the fallback selector is future work | Captures the agreed provider precedence for later multi-source reads |
| `tests/test_v1_live_fixes.py` | Migrated off removed demo scripts to production `AnalyticsStore` and `whoscored_feeds` parsers; added player feed parser/URL test | Regression coverage stays intact without importing dead scripts |
| `tests/test_live_adapter.py` | Added 11 offline tests covering parsers, gate/retry/status classification, provider priority, pipeline live Bronze + resume, invalid live HTML rejection and CLI `--live` wiring with a fake fetcher | No network or browser required in CI |
| `scripts/eval_v1.py` | Added two checks: `live_match_html_parser_and_gzip_replay` and `live_standings_dom_parser_and_provider_priority` | Evals now exercise the live parser/replay contract and provider order |
| `scripts/mock_phase1.py`, `scripts/live_phase1_run.py` | Removed demo scripts; migrated parsers/live seam into `src/dataderby/` and historical docs link to git commit `c4c175d` | Eliminates duplicated zombie scripts and keeps production independent of demos |
| `docs/design/provider-priority.md` | Recorded WhoScored → FotMob → Sofascore fallback rule and future selection constraints | Keeps provider priority explicit without implementing fallback prematurely |

## Design decisions and rejected alternatives

- **Live fetch returns raw HTML bytes, not canonical JSON.** The pipeline lands
  raw HTML as gzipped Bronze first, then parses; a crash between fetch and parse
  resumes from raw evidence without another network request. Rejected: fetcher
  parsing directly into JSON, which would lose the live HTML Bronze artifact.
- **Parsers stay pure and separate from the browser.** `whoscored_parse.py`
  takes bytes and returns Pydantic models or raises `ValueError`; browser
  lifecycle stays in `live_fetch.py`. Rejected: importing `mock_phase1.py` or
  `live_phase1_run.py`, which would make production depend on demo scripts.
- **Only current core tables are written by this slice.** Live match HTML maps
  to `MatchPayload` (`shots` plus identity fields); rich live-only tables
  (`match_events`, `match_details`, wide 48-column player stats) stay in the
  demo script and are deferred to a richer schema slice. Rejected: copying all
  demo DDL into the core in the same change without a reviewed schema.
- **No live network in tests/eval.** Pure response classification covers 403,
  429 (Retry-After capped at 60s), 5xx, gate pages, schema drift, unfinished
  matches and valid full-time HTML; CLI is tested with an injected fake
  fetcher. Live smoke run remains an explicit operator probe.
- **Provider fallback priority recorded, not implemented.** `source_system`
  rows remain separate; the future selector will pick the highest-priority
  source only when a field is missing and will record which source supplied it.

## Test and eval matrix

| Check | What it pins | What it does not pin |
|---|---|---|
| `test_player_feed_parsers_and_url_builders` | Summary/xG feed parsing into validated rows and feed URL builders | Live network feed responses |
| `test_extract_match_centre_data_handles_nested_braces_and_missing_marker` | Brace matching across nested objects/strings; missing marker/null/unterminated error paths | Live HTML layout changes |
| `test_parse_live_match_html_maps_players_and_rejects_unfinished` | Player/team IDs, shot count extraction from stat maps, None when absent, unfinished rejection and extra-minute status | Full rich match-centre fields not in core schema |
| `test_parse_live_match_html_rejects_duplicate_player_ids` | Duplicate player IDs fail strictly | Cross-team duplicate source IDs in season feeds (covered elsewhere) |
| `test_parse_live_standings_html_returns_team_qualified_payload` | Rendered DOM standings table parsing, rank/points/form normalization and wrong-stage rejection | Live DOM capture against WhoScored |
| `test_classify_match_page_response_contract` | 403 terminal, 429 Retry-After cap, gate retry, 5xx retry, 404 terminal, schema drift, not-finished and valid HTML results | Browser launch itself |
| `test_gate_and_retry_after_helpers` | Gate marker detection and Retry-After parsing | Actual proxy/Cloudflare responses |
| `test_live_fetcher_config_defaults_are_explicit` | Explicit edge path, pacing, timeouts and headed default | Cross-platform browser binaries |
| `test_provider_priority_is_explicitly_declared` | `whoscored` > `fotmob` > `sofascore` constant order | Future cross-source selection behavior |
| `test_pipeline_lands_live_html_gzip_and_resumes_parse_without_refetch` | Live HTML validated → `.html.gz` Bronze → DuckDB rows → `fetched` resumes from raw gzip with no refetch | Real page latency/browser behavior |
| `test_pipeline_rejects_invalid_live_html_before_landing` | Invalid live HTML fails before creating Bronze and writes no facts | HTTP gate classification |
| `test_cli_process_live_wires_fake_fetcher_and_writes_metrics` | `process --live` uses live fetcher, parses job, prints metrics artifact path and writes it | Real Edge launch/network |
| `scripts/eval_v1.py` new checks | Live match HTML parse + gzip replay end-to-end and live standings parser + provider priority | Real network/live browser run |

## Evidence

```text
$ uv run ruff format --check
58 files already formatted

$ uv run ruff check
All checks passed!

$ uv run mypy
Success: no issues found in 29 source files

$ uv run pytest -q
140 passed

$ uv run python -X utf8 scripts/eval_v1.py --out C:/Users/Viren/AppData/Local/Temp/opencode/v1_eval
... 15 checks ...
PASS live_match_html_parser_and_gzip_replay: players=4, raw_path=bronze/whoscored/match_id=1983703/20261223T120000000000Z.html.gz, fact_rows=4
PASS live_standings_dom_parser_and_provider_priority: rows=10, table=standings-25544-grid, priority=['whoscored', 'fotmob', 'sofascore']
all_passed=True report=C:\Users\Viren\AppData\Local\Temp\opencode\v1_eval\eval_report.json
```

Eval counts: **15/15 checks passed**, including the original 11 core checks
and 2 live-adapter checks.

## Deviations and open items

- **Live browser smoke run not executed in this build.** Automated tests cover
  pure parsers, pipeline replay and CLI wiring with an injected fetcher; a
  real `dataderby process --live` against WhoScored remains an operator step
  and requires the system Edge path and network access.
- **Rich live-only fields remain in demo scripts.** Events, match details and
  the wide 48-column match-centre stats still use the demo schema; this branch
  lands the core match fetch/parse seam first.
- **Standings live capture is a method, not a CLI command.** `capture_page_html`
  in `LiveWhoScoredFetcher` captures rendered DOM; `parse_live_standings_html`
  parses it. A dedicated standings command/scheduler is a later slice.
- **FotMob and Sofascore are not implemented.** Provider priority is recorded
  in `docs/design/provider-priority.md` and `PROVIDER_PRIORITY`; both sources
  remain behind their own compliance/access gates.

## Risks and mitigations

| Risk | Mitigation |
|---|---|
| Live HTML shape changes or gate page returned | Pure parser validates before Bronze; gate markers and missing `matchCentreData` classify as retryable gate or terminal schema drift |
| Browser stalls or crashes | Pipeline classifies browser exceptions as retryable; stale-lease recovery and fetch attempts remain in SQLite; one session/pacing config centralized |
| Duplicate/partial match data written | Parser rejects unfinished matches, duplicate player IDs or missing teams before landing; raw Bronze is gzipped and checksum-verified on replay |
| Demo logic leaks into production | Production parsers live in `src/dataderby` and avoid importing scripts; tests use synthetic fixtures only |
| Provider fallback implemented prematurely | Priority is declared and documented only; source rows stay separate until a reviewed selection layer exists |

## Reviewer checklist

- [ ] Review `whoscored_parse.py` parser strictness and `matchCentreData` extraction.
- [ ] Confirm live HTML Bronze `.html.gz` landing and SHA-256 semantics.
- [ ] Confirm `FetchResult.payload_format` preserves the JSON path and tests.
- [ ] Check gate/429/5xx/schema-drift classification in `live_fetch.py`.
- [ ] Review `process --live` CLI wiring and metrics artifact output.
- [ ] Run `uv run pytest -q` and `uv run python scripts/eval_v1.py`.
- [ ] Run one live match smoke test with a fresh `data/` directory before merge.

## References

- `docs/reports/v1-production-implementation.md`
- `docs/adr/0002-multisource-identity-and-statecharts.md`
- `docs/design/v1-statecharts.md`
- `docs/design/provider-priority.md`
- `docs/research/whoscored-source-contract.md`
- `scripts/eval_v1.py`, `tests/test_live_adapter.py`
- PR #15: https://github.com/Vr3n/dataderby/pull/15
