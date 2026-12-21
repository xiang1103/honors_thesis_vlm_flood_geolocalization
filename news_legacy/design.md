# News crawl: design and outlet bake-off

How the direct-from-outlet news crawl (`scrape.py` + `adapters.py`) works, why
each outlet is in or out, and the rules learned from real bugs. Read before
touching `adapters.py` or adding an outlet. The crawl is a supplement to the
MyCoast/API sources and is not being extended unless the owner asks.

## Product

One record per article in `data/news/news_scrape_results.json`: title,
outlet, date, url, text, `images: [{url, caption, source}]`, `videos`, plus
the text score fields. Key order is `FIELD_ORDER` in `scrape.py`, applied on
write. The **(image, caption) pair is the product**; a bare image list is
worth much less. Images are stored as URLs, never pixels (`--download-images`
exists but is off by default).

## Architecture

```
listing / tag / feed pages  -> article URLs          (discover(), per outlet)
fetch article (requests + desktop UA, retry/backoff; 403/404 logged and skipped)
  title/date  JSON-LD Article node, else og:title -> <h1> -> <title>
  text        trafilatura
  images      Adapter.images(): captioned <figure>s + body images, filtered
  videos      extract_videos()
score text inline (verification/verify_text.py score_record) -> JSONL -> corpus
```

Static HTML only: no JS rendering, no `data-src`-only lazy images, no CSS
backgrounds, no headless browser. Python env must have `trafilatura` and
`lxml_html_clean`; `bs4`/`feedparser` are deliberately not used.

## How outlets are chosen

Bot walls are rarely the problem; **discovery is**. Most outlets serve
articles to a plain `requests` GET, but few expose a static, paginated flood
index. An outlet is worth adding only if it has (1) a static index of flood
articles and (2) article pages whose images and captions are in static HTML.

Adapter shapes:

- **Custom classes** (`CBSAdapter`, `FoxAdapter`, `APAdapter`, `NBCAdapter`,
  `NPRAdapter`, `CNNAdapter`) for outlets with unusual discovery.
- **`TAG_OUTLETS` + `TagIndexAdapter`**: everything that is "paginated listing
  URLs + an article-URL regex" is a dict, not a class. Adding such an outlet
  is a config entry.
- **`RSS_OUTLETS` + `RSSAdapter`**: feed-only outlets (NYT, Washington Post).
- `IMAGE_OUTLETS` (`--outlets images`) excludes the text-only outlets
  (irishtimes, premiumtimes, washingtonpost).

### Notes per outlet that matter for the code

- **CBS** (primary by design): `/tag/{tag}/{N}/` is genuine HTML pagination,
  editorially tagged, clean `<figure>`/`<figcaption>`. Tags merged: `flooding`,
  `flash-flooding`, `tropical-storm`, `hurricane`, `landslide`,
  `severe-weather`; the last four are flood-adjacent and left for the text
  score to judge. Other tag names (`floods`, `flood`, `storms`, ...) 404. An
  occasional empty listing page is tolerated.
- **AP**: no `<figure>`; captions are in `<img alt>`. Naive `//main//img`
  returns recirculation photos of unrelated stories; real photos are in
  `div.RichTextStoryBody`. Hub pages only (~80 articles), deeper paging is JS.
- **NBC**: section fronts `/weather` and `/hurricanes`; article URLs are
  recognised by their `rcna` id.
- **Fox**: only `api/article-search?searchBy=tags` works; `offset`/`size` are
  ignored, so ~30 items per tag is a hard ceiling. Static category pages have
  no article links.
- **CNN**: only the news sitemap (last ~48 h). Its search API rejects every
  request ("missing request id").
- **NYT**: topic pages paginate statically but every article fetch 403s, so
  it is **feed-only**: the RSS item is the record (`fallback_record()`), with
  a real image + caption but only a ~150-char summary as text.
- **Washington Post**: site times out for datacenter clients; feed has no
  media, so feed-only and text-only.
- **FloodList**: a flood-only site that **stopped publishing in May 2024**.
  It is an archive: crawl it with the date window off, or `--since-days`
  discards almost everything. Largest single image source.
- **Irish Times**: yields nothing (figures carry no static `<img>`, and the
  tag surfaces old articles). Kept in the registry but a dead end.
- **Premium Times**: mostly text; kept for geographic coverage.
- Single-page outlets (independent, toi, abcau, aljazeera, straitstimes,
  insideclimate, ...): "load more" is JS, so one static page is all there
  is. Kept for source diversity, not volume.

### Rejected, so they are not retried

