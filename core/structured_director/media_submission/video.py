from __future__ import annotations

import asyncio
import logging
from contextvars import Context
from uuid import uuid4

from core.director_commands.models import (
    CommandExecution,
    CommandReceipt,
    director_command_id,
)
from core.model_providers.manifest import Role
from core.model_providers.recipe import MediaInput, RecipeParams

from ..errors import RevisionConflictError
from ..generation_lifecycle import _link_generation_retry, _next_generation_seed
from ..models import (
    GenerationOperation,
    ReferenceGeneration,
    ReferenceGenerationKind,
    ReferenceGenerationPhase,
    StructuredDirectorDocument,
    unresolved_uncertain_ids,
)
from ..production_context import (
    _TERMINAL_PHASES,
)
from ..reads.proposal_scope import active_task_blocks_scenes
from ..script_index import find_segment
from ..video_inputs import (
    resolve_video_inputs,
    validate_dialogue_video_bindings,
    validate_render_target,
)
from .support import _commit_submission, _finish_submission

_LOG = logging.getLogger(__name__)


def _segment_video_context(owner, document, segment_id: str, expected_revision: int, seed):
    if not owner._store.revision_matches(document, expected_revision):
        raise ValueError("项目已被更新，请重新读取后再生成视频。")
    if not document.is_reviewing or not document.workspace_layers.videos_unlocked:
        raise ValueError("当前不在视频生产阶段。")
    script = document.director_script
    keyframe_plan = document.keyframe_plan
    video_plan = document.video_plan
    if script is None or keyframe_plan is None or video_plan is None:
        raise ValueError("视频生产输入不完整。")
    if script.production_baseline_revision != script.revision:
        raise ValueError("当前 Shot timing 已失效；请先确认时序再生成视频。")
    found = find_segment(script.scenes, segment_id)
    if found is None:
        raise ValueError("Segment 不存在。")
    segment = found[1]
    inputs = resolve_video_inputs(document, segment_id)
    if any(
        item.kind is ReferenceGenerationKind.SEGMENT_VIDEO
        and item.target_id == segment_id
        and item.phase not in _TERMINAL_PHASES
        for item in document.generations
    ):
        raise ValueError("该 Segment 已有进行中的视频任务。")
    plan_item = next((item for item in video_plan.segments if item.segment_id == segment_id), None)
    if plan_item is None:
        raise ValueError("Segment 视频计划不存在。")
    if plan_item.active_recipe is None:
        raise ValueError("请先选择视频 recipe。")
    if plan_item.is_rendered:
        validate_render_target(document, segment)
        if not plan_item.composition_source.strip():
            raise ValueError("请先填写并保存 SVG 动画源码。")
        seed = None
    elif not plan_item.prompt_text.strip():
        raise ValueError("请先填写并保存当前视频提示词，或显式优化提示词。")
    duration = segment.duration_estimate_seconds
    # 时长没有上限：超过 Agent 侧 15 秒软约束可能 OOM，但是否尝试由用户决定。
    if duration < 0.2:
        raise ValueError("Segment 时长不能短于 0.2 秒；请先调整结构化脚本。")
    if seed is None and not plan_item.is_rendered:
        has_previous_seed = any(
            item.kind is ReferenceGenerationKind.SEGMENT_VIDEO
            and item.target_id == segment.id
            and item.seed is not None
            for item in document.generations
        )
        seed = _next_generation_seed(
            document,
            ReferenceGenerationKind.SEGMENT_VIDEO,
            segment.id,
            0 if has_previous_seed else int(segment.id[:16], 16) % (2**63),
        )
    return inputs, plan_item, segment, duration, seed


