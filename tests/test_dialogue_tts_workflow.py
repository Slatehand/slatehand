"""对白必须先 TTS：音色路由、真实时序和视频门禁。"""

import asyncio
import threading
from dataclasses import replace

import pytest
from provider_factory import make_service
from structured_director_fixtures import RecordingProvider, wav_bytes
from test_director_commands import _visual_project

from core.director_commands import DirectorCommand, DirectorCommandRegistry
from core.model_providers.boundary import GenerationPhase
from core.model_providers.recipe import RecipeParams
from core.structured_director import StructuredDirectorStore
from core.structured_director.models import GenerationOperation
from core.structured_director.reads.semantic_projection import build_semantic_projection
from core.structured_director.reads.snapshot_view import serialize_snapshot


def test_character_dialogue_uses_voice_design_without_reference_and_clone_with_reference(
    tmp_path,
):
    async def run():
        (tmp_path / "design").mkdir()
        design_store, _old, design_doc, _ = await _visual_project(str(tmp_path / "design"))
        design_provider = RecordingProvider(media_type="audio/wav", content=wav_bytes())
        clone_provider = RecordingProvider(media_type="audio/wav", content=wav_bytes())
        design_service = make_service(
            StructuredDirectorStore(design_store.path.parent, design_doc.project_id),
            voice_provider=design_provider,
            speech_provider=clone_provider,
        )
        design_line = design_doc.director_script.scenes[0].segments[0].dialogue_lines[0]
        designed = await design_service.generate_dialogue(
            dialogue_line_id=design_line.id,
            expected_revision=design_doc.revision,
        )
        design_generation = designed.generations[-1]
        design_card = designed.reference_library.characters[0]
        assert design_generation.operation is GenerationOperation.VOICE_DESIGN
        assert design_generation.input_asset_ids == ()
        assert design_line.delivery.strip()
        expected_prompt = (
            f"{design_card.voice_description}\n\n"
            "本句表演（以此为准，覆盖上文关于语速、语调与情绪的描述）："
            f"{design_line.delivery.strip()}"
        )
        assert design_generation.sample_text == expected_prompt
        assert len(design_provider.requests) == 1
        assert design_provider.requests[0].param("voice_description") == expected_prompt
        assert clone_provider.requests == []

        (tmp_path / "clone").mkdir()
        clone_store, _old, clone_doc, _ = await _visual_project(str(tmp_path / "clone"))
        design_provider = RecordingProvider(media_type="audio/wav", content=wav_bytes())
        clone_provider = RecordingProvider(media_type="audio/wav", content=wav_bytes())
        clone_service = make_service(
            StructuredDirectorStore(clone_store.path.parent, clone_doc.project_id),
            voice_provider=design_provider,
            speech_provider=clone_provider,
        )
        clone_line = clone_doc.director_script.scenes[0].segments[0].dialogue_lines[0]
        card = next(
            item
            for item in clone_doc.reference_library.characters
            if item.id == clone_line.character_id
        )
        clone_doc = await clone_service.upload_reference_voice(
            card_id=card.id,
            media_type="audio/wav",
            content=wav_bytes(duration_seconds=2),
            expected_revision=clone_doc.revision,
        )
        card = next(item for item in clone_doc.reference_library.characters if item.id == card.id)
        transcript = "这是用于克隆的完整参考音频文字稿。"
        clone_doc = await clone_service.update_character(
            replace(card, voice_reference_transcript=transcript),
            expected_revision=clone_doc.revision,
        )
        cloned = await clone_service.generate_dialogue(
            dialogue_line_id=clone_line.id,
            expected_revision=clone_doc.revision,
        )
        clone_generation = cloned.generations[-1]
        assert clone_generation.operation is GenerationOperation.SYNTHESIZE
        assert clone_generation.input_asset_ids == (card.voice_reference_asset_id,)
        assert clone_generation.sample_text == transcript
        assert len(clone_provider.requests) == 1
        assert clone_provider.requests[0].param("performance_instruction") == clone_line.delivery
        assert clone_generation.recipe_params.get("sample_voice.clone") == {
            "performance_instruction": clone_line.delivery
        }
        assert clone_provider.requests[0].param("seed") == clone_generation.seed
        assert clone_generation.seed != next(
            item.seed
            for item in clone_doc.dialogue_plan.items
            if item.dialogue_line_id == clone_line.id
        )
        cloned = await clone_service._generation_observer.refresh_generation(clone_generation.id)
        clone_doc = await clone_service._generation_observer.refresh_generation(clone_generation.id)

        performance_instruction = "压低声音，带一点迟疑，语速稍慢，问句后停顿。"
        clone_doc = await clone_service.update_dialogue_recipe_params(
            dialogue_line_id=clone_line.id,
            recipe_params=RecipeParams.from_json(
                {"sample_voice.clone": {"performance_instruction": performance_instruction}}
            ),
            expected_revision=clone_doc.revision,
        )
        clone_doc = await clone_service.select_dialogue_audio(
            dialogue_line_id=clone_line.id,
            generation_id=clone_generation.id,
            expected_revision=clone_doc.revision,
        )
        stale_projection = serialize_snapshot(clone_doc, clone_service, "/project")
        stale_generation = next(
            item for item in stale_projection["generations"] if item["id"] == clone_generation.id
        )
        assert stale_generation["inputs_outdated"] is True
        assert stale_generation["allowed_actions"] == []
        overridden = await clone_service.generate_dialogue(
            dialogue_line_id=clone_line.id,
            expected_revision=clone_doc.revision,
        )
        assert (
            clone_provider.requests[-1].param("performance_instruction") == performance_instruction
        )
        assert overridden.generations[-1].recipe_params.get("sample_voice.clone") == {
            "performance_instruction": performance_instruction
        }
        assert overridden.generations[-1].seed != clone_generation.seed
        assert clone_provider.requests[-1].param("seed") == overridden.generations[-1].seed
        overridden_generation_id = overridden.generations[-1].id
        clone_provider.content = wav_bytes(duration_seconds=3)
        clone_provider.observations = [GenerationPhase.RUNNING, GenerationPhase.SUCCEEDED]
        await clone_service._generation_observer.refresh_generation(overridden_generation_id)
        clone_doc = await clone_service._generation_observer.refresh_generation(
            overridden_generation_id
        )
        clone_doc = await clone_service.select_dialogue_audio(
            dialogue_line_id=clone_line.id,
            generation_id=overridden_generation_id,
            expected_revision=clone_doc.revision,
        )
        projected = serialize_snapshot(clone_doc, clone_service, "/project")
        actions = {item["id"]: item["allowed_actions"] for item in projected["generations"]}
        assert actions[overridden_generation_id] == []
        assert actions[clone_generation.id] == ["select_dialogue_audio", "dismiss_history"]
        with pytest.raises(ValueError, match="已经成为参考素材"):
            await clone_service.dismiss_generation(
                overridden_generation_id,
                expected_revision=clone_doc.revision,
            )
        selected_asset_id = next(
            item.selected_audio_asset_id
            for item in clone_doc.dialogue_plan.items
            if item.dialogue_line_id == clone_line.id
        )
        card = next(
            item
            for item in clone_doc.reference_library.characters
            if item.id == clone_line.character_id
        )
        clone_doc = await clone_service.update_character(
            replace(card, voice_description=card.voice_description + "，更细腻"),
            expected_revision=clone_doc.revision,
        )
        assert (
            next(
                item.selected_audio_asset_id
                for item in clone_doc.dialogue_plan.items
                if item.dialogue_line_id == clone_line.id
            )
            == selected_asset_id
        )
        card = next(
            item
            for item in clone_doc.reference_library.characters
            if item.id == clone_line.character_id
        )
        clone_doc = await clone_service.update_character(
            replace(card, voice_reference_transcript=transcript + "补充。"),
            expected_revision=clone_doc.revision,
        )
        assert (
            next(
                item.selected_audio_asset_id
                for item in clone_doc.dialogue_plan.items
                if item.dialogue_line_id == clone_line.id
            )
            is None
        )
        assert design_provider.requests == []

    asyncio.run(run())


