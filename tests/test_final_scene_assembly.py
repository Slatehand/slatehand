"""最终成片只拼接 Scene 成片：缺失或过期的 Scene 成片必须阻止装配。"""

import asyncio
import hashlib
from dataclasses import replace
from pathlib import Path

import pytest
from structured_director_fixtures import RecordingProvider, wav_bytes
from test_architecture_acceptance import mixed_acceptance
from test_director_commands import _visual_project

from core.director_commands import GenerationDismissal
from core.director_commands.final_commands import parse_final_scene_target
from core.model_providers.contracts import (
    AssemblySubtitles,
    FinalAssemblyRequest,
    SubtitleAssemblyRequest,
    SubtitleCue,
)
from core.model_providers.registry import ProviderRegistry
from core.project_settings.subtitles import SubtitleSettings, SubtitleStyle
from core.structured_director import (
    FinalAssemblyClip,
    FinalAssemblyPlan,
    GenerationOperation,
    ReferenceGeneration,
    ReferenceGenerationKind,
    ReferenceGenerationPhase,
    StructuredDirectorService,
    StructuredDirectorStatus,
)
from core.structured_director.assembly_timeline import (
    _build_final_assembly_plan,
    _build_scene_final_plan,
    _current_scene_final_asset_id,
    _scenes_missing_final,
    scene_final_input_asset_ids,
    scene_subtitle_cues,
)
from core.structured_director.models import (
    NARRATION_LANGUAGES,
    FinalNarrationPlacement,
    FinalTransition,
    NarrationLanguage,
    SceneAssemblyClip,
    SceneAssemblyPlan,
)


def _mp4(marker: bytes) -> bytes:
    return b"\x00\x00\x00\x18ftypisom" + marker + b"\x00" * 32


def test_final_assembly_plan_references_scene_finals_in_script_order(tmp_path):
    document = asyncio.run(mixed_acceptance(tmp_path))

    plan = _build_final_assembly_plan(document)

    assert [clip.scene_id for clip in plan.clips] == [
        scene.id for scene in document.director_script.scenes
    ]
    assert plan.source_script_revision == document.director_script.revision
    # 成片计划不再携带 Segment 或旁白；它们已经固化在 Scene 成片字节里。
    assert not hasattr(plan, "narrations")
    for clip in plan.clips:
        for language in NARRATION_LANGUAGES:
            assert _current_scene_final_asset_id(
                document, clip.scene_id, language
            ) == clip.asset_id(language)
    assert _scenes_missing_final(document) == ()


def test_final_assembly_plan_lists_scenes_without_a_current_scene_final(tmp_path):
    document = asyncio.run(mixed_acceptance(tmp_path))
    missing_scene = document.director_script.scenes[0]

    hidden = replace(
        document,
        generations=tuple(
            replace(item, dismissed=True)
            if item.kind is ReferenceGenerationKind.SCENE_FINAL_VIDEO
            and item.target_id == missing_scene.id
            else item
            for item in document.generations
        ),
    )

    assert _scenes_missing_final(hidden) == (missing_scene.id,)
    with pytest.raises(ValueError, match="Scene 成片"):
        _build_final_assembly_plan(hidden)


def test_stale_scene_final_is_rejected_even_though_it_exists(tmp_path):
    document = asyncio.run(mixed_acceptance(tmp_path))
    first_scene, second_scene = document.director_script.scenes[:2]
    stale_segment = first_scene.segments[0].id
    # 把第一个 Scene 的 Segment 选择换成另一个 MP4，使它的 Scene 成片过期。
    replacement_asset_id = next(
        generation.output_asset_id
        for generation in document.generations
        if generation.kind is ReferenceGenerationKind.SCENE_FINAL_VIDEO
        and generation.target_id == second_scene.id
        and not generation.dismissed
    )
    stale = replace(
        document,
        video_plan=replace(
            document.video_plan,
            segments=tuple(
                replace(item, selected_asset_id=replacement_asset_id, upscaled_asset_id=None)
                if item.segment_id == stale_segment
                else item
                for item in document.video_plan.segments
            ),
        ),
    )

    assert _current_scene_final_asset_id(stale, first_scene.id, NarrationLanguage.ZH) is None
    assert _current_scene_final_asset_id(stale, first_scene.id, NarrationLanguage.EN) is None
    assert _scenes_missing_final(stale) == (first_scene.id,)
    with pytest.raises(ValueError, match="Scene 成片"):
        _build_final_assembly_plan(stale)


