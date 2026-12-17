"""对白 WAV 的选择与真实时序校准；纯函数，不执行 Provider 或文件 I/O。"""

from __future__ import annotations

from dataclasses import replace
from math import isfinite

from core.model_providers.recipe import RecipeInputs, RecipeParams, SlotBinding

from ..candidate_eligibility import generation_is_reviewable
from ..models import ReferenceGenerationKind, StructuredDirectorDocument
from ..script_mutations import _invalidate_production_after_script_revision
from ..video_inputs import dialogue_audio_description


def select_dialogue_audio(
    document: StructuredDirectorDocument,
    *,
    dialogue_line_id: str,
    generation_id: str | None = None,
    asset_id: str | None = None,
    reset_timing_on_reselect: bool = False,
) -> StructuredDirectorDocument:
    """选择本句候选或复用项目 WAV；实际换选时清除该 Segment 的旧时序。"""
    parent = (
        next(
            (
                item
                for item in document.dialogue_plan.items
                if any(t.target_id == dialogue_line_id for t in item.tracks)
            ),
            None,
        )
        if document.dialogue_plan
        else None
    )
    plan, _scene, segment = _require_dialogue_line(
        document, parent.dialogue_line_id if parent else dialogue_line_id
    )
    if (generation_id is None) == (asset_id is None):
        raise ValueError("对白选择必须且只能给出 generation_id 或 asset_id。")
    if generation_id is not None:
        generation = next((item for item in document.generations if item.id == generation_id), None)
        if (
            generation is None
            or generation.kind is not ReferenceGenerationKind.DIALOGUE_AUDIO
            or generation.target_id != dialogue_line_id
            or not generation_is_reviewable(document, generation)
        ):
            raise ValueError("对白候选不存在、尚未完成、已隐藏，或不是该句的 WAV。")
        asset_id = generation.output_asset_id
    assets = {asset.id: asset for asset in document.assets}
    asset = assets.get(asset_id)
    if (
        asset is None
        or asset.media_type != "audio/wav"
        or asset.duration_seconds is None
        or asset.duration_seconds <= 0
    ):
        raise ValueError("对白必须选择本项目中带真实时长的 WAV Asset。")
    if parent:
        tracks = tuple(
            replace(t, selected_audio_asset_id=asset.id) if t.target_id == dialogue_line_id else t
            for t in parent.tracks
        )
        if tracks == parent.tracks:
            return document
        return _update_tracks(document, parent, tracks, current=False)
    current = next(item for item in plan.items if item.dialogue_line_id == dialogue_line_id)
    if current.tracks:
        raise ValueError("请按参与者选择人声，再合成齐声对白。")
    if current.selected_audio_asset_id == asset.id and not reset_timing_on_reselect:
        return document
    return _change_dialogue_selection(
        document, plan, segment, current, assets.get(current.selected_audio_asset_id), asset
    )


def _update_tracks(document, parent, tracks, *, current):
    updated = replace(parent, tracks=tracks, mix_current=current)
    plan = document.dialogue_plan
    return replace(
        document,
        revision=document.revision + 1,
        dialogue_plan=replace(plan, items=tuple(updated if i == parent else i for i in plan.items)),
    )


def prepare_mix(document, line_id, starts):
    plan, _, segment = _require_dialogue_line(document, line_id)
    item = next(i for i in plan.items if i.dialogue_line_id == line_id)
    if (
        not item.tracks
        or len(starts) != len(item.tracks)
        or set(starts) != {t.target_id for t in item.tracks}
    ):
        raise ValueError("组内起点必须且只能覆盖这句齐声的所有声部。")
    if not all(t.selected_audio_asset_id for t in item.tracks):
        raise ValueError("每位参与者必须先选定一条 WAV。")
    tracks = tuple(replace(t, offset_seconds=starts[t.target_id]) for t in item.tracks)
    return segment, item, tracks


