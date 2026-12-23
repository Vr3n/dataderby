# FotMob integration plan: deferred enrichment after WhoScored V1

**Status:** deferred; F0 gate blocking. **Date:** 2026-12-23.  
**Scope:** FotMob plain-HTTP SSR + static CDN JSON; captures league 47/season 36781/match 5795566; no code/live fetch.  
**Decision:** ADR for F0 + source/transport before F1.

## Goal

Add FotMob as a **complementary enrichment source after WhoScored V1 is stable**, not a replacement. WhoScored keeps event/chalkboard depth (1,429-1,608 events, coordinates, qualifiers, venue splits, per-90 matrices, formations); FotMob adds xG/xGOT/xA, physical metrics, stadium/attendance/referee/weather, shotmap and 79 leaderboards. Done = F0 approval, capture-validated HTTP adapters, crosswalk report, Bronze/Silver validation, budgets. Not implemented yet.

## What changed

| File | Change | Why |
|---|---|---|
| `docs/reports/v1-fotmob-integration-plan.md` | New deferred plan | F0-F4 contract, DDL, validation, budgets, gates; temp `integration_notes/` holds read-only evidence |

This task changed only this report + temp notes; index/ADR parent-owned.

## Design decisions

### 1. F0 compliance and legal gate (blocking)

Probe-reported (no saved robots snapshots): `www.fotmob.com` allows `/`, disallows `/api/*`, `/auth/*`, `/info`, `/health`, `/contact_us`; footer quote: *"The use of automatic services (robots, crawler, indexing etc.) as well as other methods for systematic or regular use is not permitted."* `data.fotmob.com/robots.txt` returns 403 S3 `AccessDenied` (no published rules; absence != permission); `pub.fotmob.com` disallows `/`.

F0 = **written operator/legal decision** for allowed SSR + static CDN JSON. Until then: no production ingestion/schedules/browser automation; no `/api/*`; no Turnstile interaction/bypass; no `pub.fotmob.com`, heatmap, pass-network, liveticker, superlive, `table.fot.gz`. Archive robots + footer on approval day; re-check each season/on 403; denial = stop + ADR.

### 2. Transport and adapters (plain HTTP only)

- **SSR**: plain GET (Chrome UA, gzip, timeout) of allowed league/match HTML; one league HTML/league/season (fixtures/stats/teams `pageProps` identical; `page=13` ignored); parse `__NEXT_DATA__`; record `buildId`/route; `pageUrl` is an opaque match route (strip fragment), never slug home/away.
- **CDN**: 79 `fetchAllUrl` JSONs only after F0 CDN approval; `topstats.json` separate top-3, not fetched.
- **Cache/stop**: conditional GET (`If-None-Match`/`If-Modified-Since`); 304 updates metadata, no body. HTML/CDN max-age 3600/60 are cache signals, not poll intervals. Concurrency 1, 2-5 s jitter (1.2 s floor). 403/429/Turnstile/challenge/off-domain stops batch: no in-run retry, proxy, spoofing or stealth; alert + keep snapshot. 5xx/timeouts retry next run (<=3); re-check robots each season/after 403.
- **Patchright**: not V1; optional only if F0 amendment approves a rendered-only surface and HTTP is insufficient; never Turnstile or `/api/*`.

### 3. Identity and crosswalk

- **League/season**: `fotmob_league_id` 47, `fotmob_season_id` 36781 = `2026/2027` from `seasonStatLinks[0].TournamentId`/`fetchAllUrl`; map WhoScored stage 25544 only via validated crosswalk; match page lacks season id.
- **Match**: `fotmob_match_id` (`5795566` string in `pageProps.general`, int in `lineup.matchId` -> BIGINT), slugs, UTC kickoff, round, home/away ids; crosswalk on `(league, season, round, kickoff_utc, home_team_id, away_team_id)` -> `whoscored_match_id`; unresolved NULL + report.
- **Fixtures**: structured `home.id`/`away.id`; slug home-first only **190/380** (190 reversed); first-unplayed 161 vs zero-based 160; H2H `finished:false` + date conflict. Fixtures are schedule authority: state from `status.started/finished/cancelled/awarded`, never slug/H2H/index.
- **Teams/players**: team map = normalised name + fixture pairs + round + kickoff; player = `fotmob_player_id` + `fotmob_opta_id` (all 40; e.g. `141746`), fallback name + mapped team + season/appearance; ambiguous/missing NULL + report; never name-only.
- **Provider isolation**: FotMob/Opta xG/xGOT/xA vs WhoScored feeds; never blend/difference/backfill. Source ids/URLs/keys use `fotmob_*`; cross-provider views need `xg_provider` (`fotmob`/`whoscored`) + model/version, never bare merged `xg`.

