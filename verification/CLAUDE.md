# verification/ -- judging and cleaning

Scripts that LABEL data (they never filter; see root rules) and the dedupe
scripts, the only code that deletes rows.

| file | input -> output |
|---|---|
| `verify_text.py` | flood keyword score; used by the news crawl and, for its vocabulary, by the YouTube text score |
| `dedupe.py` | image fingerprints (sha256 of decoded pixels + dHash) shared by YouTube and MyCoast; as a script, removes exact-duplicate news images |
| `dedupe_mycoast.py` | removes exact-duplicate images in `mycoast.json`; also drops reports left with no image. Run after every MyCoast scrape |
| `verify_video_frames.py` | YouTube's 3 automatic frames per video -> `flood_visual` on each video (one plain "any flooding visible?" question); also `pick_free_gpu()`, used repo-wide |

```bash
python3 verification/verify_video_frames.py      # weekly cron step 2; only unanswered frames; freest GPU
```

## Rules and traps

- **`dedupe.py --drop-near` is unsafe**: dHash collides on low-contrast images
  (it merged distinct rainfall maps). Exact sha256 only.
- Fingerprints are cached in `data/image_hashes.json`, shared by both dedupe
  scripts and the YouTube scraper.
- The news-only scripts (street-view check, New York and country passes) are
  in `news_legacy/`. The street-view check has never been run on MyCoast / GIS
  photos (open work).
