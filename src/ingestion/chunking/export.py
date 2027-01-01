#!/usr/bin/env python3
# src/ingestion/chunking/export.py — Validate and atomically publish the sample JSONL.
from __future__ import annotations

from collections.abc import Iterator
from json import dumps, loads
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Final

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

from .contract_v1 import ChunkRecord

SCHEMA_PATH: Final[Path] = (
    Path(__file__).resolve().parents[3] / "docs/CHUNK_METADATA_SCHEMA.json"
)


def _identity(record: ChunkRecord) -> tuple[str, str, str]:
    return record.document_id, record.document_version, record.config_hash


def _references(record: ChunkRecord) -> Iterator[str]:
    yield from (relation.target_chunk_id for relation in record.relations)
    for part in record.split_parts:
        if part.continues_from is not None:
            yield part.continues_from
        if part.continues_to is not None:
            yield part.continues_to


def _check_batch(records: tuple[ChunkRecord, ...]) -> None:
    by_id: dict[str, ChunkRecord] = {record.chunk_id: record for record in records}
    if not records or len(by_id) != len(records):
        raise ValueError("Cannot export an empty sample or duplicate chunk IDs")
    for index, record in enumerate(records):
        if (
            record.validation_status != "passed"
            or record.permission_status != "approved"
        ):
            raise ValueError(f"Chunk is not eligible for export: {record.chunk_id}")
        before: ChunkRecord | None = records[index - 1] if index else None
        after: ChunkRecord | None = (
            records[index + 1] if index + 1 < len(records) else None
        )
        identity: tuple[str, str, str] = _identity(record)
        previous: ChunkRecord | None = (
            before if before and _identity(before) == identity else None
        )
        following: ChunkRecord | None = (
            after if after and _identity(after) == identity else None
        )
        if (
            record.chunk_index != (previous.chunk_index + 1 if previous else 1)
            or record.previous_chunk_id != (previous.chunk_id if previous else None)
            or record.next_chunk_id != (following.chunk_id if following else None)
        ):
            raise ValueError(f"Invalid chunk sequence: {record.chunk_id}")
        for ref in _references(record):
            target: ChunkRecord | None = by_id.get(ref)
            if (
                ref == record.chunk_id
                or target is None
                or _identity(target) != identity
            ):
                raise ValueError(
                    f"Invalid chunk reference from {record.chunk_id} to {ref}"
                )


def load_validator() -> Draft202012Validator:
    """Load and check the schema once per run."""
    schema: dict[str, object] = loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as exc:
        raise ValueError(f"Invalid chunk metadata schema: {exc.message}") from exc
    return Draft202012Validator(
        schema, format_checker=Draft202012Validator.FORMAT_CHECKER
    )


def validated_payloads(
    records: tuple[ChunkRecord, ...], validator: Draft202012Validator
) -> Iterator[dict[str, object]]:
    """Check record identities, links and the schema before yielding JSON data."""
    _check_batch(records)
    for record in records:
        payload: dict[str, object] = record.model_dump(mode="json")
        error = next(validator.iter_errors(payload), None)
        if error is not None:
            raise ValueError(f"Schema violation for {record.chunk_id} at {error.json_path}")
        yield payload


def write_jsonl(
    records: tuple[ChunkRecord, ...],
    output: Path,
    *,
    validator: Draft202012Validator | None = None,
) -> None:
    """Validate against the saved schema and replace the output only on success."""
    if validator is None:
        validator = load_validator()
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        # Keep the temporary file beside the destination for an atomic replace.
        with NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=output.parent,
            prefix=f".{output.name}.",
            suffix=".tmp",
            delete=False,
        ) as stream:
            temporary = Path(stream.name)
            for payload in validated_payloads(records, validator):
                stream.write(
                    dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
                )
        temporary.replace(output)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
