"""封装、对齐、烧录与导出剧本字幕。"""

from __future__ import annotations

import array
import io
import math
import os
import re
import subprocess
import threading
import unicodedata
import wave
from collections.abc import Callable
from dataclasses import dataclass
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path

from core.model_providers.boundary import ModelProviderError, SpeechSegment
from core.model_providers.contracts import AssemblySubtitles, SubtitleCue
from core.model_providers.manifest import Capability, Role
from core.model_providers.recipe import MediaInput
from core.model_providers.registry import ProviderRegistry
from core.project_settings.subtitles import AUTO_FONT, SubtitleStyle, subtitle_fonts

from .ffmpeg import OUTPUT_CANVAS, FFmpeg, MediaToolCancelled
from .timeline import Progress, fill_canvas

_SCRIPT_SUBTITLE_HANDLER = "Slatehand Script Subtitles"
_STRONG_PUNCTUATION = re.compile(r"(?:……|\.{3}|[。！？!?])+[”’」』》\"'\)\]]*")
_WEAK_PUNCTUATION = re.compile(r"(?:——|[，、；：,;:])+[”’」』》\"'\)\]]*")
_TRAILING_WEAK_PUNCTUATION = re.compile(r"[，、；,;]+$")
_SPOKEN_TOKEN = re.compile(
    r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\u3040-\u30ff\uac00-\ud7af]"
    r"|[A-Za-z0-9]+(?:'[A-Za-z0-9]+)*"
)
_WRAP_ATOM = re.compile(
    r"……|\.{3}|——|\s+|[A-Za-z0-9]+(?:['’-][A-Za-z0-9]+)*|.",
    re.DOTALL,
)
_FORBIDDEN_LINE_START = frozenset("，。！？；：、”’」』》,.;:!?)]}…—")
_FORBIDDEN_LINE_END = frozenset("“‘「『《([")
_FULL_WIDTH_AMBIGUOUS = frozenset("…—“”‘’")
_MAX_DP_CELLS = 2_000_000
_MIN_ALIGNMENT_MATCH_RATIO = 0.25
# 视频对白实际开口通常在计划起点附近或略晚，前移容差收紧为 0.8s，避免把前置音效切进 ASR；
# 尾端保留更宽裕的后移容差以兼容表演停顿和慢语速。
_ALIGN_LEAD_DRIFT_SECONDS = 0.8
_ALIGN_TRAIL_DRIFT_SECONDS = 3.0
_ALIGN_SPAN_MERGE_GAP_SECONDS = 4.0
_VAD_FRAME_SECONDS = 0.02
_VAD_LEAD_PAD_SECONDS = 0.06
_VAD_TRAIL_PAD_SECONDS = 0.08
_VAD_MIN_SNR_DB = 10.0
_VAD_MIN_DURATION_SECONDS = 0.20

Transcriber = Callable[[bytes], tuple[SpeechSegment, ...]]


def optional_timed_transcriber(
    registry: ProviderRegistry | None, language: str
) -> Transcriber | None:
    """若当前已绑定支持时间码的 ASR 插件则返回转写入口，否则返回 None。"""
    if registry is None:
        return None
    try:
        prepared = registry.prepare_recipe(Capability.SPEECH_RECOGNIZE)
        execute = prepared.timed_transcriber()
    except (RuntimeError, ValueError):
        return None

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
    width: int,
    height: int,
    cancel: threading.Event,
    progress: Progress,
    *,
    transcribe: Transcriber | None = None,
) -> Path:
    planned = _split_with_bounds(options.cues, width=width, height=height)
    if not planned:
        return source
    cues = tuple(item[0] for item in planned)
    if transcribe is not None and not _has_overlapping_cues(cues):
        progress(0.86, "正在按成片音轨对齐剧本字幕。")
        cues = _align_cues_with_audio(ff, source, directory, planned, transcribe, cancel)
    segments = _subtitle_samples(cues)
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
            "-metadata:s:s:0",
            f"handler_name={_SCRIPT_SUBTITLE_HANDLER}",
            "-movflags",
            "+faststart",
            str(output),
        ]
    )
    progress(0.92, "正在烧录字幕并封装 MP4。" if options.burn else "正在封装可编辑字幕。")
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
    sample = (
        "这一刻，故事继续向前，风吹过远处的山谷。"
        if width >= height
        else "这一刻，故事继续向前，风吹过山谷。"
    )
    segments = (SubtitleCue(0, 1, sample),)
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
    segments: tuple[SubtitleCue, ...],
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