def test_dialogue_batch_stages_every_missing_line_and_does_not_regenerate_candidates(
    tmp_path,
):
    async def run():
        store_path, _old, document, _ = await _visual_project(str(tmp_path))
        provider = RecordingProvider(media_type="audio/wav", content=wav_bytes())
        started = threading.Event()
        release = threading.Event()
        submit_count = 0
        submit_lock = threading.Lock()
        original_submit = provider.submit_recipe

        def blocked_submit(request):
            nonlocal submit_count
            with submit_lock:
                submit_count += 1
                if submit_count == len(document.dialogue_plan.items):
                    started.set()
            assert release.wait(timeout=2)
            return original_submit(request)

        provider.submit_recipe = blocked_submit
        service = make_service(
            StructuredDirectorStore(store_path.path.parent, document.project_id),
            voice_provider=provider,
        )
        task = asyncio.create_task(
            service.generate_dialogue_batch(expected_revision=document.revision)
        )
        assert await asyncio.to_thread(started.wait, 2)
        staged = service.snapshot_required()
        assert len(
            [item for item in staged.generations if item.kind.value == "dialogue_audio"]
        ) == len(document.dialogue_plan.items)
        release.set()
        submitted = await task
        dialogue_generations = [
            item for item in submitted.generations if item.kind.value == "dialogue_audio"
        ]
        assert len(dialogue_generations) == len(document.dialogue_plan.items)
        assert len({item.seed for item in dialogue_generations}) == len(dialogue_generations)
        assert all(item.selected_audio_asset_id is None for item in submitted.dialogue_plan.items)

        provider.observations = [GenerationPhase.SUCCEEDED] * len(dialogue_generations)
        observed = threading.Event()
        release_observe = threading.Event()
        observe_count = 0
        observe_lock = threading.Lock()
        original_observe = provider.observe

        def blocked_observe(handle):
            nonlocal observe_count
            with observe_lock:
                observe_count += 1
                if observe_count == len(dialogue_generations):
                    observed.set()
            assert release_observe.wait(timeout=2)
            return original_observe(handle)

        provider.observe = blocked_observe
        refresh_task = asyncio.create_task(
            service._generation_observer.refresh_active_generations()
        )
        assert await asyncio.to_thread(observed.wait, 2)
        release_observe.set()
        await refresh_task
        completed = service.snapshot_required()
        request_count = len(provider.requests)
        unchanged = await service.generate_dialogue_batch(expected_revision=completed.revision)
        assert len(provider.requests) == request_count
        assert len(unchanged.generations) == len(completed.generations)

    asyncio.run(run())


