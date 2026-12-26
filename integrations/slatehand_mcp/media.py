"""只读媒体交付与按时间段解码。FFmpeg 只读取已校验的临时文件。"""

from __future__ import annotations

import base64
import json
import math
import re
import shutil
import subprocess
import wave
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp
from typing import Annotated, Literal

from mcp.types import AudioContent, ImageContent
from pydantic import Field, model_validator

from slatehand_contracts.errors import error_payload

from .production_tools import ID, ReadRequest, Strict

MEDIA_DESCRIPTION = (
    "审看当前范围内的图片、音频和 MP4 Asset。按 asset_id 读取真实素材并校验 SHA-256。"
    "MP4 默认返回带时间戳的取样画面和同区间原音轨；可指定时间段、帧数或只取其中一轨。"
    "长音频分段听。客户端能直接播放原文件时可用 delivery=file 取得只读审看的本地副本。"
)
MEDIA_INSTRUCTION = (
    "用 read_media_input 自主审看图片、音频、视频，按任务使用当前客户端支持的多模态能力。"
    "能直接播放时优先审看 MP4 原文件（delivery=file）；也可读取带时间戳的画面和同期音轨，"
    "用 next_start_seconds 继续读取长素材，缩短区间或提高 frame_count 复核剪辑点和动作。"
    "可对已授权取得的副本抽帧、裁剪、转码、听音或转录。"
    "说明实际感知到的画面和声音、时间位置及覆盖范围；取样、转录与连续影音各自说明。"
    "客户端只支持部分模态时，继续审看可用的部分并指出缺口。"
)
_EXTENSIONS = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/webp": "webp",
    "audio/wav": "wav",
    "audio/mpeg": "mp3",
    "video/mp4": "mp4",
}
_INLINE_LIMIT = 8 * 1024 * 1024
_FRAME_TIMES = re.compile(r"\bpts_time:([-+0-9.eE]+)")


class MediaInput(Strict):
    asset_id: ID
    delivery: Literal["preview", "file"] = "preview"
    start_seconds: Annotated[float, Field(ge=0, allow_inf_nan=False)] | None = None
    duration_seconds: Annotated[float, Field(ge=0.01, le=30, allow_inf_nan=False)] | None = None
    frame_count: Annotated[int, Field(ge=1, le=12)] | None = None
    tracks: Literal["both", "video", "audio"] | None = None

    @model_validator(mode="after")
    def validate_delivery(self):
        if self.delivery == "file" and any(
            value is not None
            for value in (self.start_seconds, self.duration_seconds, self.frame_count, self.tracks)
        ):
            raise ValueError("delivery=file 返回完整原文件，不接受预览参数。")
        return self


class SeamPreview(ReadRequest):
    scene_id: ID
    right_segment_id: ID
    generation_id: ID | None
    delivery: Literal["preview", "file"] = "preview"


def read_seam_preview(request: SeamPreview, value: dict, file_directory):
    """Deliver the actual assembled comparison interval without exposing base64 as tool text."""
    try:
        data = dict(value["data"])
        video = base64.b64decode(data.pop("video_base64"), validate=True)
        if not video or len(video) > _INLINE_LIMIT:
            raise ValueError("Invalid preview size")
    except (KeyError, TypeError, ValueError):
        return _error(422, "media_decode_failed", "Core 返回的接缝预览无法读取。")
    manifest = {**data, "media_type": "video/mp4", "byte_count": len(video)}
    if request.delivery == "file":
        if file_directory is None:
            return _error(503, "media_file_unavailable", "此连接未配置本地媒体交付目录。")
        try:
            path = Path(mkdtemp(prefix="seam-", dir=file_directory)) / "preview.mp4"
            path.write_bytes(video)
        except OSError:
            return _error(503, "media_file_unavailable", "无法保存接缝预览副本。")
        return 200, {**manifest, "delivery": "file", "file_path": str(path)}, []
    try:
        with TemporaryDirectory(prefix="slatehand-seam-preview-") as directory:
            path = Path(directory) / "preview.mp4"
            path.write_bytes(video)
            query = MediaInput(asset_id=request.right_segment_id, frame_count=12)
            return _timed_preview(query, manifest, path, True)
    except FileNotFoundError:
        return _error(
            503, "media_decoder_unavailable", "接缝预览需要 FFmpeg 和 ffprobe，可改取 MP4 副本。"
        )
    except (OSError, ValueError, subprocess.SubprocessError, wave.Error):
        return _error(422, "media_decode_failed", "无法解码接缝预览。")


