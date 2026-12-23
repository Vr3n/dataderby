# Data Derby — WhoScored V1 (local only)

Local-only rewrite of the WhoScored football data pipeline. The approved
architecture is [`plans/WhoScored V1 Architecture Specification.html`](plans/WhoScored%20V1%20Architecture%20Specification.html),
applied as **Architecture A**: one worker, local Bronze files, SQLite WAL for
operational state, DuckDB for analytics.

> **Review status (2026-12-23):** **V1 production core is implemented on
> `feat/v1-production` (PR #15) and awaiting review** (94 tests at the core
> branch; see
> [`docs/reports/v1-production-implementation.md`](docs/reports/v1-production-implementation.md)).
> Its child branch `feat/v1-live-adapter` adds the live Patchright match/standings
> parsers, gzipped raw HTML Bronze landing, `dataderby process --live`, and
> provider-priority declaration (142 tests green; 15/15 eval checks; see
> [`docs/reports/v1-live-adapter.md`](docs/reports/v1-live-adapter.md) and
> [`docs/design/provider-priority.md`](docs/design/provider-priority.md)).
> Its child branch `feat/v1-live-data` adds rich match-centre tables
> (`match_details`, `match_events`, `player_match_centre_stats`) and the typed
> `whoscored_match.py` parser (see
> [`docs/reports/v1-live-match-data.md`](docs/reports/v1-live-match-data.md)).
> `feat/v1-season-capture` adds fixture discovery, standings capture and
> season-feed Bronze checkpoints (142 tests green; 15/15 eval checks; see
> [`docs/reports/v1-season-capture.md`](docs/reports/v1-season-capture.md)).
> The live December 2026 run parsed **73/73** Premier League + La Liga matches
> (3,089 player rows, 115,100 events, 80 Bronze gzip files), captured both
> standings tables and 5/6 season feeds, and recorded reliability gaps in
> [`docs/reports/v1-live-december-run.md`](docs/reports/v1-live-december-run.md).
> It adds multi-source team/player identity keys, explicit and implicit
> lifecycle statecharts ([design](docs/design/v1-statecharts.md),
> [ADR 0002](docs/adr/0002-multisource-identity-and-statecharts.md)), one
> essential metrics contract persisted as `data/runs/<run_id>.json` on every
> worker run (`dataderby process`, `dataderby metrics --json`), and a
> deterministic eval lever (`scripts/eval_v1.py`, 11/11 checks). **Phase 0
> hardening is complete** (77 tests at the time; see
> [`docs/reports/v1-phase0-hardening.md`](docs/reports/v1-phase0-hardening.md)).
> The offline core now enforces strict contracts, failure classification,
> post-commit safety, requeue, UTC/path independence, post-match extra-time
> scheduling, standings decoupling, and a single-writer lock. The live
> Patchright adapter and scheduler remain the Phase 1 gate before real
> ingestion. New to the vocabulary? Start with the
> [`visual primer`](docs/reports/v1-beginner-visual-primer.html); the
> implementation walkthrough is the
> [`Phase 0 hardening field guide`](docs/reports/v1-phase0-hardening-field-guide.html).
> For the scraping endpoint/request design, read
> [`The WhoScored Scraping Atlas`](docs/reports/v1-scraping-atlas.html).
> The offline mock of the revised Phase 1 flow is documented in the
> [`mock-run report`](docs/reports/v1-mock-run.html) and its
> [technical report](docs/reports/v1-mock-run.md).
> Deferred FotMob research is in the [`research report`](docs/reports/v1-fotmob-research.md),
> [`visual atlas`](docs/reports/v1-fotmob-atlas.html), and
> [`integration plan`](docs/reports/v1-fotmob-integration-plan.md); implementation
> remains gated on F0 compliance/legal approval.
> Deferred Sofascore research is in the [`research report`](docs/reports/v1-sofascore-research.md)
> and [`visual atlas`](docs/reports/v1-sofascore-atlas.html); match API payloads remain
> unverified behind the Turnstile captcha gate.
> The live 4-match Premier League V1 simulation is documented in the
> [`live-run report`](docs/reports/v1-live-4match-run.md) and
> [`dashboard`](docs/reports/v1-live-4match-run.html). The follow-up fix review
> is in [`live-fixes viability`](docs/reports/v1-live-fixes-viability.md).
> For the full story, interview preparation and questions to ask, read the
> [`Project Evolution Book`](docs/reports/project-evolution.html).

## What is in the box

| Layer | Store | Responsibility |
|---|---|---|
| Operational state | `data/ops.sqlite3` (SQLite WAL) | `scrape_jobs` (one row per match) and append-only `scrape_job_events` |
| Bronze | `data/bronze/whoscored/match_id=<id>/<utc>.json` | immutable raw payloads written via `.tmp` → `fsync` → `os.replace` |
| Analytics | `data/analytics.duckdb` (DuckDB) | `player_match_stats`, `standings_snapshots`, `v_latest_standings`, team/player season tables, and identity dimensions/bridge tables |

