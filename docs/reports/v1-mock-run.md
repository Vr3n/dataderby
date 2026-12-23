# Offline Phase 1 mock run: one match document, 2,040 → 180 xG calls, crash-safe resume

**Status:** complete (offline mock run; live browser fetch pending)
**Date:** 2026-12-23 (trace generated 2026-12-22T16:58:25Z)
**Issues:** n/a
**Decision:** no ADR — mock-run implementation and evidence report
**Commit:** pending

## Goal

Prove the revised Phase 1 data flow end to end without touching the network: four captured finished-fixture pages and four captured standings pages go through fixture cataloguing, SQLite job scheduling, gzip Bronze archiving, strict match-centre parsing, DuckDB marts, an xG-only season sweep, and a crash-safe resume from raw gzip. The mock exists to lock down row shapes, composite keys, the request budget (2,040 → 180 calls for 12 stages) and checkpoint semantics before the live Edge/Patchright adapter is built. "Done" means the flow runs locally in one command with `mock=true`, no live network (`live_network_requests=0`), deterministic outputs, passing synthetic checks, and a reproducible trace-backed report.

## What changed

| File | Change | Why |
|---|---|---|
| `scripts/mock_phase1.py` | Runnable local-only mock (stdlib + DuckDB + Pydantic) implementing fixture catalog, SQLite jobs/events, gzip Bronze, match-centre parse, standings parse, xG-only sweep with deterministic mocked payloads, one injected parse failure + raw resume, DuckDB marts, and `trace.json`/`summary.md` output. Read-only for this report build. | Exercises the revised Phase 1 flow with zero network calls before any live adapter exists. |
| `docs/reports/v1-mock-run.html` | Self-contained offline animated report (192,519 B), built independently from the clean trace samples: pipeline rail, document fan-out, budget ledger, crash recovery, key partitioning, chalkboard scatter, trace explorer, layer inspector; reading controls, reduced-motion, no-JS and print fallbacks. | Reader-facing visual and interactive version of this report. |
| `docs/reports/v1-mock-run.md` | This report. | Durable technical record: shapes, decisions, evidence, limits, reviewer checklist. |
| `docs/reports/README.md`, `README.md` | Already contained the mock-run index rows and links; verified resolving, unchanged in this build. | Discoverability from the report index and root README. |
| Temp run root `C:\Users\Viren\AppData\Local\Temp\opencode\mock_run` | `trace.json` (262,125 B), `summary.md`, `ops.sqlite3`, `analytics.duckdb`, `bronze/` (68 `.gz` files, 882,698 B). | Runtime evidence; outside the repo, not committed. |

No production code (`src/`), SQL, configuration, tests, data files, or other reports were modified. A baseline manifest of 134 files plus the three clean inputs re-hashes identically after the build.

## How to run it

`scripts/mock_phase1.py` reads the eight captured probe files and writes only its own outputs under `--root` (`prepare_root` removes prior `ops.sqlite3*`, `analytics.duckdb*`, `bronze/`, `trace.json`, `summary.md` there).

```text
uv run python scripts/mock_phase1.py ^
  --root C:\Users\Viren\AppData\Local\Temp\opencode\mock_run ^
  --probe-dir C:\Users\Viren\AppData\Local\Temp\opencode\phase1_probe
```

- `--probe-dir` must contain the four match HTML files (`target_match_1983703.html`, `finished_la-liga_1993984.html`, `finished_bundesliga_1995561.html`, `finished_serie-a_1981014.html`) and the four standings HTML files (`target_standings_25544.html`, `stage_la-liga.html`, `stage_bundesliga.html`, `stage_serie-a.html`).
- `--root` defaults to `%TEMP%/opencode/mock_run`; `--probe-dir` defaults to `%TEMP%/opencode/phase1_probe`.
- Expected wall time on the capture set: **9.747 s** (`meta.runtime_seconds`). Outputs: `trace.json`, `summary.md`, `ops.sqlite3` (90,112 B), `analytics.duckdb` (3,682,304 B), `bronze/` (68 files, 882,698 B).
- Reported numbers below were re-verified against the clean trace and read-only SQLite/DuckDB files with `verify_counts.py` (30/30 checks pass).

## Mock pipeline layers and data shapes

### Fixtures and scheduling

Four finished fixtures (`statusCode=6`, `periodCode=7`, `elapsed=FT`). Source `startTime` is naive venue-local time; the mock applies fixed December offsets (EPL +0 h, LaLiga/Bundesliga/Serie A +1 h) and sets `next_check_at = kickoff_utc + 125 minutes`.