def adopt_mix(document, segment, item, tracks, asset):
    if item.selected_audio_asset_id == asset.id:
        if item.tracks == tracks and item.mix_current:
            return document
        return _update_tracks(document, item, tracks, current=True)
    previous = next((a for a in document.assets if a.id == item.selected_audio_asset_id), None)
    return _change_dialogue_selection(
        document, document.dialogue_plan, segment, item, previous, asset, mixed_tracks=tracks
    )


def clear_dialogue_audio_selection(
    document: StructuredDirectorDocument, *, dialogue_line_id: str
) -> StructuredDirectorDocument:
    """人类取消该句已选 WAV：与换选同样清除该 Segment 的时序并失效其视频；无选择时不变。"""
    plan, _scene, segment = _require_dialogue_line(document, dialogue_line_id)
    current = next(item for item in plan.items if item.dialogue_line_id == dialogue_line_id)
    if current.selected_audio_asset_id is None:
        return document
    previous_asset = next(
        asset for asset in document.assets if asset.id == current.selected_audio_asset_id
    )
    return _change_dialogue_selection(document, plan, segment, current, previous_asset, None)


def _change_dialogue_selection(
    document, plan, segment, current, previous_asset, asset, *, mixed_tracks=None
):
    dialogue_line_id = current.dialogue_line_id
    selected_asset_id = None if asset is None else asset.id
    segment_line_ids = {line.id for line in segment.dialogue_lines}
    items = tuple(
        replace(
            item,
            selected_audio_asset_id=(
                selected_asset_id
                if item.dialogue_line_id == dialogue_line_id
                else item.selected_audio_asset_id
            ),
            start_seconds=None,
            tracks=mixed_tracks if item == current and mixed_tracks else item.tracks,
            mix_current=bool(mixed_tracks) if item == current else item.mix_current,
        )
        if item.dialogue_line_id in segment_line_ids
        else item
        for item in plan.items
    )
    updated = _invalidate_segment_video(
        replace(document, revision=document.revision + 1, dialogue_plan=replace(plan, items=items)),
        segment.id,
    )
    line = next(line for line in segment.dialogue_lines if line.id == dialogue_line_id)
    return _refresh_explicit_dialogue_references(updated, segment, line, previous_asset, asset)


def _refresh_explicit_dialogue_references(document, segment, line, previous_asset, asset):
    """刷新本句已加入的视频参考，同时保留其它对白仍在使用的音频。"""
    if document.video_plan is None:
        return document
    other_line_ids = {other.id for other in segment.dialogue_lines} - {line.id}
    shared_ids = {
        item.selected_audio_asset_id
        for item in document.dialogue_plan.items
        if item.dialogue_line_id in other_line_ids
    }
    history_ids = set()
    if asset is not None:
        history_ids = (
            {
                generation.output_asset_id
                for generation in document.generations
                if generation.kind is ReferenceGenerationKind.DIALOGUE_AUDIO
                and generation.target_id == line.id
            }
            - shared_ids
            - {None, asset.id}
        )
    previous_binding = (
        SlotBinding(previous_asset.id, dialogue_audio_description(document, line, previous_asset))
        if previous_asset is not None
        and previous_asset.id not in shared_ids
        and (asset is None or previous_asset.id != asset.id)
        else None
    )
    replacement = (
        None
        if asset is None
        else SlotBinding(asset.id, dialogue_audio_description(document, line, asset))
    )
    videos = []
    for video in document.video_plan.segments:
        if video.segment_id == segment.id:
            book = video.recipes
            for recipe_id, inputs in video.recipes.entries:
                bindings = []
                for key, entries in inputs.bindings:
                    used_ids = {entry.asset_id for entry in entries}
                    refreshed = []
                    for entry in entries:
                        if entry.asset_id in history_ids or entry == previous_binding:
                            if replacement is not None and replacement.asset_id not in used_ids:
                                refreshed.append(replacement)
                                used_ids.add(replacement.asset_id)
                        else:
                            refreshed.append(entry)
                    bindings.append((key, tuple(refreshed)))
                book = book.with_entry(recipe_id, RecipeInputs(tuple(bindings), inputs.params))
            video = replace(video, recipes=book)
        videos.append(video)
    return replace(document, video_plan=replace(document.video_plan, segments=tuple(videos)))


