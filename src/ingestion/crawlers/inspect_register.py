"""One-off inspection of the source register (phase 0, step 0).

Prints the real CSV header, unique content_type / pdf_type values, rate-row
counts and the .doc vs .docx split, and saves the same report as Markdown.

Usage:
    python -m src.ingestion.crawlers.inspect_register
"""
from __future__ import annotations

import csv
from collections import Counter
from pathlib import Path
from urllib.parse import urlparse

from .common import load_config

CONFIG_PATH = Path("config/crawl_config.yaml")


def build_report(rows: list[dict[str, str]], header: list[str], cfg: dict) -> str:
    """Build the Markdown inspection report.

    Args:
        rows: Register rows as dictionaries.
        header: CSV header names.
        cfg: Crawl config (used for column names and rate marker).

    Returns:
        Report text.
    """
    cols = cfg["register_columns"]
    rate_value = cfg["values"]["rate_purpose"]
    lines = [f"# Register inspection\n\nRows: {len(rows)}\n", f"Header: `{', '.join(header)}`\n"]
    for key in ("content_type", "pdf_type", "access_route", "permission_status", "purpose"):
        counts = Counter(row[cols[key]] for row in rows)
        lines.append(f"- {key}: {dict(counts)}")
    domains = Counter(urlparse(row[cols["url"]]).netloc for row in rows)
    lines.append(f"- domains: {dict(domains)}")
    lines.append(f"- rate rows (skipped by default): {sum(r[cols['purpose']] == rate_value for r in rows)}")
    doc_rows = [r for r in rows if r[cols["content_type"]] == "doc"]
    ext_counts = Counter(Path(urlparse(r[cols["url"]]).path).suffix.lower() for r in doc_rows)
    lines.append(f"- doc rows by extension: {dict(ext_counts)}")
    not_crawl = [r[cols["source_id"]] for r in rows if r[cols["access_route"]] != cfg["values"]["crawl_route"]]
    lines.append(f"- rows with non-crawl access route: {not_crawl}")
    return "\n".join(lines) + "\n"


def main() -> None:
    """Run the inspection, print it and save it."""
    cfg = load_config(CONFIG_PATH)
    register = Path(cfg["paths"]["register_csv"])
    with register.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        header = list(reader.fieldnames or [])
        rows = list(reader)
    report = build_report(rows, header, cfg)
    print(report)
    out = Path(cfg["paths"]["inspection_report"])
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(report, encoding="utf-8")


if __name__ == "__main__":
    main()
