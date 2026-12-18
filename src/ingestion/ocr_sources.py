#!/usr/bin/env python3
# ocr_sources.py
"""OCR step (phase 0, run on Windows): fills OCR-pending Markdown stubs.

Reads the crawl manifest, takes rows with status ``ok_ocr_pending``, runs
OneOCR on their saved images (``<raw_dir>/images`` or ``<raw_dir>/pages``),
writes the text into the existing Markdown stub and records one result row per
source in ``reports/phase-0/ocr/phase-0-ocr-results.csv``.

Needs: the stub Markdown files (``data/interim/phase-0/markdown``) and the raw
images (``data/raw/phase-0``) copied next to the project; run from project root.

Usage:
    python -m src.ingestion.ocr_sources --dry-run
    python -m src.ingestion.ocr_sources
    python -m src.ingestion.ocr_sources --only-id estjt-rag-006 --force
"""

from __future__ import annotations

import argparse
import csv
import logging
from collections.abc import Callable
from io import StringIO
from pathlib import Path
from typing import Any

import yaml

from .crawlers.common import (
    IMAGE_EXTENSIONS,
    configure_logging,
    load_config,
    sha256_text,
    write_text_atomic,
)

LOGGER = logging.getLogger(__name__)

OcrFn = Callable[[Path], str]
RESULT_COLUMNS = ("source_id", "status", "n_images", "n_chars", "message")
PENDING_STATUS = "ok_ocr_pending"
OCR_METHOD = "oneocr"
ASSET_FOLDERS = ("images", "pages")


def build_ocr_engine() -> OcrFn:
    """Load OneOCR once and return a function mapping an image path to text.

    Raises:
        Exception: If ``oneocr`` or its three DLL/model files are missing.
    """
    import oneocr
    from PIL import Image

    engine = oneocr.OcrEngine()

    def extract_text(path: Path) -> str:
        with Image.open(path) as image:
            result = engine.recognize_pil(image.convert("RGB"))
        lines = [line["text"] for line in result.get("lines", [])]
        return "\n".join(lines) if lines else result.get("text", "")

    return extract_text


def list_images(raw_dir: Path) -> list[Path]:
    """Image files of a source (``images`` and ``pages`` folders), in name order."""
    return sorted(
        path
        for folder in ASSET_FOLDERS
        for path in (raw_dir / folder).glob("*")
        if path.suffix.lower() in IMAGE_EXTENSIONS
    )


def split_markdown(path: Path) -> tuple[dict[str, Any], str]:
    """Split a Markdown file into (front matter dict, body)."""
    _, front, body = path.read_text(encoding="utf-8").split("---\n", 2)
    return yaml.safe_load(front), body


def ocr_images(
    images: list[Path], ocr_fn: OcrFn
) -> tuple[list[tuple[str, str]], list[str]]:
    """OCR each image; one bad image never stops the others.

    Returns:
        Tuple of ([(image name, text)], [failure descriptions]).
    """
    texts: list[tuple[str, str]] = []
    failures: list[str] = []
    for image in images:
        try:
            texts.append((image.name, ocr_fn(image).strip()))
        except Exception as error:  # noqa: BLE001
            failures.append(f"{image.name}: {type(error).__name__}: {error}")
    return texts, failures


def write_ocr_markdown(
    md_path: Path, front: dict[str, Any], texts: list[tuple[str, str]]
) -> None:
    """Rewrite the stub with OCR text, ``ocr_status: done`` and a new content hash."""
    body = "\n\n".join(f"<!-- image: {name} -->\n\n{text}" for name, text in texts)
    if front.get("source_title"):
        body = f"# {front['source_title']}\n\n{body}"
    body = body.strip() + "\n"
    front.update(
        ocr_status="done", extraction_method=OCR_METHOD, content_hash=sha256_text(body)
    )
    dumped = yaml.safe_dump(front, allow_unicode=True, sort_keys=False, width=1_000_000)
    write_text_atomic(md_path, f"---\n{dumped}---\n\n{body}")