def update_dialogue_recipe_params(
    document: StructuredDirectorDocument,
    *,
    dialogue_line_id: str,
    recipe_params: RecipeParams,
) -> StructuredDirectorDocument:
    """保存逐句克隆表演参数，并清除依赖旧参数的选择、时序与视频。"""
    plan, _scene, segment = _require_dialogue_line(document, dialogue_line_id)
    current = next(item for item in plan.items if item.dialogue_line_id == dialogue_line_id)
    if current.recipe_params == recipe_params:
        return document
    line = next(line for line in segment.dialogue_lines if line.id == dialogue_line_id)
    card = (
        None
        if line.character_id is None
        else next(
            item for item in document.reference_library.characters if item.id == line.character_id
        )
    )
    if (card is None or card.voice_reference_asset_id is None) and recipe_params.entries:
        raise ValueError("Voice Design 对白不能保存语音克隆表演参数。")
    segment_line_ids = {line.id for line in segment.dialogue_lines}
    updated_plan = replace(
        plan,
        items=tuple(
            replace(
                item,
                recipe_params=(
                    recipe_params
                    if item.dialogue_line_id == dialogue_line_id
                    else item.recipe_params
                ),
                selected_audio_asset_id=(
                    None
                    if item.dialogue_line_id == dialogue_line_id
                    else item.selected_audio_asset_id
                ),
                start_seconds=None,
            )
            if item.dialogue_line_id in segment_line_ids
            else item
            for item in plan.items
        ),
    )
    return _invalidate_segment_video(
        replace(
            document,
            revision=document.revision + 1,
            dialogue_plan=updated_plan,
        ),
        segment.id,
    )


def set_dialogue_timing(
    document: StructuredDirectorDocument,
    *,
    segment_id: str,
    starts: dict[str, float],
    duration_seconds: float,
) -> StructuredDirectorDocument:
    """按真实 WAV 时长保存发声起点，并把 Segment 视频时长校准到不短于对白。"""
    if (
        isinstance(duration_seconds, bool)
        or not isinstance(duration_seconds, int | float)
        or not isfinite(duration_seconds)
        or duration_seconds < 0.2
    ):
        raise ValueError("Segment 时长必须是不短于 0.2 秒的有限数值。")
    plan, scene, segment = _require_dialogue_segment(document, segment_id)
    line_ids = tuple(line.id for line in segment.dialogue_lines)
    if set(starts) != set(line_ids):
        raise ValueError("对白时序必须且只能覆盖该 Segment 的全部 DialogueLine。")
    plan_by_id = {item.dialogue_line_id: item for item in plan.items}
    asset_by_id = {item.id: item for item in document.assets}
    maximum_end = 0.0
    normalized: dict[str, float] = {}
    for line_id in line_ids:
        assert line_id is not None
        item = plan_by_id[line_id]
        if item.selected_audio_asset_id is None:
            raise ValueError("请先为该 Segment 的每句对白选择 WAV 音频。")
        asset = asset_by_id[item.selected_audio_asset_id]
        start = starts[line_id]
        if (
            isinstance(start, bool)
            or not isinstance(start, int | float)
            or not isfinite(start)
            or start < 0
        ):
            raise ValueError("对白发声起点必须是非负有限数值。")
        start = float(start)
        maximum_end = max(maximum_end, start + (asset.duration_seconds or 0.0))
        normalized[line_id] = start
    if duration_seconds + 1e-6 < maximum_end:
        raise ValueError(f"Segment 时长不能短于对白最晚结束时间 {maximum_end:.3f} 秒。")
    timed_plan = replace(
        plan,
        items=tuple(
            replace(item, start_seconds=normalized[item.dialogue_line_id])
            if item.dialogue_line_id in normalized
            else item
            for item in plan.items
        ),
    )
    scenes = tuple(
        replace(
            candidate,
            segments=tuple(
                replace(value, duration_estimate_seconds=float(duration_seconds))
                if value.id == segment_id
                else value
                for value in candidate.segments
            ),
        )
        if candidate.id == scene.id
        else candidate
        for candidate in document.director_script.scenes
    )
    return _invalidate_production_after_script_revision(
        document,
        scenes,
        dialogue_plan_override=timed_plan,
    )


