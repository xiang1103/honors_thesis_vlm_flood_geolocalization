# Video scraping -- design

How the YouTube pipeline works and why. The rules (record format, what counts
as a flood video, download policy) are in the root `CLAUDE.md` and in
`CLAUDE.md` in this folder; this file explains the mechanics behind them.

## Why video

The dataset is street-level flood imagery for geolocalization. Dashcam and
phone video of driving or walking through a flooded street has Street View
geometry: camera at person or vehicle height, road in frame, facades passing.
News photos rarely do. Videos are collected for flood relevance; coordinates
are optional and New York is a label, not a filter.

## Pipeline

```
search.list   search plan (event windows -> geo circles -> flood term x NY place)
    |         every answer appended to scrape_data/youtube_searches.jsonl
videos.list   new ids + re-check of every stored video
    |
labels        video_signals.py: flood_text_score, in_ny / in_nyc
thumbnails    i.ytimg cover + hq1-hq3, fetched and fingerprinted
    |
data/youtube_videos.json         master, merged, newest first (+ metadata)
export_flood_videos.export()  -> data/youtube_flood_videos.json (is_flood())
verification/verify_video_frames.py  -> flood_visual (VLM on hq1-hq3)
```

Flood videos are then downloaded transiently for the shot scan
(`flood_depth_experiments/scene_split/`; weekly chain in `CLAUDE.md`).

## YouTube Data API v3 facts that shape the design

**Quota.** 10,000 units a day, reset at midnight Pacific. `search.list` costs
100 units per page (50 results, and in practice at most ~500 results per query
however far you page). `videos.list` costs 1 unit per 50 ids. Searching is the
scarce resource; enrichment is nearly free.

- Every search answer is cached the moment it arrives, so a crash or running
  out of quota loses nothing already paid for.
- **The search cache is the bookmark.** Paging is breadth-first: page 1 of
  every search, then page 2, and so on, down to `--pages` (default 10). Page
  N+1 uses the `next_page_token` stored on cached page N. A run that hits the
  budget stops; the next run of the same command carries on.