| Match ID | League · stage | Score | Source local | Offset | UTC kickoff | Next check UTC |
|---|---|---|---|---|---:|---|---|
| 1983703 | Premier League · 25544 | Chelsea 0–2 Aston Villa | 2026-12-21T20:00:00 | 0 h | 2026-12-21T20:00:00Z | 2026-12-21T22:05:00Z |
| 1993984 | LaLiga · 25662 | Sevilla 4–0 Racing Santander | 2026-12-19T13:00:00 | +1 h | 2026-12-19T12:00:00Z | 2026-12-19T14:05:00Z |
| 1995561 | Bundesliga · 25666 | Elversberg 1–1 Hamburg | 2026-12-19T14:30:00 | +1 h | 2026-12-19T13:30:00Z | 2026-12-19T15:35:00Z |
| 1981014 | Serie A · 25518 | Sassuolo 4–1 Parma Calcio 1913 | 2026-12-19T14:00:00 | +1 h | 2026-12-19T13:00:00Z | 2026-12-19T15:05:00Z |

SQLite `scrape_jobs`: 4 rows, all `parsed`; `scrape_job_events`: 16 append-only rows — 4 each of `pending`, `in_progress`, `fetched`, `parsed` (job `fetch_attempts=1`, no job-level parse retries).

### Match centre: one HTML document → player tables + events

`matchCentreData` is extracted from the Bronze gzip and validated before any write. No match-statistics feed endpoint is called; the eight team-table views (Summary, Offensive, Defensive, Passing × Home/Away) and the chalkboard are logical views of the same document — **0 feed calls**.

| Match | Raw HTML B | gzip B | `matchCentreData` JSON B (share) | Player rows | Event rows | Incident dupes dropped | ID collisions kept |
|---|---:|---:|---|---:|---:|---:|---:|
| 1983703 EPL | 1,416,127 | 138,090 | 1,081,950 (76.4%) | 40 | 1,514 | 33 | 1 |
| 1993984 LaLiga | 1,492,389 | 144,976 | 1,155,865 (77.5%) | 44 | 1,608 | 41 | 0 |
| 1995561 Bundesliga | 1,357,477 | 134,104 | 1,039,181 (76.6%) | 40 | 1,456 | 37 | 0 |
| 1981014 Serie A | 1,434,601 | 146,606 | 1,042,637 (72.7%) | 51 | 1,429 | 43 | 0 |
| **Total** | **5,700,594** | **563,776** | 4,319,633 | **175** | **6,007** | **154** | **1** |

- `match_events`: 6,161 raw rows seen → 6,007 unique rows (154 `incidentEvents` duplicates dropped), 0 null `source_event_id` values. Primary key `(whoscored_match_id, source_event_id, source_event_seq)`. `source_event_id` is **BIGINT**; the observed max is 3,011,970,427, above INT32 max 2,147,483,647.
- **Collision kept:** EPL 1983703 has `source_event_id=3011955239` twice — `source_event_seq=493` (`Aerial`, 75′/expanded 78′, away, x 68.5 y 44.5) and `source_event_seq=11388` (`OffsideGiven`, 41′, home, x 74.8 y 55.6). A two-column key would have dropped one.
- `player_match_stats`: 175 rows keyed by `(whoscored_match_id, whoscored_player_id)`; starters 88, appeared 126, unused bench 49. Columns: 35 native additive count columns + `possession_count` + 4 count-derived ratios (`pass_success_pct`, `aerial_success_pct`, `tackle_success_pct`, `dribble_success_pct`; NULL when denominator is 0) + core/derived minutes, goals, assists, cards, rating and `raw_sha256`. `throwInAccuracy` is intentionally skipped as corrupt/misaligned; raw rate maps and sparse ratings are not ingested.
- Derivation examples present in the trace samples: Alysson 2 goals in 75′ (subbed off); Johan Manzambi 2 assists in 80′ (subbed off); João Gomes second-yellow red at expanded minute 57 → 57′, 1 yellow, 1 red; Jordan Henderson unused bench, 0′ (rating null); Tim Boss unused bench, 0′, with a yellow-card event (Bundesliga); Emanuele Valeri 1 player goal, and his 93′ own goal counts for Sassuolo’s team total (4–1) but not his player goals. Four-match goal reconciliation matches FT score 4/4.
- **Minutes:** cap = min(`periodMinuteLimits[str(maxPeriod)]`, regulation cap); regulation caps are 90/105/120 for `maxPeriod` 2/3/4. Unused bench = 0; otherwise start 0 for starter or `SubstitutionOn.expandedMinute`; end = cap, limited by `SubstitutionOff.expandedMinute` and by a red-card dismissal minute when after start; minutes = max(0, end − start). All **11 synthetic formula checks pass**, covering 90/105/120 caps, starter, sub on/off, second-yellow and straight-red at 30′, unused bench and extra-time starters.
- **Capture caveats:** no straight red and no extra time occur in the four captures. The real red-card case is João Gomes’ second yellow. **Two EPL substitutes** — Aaron Wan-Bissaka and Ross Barkley — enter at `expandedMinute 90`, so the cap = 90 formula gives them 0 regulation minutes while `appeared=true` (non-empty bench stats, ratings 6.54 and 6.12).