@pytest.mark.parametrize("offsets", [(0.0, 0.0, 0.0), (2.0, 0.25, 1.0)])
def test_dialogue_timing_allows_overlap_and_arbitrary_order(tmp_path, offsets):
    from test_prompt_worksets import fixture

    from core.structured_director.dialogue_timing import actual_dialogue_timing

    async def run():
        store, service, document, _ = await fixture(tmp_path)
        segment = document.director_script.scenes[0].segments[0]
        starts = {
            line.id: start for line, start in zip(segment.dialogue_lines, offsets, strict=True)
        }
        duration = max(offsets) + 1.0
        document = await service.set_dialogue_timing(
            segment_id=segment.id,
            starts=starts,
            duration_seconds=duration,
            expected_revision=document.revision,
        )
        assert store.read() == document
        timed_segment = document.director_script.scenes[0].segments[0]
        timing = actual_dialogue_timing(document, timed_segment)
        assert timing["ready"] is True
        assert timing["minimum_duration_seconds"] == duration
        assert timing["lead_seconds"] == min(offsets)
        assert timing["tail_seconds"] == 0
        assert {
            line["dialogue_line_id"]: line["start_seconds"] for line in timing["lines"]
        } == starts
        # 已完成校准后仍可重新安排全部起点，包括重叠与倒序。
        shifted = {line_id: start + 0.5 for line_id, start in starts.items()}
        document = await service.set_dialogue_timing(
            segment_id=segment.id,
            starts=shifted,
            duration_seconds=duration + 0.5,
            expected_revision=document.revision,
        )
        assert {
            item.dialogue_line_id: item.start_seconds
            for item in store.read().dialogue_plan.items
            if item.dialogue_line_id in shifted
        } == shifted

    asyncio.run(run())


