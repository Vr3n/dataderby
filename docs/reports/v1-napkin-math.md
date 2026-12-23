# Napkin-math review: WhoScored V1 local-only (SQLite + DuckDB + local Bronze)

**Status:** complete · 2026-12-22
**Scope:** independent recalculation of the storage and runtime claims in
`plans/WhoScored V1 Architecture Specification.html` against measured pre-reset
repository evidence. No runtime data or git-ignored files were read.

> **Evidence note.** Citations below name the pre-reset docs at commit
> `98c37b6` (and the local archive at
> `C:\Users\Viren\AppData\Local\Temp\opencode\dataderby-pre-v1-archive`). Those
> legacy files were removed by the clean-slate reset; read any one with
> `git show 98c37b6:<path>`. The headline numbers are restated in the tables so
> this report stands alone. The distilled source facts live in
> [`docs/research/whoscored-source-contract.md`](../research/whoscored-source-contract.md).

## 0. Executive read

- The spec's **HTML** and **SQLite** numbers are order-of-magnitude plausible, but its headline "under 1.75 GB uncompressed / 0.45 GB compressed" excludes the HTML fallback and rests on a **JSON-per-match source that does not exist in the measured source documentation**.
- The measured source page is **≈1.2 MB of HTML with `matchCentreData` embedded as JS** (`docs/research/whoscored-api.md:316-318`), not a 500 KB JSON document. Keeping raw HTML (the actual source evidence) costs **≈3.0–3.75 GB raw/season**, **≈0.60–0.94 GB gzipped/season**, before any JSON copy.
- The measured repository pipeline is a **per-stage season-snapshot pipeline** (page + 9 feeds per competition stage; 108 feeds in 295 s). The spec's **per-match** model is a different grain and cannot inherit the measured `500 snapshots / 10,000 facts = 5.78 MB` benchmark as if it were per-match storage.
- At concurrency 1, a **10–25 match weekend burst** clears in **≈1.7–8.3 min** at 10–20 s/match (nominal to spec-conservative), fitting a 3-hour Saturday/Sunday window. The **10-minute** claim is true only before retries/gate stalls: 25 × 20 s = 500 s leaves just **100 s** of headroom; two 60 s stall/retry events breach 10 min.
- Biggest capacity risk is **disk/raw evidence**, then **DuckDB footprint if parsed rows are wide**, then **SQLite event churn**. Browser memory hygiene is asserted by the spec but has **no measured RSS evidence in the repo**.

---

## 1. Measured inputs (with exact citations)

### 1.1 Source payloads, sizes, and requests

| Measure | Value | Citation |
|---|---:|---|
| Full match page | ≈1.2 MB HTML; `matchCentreData` embedded as JS object literal; **there is no JSON feed for match stats** | `docs/research/whoscored-api.md:314-318` |
| Stage statistics page HTML (old pipeline) | ≈500 KB | `docs/reports/live-capture.md:113` |
| Stub/history stage page | 180 KB, zero table rows | `docs/reports/all-leagues-history.md:78` |
| Gate / soft-block page | ≈778 bytes (also observed 776-byte HTML shell) | `docs/research/whoscored-api.md:18,62`; `docs/reports/live-capture.md:54` |
| Happy-path feed request | single request ≈0.6 s; 0.5–0.7 s per feed call; 9 calls ≈5 s response time | `docs/research/whoscored-api.md:23,80`; `docs/research/whoscored-cadence.md:26` |
| Gate behavior | trips after "a handful of rapid requests", persists minutes; backoff starts ~2 s, cap 20–60 s | `docs/research/whoscored-api.md:75-76,82` |
| Cache floor | `cache-control: private, max-age=120`; no timestamp / ETag | `docs/research/whoscored-cadence.md:18,24-34` |
| All-league sweep | **108 feed requests** = 12 stages × 9 feeds; **1,095,222 bytes** total; all authenticated/validated | `docs/reports/all-league-capture.md:31,181` |
| Sweep wall time | **295 s total**, **22–33 s per stage**, including **1.2 s pacing** between feeds | `docs/reports/all-league-capture.md:29-35,216` |
| Pacing / retry policy | 1.2 s between feeds; up to 3 attempts; backoff `2**attempt + jitter`; 403 terminal; 429 waits `Retry-After` capped 60 s; gate retried; schema drift immediate | `docs/reports/browser-transport.md:34-46`; `docs/reports/fetch-policy.md:32-45` |
| Fixed browser waits (capture tool) | 400 ms after standings toggle, **6 s on statistics page**; documented as not a synchronization primitive | `docs/reports/live-capture.md:176-177` |
| Stage capture shape | one browser per stage; page read once; 9 feeds 1.2 s apart; browser closed in `finally` | `docs/reports/browser-transport.md:29-32`; `docs/design/browser-feed-transport.md:76-88` |
| Browser requirement | headed Chromium; scheduled run needs desktop session/virtual display | `docs/reports/browser-transport.md:88-90`; `docs/design/runbook.md:35-36` |
| One-page token scope | one page load per competition supplies token for all stages; 12 page loads/day described as trivial; nine feeds + page load ≈15 s per competition, 12 competitions <4 min | `docs/research/whoscored-cadence.md:48-50,100-102,115-118` |
| 12 competitions discovery | 60 measures/team/stage; 9 feeds/stage; 108 feeds total; ~20–36 rows each; ≈17k measures/full snapshot | `docs/research/whoscored-discovery-report.md:13-18,26-28,157-160,373-378` |
| Proposed detailed sweep | 69 req/stage; 828 req/full registry; 1.5–2.0 s + jitter ⇒ ~2 min/stage, ~25 min/full sweep | `plans/detailed-team-stats.md:24-25,32` |
| Proxy volume estimate | ~10 MB per run (stage sweep); proxy rotation caps at 5 rotations | `docs/reports/proxy-rotation.md:38,33` |

### 1.2 Committed live fixture sizes (read-only measurement)