### Standings

`standings_snapshots`: 4 snapshots, **78 rows**, all for `snapshot_date=2026-12-22`, `Overall` only, parsed from `standings-<stage>-grid`:

| League | Stage | Rows | Leader (sample) |
|---|---:|---:|---|
| Premier League | 25544 | 20 | Arsenal — P16 W11 D4 L1, GF28 GA14 GD+14, 37 pts, form `d d d d w w` |
| LaLiga | 25662 | 20 | Barcelona — P18 W17 D0 L1, GF71 GA18 GD+53, 51 pts |
| Bundesliga | 25666 | 18 | Bayer Leverkusen — P14 W10 D1 L3, GF36 GA20 GD+16, 31 pts |
| Serie A | 25518 | 20 | Lazio — P16 W13 D3 L0, GF40 GA15 GD+25, 42 pts |

### Bronze gzip

68 artifacts, **882,698 B** total on disk: 4 match HTML (563,776 B), 4 standings HTML (258,584 B), 60 season xG feeds (60,338 B: 36 team files 20,411 B + 24 player files 39,927 B). Writes are atomic (temp sibling + fsync + `os.replace`), gzip level 9 with `mtime=0`, and `raw_sha256` is the SHA-256 of the **stored `.gz` bytes** (`uncompressed_sha256` hashes raw bytes too). Example: EPL 1983703 stored bytes re-hash to `11825849705a9c8286a6ea0090231518eb9856ab7cda7a50d9f8024b07420f4e`.

### xG-only season sweep and request budget

| | Calls per stage | 12 stages | Notes |
|---|---:|---:|---|
| Before — old full sweep | 170 (86 team + 84 player) | **2,040** | Includes 138 Detailed calls/stage (69 team + 69 player; 23 pairs × 3 splits, per-90), 5 default positional/situational calls, and other core/xG-state calls |
| After — xG-only | 15 (9 team xG + 6 player xG) | **180** | Team named states `all_for`, `exclude_penalties_for`, `against` × 3 splits (Overall/Home/Away) = 9; player named states `all`, `exclude_penalties` × 3 splits = 6 |
| **Removed** | **155** | **1,860** | 138 Detailed + 5 positional/situational + 12 other non-xG core/xG-state calls = 155; × 12 = 1,860 |

Reduction: `1,860 / 2,040 = 91.18%`; factor `2,040 / 180 = 11.33×`. The mock run simulated 4 stages × 15 = **60** planned calls → 60 mocked feed fetches (36 team + 24 player), 60 checkpoints, 61 parse attempts (1 injected failure), **0 live network calls**. Season tables: `team_season_stats` **702 rows** (4 stages × 3 states × 3 splits; 234 rows per state), `player_season_stats` **1,404 rows** (702 per state). **All xG payloads and player rows are synthetic deterministic mocks** following the `getteamstatistics`/`getplayerstatistics` key shapes — they are not live xG observations.

### Checkpoints, keys and crash-safe resume

