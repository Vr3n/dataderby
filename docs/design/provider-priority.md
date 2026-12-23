# Provider fallback priority (V1+ planning)

**Status:** agreed direction for later multi-source reads; not implemented yet
**Date:** 2026-12-23
**Related:** `docs/adr/0002-multisource-identity-and-statecharts.md`,
`src/dataderby/identity.py` (`PROVIDER_PRIORITY`)

## Rule

When a requested field is missing from a provider, read it from the next
provider in this fixed order:

| Priority | Source system | Role in V1 |
|---:|---|---|
| 1 | `whoscored` | Primary source. Used first whenever it has the field. |
| 2 | `fotmob` | Fallback only where WhoScored has no data. |
| 3 | `sofascore` | Last fallback only where both WhoScored and FotMob have no data. |

```text
field needed
   │
   ▼
whoscored ──has value──► use it
   │ missing
   ▼
fotmob ────has value──► use it
   │ missing
   ▼
sofascore ─has value──► use it
   │ missing
   ▼
null / unavailable
```

## What exists today

- `source_system` namespaces provider rows in facts and bridge tables, so all
  three sources can coexist without overwriting each other.
- `PROVIDER_PRIORITY = (WHOSCORED, FOTMOB, SOFASCORE)` is declared explicitly
  and pinned by a test/eval check.
- There is **no automatic fallback selector yet**. Source rows remain separate
  and no field is silently blended across providers.
- WhoScored is the only live transport wired in `feat/v1-live-adapter`.
  FotMob and Sofascore remain research/legal-gate deferred.

## Rules for the implementation that comes later

1. **Select per field, record the winner.** Each selected value must carry the
   `source_system` that supplied it; never lose which provider answered.
2. **Fallback only on missing, not contradictory.** If WhoScored has a value
   that differs from FotMob, prefer WhoScored and keep both source facts; do
   not average them.
3. **Do not blend models inside one metric.** xG from different providers is
   not one comparable number; a fallback row must show its provider label.
4. **Resolve identity through internal IDs.** Join providers via
   `dataderby_team_id` / `dataderby_player_id`; unresolved matches stay
   separate and `needs_review`, never guessed.
5. **Respect source gates.** FotMob and Sofascore remain gated by their own
   compliance/access decisions; priority does not authorize scraping them.
