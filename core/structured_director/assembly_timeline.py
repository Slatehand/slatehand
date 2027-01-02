from __future__ import annotations

from dataclasses import dataclass

from core.model_providers.contracts import SubtitleCue

from .models import (
    FinalAssemblyClip,
    FinalAssemblyPlan,
    FinalNarrationPlacement,
    FinalTransition,
    NarrationLanguage,
    ReferenceGenerationKind,
    ReferenceGenerationPhase,
    SceneAssemblyClip,
    SceneAssemblyPlan,
    StructuredDirectorDocument,
)
from .narration_timing import (
    narration_scene_visual_seconds,
    narration_start_offset_seconds,
    narration_timing_language,
    narration_timing_seconds,
)
from .script_index import scene_segments
from .seam_repair import seam_boundaries, selected_seam
from .video_inputs import effective_video


@dataclass(frozen=True, slots=True)
class _SceneAnimaticSpec:
    clip_asset_ids: tuple[str, ...]
    clip_transitions: tuple[str | None, ...]
    clip_durations: tuple[float, ...]
    narration_asset_ids: tuple[str, ...]
    narration_start_clip_indices: tuple[int, ...]
    # 旁白在 Scene 画面里居中时，相对起始 clip 的静音前置秒数。
    narration_start_offsets: tuple[float, ...]
    duration_seconds: float


def _build_scene_animatic_spec(
    document: StructuredDirectorDocument, scene_id: str
) -> _SceneAnimaticSpec:
    """组装 Scene 级 Animatic 时间线；未就绪时抛出带中文原因的 ValueError。"""
    script = document.director_script
    plan = document.keyframe_plan
    if script is None or plan is None:
        raise ValueError("导演脚本或关键帧计划不存在。")
    if script.production_baseline_revision != script.revision:
        raise ValueError("当前 Shot timing 已失效；请确认时序后再生成 Animatic。")
    scene = next((item for item in script.scenes if item.id == scene_id), None)
    if scene is None:
        raise ValueError("Scene 不存在。")
    transition_seconds = 0.1
    keyframes = {item.id: item for item in plan.keyframes}
    bindings = {item.segment_id: item for item in plan.segments}
    asset_by_id = {item.id: item for item in document.assets}

    clip_asset_ids: list[str] = []
    clip_transitions: list[str | None] = []
    clip_durations: list[float] = []
    segment_first_clip: dict[str, int] = {}
    segment_clip_counts: dict[str, int] = {}
    previous_end_keyframe_id: str | None = None
    for segment_number, segment in enumerate(scene.segments, start=1):
        location = f"Segment {segment_number}"
        binding = bindings.get(segment.id)
        if binding is None:
            raise ValueError(f"{location} 缺少关键帧绑定。")
        start_keyframe = keyframes[binding.start_keyframe_id]
        end_keyframe = keyframes[binding.end_keyframe_id]
        start_asset_id = start_keyframe.selected_asset_id if binding.start_enabled else None
        end_asset_id = end_keyframe.selected_asset_id if binding.end_enabled else None
        if (binding.start_enabled and start_asset_id is None) or (
            binding.end_enabled and end_asset_id is None
        ):
            raise ValueError(f"{location} 启用的边界关键帧尚未全部选择图片。")
        if start_asset_id is None and end_asset_id is None:
            raise ValueError(f"{location} 尚未选择已激活的关键帧图片。")
        duration = segment.duration_estimate_seconds
        transition = (
            None
            if previous_end_keyframe_id is None or not binding.start_enabled
            else _final_transition(previous_end_keyframe_id, binding.start_keyframe_id)
        )
        if start_asset_id is not None and end_asset_id is not None:
            # FL2VA 画面输入：首尾帧平分该段时长，段内硬切。
            frames = (
                (start_asset_id, duration / 2),
                (end_asset_id, duration / 2),
            )
        elif start_asset_id is not None:
            frames = ((start_asset_id, duration),)
        else:
            assert end_asset_id is not None
            frames = ((end_asset_id, duration),)
        segment_first_clip[segment.id] = len(clip_asset_ids)
        segment_clip_counts[segment.id] = len(frames)
        for frame_index, (asset_id, frame_duration) in enumerate(frames):
            clip_asset_ids.append(asset_id)
            clip_transitions.append(transition if frame_index == 0 else None)
            clip_durations.append(frame_duration)
        previous_end_keyframe_id = binding.end_keyframe_id if binding.end_enabled else None

    narration_asset_ids: list[str] = []
    narration_starts: list[int] = []
    narration_offsets: list[float] = []
    ranges: list[tuple[int, int, float]] = []
    for cue in scene.narration_cues:
        # 预览节奏与成片一致：按中英较长的一条对轨并播放它。
        audio_duration = narration_timing_seconds(cue, asset_by_id)
        timing_track = cue.track(narration_timing_language(cue, asset_by_id))
        # 唯一 Cue 覆盖整个 Scene 的 Segment 序列。
        start = segment_first_clip[scene.segments[0].id]
        end_segment = scene.segments[-1].id
        end = segment_first_clip[end_segment] + segment_clip_counts[end_segment] - 1
        # 只有 Narration Scene 有旁白（模型不变量），画面不短于旁白加边界缓冲，旁白居中。
        ranges.append(
            (start, end, narration_scene_visual_seconds(script.scenes, scene, audio_duration))
        )
        assert timing_track.selected_audio_asset_id is not None
        narration_asset_ids.append(timing_track.selected_audio_asset_id)
        narration_starts.append(start)
        narration_offsets.append(
            narration_start_offset_seconds(script.scenes, scene, audio_duration)
        )
    clip_durations = _align_animatic_durations(
        clip_durations, clip_transitions, ranges, transition_seconds
    )
    starts = _animatic_clip_starts(clip_durations, clip_transitions, transition_seconds)
    return _SceneAnimaticSpec(
        clip_asset_ids=tuple(clip_asset_ids),
        clip_transitions=tuple(clip_transitions),
        clip_durations=tuple(clip_durations),
        narration_asset_ids=tuple(narration_asset_ids),
        narration_start_clip_indices=tuple(narration_starts),
        narration_start_offsets=tuple(narration_offsets),
        duration_seconds=starts[-1] + clip_durations[-1],
    )


