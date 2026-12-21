# news_legacy/ -- the news photo pipeline (LEGACY)

Flood photos from 29 news sites: crawl, street-view check, New York and
country labels, review site. **Legacy: kept working, not extended unless the
owner asks.** News photos rarely have street-view geometry and none can be
redistributed (agency-owned), so the project moved to MyCoast and YouTube.

Two news pieces stay elsewhere because active code uses them:
`verification/verify_text.py` (its flood vocabulary scores YouTube text too)
and `verification/dedupe.py` (its image fingerprinting serves YouTube and
MyCoast). Data paths are unchanged: `data/news/`, `data/map_view/`.

| file | what |
|---|---|
| `scrape.py` | the crawl: discover -> skip seen URLs -> fetch + parse -> text score (`verify_text.py`) -> JSONL -> merge into `data/news/news_scrape_results.json` |
| `adapters.py`, `design.md` | per-outlet rules; read `design.md` before changing an adapter |
| `run_crawl.sh` | a long crawl in tmux |
| `verify_images_vlm.py` | street-view yes/no per image -> `data/news/verified_images_news.json` |
| `filter_nyc.py` | New York subset -> `data/news/nyc_scraped_images.json` |
| `locate_articles.py`, `country_codes.py`, `compile_countries.py`, `make_iso_table.py` | which countries flooded, per article -> `data/map_view/` |
| `make_metadata.py` | `data/news/meta_data.json`; called at the end of scrape / verify / dedupe |
| `image_review_server.py`, `image_review_web/` | review site, port 8765 |
| `news_api_design.md` | why news APIs (GDELT etc.) were abandoned |

```bash
python3 news_legacy/scrape.py --outlets all                                     # resumable
python3 news_legacy/verify_images_vlm.py --workers 8 --device-map cuda:0
python3 verification/dedupe.py --dry-run && python3 verification/dedupe.py --apply
python3 news_legacy/image_review_server.py                                       # http://127.0.0.1:8765
```

## Rules and traps

- **One corpus**: `news_scrape_results.json` is the source of truth and the
  seen-URL set. `scrape_data/<outlet>_flood.jsonl` is UNMERGED work, not
  garbage: re-run that outlet to fold it in; never delete it.
- `finalize()` merges, never overwrites, and raises on a bad corpus read (a
  silent fallback once wiped the corpus); `load_corpus_sets()` raises too.
  Do not add count checks, free-space checks or re-reads after writing.
- Image id: `occurrence_id = sha256(article_url + "\n" + image_url)[:24]`.
  Never hash the article URL alone; never add the image index back.
- `verified_images_news.json` is the resume ledger: a verifier run after
  `dedupe.py` would re-add removed duplicates, so the verifier also skips
  same-pixel images (`sha_cache`, rows marked `reused_for_duplicate_image`).
- **Resume ignores the prompt** (owner): a new `PROMPT` does not re-score old
  rows; move the output file aside to start over.
- `dedupe.py --drop-near` is unsafe (dHash merges distinct charts / maps).
- AP's CDN answers 403 to our fetch: AP images cannot be re-scored locally.
- Review-site decisions live only in the browser's localStorage
  (`vlm-flood-image-reviews-v2`); review ids are namespaced
  (`sha256("human_review_v2\n" + article_url + "\n" + image_url)`) and do not
  join with `occurrence_id`. Join on `(article_url, image_url)`.
- The review site loads its stylesheet from `data_view_web/shared/styles.css`
  (owned by the main site).