`tests/fixtures/whoscored/epl-2026-2027-25544/manifest.json:1-22` lists the 9 feeds + 3 standings + manifest and hashes, but **no byte-size fields**. Actual bytes measured from the fixture directory (same 13 files / 97 KB reported at `docs/reports/live-capture.md:155`):

| File | Bytes |
|---|---:|
| `summary__overall.json` | 9,810 |
| `summary__home.json` | 9,761 |
| `summary__away.json` | 9,735 |
| `defensive__overall.json` | 9,386 |
| `defensive__home.json` | 9,306 |
| `defensive__away.json` | 9,329 |
| `offensive__overall.json` | 8,795 |
| `offensive__home.json` | 8,748 |
| `offensive__away.json` | 8,752 |
| standings (3 files) | 12,370 |
| manifest.json | 1,400 |
| **Total** | **97,392** |

- **9 feeds alone:** 83,622 bytes = **9,291 bytes/feed average**; this 20-team EPL capture is smaller than the 12-stage sweep average.
- **108-feed sweep average:** 1,095,222 / 108 = **10,141 bytes/feed**; per-stage average ≈**91,269 bytes** of feed JSON.
- **Independent gzip check (in-memory, gzip level 9):** 97,392 → 13,151 bytes = **7.41:1** on the JSON fixture. This supports the spec's 5:1 gzip ratio as conservative for JSON; HTML/JS ratio is unmeasured.
- **Single-feed probes:** `summary/overall` = 9,810 bytes (`docs/reports/browser-transport.md:54`); 2009/10 EPL = 10,462 bytes, 2008/09 empty = 298 bytes (`docs/reports/epl-history-backfill.md:73,75`).

### 1.3 Snapshot / warehouse measurements

| Measure | Value | Citation |
|---|---:|---|
| Live V1 gate warehouse | 11 stages; **258 team facts + 258 standings facts**; 12th stage unscheduled | `docs/reports/v1-gate.md:17-36` |
| EPL history pilot | 28 snapshots, 598 team facts, 598 standings facts; 221 clubs | `docs/reports/epl-history-backfill.md:59,81,87-89` |
| All-leagues history | **135 snapshots**, **3,023 team facts**, **1,800 standings facts**, 348 clubs, 295 mapped stages | `docs/reports/all-leagues-history.md:101,107-108` |
| Registry scale | 295 total stages (283 archived + 12 live) | `docs/reports/all-leagues-history.md:19` |
| Raw backup drill | 364 raw files hash-verified; replay content fingerprint matched | `docs/reports/v1-gate.md:87-95` |
| Id-scheme benchmark scale | 500 observations/snapshots, **10,000 fact rows** (20 rows/snapshot) | `experiments/id-scheme/results/summary.md:3,43-47`; `experiments/id-scheme/SPEC.md:35-40` |
| DuckDB DB bytes, 500 snapshots/10k facts | **5,779,456 B (5.78 MB)** A-derived; **6,041,600 B (6.04 MB)** B-ulid | `experiments/id-scheme/results/summary.md:43`; `summary.json:215-232,447-464` |
| Insert latency, 500 scale | A: p50 **70.6 ms**, p95 **102.688 ms**, total 37,748.8 ms; no-op p50 4.932 ms; latest query 5.813 ms; delta 9.219 ms. B: p50 94.936 ms, p95 182.784 ms, no-op 6.132 ms | `experiments/id-scheme/results/summary.md:37-42` |
| 300 snapshots / 6,000 facts | A: **4,206,592 B**, **14,022 B/snapshot**, **701 B/fact row**, p50 76.08 ms, p95 104.59 ms, 13.1 inserts/s. B: 4,468,736 B, 14,896 B/snap, 745 B/fact, p50 83.33 ms, 101.4 ms p95, 12.0/s | `experiments/id-scheme/results/final.json:2-21,22-41` |
| Rebuild 200 snapshots | A: 15,974.5 ms total (**79.873 ms/snapshot**), 3,420,160 B, 17,100.8 B/snap, 855 B/fact row; B: 17,827.2 ms, 3,682,304 B, 18,411.5 B/snap, 920.6 B/fact | `experiments/id-scheme/results/analysis.json:22-52` |
| Repeated perf (150, 3 reps, 440 publishes) | A: p50 80.931 ms, p95 120.919 ms, no-op p50 5.729 ms. B: p50 88.959 ms, p95 162.239 ms, no-op p50 10.747 ms | `experiments/id-scheme/results/perf.json:2-23` |
| Insert-path overhead | Parameter binding ~**4 ms/value**: 20×62 insert = 2,485 ms parameterised, 27 ms literals, 73 ms COPY. Fix load path first | `experiments/id-scheme/README.md:56-58,73-75` |
| Id-scheme key findings | 24/24 A; 21/24 B; 20/24 B-null; backfill changes 5/5 downstream ids; report pinned to time resolves 20 rows, pinned to id 0 after rebuild | `experiments/id-scheme/README.md:47-75`; `results/backfill.json:2-17` |
| WAL/storage caveat | DuckDB WAL hides recent data; measure file size only **after `CHECKPOINT` and close** | `docs/research/production-patterns-research.md:303-309` |
| Single-writer lock | second writer refused by DuckDB file lock (T09) | `experiments/id-scheme/results/summary.md:19`; `docs/research/production-patterns-research.md:289-296` |
| Fixture sync runtime | `fixtures-sync` reduced from ~9.5 min to **~111.8 s** (5.3×); could reach <1 s via Parquet/sqlite extension | `docs/reports/ingestion-optimization-fixes.md:16,60` |
| Table-less wait avoided | skips 45 s `wait_for_selector` timeout on table-less knockout stages | `docs/reports/ingestion-optimization-fixes.md:20` |

### 1.4 Repository "scale" statements vs measured grain

