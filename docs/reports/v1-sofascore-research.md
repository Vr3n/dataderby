# Sofascore research: access, API catalogue, spatial-data findings, and deferred integration plan

**Status:** complete; access blocked; production ingestion deferred, S0-gated. **Date:** 2026-12-23. **Scope:** target event `16363721` (Arsenal 3-2 Manchester United, `customId=KR`, `slug=arsenal-manchester-united`). **Decision:** no ADR yet; S0 approves source/transport/legal basis before S1. **SE-12 wrote only this report + helpers; made no live request; atlas and README/index links added in parallel.**
**Labels:** **LIVE** captured response/page; **LIVE-BLOCKED** refused/challenged; **STATIC-JS** cached bundle route/string, never called; **PUBLIC** desk research, unverified; **H** hypothesis. Static routes and `true` flags are not payloads. `temp/sofascore/` = `C:/Users/Viren/AppData/Local/Temp/opencode/sofascore/`.

## 1. Goal

Decide whether Sofascore can complement WhoScored in DataDerby v1 and separate observed facts from candidates. This offline synthesis of SE-01..SE-11 covers access/robots/sitemap/captcha, live API surface, 69 static-JS templates, target metadata, unverified shotmap/positional fields and coordinate hypotheses, fetch limits, WhoScored/FotMob comparison, and deferred S0-S4 schema/validation/budget plan. Done = every claim traces to a local artefact and no Sofascore match value is claimed available. **No Sofascore statistics, lineups, shotmap, average-positions, heatmap, momentum or win-probability payload was obtained.**

## 2. What changed / artifacts

| File | Change | Why |
|---|---|---|
| `docs/reports/v1-sofascore-research.md` | New report | Synthesis of SE-01..SE-11 for S0 |
| `temp/sofascore/report_build/verify_evidence.py` | Temp helper | Read-only evidence assertions |
| `temp/sofascore/report_build/validate_report.py` | Temp helper | Sections/links/size/hash checks |

SE-12 wrote only this report + helpers; atlas and README/index links added in parallel.

## 3. Executive answers

1. **Blocked:** match page -> **302 -> 200 `/captcha.html?redirectUrl=...`** Turnstile ("Verifying you are human…"); SE-01/SE-08 stopped. SE-04's 3 `context.request.get` calls got **403 Varnish JSON** 48 B. Zero `/api/v1/event/16363721` successes; zero match payloads.
2. **Live match data = metadata only:** 404 shell called `GET /api/v1/trending/events/IN/all` (200); target `events[7]`/53 gives identity, 3-2 (HT 2-1), finished, PL 26/27 R16, `hasXg/hasEventPlayerStatistics/hasEventPlayerHeatMap=true` flags (not values).
3. **API:** only observed base `https://www.sofascore.com/api/v1` (12 incidental calls; `api.sofascore.com` PUBLIC/unverified) + **69 STATIC-JS event templates**; schemas/params/auth unverified.
4. **Sitemaps:** `robots.txt` 200 browser (12,567 chars/193 lines; curl 403), 33 `*` Disallows, 155 sitemaps = 31 locales x 5 kinds; `/sitemap.xml` = **404 Next.js HTML** (140,552 chars, buildId `vT6enauo9Qrcx9NkXKLDF`); SE-08 saved 5 gzip/XML pairs; target absent from football index/shard `_47`, 46 shards undetermined.
5. **Verdict:** defer Sofascore; spatial/momentum potential **unverified**; WhoScored/FotMob remain verified alternatives; no practical availability claim until permitted capture.

## 4. Access, robots, sitemap and captcha observations

**robots/legal.** **LIVE** `GET /robots.txt` 200 `text/plain` headed Edge (curl earlier 403); `raw/robots.txt` 12,760 B disk (CRLF) = **12,567 chars/193 lines**. `Bytespider` -> `Disallow: /`; `*` -> **33 Disallow, 0 Allow, no Crawl-delay**: 9 archive rules `/*/2017-`..`/*/2025-`, `/images/share/`, `/standings/`, `/*/standings/`, 21 localized standings prefixes (`/hr/tablica/`, `/it/classifiche/`, `/es/clasificacion/`, `/de/tabelle/`, `/fr/classement/`, `/pt-pt/classificacoes/` etc.); **no rule mentions `/api/`, `/api/v1/`, `/football/match/`, `/sitemaps/`, `KR`, `16363721`** (target allowed; not a licence). **155 sitemaps** = 31 locales x 5 kinds (`main|events|players|teams|tournaments`), pattern `https://www.sofascore.com/sitemaps/{lang}_sitemap_{kind}_index.xml.gz`; 31 locales in `raw/robots.txt` (`ar, az, bn, cs, da, de, el, en, es, es-la, fr, hi, hr, hu, id, it, ja, nl, no, pl, pt, pt-pt, ro, ru, sk, sl, sr, sv, th, tr, zh`). 404 footer links only (`/terms-and-conditions`, `/privacy-policy`, `/cookies-policy`, `/accessibility`, `/gdpr-and-journalism`, `/impressum`); **legal pages not fetched**. PUBLIC SE-03 reports personal/non-commercial, anti-scraping/no-overload terms (2026-10-23), unverified, not legal advice.