def _seeded_final_document(tmp_path: Path, content: bytes):
    store, _service, document, _route = asyncio.run(_visual_project(str(tmp_path)))
    document, asset = store._ingest_asset(
        document,
        "video/mp4",
        content,
        duration_seconds=1.0,
        directory="videos/scene-final",
        label="Scene-01-最终装配测试-Scene成片",
    )
    document = replace(
        document,
        revision=document.revision + 1,
        status=StructuredDirectorStatus.REVIEWING_FINAL,
        workspace_layers=replace(document.workspace_layers, final_assembly_unlocked=True),
        final_assembly=FinalAssemblyPlan(
            document.director_script.revision,
            tuple(
                FinalAssemblyClip(scene.id, asset.id, asset.id, None)
                for scene in document.director_script.scenes
            ),
        ),
    )
    store._atomic_write(document)
    return store, document, asset


def _queued_generation(
    scene_id: str,
    *,
    input_asset_ids: tuple[str, ...],
    phase: ReferenceGenerationPhase = ReferenceGenerationPhase.QUEUED,
    output_asset_id: str | None = None,
) -> ReferenceGeneration:
    return ReferenceGeneration(
        id="c" * 32,
        kind=ReferenceGenerationKind.SCENE_FINAL_VIDEO,
        operation=GenerationOperation.ASSEMBLE,
        target_id=scene_id,
        phase=phase,
        progress=0.0,
        message="Scene 成片装配",
        prompt_text="最终装配失效测试",
        input_asset_ids=input_asset_ids,
        sample_text=None,
        seed=None,
        plugin_id="test.ffmpeg",
        plugin_version=1,
        external_id="external",
        output_asset_id=output_asset_id,
        error_code=None,
        cancellation_requested=False,
        retry_of=None,
        duration_seconds=1.0,
        language=NarrationLanguage.ZH,
    )


def test_each_language_scene_final_depends_on_both_narrations():
    """画面按中英较长旁白对齐：任一语言旁白变化都要让两版 Scene 成片过期。"""
    zh_audio, en_audio, clip_asset = "1" * 32, "2" * 32, "3" * 32
    plan = SceneAssemblyPlan(
        1,
        (SceneAssemblyClip("4" * 32, clip_asset, None),),
        (FinalNarrationPlacement("5" * 32, zh_audio, "4" * 32, 6.0),),
        NarrationLanguage.ZH,
        (zh_audio, en_audio),
    )
    assert scene_final_input_asset_ids(plan) == (clip_asset, zh_audio, en_audio)


def test_scene_assembly_submits_original_dialogue_on_the_scene_timeline(tmp_path: Path) -> None:
    store, document, asset = _seeded_final_document(tmp_path, _mp4(b"scene-input"))
    scene = document.director_script.scenes[0]
    first, second = scene.segments
    document, audio = store._ingest_asset(
        document,
        "audio/wav",
        wav_bytes(duration_seconds=0.4),
        directory="audio/dialogue",
        label="对白",
    )
    generation = replace(
        _queued_generation(
            second.dialogue_lines[0].id,
            input_asset_ids=(asset.id,),
            phase=ReferenceGenerationPhase.SUCCEEDED,
            output_asset_id=audio.id,
        ),
        kind=ReferenceGenerationKind.DIALOGUE_AUDIO,
        operation=GenerationOperation.VOICE_DESIGN,
        input_asset_ids=(),
        sample_text="这不是剧本正文",
        seed=0,
        duration_seconds=None,
        language=None,
    )
    # 第一段没有校准时序，第二段使用真实 WAV 时长和剧本正文。
    document = replace(
        document,
        revision=document.revision + 1,
        generations=(generation,),
        dialogue_plan=replace(
            document.dialogue_plan,
            items=tuple(
                replace(item, start_seconds=0.25, selected_audio_asset_id=audio.id)
                if item.dialogue_line_id == second.dialogue_lines[0].id
                else item
                for item in document.dialogue_plan.items
            ),
        ),
    )
    store._atomic_write(document)
    plan = SceneAssemblyPlan(
        document.director_script.revision,
        (
            SceneAssemblyClip(first.id, asset.id, None),
            SceneAssemblyClip(second.id, asset.id, FinalTransition.SEAM_BLEND),
        ),
        (),
        NarrationLanguage.ZH,
    )
    registry = ProviderRegistry()
    provider = RecordingProvider(media_type="video/mp4", content=_mp4(b"scene-output"))
    registry.register("final_assembly", provider)
    service = StructuredDirectorService(store, registry)
    result = asyncio.run(
        service._media._submit_scene_final_assembly(
            document,
            plan,
            scene_id=scene.id,
            retry_of=None,
            subtitles=AssemblySubtitles("auto", True, SubtitleStyle()),
        )
    )
    assert result.generations[-1].phase is ReferenceGenerationPhase.QUEUED
    request = provider.requests[0]
    assert isinstance(request, SubtitleAssemblyRequest)
    (cue,) = request.subtitles.cues
    assert (cue.start, cue.end) == pytest.approx((1.15, 1.55))
    assert (cue.window_start, cue.window_end) == pytest.approx((0.9, 1.9))
    assert cue.text == second.dialogue_lines[0].text


