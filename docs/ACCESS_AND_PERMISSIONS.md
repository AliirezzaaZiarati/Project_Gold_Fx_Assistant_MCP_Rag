# Access and Permissions

Last updated: 2026-12-16

## Permission basis

This project is intended solely for educational purposes and has no commercial intent. All collected pages were publicly accessible and have not been used for commercial purposes. The instructor reviews the selection at the final presentation. Every selected URL is listed in [`SOURCE_REGISTER.csv`](SOURCE_REGISTER.csv) with `permission_status` and a link back to the matching section below.

## Sources

### TGJU (`tgju`)

- **Site:** <https://www.tgju.org>
- **Use:** current gold and currency rates for the rate tool; a few domain pages for RAG.
- **robots.txt (checked 2026-12-16):** crawling is allowed except under `/events/`, `/channel/`, `/shop/`, `/product/`, `/market-info/`, `/market-shop/`, `/en/`, `/cgi-bin/` and `/cdn-cgi/`. The project does not crawl those paths.
- **Reuse:** rates are stored with source, unit and retrieval time, and presented as source-reported values, never as personal quotes.

### Estjt (`estjt`)

- **Site:** <https://www.estjt.ir>
- **Use:** gold and jewelry notices and domain information for RAG; rates where shown.
- **robots.txt (checked 2026-12-16):** the file exists but is empty, so no paths are restricted.
- **Reuse:** before using a notice, check whether it was syndicated from another publisher. If so, record the original publisher, or skip the notice.

## Crawl rules

- Crawl only URLs listed in `SOURCE_REGISTER.csv` with `permission_status = approved`.
- Send at most one request every 3 seconds per site.
- Identify the crawler with the User-Agent `gold-fx-phase0-crawler/0.1`.
- Collect no personal data: no names, phone numbers or emails of individuals, and no comments sections.

## Fallback

If a site is unreachable or blocks the crawler, an approved snapshot or the shared timestamped fixture is used. The substitution here, with its date and reason Recorded here.

| Date | Source | Reason | Substitute used |
| ---- | ------ | ------ | --------------- |
| —    | —      | —      | —               |
