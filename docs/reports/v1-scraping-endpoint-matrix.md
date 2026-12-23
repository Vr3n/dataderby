# Scraping endpoint matrix and RPS-efficient pipeline plan

**Status:** research complete (Phase 1.0/1.1 planning)
**Date:** 2026-12-22
**Scope:** WhoScored match centre (player statistics + chalkboard), team statistics page, player statistics page
**Evidence:** six swarms; live probes sequential, single headed Edge/Patchright session, offscreen, route aborts, 4–5 s pacing, no gate/403/429. Raw notes in `C:\Users\Viren\AppData\Local\Temp\opencode\` (`match_centre_probe.md`, `team_stats_probe.md`, `player_stats_probe.md`, `match_player_stats_probe.md`, `endpoint_matrix.md`, `match_data_inventory.md`).

## 1. Match centre — Player Statistics + Chalkboard

### Key finding: one document request gives everything

**There is no working match-player-statistics feed.** The official bundle endpoint
`/statisticsfeed/1/getmatchcentreplayerstatistics` returns a 200 HTML soft-404
(710 B) for match `1983703`. Calling `/statisticsfeed/1/getplayerstatistics`
with `matchId=1983703&teamIds=15&matchCentreStatistics=true` returns **season**
player rows (multiple competitions/seasons; `matchId` ignored) and is not match
data. `statColumns` differ by category; non-summary categories returned empty
columns and byte-identical payloads.

**Minimal reliable strategy: fetch `GET https://www.whoscored.com/Matches/{match_id}/Live/` once (slugless works, 301 → lowercase `/matches/{id}/live/` 200).** Its HTML embeds
`require.config.params["args"].matchCentreData` plus `matchCentreEventTypeJson`
and `formationIdNameMappings`. Everything for the match-centre Player Statistics
tabs and Chalkboard is already in that one response — **0 additional feed calls**.

### Match-centre Player Statistics tabs

Per team (home and away), the UI has **4 tabs**:
**Summary, Offensive, Defensive, Passing**. The wiring makes 8 renderer calls
(`{home,away} × {summary,offensive,defensive,passing}`), but that feed path is
broken/season-only; derive the tables from `matchCentreData`:

- Source: `home.players[]` / `away.players[]` with `stats: {statName: {minute: value}}` and `events[]`.
- Player identity keys: `playerId, shirtNo, name, position, height, weight, age, isFirstEleven, isManOfTheMatch, field, stats`; optional `subbedIn*`, `subbedOut*`. Bench players lack `isFirstEleven` and have `position="Sub"`.
- Stat semantics: 35 additive count maps (sum minute buckets; `possession` is a **count**, not %), 4 rate maps (`passSuccess`, `aerialSuccess`, `tackleSuccess`, `dribbleSuccess` — never sum/average), corrupt `throwInAccuracy` (derive from `throwInsAccurate / throwInsTotal`), sparse `ratings` snapshot (take max-minute value).
- No native player goals/assists/cards/minutes/xG/xA. Derive goals/assists/cards from `events` (`Goal` events, `relatedPlayerId` for assists, `Card` events), own goals/penalties from event qualifiers; map columns per tab:
  - **Summary:** shotsTotal, shotsOnTarget, passesKey, pass% from counts, aerialsWon, touches, final rating; incidents from events.
  - **Offensive:** goals/assists from Goal events; dribblesWon, dispossessed, offsidesCaught; fouls won/unsuccessful touches from Foul/BallTouch events.
  - **Defensive:** tackleSuccessful, interceptions, foulsCommited, offsidesCaught, clearances, shotsBlocked; own goals from events.
  - **Passing:** passesTotal, pass% from counts, passesKey; accurate crosses/long balls/through balls from Pass-event qualifiers `Cross`, `Longball`, `Throughball`.
- Verified totals for 1983703: Chelsea 19 shots / 5 SOT / 15 key passes / 566 passes / 90.6 PA% / 796 touches; Villa 2 goals / 27 successful tackles / 36 clearances / 59 long balls.

### Chalkboard — all data points from the same document

