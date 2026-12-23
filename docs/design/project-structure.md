# Project structure

Local-only WhoScored V1. One source, one writer, three local stores.

```
dataderby/
  plans/WhoScored V1 Architecture Specification.html   approved design (input)
  main.py                                              project entry point
  pyproject.toml, uv.lock                              uv project (duckdb, patchright, pydantic)
  config/                                              (removed; runtime settings live in Settings)
  sql/
    001_sqlite_ops.sql                                 scrape_jobs + scrape_job_events
    002_duckdb_analytics.sql                           player_match_stats + standings_snapshots
  src/dataderby/
    settings.py                                        paths and retry policy
    timeutil.py                                        UTC formatting/parsing
    models.py                                          Pydantic payload/row contracts
    ops.py                                             SQLite WAL state machine + events
    bronze.py                                          atomic .tmp -> fsync -> os.replace landing
    identity.py                                        source keys -> stable internal team/player ids, review flags
    statecharts.py                                     declared lifecycle edges + implicit-substate observer
    metrics.py                                         EssentialRunMetrics contract + collector
    whoscored_parse.py                                 pure live match HTML + standings DOM parsers
    whoscored_feeds.py                                 pure season-feed URL builders + JSON row parsers
    live_fetch.py                                      Patchright live fetcher, pacing, gate/retry classification
    analytics.py                                       DuckDB idempotent natural-key upserts + identity resolution
    pipeline.py                                        fetch/defer/retry/parse orchestrator
    cli.py, __main__.py                                local operator CLI (`metrics --json` included)
  tests/                                               state machine, landing, upserts, crash recovery, CLI, V1 production core
  docs/
    reports/                                           reports + template + Project Evolution Book
    adr/                                               local-only architecture, multi-source identity/statecharts
    research/                                          distilled WhoScored source contract
    design/                                            this file, v1-statecharts.md, provider-priority.md
    slides/RULES.md                                    deck rules (kept from AGENTS.md)
  scripts/
    benchmark_phase0.py                                repeatable synthetic/production-replay metrics
    eval_v1.py                                         deterministic V1 eval lever -> eval_report.json
  data/                                                git-ignored runtime data
    ops.sqlite3                                        SQLite WAL operational state
    analytics.duckdb                                   DuckDB analytics
    bronze/whoscored/match_id=<id>/<utc>.json          immutable raw JSON payloads
    bronze/whoscored/match_id=<id>/<utc>.html.gz       immutable live raw HTML payloads
    runs/<run_id>.json                                 essential metrics artifact per worker run
```

## Layer contract

1. **SQLite (`ops`)** is the only place a job's lifecycle lives. Every state
   change and its `scrape_job_events` row share one `BEGIN IMMEDIATE`
   transaction. Counters are `fetch_attempts`, `parse_attempts`, and
   `extra_time_checks`.
2. **Bronze** is append-only. A payload is validated strictly, written to a
   temp file, fsynced, and atomically renamed; `raw_path` is a POSIX path
   relative to `data_dir` and `raw_sha256` is stored on the job.
3. **DuckDB** is derived state. Match parsing upserts only
   `player_match_stats`; full-table `StandingsPayload` ingestion is the only
   path that replaces `standings_snapshots`; SQLite advances to `parsed` only
   after the DuckDB commit. Facts carry provider ids plus `source_system` and
   non-null resolved `dataderby_team_id` / `dataderby_player_id`; identity
   resolution and fact writes share one transaction. Team-qualified player
   season PKs preserve duplicate provider player ids across teams. Allowed
   lifecycle edges and triggers live in `statecharts.py`; implicit substates
   are derived after runs, not stored as SQL statuses. Timestamp columns hold
   UTC ISO-8601 text so reads do not need `pytz`; pre-V1 DuckDB files are
   rejected with rebuild instructions.
4. **Crash rule:** `fetched` means raw is verified and parsing may be retried
   without re-fetching; transient parse errors back off up to 3 attempts; a
   post-commit bookkeeping failure leaves the job `fetched` and never marks it
   failed. A stale `in_progress` lease (>10 min) returns to `pending` with a
   logged event.
5. **Post-match only:** initial `next_check_at = kickoff + 90' + 15' HT + 5'
   buffer`; if the page reports not finished, read extra-time minutes and
   reschedule (`extra_time_checks`, cap 3 → `match_timeout`). No live polling.
6. **Single writer and per-run metrics:** `run_due` holds
   `data_dir/.worker.lock`; overlapping process runs exit 5 without touching
   DuckDB. Every unlocked run persists `data/runs/<run_id>.json` with the
   `EssentialRunMetrics` contract; retry/parse totals derive from append-only
   events.

## Databricks/Azure mapping (for future migration)

| Local V1 | Cloud analogue |
|---|---|
| local Bronze files | ADLS / R2 raw zone |
| SQLite `scrape_jobs` | Azure SQL / Postgres job table |
| DuckDB `player_match_stats`, `standings_snapshots` | Delta tables / Synapse |
| single writer lock | lease/fencing token (only if multi-worker) |

Cloud deployment is explicitly out of scope for V1 (see ADR 0001).