**Sitemaps.** SE-01 `/sitemap.xml` **404 HTML** Next.js shell, **140,552 chars** (140,702 B), buildId **`vT6enauo9Qrcx9NkXKLDF`**, no target; hydration **97 network entries, 12 API calls**. SE-01 declared `ar_sitemap_main_index.xml.gz` navigation: 200 `application/octet-stream`, Chromium download, `page.goto` `Download is starting`, no body. SE-04 `context.request.get` on sitemap `.gz`, `_app-799ca574d4a81b28.js`, `/api/v1/event/16363721`: each **403 Varnish JSON** 48 B `{"error": {"code": 403, "reason": "Forbidden" }}`. SE-08 `page.expect_download`+`page.goto`: main **310 B->1,450 B XML**, **9 children** (4 indexes + 5 leaves); events **478 B->3,631 B XML**, **23 sport children** (by sport not date); minifootball **6,484 B->124,907 B XML**, **394 URLs**, 9-char tails, 612 alternates; football child third-level index **502 B->7,398 B XML**, **47 shards**; shard `_47` **235,755 B->6,801,686 B XML**, **1,645 URLs** `/football/match/{home-slug}-{away-slug}/{customId}`, tails 3-9 chars (3:10,4:34,5:49,6:15,7:429,8:245,9:863), **47,755 alternates/31 locales** (en 1,645; other 30 x1,537); target id/slug/reversed/`/KR`/`manchester-united` = 0. **Target not observed in any sitemap** (index/shard `_47` absent; **46 shards undetermined**); URL shape fits but inference. SE-08 **8/10 actions, 6 download requests, 5 gzip/XML pairs, 0 API requests/captures**; match phase 8/0; hashes in `se08/football_sitemap_analysis.json`/`football_shard47_analysis.json`.

**Captcha.** URLs `https://www.sofascore.com/football/match/arsenal-manchester-united/KR#id:16363721,tab=lineups` and `https://www.sofascore.com/football/match/arsenal-manchester-united/KR#id:16363721,tab=statistics` (probes used statistics form; fragment not sent). `GET /football/match/arsenal-manchester-united/KR` -> **302** -> **200** `/captcha.html?redirectUrl=...`; gzip 2,011 B, decoded **5,305 chars** (5,307 B LF; raw **5,475 B** CRLF), title `Sofascore`, `noindex, nofollow`, DOM `Verifying you are human…` (24 chars), tabs `[]`. Markers turnstile/Cloudflare/redirect; third-party Turnstile/challenge traffic, **0 match API calls**. Helper literals `API_URL='https://www.sofascore.com/api/v1'`, `POST /token/captcha` `{response: token, provider:'turnstile'}`, `sofa.captcha.token`, `sofa_captcha` **not called/solved/forged/replayed**. Stop on any gate (`302 -> captcha.html`, Turnstile, 401/403/429, Varnish 403 JSON, HTML for JSON); never bypass/forge/spoof/retry; HTTP 200 captcha = failure.

## 5. Live network requests and API catalogue

**Live probe.** SE-01 Patchright + Edge headed offscreen, one context/page, **4/12 actions**, **111 network entries** (`a01` 1,`a02` 97,`a03` 5,`a04` 8), **21 saved bodies = 1,854,371 B** (incl. 1,554,924-B challenge). No GraphQL/WebSocket. SE-04 **3 requests all 403**; SE-08 **0 API requests**, 0 captures. All 12 live calls came from the **404 app shell**; GET `fetch`, `application/json`, `access-control-allow-origin: *`; page headers `x-requested-with: 845ee5`, `referer: https://www.sofascore.com/sitemap.xml`, `accept-language: en-US`, Edge UA; no Cookie/Auth recorded. 11 responses `nginx`+`x-application-id: core`+`x-request-id`/ETag; `/country/alpha2` Varnish; observed, not required set/permission to spoof. `/static/manifest.json` (200, 471->1,140 B) non-API.

| # | LIVE GET `/api/v1/...` | Status | Enc->Dec B |
|---:|---|---:|---:|
| 1 | `/country/alpha2` | 200 | 184->184 |
| 2 | `/config/country-sport-priorities/country` | 200 | 628->2,128 |
| 3 | `/config/country-sport-priorities/country/IN` | 200 | 648->2,493 |
| 4 | `/sofascore-news/en/posts?page=1&per_page=12&categories=sport` | 200 | 2,987->9,303 |
| 5 | `/odds/providers/IN/web` | 200 | 1,168->11,167 |
| 6 | `/odds/providers/IN/web-dropping` | 200 | 36->16 |
| 7 | `/odds/providers/IN/web-featured` | 200 | 36->16 |
| 8 | `/odds/providers/IN/web-odds` | 200 | 446->1,070 |
| 9 | `/sport/19800/event-count` | 200 | 232->549 |
| 10 | `/branding/providers/IN/web` | **404** | 62->44 |
| 11 | `/event/newly-added-events` | 200 | 3,631->23,852 |
| 12 | `/trending/events/IN/all` | 200 | 38,603->245,738 |

Uses: geo-IP, sport priorities, news, odds providers, event counts, 404 branding, 268 ID tuples, 53 trending (**target `[7]`**). Keywords `shotmap/incident/lineup/momentum/averageposition/possession` = 0. **No `/event/16363721` API call in page context.**

**Catalogue.** `https://www.sofascore.com/api/v1` **LIVE**; `api.sofascore.com` PUBLIC/UNVERIFIED (never contacted); `img.sofascore.com/api/v1` STATIC-JS. **STATIC-JS `f_000006`** (73,319 B gz -> 246,581 B; SHA-1 `b63cf58d...`): **69/69 event templates**, no query/schema/auth/availability. Groups (full Appendix A): core `/event/{e}`,`/incidents`,`/statistics`,`/lineups`; shotmap 5; positional `/average-positions`,`/heatmap/{t}`,`/player/{t}/heatmap`; graph `/graph`,`/graph/momentum`,`/graph/sequence`,`/graph/win-probability`; plus player stats/ratings/votes, pregame/H2H, odds, live/media/AI, sport-specific/jersey, discovery. Related literals (15) cover season heatmap/shot-actions/pitches; **no `pass-network`, standalone `win-probability`, `pass-map`, `attack-map` or formation-coordinate route**; `pitches`/`playerPitches` **baseball**. **PUBLIC SE-03 (A/B/H, unverified):** public-only event paths `/event/{id}/win-probability` (B/H), `/event/{id}/pass-network` (H), `/tv/event/{id}/country-channels` (B); non-event candidates Appendix B; **THIRD-PARTY `datafc`** unverified.

