#!/usr/bin/env python3
# src/ingestion/chunking/contract.py — Interface for versioned metadata contracts.
from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Literal, Protocol

from pydantic import BaseModel

if TYPE_CHECKING:
    from ..chunk_documents import Block

ElementRole = Literal["body", "heading", "context", "overlap"]


class MetadataContract(Protocol):
    """Project cleaned document and block data into versioned output fields."""

    __slots__ = ()

    def project_document(
        self,
        document_id: str,
        document_version: str,
        source: Mapping[str, object],
        metadata: Mapping[str, object],
    ) -> BaseModel:
        """Validate and return the source fields carried by a chunk."""
        ...

    def project_element(
        self, block: Block, *, role: ElementRole, start_char: int, end_char: int
    ) -> BaseModel:
        """Validate and return metadata for a span of a source block."""
        ...
