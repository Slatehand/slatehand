"""程序化渲染的项目链路，使用既有候选、选片与装配契约。"""

import asyncio
from dataclasses import replace

from proposal_fixture_service import ProposalFixtureService
from provider_factory import provider_registry
from structured_director_fixtures import (
    NarrationReferenceProposer,
    NarrationScriptProposer,
    RecordingProvider,
    upload_narrator_voice,
    wav_bytes,
)
from test_prompt_worksets import _mp4_bytes
from test_scene_driver_invariants import insert_shot, select_audio

from core.director_commands import DirectorCommandRegistry
from core.model_providers.boundary import GenerationPhase
from core.model_providers.manifest import (
    COMPOSITION_SOURCE,
    Capability,
    Field,
    PluginManifest,
    Recipe,
    Role,
    Widget,
)
from core.model_providers.registry import PluginInstance
from core.project_settings import ProjectAspectRatio
from core.structured_director import ImageAssetCategory, StructuredDirectorStore
from core.structured_director.models import NarrationLanguage
from core.structured_director.prompt_worksets import video_prompt_workset
from core.structured_director.video_inputs import video_for, video_inputs_unchanged

SOURCE = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1280 720">
<rect width="1280" height="720" fill="#123456"/>
<text x="140" y="220" fill="white" font-family="Noto Sans CJK SC" font-size="58">末班车</text>
<circle cx="160" cy="420" r="66" fill="#ffa000">
<animate attributeName="cx" from="160" to="1100" dur="0.8s" fill="freeze"/>
</circle>
</svg>"""


class ChineseNarrator(NarrationReferenceProposer):
    async def propose(self, **kwargs):
        proposal = await super().propose(**kwargs)
        return replace(proposal, narrator=replace(proposal.narrator, en_voice_description=None))


class ChineseNarration(NarrationScriptProposer):
    async def propose(self, **kwargs):
        proposal = await super().propose(**kwargs)
        scene = proposal.scenes[0]
        return replace(
            proposal,
            scenes=(replace(scene, narration_cues=(replace(scene.narration_cues[0], en=None),)),),
        )


def test_rendered_segment_preserves_v40_and_assembles_with_generated_video(tmp_path):
    renderer = RecordingProvider(
        media_type="video/mp4", content=_mp4_bytes(duration_seconds=1), duration_seconds=1
    )
    renderer.plugin_id = "test.svg"
    recipe = Recipe(
        "test.svg.animation",
        Capability.VIDEO_RENDER,
        "测试 SVG",
        (),
        (
            Field(COMPOSITION_SOURCE, Widget.PROMPT, "SVG", default="", max_length=16000),
            Field("duration", Widget.NUMBER, "时长", role=Role.DURATION),
            Field("aspect_ratio", Widget.TEXT, "画幅", role=Role.ASPECT_RATIO),
        ),
    )
    plugin = PluginInstance(
        PluginManifest(renderer.plugin_id, 1, "测试 SVG", (recipe,)),
        recipes={recipe.id: renderer},
    )
    final = RecordingProvider(
        media_type="video/mp4", content=_mp4_bytes(duration_seconds=2), duration_seconds=2
    )
    asyncio.run(rendered_scene(tmp_path, plugin, final_provider=final))
    assert renderer.requests[-1].param(COMPOSITION_SOURCE) == SOURCE
    assert renderer.requests[-1].param("duration") == 1
    assert [item.transition_from_previous for item in final.requests[0].clips] == [None, None]
    assert len(final.requests[0].narrations) == 1


async def rendered_scene(
    path, plugin, *, final_provider=None, configure_registry=None, video_content=None, voice=None
):
    recipe_id = plugin.manifest.recipes[0].id
    store = StructuredDirectorStore(path, "a" * 32)
    speech = RecordingProvider(
        media_type="audio/wav", content=voice or wav_bytes(duration_seconds=2)
    )
    video = RecordingProvider(
        media_type="video/mp4",
        content=video_content or _mp4_bytes(duration_seconds=1),
        duration_seconds=1,
    )
    providers = {"speech_provider": speech, "ref2va_provider": video}
    if final_provider is not None:
        providers["final_assembly_provider"] = final_provider
    registry = provider_registry(**providers)
    registry.install(plugin)
    if configure_registry is not None:
        configure_registry(registry)
    service = ProposalFixtureService(
        store, ChineseNarrator(), script_proposer=ChineseNarration(), registry=registry
    )
    store.create_project(
        title="渲染段验收",
        director_plan_markdown="# 末班车\n\n空旷的站台与时间提示动画。",
        aspect_ratio=ProjectAspectRatio.LANDSCAPE,
        narration_languages=(NarrationLanguage.ZH,),
    )
    doc = await service.prepare_references()
    doc = await upload_narrator_voice(service, doc)
    doc = await service.prepare_script(expected_revision=doc.revision)
    doc = await service.confirm_script(expected_revision=doc.revision)
    doc = await select_audio(service, doc)
    doc = insert_shot(DirectorCommandRegistry(store), doc, durations=(1, 1)).document
    doc = await service.unlock_visual_production(expected_revision=doc.revision)
    scene = doc.director_script.scenes[0]
    rendered, generated = (segment.id for segment in scene.segments)

    async def set_recipe(segment_id, recipe, revision):
        return await service.save_segment_video_recipe(
            segment_id=segment_id, recipe_id=recipe, expected_revision=revision
        )

    doc = await set_recipe(rendered, recipe_id, doc.revision)
    assert video_for(store.read(), rendered).is_rendered
    assert doc.schema_version == 40
    doc = await service.save_segment_video_inputs(
        segment_id=rendered,
        prompt_text="",
        bindings={},
        params={COMPOSITION_SOURCE: SOURCE},
        expected_revision=doc.revision,
    )
    workset = video_prompt_workset(
        doc, rendered, provider_recipes=registry.recipe_views(), provider_catalog=registry
    )
    assert workset["context"]["narration"]["text"] == scene.narration_cues[0].zh.text
    doc = await set_recipe(rendered, "sample_video.ref2va", doc.revision)
    doc = await set_recipe(rendered, recipe_id, doc.revision)
    assert video_for(doc, rendered).composition_source == SOURCE

    async def finish(document):
        generation_id = document.generations[-1].id
        for _ in range(240):
            document = await service._generation_observer.refresh_generation(generation_id)
            generation = next(item for item in document.generations if item.id == generation_id)
            if generation.phase.value == "succeeded":
                return document, generation
            assert generation.phase.value in {"submitting", "queued", "running"}, generation
            await asyncio.sleep(0.25)
        raise AssertionError("任务未完成")

    doc = await service._media.generate_segment_video(
        segment_id=rendered, expected_revision=doc.revision
    )
    doc, first = await finish(doc)
    assert first.seed is None and first.input_asset_ids == ()
    assert video_for(doc, rendered).selected_asset_id is None
    assert video_inputs_unchanged(doc, first)
    doc = await service.select_segment_video(
        segment_id=rendered, asset_id=first.output_asset_id, expected_revision=doc.revision
    )
    doc = await set_recipe(generated, "sample_video.ref2va", doc.revision)
    doc = await service.import_image_asset(
        media_type="image/png",
        content=b"\x89PNG\r\n\x1a\nreference",
        category=ImageAssetCategory.KEYFRAME,
        expected_revision=doc.revision,
    )
    source = doc.assets[-1].id
    doc = await service.save_segment_video_inputs(
        segment_id=generated,
        prompt_text="空旷站台，列车灯光由远及近。",
        bindings={"additional_images": [{"asset_id": source, "description": "站台参考"}]},
        params={},
        expected_revision=doc.revision,
    )
    video.observations = [GenerationPhase.SUCCEEDED]
    doc = await service._media.generate_segment_video(
        segment_id=generated, expected_revision=doc.revision
    )
    doc, ordinary = await finish(doc)
    doc = await service.select_segment_video(
        segment_id=generated, asset_id=ordinary.output_asset_id, expected_revision=doc.revision
    )
    if final_provider is not None:
        final_provider.observations = [GenerationPhase.SUCCEEDED]
    doc = await service.generate_scene_final_video(
        scene_id=scene.id, expected_revision=doc.revision, subtitle_mode="off"
    )
    doc, scene_final = await finish(doc)
    assert {first.output_asset_id, ordinary.output_asset_id} <= set(scene_final.input_asset_ids)
    if final_provider is not None:
        final_provider.observations = [GenerationPhase.SUCCEEDED]
    doc = await service.generate_final_video(expected_revision=doc.revision)
    doc, final = await finish(doc)
    assert final.input_asset_ids == (scene_final.output_asset_id,)
    doc = await service.select_final_video(generation_id=final.id, expected_revision=doc.revision)
    doc = await service.approve_final_video(expected_revision=doc.revision)
    assert doc.final_approval is not None
    return store, doc, final.output_asset_id