def _segment_video_request(read_asset, document, context, prepared):
    inputs, plan_item, segment, duration, seed = context
    start, end = inputs.start_asset_id, inputs.end_asset_id
    first = read_asset(start) if start is not None else None
    last = read_asset(end) if end is not None else None
    bindings = dict(plan_item.recipe_inputs.bindings)
    validate_dialogue_video_bindings(document, segment.id, prepared.recipe, bindings)
    # 已保存正文原样提交；插件提示词格式问题只在工作集中软提示，不阻止生成。
    inputs_by_slot = {}
    for slot in prepared.recipe.slots:
        automatic = (
            first
            if slot.role is Role.FIRST_FRAME
            else last
            if slot.role is Role.LAST_FRAME
            else None
        )
        if slot.role in {Role.FIRST_FRAME, Role.LAST_FRAME}:
            inputs_by_slot[slot.key] = (
                () if automatic is None else (MediaInput(automatic[0].media_type, automatic[1]),)
            )
        else:
            values = []
            for binding in bindings.get(slot.key, ()):
                asset, content = read_asset(binding.asset_id)
                values.append(
                    MediaInput(
                        asset.media_type, content, binding.description, asset.duration_seconds
                    )
                )
            inputs_by_slot[slot.key] = tuple(values)
    request, submitted = prepared.request(
        roles={
            Role.PROMPT: plan_item.prompt_text,
            Role.DURATION: duration,
            Role.SEED: seed,
            Role.ASPECT_RATIO: document.aspect_ratio.value,
        },
        mechanism=plan_item.recipe_inputs.to_json()["params"],
        slot_inputs=inputs_by_slot,
    )
    return request, submitted


def _segment_video_submission(owner, document, context, read_asset):
    inputs, plan_item, _segment, duration, seed = context
    prepared = owner._registry.prepare_recipe(
        plan_item.capability, recipe_id=plan_item.active_recipe
    )
    request, submitted = _segment_video_request(read_asset, document, context, prepared)
    start, end = inputs.start_asset_id, inputs.end_asset_id
    bindings = dict(plan_item.recipe_inputs.bindings)
    asset_ids = []
    for slot in prepared.recipe.slots:
        if slot.role is Role.FIRST_FRAME:
            asset_ids.extend(() if start is None else (start,))
        elif slot.role is Role.LAST_FRAME:
            asset_ids.extend(() if end is None else (end,))
        else:
            asset_ids.extend(item.asset_id for item in bindings.get(slot.key, ()))
    input_asset_ids = tuple(dict.fromkeys(asset_ids))
    generation = ReferenceGeneration(
        id=uuid4().hex,
        kind=ReferenceGenerationKind.SEGMENT_VIDEO,
        operation=GenerationOperation.RENDER,
        target_id=plan_item.segment_id,
        phase=ReferenceGenerationPhase.SUBMITTING,
        progress=0.0,
        message="正在提交 Segment 视频任务。",
        video_input_snapshot=inputs.snapshot,
        provider_snapshot=prepared.snapshot,
        recipe_params=RecipeParams.from_json({prepared.recipe.id: submitted}),
        prompt_text="程序化渲染" if plan_item.is_rendered else plan_item.prompt_text,
        input_asset_ids=input_asset_ids,
        sample_text=None,
        seed=seed,
        plugin_id=None,
        plugin_version=None,
        external_id=None,
        output_asset_id=None,
        error_code=None,
        cancellation_requested=False,
        retry_of=None,
        duration_seconds=duration,
    )
    return request, prepared, generation


