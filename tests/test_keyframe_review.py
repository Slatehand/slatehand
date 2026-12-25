"""镜头判断走真实读取与提案路径，使用隔离项目和合成素材，不调用模型。"""

import asyncio
from dataclasses import replace

from structured_director_fixtures import png_header_bytes, wav_bytes
from test_director_commands import _ScriptCompiler, _visual_project
from test_external_planning_proposals import proposal_for, request
from test_external_script_proposals import agent, http
from test_keyframe_character_references import _give_looks
from test_video_reference_images import image_update

from core.director_commands import DirectorCommand
from core.director_proposals import SegmentBoundaryProposal
from core.model_providers.recipe import RecipeInputs, SlotBinding
from core.structured_director.keyframe_review import project_keyframe_review
from core.structured_director.models import ImageAssetCategory, ReferenceGenerationKind
from core.structured_director.reads.read_tools import execute_project_read
from core.structured_director.reads.workflow_state import agent_workflow_summary, workflow_state
from scripts.harness.fixtures.candidates import register_image_candidate


class DialogueSequence(_ScriptCompiler):
    async def propose(self, **kwargs):
        proposal = await super().propose(**kwargs)
        scene = proposal.scenes[0]
        person = scene.shots[0]
        empty = replace(person, visible_character_ids=(), action="窗外落雪。")
        # 首个 Shot 跨两段，随后 28 段对白、6 段静物和片尾。
        shots = (person,) * 29 + (empty,) * 7
        segments = tuple(
            replace(
                scene.segments[0],
                shot_indexes=(max(0, i - 1),),
                dialogue_lines=scene.segments[0].dialogue_lines if i < 30 else (),
                boundary_from_previous=(
                    SegmentBoundaryProposal("model_constraint", "同机位接上段。")
                    if i == 1
                    else None
                ),
            )
            for i in range(37)
        )
        return replace(proposal, scenes=(replace(scene, shots=shots, segments=segments),))


def _facts(doc, service, capability, target, **options):
    args = {
        "capability": capability,
        "scope": {"scene_ids": [doc.director_script.scenes[0].id]},
        "target_ids": [target],
        **options,
    }
    result = execute_project_read(
        doc,
        "project.get_workset",
        args,
        provider_recipes=service.provider_recipe_views(),
        provider_catalog=service.provider_catalog,
    )
    assert not result["mutation_blocked"]
    return result["core_facts"]


