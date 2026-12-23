# Phase 1.0 read-only live probe

**Status:** complete
**Date:** 2026-12-22
**Scope:** read-only probe only — no parser, fetcher, DB writes, or Phase 1.1 code
**Target:** Chelsea 0–2 Aston Villa, Premier League 2026/27, match `1983703`, 21 Dec 2026; EPL stage `25544` standings page

## Goal

Replace source assumptions with one real capture before writing Phase 1.1 code:
measure match HTML and `matchCentreData` sizes, inspect real player/event keys,
observe structured status fields, verify whether `/Matches/{id}/Live/` works
without storing URL slugs, inspect the standings table structure, and test the
fingerprint/podname request-abort hypothesis.

The probe used headed Microsoft Edge through Patchright, one page at a time,
with no database writes. Raw probe artifacts are in
`C:\Users\Viren\AppData\Local\Temp\opencode\phase1_probe` only (not committed).

## Corrected constraints applied to the plan

1. **Crash-safety order preserved.** Live Bronze must store the **raw source
   artifact** (HTML) first and SQLite must mark `fetched` before parsing; after
   parsing, DuckDB commits the idempotent upsert before SQLite marks `parsed`.
   Bronze raw HTML (not only the mapped `MatchPayload`) is the replay source
   for future column expansion. The Phase 0 offline path currently lands the
   validated canonical payload; Phase 1.1 must add the raw-source-artifact path
   for live acquisition while preserving the same `fetched → parse → DuckDB
   commit → parsed` ordering.
2. **Do not assume `xg` or `xa` in `matchCentreData`.** Probe confirms neither
   key exists in player stats or events. Phase 1.1 will map native fields after
   reviewing the real schema; no `xg`/`xa` requirement will be hardcoded.
3. **Initial `next_check_at` is kickoff + 125 minutes** (was 110): 90' play +
   15' half-time + 20' buffer. Standard matches with stoppage time and source
   finalization should finish on the first visit, avoiding a wasted browser load.
4. **Use structured status, not DOM clock strings.** Read the structured
   `matchCentreData` status field (`statusCode`, `periodCode`, `maxPeriod`,
   scores) instead of scraping visual `90+4`/`105+2` clock text. If not full
   time, defer `next_check_at` by a fixed **10 minutes** up to the Phase 0
   deferral cap (`extra_time_checks`). No live polling loop.
5. **V1 standings = Overall only.** Existing daily natural key
   `(competition, season, snapshot_date, team_id)` cannot hold Home/Away views
   without a `table_split` key; capture Overall only for V1.

> Note: current Phase 0 code defaults to 110 minutes and extra-minute-based
> rescheduling from the earlier clarification. Phase 1.1 will update the core
> settings/scheduling/tests and raw-source Bronze path to these corrected
> constraints; no Phase 1.1 code was written in this probe.

## Probe results

### 1. Match URL and timing

| Request | Result |
|---|---|
| Requested `https://www.whoscored.com/Matches/1983703/Live/` | HTTP **200**, final URL `https://www.whoscored.com/matches/1983703/live/` |
| Slug requirement | **No slug required**; slugless URL resolved and loaded full match page |
| Title | `Chelsea 0-2 Aston Villa - Premier League 2026/2027 Live` |
| Match page latency (with fingerprint/podname aborts) | 10.01 s single sample |
| Match page latency (no route aborts) | 7.09 s single sample |
| Headless Edge without route aborts (earlier test) | HTTP 403 Cloudflare — headed browser required in this environment |

Future unplayed fixtures (`1983722`, `1983732`, `1983728`, Dec 26–27) returned
200 with `matchCentreData: null`; the Dec 21 finished match returned the full
object. Phase 1.1 should treat `null`/missing match data as not-finished or
unavailable and never parse it as a valid match.

### 2. Match page and `matchCentreData` sizes

