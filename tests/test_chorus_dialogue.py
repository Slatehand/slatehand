import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace

import pytest
from mcp import Client
from provider_factory import make_service
from structured_director_fixtures import RecordingProvider
from test_dialogue_mix import tone
from test_dialogue_speaker_label import _proposal
from test_dialogue_tts_workflow import _bind_dialogue_audio
from test_director_commands import _visual_project
from test_external_script_proposals import agent
from test_slatehand_mcp import endpoint

from core.director_commands import DirectorCommand
from core.director_commands.script_operations import _dialogues
from core.director_proposals import CharacterCardProposal
from core.director_proposals.script_codec import parse_structured_director_script_proposal
from core.media_tools.ffmpeg import FFmpeg
from core.model_providers.boundary import GenerationPhase
from core.structured_director import DialogueLine, StructuredDirectorHttpApi
from core.structured_director.assembly_timeline import scene_subtitle_cues
from core.structured_director.candidate_eligibility import dialogue_inputs_unchanged
from core.structured_director.http_requests import _parse_dialogue_line
from core.structured_director.reads.snapshot_view import serialize_snapshot
from core.structured_director.reads.workflow_state import _dialogue_workflow
from core.structured_director.script_mutations import _materialize_script
from core.structured_director.video_inputs import dialogue_audio_inputs
from core.structured_director.video_mutations import _apply_reference_library_change
from integrations.slatehand_mcp.production_tools import Dialogue, DialogueSelection


def test_chorus_wire_contract_and_initial_keys():
    keys = ["new:alice", "new:bob"]
    ids = ["a" * 32, "b" * 32]
    value = {"character_id": None, "chorus_character_ids": keys, "text": "好！", "delivery": "兴奋"}
    proposal = parse_structured_director_script_proposal(_proposal(value))
    script = _materialize_script(
        proposal, source_reference_revision=1, character_ids=dict(zip(keys, ids, strict=True))
    )
    line = script.scenes[0].segments[0].dialogue_lines[0]
    assert line.chorus_character_ids == tuple(ids)
    value["chorus_character_ids"] = ids
    assert Dialogue.model_validate(value).chorus_character_ids == ids
    assert _dialogues([value])[0].chorus_character_ids == tuple(ids)
    assert _parse_dialogue_line(value).chorus_character_ids == tuple(ids)
    for invalid in [(ids[0],), (ids[0], ids[0])]:
        with pytest.raises(ValueError):
            DialogueLine(None, "好！", "", chorus_character_ids=invalid)
    with pytest.raises(ValueError):
        DialogueLine(ids[0], "好！", "", chorus_character_ids=tuple(ids))
    with pytest.raises(ValueError):
        DialogueSelection.model_validate(
            {"dialogue_line_id": line.id, "mix_starts": {ids[0]: True}}
        )


async def chorus_project(tmp_path):
    store, service, doc, _ = await _visual_project(str(tmp_path))
    for name in ("丙", "丁"):
        doc = await service.add_character(
            CharacterCardProposal(name, None, name + "的音色"), expected_revision=doc.revision
        )
    ids = tuple(card.id for card in doc.reference_library.characters)
    scene = doc.director_script.scenes[0]
    first, second = scene.segments
    group = replace(
        first.dialogue_lines[0],
        character_id=None,
        chorus_character_ids=ids,
        delivery="兴奋，众人齐声高喊，尾音短促",
    )
    scene = replace(
        scene,
        segments=(replace(first, dialogue_lines=(group,)), replace(second, dialogue_lines=())),
    )
    doc = await service.save_script((scene,), expected_revision=doc.revision)
    assert store.read() == doc
    assert len(doc.dialogue_plan.items) == 1
    assert len(doc.dialogue_plan.items[0].tracks) == 4
    return store, service, doc, group


