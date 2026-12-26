"""Frame-local H3 seam previews and composition on the existing visual timeline."""

from __future__ import annotations

import threading
from pathlib import Path
from statistics import median

from .ffmpeg import FFmpeg, has_audio, write_input
from .timeline import TimelineClip, normalize_video_clip, render_timeline

FPS = 24
CONTEXT = 56
PATCH = 12
WINDOW = 2 * CONTEXT + PATCH
PREVIEW = 36
TRANSITION_SECONDS = 0.1
_GUIDE_CANVAS = {"16:9": (864, 480), "9:16": (480, 864), "2:1": (960, 480)}
_BASE = ["-hide_banner", "-loglevel", "error", "-xerror", "-y"]
_VIDEO = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "15", "-pix_fmt", "yuv420p"]


def center_frame(right_start: float, transition_seconds: float) -> int:
    return round((right_start + transition_seconds / 2) * FPS)


def prepare_seam_window(
    ff: FFmpeg,
    directory: Path,
    sources: tuple[tuple[bytes, float], tuple[bytes, float]],
    aspect_ratio: str,
    blend: bool,
    cancel: threading.Event,
) -> Path:
    width, height = _GUIDE_CANVAS[aspect_ratio]
    clips = []
    for index, (content, length) in enumerate(sources):
        path = write_input(directory, f"source-{index}.mp4", content)
        normalized = directory / f"normalized-{index}.mp4"
        normalize_video_clip(
            ff,
            path,
            normalized,
            duration=length,
            width=width,
            height=height,
            has_audio=has_audio(ff.format_info(path)),
            cancel=cancel,
        )
        clips.append(TimelineClip(normalized, index == 1 and blend, length))
    transition = TRANSITION_SECONDS if blend else 0.0
    center = center_frame(clips[0].duration_seconds - transition, transition)
    start = center - WINDOW // 2
    if start < 0 or start + WINDOW > round(
        (clips[0].duration_seconds + clips[1].duration_seconds - transition) * FPS
    ):
        raise ValueError("接缝两侧需要各约 2.6 秒可用视频。")
    baseline = directory / "baseline.mp4"
    render_timeline(
        ff,
        clips,
        (),
        transition_seconds=TRANSITION_SECONDS,
        video_audio_volume=1.0,
        narration_audio_volume=1.0,
        output=baseline,
        cancel=cancel,
        progress=lambda *_: None,
    )
    window = directory / "window.mp4"
    trim_preview(ff, baseline, window, start, WINDOW, cancel)
    return window


def trim_preview(
    ff: FFmpeg, source: Path, output: Path, start: int, count: int, cancel: threading.Event
) -> None:
    end = start + count
    ff.run(
        [
            *_BASE,
            "-i",
            str(source),
            "-vf",
            f"trim=start_frame={start}:end_frame={end},setpts=PTS-STARTPTS",
            "-af",
            f"atrim=start={start / FPS:.9f}:end={end / FPS:.9f},asetpts=PTS-STARTPTS",
            *_VIDEO,
            "-c:a",
            "aac",
            "-movflags",
            "+faststart",
            str(output),
        ],
        cancel,
        log=output.with_suffix(".log"),
    )


def _yuv_frames(
    ff: FFmpeg,
    path: Path,
    temp: Path,
    start: int,
    count: int,
    width: int,
    height: int,
    cancel: threading.Event,
) -> bytes:
    ff.run(
        [
            *_BASE,
            "-i",
            str(path),
            "-an",
            "-vf",
            f"trim=start_frame={start}:end_frame={start + count},setpts=PTS-STARTPTS,"
            f"scale={width}:{height}:flags=lanczos",
            "-fps_mode",
            "passthrough",
            "-pix_fmt",
            "yuv420p",
            "-f",
            "rawvideo",
            str(temp),
        ],
        cancel,
        log=temp.with_suffix(".log"),
    )
    raw = temp.read_bytes()
    temp.unlink()
    if len(raw) != width * height * 3 // 2 * count:
        raise ValueError("接缝视频缺帧，无法安全回贴。")
    return raw