@pytest.mark.parametrize("offsets", [(0, 1.25, 2.5), (2.01, 0, 1)])
def test_dialogue_timing_rejects_any_audio_outside_video(tmp_path, offsets):
    from test_prompt_worksets import fixture

    async def run():
        store, service, document, _ = await fixture(tmp_path)
        segment = document.director_script.scenes[0].segments[0]
        line_ids = [line.id for line in segment.dialogue_lines]
        before = store.path.read_bytes()
        with pytest.raises(ValueError, match="不能短于对白最晚结束时间"):
            await service.set_dialogue_timing(
                segment_id=segment.id,
                starts=dict(zip(line_ids, offsets, strict=True)),
                duration_seconds=3.0,
                expected_revision=document.revision,
            )
        assert store.path.read_bytes() == before

        # 模型重读也检查所有音频，不能只检查剧本中的最后一句。
        with pytest.raises(ValueError, match="Segment 时长不能短于对白真实音频结束时间"):
            replace(
                document,
                dialogue_plan=replace(
                    document.dialogue_plan,
                    items=tuple(
                        replace(item, start_seconds=offsets[line_ids.index(item.dialogue_line_id)])
                        if item.dialogue_line_id in line_ids
                        else item
                        for item in document.dialogue_plan.items
                    ),
                ),
                director_script=replace(
                    document.director_script,
                    scenes=(
                        replace(
                            document.director_script.scenes[0],
                            segments=(
                                replace(segment, duration_estimate_seconds=3.0),
                                *document.director_script.scenes[0].segments[1:],
                            ),
                        ),
                        *document.director_script.scenes[1:],
                    ),
                ),
            )

    asyncio.run(run())


@pytest.mark.parametrize("invalid_start", [-0.1, float("nan"), float("inf"), True, None])
def test_dialogue_timing_rejects_negative_and_nonfinite_or_nonnumeric_starts(
    tmp_path, invalid_start
):
    from test_prompt_worksets import fixture

    async def run():
        store, service, document, _ = await fixture(tmp_path)
        segment = document.director_script.scenes[0].segments[0]
        starts = {line.id: 0.0 for line in segment.dialogue_lines}
        starts[segment.dialogue_lines[0].id] = invalid_start
        before = store.path.read_bytes()
        with pytest.raises(ValueError, match="对白发声起点必须是非负有限数值"):
            await service.set_dialogue_timing(
                segment_id=segment.id,
                starts=starts,
                duration_seconds=15,
                expected_revision=document.revision,
            )
        assert store.path.read_bytes() == before

    asyncio.run(run())


def test_duration_edits_and_auto_calibration_preserve_manual_dialogue_timing(tmp_path):
    from test_prompt_worksets import fixture

    async def run():
        store, service, document, _ = await fixture(tmp_path)
        scene = document.director_script.scenes[0]
        segment = scene.segments[0]
        starts = {
            line.id: start for line, start in zip(segment.dialogue_lines, (10, 0, 5), strict=True)
        }
        document = await service.set_dialogue_timing(
            segment_id=segment.id,
            starts=starts,
            duration_seconds=15,
            expected_revision=document.revision,
        )
        before = store.path.read_bytes()
        unchanged = await service.auto_calibrate_dialogue_timings(
            expected_revision=document.revision
        )
        assert unchanged == document
        assert store.path.read_bytes() == before

        async def set_duration(duration):
            return (
                await service.execute_director_command(
                    DirectorCommand(
                        "script.apply_operations",
                        store.read().revision,
                        f"duration-{duration}",
                        {
                            "scope": {"scene_ids": [scene.id]},
                            "operations": [
                                {
                                    "op": "update_segment_fields",
                                    "segment_id": segment.id,
                                    "fields": {"duration_estimate_seconds": duration},
                                }
                            ],
                        },
                    )
                )
            ).document

        for duration in (16, 11):
            document = await set_duration(duration)
            assert (
                document.director_script.scenes[0].segments[0].duration_estimate_seconds == duration
            )
            assert {
                item.dialogue_line_id: item.start_seconds
                for item in document.dialogue_plan.items
                if item.dialogue_line_id in starts
            } == starts
        before = store.path.read_bytes()
        with pytest.raises(ValueError, match="Segment 时长不能短于对白真实音频结束时间"):
            await set_duration(10.9)
        assert store.path.read_bytes() == before

    asyncio.run(run())