def test_scene_subtitle_uses_selected_language_narration_text_and_duration(tmp_path: Path) -> None:
    document = asyncio.run(mixed_acceptance(tmp_path))
    scene = document.director_script.scenes[0]
    plan = _build_scene_final_plan(document, scene.id, NarrationLanguage.EN)
    cue = scene.narration_cues[0]
    placement = plan.narrations[0]
    audio = next(asset for asset in document.assets if asset.id == placement.asset_id)
    assert scene_subtitle_cues(document, scene.id, plan, [0.0, 8.0], [8.0, 8.1]) == (
        SubtitleCue(
            placement.start_offset_seconds,
            placement.start_offset_seconds + audio.duration_seconds,
            cue.en.text,
            window_start=max(0.0, placement.start_offset_seconds - 0.5),
            window_end=placement.start_offset_seconds + audio.duration_seconds + 0.5,
        ),
    )


def test_completing_a_scene_final_invalidates_the_derived_final_plan(tmp_path: Path) -> None:
    store, document, asset = _seeded_final_document(tmp_path, _mp4(b"scene-final"))
    scene_id = document.director_script.scenes[0].id
    generation = _queued_generation(scene_id, input_asset_ids=(asset.id,))
    document = replace(
        document,
        revision=document.revision + 1,
        generations=(*document.generations, generation),
    )
    store._atomic_write(document)

    content = _mp4(b"completed")
    completed = store.complete_generation(
        generation,
        media_type="video/mp4",
        content=content,
        expected_sha256=hashlib.sha256(content).hexdigest(),
        expected_byte_count=len(content),
        actual_duration_seconds=1.0,
    )

    assert completed.final_assembly is None


def test_dismissing_a_scene_final_invalidates_the_derived_final_plan(tmp_path: Path) -> None:
    store, document, asset = _seeded_final_document(tmp_path, _mp4(b"scene-final"))
    scene_id = document.director_script.scenes[0].id
    generation = _queued_generation(
        scene_id,
        input_asset_ids=(asset.id,),
        phase=ReferenceGenerationPhase.SUCCEEDED,
        output_asset_id=asset.id,
    )
    document = replace(
        document,
        revision=document.revision + 1,
        generations=(*document.generations, generation),
    )
    store._atomic_write(document)

    dismissed, _receipt = store.dismiss_generation_command(
        GenerationDismissal((generation.id,)),
        expected_revision=document.revision,
        command_id=f"test-final-scene-assembly:{document.revision}:{generation.id}",
    )

    assert dismissed.final_assembly is None