def process_row(
    row: dict[str, str], ocr_fn: OcrFn, cfg: dict[str, Any], force: bool = False
) -> dict[str, Any] | None:
    """OCR one manifest row.

    Returns:
        A result dict (see ``RESULT_COLUMNS``), or None if the row is skipped
        because its Markdown already has ``ocr_status: done``.
        Statuses: ``ok``, ``needs_review`` (some images failed or little text),
        ``failed_no_stub``, ``failed_no_images``, ``failed_ocr`` (every image
        raised), ``failed_empty_text``.
    """

    def result(
        status: str, n_images: int = 0, n_chars: int = 0, message: str = ""
    ) -> dict[str, Any]:
        return dict(
            zip(RESULT_COLUMNS, (row["source_id"], status, n_images, n_chars, message))
        )

    md_path = Path(row["md_path"])
    if not md_path.is_file():
        return result("failed_no_stub", message=f"missing {md_path.as_posix()}")
    front, _ = split_markdown(md_path)
    if front.get("ocr_status") == "done" and not force:
        return None
    images = list_images(Path(row["raw_dir"]))
    if not images:
        return result("failed_no_images", message=f"no images under {row['raw_dir']}")
    texts, failures = ocr_images(images, ocr_fn)
    if not texts:
        return result("failed_ocr", len(images), 0, "; ".join(failures))
    n_chars = sum(len(text) for _, text in texts)
    if n_chars == 0:
        return result("failed_empty_text", len(images), 0, "OCR returned no text")
    write_ocr_markdown(md_path, front, texts)
    notes = list(failures)
    if n_chars < cfg["ocr"]["min_chars"]:
        notes.append(f"little text ({n_chars} chars)")
    return result(
        "needs_review" if notes else "ok", len(images), n_chars, "; ".join(notes)
    )


def load_results(path: Path) -> dict[str, dict[str, str]]:
    """Read the existing OCR results CSV keyed by source_id (empty if missing)."""
    if not path.is_file():
        return {}
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return {row["source_id"]: row for row in csv.DictReader(handle)}


def write_results(path: Path, rows: dict[str, dict[str, Any]]) -> None:
    """Write the results CSV atomically (UTF-8 with BOM for Excel)."""
    buffer = StringIO()
    buffer.write("\ufeff")
    writer = csv.DictWriter(buffer, fieldnames=RESULT_COLUMNS, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows[key] for key in sorted(rows))
    write_text_atomic(path, buffer.getvalue())


def main(argv: list[str] | None = None) -> int:
    """Run the OCR step.

    Returns:
        0 on success, 1 if any row failed, 2 if the OCR engine could not load.
    """
    parser = argparse.ArgumentParser(description="OCR the saved images into Markdown.")
    parser.add_argument("--config", type=Path, default=Path("config/crawl_config.yaml"))
    parser.add_argument("--only-id", action="append", default=[])
    parser.add_argument(
        "--force", action="store_true", help="Redo rows already OCR-ed."
    )
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    cfg = load_config(args.config)
    configure_logging(Path(cfg["paths"]["log_file"]).with_name("ocr.log"))
    with Path(cfg["paths"]["manifest_csv"]).open(
        encoding="utf-8-sig", newline=""
    ) as handle:
        rows = [r for r in csv.DictReader(handle) if r["status"] == PENDING_STATUS]
    if args.only_id:
        rows = [r for r in rows if r["source_id"] in set(args.only_id)]
    if args.dry_run:
        print(f"{len(rows)} rows to OCR:")
        for row in rows:
            print(
                f"  {row['source_id']:18} {len(list_images(Path(row['raw_dir'])))} images"
            )
        return 0

    try:
        ocr_fn = build_ocr_engine()
    except Exception as error:  # noqa: BLE001
        LOGGER.error(
            "Cannot load OneOCR (%s: %s). Check the 3 files in ~/.config/oneocr.",
            type(error).__name__,
            error,
        )
        return 2

    results_path = Path(cfg["paths"]["ocr_results_csv"])
    merged: dict[str, dict[str, Any]] = dict(load_results(results_path))
    new_rows: list[dict[str, Any]] = []
    for row in rows:
        try:
            result = process_row(row, ocr_fn, cfg, args.force)
        except Exception as error:  # keep the batch alive
            LOGGER.exception("%s: unexpected error", row["source_id"])
            result = dict(
                zip(
                    RESULT_COLUMNS,
                    (
                        row["source_id"],
                        "failed_unexpected",
                        0,
                        0,
                        f"{type(error).__name__}: {error}",
                    ),
                )
            )
        if result is None:
            LOGGER.info("%s: already OCR-ed, skipped", row["source_id"])
            continue
        LOGGER.info(
            "%s -> %s %s", result["source_id"], result["status"], result["message"]
        )
        merged[result["source_id"]] = result
        new_rows.append(result)
    write_results(results_path, merged)
    print(f"Done: {len(new_rows)} processed, results in {results_path.as_posix()}")
    return 1 if any(r["status"].startswith("failed") for r in new_rows) else 0


if __name__ == "__main__":
    raise SystemExit(main())