def _animatic_clip_starts(
    durations: list[float],
    transitions: list[str | None],
    transition_seconds: float,
) -> list[float]:
    starts = [0.0]
    for index in range(1, len(durations)):
        if transitions[index] is None:
            overlap = 0.0
        else:
            overlap = min(
                transition_seconds,
                durations[index - 1] / 2,
                durations[index] / 2,
            )
        starts.append(starts[-1] + durations[index - 1] - overlap)
    return starts


def _align_animatic_durations(
    durations: list[float],
    transitions: list[str | None],
    ranges: list[tuple[int, int, float]],
    transition_seconds: float,
) -> list[float]:
    """把 Cue 覆盖区间的画面精确对齐到 Scene 画面时长（不短于旁白加边界缓冲）。"""
    adjusted = list(durations)
    for start, end, audio_duration in ranges:
        for _ in range(24):
            starts = _animatic_clip_starts(adjusted, transitions, transition_seconds)
            visual_duration = starts[end] + adjusted[end] - starts[start]
            delta = audio_duration - visual_duration
            if abs(delta) <= 0.000_001:
                break
            candidate = adjusted[end] + delta
            if candidate < 0.05:
                raise ValueError(
                    "Animatic 画面时长无法与 Scene 画面时长精确对齐；"
                    "请调整该 Scene 的 Segment 时长。"
                )
            adjusted[end] = candidate
        starts = _animatic_clip_starts(adjusted, transitions, transition_seconds)
        aligned = starts[end] + adjusted[end] - starts[start]
        if abs(aligned - audio_duration) > 0.000_01:
            raise ValueError("Animatic 旁白与画面时间轴无法精确收敛。")
    return adjusted


