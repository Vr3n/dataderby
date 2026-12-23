# Live December 2026 run: Premier League + La Liga reliability review

**Status:** live run complete; one live bug fixed (`live_fetch.py`), one provider gap documented (La Liga team xG)
**Date:** 2026-12-23
**Branch:** `feat/v1-season-capture` (PR #18)
**Data directory:** `data/live-december-2026/` (git-ignored; Bronze, SQLite, DuckDB, run receipts kept locally)

## Goal

Prove the V1 pipeline against the real December 2026 schedule instead of frozen fixtures. The run had to discover every finished Premier League and La Liga match for `2026-12`, fetch and parse all of them once, capture standings and season feeds, and leave enough evidence to judge production reliability honestly. The live run did not just confirm happy paths: it exposed a same-origin feed bug, a provider soft-404 on one feed, a misleading metrics field and real identity-review flags.

## What ran

| Step | Command | Result |
|---|---|---|
| Init isolated stores | `uv run dataderby --data-dir data\live-december-2026 init` | fresh SQLite + DuckDB + Bronze |
| Discover EPL December | `discover-fixtures --url .../stages/25544/fixtures/england-premier-league-2026-2027 --month 2026-12` | **40** finished matches enqueued |
| Discover La Liga December | `discover-fixtures --url .../stages/25662/fixtures/spain-laliga-2026-2027 --month 2026-12` | **33** finished matches enqueued |
| Fetch + parse all matches | `uv run dataderby --data-dir data\live-december-2026 process --live` | **73/73 parsed**, 0 retries, 0 failures |
| Capture standings | `capture-standings` for stage `25544` (EPL, comp 2, season 11141) and `25662` (La Liga, comp 4, season 11213) | **20 + 20 rows**, gzipped Bronze each |
| Capture player Summary + xG | `capture-season --stage-id 25544/25662 --feed-kind player_summary/player_xg` | **4/4 done**: 474 + 402 + 513 + 419 rows |
| Capture team xG | `capture-season --stage-id 25544/25662 --feed-kind team_xg` | **1/2 done** (EPL 20 rows); La Liga failed soft-404 and stayed `pending` |
| Idempotent reruns | `process --live`, `discover-fixtures`, `capture-season --feed-kind player_xg` | processed **0**; enqueued **0**; `resumed_from_bronze=True` with **0** extra fetches |

Run receipts: `data/live-december-2026/runs/run-20261223T152808Z-f66ec085.json` (match run), `run-20261223T155135Z-a7886fb2.json` (post-capture + rerun snapshot).

## Live evidence

### Match pipeline: 73 matches, 0 operational failures

| Measure | Observed |
|---|---|
| Matches discovered / enqueued / parsed | **73 / 73 / 73** (40 EPL + 33 La Liga) |
| Date range | `2026-12-01T20:00:00Z` → `2026-12-21T20:00:00Z`, all 73 in `2026-12` |
| Job transitions | `none→pending` 73, `pending→in_progress` 73, `in_progress→fetched` 73, `fetched→parsed` 73 |
| Unexpected transitions / implicit substates | **0** / `parsed_complete` 73 |
| Fetch/parse attempts per job | fetch **1**, parse_attempts **0** (no parse failure) |
| Bronze match HTML | **73** `.html.gz` files (one per job), + 7 capture artifacts = **80** `.gz` total |
| `match_details` rows | **73**; 0 null venue / referee / attendance; all `status_code=6` (FT) |
| Scoreboard vs parsed score | 0 mismatches (`home_score`/`away_score` agree with `ft_score`) |
| `player_match_stats` / `player_match_centre_stats` | **3,089 / 3,089** (full join on match+player) |
| `match_events` rows | **115,100** (1,355–1,840 per match, mean 1,576.7) |
| Players / teams in identity | **1,080 / 40** after season feeds; all 3,089 match-centre rows mapped to an internal player and team |
| Appearance structure | **1,606** starters (`73 × 22`), **2,273** appeared, **816** unused bench |

### Integrity findings worth knowing

| Finding | Evidence | What it means for production |
|---|---|---|
| Own goals break naive side counting | 233 total score goals = 233 `is_goal` events, but 8 matches mismatch per-side; each mismatch matches the 8 `is_own_goal` events | An own-goal event carries the scorer's `side`; team-goal aggregates must flip `side` when `is_own_goal` is true. A derived rule/view is still open |
| Provider reuses `whoscored_event_id` | 9 `(match, event_id)` groups have 2 rows, all with different `whoscored_event_seq`, minute, side, player and event type (e.g. 1994172 event 3007451153: seq 376 home Pass at 50' vs seq 11224 away OffsideGiven at 31') | Deduplication on `event_id` alone would drop real events. The composite PK `(source_system, whoscored_match_id, whoscored_event_id, whoscored_event_seq)` preserved all 115,100 rows |
| Match-centre stats have no xG/xA | `player_match_stats`: 3,089 rows, `shots` non-null 1,103, `xg` 0, `xa` 0 | The match page does not publish xG per player. Season `player_xg` feeds are the source for xG; consumers must not treat null match xG as zero |
| Identity collisions surface only after season feeds | `player_source_key`: 0 `needs_review` after matches → **16** after season feeds; **8** duplicated `source_player_id` groups (e.g. 113069 Jack Grealish on teams 31 and 167; 369430 Enzo Fernández on 15 and 167; 416208 Tim Iroegbunam on 31 and 214) | The resolver refused to silently merge conflicting `(player_id, team)` pairs and flagged them; the review CLI is still open work |

### Capture and checkpoints

| Capture | Rows | Checkpoint | Bronze |
|---|---:|---|---|
| EPL standings `stage 25544` | 20 | n/a (snapshot table upsert) | `bronze/whoscored/standings/stage_id=25544/...html.gz` |
| La Liga standings `stage 25662` | 20 | n/a | `bronze/whoscored/standings/stage_id=25662/...html.gz` |
| EPL `team_xg` | 20 | `done` | `.json.gz` (9,083 raw bytes) |
| EPL `player_summary` | 474 | `done` | `.json.gz` (374,880 raw bytes) |
| EPL `player_xg` | 402 | `done` | `.json.gz` (295,007 raw bytes) |
| La Liga `player_summary` | 513 | `done` | `.json.gz` (397,261 raw bytes) |
| La Liga `player_xg` | 419 | `done` | `.json.gz` (299,867 raw bytes) |
| La Liga `team_xg` | **0** | **`pending`** (no `raw_path`) | none — HTML error page rejected before landing |

Standings snapshot `2026-12-23`: EPL top three Arsenal 37 pts (16 played), Man City 31, Brighton 30; La Liga top three Barcelona 51 (18 played), Real Madrid 43, Atletico Madrid 38. All 40 standings, 821 player-xG and 987 summary rows mapped to internal player/team IDs; 0 unmapped season rows.

## Live bug found and fixed during the run

The first real `capture-season` call failed with a raw Patchright traceback: `Page.evaluate: TypeError: Failed to fetch`. The browser session was still on `about:blank`, so an in-page credentialed `fetch` had no WhoScored origin and failed CORS. Two fixes landed in `src/dataderby/live_fetch.py`:

1. `_ensure_source_origin` navigates to `https://www.whoscored.com/` when the page is not already on the WhoScored origin; it rejects a gated/403 bootstrap page before attempting the feed call.
2. `fetch_feed_bytes` and `capture_page_html` wrap browser/evaluate failures in `RuntimeError` with the original exception text, so the CLI reports `capture-season failed: ...` instead of leaking a traceback.

Two offline tests pin the bootstrap path and gated-bootstrap rejection (`tests/test_live_fetch_capture.py`, 8 tests total in that file). After the fix, five of six feed captures succeeded live.

## Reliability assessment

**Strong enough today:** the match path is reliable at this scale. All 73 matches moved through declared states once, with one fetch each, no retries, no unexpected transitions, complete scoreboard/detail/player/event coverage and 73 replayable Bronze files. Capture did not corrupt data on failure: the La Liga team xG HTML error page was stopped by gate-marker detection with HTTP 200, no Bronze was written, the checkpoint stayed `pending`, and `team_season_stats` stayed at 20 EPL rows instead of accepting fake JSON. Re-running `process --live` processed 0 jobs; re-running discovery enqueued 0; replaying EPL `player_xg` returned cached Bronze with `resumed_from_bronze=True`.

**Not yet production-safe without operator retries and monitoring:**

| Gap | Live evidence | Mitigation |
|---|---|---|
| Soft-404 / gate responses on season feeds | La Liga `team_xg` returned HTTP **200** with an HTML "The page you requested does not exist" page on every retry; EPL `team_xg` also failed once that way before succeeding | Classified as `GateError` by `detect_gate`; add bounded retry with backoff + jitter and surface `pending` checkpoints in a health command |
| Feed capture has no automatic retry loop | Each CLI invocation makes one attempt; failed La Liga team xG leaves 1 pending checkpoint | Scheduler/ops layer should retry `pending`/`fetched` checkpoints and alert after N attempts |
| Metrics field name is misleading | `match_parse_attempts_total: 0` while 73 matches parsed successfully; the counter only counts parse-failure/retry events | Rename to parse-retry events or add explicit `parsed` vs `parse_failed` counts in the receipt |
| Own-goal team attribution is not derived | 8 matches mismatch per-side goal counts unless `is_own_goal` flips the beneficiary | Add a derived team-goals view/rule and a parity test against `ft_score` |
| Event IDs are not unique alone | 9 cross-half event-id collisions in 115,100 rows | Keep composite key; document that downstream joins use `(match_id, event_id, event_seq)` |
| Identity review queue has no UI/CLI | 16 `needs_review` mappings / 8 duplicate source IDs after season feeds | Add `identity-review` command to resolve or split flagged mappings; keep them out of blind joins until then |
| xG is absent from match-centre rows | 0 non-null xG/XA in 3,089 `player_match_stats` rows | Join season xG feeds for xG; treat match xG as unavailable |
| Headless browser is gated | Probe with `headless=True` returned Cloudflare 403 ("Attention Required! / captcha"); headed Edge returned 200 | Keep headed Edge in runtime config; alert on 403/429 and gate markers instead of silently retrying forever |
| Snapshot season coverage is minimal | Captured `Overall` / `all` / default filter only; 1 of 9 team xG states in this run | Document state matrix; schedule the remaining `Home`/`Away` and `incPens`/`against` slices |
| No scheduler or alerting yet | Manual CLI invocations; run receipts exist but nothing pages on `pending`/`failed`/gate errors | Ops layer: run history view, health check, cron/Task Scheduler runbook |

## Gates and test matrix

```text
$ uv run ruff format --check   -> 69 files already formatted
$ uv run ruff check            -> All checks passed!
$ uv run mypy                  -> Success: no issues found in 36 source files
$ uv run pytest -q             -> 142 passed
$ uv run python -X utf8 scripts/eval_v1.py --out C:\Users\Viren\AppData\Local\Temp\opencode\v1_eval
                               -> 15/15 checks, all_passed=True
```

| Test area | Pins | Does not pin |
|---|---|---|
| `tests/test_live_fetch_capture.py` (8) | In-page credentials/header fetch, gate 403, feed flag reset, source-origin bootstrap from `about:blank`, gated bootstrap rejection, error wrapping | Real Cloudflare/session behavior |
| `tests/test_capture.py`, `test_capture_cli.py` | Bronze validation/hash, checkpoint `pending→fetched→done`, Bronze-only resume, CLI exit codes and URL flags | Provider soft-404 frequency |
| `tests/test_fixture_discovery.py` | Hypernova JSON + anchor parsing, month/finished filters, dedupe/sort, enqueue idempotency | New markup variants |
| `scripts/eval_v1.py` | 15 deterministic checks including capture Bronze and checkpoint resume | Live network, real elapsed time, identity review UI |

## Deviations and open items

- La Liga `team_xg` (stage `25662`) could not be captured live: the feed returned a 200 HTML soft-404 page across repeated attempts and probe variants; its checkpoint is `pending` and `team_season_stats` has only EPL rows. This is recorded as a provider/gate gap, not hidden.
- One early `capture-season` attempt exposed the missing same-origin bootstrap; fixed and covered by tests as described above.
- Remaining roadmap: provider fallback selection (`whoscored > fotmob > sofascore`), identity review CLI, operations layer (scheduler, health alerts, run history), rebuild/doctor commands, then review and merge PR stack #15–#18.

## Risks and mitigations

| Risk | Mitigation |
|---|---|
| Provider serves 200 soft-404/gate HTML | `detect_gate` blocks it; add retry/backoff + pending-checkpoint alerting |
| Browser starts on blank page before feed fetch | `_ensure_source_origin` bootstraps WhoScored origin; tested offline |
| Duplicate event IDs from provider | Composite primary key includes `event_seq`; downstream joins must include it |
| Own goals skew team aggregates | Flip beneficiary side when `is_own_goal`; add parity check against `ft_score` |
| Ambiguous player IDs across teams | Identity resolver flags `needs_review` (16 live mappings) instead of merging |
| Headless detection blocks capture | Runtime uses headed Edge; monitor 403/429/gate markers |
| Silent missing feeds | Pending checkpoints + low `team_season_rows` show up in metrics receipt; add alert threshold |

## Reviewer checklist

- [ ] Review `live_fetch.py` source-origin bootstrap and error wrapping changes.
- [ ] Confirm La Liga team xG is tracked as open item, not silently missing.
- [ ] Inspect `data/live-december-2026/` receipts and DuckDB counts on this machine.
- [ ] Decide retry/backoff policy for `GateError` on capture commands.
- [ ] Approve follow-up for own-goal derived view, metrics rename and identity review CLI.
- [ ] Run `uv run pytest -q` and `uv run python scripts/eval_v1.py`.

## References

- Report [`v1-season-capture.md`](v1-season-capture.md), [`v1-live-match-data.md`](v1-live-match-data.md), [`v1-live-adapter.md`](v1-live-adapter.md)
- Code: `src/dataderby/live_fetch.py`, `src/dataderby/capture.py`, `src/dataderby/metrics.py`, `src/dataderby/identity.py`
- Living book: [`project-evolution.html`](project-evolution.html) Act 11