- `stats_checkpoints` PK (8 parts): `sweep_date, entity_scope, stage_id, category, subcategory, field, accumulation, filter_key`. Season-table PKs add `filter_key` + `snapshot_date` alongside the entity id and `stage_id, field` so named states never overwrite each other.
- **State isolation:** Arsenal (team 13), stage 25544, Overall, snapshot 2026-12-22 → three rows with three distinct `xg` values: `all_for` (`against=0&incPens=1`) **16.22**; `exclude_penalties_for` (`against=0&incPens=0`) **15.043**; `against` (`against=1&incPens=0`) **10.401** (synthetic values).
- **Crash target:** the 60th unit, `sweep_date=2026-12-22 · entity_scope=team · stage_id=25544 · category=xg-teamstats · subcategory=summary · field=Overall · accumulation=per_game · filter_key=against=0&incPens=1` (`named_state=all_for`). Target raw path: `bronze/season_xg/sweep_date=2026-12-22/entity_scope=team/stage_id=25544/category=xg-teamstats/subcategory=summary/field=Overall/state=all_for/response.json.gz`; `raw_sha256=09c2884d4c5a0e8ab79aaa3fd4a4258e0839fbc0b11bcc7ec3f64593e3a35795`.
- **Lifecycle evidence:** initial counts `{pending: 60}`; 59 checkpoints already done → target fetched (`status=fetched`, `fetch_attempts=1`, `parse_attempts=0`, `rows_parsed=null`; trace `{fetched: 1, pending: 59}`) → injected parse failure (`status=fetched`, `fetch_attempts=1`, `parse_attempts=1`, `rows_parsed=null`, `last_error="InjectedParseError: simulated transient parser failure after raw verification; checkpoint stays fetched for raw-cache resume"`; counts `{done: 59, fetched: 1}`) → resume reads the same gzip once (`raw_reads_on_resume=1`, `extra_fetch_calls_on_resume=0`) → `status=done`, `fetch_attempts=1`, `parse_attempts=2`, `rows_parsed=20`; final checkpoint counts `{done: 60}`. Total sweep calls at end: 60 feed fetches, **0 extra fetch on resume**.

### Chalkboard sample events (10 trace sample rows)

Expanded minute drives the scatter/timeline; 6 events have 0–100 coordinates and 4 (cards, substitutions) have `x=y=0` and appear on the timeline only. They are sampled across all four matches, so the pitch is a composite canvas, not one match.

| # | Minute (raw/exp) | Match | Event → detail | Side | Player | x | y | source_event_id | seq |
|---|---|---|---|---:|---|---:|---:|---:|---:|
| e1 | 8 / 8 | EPL | Goal → goal | A | Alysson | 97.4 | 42.1 | 3011934023 | 77 |
| e2 | 36 / 36 | EPL | Goal → goal | A | Alysson | 90.7 | 51.8 | 3011942707 | 276 |
| e3 | 54 / 57 | EPL | Card → second-yellow red | A | João Gomes | 0.0 | 0.0 | 3011951359 | 423 |
| e4 | 61 / 64 | EPL | SubstitutionOff → sub off | H | Malo Gusto | 0.0 | 0.0 | 3011952675 | 618 |
| e5 | 61 / 64 | EPL | SubstitutionOn → sub on | H | Cole Palmer | 0.0 | 0.0 | 3011952677 | 619 |
| e6 | 75 / 78 | EPL | Aerial → unsuccessful | A | player #426050 | 68.5 | 44.5 | **3011955239** | **493** |
| e7 | 41 / 41 | EPL | OffsideGiven → unsuccessful | H | player #39308 | 74.8 | 55.6 | **3011955239** | **11388** |
| e8 | 90 / 93 | Serie A | Goal → own goal | A | Emanuele Valeri | 7.1 | 50.6 | 3010921503 | 714 |
| e9 | 94 / 95 | Bundesliga | Card → yellow card | H | Tim Boss | 0.0 | 0.0 | 3010980235 | 911 |
| e10 | 89 / 92 | LaLiga | Goal → goal | H | Marc Scuri | 86.6 | 45.5 | 3010815887 | 806 |

## Design decisions

