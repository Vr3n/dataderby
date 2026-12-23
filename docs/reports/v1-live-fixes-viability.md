# Live Phase 1 V1 fixes: viability evidence and decision lock-in for senior sign-off

**Status:** review draft — decisions proposed, not yet locked
**Date:** 2026-12-23
**Issues:** n/a
**Decision:** pending senior approval; ADR recommended for team-qualified player-season keys, rendered-DOM standings capture and partial team xG policy. No ADR was created by this pass.
**Commit:** pending

## Goal

Give the senior engineer one offline evidence pack for the fixes made after the live Phase 1 V1 run, so the team can decide whether the corrected design is viable for production implementation. The live run exposed duplicate player IDs across teams, JavaScript-only standings rows, HTTP 200 soft-404s on team xG splits, an event-ID collision, an unattributed card and a split request ledger. This pass moved the PK correction into shared mock DDL, fixed live demo fan-out setup, standings capture and team xG partial handling, added three regression tests, and reran the offline mock. Done means every figure is re-verified read-only and remaining production work is explicitly assigned. This build made **zero network requests** and created only this report; production code/schema, indexes, README, ADR and evolution-book files were untouched.

## Executive decision summary — what to lock in

**Result: `overall_viable = true`** (`fix_viability.json`). The post-fix mock completes 60/60 checkpoints with 0 network and 1 raw resume read / 0 extra fetches; the frozen live run is internally consistent (16/16 explicit requests HTTP 200). Viability is **not** production-ready status: five corrections need senior lock-in and production propagation.

| # | Lock in | Recommendation and evidence | Follow-through |
|---|---|---|---|
| D1 | Team-qualified player-season PKs | Add `whoscored_team_id` to both `player_season_stats` and `player_season_summary` PKs. Live Summary: 5 IDs on two teams (10 rows); Overall xG: 2 IDs on two teams; old PKs would lose 5 Summary + 10 xG rows. Corrected PKs verified in frozen DuckDB; mock inserts 1,404 xG rows without collision. | Propagate exact DDL/upsert tests to production `sql/` and `src/`; open source data-quality ticket. |
| D2 | Standings as rendered final DOM | Wait for `#standings-25544-content tr[data-team-id]`, settle, store `page.content()` labelled **final DOM**. Raw SSR shell parsed 0 rows; DOM artifact has `standings-25544-grid` and 20 `data-team-id` rows; 20 rows / 20 unique teams landed. | Replay/parser consume rendered DOM; validate other stages. |
| D3 | Team xG partial policy | Persist only observed states; mark partial; checkpoint only success. `Overall/all_for`: 20 teams, ΣxG 538.007, 1/9 states. Follow-up Home/Away/penalty-excluded calls returned HTTP 200 soft-404 redirects; loop stopped, 8 states missing. | Never present 1/9 as complete; decide Overall-only V1 vs deferral; find valid parameters or confirm unavailable. |
| D4 | Composite event key + null player card | Keep `(whoscored_match_id, source_event_id, source_event_seq)` with BIGINT IDs; keep null-`player_id` card as unattributed/team event. Match 1983703: 1,514 events / 1,513 IDs; both `3011955239` rows kept (seq 493, 11388); max ID 3,011,970,427; 1983719 card `3011446285` seq 361 stored with `player_id = NULL`. | Carry into production schema/parser; never guess attribution. |
| D5 | One canonical merged ledger | Frozen run: 14 main-run requests + 2 team follow-up = 16 total; `network_log.json` is a main-run snapshot. Future runs emit one merged ledger with `finished_at`. `network_log.json`: 14, `finished_at 06:12:11Z`; `trace.json`: 16, `finished_at 06:18:22Z`; browser 296/260 counts are main-run only. | Replace dual logs in production reporting; keep runtime `77.798 s` (main run) separate from total elapsed. |
| D6 | ADR-first scope gate | Approve an ADR before production edits. Live fetch/parse remains in demo scripts; `sql/` has only `player_match_stats` and `standings_snapshots`; corrected season tables live in scripts/tests. | Senior sign-off, ADR, production DDL/adapters/tests, new validation run. |

## What changed