No separate chalkboard endpoint; it is client-rendered from `matchCentreData.events` + `matchCentreEventTypeJson`.

- **16 filter categories** (exact labels/sub-filters): Shots (Results/Zones/Situation/Body Parts), Passes (Pass Type/Length/Height/Body Parts/Direction/Target Zone), Dribbles, Tackles Attempted, Interceptions, Clearances, Blocks, Offsides, Fouls, Aerial duels, Touches, Loss of possession, Errors, Saves, Claims, Punches. Filter ids are `group_subgroup_filter` (e.g. `0_0_0`, `1_5_1`).
- **Events:** sample match 1983703 has 1,514 events, 33 event types, 84 qualifier types, 219-entry event-type enum. Event fields: `id, eventId, minute, second, teamId, playerId, x, y, expandedMinute, period, type, outcomeType, qualifiers, satisfiedEventsTypes, isTouch`; optional `endX/endY`, `blockedX/Y`, `goalMouthY/Z`, `relatedEventId/relatedPlayerId`, `isShot`, `isGoal`, `cardType`.
- **Coordinates:** x 0–99.7, y 0–100; `endX/endY` 0–100; goalMouth/blocked coords; both teams attack toward x=100.
- **Uniqueness trap:** `id` has one collision (1,513 distinct), `eventId` has 988 distinct (526 repeats); composite `(id, eventId)` is unique across all 1,514 rows. `incidentEvents` duplicate a subset of `events` — do not ingest both.
- **Other data:** 14 `shotZones` buckets per team (`{stats:{minute:{count, goalCount}}}`), formations segments (formation name/id, period, expanded start/end, captain, slots, positions), period/minute limits, timeline, player selector lists, `playerIdNameDictionary` (40 entries).

## 2. Team statistics page

Target:
`https://www.whoscored.com/regions/252/tournaments/2/seasons/11141/stages/25544/teamstatistics/england-premier-league-2026-2027`

Live probe: HTTP 200; raw doc 146,193 B; 24 live requests (1 doc, 16 scripts, 7 XHR), 34 aborted; no gate.

### Core endpoint — one table per call

`GET https://www.whoscored.com/statisticsfeed/1/getteamstatistics`
JSON body (header `text/html; charset=utf-8`), keys `teamTableStats, paging, statColumns`; returns all 20 teams in one response.

Base params:
`category, subcategory, statsAccumulationType, field=Overall|Home|Away, tournamentOptions=, timeOfTheGameStart=, timeOfTheGameEnd=, teamIds=, stageId=<stage>, sortBy, sortAscending=, page=, numberOfTeamsToPick=, isCurrent=true, formation=, incPens=, against=`

| Tab | category / subcategory | Sort | Splits | Notes |
|---|---|---|---|---|
| Summary | `summaryteam / all` | `Rating` | Overall/Home/Away | 3 calls |
| Defensive | `summaryteam / defensive` | `tacklePerGame`, ascending=false | 3 | 3 calls |
| Offensive | `summaryteam / offensive` | `shotsPerGame`, ascending=false | 3 | 3 calls |
| xG | `xg-teamstats / summary` | `xG`, ascending=false | 3 | `incPens=true|false`, `against=false|true`; All/Exclude penalties/Against = 9 calls; full 2×2 = 12 calls |
| Detailed | 23 `(category,subcategory)` pairs | `Rating` | 3 | `statsAccumulationType=1` = **Per 90 mins**; fixed `timeOfTheGameStart=0&timeOfTheGameEnd=5`, `page=1`; 23×3 = **69 calls** |

Live-confirmed `statsAccumulationType`: `0=Per game`, **`1=Per 90 mins`**, `4=Every X minute`, `2=Total`.
Live xG examples: All+For (`incPens=true&against=false`), Exclude penalties+For (`incPens=false&against=false`), Against (`incPens=false&against=true`).
Live Detailed sample: `category=shots&subcategory=zones&statsAccumulationType=0...` (use `1` for required per-90), `statColumns` `apps, subOn, minsPlayed, shotsTotal, shotOboxTotal, shotSixYardBox, shotPenaltyArea`.