def read_media(bridge, request, project_id, revision, key, file_directory):
    status, manifest = bridge.media_manifest(project_id, request.asset_id, revision, key)
    if status != 200:
        return status, manifest, []
    media_type = manifest["media_type"]
    extension = _EXTENSIONS.get(media_type)
    if extension is None:
        return _error(400, "unsupported_media", "此 Asset 的媒体类型无法审看。")
    is_video = media_type == "video/mp4"
    is_image = media_type.startswith("image/")
    has_range = request.start_seconds is not None or request.duration_seconds is not None
    if not is_video and (request.tracks is not None or request.frame_count is not None):
        return _error(400, "invalid_arguments", "tracks 和 frame_count 仅用于 MP4 预览。")
    if is_image and has_range:
        return _error(400, "invalid_arguments", "图片预览不接受时间范围。")
    if request.delivery == "file":
        if file_directory is None:
            return _error(503, "media_file_unavailable", "此连接未配置本地媒体交付目录。")
        try:
            directory = Path(mkdtemp(prefix="asset-", dir=file_directory))
        except OSError:
            return _error(503, "media_file_unavailable", "无法创建本地媒体交付目录。")
        source = directory / f"{request.asset_id}.{extension}"
        downloaded = False
        try:
            status, value = bridge.download_media(manifest, source)
            downloaded = status == 200
            if downloaded:
                return status, {**value, "file_path": str(source), "delivery": "file"}, []
            return status, value, []
        finally:
            if not downloaded:
                shutil.rmtree(directory, ignore_errors=True)

    inline_original = not is_video and not has_range and manifest["byte_count"] <= _INLINE_LIMIT
    try:
        with TemporaryDirectory(prefix="slatehand-media-") as directory:
            source = Path(directory) / f"source.{extension}"
            status, value = bridge.download_media(manifest, source)
            if status != 200:
                return status, value, []
            if inline_original:
                return 200, value, [_media_block(media_type, source)]
            if is_image:
                image = source.with_name("preview.jpg")
                _frames(source, image, 0, 1, 1, still=True)
                return (
                    200,
                    {**value, "preview": {"kind": "resized_image"}},
                    [_media_block("image/jpeg", image)],
                )
            return _timed_preview(request, value, source, is_video)
    except FileNotFoundError:
        return _error(
            503, "media_decoder_unavailable", "媒体预览需要 FFmpeg 和 ffprobe，可改取原文件。"
        )
    except (OSError, ValueError, subprocess.SubprocessError, wave.Error):
        return _error(422, "media_decode_failed", "无法解码此媒体区间，可改取原文件或调整区间。")


def _timed_preview(request, manifest, source: Path, is_video: bool):
    probe = json.loads(
        _run(
            "ffprobe",
            "-v",
            "error",
            "-protocol_whitelist",
            "file",
            "-show_entries",
            "format=duration:stream=codec_type",
            "-of",
            "json",
            str(source),
        ).stdout
    )
    duration = float(probe.get("format", {}).get("duration") or manifest["duration_seconds"] or 0)
    start = request.start_seconds or 0.0
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("无法读取媒体时长。")
    if start >= duration:
        return _error(400, "invalid_media_range", "起点必须早于媒体结束时间。")
    end = min(duration, start + (request.duration_seconds or (15 if is_video else 30)))
    span = end - start
    has_audio = any(stream["codec_type"] == "audio" for stream in probe["streams"])
    blocks = []
    preview = {
        "kind": "timed_media",
        "start_seconds": start,
        "end_seconds": end,
        "source_duration_seconds": duration,
        "next_start_seconds": end if end < duration else None,
        "frame_times_seconds": [],
        "has_audio": has_audio,
        "audio_duration_seconds": None,
    }
    if is_video and request.tracks != "audio":
        pattern = source.with_name("frame-%02d.jpg")
        times = _frames(source, pattern, start, span, request.frame_count or 8)
        files = sorted(source.parent.glob("frame-*.jpg"))
        preview["frame_times_seconds"] = [start + t for t in times]
        blocks.extend(_media_block("image/jpeg", frame) for frame in files)
        if len(files) != len(times):
            raise ValueError("部分视频帧缺少对应时间戳。")
    if has_audio and request.tracks != "video":
        audio = source.with_name("preview.wav")
        _run(
            *_ffmpeg(source, start),
            "-t",
            f"{span:.9f}",
            "-map",
            "0:a:0",
            "-af",
            "aresample=24000:async=1:first_pts=0,apad",
            "-ac",
            "2",
            "-c:a",
            "pcm_s16le",
            str(audio),
        )
        with wave.open(str(audio), "rb") as wav:
            preview["audio_duration_seconds"] = wav.getnframes() / wav.getframerate()
        if preview["audio_duration_seconds"]:
            blocks.append(_media_block("audio/wav", audio))
    return 200, {**manifest, "preview": preview}, blocks


def _frames(source: Path, target: Path, start: float, span: float, count: int, *, still=False):
    filters = "scale=w='min(1024,iw)':h='min(1024,ih)':force_original_aspect_ratio=decrease"
    if not still:
        filters = (
            f"select='lt(t,{span:.9f})*gte(t,selected_n*{span / count:.10f})',showinfo,{filters}"
        )
    outcome = _run(
        *_ffmpeg(source, start, input_duration=span),
        "-loglevel",
        "info",
        "-map",
        "0:v:0",
        "-vf",
        filters,
        "-fps_mode",
        "passthrough",
        "-frames:v",
        str(count),
        "-q:v",
        "3",
        "-pix_fmt",
        "yuvj420p",
        "-threads",
        "1",
        str(target),
    )
    return [float(value) for value in _FRAME_TIMES.findall(outcome.stderr.decode())]


def _ffmpeg(source: Path, start: float, *, input_duration: float | None = None) -> list[str]:
    return [
        "ffmpeg",
        "-hide_banner",
        "-nostdin",
        "-v",
        "error",
        "-filter_threads",
        "1",
        "-threads",
        "2",
        "-protocol_whitelist",
        "file",
        "-ss",
        f"{start:.9f}",
        *(["-t", f"{input_duration:.9f}"] if input_duration is not None else []),
        "-i",
        str(source),
    ]


def _run(*args: str):
    return subprocess.run(
        args, stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=30
    )


def _media_block(media_type: str, path: Path) -> ImageContent | AudioContent:
    data = base64.b64encode(path.read_bytes()).decode("ascii")
    if media_type.startswith("image/"):
        return ImageContent(type="image", data=data, mime_type=media_type)
    return AudioContent(type="audio", data=data, mime_type=media_type)


def _error(status: int, code: str, message: str):
    return status, error_payload(code, message, origin="response_envelope"), []
