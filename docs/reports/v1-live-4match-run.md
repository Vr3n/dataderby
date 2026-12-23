# Live Phase 1 V1 run: four real Premier League matches, 16 requests, 77.8 s and three live surprises

**Status:** complete (live run executed 2026-12-23; this report and dashboard were built read-only from the frozen run outputs)
**Date:** 2026-12-23 (run started `2026-12-23T06:09:35Z`)
**Issues:** n/a
**Decision:** live-run implementation and evidence report. It records one schema correction (team-qualified player-season primary keys), one capture requirement (JavaScript-rendered standings DOM) and one partial result (team xG splits returned HTTP 200 soft-404 redirects). No ADR yet; the schema correction should become one if production DDL adopts it.
**Commit:** pending

## Goal

Prove the revised Phase 1 V1 flow against the real WhoScored site rather than against captured probes or synthetic feeds. One headed offscreen Microsoft Edge session driven by Patchright had to discover finished Premier League fixtures, enqueue them in SQLite, fetch one match HTML document per fixture, land every raw response as gzip Bronze before parsing, parse `matchCentreData` into DuckDB, capture live Overall standings, fan out to the player Summary table and six player xG states, attempt the team xG fan-out, and leave an auditable trace of requests, bytes, lifecycles, checkpoints and row counts. "Done" means the live run completed with `live_network = true`, every figure is re-verifiable from the frozen `trace.json`, `ops.sqlite3`, `analytics.duckdb` and 16 Bronze `.gz` artifacts, and every live deviation — including a duplicate-player-id primary-key collision and a soft-404 on team xG splits — is stated plainly rather than smoothed over. The main run took **77.798 s**; the team xG follow-up was recorded separately and merged into the final trace, and this build made **zero** live network requests while writing the report and dashboard.

## What changed / artifacts

This build wrote only two files inside the repository. Build and validation helpers, raw validation outputs, screenshots and the print preview live outside the repo under `C:\Users\Viren\AppData\Local\Temp\opencode\live_v1_run\report_build\`. No production code, SQL, tests, config, README or index was edited; the parent session owns the index/README updates.

| File / artifact | Change | Why |
|---|---|---|
| `docs/reports/v1-live-4match-run.md` | New technical report (this file). | Durable record of the live run: goal, flow, fan-out tables, ledger, live findings/schema corrections, evidence, limits, risks, reviewer checklist. |
| `docs/reports/v1-live-4match-run.html` | Wide technical-book live-run book rewritten in the Project Evolution Book style, **190,805 B**, SHA-256 `093708a11679836e2cad41be2a7c213b83d388bdeee64ad1f0a42809f79d77b8`. | Reader-facing visual report: animated live pipeline, 4 match cards, searchable 159-player match centre, 38 key events, all 20 standings and team xG rows, Summary/xG tabs, request ledger, live surprises and mock-vs-live evidence; wide sidebar layout, A−/A+/Night/Paper/Top, progress bar, no-JS, reduced-motion and print states. |
| `scripts/live_phase1_run.py` | Read-only implementation context; **not modified** by this build. | Defines the live flow: offscreen Edge launch args, route aborts, pacing defaults (`--pause 4.5`, `--feed-pause 2.5`, `--wait-ms 2500`), DOM wait selector, in-page feed fetches, and `ensure_fanout_tables()` which creates `match_details` / `player_season_summary` and rebuilds `player_season_stats` with the team-qualified PK. |
| `scripts/mock_phase1.py` | Read-only context; **not modified**. | Supplies the shared helpers (`land_gzip_artifact`, `read_gzip_artifact`, `parse_match_centre_data`, checkpoint builders, analytics/ops store) and still contains the original proposed `player_season_stats` PK `(snapshot_date, stage_id, field, filter_key, whoscored_player_id)` that the live data broke. |
| Temp run root `C:\Users\Viren\AppData\Local\Temp\opencode\live_v1_run` | Frozen inputs (not committed): `trace.json` 102,784 B; `summary.md` 7,846 B; `network_log.json` 9,050 B; `ops.sqlite3` 45,056 B; `analytics.duckdb` 4,993,024 B; `bronze/` 16 `.gz` files totaling 899,339 B (8,346,217 B decompressed); `profile/` browser profile (not audited). | Runtime evidence. All report figures were re-read from these files read-only. |
| Temp helper folder `...\live_v1_run\report_build\` | `build_dashboard.py`, `template.html`, `style.css`, `app.js`, `verify_counts.py`, `validate_static.py`, `validate_runtime.py`, `validate_links.py`, `validation_*.txt/.json`, `print_preview.pdf`, screenshots. | Reproducible build/validation without touching the repo or the network. |

**Timing note (three timestamps that do not coincide).** `trace.json` records `started_at = 2026-12-23T06:09:35+00:00`, `runtime_seconds = 77.798` for the main run, and `finished_at = 2026-12-23T06:18:22+00:00` after the team xG follow-up was merged. `network_log.json` records `finished_at = 2026-12-23T06:12:11+00:00` and only the 14 explicit main-run requests. The team xG checkpoint was created and marked done at `2026-12-23T06:17:07Z`. The report therefore treats **77.798 s** as the main-run timer, **14 explicit requests** as the main-run request ledger and **16 explicit requests** as the final merged trace ledger (14 main + 2 team follow-up), all confirmed against Bronze on disk.

## Proposed V1 flow, as executed live

The live script follows the revised V1 architecture: one browser session, one match document per fixture for both match details and match centre, Bronze gzip before parse, SQLite operational state around DuckDB commits, and a checkpoint per feed state. The sequence below is what the frozen trace and SQLite rows show.

```text
live EPL fixtures page (1 request, HTTP 200, 373,904 B raw / 41,104 B gzip)
  └─ parse 40 finished matches -> select last 4: 1983719, 1983700, 1983694, 1983703
       └─ SQLite scrape_jobs: 4 x pending; event pending; next_check_at = kickoff_utc + 125 min
            └─ for each due job, claim pending -> in_progress
                 ├─ fetch one match HTML page (offscreen headed Edge, paced ~4.5 s)
                 ├─ land Bronze gzip: bronze/match_html/match_id=<id>/match.html.gz
                 │    raw_sha256 = SHA-256 of stored .gz bytes
                 ├─ SQLite in_progress -> fetched (raw_path, raw_sha256)
                 ├─ read back .gz, verify, extract matchCentreData, validate
                 ├─ DuckDB upsert: player_match_stats + match_events + match_details (commit)
                 └─ SQLite fetched -> parsed; correct kickoff_time from startTime; next_check_at = NULL
competition stage show page (1 request, HTTP 200)
  └─ wait for JS-rendered #standings-25544-content tr[data-team-id]
       └─ land final-DOM gzip -> parse 20 Overall rows -> DuckDB standings_snapshots (snapshot 2026-12-23)
player statistics page (1 request) -> feed calls blocked until page ready
  ├─ player_summary: insert checkpoint pending -> fetch -> Bronze gzip -> fetched -> parse/upsert 474 rows -> done
  └─ 6 x player xG state: pending -> fetch -> Bronze gzip -> fetched -> parse/upsert -> done
       (Overall/Home/Away x all/exclude_penalties -> 2,260 rows in player_season_stats)
team statistics page (1 request) + xG tab click
  ├─ Overall/all_for: pending -> fetch HTTP 200 (20 rows) -> Bronze gzip -> fetched -> DuckDB team_season_stats -> done
  └─ follow-up Home/Away and penalty-excluded states: HTTP 200 soft-404 redirect -> stopped, not retried, checkpoint removed;
       team_table.status = partial, only 1 team checkpoint remains done
verification queries -> trace.json + summary.md (+ network_log.json main-run snapshot)
```

| Stage | Input / request | Bronze artifact | SQLite evidence | DuckDB write |
|---|---|---|---|---|
| Discovery | EPL monthly fixtures page, 1 request, HTTP 200 | `bronze/competition/fixtures_stage_25544.html.gz`, 373,904 → 41,104 B | 4 × `pending` jobs + events; kickoff estimates at 00:00 UTC | none |
| Match fetch | One slugless match page per fixture; final URLs are lowercase `/matches/<id>/live/` | `bronze/match_html/match_id=<id>/match.html.gz` × 4, 5,013,048 → 502,102 B | per job `pending → in_progress → fetched → parsed`; `fetch_attempts=1`, `parse_attempts=0`; `next_check_at=NULL` | `player_match_stats` 159, `match_events` 6,207, `match_details` 4 |
| Standings | Stage show page; JavaScript-rendered DOM wait (`#standings-25544-content tr[data-team-id]`) | `bronze/standings/stage_id=25544/standings.html.gz`, 662,239 → 65,072 B (final DOM) | no checkpoint row (competition fan-out outside `stats_checkpoints`) | `standings_snapshots` 20 (snapshot 2026-12-23) |
| Player table | Player page + 1 Summary feed + 6 xG feeds | `bronze/player_stats/page.html.gz`; `.../summary_overall.json.gz`; `bronze/season_xg/stage_id=25544/player/field=<Overall\|Home\|Away>/incPens=<0\|1>/player_xg.json.gz` | 7 checkpoints, all `pending → fetched → done`; each `fetch_attempts=1`, `parse_attempts=0` | `player_season_summary` 474; `player_season_stats` 2,260 |
| Team xG (partial) | Team page + xG tab + 1 successful feed | `bronze/team_stats/page.html.gz`; `.../season_xg/stage_id=25544/team/field=Overall/incPens=1/against=0/team_xg.json.gz` | 1 team checkpoint `done` at `06:17:07Z`; failed follow-up states not retained as checkpoints | `team_season_stats` 20 (only Overall/all_for) |

### Implementation details worth knowing