def extract_scene_subtitles(ff: FFmpeg, source: Path, directory: Path) -> bytes:
    streams = ff.probe(source, "-show_streams").get("streams", [])
    stream = next(
        (
            item
            for item in streams
            if item.get("codec_type") == "subtitle"
            and item.get("tags", {}).get("handler_name") == _SCRIPT_SUBTITLE_HANDLER
        ),
        None,
    )
    if stream is None:
        return b""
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
            f"0:{stream['index']}",
            str(target),
        ],
        threading.Event(),
        log=directory / "export.log",
    )
    return target.read_bytes()


# ---------------------------------------------------------------- 分句与音频对齐


@dataclass(frozen=True, slots=True)
class _CueBounds:
    hard_start: float
    hard_end: float
    allowed_start: float
    allowed_end: float


def _default_bounds_for_cues(
    cues: tuple[SubtitleCue, ...], *, duration: float
) -> tuple[_CueBounds, ...]:
    """为直接传入的短句重建所属连续语块边界，兼容先 split 再对齐的调用方式。"""
    bounds: list[_CueBounds] = []
    index = 0
    while index < len(cues):
        end_index = index + 1
        while (
            end_index < len(cues)
            and abs(cues[end_index].start - cues[end_index - 1].end) <= 1e-3
            and cues[end_index].window_start == cues[index].window_start
            and cues[end_index].window_end == cues[index].window_end
        ):
            end_index += 1
        merged = SubtitleCue(
            cues[index].start,
            cues[end_index - 1].end,
            cues[index].text,
            window_start=cues[index].window_start,
            window_end=cues[index].window_end,
        )
        block_bound = _bounds_for_cue(merged, duration=duration)
        bounds.extend([block_bound] * (end_index - index))
        index = end_index
    return tuple(bounds)


def _bounds_for_cue(cue: SubtitleCue, *, duration: float = float("inf")) -> _CueBounds:
    hard_start = max(0.0, cue.window_start) if cue.window_start is not None else 0.0
    hard_end = min(duration, cue.window_end) if cue.window_end is not None else duration
    if hard_end <= hard_start:
        hard_start, hard_end = 0.0, duration
    lead_drift = _ALIGN_LEAD_DRIFT_SECONDS
    trail_drift = max(_ALIGN_TRAIL_DRIFT_SECONDS, (cue.end - cue.start) * 0.5)
    allowed_start = max(hard_start, cue.start - lead_drift)
    allowed_end = min(hard_end, cue.end + trail_drift)
    if allowed_end <= allowed_start:
        allowed_start, allowed_end = hard_start, hard_end
    return _CueBounds(hard_start, hard_end, allowed_start, allowed_end)


def _split_with_bounds(
    cues: tuple[SubtitleCue, ...], *, width: int = 1920, height: int = 1080
) -> tuple[tuple[SubtitleCue, _CueBounds], ...]:
    max_units = 18.0 if width >= height else 12.0
    result: list[tuple[SubtitleCue, _CueBounds]] = []
    for cue in cues:
        parent_bounds = _bounds_for_cue(cue)
        parts = _split_cue_text(cue.text, max_units=max_units)
        if not parts:
            continue
        if len(parts) == 1:
            result.append(
                (
                    SubtitleCue(
                        cue.start,
                        cue.end,
                        parts[0],
                        window_start=cue.window_start,
                        window_end=cue.window_end,
                    ),
                    parent_bounds,
                )
            )
            continue
        weights = [_speech_weight(part) for part in parts]
        total = sum(weights)
        duration = cue.end - cue.start
        cursor = cue.start
        for index, (part, weight) in enumerate(zip(parts, weights, strict=True)):
            end = cue.end if index == len(parts) - 1 else cursor + duration * (weight / total)
            if end > cursor:
                result.append(
                    (
                        SubtitleCue(
                            cursor,
                            end,
                            part,
                            window_start=cue.window_start,
                            window_end=cue.window_end,
                        ),
                        parent_bounds,
                    )
                )
            cursor = end
    return tuple(result)


def split_subtitle_cues(
    cues: tuple[SubtitleCue, ...], *, width: int = 1920, height: int = 1080
) -> tuple[SubtitleCue, ...]:
    """把长句对白/旁白按标点与可读长度拆成自然短字幕，并按语速权重分配时间。"""
    return tuple(item[0] for item in _split_with_bounds(cues, width=width, height=height))


def _split_cue_text(text: str, *, max_units: float) -> list[str]:
    paragraphs = [line.strip() for line in text.splitlines() if line.strip()]
    clauses: list[str] = []
    for paragraph in paragraphs:
        sentences = _split_after_pattern(paragraph, _STRONG_PUNCTUATION)
        merged_sentences = _merge_short_sentences(sentences, max_units=max_units)
        for sentence in merged_sentences:
            if _cue_units(sentence) <= max_units:
                clauses.append(sentence)
                continue
            clauses.extend(_split_long_sentence(sentence, max_units=max_units))
    return clauses


