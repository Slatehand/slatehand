"""The selected inputs and candidate for a same-shot Segment boundary."""

from __future__ import annotations

from dataclasses import dataclass

from .models import ReferenceGenerationKind, ReferenceGenerationPhase
from .models.generation import SeamRepairSource, occupying_generations
from .video_inputs import effective_video


@dataclass(frozen=True, slots=True)
class SeamBoundary:
    scene_id: str
    right_segment_id: str
    source: SeamRepairSource
    asset_ids: tuple[str, str]
    durations: tuple[float, float]

    @property
    def lineage(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(self.asset_ids))

    def matches(self, generation) -> bool:
        return (
            generation.kind is ReferenceGenerationKind.VIDEO_SEAM_REPAIR
            and generation.target_id == self.right_segment_id
            and generation.seam_repair_source == self.source
            and generation.input_asset_ids == self.lineage
        )


def seam_boundaries(document, scene):
    if document.keyframe_plan is None or document.video_plan is None:
        return ()
    bindings = {item.segment_id: item for item in document.keyframe_plan.segments}
    videos = {item.segment_id: item for item in document.video_plan.segments}
    assets = {item.id: item for item in document.assets}
    boundaries = []
    for left, right in zip(scene.segments, scene.segments[1:], strict=False):
        if left.shot_ids[-1] != right.shot_ids[0]:
            continue
        left_asset = assets.get(effective_video(document, left.id))
        right_asset = assets.get(effective_video(document, right.id))
        if left_asset is None or right_asset is None:
            continue
        left_binding, right_binding = bindings[left.id], bindings[right.id]
        blend = (
            left_binding.end_enabled
            and right_binding.start_enabled
            and left_binding.end_keyframe_id == right_binding.start_keyframe_id
            and not videos[left.id].is_rendered
            and not videos[right.id].is_rendered
        )
        boundaries.append(
            SeamBoundary(
                scene.id,
                right.id,
                SeamRepairSource(left.id, blend),
                (left_asset.id, right_asset.id),
                (left_asset.duration_seconds or 0, right_asset.duration_seconds or 0),
            )
        )
    return tuple(boundaries)


def require_boundary(document, right_segment_id, scene_id=None) -> SeamBoundary:
    script = document.director_script
    for scene in script.scenes if script else ():
        if (scene_id is None or scene_id == scene.id) and any(
            segment.id == right_segment_id for segment in scene.segments
        ):
            for boundary in seam_boundaries(document, scene):
                if boundary.right_segment_id == right_segment_id:
                    return boundary
            break
    raise ValueError("请为同一 Shot 的相邻片段选定两侧视频。")


def seam_ready(boundary: SeamBoundary) -> bool:
    # With a shared-keyframe transition, each half of the window also
    # consumes half of the overlap in its source.
    return min(boundary.durations) * 24 >= 62 + (1.2 if boundary.source.seam_blend else 0)


def reviewable_seam(boundary, generation) -> bool:
    return (
        boundary.matches(generation)
        and generation.phase is ReferenceGenerationPhase.SUCCEEDED
        and not generation.dismissed
        and generation.output_asset_id is not None
    )


def selected_seam(document, boundary):
    generation_id = dict(document.seam_repair_choices).get(boundary.right_segment_id)
    return next(
        (g for g in document.generations if g.id == generation_id and reviewable_seam(boundary, g)),
        None,
    )


def seam_review_state(
    document, scene, provider_available: bool, *, include_unavailable=False
) -> list[dict]:
    active = occupying_generations(document.generations)
    result = []
    for boundary in seam_boundaries(document, scene):
        candidates = [
            g
            for g in document.generations
            if g.kind is ReferenceGenerationKind.VIDEO_SEAM_REPAIR
            and g.target_id == boundary.right_segment_id
            and not g.dismissed
        ]
        if not provider_available and not candidates and not include_unavailable:
            continue
        selected = selected_seam(document, boundary)
        result.append(
            {
                "right_segment_id": boundary.right_segment_id,
                "source_asset_ids": list(boundary.asset_ids),
                "generation_ids": [g.id for g in reversed(candidates) if boundary.matches(g)],
                "selected_generation_id": selected.id if selected else None,
                "outdated": any(not boundary.matches(g) for g in candidates)
                and not any(boundary.matches(g) for g in candidates),
                "can_generate": provider_available
                and document.is_reviewing
                and document.workspace_layers.videos_unlocked
                and seam_ready(boundary)
                and not any(
                    g.kind is ReferenceGenerationKind.VIDEO_SEAM_REPAIR
                    and g.target_id == boundary.right_segment_id
                    for g in active
                ),
                "insufficient_context": not seam_ready(boundary),
                "seam_blend": boundary.source.seam_blend,
            }
        )
    return result