- **Browser:** Patchright launching system `msedge.exe` at `C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe` with `headless=False`, `--window-position=-32000,-32000`, `--window-size=1280,800`, `--no-sandbox`, `--disable-gpu`, `--mute-audio`, `--disable-background-networking`. Context viewport 1280×800, locale en-US, default timeout 60 s.
- **Route aborts:** the route handler aborts any request with resource type `image`, `media`, `font` or `stylesheet`, any URL containing `fingerprint`, `podname.com`, `/accounts/`, `google-analytics`, `googletagmanager`, `doubleclick`, `googlesyndication`, `hotjar`, `facebook.net`, `cloudflare`, `adsystem`, `criteo`, `taboola` or `outbrain`, and any `/statisticsfeed/` request while `allow_feed` is false (so the page's own auto-fired feed is blocked until the script explicitly fetches). All other requests continue.
- **Pacing:** a single pacer enforces at least 4.5 s between navigation actions and 2.5 s between feed calls. Match capture waits `domcontentloaded` plus 2.5 s (and falls back to DOM content if the `matchCentreData` marker is absent from the raw body); fixtures wait 3 s; standings uses an explicit selector wait plus 600 ms settle and takes `page.content()` rather than `response.body()`.
- **Feed transport:** after the page's auto-feed window is closed (`allow_feed=true`), feeds are requested from inside the loaded page with `fetch(url, {credentials:'include', headers:{accept:'*/*','x-requested-with':'XMLHttpRequest'}})` and a gate check on the returned text.
- **Gate check:** HTTP 403/429 or body markers `verify-client`, `checking your browser`, `captcha`, `access denied`, `requested does not exist`, `rate limit` raise `GateError`; the team xG loop deletes the pending checkpoint for that state and records a failed attempt instead of retrying. All 16 successful explicit requests returned HTTP 200.
- **Kickoff correction:** fixtures discovery only yields a date header, stored initially as `kickoff_estimate_utc = <date>T00:00:00+00:00` (all four estimates were midnight). After each match page parses, `kickoff_time` in `scrape_jobs` is updated from the match page's naive `startTime` treated as UTC (December EPL offset +0 h): `16:30Z`, `14:00Z`, `14:00Z`, `20:00Z`.
- **Raw-hash semantics:** `raw_sha256` is the SHA-256 of the stored `.gz` bytes (not the uncompressed payload); `uncompressed_sha256` hashes decompressed bytes. gzip is level 9 with `mtime=0` via the shared mock helper, written atomically. All 16 stored gzip files were re-hashed during verification and matched `trace.json` 16/16.

## Fan-out results

### 1. Fixture discovery and SQLite scheduling

One live EPL monthly fixtures page (`regions/252/tournaments/2/seasons/11141/stages/25544/fixtures/england-premier-league-2026-2027`) returned HTTP 200, 373,904 B decoded / 41,104 B gzip, title “Premier League Fixtures | Premier League Results | WhoScored.com”. It listed **40 finished matches**; the script selected the **last four in page order** (the four latest finished):

| Order | Match ID | Fixture | Score | Date label | Discovery kickoff estimate (UTC) | Corrected `kickoff_time` from match page | Initial due rule |
|---:|---:|---|---|---|---|---|---|
| 1 | 1983719 | Sunderland 2–2 Crystal Palace | 2 : 2 | Sunday, Dec 20 2026 | 2026-12-20T00:00:00Z | 2026-12-20T14:00:00Z | kickoff + 125 min |
| 2 | 1983700 | Brighton 4–0 Ipswich | 4 : 0 | Sunday, Dec 20 2026 | 2026-12-20T00:00:00Z | 2026-12-20T14:00:00Z | kickoff + 125 min |
| 3 | 1983694 | Arsenal 3–2 Manchester United | 3 : 2 | Sunday, Dec 20 2026 | 2026-12-20T00:00:00Z | 2026-12-20T16:30:00Z | kickoff + 125 min |
| 4 | 1983703 | Chelsea 0–2 Aston Villa | 0 : 2 | Monday, Dec 21 2026 | 2026-12-21T00:00:00Z | 2026-12-21T20:00:00Z | kickoff + 125 min |

- `enqueue.rule = "next_check_at = kickoff_utc + 125 minutes"`; all four inserted (none existed). Discovery estimates were date-only midnight placeholders; the final `scrape_jobs` rows carry the corrected UTC kickoffs above and `next_check_at = NULL` because all jobs are parsed.
- **SQLite `scrape_jobs`:** 4 rows, all `status = parsed`, `fetch_attempts = 1`, `parse_attempts = 0`, `extra_time_checks = 0`, `started_at = NULL`, `next_check_at = NULL`, `last_error = NULL`; `updated_at = 2026-12-23T06:09:35Z`. Each row stores its raw gzip path and `raw_sha256` matching Bronze.
- **SQLite `scrape_job_events`:** 16 append-only rows, 4 of each transition: `NULL → pending`, `pending → in_progress`, `in_progress → fetched`, `fetched → parsed`. Attempt counter is 1 on fetch transitions, 0 on parsed transitions (job-level parse retries are not counted; all four parsed first pass). Job processing order was 1983694, 1983700, 1983719, 1983703.
- **Bronze fixtures artifact:** `bronze/competition/fixtures_stage_25544.html.gz`; `raw_sha256 = c641428e04fdb892d87fe689e54299cc9805c6d79eb5c10d3a50ad6e0387a2b5`; uncompressed SHA-256 `97cd5c037caf684b099a4ca8a1fd647f014e8c55b949d27ba221b01c42ee3371`; 9.10× compression (89.0% saved).

### 2. Match details fan-out (from the same match HTML)

`match_details` has 4 rows, one per fixture. All four match pages report `status_code = 6`, `period_code = 7`, `max_period = 2`, `elapsed = FT`; all four FT scores reconcile with event goals (`matches_ft_score = true`, 4/4).

| Match | Fixture (FT / HT) | Kickoff (`startTime`, naive → UTC) | Attendance | Venue | Referee | Managers (home / away) | Formations (home / away) |
|---:|---|---|---:|---|---|---|---|
| 1983694 | Arsenal 3–2 Man Utd (HT 2–1) | 2026-12-20T16:30:00 | 60,259 | Emirates Stadium | Jarred Gillett | Mikel Arteta / Mauricio Pochettino | 4231 / 4231 |
| 1983700 | Brighton 4–0 Ipswich (HT 1–0) | 2026-12-20T14:00:00 | 31,660 | American Express Stadium | Adam Herczeg | Fabian Hürzeler / Gary O'Neil | 4231 / 3421 |
| 1983703 | Chelsea 0–2 Aston Villa (HT 0–2) | 2026-12-21T20:00:00 | 39,699 | Stamford Bridge | John Brooks | Xabi Alonso / Unai Emery | 4231 / 4231 |
| 1983719 | Sunderland 2–2 Crystal Palace (HT 0–2) | 2026-12-20T14:00:00 | 43,559 | Stadium of Light | Andy Madley | Régis Le Bris / Thomas Frank | 3142 / 3421 |

Additional `match_details` fields populated: `whoscored_match_id`, `whoscored_competition_id = 2`, `whoscored_season_id = 11141`, `home_team_id` / `away_team_id` (13/32, 211/165, 15/24, 16/162), `home_score`, `away_score`, `referee_id` (3151, 3436, 103, 125), `raw_sha256` (the match gzip hash; all four distinct), `updated_at`. Man of the match (`player_match_stats.is_man_of_the_match`) was Bruno Fernandes (8.78), Diego Gómez (9.00), Zion Suzuki (8.60, GK) and Trai Hume (8.47).

### 3. Match documents and match centre

Each match page embeds `matchCentreData`, so **one HTML document per match served both `match_details` and the match centre**, with **0 match-statistics feed calls**. Bronze holds 4 match HTML gzips totaling **5,013,048 B raw / 502,102 B gzip** (9.98×, 90.0% saved).

| Match | Fixture | Score | HTML raw B | HTML gzip B | `matchCentreData` JSON B (share of raw) | JSON gzip B | Player rows | Events stored | Raw event rows seen | Incident dups dropped | Goal events | Card events |
|---:|---|---|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|
| 1983694 | Arsenal 3–2 Man Utd | 3 : 2 | 1,302,698 | 129,416 | 1,161,883 (89.2%) | 99,423 | 40 | 1,594 | 1,636 | 42 | 5 | 6 |
| 1983700 | Brighton 4–0 Ipswich | 4 : 0 | 1,286,177 | 128,813 | 1,159,347 (90.1%) | 99,638 | 40 | 1,596 | 1,634 | 38 | 4 | 3 |
| 1983703 | Chelsea 0–2 Aston Villa | 0 : 2 | 1,219,779 | 122,302 | 1,081,950 (88.7%) | 92,638 | 40 | 1,514 | 1,547 | 33 | 2 | 7 |
| 1983719 | Sunderland 2–2 Crystal Palace | 2 : 2 | 1,204,394 | 121,571 | 1,078,327 (89.5%) | 92,619 | 39 | 1,503 | 1,537 | 34 | 4 | 5 |
| **Total** | **4 matches** | | **5,013,048** | **502,102** | **4,481,507 (89.4%)** | **384,318** | **159** | **6,207** | **6,354** | **147** | **15** | **21** |

- **Incident dedupe:** raw rows seen = `events` (0 duplicates in the primary stream) + `home.incidentEvents` + `away.incidentEvents`. Dropped per match: 20 + 22 = 42 (1983694); 21 + 17 = 38 (1983700); 10 + 23 = 33 (1983703); 17 + 17 = 34 (1983719). Zero null `source_event_id`, zero null `source_event_seq`, zero non-integral ids.
- **`match_events` primary key:** `(whoscored_match_id, source_event_id, source_event_seq)`; `source_event_id` is BIGINT. Observed max: 1983694 `3,011,737,889`; 1983700 `3,011,736,157`; 1983703 `3,011,970,427`; 1983719 `3,011,719,591` — all above INT32 max 2,147,483,647.
- **Goals / cards reconciliation:** `is_goal = true` rows 5 / 4 / 2 / 4 (home 3+4+0+2 = 9, away 2+0+2+2 = 6; FT scores 3–2, 4–0, 0–2, 2–2). Card events 6 / 3 / 7 / 5 = 21 = 20 yellow-card events plus 1 second-yellow red (João Gomes, 57′, Aston Villa at Chelsea; he also has the earlier 41′ yellow). Player rows sum to 19 YC + 1 RC because the fifth 1983719 card event (40′, Crystal Palace) has `player_id = NULL` in the source. Assists total 13, substitutions 34 on and 34 off. Zero own goals in these four matches.
- **Minutes caveat (same pattern as the mock):** seven players have `appeared = true` and `minutes_played = 0` because they entered at expanded minute 90 and the regulation cap is 90: Joshua Zirkzee (1983694, Man Utd), Ibrahim Osman and Costinha (1983700, Brighton), Aaron Wan-Bissaka and Ross Barkley (1983703, Aston Villa), Juan Angulo and Eddie Nketiah (1983719; Sunderland / Crystal Palace). Ratings are present for those seven. 37 rows (unused bench: 9 / 8 / 10 / 10) have `final_rating = NULL`.

#### Match centre player rows (159 total)

`player_match_stats` has **159 rows** (40 / 40 / 39 / 40), one row per match × player, PK `(whoscored_match_id, whoscored_player_id)`. Every match has 22 starters; `appeared` rows are 31 / 32 / 30 / 29; unused bench 9 / 8 / 10 / 10. Sunderland vs Crystal Palace has 39 rows because Crystal Palace supplied 19 players (20 Sunderland). The table below is the trace's 21-row sample set, re-verified against DuckDB:

| Match | Player | Team | Pos | Min | G | A | YC | RC | Shots | Passes | Rating |
|---:|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 1983694 | Bruno Fernandes | Man Utd | AMC | 90 | 2 | 0 | 0 | 0 | 5 | 71 | 8.78 |
| 1983694 | Christos Tzolis | Arsenal | AML | 90 | 1 | 0 | 1 | 0 | 2 | 28 | 7.83 |
| 1983694 | Kai Havertz | Arsenal | FW | 90 | 1 | 0 | 0 | 0 | 1 | 32 | 7.50 |
| 1983694 | Piero Hincapié | Arsenal | DL | 90 | 1 | 0 | 0 | 0 | 2 | 35 | 7.59 |
| 1983694 | Ben White | Arsenal | DR | 79 | 0 | 2 | 0 | 0 | 0 | 42 | 7.56 |
| 1983694 | Gabriel Magalhães | Arsenal | DC | 90 | 0 | 1 | 1 | 0 | 0 | 57 | 6.59 |
| 1983694 | Marcus Rashford | Man Utd | FW | 90 | 0 | 1 | 1 | 0 | 3 | 14 | 6.62 |
| 1983700 | Diego Gómez | Brighton | AMR | 83 | 2 | 0 | 0 | 0 | 5 | 38 | 9.00 |
| 1983700 | Pascal Groß | Brighton | DMC | 90 | 1 | 0 | 0 | 0 | 2 | 88 | 8.43 |
| 1983700 | Yankuba Minteh | Brighton | Sub | 7 | 1 | 0 | 0 | 0 | 1 | 8 | 6.89 |
| 1983700 | Maxim De Cuyper | Brighton | AML | 90 | 0 | 2 | 0 | 0 | 4 | 32 | 8.20 |
| 1983700 | Chema Andrés | Brighton | DMC | 90 | 0 | 1 | 0 | 0 | 0 | 70 | 8.17 |
| 1983703 | Alysson | Aston Villa | AMR | 75 | 2 | 0 | 1 | 0 | 3 | 3 | 8.08 |
| 1983703 | Johan Manzambi | Aston Villa | AML | 80 | 0 | 2 | 0 | 0 | 1 | 12 | 8.04 |
| 1983703 | João Gomes | Aston Villa | DMC | 57 | 0 | 0 | 1 | 1 | 0 | 19 | 5.73 |
| 1983719 | Darío Osorio | Crystal Palace | AMC | 50 | 2 | 0 | 1 | 0 | 2 | 8 | 8.16 |
| 1983719 | Kevin Danso | Sunderland | DC | 90 | 1 | 0 | 0 | 0 | 1 | 50 | 7.44 |
| 1983719 | Nordi Mukiele | Sunderland | DC | 90 | 1 | 0 | 0 | 0 | 3 | 46 | 6.35 |
| 1983719 | Trai Hume | Sunderland | MC | 90 | 0 | 2 | 0 | 0 | 4 | 35 | 8.47 |
| 1983719 | Jefferson Lerma | Crystal Palace | DC | 90 | 0 | 1 | 0 | 0 | 1 | 46 | 7.82 |
| 1983719 | Yéremy Pino | Crystal Palace | AMC | 84 | 0 | 1 | 0 | 0 | 1 | 22 | 6.92 |

The HTML dashboard embeds **all 159 rows**, searchable and filterable by match, team, role (goals, assists, goals-or-assists, cards, MOTM, appeared, unused bench) and free text; the tables above/below are the report's sample rows, not the full table.

#### Match centre key events (38 rows: 15 goals + 21 cards + 2 collision rows)

Minutes below are expanded minutes; raw source minute differs only where noted in the collision rows. Player names are resolved through `player_match_stats` on the same match id.

| Match | Min | Event | Player | Team | Note |
|---:|---:|---|---|---|---|
| 1983694 | 6′ | Goal | Christos Tzolis | Arsenal | assist: Gabriel Magalhães |
| 1983694 | 31′ | Goal | Piero Hincapié | Arsenal | assist: Ben White |
| 1983694 | 34′ | Yellow card | Mason Mount | Man Utd | yellow |
| 1983694 | 45′ | Yellow card | Christos Tzolis | Arsenal | yellow |
| 1983694 | 46′ | Yellow card | Gabriel Magalhães | Arsenal | yellow |
| 1983694 | 48′ | Goal | Bruno Fernandes | Man Utd | no assist recorded |
| 1983694 | 53′ | Goal | Kai Havertz | Arsenal | assist: Ben White |
| 1983694 | 57′ | Goal | Bruno Fernandes | Man Utd | assist: Marcus Rashford |
| 1983694 | 68′ | Yellow card | Andrey Santos | Man Utd | yellow |
| 1983694 | 78′ | Yellow card | Marcus Rashford | Man Utd | yellow |
| 1983694 | 87′ | Yellow card | Noussair Mazraoui | Man Utd | yellow |
| 1983700 | 6′ | Yellow card | Jacob Greaves | Ipswich | yellow |
| 1983700 | 35′ | Goal | Diego Gómez | Brighton | no assist recorded |
| 1983700 | 52′ | Yellow card | Jack Hinshelwood | Brighton | yellow |
| 1983700 | 62′ | Goal | Diego Gómez | Brighton | assist: Chema Andrés |
| 1983700 | 71′ | Goal | Pascal Groß | Brighton | assist: Maxim De Cuyper |
| 1983700 | 85′ | Goal | Yankuba Minteh | Brighton | assist: Maxim De Cuyper |
| 1983700 | 89′ | Yellow card | Christian Walton | Ipswich | yellow |
| 1983703 | 8′ | Goal | Alysson | Aston Villa | assist: Johan Manzambi |
| 1983703 | 20′ | Yellow card | John McGinn | Aston Villa | yellow |
| 1983703 | 35′ | Yellow card | Zion Suzuki | Aston Villa | yellow |
| 1983703 | 35′ | Yellow card | Levi Colwill | Chelsea | yellow |
| 1983703 | 36′ | Goal | Alysson | Aston Villa | assist: Johan Manzambi |
| 1983703 | 41′ | Yellow card | João Gomes | Aston Villa | yellow |
| 1983703 | 41′ | OffsideGiven | Danny Welbeck | Chelsea | collision: `source_event_id=3011955239`, seq 11388, x 74.8 y 55.6 |
| 1983703 | 57′ | Second-yellow red | João Gomes | Aston Villa | second yellow → red (after 41′ yellow) |
| 1983703 | 70′ | Yellow card | Alysson | Aston Villa | yellow |
| 1983703 | 78′ | Aerial | Nicolas Jackson | Aston Villa | collision: `source_event_id=3011955239`, seq 493, raw 75′, x 68.5 y 44.5 |
| 1983703 | 99′ | Yellow card | Valentín Barco | Chelsea | yellow |
| 1983719 | 17′ | Goal | Darío Osorio | Crystal Palace | assist: Yéremy Pino |
| 1983719 | 38′ | Yellow card | Darío Osorio | Crystal Palace | yellow |
| 1983719 | 40′ | Yellow card | — (`player_id` null) | Crystal Palace | unattributed in source payload |
| 1983719 | 45′ | Yellow card | Jules Ahoka | Sunderland | yellow |
| 1983719 | 47′ | Goal | Darío Osorio | Crystal Palace | assist: Jefferson Lerma |
| 1983719 | 58′ | Goal | Nordi Mukiele | Sunderland | assist: Trai Hume |
| 1983719 | 65′ | Yellow card | Nilson Angulo | Sunderland | yellow |
| 1983719 | 73′ | Yellow card | Daichi Kamada | Crystal Palace | yellow |
| 1983719 | 99′ | Goal | Kevin Danso | Sunderland | assist: Trai Hume |

The remaining 6,169 `match_events` rows are other event types (Pass 3,933; BallRecovery 303; Aerial 292; BallTouch 258; Clearance 220; Foul 194; and others). The HTML event tab includes all 38 rows above with filters for match, event type (goals / cards / collision) and free-text search.

### 4. Competition standings fan-out

The live stage show page (`regions/252/tournaments/2/seasons/11141/stages/25544/show/england-premier-league-2026-2027`) returned HTTP 200 and is titled “Premier League Scores”. **The server-rendered shell had an empty `tbody`**, so the capture waited for the JavaScript-rendered rows via `#standings-25544-content tr[data-team-id]`, waited a further 600 ms and stored `page.content()` as Bronze gzip: **662,239 B raw / 65,072 B gzip** (10.18×, 90.2% saved), path `bronze/standings/stage_id=25544/standings.html.gz`, `raw_sha256 = 4fe8b62be22db32e88e61feb89fd1947129c69ebd57a44d718f6a7195fd1d80a`. The saved artifact contains `id="standings-25544-grid"` and 20 `<tr data-team-id="…">` rows. `standings_snapshots` stores **20 rows**, snapshot date `2026-12-23`, Overall only, 20 unique teams, PK `(whoscored_competition_id, whoscored_season_id, snapshot_date, whoscored_team_id)`.

| Rank | Team | P | W | D | L | GF | GA | GD | Pts | Form |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| 1 | Arsenal | 16 | 11 | 4 | 1 | 28 | 14 | +14 | 37 | d d d d w w |
| 2 | Manchester City | 16 | 9 | 4 | 3 | 32 | 21 | +11 | 31 | d d w d d w |
| 3 | Brighton | 16 | 9 | 3 | 4 | 32 | 11 | +21 | 30 | l l d d w w |
| 4 | Liverpool | 16 | 8 | 5 | 3 | 23 | 16 | +7 | 29 | w d w l d w |
| 5 | Leeds | 16 | 7 | 6 | 3 | 22 | 12 | +10 | 27 | w w l w d w |
| 6 | Brentford | 16 | 6 | 7 | 3 | 29 | 17 | +12 | 25 | w w d d w l |
| 7 | Aston Villa | 16 | 6 | 7 | 3 | 29 | 23 | +6 | 25 | d d w d w w |
| 8 | Newcastle | 16 | 7 | 4 | 5 | 25 | 21 | +4 | 25 | d w w l w w |
| 9 | Hull | 16 | 6 | 6 | 4 | 22 | 16 | +6 | 24 | w w d w w l |
| 10 | Chelsea | 16 | 7 | 2 | 7 | 30 | 29 | +1 | 23 | l l w w d l |
| 11 | Bournemouth | 16 | 6 | 5 | 5 | 22 | 22 | 0 | 23 | w w d l l d |
| 12 | Tottenham | 16 | 5 | 5 | 6 | 17 | 17 | 0 | 20 | w w d d l l |
| 13 | Nottingham Forest | 16 | 4 | 6 | 6 | 17 | 21 | −4 | 18 | l w d d d w |
| 14 | Everton | 16 | 4 | 6 | 6 | 18 | 23 | −5 | 18 | l d l d l l |
| 15 | Coventry | 16 | 5 | 1 | 10 | 17 | 34 | −17 | 16 | w l w l l d |
| 16 | Sunderland | 16 | 3 | 5 | 8 | 14 | 25 | −11 | 14 | d l l w d d |
| 17 | Fulham | 16 | 2 | 7 | 7 | 15 | 23 | −8 | 13 | d l d d l l |
| 18 | Crystal Palace | 16 | 3 | 3 | 10 | 22 | 38 | −16 | 12 | l l l d w d |
| 19 | Ipswich | 16 | 3 | 3 | 10 | 18 | 35 | −17 | 12 | l d l l l l |
| 20 | Manchester United | 16 | 2 | 5 | 9 | 21 | 35 | −14 | 11 | l l l w l l |

Top eight were Arsenal 37, Manchester City 31, Brighton 30, Liverpool 29, Leeds 27, Brentford 25, Aston Villa 25, Newcastle 25. All eight clubs involved in the four sampled matches appear in the table (Arsenal, Manchester United, Brighton, Ipswich, Sunderland, Crystal Palace, Chelsea, Aston Villa).

### 5. Player Summary fan-out

The player statistics page was loaded once with feeds still blocked (117,268 B raw / 25,987 B gzip, title “Premier League Player Statistics | WhoScored.com”); after a 1.2 s settle feeds were allowed. The Summary request (`category=summary&subcategory=all&statsAccumulationType=0&field=Overall&stageId=25544&isMinApp=false&page=1&numberOfPlayersToPick=1000`) returned HTTP 200, **374,880 B raw / 37,218 B gzip** (10.07×), `playerTableStats` with **474 rows** in one call. This is an eighth player feed outside the six xG states. Snapshot date `2026-12-23`; stage 25544; `field = Overall`.

- **Rows / identity:** 474 rows, **469 distinct `whoscored_player_id`**, 474 distinct `(whoscored_player_id, whoscored_team_id)` pairs → **5 duplicate player ids across teams, 10 rows** (see the live findings section).
- **Positions:** Defender 160, Midfielder 157, Forward 130, Goalkeeper 27.
- **Top by rating:** João Pedro (Chelsea) 7.4886 from 7 apps / 550 min / 5G / 3A; Erling Haaland (Man City) 7.4850 from 16 / 1430 / 15G / 0A; Diego Gómez (Brighton) 7.4044 from 16 / 1353 / 4G / 4A; Iliman Ndiaye (Everton row) 7.3850 from 2 / 180 / 0G / 1A; Johan Manzambi (Aston Villa) 7.3562 from 13 / 882 / 3G / 7A; Cody Gakpo 7.3160; Jan Paul van Hecke 7.3140; Luka Vuskovic 7.3069; Bruno Fernandes 7.3013; Florian Wirtz 7.2950.

| Rank | Player | Team | Pos | Apps | Min | G | A | Rating |
|---:|---|---|---|---:|---:|---:|---:|---:|
| 1 | João Pedro | Chelsea | Forward | 7 | 550 | 5 | 3 | 7.4886 |
| 2 | Erling Haaland | Man City | Forward | 16 | 1430 | 15 | 0 | 7.4850 |
| 3 | Diego Gómez | Brighton | Midfielder | 16 | 1353 | 4 | 4 | 7.4044 |
| 4 | Iliman Ndiaye | Everton | Forward | 2 | 180 | 0 | 1 | 7.3850 |
| 5 | Johan Manzambi | Aston Villa | Midfielder | 13 | 882 | 3 | 7 | 7.3562 |
| 6 | Cody Gakpo | Liverpool | Forward | 10 | 783 | 3 | 3 | 7.3160 |
| 7 | Jan Paul van Hecke | Tottenham | Defender | 15 | 1306 | 2 | 0 | 7.3140 |
| 8 | Luka Vuskovic | Brighton | Defender | 16 | 1382 | 1 | 0 | 7.3069 |
| 9 | Bruno Fernandes | Man Utd | Midfielder | 15 | 1350 | 7 | 4 | 7.3013 |
| 10 | Florian Wirtz | Liverpool | Midfielder | 16 | 1328 | 3 | 6 | 7.2950 |
| 11 | Pascal Groß | Brighton | Midfielder | 16 | 1421 | 6 | 4 | 7.2812 |
| 12 | Bukayo Saka | Arsenal | Forward | 7 | 599 | 3 | 0 | 7.2771 |
| 13 | Mohamed Belloumi | Hull | Forward | 15 | 1078 | 4 | 3 | 7.2533 |
| 14 | Tarik Muharemovic | Leeds | Defender | 16 | 1440 | 0 | 2 | 7.2481 |
| 15 | Nicolas Jackson | Aston Villa | Forward | 15 | 1196 | 9 | 1 | 7.2307 |

The HTML dashboard shows the top 30 by rank with position/search filters and labels the full 474-row total; the other 444 rows remain in DuckDB (the 10 duplicate rows are all shown in the HTML duplicate table).

### 6. Player xG fan-out (6 states, 2,260 rows)

Six same-origin feed calls with `category=xg-stats&subcategory=summary&statsAccumulationType=0&isMinApp=false&page=1&numberOfPlayersToPick=1000`, `field ∈ {Overall, Home, Away}` and `incPens ∈ {true, false}` all returned HTTP 200 and wrote six `done` checkpoints. Each state is isolated in `player_season_stats` by `(snapshot_date, stage_id, field, filter_key, whoscored_player_id, whoscored_team_id)`; `named_state` is `all` for `against=0&incPens=1` and `exclude_penalties` for `against=0&incPens=0`. Total **2,260 rows**, **1,649,608 B raw / 198,261 B gzip** (8.32×, 88.0% saved).

| State (field / named_state) | `filter_key` | Rows | Distinct player ids | Σ xG | Raw B | Gzip B |
|---|---|---|---:|---:|---:|---:|---:|
| Overall / all | `against=0&incPens=1` | 402 | 400 | 551.585 | 295,007 | 36,190 |
| Overall / exclude_penalties | `against=0&incPens=0` | 402 | 400 | 525.303 | 294,894 | 36,128 |
| Home / all | `against=0&incPens=1` | 365 | 364 | 302.472 | 265,819 | 31,701 |
| Home / exclude_penalties | `against=0&incPens=0` | 365 | 364 | 287.012 | 266,133 | 31,652 |
| Away / all | `against=0&incPens=1` | 363 | 361 | 249.114 | 263,818 | 31,304 |
| Away / exclude_penalties | `against=0&incPens=0` | 363 | 361 | 238.292 | 263,937 | 31,286 |
| **Total** | | **2,260** | | | **1,649,608** | **198,261** |

**Overall / all — top 10 by xG**

| # | Player | Team | MP | Min | xG | xG / 90 |
|---:|---|---|---:|---:|---:|---:|
| 1 | Erling Haaland | Man City | 16 | 1430 | 13.1183 | 0.8256 |
| 2 | Thierno Barry | Everton | 16 | 1339 | 12.7860 | 0.8594 |
| 3 | Dominic Calvert-Lewin | Leeds | 16 | 1393 | 11.9384 | 0.7713 |
| 4 | Alexander Isak | Liverpool | 15 | 1237 | 9.5143 | 0.6922 |
| 5 | Nicolas Jackson | Aston Villa | 15 | 1196 | 7.4922 | 0.5638 |
| 6 | Bryan Mbeumo | Man Utd | 16 | 1249 | 6.8386 | 0.4928 |
| 7 | Bruno Fernandes | Man Utd | 15 | 1350 | 6.7049 | 0.4470 |
| 8 | Evanilson | Bournemouth | 16 | 1324 | 6.5026 | 0.4420 |
| 9 | Igor Thiago | Brentford | 13 | 1087 | 6.5007 | 0.5382 |
| 10 | Jean-Philippe Mateta | Crystal Palace | 8 | 494 | 6.0989 | 1.1111 |

**Overall / exclude_penalties — top 10 by xG**

| # | Player | Team | MP | Min | xG | xG / 90 |
|---:|---|---|---:|---:|---:|---:|
| 1 | Thierno Barry | Everton | 16 | 1339 | 12.7860 | 0.8594 |
| 2 | Erling Haaland | Man City | 16 | 1430 | 12.3453 | 0.7770 |
| 3 | Dominic Calvert-Lewin | Leeds | 16 | 1393 | 10.3924 | 0.6714 |
| 4 | Alexander Isak | Liverpool | 15 | 1237 | 9.5143 | 0.6922 |
| 5 | Nicolas Jackson | Aston Villa | 15 | 1196 | 7.4922 | 0.5638 |
| 6 | Bryan Mbeumo | Man Utd | 16 | 1249 | 6.8386 | 0.4928 |
| 7 | Evanilson | Bournemouth | 16 | 1324 | 6.5026 | 0.4420 |
| 8 | Jean-Philippe Mateta | Crystal Palace | 8 | 494 | 6.0989 | 1.1111 |
| 9 | Igor Thiago | Brentford | 13 | 1087 | 5.7277 | 0.4742 |
| 10 | Dan Ndoye | Nottingham Forest | 15 | 893 | 5.7021 | 0.5747 |

Thierno Barry's xG is 12.7860 in both penalty states (0.8594 per 90); Haaland drops from 13.1183 to 12.3453 (−0.7730) when penalties are excluded, moving him below Barry in that state. ΣxG Overall/all is 551.585, falling to 525.303 excluding penalties; Home/all 302.472 (365 rows) and Away/all 249.114 (363 rows). The HTML dashboard exposes all six states as keyboard-operable tabs, each showing its top 25 rows of the state plus search and counts (150 embedded rows of 2,260; the other rows stay in DuckDB).

### 7. Team xG fan-out — partial (1 of 9 states)

After loading the team statistics page (146,191 B raw / 28,112 B gzip, title “Premier League Team Statistics | WhoScored.com”), clicking the xG tab and calling `getteamstatistics?category=xg-teamstats&subcategory=summary&statsAccumulationType=0&field=Overall&stageId=25544&sortBy=xG&sortAscending=false&isCurrent=true&incPens=true&against=false`, the first state **Overall / all_for** returned HTTP 200 with **20 teams**, **9,079 B raw / 1,483 B gzip** (6.12×). Checkpoint: `sweep_date=2026-12-23`, `entity_scope=team`, `stage_id=25544`, `category=xg-teamstats`, `subcategory=summary`, `field=Overall`, `accumulation=per_game`, `filter_key=against=0&incPens=1`, `named_state=all_for`, status `done`, `rows_parsed=20`, created/fetched/done `2026-12-23T06:17:07Z`. **This is a partial result: only 1 of the 9 planned team xG states is in `team_season_stats`.**

| # | Team | Team ID | MP | xG | xG / match |
|---:|---|---:|---:|---:|---:|
| 1 | Brighton | 211 | 16 | 35.3853 | 2.2116 |
| 2 | Manchester City | 167 | 16 | 33.8635 | 2.1165 |
| 3 | Liverpool | 26 | 16 | 32.0798 | 2.0050 |
| 4 | Bournemouth | 183 | 16 | 32.0485 | 2.0030 |
| 5 | Manchester United | 32 | 16 | 30.7469 | 1.9217 |
| 6 | Arsenal | 13 | 16 | 30.4873 | 1.9055 |
| 7 | Nottingham Forest | 174 | 16 | 30.3032 | 1.8940 |
| 8 | Aston Villa | 24 | 16 | 28.2846 | 1.7678 |
| 9 | Brentford | 189 | 16 | 27.7287 | 1.7330 |
| 10 | Leeds | 19 | 16 | 27.6116 | 1.7257 |
| 11 | Chelsea | 15 | 16 | 26.7918 | 1.6745 |
| 12 | Everton | 31 | 16 | 25.1306 | 1.5707 |
| 13 | Tottenham | 30 | 16 | 24.7118 | 1.5445 |
| 14 | Crystal Palace | 162 | 16 | 24.5676 | 1.5355 |
| 15 | Sunderland | 16 | 16 | 23.4312 | 1.4645 |
| 16 | Fulham | 170 | 16 | 23.3732 | 1.4608 |
| 17 | Newcastle | 23 | 16 | 23.0503 | 1.4406 |
| 18 | Coventry | 17 | 16 | 19.9548 | 1.2472 |
| 19 | Hull | 214 | 16 | 19.2669 | 1.2042 |
| 20 | Ipswich | 165 | 16 | 19.1899 | 1.1994 |
| | **20 teams (one state)** | | **320** | **Σ 538.007** | **1.6813 avg** |

**What failed:** the follow-up Home/Away and penalty-excluded team xG requests came back **HTTP 200 soft-404 redirects to `/404.html?aspxerrorpath=/statisticsfeed/1/getteamstatistics`**. The gate check stopped the sweep and it was not retried further, to stay polite. The eight missing states are Overall/exclude_penalties_for, Overall/against, Home/all_for, Home/exclude_penalties_for, Home/against, Away/all_for, Away/exclude_penalties_for and Away/against. `trace.team_table.status = "partial"`, `feeds` has one entry, and only one team checkpoint exists. `team_season_stats` cannot answer home/away or penalty-split team xG questions, and this report does not present it as complete.

### 8. Live data-quality finding: duplicate player ids across teams

This was not present in the offline mock because its xG rows were synthetic and unique. The live Summary feed has **5 `whoscored_player_id` values on two different teams' rows** (10 of 474 rows); the xG states repeat **2** of those ids across teams (**366116 Iliman Ndiaye** and **400496 Daniel Muñoz**).

**Summary duplicate rows (all 10 rows in `player_season_summary`):**

| `whoscored_player_id` | Player | Team | Team ID | Apps | Min | G | A | Rating | Rank |
|---:|---|---|---:|---:|---:|---:|---:|---:|---:|
| 113069 | Jack Grealish | Everton | 31 | 11 | 721 | 0 | 0 | 6.4755 | 260 |
| 113069 | Jack Grealish | Man City | 167 | 1 | 8 | 0 | 0 | 6.2400 | 360 |
| 366116 | Iliman Ndiaye | Everton | 31 | 2 | 180 | 0 | 1 | 7.3850 | 4 |
| 366116 | Iliman Ndiaye | Man City | 167 | 14 | 986 | 1 | 3 | 7.0200 | 45 |
| 369430 | Enzo Fernández | Chelsea | 15 | 1 | 25 | 0 | 0 | 6.1400 | 409 |
| 369430 | Enzo Fernández | Man City | 167 | 14 | 988 | 3 | 1 | 6.7964 | 107 |
| 400496 | Daniel Muñoz | Crystal Palace | 162 | 1 | 55 | 0 | 0 | 5.3000 | 474 |
| 400496 | Daniel Muñoz | Nottingham Forest | 174 | 14 | 1116 | 0 | 2 | 6.8143 | 101 |
| 416208 | Tim Iroegbunam | Everton | 31 | 1 | 4 | 0 | 0 | 6.0800 | 431 |
| 416208 | Tim Iroegbunam | Hull | 214 | 8 | 405 | 1 | 0 | 6.5062 | 245 |

**xG rows for the two repeated ids** (4 team rows; 22 rows total in DuckDB: 366116 appears twice in all 6 states = 12 rows; 400496 has Nottingham Forest in all 6 states = 6 rows and Crystal Palace in Overall and Away × both penalty filters = 4 rows, total 10; 12 + 10 = 22):

| `whoscored_player_id` | Player | Team | Team ID | Overall all | Overall excl. pens | Home all | Away all | Rows across 6 states |
|---:|---|---|---:|---:|---:|---:|---:|---:|
| 366116 | Iliman Ndiaye | Everton | 31 | 0.3133 | 0.3133 | 0.2809 | 0.0324 | 6 |
| 366116 | Iliman Ndiaye | Man City | 167 | 3.3326 | 3.3326 | 3.0421 | 0.2905 | 6 |
| 400496 | Daniel Muñoz | Crystal Palace | 162 | 0.3357 | 0.3357 | — | 0.3357 | 4 |
| 400496 | Daniel Muñoz | Nottingham Forest | 174 | 0.8650 | 0.8650 | 0.1539 | 0.7111 | 6 |

In the xG states, 366116 has two rows in all six states, 400496 has two rows in Overall/all, Overall/exclude_penalties, Away/all and Away/exclude_penalties but only one (Nottingham Forest) in the two Home states: **10 state-player combinations, 20 duplicated rows**. The same-id rows carry different per-team values; they are not identical duplicate payload rows.

**Consequence for the proposed V1 schema.** The proposed V1 primary key for `player_season_stats` is `(snapshot_date, stage_id, field, filter_key, whoscored_player_id)` (still present in `scripts/mock_phase1.py`). On this live payload it would collide on upsert: 2 rows lost per Overall state (402 → 400 × 2 states = 4), 1 per Home state (365 → 364 × 2 = 2), 2 per Away state (363 → 361 × 2 = 4) = **10 xG rows lost (2,260 → 2,250)**; a player-id-only Summary table would lose **5 rows (474 → 469)**. The live demo (`scripts/live_phase1_run.py::ensure_fanout_tables`) therefore **extended both player season primary keys with `whoscored_team_id`**:

- `player_season_stats`: PK `(snapshot_date, stage_id, field, filter_key, whoscored_player_id, whoscored_team_id)`
- `player_season_summary`: PK `(snapshot_date, stage_id, field, whoscored_player_id, whoscored_team_id)`

`duckdb_constraints()` on the frozen `analytics.duckdb` confirms both six- and five-column primary keys include `whoscored_team_id`. Both team rows are preserved and marked “dup id” in the dashboard. This is reported as a **schema correction and open data-quality issue**, not hidden: it is not yet known whether these cross-team ids are source mis-mappings (same id accidentally reused for two players) or legitimate two-club listings; product/data owner must decide whether to keep team-qualified rows or reject/quarantine collisions, and the production SQL/tests plus `scripts/mock_phase1.py` still need to adopt the team-qualified keys.

## Design decisions and rejected alternatives

- **One HTML document per match for both match details and match centre.** Chosen because `matchCentreData` is embedded (88.7–90.1% of raw bytes; 4.5 MB of 5.0 MB across four matches) and the revised flow forbids per-table match-statistics feeds. Result: 4 requests → 159 player rows, 6,207 events, 4 detail rows, 0 extra feed calls. **Rejected:** calling `getmatchcentreplayerstatistics` or per-tab match feeds (extra requests, and the endpoint has a documented 200 soft-404 history in [`v1-scraping-endpoint-matrix.md`](v1-scraping-endpoint-matrix.md)).
- **Bronze gzip before parse; SQLite advances only after DuckDB commits.** Chosen so a parse or process crash cannot lose raw evidence or force a refetch. Live evidence: each match job stored raw path + SHA-256 at `fetched` before parsing, then `parsed`; 4/4 parsed first pass, 0 parse retries. The mock proved the failure branch (fetched stays resumable); the live run exercised the happy path. **Rejected:** parsing straight from the HTTP buffer or marking `parsed` before commit — loses replayable raw or risks silent holes.
- **DOM wait for standings, and store rendered DOM as the Bronze artifact.** Chosen because the live stage page's SSR `tbody` is empty; without it standings parsing yields zero rows. The artifact is explicitly labelled final DOM (20 `tr[data-team-id]` rows), not raw server HTML. **Rejected:** capturing `response.body()` only (empty rows) or scraping a different endpoint for standings (out of scope for this demo).
- **Team-qualified player season PKs (live correction).** Chosen because the real feeds repeat 5 Summary ids and 2 xG ids across teams; a player-only PK demonstrably collides. **Rejected:** deduplicating by id (silently drops real team rows / hides a source anomaly), or `ON CONFLICT` overwrite (would keep only whichever team row wrote last). **Open:** source-owner decision on whether these ids are erroneous; propagate the team-qualified key to production DDL/tests regardless.
- **Three-column event PK with BIGINT `source_event_id`.** Chosen because match 1983703 has a genuine same-id pair (3011955239 at seq 493 and 11388) and ids exceed INT32 max. **Rejected:** `(match_id, source_event_id)` key (drops one row) or INT32 ids (overflow).
- **Stop politely on team xG soft-404 and record partial.** Chosen because the follow-up calls returned HTTP 200 error pages rather than data; retrying would add load without evidence of a different outcome. **Rejected:** hammering the endpoint, fabricating missing Home/Away/penalty splits, or presenting 1 of 9 states as a complete team xG sweep. **Open:** discover correct parameters/state names, or confirm the split states are unavailable.
- **14 main-run requests + 2 follow-up requests in one merged trace; `network_log.json` left as main-run snapshot.** Chosen to avoid rewriting the operational log while still counting both team calls in the final ledger and Bronze re-hash. **Rejected:** editing `network_log.json` to pretend the main run made 16 requests; the report explains the difference instead.
- **Self-contained vanilla HTML/CSS/JS wide technical book with windowed tables.** Chosen for offline technical-book reading and print/no-JS reliability. Embedding all 159 players, 38 key events, 20 standings, 20 team xG, 10 duplicate rows and top 30 / 25 × 6 windowed player tables keeps the file at 190,805 B (<350 KB); the full 474 + 2,260 player rows remain in DuckDB. **Rejected:** external fonts/charts/CDNs (breaks offline self-containment), embedding all 2,260 xG rows + 6,207 events (unnecessary weight for a report), or hiding the duplicate ids (would conceal the schema finding).
- **Validation only in system Edge headless via Patchright on `file://`.** Matches the browser family used live and proves zero external requests without a server. **Rejected:** spinning up a local HTTP server or hitting WhoScored again during validation.

## Request and storage ledger

### Explicit data requests — 16, all HTTP 200

| # | Label | Group | Phase | HTTP | Raw B | Gzip B | Raw ÷ Gzip |
|---:|---|---|---|---:|---:|---:|---:|
| 1 | `fixtures_discovery` | Fixtures | main run | 200 | 373,904 | 41,104 | 9.10× |
| 2 | `match:1983694` | Match HTML | main run | 200 | 1,302,698 | 129,416 | 10.07× |
| 3 | `match:1983700` | Match HTML | main run | 200 | 1,286,177 | 128,813 | 9.99× |
| 4 | `match:1983719` | Match HTML | main run | 200 | 1,204,394 | 121,571 | 9.91× |
| 5 | `match:1983703` | Match HTML | main run | 200 | 1,219,779 | 122,302 | 9.97× |
| 6 | `competition_standings` | Standings DOM | main run | 200 | 662,239 | 65,072 | 10.18× |
| 7 | `player_stats_page` | Player page | main run | 200 | 117,268 | 25,987 | 4.51× |
| 8 | `player_summary` | Player Summary | main run | 200 | 374,880 | 37,218 | 10.07× |
| 9 | `player_xg:Overall:all` | Player xG | main run | 200 | 295,007 | 36,190 | 8.15× |
| 10 | `player_xg:Home:all` | Player xG | main run | 200 | 265,819 | 31,701 | 8.39× |
| 11 | `player_xg:Away:all` | Player xG | main run | 200 | 263,818 | 31,304 | 8.43× |
| 12 | `player_xg:Overall:exclude_penalties` | Player xG | main run | 200 | 294,894 | 36,128 | 8.16× |
| 13 | `player_xg:Home:exclude_penalties` | Player xG | main run | 200 | 266,133 | 31,652 | 8.41× |
| 14 | `player_xg:Away:exclude_penalties` | Player xG | main run | 200 | 263,937 | 31,286 | 8.44× |
| 15 | `team_stats_page` | Team page | team follow-up | 200 | 146,191 | 28,112 | 5.20× |
| 16 | `team_xg:Overall:all_for` | Team xG | team follow-up | 200 | 9,079 | 1,483 | 6.12× |
| | **Total** | **8 groups** | **14 main + 2 follow-up** | **200** | **8,346,217** | **899,339** | **9.28×** |

- **Totals:** 8,346,217 B raw → 899,339 B gzip; saved 7,446,878 B = **89.2%**; ratio **9.28×**. Main run only (14 requests): 8,190,947 B raw / 869,744 B gzip = 9.42×; team follow-up (+2): 155,270 B raw / 29,595 B gzip.
- **`network_log.json` vs `trace.json`:** `network_log.json` is the **main-run snapshot** with `explicit_data_request_count = 14` and 14 `data_requests`; `trace.json.requests.explicit_data_requests` has all **16**. The `network_log.json` note records that the asset-level per-response list was not persisted; counts come from the live in-memory listener preserved in `trace.json`.
- **Browser network responses (main run):** **296 responses observed**; route handlers aborted **260**: `type:image` **153** (58.8% of aborted), `type:stylesheet` **57** (21.9%), `tracker-or-accounts` **49** (18.8%), `initial-auto-feed-blocked` **1** (0.4%). The remaining responses were not aborted and include the 14 explicit main-run data responses plus other permitted page subresources. The team xG follow-up added its **2** explicit requests after/outside the 296-response main-run capture and is not included in those bars.
- Request URLs follow the observed endpoints: fixtures/standings/player/team pages under `regions/252/tournaments/2/seasons/11141/stages/25544/...`; matches fetched as `Matches/<id>/Live/` and landing on lowercase `/matches/<id>/live/`; feeds under `statisticsfeed/1/getplayerstatistics` and `statisticsfeed/1/getteamstatistics`. Every request's `raw_sha256` in the ledger equals SHA-256 of its stored `.gz` file in Bronze (16/16 verified).

### Bronze gzip artifacts — 16 files, 8,346,217 B raw → 899,339 B gzip

| Artifact group | Files | Raw B | Gzip B | Ratio | Saved | Path pattern |
|---|---:|---:|---:|---:|---:|---|
| Match HTML | 4 | 5,013,048 | 502,102 | 9.98× | 90.0% | `bronze/match_html/match_id=<id>/match.html.gz` |
| Player xG feeds | 6 | 1,649,608 | 198,261 | 8.32× | 88.0% | `bronze/season_xg/stage_id=25544/player/field=<Overall\|Home\|Away>/incPens=<0\|1>/player_xg.json.gz` |
| Standings final DOM | 1 | 662,239 | 65,072 | 10.18× | 90.2% | `bronze/standings/stage_id=25544/standings.html.gz` |
| Player Summary feed | 1 | 374,880 | 37,218 | 10.07× | 90.1% | `bronze/player_stats/stage_id=25544/summary_overall.json.gz` |
| Fixtures page | 1 | 373,904 | 41,104 | 9.10× | 89.0% | `bronze/competition/fixtures_stage_25544.html.gz` |
| Team stats page | 1 | 146,191 | 28,112 | 5.20× | 80.8% | `bronze/team_stats/page.html.gz` |
| Player stats page | 1 | 117,268 | 25,987 | 4.51× | 77.8% | `bronze/player_stats/page.html.gz` |
| Team xG feed | 1 | 9,079 | 1,483 | 6.12× | 83.7% | `bronze/season_xg/stage_id=25544/team/field=Overall/incPens=1/against=0/team_xg.json.gz` |
| **Total** | **16** | **8,346,217** | **899,339** | **9.28×** | **89.2%** | under `...\live_v1_run\bronze\` |

Per-match HTML figures: 1983694 1,302,698 / 129,416; 1983700 1,286,177 / 128,813; 1983719 1,204,394 / 121,571; 1983703 1,219,779 / 122,302. Per-match Centre JSON gzip sizes: 99,423 / 99,638 / 92,619 / 92,638 (384,318 B total). All 16 `raw_sha256` values were recomputed from stored `.gz` bytes and matched; decompressed lengths matched recorded decoded sizes. Example: fixtures gzip SHA-256 `c641428e…`; standings `4fe8b62b…`; 1983694 `c0661691…`; 1983700 `7437f2bb…`; 1983719 `598bd4bd…`; 1983703 `640a8f84…`.

### SQLite operational state

- `scrape_jobs`: 4 rows, all `parsed`; `fetch_attempts=1`, `parse_attempts=0`, `extra_time_checks=0`, `last_error=NULL`, `next_check_at=NULL`.
- `scrape_job_events`: 16 rows — 4 × `(NULL → pending)`, 4 × `pending → in_progress`, 4 × `in_progress → fetched`, 4 × `fetched → parsed`; 0 error codes.
- `stats_checkpoints`: **8 rows, all `done`** (1 summary + 6 player xG + 1 team xG); every row `fetch_attempts=1`, `parse_attempts=0`:

| Entity | Category / subcategory | Field | `named_state` | `filter_key` | Rows parsed | Raw B | Gzip B | Done (UTC) |
|---|---|---|---|---|---:|---:|---:|---|
| player | summary / all | Overall | `summary_overall` | `incPens=none` | 474 | 374,880 | 37,218 | 2026-12-23T06:09:35Z |
| player | xg-stats / summary | Overall | `all` | `against=0&incPens=1` | 402 | 295,007 | 36,190 | 2026-12-23T06:09:35Z |
| player | xg-stats / summary | Overall | `exclude_penalties` | `against=0&incPens=0` | 402 | 294,894 | 36,128 | 2026-12-23T06:09:35Z |
| player | xg-stats / summary | Home | `all` | `against=0&incPens=1` | 365 | 265,819 | 31,701 | 2026-12-23T06:09:35Z |
| player | xg-stats / summary | Home | `exclude_penalties` | `against=0&incPens=0` | 365 | 266,133 | 31,652 | 2026-12-23T06:09:35Z |
| player | xg-stats / summary | Away | `all` | `against=0&incPens=1` | 363 | 263,818 | 31,304 | 2026-12-23T06:09:35Z |
| player | xg-stats / summary | Away | `exclude_penalties` | `against=0&incPens=0` | 363 | 263,937 | 31,286 | 2026-12-23T06:09:35Z |
| team | xg-teamstats / summary | Overall | `all_for` | `against=0&incPens=1` | 20 | 9,079 | 1,483 | 2026-12-23T06:17:07Z |

All checkpoints use `sweep_date = 2026-12-23`, `stage_id = 25544`, `accumulation = per_game`, `status = done`, `last_error = NULL`; main-run checkpoints were created/fetched/done at `06:09:35Z`, team checkpoint at `06:17:07Z`. The 8-part PK is `(sweep_date, entity_scope, stage_id, category, subcategory, field, accumulation, filter_key)`.

### DuckDB mart counts and storage

| Table | Rows | Notes |
|---|---:|---|
| `match_details` | 4 | PK `whoscored_match_id` |
| `player_match_stats` | 159 | PK `(whoscored_match_id, whoscored_player_id)` |
| `match_events` | 6,207 | PK `(whoscored_match_id, source_event_id, source_event_seq)`; 147 incident dupes dropped before insert |
| `standings_snapshots` | 20 | snapshot 2026-12-23; Overall only |
| `player_season_summary` | 474 | team-qualified PK (live correction) |
| `player_season_stats` | 2,260 | 6 states; team-qualified PK (live correction) |
| `team_season_stats` | 20 | only Overall/all_for (partial) |

File sizes on disk: `ops.sqlite3` 45,056 B; `analytics.duckdb` 4,993,024 B; `trace.json` 102,784 B; `summary.md` 7,846 B; `network_log.json` 9,050 B; `bronze/` 16 files 899,339 B. Runtime total including browser profile is not counted here.

## Comparison to proposed V1 / mock run

The offline mock ([`v1-mock-run.md`](v1-mock-run.md)) proved the revised flow on captured fixtures, captured standings and deterministic synthetic xG payloads across 4 leagues with zero live network calls. The live run exercised the same mechanics on 1 league, 4 real matches, real feeds and a real browser session, and exposed what the synthetic data could not.

| Dimension | Offline mock run (4 leagues) | Live run (1 league, 4 EPL matches) |
|---|---|---|
| Network / mode | Offline mock; **0** live network requests; 60 mocked feed fetches. | **Live network true**; **16** explicit data requests (14 main + 2 team follow-up), all HTTP 200. |
| Browser / engine | None — pure Python on captured probe files. | Patchright + system Microsoft Edge headed offscreen; route aborts; 296 main-run responses observed, 260 aborted; ~4.5 s navigation / ~2.5 s feed pacing. |
| Scope | 4 leagues / 4 stages: EPL 25544, LaLiga 25662, Bundesliga 25666, Serie A 25518; 4 match HTML captures. | 1 league / 1 stage: EPL 25544; 4 matches selected from 40 finished on one live fixtures page (1983694, 1983700, 1983719, 1983703). |
| Runtime | 9.747 s. | **77.798 s** main run; team xG follow-up merged later (checkpoint `06:17:07Z`, trace `finished_at 06:18:22Z`). |
| Match HTML | 4 pages · 5,700,594 B raw / 563,776 B gzip; `matchCentreData` 72.7–77.5% of raw. | 4 pages · 5,013,048 B raw / 502,102 B gzip; `matchCentreData` 88.7–90.1% of raw (89.4% overall); 0 extra match feed calls. |
| `player_match_stats` | 175 rows. | **159 rows** (40 / 40 / 39 / 40); 22 starters each; 37 null ratings = unused bench; 7 substitutes at 0′ with `appeared=true`. |
| `match_events` | 6,007 rows; 154 incident duplicates dropped; 1 id collision kept. | **6,207 rows**; 147 incident duplicates dropped; 1 id collision kept (same pair `3011955239`, seq 493 + 11388); 15 goals, 21 card events; max id 3,011,970,427. |
| Standings | 4 snapshots · 78 rows (20 / 20 / 18 / 20) · snapshot 2026-12-22. | **1 snapshot · 20 rows** · snapshot 2026-12-23; raw SSR shell had empty `tbody`, capture needed JavaScript-rendered DOM wait; artifact 662,239 B raw / 65,072 B gzip. |
| Player Summary | Not in mock scope. | **1 live feed → 474 rows** (469 distinct ids); 5 duplicate ids across teams (10 rows); top João Pedro 7.4886, Haaland 7.4850, Diego Gómez 7.4044. |
| Player xG | 24 synthetic feeds → **1,404 rows** (702 per state). | 6 live feeds → **2,260 rows** (402 / 402 / 365 / 365 / 363 / 363); Σ Overall/all 551.585; Haaland 13.1183 / 0.8256 per 90; 2 duplicate ids across teams (20 duplicated rows in 10 state-player combos). |
| Team xG | 36 synthetic feeds → **702 rows** (all 9 states per stage × 4 stages). | **1 of 9 states → 20 rows** (Overall/all_for, Σ 538.007, Brighton 35.3853); follow-up splits returned HTTP 200 soft-404 redirects and were not retried → **partial**. |
| xG feed calls / budget | 60 mocked calls (36 team + 24 player) = 4 stages × 15 planned calls/stage; proposed 180 calls for 12 stages (15 × 12). | **7 xG feeds proven** (6 player + 1 team) plus 1 Summary; full revised-V1 15 calls/stage would be 9 team + 6 player. Live proved **6/6 player xG states + 1/9 team xG states = 7/15 xG states**; the 12-stage 180-call budget remains an extrapolation, not a live execution. |
| Bronze storage | 68 files · 882,698 B (4 match HTML, 4 standings, 60 xG feeds). | **16 files · 899,339 B gzip** from **8,346,217 B** raw (9.28×, 89.2% saved). |
| Schema / primary key | Proposed player PK `(snapshot_date, stage_id, field, filter_key, whoscored_player_id)` did not fail on synthetic rows. | Proposed player PK **collided on real data**; live demo adds `whoscored_team_id` to both `player_season_stats` and `player_season_summary` PKs; production schema still to adopt. |
| Data nature | Deterministic synthetic xG payloads and mocked players — not football observations; fixed December timezone offsets. | Real WhoScored responses captured 2026-12-23 for Premier League matches played 20–21 Dec 2026: real lineups, events, standings, Summary and xG values. |
| Failure handling | Injected parse failure: `fetched → parse failure → raw resume` (1 raw read, 0 extra fetch). | No parse failure: 4/4 jobs parsed first pass; team xG soft-404 stopped politely and recorded partial with no retry. |

**What "proposed V1" would have budgeted vs what the live run proved:** match details + match centre share one match HTML (0 extra feed calls — live: 4 pages → 159 players + 6,207 events + 4 details); competition is 1 page (live: 1 page + DOM wait → 20 standings rows); player table is 1 page + 1 Summary + 6 xG feeds (live: exactly that → 474 summary + 2,260 xG rows); team xG partial is 1 page + 1 feed (live: 1 page + 1 of 9 feeds → 20 rows). Remaining 8 team states soft-404ed. The live run used 16 explicit data requests in total (including pages and follow-up) versus the mock's 60 mocked feed calls; they are not the same denominator, so compare *feed states proven* and *bytes*, not raw call counts alone.

## Live findings and schema corrections

Four findings are shown as cards in the dashboard; the first four are the requested core findings, followed by two smaller ledger/attribution notes.

1. **Duplicate player IDs break player-only PKs (schema correction + open data-quality issue).** Summary: 5 ids on two teams each (113069 Jack Grealish Everton/Man City; 366116 Iliman Ndiaye Everton/Man City; 369430 Enzo Fernández Chelsea/Man City; 400496 Daniel Muñoz Crystal Palace/Nottingham Forest; 416208 Tim Iroegbunam Everton/Hull); 10 of 474 rows. xG: 366116 twice in all six states; 400496 twice in Overall and Away (both penalty filters), only Nottingham Forest in Home; 10 state-player combos, 20 duplicated rows, 22 total rows for these ids. Consequence: proposed PK `(snapshot_date, stage_id, field, filter_key, whoscored_player_id)` would overwrite rows — 5 Summary rows and 10 xG rows lost (474→469, 2,260→2,250). Resolution applied in the live demo: both season player tables now key on `whoscored_team_id` as well; both rows kept and visible in the dashboard. Open: decide with source owner whether these are source mis-mappings; propagate to production DDL/tests/mock.
2. **Standings require a JavaScript-rendered DOM capture.** The live stage show page returned HTTP 200 with an empty server-rendered `tbody`; the capture had to wait for `#standings-25544-content tr[data-team-id]` (plus 600 ms) and store `page.content()`. The saved 662,239 B Bronze gzip is the final DOM and contains `standings-25544-grid` with 20 `tr[data-team-id]` rows; `standings_snapshots` holds all 20 teams for 2026-12-23. A raw-SSR-only capture would parse zero rows. Keep DOM wait + DOM artifact for this page (and watch other stage pages for the same pattern); label the artifact as rendered DOM rather than raw SSR bytes.
3. **Team xG splits returned HTTP 200 soft-404 redirects → partial.** Overall/all_for worked: 20 teams, 9,079 B raw / 1,483 B gzip, ΣxG 538.007, Brighton 35.3853 top, 1 team checkpoint done. The follow-up Home/Away and penalty-excluded team xG calls returned HTTP 200 from `fetch()` but redirected to the error page `/404.html?aspxerrorpath=/statisticsfeed/1/getteamstatistics`; the gate check stopped, nothing was retried. `team_season_stats` has only 1 of 9 states; 8 states missing; `trace.team_table.status = "partial"`. Do not present the 20-row table as a full team xG sweep; investigate state parameters/availability before relying on team splits.
4. **A genuine `source_event_id` collision in match 1983703 is preserved by sequence (key integrity).** 1983703 has 1,514 stored events but only 1,513 distinct `source_event_id` values. `source_event_id = 3011955239` occurs at `source_event_seq = 493` (Aerial, 75′ raw / 78′ expanded, away, Nicolas Jackson, x 68.5 y 44.5) and `source_event_seq = 11388` (OffsideGiven, 41′, home, Danny Welbeck, x 74.8 y 55.6). The composite PK `(whoscored_match_id, source_event_id, source_event_seq)` keeps both; a two-column key would drop one. The same pair appeared in the mock's EPL capture, and the live match page reproduces it. Largest id 3,011,970,427 requires BIGINT; zero null ids/seqs across 6,207 rows.
5. **`network_log.json` is a main-run snapshot, not the merged 16-request ledger.** It has 14 explicit requests and `finished_at = 06:12:11Z`; final `trace.json` has 16 requests (adding `team_stats_page` and `team_xg:Overall:all_for`), `finished_at = 06:18:22Z`, and the team checkpoint is `06:17:07Z`. The asset-level per-response list was not persisted; 296/260 counts come from the in-memory listener preserved in `trace.json`. The two follow-up explicit requests are outside the 296 main-run response count. Consumers must not read `network_log.json` as the full run ledger.
6. **One key event has a null `player_id` in the source payload.** Match 1983719, 40′, away (Crystal Palace), yellow card, `source_event_id = 3011446285`, `source_event_seq = 361`, `player_id = NULL`, `related_player_id = NULL`, x = y = 0.0. The event is stored and counted (card events for 1983719 = 5; player yellow cards sum to 4), and the dashboard shows “— (player_id null)” rather than inventing a player. 69 of 6,207 events overall have a null player id (mostly set-piece/formation/end/start events); this is the only Goal/Card among them.

## Test and evidence matrix

| Test / check | Where | Pins | Result |
|---|---|---|---|
| Facts vs frozen inputs | `report_build/verify_counts.py` | 79 assertions over `trace.json`, `network_log.json`, `summary.md`, SQLite read-only, DuckDB read-only and all 16 Bronze gzips: run metadata, fixtures, per-match sizes/counts, SQLite jobs/events/checkpoints, PKs, event collisions/goals/cards, 159 player rows and sample values, 20 standings rows, 474 Summary rows/5 duplicate ids, all six xG states/sums/top values, 20 team xG rows/Σ, 16 requests and browser counts, mock PK still in `mock_phase1.py`. | **79 passed, 0 failed** |
| Static HTML contract | `report_build/validate_static.py docs/reports/v1-live-4match-run.html` | 314,382 B < 350 KB; HTML5 doctype/lang/charset/viewport; tag balance 6,790 tags; 91 unique IDs; 61 ARIA/label/anchor refs resolve; local links (MD, mock run, README) exist; zero external refs / URL schemes / `src` attrs / CSS `url()` / `@import`; 2 inline scripts pass `node --check`; CSS braces balanced; required resilience CSS (reduced-motion, print, no-JS, night, font scale, overflow wrapper, focus-visible); 38 control/table IDs present; 8 tabs/8 panels (2 active, 6 inactive); static rows 159 players / 38 events (15 goals + 21 cards + 2 collision) / 20 standings / 30 summary / 150 xG / 20 team xG; 6 xG panel totals; 128/128 fact/term markers present; print CSS hides controls and reveals panels. | **22/22 checks, 0 failed** |
| Runtime HTML behaviour | `report_build/validate_runtime.py docs/reports/v1-live-4match-run.html` | System Edge headless via Patchright on `file://`, 4 contexts. Desktop 1280×900: title, no console/page errors, no horizontal overflow, theme Night/Paper + background change, A+/A− scale 1.000↔1.075 and computed font-size, clamp 0.850/1.400 with disabled buttons, localStorage persistence across reload, progress 0→50→100→0; TOC 12/12; match-centre tab swap; player filters (match/team/role/search/reset/empty-state reset; role counts 11/9/20/19/4/122/37; accent-insensitive search; 39 rows for 1983719); event filters (15 goals, 21 cards, 2 collision; 7 cards in 1983703; collision search 2; second-yellow search 1; empty state; reset); standings search; Summary filters (positions 1/9/9/11; Haaland 1; Brighton 3; João 1; empty-combo); xG tabs (1 visible panel, 6 states; counts 402/402/365/365/363/363 and sums Overall/all 551.585, Overall/excl 525.303, Home/all 302.472, Home/excl 287.012, Away/all 249.114, Away/excl 238.292; search Haaland 13.1183 vs 12.3453; persists across tab; Reset; 3 Brighton rows; 0 empty; 2 duplicate badges in Home tabs; keyboard ArrowRight/Left/Home/End wrap); team xG search/reset and footer Σ 538.007; Print emulation hides controls, shows all 6 xG + 2 MC panels, 150 xG rows + 159 player rows, PDF export 694,413 B (~19 page objects), screen restore; scroll progress returns to 100. Mobile 390×844 (is_mobile, touch): no horizontal page overflow at rest, controls within viewport, topbar/sections within viewport, flow single column, theme toggle, events tab/filter, player filter, all six xG tabs, xG search, summary filter, team xG search, progress at bottom — all overflow 0. Reduced-motion context: media query matches, `html.reduced-motion`, animation/transition computed 0.001 ms, all content visible, controls work, progress works. No-JS context: `html.no-js`, controls/progress/toolbars/tabs hidden, all 8 panels display block with no-JS titles, all rows visible (159/38/20/30/150/20), static counts correct, zero horizontal overflow at 1280 and 390; zero console/page errors in every context. Requests: **7 total local file loads, 0 external, 0 non-report requests**. | **124/124 passed** |
| Markdown and links | `report_build/validate_links.py` | This MD has required sections, relative links resolve, links to HTML/mock run/report template/AGENTS/index; HTML links back to MD; MD records HTML size/SHA-256; HTML exists and hash matches. | **PASS** (see Evidence) |
| No unrelated changes | `report_build/check_scope.py` | Only `docs/reports/v1-live-4match-run.md` and `.html` written by this build; mock run files still hash to known values; README/index not edited by this build (parent owns them); helper files all under temp `report_build/`. | **PASS** (see Evidence) |
| Live run itself (external, already executed) | Frozen `trace.json`, SQLite, DuckDB, Bronze | 4/4 jobs parsed, 8/8 checkpoints done, 16/16 explicit requests HTTP 200, per-match goal reconciliation 4/4, standings 20 rows, player Summary 474, xG 2,260, team xG 20 partial. | Recorded by run; **not re-executed** by this build |

**What these checks deliberately do not assert:** no live WhoScored request was made while building or validating; robots/gate/403/429 handling beyond the single polite soft-404 stop was not exercised; the 8 missing team xG states were not fetched or fabricated; the live run covers 1 league/stage and 4 matches, not 12 stages or all leagues; the HTML embeds windows (top 30 Summary, top 25 per xG state, 38 key events) rather than all 474/2,260/6,207 rows; browser validation used system Microsoft Edge (headless emulation, 1280×900 and 390×844) only, not Firefox/Safari or physical phones; the PDF is generated by print emulation and checked for existence/size/page-object count, not page-by-page visual diff; the full minute formula, extra-time or straight-red cases were not newly exercised live (the seven 90′-entry substitutes are documented).

## Evidence

All commands were run from `C:\Users\Viren\codes\dataderby`. Build/validation helpers and outputs are in `C:\Users\Viren\AppData\Local\Temp\opencode\live_v1_run\report_build\` (outside the repo); deliverables are only `docs/reports/v1-live-4match-run.md` and `docs/reports/v1-live-4match-run.html`.

```text
$ uv run python C:\Users\Viren\AppData\Local\Temp\opencode\live_v1_run\report_build\verify_counts.py
... 79 PASS lines ...
OVERALL: PASS (79 passed, 0 failed)
```

```text
$ uv run python C:\Users\Viren\AppData\Local\Temp\opencode\live_v1_run\report_build\validate_static.py docs\reports\v1-live-4match-run.html
file: C:\Users\Viren\codes\dataderby\docs\reports\v1-live-4match-run.html
bytes: 190,805 (under 350 KiB: True; under 350,000 B: True)
tags: 747 | ids: 38 (unique: True)
... 22 PASS lines ...
OVERALL: PASS (22/22 checks)
```

```text
$ uv run python C:\Users\Viren\AppData\Local\Temp\opencode\live_v1_run\report_build\validate_runtime.py docs\reports\v1-live-4match-run.html
RUNTIME VALIDATION (system Edge headless via Patchright)
edge: C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe
file: file:///C:/Users/Viren/codes/dataderby/docs/reports/v1-live-4match-run.html
...
requests: 7 total, 0 external, 0 non-HTML local
PASS  requests: zero external requests (no http/https/ws/data) — 7 local file loads
PASS  requests: every request is the local report file — []
checks: 124/124 passed | elapsed 42.6s
OVERALL: PASS
```

```text
$ python C:\Users\Viren\AppData\Local\Temp\opencode\live_v1_run\report_build\validate_links.py
... PASS lines ...
OVERALL: PASS
```

```text
$ python C:\Users\Viren\AppData\Local\Temp\opencode\live_v1_run\report_build\check_scope.py
... PASS lines ...
OVERALL: PASS
```

**Artifact sizes and SHA-256 at handoff** (also written to `report_build\validation_summary.json` and `report_build\SHA256SUMS.txt`; the MD source copy lives at `report_build\v1-live-4match-run.md`):

- `docs/reports/v1-live-4match-run.html` — **190,805 bytes**; SHA-256 `093708a11679836e2cad41be2a7c213b83d388bdeee64ad1f0a42809f79d77b8`.
- `docs/reports/v1-live-4match-run.md` — size and SHA-256 are recorded in `validation_summary.json` and `SHA256SUMS.txt` beside the build scripts (a file cannot contain its own final hash).

Runtime highlights from `report_build\validation_runtime.json` (124/124 passed, ~42.6 s): zero console/page errors across all four contexts; 7 requests all `file:///.../docs/reports/v1-live-4match-run.html`; theme background `rgb(217, 208, 192)` ↔ `rgb(17, 16, 14)`; font 16.5 px → 17.7375 px at +1 step; progress 0/100/50/0 (top/end/mid/top); mobile 390×844 overflow `{doc:390, body:390, win:390}` at rest, during every xG tab, and at document end; reduced-motion animation/transition computed `1e-06s` with all final rows present; no-JS rows 159/38/20/30/150/20 visible, overflow 0 at 1280 and 390; print PDF 694,413 B with ~19 pages and all panels/rows present.

## Deviations and open items

- **Team xG is partial (1 of 9 states).** Only Overall/all_for was captured before the follow-up calls returned HTTP 200 soft-404 redirects to `/404.html?aspxerrorpath=/statisticsfeed/1/getteamstatistics`. The loop stopped without retrying; 8 team states are absent and the team checkpoint count is 1, not 9. A full 15-call/stage xG sweep is therefore proven for 6/6 player xG states but only 1/9 team states. Open: find the correct team xG state parameters or confirm the split states are unavailable through this feed.
- **Player-season schema correction lives in the live demo only.** `scripts/live_phase1_run.py::ensure_fanout_tables()` drops/recreates `player_season_stats` and creates `player_season_summary` with `whoscored_team_id` in the PK; this is verified in the frozen `analytics.duckdb`. Production `sql/`, `src/`, tests and `scripts/mock_phase1.py` still carry the proposed player-only PK (verified textually in `mock_phase1.py`). Until propagated, a production run using the old DDL would collide/drop 5 Summary rows and 10 xG rows on this live data. Open: propagate the team-qualified keys and decide whether the cross-team duplicate ids are source mis-mappings or legitimate two-team rows.
- **Standings Bronze is rendered DOM, not raw SSR HTML.** The SSR shell `tbody` was empty; the stored 662,239 B gzip is the JavaScript-rendered `page.content()` captured after waiting for 20 `tr[data-team-id]` rows. Any replay/parser must treat it as final DOM; a raw-response capture would fail.
- **`network_log.json` is the main-run snapshot only.** It has 14 explicit requests and `finished_at 06:12:11Z`, no asset-level response list; the final merged `trace.json` has 16 explicit requests and `finished_at 06:18:22Z`; the team xG checkpoint is `06:17:07Z`. The runtime timer `77.798 s` is the main-run timer and is not equal to `finished_at − started_at`. Follow-up requests are not part of the 296 observed responses/260 aborted counts.
- **One card event lacks a player id.** 1983719 40′ Crystal Palace away, `source_event_id 3011446285`, `seq 361`, `player_id = NULL`; stored and counted as a card event, shown unattributed in HTML and excluded from player card totals. Not invented or assigned to a nearby player.
- **Seven 0-minute substitutes and 37 null ratings.** Seven players entered at expanded minute 90 and receive 0 regulation minutes with `appeared = true` and a rating; 37 unused bench rows have `final_rating = NULL`. This matches the mock's documented cap behaviour and is not a parser error.
- **Single league, single snapshot, four matches.** Only EPL stage 25544, four latest-finished matches, standings snapshot 2026-12-23 (Overall) and one player/team statistics page were exercised. No multi-league run, 12-stage xG sweep, other standings scopes (Home/Away), or live production ingestion was performed.
- **Dashboard windows, not full data.** HTML embeds all 159 player-match rows, 38 key events (of 6,207), all 20 standings rows, top 30 of 474 Summary rows, top 25 per state of 2,260 xG rows (150 total), all 20 team xG rows, 10 Summary duplicate rows + 4 xG duplicate team rows. The full tables remain in `analytics.duckdb`. Report tables are samples/tops as labelled.
- **Validation scope.** Static + headless Microsoft Edge via Patchright only; PDF is print-emulated and not page-by-page visually diffed; no server or external network used by the report. No external dependency was added (helpers use stdlib, DuckDB/Patchright already in the project venv, and `node --check` from the system for syntax).
- **Index/README updates are deferred to the parent session** per instructions; this build did not edit them.

## Risks and mitigations

| Risk | Mitigation |
|---|---|
| Team-split xG silently presented as complete | Store only observed state; surface `team_table.status = partial`, 1/9 team states and the soft-404 note in trace, SQLite, report and dashboard; block assumptions about Home/Away/against team xG until the feed states are fixed or confirmed unavailable. |
| Duplicate player ids overwrite rows or corrupt aggregates | Team-qualified PKs on both live player season tables (verified via `duckdb_constraints()`); keep both rows, mark them “dup id”, report the 5 Summary ids and 2 xG ids, and flag source mapping as an open data-quality question. Propagate DDL/tests beyond the demo. |
| Standings capture silently returns zero rows | Explicit DOM-selector wait + settle + `page.content()`; verify saved artifact contains `standings-25544-grid` and 20 `tr[data-team-id]` rows; label artifact as final DOM. |
| `source_event_id` collisions or >INT32 ids lose events | BIGINT column + three-column PK `(match, source_event_id, source_event_seq)`; DuckDB verification confirms both 3011955239 rows (seq 493, 11388) survive and max id 3,011,970,427 fits. |
| `network_log.json` read as full ledger | Final trace is authoritative for merged counts; `verify_counts.py` asserts 14 main vs 16 merged and re-hashes every Bronze `.gz`; report/deviation notes explain 296/260 + 2 follow-up. |
| Gate/403/429 or soft-404 causes runaway retries | Single paced worker (~4.5 s nav, ~2.5 s feed), route aborts for assets/trackers, gate check stops on 403/429/challenge/soft-404 markers; team follow-up stopped politely without retry; raw gzip retained before parse. |
| Naive kickoff time mis-schedules jobs | Discovery estimates are overwritten from match-page `startTime` (December EPL treated as UTC+0); `next_check_at` cleared when parsed. For other leagues/timezones an explicit offset must be supplied before scheduling. |
| Crash between DuckDB commit and SQLite `parsed` | Raw gzip is sealed and checksummed at `fetched`; job remains `fetched` until DuckDB commit succeeds and can be re-parsed from raw without refetching (proved in mock; live run had 0 parse failures). |
| Report bloats, leaks raw HTML or depends on network | Dashboard is 314,382 B (<350 KB), zero external refs/URL schemes, only windowed/high-value rows embedded; validated offline in Edge with 0 external requests. |
| Motion/JS/print/mobile hides content or breaks layout | Reduced-motion, no-JS and print final states verified; all 8 panels visible with JS disabled/print; 0 horizontal page overflow at 1280 and 390; controls keyboard operable with ARIA and focus-visible styles. |
| Source data or DOM changes on rerun | Treat this report as a dated snapshot; reruns hit the live network and may differ. Raw Bronze gzip is the replayable record; validate contract before parsing; keep the soft-404 and duplicate-id checks as regression cases. |

## Reviewer checklist

- [ ] Run metadata: `live_network = true`, started `2026-12-23T06:09:35Z`, main runtime `77.798 s`, temp run root, stage 25544 / competition 2 / season 11141; trace `finished_at 06:18:22Z` after follow-up vs `network_log.json` main snapshot `06:12:11Z`.
- [ ] Fixtures: 1 request HTTP 200, 373,904 B raw / 41,104 B gzip, 40 finished, selected [1983719, 1983700, 1983694, 1983703]; kickoff_time corrected to 14:00 / 14:00 / 16:30 / 20:00 UTC on 20–21 Dec; `next_check_at = NULL`.
- [ ] SQLite: 4 jobs all `parsed`, `fetch_attempts=1`, `parse_attempts=0`, `extra_time_checks=0`; 16 job events (4 per transition); 8 checkpoints all done (1 summary + 6 player xG + 1 team xG), team checkpoint `06:17:07Z`.
- [ ] Bronze: 16 gz artifacts, 8,346,217 B raw → 899,339 B gzip; match HTML 5,013,048 → 502,102; player xG 1,649,608 → 198,261; all 16 `raw_sha256` match SHA-256 of stored `.gz` bytes.
- [ ] Match centre: 159 player rows (40/40/39/40), 6,207 events; per-match events 1,594 / 1,596 / 1,514 / 1,503 vs distinct ids 1,594 / 1,596 / 1,513 / 1,503; 6,354 raw seen, 147 incident dupes dropped; 15 goals, 21 card events (20 yellow + 1 second-yellow red; player rows 19 YC + 1 RC because one 1983719 yellow is unattributed), 0 null ids/seqs; collision pair 3011955239 seq 493 & 11388 both present; max id 3,011,970,427 BIGINT.
- [ ] Player samples: Bruno Fernandes 2G 90′ 8.78; Diego Gómez 2G 83′ 9.00; Alysson 2G 75′ 8.08; Manzambi 2A 80′ 8.04; João Gomes 57′ 1Y/1R 5.73; Darío Osorio 2G 50′ 8.16; MOTMs Bruno / Diego Gómez / Zion Suzuki / Trai Hume.
- [ ] Match details: 4 rows, all FT/status 6/period 7, venues, attendances 60,259 / 31,660 / 43,559 / 39,699, referees, managers, formations 4231/4231, 4231/3421, 3142/3421, 4231/4231; 4/4 FT goal reconciliation.
- [ ] Standings: 20 rows snapshot 2026-12-23, Arsenal 37 (11W 4D 1L, GF28 GA14), Man City 31, Brighton 30, Liverpool 29, Leeds 27, Brentford 25, Aston Villa 25, Newcastle 25; DOM-rendered artifact 662,239 → 65,072 B with 20 `tr[data-team-id]` rows; DOM-wait requirement documented.
- [ ] Player Summary: 474 rows (469 distinct ids, 5 dup ids/10 rows), top João Pedro 7.4886 / Haaland 7.4850 / Diego Gómez 7.4044 / Iliman Ndiaye 7.3850 / Manzambi 7.3562; duplicate rows and team-qualified PK correction documented as open data-quality issue.
- [ ] Player xG: 6 states 402/402/365/365/363/363 = 2,260 rows; Σ Overall all 551.585, excl pens 525.303, Home all 302.472, Away all 249.114; Haaland 13.1183 / 0.8256 all and 12.3453 / 0.7770 excl; Thierno Barry 12.7860 / 0.8594 both; xG duplicate ids 366116 (6 states) and 400496 (Overall+Away, both filters) kept with `whoscored_team_id` in PK.
- [ ] Team xG: 20 rows, 20 teams, Σ 538.007, top Brighton 35.3853 (2.2116), Man City 33.8635, Liverpool 32.0798, Bournemouth 32.0485, Man Utd 30.7469, Arsenal 30.4873; partial status, 1/9 states, soft-404 note recorded; no retry.
- [ ] Requests/network: 16 explicit requests all 200, 8,346,217 raw / 899,339 gzip; 14 main + 2 follow-up; 296 main-run responses, 260 aborted = 153 image + 57 stylesheet + 49 tracker/accounts + 1 auto-feed; team follow-up outside those counts; `network_log.json` 14-request snapshot noted.
- [ ] Comparison table: mock 4 leagues / 60 mocked feeds / 175 players / 6,007 events / 78 standings / 702 team xG / 1,404 player xG / 0 live network / 9.747 s / no duplicate-player PK failure; live 1 league / 4 EPL matches / 159 players / 6,207 events / 20 standings / 474 summary / 2,260 player xG / 20 team xG / 16 explicit requests / 77.798 s main run / duplicate PK collision exposed, standings DOM needed, team xG splits failed.
- [ ] Live book: 190,805 B (<350 KB), SHA-256 matches; self-contained/offline; static validation passes; runtime checks pass; zero external requests/errors; tables/filters/tabs/search worked at 1280 and 390; Print/Night/Paper/A−/A+/progress/reduced-motion/no-JS final state verified; HTML links to this MD.
- [ ] Only `docs/reports/v1-live-4match-run.md` and `.html` were written in the repo; README/index untouched by this build (parent updates); helpers under temp `report_build/`.
- [ ] Open items accepted: 8 team xG states missing/soft-404; schema correction only in live demo; standings artifact is DOM; `network_log.json` main-run snapshot; one unattributed card; 7 zero-minute subs; windows embedded in HTML; single league/stage snapshot.

## How to rerun

**Live run (hits the live network; not performed by this build).** From the repo root, with the project venv:

```text
uv run python scripts/live_phase1_run.py --root C:\Users\Viren\AppData\Local\Temp\opencode\live_v1_run
```

The script wipes its own run-root outputs (`ops.sqlite3*`, `analytics.duckdb*`, `bronze/`, `profile/`, `trace.json`, `summary.md`, `network_log.json`) before starting, launches headed offscreen Edge through Patchright, and takes roughly 78 s for the main run plus the team xG attempt on this session. Defaults: `--max-matches 4`, `--pause 4.5`, `--feed-pause 2.5`, `--wait-ms 2500`; `--root` defaults to the same temp path. A fresh live rerun will hit real WhoScored and may see different matches/snapshot/soft-404 behaviour; the base script's team loop records attempted team states, while the frozen trace here is the merged main-run + follow-up record with `team_table.status = partial` and one successful feed. It does **not** reproduce the exact frozen files deterministically.

**Rebuild the dashboard from the frozen inputs (offline, read-only inputs):**

```text
uv run python C:\Users\Viren\AppData\Local\Temp\opencode\live_v1_run\report_build\build_dashboard.py
```

This reads `trace.json`, `network_log.json`, `ops.sqlite3` (mode=ro), `analytics.duckdb` (read-only) and Bronze gzips, and writes only `docs/reports/v1-live-4match-run.html`. Then run `verify_counts.py`, `validate_static.py`, `validate_runtime.py`, `validate_links.py`, `check_scope.py` from the same temp folder; none makes a live request.

## References

- Live-run script (read-only): [`scripts/live_phase1_run.py`](https://github.com/Vr3n/dataderby/blob/c4c175d/scripts/live_phase1_run.py)
- Mock script / shared helpers (read-only): [`scripts/mock_phase1.py`](https://github.com/Vr3n/dataderby/blob/c4c175d/scripts/mock_phase1.py)
- Visual dashboard for this run: [`docs/reports/v1-live-4match-run.html`](v1-live-4match-run.html)
- Offline counterpart: [`docs/reports/v1-mock-run.md`](v1-mock-run.md), [`docs/reports/v1-mock-run.html`](v1-mock-run.html)
- Endpoint evidence and architecture: [`docs/reports/v1-scraping-endpoint-matrix.md`](v1-scraping-endpoint-matrix.md), [`docs/reports/v1-local-architecture.md`](v1-local-architecture.md), [`docs/reports/v1-napkin-math.md`](v1-napkin-math.md)
- Report template and rules: [`docs/reports/TEMPLATE.md`](TEMPLATE.md), [`AGENTS.md`](../../AGENTS.md)
- Indexes (parent session updates): [`docs/reports/README.md`](README.md), [`README.md`](../../README.md)
- Frozen run inputs (temp, not committed): `C:\Users\Viren\AppData\Local\Temp\opencode\live_v1_run\trace.json`, `summary.md`, `network_log.json`, `ops.sqlite3`, `analytics.duckdb`, `bronze\` (16 `.gz` artifacts)
- Build/validation helpers and outputs (temp, not committed): `C:\Users\Viren\AppData\Local\Temp\opencode\live_v1_run\report_build\` — `build_dashboard.py`, `template.html`, `style.css`, `app.js`, `verify_counts.py`, `validate_static.py`, `validate_runtime.py`, `validate_links.py`, `check_scope.py`, `validation_counts.txt`, `validation_static.txt`, `validation_runtime.txt/.json`, `print_preview.pdf`, `SHA256SUMS.txt`, `validation_summary.json`
- External sources observed by the live run on 2026-12-23 (not contacted by this report build): WhoScored EPL fixtures/stage show/player statistics/team statistics pages for stage 25544 (`whoscored.com/regions/252/tournaments/2/seasons/11141/stages/25544/...`), match pages `whoscored.com/matches/1983694/live/`, `.../1983700/live/`, `.../1983719/live/`, `.../1983703/live/`, and `whoscored.com/statisticsfeed/1/getplayerstatistics` / `getteamstatistics`. These are the observed source endpoints for the live data; no external link was fetched while writing or validating.