class VideoSubmission:
    async def generate_segment_video(
        self,
        *,
        segment_id: str,
        expected_revision: int,
        seed: int | None = None,
        _retry_of: ReferenceGeneration | None = None,
    ) -> StructuredDirectorDocument:
        if seed is not None and (
            isinstance(seed, bool) or not isinstance(seed, int) or not 0 <= seed <= 2**63 - 1
        ):
            raise ValueError("视频 Seed 必须是 0 到 9223372036854775807 的整数。")
        async with self._lock:
            document = self._store.read()
            context = _segment_video_context(self, document, segment_id, expected_revision, seed)
            read_asset = self._video_asset_reader(document)
            request, prepared, generation = _segment_video_submission(
                self, document, context, read_asset
            )
            return await _commit_submission(
                self,
                document,
                generation,
                expected_revision=document.revision,
                submit=lambda: prepared.submit(request),
                capability="Segment 视频",
                queued_message="Segment 视频任务已提交。",
                retry_of=_retry_of,
            )

    async def generate_segment_video_batch(self, command, target) -> CommandExecution:
        async with self._lock:
            document = self._store.read()
            if not self._store.revision_matches(document, command.expected_revision):
                raise RevisionConflictError("项目已更新，请刷新后再批量生成视频。")
            if not document.is_reviewing or not document.workspace_layers.videos_unlocked:
                raise ValueError("当前不在视频生产阶段。")
            script = document.director_script
            scenes = () if script is None else script.scenes
            if target.scene_id is not None:
                scenes = tuple(scene for scene in scenes if scene.id == target.scene_id)
                if not scenes:
                    raise ValueError("Scene 不存在。")

            read_asset = self._video_asset_reader(document)
            staged, skipped = await asyncio.to_thread(
                self._prepare_video_batch, document, scenes, target.include_selected, read_asset
            )
            generations = tuple(item[0] for item in staged)
            updated = document
            if generations:
                updated = self._store.create_generations(
                    generations, expected_revision=document.revision
                )
                task = asyncio.create_task(
                    self._submit_video_batch(document, staged, read_asset), context=Context()
                )
                self._video_batch_tasks.add(task)
                task.add_done_callback(self._video_batch_done)

            generation_ids = tuple(item.id for item in generations)
            return CommandExecution(
                updated,
                CommandReceipt(
                    director_command_id(command),
                    "succeeded" if generation_ids else "noop",
                    document.revision,
                    updated.revision,
                    changed_ids=generation_ids,
                    preserved=("generation_history", "video_selection"),
                ),
                data={
                    "generation_ids": list(generation_ids),
                    "accepted": [
                        {"segment_id": item.target_id, "generation_id": item.id}
                        for item in generations
                    ],
                    "skipped": skipped,
                },
            )

    def _video_asset_reader(self, document):
        assets = {item.id: item for item in document.assets}

        def read_asset(asset_id):
            asset = assets.get(asset_id)
            if asset is None:
                raise FileNotFoundError("Asset 不存在。")
            return asset, self._store.read_asset_content(asset)

        return read_asset

    def _prepare_video_batch(self, document, scenes, include_selected, read_asset):
        selected = {
            item.segment_id
            for item in (() if document.video_plan is None else document.video_plan.segments)
            if item.selected_asset_id is not None
        }
        uncertain = unresolved_uncertain_ids(document.generations)
        uncertain_segments = {
            item.target_id
            for item in document.generations
            if item.id in uncertain and item.kind is ReferenceGenerationKind.SEGMENT_VIDEO
        }
        staged, skipped = [], []
        for scene in scenes:
            locked = active_task_blocks_scenes(document, {scene.id})
            for segment in scene.segments:
                if not include_selected and segment.id in selected:
                    reason = "已有选中视频。"
                elif locked:
                    reason = "当前 Agent 任务正在编辑该场景。"
                elif segment.id in uncertain_segments:
                    reason = "上次视频提交结果未知，请先核查该任务。"
                else:
                    try:
                        context = _segment_video_context(
                            self, document, segment.id, document.revision, None
                        )
                        _, prepared, generation = _segment_video_submission(
                            self, document, context, read_asset
                        )
                    except (ValueError, RuntimeError, OSError) as exc:
                        reason = str(exc)
                    else:
                        staged.append(
                            (_link_generation_retry(document, generation, None), context, prepared)
                        )
                        continue
                skipped.append({"segment_id": segment.id, "reason": reason})
        return staged, skipped

    async def _submit_video_batch(self, document, staged, read_asset):
        # 逐段读取不可变 Asset，避免把整部影片的参考媒体同时保留在内存。
        for generation, context, prepared in staged:
            if not self._store.exists():
                return

            def submit(context=context, prepared=prepared):
                request, _ = _segment_video_request(read_asset, document, context, prepared)
                return prepared.submit(request)

            await _finish_submission(
                self,
                generation,
                submit=submit,
                capability="Segment 视频",
                queued_message="Segment 视频任务已提交。",
                lock_updates=True,
            )

    def _video_batch_done(self, task):
        self._video_batch_tasks.discard(task)
        if not task.cancelled() and (error := task.exception()) is not None:
            _LOG.error("批量视频提交中断。", exc_info=error)
