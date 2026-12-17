"""Central crawl orchestrator (phase 0).

Reads the source register, filters rows, sends each row to the right crawler
(html, image, doc, pdf), and records every outcome in a manifest CSV.

Usage:
    python -m src.ingestion.crawl_sources --dry-run
    python -m src.ingestion.crawl_sources --limit 5
    python -m src.ingestion.crawl_sources --workers 2
    python -m src.ingestion.crawl_sources --only-id estjt-rag-022 --force
"""
from __future__ import annotations

import argparse
import csv
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

from .crawlers.common import (
    IMAGE_EXTENSIONS,
    MANIFEST_COLUMNS,
    STATUS_NEEDS_REVIEW,
    STATUS_SKIPPED_DONE,
    STATUS_SKIPPED_NOT_APPROVED,
    STATUS_SKIPPED_RATE,
    STATUS_SKIPPED_ROUTE,
    SUCCESS_STATUSES,
    CrawlResult,
    SourceRow,
    configure_logging,
    failed_status,
    load_config,
    load_register,
    write_text_atomic,
)
from .crawlers.doc_crawler import crawl_doc
from .crawlers.html_crawler import crawl_html
from .crawlers.image_crawler import crawl_image
from .crawlers.net import DomainRateLimiter, build_session
from .crawlers.pdf_crawler import crawl_pdf

LOGGER = logging.getLogger(__name__)

CrawlerFn = Callable[[SourceRow, dict[str, Any], Any, DomainRateLimiter], CrawlResult]
CRAWLERS: dict[str, CrawlerFn] = {
    "html": crawl_html,
    "image": crawl_image,
    "doc": crawl_doc,
    "pdf": crawl_pdf,
}
PLAN_CRAWL = "crawl"