def auto_calibrate_dialogue_timings(
    document: StructuredDirectorDocument,
) -> StructuredDirectorDocument:
    """仅为已选齐 WAV 且尚未设置时序的 Segment 按实际音频重算起点和时长。"""
    plan = document.dialogue_plan
    script = document.director_script
    if not document.is_reviewing or script is None or plan is None:
        raise ValueError("当前不能校准对白时序。")
    plan_by_id = {item.dialogue_line_id: item for item in plan.items}
    asset_by_id = {item.id: item for item in document.assets}
    starts_by_line: dict[str, float] = {}
    durations_by_segment: dict[str, float] = {}
    has_selected_segment = False
    for scene in script.scenes:
        for segment in scene.segments:
            if not segment.dialogue_lines:
                continue
            durations: list[float] = []
            for line in segment.dialogue_lines:
                item = plan_by_id.get(line.id or "")
                asset = (
                    None
                    if item is None or item.selected_audio_asset_id is None
                    else asset_by_id.get(item.selected_audio_asset_id)
                )
                if asset is None or asset.duration_seconds is None:
                    break
                durations.append(asset.duration_seconds)
            if len(durations) != len(segment.dialogue_lines):
                continue
            has_selected_segment = True
            if all(
                plan_by_id[line.id].start_seconds is not None for line in segment.dialogue_lines
            ):
                continue
            cursor = 0.5
            for line, duration in zip(segment.dialogue_lines, durations, strict=True):
                assert line.id is not None
                starts_by_line[line.id] = cursor
                cursor += duration + 0.25
            durations_by_segment[segment.id] = cursor + 0.25
    if not durations_by_segment:
        if has_selected_segment:
            return document
        raise ValueError("当前没有已选齐全部对白音频的 Segment。")
    timed_plan = replace(
        plan,
        items=tuple(
            replace(item, start_seconds=starts_by_line[item.dialogue_line_id])
            if item.dialogue_line_id in starts_by_line
            else item
            for item in plan.items
        ),
    )
    scenes = tuple(
        replace(
            scene,
            segments=tuple(
                replace(
                    segment,
                    duration_estimate_seconds=durations_by_segment[segment.id],
                )
                if segment.id in durations_by_segment
                else segment
                for segment in scene.segments
            ),
        )
        for scene in script.scenes
    )
    return _invalidate_production_after_script_revision(
        document,
        scenes,
        dialogue_plan_override=timed_plan,
    )


def _require_dialogue_line(document, dialogue_line_id):
    plan = document.dialogue_plan
    script = document.director_script
    if not document.is_reviewing or script is None or plan is None:
        raise ValueError("当前不能编辑对白音频。")
    for scene in script.scenes:
        for segment in scene.segments:
            if any(line.id == dialogue_line_id for line in segment.dialogue_lines):
                return plan, scene, segment
    raise ValueError("DialogueLine 不存在。")


def _require_dialogue_segment(document, segment_id):
    plan = document.dialogue_plan
    script = document.director_script
    if not document.is_reviewing or script is None or plan is None:
        raise ValueError("当前不能校准对白时序。")
    for scene in script.scenes:
        for segment in scene.segments:
            if segment.id == segment_id and segment.dialogue_lines:
                return plan, scene, segment
    raise ValueError("含对白的 Segment 不存在。")


def _invalidate_segment_video(
    document: StructuredDirectorDocument, segment_id: str
) -> StructuredDirectorDocument:
    plan = document.video_plan
    if plan is None:
        return replace(document, final_assembly=None)
    return replace(
        document,
        video_plan=replace(
            plan,
            segments=tuple(
                replace(item, selected_asset_id=None, upscaled_asset_id=None)
                if item.segment_id == segment_id
                else item
                for item in plan.segments
            ),
        ),
        final_assembly=None,
    )