- `docs/design/architecture-decisions.md:449`: one capture is a few KB; full stage snapshot ≈9 requests; a season at ~40–60 observation windows is "a few megabytes" — **stage-snapshot grain**.
- `docs/research/production-patterns-research.md:22,195,299-302`: calls the workload "1,240-row-per-snapshot" / "nine requests a day" (that 1,240 is a wide team-snapshot cell/row count, not 1,240 match records; the id-scheme benchmark explicitly has **20 fact rows/snapshot**).
- `docs/reports/p4-fetch-raw.md:81-82`: successful sweep writes **13 raw files** = page + 3 standings + 9 feeds; **10 HTTP requests** = 1 page + 9 feeds.
- `docs/design/project-structure.md:95,99-104`: Bronze bundle is page/standings/9 feeds; Silver is in-memory `Candidate` + standings, not persisted; Gold is DuckDB facts. No per-match pipeline exists in these measurements.

---

## 2. The specification's own numbers (and arithmetic checks)

Source: `plans/WhoScored V1 Architecture Specification.html` (§2, lines cited).

| Spec item | Spec value | Citation | Arithmetic check / note |
|---|---:|---|---|
| Season scope | 2,500 matches/season, 7 divisions, ≈250 matches/month over 10 months | `HTML:489` | 3×380 + 2×306 + 750 = **2,502**, rounded to 2,500. Top five = 96 teams checks out (60+36). Not a measured repo scope; old repo covers 11 comps/12 active stages, 295 historical stages. |
| Raw HTML fallback | 2,500 files; **3.75 GB** uncompressed; **0.75 GB** gzipped | `HTML:514-519` | **1.5 MB/match** raw; **300 KB/match** gz = **5:1**. Measured match page ≈1.2 MB ⇒ 3.0 GB raw/season, not 3.75. |
| Raw JSON payloads | 2,500 files; **1.25 GB** raw; **0.25 GB** gz | `HTML:521-526` | **0.5 MB/match**; **0.1 MB/match** gz = 5:1. No measured per-match JSON source; source doc says match stats only in HTML with embedded JS. |
| Parsed rows (DuckDB/Parquet) | **3.75M rows**; **0.45 GB** raw; **0.15 GB** compressed | `HTML:528-533` | **1,500 rows/match**; **120 B/row** raw; **40 B/row** compressed (3:1). Schema ER shows `player_match_stats(match_id, player_id, shots, xg, xa)` only (`HTML:668-674`), which at 22–30 players/match is **55k–75k rows/season**, not 3.75M. |
| Daily standings snapshots | **300 snapshots**; 0.015 GB raw; 0.005 GB compressed | `HTML:535-539` | **50 KB/snapshot** raw; **16.7 KB/snapshot** compressed. 300 snapshots/season ≈ daily over 10 months. Old history has 135 snapshots total across all archived history; old live snapshot ~14 KB in DuckDB benchmark (20 wide team facts). |
| SQLite WAL state + events | **17.5k rows**; **0.004 GB (4 MB)** | `HTML:542-546` | 2,500 jobs + 15,000 events = **7 rows/match** (1 job + 6 events); 4 MB/17.5k = **229 B/row**. Unmeasured in repo; event count is retry/live-defer dependent. |
| Table 1 summary claim | "raw JSON plus parsed analytics fits under **1.75 GB** uncompressed and **0.45 GB** compressed" | `HTML:551` | Sums: 1.25+0.45+0.015+0.004 = **1.719 GB** ✓; 0.25+0.15+0.005+0.004 = **0.409 GB** ✓. **Excludes HTML fallback and SQLite WAL double-count is minor.** Adding raw HTML: 5.47 GB raw / 1.16 GB compressed. |
| Page load model | 4–8 s page load + 2–5 s jitter ⇒ **10 s nominal**, **20 s conservative** | `HTML:557` | Midpoint 6.0+3.5 = **9.5 s ≈10 s** ✓. Max of stated ranges = **13 s**, not 20 s; 20 s requires extra slowdown/retry overhead (~7 s, +54% over max). |
| Weekend burst claim | concurrency 1 clears 10–25 simultaneous whistles **<10 min** | `HTML:565` | 25×20 s = **500 s = 8.33 min** ✓ with **100 s** margin; see §4 for retry sensitivity. |
| Monthly compute | 500 page loads/month × 20 s = **10,000 s (167 min)**; 3× buffer = **30,000 s (500 min)** | `HTML:571` | 500×20=10,000 ✓; ×3=30,000 s=500 min ✓. But 500 "page loads" is a spec assumption; old stage sweep is **108 feeds + 12 pages** for 12 stages in 295 s, not 500 standalone page loads. |
| Browser memory | close/recreate Chromium context every **10–15 matches** | `HTML:751` | No RSS measurement in repo; practice is reasonable, but unverified. |
| Free-tier storage usage | Table 2 shows **1.5 GB** monthly usage/caption "1.5 GB annual storage" | `HTML:791,825` | Ambiguous/internally inconsistent: Table 1 all assets compressed = 0.75+0.25+0.15+0.005+0.004 = **1.159 GB**, raw = **5.469 GB**. If all 500 page loads/mo were 1.2 MB HTML pages, that is 600 MB/mo = **7.2 GB/yr raw**; only 250 match pages is 300 MB/mo. Not critical for local-only, but shows the capacity table is illustrative not derived. |
| One page / sub-requests / anti-bot | ADR-01: one page triggers dozens of sub-requests; parallel workers risk bans | `HTML:857-861` | Matches measured source's fingerprint/Cloudflare gate observations (`whoscored-api.md:43-84`); supports concurrency 1 + jitter as safe default. |

---

## 3. Independent recalculation for **LOCAL-ONLY V1** (SQLite + DuckDB + local Bronze)

### 3.1 Assumptions and formulas

