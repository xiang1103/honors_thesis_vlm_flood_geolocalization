# data_view_web/ -- the main website

Pages served by `data_view_server.py` (port 8768, localhost only) and
published as a static copy by `export_site.py` + `deploy_site.sh`.

| page | files | shows |
|---|---|---|
| `/` | `index.html`, `app.js`, `gis.css` | MyCoast photos (rows of `gis_flood_images.json`) |
| `/shared/styles.css` | `shared/styles.css` | stylesheet of every page; the legacy news review site loads it too |
| `/videos.html` | `videos.html`, `videos.js` | valid flood videos: shots, frames, VLM depth answers C1-C5, social-view marks |
| `/annotate.html` | `annotate.*` | people label the water depth (cm) of social-view shots |
| `/depth_test.html` | `depth_test.*` | geometry depth on the test set; published with its images on R2 (`geo/`), local server serves them under `/geo` |
| `/api/labels` (published) | `functions/labels.js` | Vercel Function storing annotations in Upstash Redis |

The server builds each page's data from `data/` and `scrape_data/` with its own
loaders; `export_site.py` reuses them, so the published copy matches the local
one. Restart the server after a new scrape (it reads `youtube_videos.json` at
start-up); the shot ledger and depth run are re-read when they change.

```bash
python3 data_view_server.py              # http://127.0.0.1:8768
DRY_RUN=1 ./deploy_site.sh               # export + list frame uploads, publish nothing
./deploy_site.sh                         # export -> frames to Cloudflare R2 (rclone) -> Vercel (npx vercel@60.1.3)
```

`deploy_site.sh` needs the `R2_*` and `VERCEL_*` keys in `.env`; it is the last
step of the weekly cron. Frames go up before the site, so a page never points
at a missing frame. `export_site.py` refuses to write into a folder without its
marker file (protects against a wrong `--out`).

## Rules and traps

- **Read-only, except annotations.** Review decisions were removed from these
  pages by the owner.
- **Annotation labels**: shared, last write wins, every change also logged;
  anonymous and open (owner: no name, no passcode). Locally stored in
  `scrape_data/annotate/`, published in Redis (hash `depth_labels`, list
  `depth_labels_log`); the two are not synced. **The validation rules exist
  twice**, `clean_label()` in the server and `cleanLabel()` in
  `functions/labels.js`: change both.
- Security headers: `script-src 'self'` (no external scripts, so YouTube's
  iframe API is not loaded) and `referrerPolicy: no-referrer` site-wide. The
  YouTube player iframe sets `strict-origin-when-cross-origin` itself; without
  a referrer YouTube shows Error 153.
- Annotate plays exact shot ranges by sending seekTo / pause to the player
  over postMessage, because embed `start=` / `end=` take whole seconds.
- Images load from their remote URLs in the browser; Python never downloads
  them for the site.
