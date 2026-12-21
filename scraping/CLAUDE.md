# scraping/ -- data collection

| folder / file | what |
|---|---|
| `video_scraping/` | YouTube (the main active pipeline, weekly cron) |
| `api_based_scraping/` | MyCoast, USGS STN, Wikimedia Commons, NAPSG photos |
| `update_mycoast.sh` | the routine MyCoast update: scrape -> dedupe -> metadata -> refresh |

Each subfolder has its own `CLAUDE.md`. The old news crawl is in
`news_legacy/`.
