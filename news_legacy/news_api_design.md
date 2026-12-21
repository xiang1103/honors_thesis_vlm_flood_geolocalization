# News APIs: why they were abandoned

Notes from an early approach that found flood articles through the GDELT DOC
2.0 API, then fetched each article for text and images. It was replaced by the
direct outlet crawl (`news_legacy/scrape.py` + `adapters.py`, see
`news_legacy/design.md`) and its code has been removed. Kept for the findings
below, so they are not re-derived.

## No news API returns inline images

GDELT, NewsAPI, GNews and Mediastack all return exactly **one** lead
(OpenGraph/social) image per article, never the photos inside it. The paid
ones also truncate article text to ~200 characters, so the page has to be
fetched anyway. The image problem lives on the article page, so switching
discovery API changes nothing. Getting (image, caption) pairs means parsing
each outlet's own HTML, which is what the direct crawl does.

## Other findings still worth knowing

- **Query by topic, not keyword.** `query="flood"` matched "flood of demand"
  stories. GDELT's theme `theme:NATURAL_DISASTER_FLOOD` returned real flood
  events. An editorially tagged outlet index (e.g. CBS `/tag/flooding/`)
  solves the same problem without an API.
- **trafilatura is for text, not images.** It keeps only images inside the
  main-content block it detects, and in practice dropped nearly all inline
  photos (one page had 33 `<img>` and it emitted none). Images need a custom
  extractor.
- **Two kinds of missing image.** (A) The URL is in the static HTML but a
  parser discarded it: fixable with a better extractor. (B) The URL is not in
  the static bytes at all (JS-rendered page or a bot stub): only a headless
  browser helps, which is out of scope.
- **Related-article thumbnails** sit next to the real photo. Drop images
  inside `<nav>/<aside>/<footer>/<header>` and images wrapped in a link to
  another page; a link to an image file is a lightbox and is kept.
- **GDELT rate-limits hard** (about one request per 5 s, then 429s and
  connection timeouts). Retrying in a tight loop makes it worse; wait minutes.
- **Wire stories repeat across domains** under different URLs; URL dedupe
  does not catch them. A normalized-title dedupe would.
