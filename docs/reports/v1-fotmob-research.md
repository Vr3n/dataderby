# FotMob research: access model, endpoint inventory, data findings, and WhoScored gap analysis

**Status:** research complete; implementation deferred and gated on compliance/legal approval (F0)
**Date:** 2026-12-23 (evidence captured 2026-12-22 UTC)
**Scope:** FotMob public pages and static `data.fotmob.com` files for Premier League 2026/2027 (`league 47`, season/tournament `36781`) and one finished match (`5795566`, Arsenal 3–2 Manchester United)
**Decision:** no ADR yet; recommended before F1 because the source and transport are hard to reverse once Bronze/Silver depend on them.

## 1. Goal

Decide whether FotMob should be added as a complementary source after WhoScored, and how it would be fetched, parsed, stored, and scheduled. This report merges Swarm F1's live Patchright browser probe (stopped on the first 403 `TURNSTILE_SILENT`) with Swarm F2's offline inventory of plain-HTTP captures (`fixtures`/`players`/`teams`/`match` HTML, `topstats.json`, `goals.json`, four extra CDN stat files). "Done" means every headline claim is backed by a saved artefact and a read-only check, request economics are explicit, and blockers are named.

## 2. What changed

| File | Change | Why |
|---|---|---|
| `docs/reports/v1-fotmob-research.md` | New report (this file) | Consolidates F1 + F2 evidence so the parent can decide F0/F1 without re-reading raw captures |

No production code, `data/`, existing report, dependency, or index file was modified. No live network was used while writing. `analysis_findings.md` did not exist at write time; findings were re-derived from `data_inventory.json` and raw captures in `C:/Users/Viren/AppData/Local/Temp/opencode/fotmob/` (the same facts are now also summarised in `analysis_findings.md`).

## 3. Executive answers

1. **All stats in one request?**
   - **Season player/team pages — full leaderboards: no.** One league HTML returns top 3 of all **79** categories (48 player + 31 team), the 79 individual `fetchAllUrl` links, 380 fixtures, standings, 127 historical seasons, 17 available seasons, 11 season stat links. Each full leaderboard needs its own static CDN file: **79 JSON requests per league per refresh**. A player's full season line is a join of 48 player files on `ParticiantId`; no per-player all-stats endpoint exists in the captures.
   - **Match page: yes.** One HTML returns 47 team stat rows for All/FirstHalf/SecondHalf, 40 player blocks (31 with stats), 27 shots with xG/xGOT, 26 key incidents, lineups, metadata, H2H, momentum, attacking zones. No separate per-match xG sweep.
2. **Access model.** Allowed pages answer **HTTP 200 to plain HTTP** (curl, Chrome UA, gzip) with full SSR `__NEXT_DATA__`. In a real browser the document loaded 200, but the page's own client `fetch` of `https://www.fotmob.com/api/data/leagues?id=47` got **403 `{"code":"TURNSTILE_SILENT"}`** with Cloudflare Turnstile resources; DOM never hydrated (877 visible chars, 0 table rows). **Plain HTTP on allowed pages + static CDN JSON is the only viable transport.** No API call was made directly, no challenge bypassed, probe stopped at 1/12 actions.
3. **Compliance is the first gate.** `www.fotmob.com/robots.txt` (rules are probe/capture-reported; see the robots provenance note in §4.1): `User-agent *` Allow `/`; Disallow `/api/*`, `/auth/*`, `/info`, `/health`, `/contact_us`; search bots additionally allowed `/api/*`. Footer notice: *"The use of automatic services (robots, crawler, indexing etc.) as well as other methods for systematic or regular use is not permitted."* `data.fotmob.com/robots.txt` was reported as HTTP 403 S3 `AccessDenied` (no published rules); `pub.fotmob.com` robots was reported as `Disallow /`. Production ingestion needs an explicit operator/legal decision (F0) first.
4. **WhoScored: complementary, not replacement.** FotMob adds xG/xGOT/xA per player and team, open-play/set-play/non-penalty xG, big chances, physical speed/distance/sprints, stadium/attendance/referee/weather, shot-level xG/xGOT, and 79 season categories incl. attendance and squad value. WhoScored stays deeper for events (1,429–1,608 with coordinates/qualifiers vs 26 incidents + 27 shots), venue splits, detailed per-90 matrices, in-match formation changes. Never mix provider xG models.

## 4. Access, robots, and live probe

### 4.1 Robots and terms

| Surface | Observed | What was done | Consequence |
|---|---|---|---|
| `www.fotmob.com/robots.txt` | Reported `User-agent *`: Allow `/`; Disallow `/api/*`, `/auth/*`, `/info`, `/health`, `/contact_us`; search bots allowed `/api/*` (provenance: capture brief / probe notes only — `network_log.robots_compliance.rules_per_brief` records the first clause; no raw robots.txt snapshot is saved, and the search-bot clause is not in the saved artifacts) | Only allowed pages fetched; probe made **0** direct `/api/*` requests | HTML pages robots-permitted for SSR extraction (not ToS-cleared); generic `/api/*` out of bounds |
| `data.fotmob.com/robots.txt` | Reported HTTP 403 S3 `AccessDenied`, no published rules (provenance: capture notes; no saved robots response or header file in the temp artifacts) | Parent captured `goals.json`, four extra stat JSONs, `topstats.json`; F1 fetched **0** from this host | Absence of rules is not permission; F0 must approve CDN use |
| `pub.fotmob.com/robots.txt` | Reported `Disallow /` (provenance: capture notes; no saved robots snapshot in the temp artifacts) | Never fetched; odds call in probe was page-originated and only logged | Never request `pub.fotmob.com` (incl. heatmap/superlive URLs) |
| Footer ToS notice | Quote in §3 item 3 | Recorded verbatim in `network_log.json` → `pages[0].dom_probes.initial_load.body_text_snippet` (and `probe_report.md` §2); `robots_compliance.footer_notice_observed` is only a paraphrase | Potential conflict with any scheduled scraper even on robots-allowed pages: **F0 blocker** |

**Robots provenance:** no raw `robots.txt` response files for `www`, `data`, or `pub` are saved in the temp artifacts. The `www` rules are recorded only as `robots_compliance.rules_per_brief` in `network_log.json` and in `probe_report.md` §2 (which adds the search-bot clause); the `data.fotmob.com` 403 S3 `AccessDenied` and `pub.fotmob.com` `Disallow /` statements come from capture notes, not from a saved snapshot. F0 should archive fresh snapshots before relying on them.

Other page-originated, passively logged calls: `www.fotmob.com/api/data/tlnews` ×2 (200), `pub.fotmob.com/prod/pub/odds/mylocation` (200), AWS App Runner frontend session/metrics ×3, ad/analytics hosts. **No `data.fotmob.com` request occurred on initial players-page load.**

### 4.2 Allowed pages via plain HTTP (curl, Chrome UA, gzip)

| Page | URL | HTTP | Wire gzip (capture-reported) | Decoded = local file | Local `gzip -9` | ETag |
|---|---|---:|---:|---:|---:|---|
| Fixtures | `https://www.fotmob.com/leagues/47/fixtures/premier-league?group=by-date&page=13` | 200 | 154,444 | 1,449,806 | 151,705 | `W/"pnjx6cc8h2v2k0"` |
| Player stats | `https://www.fotmob.com/leagues/47/stats/premier-league/players` | 200 | 154,421 | 1,449,957 | 151,670 | `W/"n9n22wlnluv2o7"` |
| Team stats | `https://www.fotmob.com/leagues/47/stats/premier-league/teams` | 200 | 154,470 | 1,449,937 | 151,684 | `W/"ex5w9g6z71v2nn"` |
| Match | `https://www.fotmob.com/matches/arsenal-vs-manchester-united/3c3mu0` | 200 | 166,762 | 1,206,577 | 161,730 | `W/"113na43vndcpu3c"` |

Headers (all four): `Content-Type: text/html; charset=utf-8`, `Content-Encoding: gzip`, `Transfer-Encoding: chunked` (no `Content-Length`), `x-amzn-Remapped-content-length` = decoded size, `Cache-Control: public, max-age=3600, s-maxage=3600, stale-while-revalidate=1200, stale-if-error=86400`, `Vary: Accept-Encoding`; CloudFront `PNQ50-P4`, 2026-12-22 17:00:33–57 GMT. Embedded `__NEXT_DATA__` compact bytes: league pages 1,288,801 (players) / 1,288,795 (teams) / 1,288,868 (fixtures), `gzip -9` 120,985–121,012; match 462,861 raw / 71,896 `gzip -9`. Script tags: 55 league (1 `__NEXT_DATA__`, 1 JSON-LD, 7 inline, 46 external), 134 match (1 `__NEXT_DATA__`, 3 JSON-LD, 7 small inline, 123 external). `buildId` in all captures: `Whr94Ox9qrqVpgSsz6DDv`.

**Wire gzip provenance:** the wire gzip sizes for the four HTML pages (154,444 / 154,421 / 154,470 / 166,762 B) and for `topstats.json` (11,612 B) are capture-reported only. All four saved HTML headers are `Transfer-Encoding: chunked` with no `Content-Length`, and none of those five numbers appears in a saved artifact; raw size, decoded size, ETag and local `gzip -9` are the values independently recomputable from the saved artifacts.

### 4.3 Live browser probe (Patchright + system Edge, headed offscreen, fresh profile, one page)

- Players page **document 200**, `text/html; charset=utf-8`, **Brotli**, **127,093 encoded B**, **1,449,957 decoded B** (identical to curl), ETag `W/"n9n22wlnluv2o7"`, `x-amzn-remapped-content-length: 1449957`, `x-cache: Miss from cloudfront`; title "Premier League 2026/2027 top rated players, goals, assists and other stats".
- **96 requests** (92 GET, 4 POST): script 67, fetch 10, image 5, font 3, other 3, document 2 (main + Turnstile iframe), stylesheet 2, xhr 2, manifest 1, ping 1. Status: 200 ×79, blocked-by-probe ×12 (images/fonts/ads/trackers), 403, 302, 202, 401, DNS failure ×1. Responded encoded 2,698,359 B; 12 saved decoded bodies 3,916,505 B; **12 XHR/fetch**.
- Page entry `17:09:01.288Z`; document response `17:09:02.235Z`; after 6,000 ms wait `readyState: complete` but visible text **877**, anchors 44, buttons 5, list items 22, dialogs 0, **table rows 0**.
- **Stop:** seq 65 `GET https://www.fotmob.com/api/data/leagues?id=47` (type `fetch`, issued by page) → **403**, `application/json`, `cache-control: no-store`, `server: CloudFront`; wire 286 B, decoded 27 B `{"code":"TURNSTILE_SILENT"}`; `17:09:04.193Z` → `17:09:04.274Z`.
- Turnstile (passive): `turnstile/v0/api.js?render=explicit` 302→200 (29,610 enc); challenge iframe 200 (309,187 enc / 848,624 dec); `POST .../h/g/fo/...` 200 (1,191,001 / 1,584,912); `GET .../h/g/pat/...` **401**; `brunhild.challenges.cloudflare.com/...` DNS failure; image `di` aborted by image rule.
- Used **1/12 actions** (one `goto`); **0 clicks**, **0 other pages**, **0 direct `data.fotmob.com` fetches** (0/4 planned, 0/5 budget); no Edge processes left.

