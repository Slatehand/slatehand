"""Scene / 项目批量视频走同一应用回执，保留历史与选择。"""

import asyncio
import json
from dataclasses import replace

import pytest
from jsonschema import Draft202012Validator
from structured_director_fixtures import RecordingProvider
from test_application_requests import human
from test_director_commands import _TwoSceneScriptCompiler, _visual_project
from test_prompt_worksets import _mp4_bytes
from video_recipes import replace_video_provider

from core.application.caller import Caller, current_caller
from core.structured_director import ImageAssetCategory, StructuredDirectorHttpApi
from integrations.slatehand_mcp.app import tool_schema
from integrations.slatehand_mcp.production_tools import Batch, translate


class SilentScenes(_TwoSceneScriptCompiler):
    async def propose(self, **kwargs):
        proposal = await super().propose(**kwargs)
        return replace(
            proposal,
            scenes=tuple(
                replace(
                    scene,
                    segments=tuple(replace(item, dialogue_lines=()) for item in scene.segments),
                )
                for scene in proposal.scenes
            ),
        )


def test_scene_and_project_video_batches_preserve_candidates_and_replay(tmp_path, monkeypatch):
    async def run():
        store, service, doc, _ = await _visual_project(
            str(tmp_path), script_proposer=SilentScenes()
        )
        first_scene, second_scene = doc.director_script.scenes
        selected, unselected = (item.id for item in first_scene.segments)
        ready, blocked = (item.id for item in second_scene.segments)
        doc = await service.import_image_asset(
            media_type="image/png",
            content=b"\x89PNG\r\n\x1a\nbatch-image",
            category=ImageAssetCategory.KEYFRAME,
            expected_revision=doc.revision,
        )
        image_id = doc.assets[-1].id
        for segment_id in (selected, unselected, ready):
            doc = await service.save_segment_video_recipe(
                segment_id=segment_id,
                recipe_id="sample_video.ref2va",
                expected_revision=doc.revision,
            )
            doc = await service.save_segment_video_inputs(
                segment_id=segment_id,
                prompt_text=f"视频正文 {segment_id}",
                bindings={"additional_images": [{"asset_id": image_id, "description": "场景参考"}]},
                params={},
                expected_revision=doc.revision,
            )
        doc = await service.import_media_asset(
            media_type="video/mp4",
            content=_mp4_bytes(duration_seconds=3),
            expected_revision=doc.revision,
        )
        existing_asset = doc.assets[-1].id
        for segment_id in (selected, unselected):
            doc = await service.attach_segment_video_candidate(
                segment_id=segment_id, asset_id=existing_asset, expected_revision=doc.revision
            )
        doc = await service.select_segment_video(
            segment_id=selected, asset_id=existing_asset, expected_revision=doc.revision
        )
        old_candidates = {item.id: item for item in doc.generations}

        provider = RecordingProvider(media_type="video/mp4", content=b"fake")
        replace_video_provider(service, "ref2va", provider)

        def unexpected_project_read():
            pytest.fail("批量检查参考素材时重复读取了项目。")

        with monkeypatch.context() as patch:
            patch.setattr(store, "read", unexpected_project_read)
            staged, _ = service._media._prepare_video_batch(
                doc, doc.director_script.scenes, True, service._media._video_asset_reader(doc)
            )
        assert [item[0].target_id for item in staged] == [selected, unselected, ready]

        path = f"/api/projects/{doc.project_id}/structured-director"
        api = StructuredDirectorHttpApi(service, resource_path=path, store=store)
        agent = Caller(
            "director",
            "agent",
            frozenset({doc.project_id}),
            frozenset({"project.read", "project.mutate", "project.execute"}),
            4102444800,
            mutations_enabled=True,
        )

        async def command(caller, route, name, arguments, revision, key):
            token = current_caller.set(caller)
            try:
                response = await api.handle(
                    "POST",
                    f"{path}/{route}",
                    json.dumps(
                        {
                            "name": name,
                            "arguments": arguments,
                            "expected_revision": revision,
                            "idempotency_key": key,
                        }
                    ).encode(),
                )
            finally:
                current_caller.reset(token)
            assert response.status == 200, response.body
            return response.body

        scene = await command(
            human(doc.project_id),
            "commands",
            "video.generate_batch",
            {"scope": "scene", "scene_id": first_scene.id},
            doc.revision,
            "scene",
        )
        assert [item["segment_id"] for item in scene["data"]["accepted"]] == [unselected]
        assert scene["data"]["skipped"] == [{"segment_id": selected, "reason": "已有选中视频。"}]
        generation_id = scene["data"]["accepted"][0]["generation_id"]
        assert scene["snapshot"]["generations"][-1]["id"] == generation_id
        assert scene["snapshot"]["generations"][-1]["phase"] == "submitting"

        request = Batch.model_validate(
            {
                "project_id": doc.project_id,
                "kind": "video",
                "action": "start",
                "scope": "project",
                "include_selected": True,
                "expected_revision": store.read().revision,
                "idempotency_key": "project",
            }
        )
        name, arguments = translate("media_batch", request)
        project_args = (
            agent,
            "application/commands",
            name,
            arguments,
            request.expected_revision,
            request.idempotency_key,
        )
        project = await command(*project_args)
        assert [item["segment_id"] for item in project["data"]["accepted"]] == [selected, ready]
        skipped = {item["segment_id"]: item["reason"] for item in project["data"]["skipped"]}
        assert "进行中" in skipped[unselected]
        assert "提示词" in skipped[blocked] or "recipe" in skipped[blocked]
        replay = await command(*project_args)
        assert replay["replay"] and replay["data"] == project["data"]

        while service._media._video_batch_tasks:
            await asyncio.gather(*service._media._video_batch_tasks)
        updated = store.read()
        assert len(provider.requests) == 3
        assert updated.generations[: len(old_candidates)] == tuple(old_candidates.values())
        assert updated.video_plan == doc.video_plan
        assert all(
            item.phase.value == "queued" for item in updated.generations[len(old_candidates) :]
        )

    asyncio.run(run())


@pytest.mark.parametrize(
    "arguments,valid",
    [
        ({"scope": "project"}, True),
        ({"scope": "scene", "scene_id": "b" * 32, "include_selected": True}, True),
        ({}, False),
        ({"scope": "scene"}, False),
        ({"scope": "project", "scene_id": "b" * 32}, False),
        ({"scope": "project", "target_ids": ["b" * 32]}, False),
        ({"scope": "project", "include_selected": "true"}, False),
    ],
)
def test_video_batch_public_schema_and_runtime_agree(arguments, valid):
    payload = {
        "project_id": "a" * 32,
        "expected_revision": 1,
        "idempotency_key": "batch",
        "action": "start",
        "kind": "video",
        **arguments,
    }
    assert Draft202012Validator(tool_schema("media_batch", Batch)).is_valid(payload) == valid
    if valid:
        name, values = translate("media_batch", Batch.model_validate(payload))
        assert name == "video.generate_batch"
        assert values["include_selected"] == arguments.get("include_selected", False)
    else:
        with pytest.raises(ValueError):
            Batch.model_validate(payload)
