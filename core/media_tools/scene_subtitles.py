"""按 Scene 成片音轨转写、封装可编辑字幕，并按需烧录。"""

from __future__ import annotations

import os
import subprocess
import threading
import wave
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path

from core.model_providers.boundary import SpeechSegment
from core.model_providers.contracts import AssemblySubtitles
from core.model_providers.manifest import Capability, Role
from core.model_providers.recipe import MediaInput
from core.model_providers.registry import ProviderRegistry
from core.project_settings.subtitles import AUTO_FONT, SubtitleStyle, subtitle_fonts

from .ffmpeg import OUTPUT_CANVAS, FFmpeg, MediaToolCancelled
from .timeline import Progress, fill_canvas

Transcriber = Callable[[bytes], tuple[SpeechSegment, ...]]


def prepare_transcriber(registry: ProviderRegistry, language: str) -> Transcriber:
    prepared = registry.prepare_recipe(Capability.SPEECH_RECOGNIZE)
    execute = prepared.timed_transcriber()

    def transcribe(audio: bytes) -> tuple[SpeechSegment, ...]:
        request, _ = prepared.request(
            roles={Role.LANGUAGE: language},
            media={Role.SOURCE_AUDIO: (MediaInput("audio/wav", audio),)},
        )
        result = execute(request)
        if not isinstance(result, tuple) or not all(
            isinstance(item, SpeechSegment) for item in result
        ):
            raise ValueError("语音转写 Provider 返回了不合法的字幕分段。")
        return result

    return transcribe


def render_scene_subtitles(
    ff: FFmpeg,
    source: Path,
    directory: Path,
    options: AssemblySubtitles,
    transcribe: Transcriber,
    width: int,
    height: int,
    cancel: threading.Event,
    progress: Progress,
) -> Path:
    progress(0.78, "正在转写 Scene 成片音轨。")
    segments = transcribe_scene(ff, source, directory, transcribe, cancel)
    if not segments:
        return source
    subtitles = directory / "scene.srt"
    subtitles.write_bytes(to_srt(segments))
    output = directory / "captioned.mp4"
    command = ["-hide_banner", "-loglevel", "error", "-y", "-i", str(source), "-i", str(subtitles)]
    encoder = ff
    language = {"zh": "zho", "en": "eng"}.get(options.language, "und")
    if options.burn:
        encoder = FFmpeg(subtitle_encoder(ff.ffmpeg), ff.ffprobe)
        command.extend(
            [
                "-vf",
                _ass_filter(directory, segments, options.style, width, height),
                "-c:v",
                "libx264",
                "-preset",
                "medium",
                "-crf",
                "18",
                "-pix_fmt",
                "yuv420p",
            ]
        )
    else:
        command.extend(["-c:v", "copy"])
    command.extend(
        [
            "-map",
            "0:v:0",
            "-map",
            "0:a:0",
            "-map",
            "1:s:0",
            "-c:a",
            "copy",
            "-c:s",
            "mov_text",
            "-disposition:s:0",
            "0",
            "-metadata:s:s:0",
            f"language={language}",
            "-movflags",
            "+faststart",
            str(output),
        ]
    )
    progress(0.9, "正在烧录字幕并封装 MP4。" if options.burn else "正在封装可编辑字幕。")
    encoder.run(command, cancel, log=directory / "subtitles.log", cwd=directory)
    return output


def render_subtitle_preview(
    ff: FFmpeg,
    directory: Path,
    aspect_ratio: str,
    style: SubtitleStyle,
    background: Path | None,
) -> bytes:
    """在真实成片画布上绘制一帧，然后缩小供 Web 预览。"""
    width, height = OUTPUT_CANVAS[aspect_ratio]
    encoder = FFmpeg(subtitle_encoder(ff.ffmpeg), ff.ffprobe)
    source = ["-f", "lavfi", "-i", f"color=c=black:s={width}x{height}:r=24"]
    graph = "[0:v]"
    if background is not None:
        source.extend(["-i", str(background)])
        graph = f"[1:v]{fill_canvas(width, height)},format=yuva420p,setsar=1[bg];[0:v][bg]overlay,"
    segments = (SpeechSegment(0, 1, "这一刻，故事继续。"),)
    ass = _ass_filter(directory, segments, style, width, height)
    graph += f"{ass},scale=iw/2:ih/2:flags=lanczos[preview]"
    output = directory / "preview.png"
    encoder.run(
        [
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-filter_complex_threads",
            "1",
            *source,
            "-filter_complex",
            graph,
            "-map",
            "[preview]",
            "-frames:v",
            "1",
            "-threads",
            "1",
            str(output),
        ],
        threading.Event(),
        log=directory / "preview.log",
        cwd=directory,
    )
    return output.read_bytes()


def _ass_filter(
    directory: Path,
    segments: tuple[SpeechSegment, ...],
    style: SubtitleStyle,
    width: int,
    height: int,
) -> str:
    font_option = ""
    if style.font_family != AUTO_FONT:
        font = subtitle_fonts().get(style.font_family)
        if font is None:
            raise ValueError(f"字幕字体「{style.font_family}」已找不到，请更新全局字幕样式。")
        fonts_dir = directory / "fonts"
        fonts_dir.mkdir()
        (fonts_dir / ("font" + font.suffix.lower())).write_bytes(font.read_bytes())
        font_option = ":fontsdir=fonts"
    (directory / "scene.ass").write_text(to_ass(segments, style, width, height), encoding="utf-8")
    return f"ass=scene.ass{font_option}"


