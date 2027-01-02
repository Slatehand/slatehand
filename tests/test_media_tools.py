"""Core 本机确定性媒体工具：执行器生命周期、真实 FFmpeg 渲染与 Playground 闭环。"""

from __future__ import annotations

import array
import hashlib
import json
import math
import subprocess
import threading
import time
from pathlib import Path

import pytest

from core.media_tools import install_local_media_tools
from core.media_tools.executor import LocalMediaExecutor
from core.media_tools.ffmpeg import FFmpeg, MediaToolCancelled
from core.media_tools.providers import (
    LocalAnimaticProvider,
    LocalAudioRemixProvider,
    LocalFinalAssemblyProvider,
    LocalPanoViewProvider,
    LocalVideoFrameProvider,
)
from core.media_tools.tools import PANO_OUTPUT_SIZES, pano_vertical_fov, render_pano_view
from core.model_providers.boundary import GenerationPhase, ModelProviderError, ProviderHandle
from core.model_providers.contracts import (
    AnimaticClip,
    AnimaticNarration,
    AnimaticRequest,
    AssemblyClip,
    AssemblyNarration,
    AudioRemixRequest,
    FinalAssemblyRequest,
    PanoViewRequest,
    VideoFrameRequest,
    image_dimensions,
)
from core.model_providers.registry import ProviderRegistry

_TERMINAL = {GenerationPhase.SUCCEEDED, GenerationPhase.FAILED, GenerationPhase.CANCELLED}


def _wait(observe, timeout: float = 60.0):
    observation = observe()
    deadline = time.monotonic() + timeout
    while observation.phase not in _TERMINAL:
        assert time.monotonic() < deadline, observation.message
        time.sleep(0.02)
        observation = observe()
    return observation


@pytest.fixture
def executor(tmp_path: Path):
    value = LocalMediaExecutor(tmp_path / "media-tools")
    yield value
    value.close()


# ---------------------------------------------------------------- 执行器


def _write(directory: Path, content: bytes = b"output") -> Path:
    path = directory / "output.bin"
    path.write_bytes(content)
    return path


def test_success_describes_artifact_and_serves_bytes(executor: LocalMediaExecutor) -> None:
    def job(directory, cancel, progress):
        progress(0.5, "一半")
        return _write(directory, b"hello")

    task = executor.submit("light", job, media_type="image/png", failure_code="x_failed")
    observation = _wait(lambda: executor.observe(task))

    assert observation.phase is GenerationPhase.SUCCEEDED
    assert observation.progress == 1.0
    assert observation.artifact.artifact_id == task
    assert observation.artifact.sha256 == hashlib.sha256(b"hello").hexdigest()
    assert observation.artifact.byte_count == 5
    assert observation.artifact.duration_seconds is None
    assert executor.read_artifact(task, task) == b"hello"
    with pytest.raises(ModelProviderError):
        executor.read_artifact(task, "other")


def test_failure_reports_tool_error_code(executor: LocalMediaExecutor) -> None:
    def job(directory, cancel, progress):
        raise ValueError("源视频不能完整解码。")

    task = executor.submit("light", job, media_type="image/png", failure_code="frame_failed")
    observation = _wait(lambda: executor.observe(task))

    assert observation.phase is GenerationPhase.FAILED
    assert observation.error_code == "frame_failed"
    assert "源视频不能完整解码" in observation.message
    assert observation.retryable is False


def test_cancel_running_and_queued_tasks(executor: LocalMediaExecutor) -> None:
    started = threading.Event()
    ran_second = threading.Event()

    def blocking(directory, cancel, progress):
        started.set()
        while not cancel.is_set():
            time.sleep(0.01)
        raise MediaToolCancelled

    def second(directory, cancel, progress):
        ran_second.set()
        return _write(directory)

    first = executor.submit("heavy", blocking, media_type="video/mp4", failure_code="x")
    queued = executor.submit("heavy", second, media_type="video/mp4", failure_code="x")
    assert started.wait(5)

    assert executor.cancel(queued).phase is GenerationPhase.CANCELLED
    executor.cancel(first)
    assert _wait(lambda: executor.observe(first)).phase is GenerationPhase.CANCELLED
    time.sleep(0.1)
    assert not ran_second.is_set()


def test_restart_preserves_completed_artifact_and_discards_partial_output(tmp_path: Path) -> None:
    root = tmp_path / "media-tools"
    first = LocalMediaExecutor(root)

    def fail(directory, cancel, progress):
        _write(directory, b"partial")
        raise RuntimeError("渲染未完成")

    task = first.submit(
        "light", lambda d, c, p: _write(d), media_type="image/png", failure_code="x"
    )
    failed = first.submit("light", fail, media_type="image/png", failure_code="x")
    completed = _wait(lambda: first.observe(task))
    assert completed.phase is GenerationPhase.SUCCEEDED
    assert _wait(lambda: first.observe(failed)).phase is GenerationPhase.FAILED
    first.close()

    second = LocalMediaExecutor(root)
    try:
        assert second.observe(task) == completed
        assert second.read_artifact(task, completed.artifact.artifact_id) == b"output"
        observation = second.observe(failed)
        assert observation.phase is GenerationPhase.FAILED
        assert observation.error_code == "local_task_lost"
        assert observation.retryable is True
        assert sorted(item.name for item in root.iterdir()) == [task]
    finally:
        second.close()


def test_finished_tasks_expire_after_retention(tmp_path: Path) -> None:
    executor = LocalMediaExecutor(tmp_path / "media-tools", retention_seconds=0)
    try:
        old = executor.submit("light", lambda d, c, p: _write(d), media_type="x", failure_code="x")
        _wait(lambda: executor.observe(old))
        executor.submit("light", lambda d, c, p: _write(d), media_type="x", failure_code="x")
        assert executor.observe(old).error_code == "local_task_lost"
        assert not (tmp_path / "media-tools" / old).exists()
    finally:
        executor.close()


