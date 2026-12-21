# scraping/ -- data collection

Three collectors: the news crawl (this folder), public APIs
(`api_based_scraping/`), YouTube (`video_scraping/`). Each subfolder has its
own `CLAUDE.md`. The news crawl is a supplement: **do not extend it unless the
owner asks.**

## News crawl

| file | what |
|---|---|
| `scrape.py` | the crawl loop: discover -> skip seen URLs -> fetch + parse -> score text inline (`verification/verify_text.py`) -> append JSONL -> merge into the corpus |
| `adapters.py` | per-outlet discovery and extraction rules. Read `design.md` before touching it or adding an outlet |
| `design.md` | outlet bake-off: which outlets were tried, rejected and why; postmortems of real bugs |
| `run_crawl.sh` | a long crawl in tmux |
| `export.py` | JSONL -> JSON array helper |
| `utility.py` | old counting helper, unused |
| `update_mycoast.sh` | the routine MyCoast update (see `api_based_scraping/`) |

```bash
python3 scraping/scrape.py --list-outlets
python3 scraping/scrape.py --outlets all          # resumable; URLs already in the corpus are skipped
```

## Rules

- **One corpus**: `data/news/news_scrape_results.json` is the source of truth,
  the seen-URL set and what every reader consumes. No per-outlet JSON.
- **The per-outlet JSONL in `scrape_data/<outlet>_flood.jsonl` is unmerged
  work**, not garbage: appended per article, merged into the corpus when the
  outlet finishes, then deleted. If one is left over, re-run that outlet; never
  delete it.
- `finalize()` merges, never overwrites, and **raises on a bad corpus read**
  (a silent fallback once wrote a handful of articles over the whole corpus).
  `load_corpus_sets()` raises for the same reason and is called once per crawl.
- Image ids: `occurrence_id = sha256(article_url + "\n" + image_url)[:24]`.
  Never hash the article URL alone (thousands of collisions), never add the
  image index back.
- Deliberately absent guards (do not add): `after < before` count checks,
  free-space checks, re-reading after the write.
- Image URLs are deduped across the whole corpus (the first article keeps it);
  captions describe the event, not the camera.