| Asset | Bytes | Notes |
|---|---:|---|
| Match HTML (with aborts) | **1,414,895** (1.41 MB) | includes page shell, scripts, embedded match object |
| Match HTML gzip (level 9) | **138,029** (138 KB) | ≈10.3:1 on this page |
| Match HTML (no route aborts) | 1,469,672 | slightly larger; ads/beacons loaded |
| `matchCentreData` raw/compact object | **1,081,950** (1.08 MB) | 76.5% of HTML bytes |
| `matchCentreData` gzip (level 9) | **92,638** (92.6 KB) | ≈11.7:1 |
| `matchCentreData` pretty JSON | 2,213,169 | formatting only; store compact/raw |
| `json.loads` of extracted object | 31.43 ms mean | 20 local iterations |

At 2,500 matches/season, measured gzipped raw HTML is ≈0.345 GB/season and
extracted JSON is ≈0.232 GB/season before other assets — comfortably under the
locked 1 GB/season threshold for defaulting Bronze to gzipped raw HTML.

### 3. `matchCentreData` top-level and status fields

Top-level keys (28):

`attendance`, `away`, `commonEvents`, `elapsed`, `etScore`, `events`,
`expandedMaxMinute`, `expandedMinutes`, `ftScore`, `home`, `htScore`,
`maxMinute`, `maxPeriod`, `minuteExpanded`, `periodCode`, `periodEndMinutes`,
`periodMinuteLimits`, `pkScore`, `playerIdNameDictionary`, `referee`, `score`,
`startDate`, `startTime`, `statusCode`, `timeStamp`, `timeoutInSeconds`,
`venueName`, `weatherCode`.

Observed structured values for this finished match:

| Field | Observed value |
|---|---|
| `statusCode` | `6` |
| `periodCode` | `7` |
| `maxPeriod` | `2` |
| `score` | `"0 : 2"` |
| `ftScore` | `"0 : 2"` |
| `htScore` | `"0 : 2"` |
| `etScore` | `""` |
| `pkScore` | `""` |
| `maxMinute` | `100` |
| `expandedMaxMinute` | `103` |
| `minuteExpanded` | `103` |
| `startDate` | `"2026-12-21T00:00:00"` |
| `startTime` | `"2026-12-21T20:00:00"` |
| `timeStamp` | `"2026-12-22 05:01:10"` |

Only the finished-match sample was observable; unplayed fixtures had
`matchCentreData: null`. Phase 1.1 must verify the full `statusCode` enum
(full-time, in-progress, postponed/abandoned) against additional real samples
before hardcoding a full-time check; use the structured field, never DOM clock
text.

### 4. Real player and event schema

Both sides expose 20 players (`home.players`, `away.players`; 40 total).

Player identity keys (union across players):

`age`, `field`, `height`, `isFirstEleven`, `isManOfTheMatch`, `name`,
`playerId`, `position`, `shirtNo`, `stats`, `subbedInExpandedMinute`,
`subbedInPeriod`, `subbedInPlayerId`, `subbedOutExpandedMinute`,
`subbedOutPeriod`, `subbedOutPlayerId`, `weight`.

Player `stats` keys observed (41 total):

`aerialSuccess`, `aerialsTotal`, `aerialsWon`, `claimsHigh`, `clearances`,
`collected`, `cornersAccurate`, `cornersTotal`, `defensiveAerials`,
`dispossessed`, `dribbleSuccess`, `dribbledPast`, `dribblesAttempted`,
`dribblesLost`, `dribblesWon`, `errors`, `foulsCommited`, `interceptions`,
`offensiveAerials`, `offsidesCaught`, `parriedDanger`, `parriedSafe`,
`passSuccess`, `passesAccurate`, `passesKey`, `passesTotal`, `possession`,
`ratings`, `shotsBlocked`, `shotsOffTarget`, `shotsOnTarget`, `shotsTotal`,
`tackleSuccess`, `tackleSuccessful`, `tackleUnsuccesful`, `tacklesTotal`,
`throwInAccuracy`, `throwInsAccurate`, `throwInsTotal`, `totalSaves`,
`touches`.

Important findings:

- **`xg` and `xa` are absent** from player stats, team stats, and the 1,514
  events/qualifiers sample. Do not make them required in `MatchPayload` v1.