| File / artifact | Change | Why |
|---|---|---|
| [`scripts/mock_phase1.py`](https://github.com/Vr3n/dataderby/blob/c4c175d/scripts/mock_phase1.py) | `season_stats_ddl()` defines `player_season_stats` PK `(snapshot_date, stage_id, field, filter_key, whoscored_player_id, whoscored_team_id)` (lines 686–689). | Shared mock DDL must encode the live correction so mock and demo cannot drift. |
| [`scripts/live_phase1_run.py`](https://github.com/Vr3n/dataderby/blob/c4c175d/scripts/live_phase1_run.py) | `ensure_fanout_tables()` no longer drops/recreates `player_season_stats`; it adds `match_details` and `player_season_summary` (team-qualified 5-column PK) and relies on updated mock DDL for xG. `upsert_summary_rows()` keeps team-qualified PK/scope. | Avoid wiping loaded xG rows on rebuild or reverting to the old PK; keep one schema source. |
| [`scripts/live_phase1_run.py`](https://github.com/Vr3n/dataderby/blob/c4c175d/scripts/live_phase1_run.py) | Standings capture uses `dom_selector="#standings-25544-content tr[data-team-id]"` and `expect_marker="standings-25544-grid"`. | Server-rendered shell has empty standings `tbody`; rows exist only after JS. |
| [`scripts/live_phase1_run.py`](https://github.com/Vr3n/dataderby/blob/c4c175d/scripts/live_phase1_run.py) | `parse_team_xg_rows()` maps observed `teamTableStats`; team loop catches `GateError`, deletes pending checkpoint, records `failed_soft_404`, continues; frozen trace/summary carry `team_table.status = partial`, one feed, soft-404 note. | HTTP 200 soft-404s are not data; preserve only successful state and avoid retry load. |
| [`tests/test_v1_live_fixes.py`](../../tests/test_v1_live_fixes.py) | New 3-test regression file. | Pins schema, fan-out table survival and team xG parser offline. |
| Temp `...\mock_run_after_live_fixes\` | New post-fix mock root: `trace.json`, `summary.md`, DuckDB, SQLite, 68 Bronze gz files. | Fresh evidence; prior `mock_run` left untouched. |
| Temp `...\live_v1_run\fix_viability.json`, `lockin_build\` | Viability output, independent read-only verifier and report validator. | Reproducible verification; no artifacts overwritten. |
| [`docs/reports/v1-live-fixes-viability.md`](v1-live-fixes-viability.md) | This report (only new repo file). | Durable senior decision record. |

## Viability evidence

### Offline mock rerun after fixes

Root `...\mock_run_after_live_fixes`; `live_network_requests = 0`. Unchanged counts versus prior `mock_run` prove the DDL fix did not disturb mechanics.

| Metric | Before (`mock_run`) | After (`mock_run_after_live_fixes`) |
|---|---:|---:|
| Status / runtime | completed / 9.747 s | completed / **9.665 s** |
| Fixtures / jobs parsed / job events | 4 / 4 / 16 | 4 / 4 / 16 |
| `player_match_stats` / `match_events` | 175 / 6,007 | 175 / 6,007 |
| Standings (4 snapshots) | 78 | 78 |
| `team_season_stats` / `player_season_stats` | 702 / 1,404 | 702 / **1,404** (team-qualified PK verified) |
| Checkpoints done | 60 / 60 | **60 / 60** |
| Crash resume | 1 raw read / 0 extra fetch | **1 raw read / 0 extra fetch** |
| Bronze | 68 files / 882,698 B | **68 files / 882,698 B** |
| 12-stage request extrapolation | 2,040 (170/stage) | **180 (15/stage; 91.18% less, 11.33× fewer; 1,860 saved)** |

Mock DuckDB constraint: `PRIMARY KEY(snapshot_date, stage_id, field, filter_key, whoscored_player_id, whoscored_team_id)`.

### Frozen live run (`...\live_v1_run\`)

Executed earlier: started `2026-12-23T06:09:35Z`, main runtime `77.798 s`, `live_network = true`. Verified read-only here:

- **Requests/Bronze:** 16 explicit requests all HTTP 200 (14 main + 2 follow-up); 16 Bronze files, 899,339 B gzip; all 16 `raw_sha256` values recomputed from stored `.gz` and matched.
- **Tables:** `player_match_stats` 159; `match_events` 6,207; `standings_snapshots` 20; `match_details` 4; `player_season_summary` 474; `player_season_stats` 2,260; `team_season_stats` 20. SQLite: 4/4 jobs `parsed`, 8/8 checkpoints `done`.
- **D1:** duplicate Summary IDs `113069`, `366116`, `369430`, `400496`, `416208` (each on 2 teams, 10 rows); Overall xG duplicates `366116`, `400496`. Both PKs include `whoscored_team_id`; 474 + 2,260 rows retained.
- **D2:** trace `table_id = standings-25544-grid`, `rows = 20`, `unique_teams = 20`; artifact contains 20 `data-team-id` occurrences. `fix_viability.json`: raw SSR shell 0 rows vs DOM parse 20 rows / 20 unique teams.
- **D3:** `team_table.status = "partial"`; one feed `team_xg:Overall:all_for` (HTTP 200, 9,079 B raw / 1,483 B gzip, 20 rows, 20 teams, ΣxG 538.007); follow-ups redirected to `/404.html?aspxerrorpath=/statisticsfeed/1/getteamstatistics`; 8 states absent.
- **D4:** match 1983703 has 1,514 events / 1,513 distinct IDs; collision pair `(3011955239, seq 493, Aerial)` and `(3011955239, seq 11388, OffsideGiven)`; max ID 3,011,970,427. Match 1983719 card `3011446285` seq 361 minute 40 stored with `player_id = NULL`; 69/6,207 events have null player, and this is the only Goal/Card among them.
- **D5:** `network_log.json` 14 requests, `finished_at 06:12:11Z`; merged `trace.json` 16 requests, `finished_at 06:18:22Z`; team checkpoint `06:17:07Z`. Main-run listener: 296 responses / 260 aborted (153 image, 57 stylesheet, 49 tracker/accounts, 1 auto-feed); follow-up outside those counts.

### Tests and gates

Touched files are format/lint clean; `mypy main.py` passes; `pytest -q` gives **80 passed** (77 + 3 new). Full `ruff check` passes; full `ruff format --check` still flags only pre-existing [`v1-phase1.0-probe.md`](v1-phase1.0-probe.md) lines 276–292. No live requests made.

## Decision records

### D1 — Team-qualified player-season PKs (recommended ADR)

- **Lock:** `player_season_stats` PK `(snapshot_date, stage_id, field, filter_key, whoscored_player_id, whoscored_team_id)`; `player_season_summary` PK `(snapshot_date, stage_id, field, whoscored_player_id, whoscored_team_id)`.
- **Why:** real feeds repeat player IDs across teams; player-only keys collide and drop 5 Summary + 10 xG rows (474→469, 2,260→2,250). Team-qualified keys preserve both rows and are verified in live DuckDB and mock rerun; tests pin same-ID/two-team inserts for both tables.
- **Rejected:** player-only PK (data loss); dedupe by player ID or `ON CONFLICT` overwrite (hides rows/drops one team); surrogate-only key (breaks idempotent upsert); mass quarantine (discards rows before source decision). A player-team bridge dimension can come later but does not replace this natural key.
- **Consequence/open:** production season DDL/tests must adopt both keys. Whether cross-team IDs are source mis-mappings or legitimate listings is unresolved; keep both rows while the data-quality ticket is open.

### D2 — Standings as rendered final DOM (recommended ADR)

- **Lock:** standings Bronze is **post-JavaScript final DOM**, captured after waiting for the row selector plus 600 ms settle; parser reads the grid from that artifact.
- **Why:** raw SSR shell had 0 rows (`fix_viability.json`); DOM capture produced 20 rows / 20 unique teams and artifact contains the grid + 20 `data-team-id` rows. Raw-only capture silently yields zero standings.
- **Rejected:** `response.body()` only (empty table); alternate endpoint (unneeded V1 scope/source change); fixed sleep alone (timing-fragile); dual raw-SSR + DOM artifacts (possible future forensic option, unnecessary V1 complexity).
- **Consequence:** artifact contract must state rendered DOM, not server bytes; validate selector stability and other stages (only 25544 was exercised live).

### D3 — Team xG partial policy and scope (recommended ADR)

- **Lock:** store only observed states and checkpoints; mark team table `partial`; treat the 8 missing Home/Away/penalty-excluded states as unavailable pending parameter discovery, never as zero/estimates; do not retry soft-404 loops. Separately decide V1 scope: Overall/all_for only as explicitly partial, or defer team xG.
- **Why:** only `Overall/all_for` returned data (1/9 states, 20 teams, ΣxG 538.007); follow-ups returned HTTP 200 redirects to a 404 page; catch recorded `failed_soft_404` and deleted pending checkpoints; SQLite retains one team checkpoint.
- **Rejected:** retrying failing parameters (extra load, no success signal); fabricating splits (false analytics); leaving failed states pending forever; marketing the 20-row table as a complete sweep.
- **Consequence:** team xG answers limited to Overall/all_for; dashboards must show partial; proven xG coverage is 6/6 player states + 1/9 team states, not 15/15.

### D4 — Composite event key and null-player preservation

- **Lock:** keep `(whoscored_match_id, source_event_id, source_event_seq)` with BIGINT `source_event_id`; keep the null-`player_id` card as an unattributed/team-level event, never guess a player.
- **Why:** 1983703 preserves both ID-collision rows (1,514 events / 1,513 IDs); IDs exceed INT32; 1983719 card `3011446285` seq 361 is persisted with null player. A two-column PK would drop one event; INT32 would overflow.
- **Rejected:** two-column PK; INT32; dropping null-player events (undercounts cards); nearest-player attribution (fabrication).
- **Consequence:** card analytics must distinguish player-attributed cards (live sample 19 yellow + 1 red) from total card events (20 yellow + 1 red including unattributed).

### D5 — Ledger canonicalization

- **Lock:** for this frozen run, report 14 main + 2 follow-up = 16 total and document `network_log.json` as main-run snapshot; future runs emit one merged request ledger with one `finished_at` and explicit phase/runtime metadata.
- **Why:** `network_log.json` has 14 requests / `06:12:11Z`; merged trace has 16 / `06:18:22Z`; team checkpoint `06:17:07Z`; 296/260 browser counts cover main run only; all 16 Bronze hashes match.
- **Rejected:** editing `network_log.json` after the fact (falsifies snapshot); treating it as complete ledger (undercounts); discarding follow-up requests; equating `77.798 s` main runtime with total wall clock.
- **Consequence:** consumers must state snapshot vs merged basis; production needs a single ledger abstraction.

### D6 — Scope gate

- **Lock:** approve D1–D5 and authorize an ADR before production edits; move live fetch/parse from demo scripts into `src/dataderby/` on existing pipeline/`Fetcher` seams with tests after sign-off.
- **Rejected:** calling Phase 1 production-ready (production lacks season DDL/live adapter); promoting the demo script as-is (bypasses architecture boundaries); implementing DDL before sign-off (churn/risk).
- **Consequence:** Phase 1 production work starts only after this gate; ADR records D1–D3 at minimum and references D4/D5.

## Detailed fixes and rationale

1. **Shared PK + non-destructive fan-out setup.** `mock_phase1.py` owns the team-qualified xG PK; `ensure_fanout_tables()` adds `match_details` and team-qualified `player_season_summary` without dropping xG rows. Regression test 2 proves both season tables accept the same player ID on two teams and xG rows survive.
2. **Standings DOM wait.** `capture_page()` has a DOM branch: wait for selector, settle 600 ms, read `page.content()`, gate-check rendered bytes, return them. Live uses row selector + grid marker; rendered DOM, not raw SSR, is stored.
3. **Team xG partial handling.** `parse_team_xg_rows()` reads `teamTableStats` (team ID/name, matches, xG, xG/match). `GateError` deletes the pending checkpoint, records `failed_soft_404` and continues; only successful states land Bronze, mark done and upsert. Frozen trace shows partial status, one feed and note, matching one SQLite team checkpoint.
4. **Event/ledger invariants.** No event or logging code changed here; frozen DuckDB proves D4 invariants, and D5 documents current/future ledger semantics.

## Test / evidence matrix

| Test or check | Where | Pins | Result |
|---|---|---|---|
| `test_mock_player_season_pk_allows_same_player_on_two_teams` | [`tests/test_v1_live_fixes.py`](../../tests/test_v1_live_fixes.py) | Player `366116` on Everton and Man City in one xG state inserts 2 rows; row count 2, distinct teams 2. | Pass |
| `test_live_summary_pk_and_xg_table_survive_fanout_setup` | [`tests/test_v1_live_fixes.py`](../../tests/test_v1_live_fixes.py) | Fan-out setup creates Summary/Match Details without dropping xG; Summary and xG both accept player `400496` on Nottingham Forest and Crystal Palace, retaining 2 rows each. | Pass |
| `test_live_team_xg_parser_accepts_overall_rows` | [`tests/test_v1_live_fixes.py`](../../tests/test_v1_live_fixes.py) | Observed payload shape maps team 211 Brighton, 16 matches, xG 35.3853, xG/match 2.2116. | Pass |
| Offline mock rerun | `...\mock_run_after_live_fixes\` | Counts unchanged (175 / 6,007 / 78 / 702 / 1,404), 60/60 done, 0 network, crash resume 1 raw read / 0 fetch, 68 Bronze files / 882,698 B. | **PASS** |
| Frozen live viability | `...\live_v1_run\fix_viability.json` + artifacts | 16/16 200; all table counts; duplicate IDs; team-qualified PKs; collision pair; null-player card; DOM 20/20; team xG partial 1 state / 20 rows / Σ 538.007. | **overall_viable true** |
| Independent verifier | `...\lockin_build\verify_lockin.py` | 53 checks over mock/live traces, DuckDB constraints/counts/duplicates/collision/card/team xG, SQLite jobs/checkpoints, Bronze counts/bytes, 16 live gz hashes, DOM rows. | **53/53 PASS** |
| Report validator | `...\lockin_build\validate_report.py` | Required sections, all relative links, size 15–25 KB, SHA-256. | **PASS** |
| Quality gates | repo root, `uv run` | Touched format/lint, full lint, mypy, 80 tests pass; full format check has one pre-existing failure. | Pass with noted exception |

**Deliberately not asserted by tests:** live network/browser behavior, automated browser test of DOM selector, unit test of the team xG `GateError` loop, production integration, duplicate-ID source semantics, availability of missing team states, or multi-league behavior. Those rest on frozen artifacts or remain open decisions.

## Evidence

Commands ran from `C:\Users\Viren\codes\dataderby`; helpers/outputs live in `C:\Users\Viren\AppData\Local\Temp\opencode\live_v1_run\lockin_build\`.

```text
$ uv run python ...\lockin_build\verify_lockin.py
... 53 PASS lines (mock and live counts, PKs, duplicates, collision, card,
DOM rows, Bronze hashes/bytes, SQLite state, team xG sum 538.007) ...
OVERALL: PASS (53/53 passed)

$ uv run ruff format --check scripts/mock_phase1.py scripts/live_phase1_run.py tests/test_v1_live_fixes.py
3 files already formatted
$ uv run ruff check scripts/mock_phase1.py scripts/live_phase1_run.py tests/test_v1_live_fixes.py
All checks passed!
$ uv run ruff format --check
1 file would be reformatted, 44 files already formatted  (pre-existing docs\reports\v1-phase1.0-probe.md:276)
$ uv run ruff check
All checks passed!
$ uv run mypy main.py
Success: no issues found in 1 source file
$ uv run pytest -q
80 passed in 8.05s
```

Full format failure is pre-existing in a markdown code block untouched here; touched files are unchanged under format. Outputs are saved beside the scripts.

## Deviations and open items

| Item | Status / reason | Owner | Next action |
|---|---|---|---|
| Senior sign-off and ADR for D1–D5 | Pending; purpose of this report. No ADR created. | Senior engineer | Approve/reject each decision; request ADR in `docs/adr/` on keys, DOM capture, partial xG, event key, ledger. |
| Production player-season schema | Fixes live in scripts only; not in prod `sql/`/`src/`. | Data platform engineer | After sign-off add team-qualified DDL/upserts and tests mirroring regression cases. |
| Cross-team duplicate IDs | Unresolved source meaning; both rows retained. | Source/data owner | Audit IDs `113069`, `366116`, `369430`, `400496`, `416208` (xG `366116`, `400496`); decide keep/mark/quarantine. |
| Team xG 8 missing states / V1 scope | Not refetched; only Overall/all_for proven. | Scraping research + senior engineer | Find working parameters or confirm unavailable; choose Overall-only partial V1 or defer. |
| Standings DOM on other stages | Only stage 25544 validated. | Ingestion / QA | Add selector/replay checks for other stages; keep rendered-DOM label. |
| Merged ledger implementation | Frozen run keeps two artifacts; no logging change. | Observability/ingestion engineer | Emit one merged request ledger + `finished_at`; keep runtime/phase explicit. |
| Production live adapter | Still demo script. | Implementation engineer | Move fetch/parse into `src/dataderby/` on existing seams after ADR; test offline/live. |
| Index, README, evolution book | Scope limits this pass to one report. New `AGENTS.md` rule requires updating `docs/reports/project-evolution.html` on meaningful evolution; file is not present here. | Parent session | Update `docs/reports/README.md`, README links and project-evolution book per rule. |
| Full format gate | Pre-existing failure in [`v1-phase1.0-probe.md`](v1-phase1.0-probe.md) lines 276–292. | Release engineering / report owner | Reformat code block separately; do not claim full gate passed. |
| Single-league scope | Live run: 1 league, 4 matches, 1 snapshot date. | QA / implementation lead | Validate multi-league and timezone offsets in production pilot. |

## Risks and mitigations

| Risk | Mitigation |
|---|---|
| Old player-only PK silently drops production rows | Lock D1; add team-qualified PKs/tests before season tables ship; verify DuckDB constraints. |
| Cross-team duplicate IDs mix identities | Keep rows visible; data-quality ticket; label duplicates; no dedupe/guess. |
| DOM/JS change returns zero standings | Selector wait + grid marker; assert 20 rows; expand stage validation. |
| Partial team xG read as complete | Store observed states only; mark partial; report 1/9 and soft-404; record scope in ADR. |
| Soft-404 retries or gate challenges add load | Stop per state on `GateError`; delete pending checkpoint; no retry; keep gate checks/pacing. |
| Event collision or >INT32 ID loses data | Three-column PK + BIGINT; retain collision rows in production schema tests. |
| Unattributed card assigned to wrong player | Keep `player_id NULL`; separate player vs total card counts. |
| `network_log.json` undercounts follow-up | Report 14 main / 16 total; future single merged ledger. |
| Demo/production divergence | Gate D6: ADR then move parser/adapter into `src/dataderby/` with tests. |
| Pre-existing format failure masks new issues | Gate touched files separately; assign probe reformat owner. |

## Reviewer checklist

- [ ] Approve or reject D1 team-qualified PKs and authorize production DDL/tests.
- [ ] Approve D2 rendered-DOM standings capture and artifact labelling/parser contract.
- [ ] Approve D3 partial team xG policy and choose Overall-only partial V1 vs deferral.
- [ ] Approve D4 composite event key and null-player card policy.
- [ ] Approve D5 merged-ledger rule and 14+2 = 16 explanation for the frozen run.
- [ ] Approve D6 ADR-first gate before Phase 1 production implementation.
- [ ] Assign data-quality owner for duplicate IDs and research owner for missing team xG states.
- [ ] Confirm only this report was created in the repo; temp evidence/helpers are outside.
- [ ] Confirm 80 tests pass, mypy/lint pass, touched format passes; pre-existing probe format failure noted.
- [ ] Confirm index/README/project-evolution updates are handed to the parent session.

## References

- Live run: [`v1-live-4match-run.md`](v1-live-4match-run.md), [`v1-live-4match-run.html`](v1-live-4match-run.html)
- Architecture: [`v1-local-architecture.md`](v1-local-architecture.md), [`ADR 0001`](../adr/0001-local-only-sqlite-duckdb.md)
- Probes: [`v1-phase1.0-probe.md`](v1-phase1.0-probe.md), [`v1-scraping-endpoint-matrix.md`](v1-scraping-endpoint-matrix.md)
- Earlier mock: [`v1-mock-run.md`](v1-mock-run.md), [`v1-mock-run.html`](v1-mock-run.html)
- Rules/template: [`TEMPLATE.md`](TEMPLATE.md), [`AGENTS.md`](../../AGENTS.md)
- Code: [`scripts/mock_phase1.py`](https://github.com/Vr3n/dataderby/blob/c4c175d/scripts/mock_phase1.py), [`scripts/live_phase1_run.py`](https://github.com/Vr3n/dataderby/blob/c4c175d/scripts/live_phase1_run.py), [`tests/test_v1_live_fixes.py`](../../tests/test_v1_live_fixes.py), [`sql/002_duckdb_analytics.sql`](../../sql/002_duckdb_analytics.sql)
- Indexes for parent update: [`docs/reports/README.md`](README.md), [`README.md`](../../README.md)
- Frozen live inputs (temp, read-only): `C:\Users\Viren\AppData\Local\Temp\opencode\live_v1_run\` — `trace.json`, `summary.md`, `network_log.json`, `ops.sqlite3`, `analytics.duckdb`, `fix_viability.json`, `bronze\` (16 `.gz`).
- Post-fix mock (temp): `...\mock_run_after_live_fixes\` — `trace.json`, `summary.md`, `ops.sqlite3`, `analytics.duckdb`, `bronze\` (68 `.gz`); prior comparison: `...\mock_run\trace.json`.
- Helpers (temp): `...\live_v1_run\lockin_build\` — `verify_lockin.py`, `verification_evidence.txt`, `validate_report.py`, `report_validation.txt`.
- External sources observed by the earlier live run on 2026-12-23 (not contacted here): WhoScored EPL stage 25544 pages and `/statisticsfeed/1/getplayerstatistics`, `/statisticsfeed/1/getteamstatistics`.