| Seq | Method/type | Status | Enc→Dec | URL / purpose |
|---:|---|---:|---:|---|
| 65 | GET fetch | **403** | 286→27 | `www.fotmob.com/api/data/leagues?id=47` — data needed to hydrate |
| 66 | GET fetch | 200 | 3,947→11,272 | `www.fotmob.com/api/data/tlnews?id=47&type=league&language=en&startIndex=0` — news |
| 69 | GET fetch | 200 | 384→53 | `pub.fotmob.com/prod/pub/odds/mylocation` |
| 70 | GET fetch | 200 | 507→4,138 | App Runner `/api/frontend?sessionId=…&appName=fotmob-web…` — session |
| 78 | GET fetch | 200 | 3,952→11,272 | `www.fotmob.com/api/data/tlnews?id=47&…&country=IND&startIndex=0` |
| 80 | GET fetch | 200 | 519→4,138 | App Runner `/api/frontend?environment=default&appName=fotmob-web&sessionId=…` |
| 83 | POST xhr | 200 | 1,191,001→1,584,912 | `challenges.cloudflare.com/cdn-cgi/challenge-platform/h/g/fo/…` |
| 84 | POST fetch | 202 | 0→0 | App Runner `/api/frontend/client/metrics` |
| 85 | POST fetch | 200 | 1,228→2,032 | `lwadm.com/pbjs?74376387` (ads) |
| 92 | GET xhr | 200 | 557→79 | `accounts.google.com/gsi/status?client_id=…` |
| 94 | GET fetch | **401** | 3,069→1 | `challenges.cloudflare.com/cdn-cgi/challenge-platform/h/g/pat/…` |
| 95 | GET fetch | failed DNS | — | `brunhild.challenges.cloudflare.com/cdn-cgi/challenge-platform/h/g/i/…` |

**Interpretation.** The SSR document is a CloudFront 200 carrying the full league payload; the React client's `/api/data/leagues?id=47` call is where Cloudflare challenged. The probe proves the SSR payload exists in the browser document, rendering is gated and expensive, and cannot verify click-to-CDN. The per-category CDN model rests on `fetchAllUrl`, `StatLocation == fetchAllUrl` for all 79 lists, and direct CDN captures — not on a live click.

## 5. League pages and season leaderboards

### 5.1 One shared SSR payload across three paths

- `fixtures?group=by-date&page=13`, `players`, and `teams` embed **identical `pageProps`**: canonical `json.dumps(pageProps, sort_keys=True)` SHA-256 starts `33cee31b7772bcd3` for all three; whole `stats` dict and all keys equal. Top-level `query` differs; **`page=13` does not change embedded data** (still all 380 fixtures). `fixtures.allMatches` and `overview.leagueOverviewMatches` hold the same 380 ids/order in different shapes; `overview.matches.allMatches == fixtures.allMatches`.
- `pageProps` keys: `tabs`, `allAvailableSeasons`, `details`, `seostr`, `QAData`, `table`, `transfers`, `overview`, `stats`, `fixtures`, `playoff`, `seasons`, `appFallback`. Route `/leagues/[id]/[tab]/[[...slug]]`; tabs overview, table, fixtures, stats, transfers, seasons. Compact section bytes: `overview` 571,561; `table` 222,062; `fixtures` 167,683; `stats` 112,992; `transfers` 71,257; `seasons` 24,469; `appFallback` 24,050.

### 5.2 League and season identity

`id 47`, "Premier League" (`ENG`, male, `nationalTeamId 8491`); `selectedSeason = latestSeason = "2026/2027"`, season id **36781**; `dataProvider "enet"`, `seopath "premier-league"`, `leagueColor "#3F1152"`, `hasFixtureDifficulty true`, `canSyncCalendar true`. `allAvailableSeasons`: 17 (`2026/2027`→`2010/2011`). `stats.seasonStatLinks`: 11 (`2026/2027`→`2016/2017`) with `RelativePath stats/47/season/<tournamentId>/topstats.json`; ids 36781, 27110, 23685, 20720, 17664, 16390, 15382, 14022, 12776, 11522, 10418. `seasons`: 127 (`2025/2026`→`1888/1889`, winner/loser). 17 available vs 11 stat links is intentional. CDN metadata `x-amz-meta-appsource: FotMob.Opta.FileProcessor`, `x-amz-meta-appversion: 2026.12.14.32157`; lineup `source: "enetpulse"`.

### 5.3 The 79 stat categories

| Scope | Count | Category breakdown | Orders | `fetchAllUrl` |
|---|---:|---|---|---|
| Player (`stats.players`) | 48 | Top Stat 5, Physical Metrics 5, Attacking 18, Defending 9, Goalkeeping 8, Discipline 3 | 1–48 unique | 48/48 present, unique |
| Team (`stats.teams`) | 31 | Top Stat 8, Attacking 12, Defending 8, Discipline 3 | 49–78, **55 duplicated** (`home_attendance_team`, `squad_value_team`) → 30 distinct | 31/31 present, unique |
| **Total** | **79** | | | **79 unique URLs**, all prefix `https://data.fotmob.com/stats/47/season/36781/`; slug = `name.json` |

Each category has `order`, `name`, `header`, `category`, `localizedTitleId`, `fetchAllUrl`, `participant` (leader), `topThree` (always 3). Ranks can tie (`mins_played` [1,1,1], `phys_ts` [1,1,1], `expected_assists` [1,1,3], `penalty_save` [1,2,2], `red_card` [1,2,2], `penalty_conceded` [1,1,3], `clean_sheet_team` [1,2,2], `penalty_won_team` [1,2,2], `penalty_conceded_team` [1,1,3], `goals_team_match` [1,1,3]). Seven derived names start `_`: `_goals_and_goal_assist`, `_save_percentage`, `_goals_prevented`, `_xg_diff_team`, `_set_piece_goals_team`, `_set_piece_goals_conceded_team`, `_expected_goals_and_expected_assists_per_90`. Name/header mismatches: `ontarget_scoring_att`→"Shots on target per 90", `total_scoring_att`→"Shots per 90", `accurate_pass`→"Accurate passes per 90", `saves`→"Saves per 90", `goals_conceded`→"Goals conceded per 90", `fouls`→"Fouls committed per 90", team `fk_foul_lost_team`→"Fouls per match". For 30 of 31 team categories `participant.teamName`/`topThree[].teamName` is null/absent (only `squad_value_team` has it); use `teamId`. Full list: Appendix A.

### 5.4 `topstats.json` (top 3 only) vs per-category CDN files (full)

`topstats.json`: 151,880 B raw, 10,631 B local `gzip -9` (11,612 B capture-reported wire gzip; no header file saved). Keys `TopLists` (78), `ExtraTopLists` (1: `squad_value_team`), `LeagueName` — **79 lists × 3 rows = 237 rows**, not full leaderboards. `StatLocation == fetchAllUrl` for all 79. List keys (14 on 73 lists; the 6 lists without `Subtitle` also lack `LocalizedSubtitleId` and `SubstatFormat`, leaving 11): `StatName`, `Title`, `Subtitle`, `LocalizedTitleId`, `LocalizedSubtitleId`, `StatList`, `StatFormat`, `SubstatFormat`, `StatDecimals`, `SubstatDecimals`, `Order`, `Category`, `LocalizedCategoryId`, `StatLocation`. Row keys (13): `ParticipantName`, `ParticiantId` [sic], `TeamId`, `TeamColor`, `StatValue`, `SubStatValue`, `MinutesPlayed`, `MatchesPlayed`, `StatValueCount`, `Rank`, `ParticipantCountryCode`, `TeamName`, `Positions`. Rows lack `Positions` on 39 lists (8 goalkeeping player lists, 30 non-extra team lists, extra list) and have it on 40 player lists (120 rows); lack `TeamName` on 30 non-extra team lists; 6 lists lack `Subtitle` (`phys_ts`, `rating_team`, `home_attendance_team`, `touches_in_opp_box_team`, `corner_taken_team`, `squad_value_team`). Single-category CDN files have keys `TopLists` + `LeagueName`; one `TopList` with full `StatList` and, for four of the five captured files, 13 metadata keys (`StatName`, `Title`, `Subtitle`, `LocalizedTitleId`, `LocalizedSubtitleId`, `StatList`, `StatFormat`, `SubstatFormat`, `StatDecimals`, `SubstatDecimals`, `Order`, `Category`, `LocalizedCategoryId`; no `StatLocation`); `home_attendance_team.json` has only 10 metadata keys (no `Subtitle`, `LocalizedSubtitleId`, `SubstatFormat`).

| Captured file (base `…/stats/47/season/36781/`) | Rows | Raw B | Local `gzip -9` | HTTP `Content-Length` (wire) | Title / Subtitle |
|---|---:|---:|---:|---:|---|
| `goals.json` | 194 | 99,616 | 7,709 | 8,058 | Top scorer / Penalty goals |
| `expected_goals.json` | 400 | 203,975 | 16,063 | 16,831 | Expected goals (xG) / Goals |
| `phys_tdc.json` | 469 | 242,267 | 21,919 | 23,253 | Total distance / Distance per 90 |
| `expected_goals_team.json` | 20 | 8,227 | 969 | 978 | Expected goals / Goals |
| `home_attendance_team.json` | 20 | 8,139 | 937 | 945 | Attendance / (no Subtitle) |
| `topstats.json` (top 3 only) | 237 in 79 lists | 151,880 | 10,631 | not saved (11,612 capture-reported wire) | all categories |

CDN headers (five single-stat files): `Content-Type: application/json`, `Content-Encoding: gzip`, `Server: AmazonS3`, `x-amz-server-side-encryption: AES256`, `x-amz-meta-appsource: FotMob.Opta.FileProcessor`, `x-amz-meta-appversion: 2026.12.14.32157`, `Accept-Ranges: bytes`, `Cache-Control: max-age=60, stale-while-revalidate=30, stale-if-error=300`, `Alt-Svc: h3=":443"; ma=86400`, `X-Cache: Hit/RefreshHit from cloudfront`, POP `PNQ50-P1`. `Last-Modified Tue, 22 Dec 2026 13:32:43 GMT` (goals, expected_goals, expected_goals_team, phys_tdc); `Mon, 21 Dec 2026 21:40:42 GMT` (home_attendance_team). ETags: goals `"e2e799a62de53a293f833437fafd6aeb"`, expected_goals `"f7d7e4bdc9eb437f3ce7643843bdd019"`, expected_goals_team `"1c810088c063f1eeee61602c222940e1"`, home_attendance_team `"991ce2ef5987e8390cedd4e344e13329"`, phys_tdc `"d107510746e1038a18c8ed7856f03e3a"`.

```json
// goals.json TopLists[0].StatList[0]
{"ParticipantName":"Erling Haaland","ParticiantId":737066,"TeamId":8456,"TeamColor":"#69A8D8","StatValue":15.0,"SubStatValue":1.0,"MinutesPlayed":1430,"MatchesPlayed":16,"StatValueCount":12,"Rank":1,"ParticipantCountryCode":"NOR","TeamName":"Manchester City","Positions":[115]}
// phys_tdc.json StatList[0] (StatValue total metres; SubStatValue per 90)
{"ParticipantName":"Pascal Groß","ParticiantId":167008,"TeamId":10204,"TeamColor":"#0850A0","StatValue":193172.0,"SubStatValue":12234.7,"MinutesPlayed":1421,"MatchesPlayed":16,"StatValueCount":16,"Rank":1,"ParticipantCountryCode":"GER","TeamName":"Brighton and Hove Albion","Positions":[66,77,85]}
// expected_goals_team.json StatList[0] (team rows: no TeamName, no Positions)
{"ParticipantName":"Manchester City","ParticiantId":0,"TeamId":8456,"TeamColor":"#69A8D8","StatValue":31.7,"SubStatValue":32.0,"MinutesPlayed":0,"MatchesPlayed":16,"StatValueCount":16,"Rank":1,"ParticipantCountryCode":"ENG"}
```

Data-quality notes:

