# **Phase 0 Crawling and OCR Scripts Report**

## **1. Overview**

The content of each valid source in `docs/SOURCE_REGISTER.csv` (83 rows) was converted into a Markdown file with front matter. Each source was routed to the appropriate processing path based on its `content_type` (`html`, `image`, `doc`, or `pdf`) and `pdf_type`. Sources without directly extractable text (images and scanned PDFs) were processed using OneOCR on Windows.

**Final output: 61 Markdown files** in `data/interim/phase-0/markdown/`.

- 22 rows were excluded from RAG ingestion: 15 rows with `purpose=rate` and 7 rows with `permission_status=pending`.
- 61 rows were crawled: 26 HTML, 30 image, 3 DOC, and 2 PDF.
- Results: 29 `ok` (26 HTML, 3 DOC) and 32 `ok_ocr_pending` (30 image, 2 PDF). No `failed` or `needs_review` statuses.
- OCR: All 32 rows were successfully processed (`ok`), with 53,749 characters of text extracted.

## **2. Execution Environment**

| Task                                      | Environment                                       | Reason                              |
| ----------------------------------------- | ------------------------------------------------- | ----------------------------------- |
| Script development, testing, and crawling | Linux (`uv`, `.venv`)                             | Code review and offline testing     |
| Legacy `.doc` conversion                  | Linux with LibreOffice (`libreoffice --headless`) | Alternative to Word COM on Windows  |
| Image and PDF page OCR                    | **Windows + OneOCR**                              | OneOCR is only available on Windows |

**Transfer between systems:** Code and manifests were synchronized through Git, while `data/raw/phase-0/` and `data/interim/phase-0/markdown/` (both Git-ignored) were transferred via USB. The OCR script was executed on Windows, and the resulting Markdown files were transferred back to Linux.

## **3. Scripts and Their Responsibilities**

All scripts are located in `src/ingestion/`.

| File                        | Responsibility                                                                                                                                       | Input                                     | Output                                                                        |
| --------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------- | ----------------------------------------------------------------------------- |
| `inspect_register.py`       | One-time inspection of table headers and values                                                                                                      | `docs/SOURCE_REGISTER.csv`, configuration | `reports/phase-0/crawl/phase-0-register-inspection.md`                         |
| `crawl_sources.py`          | **Main orchestration script:** filters rows, selects the appropriate module, optionally uses ThreadPool, and writes the manifest                     | Register, configuration                   | `phase-0-crawl-manifest.csv` + files under `data/`                             |
| `crawlers/html_crawler.py`  | Extracts main HTML content into Markdown (CSS selectors → `trafilatura` → `needs_review`)                                                            | HTML row                                  | `data/interim/phase-0/markdown/<source_id>.md`                                |
| `crawlers/image_crawler.py` | Downloads article images, filters by size and logo detection, and removes duplicates                                                                 | Image row                                 | `data/raw/phase-0/<id>/images/img-NNN.jpg` + stub with `ocr_status: pending`   |
| `crawlers/doc_crawler.py`   | Processes `.docx` using `mammoth`; converts `.doc` using LibreOffice/Word COM → Markdown                                                             | DOC row                                   | `data/raw/phase-0/<id>/original.doc` or `original.docx` + Markdown              |
| `crawlers/pdf_crawler.py`   | Extracts text from digital PDFs using `pymupdf4llm` with quality checks; renders scanned PDF pages as PNG images                                     | PDF row                                   | `data/raw/phase-0/<id>/original.pdf`, `pages/page-NNN.png` + Markdown or stub |
| `crawlers/common.py`        | Data structures (`SourceRow`, `CrawlResult`), register validation, configuration, logging, hashing, `write_markdown`, and `write_ocr_pending_stub`   | —                                         | —                                                                             |
| `crawlers/net.py`           | `build_session` (retry/backoff/timeout), `DomainRateLimiter`, `download_file`, and `sniff_file_type`                                                 | —                                         | —                                                                             |
| `ocr_sources.py`            | **Windows processing stage:** reads the manifest, runs OneOCR on `images/` or `pages/`, and writes extracted text into Markdown files                | Manifest, stubs, images                   | Final Markdown + `reports/phase-0/ocr/phase-0-ocr-results.csv`                 |

**Unified configuration:** `config/crawl_config.yaml` (paths, column mappings, per-domain selectors, 2-second per-domain delay, thresholds, DPI, and OCR settings).

**Tests:** `tests/test_crawl_*.py`, `test_ocr_sources.py`, and others; all 55 offline tests passed.

## **4. Execution Order and Data Flow**