@pytest.mark.parametrize("initial_duration", [4.0, 15.0])
def test_auto_calibrate_all_ready_dialogue_segments_uses_selected_wav_durations(
    tmp_path, initial_duration
):
    from test_prompt_worksets import fixture

    async def run():
        _store, service, document, _ = await fixture(tmp_path)
        segment = document.director_script.scenes[0].segments[0]
        document = await service.set_dialogue_timing(
            segment_id=segment.id,
            starts={
                item.dialogue_line_id: item.start_seconds
                for item in document.dialogue_plan.items
                if item.dialogue_line_id in {line.id for line in segment.dialogue_lines}
            },
            duration_seconds=initial_duration,
            expected_revision=document.revision,
        )
        first_line_id = segment.dialogue_lines[0].id
        first_item = next(
            item for item in document.dialogue_plan.items if item.dialogue_line_id == first_line_id
        )
        generation = next(
            item
            for item in document.generations
            if item.output_asset_id == first_item.selected_audio_asset_id
        )
        selected_assets = {
            item.dialogue_line_id: item.selected_audio_asset_id
            for item in document.dialogue_plan.items
        }
        video_inputs = document.video_plan.segments[0].recipe_inputs
        document = await service.select_dialogue_audio(
            dialogue_line_id=first_line_id,
            generation_id=generation.id,
            expected_revision=document.revision,
        )
        assert document.video_plan.segments[0].recipe_inputs == video_inputs
        assert all(
            item.start_seconds is None
            for item in document.dialogue_plan.items
            if item.dialogue_line_id in {line.id for line in segment.dialogue_lines}
        )

        calibrated = await service.auto_calibrate_dialogue_timings(
            expected_revision=document.revision
        )
        assets = {item.id: item for item in calibrated.assets}
        plan = {item.dialogue_line_id: item for item in calibrated.dialogue_plan.items}
        cursor = 0.5
        for line in segment.dialogue_lines:
            assert plan[line.id].start_seconds == cursor
            cursor += assets[plan[line.id].selected_audio_asset_id].duration_seconds + 0.25
        calibrated_segment = calibrated.director_script.scenes[0].segments[0]
        # 三句各 1 秒，首尾各 0.5 秒，两次句间停顿各 0.25 秒。
        assert calibrated_segment.duration_estimate_seconds == 4.5
        assert {
            item.dialogue_line_id: item.selected_audio_asset_id
            for item in calibrated.dialogue_plan.items
        } == selected_assets

        unchanged = await service.auto_calibrate_dialogue_timings(
            expected_revision=calibrated.revision
        )
        assert unchanged.revision == calibrated.revision

    asyncio.run(run())


def test_auto_calibration_fills_missing_segment_and_preserves_other_manual_timing(tmp_path):
    from test_prompt_worksets import fixture

    async def run():
        store, service, document, _ = await fixture(tmp_path)
        scene = document.director_script.scenes[0]
        first, second, *rest = scene.segments
        first_lines = first.dialogue_lines[:2]
        moved_line = first.dialogue_lines[2]
        document = await service.save_script(
            (
                replace(
                    scene,
                    segments=(
                        replace(first, dialogue_lines=first_lines),
                        replace(second, dialogue_lines=(moved_line,), duration_estimate_seconds=15),
                        *rest,
                    ),
                ),
                *document.director_script.scenes[1:],
            ),
            expected_revision=document.revision,
        )
        manual_starts = {first_lines[0].id: 10.0, first_lines[1].id: 9.5}
        document = await service.set_dialogue_timing(
            segment_id=first.id,
            starts=manual_starts,
            duration_seconds=15,
            expected_revision=document.revision,
        )
        document = await service.auto_calibrate_dialogue_timings(
            expected_revision=document.revision
        )
        plan = {item.dialogue_line_id: item for item in store.read().dialogue_plan.items}
        assert {line.id: plan[line.id].start_seconds for line in first_lines} == manual_starts
        assert plan[moved_line.id].start_seconds == 0.5
        assert [
            seg.duration_estimate_seconds for seg in document.director_script.scenes[0].segments[:2]
        ] == [15, 2]

    asyncio.run(run())