def _build_scene_final_plan(
    document: StructuredDirectorDocument,
    scene_id: str,
    language: NarrationLanguage,
) -> SceneAssemblyPlan:
    """单个 Scene 某一语言的成片装配输入：Segment 视频加该语言旁白。

    画面按已选旁白的时间基准对齐；未就绪时抛出带中文原因的 ValueError。
    """
    script = document.director_script
    keyframes = document.keyframe_plan
    videos = document.video_plan
    if script is None or keyframes is None or videos is None:
        raise ValueError("当前视频生产输入不完整。")
    if script.production_baseline_revision != script.revision:
        raise ValueError("请先重新校准旁白时长，建立当前脚本的生产基线。")
    scene = next((item for item in script.scenes if item.id == scene_id), None)
    if scene is None:
        raise ValueError("Scene 不存在。")
    if language not in document.narration_languages:
        raise ValueError("项目未启用该旁白语言。")
    video_by_segment = {item.segment_id: item for item in videos.segments}
    binding_by_segment = {item.segment_id: item for item in keyframes.segments}
    ordered_segments = scene_segments(scene)
    clips: list[SceneAssemblyClip] = []
    repairs = {
        seam.right_segment_id: selected_seam(document, seam)
        for seam in seam_boundaries(document, scene)
    }
    transitions = _scene_clip_transitions(ordered_segments, video_by_segment, binding_by_segment)
    for segment, transition in zip(ordered_segments, transitions, strict=True):
        if segment.id not in video_by_segment or segment.id not in binding_by_segment:
            raise ValueError("Segment 的视频或关键帧计划不完整。")
        asset_id = effective_video(document, segment.id)
        if asset_id is None:
            raise ValueError("请先为全部 Segment 选择视频候选。")
        repair = repairs.get(segment.id)
        clips.append(
            SceneAssemblyClip(
                segment.id, asset_id, transition, repair.output_asset_id if repair else None
            )
        )
    if not clips:
        raise ValueError("导演脚本中没有可装配的 Segment。")
    narrations: list[FinalNarrationPlacement] = []
    timing_asset_ids: list[str] = []
    asset_by_id = {item.id: item for item in document.assets}
    for cue in scene.narration_cues:
        if not cue.fully_selected:
            raise ValueError("请先为全部旁白 Cue 选择审核通过的所选语言音频。")
        if not scene.segments:
            raise ValueError("旁白 Cue 的起始 Shot 无法定位。")
        asset_id = cue.track(language).selected_audio_asset_id
        assert asset_id is not None
        timing_seconds = narration_timing_seconds(cue, asset_by_id)
        narrations.append(
            FinalNarrationPlacement(
                cue.id,
                asset_id,
                scene.segments[0].id,
                timing_seconds,
                narration_start_offset_seconds(script.scenes, scene, timing_seconds),
            )
        )
        timing_asset_ids.extend(
            track.selected_audio_asset_id
            for _, track in cue.tracks
            if track.selected_audio_asset_id is not None
        )
    return SceneAssemblyPlan(
        script.revision,
        tuple(clips),
        tuple(narrations),
        language,
        tuple(dict.fromkeys(timing_asset_ids)),
    )


def scene_final_input_asset_ids(plan: SceneAssemblyPlan) -> tuple[str, ...]:
    """Scene 成片的精确输入：Segment 视频、该语言旁白，以及决定画面时长的另一语言旁白。"""
    return tuple(
        dict.fromkeys(
            [clip.asset_id for clip in plan.clips]
            + [narration.asset_id for narration in plan.narrations]
            + list(plan.timing_asset_ids)
            + [clip.seam_repair_asset_id for clip in plan.clips if clip.seam_repair_asset_id]
        )
    )


def scene_subtitle_cues(
    document: StructuredDirectorDocument,
    scene_id: str,
    plan: SceneAssemblyPlan,
    starts: list[float],
    durations: list[float],
) -> tuple[SubtitleCue, ...]:
    """投影剧本对白与有效旁白到与 Scene 画面装配相同的时间线。"""
    script = document.director_script
    assert script is not None
    scene = next(scene for scene in script.scenes if scene.id == scene_id)
    segments = {segment.id: segment for segment in scene.segments}
    start_by_segment = {
        clip.segment_id: start for clip, start in zip(plan.clips, starts, strict=True)
    }
    dialogue = {
        item.dialogue_line_id: item
        for item in (document.dialogue_plan.items if document.dialogue_plan else ())
    }
    asset_durations = {asset.id: asset.duration_seconds for asset in document.assets}
    cues = []
    for clip, start, duration in zip(plan.clips, starts, durations, strict=True):
        for line in segments[clip.segment_id].dialogue_lines:
            timing = dialogue.get(line.id)
            if timing is None or timing.start_seconds is None:
                continue
            length = asset_durations.get(timing.selected_audio_asset_id)
            if length is None:
                continue
            end = min(timing.start_seconds + length, duration)
            if end > timing.start_seconds:
                cues.append(
                    SubtitleCue(
                        start + timing.start_seconds,
                        start + end,
                        line.text,
                        window_start=start,
                        window_end=start + duration,
                    )
                )
    narration_by_id = {cue.id: cue.track(plan.language) for cue in scene.narration_cues}
    for placement in plan.narrations:
        length = asset_durations[placement.asset_id]
        assert length is not None
        start = start_by_segment[placement.start_segment_id] + placement.start_offset_seconds
        cues.append(
            SubtitleCue(
                start,
                start + length,
                narration_by_id[placement.cue_id].text,
                window_start=max(0.0, start - 0.5),
                window_end=start + length + 0.5,
            )
        )
    return tuple(cues)