**Fixed scope (spec):**
- `M = 2,500` matches/season; `250` matches/month (10 months); `5` seasons = `12,500` matches.
- `B` = simultaneous full-time whistles = `10–25`.
- Concurrency = `1`, no parallel browser pool.
- Local Bronze = raw files on local disk; gzip optional/available (repo's Bronze vault already uses gzip JSONL, `docs/reports/bronze-unification-p0-p2.md:19,28`).
- DuckDB = local analytical tables; SQLite = `scrape_jobs` + `scrape_job_events`.

**Storage formulas:**
- `per_season = per_match × 2,500`; `per_month = per_match × 250`; `5_seasons = per_season × 5`.
- Gzip: `gzip_size = raw / ratio`; nominal `ratio = 5:1` (spec); conservative `ratio = 4:1` (harder HTML/JS). Measured JSON fixture ratio = **7.41:1**.
- Parsed row cost: spec **120 B/row raw-equivalent**, **40 B/row compressed**; measured wide-fact benchmark **578–855 B/fact row** (500-scale A 5,779,456/10,000 = 578 B; 200 rebuild 3,420,160/4,000 = 855 B) and **701–745 B/fact row** at 300 snapshots.
- SQLite: spec implies **229 B/row** (4 MB / 17.5k rows). Events per match: `events = 6` spec; sensitivity `10–12 events/match` (retries, extra-time reschedules).
- Total local footprint = Bronze raw/gz + DuckDB parsed + standings snapshots + SQLite (WAL checkpointed/closed).

**Time formulas:**
- Nominal per match: `t = 6.0 + 3.5 = 9.5 s ≈ 10 s` (using range midpoints); direct max `t = 8 + 5 = 13 s`; spec conservative `t = 20 s`.
- Throughput = `3,600 / t` matches/hour.
- Burst clearance for `B` simultaneous matches = `B × t` seconds (last completion), assuming all `B` are due at once and one worker starts immediately.
- Monthly active runtime = `loads × t`; buffered = `3 × active`.
- Queue backlog after elapsed `E` seconds ≈ `max(0, B − floor(E / t))` (conservative ignoring partial in-service accounting; for B=25 at t=20 s after 60 s: 25−3=22 remaining including in-service).

### 3.2 Per-match size and time (Local-only V1)

| Item | Nominal | Conservative | Basis / verdict |
|---|---:|---:|---|
| Match page raw HTML | **1.2 MB** (measured estimate) | **1.5 MB** (spec) | Source `whoscored-api.md:316-318`; 1.2 is 20% below spec 1.5 |
| Match page HTML gzipped | **240 KB** (5:1) | **300–375 KB** (4:1 on 1.2–1.5 MB; spec 300 KB on 1.5 MB) | HTML gzip ratio unmeasured; JSON fixture measured 7.4:1 |
| Extracted JSON payload only (`matchCentreData`) | **0.5 MB** (spec only) | **0.5 MB** | **Unverified**: no per-match JSON size measured; source has no JSON endpoint for match data. Must measure actual extracted JSON before planning JSON-only Bronze. |
| Extracted JSON gzipped | 100 KB (5:1) | 125 KB (4:1) | Spec 0.1 MB; source-unverified |
| HTML + extracted JSON together (if keeping both) | **1.7 MB** raw; **340 KB** gz | **2.0 MB** raw; **500 KB** gz | Sum of measured HTML + spec JSON; recommended only if JSON extraction is actually persisted |
| Parsed rows — spec grain | **1,500 rows/match**, **180 KB** raw-equivalent, **60 KB** compressed | same | 120 B/row raw, 40 B/row compressed; 3.75M rows/season |
| Parsed rows — player_match_stats grain | **22–30 rows/match** (2.6–3.6 KB at 120 B/row; 0.9–1.2 KB at 40 B/row) | **22–30 rows/match ≈32–64 MB/season** if rows cost 578–855 B as in wide benchmark | Schema ER has only `(match_id, player_id, shots, xg, xa)`; typical played squad 22–30 per match; wide-benchmark cost is an upper bound because player rows are narrow |
| Per-match time | **9.5–10 s** | **13 s** (max stated range) / **20 s** (spec conservative with retry/slow response) | 10 s = rounded midpoint of 4–8 s + 2–5 s. 13 s = 8+5 max. 20 s is **not** derived from the stated ranges; it is a retry/slow-path envelope. |
| DB write latency added to match path | **0.07–0.10 s p50**; **0.10–0.18 s p95** | **0.18–0.4 s** including literals/COPY/publish transaction | Measured id-scheme `summary.md:37-42`, `final.json:7-8`; parse+publish small vs 10–20 s network. Parameter binding is the trap (2.5 s for 20×62 if done per-value); use literals/COPY/Parquet. |

**Time verdict:** the repo has **no measured match-page scrape latency**. Its measured timings are: 0.5–0.7 s per feed call (`whoscored-cadence.md:26`), ~15 s per competition page+9 feeds (`whoscored-cadence.md:101-102`), 22–33 s per 9-feed stage including 1.2 s pacing (`all-league-capture.md:33`), ~2 min/stage for 69 detailed feeds (`detailed-team-stats.md:25`), and a 6 s fixed wait (`live-capture.md:176`). Treat spec's 4–8 s + 2–5 s as a **planning assumption to validate with a live match-page probe**, not measured history.

### 3.3 Storage per season / 5 seasons / monthly steady state (250 matches/month)

#### A. Raw Bronze size (before any parsed tables)

| Bronze content | Unit/match | Per season (2,500) | Per month (250) | 5 seasons (12,500) |
|---|---:|---:|---:|---:|
| **Raw HTML, measured 1.2 MB** | 1.2 MB raw / 240 KB gz | **3.00 GB raw / 0.600 GB gz** | **300 MB raw / 60 MB gz** | **15.0 GB raw / 3.0 GB gz** |
| **Raw HTML, spec 1.5 MB** | 1.5 MB raw / 300 KB gz | **3.75 GB raw / 0.750 GB gz** | **375 MB raw / 75 MB gz** | **18.75 GB raw / 3.75 GB gz** |
| **Raw HTML conservative gzip** | 1.5 MB raw / 375 KB gz (4:1) | 3.75 GB raw / **0.938 GB gz** | 375 MB / **93.8 MB** | 18.75 GB / **4.69 GB** |
| **Raw JSON only (spec, unverified)** | 0.5 MB raw / 100 KB gz | **1.25 GB raw / 0.250 GB gz** | **125 MB raw / 25 MB gz** | **6.25 GB raw / 1.25 GB gz** |
| **HTML + extracted JSON** | 1.7–2.0 MB raw / 340–400 KB gz | **4.25–5.00 GB raw / 0.85–1.00 GB gz** | **425–500 MB raw / 85–100 MB gz** | **21.25–25.0 GB raw / 4.25–5.0 GB gz** |

**Raw HTML vs JSON-only is the single biggest swing:** HTML-only measured ≈3.0 GB raw/season vs spec JSON 1.25 GB raw/season (2.4×). Keeping both ≈4.25–5.0 GB raw/season. Note the spec's raw HTML 3.75 GB is a **plausible conservative upper bound** for 1.5 MB pages, even though measured estimate is 1.2 MB.

#### B. Parsed analytical tables (DuckDB / Parquet footprint)

| Parsed grain | Rows/season | Uncompressed-equivalent | Compressed | Per month | 5 seasons (raw / comp) | Verdict |
|---|---:|---:|---:|---:|---:|---|
| Spec: 1,500 rows/match, 120/40 B per row | **3.75M** | **0.45 GB** | **0.15 GB** | 45 MB / 15 MB | 2.25 GB / 0.75 GB | Plausible only for **narrow** event/stat rows; no event table in spec ER; no repo measurement at this grain |
| Player-only: 22–30 rows/match, spec row costs | **55k–75k** | **6.6–9.0 MB** | **2.2–3.0 MB** | 0.66–0.90 MB / 0.22–0.30 MB | 33–45 MB / 11–15 MB | Matches the shown `player_match_stats` PK `(match_id, player_id)` |
| Player-only using measured **wide** fact cost 578–855 B/row | 55k–75k | **32–64 MB** | n/a | 3.2–6.4 MB | 160–320 MB | Upper bound; wide benchmark is 60-column team facts, not narrow player stats |
| Sensitivity: 3.75M rows if as wide as measured 60-col facts (578–855 B/row) | 3.75M | **2.17–3.21 GB** | n/a | 217–321 MB | **10.8–16.0 GB** | **Contradicts 0.45 GB by 4.8–7.1×** if rows are wide; shows why row width/grain must be defined before trusting "3.75M rows" |

**DuckDB file measurement caveat:** measured `db_bytes` are after close/checkpoint in the id-scheme benchmark; the repo explicitly warns WAL can make a live file look smaller until `CHECKPOINT`/close (`production-patterns-research.md:303-309`). For local V1, always measure `dataderby.duckdb` (plus WAL) after `CHECKPOINT`, and budget for transient WAL/rebuild copies.

#### C. Standings snapshots, SQLite state/events, and totals

| Component | Spec annual | Recalculated season | Monthly steady state | 5 seasons | Notes |
|---|---:|---|---:|---:|---|
| Standings snapshots | 300 snapshots; 0.015 GB raw / 0.005 GB gz | 15 MB raw / 5 MB gz | ≈1.25 MB raw / 0.42 MB gz | 75 MB / 25 MB | Order-of-magnitude plausible: 14,022 B/snapshot measured for wide team snapshot (`final.json:13`) ×300 = **4.2 MB**, close to spec's 5 MB compressed; uncompressed 50 KB/snap = 3.6× measured 14 KB. |
| SQLite state+events — spec churn (6 events/match; 7 rows/match) | 17.5k rows; **4 MB** | **2,500 jobs + 15,000 events = 17,500 rows; 4.0 MB** at 229 B/row | 1,458 rows; 0.33 MB (linear) | 87.5k rows; 20 MB | Arithmetic checks; unmeasured in repo (no SQLite file-size benchmark). WAL transient can add frames until `wal_checkpoint(TRUNCATE)`. |
| SQLite sensitivity — 10 events + 1 job per match | n/a | 27,500 rows; **6.3 MB** at 229 B/row | 2,292 rows; 0.52 MB | 137.5k rows; 31.4 MB | One live defer/recheck or retry adds 2+ transitions (10 m deferral pattern `HTML:607`). |
| SQLite sensitivity — 12 events + 1 job per match | n/a | 32,500 rows; **7.4 MB** | 2,708 rows; 0.62 MB | 162.5k rows; 37.1 MB | Event churn is the growth lever to watch; rows grow ~linear with retry/recheck activity. |
| **Totals — spec Table 1 (JSON yes, HTML no)** | **1.719 GB raw / 0.409 GB gz** | same | **146 MB raw / 34 MB gz** | **8.60 GB raw / 2.05 GB gz** | The "under 1.75 GB / 0.45 GB" claim only works if HTML is excluded. |
| **Totals — local V1, compressed HTML (1.2–1.5 MB) + compressed parsed** | n/a | **0.759 GB nominal** (0.600 HTML+0.150 parsed+0.005 standings+0.004 SQLite) to **1.406 GB conservative** (0.938+0.450+0.015+0.004) | **63–117 MB** | **3.8–7.0 GB** | Recommended local-only budget if Bronze is gzipped; nominal ≈0.8 GB/season, conservative ≈1.4 GB/season. |
| **Totals — local V1, uncompressed HTML (1.2–1.5 MB) + uncompressed parsed** | n/a | **3.47–4.22 GB** (3.00–3.75 HTML + 0.45 parsed + 0.015 standings + 0.004 SQLite) | 289–352 MB | **17.3–21.1 GB** | What to budget if raw HTML is kept uncompressed; backup copy of raw doubles that footprint. |
| **Totals — local V1, HTML+JSON compressed + parsed compressed** | n/a | **1.01–1.47 GB** | 84–122 MB | **5.0–7.4 GB** | Only if you deliberately keep both HTML and extracted JSON. |

**Storage conclusions for local-only V1:**
1. **Budget raw HTML, not just JSON.** With gzip, local Bronze alone is **0.60–0.94 GB/season**; all-in local footprint (compressed Bronze + DuckDB + SQLite + standings) is **≈0.8–1.4 GB/season**, **≈4–7 GB for 5 seasons**. Uncompressed HTML raises 5-season total to **≈17–21 GB** (plus backups).
2. **The 0.45 GB compressed / 1.75 GB uncompressed claim is not a local-V1 plan of record for the measured source:** it excludes HTML. All raw+parsed assets compressed total **1.16 GB/season** before JSON duplication; raw total **5.47 GB/season**.
3. **Raw JSON 500 KB/match is unsupported by measured source docs.** If local V1 extracts `matchCentreData` JSON and stores only that, measure it first; do not assume it doubles as raw source evidence without retaining the downloaded HTML/checksum.
4. **Parsed DuckDB is small relative to HTML if rows are narrow** (0.15–0.45 GB/season spec vs 0.6–0.94 GB gz HTML), but can dominate the warehouse if 3.75M rows are wide: measured wide fact rows imply 2.2–3.2 GB/season at 578–855 B/row. Decide grain before sizing.

---

## 4. Weekend burst clearance and monthly runtime (concurrency = 1)

### 4.1 Throughput and burst clearance

`t` = service time per match; throughput = 3600 / t matches/hour. Arrival assumed `B = 10–25` simultaneous full-time whistles. Clearance = `B × t` if no retries/stalls.

| Per-match `t` | Throughput | B=10 clearance | B=25 clearance | B=25 backlog after 1 min | after 5 min | after 10 min | Fraction of 3-h afternoon window (B=25) |
---:|---:|---:|---:|---:|---:|---:|---:|
| 6.0 s (theoretical min 4+2) | 600/hr | 60 s = 1.0 min | 150 s = 2.5 min | 15 | 0 | 0 | 1.4% |
| 9.5 s (range midpoint) | 379/hr | 95 s = 1.6 min | 238 s = 4.0 min | 19 | 0 | 0 | 2.2% |
| **10 s nominal (spec)** | **360/hr** | **100 s = 1.7 min** | **250 s = 4.2 min** | **19** | **0** | **0** | **2.3%** |
| 13 s (direct max 8+5) | 277/hr | 130 s = 2.2 min | 325 s = 5.4 min | 21 | 2 | 0 | 3.0% |
| **20 s spec conservative** | **180/hr** | **200 s = 3.3 min** | **500 s = 8.3 min** | **22** | **10** | **0** | **4.6%** |

**Retry/gate sensitivity at t = 20 s (spec conservative):**

| Added overhead scenario | B=10 clearance | B=25 clearance | Under 10 min? |
|---|---:|---:|---|
| None | 3.33 min | 8.33 min | Yes, 100 s margin |
| +1 × 60 s Retry-After / gate wait (one match) | 4.33 min | 9.33 min | Yes, 40 s margin |
| +20% of matches × 30 s retry overhead (=60 s for B=10 / 150 s for B=25) | 4.33 min | 10.83 min | **No** for B=25 |
| +2 × 60 s stalls (=120 s for both) | 5.33 min | 10.33 min | **No** for B=25 |
| +3 × 60 s stalls (=180 s for both) | 6.33 min | 11.33 min | **No** for B=25 |
| +20% of matches × 15 s overhead (=30 s for B=10 / 75 s for B=25) | 3.83 min | 9.58 min | Barely for B=25 |

**Burst conclusions:**
- **Throughput:** 360 matches/hour at nominal 10 s; 277/hour at direct max 13 s; 180/hour at conservative 20 s.
- **Backlog:** peak waiting ≤24 at t=0; at t=20 s, 25-match burst still has 22 remaining after 1 min, 10 after 5 min, clears by 8.33 min. A retry queue that grows by more than ~10% of matches or incurs two 60 s `Retry-After` waits breaks the 10-minute claim.
- **Fits realistic window?** Yes for a normal 3-hour Saturday/Sunday afternoon block: even 10.83 min is **6.0%** of 180 minutes; measured active runtime is tiny. The operational risk is not steady throughput, it is **stalls/sleep/gate**: the spec itself notes laptop sleep loses mutable standings (`HTML:753`), and the gate "persists for minutes" once tripped (`whoscored-api.md:75-76`). Add browser-context recreation every 10–15 matches (`HTML:751`) — its overhead is unmeasured; even 2×10 s extra keeps 25×20 s at 8.7 min, still tight against 10 min.
- **Do not mix grains:** In the old measured pipeline, a "weekend burst" of results is handled indirectly by re-sweeping **stage season snapshots** (one page + 9 feeds per stage). The measured all-league sweep is **12 stages, 108 feeds, 295 s** (≈24.6 s/stage average, 22–33 s range). That is ~5 min for all 12 stages per sweep, **not** 10–25 match page loads. A per-match architecture adds 10–25 page loads on top of (or instead of) stage sweeps; the spec must say which one V1 runs.

### 4.2 Monthly runtime

| Workload model | Per unit | Active/month | 3× buffered/month | Note |
|---|---:|---:|---:|---|
| Spec nominal: 500 page loads × 10 s | 10 s | **5,000 s = 83.3 min** | **15,000 s = 250 min** | 250 matches + 250 light pages at nominal |
| Spec stated: 500 pages × 20 s | 20 s | **10,000 s = 166.7 min** | **30,000 s = 500 min** | Matches `HTML:571` arithmetic |
| Spec direct-max: 500 pages × 13 s | 13 s | **6,500 s = 108.3 min** | **19,500 s = 325 min** | Max stated 4–8 + 2–5 |
| Match pages only: 250 × 10 s | 10 s | **2,500 s = 41.7 min** | 7,500 s = 125 min | Completed matches only |
| Match pages only: 250 × 20 s | 20 s | **5,000 s = 83.3 min** | 15,000 s = 250 min | Conservative |
| Old stage sweep: 295 s per full 12-stage sweep, 1/day | 295 s | **8,850 s = 147.5 min** | 26,550 s = 442.5 min | Measured `all-league-capture.md:33`; 120 HTTP requests/sweep |
| Old stage sweep: 295 s × 3/day (e.g. daily + post-match +2 h/+6 h) | 295 s | **26,550 s = 442.5 min** | 79,650 s = 1,327.5 min (22.1 h) | Provisional schedule is daily + up to 2 post-match sweeps (`runbook.md:12-16`); still 24/7 local PC territory, but **not** under spec's 500-min free-tier line if applied to cloud |
| Fixtures sync: 111.8 s per run | 111.8 s | daily = **55.9 min**; weekly = 8.0 min | — | Measured `ingestion-optimization-fixes.md:16`; separate from stage sweeps |
| Fixtures sync old baseline | 9.5 min/run | daily = 285 min | — | 5.3× slower pre-fix (`ingestion-optimization-fixes.md:16`) |

**Monthly verdict:** local-only V1 has no cloud 500-minute ceiling; its own constraint is the Saturday/Sunday operating window and whether the laptop stays awake. At nominal 10 s/load, 500 loads/month is ~**83 min active / 250 min buffered**; at 20 s it is ~**167 min active / 500 min buffered**. Those are trivial for a personal PC over a month, but if local V1 also runs the old 9-feed stage sweep daily plus 3× post-match sweeps, add **~148–443 min/month** measured, plus fixture sync **~56 min/month** daily. Do not claim the spec's "500 page loads" model covers 9-feed stage sweeps: 30 daily sweeps alone equal **3,240 feed requests/month + 360 page loads**, far more than 500 page loads.

---

## 5. Plausibility verdict: spec numbers vs measured history

| Spec claim | Verdict | Why |
|---|---|---|
| 2,500 matches/season, 7 divisions, 10 months | **Plausible scope assumption, not measured** | Arithmetic 2,502→2,500; repo's measured scope is 12 stages/11 comps and 295 historical stages, not 2,500 match items. |
| Raw HTML 3.75 GB raw / 0.75 GB gz | **Plausible conservative upper bound** | Measured page ≈1.2 MB ⇒ **3.0 GB raw/season**; spec 1.5 MB is 25% above measured. Gzip 5:1 plausible; JSON fixture measured 7.4:1, HTML ratio unmeasured. Recalc **3.0–3.75 GB raw / 0.60–0.94 GB gz**. |
| Raw JSON 1.25 GB / 0.25 GB | **Unsupported / contradicts source docs** | No per-match JSON feed exists; match data is embedded in ≈1.2 MB HTML (`whoscored-api.md:316-318`). Measured JSON feeds are stage-level ~9–10 KB each (9 feeds/stage ≈84–91 KB), different grain. |
| Parsed rows 3.75M rows, 0.45/0.15 GB | **Internally inconsistent / unverified** | 1,500 rows/match does not match `player_match_stats` grain (~22–30 players ⇒ 55k–75k rows/season). 120 B/row is plausible for narrow rows; measured wide fact rows are 578–855 B/row (3.75M such rows would be 2.17–3.21 GB, 5–7× spec). If events, no events table is shown. |
| Standings snapshots 300, 15/5 MB | **Plausible order-of-magnitude, grain ambiguous** | 5 MB compressed ≈300×14–17 KB measured snapshot; raw 15 MB =50 KB/snapshot is 3.6× measured 14 KB; 300/year vs 135 snapshots in all-history warehouse needs unit definition. |
| SQLite 17.5k rows, 4 MB | **Plausible arithmetic, unmeasured** | 7 rows/match (1 job + 6 events) ×2500 =17,500; 229 B/row. Event churn retries/live defer can move this to 27.5k–32.5k rows/season (6.3–7.4 MB) and 31–37 MB over 5 seasons. |
| 10 s nominal / 20 s conservative per match | **Nominal plausible; conservative not derived from stated ranges** | Midpoint 9.5 s≈10; max direct 13 s; 20 s adds 7 s unexplained (retry/slow path). No measured match-page timing in repo; measured stage work is 22–33 s per 9-feed stage. |
| Weekend burst clears under 10 min | **True at 25×20 s=8.33 min, fragile with retries** | 100 s headroom; two 60 s stalls or ~20%×30 s overhead breaches 10 min. Still fits a 3-h window easily (≤6.3% of window even at 10.8 min). |
| 500 pages/month ×20 s =10k s; 3×=30k s=500 min | **Arithmetic correct; workload count mismatch risk** | 500×20×3 checks out. Old stage sweep = 295 s for 108 feeds; daily + 2 post-match sweeps is ~443 min/month excluding match pages/fixture sync. 500 page loads is not equivalent to 9-feed stage sweeps. |
| 1.75 GB uncompressed / 0.45 GB compressed fits one season | **True only if HTML is excluded** | Table 1 sum =1.719 GB/0.409 GB; including HTML all-assets compressed ≈1.16 GB and raw ≈5.47 GB. Local V1 measured-source all-in compressed budget ≈0.8–1.4 GB/season, 5 seasons ≈4–7 GB compressed; raw HTML-inclusive 17–21 GB uncompressed. |
| Table 2 R2 1.5 GB annual/monthly | **Ambiguous** | Cell says 1.5 GB monthly; caption says annual; neither cleanly equals Table 1 (all compressed 1.159 GB/year; raw 5.469 GB/year). Not a blocker for local-only $0, but do not reuse as a derived number. |
| Recreate Chromium context every 10–15 matches | **Reasonable policy, unmeasured** | No RSS data in repo; monitor browser process memory and gate behavior during live runs. |

---

## 6. Manager takeaways — top 5 capacity/risk findings and thresholds

1. **Disk risk is Bronze HTML, not DuckDB.** Measured source is ≈1.2 MB HTML/match; local-only V1 should budget **3.0–3.75 GB raw HTML/season**, **0.60–0.94 GB gz/season**; 5 seasons **15–19 GB raw / 3–4.7 GB gz** for HTML alone; all-in compressed local footprint **≈4–7 GB / 5 seasons**, uncompressed **≈17–21 GB / 5 seasons** plus raw backup. *Watch thresholds:* compressed Bronze >**0.10 GB per 250 matches/month** (expected 60–94 MB) or >**1.0 GB/season**; raw HTML growth >**1.5 GB per 1,000 matches** (expected 1.2–1.5 GB); total local data dir >**2× expected annual footprint** (e.g. >2 GB compressed after season 2); free disk <2× raw annual growth; backup drive growth >raw growth. If JSON is kept too, add **1.25 GB raw/0.25 GB gz per season** (spec) and verify actual extracted JSON size.
2. **Weekend throughput is comfortable, but 10-minute margin is thin under retries/gate.** 10–25 simultaneous matches clear in **1.7–4.2 min nominal**, **5.4 min direct max**, **8.3 min conservative 20 s**; two 60 s stalls or 20% retry overhead pushes 25-match burst to **10.3–10.8 min** and breaches the claim. *Watch thresholds:* p95 per-match >**20 s**; burst clearance >**10 min** (or >**15 min** hard stop); retry/gate rate >**10% of matches**; any 403/429 burst >**60 s**; queue depth >**5** after first minute; context-recreation overhead >**10 s per 15 matches**.
3. **SQLite ops/events will grow faster than match count if retries or live rechecks are frequent.** Spec's **7 rows/match (4 MB/season)** is plausible only at low churn; 10–12 events/match grows to **6.3–7.4 MB/season**, **31–37 MB/5 seasons**, plus WAL frames. *Watch thresholds:* event rows >**25k/season** (spec 17.5k); events/match >**10**; SQLite DB >**8 MB/season**; WAL not shrinking after `PRAGMA wal_checkpoint(TRUNCATE)` before backup; retry/defer loops without event cap.
4. **DuckDB footprint is sensitive to row grain; the spec's 0.45/0.15 GB is not proven for this schema.** Player-grain is tiny (**~55k–75k rows/season; 2–9 MB at spec row costs, 32–64 MB at wide-benchmark upper bound**), but the spec's **3.75M rows** would be **2.2–3.2 GB/season** if rows were as wide as measured 60-column facts (versus 0.45 GB claimed). Measure after `CHECKPOINT` + close (WAL hides size) and fix grain first. *Watch thresholds:* `dataderby.duckdb` >**0.5 GB per season** (3× spec compressed) or >**1.5 GB after 5 seasons**; >**1.5M parsed rows per season** unless event table is explicit; file growth >**20% month-over-month** unexplained by row count; WAL file >**20% of DB size** after checkpoint; publish latency p95 >**0.5 s** (measured p95 0.10–0.18 s; load-path fix if parameter binding per value).
5. **Browser memory and anti-bot gate are the main unmeasured operational risks.** Spec's 10–15-match context recreation is sensible but repo has **no RSS benchmark**; headed browser requires a desktop session (`browser-transport.md:88-90`). Gate trips after "a handful" of rapid requests and persists minutes (`whoscored-api.md:75-76`); measured sweeps were safe only with 1.2 s pacing (proposed 1.5–2.0 s + jitter for detailed sweep). *Watch thresholds:* Chrome/worker RSS growing >**25% across 15 matches** or >**500 MB/context** (operational rule, no repo baseline); recreate context at **10–15 matches** regardless; gate/HTML 200 rate >**5%**; any **403** stop schedule; **Retry-After >60 s**; **max 3 attempts / max 5 proxy rotations** (repo policy); laptop sleep during Saturday/Sunday ⇒ standings snapshot irrecoverably missed (`HTML:753`).

---

## 7. Formula recap (one place)

- `HTML_raw_season = page_MB × 2,500`; `gz = raw / ratio` (`ratio` 5 nominal, 4 conservative).
- `JSON_season = 0.5 MB × 2,500 = 1.25 GB` **if** a 500 KB JSON payload exists (unverified).
- `Parsed_rows = rows_per_match × 2,500`; spec uses `1,500/match ⇒ 3.75M`; player grain uses `22–30 ⇒ 55k–75k`.
- `Parsed_bytes = rows × bytes_per_row` (`120 B` raw-equivalent / `40 B` compressed per spec; benchmark wide facts `578–855 B/row`).
- `Standings = 300 snapshots × 50 KB raw / 16.7 KB gz` (spec); measured ~14 KB per wide team snapshot.
- `SQLite_bytes = rows × 229 B`; spec `2,500 × (1 job + 6 events) = 17,500 rows ⇒ 4 MB`.
- `Total_local = Bronze + Parsed + Standings + SQLite` (after `CHECKPOINT` for DuckDB).
- `rate = 3,600 / t`; `burst_clearance = B × t`; `backlog(E) ≈ max(0, B − floor(E/t))`; `monthly = loads × t`; `buffered = 3 × monthly`.
- `5_seasons = 5 × season`.

---

## 8. References

- `C:\Users\Viren\codes\dataderby\plans\WhoScored V1 Architecture Specification.html` (§2 lines 489–571; §3 sequence lines 595–616; ER lines 647–694; §4 lines 749–753; ADR lines 857–904; Table 2 lines 790–825)
- Distilled current source contract: `docs/research/whoscored-source-contract.md`
- Pre-reset evidence (read via `git show 98c37b6:<path>` or the local archive): `docs/reports/all-league-capture.md`, `docs/reports/live-capture.md`, `docs/reports/browser-transport.md`, `docs/reports/fetch-policy.md`, `docs/reports/epl-history-backfill.md`, `docs/reports/all-leagues-history.md`, `docs/reports/v1-gate.md`, `docs/reports/ingestion-optimization-fixes.md`, `docs/reports/proxy-rotation.md`, `docs/reports/bronze-unification-p0-p2.md`, `docs/research/whoscored-api.md`, `docs/research/whoscored-cadence.md`, `docs/research/whoscored-discovery-report.md`, `docs/research/production-patterns-research.md`, `docs/design/browser-feed-transport.md`, `docs/design/architecture-decisions.md`, `docs/design/project-structure.md`, `docs/design/runbook.md`, `experiments/id-scheme/results/*`, `plans/detailed-team-stats.md`
- Measured pre-reset fixture directory (now removed with the reset; archived): 13 files, 97,392 bytes; 9 feeds, 83,622 bytes.