def _corrected_patch(original: bytes, generated: bytes, pixels: int) -> bytes:
    """Estimate side-specific YUV offsets, then blend the two frames at each edge."""
    frame_size = pixels * 3 // 2
    offsets = (0, pixels, pixels * 5 // 4, frame_size)
    margin = 3
    right = PATCH + margin
    shifts = []
    for begin, end in zip(offsets[:-1], offsets[1:], strict=True):
        sides = []
        for first in (0, right):
            delta = median(
                original[frame * frame_size + pos] - generated[frame * frame_size + pos]
                for frame in range(first, first + margin)
                for pos in range(begin, end, 127)
            )
            sides.append(max(-8, min(8, delta)))
        shifts.append(sides)
    result = bytearray()
    for index in range(PATCH):
        progress = index / (PATCH - 1)
        frame_offset = (index + margin) * frame_size
        weight = min(index + 1, PATCH - index, 3)
        for (begin, end), (left, right) in zip(
            zip(offsets[:-1], offsets[1:], strict=True), shifts, strict=True
        ):
            shift = round(left * (1 - progress) + right * progress)
            table = bytes(max(0, min(255, x + shift)) for x in range(256))
            source = slice(frame_offset + begin, frame_offset + end)
            corrected = generated[source].translate(table)
            if weight < 3:
                corrected = bytes(
                    (a * (3 - weight) + b * weight + 1) // 3
                    for a, b in zip(original[source], corrected, strict=True)
                )
            result.extend(corrected)
    return bytes(result)


def apply_seam_windows(
    ff: FFmpeg,
    base: Path,
    output: Path,
    windows: tuple[tuple[int, bytes], ...],
    width: int,
    height: int,
    cancel: threading.Event,
) -> None:
    """Use generated context to correct the short patch. Copy the assembled audio track."""
    args = [*_BASE, "-i", str(base)]
    filters = []
    label = "0:v"
    last_end = 0
    for index, (start, content) in enumerate(sorted(windows), start=1):
        if start < max(3, last_end):
            raise ValueError("接缝修复区间重叠或越界。")
        last_end = start + PATCH
        model = write_input(output.parent, f"seam-window-{index}.mp4", content)
        temp = output.parent / f"seam-samples-{index}.yuv"
        original = _yuv_frames(ff, base, temp, start - 3, PATCH + 6, width, height, cancel)
        generated = _yuv_frames(ff, model, temp, CONTEXT - 3, PATCH + 6, width, height, cancel)
        patch = write_input(
            output.parent,
            f"seam-patch-{index}.yuv",
            _corrected_patch(original, generated, width * height),
        )
        args.extend(
            [
                "-f",
                "rawvideo",
                "-pixel_format",
                "yuv420p",
                "-video_size",
                f"{width}x{height}",
                "-framerate",
                str(FPS),
                "-i",
                str(patch),
            ]
        )
        filters.extend(
            [
                f"[{index}:v]setpts=PTS+{start}[p{index}]",
                f"[{label}][p{index}]overlay=eof_action=pass:repeatlast=0:"
                f"enable='between(n,{start},{start + PATCH - 1})'[s{index}]",
            ]
        )
        label = f"s{index}"
    ff.run(
        [
            *args,
            "-filter_complex",
            ";".join(filters),
            "-map",
            f"[{label}]",
            "-map",
            "0:a?",
            *_VIDEO,
            "-c:a",
            "copy",
            "-fps_mode",
            "passthrough",
            "-movflags",
            "+faststart",
            str(output),
        ],
        cancel,
        log=output.with_suffix(".log"),
    )


def render_seam_preview(
    ff: FFmpeg,
    base: Path,
    directory: Path,
    generated: bytes | None,
    aspect_ratio: str,
    cancel: threading.Event,
) -> bytes:
    if generated is not None:
        repaired = directory / "repaired.mp4"
        apply_seam_windows(
            ff, base, repaired, ((CONTEXT, generated),), *_GUIDE_CANVAS[aspect_ratio], cancel
        )
        base = repaired
    preview = directory / "preview.mp4"
    trim_preview(ff, base, preview, (WINDOW - PREVIEW) // 2, PREVIEW, cancel)
    return preview.read_bytes()
