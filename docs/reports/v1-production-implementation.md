# V1 production core: multi-source identity, explicit statecharts, metrics and evals

**Status:** implemented on `feat/v1-production`; awaiting review
**Date:** 2026-12-23
**Decision:** `docs/adr/0002-multisource-identity-and-statecharts.md`
**Statecharts:** `docs/design/v1-statecharts.md`
**Branch:** `feat/v1-production`
**HTML companion:** [v1-production-implementation.html](v1-production-implementation.html)

## Goal

Make the local V1 core ready for multiple data sources without losing provider
provenance or replay safety. The branch adds internal team/player ids, source
mapping tables, team-qualified player keys, explicit lifecycle statecharts with
trigger validation, implicit-state detection, one essential metrics contract
emitted for every worker run, and deterministic evals for every change.

An independent read-only verifier then probed failure paths and found timestamp
read failures, non-atomic identity writes, an opaque legacy-database error,
stale canonical names, asymmetric duplicate-review flags, a dead statechart
edge, missing per-run metrics emission, and shallow eval assertions. Those
findings were fixed and pinned with new tests before this report was updated.

## What changed

| File | Change | Why |
|---|---|---|
| `sql/002_duckdb_analytics.sql` | Added identity sequences/dimensions/bridge tables; source_system + non-null internal ids on facts; season tables with team-qualified PKs; timestamp columns are ISO-8601 `VARCHAR`; documented source-scoped `v_latest_standings` | Source facts stay idempotent; cross-source joins use internal ids; live duplicate player ids no longer collide; DuckDB reads work without `pytz` |
| `src/dataderby/identity.py` | Added `SourceSystem`, `IdentityReviewStatus`, typed resolution results and `IdentityResolver`; writes join the caller transaction; duplicate player ids flag every mapping in the group; canonical names enrich placeholders | Resolve source keys atomically once; keep row provenance honest; make review status unambiguous |
| `src/dataderby/analytics.py` | Added `transaction()` context manager and legacy-schema guard; match/standings/season upserts resolve identities and write facts in one transaction; empty season slice clears stale rows; datetime literals are UTC text | A failed fact write rolls back identities too; pre-V1 files fail clearly before partial DDL; replacement semantics are explicit |
| `src/dataderby/models.py` | Required `whoscored_team_id` on player-match rows; added typed season-row models | A player row without a team cannot be resolved safely |
| `src/dataderby/statecharts.py` | Declared transition/trigger table, trigger inference and validation, observer, unexpected-edge detector, implicit-substate classifier; removed unreachable `pending -> failed` edge; truthful evidence strings | Lifecycle rules are data, not scattered conditionals; declared triggers match persisted events |
| `src/dataderby/metrics.py` | Added `EssentialRunMetrics` (22 fields, including `run_id`), `ESSENTIAL_RUN_METRIC_KEYS`, `collect_essential_run_metrics`; retry/parse totals derive from append-only events | Every run has one complete checkable contract; rollbacks and requeues cannot erase attempt history |
| `src/dataderby/pipeline.py` | `run_due` persists `data/runs/<run_id>.json` in a `finally` block; `new_run_id` helper | Every unlocked worker run, including idle or failing runs, emits metrics |
| `src/dataderby/settings.py` | Added `run_metrics_dir` and safe `run_metrics_path(run_id)` | One deterministic artifact location per worker run |
| `src/dataderby/cli.py` | `process` passes a run id and prints the metrics artifact path; `metrics --json` exposes the same contract ad hoc | Operators can find metrics without reading logs |
| `scripts/eval_v1.py` | 11-check deterministic eval: lifecycle (11 jobs/30 events/10 implicit categories), identity, review groups, analytics, exact metric contract, isolated `run_due` artifact scenario | Evals are a rerunnable lever and now cover the verifier defects |
| `tests/test_v1_production.py` | Statechart producers/triggers, all 11 implicit branches, canonical enrichment, review groups, cumulative retry metrics, per-run artifact, metrics/CLI | Pins the new contracts and failure paths |
| `tests/test_analytics.py` | Timestamp read round-trip, legacy-schema guard, match/season rollback atomicity, canonical enrichment, empty season slice | Pins the high/medium verifier fixes at store level |
| `docs/design/v1-statecharts.md` | Mermaid charts, invariants, trigger validation, per-run metrics artifact, accurate eval counts | One source of truth for lifecycle behavior |
| `docs/adr/0002-multisource-identity-and-statecharts.md` | Recorded key decisions, rejected alternatives and consequences | Prevents reverting to source-only keys, separate identity commits or hidden metrics |
| `README.md`, `docs/reports/README.md`, `docs/design/project-structure.md`, `docs/reports/project-evolution.html` | Updated status, links, layout, ten-act story with Feynman visuals and an eval dashboard, glossary and 27 interview Q&A cards | Keeps the living book and indexes consistent with the implementation |

