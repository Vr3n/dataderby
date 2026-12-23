# ADR 0002: Multi-source identity keys, explicit statecharts, metrics and evals

**Status:** accepted on `feat/v1-production`; production rollout after review
**Date:** 2026-12-23
**Supersedes:** nothing
**Related:** `docs/adr/0001-local-only-sqlite-duckdb.md`, `docs/design/v1-statecharts.md`, `docs/reports/v1-production-implementation.md`

## Context

V1 currently ingests WhoScored only, so source-prefixed keys such as
`whoscored_player_id` were sufficient for replay. Two facts make that pattern
too weak for the next source:

1. Live WhoScored data returned the same player id on two different teams.
   The player-season primary key therefore needs the team qualifier.
2. FotMob and Sofascore use their own identifiers. A future multi-source
   warehouse needs stable internal ids for cross-source joins while keeping
   provider ids for provenance and idempotent replay.

The pipeline also needs explicit lifecycle contracts, hidden-state visibility,
per-run metrics, and repeatable evals so failures are easy to diagnose.

## Decision

1. **Use both key families.** Source-scoped fact tables keep provider ids and
   `source_system`. Canonical dimensions use `dataderby_team_id` and
   `dataderby_player_id`. Bridge tables map source keys to internal ids.
   Identity resolution runs inside the same DuckDB transaction as the fact
   upsert, so a failed fact write rolls back any new identities.
2. **Team-qualify player source keys.** `player_source_key` and both
   player-season tables use `(source_system, source_player_id, source_team_id)`
   (or the equivalent source columns) in their primary key. A repeated provider
   player id on another team creates a new internal player id and flags the
   whole source-player-id group `needs_review` instead of merging or dropping
   rows. Canonical names enrich placeholders when a later row supplies a real
   name.
3. **Keep explicit statecharts in code and docs.** Match-job states and allowed
   transitions live in `src/dataderby/statecharts.py` and
   `docs/design/v1-statecharts.md`. Each persisted event is checked for both
   its declared status pair and trigger; dead edges are removed rather than
   documented. Hidden substates are inferred by an observer and reported after
   runs.
4. **Emit one essential metrics contract per worker run.** `run_due` writes
   `data/runs/<run_id>.json` in a `finally` block using the shared
   `EssentialRunMetrics` contract; `dataderby process` prints the path and
   `dataderby metrics --json` exposes the same fields ad hoc. Retry and parse
   totals come from append-only events, so rollbacks and requeues do not erase
   history.
5. **Turn evals into a lever.** `scripts/eval_v1.py` runs lifecycle, identity,
   analytics, metrics and worker-artifact scenarios deterministically and writes
   `eval_report.json`; regression tests pin rollback, timestamp readability,
   legacy-schema rejection, canonical enrichment, trigger validation and
   per-run metrics persistence.
6. **Store timestamps as UTC ISO-8601 text.** DuckDB `TIMESTAMPTZ` reads fail in
   the current environment without an extra `pytz` dependency. Text columns keep
   reads portable with no new package. A startup guard rejects pre-V1 DuckDB
   files with an actionable rebuild message before applying partial DDL.

## Rejected alternatives

- **Use only `whoscored_team_id` everywhere.** Simple for V1, but blocks
  cross-source joins and leaks provider names into every future key.
- **Use only an auto-increment internal id in fact tables.** Hides provenance
  and loses source-level idempotency; a replay could not prove which provider
  row it came from.
- **Drop duplicate player ids.** Dishonest: it removes rows and masks a source
  mapping issue instead of surfacing it for review.
- **Treat hidden substates as new SQL statuses.** Expands every status check
  and migration; deriving them in the observer keeps the operational table
  small while making the hidden phases visible.
- **Add `pytz` for timestamp reads.** Avoids an external dependency that the
  project rules require approval for; ISO-8601 text is sufficient for the local
  analytical store.
- **Silently skip pre-V1 DuckDB files or auto-migrate in place.** The old
  standings view and keys differ; an actionable guard protects data while a
  future migration phase can add a tested in-place path.

## Consequences

- Fact tables carry both source keys and non-null internal ids; identity
  resolution runs before fact upserts inside one DuckDB transaction.
- A future provider can be added without rewriting fact PKs or merging provider
  xG models.
- Pre-V1 DuckDB files are rejected at open with a message naming the file and
  the backup/delete/`dataderby init` rebuild path; automatic in-place migration
  is deferred.
- Timestamp columns are readable text without `pytz`; the source-scoped
  `v_latest_standings` view is documented as per-provider rather than canonical
  across providers.
- Every worker run leaves a JSON metrics artifact with a run id; reviewers can
  inspect one statechart document, one eval script, and one metrics contract
  instead of reconstructing behavior from scattered branches.
