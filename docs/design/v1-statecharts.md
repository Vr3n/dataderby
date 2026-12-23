# V1 lifecycle statecharts

**Status:** implemented on `feat/v1-production`
**Date:** 2026-12-23
**Code:** `src/dataderby/statecharts.py`, `src/dataderby/identity.py`, `src/dataderby/metrics.py`
**Eval:** `scripts/eval_v1.py`, `tests/test_v1_production.py`

## Why explicit statecharts exist

The worker owns several lifecycles: match jobs, identity mappings, and run
evaluation. Each lifecycle has a small set of legal states. This document names
those states, the triggers that move between them, and the invariants that must
hold after every transition.

Implicit states are tracked separately. They are real operational conditions
that do not have their own SQL status value, such as a pending job scheduled
for the future or a fetched job waiting for a parse retry. The run observer
infers them from timestamps and counters after every run.

## 1. Match job lifecycle (explicit)

```mermaid
stateDiagram-v2
    [*] --> pending: enqueue
    pending --> in_progress: claim due job
    in_progress --> fetched: raw Bronze landed
    in_progress --> pending: retryable fetch error / extra time / stale lease
    in_progress --> failed: terminal fetch error / match timeout
    fetched --> parsed: DuckDB upsert committed
    fetched --> fetched: parse retry scheduled
    fetched --> failed: parse attempts exhausted
    failed --> pending: operator requeue
    parsed --> [*]
    failed --> [*]
```

### Declared transitions

| From | To | Trigger | Code owner |
|---|---|---|---|
| none | `pending` | `enqueue` | `OpsStore.enqueue` |
| `pending` | `in_progress` | claim due job | `OpsStore.claim_next_due` |
| `in_progress` | `fetched` | raw landed and hashed | `OpsStore.mark_fetched` |
| `in_progress` | `pending` | retryable fetch error, extra-time deferral, stale lease | `mark_retry`, `reschedule_extra_time`, `reset_stale_leases` |
| `in_progress` | `failed` | terminal fetch error or timeout | `mark_failed`, `mark_match_timeout` |
| `fetched` | `parsed` | DuckDB commit finished | `mark_parsed` |
| `fetched` | `fetched` | parse retry scheduled | `retry_parse` |
| `fetched` | `failed` | parse attempts exhausted | `fail_parse` |
| `failed` | `pending` | operator requeue | `requeue`, `requeue_all_failed` |

### Invariants

- A `parsed` job has a verified raw path, raw SHA-256, and a committed DuckDB
  fact slice.
- A `fetched` job has raw evidence on disk; a restart may parse from that raw
  evidence without another network call.
- An `in_progress` job has a fresh lease or is eligible for stale-lease recovery.
- Every state transition writes one `scrape_job_events` row in the same SQLite
  transaction as the job update.
- The observer maps each persisted event (status pair plus error code) to a
  declared trigger and fails the check when the edge or trigger is undeclared.
- Every declared transition has a producer in `OpsStore`; `mark_failed`
  deliberately rejects `pending`, so no dead `pending -> failed` edge is
  declared.

## 2. Implicit match-job substates (detected after runs)

The explicit status column deliberately stays small. These hidden substates are
derived from timestamps and counters by `detect_implicit_match_job_states`.

| Explicit status | Implicit substate | Detection rule | Operator meaning |
|---|---|---|---|
| `pending` | `pending_scheduled_future` | `next_check_at > now` | Waiting for post-match/backoff time |
| `pending` | `pending_due` | no future `next_check_at` | Ready to claim |
| `in_progress` | `in_progress_stale_lease` | `started_at + stale_lease_minutes < now` | Worker probably died; recover |
| `in_progress` | `in_progress_active_lease` | lease fresh or no start time | Worker is working |
| `fetched` | `fetched_parse_retry_scheduled` | `parse_attempts > 0` and `next_check_at` set | Raw safe; parser will retry |
| `fetched` | `fetched_ready_to_parse` | no retry schedule | Ready for local parse |
| `parsed` | `parsed_complete` | status `parsed` | Terminal success |
| `failed` | `failed_match_timeout` | `last_error = match_timeout` | Match stayed unfinished past checks |
| `failed` | `failed_after_parse_attempts` | `parse_attempts > 0` | Parser failed after raw existed |
| `failed` | `failed_after_fetch_attempts` | `fetch_attempts > 0` | Fetch failed after retries |
| `failed` | `failed_without_attempts` | no attempts recorded | Terminal failure before fetch |