def test_dialogue_project_exposes_gaps_even_when_video_can_proceed(tmp_path):
    async def run():
        store, service, doc, _ = await _visual_project(
            str(tmp_path), script_proposer=DialogueSequence()
        )
        doc = await _give_looks(service, doc, doc.reference_library.characters[0], ("蓝衣",), "a")
        look = doc.reference_library.characters[0].looks[0].selected_asset_id
        doc = await service.import_image_asset(
            media_type="image/png",
            content=png_header_bytes("empty"),
            category=ImageAssetCategory.LOCATION_IMAGE,
            expected_revision=doc.revision,
        )
        location = doc.assets[-1].id
        doc = await service.import_media_asset(
            media_type="audio/wav",
            content=wav_bytes(duration_seconds=1),
            expected_revision=doc.revision,
        )
        wav = doc.assets[-1].id
        before = store.path.read_bytes()
        dialogue = tuple(
            replace(line, selected_audio_asset_id=wav, start_seconds=0.5)
            for line in doc.dialogue_plan.items
        )

        def bind(index, video):
            recipe = "sample_video.ref2va"
            if index < 30:
                inputs = RecipeInputs(
                    (
                        (
                            "additional_images",
                            (SlotBinding(look, "造型"), SlotBinding(location, "空景")),
                        ),
                        ("reference_audios", (SlotBinding(wav, "对白"),)),
                    )
                )
            elif index < 36:
                inputs = RecipeInputs(
                    (("additional_images", (SlotBinding(location, "静物", True),)),)
                )
            else:
                recipe = "fixture.svg"
                inputs = RecipeInputs(params=(("composition_source", "<svg/>"),))
            return replace(
                video, active_recipe=recipe, recipes=video.recipes.with_entry(recipe, inputs)
            )

        videos = tuple(bind(i, v) for i, v in enumerate(doc.video_plan.segments))
        doc = replace(
            doc,
            video_plan=replace(doc.video_plan, segments=videos),
            dialogue_plan=replace(doc.dialogue_plan, items=dialogue),
        )
        handoff = execute_project_read(
            doc, "project.get_workflow_state", {}, provider_catalog=service.provider_catalog
        )
        workflow = handoff["workflow"]
        assert workflow["current_stage"] == "video"
        assert "video.set_prompt" in {a["action"] for a in workflow["required_next_actions"]}
        assert "keyframe_review" in handoff["instruction"]
        review = workflow["keyframe_review"]
        assert review["segments"] == 36
        assert review["character_segments"] == review["without_character_frame_evidence"] == 30
        assert review["with_frame_plan"] == 0 and review["with_frame_input"] == 6
        assert review["split_shots_to_review"] == 1
        assert review["repeated_scene_characters_without_evidence"] == 1
        assert "sparse_character_frames" in review["signals"]
        assert "only_character_and_location_materials" in review["signals"]
        assert review["character_segments_with_material_images_only"] == 30
        assert len(review["example_segment_ids"]) == 3
        target = videos[0].segment_id
        keyframe = _facts(
            doc,
            service,
            "keyframe",
            target,
            keyframe_context="target",
            fact_keys=["saved_keyframe_plan", "keyframe_review"],
        )
        assert keyframe["saved_keyframe_plan"]["status"] == "established"
        (row,) = keyframe["keyframe_review"]["segments"]
        assert not row["planned_ids"] and not row["frame_inputs"]
        assert row["unverified_character_ids"] == [doc.reference_library.characters[0].id]

        # 明确不要关键帧的项目可原样使用同一 recipe。写完提示词仍能生成。
        doc = replace(
            doc,
            video_plan=replace(
                doc.video_plan,
                segments=tuple(
                    replace(
                        v, prompt_text="<Picture 1> 在 <Picture 2> 中自然表演，跟随 <Audio 1>。"
                    )
                    if i < 30
                    else replace(v, prompt_text="<Picture 1> 静物。")
                    if i < 36
                    else v
                    for i, v in enumerate(videos)
                ),
            ),
        )
        facts = _facts(doc, service, "video_prompt", target)
        assert facts["character_visuals"]["unanchored_characters"] == []
        assert facts["prompt_problems"] == []
        assert facts["keyframe_review"] == keyframe["keyframe_review"]
        primary = workflow_state(doc, provider_catalog=service.provider_catalog)
        ready = next(a for a in primary["required_next_actions"] if a["action"] == "video.generate")
        assert {v.segment_id for v in videos[:30]} <= set(ready["target_ids"])
        # 同一批次的实际预检也不要求补图，不发起提交。
        staged, _ = service._media._prepare_video_batch(
            doc, doc.director_script.scenes, False, service._media._video_asset_reader(doc)
        )
        assert {v.segment_id for v in videos[:30]} <= {entry[0].target_id for entry in staged}
        summary = agent_workflow_summary(primary, document=doc)
        assert summary["keyframe_review"]["signals"] == review["signals"]
        assert store.path.read_bytes() == before

    asyncio.run(run())


