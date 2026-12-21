# Phase 0 — Vector knowledge base prototype

The prototype will test whether a Persian question retrieves relevant passages in Qdrant and whether each passage can be traced back to its source.

## 1. Source selection

On 2026-12-21, we selected seven of the 61 Markdown documents produced by crawler version `0.1.0`. The sample covers three TGJU articles and four Estjt documents. The TGJU articles share pricing vocabulary but answer different questions. The Estjt documents add a checklist, a news article, a scanned form and a notice.

| # | Source ID | Original format | Topic | Reason for inclusion |
|---|---|---|---|---|
| 1 | [tgju-rag-004](../data/interim/phase-0/markdown/tgju-rag-004.md) | HTML | Gold and coin pricing formulas | Test retrieval of units, purity values and formulas from a numbered list. |
| 2 | [tgju-rag-006](../data/interim/phase-0/markdown/tgju-rag-006.md) | HTML | Gold pricing in Iran | Distinguish questions about market factors from questions about retail costs. |
| 3 | [tgju-rag-007](../data/interim/phase-0/markdown/tgju-rag-007.md) | HTML | Making charges and seller profit | Connect questions about invoice components to explanations and a worked example. |
| 4 | [estjt-rag-002](../data/interim/phase-0/markdown/estjt-rag-002.md) | DOC | Business license renewal | Retrieve individual requirements from a checklist with inconsistent heading levels. |
| 5 | [estjt-rag-040](../data/interim/phase-0/markdown/estjt-rag-040.md) | HTML | Union guidance on coin purchase invoices | Find the union’s guidance within a longer news article. |
| 6 | [estjt-rag-005](../data/interim/phase-0/markdown/estjt-rag-005.md) | Scanned PDF | Application form for «کارت کیفی» | Examine short field labels and instructions extracted across two pages by OCR. |
| 7 | [estjt-rag-008](../data/interim/phase-0/markdown/estjt-rag-008.md) | Image | Notice 10 on assembling and modifying gold items in workshops | Examine how OCR handles continuous Persian prose and a formal notice header. |

### Reproducing the selection

Use the seven IDs above as a fixed list. Match each ID to the [source register](SOURCE_REGISTER.csv) and open the corresponding Markdown file. All seven entries have `purpose=rag`, `permission_status=approved` and `access_route=crawl`. The original URLs match the register. The [crawl manifest](../reports/phase-0/crawl/phase-0-crawl-manifest.csv) records the source metadata and retrieval times. Live rates are outside the scope of this index.

The [OCR results](../reports/phase-0/ocr/phase-0-ocr-results.csv) show successful extraction for both scanned inputs. Both texts contain recognition errors. The topic for `estjt-rag-005` comes from the form heading because its `source_title` field is empty.

## 2. Text cleaning and validation

On 2026-12-21 we cleaned the seven documents with normalization version
`1.0.0`, Docling `2.159.1` and Docling Core `2.110.0`. We retained the existing
OneOCR output after a visual comparison of OCR engines. The
[reviewed corrections](../src/ingestion/cleaning/reviewed_ocr.yaml) map form
fields and notice clauses back to the original images and Markdown lines.
They apply only to the reviewed body hashes. A changed scan requires a new review.

The pipeline separates the YAML header, repairs source structure and checks
numbers and identifiers before parsing. Docling reads the repaired Markdown.
Persian normalization runs on text elements and individual table cells. It
uses Persian digits while retaining the decimal precision and mixed-script
form codes. Only duplicate prose within a section and page is merged.
Similar passages retain both texts. Dated and hypothetical price examples
carry context tags for retrieval.

### Running the cleaner

From the project root, with the crawl outputs available, run
`.venv/bin/python -m src.ingestion.clean_sources`. The
[entry point](../src/ingestion/clean_sources.py) defines `NORMALIZATION_VERSION`.
Increment it after editing cleaning rules or review data. Each revision has
its own directory under [cleaning](../data/processed/phase-0/cleaning).

The [index](../data/processed/phase-0/cleaning/index.csv) records UTC completion
times, versions and SHA-256 checksums. The initial 54 documents outside the
sample are deferred. New registered, approved RAG files are discovered
automatically. Use `--include SOURCE_ID` to enable a deferred document or
`--all` to include the full backlog. A matching version, input hash and output
hash skips conversion. A failed check logs the source ID and returns a nonzero
exit status. An unreviewed new OCR document does not inherit manual corrections.

### Result

All seven [Docling JSON files](../data/processed/phase-0/cleaning/v1.0.0)
passed validation. The renewal checklist retained all 13 items, both TGJU
tables retained their cells, and both scanned documents retained their two
page references. A repeat run skipped all seven documents.
Load each file with `DoclingDocument.load_from_json`. The original front
matter is stored under `body.meta.goldfx__source`. Item metadata contains
one-based inclusive `goldfx__lines`, section paths, page references where
available, and `goldfx__linearized` for tables.
