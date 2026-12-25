#!/usr/bin/env python3
# src/ingestion/chunking/config.py — Run settings and contract selection.
from __future__ import annotations

from hashlib import sha256
from json import dumps
from pathlib import Path
from typing import Final

from pydantic import BaseModel, ConfigDict, PositiveInt

from .contract import MetadataContract
from .contract_v1 import ContractV1

CONFIG_DIR: Final = Path(__file__).resolve().parents[3] / "config/chunking"
ACTIVE_CONFIG: Final = CONFIG_DIR / "v1.0.0.json"
CONTRACTS: Final[dict[str, MetadataContract]] = {"1.0.0": ContractV1()}


class RunConfig(BaseModel):
    """Define the versioned settings for a chunking run."""

    __slots__ = ()
    model_config = ConfigDict(extra="forbid", frozen=True)

    chunker_name: str
    chunker_version: str
    contract_version: str
    tokenizer_name: str
    tokenizer_revision: str
    small_chunk_tokens: PositiveInt
    target_tokens: PositiveInt
    max_tokens: PositiveInt
    overlap_tokens: int

    @property
    def config_hash(self) -> str:
        """Identify the settings independently of JSON layout and key order."""
        encoded: str = dumps(self.model_dump(), sort_keys=True, separators=(",", ":"))
        return sha256(encoded.encode("utf-8")).hexdigest()

    @property
    def contract(self) -> MetadataContract:
        """Resolve the metadata version from the contracts shipped with the code."""
        contract: MetadataContract | None = CONTRACTS.get(self.contract_version)
        if contract is None:
            raise ValueError(f"Unsupported contract_version: {self.contract_version}")
        return contract


def load_config(
    config_hash: str | None = None, *, path: Path | None = None
) -> RunConfig:
    """Load settings by file or resolve a hash against versioned snapshots."""
    if path is not None:
        paths: list[Path] = [path]
    elif config_hash is None:
        paths = [ACTIVE_CONFIG]
    else:
        paths = sorted(CONFIG_DIR.glob("v*.json"))

    for candidate in paths:
        config: RunConfig = RunConfig.model_validate_json(
            candidate.read_bytes(), strict=True
        )
        if config_hash is not None and config_hash != config.config_hash:
            continue
        if not (
            0 <= config.overlap_tokens < config.max_tokens
            and config.small_chunk_tokens <= config.target_tokens <= config.max_tokens
        ):
            raise ValueError(f"{candidate}: invalid token budgets")
        return config
    raise ValueError(f"Unknown chunking config_hash: {config_hash}")
