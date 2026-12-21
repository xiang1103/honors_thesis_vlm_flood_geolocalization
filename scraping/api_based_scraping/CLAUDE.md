# api_based_scraping/ -- MyCoast and other public APIs

Photos with GPS and time from public APIs, New York State only (Census
boundary; `in_nyc` = the five boroughs). The preferred kind of photo source
(root `CLAUDE.md`). Records follow the static-image contract in the root
`CLAUDE.md` exactly.

| file | what |
|---|---|
| `mycoast_scrape.py` | MyCoast in depth: every ArcGIS field + each report's page on mycoast.org ("What is Flooded", description, local time, weather, tides) -> `data/mycoast_data/mycoast.json`, one row per REPORT, images nested |
| `gis_scrape.py` | four sources (MyCoast, USGS STN, Wikimedia Commons, NAPSG) with only their shared fields -> `data/gis_data/gis_flood_images.json`, one row per image. Same `record_id` as `mycoast.json`, so they join |
| `news_scrape.py`, `news_api_design.md` | superseded GDELT news approach. Not used; the notes explain why news APIs return no inline images |

```bash
./scraping/update_mycoast.sh      # ROUTINE: scrape -> dedupe -> metadata -> gis refresh; stops on first failure
python3 scraping/api_based_scraping/mycoast_scrape.py --no-pages        # API fields only, seconds
python3 scraping/api_based_scraping/gis_scrape.py --sources mycoast,stn # a subset; other sources' rows kept
```

Always finish with `update_mycoast.sh` (or run `verification/dedupe_mycoast.py
--apply` and `make_mycoast_metadata.py`): **a re-scrape restores deduped
images** and leaves metadata stale.

## MyCoast scope and gotchas

- Scope: `State = 'NY'`, report types Flood Watch + Storm Reporter
  (`STATE` / `REPORT_TYPES`). Check terms of use before collecting other states.
- The report page's byline names a private person: **never collect it**.
- **Recent API image URLs are temporary** (`mycoast.org/blueurchin-reportimages/...`
  404 within days). Both scrapers swap them for the permanent
  `cdn.mycoast.photos` original found on the report page and keep the old one as
  `api_image_url`. Unresolved ones are flagged `temporary_url` and counted in
  the log: that count must be 0.
- **Image renditions**: the API lists `-300x225` thumbnails, the page links
  the `-scaled` copy, the original has neither suffix. `photo_identity()`
  collapses them; `image_url` is always the original.
- `scrape_data/mycoast_pages.jsonl` is a page CACHE: keep it (rebuilding costs
  ~30 min of requests). `gis_scrape.py` reads it, so run `mycoast_scrape.py` first.
- Some reports have pre-2000 timestamps: treat those dates as unknown.
- `data/map_view/mycoast_points.csv` and `mycoast_ny_map.html` came from ad-hoc
  code not in the repo; write a script if they need regenerating.