## 6. Target match identity and metadata

**LIVE only from `GET /api/v1/trending/events/IN/all` -> `events[7]`/53 (`probe/target_event_from_trending.json`):** `id=16363721`, `customId=KR`, `slug=arsenal-manchester-united`, page `/football/match/arsenal-manchester-united/KR#id:16363721,tab=statistics`; `customId` independent of id/slug (`events[0]`: 16462559, `rgbszgb`); `startTimestamp=1797784200` = **2026-12-20T16:30:00Z**; `status={code:100,type:"finished",description:"Ended"}`; `winnerCode=1`; Arsenal **3-2** Manchester United, **HT 2-1**; home `{current:3,display:3,period1:2,period2:1,normaltime:3}`, away `{current:2,display:2,period1:1,period2:1,normaltime:2}`; Arsenal `id=42`,`ARS`,`#cc0000`, England; Man Utd `id=35`,`MUN`,`Man Utd`,`#ff0000`; PL `tournament.id=1`, **`uniqueTournament.id=17`**, category England id 1, sport Football id 1; `season={name:"Premier League 26/27",year:"26/27",id:96668}`; `roundInfo={round:16}`; `injuryTime1=2`,`injuryTime2=4`,`currentPeriodStartTimestamp=1797788097`,`lastPeriodEndTimestamp=1797787154`; **`hasXg=true`,`hasEventPlayerStatistics=true`,`hasEventPlayerHeatMap=true`**, `hasGlobalHighlights=true`,`detailId=1`,`correctAiInsight=true`,`correctHalftimeAiInsight=true`; `feedLocked=true`,`finalResultOnly=false`,`isEditor=false`. **Absent:** incidents, lineups/formations, player ids/ratings, stat values, shot coords, xG/xGOT numbers, goal-mouth, average positions, heatmaps, momentum/win-prob, odds prices. Trending summary, **not** `/event/{id}`; direct echo is S1 gate; `sofascore_tournament_id` (1) != `sofascore_unique_tournament_id` (17).

## 7. Match statistics, lineups, shotmap and positional field findings

**Status.** No LIVE payload for stats/lineups/incidents/shotmap/positions/heatmaps/graphs; all `[Gate]`. Static templates in §5. Unverified: direct `/event/{id}` header/venue/referee/attendance; stat formats/exact keys (`totalShotsOnGoal` ambiguous); lineup formation/players/shirt/position/starter-sub/embedded stats/x-y; incident IDs/score progression/own-goal/penalty/shootout/`footballPassingNetworkAction`; graph route/shape/sign/units/404; current `/win-probability` PUBLIC only. Pass-network/zones: no template/native feed.

**Shotmap** (`GET /api/v1/event/16363721/shotmap`): expected `{shotmap:[...]}`. Verify `id` unique numeric -> `sofascore_shot_id`, `shot_seq`, `incidentType`; `isHome`->side+`sofascore_team_id`; `player{id,name,shortName,slug,position,jerseyNumber}`, optional `goalkeeper`; assist only from shotmap/goal incident (`assist_source`), never fabricated; `time`, `addedTime`, `timeSeconds`, `periodTimeSeconds`, `reversedPeriodTime*`, verified period/shootout marker (never minute >90/120), score state from shotmap/incidents (`score_state_source`); raw `playerCoordinates{x,y,z}`, nullable `blockCoordinates`, nullable `goalMouthCoordinates`, `goalMouthLocation`, ignore `draw`; `xg`/`xgot` nullable finite 0-1, missing != 0, xgot=0 valid, xgot may exceed xg, coverage reported, `sofascore_xg`/`sofascore_xgot` isolated. Open raw enums: `shotType` outcome (`goal|save|miss|block|post|blocked-off-line`), `goalType` (`regular|penalty|own`), `situation` (`regular|assisted|fast-break|corner|set-piece|free-kick|throw-in-set-piece|penalty`), `bodyPart` (`right-foot|left-foot|head|other`). UI labels only (not raw mapping): outcomes **Missed, Post, Saved, Blocked, Blocked off line**; situations **Open play, Fast break, Set piece, Corner, Free kick, Assisted, Scramble, Throw-in set piece, Penalty, Shootout**; body parts **Head, Left footed (LF), Right footed (RF), Other body part**; goal zones **Low left, High left, Low centre, High centre, Low right, High right, Close left, Close right, Close high, Close left and high, Close right and high, Left, Right, High**; `Pen. #{shootoutOrder}`, xG/xGOT/xA.