def test_chorus_tts_submits_independent_voices_and_keeps_candidates(tmp_path):
    async def run():
        store, _, doc, line = await chorus_project(tmp_path)
        provider = RecordingProvider(media_type="audio/wav", content=tone(1000))
        service = make_service(store, voice_provider=provider)
        submitted = await service.generate_dialogue(
            dialogue_line_id=line.id, expected_revision=doc.revision
        )
        assert {g.target_id for g in submitted.generations if g.kind.value == "dialogue_audio"} == {
            v.id for v in line.voices
        }
        assert len(provider.requests) == 4
        assert len({req.param("voice_description") for req in provider.requests}) == 4
        for request in provider.requests:
            prompt = request.param("voice_description")
            assert "齐声" not in prompt and "众人" not in prompt
            assert prompt.endswith("兴奋，高喊，尾音短促")
            assert request.param("text") == line.text
        provider.observations = [GenerationPhase.SUCCEEDED] * 4
        await service._generation_observer.refresh_active_generations()
        doc = store.read()
        assert _dialogue_workflow(doc)[1] == "awaiting_human_review"
        current = await service.generate_dialogue_batch(expected_revision=doc.revision)
        assert len(provider.requests) == 4
        prior, take = current.generations[-2:]
        snapshot = serialize_snapshot(current, service, "/project")
        assert "dismiss_history" in snapshot["generations"][-2]["allowed_actions"]
        current = await service.dismiss_generation(prior.id, expected_revision=current.revision)
        assert current.generations[-2].dismissed
        assert store.read_asset(prior.output_asset_id)[1] == tone(1000)
        assert dialogue_inputs_unchanged(current, take)
        with pytest.raises(ValueError):
            await service.select_dialogue_audio(
                dialogue_line_id=line.voices[0].id,
                generation_id=take.id,
                expected_revision=current.revision,
            )
        doc = await service.select_dialogue_audio(
            dialogue_line_id=take.target_id,
            generation_id=take.id,
            expected_revision=current.revision,
        )
        assert doc.dialogue_plan.items[0].tracks[-1].selected_audio_asset_id == take.output_asset_id
        assert not doc.dialogue_plan.items[0].selected_audio_asset_id
        snapshot = serialize_snapshot(doc, service, "/project")
        assert "dismiss_history" not in snapshot["generations"][-1]["allowed_actions"]
        with pytest.raises(ValueError, match="已经成为参考素材"):
            await service.dismiss_generation(take.id, expected_revision=doc.revision)

    asyncio.run(run())


def test_chorus_clone_uses_solo_delivery_without_changing_transcript(tmp_path):
    async def run():
        store, _, doc, line = await chorus_project(tmp_path)
        provider = RecordingProvider(media_type="audio/wav", content=tone(1000))
        service = make_service(store, speech_provider=provider)
        card = doc.reference_library.characters[0]
        doc = await service.upload_reference_voice(
            card_id=card.id,
            media_type="audio/wav",
            content=tone(2000),
            expected_revision=doc.revision,
        )
        transcript = "我听见他们齐声回答。"
        doc = await service.update_character(
            replace(doc.reference_library.characters[0], voice_reference_transcript=transcript),
            expected_revision=doc.revision,
        )
        doc = await service.generate_dialogue(
            dialogue_line_id=line.voices[0].id, expected_revision=doc.revision
        )
        assert provider.requests[0].param("performance_instruction") == "兴奋，高喊，尾音短促"
        take = doc.generations[-1]
        assert take.sample_text == transcript
        assert dialogue_inputs_unchanged(doc, take)
        assert doc.director_script.scenes[0].segments[0].dialogue_lines[0].delivery == line.delivery
        item = doc.dialogue_plan.items[0]
        assert item.tts_direction("齐声") == ""
        assert item.tts_direction("兴奋，四人齐声，尾音短促。") == "兴奋，尾音短促。"
        assert item.tts_direction("（齐声）大家一起喊！") == "喊！"
        assert item.tts_direction("异口同声地回答") == "回答"
        assert replace(item, tracks=()).tts_direction("齐声") == "齐声"

    asyncio.run(run())