def _split_after_pattern(text: str, pattern: re.Pattern[str]) -> list[str]:
    pieces: list[str] = []
    start = 0
    for match in pattern.finditer(text):
        piece = text[start : match.end()].strip()
        if piece:
            pieces.append(piece)
        start = match.end()
    tail = text[start:].strip()
    if tail:
        pieces.append(tail)
    return pieces


def _merge_short_sentences(sentences: list[str], *, max_units: float) -> list[str]:
    """把极短感叹/呼语（如「爹！」）与紧邻句子合并，避免字幕闪烁。"""
    if len(sentences) <= 1:
        return sentences
    merged: list[str] = []
    index = 0
    while index < len(sentences):
        current = sentences[index]
        if (
            _cue_units(current) <= 4.0
            and index + 1 < len(sentences)
            and _cue_units(_join_fragments(current, sentences[index + 1])) <= max_units
        ):
            merged.append(_join_fragments(current, sentences[index + 1]))
            index += 2
            continue
        if (
            _cue_units(current) <= 4.0
            and merged
            and _cue_units(_join_fragments(merged[-1], current)) <= max_units
        ):
            merged[-1] = _join_fragments(merged[-1], current)
            index += 1
            continue
        merged.append(current)
        index += 1
    return merged


def _split_long_sentence(sentence: str, *, max_units: float) -> list[str]:
    subclauses = _split_after_pattern(sentence, _WEAK_PUNCTUATION)
    if len(subclauses) > 1:
        grouped = _balance_fragments(subclauses, max_units=max_units)
        output: list[str] = []
        for index, group in enumerate(grouped):
            cleaned = (
                _TRAILING_WEAK_PUNCTUATION.sub("", group).strip()
                if index < len(grouped) - 1
                else group.strip()
            )
            if not cleaned:
                continue
            if _cue_units(cleaned) <= max_units:
                output.append(cleaned)
            else:
                output.extend(_wrap_line(cleaned, max_units=max_units))
        if output:
            return output
    return _wrap_line(sentence, max_units=max_units)


def _balance_fragments(fragments: list[str], *, max_units: float) -> list[str]:
    """把同一长句的逗号分句按尽量均衡的长度归组，避免末段只剩几个字。"""
    widths = [_cue_units(item) for item in fragments]
    total = sum(widths)
    target_groups = max(2, math.ceil(total / max_units))
    target = total / target_groups
    n = len(fragments)
    inf = float("inf")
    dp = [inf] * (n + 1)
    prev = [-1] * (n + 1)
    dp[0] = 0.0
    for end in range(1, n + 1):
        for start in range(end):
            group_text = _join_all(fragments[start:end])
            group_width = _cue_units(group_text)
            if group_width > max_units and end - start > 1:
                continue
            overflow = max(0.0, group_width - max_units)
            cost = dp[start] + (group_width - target) ** 2 + overflow * overflow * 100.0
            if cost < dp[end]:
                dp[end] = cost
                prev[end] = start
    groups: list[str] = []
    cursor = n
    while cursor > 0:
        start = prev[cursor]
        if start < 0:
            return fragments
        groups.append(_join_all(fragments[start:cursor]))
        cursor = start
    groups.reverse()
    return groups


def _join_fragments(left: str, right: str) -> str:
    if not left:
        return right
    if not right:
        return left
    if left[-1].isascii() and right[0].isascii() and not left[-1].isspace():
        return f"{left} {right}"
    return f"{left}{right}"


def _join_all(parts: list[str]) -> str:
    result = ""
    for part in parts:
        result = _join_fragments(result, part)
    return result


def _has_overlapping_cues(cues: tuple[SubtitleCue, ...]) -> bool:
    for previous, current in zip(cues, cues[1:], strict=False):
        if current.start < previous.end - 0.05:
            return True
    return False