def _current_scene_final_asset_id(
    document: StructuredDirectorDocument, scene_id: str, language: NarrationLanguage
) -> str | None:
    """返回该语言基于当前视频与所选语言旁白生成的 Scene 成片；没有或已过期时为 None。"""
    try:
        plan = _build_scene_final_plan(document, scene_id, language)
    except ValueError:
        return None
    expected_inputs = scene_final_input_asset_ids(plan)
    for generation in reversed(document.generations):
        if (
            generation.kind is ReferenceGenerationKind.SCENE_FINAL_VIDEO
            and generation.target_id == scene_id
            and generation.language is language
            and generation.phase is ReferenceGenerationPhase.SUCCEEDED
            and not generation.dismissed
            and generation.output_asset_id is not None
        ):
            if tuple(generation.input_asset_ids) == expected_inputs:
                return generation.output_asset_id
            return None
    return None


def _scenes_missing_final(
    document: StructuredDirectorDocument,
) -> tuple[str, ...]:
    """按脚本顺序返回任一语言尚无基于当前输入生成的 Scene 成片的 Scene ID。"""
    script = document.director_script
    if script is None:
        return ()
    return tuple(
        scene.id
        for scene in script.scenes
        if any(
            _current_scene_final_asset_id(document, scene.id, language) is None
            for language in document.narration_languages
        )
    )


def _build_final_assembly_plan(
    document: StructuredDirectorDocument,
) -> FinalAssemblyPlan:
    """最终成片只拼接 Scene 成片；Scene 内转场与旁白已固化在成片字节里。

    每个 Scene 必须存在基于当前 Segment 视频与旁白选择生成的 Scene 成片，
    否则拒绝装配并一次列出全部缺失 Scene。
    """
    script = document.director_script
    if script is None or document.keyframe_plan is None or document.video_plan is None:
        raise ValueError("当前视频生产输入不完整。")
    if script.production_baseline_revision != script.revision:
        raise ValueError("请先重新校准旁白时长，建立当前脚本的生产基线。")
    bindings = {item.segment_id: item for item in document.keyframe_plan.segments}
    clips: list[FinalAssemblyClip] = []
    missing: list[str] = []
    rendered_ids = (
        {item.segment_id for item in document.video_plan.segments if item.is_rendered}
        if document.video_plan
        else set()
    )
    previous_end: str | None = None
    for scene_number, scene in enumerate(script.scenes, start=1):
        scene_assets = {
            language: _current_scene_final_asset_id(document, scene.id, language)
            for language in document.narration_languages
        }
        zh_asset_id = scene_assets.get(NarrationLanguage.ZH)
        en_asset_id = scene_assets.get(NarrationLanguage.EN)
        if any(value is None for value in scene_assets.values()):
            absent = "、".join(
                "中文" if language is NarrationLanguage.ZH else "英文"
                for language, value in scene_assets.items()
                if value is None
            )
            missing.append(f"Scene {scene_number}《{scene.title}》（{absent}）")
            continue
        first_segment = scene.segments[0] if scene.segments else None
        last_segment = scene.segments[-1] if scene.segments else None
        start_binding = (
            None
            if first_segment is None or first_segment.id in rendered_ids
            else bindings.get(first_segment.id)
        )
        end_binding = (
            None
            if last_segment is None or last_segment.id in rendered_ids
            else bindings.get(last_segment.id)
        )
        transition = None
        if previous_end is not None and start_binding is not None and start_binding.start_enabled:
            transition = _final_transition(previous_end, start_binding.start_keyframe_id)
        clips.append(FinalAssemblyClip(scene.id, zh_asset_id, en_asset_id, transition))
        previous_end = (
            end_binding.end_keyframe_id
            if end_binding is not None and end_binding.end_enabled
            else None
        )
    if missing:
        raise ValueError(
            "以下 Scene 尚无基于当前 Segment 与所选语言旁白选择生成的 Scene 成片："
            + "、".join(missing)
            + "。请先在对应 Scene 卡片生成 Scene 成片。"
        )
    if not clips:
        raise ValueError("导演脚本中没有可装配的 Scene。")
    return FinalAssemblyPlan(script.revision, tuple(clips))