### 4. Bronze contract

Raw under `data/bronze/fotmob/...` (`raw_path` POSIX), e.g. `bronze/fotmob/match/match_id=5795566/fetched_at=<UTC>.html.gz`.

- Preserve gzip; if auto-decoded, store normalised gzip (`mtime=0`, level 9) and flag it. `raw_sha256` hashes **stored bytes**; also `decoded_sha256`/`decoded_bytes`. Manifest: `fotmob_url`, kind, ids, `fetched_at_utc`, status, ETag/Last-Modified/Cache-Control/Encoding/Length, `buildId`, raw/decoded hash/path, parser version, state. Dedupe by content; 304 = revalidation event, no body.
- **Atomic/crash-safe**: temp -> fsync -> `os.replace`; never overwrite. SQLite `pending -> in_progress -> fetched -> parsed` (`fotmob_ingest_units`): seal/verify raw before `fetched`; parse raw only; one DuckDB tx; then `parsed`. Parse failure stays `fetched`, raw retry no refetch (<=3); post-commit failure stays `fetched`, idempotent; stale >10 min -> `pending`.

### 5. Silver DuckDB DDL proposals

Compact DuckDB schema: ids `BIGINT`, metrics `DOUBLE`, flags `BOOLEAN`, dates `DATE`, timestamps `TIMESTAMPTZ`, omitted text `VARCHAR`; add `raw_sha256` per row from manifest; source ids/URLs/keys are `fotmob_*`. Lineup metrics map from `.performance`; events are `{type:...}` objects; unused subs lack stat keys.

```sql
fotmob_fixtures: fotmob_league_id, fotmob_season_id, snapshot_date, fotmob_match_id, fotmob_round, kickoff_utc, fotmob_home_team_id, fotmob_away_team_id, fotmob_finished, home_score, away_score, reason_short, home_red_cards, away_red_cards, fotmob_page_url; PK(fotmob_league_id,fotmob_season_id,snapshot_date,fotmob_match_id)
fotmob_match_info: fotmob_match_id PK, fotmob_league_id, fotmob_season_id, kickoff_utc, fotmob_home_team_id, fotmob_away_team_id, home_score, away_score, attendance, fotmob_stadium_name, stadium_capacity, fotmob_referee_id, fotmob_referee_name, weather_temp_c, weather_wind_speed, weather_description
fotmob_team_match_stats: fotmob_match_id, period, side, fotmob_group_key, fotmob_stat_key, stat_value, stat_total, stat_format, stat_seq; PK(fotmob_match_id,period,side,fotmob_group_key,fotmob_stat_key); CHECK(side IN ('home','away'))
fotmob_player_match_stats: fotmob_match_id, fotmob_player_id, fotmob_team_id, fotmob_opta_id, fotmob_group_key, fotmob_stat_key, stat_value, stat_total, stat_bonus, value_type, has_value, is_goalkeeper; PK(fotmob_match_id,fotmob_player_id,fotmob_stat_key)
fotmob_match_events: fotmob_match_id, fotmob_event_seq, fotmob_event_id, event_type, minute, added_time, is_home, fotmob_player_id, fotmob_team_id, new_score_home, new_score_away, card_type, fotmob_shot_id, fotmob_shot_xg, fotmob_shot_xgot, is_placeholder; PK(fotmob_match_id,fotmob_event_seq)
fotmob_shots: fotmob_match_id, fotmob_shot_id, event_type, fotmob_team_id, fotmob_player_id, fotmob_keeper_id, minute, period, x, y, blocked_x, blocked_y, goal_crossed_y, goal_crossed_z, fotmob_xg, fotmob_xgot, shot_type, situation, is_blocked, is_on_target, is_from_inside_box, is_own_goal, is_saved_off_line, on_goal_x, on_goal_y, on_goal_zoom_ratio; PK(fotmob_match_id,fotmob_shot_id)
fotmob_lineups: fotmob_match_id, fotmob_team_id, side, fotmob_player_id, fotmob_player_name, fotmob_role, shirt_number, position_id, age, is_captain, rating, distance_m, top_speed, sub_in_minute, sub_out_minute, fotmob_formation, fotmob_coach_id; PK(fotmob_match_id,fotmob_team_id,fotmob_player_id)
fotmob_season_stats: fotmob_league_id, fotmob_season_id, snapshot_date, filter_key, entity_scope, fotmob_stat_name, fotmob_category, fotmob_header, fotmob_participant_id, fotmob_team_id, fotmob_rank, stat_value, sub_stat_value, minutes_played, matches_played, stat_value_count, positions_json, fotmob_participant_name; PK(fotmob_league_id,fotmob_season_id,snapshot_date,filter_key,entity_scope,fotmob_stat_name,fotmob_participant_id,fotmob_team_id); CHECK(entity_scope IN ('player','team'))
```

