# V1 local-only rewrite — one-page summary

**Date:** 2026-12-22 · **Input:** `plans/WhoScored V1 Architecture Specification.html`

## What we applied

Local-only **Architecture A**: one worker, immutable local Bronze files
(`.tmp` → `fsync` → `os.replace`), SQLite WAL operational state
(`scrape_jobs` + append-only `scrape_job_events`), DuckDB analytics
(`player_match_stats`, `standings_snapshots`). The crash rule is DuckDB
idempotent upsert first, then SQLite `parsed`; `fetched` jobs resume parse
without re-fetching. The CLI (`init`, `enqueue`, `status`, `process`) runs the
offline/replay path now; the Patchright live adapter plugs into the `Fetcher`
seam next.

## Napkin math headline

| Question | Answer (measured-history recalculation) |
|---|---|
| Raw source per match | ≈1.2 MB HTML with embedded `matchCentreData`; no match JSON API |
| Raw Bronze per season (2,500 matches) | 3.0–3.75 GB raw; **0.60–0.94 GB gzipped** |
| All-in compressed local footprint | **0.8–1.4 GB/season**, **4–7 GB over 5 seasons** |
| Uncompressed HTML-inclusive | 17–21 GB over 5 seasons (+ backups) |
| Parsed player-grain DuckDB | 55k–75k rows/season → single-digit to tens of MB |
| Spec's 3.75M parsed rows | Implies ~1,500 rows/match (event grain), not shown in ER; if wide, 2.2–3.2 GB/season |
| SQLite ops/events | 17.5k rows / ~4 MB at 6 events/match; 31–37 MB over 5 seasons at 10–12 events/match |
| Weekend burst (10–25 matches, concurrency 1) | 1.7–4.2 min nominal (10 s); 5.4 min at 13 s; 8.3 min at 20 s |
| Monthly runtime (500 loads × 20 s) | 167 min active / 500 min buffered; trivial on local PC |

## Biggest discrepancies found

1. Spec's "under 1.75 GB uncompressed / 0.45 GB compressed" excludes the raw
   HTML fallback; the measured source only provides match data inside ~1.2 MB
   HTML, not a 0.5 MB JSON payload.
2. Spec's 20 s conservative per match is not derived from its 4–8 s + 2–5 s
   ranges (max 13 s); 20 s is a retry/slow-path envelope.
3. 25-match burst has only 100 s headroom at 20 s/match; two 60 s stalls or
   ~20% retry overhead breaches the 10-minute claim (still fine in a 3-hour
   window).
4. SQLite events and DuckDB row width are the growth levers to monitor.

## Reset performed

Removed legacy fixture/Dagster/season-snapshot code, tests, SQL, scripts,
experiments, plans, decks, binaries, and old docs from the tree (git history
`98c37b6`). Archived 23 untracked legacy files + uncommitted patch to
`C:\Users\Viren\AppData\Local\Temp\opencode\dataderby-pre-v1-archive`. Kept
`AGENTS.md`, toolchain files, `docs/reports/TEMPLATE.md`,
`docs/slides/RULES.md`, the new spec, and added the clean local V1 scaffold,
34 tests, source contract, ADR, napkin math, and reports.

## Gates

`ruff format --check`, `ruff check`, `mypy`, `mypy main.py`, `pytest -q` — all
pass (34 tests). CI runs the same gates on Ubuntu and Windows.

## Open item

Wire the live Patchright match-page fetcher and verify one real match end to
end (raw HTML extraction → `MatchPayload` → Bronze → SQLite/DuckDB), then
measure real page/JSON sizes and per-match latency to replace the planning
assumptions in the napkin math.
