# verification/ -- judging and cleaning

Scripts that LABEL data (they never filter; see root rules) and the dedupe
scripts, the only code that deletes rows.

| file | input -> output |
|---|---|
| `verify_text.py` | flood keyword score for news (`flood_score`, `flood_verified`); called inline by `scraping/scrape.py`; its vocabulary is reused for videos |
| `verify_images_vlm.py` | news images -> `data/news/verified_images_news.json`: street-view yes/no (`PROMPT`), local VLM by default, `--backend hf` = hosted, costs credits |
| `dedupe.py` | exact-duplicate news images (sha256 of decoded pixels) removed |
| `dedupe_mycoast.py` | same for `mycoast.json`; also drops reports left with no image. Run after every MyCoast scrape |
| `verify_video_frames.py` | YouTube's 3 automatic frames per video -> `flood_visual` on each video (one plain "any flooding visible?" question); also `pick_free_gpu()`, used repo-wide |
| `filter_nyc.py` | New York news subset -> `data/news/nyc_scraped_images.json` (rule over the article + VLM over each caption) |
| `locate_articles.py`, `country_codes.py`, `compile_countries.py`, `make_iso_table.py` | which countries flooded, per news article -> `data/map_view/` (secondary mentions count, by owner's decision) |

```bash
python3 verification/verify_images_vlm.py --limit 20 --device-map cuda:0   # try first
python3 verification/verify_images_vlm.py --workers 8 --device-map cuda:0
python3 verification/dedupe.py --dry-run && python3 verification/dedupe.py --apply
python3 verification/verify_video_frames.py      # weekly cron step 2; only unanswered frames; freest GPU
```

## Rules and traps

- **`verified_images_news.json` is the resume ledger**: pending = images not in
  it. A verifier run after `dedupe.py` would re-add the removed duplicates, so
  the verifier also dedupes at classify time (`sha_cache`: same pixels behind
  another URL reuse the verdict, marked `reused_for_duplicate_image`).
- **Resume ignores the prompt** (owner's decision): changing `PROMPT` or the
  model does not re-classify old rows; each row records its own prompt. To
  re-score everything, move the output file aside first.
- **`dedupe.py --drop-near` is unsafe**: dHash collides on low-contrast images
  (it merged distinct rainfall maps). Exact sha256 only.
- Fingerprints are cached in `data/image_hashes.json`, shared by both dedupe
  scripts and the YouTube scraper.
- AP's CDN answers 403 to our fetch: AP images cannot be re-scored locally.
- The street-view check has only been run on news images; MyCoast / GIS photos
  need an input path (open work).
- Two id schemes exist: the verifier's `occurrence_id` and the review site's
  namespaced id. Join on `(article_url, image_url)`, not on ids.