def _align_cues_with_audio(
    ff: FFmpeg,
    source: Path,
    directory: Path,
    planned: tuple[tuple[SubtitleCue, _CueBounds], ...],
    transcribe: Transcriber,
    cancel: threading.Event,
) -> tuple[SubtitleCue, ...]:
    fallback = tuple(item[0] for item in planned)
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
        sample_rate = wav.getframerate()
        sample_width = wav.getsampwidth()
        channels = wav.getnchannels()
        total_frames = wav.getnframes()
        raw_frames = wav.readframes(total_frames)
    duration = total_frames / sample_rate if sample_rate > 0 else 0.0
    if duration <= 0 or not any(raw_frames):
        return fallback
    if cancel.is_set():
        raise MediaToolCancelled
    envelope = _extract_voice_envelope(ff, audio, directory, cancel)

    clamped_planned = [
        (
            cue,
            _CueBounds(
                max(0.0, min(bounds.hard_start, duration)),
                max(0.0, min(bounds.hard_end, duration)),
                max(0.0, min(bounds.allowed_start, duration)),
                max(0.0, min(bounds.allowed_end, duration)),
            ),
        )
        for cue, bounds in planned
    ]
    spans = _group_alignment_spans(clamped_planned, duration)
    aligned_all: list[SubtitleCue] = []
    log_lines: list[str] = []

    for span_start, span_end, items in spans:
        span_cues = tuple(cue for cue, _ in items)
        span_bounds = tuple(bounds for _, bounds in items)
        sliced = _slice_wav_bytes(
            raw_frames,
            sample_rate=sample_rate,
            sample_width=sample_width,
            channels=channels,
            start=span_start,
            end=span_end,
        )
        if not sliced:
            aligned_all.extend(span_cues)
            continue
        if cancel.is_set():
            raise MediaToolCancelled
        try:
            speech = transcribe(sliced)
        except (ModelProviderError, ValueError, RuntimeError) as exc:
            log_lines.append(f"音轨对齐回退到剧本时序（{span_start:.2f}-{span_end:.2f}s）：{exc}")
            aligned_all.extend(span_cues)
            continue
        if cancel.is_set():
            raise MediaToolCancelled
        shifted = tuple(
            SpeechSegment(
                shifted_start,
                shifted_end,
                item.text,
            )
            for item in speech
            if (shifted_end := min(span_end, span_start + item.end))
            > (shifted_start := max(span_start, span_start + item.start))
        )
        if envelope is not None:
            shifted = tuple(
                SpeechSegment(*envelope.trim(item.start, item.end), item.text) for item in shifted
            )
        aligned_span = align_cues_with_speech(span_cues, shifted, duration, bounds=span_bounds)
        if envelope is not None and aligned_span != span_cues:
            trimmed_span: list[SubtitleCue] = []
            for cue, bound in zip(aligned_span, span_bounds, strict=True):
                t_start, t_end = envelope.trim(cue.start, cue.end)
                t_start = max(bound.hard_start, t_start)
                t_end = min(bound.hard_end, t_end)
                if t_end <= t_start:
                    t_start, t_end = cue.start, cue.end
                trimmed_span.append(
                    SubtitleCue(
                        t_start,
                        t_end,
                        cue.text,
                        window_start=cue.window_start,
                        window_end=cue.window_end,
                    )
                )
            aligned_span = tuple(trimmed_span)
        aligned_all.extend(aligned_span)

    if log_lines:
        (directory / "alignment.log").write_text("\n".join(log_lines) + "\n", encoding="utf-8")
    return tuple(aligned_all)


def _group_alignment_spans(
    items: list[tuple[SubtitleCue, _CueBounds]], duration: float
) -> list[tuple[float, float, list[tuple[SubtitleCue, _CueBounds]]]]:
    """只把有台词/旁白覆盖的音频窗口交给 ASR，跳过无对白的音效/静音片段。"""
    spans: list[tuple[float, float, list[tuple[SubtitleCue, _CueBounds]]]] = []
    for cue, bounds in items:
        lo = max(0.0, min(bounds.allowed_start, cue.start))
        hi = min(duration, max(bounds.allowed_end, cue.end))
        if hi <= lo:
            lo, hi = max(0.0, cue.start), min(duration, cue.end)
        if spans and lo <= spans[-1][1] + _ALIGN_SPAN_MERGE_GAP_SECONDS:
            prev_lo, prev_hi, prev_items = spans[-1]
            prev_items.append((cue, bounds))
            spans[-1] = (min(prev_lo, lo), max(prev_hi, hi), prev_items)
        else:
            spans.append((lo, hi, [(cue, bounds)]))
    return spans


def _slice_wav_bytes(
    raw_frames: bytes,
    *,
    sample_rate: int,
    sample_width: int,
    channels: int,
    start: float,
    end: float,
) -> bytes:
    frame_bytes = sample_width * channels
    total_frames = len(raw_frames) // frame_bytes
    first = max(0, min(total_frames, math.floor(start * sample_rate)))
    last = max(first, min(total_frames, math.ceil(end * sample_rate)))
    segment = raw_frames[first * frame_bytes : last * frame_bytes]
    if not segment or not any(segment):
        return b""
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as target:
        target.setnchannels(channels)
        target.setsampwidth(sample_width)
        target.setframerate(sample_rate)
        target.writeframes(segment)
    return buffer.getvalue()