The explicit match-job state machine is `pending → in_progress → fetched → parsed`,
with `pending` retries/defers and terminal `failed`; allowed edges live in
`src/dataderby/statecharts.py`. Timing-based phases (scheduled future, stale
lease, parse retry, timeout) are detected as implicit substates after runs
rather than stored as new SQL statuses. The crash-safe rule is:
**commit the idempotent DuckDB upsert before marking SQLite `parsed`**. A
restart that sees `fetched` re-parses the verified raw file instead of
re-fetching the source.

Inspect the essential run metrics contract (22 fields: jobs by state,
transitions, unexpected edges, implicit substates, identity coverage, fact row
counts). Every `dataderby process` run also writes
`data/runs/<run_id>.json`:

```powershell
uv run dataderby --data-dir .\data metrics --json
uv run python scripts/eval_v1.py --out C:\Users\Viren\AppData\Local\Temp\opencode\v1_eval
```

## Quick start

```powershell
uv sync
uv run dataderby init
uv run dataderby enqueue --match-id 142 --kickoff-time 2026-12-22T10:00:00Z
# Offline/replay path: put 142.json in a directory and process due jobs.
uv run dataderby process --payload-dir .\inbox
uv run dataderby status --json
```

The canonical payload contract is a JSON object with `whoscored_match_id`,
`players[]` (`whoscored_player_id`, `whoscored_team_id`, `shots`, `xg`, `xa`,
...), and `standings[]` (`whoscored_competition_id`, `whoscored_season_id`,
`snapshot_date`, `whoscored_team_id`, `rank`, `points`, ...). The live
Patchright fetch adapter is the next integration step; the pipeline already
accepts any `Fetcher` with the same result contract.

## Source posture

WhoScored is a session-bound, anti-bot-protected source. Match statistics are
embedded in an HTML page (~1.2 MB `matchCentreData`), not a per-match JSON API.
The distilled source contract is in
[`docs/research/whoscored-source-contract.md`](docs/research/whoscored-source-contract.md)
and the licence/fetch posture is restated in
[`docs/adr/0001-local-only-sqlite-duckdb.md`](docs/adr/0001-local-only-sqlite-duckdb.md):
local and private, raw payloads never committed, no public redistribution.

## Capacity at a glance

The full napkin math is in
[`docs/reports/v1-napkin-math.md`](docs/reports/v1-napkin-math.md), and the
senior data engineering review (including Swarm 4 QA findings and the delivery
roadmap) is in
[`docs/reports/v1-local-review.html`](docs/reports/v1-local-review.html).
Headline numbers for local-only V1:

- Raw match HTML is the dominant disk cost: **≈3.0–3.75 GB/season** raw,
  **≈0.60–0.94 GB/season** gzipped, for 2,500 matches.
- All-in compressed local footprint: **≈0.8–1.4 GB/season**, **≈4–7 GB over
  five seasons** (uncompressed HTML-inclusive: **≈17–21 GB** over five seasons).
- Concurrency 1 clears a 10–25 match weekend burst in **≈1.7–8.3 minutes**
  (10–20 s/match); retries/gate stalls can push a 25-match burst past 10 min.
- Parsed player-grain data is small (~55k–75k rows/season); the spec's 3.75M
  rows/season implies a wider event grain that the ER diagram does not show.

## Layout

```
plans/WhoScored V1 Architecture Specification.html   approved design
src/dataderby/       settings, ops (SQLite), bronze, analytics (DuckDB), pipeline, cli, live parser/fetch
sql/                 001_sqlite_ops.sql, 002_duckdb_analytics.sql
tests/               models, state machine, landing, upserts, crash recovery, CLI, live adapter, structure gates
scripts/             eval_v1.py, benchmark_phase0.py (allowlisted operator entry points only)
docs/reports/        napkin math, implementation reports, visual guides, Project Evolution Book
docs/adr/            local-only architecture, multi-source identity/statecharts
docs/research/       distilled WhoScored source contract
docs/design/         project structure map, hygiene rules, provider priority, statecharts
```

## Quality gates

```powershell
uv run ruff format --check
uv run ruff check
uv run mypy
uv run pytest -q
uv run python scripts/eval_v1.py --out C:\Users\Viren\AppData\Local\Temp\opencode\v1_eval
```

`pytest` includes `tests/test_repository_structure.py`, which enforces the
scripts allowlist, prevents production code importing scripts, rejects orphan
modules and checks local doc links. The same gates run in CI on Ubuntu and
Windows.