# --------------------------------------------------------------------------
# CLI and selection
# --------------------------------------------------------------------------
def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse command-line arguments.

    Args:
        argv: Argument list (defaults to ``sys.argv``).

    Returns:
        Parsed namespace.
    """
    parser = argparse.ArgumentParser(description="Crawl registered sources into Markdown.")
    parser.add_argument("--register", type=Path, help="Override register CSV path from the config.")
    parser.add_argument("--config", type=Path, default=Path("config/crawl_config.yaml"))
    parser.add_argument("--only-id", action="append", default=[], help="Crawl only this source_id (repeatable).")
    parser.add_argument("--type", dest="content_type", choices=sorted(CRAWLERS), help="Only this content_type.")
    parser.add_argument("--limit", type=int, help="Crawl at most N rows.")
    parser.add_argument("--force", action="store_true", help="Re-crawl rows that already succeeded.")
    parser.add_argument("--workers", type=int, help="Parallel workers (default from config, max from config).")
    parser.add_argument("--dry-run", action="store_true", help="Print the plan and exit without crawling.")
    parser.add_argument("--include-rate-sources", action="store_true", help="Also crawl purpose=rate rows.")
    return parser.parse_args(argv)


def is_already_done(row: SourceRow, old_results: dict[str, dict[str, str]]) -> bool:
    """True if the row previously succeeded and its outputs still exist.

    Args:
        row: Register row.
        old_results: Previous manifest rows keyed by source_id.

    Returns:
        True when the old status is a success and its Markdown file (plus, for
        ``ok_ocr_pending``, the raw asset folder) is still on disk.
    """
    old = old_results.get(row.source_id)
    if not old or old.get("status") not in SUCCESS_STATUSES:
        return False
    md_path = old.get("md_path", "")
    if not md_path or not Path(md_path).is_file():
        return False
    if old["status"] == "ok_ocr_pending":
        raw_dir = Path(old.get("raw_dir", ""))
        if not raw_dir.is_dir():
            return False
        return any(item.suffix.lower() in IMAGE_EXTENSIONS for item in raw_dir.rglob("*") if item.is_file())
    return True


def select_rows(
    rows: list[SourceRow],
    args: argparse.Namespace,
    cfg: dict[str, Any],
    old_results: dict[str, dict[str, str]],
) -> list[tuple[SourceRow, str]]:
    """Filter register rows and decide the pre-crawl status of each one.

    Args:
        rows: All valid register rows.
        args: Parsed CLI arguments.
        cfg: Crawl config.
        old_results: Previous manifest rows keyed by source_id.

    Returns:
        List of (row, planned) where planned is ``crawl`` or a ``skipped_*``
        status. ``--limit`` caps only the rows planned for crawling.
    """
    values = cfg["values"]
    if args.only_id:
        wanted = set(args.only_id)
        rows = [row for row in rows if row.source_id in wanted]
    if args.content_type:
        rows = [row for row in rows if row.content_type == args.content_type]

    planned: list[tuple[SourceRow, str]] = []
    crawl_count = 0
    for row in rows:
        if row.permission_status != values["approved_status"]:
            planned.append((row, STATUS_SKIPPED_NOT_APPROVED))
        elif row.purpose == values["rate_purpose"] and not args.include_rate_sources:
            planned.append((row, STATUS_SKIPPED_RATE))
        elif row.access_route != values["crawl_route"]:
            planned.append((row, STATUS_SKIPPED_ROUTE))
        elif not args.force and is_already_done(row, old_results):
            planned.append((row, STATUS_SKIPPED_DONE))
        elif args.limit is not None and crawl_count >= args.limit:
            continue  # beyond --limit: not part of this run at all
        else:
            crawl_count += 1
            planned.append((row, PLAN_CRAWL))
    return planned


# --------------------------------------------------------------------------
# Dispatch and batch
# --------------------------------------------------------------------------
def dispatch_row(
    row: SourceRow,
    cfg: dict[str, Any],
    session: Any,
    limiter: DomainRateLimiter,
    crawlers: dict[str, CrawlerFn] | None = None,
) -> CrawlResult:
    """Run the crawler for one row; never raises.

    Args:
        row: Register row.
        cfg: Crawl config.
        session: Shared HTTP session.
        limiter: Shared rate limiter.
        crawlers: Mapping content_type -> crawler (defaults to :data:`CRAWLERS`).

    Returns:
        The crawler's result, or ``failed_unsupported_type`` /
        ``failed_unexpected`` with the error message.
    """
    mapping = CRAWLERS if crawlers is None else crawlers
    crawler = mapping.get(row.content_type)
    if crawler is None:
        return CrawlResult.from_row(row, failed_status("unsupported_type"), f"no crawler for {row.content_type!r}")
    started = time.monotonic()
    try:
        result = crawler(row, cfg, session, limiter)
    except Exception as error:  # a single row must never stop the batch
        LOGGER.exception("%s: unexpected error", row.source_id)
        result = CrawlResult.from_row(row, failed_status("unexpected"), f"{type(error).__name__}: {error}")
    result.duration_s = round(time.monotonic() - started, 2)
    return result


def run_batch(
    tasks: list[tuple[SourceRow, str]],
    args: argparse.Namespace,
    cfg: dict[str, Any],
    crawlers: dict[str, CrawlerFn] | None = None,
) -> list[CrawlResult]:
    """Crawl all rows planned as ``crawl``; pass skipped rows through as results.

    Args:
        tasks: Output of :func:`select_rows`.
        args: Parsed CLI arguments.
        cfg: Crawl config.
        crawlers: Optional crawler mapping (for tests).

    Returns:
        One CrawlResult per task, in task order.
    """
    session = build_session(cfg)
    limiter = DomainRateLimiter(cfg["http"]["min_delay_per_domain_s"])
    to_crawl = [row for row, planned in tasks if planned == PLAN_CRAWL]
    workers = args.workers or cfg["run"]["default_workers"]
    workers = max(1, min(workers, cfg["run"]["max_workers"]))

    crawled: dict[str, CrawlResult] = {}
    if workers == 1 or len(to_crawl) <= 1:
        for row in to_crawl:
            crawled[row.source_id] = _crawl_logged(row, cfg, session, limiter, crawlers)
    else:
        LOGGER.info("Crawling %d rows with %d workers", len(to_crawl), workers)
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {
                pool.submit(dispatch_row, row, cfg, session, limiter, crawlers): row for row in to_crawl
            }
            for future, row in futures.items():
                crawled[row.source_id] = future.result()
        for row in to_crawl:
            _log_result(crawled[row.source_id])

    results: list[CrawlResult] = []
    for row, planned in tasks:
        if planned == PLAN_CRAWL:
            results.append(crawled[row.source_id])
        else:
            results.append(CrawlResult.from_row(row, planned))
    return results


def _crawl_logged(
    row: SourceRow, cfg: dict[str, Any], session: Any, limiter: DomainRateLimiter,
    crawlers: dict[str, CrawlerFn] | None,
) -> CrawlResult:
    """Dispatch one row and log its outcome."""
    result = dispatch_row(row, cfg, session, limiter, crawlers)
    _log_result(result)
    return result


def _log_result(result: CrawlResult) -> None:
    """Log one result line at INFO or WARNING level."""
    level = logging.WARNING if result.needs_review or result.status.startswith("failed") else logging.INFO
    LOGGER.log(level, "%s [%s] -> %s %s (%.2fs)", result.source_id, result.content_type,
               result.status, result.message, result.duration_s)


# --------------------------------------------------------------------------
# Manifest
# --------------------------------------------------------------------------
def load_manifest(path: Path) -> dict[str, dict[str, str]]:
    """Read an existing manifest CSV (empty dict if the file does not exist)."""
    if not path.is_file():
        return {}
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return {row["source_id"]: row for row in csv.DictReader(handle) if row.get("source_id")}


def merge_manifest(
    old: dict[str, dict[str, str]], results: list[CrawlResult]
) -> dict[str, dict[str, Any]]:
    """Merge new results into the old manifest keyed by source_id.

    A ``skipped_already_done`` result never overwrites an existing successful
    entry (the old success row keeps its paths and hashes).

    Args:
        old: Previous manifest rows.
        results: Results of this run.

    Returns:
        Merged rows keyed by source_id (insertion order: old rows first).
    """
    merged: dict[str, dict[str, Any]] = {key: dict(value) for key, value in old.items()}
    for result in results:
        new_row = result.to_manifest_row()
        previous = merged.get(result.source_id)
        if result.status == STATUS_SKIPPED_DONE and previous and previous.get("status") in SUCCESS_STATUSES:
            continue
        merged[result.source_id] = new_row
    return merged


def write_manifest(path: Path, merged: dict[str, dict[str, Any]]) -> None:
    """Write the manifest atomically as CSV (utf-8-sig so Excel shows Persian)."""
    from io import StringIO

    buffer = StringIO()
    buffer.write("\ufeff")  # BOM so Excel opens the UTF-8 file correctly
    writer = csv.DictWriter(
        buffer, fieldnames=list(MANIFEST_COLUMNS), extrasaction="ignore", lineterminator="\n"
    )
    writer.writeheader()
    for source_id in sorted(merged):
        row = {column: merged[source_id].get(column, "") for column in MANIFEST_COLUMNS}
        row["source_id"] = source_id
        writer.writerow(row)
    write_text_atomic(path, buffer.getvalue())


def print_summary(results: list[CrawlResult]) -> None:
    """Print counts per (content_type, status), then list review and failure rows."""
    counts: dict[tuple[str, str], int] = {}
    for result in results:
        key = (result.content_type, result.status)
        counts[key] = counts.get(key, 0) + 1
    print("\nSummary (content_type, status, count):")
    for (content_type, status), count in sorted(counts.items()):
        print(f"  {content_type:6} {status:28} {count}")
    for label, predicate in (
        ("needs_review", lambda r: r.status == STATUS_NEEDS_REVIEW),
        ("failed", lambda r: r.status.startswith("failed")),
    ):
        rows = [r for r in results if predicate(r)]
        if rows:
            print(f"\n{label}:")
            for result in rows:
                print(f"  {result.source_id}: {result.message}")


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    """Run the orchestrator.

    Args:
        argv: Command-line arguments.

    Returns:
        Process exit code: 0 on success, 1 if any row failed.
    """
    args = parse_args(argv)
    cfg = load_config(args.config)
    configure_logging(Path(cfg["paths"]["log_file"]))
    register_path = args.register or Path(cfg["paths"]["register_csv"])
    manifest_path = Path(cfg["paths"]["manifest_csv"])

    rows, issues = load_register(register_path, cfg)
    for issue in issues:
        LOGGER.warning("Register line %d (%s): %s", issue.line_no, issue.source_id, issue.message)
    old_results = load_manifest(manifest_path)
    tasks = select_rows(rows, args, cfg, old_results)

    if args.dry_run:
        print(f"Dry run: {len(rows)} valid rows, {len(tasks)} selected:")
        for row, planned in tasks:
            print(f"  {row.source_id:18} {row.content_type:6} {planned}")
        return 0

    results = run_batch(tasks, args, cfg)
    write_manifest(manifest_path, merge_manifest(old_results, results))
    LOGGER.info("Manifest written to %s", manifest_path)
    print_summary(results)
    return 1 if any(r.status.startswith("failed") for r in results) else 0


if __name__ == "__main__":
    raise SystemExit(main())
