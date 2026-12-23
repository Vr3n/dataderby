# WhoScored source contract (distilled)

**Status:** research note, distilled during the V1 local-only reset from the
pre-reset repository evidence (git history `98c37b6`). Keep this file updated
when the source changes; raw payloads are never committed.

## Access and anti-bot

- WhoScored has no public API. Team season stats use
  `/statisticsfeed/1/getteamstatistics` (JSON); match statistics are embedded
  in the match HTML page (`GET /matches/{id}/live/{slug}`) as a
  `matchCentreData` JS object literal — **no per-match JSON endpoint**.
- Plain `curl`/`requests` get `403` on TLS fingerprint. The statistics feed is
  additionally bound to a browser session: exporting cookies/UA to `curl_cffi`
  still gets a `200` HTML shell. Fetch from inside the site's own Patchright
  page with `fetch(..., {credentials: 'include'})`; the page's inline bootstrap
  exposes `gSiteHeaderValue` (`require` may be undefined).
- Soft-block / gate responses are HTTP `200` HTML (typically ~778 bytes). Strip
  a UTF-8 BOM before JSON parsing or gate detection. The JSON feed also sends
  `Content-Type: text/html`, so validate the body, never the header.
- Fetch policy: single worker; 1.2 s pacing floor (spec: 2–5 s jitter); max 3
  attempts; `403` terminal; `429` honours `Retry-After` capped 60 s; `5xx`/timeout
  backoff `2**attempt + jitter`; gate retried; schema drift fails fast.
- Robots.txt (checked 2026-10-26, 79 bytes, sha256 `b19a6177…`) disallows
  `/accounts/`, `/predictions/`, `/users/`; stage pages and statistics feed are
  not disallowed. Re-check before a new season.

## Measured source shapes

- Match page HTML: **≈1.2 MB**, `matchCentreData` includes `events`, `home`,
  `away`, `score`, `htScore`, `ftScore`, `incidentEvents`,
  `playerIdNameDictionary`, `formations`, `shotZones`, `referee`, `venueName`,
  `attendance`. Brace-match from `matchCentreData:` to extract.
- Stage page HTML: ~500 KB (live), ~180 KB stub; client-rendered standings table
  (`tr[data-team-id]`, rank span, `a.team-link`, columns `P W D L GF GA GD Pts
  Form`; Form is last six matches, uppercase normalised to lowercase). Toggles
  use lower-case `data-source` (`overall/home/away/wide`).
- Stage team feed: 9 payloads = 3 sections (`summary/defensive/offensive`) × 3
  views (`Overall/Home/Away`). Measured 108 feeds over 12 stages = 1,095,222
  bytes, average 10,141 bytes/feed; 9-feed EPL fixture = 83,622 bytes.
- Team feed row: 23 fields; 60-measure contract = 48 unique statColumns + 3
  ratings + 9 rankings (shared measures: `apps`, `shotsPerGame`, `rating`).
  `possession`/`passSuccess` are 0–1 fractions; `seasonId` is 0 and
  `seasonName` null (identify by `whoscored_stage_id`); `teamName` is canonical.
- Standings: reported points (deductions possible; `points > 3W+D` is
  impossible), join on numeric `teamId`, never team name.
- Cadence: `cache-control: private, max-age=120` (2-min floor), no ETag, no data
  timestamp (`Last-Modified` is response time). A sweep = 1 page load + 9 feeds;
  measured 12-stage sweep 295 s total, 22–33 s/stage at 1.2 s pacing.

## Post-match scheduling rule

- **No live scraping.** A match is fetched only after it has ended. The initial
  due time is **`kickoff_time + 125 minutes`** (90' play + 15' half-time + 20'
  buffer).
- If the expected-end check finds the match not full-time, read the structured
  status fields inside `matchCentreData` (`statusCode`, `periodCode`, scores)
  and defer `next_check_at` by a fixed **10 minutes** up to the Phase 0
  deferral cap (`extra_time_checks`, cap 3 → terminal `match_timeout`). Do not
  scrape DOM clock strings such as `90+4`/`105+2` to compute deferral math.
- Reschedules increment `extra_time_checks` only, never `fetch_attempts`.
  Operational event code is `extra_time_wait`, excluded from failure counts.
- Live polling loops and extra-minute DOM math are explicitly out of scope.
- Phase 1.0 probe (2026-12-22): finished match `matchCentreData` exposed
  `statusCode = 6`, `periodCode = 7`, `maxPeriod = 2`; verify the remaining
  status codes against more samples before hardcoding the full-time check.
- Live Bronze stores the raw source HTML artifact before parsing; the mapped
  `MatchPayload` is derived and must not replace raw evidence.
- Detailed inventory traps (Phase 1.0, match 1983703): 35 additive player stat
  maps (`possession` is a count, not %), 4 rate maps (never sum/average),
  corrupt `throwInAccuracy` (derive from counts), `ratings` sparse minute
  snapshot (take max-minute value), no native goals/assists/cards/minutes, no
  xG/xA; events unique by `(id,eventId)` (id collision, eventId repeats);
  `incidentEvents` duplicate a subset of `events`; `isFirstEleven` absent on
  bench; substitution fields are counter-intuitive; stage standings embedded
  as 41-column positional arrays with Overall/Home/Away splits (V1 Overall only).

## V1 payload contract in this repo

The local pipeline's canonical match payload is validated by Pydantic
(`src/dataderby/models.py`):

```json
{
  "schema_version": 1,
  "whoscored_match_id": 142,
  "players": [
    {"whoscored_player_id": 7, "whoscored_team_id": 10,
     "player_name": "O'Neil", "shots": 3, "xg": 0.42, "xa": 0.18}
  ]
}
```

Standings are a separate full-table contract (`StandingsPayload`) ingested
through `AnalyticsStore.upsert_standings`; match payloads never carry standings.

The live adapter will extract `matchCentreData` and map it into this contract;
the pipeline core is already crash-safe and tested with injected fetchers.