## Identity model

**Worked data-flow visual:** [source-system-data-flow.svg](source-system-data-flow.svg)

Source-scoped facts retain provider ids plus `source_system`. Internal
dimensions use stable `dataderby_team_id` and `dataderby_player_id` values, and
bridge tables map providers into those internal ids.

- `team_source_key` primary key: `(source_system, source_team_id)`.
- `player_source_key` primary key:
  `(source_system, source_player_id, source_team_id)`.
- Review is a property of the source player-id group: when a repeated source
  player id appears on another team, the new mapping gets a distinct internal
  id and every mapping in the group is flagged `needs_review`. Repeat lookups
  return the updated group status.
- `player_season_stats` and `player_season_summary` primary keys include
  `whoscored_team_id` plus `source_system`, so duplicate live player ids stay
  as separate rows instead of being dropped.
- Identity creation and fact writes share one DuckDB transaction. A simulated
  fact failure leaves `dim_team`, `dim_player`, both bridge tables and facts
  empty.
- Placeholder names such as `whoscored:team:4` are enriched in place when a
  later standings or season row supplies a real name.

## Explicit and implicit statecharts

The explicit match-job chart has five states: `pending`, `in_progress`,
`fetched`, `parsed`, `failed`. `statecharts.py` declares 12 legal transitions
across 12 triggers (including parallel triggers for `in_progress -> pending`
and `in_progress -> failed`). Every declared edge is produced by an `OpsStore`
method in the statechart test; `mark_failed` rejects `pending`, so that dead
edge is gone. The observer maps each event to a trigger from its status pair and
error code, and reports events whose edge or trigger is undeclared.

The implicit observer detects hidden substates that are not SQL statuses:

- `pending_scheduled_future` vs `pending_due`
- `in_progress_active_lease` vs `in_progress_stale_lease` (exact 10-minute
  boundary stays active until `now > stale_at`)
- `fetched_ready_to_parse` vs `fetched_parse_retry_scheduled`
- `parsed_complete`
- `failed_match_timeout`, `failed_after_parse_attempts`,
  `failed_after_fetch_attempts`, `failed_without_attempts`

The eval run exercised 11 jobs across 10 categories and produced
`unexpected_transition_counts = {}`:

```text
parsed_complete=1, pending_scheduled_future=2, pending_due=1,
in_progress_active_lease=1, in_progress_stale_lease=1,
fetched_ready_to_parse=1, fetched_parse_retry_scheduled=1,
failed_after_fetch_attempts=1, failed_after_parse_attempts=1,
failed_match_timeout=1
```

`failed_without_attempts` is a defensive classification for legacy or manually
edited rows with no attempts; no current `OpsStore` method produces it, so it is
pinned by a direct unit test constructing a `Job`. Each worker metrics artifact
records `implicit_substate_counts`, so successive artifacts expose hidden-phase
movement across runs.

## Metrics contract

`EssentialRunMetrics` has 22 fields: `schema_version`, `run_id`,
`generated_at_iso`, job totals and explicit-state counts, event/retry/parse
totals, observed and unexpected transition counts, implicit-substate counts,
identity counts (internal teams/players, source mappings, mappings needing
review, duplicate player-id groups), and fact row counts for player matches,
standings, team season, player season and player Summary.

- `run_due` writes `data/runs/<run_id>.json` at the end of every unlocked run,
  including idle runs and runs where processing raised.
- `dataderby process` prints `metrics: <path>`.
- `dataderby metrics --json` prints the same contract ad hoc with `run_id: null`.
- `match_retry_attempts_total` counts append-only `in_progress -> pending`
  events; `match_parse_attempts_total` counts append-only `fetched -> fetched`
  and `fetched -> failed` events. Extra-time rollback, timeout rollback and
  requeue therefore do not erase attempt history.
