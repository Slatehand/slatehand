"""Optional footage port for authorized discovery, inspection, and clip exchange."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, runtime_checkable

MAX_CLIP_BYTES = 128 * 1024 * 1024


class FootageError(ValueError):
    """Safe error suitable for returning to a caller without exposing source paths."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class FootageScope:
    collection: str
    actor: str
    epoch: str
    preview: bool
    attach: bool
    original_audio: bool
    index: bool
    project_owned: bool = False


@dataclass(frozen=True, slots=True)
class FootageArtifact:
    content: bytes
    sha256: str
    provenance: dict


@runtime_checkable
class ProjectFootagePort(Protocol):
    def project_panel(
        self, directory: Path, project_id: str, caller_id: str, action: str
    ) -> dict: ...


@runtime_checkable
class FootagePort(Protocol):
    def collections(
        self, project_id: str, caller_id: str, role: str
    ) -> tuple[FootageScope, ...]: ...

    def job(self, scope: FootageScope, request: dict) -> dict: ...

    def search(
        self, scope: FootageScope, queries: list[dict], images: dict[str, bytes]
    ) -> dict: ...

    def inspect(self, scope: FootageScope, request: dict) -> dict: ...

    def redeem(self, scope: FootageScope, ticket: str, binding: str) -> FootageArtifact: ...
