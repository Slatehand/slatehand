"""Agent 经 `dialogue.select_candidate` 采用对白 WAV：与人类选择同一字段与失效规则。"""

import asyncio
import json

from mcp import Client
from structured_director_fixtures import wav_bytes
from test_external_script_proposals import agent, http
from test_slatehand_mcp import endpoint

from core.application.caller import _AGENT_OPERATIONS
from core.director_commands import DirectorCommand
from core.structured_director import StructuredDirectorHttpApi
from core.structured_director.dialogue_timing import actual_dialogue_timing
from core.structured_director.reads.workflow_state import _dialogue_workflow
from scripts.harness.fixtures.candidates import register_dialogue_audio_candidate


async def _command(store, service_, name, key, arguments):
    document = store.read()
    command = DirectorCommand(name, document.revision, key, arguments)
    return await http(service_, agent(document, command), command)


def test_agent_selects_dialogue_audio_like_human_selection(tmp_path):
    from test_prompt_worksets import fixture

    async def run():
        store, service_, document, _ = await fixture(tmp_path)
        segment = document.director_script.scenes[0].segments[0]
        first, *others = segment.dialogue_lines
        card = next(
            item for item in document.reference_library.characters if item.id == first.character_id
        )
        document = await service_.import_media_asset(
            media_type="audio/wav",
            content=wav_bytes(duration_seconds=1.5) + b"agent-pick",
            expected_revision=document.revision,
        )
        new_asset_id = document.assets[-1].id
        generation_id = register_dialogue_audio_candidate(
            store,
            dialogue_line_id=first.id,
            source_asset_id=new_asset_id,
            voice_reference_asset_id=card.voice_reference_asset_id,
            reference_transcript=card.voice_reference_transcript,
            text=first.text,
        )
        before = store.read()

        result = await _command(
            store,
            service_,
            "dialogue.select_candidate",
            "agent-pick",
            {"dialogue_line_id": first.id, "generation_id": generation_id},
        )
        assert result.status == 200, result.body
        selected = store.read()
        items = {item.dialogue_line_id: item for item in selected.dialogue_plan.items}
        assert items[first.id].selected_audio_asset_id == new_asset_id
        assert all(items[line.id].selected_audio_asset_id is not None for line in others)
        assert all(items[line.id].start_seconds is None for line in segment.dialogue_lines)
        video = next(item for item in selected.video_plan.segments if item.segment_id == segment.id)
        assert video.selected_asset_id is None
        assert len(selected.generations) == len(before.generations)

        again = await _command(
            store,
            service_,
            "dialogue.select_candidate",
            "agent-pick-again",
            {"dialogue_line_id": first.id, "generation_id": generation_id},
        )
        assert again.status == 200, again.body
        assert again.body["receipt"]["status"] == "noop"
        assert store.read().dialogue_plan == selected.dialogue_plan

        other_generation = next(
            item.id
            for item in selected.generations
            if item.kind.value == "dialogue_audio" and item.target_id == others[0].id
        )
        wrong = await _command(
            store,
            service_,
            "dialogue.select_candidate",
            "agent-wrong-line",
            {"dialogue_line_id": first.id, "generation_id": other_generation},
        )
        assert wrong.status != 200
        assert store.read().dialogue_plan == selected.dialogue_plan

        extra = await _command(
            store,
            service_,
            "dialogue.select_candidate",
            "agent-extra-field",
            {"dialogue_line_id": first.id, "generation_id": generation_id, "asset_id": "0" * 32},
        )
        assert extra.status != 200

    asyncio.run(run())


def test_dialogue_candidates_are_offered_to_agent_in_workflow(tmp_path):
    from test_prompt_worksets import fixture

    async def run():
        store, service_, document, _ = await fixture(tmp_path)
        first = document.director_script.scenes[0].segments[0].dialogue_lines[0]
        cleared = await service_.clear_dialogue_audio_selection(
            dialogue_line_id=first.id, expected_revision=document.revision
        )
        _stage, phase, actions = _dialogue_workflow(cleared)
        selection = next(item for item in actions if item["action"] == "dialogue.select_candidate")
        assert selection["tool"] == "select_dialogue_candidate"
        assert selection["target_ids"] == [first.id]
        assert selection.get("human_only") is not True
        assert all(item["action"] != "candidate_selection" for item in actions)
        assert phase == "awaiting_human_review"

    asyncio.run(run())
    assert "dialogue.select_candidate" in _AGENT_OPERATIONS