def test_handle_must_belong_to_the_tool(executor: LocalMediaExecutor) -> None:
    provider = LocalVideoFrameProvider(executor, FFmpeg("ffmpeg", "ffprobe"))
    with pytest.raises(ModelProviderError) as error:
        provider.observe(ProviderHandle("ffmpeg.pano_view", 1, "a" * 32))
    assert error.value.code == "invalid_handle"
    with pytest.raises(TypeError):
        provider.submit(object())


def test_install_registers_five_tools_only_when_ffmpeg_exists(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(FFmpeg, "discover", classmethod(lambda cls: None))
    registry = ProviderRegistry()
    assert install_local_media_tools(registry, tmp_path / "missing") is None
    assert not any(registry.available(tool) for tool in ("final_assembly", "pano_view"))

    monkeypatch.setattr(FFmpeg, "discover", classmethod(lambda cls: cls("ffmpeg", "ffprobe")))
    executor = install_local_media_tools(registry, tmp_path / "present")
    try:
        assert executor is not None
        tools = ("final_assembly", "animatic", "video_frame", "pano_view", "audio_remix")
        assert all(registry.available(tool) for tool in tools)
        assert registry.resolve("final_assembly").plugin_id == "ffmpeg.final-assembly"
    finally:
        executor.close()


# ---------------------------------------------------------------- 真实 FFmpeg


@pytest.fixture
def ff() -> FFmpeg:
    value = FFmpeg.discover()
    if value is None:
        pytest.skip("需要 FFmpeg")
    return value


def _ffmpeg(*arguments: str) -> None:
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *arguments],
        check=True,
        capture_output=True,
        timeout=60,
    )


