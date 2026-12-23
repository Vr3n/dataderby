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
    002_duckdb_analytics.sql                           identity, match facts, match details/events/wide stats, standings and season tables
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
    whoscored_match.py                                 rich live match-centre parser: details, events, player stats
    whoscored_feeds.py                                 pure season-feed URL builders + JSON row parsers
    live_fetch.py                                      Patchright live fetcher, pacing, gate/retry classification
    capture.py                                         standings + season-feed capture with Bronze checkpoints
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

## Benchmarked against established project layouts

The repository borrows from standard Python packaging, data-science project
templates and comparable football-data codebases. The goal is one obvious home
for every kind of code, not a pile of demo scripts.

| Reference | Practice adopted here | Where it lives in this repo |
|---|---|---|
| [PyPA src layout](https://packaging.python.org/en/latest/discussions/src-layout-vs-flat-layout/) and [Python Packaging guide](https://packaging.python.org/tutorials/packaging-projects/) | Importable code stays under `src/<package>/`; tests stay outside it; console entry points are declared in `pyproject.toml` instead of ad-hoc root scripts | `src/dataderby/`, `tests/`, `main.py`, `pyproject.toml` (`dataderby = "dataderby.cli:main"`) |
| [Python Packaging CLI guide](https://packaging.python.org/en/latest/guides/creating-command-line-tools) | One package CLI with `__main__.py`; helper code is importable modules, not standalone copies | `src/dataderby/cli.py`, `src/dataderby/__main__.py` |
| [Cookiecutter Data Science](https://cookiecutter-data-science.drivendata.org/) | Raw data is immutable and git-ignored; code, docs, reports and data have separate roots; `pyproject.toml` owns tooling configuration | `data/` ignored; `src/`, `docs/`, `docs/reports/`; raw JSON/HTML in Bronze |
| [dbt project structure](https://docs.getdbt.com/best-practices/how-we-structure/1-guide-overview) | Source-facing staging stays separate from reusable logic and marts; only the source layer reads provider payloads; tests sit close to the contract they protect | `whoscored_parse.py` / `whoscored_feeds.py` read source payloads; `identity.py` and `analytics.py` own canonical dimensions/marts; `tests/test_live_adapter.py`, `tests/test_analytics.py` |
| [Dagster project organization](https://dagster.io/docs/guides/build/projects/project-structure/organizing-dagster-projects) | Pure transforms and I/O resources are separate and unit-tested directly; project code lives in `src` and tests mirror it | Pure parsers vs `live_fetch.py` browser resource; `AnalyticsStore`/`OpsStore` tested with temp stores and injected fetchers |
| [soccerdata (similar football scraper)](https://github.com/probberechts/soccerdata) | One module per source concern; cached/offline test fixtures instead of live scraping in tests; docs and CI gates part of the repo | `whoscored_parse.py`, `whoscored_feeds.py`, `live_fetch.py`; synthetic/offline parser tests; CI on Ubuntu + Windows |
| [whoscored-opta-events-scraper](https://github.com/moosterwegel/whoscored-opta-events-scraper) and comparable football pipelines | Separate scraper, pure parser modules, explicit data/cache locations; runtime data is never committed | `live_fetch.py` fetch vs `whoscored_parse.py` parse; `data/` git-ignored |

**Deliberate differences:** this is a small local pipeline, not a dbt/Dagster
deployment. SQL DDL stays in two reviewed files under `sql/` rather than
splitting into staging/intermediate/marts folders before there is enough SQL
to justify it. There are no notebooks or ML models in the repository. Raw
football HTML is not committed; tests use synthetic offline fixtures or
explicit temporary directories.

## Repository hygiene rules (enforced by CI tests)

`tests/test_repository_structure.py` turns these rules into gates:

1. **Production code lives in `src/dataderby/`.** Reusable parsers, contracts,
   SQLite/DuckDB access and orchestration belong there. Root Python is limited
   to `main.py`; `main.py` and `src/dataderby/__main__.py` are thin CLI shims.
2. **`scripts/` is an allowlisted operator surface.** Only `eval_v1.py` and
   `benchmark_phase0.py` are allowed today. Every script must be listed in
   `scripts/README.md`, expose `main()`, and have an `if __name__ == "__main__"`
   guard. A new script requires an explicit allowlist entry in the structure
   test and a README row; if it is reusable, it belongs in `src/dataderby/`
   instead. No `mock_*`, `demo_*`, `mock_phase1.py` or `live_phase1_run.py`
   modules may return to `src/` or `scripts/`.
3. **No library code imports or dynamically loads scripts.** `src/` and
   `tests/` may import `dataderby`, never `scripts`; tests exercise production
   modules directly. This prevents tests from keeping dead demo code alive.
4. **No orphan production modules.** Every `src/dataderby/*.py` module must be
   imported somewhere in `src/`, `tests/`, `scripts/` or `main.py` and must
   appear in this structure map. Dead modules fail CI.
5. **Documentation links stay live.** Local Markdown/HTML links under `docs/`
   are checked by the structure test. When a file is deleted, update local
   links; historical reports may point at an immutable GitHub commit URL.
6. **Raw and generated data stays out of git.** Runtime state lives under the
   git-ignored `data/` directory: SQLite ops, DuckDB analytics, Bronze raw
   payloads and `runs/<run_id>.json` metrics artifacts.

### Before adding a file

| If you have… | Put it in… | Not in… |
|---|---|---|
| Reusable fetch/parse/transform/storage/model code | `src/dataderby/<domain>.py` | `scripts/` or root |
| A new user/operator command | `src/dataderby/cli.py` | a new script |
| An operator-only eval/benchmark lever | `scripts/<name>.py` after the admission gate | `src/` |
| A one-off research/probe capture | `experiments/` (runtime/data ignored) | `scripts/` or `src/` |
| Schema/DDL changes | `sql/NNN_<slug>.sql` | inline Python strings |
| Tests | `tests/test_<module>.py` | inside `src/` |
| Reports/design/decisions | `docs/reports/`, `docs/design/`, `docs/adr/` | root README |

### Removing code

Delete the file, migrate any behavior still needed into `src/dataderby/`, move
or replace tests that imported it, and update local doc links in the same
commit. Update the structure allowlist and `scripts/README.md` when removing a
script. Historical reports keep an immutable commit link when the removed file
is part of their evidence trail.

### Current enforcement tests

| Test | Gate |
|---|---|
| `test_scripts_are_allowlisted_documented_runnable_entrypoints` | Exact `scripts/` allowlist, README documentation, `main()` and entry guard |
| `test_production_and_tests_do_not_import_or_dynamically_load_scripts` | No `scripts` imports or `spec_from_file_location` in `src/`/`tests/` |
| `test_source_modules_are_used_and_documented` | No orphan modules; every source module appears in this map |
| `test_no_demo_or_mock_modules_or_stray_root_python` | No demo/mock modules; root Python limited to `main.py` |
| `test_local_documentation_links_resolve` | Local Markdown/HTML doc links resolve (percent-decoded) |

## Databricks/Azure mapping (for future migration)

| Local V1 | Cloud analogue |
|---|---|
| local Bronze files | ADLS / R2 raw zone |
| SQLite `scrape_jobs` | Azure SQL / Postgres job table |
| DuckDB `player_match_stats`, `standings_snapshots` | Delta tables / Synapse |
| single writer lock | lease/fencing token (only if multi-worker) |

Cloud deployment is explicitly out of scope for V1 (see ADR 0001).