def test_reuse_dialogue_recording_through_web_and_mcp(tmp_path):
    from test_prompt_worksets import fixture

    store, service, document, _ = asyncio.run(fixture(tmp_path))
    scene = document.director_script.scenes[0]
    segment = scene.segments[0]
    first, replay, _ = segment.dialogue_lines
    original = next(
        item for item in document.dialogue_plan.items if item.dialogue_line_id == first.id
    )
    recording_id = original.selected_audio_asset_id
    api = StructuredDirectorHttpApi(service, resource_path="/structured-director")
    route = f"{api.resource_path}/dialogue-lines/{replay.id}/select"

    async def select(asset_id):
        return await api.handle(
            "POST",
            route,
            json.dumps({"expected_revision": document.revision, "asset_id": asset_id}).encode(),
        )

    image_id = next(asset.id for asset in document.assets if asset.media_type == "image/png")
    assert asyncio.run(select(image_id)).status == 409
    assert asyncio.run(select("f" * 32)).status == 409
    selected = asyncio.run(select(recording_id))
    assert selected.status == 200, selected.body
    reused = store.read()
    assert reused.assets == document.assets and reused.generations == document.generations
    assert [item.selected_audio_asset_id for item in reused.dialogue_plan.items[:2]] == [
        recording_id,
        recording_id,
    ]
    assert all(item.start_seconds is None for item in reused.dialogue_plan.items)
    bindings = reused.video_plan.segments[0].recipe_inputs.to_json()["bindings"]["reference_audios"]
    assert len(bindings) == 2
    assert [item["asset_id"] for item in bindings].count(recording_id) == 1

    calibrated = asyncio.run(
        service.auto_calibrate_dialogue_timings(expected_revision=reused.revision)
    )
    timing = actual_dialogue_timing(calibrated, calibrated.director_script.scenes[0].segments[0])
    assert timing["ready"]
    first_timing, replay_timing, _ = timing["lines"]
    assert first_timing["asset_id"] == replay_timing["asset_id"] == recording_id
    assert first_timing["start_seconds"] < replay_timing["start_seconds"]

    imported = asyncio.run(
        service.import_media_asset(
            media_type="audio/wav",
            content=wav_bytes(duration_seconds=1.5) + b"recorder",
            expected_revision=calibrated.revision,
        )
    )
    imported_asset = imported.assets[-1]
    args = {"dialogue_line_id": replay.id, "asset_id": imported_asset.id}
    command = DirectorCommand("dialogue.select_candidate", imported.revision, "recorder", args)
    caller = agent(imported, command)

    async def mcp_select(server):
        async with Client(server) as client:
            projection = await client.call_tool(
                "read_story",
                {
                    "project_id": imported.project_id,
                    "level": "segment",
                    "scene_ids": [scene.id],
                    "ids": [segment.id],
                    "extensions": ["selection"],
                },
            )
            assert not projection.is_error, projection
            facts = projection.structured_content["data"]["items"][0]["selection"]
            assert facts["dialogue_audio"][1]["selected_audio_asset_id"] == recording_id
            return await client.call_tool(
                "select_dialogue_candidate",
                {
                    "project_id": imported.project_id,
                    "expected_revision": imported.revision,
                    "idempotency_key": command.idempotency_key,
                    **args,
                },
            )

    with endpoint(tmp_path, store, service, caller) as (server, _bridge):
        result = asyncio.run(mcp_select(server))
    assert not result.is_error, result
    updated = store.read()
    assert updated.dialogue_plan.items[0].selected_audio_asset_id == recording_id
    assert updated.dialogue_plan.items[1].selected_audio_asset_id == imported_asset.id
    assert updated.generations == document.generations
    bindings = updated.video_plan.segments[0].recipe_inputs.to_json()["bindings"][
        "reference_audios"
    ]
    assert recording_id in {item["asset_id"] for item in bindings}


def test_agent_trim_preserves_choices_until_explicit_dialogue_selection(tmp_path):
    from test_prompt_worksets import fixture

    async def run():
        store, service, before, _ = await fixture(tmp_path)
        original = before.dialogue_plan.items[0]
        source_id = original.selected_audio_asset_id
        source = next(asset for asset in before.assets if asset.id == source_id)
        args = {
            "asset_id": source_id,
            "start_seconds": 0,
            "end_seconds": source.duration_seconds / 3,
        }
        image = next(asset for asset in before.assets if asset.media_type == "image/png")
        for invalid in ({"asset_id": image.id}, {"force": True}, {"start_seconds": True}):
            response = await _command(store, service, "asset.trim_audio", "bad", args | invalid)
            assert response.status in (400, 409)
        assert store.read() == before
        result = await _command(store, service, "asset.trim_audio", "trim", args)
        assert result.status == 200, result.body
        output = result.body["data"]["output_asset"]
        assert output["id"] != source_id
        trimmed = store.read()
        assert trimmed.dialogue_plan == before.dialogue_plan
        assert trimmed.video_plan == before.video_plan
        selected = await _command(
            store,
            service,
            "dialogue.select_candidate",
            "select-trim",
            {"dialogue_line_id": original.dialogue_line_id, "asset_id": output["id"]},
        )
        assert selected.status == 200, selected.body
        assert store.read().dialogue_plan.items[0].selected_audio_asset_id == output["id"]

    asyncio.run(run())
