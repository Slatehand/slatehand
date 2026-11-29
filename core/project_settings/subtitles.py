"""全局字幕样式、可选字体文件与渲染参数，不进入项目文档。"""

from __future__ import annotations

import json
import os
import struct
from dataclasses import asdict
from pathlib import Path
from tempfile import NamedTemporaryFile

from core.model_providers.contracts import SubtitleStyle

SUBTITLE_MODES = frozenset({"off", "separate", "burn"})
DEFAULT_SUBTITLE_MODE = "burn"
AUTO_FONT = "sans-serif"


class SubtitleSettings:
    def __init__(self, path: Path) -> None:
        self._path = path

    def read(self) -> SubtitleStyle:
        if not self._path.is_file():
            return SubtitleStyle()
        return SubtitleStyle.from_json(json.loads(self._path.read_text(encoding="utf-8")))

    def write(self, style: SubtitleStyle) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=self._path.parent, delete=False
            ) as target:
                temporary = Path(target.name)
                json.dump(asdict(style), target, ensure_ascii=False, indent=2)
                target.write("\n")
                target.flush()
                os.fsync(target.fileno())
            os.replace(temporary, self._path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)


def subtitle_fonts() -> dict[str, Path]:
    roots = (
        Path.home() / "Library/Fonts",
        Path("/Library/Fonts"),
        Path("/System/Library/Fonts"),
        Path.home() / ".local/share/fonts",
        Path.home() / ".fonts",
        Path("/usr/local/share/fonts"),
        Path("/usr/share/fonts"),
    )
    fonts: dict[str, Path] = {}
    for root in roots:
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*")):
            if path.suffix.lower() not in {".otf", ".ttf", ".ttc", ".otc"}:
                continue
            try:
                if not path.resolve().is_relative_to(root.resolve()) or not path.is_file():
                    continue
                for family in _font_families(path):
                    fonts.setdefault(family, path)
            except (OSError, ValueError, struct.error):
                continue
    return fonts


def _font_families(path: Path) -> tuple[str, ...]:
    """读取 OpenType name table，也支持同一个 collection 中的多个字族。"""
    with path.open("rb") as source:
        signature, _, count = struct.unpack(">4sII", source.read(12))
        if signature == b"ttcf":
            if not 1 <= count <= 512:
                return ()
            faces = struct.unpack(f">{count}I", source.read(4 * count))
        else:
            faces = (0,)
        families = []
        for face in faces:
            source.seek(face)
            magic, tables = struct.unpack(">4sH", source.read(6))
            if magic not in {b"\x00\x01\x00\x00", b"OTTO", b"true"} or not 1 <= tables <= 256:
                continue
            source.seek(face + 12)
            directory = source.read(16 * tables)
            for tag, _, offset, length in struct.iter_unpack(">4sIII", directory):
                if tag == b"name" and 6 <= length <= 1024 * 1024:
                    source.seek(offset)
                    name = _preferred_family(source.read(length))
                    if name is not None:
                        families.append(name)
                    break
    return tuple(families)


def _preferred_family(data: bytes) -> str | None:
    _, count, start = struct.unpack_from(">HHH", data)
    names = []
    for index in range(count):
        platform, _, language, kind, length, offset = struct.unpack_from(
            ">6H", data, 6 + 12 * index
        )
        if kind not in {1, 16} or platform not in {0, 1, 3}:
            continue
        try:
            value = data[start + offset : start + offset + length].decode(
                "mac_roman" if platform == 1 else "utf-16-be"
            )
            SubtitleStyle(font_family=value)
        except ValueError:
            continue
        english = (platform, language) in {(1, 0), (3, 0x0409)}
        names.append(((kind == 16, english), value))
    return max(names, default=((False, False), None), key=lambda item: item[0])[1]
