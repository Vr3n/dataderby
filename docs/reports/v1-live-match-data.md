# Live match data fidelity: details, events and wide player match-centre stats

**Status:** implemented on `feat/v1-live-data`; awaiting review
**Date:** 2026-12-23
**Base:** `feat/v1-live-adapter` (PR #16) on `feat/v1-production` (PR #15)
**Design:** [`docs/design/project-structure.md`](../design/project-structure.md)

## Goal

Finish the live match-page slice so one fetched WhoScored page produces the
full production match evidence, not only the concise player-match rows. The
pipeline now lands raw HTML, then writes match details, deduplicated match
events and wide player match-centre stats in the same DuckDB transaction as
the concise player-match fact. The parser is pure, typed and testable offline;
it follows the existing `whoscored_parse.py` seam rather than reviving the
deleted demo scripts.

## What changed

| File | Change | Why |
|---|---|---|
| `src/dataderby/whoscored_match.py` | Added pure, typed match-centre parser: `parse_live_match_page`, `parse_match_details`, `parse_match_events`, `parse_player_match_stats`; immutable dataclasses for details/events/player lines; single data-driven additive-stat mapping + ratio definitions | Keeps parsing isolated from storage, strict, and maintainable; one source of truth for stat-column names |
| `sql/002_duckdb_analytics.sql` | Added `match_details`, `match_events`, `player_match_centre_stats` tables with source-scoped keys, internal team/player IDs, UTC text timestamps and additive/ratio wide columns | Rich live evidence is queryable without losing provenance or replay safety |
| `src/dataderby/analytics.py` | Added `upsert_live_match` inside one transaction; writes concise rows, details, events and wide player stats; added `_replace_source_scoped_rows`; extended `row_count` | One atomic commit per match; corrected/rewritten raw HTML replaces its old details/events/wide rows |
| `src/dataderby/pipeline.py` | Live HTML parse branch now calls `parse_live_match_page` and `analytics.upsert_live_match`; JSON replay path unchanged | Crash-resumed live jobs rebuild all rich tables from `.html.gz` without refetching |
| `tests/test_live_adapter.py` | Extended synthetic match HTML with details, events, cards, substitution and stat maps; asserts parsed details/events/wide stats and persisted DuckDB rows across initial parse + crash resume | Pins parser and pipeline contracts offline; no network/browser required |
| `scripts/eval_v1.py` | Extended `live_match_html_parser_and_gzip_replay` check to assert match_details=1, match_events=2, player_match_centre_stats=4 in addition to concise facts | Eval lever now covers rich match data end-to-end |
| `docs/design/project-structure.md` | Added `whoscored_match.py` to source map | Structure gate keeps documentation in sync |

## Design decisions and rejected alternatives

- **Pure parser module, typed immutable rows.** `whoscored_match.py` turns raw
  HTML into `ParsedMatchCentre` (details, events, player lines, canonical
  `MatchPayload`). It performs no DuckDB/SQLite/browser I/O. Rejected: putting
  SQL or `AnalyticsStore` calls in the parser or importing demo scripts.
- **Separate rich tables beside concise `player_match_stats`.** The existing
  concise contract remains stable for lightweight consumers and old data;
  `player_match_centre_stats` carries the full stat map and event-derived
  fields. Rejected: altering `player_match_stats` in place and forcing a
  disruptive pre-merge schema migration.
- **Data-driven stat mapping.** `ADDITIVE_STAT_COLUMNS` and
  `RATIO_STAT_COLUMNS` are the single mapping used by parser, schema and
  analytics. Rejected: repeating 35 column names in three hand-maintained
  places.
- **One transaction per live match.** Concise rows, details, events and wide
  rows commit together; a failed insert rolls back the whole match. Rejected:
  independent commits that could leave half a match behind.
- **Source-prefixed names.** Event and details fields use
  `whoscored_event_id`, `whoscored_team_id`, `whoscored_referee_id`, etc.,
  rather than bare `source_*` or provider-ambiguous IDs.
- **No live network in tests/eval.** Synthetic HTML tests cover parsing and
  persistence; the frozen probe fixture was used for local verification only.

## Test and eval matrix

| Check | What it pins | What it does not pin |
|---|---|---|
| `test_extract_match_centre_data_handles_nested_braces_and_missing_marker` | Brace matching and error paths | Future page markup changes |
| `test_parse_live_match_html_maps_players_and_rejects_unfinished` | Concise payload + rich parser: details header/venue/referee/formation, deduped events, event-derived goals/assists/cards/minutes, stat-map sums, ratios, possession, substitution minutes, unfinished rejection | Full WhoScored HTML variation beyond synthetic shape |
| `test_parse_live_match_html_rejects_duplicate_player_ids` | Duplicate player IDs fail strictly | League feed duplicate team-qualified rows (covered elsewhere) |
| `test_pipeline_lands_live_html_gzip_and_resumes_parse_without_refetch` | Raw `.html.gz` Bronze, concise facts, match details, events and wide rows written atomically; crash resume parses raw HTML and does not refetch; repeated parse is idempotent | Real browser/network timing |
| `test_pipeline_rejects_invalid_live_html_before_landing` | Invalid HTML fails before Bronze/DuckDB write | HTTP gate classification (separate live fetch tests) |
| `test_cli_process_live_wires_fake_fetcher_and_writes_metrics` | `process --live` wiring and metrics artifact output | Real Edge/Patchright launch |
| `scripts/eval_v1.py` check `live_match_html_parser_and_gzip_replay` | End-to-end parser + gzip Bronze + concise/details/events/wide row counts | Real live source drift |

## Evidence

```text
$ uv run ruff format --check
62 files already formatted

$ uv run ruff check
All checks passed!

$ uv run mypy
Success: no issues found in 31 source files

$ uv run pytest -q
111 passed

$ uv run python -X utf8 scripts/eval_v1.py --out C:/Users/Viren/AppData/Local/Temp/opencode/v1_eval
... 13/13 checks passed ...
all_passed=True
```

Real frozen-probe replay (local verification, no network): parsed the
12/21/2026 Chelsea 0-2 Aston Villa capture (`target_match_1983703.html`) into
40 player rows, 1,514 deduplicated events, 1 match-details row and 40 wide
player rows in a temp DuckDB.

Live smoke (prior adapter commit, real network/browser):

```text
$ uv run dataderby --data-dir <temp> process --live
1983703: parsed (status=parsed, players=40, standings=0)
metrics: <temp>/runs/run-20261223T150245Z-f17f0e75.json
```

## Deviations and open items

- **Season/standings ingestion commands are next.** Parsers for standings DOM
  and season feed JSON (`whoscored_parse.py`, `whoscored_feeds.py`) exist, but
  no CLI/scheduled chain yet captures standings + season sweeps into Bronze
  with checkpoints. This branch completes match-level live fidelity.
- **`match_details`/`match_events`/wide stats use provider match IDs only for
  event/detail join.** Internal team/player IDs are stored on `match_details`
  and wide rows; events keep provider/team IDs and side, not internal player
  IDs. Cross-source event joins should use the match's resolved teams/players.
- **Existing local analytics files from earlier branches** will create the
  new tables on open (`CREATE TABLE IF NOT EXISTS`); no destructive migration
  required for this additive slice.
- **Parser tolerates missing optional stat buckets** (missing `shotsTotal`
  yields `shots_total = NULL`; additive columns default to 0), matching the
  captured live shape where some keeper/bench rows omit buckets.

## Risks and mitigations

| Risk | Mitigation |
|---|---|
| One malformed event/stat corrupts a match write | Strict pure parser validates before transaction; bad data fails parse and keeps raw Bronze for replay |
| Wide schema and parser drift | Single mapping in `whoscored_match.py`; eval and tests assert row counts/values |
| Duplicate live events | Deduped by `(whoscored_event_id, whoscored_event_seq)` before insert |
| Replay leaves stale events/details | Scoped delete by source_system + match inside same transaction |
| Structure pollution from another script | Logic stays in `src/dataderby/`; structure gate allowlists scripts and requires source-map entry |

## Reviewer checklist

- [ ] Review `whoscored_match.py` types, event dedupe and minutes/card logic.
- [ ] Check `match_details`, `match_events`, `player_match_centre_stats` PKs and naming.
- [ ] Confirm `upsert_live_match` transaction boundary and rollback behavior.
- [ ] Confirm JSON replay path and live `.html.gz` resume path both work.
- [ ] Run `uv run pytest -q` and `uv run python scripts/eval_v1.py`.
- [ ] Smoke-test one live match after merge.

## References

- `src/dataderby/whoscored_match.py`
- `src/dataderby/whoscored_parse.py`, `src/dataderby/whoscored_feeds.py`
- `src/dataderby/analytics.py`, `src/dataderby/pipeline.py`
- `sql/002_duckdb_analytics.sql`
- [`v1-live-adapter.md`](v1-live-adapter.md)
- [`repository-structure-hygiene.md`](repository-structure-hygiene.md)