- Native stats are keyed by stat name, each value is a map of
  minute → numeric value (e.g. `shotsTotal: {"46": 1.0}`); Phase 1.1 must
  aggregate/sum these into per-player match totals.
- Native fields available include `ratings`, `shotsTotal/OnTarget/OffTarget/
  Blocked`, `passesTotal/Accurate/Key`, `tacklesTotal`, `interceptions`,
  `touches`, `clearances`, `aerialsWon`, `dribblesWon`, `foulsCommited`,
  `possession`, `passSuccess`, etc. Goals/assists are not in the player `stats`
  map in this sample; derive from events/incidentEvents only after inspecting
  their full qualifiers/assist fields.
- Events: 1,514 events; union keys `blockedX`, `blockedY`, `cardType`, `endX`,
  `endY`, `eventId`, `expandedMinute`, `goalMouthY`, `goalMouthZ`, `id`,
  `isGoal`, `isShot`, `isTouch`, `minute`, `outcomeType`, `period`, `playerId`,
  `qualifiers`, `relatedEventId`, `relatedPlayerId`, `satisfiedEventsTypes`,
  `second`, `teamId`, `type`, `x`, `y`. Shot events have positions; no xG/xA
  values.
- `playerIdNameDictionary` had 40 entries (id → display name). Note one sample
  name printed with console encoding artifact; store/compare UTF-8 bytes.

### 5. Standings page structure

| Metric | Result |
|---|---:|
| Standings/stage HTML | **660,867 bytes** (660.9 KB) |
| Standings HTML gzip | **64,877 bytes** (64.9 KB) |
| Standings page latency | 5.65 s single sample |
| Table id | `standings-25544-grid` |
| `tr[data-team-id]` rows | **20** |
| Toggle `data-source` values | `overall`, `home`, `away`, `wide` (lower-case) |
| Header columns | `Team, P, W, D, L, GF, GA, GD, Pts, Form` |
| First row sample | team id `13` (Arsenal): rank 1, P16 W11 D4 L1 GF28 GA14 GD+14 Pts37 Form `d d d d w w` |

The page exposes `Overall`, `Home`, and `Away` toggles; V1 captures **Overall
only** to match the existing daily primary key. Adding Home/Away later requires
a `table_split` key column and migration.

### 6. Fingerprint/podname request-abort hypothesis

| Mode | Result |
|---|---|
| Headed Edge + abort `*fingerprint*` / `*podname.com*` | 200, no gate page, full `matchCentreData`; HTML 1,414,895 B |
| Headed Edge without route aborts | 200, no gate page, full `matchCentreData`; HTML 1,469,672 B |
| Headless Edge without route aborts (earlier test) | 403 Cloudflare |

Aborting fingerprint/podname did **not** trigger a gate page in this probe; it
only reduced page bytes/requests. Keep it as an optional request-reduction
hypothesis to verify over more samples, not as a proven requirement. Headed
browser execution is required in this environment.

## Multi-league finished-match probe (sequential, headed Edge)

After the single-match probe, finished fixtures were discovered from each
league's fixtures tab and probed sequentially with headed Edge, route aborts,
and 4–5 s spacing (no parallel requests, robots.txt allowed paths only). No
gate/403 was encountered.

| League | Match | Date/start observed | HTML bytes | HTML gzip | `matchCentreData` bytes | JSON gzip | Latency | statusCode / periodCode / maxPeriod | Players (home/away) | Events |
|---|---|---|---:|---:|---:|---:|---:|---|---:|---:|
| EPL | `1983703` Chelsea 0–2 Aston Villa | 2026-12-21 20:00 | 1,414,895 | 138,029 | 1,081,950 | 92,638 | 10.01 s | 6 / 7 / 2 | 20 / 20 | 1,514 |
| LaLiga | `1993984` Sevilla 4–0 Racing Santander | 2026-12-19 13:00 | 1,491,335 | 144,916 | 1,155,865 | 99,928 | 10.09 s | 6 / 7 / 2 | 23 / 21 | 1,608 |
| Bundesliga | `1995561` Elversberg 1–1 Hamburger SV | 2026-12-19 14:30 | 1,356,497 | 134,039 | 1,039,181 | 90,438 | 8.05 s | 6 / 7 / 2 | 20 / 20 | 1,456 |
| Serie A | `1981014` Sassuolo 4–1 Parma Calcio 1913 | 2026-12-19 14:00 | 1,433,654 | 146,528 | 1,042,637 | 91,657 | 7.40 s | 6 / 7 / 2 | 26 / 25 | 1,429 |