@dataclass(frozen=True, slots=True)
class VoiceEnvelope:
    """20ms 人声频段（250–3400Hz）能量包络，用于裁掉 Whisper 分段首尾静音。"""

    frame_db: tuple[float, ...]
    noise_floor_db: float
    frame_seconds: float = _VAD_FRAME_SECONDS

    @classmethod
    def from_pcm16(
        cls, pcm: bytes, sample_rate: int = 16000, frame_seconds: float = _VAD_FRAME_SECONDS
    ) -> VoiceEnvelope | None:
        samples = array.array("h")
        samples.frombytes(pcm[: len(pcm) - (len(pcm) % 2)])
        hop = max(1, round(sample_rate * frame_seconds))
        if len(samples) < hop:
            return None
        frame_db = tuple(
            20.0
            * math.log10(
                max(
                    math.sqrt(sum(sample * sample for sample in samples[index : index + hop]) / hop)
                    / 32768.0,
                    1e-6,
                )
            )
            for index in range(0, len(samples) - hop + 1, hop)
        )
        ordered = sorted(frame_db)
        noise_floor = ordered[int(len(ordered) * 0.15)]
        return cls(frame_db, noise_floor, frame_seconds)

    def trim(
        self,
        start: float,
        end: float,
        *,
        lead_pad: float = _VAD_LEAD_PAD_SECONDS,
        trail_pad: float = _VAD_TRAIL_PAD_SECONDS,
    ) -> tuple[float, float]:
        """收紧单段首尾静音；若背景声过重（信噪比不足）或无持续人声，则原样保留。"""
        if end <= start or not self.frame_db:
            return start, end
        first = max(0, math.floor(start / self.frame_seconds))
        last = min(len(self.frame_db), math.ceil(end / self.frame_seconds))
        if last - first < 6:
            return start, end
        segment = self.frame_db[first:last]
        peak = sorted(segment)[int(len(segment) * 0.95)]
        if peak - self.noise_floor_db < _VAD_MIN_SNR_DB:
            return start, end
        threshold = min(peak - 4.0, max(self.noise_floor_db + 12.0, peak - 15.0))
        length = len(segment)
        # 要求 100ms 窗内至少 3 帧超过阈值，过滤单帧水声/脚步/爆音干扰。
        active = [
            index
            for index in range(length)
            if segment[index] >= threshold
            and sum(
                1
                for value in segment[max(0, index - 2) : min(length, index + 3)]
                if value >= threshold
            )
            >= 3
        ]
        if not active:
            return start, end
        trimmed_start = max(start, (first + active[0]) * self.frame_seconds - lead_pad)
        trimmed_end = min(end, (first + active[-1] + 1) * self.frame_seconds + trail_pad)
        if trimmed_end - trimmed_start < _VAD_MIN_DURATION_SECONDS:
            return start, end
        return trimmed_start, trimmed_end


def _extract_voice_envelope(
    ff: FFmpeg, audio: Path, directory: Path, cancel: threading.Event
) -> VoiceEnvelope | None:
    pcm_path = directory / "voice-band.pcm"
    try:
        ff.run(
            [
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-i",
                str(audio),
                "-af",
                "highpass=f=250,lowpass=f=3400",
                "-ac",
                "1",
                "-ar",
                "16000",
                "-f",
                "s16le",
                str(pcm_path),
            ],
            cancel,
            log=directory / "voice-band.log",
        )
    except RuntimeError:
        return None
    return VoiceEnvelope.from_pcm16(pcm_path.read_bytes(), sample_rate=16000)