def _color_clip(path: Path, color: str, duration: float, *, audio: bool = True) -> bytes:
    sources = ["-f", "lavfi", "-i", f"color=c={color}:s=320x180:r=24:d={duration}"]
    if audio:
        sources += ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-shortest", "-c:a", "aac"]
    _ffmpeg(*sources, "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path))
    return path.read_bytes()


def _tone(path: Path, frequency: int, duration: float, rate: int = 48000) -> bytes:
    _ffmpeg(
        "-f",
        "lavfi",
        "-i",
        f"sine=frequency={frequency}:sample_rate={rate}:duration={duration}",
        "-c:a",
        "pcm_s16le",
        str(path),
    )
    return path.read_bytes()


def _probe(content: bytes, directory: Path) -> dict:
    path = directory / f"probe-{hashlib.sha256(content).hexdigest()[:8]}"
    path.write_bytes(content)
    return json.loads(
        subprocess.run(
            ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
    )


def _run(provider, request):
    handle = provider.submit(request)
    observation = _wait(lambda: provider.observe(handle))
    assert observation.phase is GenerationPhase.SUCCEEDED, observation.message
    content = provider.read_artifact(handle, observation.artifact.artifact_id)
    assert hashlib.sha256(content).hexdigest() == observation.artifact.sha256
    return observation, content


def test_ffmpeg_run_terminates_process_on_cancel(ff: FFmpeg, tmp_path: Path) -> None:
    cancel = threading.Event()
    threading.Timer(0.3, cancel.set).start()
    started = time.monotonic()
    with pytest.raises(MediaToolCancelled):
        ff.run(
            ["-re", "-f", "lavfi", "-i", "anullsrc", "-t", "60", "-f", "null", "-"],
            cancel,
            log=tmp_path / "run.log",
        )
    assert time.monotonic() - started < 5


def test_final_assembly_renders_seam_blend_and_late_narration(
    ff: FFmpeg, executor: LocalMediaExecutor, tmp_path: Path
) -> None:
    clips = [
        _color_clip(tmp_path / f"{color}.mp4", color, 0.8) for color in ("red", "green", "blue")
    ]
    narration = _tone(tmp_path / "narration.wav", 700, 1.2)
    request = FinalAssemblyRequest(
        tuple(
            AssemblyClip(content, transition, duration)
            for content, transition, duration in zip(
                clips, (None, None, "seam_blend"), (0.8, 0.8, 1.2), strict=True
            )
        ),
        (AssemblyNarration(narration, 2),),
        "16:9",
        0.2,
    )

    observation, content = _run(LocalFinalAssemblyProvider(executor, ff), request)

    # 0.8 + 0.8 + 1.2 − 0.2 融合 = 2.6；旁白从第 3 段起点 1.4 秒开始，1.2 秒内结束。
    probe = _probe(content, tmp_path)
    assert {item["codec_type"] for item in probe["streams"]} == {"video", "audio"}
    assert float(probe["format"]["duration"]) == pytest.approx(2.6, abs=0.05)
    assert observation.artifact.duration_seconds == pytest.approx(
        float(probe["format"]["duration"]), abs=1e-5
    )
    video = next(item for item in probe["streams"] if item["codec_type"] == "video")
    assert (video["width"], video["height"]) == (1920, 1080)


def test_final_assembly_crops_silent_clip_to_two_to_one(
    ff: FFmpeg, executor: LocalMediaExecutor, tmp_path: Path
) -> None:
    clip = _color_clip(tmp_path / "red.mp4", "red", 0.5, audio=False)
    request = FinalAssemblyRequest((AssemblyClip(clip, None, 0.5),), (), "2:1")

    _observation, content = _run(LocalFinalAssemblyProvider(executor, ff), request)

    video = next(
        item for item in _probe(content, tmp_path)["streams"] if item["codec_type"] == "video"
    )
    assert (video["width"], video["height"]) == (1920, 960)


def test_animatic_renders_stills_with_narration(
    ff: FFmpeg, executor: LocalMediaExecutor, tmp_path: Path
) -> None:
    stills = []
    for color in ("red", "green", "blue"):
        path = tmp_path / f"{color}.png"
        _ffmpeg("-f", "lavfi", "-i", f"color=c={color}:s=320x180", "-frames:v", "1", str(path))
        stills.append(path.read_bytes())
    narration = _tone(tmp_path / "narration.wav", 700, 1.2)
    request = AnimaticRequest(
        tuple(
            AnimaticClip(content, transition, duration)
            for content, transition, duration in zip(
                stills, (None, None, "seam_blend"), (0.8, 0.8, 1.2), strict=True
            )
        ),
        (AnimaticNarration(narration, 2),),
        "9:16",
        0.2,
    )

    observation, content = _run(LocalAnimaticProvider(executor, ff), request)

    probe = _probe(content, tmp_path)
    assert {item["codec_type"] for item in probe["streams"]} == {"video", "audio"}
    assert float(probe["format"]["duration"]) == pytest.approx(2.6, abs=0.05)
    video = next(item for item in probe["streams"] if item["codec_type"] == "video")
    assert (video["width"], video["height"]) == (1080, 1920)
    assert observation.artifact.media_type == "video/mp4"


def _center_rgb(content: bytes, directory: Path) -> tuple[int, int, int]:
    width, height = image_dimensions(content)
    path = directory / f"center-{hashlib.sha256(content).hexdigest()[:8]}.png"
    path.write_bytes(content)
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(path), "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
        check=True,
        capture_output=True,
        timeout=60,
    ).stdout
    offset = ((height // 2) * width + width // 2) * 3
    return tuple(raw[offset : offset + 3])


def test_video_frame_selects_index_and_reports_range(
    ff: FFmpeg, executor: LocalMediaExecutor, tmp_path: Path
) -> None:
    source = tmp_path / "source.mp4"
    _ffmpeg(
        "-f",
        "lavfi",
        "-i",
        "color=c=red:s=64x64:r=5:d=0.6",
        "-f",
        "lavfi",
        "-i",
        "color=c=blue:s=64x64:r=5:d=0.4",
        "-filter_complex",
        "[0:v][1:v]concat=n=2:v=1[v]",
        "-map",
        "[v]",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        str(source),
    )
    provider = LocalVideoFrameProvider(executor, ff)

    _observation, first = _run(provider, VideoFrameRequest(source.read_bytes(), 0))
    _observation, last = _run(provider, VideoFrameRequest(source.read_bytes(), 4))
    red, _green, blue = _center_rgb(first, tmp_path)
    assert red > 200 and blue < 60
    red, _green, blue = _center_rgb(last, tmp_path)
    assert blue > 200 and red < 60

    handle = provider.submit(VideoFrameRequest(source.read_bytes(), 5))
    failed = _wait(lambda: provider.observe(handle))
    assert failed.phase is GenerationPhase.FAILED
    assert "0-4" in failed.message


# 经度色带：以全景正中为 0°，0° 红、90° 绿、180° 蓝、270° 黄，每条宽 90°。
_LONGITUDE_BANDS = (
    "st(0,floor(mod(X*360/W+225,360)/90))",
    "255*(eq(ld(0),0)+eq(ld(0),3))",
    "255*(eq(ld(0),1)+eq(ld(0),3))",
    "255*eq(ld(0),2)",
)
# 纬度色带：上半球红、下半球蓝。
_LATITUDE_BANDS = ("st(0,lt(Y,H/2))", "255*ld(0)", "0", "255*(1-ld(0))")


def _make_pano(path: Path, bands: tuple[str, ...], size: str = "2048x1024") -> bytes:
    store, red, green, blue = bands
    _ffmpeg(
        "-f",
        "lavfi",
        "-i",
        f"color=black:s={size},format=rgb24",
        "-vf",
        f"geq=r='{store};{red}':g='{store};{green}':b='{store};{blue}'",
        "-frames:v",
        "1",
        str(path),
    )
    return path.read_bytes()


def _view(ff: FFmpeg, directory: Path, pano: bytes, **view) -> bytes:
    directory.mkdir()
    geometry = {"yaw_deg": 0.0, "pitch_deg": 0.0, "hfov_deg": 60.0, "aspect_ratio": "16:9"}
    request = PanoViewRequest(pano, **{**geometry, **view})
    return render_pano_view(ff, request, directory, threading.Event(), lambda *_: None).read_bytes()


def test_pano_vertical_fov_uses_perspective_formula() -> None:
    assert pano_vertical_fov(90, 2048, 1152) == pytest.approx(58.7155, abs=1e-3)
    assert pano_vertical_fov(90, 1152, 2048) == pytest.approx(121.2845, abs=1e-3)
    assert pano_vertical_fov(90, 2048, 1024) == pytest.approx(53.1301, abs=1e-3)
    assert PANO_OUTPUT_SIZES == {"16:9": (2048, 1152), "9:16": (1152, 2048), "2:1": (2048, 1024)}


@pytest.mark.parametrize(
    ("yaw", "expected"),
    [(0, (255, 0, 0)), (90, (0, 255, 0)), (180, (0, 0, 255)), (270, (255, 255, 0))],
)
def test_pano_yaw_is_clockwise_from_panorama_center(ff, tmp_path: Path, yaw, expected) -> None:
    pano = _make_pano(tmp_path / "pano.png", _LONGITUDE_BANDS)
    assert _center_rgb(_view(ff, tmp_path / "view", pano, yaw_deg=float(yaw)), tmp_path) == expected


@pytest.mark.parametrize(("pitch", "expected"), [(45, (255, 0, 0)), (-45, (0, 0, 255))])
def test_pano_positive_pitch_looks_up(ff, tmp_path: Path, pitch, expected) -> None:
    pano = _make_pano(tmp_path / "pano.png", _LATITUDE_BANDS)
    output = _view(ff, tmp_path / "view", pano, pitch_deg=float(pitch), hfov_deg=40.0)
    assert _center_rgb(output, tmp_path) == expected


@pytest.mark.parametrize(
    "aspect_ratio",
    [
        "16:9",
        pytest.param("9:16", marks=pytest.mark.slow),
        pytest.param("2:1", marks=pytest.mark.slow),
    ],
)
def test_pano_output_long_edge_is_2048_and_deterministic(ff, tmp_path: Path, aspect_ratio) -> None:
    pano = _make_pano(tmp_path / "pano.png", _LONGITUDE_BANDS)
    view = {"yaw_deg": 33.5, "pitch_deg": 12.25, "hfov_deg": 95.0, "aspect_ratio": aspect_ratio}
    first = _view(ff, tmp_path / "first", pano, **view)
    second = _view(ff, tmp_path / "second", pano, **view)

    assert image_dimensions(first) == PANO_OUTPUT_SIZES[aspect_ratio]
    assert hashlib.sha256(first).hexdigest() == hashlib.sha256(second).hexdigest()
    assert b"tIME" not in first and b"tEXt" not in first


def test_pano_jpeg_with_one_pixel_slack_is_accepted(ff, tmp_path: Path) -> None:
    pano = _make_pano(tmp_path / "pano.jpg", _LONGITUDE_BANDS, size="2049x1024")
    red, green, blue = _center_rgb(_view(ff, tmp_path / "view", pano, yaw_deg=90.0), tmp_path)
    assert green > 200 and red < 50 and blue < 50


@pytest.mark.parametrize("size", ["2048x1000", "1000x500"])
def test_pano_request_rejects_non_equirect_or_small_panorama(ff, tmp_path: Path, size) -> None:
    pano = _make_pano(tmp_path / "pano.png", _LONGITUDE_BANDS, size=size)
    with pytest.raises(ValueError, match="2:1 等距柱状图"):
        PanoViewRequest(pano, 0.0, 0.0, 60.0, "16:9")


def test_audio_remix_keeps_video_and_applies_gain_windows(
    ff: FFmpeg, executor: LocalMediaExecutor, tmp_path: Path
) -> None:
    _ffmpeg(
        "-f",
        "lavfi",
        "-i",
        "color=c=black:s=320x180:r=24:d=1",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=220:sample_rate=44100:duration=1",
        "-shortest",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        str(tmp_path / "input.mp4"),
    )
    request = AudioRemixRequest(
        (tmp_path / "input.mp4").read_bytes(),
        _tone(tmp_path / "voice.wav", 440, 1, 44100),
        _tone(tmp_path / "background.wav", 880, 1, 44100),
        -18,
        -100,
        voice_gain_start_seconds=0.5,
        voice_gain_end_seconds=1.0,
        background_gain_start_seconds=0.0,
        background_gain_end_seconds=1.0,
    )

    _observation, content = _run(LocalAudioRemixProvider(executor, ff), request)

    probe = _probe(content, tmp_path)
    assert {item["codec_type"] for item in probe["streams"]} == {"video", "audio"}
    assert float(probe["format"]["duration"]) == pytest.approx(1.0, abs=0.08)
    output = tmp_path / "remixed.mp4"
    output.write_bytes(content)
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(output), "-map", "0:a:0", "-ac", "1"]
        + ["-ar", "44100", "-f", "f32le", "-"],
        check=True,
        capture_output=True,
    ).stdout
    samples = array.array("f")
    samples.frombytes(raw)

    def rms(start: float, end: float) -> float:
        values = samples[round(start * 44100) : round(end * 44100)]
        return math.sqrt(sum(value * value for value in values) / len(values))

    assert rms(0.1, 0.4) > rms(0.65, 0.9) * 5


def test_playground_crops_four_directions_with_local_pano_tool(ff, tmp_path: Path) -> None:
    """Playground image.pano_view 经本机工具裁出四个方向，产物是新 Asset。"""
    import asyncio
    from dataclasses import replace

    from core.playground.lifecycle import utc_timestamp
    from core.playground.models import AssetOrigin, RunPhase
    from core.playground.projection import serialize_snapshot
    from core.playground.service import PlaygroundService
    from core.playground.store import PlaygroundStore
    from tests.provider_factory import provider_registry

    pano = _make_pano(tmp_path / "pano.png", _LONGITUDE_BANDS)
    (tmp_path / ".stories").mkdir()
    executor = LocalMediaExecutor(tmp_path / "media-tools")
    store = PlaygroundStore(tmp_path / ".stories" / ".playground")
    service = PlaygroundService(
        store, provider_registry(pano_view_provider=LocalPanoViewProvider(executor, ff))
    )
    holder = {}

    def ingest(previous):
        updated, asset = store.ingest_asset(
            previous,
            media_type="image/png",
            content=pano,
            origin_dir="imported",
            label="色带全景",
            origin=AssetOrigin("imported"),
            created_at=utc_timestamp(),
        )
        holder["asset"] = asset
        return replace(updated, revision=previous.revision + 1)

    store.commit(ingest)
    source = holder["asset"]
    actions = {
        item["id"]: item["allowed_actions"] for item in serialize_snapshot(service)["assets"]
    }
    assert "pano_view" in actions[source.id]

    async def crop(yaw: int):
        run = await service.submit_run(
            "image.pano_view",
            {
                "image_asset_id": source.id,
                "yaw_deg": yaw,
                "pitch_deg": 0,
                "hfov_deg": 60,
                "aspect_ratio": "16:9",
            },
            note=None,
        )
        deadline = time.monotonic() + 60
        while run.phase not in {RunPhase.SUCCEEDED, RunPhase.FAILED}:
            assert time.monotonic() < deadline
            await asyncio.sleep(0.05)
            run = await service.refresh_run(run.id)
        return run

    try:
        expected = {0: (255, 0, 0), 90: (0, 255, 0), 180: (0, 0, 255), 270: (255, 255, 0)}
        for yaw, color in expected.items():
            run = asyncio.run(crop(yaw))
            assert run.phase is RunPhase.SUCCEEDED, run.message
            output, content = service.read_asset(run.output_asset_id)
            assert output.id != source.id
            assert output.display_name == f"色带全景-全景裁切-yaw{yaw}"
            assert image_dimensions(content) == (2048, 1152)
            assert _center_rgb(content, tmp_path) == color
        assert service.read_asset(source.id)[1] == pano
    finally:
        executor.close()


@pytest.mark.parametrize("burn", [False, True])
def test_scene_subtitle_track_matches_the_assembled_video(
    ff: FFmpeg, tmp_path: Path, burn: bool
) -> None:
    from core.media_tools.scene_subtitles import extract_scene_subtitles, subtitle_encoder
    from core.model_providers.contracts import (
        AssemblySubtitles,
        SubtitleAssemblyRequest,
        SubtitleCue,
    )
    from core.project_settings.subtitles import SubtitleStyle

    if burn:
        try:
            subtitle_encoder(ff.ffmpeg)
        except RuntimeError as exc:
            pytest.skip(str(exc))
    source = _color_clip(tmp_path / "black.mp4", "black", 1)
    request = SubtitleAssemblyRequest(
        (AssemblyClip(source, None, 1),),
        (AssemblyNarration(_tone(tmp_path / "voice.wav", 700, 1), 0),),
        "16:9",
        subtitles=AssemblySubtitles(
            "zh",
            burn,
            SubtitleStyle(color="#FFFF00"),
            (SubtitleCue(0.25, 0.75, "第一句。"), SubtitleCue(0.5, 0.65, "第二句！")),
        ),
    )

    executor = LocalMediaExecutor(tmp_path / "media-tools")
    try:
        _observation, content = _run(LocalFinalAssemblyProvider(executor, ff), request)
    finally:
        executor.close()
    output = tmp_path / "captioned.mp4"
    output.write_bytes(content)
    assert extract_scene_subtitles(ff, tmp_path / "black.mp4", tmp_path) == b""
    assert extract_scene_subtitles(ff, output, tmp_path).decode() == (
        "1\n00:00:00,250 --> 00:00:00,500\n第一句。\n\n"
        "2\n00:00:00,500 --> 00:00:00,650\n第一句。\n第二句！\n\n"
        "3\n00:00:00,650 --> 00:00:00,750\n第一句。\n\n"
    )
    if not burn:
        legacy = tmp_path / "legacy.mp4"
        _ffmpeg(
            "-i",
            str(output),
            "-map",
            "0",
            "-c",
            "copy",
            "-metadata:s:s:0",
            "handler_name=SubtitleHandler",
            str(legacy),
        )
        assert extract_scene_subtitles(ff, legacy, tmp_path) == b""
    for second, expected in ((0.1, False), (0.5, burn), (0.9, False)):
        pixels = subprocess.check_output(
            [
                ff.ffmpeg,
                "-nostdin",
                "-v",
                "error",
                "-ss",
                str(second),
                "-i",
                str(output),
                "-frames:v",
                "1",
                "-an",
                "-vf",
                "scale=192:108",
                "-f",
                "rawvideo",
                "-pix_fmt",
                "rgb24",
                "-",
            ]
        )
        yellow = sum(
            r > 100 and g > 100 and b < 100
            for r, g, b in zip(pixels[::3], pixels[1::3], pixels[2::3], strict=True)
        )
        assert (yellow > 0) is expected


def test_subtitle_preview_uses_the_scene_canvas_and_selected_background(
    ff: FFmpeg, tmp_path: Path
) -> None:
    from core.media_tools.scene_subtitles import render_subtitle_preview, subtitle_encoder
    from core.model_providers.contracts import SubtitleStyle

    try:
        subtitle_encoder(ff.ffmpeg)
    except RuntimeError as exc:
        pytest.skip(str(exc))
    image = tmp_path / "red.png"
    _ffmpeg("-f", "lavfi", "-i", "color=red:s=320x180", "-frames:v", "1", str(image))
    for ratio, dimensions in (("16:9", (960, 540)), ("9:16", (540, 960)), ("2:1", (960, 480))):
        for name, background in (("black", None), ("photo", image)):
            directory = tmp_path / f"{ratio.replace(':', '-')}-{name}"
            directory.mkdir()
            png = render_subtitle_preview(ff, directory, ratio, SubtitleStyle(), background)
            assert image_dimensions(png) == dimensions
            pixel = subprocess.check_output(
                [
                    ff.ffmpeg,
                    "-nostdin",
                    "-v",
                    "error",
                    "-i",
                    str(directory / "preview.png"),
                    "-vf",
                    "crop=2:2:0:0",
                    "-pix_fmt",
                    "rgb24",
                    "-f",
                    "rawvideo",
                    "-",
                ]
            )
            red, green, blue = pixel[:3]
            assert red < 10 if background is None else red > 200
            assert green < 20 and blue < 20


def test_split_subtitle_cues_breaks_long_chinese_and_english_text() -> None:
    from core.media_tools.scene_subtitles import split_subtitle_cues
    from core.model_providers.contracts import SubtitleCue

    long_zh = SubtitleCue(
        0.5,
        8.66,
        "听说前两个月，隔壁陈家寨叫匈奴人屠了……隔壁周家下个月就动身去郡里了，那边好歹有城墙，有官兵。",
    )
    zh_cues = split_subtitle_cues((long_zh,), width=1920, height=1080)
    assert [item.text for item in zh_cues] == [
        "听说前两个月",
        "隔壁陈家寨叫匈奴人屠了……",
        "隔壁周家下个月就动身去郡里了",
        "那边好歹有城墙，有官兵。",
    ]
    assert zh_cues[0].start == pytest.approx(0.5)
    assert zh_cues[-1].end == pytest.approx(8.66)
    assert all(a.end == pytest.approx(b.start) for a, b in zip(zh_cues, zh_cues[1:], strict=False))

    short_exclaim = SubtitleCue(51.0, 56.0, "爹！你晌午回来吗？你说好带我上山瞧瞧的！")
    assert [
        item.text for item in split_subtitle_cues((short_exclaim,), width=1920, height=1080)
    ] == [
        "爹！你晌午回来吗？",
        "你说好带我上山瞧瞧的！",
    ]

    portrait = split_subtitle_cues(
        (SubtitleCue(0.0, 6.0, "青儿莫急，庄稼人离了地便没了根……"),),
        width=1080,
        height=1920,
    )
    assert [item.text for item in portrait] == ["青儿莫急", "庄稼人离了地便没了根……"]

    long_en = SubtitleCue(
        0.0,
        6.0,
        "In the quiet village at the foot of the hills, "
        "winter arrived earlier than anyone remembered.",
    )
    en_cues = split_subtitle_cues((long_en,), width=1920, height=1080)
    assert len(en_cues) >= 2
    assert all(not item.text.endswith(",") for item in en_cues[:-1])


def test_align_cues_with_speech_keeps_script_text_and_fixes_timing() -> None:
    from core.media_tools.scene_subtitles import align_cues_with_speech, split_subtitle_cues
    from core.model_providers.boundary import SpeechSegment
    from core.model_providers.contracts import SubtitleCue

    script = split_subtitle_cues(
        (
            SubtitleCue(
                0.5,
                8.66,
                "听说前两个月，隔壁陈家寨叫匈奴人屠了……隔壁周家下个月就动身去郡里了，那边好歹有城墙，有官兵。",
            ),
            SubtitleCue(
                11.33,
                18.61,
                "舍了这几亩地去郡里做无地流民？喝风能饱？去了郡里，租谁的田？",
            ),
        ),
        width=1920,
        height=1080,
    )
    whisper = (
        SpeechSegment(0.00, 3.02, "听说前两个月"),
        SpeechSegment(3.02, 5.28, "隔壁陈家寨叫匈奴人徒了"),
        SpeechSegment(5.28, 6.88, "隔壁周家"),
        SpeechSegment(6.88, 8.72, "下个月就动身去郡里了"),
        SpeechSegment(8.72, 10.62, "那边好歹有城墙有官兵"),
        SpeechSegment(10.62, 12.24, "舍了这吉姆帝"),
        SpeechSegment(12.24, 13.62, "去郡里做无地留民"),
        SpeechSegment(13.62, 14.92, "赫风能保"),
        SpeechSegment(14.92, 16.58, "去了郡里"),
        SpeechSegment(16.58, 17.24, "租谁的田"),
    )
    aligned = align_cues_with_speech(script, whisper, 20.0)
    assert [item.text for item in aligned] == [item.text for item in script]
    assert (aligned[0].start, aligned[0].end) == pytest.approx((0.00, 3.02), abs=0.05)
    assert (aligned[1].start, aligned[1].end) == pytest.approx((3.02, 5.28), abs=0.05)
    assert (aligned[2].start, aligned[2].end) == pytest.approx((5.28, 8.72), abs=0.05)
    assert (aligned[3].start, aligned[3].end) == pytest.approx((8.72, 10.62), abs=0.05)
    assert (aligned[4].start, aligned[4].end) == pytest.approx((10.62, 13.62), abs=0.05)
    assert (aligned[5].start, aligned[5].end) == pytest.approx((13.62, 14.92), abs=0.05)
    assert (aligned[6].start, aligned[6].end) == pytest.approx((14.92, 17.24), abs=0.05)

    # 低匹配度的乱码/噪音转写不会污染剧本原时间轴。
    unmatched = align_cues_with_speech(script, (SpeechSegment(0.0, 2.0, "谢谢观看"),), 20.0)
    assert unmatched == script

    # 同时开口的重叠对白保持原重叠时序。
    overlapping = (SubtitleCue(0.25, 0.75, "第一句。"), SubtitleCue(0.5, 0.65, "第二句！"))
    assert align_cues_with_speech(overlapping, (SpeechSegment(0.0, 1.0, "第一句第二句"),), 1.0) == (
        overlapping
    )


def test_to_ass_wraps_cjk_explicitly_without_breaking_punctuation() -> None:
    from core.media_tools.scene_subtitles import to_ass
    from core.model_providers.contracts import SubtitleCue, SubtitleStyle

    ass = to_ass(
        (
            SubtitleCue(0.0, 4.0, "青儿莫急，庄稼人离了地便没了根……"),
            SubtitleCue(4.0, 8.0, "莫和你媳妇顶嘴，早去早回，路上留神。"),
        ),
        SubtitleStyle(font_size=100, outline_width=3, bottom_margin=56),
        1920,
        1080,
    )
    dialogues = [line.split(",", 9)[9] for line in ass.splitlines() if line.startswith("Dialogue:")]
    assert dialogues == [
        r"青儿莫急，\N庄稼人离了地便没了根……",
        r"莫和你媳妇顶嘴，\N早去早回，路上留神。",
    ]
    for dialogue in dialogues:
        for part in dialogue.split(r"\N"):
            assert part[0] not in "，。！？；：、…"


def test_scene_subtitles_align_with_optional_timed_asr_and_fallback_on_error(
    ff: FFmpeg, tmp_path: Path
) -> None:
    from core.media_tools.scene_subtitles import extract_scene_subtitles
    from core.model_providers.boundary import SpeechSegment
    from core.model_providers.contracts import (
        AssemblySubtitles,
        SubtitleAssemblyRequest,
        SubtitleCue,
        SubtitleStyle,
    )
    from core.model_providers.manifest import (
        Capability,
        Field,
        Option,
        PluginManifest,
        Recipe,
        Role,
        Slot,
        Widget,
    )
    from core.model_providers.registry import PluginInstance

    manifest = PluginManifest(
        plugin_id="test.asr",
        plugin_version=1,
        label="Test ASR",
        recipes=(
            Recipe(
                "test.asr.transcribe",
                Capability.SPEECH_RECOGNIZE,
                "Transcribe",
                slots=(
                    Slot("audio", Role.SOURCE_AUDIO, "音频", minimum=1, media_types=("audio/wav",)),
                ),
                params=(
                    Field(
                        "language",
                        Widget.ENUM,
                        "语言",
                        default="auto",
                        options=(
                            Option("auto", "自动"),
                            Option("zh", "中文"),
                            Option("en", "英文"),
                        ),
                        role=Role.LANGUAGE,
                    ),
                ),
            ),
        ),
    )

    class _FakeASR:
        def __init__(self, segments=None, *, fail: bool = False) -> None:
            self._segments = segments or ()
            self._fail = fail

        def execute_recipe(self, request):
            return None

        def execute_timed_recipe(self, request):
            if self._fail:
                raise ModelProviderError("transport_error", "ASR offline")
            return self._segments

    source = _color_clip(tmp_path / "black.mp4", "black", 2)
    voice = _tone(tmp_path / "voice.wav", 700, 2)
    request = SubtitleAssemblyRequest(
        (AssemblyClip(source, None, 2),),
        (AssemblyNarration(voice, 0),),
        "16:9",
        subtitles=AssemblySubtitles(
            "zh",
            False,
            SubtitleStyle(),
            (SubtitleCue(0.1, 1.9, "第一句很清楚。第二句也很清楚！"),),
        ),
    )

    registry = ProviderRegistry()
    registry.install(
        PluginInstance(
            manifest,
            recipes={
                "test.asr.transcribe": _FakeASR(
                    (
                        SpeechSegment(0.2, 0.8, "第一句很清楚"),
                        SpeechSegment(1.1, 1.8, "第二句也很清楚"),
                    )
                )
            },
        )
    )
    executor = LocalMediaExecutor(tmp_path / "media-aligned")
    try:
        _obs, content = _run(LocalFinalAssemblyProvider(executor, ff, registry), request)
    finally:
        executor.close()
    aligned_mp4 = tmp_path / "aligned.mp4"
    aligned_mp4.write_bytes(content)
    assert extract_scene_subtitles(ff, aligned_mp4, tmp_path).decode() == (
        "1\n00:00:00,200 --> 00:00:00,800\n第一句很清楚。\n\n"
        "2\n00:00:01,100 --> 00:00:01,800\n第二句也很清楚！\n\n"
    )

    failing_registry = ProviderRegistry()
    failing_registry.install(
        PluginInstance(manifest, recipes={"test.asr.transcribe": _FakeASR(fail=True)})
    )
    fallback_executor = LocalMediaExecutor(tmp_path / "media-fallback")
    try:
        _obs, fallback_content = _run(
            LocalFinalAssemblyProvider(fallback_executor, ff, failing_registry), request
        )
    finally:
        fallback_executor.close()
    fallback_mp4 = tmp_path / "fallback.mp4"
    fallback_mp4.write_bytes(fallback_content)
    fallback_srt = extract_scene_subtitles(ff, fallback_mp4, tmp_path).decode()
    assert "第一句很清楚。" in fallback_srt
    assert "第二句也很清楚！" in fallback_srt


def test_voice_envelope_trims_leading_and_trailing_silence_and_ignores_clicks() -> None:
    from core.media_tools.scene_subtitles import VoiceEnvelope

    # 16kHz 16-bit PCM：0.0-1.5s 静音（1.0s 处插一个 20ms 爆音），1.5-2.5s 人声，2.5-3.5s 静音。
    rate = 16000
    samples = array.array("h", [0] * int(rate * 3.5))
    # 单帧 20ms 爆音（1.00-1.02s）
    for i in range(int(rate * 1.00), int(rate * 1.02)):
        samples[i] = int(8000 * math.sin(2 * math.pi * 600 * i / rate))
    # 持续人声（1.50-2.50s）
    for i in range(int(rate * 1.50), int(rate * 2.50)):
        samples[i] = int(12000 * math.sin(2 * math.pi * 600 * i / rate))

    envelope = VoiceEnvelope.from_pcm16(samples.tobytes(), sample_rate=rate)
    assert envelope is not None
    trimmed_start, trimmed_end = envelope.trim(0.0, 3.5)
    assert trimmed_start == pytest.approx(1.44, abs=0.05)
    assert trimmed_end == pytest.approx(2.58, abs=0.05)

    # 连续等幅背景音（信噪比不足）不误裁。
    constant = array.array(
        "h", [int(10000 * math.sin(2 * math.pi * 600 * i / rate)) for i in range(rate * 2)]
    )
    constant_envelope = VoiceEnvelope.from_pcm16(constant.tobytes(), sample_rate=rate)
    assert constant_envelope is not None
    assert constant_envelope.trim(0.2, 1.8) == (0.2, 1.8)

    # 长段中低音量马蹄/环境声（~-30dB）后接短促高音量呐喊（~-12dB），p95 仍能锁定真实呐喊起点。
    sparse = array.array("h", [0] * int(rate * 5.0))
    for i in range(int(rate * 0.0), int(rate * 1.0)):
        sparse[i] = int(100 * math.sin(2 * math.pi * 600 * i / rate))
    for i in range(int(rate * 1.0), int(rate * 4.0)):
        sparse[i] = int(1200 * math.sin(2 * math.pi * 600 * i / rate))
    for i in range(int(rate * 4.0), int(rate * 4.6)):
        sparse[i] = int(11000 * math.sin(2 * math.pi * 600 * i / rate))
    sparse_env = VoiceEnvelope.from_pcm16(sparse.tobytes(), sample_rate=rate)
    assert sparse_env is not None
    shout_start, shout_end = sparse_env.trim(1.0, 5.0)
    assert shout_start == pytest.approx(3.94, abs=0.06)
    assert shout_end == pytest.approx(4.68, abs=0.06)


def test_align_cues_enforces_segment_bounds_and_rejects_distant_hallucinations() -> None:
    from core.media_tools.scene_subtitles import _split_with_bounds, align_cues_with_speech
    from core.model_providers.boundary import SpeechSegment
    from core.model_providers.contracts import SubtitleCue

    # 场景 4 回归：对白计划在 11.1-14.46s，前置容差收紧到 0.8s，8s 处马蹄/幻觉不得把字幕提前。
    s4 = _split_with_bounds(
        (SubtitleCue(11.10, 14.46, "阿青！小雀！", window_start=0.0, window_end=15.08),)
    )
    assert s4[0][1].allowed_start == pytest.approx(10.30)
    s4_aligned = align_cues_with_speech(
        tuple(c for c, _ in s4),
        (SpeechSegment(0.0, 2.0, "小雀"),),
        15.08,
        bounds=tuple(b for _, b in s4),
    )
    assert (s4_aligned[0].start, s4_aligned[0].end) == pytest.approx((11.10, 14.46))
    s4_early = align_cues_with_speech(
        tuple(c for c, _ in s4),
        (SpeechSegment(8.10, 14.90, "阿青 小雀"),),
        15.08,
        bounds=tuple(b for _, b in s4),
    )
    assert s4_early[0].start >= 10.30 - 1e-6

    # 场景 6 回归：对白在 Seg 1 [0, 8.0]，Whisper 拖尾跨入无对白片段时必须硬截断到 <= 8.0s。
    s6 = _split_with_bounds(
        (SubtitleCue(4.30, 6.78, "阿青！娘——！", window_start=0.0, window_end=8.00),)
    )
    s6_aligned = align_cues_with_speech(
        tuple(c for c, _ in s6),
        (SpeechSegment(5.04, 19.78, "阿青 娘"),),
        21.17,
        bounds=tuple(b for _, b in s6),
    )
    assert s6_aligned[0].start == pytest.approx(5.04)
    assert s6_aligned[0].end <= 8.00

    # 场景 10 回归：Seg 1 [0, 6.58] 无对白，Seg 2 [6.58, 15.29] 对白不能前溢回 Seg 1。
    s10 = _split_with_bounds(
        (
            SubtitleCue(7.08, 8.28, "做甚的？", window_start=6.58, window_end=15.29),
            SubtitleCue(15.79, 17.15, "从小养马。", window_start=15.29, window_end=23.29),
        )
    )
    s10_aligned = align_cues_with_speech(
        tuple(c for c, _ in s10),
        (
            SpeechSegment(0.0, 7.60, "做甚的"),
            SpeechSegment(14.40, 17.56, "从小养马"),
        ),
        30.58,
        bounds=tuple(b for _, b in s10),
    )
    assert s10_aligned[0].start >= 6.58
    assert s10_aligned[0].end == pytest.approx(7.60)
    assert s10_aligned[1].start >= 15.29
    assert s10_aligned[1].end == pytest.approx(17.56)


def test_local_final_files_use_sequential_hard_cuts_and_bounded_output(
    ff: FFmpeg,
    executor: LocalMediaExecutor,
    tmp_path: Path,
) -> None:
    from functools import partial
    from shutil import copyfile

    from core.media_assets.media_bytes import max_media_bytes
    from core.media_tools.timeline import LocalAssemblyClip, LocalFinalAssemblyRequest, _mp4_budget

    clips = []
    for color in ("red", "green", "blue"):
        source = tmp_path / f"{color}.mp4"
        _color_clip(source, color, 0.5)
        clips.append(LocalAssemblyClip(partial(copyfile, source), None, 0.5))
    provider = LocalFinalAssemblyProvider(executor, ff)
    handle = provider.submit(LocalFinalAssemblyRequest(tuple(clips), (), "16:9"))
    observation = _wait(lambda: provider.observe(handle))
    assert observation.phase is GenerationPhase.SUCCEEDED, observation.message
    assert observation.artifact.duration_seconds == pytest.approx(1.5, abs=0.05)
    with provider.map_artifact(handle, observation.artifact.artifact_id) as mapped:
        assert len(mapped) == observation.artifact.byte_count
        assert hashlib.sha256(mapped).hexdigest() == observation.artifact.sha256

    duration = 45 * 60
    _, maximum, _, buffer = _mp4_budget(duration)
    budgeted_bits = (int(maximum[:-1]) + 224) * duration * 1_000 + int(buffer[:-1]) * 1_000
    assert budgeted_bits < max_media_bytes("video/mp4") * 8