1. **One match HTML document per fixture feeds all match tables and the chalkboard.** Chosen because `matchCentreData` is embedded (72.7–77.5% of each page) and the revised plan forbids match-statistics feed calls. Result: 1 request per fixture, 0 feed calls.
2. **xG-only season sweep at 15 calls/stage.** Kept state granularity that matters for the xG views (3 team states × 3 splits, 2 player states × 3 splits) and dropped the other 155 calls/stage. This is a deliberate scope cut: Detailed per-90 tables, positional/situational splits and non-xG core season tabs are out of scope for this flow.
3. **Raw before parse, checkpoint stays `fetched` on parse failure, resume reads raw.** Bronze gzip is the system of record; the network is touched once per unit. Confirmed by 1 raw read and 0 extra fetch.
4. **Composite event key with `source_event_seq` and BIGINT `source_event_id`.** The captured EPL data contains both an `id` collision under the same `source_event_id` and IDs above INT32. Composite key + BIGINT preserves 1,514/1,514 unique EPL events.
5. **8-part checkpoint key and season PK including `filter_key` + `snapshot_date`.** Needed so state variants (`all_for` vs `exclude_penalties_for` vs `against`) and future sweep/snapshot dates coexist without clobbering.
6. **Deterministic mocked xG payloads and fixed December timezone offsets.** Keeps the run offline and repeatable; documented as assumptions rather than production behaviour.
7. **Self-contained vanilla HTML/CSS/JS animation for the report.** No libraries, fonts, images or CDN; sample rows only (trace sample sets) and final state present in static markup for no-JS and print.
8. **Validation via system Edge headless through Patchright on `file://` only.** Matches the intended browser family and proves zero external requests without a server.

### Rejected alternatives

- **Per-table feed calls for match centre.** Rejected: adds requests for data already embedded and relies on a broken match-statistics endpoint.
- **Full 170-call/stage sweep or keeping Detailed tables.** Rejected for this flow because match-level stats are covered by the document fan-out; re-adding Detailed would need a separate budget decision (it alone is 138 calls/stage).
- **Re-fetching on parse failure or parsing straight from the HTTP buffer.** Rejected: loses the crash-safe proof and duplicates network load; raw-cache resume is the contract being tested.
- **2-column event key `(match_id, source_event_id)` or INT32 IDs.** Rejected: would drop the collision pair / overflow the observed IDs.
- **Entity-only PKs for season stats.** Rejected: named xG states would overwrite each other (three Arsenal rows would collapse to one).
- **External animation/chart libraries or Canvas scatter.** Rejected: breaks offline self-containment and print/accessibility; 10 events and 6 points are clearer as SVG/HTML with real DOM samples.

## Test matrix

| Check | Where | Pins |
|---|---|---|
| Mock run outputs | `mock_run/trace.json`, `mock_run/summary.md`; re-verified by `verify_counts.py` (30/30 pass) | `mock=true`, `live_network_requests=0`, runtime 9.747 s, all fixture/row/event/standings/checkpoint counts and Bronze totals |
| Raw hash semantics | `verify_counts.py` re-hashes `bronze/match_html/match_id=1983703/match.html.gz` | `raw_sha256` equals SHA-256 of stored `.gz` bytes |
| Minutes formula | `trace.match_centre.minutes_formula.synthetic_checks` | 11/11 pass: caps 90/105/120, starter, sub on/off, second-yellow, synthetic straight red at 30′, unused bench, extra-time caps |
| Goal reconciliation | `trace.match_centre.team_goal_reconciliation` | 4/4 matches reconcile event goals to FT score; own goal counted for team, not player |
| Standings | SQLite/DuckDB counts + trace snapshots | 4 snapshots, 78 rows, 20/20/18/20, Overall only, 2026-12-22 |
| xG budget arithmetic | `trace.season_xg_sweep.plan` | 170×12=2,040 → 15×12=180; saved 1,860; 91.18%; 11.33×; 60 calls for 4 stages, 0 live |
| Crash-safe resume | `trace.season_xg_sweep.crash_trace`; `stats_checkpoints` rows | status fetched → done, fetch 1, parse 1→2, rows null→20, 1 raw read, 0 extra fetch, final `{done: 60}` |
| xG state isolation | `team_season_stats` filter demo + SQLite/DuckDB | 3 Arsenal Overall rows, 3 filter keys, distinct xG 16.22 / 15.043 / 10.401 |
| Collision preservation | DuckDB `match_events` + trace sample rows | `source_event_id=3011955239` rows at seq 493 and 11388 both exist |
| HTML static contract | `validate_static.py` (22/22 pass) | Size <300 KB; tag balance; unique IDs; ARIA/`for`/anchor refs resolve; local links exist; zero external refs or `http(s)` text; `node --check` on both inline scripts; required numbers/terms present; 7 scenes with Play/Reset/status |
| HTML runtime behaviour | `validate_runtime.py` on system Edge headless (128/128 pass) | Zero console/page/CDP errors; zero external requests (6 local file loads across contexts); all 7 scenes Play → status beats → done → Reset; scatter scrub/filter/keyboard; explorer search/filter/tab counts; inspector pointer/keyboard/persistence; theme/font/motion toggles; print emulation + PDF; `prefers-reduced-motion: reduce`; no-JS fallback; 0 horizontal page overflow at 1280 and 390 px |
| Markdown and links | `validate_links.py` | MD sections and required numbers/caveats; MD, `docs/reports/README.md`, root `README.md` relative links resolve; mock-run links exist both ways |
| No unrelated changes | `check_baseline.py` vs baseline manifest | 134 baseline files + 3 clean inputs unchanged; only `docs/reports/v1-mock-run.html` and `.md` written; no added production/source files |