def test_scene_subtitle_download_is_scoped_to_the_requested_asset(tmp_path, monkeypatch) -> None:
    from core.project_workspaces import ProjectWorkspaceStore
    from server.api import SlatehandApi
    from server.http import BinaryResponse

    original = _mp4(b"original-scene")
    store, document, asset = _seeded_final_document(tmp_path, original)
    generation = _queued_generation(
        document.director_script.scenes[0].id,
        input_asset_ids=(asset.id,),
        phase=ReferenceGenerationPhase.SUCCEEDED,
        output_asset_id=asset.id,
    )
    document = replace(
        document,
        revision=document.revision + 1,
        generations=(*document.generations, generation),
    )
    store._atomic_write(document)
    monkeypatch.setattr("server.api.FFmpeg.discover", lambda: object())

    def extract(_ff, path, _directory):
        assert path.read_bytes() == original
        return b"1\n00:00:00,000 --> 00:00:01,000\nScene\n\n"

    monkeypatch.setattr("server.api.extract_scene_subtitles", extract)
    workspaces = ProjectWorkspaceStore(store.path.parent.parent)
    api = SlatehandApi(
        workspaces,
        lambda project_id: StructuredDirectorService(
            workspaces.structured_director_store(project_id)
        ),
    )
    prefix = f"/api/projects/{document.project_id}/structured-director/assets"
    response = asyncio.run(api.handle("GET", f"{prefix}/{asset.id}/subtitles.srt"))
    assert isinstance(response, BinaryResponse)
    assert response.status == 200
    assert response.download_name == Path(asset.display_name).with_suffix(".srt").name
    assert b"Scene" in response.body
    invalid = asyncio.run(api.handle("GET", f"{prefix}/{'0' * 32}/subtitles.srt"))
    assert invalid.status == 404


def test_scene_assembly_defaults_to_burn_and_preserves_explicit_off_on_retry(
    tmp_path: Path,
) -> None:
    store, _service, document, _route = asyncio.run(_visual_project(str(tmp_path)))
    scene = document.director_script.scenes[0]
    assert parse_final_scene_target({"scene_id": scene.id}).subtitle_mode == "burn"

    document, video = store._ingest_asset(
        document,
        "video/mp4",
        _mp4(b"seg-video"),
        duration_seconds=2.0,
        directory="videos/segments",
        label="片段视频",
    )
    document = replace(
        document,
        revision=document.revision + 1,
        video_plan=replace(
            document.video_plan,
            segments=tuple(
                replace(item, selected_asset_id=video.id)
                if item.segment_id in {seg.id for seg in scene.segments}
                else item
                for item in document.video_plan.segments
            ),
        ),
    )
    store._atomic_write(document)

    settings = SubtitleSettings(tmp_path / "subtitles.json")
    custom_style = SubtitleStyle(font_size=36, bottom_margin=48)
    settings.write(custom_style)

    registry = ProviderRegistry()
    provider = RecordingProvider(media_type="video/mp4", content=_mp4(b"scene-output"))
    registry.register("final_assembly", provider)
    service = StructuredDirectorService(store, registry, subtitle_settings=settings)

    default_doc = asyncio.run(
        service.generate_scene_final_video(
            scene_id=scene.id,
            expected_revision=document.revision,
            language=NarrationLanguage.ZH,
        )
    )
    default_req = provider.requests[-1]
    assert isinstance(default_req, SubtitleAssemblyRequest)
    assert default_req.subtitles.burn is True
    assert default_req.subtitles.style == custom_style
    default_gen = default_doc.generations[-1]
    assert default_gen.provider_snapshot is not None
    assert dict(default_gen.provider_snapshot.settings)["subtitle_mode"] == "burn"
    assert default_gen.provider_snapshot.summary == "烧录字幕"

    # 取消默认任务后，显式以 off 提交并失败，重试时仍保持 off 而非回退到默认 burn。
    failed_default = store.update_generation(
        replace(
            default_gen,
            phase=ReferenceGenerationPhase.FAILED,
            message="模拟失败",
            error_code="ffmpeg_assembly_failed",
        )
    )
    off_doc = asyncio.run(
        service.generate_scene_final_video(
            scene_id=scene.id,
            expected_revision=failed_default.revision,
            subtitle_mode="off",
            language=NarrationLanguage.ZH,
        )
    )
    off_req = provider.requests[-1]
    assert type(off_req) is FinalAssemblyRequest
    off_gen = off_doc.generations[-1]
    assert off_gen.provider_snapshot is not None
    assert dict(off_gen.provider_snapshot.settings)["subtitle_mode"] == "off"

    failed_off = store.update_generation(
        replace(
            off_gen,
            phase=ReferenceGenerationPhase.FAILED,
            message="模拟失败",
            error_code="ffmpeg_assembly_failed",
        )
    )
    asyncio.run(
        service.retry_generation(
            generation_id=off_gen.id,
            expected_revision=failed_off.revision,
        )
    )
    retried_req = provider.requests[-1]
    assert type(retried_req) is FinalAssemblyRequest