Cross-league consistency findings:

- All four finished matches had the **same 28 top-level keys** and observed
  `statusCode=6`, `periodCode=7`, `maxPeriod=2`, `etScore=""`, `pkScore=""`;
  `ftScore`/`score` matched the title score; `htScore` varied as expected.
- **No `xg`/`xa` keys in any of the four matches** (player stats, team stats,
  or event samples).
- Player stat keys: **40 common across all four**, **42 union**; `parriedDanger`
  and `shotsOnPost` appeared in only some matches. Parser must treat stat keys
  as optional per match/player and aggregate missing keys as 0/NULL.
- Player counts varied 20–26 per side (lineups + substitutes; 20–26 total
  players listed, not just 11 starters); events varied 1,429–1,608; event type
  union 36, common 32.
- Parse time for extracted object `json.loads`: 28.9–49.0 ms; HTML latency
  7.4–10.1 s single samples (not p50/p95).
- **Slugless `/Matches/{id}/Live/` worked for all four leagues** (200, redirect
  to lowercase `/matches/{id}/live/`); no slug storage needed.

### Standings across leagues

| League | Stage table id | Rows | Headers | First row sample |
|---|---|---:|---|---|
| EPL | `standings-25544-grid` | 20 | Team, P, W, D, L, GF, GA, GD, Pts, Form | `1 Arsenal, 16, 11, 4, 1, 28, 14, +14, 37, d d d d w w` |
| LaLiga | `standings-25662-grid` | 20 | same | `1 Barcelona, 18, 17, 0, 1, 71, 18, +53, 51, w w w w w w` |
| Bundesliga | `standings-25666-grid` | 18 | same | `1 Bayer Leverkusen, 14, 10, 1, 3, 36, 20, +16, 31, w w w w w w` |
| Serie A | `standings-25518-grid` | 20 | same | `1 Lazio, 16, 13, 3, 0, 40, 15, +25, 42, d w w d w w` |

All four pages expose `overall`/`home`/`away`/`wide` toggles; V1 captures
**Overall only** per corrected constraint.

## Prior match-page plan archaeology

Swarms searched all git refs and the pre-v1 archive. There is **no standalone
committed match-page extraction plan** beyond an evidence pack in commit
`f5c1e35` (`recon-evidence` tag):

- `f5c1e35:src/dataderby/client.py` — `_extract_match_centre_data(html)` brace
  matcher and `get_match_data(session, match_id)` fetching
  `/matches/{match_id}/live/`.
- `f5c1e35:recon/analyze_match.py` — diagnostic event-type/outcome/qualifier
  counts, GK/outfield stat keys, formations, shotZones, incidentEvents.
- `f5c1e35:samples/match_1914253.json` — old match sample (1,214,569 chars,
  cp1252), 1,497 events, 30 event types, 83 qualifier names, 39 player stat
  keys / 36 team stat keys; statusCode=6.
- `f5c1e35:plans/whoscored_competition_scraper.md` explicitly deferred
  "Player statistics, match and event-level data"; `docs/whoscored-api.md`
  appendix parked match pages for later.
- Current four-match probe confirms the shape and adds `claimsHigh`/`errors`
  (41–42 player stat keys); no xG/xA anywhere.

## Sandboxed / non-intrusive headed browser check

Goal: keep headed browser behavior (headless Edge got 403 Cloudflare) without
disturbing the desktop and with lower memory.

Tested on this Windows machine with system Edge + Patchright:

```python
context = p.chromium.launch_persistent_context(
    user_data_dir=temp_profile_dir,
    executable_path=r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    headless=False,
    args=[
        "--no-sandbox",
        "--window-position=-32000,-32000",  # offscreen
        "--window-size=1280,800",
        "--disable-gpu",
        "--mute-audio",
        "--disable-background-networking",
        "--disable-component-update",
        "--disable-sync",
        "--disable-extensions",
        "--disable-default-apps",
        "--disable-dev-shm-usage",
        "--renderer-process-limit=1",
        "--disable-features=Translate,MediaRouter,OptimizationHints,CalculateNativeWinOcclusion",
    ],
)
page.route(
    "**/*",
    lambda r: r.abort() if r.request.resource_type in {"image", "media", "font"} else r.continue_(),
)
```

Measured on a local saved match HTML:

- Window was created **offscreen at (-32000,-32000)**; did not appear in the
  visible desktop area. `--start-minimized` did not keep it minimized (Edge
  window reported not minimized), so offscreen positioning is the reliable
  non-intrusive trick on Windows.
- Full headed Edge process tree: **~876 MB working set**; with the lite args +
  image/media/font blocking: **~841 MB**. (Sum of process working sets includes
  shared pages; actual unique RAM is lower.) It is not a tiny footprint.
- For lower memory: use one persistent context, block images/media/fonts, keep
  `--renderer-process-limit=1`, avoid multiple contexts/tabs, and close/recreate
  the context every 10–15 matches per spec. A true sandbox would be a separate
  Windows desktop/VM/Windows Sandbox or Docker/WSL + Xvfb; on this machine Docker
  daemon is not running and WSL only exposes `docker-desktop`, so offscreen Edge
  is the immediately usable non-intrusive headed mode.