**Coords (hypotheses).** B shotmap goal-relative: `playerCoordinates.x` distance from attacked goal line as % length (0 goal, 50 halfway), `y` lateral (100 = shooter's left touchline), `z`=0, both teams same frame; candidate canonical `pitch_x=100-raw_x`, `pitch_y=100-raw_y`. Goal mouth `x≈0`, y lateral, z height (public app constants ~posts 44.2/55.8, bar 42; blocked placeholder 19; not metres/spec). A avg/heatmap/rating-breakdown: 0-100 grid, x own goal 0 -> opponent 100, y 0/100 touchlines, 50 centre, decimal/int; orientation could team-relative/absolute (away 180)/y-flip. Heatmap `heatmap[]` vs wrapper `points[]`, team `playerPoints`/`goalkeeperPoints`, cloud or pre-binned; 30x20 design hypothesis: `grid_x=min(29,floor(pitch_x/100*30))`, `grid_y=min(19,floor(pitch_y/100*20))`. Proof: known goals land correctly, side x extents, GK near own goal, block frame, goal-mouth range, wide flank, heatmap centroid≈avg position; else canonical NULL/raw only, no isHome flip, no zero-fill, empty/404=no cells.

**Positional/maps.** Avg positions `/average-positions`: likely `{home:[{player,averageX,averageY,pointsCount}],away:[...],substitutions:[...]}` (PUBLIC A; wrappers snake_case); verify casing/period/coverage/pointsCount (underlying actions, not official touches)/bounds/orientation; returned rows only, no synthetic formation coords; PK `(m,p,period_code)`. Player heatmap `/player/{id}/heatmap`: likely `{heatmap:[{x,y}]}` 0-100 ints (PUBLIC A; wrapper `points[]`); verify cloud/grid, period, empty/404, orientation; **N+1 per player**. Team `/heatmap/{teamId}`: likely `{playerPoints,goalkeeperPoints}` (PUBLIC B/H). Rating breakdown `/player/{id}/rating-breakdown`: `{passes,dribbles,defensive,"ball-carries"}`, actions `playerCoordinates`/optional `passEndCoordinates`, `eventActionType` (`pass,cross,dribble,tackle,interception,clearance,ball-recovery,ball-carry`), `isHome`, `outcome` (missing=failure per public source), `keypass`, `isAssist`, `isLongBall`; no receiver id. **Pass network unsupported until verified:** absent from 69/related templates; dormant `datafc` parser expects `pairPasses[{player1,player2,passes,passesBack}]` no fetcher; passes lack receiver; goal `footballPassingNetworkAction[]` goals only; empty unless native pair-pass feed captured, verify semantics/no self-edges; pitches routes baseball. **Momentum** `/graph`/`/graph/momentum`: likely `{graphPoints:[{minute,value}],periodTime,periodCount,overtime*}`; minute DOUBLE fractional, positive=home hypothesis, 404 absent; proprietary pressure **not xG**; raw+signed stored, `/graph/sequence` unknown. **Win prob** `/graph/win-probability`: static/PUBLIC B, raw keys (home vs 3-way), units 0-1/0-100, minute/period/null unknown; current `/event/{id}/win-probability` PUBLIC B/H only; `/votes` fan voting; PK `(m,series_key,point_seq)`.

**Visualisation (offline).** Static HTML/SVG, no CDN/network; viewBox 1200x820, pitch `x=75,y=70,w=1050,h=680` (105x68 m @10px/m); `svg_x=75+dx/100*1050`, `svg_y=70+dy/100*680`; match view home right/away 180, team view selected right; label direction; renderer never mutates canonical. **Shots:** xG size `r=4.8+7.5*sqrt(xg)` (NULL 5px dashed ring); outcome shape+colour (goal circle, pen goal inner ring, OG diamond, saved hollow circle, blocked square, blocked-off-line slashed square, post hollow diamond, miss cross, other dashed ring); team colour+side/pattern; path only to verified block point; default excludes shootout unless toggled; accessible table always, missing origin "No location" not (0,0)/(50,50); summary/counts/xG coverage/reconciliation; goal inset only calibrated/unblocked/non-z19 else text `goalMouthLocation`. **Avg positions:** returned rows only, shirt label, GK dashed, collision offsets/leader lines, no dedupe, `pointsCount`=sample not GPS, synthetic baseline labelled. **Heatmap:** 1-2 players, non-zero 30x20 rects, opacity `0.10+0.75*intensity/max`, markings above, legend grid/max/active/all tracked actions not passes only, top-cell table, no zero grid. **Pass network:** verified nodes+edges only, width `1+7*completed/max`, arrows only directed, else empty-state. **Companions:** momentum "Attack momentum (proprietary index, not xG)"+table, omit if unknown; shot zones final third x>=66.67, lateral thirds 33.33/66.67, "Shot zones (final third, derived from shotmap)", shares sum 1±1e-6. **A11y/motion:** native labelled controls, SVG role=img+title/desc+tables, keyboard focus/pin/Esc/no trap, 4.5:1/3:1 contrast, >=24px touch, no required animation, reduced-motion static equivalent.

**Validation/reconcile.** Hard fail: gzip opens, `raw_sha256` matches, valid JSON object, HTTP 200, no HTML/challenge/error envelope; id echoes 16363721, team ids resolve, unique shot/lineup PKs, finite bounds, required side/team/orientation; reject batch no partial upsert. Reconcile: credited goals (excl shootout/UNK, OG rule verified)=header+goal incidents; shots/on-target/xG vs same-period stats; xG full coverage `abs(delta)<=0.05` PASS, `<=0.25` or partial WARN/REVIEW, `>0.25` FAIL/REVIEW; xGOT bounds/coverage only; statuses `PASS/WARN/REVIEW/FAIL/NOT_AVAILABLE`+coverage/definition; never overwrite source. Nulls: empty/404→zero rows/empty/NULL+flag; missing xG/keeper/assist/block/goal-mouth NULL; xgot may exceed xg, xgot=0 valid; `unrenderable_no_coordinates`; UNK excluded; 45+2 not flattened; open enums raw+versioned mapping. Orientation proven on >=2 matches/sides (goals/extents/GK/centroid). Heatmap x=0→0, x=100→29, y=0→0, y=100→19, counts sum, unique PK, positive per player-period, empty!=600 zeros. Replay same Bronze+versions identical; parse failure stays fetched/no refetch.

**Bronze.** Immutable gzip `data/bronze/sofascore/event_id=<sofascore_match_id>/<endpoint>/<captured_utc>.json.gz` (+ `site/` robots/sitemaps), manifest `sofascore_raw_artifacts`; exact decoded bytes, deterministic gzip mtime=0/no filename, atomic tmp→fsync→os.replace, never overwrite, `raw_sha256=SHA-256(decoded bytes)`+`gzip_sha256`/sizes, identical hash→no_change; sitemap gz keeps wire-gzip+decoded XML hash. Manifest records endpoint/URL/ids/params/status/headers/timestamps/ETag/hashes/versions/state. Crash order raw+hash→SQLite `fetched`→parse raw only→validate→DuckDB tx→`parsed`; quarantine challenge/HTML/403/third-party; no token/cookie logs; raw local/private/no commits.

**Silver** (`sofascore_*` ids/URLs/keys, never `source_*`, `raw_sha256` each row, `m=sofascore_match_id`, `p=sofascore_player_id`): `sofascore_matches(m)`; `sofascore_match_stats(m,team,period_code,stat_group_key,stat_key)`; `sofascore_player_match_stats(m,p,period,group,key)`; `sofascore_match_incidents(m,incident_seq)`; `sofascore_match_lineups(m,team)`+`sofascore_lineup_players(m,p)`; `sofascore_match_substitutions(m,sub_seq)`; `sofascore_match_shots(m,sofascore_shot_id; side/team, player/keeper/assist ids+assist_source, timing/period/score, raw origin/block/goal-mouth+canonical pitch_x/y+orientation_rule, raw outcome/situation/body_part+versioned codes/flags, nullable sofascore_xg/sofascore_xgot)`; `sofascore_average_positions(m,p,period_code)`; `sofascore_heatmap_cells(m,p,period_code,grid_x,grid_y)`; `sofascore_momentum`/`sofascore_win_probability(m,series_key,point_seq)`; `sofascore_attacking_zones(m,team,period,zone_scheme,zone_code)`; `sofascore_pass_network_nodes`/`_edges` (empty unless verified); `sofascore_team_season_stats`/`sofascore_player_season_stats`; `sofascore_raw_artifacts`. Source flags/units/rule versions per row; natural-key upserts in one tx; provider-prefixed xG isolated; views expose `xg_provider`/model/version.

## 8. What we can fetch versus what is blocked

| Target | Observed | Status |
|---|---|---|
| `robots.txt` browser/curl | 200 12,567 chars/193 lines; curl 403 | Browser fetch; preflight only |
| `/sitemap.xml` | 404 Next.js HTML; 97 entries/12 incidental API | Not a sitemap; never use |
| Declared `.gz` via navigation/download | 200; 5 gzip/XML pairs SE-08 | Worked for declared English sitemaps; shard `_47` only; target absent fetched |
| Declared sitemap/JS/event via `context.request` | 3/3 403 Varnish JSON 48 B | Blocked; rejected |
| 404 shell `/api/v1` | 12 calls (11x200, 1x404) incidental metadata | Live, not match data |
| Target match HTML | 302 -> 200 captcha, Turnstile; 0 tabs/0 API | **Blocked** (SE-01/SE-08) |
| Event API + sub-resources | `context.request` 403; never hydrated; 0 calls | **No payload obtained**; not available in practice |
| Approved Sofascore route | Not established | S0 approval + ADR + human-completed session or licensed API |

Robots allowance is not a licence. No Terms/API text fetched; PUBLIC ToS unverified, not legal advice. No raw redistribution/production use authorised.

## 9. Comparison to WhoScored and FotMob gaps

| Capability | WhoScored (verified) | FotMob (verified SSR/CDN) | Sofascore (potential; unverified) |
|---|---|---|---|
| Transport | 1 HTML `/Matches/{id}/Live/`, `matchCentreData`, 0 feeds | 1 SSR HTML `__NEXT_DATA__`, plain HTTP 200, 0 match calls | Turnstile-blocked; multi-resource JSON candidate (69 static routes), no payload |
| Stats/depth | 35 additive + 4 rate maps, 41-42 player keys, 1,429-1,608 events, 33-36 types, 84 qualifiers, 14 shot zones/team; no xG/xA | 47 team rows/41 keys x 3 periods; 40 players/31 stats, 65 keys; 26 incidents | Candidate stats/lineups/player endpoints; unverified; flags advertise xG/stats/heatmap |
| xG/spatial | No xG; events x/y/end/blocked/goal-mouth coords, qualifiers, 16 chalkboard filters | Team/player xG/xGOT/xA; 27 shots xG 4.0325/xGOT 4.497353; coords/type/situation; on-target 21 vs team 12 | Potential `{shotmap[]}` xG/xGOT, origin/block/goal-mouth, zone/outcome/situation/body part; schema/frame unverified, no capture |
| Positional/graph | Chalkboards/formation timeline; heatmaps/pass networks derived | No SSR heatmap/pass network (disallowed `/api/*`+`pub.fotmob.com`); momentum 94 vs 92 points, xT model | Potential avg positions, player/team heatmaps, rating-breakdown actions; static graph/win-prob; no pass-network template; shapes/frames/sign/units unverified |
| Season/metadata | 81-90 team or 15 slim/84-87 full player calls/stage; splits/per-90, attendance/venue/referee/weather code; no physical | 79 categories via 79 CDN JSON; physical metrics, stadium/referee/weather; rich lineups | Public season candidates only; standings web paths robots-disallowed |

**Conclusion:** Sofascore could add shot xG/xGOT + coords and goal-zone/situation labels, average-position shape, heatmaps/action maps, momentum/win-probability. None verified available. WhoScored event/chalkboard depth and FotMob one-request SSR remain verified alternatives; Sofascore stays deferred complementary, never a replacement or merged xG model.

## 10. Deferred integration plan (S0-S4)

**S0 gate (blocking):** written operator/legal approval of one legitimate route - official Sofascore API/data licence or sanctioned human-completed browser session for permitted passive capture. Archive fresh robots/legal pages/approval; ADR names source/transport/scope; allowlist/gate detector. Until then **no production scrape, scheduler, parallel live probe or Sofascore automation; no fabricated headers/tokens/cookies, no CAPTCHA solving**; no route -> `blocked_by_captcha_access_control`/defer. Stop on `/captcha.html`, Turnstile, 401/403/429, Varnish 403 JSON, HTML for JSON, repeated 5xx or robots conflict; keep evidence/alert; re-check robots each season/after 403. Capture only after structured finished status (kickoff +125 min, +10 min deferrals up to 3, timeout); no polling. Patchright headed offscreen, one context/page, one worker; validation 8-15 s jitter, 4-8 s after soak, floor 3 s; passive page-originated responses only.

**S1 metadata:** echo 16363721; verify slug/customId/kickoff/status/round/team ids; separate tournament 1 vs uniqueTournament 17; crosswalk via `(competition, season, round, kickoff_utc, home_team_id, away_team_id)` + normalised names + confirmed provider ids, never slug/name alone; unresolved NULL+report; no WhoScored `1983703` reuse; isolate xG. **S2 stats/incidents/lineups:** offline parsers; stat long PK unique+raw/unit; lineup 11 starters/side, one GK, bench/slots/unique ids, formation lines; score progression 3-2/HT 2-1; incident seq/subs; replay identical; no per-player loop if stats embedded. **S3 spatial:** orientation proven >=2 matches/sides; shots/goals/on-target/xG reconciled; 30x20 after cloud confirmation; momentum sign and win-prob shape/units verified; pass network empty unless native receiver-bearing feed; zones derived/labelled; no all-player sweep. **S4 scheduler/QA/views:** finished-only, one snapshot/endpoint/match, ETag/304, dedupe, budget stop/checkpoints/alerts, mocked gate stops batch, crash resume no refetch, coverage/null states, accessible offline views; parent updates docs/ADR/index.

**Budget/N+1 heatmaps:** assuming APIs work after S0: **core 5** (`details+incidents+statistics+lineups+shotmap`), `average-positions`=6, momentum=7, `graph/win-probability`=8. **Heatmaps N+1:** baseline 8+H -> **H=1:9, H=4:12, H=22 starters:30 calls/match** (5+H without win-prob=6/9/27; use 8-call baseline). Team heatmap/rating-breakdown/player-statistics add calls. Default **one home + one away player** then explicit cohort; no default 22-player loop. First approved session **<=3 matches, <=15 API calls**, stop at first gate. Count overhead (404 shell 97 requests/12 API; captcha 8/0 API). Matchday cadence for standings/season. No retry on 401/403/429/captcha/Varnish 403/HTML; transient timeout at most one delayed retry charged to budget; 5xx stop/defer.

**Tests:** offline/mocked matrix in §12; none asserts live schema, values, coverage, league coverage, full-squad cost or production availability.

## 11. Design decisions and rejected alternatives

**Decisions:** (1) Sofascore **deferred/complementary**, not replacement; (2) only trending metadata LIVE, every match endpoint/field unverified; (3) S0 approval + ADR before live access, page-context passive capture only, stop at gates; (4) immutable Bronze gzip + raw/gzip SHA-256 + replayable Silver, quarantine challenge/third-party; (5) raw+canonical coords+`orientation_rule`, unproven NULL/no promotion; (6) provider-prefixed xG isolated; (7) bounded heatmap/player-stat cohorts; (8) pass network/zones unsupported native until observed, shot zones derived/labelled.

**Rejected:** 404 calls/`hasXg=true` as match data; `api.sofascore.com` or hardcoded `x-requested-with: 845ee5`/cookies; parsing `/sitemap.xml` as XML or claiming target membership from pattern; 69 JS templates/wrapper snake_case as verified schemas; solving/automating Turnstile, `/token/captcha`, forged `sofa_captcha`/localStorage, proxy/host rotation/403 retries; assuming System B/A orientation, flipping on `isHome`, treating 30x20 as native; fabricating pass edges from avg positions/rating-breakdown (no receiver) or `/votes` as win probability; blending Sofascore xG with FotMob/Opta/WhoScored; replacing WhoScored/FotMob now; public ToS as local legal fact.

## 12. Test and evidence matrix

Docs-only; local artefacts/verifier pin these, none asserting live data.

| Check | Evidence | Result | Not asserted |
|---|---|---|---|
| robots/sitemap | `raw/robots.txt`, `raw/sitemap.xml` | 200 browser; 12,567 chars/193 lines; 33 `*` Disallows; 155 sitemaps=31x5; target allowed; `/sitemap.xml` 404 HTML 140,552 chars buildId `vT6enauo9Qrcx9NkXKLDF`, no target | Terms; XML content; future robots |
| SE-01/04 | `probe/network_log.json`, `challenge_evidence.json`, `se04_log.json` | 111 entries, 21 bodies/1,854,371 B, 4/12 actions, 12 API (11x200,1x404), 302->captcha 200, 0 target API; SE-04 3x403 Varnish 48 B | Match payload; other endpoints |
| Target metadata | `probe/target_event_from_trending.json` | 16363721/KR/slug; 42/35; 3-2 HT 2-1; finished 100; kickoff 2026-12-20T16:30Z; uniqueTournament 17; flags true; detailId 1 | Payload values/lineups/shots/positions |
| Static-JS/SE-08 | `cached_js_event_endpoints.json`, `se08/*.json` | 69 templates (5 shotmap, 3 positional, 4 graph), no pass-network/standalone win-prob/pass-map/attack-map, pitches baseball; 8/10 actions, 6 downloads, 5 pairs, main 9, events 23 by sport, minifootball 394, football 47 shards, shard47 1,645 URLs/47,755 alternates, target absent, 46 unfetched, 0 API | Schemas/availability; other shards |

## 13. Evidence commands and results

No live network command run by SE-12; existing commands not re-run.

```powershell
& C:/Users/Viren/codes/dataderby/.venv/Scripts/python.exe -X utf8 `
  C:/Users/Viren/AppData/Local/Temp/opencode/sofascore/report_build/verify_evidence.py
# 54/54 PASS (full checks in temp artefact; no network)
& C:/Users/Viren/codes/dataderby/.venv/Scripts/python.exe -X utf8 `
  C:/Users/Viren/AppData/Local/Temp/opencode/sofascore/report_build/validate_report.py
# Checks sections, links, fences, 25-40 KB, bytes/SHA-256.
```

SHA-256 (first 16): `raw/robots.txt` `149c1c383fbc63b0`; `raw/sitemap.xml` `0c5e0e0c984ffddc`; `raw/match_statistics_source.html` `30bbbf130f25bcc4`; `network_log.json` `7e9dea6457f71acb`. `ruff`/`mypy`/`pytest` **not run** (docs-only; no code/SQL/test changed).

## 14. Deviations and open items

- **Deviations:** no live network; SE-12 wrote only `docs/reports/v1-sofascore-research.md` (+ `report_build/` helpers); atlas and README/index links added in parallel; no production code/SQL/tests/data/ADR; S0 precedes implementation/ADR.
- **Accounting/limits:** `raw/robots.txt` 12,760 B on disk (CRLF) = 12,567 chars/193 lines; `raw/sitemap.xml` 140,702 B = 140,552 chars (older `sitemap_summary.json` 140,698; direct read 140,552); SE-01 interrupted after action 04, finalised offline; SE-04 403 not site-wide denial; only football shard `_47`/47 inspected, other 46 undetermined; English indices only; follow-up cap exhausted.
- **Open:** all schemas/fields/enums/xG scale/frames/goal-mouth/heatmap/momentum/win-prob/pass-network/zones/formation coords/direct `/event/{id}` metadata unverified; `hasXg=true` proves no value. No legal page fetched; PUBLIC ToS unverified/not legal advice; no approved route.
- **Decisions open:** licensed API or sanctioned human route or defer; sitemap discovery?; scope/cohort; graph/Maps routes; season/standings rights; freeze DDL/retention; parent index/README/ADR.

## 15. Risks and mitigations

| Risk | Mitigation |
|---|---|
| Turnstile/WAF/Varnish 403; challenge HTTP 200 | S0 approval; gate detector; stop without retry/bypass; defer; WhoScored/FotMob primary; re-check robots |
| Terms/automation restrictions | Legal/operator review; archive pages/robots; local/private raw; stop if denied |
| Coordinate/schema drift/orientation | Raw+canonical+rule; known-goal/GK/centroid checks; parser versions; NULL if unproven; replay |
| N+1 heatmaps / xG mixing | One home+one away first; caps/coverage; provider-prefixed xg_provider; no blend |
| Fabricated pass network; missing->0 | Empty unless native verified; derived zones labelled; missing!=0; bounds/no zero grid |

## 16. Reviewer checklist

- [ ] SE-12 wrote only `docs/reports/v1-sofascore-research.md`; atlas and README/index links added in parallel; SE-12 changed no ADR/source/data/other report; helpers under `report_build/`; labels intact; no Sofascore match value/coord/heatmap/graph presented as captured; no bypass; S0 precedes live work; HTTP 200 captcha treated as block.
- [ ] Target 16363721/KR/slug/42/35/3-2/HT 2-1/finished 100/PL 26/27 R16/kickoff 2026-12-20T16:30Z/uniqueTournament 17/flags/detailId 1; no slug/name-only joins or WhoScored 1983703 reuse; robots 200 12,567 chars/193 lines, 33 Disallow, 155 sitemaps; `/sitemap.xml` 140,552-char 404 HTML buildId `vT6enauo9Qrcx9NkXKLDF`; captcha/SE-08 counts/budget accurate; target absent fetched sitemaps; Appendix A 69 templates; no pass-network/standalone win-probability; pitches baseball; public candidates unverified.
- [ ] Spatial fields/System A-B/validation/visual spec, Bronze+`sofascore_*`, xG isolation, budgets/N+1 caps, S0-S4 tests, risks, links, 25-40 KB and bytes/SHA-256 handoff present; doc-only gates not falsely claimed.

## 17. References

- Repo: [`AGENTS.md`](../../AGENTS.md); [`TEMPLATE.md`](TEMPLATE.md); [`ADR 0001`](../adr/0001-local-only-sqlite-duckdb.md); [`v1-fotmob-research.md`](v1-fotmob-research.md); [`v1-fotmob-integration-plan.md`](v1-fotmob-integration-plan.md); [`v1-scraping-endpoint-matrix.md`](v1-scraping-endpoint-matrix.md); [`v1-phase1.0-probe.md`](v1-phase1.0-probe.md).
- Temp `C:/Users/Viren/AppData/Local/Temp/opencode/sofascore/`: `api_catalogue.md`, `shotmap_findings.md`, `integration_plan.md`, `api_findings_existing.md`, `public_research.md`, `plan_blueprint.md`, `shotmap_positional_blueprint.md`; `probe/` (`probe_report.md`, `network_log.json`, `cached_js_*`, `target_event_from_trending.json`, `robots_summary.json`, `sitemap_summary.json`, `challenge_evidence.json`, `se04_report.md`, `se04_endpoints.json`, `se04_target_event_record.json`, `se04_log.json`); `se08/` (`se08_report.md`, `sitemap_analysis.json`, `football_sitemap_analysis.json`, `football_shard47_analysis.json`, `se08_log.json`); `raw/` (`robots.txt`, `sitemap.xml`, `match_statistics_source.html`); `se08/sitemaps/`; `profile/Default/Cache/Cache_Data/{f_000006,f_000003}`; `datafc-*/datafc/sofascore/`.
- External (SE-03, not re-fetched): TacosScore, Browser Use, Crawlora, ToolzerHub, RapidAPI SportAPI7, Sofascore terms/news - PUBLIC/unverified, not legal advice.

## Appendix A - All 69 STATIC-JS event endpoint templates (`f_000006`)

Base `https://www.sofascore.com/api/v1`. **All STATIC-JS only, unverified live**; `${e}` = event id (16363721), other placeholders are JS arguments in shipped order. `newlyAddedEvents` alone overlaps LIVE 200. No query params/schemas/availability confirmed.

```text
 1 aiInsights /event/${e}/ai-insights/${t}
 2 aiInsightsPostmatch /event/${e}/ai-insights-postmatch/${t}
 3 aiInsightsUnlock /event/${e}/ai-insights-unlock/${t}/${r}
 4 allOdds /event/${e}/odds/${t}/all
 5 atBats /event/${e}/at-bats
 6 averagePositions /event/${e}/average-positions
 7 baseballTopPerformers /event/baseball/${e}/top-performers
 8 bestPlayers /event/${e}/best-players
 9 bestPlayersSummary /event/${e}/best-players/summary
10 betBoost /event/${e}/odds/${t}/boost
11 changeVote /event/${e}/change-vote
12 commentary /event/${e}/comments${"en"===t?"":`/${t}`}
13 cricketInnings /event/${e}/innings
14 currentlyRelevant /event/${e}/currently-relevant
15 details /event/${e}
16 esportsGames /event/${e}/esports-games
17 eventHighlights /event/${e}/highlights
18 eventNews /event/${e}/media/news
19 eventPosts /event/${e}/official-tweets
20 featuredMedia /event/${e}/media/summary/country/${t}
21 featuredOdds /event/${e}/odds/${t}/featured
22 footballPlayerShotMap /event/${e}/shotmap/player/${t}
23 gameLeaders /event/${e}/game-leaders
24 goalkeeperJersey /event/${e}/jersey/${t}/goalkeeper
25 goalkeeperShotmap /event/${e}/goalkeeper-shotmap/player/${t}
26 graphData /event/${e}/graph
27 graphDataMomentum /event/${e}/graph/momentum
28 graphDataSequence /event/${e}/graph/sequence
29 graphDataWinProbability /event/${e}/graph/win-probability
30 hasAdditionalOdds /event/${e}/odds/${t}/additional
31 head2Head /event/${e}/h2h
32 head2HeadEvents /event/${e}/h2h/events
33 head2HeadMeta /event/${e}/meta
34 incidents /event/${e}/incidents
35 lineups /event/${e}/lineups
36 liveMatchTracker /event/${e}/live-match-tracker/{language}/invert-teams/{invertTeams} (or /event/${e}/live-match-tracker when language/invertTeams not supplied)
37 livePlayTrackerSnapshot /event/${e}/live-play-tracker/snapshot
38 managers /event/${e}/managers
39 myPlayerOfTheMatchVotes /player-of-the-match/user/${e}/votes
40 newlyAddedEvents /event/newly-added-events
41 oddsChanges /event/${e}/odds/${t}/changes
42 pitches /event/${e}/atbat/${t}/pitches
43 playerHeatmap /event/${e}/player/${t}/heatmap
44 playerJersey /event/${e}/jersey/${t}/player
45 playerOfTheMatchVote /event/${e}/player-of-the-match/vote
46 playerOfTheMatchVoting /event/${e}/player-of-the-match
47 playerPitches /event/${e}/player/${t}/pitches/${r}
48 playerShotmap /event/${e}/player/${t}/shotmap
49 playerStatistics /event/${e}/player/${t}/statistics
50 pointByPoint /event/${e}/point-by-point
51 popularStreamEvent /event/popular-live-stream/${e}
52 prematchStandings /event/${e}/pregame-form
53 ratingBreakdown /event/${e}/player/${t}/rating-breakdown
54 series /event/${e}/series
55 shareDetailsImage /event/${t}/share-image/${e}
56 shotmap /event/${e}/shotmap
57 statistics /event/${e}/statistics
58 teamForm /event/${e}/team-form
59 teamHeatmap /event/${e}/heatmap/${t}
60 teamShotmap /event/${e}/shotmap/${t}
61 teamStreaks /event/${e}/team-streaks
62 teamStreaksOdds /event/${e}/team-streaks/betting-odds/${t}
63 tennisPower /event/${e}/tennis-power
64 tweets /event/${e}/tweets
65 umpires /event/${e}/umpires
66 vote /event/${e}/vote
67 votes /event/${e}/votes
68 weather /event/${e}/weather
69 winningOdds /event/${e}/provider/${t}/winning-odds
```

## Appendix B - Related literals and PUBLIC/non-event candidates

**Related literals in `f_000006` (STATIC-JS, 15; some repeat Appendix A):** `/event/${e}/atbat/${t}/pitches`, `/average-positions`, `/goalkeeper-shotmap/player/${t}`, `/event/${e}/heatmap/${t}`, `/event/${e}/live-play-tracker/snapshot`, `/event/${e}/player/{t}/heatmap`, `/event/${e}/player/{t}/pitches/${r}`, `/event/${e}/player/{t}/shotmap`, `/event/${e}/shotmap`, `/event/${e}/shotmap/{t}`, `/event/${e}/shotmap/player/{t}`, `/player/${e}/unique-tournament/${r}/season/${t}/heatmap/${n}`, `/player/${e}/unique-tournament/${r}/season/${t}/shot-actions/${n}`, `/player/${e}/unique-tournament/${t}/season/${r}/pitches/{n}/${a}`, `/unique-tournament/${e}/season/${t}/shot-action-areas/${r}${n?` (tail unclear). No pass-network/standalone win-probability/pass-map/attack-map/formation-coordinate route.

**PUBLIC SE-03 non-event candidates (never live-called):** search/schedule/live/tournament/team/player/season-stat paths in SE-03 §4.2; PUBLIC-only `/event/{id}/win-probability` (B/H), `/event/{id}/pass-network` (H), `/tv/event/{id}/country-channels` (B).
