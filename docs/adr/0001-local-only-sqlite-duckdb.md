# 0001 - Local-only V1: SQLite WAL ops, DuckDB analytics, local Bronze

**Status:** accepted, 2026-12-22
**Decision owner:** project owner
**Supersedes:** pre-reset ADRs (git history `98c37b6`); source posture restated from old ADR 0006/0009

## Context

The approved [`WhoScored V1 Architecture Specification`](../../plans/WhoScored%20V1%20Architecture%20Specification.html)
defines both a local single-PC deployment (Architecture A) and a $0 cloud
deployment (Architecture B). The owner asked for **Local only using SQLite and
DuckDB** and a clean-slate rewrite. Measured history shows the workload is tiny:
2,500 matches/season, ~10–20 s per match at concurrency 1, and low-GB storage
per season. Cloud services, object storage, Dagster, and a multi-writer lakehouse
add operational surface with no throughput benefit.

## Decision

Adopt Architecture A only:

- **SQLite WAL** is the operational system of record for job state:
  `scrape_jobs` (one row per `whoscored_match_id`) plus append-only
  `scrape_job_events`. Every transition and event shares one
  `BEGIN IMMEDIATE` transaction.
- **Local Bronze files** are immutable raw evidence. Write `.tmp`, `fsync`,
  `os.replace`, store `raw_path` + `raw_sha256` on the job. Never overwrite an
  existing raw file.
- **DuckDB** is the analytical store: `player_match_stats` and
  `standings_snapshots` with natural-key `ON CONFLICT DO UPDATE` upserts.
  Commit DuckDB **before** marking SQLite `parsed`; on restart a `fetched` job
  re-parses and re-upserts idempotently.
- **Single worker, concurrency 1**, OS scheduler. No cloud scheduler, R2,
  Cloud Run, GitHub Actions scraping, MotherDuck, Airflow/Dagster, or proxy
  rotation in V1.
- **Entity-level state machine** keyed by match id (not a high-water mark):
  `pending → in_progress → fetched → parsed`, with `pending` retries/extra-time
  reschedules and terminal `failed`. Stale `in_progress` leases (>10 min) reset to
  `pending` with a `stale_lease` event.
- **Post-match only (Phase 1.0 review correction, 2026-12-22):** never scrape
  a match while it is live. The first scrape is scheduled at
  **kickoff + 125 minutes** (90' play + 15' half-time + 20' buffer). If that
  check finds the match not full-time, read the structured status fields from
  `matchCentreData` (`statusCode`, `periodCode`, scores) — never scrape DOM
  clock strings such as `90+4` — and defer `next_check_at` by a fixed
  **10 minutes** up to the Phase 0 cap (`extra_time_checks`, cap 3 → terminal
  `match_timeout`). No live polling loop.
- **Live raw-source evidence:** for live acquisition Bronze stores the raw
  source artifact (HTML) before parsing and SQLite marks `fetched` before
  parsing runs; DuckDB commits the idempotent upsert before SQLite marks
  `parsed`. The mapped payload is not a substitute for raw source evidence.
- **Source posture (restated):** local and private; raw payloads never
  committed; no public redistribution; no bulk historical scrape beyond the
  configured scope; `isOpta` is provenance, not a licence verdict. Re-check
  redistribution terms before publishing derived data.
- **Fetch policy (restated):** one headed Patchright session, 1.2 s pacing
  (spec suggests 2–5 s jitter; keep the conservative floor), bounded attempts,
  `403` terminal, `429` honours `Retry-After` capped at 60 s, gate/HTML 200
  retried, schema drift fails fast. Robots.txt was last checked 2026-10-26
  (disallows `/accounts/`, `/predictions/`, `/users/`; stage pages/feed not
  disallowed) — re-check before a new season.

## Naming note

The spec's SQL listings use bare `match_id`, `player_id`, `team_id`, etc.
Repository rule requires source-derived identifiers to name the source, so the
implementation uses `whoscored_match_id`, `whoscored_player_id`,
`whoscored_team_id`, `whoscored_competition_id`, and `whoscored_season_id`.
The semantics and grains are unchanged.

## Rejected alternatives

- **Architecture B ($0 cloud: R2 + Cloud Run/GitHub Actions + MotherDuck).**
  Extra credentials, network dependencies, and IP-block risk for a workload
  that fits on one local PC. Revisit only if 24/7 availability is required and
  local scheduling cannot be kept alive.
- **Parquet/Silver partitioning in V1.** Unnecessary at ~55k–75k player rows
  and 300 standings snapshots per season. Revisit if a second writer or large
  event-grain data appears.
- **Dagster / dbt / SQLMesh.** Orchestration/transformation frameworks solve
  problems not present at one pipeline and a handful of tables.
- **High-water-mark scheduling.** Skips postponed/out-of-order matches; the
  per-match job table is the V1 requirement.
- **Live polling every 10 minutes with a 24-check deferral cap.** Superseded by
  the owner clarification: only scrape after the match has ended; unfinished
  matches are rescheduled from the displayed extra-time minutes (see above).
- **Per-request proxy rotation.** Breaks browser session stickiness; only
  relevant if scraping expands beyond the local IP.

## Consequences

- Runtime data lives under `data/` (git-ignored): `ops.sqlite3`,
  `analytics.duckdb`, `bronze/`.
- Backup the raw Bronze layer; DuckDB is derived and rebuildable.
- The live Patchright match-page fetcher is the next integration step; the
  pipeline core and CLI are complete and tested through an injected
  `Fetcher`/`DirectoryFetcher`.
- See `docs/reports/v1-napkin-math.md` for capacity budgets and thresholds.