- `ParticiantId` misspelled in every row (never `ParticipantId`); players carry the FotMob player id, team rows `0` (use `TeamId`). `expected_goals.json` row 0: Haaland `StatValue 12.7` xG, `SubStatValue 15.0` goals, `StatValueCount 16`, `Positions [115]`; `home_attendance_team.json` row 0: Manchester United 74,124, `MatchesPlayed 16`, `StatValueCount 7`.
- `goals.json`: 194 rows = 194 distinct scorers, 20 teams; `StatValue` 1.0–15.0 float; zero-goal players absent; `Rank` 1–193 with 12 tied groups (rank 91 has 102 players, 60 has 28, 34 has 22, 193 has 2); `SubStatValue` = penalty goals; no zero-minute rows. `expected_goals.json` includes 0.0 rows (last: Valentino Livramento, xG 0.0, rank 374; 400 rows) — **coverage differs per category**; never assume a fixed universe.
- `phys_tdc.json`: 469 rows; last Rico Henry 609.9 m in 2 minutes (rank 469); `SubStatValue` is per-90 (27,443.8 for 2 minutes). `home_attendance_team.json`: Tottenham 60,952 second (`StatValueCount 8`). `expected_goals_team.json`: Man City 31.7 (sub 32.0), Brighton 31.4, Hull City 17.2 (sub 22.0) last. `StatValueCount` is undocumented — do not call it home matches without confirmation.
- Snapshot at matchday 16 (160/380 played); values move each round. UTF-8 names (`Pascal Groß`, `Martin Ødegaard`, `Piero Hincapié`, `Viktor Gyökeres`, `Bruno Guimarães`, `Martín Zubimendi`) are valid in every file; replacement chars in console output are a Windows cp1252 display artefact only (0 U+FFFD / mojibake markers in files).

### 5.5 Fixtures and table inside the league page

- `fixtures.allMatches`: **380** = 38 rounds × 10 matches; 20 teams × 38 games; ascending UTC `2026-08-21T19:00:00Z` → `2027-05-30T15:00:00Z`; **160 finished** (indices 0–159) + **220 unplayed**; last finished `5795569` Chelsea 0–2 Aston Villa, 2026-12-21T20:00:00Z.
- `firstUnplayedMatch {firstUnplayedMatchIndex: 161, firstUnplayedMatchId: "5795575"}` is **off by one** vs zero-based array: first unplayed is `allMatches[160]`, id `5795575`, Aston Villa vs Leeds, round 17, 2026-12-26T12:30:00Z. `fixtureInfo`: 38 rounds, 20 teams, `activeRound.roundId "17"`, `groups []`.
- Match keys: `round`, `roundName`, `pageUrl`, `id` (string), `home {name, shortName, id}`, `away {…}`, `status`, `eliminatedTeamId`. `status` has `utcTime`, `timezone`, `finished`, `started`, `cancelled`, `awarded`, plus when finished `scoreStr`, `reason`; optional `numberOfHomeRedCards` (11 matches) / `numberOfAwayRedCards` (17).
- **Slug quirk:** `pageUrl` `/matches/<slug>/<seo>#<id>` lists structured home team first in only **190/380** (e.g. id `5795363` is Arsenal vs Coventry City but slug `coventry-city-vs-arsenal`). Slug is opaque; read `home`/`away`. `overview.leagueOverviewMatches` duplicates the 380 ids/order in shape `{id, pageUrl, opponent, displayTournament, notStarted, tournament:{stage}, home:{id,name,score}, away, status}`.
- `table[0].data.table.all`: 20 rows, e.g. Arsenal P16 W11 D4 L1, scoresStr `28-14`, GD +14, pts 37, idx 1; legend Champions League/Europa League/Relegation. Also `seasons` 127, `allAvailableSeasons` 17, `stats.seasonStatLinks` 11, `overview.topPlayers` (`byRating`, `byGoals`, `byAssists`, `seeAllUrl`), `transfers` dict with 2 keys.

## 6. Match page — `5795566` Arsenal 3–2 Manchester United

### 6.1 Identity and payload

URL `/matches/arsenal-vs-manchester-united/3c3mu0`; Next.js page `/matches/[seo]/[h2h]`; query `{seo, h2h}`. `pageProps` keys: `general`, `header`, `nav`, `ongoing`, `hasPendingVAR`, `content`, `seo`, `fetchingLeagueData`, `ssr`, `appFallback`. `content` keys (17): `matchFacts`, `liveticker`, `superlive`, `buzz`, `stats`, `playerStats`, `shotmap`, `weather`, `lineup`, `hasPlayoff`, `table`, `h2h`, `momentum`, `attackingZones`, `highlightStories`, `heatmapUrl`, `hasPassNetwork`.

| Field | Value |
|---|---|
| Match | `matchId "5795566"` (string in pageProps; int `5795566` in `lineup.matchId`), round 16, league 47 Premier League, ENG, male, `coverageLevel "xG"`; match name `Arsenal-vs-Manchester United_Sun, Dec 20, 2026, 16:30 UTC` |
| Teams | Home Arsenal `9825`; away Manchester United `10260` |
| Time / status | `matchTimeUTCDate 2026-12-20T16:30:00.000Z`; `matchTimeUTC "Sun, Dec 20, 2026, 16:30 UTC"`; started/finished true; score `3 - 2`; reason FT / `fulltime_short` / Full-Time |
| Compact section bytes | `content` 333,298: `playerStats` 141,935; `matchFacts` 56,880; `shotmap` 55,497; `stats` 28,238; `lineup` 23,071; `h2h` 22,138; `momentum` 2,475; `highlightStories` 1,584; `attackingZones` 295; `weather` 286; `superlive` 226; `table` 188; `heatmapUrl` 128; `liveticker` 126; `hasPlayoff` 5; `hasPassNetwork` 4; `buzz` 4. PageProps-level: `appFallback` 24,050; `seo` 3,733; `header` 8,405; `general` 832; `nav` 67; `ssr`/`fetchingLeagueData`/`hasPendingVAR`/`ongoing` 4–5 each |
| POTM | Bruno Fernandes, id `422685`, Man United, `isHomeTeam false`, 90 mins, `rating.num "9.2"` with `isTop {isTopRating: true, isMatchFinished: true}`, `shotmap_len 5`; `playerOfTheMatch.stats` equals `playerStats["422685"].stats` exactly |

### 6.2 Team statistics — `content.stats.Periods`