Aux: `fotmob_season_stat_catalog` (fetch URLs/top-3; PK league/season/snapshot/scope/name); `fotmob_match_referee_stats` (normalised type/value/value_type/average/total; PK match/type); optional `fotmob_standings` (table_split/team/rank/played/won/drawn/lost/GF/GA/GD/pts/scores; PK league/season/snapshot/table_split/team) only if F0 allows. `filter_key='overall'`.

**Validation/key rules:**
- **Team stats**: 3 periods; 8 groups; 54 entries = 7 headings + **47 real rows**, **41 unique keys**; 6 keys repeat across groups -> PK group+key; 282 rows. Raw value/total only; no `All=1H+2H`: 94 values, **88 exact/6 off; 89 within ±0.01/5 off**; e.g. `expected_goals_set_play` 0.12 vs 0.11 passes tolerance; possession/distance off.
- **Player stats**: **40/31/9** (9 unused in lineups). Pooled over 31 active: **78 slots / 65 keys / 13 keys in >1 group**; only **3 repeat within one player's own groups** (assert equal, dedupe); outfield top_stats 25; outfield totals 57 slots/54 keys; 31-slot bucket = 1 outfield + 2 GKs (GK 31 each); 17 missing -> `has_value=false`; **no cards key**.
- **Shots**: 27; xG `4.032506`, xGOT `4.497353`, 5 goals; team 1.19/2.84 & 2.46/2.04; player within 0.011 (12 scorers, 0 mismatch); shotmap on-target 21 vs team 12 -> team official.
- **Events/lineups**: 26 events (Goal5/Card6/Sub9/Comment2/AddedTime2/Half2); 5 Goal-shot joins; eventId 0 -> sequence PK; `isHome` absent AddedTime/Half, false Comment; added 45+4; 40 lineups (22+18); matchId int; stats under `.performance`; unused subs lack keys; referee total/perMatch/unknown normalised.
- **Fixtures/leaderboards**: 380=38x10, 20x38; 160/220; red 11/17; first-unplayed 161 vs 160; slug reversal. 79=48+31, 79 URLs; topThree 237; topstats separate top-3 (237, not full); CDN 194/400/469/20/20; no zero-fill; ParticiantId -> `fotmob_participant_id` (0 teams), join team id (names absent 30/31); ties (goals max 193/194); `StatValueCount`/`SubStatValue` unresolved.

### 6. Refresh, cadence, budgets and failure

Wire gzip is capture-reported (chunked, no `Content-Length`); local gzip-9: league 151-152 KB, match 161.7 KB.

| Asset | Cadence | Budget | Notes |
|---|---|---|---|
| League HTML | 1 GET/league/day; optional ETag recheck after matchday | 154.4 KB wire gzip / 1.45 MB decoded | 380 fixtures, table, top-3 of 79, 79 URLs; never 3 routes |
| Match HTML | 1 GET/finished match; first kickoff+125 min, then +10 min <=3 checks, then `match_timeout`; no live polling | 166.8 KB wire gzip; EPL 380 ~63.4 MB (~62 MB); four leagues ~253 MB (~0.24-0.25 GB) | All match xG/team/player/shot data here |
| Top-3 | Covered by league HTML | 0 extra | 237 rows; `topstats.json` separate top-3 |
| Full leaderboards | 79 CDN JSON/league/refresh (48+31); daily heartbeat and/or post-round, not per match | 5 sampled 937-23,253 B gzip; ~**0.75-0.79 MB gzip / 8.9 MB decoded per league refresh**; 4 leagues = 4 HTML + 316 JSON = **320 GET** | **74/79 unmeasured**; ETag/Last-Modified; cap/run |
| Per-match xG sweep | **Not needed** | 0 extra | WhoScored 4 stages = **660-708 calls** (165-177 x4; 680-820 with positional add-ons); slim xG mock 180/12; different scope |