def align_cues_with_speech(
    cues: tuple[SubtitleCue, ...],
    speech: tuple[SpeechSegment, ...],
    duration: float,
    *,
    bounds: tuple[_CueBounds, ...] | None = None,
) -> tuple[SubtitleCue, ...]:
    """用带时间码的语音转写为剧本短句校准真实起止时间；受片段与计划时间窗约束，匹配度不足时保持原时序。"""
    if not cues or not speech or duration <= 0 or _has_overlapping_cues(cues):
        return cues

    resolved_bounds = (
        tuple(
            _CueBounds(
                max(0.0, min(item.hard_start, duration)),
                max(0.0, min(item.hard_end, duration)),
                max(0.0, min(item.allowed_start, duration)),
                max(0.0, min(item.allowed_end, duration)),
            )
            for item in bounds
        )
        if bounds is not None
        else _default_bounds_for_cues(cues, duration=duration)
    )

    script_tokens: list[str] = []
    token_windows: list[tuple[float, float]] = []
    clause_spans: list[tuple[int, int]] = []
    for cue, bound in zip(cues, resolved_bounds, strict=True):
        start_index = len(script_tokens)
        tokens = _spoken_tokens(cue.text)
        script_tokens.extend(tokens)
        token_windows.extend([(bound.allowed_start, bound.allowed_end)] * len(tokens))
        clause_spans.append((start_index, len(script_tokens)))

    asr_tokens: list[str] = []
    asr_times: list[tuple[float, float]] = []
    for segment in sorted(speech, key=lambda item: (item.start, item.end)):
        seg_start = max(0.0, min(segment.start, duration))
        seg_end = max(seg_start, min(segment.end, duration))
        if seg_end <= seg_start:
            continue
        tokens = _spoken_tokens(segment.text)
        if not tokens:
            continue
        weights = [_token_weight(token) for token in tokens]
        total_weight = sum(weights)
        cursor = seg_start
        for index, (token, weight) in enumerate(zip(tokens, weights, strict=True)):
            end_time = (
                seg_end
                if index == len(tokens) - 1
                else cursor + (seg_end - seg_start) * (weight / total_weight)
            )
            asr_tokens.append(token)
            asr_times.append((cursor, max(cursor, end_time)))
            cursor = end_time

    n, m = len(script_tokens), len(asr_tokens)
    if n == 0 or m == 0 or n * m > _MAX_DP_CELLS:
        return cues

    aligned, matched = _needleman_wunsch_align(script_tokens, asr_tokens, token_windows, asr_times)
    if matched / n < _MIN_ALIGNMENT_MATCH_RATIO:
        return cues

    raw_windows: list[tuple[float, float] | None] = []
    for (token_start, token_end), bound in zip(clause_spans, resolved_bounds, strict=True):
        indices = [aligned[i] for i in range(token_start, token_end) if aligned[i] is not None]
        if not indices:
            raw_windows.append(None)
            continue
        clamped_start = max(bound.allowed_start, min(asr_times[indices[0]][0], bound.allowed_end))
        clamped_end = max(bound.allowed_start, min(asr_times[indices[-1]][1], bound.allowed_end))
        if clamped_end - clamped_start < 0.15:
            raw_windows.append(None)
            continue
        raw_windows.append((clamped_start, clamped_end))

    if all(item is None for item in raw_windows):
        return cues

    filled = _interpolate_missing_windows(raw_windows, cues, resolved_bounds, duration)
    monotonic = _enforce_monotonic_windows(filled, resolved_bounds, duration)
    if monotonic is None:
        return cues
    return tuple(
        SubtitleCue(
            start,
            end,
            cue.text,
            window_start=cue.window_start,
            window_end=cue.window_end,
        )
        for (start, end), cue in zip(monotonic, cues, strict=True)
    )


def _spoken_tokens(text: str) -> list[str]:
    return [match.group(0).lower() for match in _SPOKEN_TOKEN.finditer(text)]


def _token_weight(token: str) -> float:
    if len(token) == 1 and not token.isascii():
        return 1.0
    return max(1.0, len(token) * 0.45)


def _token_sub_cost(left: str, right: str) -> tuple[float, bool]:
    if left == right:
        return 0.0, True
    if (
        left.isascii()
        and right.isascii()
        and len(left) >= 3
        and len(right) >= 3
        and SequenceMatcher(None, left, right).ratio() >= 0.7
    ):
        return 0.3, True
    # 1.0 < 2 * 0.85：同音错字优先一对一对齐，不向两侧漂移。
    return 1.0, False


def _needleman_wunsch_align(
    script_tokens: list[str],
    asr_tokens: list[str],
    token_windows: list[tuple[float, float]],
    asr_times: list[tuple[float, float]],
) -> tuple[list[int | None], int]:
    n, m = len(script_tokens), len(asr_tokens)
    gap = 0.85
    inf = float("inf")
    # 0 = diag, 1 = up (script gap), 2 = left (asr gap)
    trace = [bytearray(m + 1) for _ in range(n + 1)]
    prev_row = [j * gap for j in range(m + 1)]
    for j in range(1, m + 1):
        trace[0][j] = 2

    for i in range(1, n + 1):
        curr_row = [0.0] * (m + 1)
        curr_row[0] = i * gap
        row_trace = trace[i]
        row_trace[0] = 1
        s_tok = script_tokens[i - 1]
        win_lo, win_hi = token_windows[i - 1]
        for j in range(1, m + 1):
            a_start, a_end = asr_times[j - 1]
            if a_end < win_lo or a_start > win_hi:
                diag = inf
            else:
                sub_cost, _ = _token_sub_cost(s_tok, asr_tokens[j - 1])
                diag = prev_row[j - 1] + sub_cost
            up = prev_row[j] + gap
            left = curr_row[j - 1] + gap
            if diag <= up and diag <= left:
                curr_row[j] = diag
                row_trace[j] = 0
            elif up <= left:
                curr_row[j] = up
                row_trace[j] = 1
            else:
                curr_row[j] = left
                row_trace[j] = 2
        prev_row = curr_row

    mapping: list[int | None] = [None] * n
    matched = 0
    i, j = n, m
    while i > 0 or j > 0:
        move = trace[i][j]
        if move == 0:
            mapping[i - 1] = j - 1
            _, is_match = _token_sub_cost(script_tokens[i - 1], asr_tokens[j - 1])
            if is_match:
                matched += 1
            i -= 1
            j -= 1
        elif move == 1:
            i -= 1
        else:
            j -= 1
    return mapping, matched