def test_splitting_one_dialogue_preserves_other_selected_tts(tmp_path):
    from test_prompt_worksets import fixture

    async def run():
        store, _service, document, _ = await fixture(tmp_path)
        scene = document.director_script.scenes[0]
        segment = scene.segments[0]
        original = segment.dialogue_lines
        assert len(original) == 3
        assert document.dialogue_plan is not None
        selected_before = {
            item.dialogue_line_id: item.selected_audio_asset_id
            for item in document.dialogue_plan.items
        }
        assert all(selected_before[line.id] is not None for line in original)

        def payload(line, *, text=None):
            return {
                "character_id": line.character_id,
                "speaker_label": line.speaker_label,
                "voice_description": line.voice_description,
                "text": line.text if text is None else text,
                "delivery": line.delivery,
            }

        updated = (
            DirectorCommandRegistry(store)
            .execute(
                DirectorCommand(
                    "script.apply_operations",
                    document.revision,
                    "split-one-dialogue-line",
                    {
                        "scope": {"scene_ids": [scene.id]},
                        "operations": [
                            {
                                "op": "update_segment_fields",
                                "segment_id": segment.id,
                                "fields": {
                                    "dialogue_lines": [
                                        # 拆长对白时第一条沿用原 id，原句不会被当作删除。
                                        {
                                            **payload(original[0], text="先听。"),
                                            "id": original[0].id,
                                        },
                                        payload(original[0], text="我说。"),
                                        payload(original[1]),
                                        payload(original[2]),
                                    ]
                                },
                            }
                        ],
                    },
                )
            )
            .document
        )

        changed = updated.director_script.scenes[0].segments[0].dialogue_lines
        assert len(changed) == 4
        assert changed[2:] == original[1:]
        assert changed[0].id == original[0].id
        assert changed[0].text == "先听。"
        assert changed[1].id not in selected_before
        assert updated.dialogue_plan is not None
        selected_after = {
            item.dialogue_line_id: item.selected_audio_asset_id
            for item in updated.dialogue_plan.items
        }
        assert selected_after[changed[0].id] is None
        assert selected_after[changed[1].id] is None
        assert selected_after[original[1].id] == selected_before[original[1].id]
        assert selected_after[original[2].id] == selected_before[original[2].id]

    asyncio.run(run())


def test_splitting_segment_preserves_unchanged_dialogue_tts_across_both_halves(tmp_path):
    from test_prompt_worksets import fixture

    async def run():
        store, _service, document, _ = await fixture(tmp_path)
        scene = document.director_script.scenes[0]
        segment = scene.segments[0]
        original = segment.dialogue_lines
        assert document.dialogue_plan is not None
        selected_before = {
            item.dialogue_line_id: item.selected_audio_asset_id
            for item in document.dialogue_plan.items
        }

        def payload(line, *, text=None):
            return {
                "character_id": line.character_id,
                "speaker_label": line.speaker_label,
                "voice_description": line.voice_description,
                "text": line.text if text is None else text,
                "delivery": line.delivery,
            }

        def half(action, dialogue_lines, boundary):
            return {
                "shot_ids": list(segment.shot_ids),
                "duration_estimate_seconds": segment.duration_estimate_seconds / 2,
                "action": action,
                "dialogue_lines": dialogue_lines,
                "boundary_from_previous": boundary,
            }

        updated = (
            DirectorCommandRegistry(store)
            .execute(
                DirectorCommand(
                    "script.apply_operations",
                    document.revision,
                    "split-segment-and-one-dialogue-line",
                    {
                        "scope": {"scene_ids": [scene.id]},
                        "operations": [
                            {
                                "op": "split_segment",
                                "segment_id": segment.id,
                                "preserve_id": "first",
                                "first": half(
                                    "先说前半句。",
                                    [
                                        {
                                            **payload(original[0], text="先听。"),
                                            "id": original[0].id,
                                        },
                                        payload(original[1]),
                                    ],
                                    None,
                                ),
                                "second": half(
                                    "再说后半句。",
                                    [
                                        payload(original[0], text="我说。"),
                                        payload(original[2]),
                                    ],
                                    {
                                        "reason": "continuity_anchor",
                                        "continuity_instruction": "承接同一镜头与表演状态。",
                                    },
                                ),
                            }
                        ],
                    },
                )
            )
            .document
        )

        first, second = updated.director_script.scenes[0].segments[:2]
        assert first.dialogue_lines[1] == original[1]
        assert second.dialogue_lines[1] == original[2]
        assert updated.dialogue_plan is not None
        selected_after = {
            item.dialogue_line_id: item.selected_audio_asset_id
            for item in updated.dialogue_plan.items
        }
        assert selected_after[first.dialogue_lines[0].id] is None
        assert selected_after[second.dialogue_lines[0].id] is None
        assert selected_after[original[1].id] == selected_before[original[1].id]
        assert selected_after[original[2].id] == selected_before[original[2].id]

    asyncio.run(run())