Detailed 23 pairs:
- Defensive: `tackles/success`, `interception/success`, `fouls/type`, `cards/type`, `offsides/type`, `clearances/success`, `blocks/type`, `saves/shotzone`
- Offensive: `shots/zones|situations|accuracy|bodyparts`, `goals/zones|situations|bodyparts`, `dribbles/success`, `possession-loss/type`, `aerial/success`
- Passing: `passes/length|type`, `key-passes/length|type`, `assists/type`

### Positional / Situational — separate datasource

`GET https://www.whoscored.com/stagestatfeed/{stageId}/stageteams/?against=<0|1>&field=<2|0|1>&teamId=-1&type=<id>`

- Body is **JS array literal**, not JSON: use `dataType:"array"` / `new Function("return "+text)()`; positional nested arrays, no headers.
- Live example: `https://www.whoscored.com/stagestatfeed/25544/stageteams/?against=0&field=0&teamId=-1&type=2` (790 B).
- Field mapping: `field 2=Overall, 0=Home, 1=Away`; `against 0=For, 1=Against`.
- Types: `2` Attack Sides, `6` Shot Directions, `7` Shot Zones, `3` Action Zones; `8` Goal Types, `11` Pass Types, `18` Card Situations; `25` `teamsPlayed` helper.
- Inline page args embed **Overall/For defaults** for types 2 (`touchChannels`), 8 (`goalTypes`), 25 (`teamsPlayed`) → 0 requests for those defaults.
- Default baseline needs 5 calls (types 6,7,3,11,18 Overall/For); full states = **31 calls** after embedded defaults (type2/3/18 field-only; type6/7/8/11 field+against).

### Team request totals per stage

- Named tabs (4 tabs × 3 splits) + Detailed per-90 69 calls = **81 calls** with xG All; **87 calls** with 3 xG named states (All/Exclude penalties/Against); **90 calls** with full 4 xG states? (12 xG + 9 core + 69 = 90).
- Add Positional/Situational: default 5 calls → **86 / 92 calls**; full states 31 calls → **112 / 118 calls**.
- **No single request returns multiple tables.**

## 3. Player statistics page

Target:
`https://www.whoscored.com/regions/252/tournaments/2/seasons/11141/stages/25544/playerstatistics/england-premier-league-2026-2027`

Endpoint: `GET https://www.whoscored.com/statisticsfeed/1/getplayerstatistics`
JSON body (header text/html), keys `playerTableStats, paging, statColumns`.

Param order:
`category, subcategory, statsAccumulationType, isCurrent, playerId, teamIds, matchId, stageId, tournamentOptions, sortBy, sortAscending, age, ageComparisonType, appearances, appearancesComparisonType, field, nationality, positionOptions, timeOfTheGameEnd, timeOfTheGameStart, isMinApp, page, includeZeroValues, numberOfPlayersToPick, incPens`
- `tournamentOptions=<tournamentId>`, `stageId=<stage>`, `isCurrent=true`, `sortBy=Rating`, `sortAscending=`.
- No `against` or `formation` param on player page.
- Tabs: Summary `summary/all`, Offensive `summary/offensive`, Defensive `summary/defensive`, Passing `summary/passing`; xG `xg-stats/summary` (`incPens=true` All / `false` Exclude penalties); Detailed lazy.
- Splits `field=Overall|Home|Away` live-confirmed; splits scope apps/minsPlayed.
- `statsAccumulationType`: `0=Per game`, **`1=Per 90 mins`**, `4=Every X minute`, `2=Total`; live-proven 0 vs 1 (João Pedro shotsTotal 2.428571 vs 2.781818). Default Detailed is 0; use `1` for per-90.
- Detailed: **16 categories / 23 selectable pairs** (same pair list as team Detailed: defensive/offensive/passing groups listed above; `conversion` exists in JS but not selectable). No Positional/Situational widgets; `#pitch` is a Detailed position filter.
- **Pagination efficiency:** default 10 rows/page; override **`numberOfPlayersToPick=1000&page=1`** to get full table in one call. Live: Summary `isMinApp=false` → **474 rows, 374,880 B, totalPages=1**; Detailed `shots/zones` per-90 Overall → **474 rows, 350,404 B**. Avoid 30–48 paginated calls per table.