**What these checks deliberately do not assert:** no live WhoScored request, robots/gate behaviour, browser-fetch latency, or anti-bot handling was exercised — the live Edge/Patchright adapter test is still pending. xG values and mocked player rows are synthetic, not football observations. Timezone handling is the mock's fixed December rule, not a general tz database. Scatter/timeline is a 10-event sample, not a full-match render. Report validation ran only in system Microsoft Edge headless via Patchright; Firefox/Safari were not tested. The mock script is not covered by the repo's pytest suite; its evidence is the recorded trace/DB outputs and `verify_counts.py`.

## Evidence

All commands run from `C:\Users\Viren\codes\dataderby`. Build/validation helper scripts and raw outputs live in `C:\Users\Viren\AppData\Local\Temp\opencode\mock_report_build_clean\swarm_c\` (outside the repo); the written deliverables are only `docs/reports/v1-mock-run.html` and `docs/reports/v1-mock-run.md`.

```text
$ .venv\Scripts\python.exe -X utf8 ...\swarm_c\verify_counts.py
... 30 PASS lines ...
PASS  EPL 90' substitutes: Aaron Wan-Bissaka, Ross Barkley (0 min, appeared=true)
PASS  collision pair: 3011955239 seq 493 Aerial + seq 11388 OffsideGiven
PASS  João Gomes: 57 min, 1 yellow, 1 red
PASS  Henderson & Tim Boss unused bench 0 min (Boss has 1 yellow)
OVERALL: PASS (0 failures)
```

```text
$ .venv\Scripts\python.exe -X utf8 ...\swarm_c\validate_static.py docs\reports\v1-mock-run.html
bytes: 192519 (under 300 KiB: True)
tags: 1524 | ids: 107 (unique: True) | refs checked: 24
tag balance errors: 0
inline scripts: 2 | node --check: [0, 0]
external scan: {'<link': 0, '<img': 0, '<iframe': 0, '<script src': 0, '@import': 0, 'css url()': 0, 'http(s) text': 0, 'protocol-relative ref': 0, 'src attr': 0, 'srcset attr': 0, 'poster attr': 0, 'data attr': 0}
local links: ['v1-mock-run.md', 'README.md'] | missing: []
required text markers: 34/34 present | missing: []
OVERALL: PASS   (22/22 checks)
```

```text
$ .venv\Scripts\python.exe -X utf8 ...\swarm_c\validate_runtime.py docs\reports\v1-mock-run.html
RUNTIME VALIDATION (system Edge headless via Patchright)
edge: C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe
checks: 128/128 passed
requests: 6 total, 0 external; all file:///.../docs/reports/v1-mock-run.html
desktop scenes (Play -> beats -> done -> Reset):
  scene-pipeline: beats=16 done≈4.9s state=done
  scene-fanout:   beats=6  done≈1.8s state=done
  scene-budget:   beats=7  done≈2.1s state=done
  scene-resume:   beats=10 done≈3.4s state=done
  scene-keys:     beats=6  done≈1.8s state=done
  scene-scatter:  beats=2  done≈3.4s state=done
  scene-explorer: beats=3  done≈1.3s state=done