- `scripts/eval_v1.py` asserts the exact key set equals
  `ESSENTIAL_RUN_METRIC_KEYS` and checks every value.

## Evidence

```text
$ uv run ruff format --check
54 files already formatted

$ uv run ruff check
All checks passed!

$ uv run mypy
Success: no issues found in 25 source files

$ uv run pytest -q
94 passed

$ uv run python -X utf8 scripts/eval_v1.py --out C:/Users/Viren/AppData/Local/Temp/opencode/v1_eval
PASS statechart_declared_edges_only
PASS implicit_statechart_detected
PASS declared_statechart_explicit
PASS team_identity_multi_source_and_idempotent
PASS duplicate_source_player_id_flagged_for_review
PASS match_upsert_internal_ids_and_team_qualified_pk
PASS standings_upsert_resolves_internal_team_ids
PASS season_tables_team_qualified_and_internal_ids
PASS identity_internal_ids_are_populated
PASS essential_run_metrics_complete
PASS worker_run_emits_essential_metrics_artifact
all_passed=True report=C:\Users\Viren\AppData\Local\Temp\opencode\v1_eval\eval_report.json
```

Eval metrics snapshot: 11 jobs (failed 3, fetched 2, in_progress 2, parsed 1,
pending 3), 30 events, retry attempts 1, parse attempts 2, unexpected
transitions 0, internal teams 18, internal players 6, review mappings 4 across
2 duplicate groups, facts 2 player-match, 10 standings, 2 team season, 2 player
season and 2 player Summary rows.

The eval report lives at
`C:/Users/Viren/AppData/Local/Temp/opencode/v1_eval/eval_report.json`; the
isolated worker artifact lives at
`C:/Users/Viren/AppData/Local/Temp/opencode/v1_eval/worker_run/runs/eval-worker-run.json`.

## Test and eval matrix

| Check | What it pins | What it does not pin |
|---|---|---|
| `test_match_job_statechart_and_implicit_substates` | Declared edges only; implicit substates for parsed, scheduled, retry, timeout and parse-failure jobs | Real wall-clock scheduling or browser timing |
| `test_all_declared_transitions_are_produced_and_wrong_triggers_are_unexpected` | Every declared transition has an `OpsStore` producer; wrong or missing trigger/error-code combinations are unexpected; `mark_failed` rejects `pending` | Future external producers |
| `test_implicit_substates_cover_all_branches_and_truthful_evidence` | All 11 implicit categories, stale-lease boundary, real evidence strings (`parsed_at=None`, actual `next_check_at`) | Live timing jitter |
| `test_identity_resolver_separates_sources_and_flags_duplicate_player_ids` | Same numeric source id in two sources stays separate; duplicate player id across teams gets distinct internal ids and whole-group `needs_review`; repeat lookup is idempotent | Operator review UI/workflow |
| `test_duplicate_player_group_flags_all_mappings_and_metrics` | Three-team duplicate group flags all 3 mappings and reports 3 review rows / 1 group / 3 internal players | Cross-source player merge policy |
| `test_analytics_upserts_resolve_internal_ids_and_team_qualified_season_keys` | Match/standings/team xG/player xG/Summary upserts write source keys, internal ids and preserve duplicate team-qualified player rows | Real live network fetch or provider schema drift |
| `test_timestamp_columns_are_readable_text_round_trip` | Every timestamp-bearing table can be selected through the DuckDB Python API without `pytz`, and values are UTC ISO text | Time-zone conversion beyond UTC |
| `test_legacy_duckdb_schema_raises_actionable_error_and_creates_no_partial_tables` | Pre-V1 DuckDB file fails with path and `dataderby init` guidance before new DDL runs | Automatic in-place migration |
| `test_identity_writes_roll_back_with_failed_match_and_season_upserts` | Simulated write failure after identity resolution rolls back dimensions, mappings and facts for match and season paths | Real disk-full or process-kill faults |
| `test_canonical_names_are_enriched_after_placeholder_creation` | Team/player placeholder names are replaced by later real names | Deliberate canonical renaming/merge policy |
| `test_empty_season_slice_clears_previously_written_rows` | An explicit empty replacement deletes the stale slice | Partial slice updates |
| `test_retry_metrics_are_cumulative_across_rollbacks_and_requeue` | Retry count survives fetch-attempt rollback and requeue reset | Historical metrics beyond stored events |
| `test_run_due_writes_essential_metrics_artifact_for_every_worker_run` | Worker run and idle run both write exact-contract JSON with `run_id` | Long-running dashboard aggregation |
| `test_metrics_have_essential_keys_and_cli_emits_json` | Exact metrics field set, values and CLI JSON output | Production dashboards |
| `scripts/eval_v1.py` | End-to-end lifecycle, identity, analytics, exact metrics and isolated worker artifact scenarios plus implicit-state report | Live source behavior (covered by separate probe/live runs) |