### Player request totals per stage

- Summary/Offensive/Defensive/Passing/xG: 5 calls Overall (4 summary variants + xG All); 6 with xG Exclude penalties; 15 all splits (or 18 with both xG states).
- Detailed: 23 pairs × 3 splits = **69 calls** per accumulation mode (per-90 required).
- Total all splits + Detailed: **84 calls** (xG All) / **87 calls** (both xG states); no multi-table batching.
- Use `isMinApp=false`, `numberOfPlayersToPick=1000`, `page=1` for complete tables; default `isMinApp=true` hides low-minute players (298 vs 474 summary rows).

## 4. RPS-efficient scraping pipeline plan

1. **Match pages:** 1 document GET per finished match; derive Player Statistics tabs and Chalkboard locally from `matchCentreData` — **0 extra feed calls**. Never call the broken match-statistics endpoint. Use slugless `/Matches/{id}/Live/`.
2. **Team/player stats:** do **not** click through UI tabs; one headed page load per run to establish the session, then call feed endpoints directly from inside the page context with credentialed `fetch` (`page.evaluate`). Direct feed calls are 1 request per table vs UI clicks + scripts/iframes (~19 requests just to load page). One browser context reused across the whole sweep; recycle per policy only when needed.
3. **Scheduling:** match pages after full-time (kickoff +125 min, structured status, fixed 10-min deferral up to cap). Team/player stats on a separate daily heartbeat + end-of-matchday sweep per competition/stage, not per match.
4. **Request budgets (per stage):** team core+detailed 81 calls (xG All) / 87 (3 xG states) / 90 (4 xG states); + positional/situational default 5 or full 31; player 84/87 calls with `numberOfPlayersToPick=1000`. Treat these as hard budgets; abort on gate/403/429; checkpoint/resume per `(stage, category, subcategory, field, accumulation, filter)`.
5. **Pacing / anti-block:** single worker concurrency 1; 2–5 s random jitter between feed calls (never below 1.2 s floor); one headed browser session; route-abort images/media/fonts/CSS/ads/analytics/`/accounts/`/Cloudflare challenge; stop on 403/429/gate; verify robots.txt before each new season; no parallel swarms/browsers from same IP.
6. **Browser mode:** headed Edge/Patchright persistent context with temp profile, offscreen `--window-position=-32000,-32000`, `--disable-gpu`, `--mute-audio`, `--disable-background-networking`, `--renderer-process-limit=1`; ~840 MB working set measured, lower with asset blocking; true sandbox via Windows Sandbox/VM or Docker/WSL+Xvfb if stronger isolation needed.
7. **Deduplicate / skip work:** compare response content/hash and only upsert changed tables; fetch only required states (e.g., xG 3 named states vs full 2×2; positional/situational defaults embedded vs all states); consider less frequent detailed/positional sweeps than match pages if data cadence allows.
8. **Parsing:** `getteamstatistics`/`getplayerstatistics` JSON; `stagestatfeed` JS-array body needs safe parser (not `eval` in production; parse literal/transform or sandboxed JS evaluation); `matchCentreData` brace-matched JS object; events unique on `(id,eventId)`; player stats minute-map aggregation rules as in Phase 1.0 inventory.

## 5. Swarm evidence map

- Swarm 1: local endpoint archaeology (`f5c1e35` evidence pack, old endpoint params).
- Swarm 2: live match-centre probe — tabs, chalkboard inventory, lazy loader findings, budget cap caveat.
- Swarm 3: static endpoint/batching matrix — detailed pairs, xG filters, positional/situational types, player page wiring.
- Swarm 4: live team-statistics probe — verified URLs/params, response sizes, stagestatfeed live example, 86/112+ call counts.
- Swarm 5: live player-statistics probe — verified params, 23 detailed pairs, `numberOfPlayersToPick=1000` full-table batching, request totals.
- Swarm 6: live match-player-stats probe — official endpoint soft-404, candidate returns season data, `matchCentreData` suffices for all 4 tabs; minimal plan 1 document/0 feed calls.