Content-hash dedupe; 304 creates no artifact; skip `parsed` unless new snapshot/ETag. 403/429/challenge stops batch, alerts, keeps last snapshot; 5xx/timeouts retry next run (<=3); drift leaves `fetched` for raw replay; no partial Silver.

### 7. Phases and acceptance gates

| Phase | Deliverables | Acceptance gate |
|---|---|---|
| **F0** | Written legal/operator decision; archived robots + footer; allowlist; ADR | Approval covers SSR + CDN; denied/qualified = stop; no network yet |
| **F1** | Offline SSR/CDN adapters/parsers; identity + crosswalk; EPL contract | Captures pass: 380/160/220, 1 match, unresolved ids reported; zero live calls |
| **F2** | Bronze landing/manifest/crash-safe; Silver DDL; DuckDB upserts | Validation passes; idempotent rerun; parse-failure resume raw once/0 refetch |
| **F3** | 79-category catalog/ingest + coverage; optional standings if approved | 79/79 URLs resolved or failures recorded; coverage/ranks preserved; no zero-fill |
| **F4** | Scheduler, ETag/TTL, budgets, 403/429 stop, alerts; EPL pilot | 1 HTML/league/day, match +125 min, 79 JSON/refresh, 0 xG sweep; mocked stop; pilot sizes |

WhoScored V1 stability precedes F1; F0 may run in parallel only as a decision; no FotMob production write before both.

### Rejected alternatives

- **Patchright/Edge/hydrated browser.** 96 requests, 403 `TURNSTILE_SILENT`, 0 rows; plain HTTP is lighter.
- **Direct `/api/*`, `pub.fotmob.com`, heatmap/pass-network/table.fot.gz.** Disallowed/absent; only with written F0 permission + ADR; never Turnstile.
- **Replacing WhoScored for events.** 26 incidents + 27 shots lack passes/tackles/take-on coords, qualifiers, venue splits and formation changes.
- **Three routes/pagination or `topstats.json` as full.** Identical payloads; topstats is 3 rows/list; minimum = one HTML + 79 CDN URLs.
- **Slug/name-only ids, generic half-sum, merged xG, shotmap on-target.** Contradict pinned evidence (190/380 slugs, 3 within-player repeats, 21 vs 12 on-target, separate models).

## Test matrix

Tests to add after F1/F2 (none added here):

| Test | Pins |
|---|---|
| `tests/test_fotmob_transport.py` | allowlist; HTTP gzip; ETag/304; concurrency 1; 403/429/challenge/off-domain stop; no browser/`/api/*`/`pub` |
| `tests/test_fotmob_parse.py` | fixtures 380/160/220, home/away, slug; team 3x(47 rows,41 keys), half-sum 88 exact/89 tolerance; players 40/31/9, pooled 78/65/13, 3 within-player repeats; shots 27/4.032506/4.497353/21 vs 12; events 26; lineups 40 |
| `tests/test_fotmob_state.py` | Bronze raw hash+decoded, atomic, dedupe, `fetched` resume raw once/0 refetch, idempotent upsert; crosswalk/36781/`xg_provider`; leaderboards 79/237/CDN counts/no zero-fill; schedule +125m cap 3, 79 JSON/refresh, 0 xG sweep |

**Not asserted:** live network/F0 outcome, 74/79 unmeasured files, other leagues/ET, browser hydration, standings/heatmap/pass-network, code/SQL/tests.

## Evidence

Read-only checks (no network; `integration_notes/verify_plan.out.txt`):