def test_planning_and_selecting_strict_frame_with_endpoints_off(tmp_path):
    async def run():
        store, service, doc, _ = await _visual_project(str(tmp_path))
        first, second = doc.video_plan.segments
        target = first.segment_id
        character = doc.reference_library.characters[0].id
        assert "empty_frame_plan" in project_keyframe_review(doc)["keyframe_review"]["signals"]
        req = request(doc, "keyframe")
        caller = agent(doc, req)
        started = await http(service, caller, req)
        assert started.status == 200
        assert "keyframe_review" not in started.body["data"]["core_facts"]
        doc = store.read()
        proposal = proposal_for(doc, "keyframe")
        image = {k: v for k, v in image_update(doc).items() if k not in {"scope", "segment_id"}}
        image.update(
            strict_keyframe=True,
            visible_character_ids=[character],
            prompt_text="侧面近景，甲抬眼。",
            description="甲抬头时的视线",
        )
        proposal["segments"][0].update(
            frame_strategy="none",
            start_prompt_text="",
            end_prompt_text="",
            reference_images=[image],
        )
        response = await http(
            service,
            caller,
            DirectorCommand(
                "keyframe.submit_proposal",
                doc.revision,
                "plan",
                {"request_id": started.body["data"]["request_id"], "proposal": proposal},
            ),
        )
        assert response.status == 200, response.body
        assert "empty_frame_plan" not in response.body["workflow"]["keyframe_review"]["signals"]
        doc = store.read()
        (plan,) = doc.video_plan.segments[0].reference_images

        def review():
            return _facts(
                store.read(),
                service,
                "keyframe",
                target,
                keyframe_context="target",
                fact_keys=["keyframe_review"],
            )["keyframe_review"]["segments"][0]

        assert review()["planned_ids"] == [plan.id]
        assert not review()["frame_inputs"]
        doc = await service.import_image_asset(
            media_type="image/png",
            content=png_header_bytes("actor"),
            category=ImageAssetCategory.KEYFRAME,
            expected_revision=doc.revision,
        )
        register_image_candidate(
            store,
            kind=ReferenceGenerationKind.VIDEO_REFERENCE_IMAGE,
            target_id=plan.id,
            asset_id=doc.assets[-1].id,
        )
        doc = store.read()
        assert not review()["frame_inputs"]
        candidate = doc.generations[-1]
        args = {
            k: v for k, v in image_update(doc).items() if k in {"scope", "segment_id", "slot_index"}
        }
        args.update(asset_id=candidate.output_asset_id, description="甲抬头")
        doc = (
            await service.execute_director_command(
                DirectorCommand("video.select_reference_image", doc.revision, "select", args)
            )
        ).document
        assert review()["frame_inputs"] == [
            {"role": "strict_keyframe", "asset_id": candidate.output_asset_id, "source": "keyframe"}
        ]
        assert not review()["unverified_character_ids"]
        assert not any(b.start_enabled or b.end_enabled for b in doc.keyframe_plan.segments)
        project = project_keyframe_review(doc)["keyframe_review"]
        assert project["without_character_frame_evidence"] == 1
        assert project["example_segment_ids"] == [second.segment_id]
        # 手工换成地点资料，沿用严格标记；旧计划、候选均不可冒充这张图的入镜证据。
        doc = await service.import_image_asset(
            media_type="image/png",
            content=png_header_bytes("replacement"),
            category=ImageAssetCategory.LOCATION_IMAGE,
            expected_revision=doc.revision,
        )
        args.update(asset_id=doc.assets[-1].id, description="地点空景")
        await service.execute_director_command(
            DirectorCommand("video.select_reference_image", doc.revision, "replace", args)
        )
        assert review()["unverified_character_ids"] == [character]
        assert review()["frame_inputs"][0]["source"] == "location_image"
        assert candidate in store.read().generations

    asyncio.run(run())


def test_empty_and_abstract_shots_do_not_trigger_character_warnings(tmp_path):
    class EmptyShots(_ScriptCompiler):
        async def propose(self, **kwargs):
            proposal = await super().propose(**kwargs)
            scene = proposal.scenes[0]
            shots = tuple(
                replace(shot, visible_character_ids=(), action=action)
                for shot, action in zip(scene.shots, ("空巷落雪。", "色块融合。"), strict=True)
            )
            segments = tuple(replace(s, dialogue_lines=()) for s in scene.segments)
            return replace(proposal, scenes=(replace(scene, shots=shots, segments=segments),))

    _, _, doc, _ = asyncio.run(_visual_project(str(tmp_path), script_proposer=EmptyShots()))
    review = project_keyframe_review(doc)["keyframe_review"]
    assert review["character_segments"] == 0
    assert review["signals"] == []


def test_reconnected_mcp_can_review_from_video_stage_without_previous_context(tmp_path):
    from mcp import Client
    from test_slatehand_mcp import endpoint
    from test_video_batch import SilentScenes

    store, service, doc, _ = asyncio.run(
        _visual_project(str(tmp_path), script_proposer=SilentScenes())
    )
    scene = doc.director_script.scenes[0]
    target = scene.segments[0].id
    for video in doc.video_plan.segments:
        doc = asyncio.run(
            service.save_segment_video_recipe(
                segment_id=video.segment_id,
                recipe_id="sample_video.ref2va",
                expected_revision=doc.revision,
            )
        )
    caller = agent(doc, request(doc, "keyframe"))
    before = store.path.read_bytes()

    async def reconnect(server):
        async with Client(server) as client:
            result = await client.call_tool("read_workflow", {"project_id": doc.project_id})
            assert not result.is_error, result.structured_content
            workflow = result.structured_content["data"]["workflow"]
            assert workflow["current_stage"] == "video"
            assert "empty_frame_plan" in workflow["keyframe_review"]["signals"]
            for capability in ("video_prompt", "keyframe"):
                read = await client.call_tool(
                    "read_professional_workset",
                    {
                        "project_id": doc.project_id,
                        "capability": capability,
                        "scene_ids": [scene.id],
                        "target_ids": [target],
                        "fact_keys": ["keyframe_review"],
                    },
                )
                assert not read.is_error, read.structured_content
                (row,) = read.structured_content["data"]["core_facts"]["keyframe_review"][
                    "segments"
                ]
                assert row["segment_id"] == target and row["unverified_character_ids"]

    with endpoint(tmp_path, store, service, caller) as (server, _):
        asyncio.run(reconnect(server))
    assert store.path.read_bytes() == before