## Deviations and open items

- **Live browser adapter moved on the child branch.** This branch landed the
  production core; `feat/v1-live-adapter` now moves the live Patchright
  match/standings parsers into `src/dataderby`, lands gzipped raw HTML Bronze
  and wires `dataderby process --live` (see
  [`v1-live-adapter.md`](v1-live-adapter.md)). A live smoke run and rich
  live-only tables remain next.
- **Automatic in-place migration is not built.** Opening a pre-V1 DuckDB file
  fails fast with an actionable `RuntimeError` naming the file and telling the
  operator to back it up, delete it and run `dataderby init`. No new tables are
  created before that check.
- **Operator workflow for `needs_review` mappings is not built.** Group review
  flags and listing/metrics exist; an operator command/UI comes with the
  multi-source import phase.
- **`failed_without_attempts` is defensive.** It covers legacy or manually
  edited rows; current worker methods always record at least one attempt before
  terminal failure except timeout, which has its own category.
- **Implicit substates are observation-only.** They do not change SQL status
  values; the explicit five-state machine stays stable. Per-run artifacts
  preserve substate counts for cross-run comparison.
- **`v_latest_standings` remains source-scoped.** It returns the latest row per
  source system/competition/season/source team; cross-source canonical
  comparisons should join through `dataderby_team_id`. The view comment states
  this explicitly.

## Risks and mitigations

| Risk | Mitigation |
|---|---|
| Identity resolution creates wrong merge across sources | Source ids stay namespaced by `source_system`; duplicate player ids create distinct internal ids and flag the whole group `needs_review`, never merge |
| Identity or fact write fails halfway | Identity resolution and fact writes share one DuckDB transaction; rollback test covers match and season paths |
| DuckDB timestamp reads break on a host without `pytz` | Timestamps are ISO-8601 UTC text; round-trip test selects every timestamp-bearing table |
| Legacy database opens with opaque DDL error | Startup compatibility guard rejects missing `source_system` before new DDL and names recovery steps |
| Unexpected lifecycle edges or triggers appear after future changes | Trigger-aware observer runs in metrics/eval and reports non-empty failures |
| Metrics drift from schema or disappear on real runs | One dataclass plus `ESSENTIAL_RUN_METRIC_KEYS`; `run_due` persists exact-contract JSON in `finally`; eval checks exact key set and artifact |
| Retry/parse history lost after rollback or requeue | Totals derive from append-only `scrape_job_events` |
| Canonical names stay as placeholders | Placeholder detection enriches team/player names when real names arrive |
| Existing local databases surprise operators | Pre-V1 DuckDB files are rejected with explicit backup/delete/init instructions; SQLite legacy guard remains |

## Reviewer checklist

- [ ] Review `sql/002_duckdb_analytics.sql` PKs, non-null internal ids, text
      timestamps and source-scoped view comment.
- [ ] Confirm `source_system` + internal ids on facts are acceptable for V1.
- [ ] Check transaction boundaries in `analytics.py` and `identity.py`.
- [ ] Check statechart edges/triggers against `ops.py` methods.
- [ ] Run `uv run pytest -q` and `uv run python scripts/eval_v1.py`.
- [ ] Inspect `eval_report.json` metrics and implicit substate counts.
- [ ] Confirm the next branch scope: move the live Patchright adapter/parser
      into `src/dataderby` behind this core.

## References

- `docs/adr/0002-multisource-identity-and-statecharts.md`
- `docs/design/v1-statecharts.md`
- `docs/reports/v1-live-fixes-viability.md`
- `scripts/eval_v1.py`
- Independent verifier report:
  `C:/Users/Viren/AppData/Local/Temp/opencode/v1_verifier_report.md`