```text
$ python -X utf8 C:/Users/Viren/AppData/Local/Temp/opencode/fotmob/integration_notes/verify_plan.py
PASS  pageProps hashes equal; periods 47 rows/41 keys; half-sum 94: 88 exact, 89 within 0.01
PASS  players 40/31/9; pooled 78/65/13; 3 within-player repeats; missing 17; shots 27; xG=4.032506 xGOT=4.497353; on-target 21 vs 12
PASS  events 26; lineups 40; 79=48+31 URLs; topstats 237; CDN 194/400/469/20/20; fixtures 380/160/220; slug 190/190
OVERALL: 38/38 checks passed
```

Post-write `validate_plan.py`: links resolve, 8 baseline inputs unchanged (research updated externally), only this report added, size 12-18 KB. No network/code/SQL/test change; `ruff`/`mypy`/`pytest` gates not run (docs-only; unrelated tree changes).

## Deviations and open items

- **F0 unresolved:** footer ToS vs robots Allow and `data.fotmob.com` 403 block ingestion; robots rules probe-reported (no saved snapshots yet); no schedules.
- **Coverage/scope:** one league/season/match; **74/79** CDN files unmeasured; no ET/penalties/own goals/red cards; measure in F3. Only this report + temp notes; index/README links and ADR left to parent before F1.
- **Arithmetic/provenance:** four-league refresh = 4 HTML + 316 JSON = **320 GET**; WhoScored 4 stages = 660-708 calls (165-177 x4), 680-820 only with positional/situational add-ons. Robots/wire gzip are probe/capture-reported.
- **Open/decisions:** CDN approval; snapshot cadence + ETag; identity coverage threshold; referee/lineup tables; rendered-surface amendment. `StatValueCount`/`SubStatValue`/referee `"unknown"`/momentum unresolved; standings optional; heatmap/pass-network/liveticker/superlive/`table.fot.gz` out of scope.

## Risks and mitigations

| Risk | Mitigation |
|---|---|
| ToS forbids systematic use despite robots Allow | F0 written decision/archive; deny = stop; WhoScored primary |
| Cloudflare expands to HTML/CDN | Plain HTTP, concurrency 1, jitter; 403/429/challenge stops batch; no bypass |
| `data.fotmob.com` robots 403 | F0 CDN approval; low counts (79/league/refresh), ETag, stop on 403 |
| Schema drift | Raw Bronze + hash + `buildId` + parser version; contract tests; fail loudly |
| Identity wrong / provider drift / scope creep | Structured ids + UTC/round crosswalk, NULL + report; `xg_provider`, pinned exceptions; hard caps, no per-match sweep |

## Reviewer checklist

- [ ] F0 approval + archived robots/footer before network; no `/api/*`, Turnstile, `pub`, heatmap/pass-network/`table.fot.gz`; plain HTTP SSR + approved JSON only, no Patchright V1.
- [ ] Structured home/away, UTC/round, 47/36781 mapping, validated crosswalk; quirks unused; unresolved NULL + reported; `fotmob_url` + `fotmob_*`, no `source_*`; xG isolated/`xg_provider`.
- [ ] Bronze gzip, stored-byte `raw_sha256` + decoded hash, atomic, manifest/buildId/ETag, fetched->parsed resume/no refetch.
- [ ] PKs keep 47 rows/period (41 keys), 40/31, 27 shots, 26 events, 79 categories; no All=halves, zero-fill, fabricated cards.
- [ ] Budgets (1 HTML/league/day, +125m cap, 79 JSON/refresh, 0 sweep), links/baseline valid; index/ADR parent-owned.

## References

- Internal: [`v1-fotmob-research.md`](v1-fotmob-research.md), [`v1-scraping-endpoint-matrix.md`](v1-scraping-endpoint-matrix.md), [`v1-phase1.0-probe.md`](v1-phase1.0-probe.md), [`v1-mock-run.md`](v1-mock-run.md) - sources/baseline.
- [`TEMPLATE.md`](TEMPLATE.md), [`AGENTS.md`](../../AGENTS.md), [`ADR 0001`](../adr/0001-local-only-sqlite-duckdb.md).
- Temp: `.../opencode/fotmob/` (`integration_notes/verify_plan.py`, `data_inventory.json`, `analysis_findings.md`); captures (2026-12-22): `www.fotmob.com/robots.txt`, `data.fotmob.com/robots.txt`, `/leagues/47/...`, `/matches/...`, `/stats/47/season/36781/<stat>.json`.