def _align_clip_durations_to_narration(
    document: StructuredDirectorDocument,
    plan: SceneAssemblyPlan,
    source_durations: list[float],
    narration_durations: dict[str, float],
    transition_seconds: float,
    *,
    scene_ids: set[str] | None = None,
) -> list[float]:
    """Trim or pad the final clip of each Cue so its visual range equals the Scene duration."""
    if document.director_script is None:
        raise ValueError("结构化导演脚本不存在。")
    if any(duration <= 0 for duration in source_durations):
        raise ValueError("Scene 成片包含缺少真实时长的 Segment 视频 Asset。")
    clip_index = {item.segment_id: index for index, item in enumerate(plan.clips)}
    ranges: list[tuple[int, int, float]] = []
    for scene in document.director_script.scenes:
        if scene_ids is not None and scene.id not in scene_ids:
            continue
        for cue in scene.narration_cues:
            audio_duration = narration_durations.get(cue.id)
            if audio_duration is None or audio_duration <= 0:
                raise ValueError("旁白 Cue 缺少真实音频时长。")
            start = clip_index[scene.segments[0].id]
            end = clip_index[scene.segments[-1].id]
            ranges.append(
                (
                    start,
                    end,
                    narration_scene_visual_seconds(
                        document.director_script.scenes, scene, audio_duration
                    ),
                )
            )
    durations = _align_duration_ranges(
        source_durations,
        ranges,
        transition_seconds,
        [clip.transition_from_previous for clip in plan.clips],
    )
    return durations


def _align_duration_ranges(
    source_durations: list[float],
    ranges: list[tuple[int, int, float]],
    transition_seconds: float,
    transitions: list[str | None],
) -> list[float]:
    durations = list(source_durations)
    for start, end, audio_duration in ranges:
        for _ in range(24):
            starts = _clip_starts(durations, transition_seconds, transitions)
            visual_duration = starts[end] + durations[end] - starts[start]
            delta = audio_duration - visual_duration
            if abs(delta) <= 0.000_001:
                break
            adjusted = durations[end] + delta
            if adjusted < 0.05:
                raise ValueError(
                    "所选视频的真实时长无法与旁白覆盖区间精确对齐；"
                    "请缩短前序视频或调整 Cue 的 Shot 范围。"
                )
            durations[end] = adjusted
        starts = _clip_starts(durations, transition_seconds, transitions)
        aligned = starts[end] + durations[end] - starts[start]
        if abs(aligned - audio_duration) > 0.000_01:
            raise ValueError("旁白与视频时间轴无法精确收敛。")
    return durations


def _clip_starts(
    durations: list[float], transition_seconds: float, transitions: list[str | None]
) -> list[float]:
    return _animatic_clip_starts(durations, transitions, transition_seconds)


def _scene_clip_transitions(segments, video_by_segment, bindings):
    """Resolve the same enabled/shared endpoints used by Scene rendering."""
    previous_end = None
    transitions = []
    for segment in segments:
        video = video_by_segment.get(segment.id)
        binding = bindings.get(segment.id)
        uses_boundaries = binding is not None and (video is None or not video.is_rendered)
        transition = None
        if previous_end is not None and uses_boundaries and binding.start_enabled:
            transition = _final_transition(previous_end, binding.start_keyframe_id)
        transitions.append(transition)
        previous_end = binding.end_keyframe_id if uses_boundaries and binding.end_enabled else None
    return transitions


def _final_transition(
    previous_end_keyframe_id: str,
    current_start_keyframe_id: str,
) -> FinalTransition | None:
    if previous_end_keyframe_id == current_start_keyframe_id:
        return FinalTransition.SEAM_BLEND
    return None
