"""按文件身份复用已严格解码的项目文档。"""

from __future__ import annotations

import json
import os
import stat
from functools import lru_cache
from pathlib import Path
from threading import Lock

from ..codec import _parse_document
from ..models import StructuredDirectorDocument


def file_identity(info: os.stat_result) -> tuple[int, ...]:
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


class ProjectDocumentReader:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = Lock()
        self._cached: tuple[tuple[int, ...], StructuredDirectorDocument] | None = None

    def read(self) -> StructuredDirectorDocument:
        with self._lock:
            try:
                info = self._path.lstat()
            except FileNotFoundError as exc:
                raise FileNotFoundError("结构化导演台尚未建立。") from exc
            if not stat.S_ISREG(info.st_mode):
                raise FileNotFoundError("结构化导演台尚未建立。")
            identity = file_identity(info)
            if self._cached is not None and identity == self._cached[0]:
                return self._cached[1]

            try:
                with open(self._path, encoding="utf-8", opener=open_regular) as source:
                    opened = os.fstat(source.fileno())
                    if not stat.S_ISREG(opened.st_mode):
                        raise FileNotFoundError("结构化导演台尚未建立。")
                    value = json.load(source)
                    stable = file_identity(opened) == file_identity(os.fstat(source.fileno()))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ValueError("project.json 不是合法 JSON。") from exc
            document = _parse_document(value)
            if stable:
                self._cached = (file_identity(opened), document)
            return document


def open_regular(path: str, flags: int) -> int:
    return os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK)


@lru_cache(maxsize=8)
def project_document_reader(path: Path) -> ProjectDocumentReader:
    return ProjectDocumentReader(path)