- Patchright's own Chromium is not installed yet (`uv run patchright install
  chromium` would install it into the user cache, not repo deps); system Edge
  works for probes. For production consistency, install Patchright Chromium and
  compare gate rate/memory before Phase 1.1.
- Anti-bot note: keep fingerprint/podname aborts as optional; headed mode is
  required; verify over more samples before assuming aborts are needed.

## Detailed inventory traps (Swarm B)

A deeper local analysis of match `1983703` found important parser rules and
source quirks beyond the key list:

**Match shell**

- `elapsed="FT"`, `statusCode=6`, `periodCode=7`, `maxPeriod=2`,
  `periodEndMinutes={"1":47,"2":100}`, `maxMinute=100`,
  `minuteExpanded=103`. `expandedMinutes` maps period minutes to expanded
  minutes; use expanded minutes consistently.
- Venue Stamford Bridge, attendance 39,699, referee `officialId=103`,
  `weatherCode="5"` (no label), `commonEvents=[]`.

**Players and stat semantics**

- 40 players = 20 home + 20 away; only 30 have non-empty stat objects (22
  starters + 8 used subs); 10 unused bench players have `stats={}`.
- `isFirstEleven` is present only on starters (absent on bench, not `false`);
  bench players have `position="Sub"`. Substitution fields are counter-intuitive:
  outgoing starter carries `subbedInPlayerId` (incoming sub) and
  `subbedOutExpandedMinute`; incoming sub carries `subbedInExpandedMinute` and
  `subbedOutPlayerId` (outgoing starter).
- Player stat maps fall into distinct semantic classes:
  - **35 additive count maps** — sum minute buckets. Critically `possession` is
    a count (team sums 610/282), **not a percentage**.
  - **4 rate maps** — `passSuccess`, `aerialSuccess`, `tackleSuccess`,
    `dribbleSuccess` are per-minute percentages; never sum or average them.
  - **`throwInAccuracy` is corrupt/misaligned** in this sample (4 player and 7
    team entries disagree with throw-in count buckets); derive accuracy from
    summed `throwInsAccurate / throwInsTotal`.
  - **`ratings` is a sparse minute→rating snapshot**; take the value at the
    maximum minute key (do not sum/average); max rating key can precede actual
    substitution time.
- No native player totals for goals, assists, cards, minutes played, clean
  sheets, or fantasy points. Goals/assists/cards must come from events or be
  clearly labelled derived fields.
- No `xg`, `xa`, `npxG`, `xT`, expected-goal/assist fields anywhere.

**Events / incidents / formations**

- 1,514 events, 33 event types, 84 qualifier types, 99 events with empty
  qualifiers; 1,176 Successful / 338 Unsuccessful.
- **Uniqueness trap:** `id` has one collision (1,513 distinct) and `eventId`
  repeats 526 times (988 distinct). Composite **`(id, eventId)` is unique**
  across all 1,514 rows.
- `playerId` missing on 17 rows; `second` missing on 5 `OffsideGiven` rows.
  Optional fields: `endX/endY`, `relatedEventId/relatedPlayerId`,
  `goalMouthY/goalMouthZ`, `blockedX/blockedY`, `isShot`, `isGoal`, `cardType`.
- `incidentEvents` (10 home + 23 away) are exact duplicates of a subset of
  `events` keyed by `(id, eventId)` — do not ingest both as independent facts.
- `shotZones` has 14 fixed zones per team; zone shot sum was 8 away vs
  `shotsTotal=9` — reconcile or treat as auxiliary.
- `formations` segments carry formation name/ID, period, expanded start/end,
  captain, slots, positions; optional sub metadata. Initial segments use
  `period=16`, later `period=2`.

**Standings embedded data**

- The stage page embeds `tables[0].standings` as **20 rows × 41-column
  positional arrays** (no object headers), plus `forms6`/`forms3`, streaks, and
  performance arrays. Column map verified by arithmetic: `[0]=stageId`,
  `[1]=teamId`, `[2]=teamName`, `[3]=overall rank`, `[4..11]=overall
  P/W/D/L/GF/GA/GD/Pts`, `[12..20]=home rank + 8 stats`, `[21..29]=away rank +
  8 stats`, `[30..32]=form match tuples`, `[36]=countryName`, `[37]=regionId`,
  `[38..40]=overall/home/away form JSON strings`.
- Form tuples contain 19 positional fields including matchId, scores, result
  code, competition/team names, and result letter; Villa's away 2–0 win
  (`matchId=1983703`) appears in its form history.
- V1 captures **Overall only**; DOM `tr[data-team-id]` table has the same
  Overall values, while embedded arrays also contain Home/Away and are more
  complete but positional/fragile. Phase 1.1 should choose one parser path and
  pin it with fixture tests.

**V1 player_match_stats recommendation**

- Grain/key: `(whoscored_match_id, whoscored_player_id)`; also store team id,
  side, shirt no, name, position, biometrics, `is_starter` (derived from
  `isFirstEleven` presence), `appeared` (non-empty stats), `is_man_of_the_match`,
  unambiguous sub in/out fields, and raw provenance.
- Store the 35 additive counts as summed integers (`possession_count`, never
  percentage); compute ratio fields from aggregated counts; skip raw
  `throwInAccuracy`; store final rating + minute; omit derived minutes played
  or compute explicitly from expanded-minute formula.
- Keep goals/assists/cards event-derived (companion table or clearly named
  derived fields). Validate 40 player rows per completed match, 30 non-empty
  stat objects/10 unused bench, composite `(id,eventId)` events, and additive
  reconciliation (allowing known `touches` off-by-one).

## Phase 1.1 implications

- Live fetcher must return raw HTML to Bronze first (gzip raw HTML default per
  locked Bronze policy, measured 138 KB/match gzip), mark SQLite `fetched`,
  then parse the verified raw artifact; never parse before landing.
- Parser maps native player fields/stat maps; no xg/xa columns until a model or
  second source is chosen. Keep raw Bronze so columns can expand without
  re-scraping.
- Initial schedule: kickoff + **125 min**; not-finished structured status →
  fixed **10-minute** deferral up to Phase 0 cap; no DOM clock scraping, no live
  polling loop.
- Match catalog needs only `whoscored_match_id` + kickoff/competition/season;
  slugless `/Matches/{id}/Live/` works (redirects to lowercase path).
- Standings capture: Overall table only from stage page; 20 `tr[data-team-id]`
  rows; validate complete table (`>= MIN_STANDINGS_ROWS`, future expected team
  count) and upsert via `upsert_standings` on its own daily + end-of-matchday
  schedule.
- Verify additional `statusCode` values and event goal/assist fields before
  finalizing Phase 1.1 parser contract.