- **Walk, then re-walk, forever** (owner's design). Once no unfetched page
  remains, each run re-fetches cached pages oldest first, keeping relevance
  order. Page tokens are positions, not snapshots, so a re-walked page is that
  slot of the current ranking; new uploads that rank into a query's top ~500
  are caught on the next visit. A re-walked page that gains a token becomes
  walk work. A token YouTube rejects (`invalidPageToken`) is cached as an
  empty final page.
- **Reserve for `videos.list`.** Searches stop early enough to leave units for
  re-checking every stored video (`ceil(N/50)`) plus 1 unit per search page
  for the new ids it may return (`--max-units`, default 9,500).
- `data/youtube_videos.json` is keyed by `video_id`: a video found again is
  merged into its row. Which searches found it is only in the search cache.

**What `search.list` can filter.** There is no "flood" filter. Used: `q`
with the NOT operator (`-minecraft -roblox -fortnite`, best-effort) and OR
(`|`); `publishedAfter`/`publishedBefore` (upload date, not recording date);
`location` + `locationRadius` (only videos whose uploader set a location);
`relevanceLanguage=en` (a bias), `videoEmbeddable=true`, `type=video`. Not
used: `regionCode` (a market, not "filmed in"), `videoCategoryId` (one per
call; categories are scored afterwards instead).

**The search plan** (`search_plan()` in `youtube_scrape.py`), most specific
first so a run cut short has spent quota where it pays most:

1. Event windows: each day in `video_signals.NY_FLOOD_EVENTS` (Irene, Sandy,
   Ida, ...), uploads in the 7 days after.
2. Geo circles: `GEO_CIRCLES` (NYC, Long Island, Hudson Valley, Capital
   Region, Central NY, Western NY).
3. Grid: `FLOOD_TERMS` x `PLACE_TERMS`.

`--query` replaces the plan for ad-hoc runs; `--plan` prints it with its cost.

**API key.** `$YOUTUBE_API_KEY` or `YOUTUBE_API_KEY` in `.env`, sent as the
`X-goog-api-key` header, never in the URL, so it cannot leak into logs via a
`requests` error message.

## Thumbnails

`i.ytimg.com/vi/<id>/` serves, publicly and permanently: the cover
(`maxresdefault` / `sddefault` / `hqdefault` / `mqdefault`; the uploader may
have chosen it, often clickbait) and **automatic frames** `hq1.jpg`-`hq3.jpg`
(480x360) and `1.jpg`-`3.jpg` (120x90) at about 25/50/75% of the video. The
automatic frames are not chosen by the uploader, so they are the honest view.

- The cover URL comes from the API's `snippet.thumbnails`, which lists
  `maxres` only when it exists. A missing `maxresdefault.jpg` answers 404 with
  a grey `image/jpeg` placeholder; a content-type check alone would accept it.
- Every thumbnail is fetched and decoded (`dedupe.fetch_digests`, shared
  `data/image_hashes.json`); only those that decode are kept, so each has
  `image_sha256`. Exact repeats within a video are dropped (`hq2.jpg` often
  equals `hqdefault.jpg`); repeats across videos are reported, not dropped.
  Cached fetch failures are retried every run.

## Is it a flood video

Two stored signals, neither a filter; `export_flood_videos.is_flood()` applies
the rule (text >= 0.3 AND flooding seen in a frame AND available AND not AI by
text).

### Text: `score_flood_text` -> `flood_text_score`

Reuses `verify_text.py`'s `STRONG` / `WEAK` / `METAPHOR` so news and video
share one vocabulary, and adds (all in `video_signals.py`):

- `VIDEO_STRONG`: flooded street/road/subway/basement, driving through flood,
  cars stuck/floating, flood hashtags.
- `VIDEO_WEAK`: dashcam, storm drain, underpass, nor'easter, heavy rain...
  They support a strong hit, never replace one.
- `HARD_NEGATIVE` (score forced to 0): games, CG/toy floods, trailers and
  music videos, flood fill/light, flood insurance, real-estate tours. Matched
  in **title and tags only** -- in descriptions it zeroed real flood news
  (a station's clip mentioning insurance), so there it is a soft negative.
- `SOFT_NEGATIVE` (-0.15 each, max -0.45): compilations, "top N", "most
  shocking" -- usually real floods but with no reliable place or date. Also
  `PENALISED_CATEGORIES`: Film & Animation, Music, Gaming, Entertainment.
- Metaphor: -0.30 each ("a flood of memories" cancels its title hit).

Weights: title strong hit +0.45; tags +0.15; description up to +0.20 (up to 5
strong hits, after `clean_description()` strips boilerplate lines); weak terms
up to +0.10; the event named in the title and elsewhere +0.10.

`FLOOD_TEXT_THRESHOLD` = 0.3 is applied by readers, not stored, so changing it
needs no re-scrape. The matched terms are not stored either; re-run
`score_flood_text(title, tags, description, None)` to see them.

Limits: text says a video is ABOUT a flood, not that flooding is visible or
that the camera is at street level. The vocabulary is English only;
non-English titles score about 0 and are kept with that score.

### Visual: `flood_visual`

`verification/verify_video_frames.py` asks the local VLM one plain question
per automatic frame (`hq1`-`hq3`): "Is there any flooding visible in this
image? Answer with a single word: yes or no." The cover is excluded. `flood`
is true if at least one frame says yes. Thinking stays off. The scraper
carries `flood_visual` over on re-scrapes.

### AI-made videos

`ai_by_text()` drops videos whose title, tags or description mark them as AI
(generator names, "AI generated", `#aivideo`, "what if"), only for uploads
from `AI_TEXT_SINCE` (2024-01-01): earlier hits were all false.

### Known-flood-date signal (dropped)

A third signal matched the upload date to a known NY flood day (hand list +
busy MyCoast days). The owner dropped `flood_event_date` on 2026-10-07; its
leftover code has been removed.
`NY_FLOOD_EVENTS` stays: the search plan's event windows use it.

## Is it New York: `label_new_york`

Precedence:

1. **Coordinates**, if the uploader set a location: tested against the Census
   TIGER NY boundary and NYC boroughs (`gis_scrape.Regions`). Decides outright.
2. **Place names**, two tiers. Standalone names are NY wherever they appear
   (Brooklyn, Bronx, Staten Island, Far Rockaway, BQE, Long Island,
   Catskills...; a lookahead drops "Manhattan Beach", "Manhattan, KS",
   "Brooklyn Park, MN"). Marker-only names are also common words or places
   elsewhere (Queens, Jamaica, Rochester, Buffalo, Albany, and every MyCoast
   `place`): they count only with a NY marker (`NY`, `N.Y.`, `New York`,
   `NYC`), a standalone name, or a NY-only channel. Matched case-sensitively.
3. **Channel**: NY-only outlets (`NY_ONLY_CHANNELS`: NY1, News 12, upstate
   stations) mean NY; tri-state NYC stations (`TRISTATE_CHANNELS`: PIX11,
   ABC7NY, ...) mean NY only if the text names nowhere else.
4. **Elsewhere**: another state, a big non-NY city, a `, XX` state
   abbreviation or a common flood-news country, with nothing NY found, means
   `false`. Otherwise `null`.

`in_nyc` is true when coordinates fall in the city, or the text names an NYC
place or says NYC / New York City; false when only non-NYC NY places are
named; otherwise null.

Deliberately conservative: "Queens street flooding" with no other cue stays
null. A wrong `true` would poison a geolocalization evaluation set; a null
only costs recall.

## Coordinates

Only from the uploader's `recordingDetails.location`. A place name is never
geocoded: "Hollis, Queens" gives a neighbourhood centroid, not the camera.

## Playability and re-scrapes

- New videos that are not public, not embeddable, age-restricted, or an
  upcoming premiere are not written (`playable()`); the run log counts them.
- Stored videos are re-checked every run. One that has since gone keeps its
  row with `available = false`, so its labels survive.
- A re-scrape rebuilds each record from fresh API data in exactly the
  `VIDEO_FIELDS` shape, so trimmed fields cannot reappear.

## Open questions

- Calibrate the text threshold and the visual rule against hand labels
  (flood visible, street level, NY), sampled across score bands; also measure
  how often `in_ny` is null for videos that are in fact NY, and which plan
  stages pay (join the search cache's ids to the labels).
- Add `videoDuration=short|medium` to cut news shows and livestreams, at the
  risk of losing long dashcam drives?
- Search `videoLicense=creativeCommon` separately for a redistributable subset?
- Widen beyond NY? Only `PLACE_TERMS`, `GEO_CIRCLES` and `NY_FLOOD_EVENTS`
  are NY-specific.
- NY-only channel matching misses some channel titles (e.g. "WIVBTV" for
  WIVB Buffalo).
- Dashcam GPS overlays: OCR on frames could recover per-frame coordinates.
- `channels.list` country and NYC-specific visual cues (MTA signage, yellow
  cabs) as weak NY tie-breakers.
- Other video sources (Vimeo, TikTok, Facebook) only through official APIs,
  reusing `video_signals.py` and the same record format.