| outlet | why |
|---|---|
| Reuters | 401 on every request |
| Bloomberg, The Hill, Axios, AccuWeather, Mongabay, NDTV, Firstpost, phys.org, France24, news.com.au, Sky News | 403 bot wall, full browser headers did not help |
| Euronews | 406 |
| WSJ | 401 everywhere; RSS feed stale |
| Dawn, SCMP, DW, Yale Climate, ABC News (US), BBC, Reach plc (Mirror, Metro, ...) | no static flood index found |
| The Hindu, Deccan Herald, Indian Express, Arab News, Gulf News, SMH, Stuff, AllAfrica, UPI, ScienceDaily, Bangkok Post, The Star (MY), TIME | index is JS-rendered: zero article links in static HTML |
| Christian Science Monitor | article links redirect to a login |
| AP sitemap (as a volume route) | sub-sitemaps hold one 2006-era URL each |

(Newsweek's `/topic/flooding` 406s, but its `/weather` section works and is in.)

## Discovery rules

- **Page 1 is fetched from its own URL**, never `/page/1/`; most sites 404 on
  the explicit form.
- **Stop on pages with no *new* links**, not no links. A JS-paginated site
  serves page 1 again for every `?page=N`.
- **Merged indexes are not chronological.** Each tag restarts at today, so
  the `--old-streak` early stop would cut off every later tag. Adapters
  declare `chronological`; the early stop applies only when it is true (CBS
  and AP are false).
- **Never advertise Brotli** (`Accept-Encoding: br`): `requests` cannot decode
  it here, and lxml then "finds" zero links on a fine page.
- **A zero-link result is not proof an outlet is dead.** Look at the actual
  hrefs first; a bad regex (e.g. anchored on `/$` after the trailing slash was
  stripped) looks identical to a dead site.
- `--limit` truncation and date-window exhaustion look the same in the
  summary. Compare the "(total N)" discovery line with "N new articles to
  fetch" per outlet; FloodList was once silently cut this way.

## Image extraction rules

All in `adapters.py`; each came from a real, silent bug:

- **Two passes**: captioned `<figure>`s document-wide first (the lead photo is
  often outside the body container), then body-scoped images; deduped by URL.
  If `body_xpath` matches nothing, fall back to `//body`.
- **`is_recirculation()` stops at the article body** (`stop_at`). Walking
  higher hit layout wrappers like `page__body--with-sidebar` and rejected
  every photo on PBS.
- **A `<figure>` with a `<figcaption>` of at least `MIN_CAPTION` chars is
  trusted**: the class heuristic is skipped. Only the promo-link test (image
  linked to a different article) still applies; it has no false positives.
- **`caption_for()` fallback**: a nearby element whose class contains
  `caption`/`cutline`/`media-desc`, excluding `byline` (else the reporter's
  name becomes the caption). Labels like `Caption:` / `Photo:` are stripped;
  boilerplate in a caption slot (`RELATED:`, `Click to play video`, sponsor
  lines) is rejected.
- **A proximity caption is only claimed from a block with exactly one
  `<img>`.** Otherwise a CNA site icon got real flood captions. A right
  caption on a wrong image is silent corrupt supervision.
- Junk URLs (icons, logos, sprites, CMS `/theme/` `/themes/` `/chrome/` `/ui/`
  paths) and images declared under 200 px are dropped.
- **Audit the output, not just the extractor.** The bugs above were found by
  scanning collected data (URL shapes, duplicates, dates), not by
  spot-checking a few articles.

## Videos

`extract_videos()` tries four sources in order of metadata quality, because
outlets disagree: JSON-LD `VideoObject` (Fox; ISO-8601 duration ->
`duration_s`), `<video>`/`<source>` with `poster` (CBS), `og:video`, then
`<iframe>` from an allowlist of video hosts. The recirculation filter applies.

## Dates and window

Date from JSON-LD `datePublished`, else `article:published_time`, else
`<time datetime>`, with a plain `YYYY-MM-DD` regex as the last fallback
(offsets like `-0400` break `fromisoformat` on older Pythons). `--since-days`
(default 365) keeps only in-window articles; `--old-streak` (default 40)
stops a chronological outlet after that many consecutive old articles.

## Flood relevance: no LLM at crawl time

`verify_text.score_record()` is a zero-token heuristic (flood-term density
over title, text and captions) that writes `flood_score` and
`flood_verified` on every record; nothing is dropped, so the threshold stays
tunable. On short bodies (under 60 words, e.g. feed summaries) one flood term
in the headline plus one in the body is enough. CBS's tag is human-curated,
so an LLM per article was judged not worth the cost; on a validation crawl
the heuristic's few rejects were genuinely marginal.

Note: a caption saying "street" describes the event, not the camera. Street
view geometry is judged by the image verifier, not by this score.