failures: []
OVERALL: PASS
```

Key runtime details from `validation_runtime.txt` / `validation_runtime.json`: scatter at 0′/40′/41′/78′/95′ gives 0/2/3/7/10 visible events; filter counts Goals 4 of 4, Cards 2 of 2 (0 dots), Collision pair 2 of 2, goals filter at 7′/8′ gives 0/1; slider keyboard ArrowRight=1′, Shift+ArrowRight=6′, End=95′, Home=0′; explorer counts Players 14, Events 10 (search `3011955239` → 2 `is-collision` rows at seq 493/11388), Standings 12, Team xG 3 (search `15.043` → 1 row), Player xG 6, Checkpoints 8 (filter player → 2), Plan 5; inspector keyboard Home/End/ArrowLeft wrap and reload persistence to layer 06; theme, font scale (1.00→1.10→1.00) and motion toggles persist; motion-off/reduced-motion Play gives final counters `2,040`/`180` and scatter minute 95′ immediately while status beats step; no-JS shows static final state (14 player rows, 6 dots, 10 marks, 7 layer panels, controls hidden); print emulation hides controls/topbar/tokens/cursor/slider and shows all final figures and 7 layer panels, PDF export succeeds (≈742 KB); overflow=0 at 1280×900 and 390×844 (including after mobile scatter play and every explorer dataset).

```text
$ python -X utf8 ...\swarm_c\validate_links.py
MD report: all relative links resolve
docs/reports/README.md: all relative links resolve; links v1-mock-run.html + v1-mock-run.md
README.md: all relative links resolve; links docs/reports/v1-mock-run.html + .md
OVERALL: PASS
```

```text
$ python -X utf8 ...\swarm_c\check_baseline.py
baseline files + clean inputs re-hashed: 134
changed: []
missing: []
added (excluding deliverables): []
OVERALL: PASS
```

**Artifact sizes and SHA-256 at handoff** (also written to `swarm_c/validation_summary.json` and `swarm_c/SHA256SUMS.txt`):

- `docs/reports/v1-mock-run.html` — 192,519 bytes; SHA-256 `f9415f9d613c2230df0c997dd93695179bfd9d8040f7b40b7b3308e3ad44a0c2`.
- `docs/reports/v1-mock-run.md` — size and SHA-256 recorded in `validation_summary.json` and `SHA256SUMS.txt` beside the build scripts (a file cannot contain its own final hash). A source copy is at `swarm_c/v1-mock-run.md`.

## Deviations and open items

- **Live browser binary test pending.** No live fetch, robots re-check, pacing or gate/403/429 handling was run here; this report covers only the offline mock against the Phase 1.0 captures. The next step is the headed Edge/Patchright live adapter against a real match page, then a live xG sweep under the 15/stage budget.
- **xG is synthetic.** All 60 feed responses, 2,106 season rows and the Arsenal 16.22 / 15.043 / 10.401 values are deterministic mocked payloads shaped like the feed contract; do not cite them as observed team/player xG.
- **Fixed December timezone offsets.** EPL +0 h, LaLiga/Bundesliga/Serie A +1 h applied to naive `startTime`; a production discovery refresh must carry an explicit zone offset.
- **Capture coverage limits.** No straight red or extra time in the four captured matches (synthetic checks only: straight red at 30′, 105′ and 120′ caps); two EPL substitutes enter at 90′ → 0 regulation minutes with `appeared=true`; `throwInAccuracy` skipped as corrupt; standings snapshot date fixed to 2026-12-22 and Overall scope only.
- **Sweep is intentionally xG-only.** Detailed per-90 tables, positional/situational splits and non-xG core season tabs are dropped (155 calls/stage). The 180-call figure is a 12-stage extrapolation from 4 stages mocked; it is not 12 live stages executed.
- **Report samples only.** The HTML embeds 58 sample rows across seven tables (Players 14, Events 10, Standings 12, Team xG 3, Player xG 6, Checkpoints 8, Plan 5); the scatter reuses the 10 event samples. It does not embed the full 6,007 events, the 262 KB trace or raw HTML; it links to this MD for the full narrative.
- **Browser validation scope.** Headless system Edge via Patchright only; the PDF preview is generated by print emulation, not visually diffed page by page; print/screen fidelity was checked through computed styles plus exported PDF existence/size.

## Risks and mitigations

| Risk | Mitigation |
|---|---|
| Live WhoScored DOM/JSON changes break the single-document path | Strict Pydantic validation before write; parser rejects rather than writing partial rows; run the live adapter test and keep the raw gzip as the replayable fallback |
| Robots, gate, 403/429 or IP block during live sweep | Single paced worker, local-only defaults, no retries on gate/403/429, checkpoints per unit so a run can pause without re-fetching; live policy test still pending |
| Naive kickoff time causes wrong `next_check_at` on a real schedule | Mock uses documented fixed December offsets; production discovery must emit an explicit UTC offset and be reviewed before scheduling |
| `source_event_id` overflow or collisions drop events | BIGINT column + `(match_id, source_event_id, source_event_seq)` PK; collision pair verified in DuckDB and HTML |
| xG named states or sweep dates overwrite each other | 8-part checkpoint PK; `filter_key` + `snapshot_date` in season PKs; three-state Arsenal row isolation checked |
| Crash mid-parse leads to duplicate fetches or partial rows | Raw gzip sealed before parse; checkpoint stays `fetched`; resume re-reads raw (1 read, 0 extra fetch); rows committed only on successful parse |
| Report bloats or leaks raw HTML / network dependency | Sample rows only, 192,519 B (<300 KB), zero external refs/`http(s)` text, offline `file://` validation; raw HTML is not embedded |
| Motion harms accessibility or hides content without JS | `prefers-reduced-motion` + Motion toggle jump to final; no-JS/print final states verified; keyboard-operable tabs, slider and buttons; focus-visible styles |