def test_read_story_dialogue_round_trip_preserves_selected_tts_when_splitting(tmp_path):
    """Agent 从 read_story 读取的完整对白可原样回填 split_segment，不丢身份或选音。"""
    from test_prompt_worksets import fixture

    async def run():
        store, _service, document, _ = await fixture(tmp_path)
        scene = document.director_script.scenes[0]
        segment = scene.segments[0]
        assert document.dialogue_plan is not None
        selected_before = {
            item.dialogue_line_id: item.selected_audio_asset_id
            for item in document.dialogue_plan.items
        }
        assert all(selected_before[line.id] is not None for line in segment.dialogue_lines)

        projection = build_semantic_projection(
            document,
            {
                "level": "segment",
                "scope": {"scene_ids": [scene.id]},
                "ids": [segment.id],
                "extensions": ["text"],
            },
        )
        dialogue_lines = projection["items"][0]["dialogue_lines"]
        assert [line["id"] for line in dialogue_lines] == [
            line.id for line in segment.dialogue_lines
        ]

        def half(action, lines, boundary):
            return {
                "shot_ids": list(segment.shot_ids),
                "duration_estimate_seconds": segment.duration_estimate_seconds / 2,
                "action": action,
                "dialogue_lines": lines,
                "boundary_from_previous": boundary,
            }

        split_at = max(1, len(dialogue_lines) // 2)
        updated = (
            DirectorCommandRegistry(store)
            .execute(
                DirectorCommand(
                    "script.apply_operations",
                    document.revision,
                    "split-segment-from-read-story",
                    {
                        "scope": {"scene_ids": [scene.id]},
                        "operations": [
                            {
                                "op": "split_segment",
                                "segment_id": segment.id,
                                "preserve_id": "first",
                                "first": half(
                                    "前半段。",
                                    dialogue_lines[:split_at],
                                    None,
                                ),
                                "second": half(
                                    "后半段。",
                                    dialogue_lines[split_at:],
                                    {
                                        "reason": "continuity_anchor",
                                        "continuity_instruction": "承接同一镜头与表演状态。",
                                    },
                                ),
                            }
                        ],
                    },
                )
            )
            .document
        )

        split_lines = [
            line
            for item in updated.director_script.scenes[0].segments[:2]
            for line in item.dialogue_lines
        ]
        assert split_lines == list(segment.dialogue_lines)
        assert updated.dialogue_plan is not None
        selected_after = {
            item.dialogue_line_id: item.selected_audio_asset_id
            for item in updated.dialogue_plan.items
        }
        assert {line.id: selected_after[line.id] for line in split_lines} == {
            line.id: selected_before[line.id] for line in segment.dialogue_lines
        }

    asyncio.run(run())


def test_cancelled_http_request_still_finishes_durable_dialogue_submission(tmp_path):
    async def scenario(directory, *, should_fail: bool):
        directory.mkdir()
        store_path, _old, document, _ = await _visual_project(str(directory))
        started = threading.Event()
        release = threading.Event()
        provider = RecordingProvider(media_type="audio/wav", content=wav_bytes())
        original_submit = provider.submit_recipe

        def blocked_submit(request):
            started.set()
            assert release.wait(timeout=2)
            if should_fail:
                raise RuntimeError("模拟 Provider 拒绝提交")
            return original_submit(request)

        provider.submit_recipe = blocked_submit
        store = StructuredDirectorStore(store_path.path.parent, document.project_id)
        service = make_service(store, voice_provider=provider)
        line = document.director_script.scenes[0].segments[0].dialogue_lines[0]
        task = asyncio.create_task(
            service.generate_dialogue(
                dialogue_line_id=line.id,
                expected_revision=document.revision,
            )
        )
        assert await asyncio.to_thread(started.wait, 2)
        task.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task

        generation = store.read().generations[-1]
        assert generation.phase.value == ("submission_uncertain" if should_fail else "queued")
        assert generation.external_id == (None if should_fail else "external-1")

    async def run():
        await scenario(tmp_path / "accepted", should_fail=False)
        await scenario(tmp_path / "failed", should_fail=True)

    asyncio.run(run())


@pytest.mark.parametrize("reuse_recording", [False, True])
def test_split_segment_unbinds_wav_of_dialogue_moved_to_new_half(tmp_path, reuse_recording):
    """迁出的对白保留所选 WAV，原段解绑对应参考。"""
    from test_prompt_worksets import fixture

    from core.structured_director.video_inputs import dialogue_audio_bindings

    async def run():
        store, _service, document, _ = await fixture(tmp_path)
        scene = document.director_script.scenes[0]
        segment = scene.segments[0]
        original = segment.dialogue_lines
        if reuse_recording:
            document = await _service.import_media_asset(
                media_type="audio/wav",
                content=wav_bytes(duration_seconds=1.25) + b"recording",
                expected_revision=document.revision,
            )
            document = await _service.select_dialogue_audio(
                dialogue_line_id=original[2].id,
                asset_id=document.assets[-1].id,
                expected_revision=document.revision,
            )
        document = _bind_dialogue_audio(_service, document)
        dialogue_assets = [item.asset_id for item in dialogue_audio_bindings(document, segment.id)]
        before = document.video_plan.segments[0].recipe_inputs.to_json()["bindings"]
        bound = [item["asset_id"] for item in before["reference_audios"]]
        assert set(dialogue_assets) <= set(bound)
        moved_asset = dialogue_assets[2]

        def payload(line):
            return {
                "character_id": line.character_id,
                "speaker_label": line.speaker_label,
                "voice_description": line.voice_description,
                "text": line.text,
                "delivery": line.delivery,
            }

        def half(action, lines, boundary):
            return {
                "shot_ids": list(segment.shot_ids),
                "duration_estimate_seconds": segment.duration_estimate_seconds / 2,
                "action": action,
                "dialogue_lines": [payload(line) for line in lines],
                "boundary_from_previous": boundary,
            }

        updated = (
            DirectorCommandRegistry(store)
            .execute(
                DirectorCommand(
                    "script.apply_operations",
                    document.revision,
                    "split-segment-unbinds-moved-dialogue",
                    {
                        "scope": {"scene_ids": [scene.id]},
                        "operations": [
                            {
                                "op": "split_segment",
                                "segment_id": segment.id,
                                "preserve_id": "first",
                                "first": half("前半。", original[:2], None),
                                "second": half(
                                    "后半。",
                                    original[2:],
                                    {
                                        "reason": "continuity_anchor",
                                        "continuity_instruction": "承接同一镜头。",
                                    },
                                ),
                            }
                        ],
                    },
                )
            )
            .document
        )

        video = next(item for item in updated.video_plan.segments if item.segment_id == segment.id)
        moved = next(
            item for item in updated.dialogue_plan.items if item.dialogue_line_id == original[2].id
        )
        assert moved.selected_audio_asset_id == moved_asset
        after = video.recipe_inputs.to_json()["bindings"]
        assert [item["asset_id"] for item in after["reference_audios"]] == [
            asset_id for asset_id in bound if asset_id != moved_asset
        ]
        assert {k: v for k, v in after.items() if k != "reference_audios"} == {
            k: v for k, v in before.items() if k != "reference_audios"
        }

    asyncio.run(run())


def _bind_dialogue_audio(service, document):
    video = document.video_plan.segments[0]
    return service._command_registry.execute(
        DirectorCommand(
            "video.update_recipe_inputs",
            document.revision,
            "bind-dialogue-before-split",
            {
                "scope": {"scene_ids": [document.director_script.scenes[0].id]},
                "segment_id": video.segment_id,
                "prompt_text": "拆分前。",
                "bindings": {},
                "params": {},
                "attach_dialogue_audio": True,
            },
        )
    ).document


def test_voice_design_dialogue_prompt_appends_delivery_only_when_present():
    from core.structured_director.media_submission.dialogue import _voice_design_dialogue_prompt

    description = "三十岁男声，中低音区。语速平稳均匀，语调平淡，无明显情绪起伏。"
    assert _voice_design_dialogue_prompt(description, "  ") == description
    prompt = _voice_design_dialogue_prompt(description, " 嘶哑破音，拖长尾音呐喊。 ")
    assert prompt.startswith(description + "\n\n")
    assert prompt.endswith("：嘶哑破音，拖长尾音呐喊。")
    assert "覆盖上文关于语速、语调与情绪的描述" in prompt