def extract_scene_subtitles(
    ff: FFmpeg, source: Path, directory: Path, registry: ProviderRegistry
) -> bytes:
    cancel = threading.Event()
    stream_types = {
        item.get("codec_type") for item in ff.probe(source, "-show_streams").get("streams", [])
    }
    if "subtitle" not in stream_types:
        if "audio" not in stream_types:
            return b""
        return to_srt(
            transcribe_scene(
                ff,
                source,
                directory,
                lambda audio: prepare_transcriber(registry, "auto")(audio),
                cancel,
            )
        )
    target = directory / "scene.srt"
    ff.run(
        [
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(source),
            "-map",
            "0:s:0",
            str(target),
        ],
        cancel,
        log=directory / "export.log",
    )
    return target.read_bytes()


def transcribe_scene(
    ff: FFmpeg, source: Path, directory: Path, transcribe: Transcriber, cancel: threading.Event
) -> tuple[SpeechSegment, ...]:
    audio = directory / "speech.wav"
    ff.run(
        [
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(source),
            "-map",
            "0:a:0",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-c:a",
            "pcm_s16le",
            str(audio),
        ],
        cancel,
        log=directory / "speech.log",
    )
    with wave.open(str(audio), "rb") as wav:
        duration = wav.getnframes() / wav.getframerate()
        if not any(wav.readframes(wav.getnframes())):
            return ()
    if cancel.is_set():
        raise MediaToolCancelled
    result = transcribe(audio.read_bytes())
    if cancel.is_set():
        raise MediaToolCancelled
    return _bounded_segments(result, duration)


def _bounded_segments(
    segments: tuple[SpeechSegment, ...], duration: float
) -> tuple[SpeechSegment, ...]:
    ordered = sorted(segments, key=lambda item: (item.start, item.end))
    result = []
    for index, item in enumerate(ordered):
        following = ordered[index + 1].start if index + 1 < len(ordered) else duration
        end = min(item.end, following, duration)
        text = " ".join(item.text.split())
        if round(end * 100) > round(item.start * 100) and text:
            result.append(SpeechSegment(item.start, end, text))
    return tuple(result)


def to_srt(segments: tuple[SpeechSegment, ...]) -> bytes:
    blocks = [
        f"{index}\n{_timestamp(item.start)} --> {_timestamp(item.end)}\n{item.text}\n\n"
        for index, item in enumerate(segments, start=1)
    ]
    return "".join(blocks).encode("utf-8")


def to_ass(
    segments: tuple[SpeechSegment, ...], style: SubtitleStyle, width: int, height: int
) -> str:
    scale = height / 1080
    margin = round(width * 0.05)
    primary = _ass_color(style.color)
    bottom = round(style.bottom_margin * scale)
    header = (
        "[Script Info]\nScriptType: v4.00+\n"
        f"PlayResX: {width}\nPlayResY: {height}\n"
        "ScaledBorderAndShadow: yes\nWrapStyle: 0\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
        "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
        "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Default,{style.font_family},{style.font_size * scale:g},{primary},{primary},"
        f"{_ass_color(style.outline_color)},&H00000000,0,0,0,0,100,100,0,0,1,"
        f"{style.outline_width * scale:g},0,2,{margin},{margin},{bottom},1\n\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    safe = str.maketrans({"\\": "＼", "{": "｛", "}": "｝"})
    return header + "".join(
        f"Dialogue: 0,{_timestamp(item.start, ass=True)},{_timestamp(item.end, ass=True)},"
        f"Default,,0,0,0,,{item.text.translate(safe)}\n"
        for item in segments
    )


def _timestamp(seconds: float, *, ass: bool = False) -> str:
    unit = 100 if ass else 1000
    whole, fraction = divmod(round(seconds * unit), unit)
    minutes, seconds = divmod(whole, 60)
    hours, minutes = divmod(minutes, 60)
    if ass:
        return f"{hours}:{minutes:02d}:{seconds:02d}.{fraction:02d}"
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{fraction:03d}"


def _ass_color(color: str) -> str:
    return f"&H00{color[5:7]}{color[3:5]}{color[1:3]}"


def subtitle_encoder(ffmpeg: str) -> str:
    return _find_subtitle_encoder(ffmpeg, os.environ.get("SLATEHAND_SUBTITLE_FFMPEG"))


@lru_cache(maxsize=8)
def _find_subtitle_encoder(ffmpeg: str, explicit: str | None = None) -> str:
    candidates = (
        (explicit,)
        if explicit
        else (
            ffmpeg,
            "/opt/homebrew/opt/ffmpeg-full/bin/ffmpeg",
            "/usr/local/opt/ffmpeg-full/bin/ffmpeg",
            "/Applications/kdenlive.app/Contents/MacOS/ffmpeg",
        )
    )
    for binary in dict.fromkeys(candidates):
        try:
            result = subprocess.run(
                [binary, "-hide_banner", "-filters"], capture_output=True, text=True, timeout=5
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        if result.returncode == 0 and any(
            fields[1] == "ass"
            for line in result.stdout.splitlines()
            if len(fields := line.split()) > 2
        ):
            return binary
    raise RuntimeError("字幕烧录需要带 libass 的 FFmpeg，可通过 SLATEHAND_SUBTITLE_FFMPEG 指定。")