The eval run exercised 11 jobs and detected 10 of the 11 categories:

- `parsed_complete: 1`
- `pending_scheduled_future: 2`
- `pending_due: 1`
- `in_progress_active_lease: 1`
- `in_progress_stale_lease: 1`
- `fetched_ready_to_parse: 1`
- `fetched_parse_retry_scheduled: 1`
- `failed_after_fetch_attempts: 1`
- `failed_after_parse_attempts: 1`
- `failed_match_timeout: 1`

`failed_without_attempts` is a defensive classification for legacy or manually
edited rows with no attempts recorded; no current `OpsStore` method can produce
it, so it is pinned by a direct unit test instead of a fabricated database row.
Evidence strings report the actual fields read (for example `parsed_at=None` or
the real `next_check_at`), never an unchecked claim.

Each worker run persists `implicit_substate_counts` in its metrics artifact, so
comparing successive artifacts reveals how jobs moved through hidden phases
across runs.

Observed transitions in the eval were: `none->pending 11`, `pending->in_progress 9`,
`in_progress->fetched 4`, `in_progress->pending 1`, `in_progress->failed 2`,
`fetched->parsed 1`, `fetched->fetched 1`, `fetched->failed 1` (30 events total).
Unexpected transitions: **0**.

## 3. Identity resolution lifecycle

```mermaid
stateDiagram-v2
    [*] --> resolved: first mapping for source player key
    resolved --> needs_review: another team key appears for same source player id
    [*] --> needs_review: new team key for an already-seen source player id
    resolved --> resolved: repeat lookup (idempotent)
    needs_review --> needs_review: repeat lookup or more team keys (idempotent)
    note right of needs_review: All mappings in the duplicate group are flagged; operator confirmation is future work
```

### Invariants

- `team_source_key` is keyed by `(source_system, source_team_id)`.
- `player_source_key` is keyed by `(source_system, source_player_id, source_team_id)`.
- A source team or player key always resolves to the same internal `dataderby_*`
  id on repeat calls.
- The same provider player id on two different provider teams creates two
  internal ids; review is a property of the source player-id group, so every
  mapping in that duplicate group is flagged `needs_review` (the first call
  returned `resolved` before the conflict existed, and repeat lookups return
  the updated group status).
- Canonical names enrich in place: a placeholder created without a display name
  is replaced when a later row supplies the real name.
- Fact rows retain provider ids plus `source_system` and internal ids, and
  identity writes commit in the same DuckDB transaction as the fact upsert. A
  failed fact write rolls back new identities too.
- The provider player id alone is never used as a cross-team person key.

## 4. Run evaluation lifecycle

Every worker run produces three artifacts through one evaluation path:

1. **Explicit transitions** from `scrape_job_events` are checked against the
   declared edge/trigger table.
2. **Implicit substates** are derived from current jobs and run time.
3. **Essential metrics** are collected from SQLite and DuckDB into one
   `EssentialRunMetrics` contract and persisted as JSON at
   `data/runs/<run_id>.json`.

`run_due` persists that artifact in a `finally` block, including idle runs and
runs where work raised, so every unlocked worker execution has a checkable
record. `dataderby process` prints the artifact path. `dataderby metrics --json`
exposes the same contract for ad-hoc checks (`run_id: null`).

The contract carries a `run_id` and 22 fields total: schema version, run id,
generated time, job totals and explicit-state counts, event/retry/parse totals,
observed and unexpected transition counts, implicit-substate counts, identity
coverage and review mappings, duplicate player-id groups, and fact row counts
for matches, standings, team season, player season and player Summary.

Retry and parse totals are derived from the append-only event history, not from
mutable counters that extra-time deferral, timeout rollback or requeue reset.

`scripts/eval_v1.py` runs the deterministic eval suite (11 checks) and writes
`eval_report.json` with `all_passed`, check details, metrics and the implicit
statechart report. A separate eval scenario runs `run_due` in an isolated data
directory and verifies the per-run metrics artifact.