```text
SOURCE_REGISTER.csv
       │
       ▼
crawl_sources.py  ──(content_type)──┬─ html_crawler ──► markdown/<id>.md
                                    ├─ image_crawler ─► raw/<id>/images/*.jpg + stub
                                    ├─ doc_crawler ───► raw/<id>/original.* + markdown/<id>.md
                                    └─ pdf_crawler ───┬─ digital ─► markdown/<id>.md
                                                      └─ scanned ─► raw/<id>/pages/*.png + stub
       │
       ▼
phase-0-crawl-manifest.csv  (one row per source_id)
       │
       ▼  (on Windows)
ocr_sources.py  (only ok_ocr_pending rows)
       ▼
markdown/<id>.md (ocr_status: done) + phase-0-ocr-results.csv
```

### **Execution commands**

```bash
python -m src.ingestion.crawl_sources --dry-run
python -m src.ingestion.crawl_sources              # Full execution
python -m src.ingestion.ocr_sources --dry-run       # On Windows
python -m src.ingestion.ocr_sources
```

Running `crawl_sources` again skips successfully processed rows unless `--force` is specified. Similarly, `ocr_sources` skips rows with `ocr_status: done` unless `--force` is specified.

To process a single source, use `--only-id <source_id>`.

## **5. Input and Output Paths**

| Path                                                   | Contents                                                                                                | Tracked by Git?                   |
| ------------------------------------------------------ | ------------------------------------------------------------------------------------------------------- | --------------------------------- |
| `docs/SOURCE_REGISTER.csv`                             | Main input register (83 rows)                                                                           | Yes                               |
| `config/crawl_config.yaml`                             | Configuration                                                                                           | Yes                               |
| `data/raw/phase-0/<source_id>/`                        | Raw files: `original.doc`, `original.docx`, `original.pdf`, `images/img-NNN.*`, `pages/page-NNN.png`   | No (ignored)                      |
| `data/interim/phase-0/markdown/<source_id>.md`         | Final output, including front matter and extracted text                                                 | No (ignored; transferred via USB) |
| `reports/phase-0/crawl/phase-0-crawl-manifest.csv`     | Crawl manifest (83 rows)                                                                                | Yes                               |
| `reports/phase-0/crawl/phase-0-register-inspection.md` | Register inspection report                                                                              | Yes                               |
| `reports/phase-0/ocr/phase-0-ocr-results.csv`          | OCR results (32 rows)                                                                                   | Yes                               |
| `logs/phase-0/crawl.log`, `logs/phase-0/ocr.log`       | Execution logs                                                                                          | No (ignored)                      |

## **6. Tables and Key Fields**

- **Crawl manifest:** `source_id, content_type, status, message, source_uri, canonical_url, source_title, retrieved_at, content_hash, raw_sha256, md_path, raw_dir, n_assets, extraction_method, needs_review, duration_s`
- **OCR results:** `source_id, status, n_images, n_chars, message`
- **Front matter in each Markdown file:** `source_id, source_uri, canonical_url, source_title, source_type, publisher, permission_status, language, retrieved_at, published_at, content_hash, raw_sha256, extraction_method, ocr_status, crawler_version`

### **Status values**

| Category        | Statuses                                                                                                           |
| --------------- | ------------------------------------------------------------------------------------------------------------------ |
| Successful      | `ok`, `ok_ocr_pending`                                                                                             |
| Requires review | `needs_review`                                                                                                     |
| Skipped         | `skipped_rate_source`, `skipped_not_approved`, `skipped_non_crawl_route`, `skipped_already_done`                   |
| Failed          | `failed_http`, `failed_parse`, `failed_unsupported_type`, `failed_unexpected`                                      |
| OCR             | `ok`, `needs_review`, `failed_no_stub`, `failed_no_images`, `failed_ocr`, `failed_empty_text`, `failed_unexpected` |

## **7. Implementation Decisions**

- **HTML main-content detection:** Three-layer strategy — per-domain CSS selector → `trafilatura` → `needs_review`. Actual selectors are defined in the configuration (`main .content .text` for estjt; `.news-article-single-content` and `.terms-section` for tgju).
- **PDF processing:** The PDF type is determined using the `pdf_type` column. Digital PDFs undergo quality checks for insufficient text, Arabic presentation forms, and the replacement character `�`. Any quality warning results in `needs_review`.
- **Legacy&#x20;**`.doc`**&#x20;files:** Word COM (`pywin32`) is attempted first, followed by LibreOffice. The conversion was performed using `libreoffice` on Linux.
- **Text fidelity:** No character or digit normalization was performed; normalization is deferred to the ingestion stage.
- **Manifests and results:** CSV files use a UTF-8 BOM (`utf-8-sig`) for Excel compatibility and atomic file writing.