def _interpolate_missing_windows(
    windows: list[tuple[float, float] | None],
    cues: tuple[SubtitleCue, ...],
    bounds: tuple[_CueBounds, ...],
    duration: float,
) -> list[tuple[float, float]]:
    result = list(windows)
    index = 0
    while index < len(result):
        if result[index] is not None:
            index += 1
            continue
        run_end = index
        while run_end < len(result) and result[run_end] is None:
            run_end += 1
        left_bound = result[index - 1][1] if index > 0 and result[index - 1] is not None else 0.0
        right_bound = (
            result[run_end][0]
            if run_end < len(result) and result[run_end] is not None
            else duration
        )
        left_bound = max(left_bound, bounds[index].hard_start)
        right_bound = min(right_bound, bounds[run_end - 1].hard_end)
        if right_bound <= left_bound:
            for k in range(index, run_end):
                result[k] = (
                    max(bounds[k].hard_start, min(cues[k].start, bounds[k].hard_end)),
                    max(bounds[k].hard_start, min(cues[k].end, bounds[k].hard_end)),
                )
        else:
            weights = [_speech_weight(cues[k].text) for k in range(index, run_end)]
            total = sum(weights)
            cursor = left_bound
            for offset, weight in enumerate(weights):
                k = index + offset
                end = (
                    right_bound
                    if k == run_end - 1
                    else cursor + (right_bound - left_bound) * (weight / total)
                )
                result[k] = (cursor, end)
                cursor = end
        index = run_end
    return [item for item in result if item is not None]


def _enforce_monotonic_windows(
    windows: list[tuple[float, float]],
    bounds: tuple[_CueBounds, ...],
    duration: float,
) -> list[tuple[float, float]] | None:
    resolved: list[tuple[float, float]] = []
    for (start, end), bound in zip(windows, bounds, strict=True):
        lo = max(0.0, min(bound.hard_start, duration))
        hi = max(lo, min(bound.hard_end, duration))
        clamped_start = max(lo, min(start, hi))
        clamped_end = max(lo, min(end, hi))
        if resolved and clamped_start < resolved[-1][1]:
            clamped_start = resolved[-1][1]
        if clamped_end <= clamped_start:
            return None
        resolved.append((clamped_start, clamped_end))
    return resolved


# ---------------------------------------------------------------- 字幕采样、SRT 与 ASS 显式换行


def _subtitle_samples(cues: tuple[SubtitleCue, ...]) -> tuple[SubtitleCue, ...]:
    """MP4 字幕轨每一时刻只显示一个 sample，重叠的台词在同一个 sample 中分行显示。"""
    events: dict[int, list[tuple[int, str | None]]] = {}
    for index, cue in enumerate(cues):
        start, end = round(cue.start * 1000), round(cue.end * 1000)
        text = "\n".join(line for line in cue.text.splitlines() if line.strip())
        if end > start and text:
            events.setdefault(start, []).append((index, text))
            events.setdefault(end, []).append((index, None))
    result = []
    active: dict[int, str] = {}
    previous = 0
    for time, changes in sorted(events.items()):
        if active:
            result.append(SubtitleCue(previous / 1000, time / 1000, "\n".join(active.values())))
        for index, text in changes:
            if text is None:
                del active[index]
            else:
                active[index] = text
        previous = time
    return tuple(result)


def to_srt(segments: tuple[SubtitleCue, ...]) -> bytes:
    blocks = [
        f"{index}\n{_timestamp(item.start)} --> {_timestamp(item.end)}\n{item.text}\n\n"
        for index, item in enumerate(segments, start=1)
    ]
    return "".join(blocks).encode("utf-8")