## Reviewer checklist

- [ ] `scripts/mock_phase1.py` run is reproducible with `--root` and `--probe-dir`; `trace.json`/`summary.md` regenerate the quoted counts and `live_network_requests=0`.
- [ ] `player_match_stats` has 35 additive count columns + `possession_count` + 4 ratio columns; no raw rate maps or `throwInAccuracy`.
- [ ] `match_events` PK is `(whoscored_match_id, source_event_id, source_event_seq)`; both EPL `3011955239` rows (seq 493, 11388) survive; 154 incident duplicates dropped; BIGINT `source_event_id` (max 3,011,970,427).
- [ ] Minutes formula caps 90/105/120 by `maxPeriod`, handles starters/substitutions/red cards/unused bench; 11 synthetic checks pass; two EPL 90′ substitutes are documented as 0′ but `appeared=true`.
- [ ] Standings are parsed from `standings-<stage>-grid` (Overall) for all 4 stages: 20/20/18/20 = 78 rows dated 2026-12-22.
- [ ] Checkpoint 8-part key and lifecycle (`pending → fetched → done`); crash target finishes `done` with 1 raw read, 0 extra fetch, final `{done: 60}`.
- [ ] Season-stat PKs include `filter_key` + `snapshot_date`; Arsenal Overall keeps 3 distinct synthetic xG values (16.22 / 15.043 / 10.401).
- [ ] Budget arithmetic is exact: 170×12 = 2,040; 15×12 = 180; saved 1,860; 91.18% fewer; 11.33× fewer; 138 Detailed calls/stage removed.
- [ ] `docs/reports/v1-mock-run.html` is self-contained/offline, validated statically and in system Edge headless, and links to this report; both README/index links resolve.
- [ ] Only `docs/reports/v1-mock-run.html` and `docs/reports/v1-mock-run.md` were written in the repo; baseline manifest confirms production code/data untouched.
- [ ] Open items are explicitly accepted: live browser test pending, xG synthetic, fixed timezone offsets, Overall-only standings, no straight red/extra time in captures.

## References

- Mock script: [`scripts/mock_phase1.py`](https://github.com/Vr3n/dataderby/blob/c4c175d/scripts/mock_phase1.py)
- Visual report: [`docs/reports/v1-mock-run.html`](v1-mock-run.html)
- Clean inputs (read-only): `C:\Users\Viren\AppData\Local\Temp\opencode\mock_run\trace.json`, `...\mock_run\summary.md`, `...\mock_motion_spec.md`
- Report template and rules: [`docs/reports/TEMPLATE.md`](TEMPLATE.md), [`AGENTS.md`](../../AGENTS.md)
- Indexes: [`docs/reports/README.md`](README.md), [`README.md`](../../README.md)
- Related design/evidence: [`v1-scraping-atlas.html`](v1-scraping-atlas.html), [`v1-scraping-endpoint-matrix.md`](v1-scraping-endpoint-matrix.md), [`v1-phase0-hardening-field-guide.html`](v1-phase0-hardening-field-guide.html), [`v1-phase1.0-probe.md`](v1-phase1.0-probe.md), [`v1-napkin-math.md`](v1-napkin-math.md), [`v1-local-architecture.md`](v1-local-architecture.md)
- Build/validation scripts and outputs (temp, not committed): `C:\Users\Viren\AppData\Local\Temp\opencode\mock_report_build_clean\swarm_c\` — `verify_counts.py`, `validate_static.py`, `validate_runtime.py`, `validate_links.py`, `check_baseline.py`, `validation_*.txt/.json`, `counts_evidence.txt`, `print_preview.pdf`, `desktop_*.png`, `mobile_*.png`, `nojs_top.png`.
