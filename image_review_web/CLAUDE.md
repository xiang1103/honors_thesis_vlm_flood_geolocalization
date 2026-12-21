# image_review_web/ -- news photo review site

Pages for `image_review_server.py` (port 8765, localhost only). Reads
`data/news/verified_images_news.json` (+ New York labels from
`nyc_scraped_images.json` when present) and shows each image with the model's
verdict, the New York judgement and a human decision. News is not being
extended, so this site is maintenance only.

- **Human decisions live only in the browser's localStorage**
  (`vlm-flood-image-reviews-v2`); there is no server copy. Export before
  clearing the browser.
- Review ids are `sha256("human_review_v2\n" + article_url + "\n" + image_url)[:24]`,
  deliberately different from the verifier's id. Changing the scheme orphans
  saved decisions (a one-shot migration exists for the v1 key).
- `data_view_server.py` / `export_site.py` reuse `styles.css` from here as the
  shared stylesheet.