@pytest.mark.skipif(not FFmpeg.discover(), reason="需要 ffmpeg")
def test_chorus_http_agent_mix_calibration_and_single_video_input(tmp_path):
    async def run():
        store, service, doc, line = await chorus_project(tmp_path)
        scene = doc.director_script.scenes[0]
        segment = scene.segments[0]
        api = StructuredDirectorHttpApi(service, resource_path="/structured-director")

        async def select(key, **source):
            return await api.handle(
                "POST",
                f"{api.resource_path}/dialogue-lines/{key}/select",
                json.dumps({"expected_revision": store.read().revision, **source}).encode(),
            )

        starts = {v.id: i * 0.02 for i, v in enumerate(line.voices)}
        assert (await select(line.id, mix_starts=starts)).status == 409
        for i, voice in enumerate(line.voices):
            doc = await service.import_media_asset(
                media_type="audio/wav",
                content=tone(3000 + i * 1000),
                expected_revision=store.read().revision,
            )
            result = await select(voice.id, asset_id=doc.assets[-1].id)
            assert result.status == 200, result.body
        assert _dialogue_workflow(store.read())[1] == "awaiting_mix"
        assert (await select(line.id, mix_starts={**starts, line.id: 0})).status == 409
        assert (await select(line.id, mix_starts={**starts, line.voices[0].id: -1})).status == 400
        result = await select(line.id, mix_starts=starts)
        assert result.status == 200, result.body
        item = store.read().dialogue_plan.items[0]
        assert item.mix_current and [t.offset_seconds for t in item.tracks] == list(starts.values())
        assert store.read_asset(item.selected_audio_asset_id)[0].duration_seconds == pytest.approx(
            0.16
        )
        doc = await service.auto_calibrate_dialogue_timings(expected_revision=store.read().revision)
        doc = _bind_dialogue_audio(service, doc)
        assert len(dialogue_audio_inputs(doc, segment.id)) == 1

        def bindings(doc):
            return doc.video_plan.segments[0].recipe_inputs.to_json()["bindings"][
                "reference_audios"
            ]

        assert (
            len(bindings(doc)) == 1 and "甲、乙、丙、丁（齐声）" in bindings(doc)[0]["description"]
        )
        plan = SimpleNamespace(clips=[SimpleNamespace(segment_id=segment.id)], narrations=[])
        cues = scene_subtitle_cues(doc, scene.id, plan, [0], [2])
        assert len(cues) == 1 and cues[0].text == line.text
        # Picking a new take leaves the committed WAV, segment time and binding intact.
        assert (
            await select(line.voices[0].id, asset_id=item.tracks[1].selected_audio_asset_id)
        ).status == 200
        pending = store.read().dialogue_plan.items[0]
        assert (
            not pending.mix_current
            and pending.selected_audio_asset_id == item.selected_audio_asset_id
        )
        assert pending.start_seconds == 0.5
        assert bindings(store.read()) == bindings(doc)
        doc = store.read()
        args = {"dialogue_line_id": line.id, "mix_starts": {key: 0.0 for key in starts}}
        cmd = DirectorCommand("dialogue.select_candidate", doc.revision, "chorus-remix", args)
        with endpoint(tmp_path, store, service, agent(doc, cmd)) as (server, _bridge):
            async with Client(server) as client:
                projection = await client.call_tool(
                    "read_story",
                    {
                        "project_id": doc.project_id,
                        "scene_ids": [scene.id],
                        "ids": [segment.id],
                        "level": "segment",
                        "extensions": ["text", "selection"],
                    },
                )
                assert not projection.is_error, projection
                node = projection.structured_content["data"]["items"][0]
                assert node["dialogue_lines"][0]["chorus_character_ids"] == list(
                    line.chorus_character_ids
                )
                tracks = node["selection"]["dialogue_audio"][0]["tracks"]
                assert [t["target_id"] for t in tracks] == list(starts)
                call = {
                    "project_id": doc.project_id,
                    "expected_revision": doc.revision,
                    "idempotency_key": cmd.idempotency_key,
                    **args,
                }
                for _ in range(2):
                    result = await client.call_tool("select_dialogue_candidate", call)
                    assert not result.is_error, result
                assert store.read().revision == doc.revision + 1
        doc = store.read()
        updated = doc.dialogue_plan.items[0]
        assert updated.mix_current and updated.start_seconds is None
        assert updated.selected_audio_asset_id != item.selected_audio_asset_id
        assert [b["asset_id"] for b in bindings(doc)] == [updated.selected_audio_asset_id]
        scene = doc.director_script.scenes[0]
        library = doc.reference_library
        first, *others = library.characters
        changed = _apply_reference_library_change(
            doc, replace(library, characters=(replace(first, voice_description="新音色"), *others))
        )
        changed_item = changed.dialogue_plan.items[0]
        assert not bindings(changed)
        assert (
            not changed_item.selected_audio_asset_id
            and not changed_item.tracks[0].selected_audio_asset_id
        )
        assert changed_item.tracks[1:] == updated.tracks[1:]
        smaller = replace(line, chorus_character_ids=line.chorus_character_ids[1:])
        cut = replace(scene.segments[0], dialogue_lines=(smaller,))
        doc = await service.save_script(
            (replace(scene, segments=(cut, *scene.segments[1:])),), expected_revision=doc.revision
        )
        item = doc.dialogue_plan.items[0]
        assert item.tracks == updated.tracks[1:] and not item.selected_audio_asset_id
        assert not bindings(doc)

    asyncio.run(run())
