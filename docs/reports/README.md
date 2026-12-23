# Report index

| Report | What it records |
|---|---|
| [`v1-napkin-math.md`](v1-napkin-math.md) | independent time/space model from measured pre-reset evidence vs the V1 spec |
| [`v1-local-architecture.md`](v1-local-architecture.md) | local-only SQLite + DuckDB + Bronze implementation, tests, evidence |
| [`v1-local-summary.md`](v1-local-summary.md) | one-page summary of the rewrite and findings |
| [`v1-local-review.html`](v1-local-review.html) | Kindle-themed senior data engineering review: Swarm 4 QA findings, napkin math, observations, roadmap |
| [`v1-beginner-visual-primer.html`](v1-beginner-visual-primer.html) | beginner-friendly visual primer: pipeline map, crash-safety timeline, interactive napkin-math playground, glossary, quiz |
| [`v1-phase0-hardening-field-guide.html`](v1-phase0-hardening-field-guide.html) | interactive visual Phase 0 field guide: 7 worked-example simulations, motion diagrams, before/after consequences, contracts, trap tests, gates |
| [`v1-phase0-hardening.md`](v1-phase0-hardening.md) | Phase 0 implementation report: fixes, decisions, 77-test matrix, gates, production baseline, and benchmark metrics |
| [`v1-phase1.0-probe.md`](v1-phase1.0-probe.md) | Phase 1.0 read-only live probe: real HTML/`matchCentreData` sizes, status fields, player/event keys, slugless URL, standings structure, abort-route test |
| [`v1-scraping-endpoint-matrix.md`](v1-scraping-endpoint-matrix.md) | Verified WhoScored endpoints/params for match centre (player stats + chalkboard), team/player stats pages, request counts, and lowest-RPS pipeline plan |
| [`v1-scraping-atlas.html`](v1-scraping-atlas.html) | Kindle-style engineering book: full observations, UML diagrams, napkin math calculator, efficiency blueprint, implementation plan |
| [`v1-mock-run.html`](v1-mock-run.html) | Kindle-style animated mock-run report: pipeline rail, fan-out, budget ledger, crash resume, xG state isolation, chalkboard scatter, searchable trace tables |
| [`v1-mock-run.md`](v1-mock-run.md) | Offline Phase 1 mock-run technical report: layer shapes, request budget, crash-safe resume, evidence, limits, how to run |
| [`v1-fotmob-research.md`](v1-fotmob-research.md) | Deferred FotMob research: access/robots, live network probe, 79 league stat categories vs static CDN leaderboards, match stats/shotmap/events/meta inventory, WhoScored gap analysis, F0–F4 integration plan and quirks |
| [`v1-fotmob-atlas.html`](v1-fotmob-atlas.html) | Kindle-style FotMob research atlas: request-economics calculator, match/player/shotmap explorer, gap matrix, deferred roadmap |
| [`v1-fotmob-integration-plan.md`](v1-fotmob-integration-plan.md) | Implementation-ready deferred FotMob plan: plain-HTTP/SSR transport, identity crosswalk, Bronze/Silver schemas, cadence and acceptance gates |
| [`v1-sofascore-research.md`](v1-sofascore-research.md) | Deferred Sofascore research: robots/sitemap structure, live probe and Turnstile blocker, 12 observed API calls, 69 static-JS event route templates, shotmap/positional field checklist, schemas and S0–S4 integration plan |
| [`v1-sofascore-atlas.html`](v1-sofascore-atlas.html) | Kindle-style Sofascore research atlas: sitemap explorer, probe timeline, live API table, 69-route endpoint explorer, shotmap/positional hypothesis schematics and compliance register |
| [`v1-live-4match-run.md`](v1-live-4match-run.md) | Live Phase 1 V1 simulation report: 4 real Premier League matches, 16 explicit network requests, Bronze/SQLite/DuckDB flow, match details/centre, competition standings, player/team xG tables, live schema findings |
| [`v1-live-4match-run.html`](v1-live-4match-run.html) | Wide technical-book live-run book: animated flow, searchable 159-player match centre, rendered-DOM standings, player/team tables, request ledger, live surprises and fixes |
| [`v1-live-fixes-viability.md`](v1-live-fixes-viability.md) | Senior lock-in review: team-qualified player-season PKs, rendered-DOM standings capture, partial team xG policy, event key/null-player rules, ledger canonicalization and production scope gate |
| [`v1-production-implementation.md`](v1-production-implementation.md) | V1 production core: multi-source team/player identity, explicit and implicit statecharts, 22-field per-run metrics artifact, 11-check deterministic eval lever and 94-test matrix |
| [`v1-production-implementation.html`](v1-production-implementation.html) | Visual HTML companion: verifier findings matrix, identity/statechart schematics, metrics receipt, eval dashboard, filterable evidence matrix and interactive reviewer checklist |
| [`v1-live-adapter.md`](v1-live-adapter.md) | Live adapter implementation: Patchright fetch behind `Fetcher`, gzipped raw HTML Bronze, offline-testable match/standings parsers, `process --live`, live eval checks and provider priority declaration |
| [`repository-structure-hygiene.md`](repository-structure-hygiene.md) | Repository structure policy: research baseline, script allowlist gate, orphan-module ban, doc-link checks and removal protocol |
| [`v1-live-match-data.md`](v1-live-match-data.md) | Live match data fidelity: details, deduplicated events, wide player match-centre stats, atomic upsert and offline parser/eval coverage |
| [`v1-season-capture.md`](v1-season-capture.md) | Fixture discovery, standings capture, season-feed ingestion with gzipped Bronze and SQLite checkpoints, CLI commands and 15-check eval coverage |
| [`v1-live-december-run.md`](v1-live-december-run.md) | Live December 2026 run (73 EPL + La Liga matches): counts, integrity findings, capture/checkpoint results, reliability gaps and production mitigations |
| [`project-evolution.html`](project-evolution.html) | Living documentary / interview-prep book: wide technical-book layout, eleven-act evolution timeline with live December run evidence, plain-English glossary, interview Q&A cards, red flags and how to keep the book updated |
| [`TEMPLATE.md`](TEMPLATE.md) | report template required by `AGENTS.md` |

Pre-reset evidence lives in git history at commit `98c37b6` and in the
local archive `C:\Users\Viren\AppData\Local\Temp\opencode\dataderby-pre-v1-archive`.