`Periods` has exactly `All`, `FirstHalf`, `SecondHalf` (no ET/penalty periods; match decided in 90'). Each period = `{stats: [8 groups], teamColors}`; each group = `{title, key, stats: [...]}`. Group 0 "Top stats" has 10 stat items; each other group begins with a heading item (`type: "title"`, `stats: [null, null]`). Per period: **54 entries = 7 headings + 47 real rows** (10+7+5+4+9+5+4+3). Six keys appear twice (`expected_goals`, `total_shots`, `ShotsOnTarget`, `touches_opp_box`, `accurate_passes`, `yellow_cards`) → **41 unique keys**. Display types graph 1 / text 46; formats `integer` 26, `double` 6, none 5, `integerWithPercentage` 7, `distance` 3. Each real item has display `stats [home, away]`, `rawStats [{value[, total]}, …]`, `format`, `type`, `highlighted`; ratios use `{value, total}`. Team-level only. Complete `All` period (Arsenal / Man United, raw values):

- **Top stats:** `BallPossesion` 49/51; `expected_goals` 1.19/2.84; `total_shots` 11/16; `ShotsOnTarget` 6/6; `touches_opp_box` 27/29; `big_chance` 3/4; `big_chance_missed_title` 1/2; `accurate_passes` 403 (83%)/436 (84%) [raw 403/484, 436/516]; `yellow_cards` 2/4; `corners` 4/6.
- **Shots:** `total_shots` 11/16 (repeat); `ShotsOffTarget` 2/4; `ShotsOnTarget` 6/6 (repeat); `blocked_shots` 3/6; `shots_woodwork` 1/1; `shots_inside_box` 10/14; `shots_outside_box` 1/2.
- **Expected goals (xG):** `expected_goals` 1.19/2.84 (repeat); `expected_goals_open_play` 1.08/1.85; `expected_goals_set_play` 0.12/0.20; `expected_goals_non_penalty` 1.19/2.05; `expected_goals_on_target` 2.46/2.04.
- **Physical performance:** `physical_metrics_distance_covered` 124,461/121,448; `physical_metrics_running` 24,778/24,715; `physical_metrics_sprinting` 2,416/2,388; `physical_metrics_number_of_sprints` 121/114.
- **Passes:** `passes` 484/516; `accurate_passes` 403 (83%)/436 (84%) (repeat); `own_half_passes` 238/220; `opposition_half_passes` 165/216; `long_balls_accurate` 28 (47%)/36 (53%) [raw 28/59, 36/68]; `accurate_crosses` 5 (45%)/4 (29%) [raw 5/11, 4/14]; `player_throws` 15/26; `touches_opp_box` 27/29 (repeat); `Offsides` 1/2.
- **Defence:** `matchstats.headers.tackles` 10/12; `interceptions` 8/3; `shot_blocks` 6/3; `clearances` 17/19; `keeper_saves` 4/3.
- **Duels:** `duel_won` 44/46; `ground_duels_won` 25 (45%)/30 (55%) [raw 25/55, 30/55]; `aerials_won` 19 (54%)/16 (46%) [raw 19/35, 16/35]; `dribbles_succeeded` 3 (38%)/8 (62%) [raw 3/8, 8/13].
- **Discipline:** `yellow_cards` 2/4 (repeat); `red_cards` 0/0; `fouls` 11/12.

Verified period examples (all 47 rows carry 1H/2H values): possession 1H 49/51, 2H 48/52; xG 1H 0.65/1.34, 2H 0.54/1.50; shots 1H 9/7, 2H 2/9; passes 1H 232/246, 2H 252/270; accurate passes 1H 199 (86%)/210 (85%), 2H 204 (81%)/226 (84%); distance 1H 63,034/61,043, 2H 61,426/60,404; running 1H 12,729/12,307, 2H 12,047/12,408; sprinting 1H 1,116/1,105, 2H 1,300/1,283; sprints 1H 57/59, 2H 64/55; tackles 1H 2/6, 2H 8/6; interceptions 1H 4/2, 2H 4/1; clearances 1H 4/10, 2H 13/9; saves 1H 2/3, 2H 2/0; duels 1H 19/16, 2H 25/30; ground duels 1H 8 (44%)/10 (56%), 2H 17 (46%)/20 (54%); aerials 1H 11 (65%)/6 (35%), 2H 8 (44%)/10 (56%); dribbles 1H 2 (50%)/0 (0%), 2H 1 (25%)/8 (67%); fouls 1H 4/4, 2H 7/8; offsides 2H 0/0; red cards 0/0 in both.

Quirks / validation:

- **Source spelling/casing:** `BallPossesion` (one `s`), `ShotsOnTarget`, `ShotsOffTarget`, `Offsides`, `matchstats.headers.tackles`. Keep raw keys; map explicitly in Silver.
- **Additive reconciliation:** 94 home/away values checked with a ±0.01 tolerance for 2-dp rounded xG: **89 reconcile, 5 do not** — all on 3 non-additive keys: `BallPossesion` (home All 49 vs 1H 49 + 2H 48; away 51 vs 51 + 52); home distance 124,461 vs 63,034 + 61,426 = 124,460; away 121,448 vs 61,043 + 60,404 = 121,447; home running 24,778 vs 12,729 + 12,047 = 24,776. Exact arithmetic gives 88/6: the extra difference is `expected_goals_set_play` home All 0.12 vs 1H 0.06 + 2H 0.05 = 0.11, a rounding residual. Do not compute `All = 1H + 2H` generically.
- Ratios are display strings (`"403 (83%)"`) alongside raw `{value: 403, total: 484}`; ingest raw only.

### 6.3 Player statistics — `content.playerStats`

- Dict keyed by player-id string: **40 players, 31 with stats** (22 starters + 9 used subs), **9 unused subs** with `stats: []`, `shotmap: []` (Karl Darlow, Kepa Arrizabalaga, Viktor Gyökeres, William Saliba, Amad Diallo, Riccardo Calafiori, Reece Munro, Ayden Heaven, Max Dowman).
- Keys on all 40: `name`, `id`, `optaId`, `teamId`, `teamName`, `isGoalkeeper`, `stats`, `shotmap`, `shirtNumber`, `usualPosition`; `positionId` on 22 starters only; `funFacts` on 10; `isPotm` on 1. `optaId` present on all 40 (Bruno `141746`, Raya `154561`, Havertz `219847`) — natural cross-provider key.
- `stats` is a **list of groups** `{title, key, stats: {title: {key, stat: {value[, total], type}}}}`. Outfielders (29): `top_stats` (25 distinct entries), `attack` (13), `defense` (8), `duels` (6), `physical_metrics` (5) = 57 group-entry slots / **54 distinct keys** (53 non-null + null-keyed `Shotmap`); 3 keys repeat inside each outfielder's own groups with identical values (`physical_metrics_topspeed`, `physical_metrics_distance_covered`, `defensive_actions`). Goalkeepers (2): `top_stats` (27 entries) + `physical_metrics` (4) = 31 entries/keys. Pooled across both roles the inventory union is `top_stats` 46 + 13 + 8 + 6 + 5 = 78 group-key pairs, **65 distinct keys** (64 non-null + null), with 13 keys appearing in more than one group across the pooled schema (the 3 within-player repeats plus 10 keys that sit in GK `top_stats` but in outfield positional groups).
- **Conditional entries:** outfielders (29) have 29–49 flattened entries (typical 38–47; counts `{29:1, 31:1, 33:2, 34:2, 35:1, 37:1, 38:2, 39:6, 40:1, 44:1, 45:1, 46:4, 47:3, 48:2, 49:1}`), plus 9 unused players with 0; the two GKs have 31 entries each (pooled all 31 players with stats: `31:3`). 17 entries omit `value` (13 `was_fouled`, 4 `expected_goals_on_target_variant`). `rating_title` missing for 3 late subs (Zubimendi 7', Merino 7', Zirkzee 1') → 28/31 rated. `Shotmap` entry has raw `key: null` and boolean value; `fantasy_points` can carry `bonus` (Bruno 15/3, Havertz 8/2, Ben White 8/1). Value types across 31 players: integer 730, fractionWithPercentage 146, double 117, distanceWithPercentage 62, speed 60, distance 60, boolean 31, fantasyPoints 31.
- **No player cards field**, no per-minute buckets, no player period splits; cards come from `matchFacts.events` or lineup `events`. `playerStats` ratings carry two decimals (Bruno 9.21) vs lineup one decimal (9.2) and POTM string `"9.2"`.
- Stat families (raw keys): `rating_title`, `minutes_played`, `goals`, `assists`, `expected_assists`, `xg_and_xa`, `expected_goals`, `expected_goals_on_target_variant`, `expected_goals_non_penalty`, `total_shots`, `ShotsOnTarget`, `ShotsOffTarget`, `blocked_shots`, `shots_woodwork`, `shot_accuracy`, `big_chance_created_team_title`, `big_chance_missed_title`, `chances_created`, `penalties_won`, `conceded_penalties`, `touches`, `touches_opp_box`, `passes_into_final_third`, `line_breaking_passes`, `accurate_passes`, `long_balls_accurate`, `accurate_crosses`, `corners`, `dribbles_succeeded`, `dispossessed`, `Offsides`, `matchstats.headers.tackles`, `shot_blocks`, `clearances`, `headed_clearance`, `interceptions`, `recoveries`, `dribbled_past`, `defensive_actions`, `ground_duels_won`, `aerials_won`, `duel_won`, `duel_lost`, `was_fouled`, `fouls`, `errors_led_to_shot`, `errors_led_to_goal`, `fantasy_points`, `fantasy_assists`, `saves`, `saves_inside_box`, `keeper_diving_save`, `keeper_sweeper`, `keeper_high_claim`, `punches`, `player_throws`, `goals_conceded`, `expected_goals_on_target_faced`, `goals_prevented`, `physical_metrics_topspeed`, `physical_metrics_distance_covered`, `physical_metrics_running`, `physical_metrics_sprinting`, `physical_metrics_number_of_sprints` — 64 non-null raw keys; the 65th distinct key is the null-keyed `Shotmap` entry.

Selected rows (raw `playerStats`; — = absent or value omitted):

| Player | Rating | Min | G | A | xG | xGOT | xA | Shots | Touches | Opp-box | Chances | LBP | Accurate passes | Distance m | Sprints | Top km/h |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|
| Bruno Fernandes (MU, POTM) | 9.21 | 90 | 2 | 0 | 1.35 | 1.49 | 0.38 | 5 | 91 | 4 | 3 | 28 | 59/71 | 12,014 | 8 | 29.4 |
| Kai Havertz (ARS) | 8.04 | 90 | 1 | 0 | 0.49 | 0.86 | 0.04 | 1 | 44 | 4 | 1 | 4 | 23/32 | 12,028 | 13 | 34.1 |
| Ben White (ARS, off 75') | 8.44 | 75 | 0 | 2 | — | — | 0.55 | — | 62 | 5 | 2 | 15 | 35/42 | 9,217 | 12 | 32.6 |
| Piero Hincapié (ARS) | 8.00 | 90 | 1 | 0 | 0.14 | 0.56 | 0.15 | 2 | 49 | 3 | 1 | 8 | 29/35 | 11,850 | 23 | 31.3 |
| Christos Tzolis (ARS) | 8.22 | 90 | 1 | 0 | 0.08 | 0.83 | 0.04 | 2 | 41 | 3 | 1 | 3 | 20/28 | 11,926 | 21 | 31.7 |
| Declan Rice (ARS) | 7.48 | 90 | 0 | 0 | — | — | 0.03 | — | 78 | 0 | 0 | 19 | 58/66 | 11,561 | 9 | 31.2 |
| David Raya (ARS, GK) | 7.37 | 90 | — | — | — | — | — | — | 60 | — | — | 16 | 30/45 | 6,765 | — | 25.3 |

Goalkeepers: Raya — saves 4, inside box 3, diving 2, conceded 2, xGOT faced 2.04, goals prevented 0.04, long balls 9/22, sweeper 1, high claims 1, throws 7, recoveries 10, clearances 2, errors led to shot 0. Senne Lammens (MU) — rating 5.89, 90 mins, saves 3, inside box 3, diving 1, conceded 3, xGOT faced 2.46, goals prevented −0.54, long balls 10/23, sweeper 1, high claims 0, throws 1, recoveries 5, touches 42, distance 6,505 m, top speed 20.0; neither GK has `number_of_sprints`. Player-level xG reconciles with shotmap: sum of each player's shot `expectedGoals` equals his `expected_goals` (within 0.011), 0 mismatches across 12 scorers; non-shooters omit the entry.

### 6.4 Shot map — `content.shotmap`

Keys `shots` (27) and `Periods` (`All` 27, `FirstHalf` 16, `SecondHalf` 11). All 27 shots share 29 fields: `id`, `eventType`, `teamId`, `playerId`, `playerName`, `firstName`, `lastName`, `fullName`, `min`, `minAdded`, `x`, `y`, `isBlocked`, `isOnTarget`, `blockedX`, `blockedY`, `goalCrossedY`, `goalCrossedZ`, `expectedGoals`, `expectedGoalsOnTarget`, `shotType`, `situation`, `period`, `isOwnGoal`, `isSavedOffLine`, `isFromInsideBox`, `keeperId`, `onGoalShot {x,y,zoomRatio}`, `teamColor`.

```json
{"id":3011566175,"eventType":"Goal","teamId":9825,"playerId":1157237,"playerName":"Christos Tzolis","min":7,"minAdded":null,"x":92.2,"y":46.2428025441,"isBlocked":false,"isOnTarget":true,"blockedX":null,"blockedY":null,"goalCrossedY":31.026249999999997,"goalCrossedZ":1.7079999916000002,"expectedGoals":0.049837104976177216,"expectedGoalsOnTarget":0.8276075124740601,"shotType":"RightFoot","situation":"SetPiece","period":"FirstHalf","isOwnGoal":false,"isSavedOffLine":false,"isFromInsideBox":true,"keeperId":1178602,"onGoalShot":{"x":1.7867063492063497,"y":0.45185184962962965,"zoomRatio":1}}
```

Distributions: `eventType` Goal 5, AttemptSaved 16, Miss 5, Post 1; `situation` RegularPlay 20, FromCorner 5, SetPiece 1, Penalty 1; `shotType` RightFoot 11, Header 8, LeftFoot 8; period 1H 16 / 2H 11; `isOnTarget` true 21 / false 6; `isBlocked` true 9 / false 18; `isFromInsideBox` true 24 / false 3; `isOwnGoal` false 27. Team counts Arsenal 11 / United 16. Sums: **xG 4.0325, xGOT 4.4973–4.4974 (float rounding), goals 5**.

| Team | Shots | Σ xG | Σ xGOT | Goals | Shotmap `isOnTarget` | Team `ShotsOnTarget` | Blocked / off target / woodwork |
|---|---:|---:|---:|---:|---:|---:|---|
| Arsenal 9825 | 11 | 1.1936 | 2.4564 | 3 | 9 | 6 | 3 / 2 / 1 |
| Manchester United 10260 | 16 | 2.8389 | 2.0409 | 2 | 12 | 6 | 6 / 4 / 1 |

Reconciliation: shots, xG, xGOT and goals agree between shotmap sums and rounded team stats (1.19/2.84; 2.46/2.04). **`on_target` disagrees:** shotmap flags 9+12=21 `isOnTarget`, team stats report 6+6=12. Blocked `AttemptSaved` shots are flagged on target in shotmap (Arsenal 3, United 6). Use team-stat keys for official on-target counts, shotmap flags for shot semantics only; known discrepancy.

### 6.5 Events — `content.matchFacts.events`

Dict with **4 keys**: `ongoing` (false), `events` (list of **26**), `eventTypes` (8 labels: Goal, Assist, Comment, Card, AddedTime, Half, Substitution, Yellow), `penaltyShootoutEvents` (null). Counts: **Goal 5, Card 6, Substitution 9, Comment 2, AddedTime 2, Half 2**. Union of row keys: 45 (`type`, `time`, `overloadTime`, `isHome`, `homeScore`, `awayScore`, `player`, `newScore`, `goalDescription`, `suffix`, `assistPlayerId`, `assistStr`, `assistKey`, `assistProfileUrl`, `assistInput`, `card`, `cardReason`, `cardDescription`, `minutesAddedStr`, `minutesAddedInput`, `minutesAddedKey`, `halfStrShort`, `halfStrKey`, `swap`, `injuredPlayerOut`, `eventId`, `playerId`, `profileUrl`, `reactKey`, `shotmapEvent`, `nameStr`, `firstName`, `lastName`, `fullName`, `ownGoal`, `penalty`, `missedPenaltyOutcome`, `penShootoutScore`, `isPenaltyShootoutEvent`, `VAR`, `addedTime`, `timeStr`, `goalDescriptionKey`, `suffixKey`, …).

- **Goals (5):** 7' Christos Tzolis (assist Gabriel; 1–0; shot `3011566175`); 32' Piero Hincapié (Header; assist Ben White; 2–0); 45+4' Bruno Fernandes (Penalty, suffix `Pen`, no assist; 2–1); 49' Kai Havertz (assist Ben White; 3–1); 52' Bruno Fernandes (Header; assist Marcus Rashford; 3–2). Each Goal embeds `shotmapEvent` matching a shotmap row. No own goals.
- **Cards (6, all Yellow):** Mason Mount 35' (Foul), Christos Tzolis 45+1' (Foul), Gabriel 45+2' (Foul), Andrey Santos 64' (Foul), Marcus Rashford 74' (`cardReason: null`), Noussair Mazraoui 83' (Foul).
- **Substitutions (9):** 46' Dorgu for Mount; 66' Tielemans for Andrey Santos; 75' Timber for Ben White; 75' Eze for Madueke; 78' Lacey for Mbeumo; 79' Cunha for Mainoo; 83' Zubimendi for Bruno Guimarães; 83' Merino for Ødegaard; 89' Zirkzee for Mazraoui. `swap` rows use string ids + `profileUrl`.
- **Other:** Comment ×2 placeholders (`eventId 0`, player id 0, name single space; 9', 45+3'); AddedTime ×2 (45' "+ 2 minutes added", 90' "+ 4 minutes added"); Half ×2 (`HT` 45', `FT` 90'). `time` integer minute, `overloadTime` null/integer (45+4 = time 45, overloadTime 4); `isHome` is boolean on Goals/Cards/Subs and `false` on both Comment rows; the key is absent (never null) on AddedTime and Half rows.
- **Not a chalkboard stream:** no passes, tackles, take-ons or coordinates on non-shot incidents — key-incident timeline + shot detail only.

### 6.6 Metadata — `matchFacts.infoBox`, weather

`infoBox` keys include literal spaces: `legInfo` (null), `Match Date`, `Tournament`, `Stadium`, `Referee`, `Attendance`.

| Block | Values |
|---|---|
| Match Date | `utcTime 2026-12-20T16:30:00.000Z`, timezone UTC, `isDateCorrect true` |
| Tournament | id 47, parentLeagueId 47, Premier League, `roundName "16"`, `round "16"`, link `/leagues/47/overview/premier-league` |
| Stadium | **Emirates Stadium**, London, England, lat 51.555074614, long −0.108457804, capacity **60,704**, surface grass |
| Attendance | **60,259** (445 below capacity) |
| Referee | **Jarred Gillett**, Australia (`AUS`), id `1001074568`, league 47; season stats: matches 44; yellowCards 3.84/match (avg 3.88, total 169; fill 47.58%, avg 50%); redCards 1; penalties 10; fouls 21.2/match (avg 22.03, total 933; fill 31.19%); plus `{type: "unknown", value: 0, valueType: "total"}` |
| Weather | temperature 8 °C, windSpeed 5, NNW, iconCode 26, relativeHumidity 81, precipitation 0, snow 0, cloudCover 80, description "Cloudy", `localizedKey weather_condition_cloudy`, `apiUsed "current"`, `lastUpdated 2026-12-20T18:15:00Z` |

Referee stats mix `valueType` `"total"` and `"perMatch"` and include an `"unknown"` type; store normalized rows (referee_id, type, value, value_type, average, total), not positional columns.

### 6.7 Lineups, H2H, momentum, zones, other blocks

- **`content.lineup`:** `matchId 5795566` (int), `lineupType "standard"`, `source "enetpulse"`, `availableFilters` 8 (`distance`, `speed`, `season`, `marketValue`, `match`, `age`, `country`, `fantasy`). Both teams **4-2-3-1**; 11 starters + 9 subs each; `unavailable: []`. Arsenal: team rating 7.3, coach Mikel Arteta (id 24011, age 44, Spain), avg starter age 27.8, total starter market value **655,179,081**. Man United: rating 6.6, coach Mauricio Pochettino (age 54, Argentina), avg age 28, market value **405,951,834**. Player top-level fields: `id`, `age`, `name`, `positionId` (starters only), `usualPlayingPositionId`, `shirtNumber` (string), `countryName`, `countryCode`, `marketValue`, `isCaptain` (only Bruno true), `firstName`, `lastName`, `nationalTeamId`, pitch-layout keys (`horizontalLayout`, `verticalLayout`), `rankings`, and a nested `performance` object carrying `rating`, `seasonRating`, `fantasyScore` (string), `events` (list of objects, e.g. `[{"type":"goal"},{"type":"assist"}]`), `substitutionEvents` (`{time,type,reason}`), `totalDistanceCovered`, `topSpeed`, `seasonGoals`, `seasonAssists` (and `playerOfTheMatch`/`fantasyAssist` where applicable). Used subs carry `subIn` events under `performance.substitutionEvents`; unused subs' `performance` lacks `rating`/`totalDistanceCovered`/`topSpeed` (keys absent, not null); Zubimendi, Merino, Zirkzee played but lack `rating`. No in-match formation-change timeline.
- **`content.h2h`:** `summary [14, 9, 15]` (unlabelled), 39 matches 2010-12-13→2027-02-27; row keys `time`, `matchUrl`, `league {name,id,pageUrl}`, `home {name,id}`, `away {name,id}`, `status`, `finished`. **Quirk:** `finished` false on all 39 though 38 have `status.finished true` with score and FT/Pen reason; first `5795682` genuinely unplayed. Its H2H UTC `2027-02-27T15:00:00Z` conflicts with fixtures (`2027-02-28T16:30:00Z`, round 27, same id). `matchUrl` keeps constant slug `arsenal-vs-manchester-united/3c3mu0#<id>` regardless of venue. Use `status.finished`; fixtures is schedule authority.
- **`content.momentum`:** two copies — `content.momentum.main.data` 94 points (minutes 0…90.75), `matchFacts.momentum.main.data` 92 points (minutes 1…90.5), not identical; `debugTitle "Using xT SA-version"`; `alternateModels` present.
- **`content.attackingZones`:** Arsenal total left/centre/right 34/21/45, 1H 24/20/56, 2H 42/22/36; Man United 35/26/39, 1H 30/35/35, 2H 38/21/41.
- **`content.table`:** only `{leagueId "47", url "https://data.fotmob.com/historic/47/season/36781/table.fot.gz", teams [9825, 10260], tournamentNameForUrl, parentLeagueId, countryCode}` — no standings rows; `.fot.gz` not fetched.
- **`content.heatmapUrl`:** `/api/data/heatmap/match/5795566/heatmaps?heatmapUrl=https%3A%2F%2Fpub.fotmob.com%2Fprod%2Fdb%2Fapi%2Fheatmap%2Fmatch%2F5795566` — disallowed `/api/*` + `pub.fotmob.com`; **not fetched, out of scope without written permission.** `hasPassNetwork true` but no payload in SSR; out of scope.
- **`liveticker` / `superlive` / `buzz` / `hasPlayoff`:** liveticker `{langs: "ar_gen,de,en,…", teams}` only; superlive `showSuperLive false` with `pub.fotmob.com/prod/news/api/law?...` URL; buzz null; hasPlayoff false; not fetched.
- **`content.highlightStories`:** 4 DAZN stories (`provider WSC_URL`) restricted to `es`/`pt`; thumbnails `stories.dazn.com`; not football data.
- **`header.status.halfs`:** naive local timestamps (`20.12.2026 17:30:10`…`19:24:21`, UTC+1) on a UTC match; do not parse as UTC without offset.
- **Other `matchFacts`:** `highlights` (YouTube), `topPlayers` (home/away top 5), `insights` (6), `topScorers` (home/away + statsOrder 9), `teamForm`, `preReview`/`postReview` (9 each), `poll`, `QAData`, `matchInsightsConfig` (betting/referee flags).

**Absent from match SSR:** full chalkboard/event stream, pass/tackle/take-on coordinates, qualifiers, per-minute player buckets, player period splits, native player cards table, heatmap, pass network, standings rows, liveticker text/commentary, in-match formation changes. Those depend on client API calls (disallowed routes) or are not offered.

## 7. WhoScored gap analysis

### 7.1 WhoScored baseline (from repo reports)

Per `v1-phase1.0-probe.md` / `v1-scraping-endpoint-matrix.md` (four finished matches, Dec 19–21 2026): one HTML per match (`/Matches/{id}/Live/`, 1.36–1.49 MB raw, 134–147 KB gzip; `matchCentreData` 1.04–1.16 MB raw, 90–100 KB gzip) embeds 1,429–1,608 events (33 event types, 84 qualifier types in EPL sample; 36-type union), 20–26 players/side, 41–42 player stat keys (35 additive count maps, 4 rate maps, ratings, corrupt `throwInAccuracy`), formation timeline, 14 shot zones/team, top-level attendance, `venueName`, referee `officialId`, `weatherCode`. **No xG/xA anywhere; goals/assists/cards derived from events.** Season feeds per stage: team named tabs + Detailed per-90 81–90 calls; player named tables 15 calls/stage (Summary/Offensive/Defensive/Passing + xG All × Overall/Home/Away; 180 across 12 competitions) or 84–87 with Detailed; `numberOfPlayersToPick=1000` returns 474 rows/call.

### 7.2 Capability comparison

| Area | WhoScored | FotMob | Implication |
|---|---|---|---|
| Transport | Match 1 HTML; season stats browser-context feeds | Match 1 SSR HTML plain HTTP; season 1 HTML + 79 static JSON | FotMob simpler/lighter; no browser |
| Match team stats | ~36 keys direct | 47 rows (41 unique keys) × 3 periods | Comparable; FotMob adds 1H/2H and inside/outside-box shots |
| xG family | Absent | Team xG, xGOT, open play/set play/non-penalty; player xG, xGOT, xA, xG+xA, non-penalty xG; per-shot xG/xGOT; GK xGOT faced, goals prevented | **FotMob-only**; no cross-provider blending |
| Big chances | Absent from match stat keys | Team & player big chances created/missed; season lists | FotMob-only |
| Passing | Direct totals; event qualifiers for crosses/long balls/through balls/zones | Direct passes, accurate, own/opp half, long balls, crosses, throws, touches in box; player accurate/final-third/line-breaking passes, chances created, crosses, long balls, corners | Both; WhoScored deeper qualifiers, FotMob direct progression metrics |
| Defence / duels | Native counts, tackle attempts vs success, aerials off/def, event-derived recoveries | Team tackles/interceptions/blocks/clearances/saves; player tackles, blocks, clearances, headed clearances, interceptions, recoveries, dribbled past, duels, ground/aerial duels, dribbles (fractions + total) | Both; FotMob lacks tackle-success split |
| Physical | None | Team & player distance, running, sprinting, sprints, top speed, 1H/2H | **FotMob-only** |
| Events / chalkboard | 1,429–1,608 events, 16 filter categories, coords, qualifiers, 14 shot zones/team | 26 incidents + 27 shots with x/y, blocked/goal-mouth coords, xG/xGOT, type, situation | **WhoScored far deeper**; keep for event analytics |
| Players per match | 40 listed, 30 non-empty, 10 unused | 40 listed, 31 with stats, 9 unused; native minutes/goals/assists/rating; no native cards | Comparable; cards event-derived in both |
| Goalkeeper | Saves, claims, collected, parried splits; no xGOT | Saves, inside-box, diving, conceded, xGOT faced, goals prevented, sweeper, high claims, punches, throws, long balls | FotMob adds shot-stopping value; WhoScored adds parry/claim detail |
| Match metadata | Attendance, venue name, referee id, weatherCode unlabelled | Attendance, stadium name/city/country/coords/capacity/surface, referee name/id/country + season stats, weather object with description/humidity/cloud/wind, explicit UTC | FotMob richer |
| Lineups | Formation timeline/changes, height/weight/age/shirt/position, sparse ratings | 11+9, formation, coach, team rating, avg age, starter market value, per-player value/country, ratings, season G/A, distance, top speed, events, subs | FotMob richer metadata; WhoScored richer shape changes |
| Season tables | 20 teams/call, 474 players/call; venue splits; 23 detailed pairs; xG `incPens`/`against`; no attendance/squad value/physical/xA/xGOT/big chances | 79 categories (48+31) top-3 in 1 HTML, full via 79 JSON; includes physical, attendance, squad value, xG/xA/xGOT, big chances, set-piece goals, goals prevented; overall only | Complementary breadth vs depth/splits |
| Heatmaps/pass network/standings | Derived/embedded from events; standings separate page | Not in SSR; behind `/api/*`/`pub`/historic URL | WhoScored wins one-document completeness; FotMob extras out of scope |

### 7.3 Model caution

FotMob xG/xGOT/xA come from FotMob/Opta's model (`x-amz-meta-appsource: FotMob.Opta.FileProcessor`, `coverageLevel "xG"`, momentum `"Using xT SA-version"`). WhoScored's plan uses its `xg-teamstats`/`xg-stats` model. Values will differ. **Never blend, difference, or backfill one provider's xG with the other's.** Store provider-prefixed columns (`fotmob_xg`, `whoscored_xg`) or a `provider` key; comparisons are research questions.

### 7.4 Request economics (measured or derived from measured)

| Target | FotMob | WhoScored (docs) | Note |
|---|---:|---:|---|
| Match: all stats + lineups + xG | **1 HTML**, 0 extra | **1 HTML**, 0 feed calls | FotMob 166,762 B wire gzip (capture-reported; 161,730 gzip-9); WhoScored 134–147 KB gzip |
| Per-match xG-only data | **0 extra** (in match HTML) | No per-match xG | No season-sweep equivalent needed for FotMob match xG |
| League top-3 of 79 + fixtures + table | **1 HTML** | No one-call equivalent | All three league paths identical; capture one per league |
| Full 79 season leaderboards | **79 JSON** (topstats optional/redundant) | Team 81–90 + player 84–87 = **165–177 calls/stage** (xG All…both, core+detailed); slim player named tables 15/stage = 180 across 12 comps | Request count only; scope differs (splits/detailed vs breadth) |
| Four-league season refresh (derived) | 4 HTML + 4×79 = **4 HTML + 316 JSON = 320 requests** | ≈660–708 calls (4 stages: 165–177 × 4; 680–820 if positional/situational add-ons are included) + match pages | FotMob ≈0.75–0.8 MB gzip/league leaderboards vs WhoScored detailed player tables ≈24 MB raw/stage (atlas) |

Derived bandwidth: five sampled CDN JSONs average 9,519 B `gzip -9` / 112,445 B raw; ×79 ≈ **0.75 MB gzip / 8.9 MB raw per league snapshot** (wire `Content-Length` avg ≈0.79 MB gzip). Match pages: 166,762 B (capture-reported wire gzip) × 380 = **63.37 MB wire gzip per 380-match league** (61.5 MB at local gzip-9); four 380-match leagues 253 MB, or 1,446 matches with one 18-team league ≈241 MB — the planning figure "~200 MB for four leagues" is right order of magnitude; budget **≈0.24–0.25 GB per four-league season** from this sample.

## 8. Integration plan (deferred until after WhoScored; all phases gated)

No code is proposed here; sequence once scheduled.

### F0 — Compliance and legal approval (blocking)

Written operator/legal decision on footer ToS vs robots Allow vs static CDN use. Until then **no production ingestion, no schedules, no browser automation against FotMob, no `/api/*`, no `pub.fotmob.com`, no Turnstile interaction.** Archive `robots.txt` for www/data/pub and the footer notice on approval day (none of the three raw robots responses is saved in the temp artifacts yet); re-check each season and on any 403. If denied/qualified, stop at F0; record outcome in an ADR.

### F1 — Identity, fixtures, match adapter (plain HTTP SSR only)

- Transport: plain HTTP GET, Chrome UA, `Accept-Encoding: gzip`, timeout, sequential concurrency 1, hard stop on 403/429/challenge. Zero browser. HTML and CDN expose ETag/Last-Modified for conditional revalidation.
- Parse `<script id="__NEXT_DATA__" type="application/json" crossorigin="anonymous">{…}</script>` → `props.pageProps`; record `buildId`, route, `query`, content hash. League adapter: `details`, seasons, `stats.seasonStatLinks`, `fixtures.allMatches`, `table`, `stats.players/teams` metadata + `topThree` + `fetchAllUrl`.
- Fixture rules: read `home`/`away`, never parse slug; derive state from `status.finished/started`, do not trust `firstUnplayedMatchIndex`; normalise `id` strings; keep optional red-card counts. Match adapter: finished matches only; capture identity, `stats.Periods`, `playerStats`, `shotmap`, `matchFacts.events/infoBox/playerOfTheMatch`, `weather`, `lineup`, `h2h`, `momentum`, `attackingZones`. Skip `heatmapUrl`, `hasPassNetwork`, `table.url`, `superlive`, `liveticker`.
- Crosswalk: teams by FotMob `teamId` ↔ WhoScored team id, validated on normalised name + fixture pairs/kickoff; matches on (league, season, round, UTC kickoff, home, away) storing both ids; players by FotMob id with `optaId` stored. Unresolved mappings stay NULL and are reported, never guessed. Normalise `matchId` to string (`lineup.matchId` is int). Identifiers must be source-derived: `fotmob_match_id`, `fotmob_team_id`, `fotmob_stat_name`, `fotmob_url`.

### F2 — Bronze and Silver

- **Bronze:** immutable raw bytes as received (gzip preserved) + `fotmob_url`, `fetched_at_utc`, status, headers (`ETag`, `Last-Modified`, `Cache-Control`, `Content-Encoding`, `Content-Length`), SHA-256 of compressed and decoded body, `buildId`. Dedupe on content hash.
- **Silver (DuckDB) proposed tables — schema not written yet:**
  - `fotmob_fixtures`: league_id, season_id, fotmob_match_id, round, kickoff_utc, home_team_id, away_team_id, finished, started, home_score, away_score, score_str, reason_short, red-card counts, snapshot_at.
  - `fotmob_matches`: match identity, score, attendance, stadium (name/city/country/lat/long/capacity/surface), referee fields, weather fields, coverage_level, potm_player_id.
  - `fotmob_match_team_stats`: match_id, period, group_key, seq, stat_key_raw, stat_title, format, display_type, is_heading, home_value, away_value, home_total, away_total, highlighted.
  - `fotmob_match_player_stats`: match_id, player_id, opta_id, team_id, group_key, stat_key_raw, stat_title, value_num, total_num, value_type, is_missing, is_goalkeeper (dedupe repeated keys after asserting equal values).
  - `fotmob_match_events`: match_id, seq, event_type, minute, overload_time, is_home, player_id, assist_player_id, card, card_reason, goal_description, suffix, new_score_home/away, shotmap_event_id.
  - `fotmob_match_shots`: match_id, shot_id, event_type, team_id, player_id, keeper_id, minute, min_added, period, x, y, blocked_x/y, goal_crossed_y/z, xg, xgot, shot_type, situation, is_blocked, is_on_target, is_from_inside_box, is_own_goal, is_saved_off_line.
  - `fotmob_match_lineups`: match_id, team_id, player_id, role starter/sub, shirt_number, position ids, age, market_value, country_code, is_captain, rating, season_rating, fantasy_score, distance_m, top_speed, season_goals, season_assists, sub_in_minute, sub_out_minute, sub_reason.
  - `fotmob_match_momentum` / `fotmob_match_attacking_zones`: match_id, source block, series/window, minute or side, value(s).
  - `fotmob_season_stats`: league_id, season_id, stat_name, stat_scope (player/team), category, header, snapshot_at, rank, participant_id (from `ParticiantId`), team_id, participant_name, team_name, stat_value, sub_stat_value, minutes_played, matches_played, stat_value_count, positions, country_code.
  - `fotmob_season_stat_catalog`: league_id, season_id, snapshot_at, scope, category, header, order, localized_title_id, fetch_all_url, top3 rows (or reference raw HTML).
- Parsing: raw numeric values only (never display strings); keep raw keys incl. typos (`BallPossesion`, `ParticiantId`) and map in a governed SQL layer; missing value ≠ key absent; UTF-8 end to end; never derive `All` from halves for non-additive keys; never equate shotmap on-target with team `ShotsOnTarget`.

### F3 — Season leaderboards

One league HTML per league per snapshot gives top 3 of all 79 + metadata/headers/links + fixtures. Full tables: fetch the 79 unique `fetchAllUrl` JSONs (48 player + 31 team); no bulk endpoint exists in captures. Do not fetch `topstats.json` in production (redundant with HTML). Build a long table joined on `ParticiantId` (players) / `TeamId` (teams), pivot for analysis. Preserve per-category coverage; never zero-fill absent participants (`goals.json` omits zero-goal players; `expected_goals.json` includes 0.0 rows).

### F4 — Cadence, budgets, failure handling

| Asset | Cadence (proposed) | Unit size | EPL budget | Cache signal |
|---|---|---:|---:|---|
| League HTML (one of fixtures/stats; identical) | Daily per league or on ETag change after matchday | 154.4 KB wire gzip / 1.45 MB decoded | 1/league/day | `max-age=3600`, ETag |
| Match HTML | Once per match after FT (e.g. kickoff + 125 min), finished only, no live polling | 166.8 KB wire gzip | 380 req ≈ 63.4 MB/season/league; 4 leagues ≈ 0.24–0.25 GB | `max-age=3600`, ETag |
| 79 CDN stat JSONs | After each round or daily heartbeat, not per match | 5 sampled: 937–23,253 B gzip each | 79 req/refresh ≈ 0.75–0.8 MB gzip (extrapolated); 4 leagues ≈ 320 req | `max-age=60`, `stale-while-revalidate=30`, ETag/Last-Modified |
| Per-match xG sweep | **Not needed** (in match HTML) | — | 0 | — |
| Heatmap/pass network/standings/liveticker | Out of scope unless written permission | — | 0 | — |

Wire gzip sizes in this table (154.4 KB, 166.8 KB) are capture-reported only; the saved HTML headers are chunked with no `Content-Length`. Decoded sizes and local `gzip -9` are artifact-verified.

- Validate F1–F3 parsers against captured EPL files first; no new network needed for development.
- Failure: stop batch on any 403/429/Turnstile/challenge; no in-run retry; alert operator; keep last good snapshot; no proxy rotation, fingerprint spoofing, or stealth.
- Versus WhoScored's 180-call slim player season sweep: FotMob removes any per-match xG sweep and covers 79 categories in 80 requests per league refresh.

## 9. Design decisions and rejected alternatives

1. **Chosen: plain HTTP SSR + static CDN JSON, zero browser.** Allowed pages returned full `__NEXT_DATA__` over plain HTTP 200; real browser was challenged on its own API call and rendered nothing. Rejected: **Patchright/Edge scraping** — 96 requests, ~2.7 MB wire, trackers/ads, prior WhoScored work measured ~840 MB working set, still blocked; no data gain. Rejected: **hydrating a browser to click categories** — triggers disallowed `/api/data/*` + Turnstile; unverified and unnecessary given `fetchAllUrl`.
2. **Chosen: no direct `/api/*`, no `pub.fotmob.com`.** `www` robots disallows `/api/*` for generic agents; `pub` robots was reported as disallowing all; probe API entries were passive only. Rejected: replaying `/api/data/leagues?id=47`, solving Turnstile, alternate hosts/proxies — outside stop rule and data-source policy.
3. **Chosen: F0 legal gate first.** Footer notice is broader than robots; robots allowance is not terms permission; `data.fotmob.com` was reported as returning 403 with no published rules (no raw robots snapshot saved). Rejected: treating robots Allow as consent; building pipelines before legal decision.
4. **Chosen: one league HTML per league/season + 79 CDN JSONs for full tables.** Identical `pageProps` across paths; `page=13` ignored. Rejected: fetching three league pages per run (dup payload); pagination tricks (only top 3 in HTML); treating `topstats.json` as full (3 rows/list).
5. **Chosen: complementary source after WhoScored.** FotMob adds xG family, physical, rich metadata, season breadth; WhoScored stays primary for events/chalkboard, venue splits, detailed per-90 matrices, formations, deep micro-stats. Rejected: replacing WhoScored (loses event depth ~58× rows); merging xG into one undifferentiated field.
6. **Chosen: raw-preserving ingestion then explicit mapping.** Source has typos, mixed casing, display strings, missing values, non-additive rows. Rejected: renaming at parse time into bare columns (loses provenance, brittle on drift); recomputing `All` from halves.
7. **Chosen: identity from structured ids + UTC, never slugs.** Fixture slugs reversed 190/380; H2H date conflict and false `finished`; team `teamName` null for most team categories. Rejected: slug parsing; name joins.
8. **Chosen: exclude heatmap, pass network, standings rows, liveticker.** Not in SSR; routes disallowed or unfetched historic archive. Rejected: fetching them "to complete the match".

## 10. Test and evidence matrix

No implementation tests yet; this pins what read-only checks established and what they do not claim.

| Check / claim | Evidence | Result | Not asserted |
|---|---|---|---|
| Allowed pages HTTP 200 gzip + full SSR | headers + decoded files | 4/4 200; decoded = `x-amzn-Remapped-content-length`; wire gzip is capture-reported only (chunked, no `Content-Length`) | Not a latency benchmark |
| `pageProps` identical across paths, `page=13` ignored | canonical SHA (default `json.dumps` separators) + inventory booleans | SHA prefix `33cee31b7772bcd3` all three; 0 diff keys | Client pagination unverified |
| 79 unique categories/URLs | inventory totals | 48+31=79; 79 unique; topThree len 3 each | 74/79 CDN responses untested |
| topstats is top-3 only | `topstats.json` | 79 lists (78+1) × 3 = 237 | Not a full leaderboard |
| CDN row counts/sizes | 5 files + headers + recompute | 194 / 400 / 469 / 20 / 20 rows; sizes in §5.4 | Not extrapolable to unmeasured categories |
| Match team-stat shape | `match.next.json` + `data_inventory.json` | 54 entries = 7 headings + 47 rows; 41 unique keys; 3 periods | ET/penalty periods untested (none here) |
| Half-sum reconciliation | `match.next.json` recomputation | 94 side values; 89 match with ±0.01 tolerance; 5 mismatches on 3 keys (exact arithmetic 88/6; extra is 0.01 rounding on `expected_goals_set_play` home) | Not a cross-match guarantee |
| Player stats coverage | inventory + raw (`match.next.json`, `analysis_findings.md`) | 40 players, 31 with stats, 9 empty; pooled 65 keys (64 non-null + null; outfield 54, GK 31); 13 pooled multi-group keys (only 3 repeat within a player's own groups); 17 entries omitted value | Not every player has every stat |
| Shotmap vs team/player | raw computation (`match.next.json`, `_verify_for_report.py`) | 27 shots; xG 4.0325; xGOT 4.4973–4.4974; 5 goals; team xG/xGOT match rounding; player xG vs shotmap 0 mismatches | Does not claim `isOnTarget` agrees (21 vs 12) |
| Events count/types | raw JSON (`match.next.json`) | dict 4 keys; 26 events: Goal 5, Card 6, Sub 9, Comment 2, AddedTime 2, Half 2 | Not a chalkboard; live timing unobserved |
| Metadata | raw `matchFacts.infoBox`, `content.weather` in `match.next.json` | Stadium/attendance/referee/weather per §6.6 | Referee `unknown` stat semantics unresolved |
| Live browser stop | `network_log.json`, probe report | Doc 200; API 403 `TURNSTILE_SILENT`; 1/12 actions; 0 CDN fetches; 0 DOM rows | Clicks, other-page hydration, click-to-CDN unverified |
| UTF-8 integrity | inventory + searches | 0 U+FFFD / mojibake markers | Other locales untested |
| Fixture slug quirk | inventory `slug_order_quirk` | 190 home-first / 190 away-first of 380 | Does not affect structured home/away |
| H2H quirks | `match.next.json` (`content.h2h`) + `fixtures.next.json` | 39 rows, all `finished:false`; 38 status.finished true; 1 date conflict | Conflict unresolved |

## 11. Evidence and commands

All checks were read-only against the temp captures. Helper scripts exist only in `C:/Users/Viren/AppData/Local/Temp/opencode/fotmob/` (`_extract_for_report.py`, `_verify_for_report.py`, `_verify2.py`, `_verify3.py`); F2 inventory artifacts are `data_inventory.json` and `analysis_findings.md` (the F2 generator script was not retained). No repo file other than this report was written.

```powershell
# Live probe (Swarm F1, 2026-12-22; provenance only)
uv run --no-sync python "C:/Users/Viren/AppData/Local/Temp/opencode/fotmob/probe/probe_network.py"
# console: [action 1] players goto status=200 title='...' reqs=96 xhr=12
#          actions used: 1 stop_reason: HTTP 403 observed for https://www.fotmob.com/api/data/leagues?id=47 (fetch)

# Inventory (Swarm F2; offline artifacts only; generator script not retained)
# inputs: data_inventory.json, analysis_findings.md

# Read-only checks for this report (cwd .../opencode/fotmob)
uv run --no-sync python -X utf8 _extract_for_report.py   # raw/gzip/row counts, CDN rows, stat lists
uv run --no-sync python -X utf8 _verify_for_report.py    # HTML/__NEXT_DATA__ sizes, shotmap sums, events, probe log
uv run --no-sync python -X utf8 _verify2.py              # XHR list, robots log, pageProps SHA variants
uv run --no-sync python -X utf8 _verify3.py              # selected player rows, goal/card events, fixtures extras
```

Condensed output:

```text
players.html   1,449,957 B  gzip-9 151,670  __NEXT_DATA__ 1,288,801 B  gzip-9 120,985  scripts 55  pageProps(sort) sha256[:16]=33cee31b7772bcd3
teams.html     1,449,937 B  gzip-9 151,684  __NEXT_DATA__ 1,288,795 B  gzip-9 120,985  scripts 55  pageProps(sort) sha256[:16]=33cee31b7772bcd3
fixtures.html  1,449,806 B  gzip-9 151,705  __NEXT_DATA__ 1,288,868 B  gzip-9 121,012  scripts 55  pageProps(sort) sha256[:16]=33cee31b7772bcd3
match.html     1,206,577 B  gzip-9 161,730  __NEXT_DATA__   462,861 B  gzip-9  71,896  scripts 134 pageProps(sort) sha256[:16]=1f57c1bef56c20ed
shotmap team 9825  shots=11 xG=1.1936096465215087 xGOT=2.4564034156501293 isOnTarget=9  isBlocked=3 Goal=3
shotmap team 10260 shots=16 xG=2.838896116280556  xGOT=2.040949534624815  isOnTarget=12 isBlocked=6 Goal=2
events len 26  Counter({'Substitution': 9, 'Card': 6, 'Goal': 5, 'Comment': 2, 'AddedTime': 2, 'Half': 2})
playerStats len 40  with non-empty stats 31  player xG vs shotmap mismatches 0 (12 scorers)
probe: requests 96, xhr_count 12, by_status {200:79, blocked:12, 403:1, 302:1, 202:1, 401:1, failed/other:1}
       actions_count 1, saved_bodies 12, direct_data_fotmob_extra_fetches_performed 0
cdn: goals raw 99,616 gzip-9 7,709 rows 194 | expected_goals 203,975 / 16,063 / 400
     phys_tdc 242,267 / 21,919 / 469 | expected_goals_team 8,227 / 969 / 20 | home_attendance_team 8,139 / 937 / 20
     topstats 151,880 / 10,631 / 79 lists x 3 rows = 237
```

Quality gates: documentation-only change (one new Markdown file); `ruff format`, `ruff check`, `mypy`, `pytest` were **not run** — no Python, SQL, config, or test changed. `git status --short` showed unrelated pre-existing working-tree changes before this report; this report is the only file added by Swarm SE-07 (`?? docs/reports/v1-fotmob-research.md`). Index `docs/reports/README.md` intentionally untouched per brief.

## 12. Deviations and open items

- **Live browser evidence thin by design:** 1/5 planned pages (players initial load), 0/7 click targets, 0/4 CDN fetches in browser. Stop on first 403 `TURNSTILE_SILENT`. Teams/match/fixtures browser rendering, hash-tab URL, click-to-CDN path **unverified live**; their structure comes from plain-HTTP SSR captures. Direct CDN captures were made outside the browser; the UI's actual post-hydration request is inferred from `fetchAllUrl`/`StatLocation`, not observed.
- **F1 typo corrected:** F1 said `matchFacts.events` has 4 events. It is a dict with 4 keys (`ongoing`, `events`, `eventTypes`, `penaltyShootoutEvents`); `events` has 26 rows. This report uses the verified count.
- **`analysis_findings.md` missing** at write time; re-derived from `data_inventory.json` + raw captures (the same facts are now also summarised in `analysis_findings.md`). **No `topstats.headers.txt`:** topstats wire gzip 11,612 B is capture-reported; 10,631 B is recomputed local `gzip -9`. Wire gzip sizes for the four HTML pages (154,444 / 154,421 / 154,470 / 166,762 B) are likewise capture-reported only: all four saved headers are chunked with no `Content-Length`, so those five wire numbers appear in no saved artifact.
- **74/79 CDN leaderboards unmeasured:** five of the 79 full files captured (`goals`, `expected_goals`, `phys_tdc`, `expected_goals_team`, `home_attendance_team`) plus the separate top-3 `topstats.json`. Uniform shape presumed from `fetchAllUrl`; row counts, coverage, 404/renamed slugs, and sizes for the remaining 74 need measuring in F3. Four sampled files `Last-Modified` 2026-12-22 13:32:43 GMT, one 2026-12-21 21:40:42 GMT; per-category freshness cadence unknown.
- **One league, one season, one match:** other leagues, historical seasons, and match states (live, postponed, awarded, extra time, penalties, red cards) unsampled. Sample match had no ET/penalties, no own goals, no red cards.
- **`data.fotmob.com` robots 403 (capture-reported; no raw robots snapshot saved) / footer ToS unresolved** — owned by F0. See the robots provenance note in §4.1.
- **Unresolved semantics:** `StatValueCount` (Haaland 15 goals vs count 12); attendance denominator (`StatValueCount 7` with `MatchesPlayed 16`); referee `type:"unknown"`; `SubStatValue` meaning varies by category (`goals`: penalty goals; `expected_goals`: goals; `phys_tdc`: per-90; `expected_goals_team`: likely goals, unconfirmed). Do not document as certain.
- **Conflicts recorded, not fixed:** shotmap `isOnTarget` 21 vs team `ShotsOnTarget` 12; H2H all `finished:false` + date conflict; `firstUnplayedMatchIndex` off by one; `playerStats` rating 9.21 vs lineup/POTM 9.2; momentum 94 vs 92 points; duplicate `order 55`.
- **Absent from SSR / out of scope:** heatmap, pass network, standings rows, liveticker. No ADR, schema DDL, or tests added — deferred until after F0/WhoScored.

## 13. Risks and mitigations

| Risk | Likelihood / impact | Mitigation |
|---|---|---|
| Footer ToS may forbid "automatic services… systematic or regular use" despite robots Allow | Unknown / high | F0 written legal/operator decision; no ingestion until approved; preserve quote + robots snapshots; stop if denied |
| Cloudflare challenge expands from `/api/*` to HTML/CDN | Medium | Plain HTTP SSR only; stop batch on 403/429/challenge; no bypass/rotation; keep last good snapshot; WhoScored stays primary |
| `data.fotmob.com` reported 403 with no published robots rules (no snapshot saved yet) and may block bulk access | Medium | F0 approval; low counts (79/league/refresh, not per match); ETag conditional GET; log status codes |
| Schema drift (`buildId`, key renames, missing values, header changes) | High over time | Bronze raw + content hash + buildId; contract tests pinned to captures; fail loudly on shape change; schema version in Silver |
| Provider xG/model mismatch | Certain if mixed | Never blend/difference; provider-prefixed columns; record model/source per row |
| Identity errors from slugs, duplicate names, null `teamName`, string vs int ids | High if naive | Structured ids + UTC + round; slug opaque; validated crosswalk; unresolved = NULL; normalise match ids to string |
| Incomplete leaderboards (goals omits zero scorers; xG includes 0.0) | High if treated as full universe | Per-category row counts; no zero-fill; join on participant/team id; label coverage per category |
| Encoding defects from Windows tooling | Medium | UTF-8 everywhere (`-X utf8`, explicit encodings); fixtures include Groß, Ødegaard, Gyökeres, Hincapié, Guimarães, Zubimendi |
| Non-additive stats / mismatched on-target definitions | High if derived blindly | Store as reported; reconciliation tests allow possession + physical ±1–2 m exceptions; official on-target from team stats, not shotmap flag |
| Snapshot volatility (ratings, lineups, CDN TTL 60 s, HTML TTL 1 h) | Medium | Capture finished matches only; store `fetched_at`, ETag, Last-Modified; immutable snapshot key; latest view in Silver |
| Scope creep to heatmaps/pass networks/liveticker | Medium | Explicitly out of scope; no `/api/*`, `pub.fotmob.com`, or `table.fot.gz`; revisit only with written permission |
| Over-generalising from one league/match | Medium | F1 validation on EPL only; add contract fixtures for other leagues/ET/penalties before widening |
| Report/index drift | Low | Parent updates `docs/reports/README.md`; add ADR before F1 |

## 14. Reviewer checklist

- [ ] Every headline number in §3–§6 traces to a saved temp artefact and matches §10.
- [ ] Robots/ToS represented accurately and provenance labelled: `www` Allow `/` + disallow `/api/*` etc. (capture-reported; no raw robots snapshots saved); `data` robots reported 403 S3 AccessDenied; `pub` reported disallow `/`; footer notice quoted verbatim from the DOM snippet.
- [ ] No claim implies direct `/api/*` crawling, Turnstile bypass, or live verification of unexecuted clicks/pages.
- [ ] `matchFacts.events` described as dict (4 keys) with 26 event rows, not 4 events.
- [ ] "All stats in one request" answered separately for season pages (no full tables; 79 JSON) and match page (yes).
- [ ] WhoScored comparison framed as complementary; no cross-provider xG mixing; request counts labelled measured vs derived.
- [ ] Leaderboard sample rows preserve raw field names (`ParticiantId`) and UTF-8 names render correctly.
- [ ] F0 gate precedes all implementation phases; open items in §12 not silently resolved.
- [ ] Only `docs/reports/v1-fotmob-research.md` created by this task; no production `data/`, existing reports, or index files modified.
- [ ] Parent updates `docs/reports/README.md`/README links separately and decides on an ADR.

## 15. References

- Internal: `docs/reports/v1-phase1.0-probe.md` — WhoScored match-centre probe, four-match table (1,429–1,608 events, 41–42 player stat keys, no xG/xA).
- Internal: `docs/reports/v1-scraping-endpoint-matrix.md` — WhoScored endpoint matrix, xG filters, call budgets (team 81–90, player 15 slim / 84–87 full per stage), batching.
- Internal: `docs/reports/v1-scraping-atlas.html` — per-stage request table, 12-competition extrapolation (player 15/stage = 180), bandwidth trap.
- Internal: `docs/reports/TEMPLATE.md`, `AGENTS.md` — report structure, doc conventions, source-derived naming, gates.
- Temp evidence (not in repo): `probe/probe_report.md`, `probe/network_log.json`, `probe/bodies/players/*`, `data_inventory.json`, `analysis_findings.md`, `*.headers.txt`, `*.html`, `*.next.json`, `topstats.json`, `goals.json`, `cdn/*.json`, `_extract_for_report.py`, `_verify_for_report.py`, `_verify2.py`, `_verify3.py` under `C:/Users/Viren/AppData/Local/Temp/opencode/fotmob/` (no raw `robots.txt` snapshots are saved there).
- External (captured 2026-12-22; not re-fetched): `https://www.fotmob.com/robots.txt`; `https://www.fotmob.com/leagues/47/stats/premier-league/players`; `…/teams`; `https://www.fotmob.com/leagues/47/fixtures/premier-league?group=by-date&page=13`; `https://www.fotmob.com/matches/arsenal-vs-manchester-united/3c3mu0`; `https://data.fotmob.com/stats/47/season/36781/<stat>.json`.

## Appendix A — All 79 season stat categories (league 47, season 36781, snapshot 2026-12-22)

Base URL: `https://data.fotmob.com/stats/47/season/36781/`. P = player (`stats.players`), T = team (`stats.teams`); "File" is the URL slug.

| Order | Scope | Category | Header | File |
|---:|---|---|---|---|
| 1 | P | Top Stat | Top scorer | `goals.json` |
| 2 | P | Top Stat | Assists | `goal_assist.json` |
| 3 | P | Top Stat | Goals + Assists | `_goals_and_goal_assist.json` |
| 4 | P | Top Stat | FotMob rating | `rating.json` |
| 5 | P | Top Stat | Minutes played | `mins_played.json` |
| 6 | P | Physical Metrics | Top speed | `phys_ts.json` |
| 7 | P | Physical Metrics | Total distance | `phys_tdc.json` |
| 8 | P | Physical Metrics | Total sprints | `phys_sprints.json` |
| 9 | P | Physical Metrics | Distance per 90 | `phys_tdc_per_90.json` |
| 10 | P | Physical Metrics | Sprints per 90 | `phys_sprints_per_90.json` |
| 11 | P | Attacking | Goals per 90 | `goals_per_90.json` |
| 12 | P | Attacking | Expected goals (xG) | `expected_goals.json` |
| 13 | P | Attacking | Expected goals (xG) per 90 | `expected_goals_per_90.json` |
| 14 | P | Attacking | Expected goals on target (xGOT) | `expected_goalsontarget.json` |
| 15 | P | Attacking | Shots on target per 90 | `ontarget_scoring_att.json` |
| 16 | P | Attacking | Shots per 90 | `total_scoring_att.json` |
| 17 | P | Attacking | Touches in opposition box per 90 | `touches_in_opp_box.json` |
| 18 | P | Attacking | Accurate passes per 90 | `accurate_pass.json` |
| 19 | P | Attacking | Big chances created | `big_chance_created.json` |
| 20 | P | Attacking | Chances created | `total_att_assist.json` |
| 21 | P | Attacking | Accurate long balls per 90 | `accurate_long_balls.json` |
| 22 | P | Attacking | Line-breaking passes per 90 | `lbp_total.json` |
| 23 | P | Attacking | Expected assist (xA) | `expected_assists.json` |
| 24 | P | Attacking | Expected assist (xA) per 90 | `expected_assists_per_90.json` |
| 25 | P | Attacking | xG + xA per 90 | `_expected_goals_and_expected_assists_per_90.json` |
| 26 | P | Attacking | Successful dribbles per 90 | `won_contest.json` |
| 27 | P | Attacking | Big chances missed | `big_chance_missed.json` |
| 28 | P | Attacking | Penalties won | `penalty_won.json` |
| 29 | P | Defending | Defensive actions per 90 | `defensive_contributions.json` |
| 30 | P | Defending | Tackles per 90 | `total_tackle.json` |
| 31 | P | Defending | Interceptions per 90 | `interception.json` |
| 32 | P | Defending | Clearances per 90 | `effective_clearance.json` |
| 33 | P | Defending | Blocks per 90 | `outfielder_block.json` |
| 34 | P | Defending | Recoveries per 90 | `ball_recovery.json` |
| 35 | P | Defending | Penalties conceded | `penalty_conceded.json` |
| 36 | P | Defending | Errors led to shot | `error_lead_to_shot.json` |
| 37 | P | Defending | Possession won final 3rd per 90 | `poss_won_att_3rd.json` |
| 38 | P | Goalkeeping | Clean sheets | `clean_sheet.json` |
| 39 | P | Goalkeeping | Save percentage | `_save_percentage.json` |
| 40 | P | Goalkeeping | Saves per 90 | `saves.json` |
| 41 | P | Goalkeeping | Goals prevented | `_goals_prevented.json` |
| 42 | P | Goalkeeping | Goals conceded per 90 | `goals_conceded.json` |
| 43 | P | Goalkeeping | High claims per 90 | `total_high_claim.json` |
| 44 | P | Goalkeeping | Sweeper actions per 90 | `total_keeper_sweeper.json` |
| 45 | P | Goalkeeping | Penalty saves | `penalty_save.json` |
| 46 | P | Discipline | Fouls committed per 90 | `fouls.json` |
| 47 | P | Discipline | Yellow cards | `yellow_card.json` |
| 48 | P | Discipline | Red cards | `red_card.json` |
| 49 | T | Top Stat | FotMob rating | `rating_team.json` |
| 50 | T | Top Stat | Goals per match | `goals_team_match.json` |
| 51 | T | Top Stat | Goals conceded per match | `goals_conceded_team_match.json` |
| 52 | T | Top Stat | Average possession | `possession_percentage_team.json` |
| 53 | T | Top Stat | Distance per match | `phys_tdc_team.json` |
| 54 | T | Top Stat | Clean sheets | `clean_sheet_team.json` |
| 55 | T | Top Stat | Attendance | `home_attendance_team.json` |
| 55 | T | Top Stat | Squad value | `squad_value_team.json` |
| 56 | T | Attacking | Expected goals | `expected_goals_team.json` |
| 57 | T | Attacking | xG difference | `_xg_diff_team.json` |
| 58 | T | Attacking | Shots on target per match | `ontarget_scoring_att_team.json` |
| 59 | T | Attacking | Big chances | `big_chance_team.json` |
| 60 | T | Attacking | Big chances missed | `big_chance_missed_team.json` |
| 61 | T | Attacking | Accurate passes per match | `accurate_pass_team.json` |
| 62 | T | Attacking | Accurate long balls per match | `accurate_long_balls_team.json` |
| 63 | T | Attacking | Accurate crosses per match | `accurate_cross_team.json` |
| 64 | T | Attacking | Penalties awarded | `penalty_won_team.json` |
| 65 | T | Attacking | Touches in opposition box | `touches_in_opp_box_team.json` |
| 66 | T | Attacking | Corners | `corner_taken_team.json` |
| 67 | T | Attacking | Set piece goals | `_set_piece_goals_team.json` |
| 68 | T | Defending | xG conceded | `expected_goals_conceded_team.json` |
| 69 | T | Defending | Interceptions per match | `interception_team.json` |
| 70 | T | Defending | Tackles per match | `total_tackle_team.json` |
| 71 | T | Defending | Clearances per match | `effective_clearance_team.json` |
| 72 | T | Defending | Possession won final 3rd per match | `poss_won_att_3rd_team.json` |
| 73 | T | Defending | Set piece goals conceded | `_set_piece_goals_conceded_team.json` |
| 74 | T | Defending | Penalties conceded | `penalty_conceded_team.json` |
| 75 | T | Defending | Saves per match | `saves_team.json` |
| 76 | T | Discipline | Fouls per match | `fk_foul_lost_team.json` |
| 77 | T | Discipline | Yellow cards | `total_yel_card_team.json` |
| 78 | T | Discipline | Red cards | `total_red_card_team.json` |