def to_ass(segments: tuple[SubtitleCue, ...], style: SubtitleStyle, width: int, height: int) -> str:
    scale = height / 1080
    margin = round(width * 0.06)
    primary = _ass_color(style.color)
    bottom = round(style.bottom_margin * scale)
    scaled_font = style.font_size * scale
    outline = style.outline_width * scale
    shadow = round(max(1.0, style.outline_width * 0.5) * scale, 2) if style.outline_width > 0 else 0
    usable_width = max(1.0, width - 2 * margin)
    # 留 6% 字体宽度余量，避免宽体中文字形触边。
    max_line_units = max(4.0, usable_width / (scaled_font * 1.06))
    header = (
        "[Script Info]\nScriptType: v4.00+\n"
        f"PlayResX: {width}\nPlayResY: {height}\n"
        "ScaledBorderAndShadow: yes\nWrapStyle: 0\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
        "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
        "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Default,{style.font_family},{scaled_font:g},{primary},{primary},"
        f"{_ass_color(style.outline_color)},&H80000000,0,0,0,0,100,100,0,0,1,"
        f"{outline:g},{shadow:g},2,{margin},{margin},{bottom},1\n\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    safe = str.maketrans({"\\": "＼", "{": "｛", "}": "｝"})
    events = []
    for cue in segments:
        start, end = _timestamp(cue.start, ass=True), _timestamp(cue.end, ass=True)
        if start != end:
            wrapped: list[str] = []
            for raw_line in cue.text.splitlines():
                stripped = raw_line.strip()
                if stripped:
                    wrapped.extend(
                        line.translate(safe)
                        for line in _wrap_line(
                            stripped, max_units=max_line_units, conservative=True
                        )
                    )
            if wrapped:
                text = r"\N".join(wrapped)
                events.append(f"Dialogue: 0,{start},{end},Default,,0,0,0,,{text}\n")
    return header + "".join(events)


def _wrap_line(text: str, *, max_units: float, conservative: bool = False) -> list[str]:
    """显式均衡换行（不依赖 libass/libunibreak），兼顾中文避头点与英文整词不拆。"""
    width_fn = _render_units if conservative else _cue_units
    if width_fn(text) <= max_units:
        return [text]
    atoms = _wrapping_atoms(text)
    if len(atoms) <= 1:
        return [text]

    total = sum(width_fn(atom) for atom in atoms)
    num_lines = max(2, math.ceil(total / max_units))
    target = total / num_lines
    n = len(atoms)
    inf = float("inf")
    dp = [inf] * (n + 1)
    prev = [-1] * (n + 1)
    dp[0] = 0.0

    for end in range(1, n + 1):
        line_width = 0.0
        for start in range(end - 1, -1, -1):
            line_width += width_fn(atoms[start])
            if line_width > max_units and end - start > 1:
                break
            chunk = "".join(atoms[start:end]).strip()
            if not chunk:
                continue
            chunk_width = width_fn(chunk)
            overflow = max(0.0, chunk_width - max_units)
            # 每增加一行收固定行成本（大于标点奖励），绝不为了凑标点而多拆出多余行。
            break_bonus = 0.0
            if end < n:
                last_char = chunk[-1]
                if last_char in _FORBIDDEN_LINE_START:
                    break_bonus = -32.0
                elif atoms[end].isspace() or atoms[end - 1].isspace():
                    break_bonus = -4.0
            cost = (
                dp[start]
                + 80.0
                + (chunk_width - target) ** 2
                + overflow * overflow * 400.0
                + break_bonus
            )
            if cost < dp[end]:
                dp[end] = cost
                prev[end] = start

    lines: list[str] = []
    cursor = n
    while cursor > 0:
        start = prev[cursor]
        if start < 0:
            return [text]
        chunk = "".join(atoms[start:cursor]).strip()
        if chunk:
            lines.append(chunk)
        cursor = start
    lines.reverse()
    return lines or [text]


def _wrapping_atoms(text: str) -> list[str]:
    raw = _WRAP_ATOM.findall(text)
    atoms: list[str] = []
    carry_prefix = ""
    for item in raw:
        if carry_prefix:
            item = carry_prefix + item
            carry_prefix = ""
        if item in _FORBIDDEN_LINE_END:
            carry_prefix = item
            continue
        if atoms and len(item) == 1 and item in _FORBIDDEN_LINE_START:
            atoms[-1] += item
            continue
        if atoms and item in {"……", "...", "——"}:
            atoms[-1] += item
            continue
        atoms.append(item)
    if carry_prefix:
        if atoms:
            atoms[-1] += carry_prefix
        else:
            atoms.append(carry_prefix)
    return atoms


def _cue_units(text: str) -> float:
    return sum(_char_units(char, conservative=False) for char in text)


def _render_units(text: str) -> float:
    return sum(_char_units(char, conservative=True) for char in text)


def _char_units(char: str, *, conservative: bool) -> float:
    if char in _FULL_WIDTH_AMBIGUOUS or unicodedata.east_asian_width(char) in {"W", "F"}:
        return 1.0
    if char.isspace():
        return 0.30 if conservative else 0.26
    if char in "ilI1|.,:;!'`\"()[]{}":
        return 0.34 if conservative else 0.28
    if char in "WM@#%&":
        return 0.80 if conservative else 0.72
    if char.isupper():
        return 0.66 if conservative else 0.58
    return 0.54 if conservative else 0.44


def _speech_weight(text: str) -> float:
    tokens = _spoken_tokens(text)
    spoken = sum(_token_weight(token) for token in tokens)
    pauses = sum(0.7 for ch in text if ch in "。！？!?…") + sum(
        0.35 for ch in text if ch in "，、；,;:"
    )
    return max(1.0, spoken + pauses)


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
