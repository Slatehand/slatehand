"""Submit and preview a local, reviewable repair of one Segment boundary."""

from __future__ import annotations

import asyncio
import threading
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from core.media_tools.ffmpeg import OUTPUT_CANVAS, FFmpeg
from core.media_tools.seam import FPS, WINDOW, prepare_seam_window, render_seam_preview
from core.model_providers.manifest import Capability, Role
from core.model_providers.recipe import MediaInput

from ..generation_lifecycle import (
    _link_generation_retry,
    _next_generation_seed,
    _submission_failure,
)
from ..models import GenerationOperation, ReferenceGeneration, ReferenceGenerationKind
from ..models.generation import (
    ReferenceGenerationPhase,
    occupying_generations,
    transition_generation,
)
from ..seam_repair import require_boundary, reviewable_seam, seam_ready
from ..store import RevisionConflictError


class SeamRepairSubmission:
    def _seam_sources(self, boundary):
        return tuple(
            (self._store.read_asset(asset_id)[1], duration)
            for asset_id, duration in zip(boundary.asset_ids, boundary.durations, strict=True)
        )

    async def generate_seam_repair(
        self,
        *,
        right_segment_id: str,
        expected_revision: int,
        scene_id: str | None = None,
        _retry_of: ReferenceGeneration | None = None,
    ):
        ff = FFmpeg.discover()
        if ff is None:
            raise RuntimeError("接缝修复需要本机 FFmpeg。")
        prepared = self._registry.prepare_recipe(Capability.VIDEO_SEAM_REPAIR)
        async with self._lock:
            document = self._store.read()
            if document.revision != expected_revision:
                raise RevisionConflictError("项目已更新，请刷新后再修复接缝。")
            if not document.is_reviewing or not document.workspace_layers.videos_unlocked:
                raise ValueError("当前不在视频生产阶段。")
            boundary = require_boundary(document, right_segment_id, scene_id)
            if not seam_ready(boundary):
                raise ValueError("接缝两侧需要各约 2.6 秒可用视频。")
            if _retry_of is not None and not boundary.matches(_retry_of):
                raise ValueError("接缝素材已变更，请为当前两段重新生成。")
            kind = ReferenceGenerationKind.VIDEO_SEAM_REPAIR
            if any(
                g.kind is kind and g.target_id == right_segment_id
                for g in occupying_generations(document.generations)
                if _retry_of is None or g.id != _retry_of.id
            ):
                raise ValueError("这处接缝已有进行中的修复任务。")
            sources = self._seam_sources(boundary)
            aspect_ratio = document.aspect_ratio.value
            canvas = prepared.seam_video_canvas(aspect_ratio)
            seed = (
                _retry_of.seed
                if _retry_of
                else _next_generation_seed(
                    document,
                    kind,
                    right_segment_id,
                    int(right_segment_id[:15], 16),
                )
            )
            generation = _link_generation_retry(
                document,
                ReferenceGeneration(
                    id=uuid4().hex,
                    target_id=right_segment_id,
                    kind=kind,
                    operation=GenerationOperation.RENDER,
                    phase=ReferenceGenerationPhase.SUBMITTING,
                    progress=0,
                    message="正在准备接缝上下文。",
                    prompt_text="接缝修复",
                    input_asset_ids=boundary.lineage,
                    sample_text=None,
                    seed=seed,
                    plugin_id=None,
                    plugin_version=None,
                    external_id=None,
                    output_asset_id=None,
                    error_code=None,
                    cancellation_requested=False,
                    retry_of=None,
                    duration_seconds=WINDOW / FPS,
                    seam_repair_source=boundary.source,
                    provider_snapshot=replace(
                        prepared.snapshot, summary=f"{canvas[0]}×{canvas[1]}"
                    ),
                ),
                _retry_of,
            )
            self._store.create_generation(generation, expected_revision=document.revision)
        try:
            content = await asyncio.to_thread(
                _prepare,
                ff,
                sources,
                canvas,
                boundary.source.seam_blend,
            )
            request, _ = prepared.request(
                roles={Role.SEED: seed, Role.ASPECT_RATIO: aspect_ratio},
                media={
                    Role.SOURCE_VIDEO: (
                        MediaInput("video/mp4", content, duration_seconds=WINDOW / FPS),
                    )
                },
            )
            handle = await asyncio.to_thread(prepared.submit, request)
        except Exception as exc:
            async with self._lock:
                return self._store.update_generation(
                    _submission_failure(generation, exc, capability="接缝修复")
                )
        async with self._lock:
            return self._store.update_generation(
                transition_generation(
                    generation,
                    ReferenceGenerationPhase.QUEUED,
                    message="已提交接缝修复。",
                    plugin_id=handle.plugin_id,
                    plugin_version=handle.plugin_version,
                    external_id=handle.external_id,
                )
            )

    async def preview_seam_repair(self, *, scene_id, right_segment_id, generation_id):
        ff = FFmpeg.discover()
        if ff is None:
            raise RuntimeError("接缝预览需要本机 FFmpeg。")
        document = self._store.read()
        boundary = require_boundary(document, right_segment_id, scene_id)
        if not seam_ready(boundary):
            raise ValueError("接缝两侧需要各约 2.6 秒可用视频。")
        generated = None
        if generation_id:
            generation = next((g for g in document.generations if g.id == generation_id), None)
            if generation is None or not reviewable_seam(boundary, generation):
                raise ValueError("接缝候选尚未完成或素材已变更。")
            _, generated = self._store.read_asset(generation.output_asset_id)
        return await asyncio.to_thread(
            _prepare,
            ff,
            self._seam_sources(boundary),
            OUTPUT_CANVAS[document.aspect_ratio.value],
            boundary.source.seam_blend,
            preview=True,
            generated=generated,
        )

    async def choose_seam_repair(
        self, *, scene_id, right_segment_id, generation_id, expected_revision
    ):
        async with self._lock:
            return self._store.choose_seam_repair(
                scene_id=scene_id,
                right_segment_id=right_segment_id,
                generation_id=generation_id,
                expected_revision=expected_revision,
            )


def _prepare(ff, sources, canvas, blend, *, preview=False, generated=None):
    with TemporaryDirectory(prefix="slatehand-seam-") as directory:
        root = Path(directory)
        cancel = threading.Event()
        window = prepare_seam_window(ff, root, sources, canvas, blend, cancel)
        if preview:
            return render_seam_preview(ff, window, root, generated, canvas, cancel)
        return window.read_bytes()
