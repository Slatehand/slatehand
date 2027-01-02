from __future__ import annotations

import asyncio
from dataclasses import asdict, replace
from functools import partial
from uuid import uuid4

from core.media_assets.media_bytes import prepend_wav_silence
from core.media_tools.providers import LocalFinalAssemblyProvider
from core.media_tools.seam import PATCH, center_frame
from core.media_tools.timeline import LocalAssemblyClip, LocalFinalAssemblyRequest
from core.model_providers.contracts import (
    AssemblyClip,
    AssemblyNarration,
    AssemblySeamRepair,
    AssemblySubtitles,
    FinalAssemblyRequest,
    SubtitleAssemblyRequest,
)
from core.model_providers.manifest import ProviderSnapshot

from ..assembly_timeline import (
    _align_clip_durations_to_narration,
    _clip_starts,
    scene_final_input_asset_ids,
    scene_subtitle_cues,
)
from ..generation_lifecycle import (
    _link_generation_retry,
    _submission_failure,
)
from ..models import (
    FinalAssemblyPlan,
    GenerationOperation,
    NarrationLanguage,
    ReferenceGeneration,
    ReferenceGenerationKind,
    ReferenceGenerationPhase,
    SceneAssemblyPlan,
    StructuredDirectorDocument,
    transition_generation,
)
from ..provider_ports import (
    FinalAssemblyProvider,
)
from .support import (
    _ASSEMBLY_TRANSITION_SECONDS,
)

SCENE_ASSEMBLY_RECIPE = "scene_assembly"

_LABELS = {NarrationLanguage.ZH: "中文", NarrationLanguage.EN: "英文"}


class AssemblySubmission:
    async def _submit_scene_final_assembly(
        self,
        document: StructuredDirectorDocument,
        plan: SceneAssemblyPlan,
        *,
        scene_id: str,
        retry_of: ReferenceGeneration | None,
        video_audio_volume: float = 1.0,
        narration_audio_volume: float = 1.0,
        subtitles: AssemblySubtitles | None = None,
    ) -> StructuredDirectorDocument:
        """渲染单个 Scene 某一语言的成片：Segment 视频按序拼接并精确混入该语言旁白。

        画面按已选旁白的时间基准对齐，因此两种语言的成片画面时间轴完全一致。
        """
        provider = self._final_assembly_provider
        if provider is None:
            raise RuntimeError("FFmpeg 成片装配服务尚未配置。")
        clip_index = {item.segment_id: index for index, item in enumerate(plan.clips)}
        clip_contents: list[bytes] = []
        clip_durations: list[float] = []
        for item in plan.clips:
            asset, content = self._store.read_asset(item.asset_id)
            clip_contents.append(content)
            clip_durations.append(asset.duration_seconds or 0.0)
        narration_inputs = []
        narration_durations: dict[str, float] = {}
        for item in plan.narrations:
            _asset, content = self._store.read_asset(item.asset_id)
            start = clip_index[item.start_segment_id]
            # 旁白居中：在 WAV 前补静音，FFmpeg 仍从起始 clip 对齐。
            content = prepend_wav_silence(content, item.start_offset_seconds)
            narration_inputs.append(AssemblyNarration(content, start))
            narration_durations[item.cue_id] = item.timing_seconds
        clip_durations = _align_clip_durations_to_narration(
            document,
            plan,
            clip_durations,
            narration_durations,
            _ASSEMBLY_TRANSITION_SECONDS,
            scene_ids={scene_id},
        )
        clip_inputs = [
            AssemblyClip(
                content,
                None
                if item.transition_from_previous is None
                else item.transition_from_previous.value,
                clip_durations[index],
            )
            for index, (item, content) in enumerate(zip(plan.clips, clip_contents, strict=True))
        ]
        starts = _clip_starts(
            clip_durations,
            _ASSEMBLY_TRANSITION_SECONDS,
            [clip.transition_from_previous for clip in plan.clips],
        )
        repairs = tuple(
            AssemblySeamRepair(
                center_frame(
                    starts[index],
                    _ASSEMBLY_TRANSITION_SECONDS if clip.transition_from_previous else 0,
                )
                - PATCH // 2,
                self._store.read_asset(clip.seam_repair_asset_id)[1],
            )
            for index, clip in enumerate(plan.clips)
            if clip.seam_repair_asset_id
        )
        if subtitles is not None:
            subtitles = replace(
                subtitles,
                cues=scene_subtitle_cues(document, scene_id, plan, starts, clip_durations),
            )
        settings = {
            "video_audio_volume": video_audio_volume,
            "narration_audio_volume": narration_audio_volume,
            "subtitle_mode": "off"
            if subtitles is None
            else "burn"
            if subtitles.burn
            else "separate",
        }
        if subtitles is not None and subtitles.burn:
            settings.update(asdict(subtitles.style))
        mode_label = {"off": "", "burn": "烧录字幕", "separate": "可编辑字幕"}
        generation = ReferenceGeneration(
            id=uuid4().hex,
            kind=ReferenceGenerationKind.SCENE_FINAL_VIDEO,
            operation=GenerationOperation.ASSEMBLE,
            target_id=scene_id,
            phase=ReferenceGenerationPhase.SUBMITTING,
            progress=0.0,
            message=f"正在提交{_LABELS[plan.language]} Scene 成片装配任务。",
            prompt_text=(
                f"按脚本顺序装配 {len(plan.clips)} 个 Segment；"
                "启用的共享边界使用短接缝融合，否则硬切；"
                f"画面按已选旁白的时间基准对齐，定位并混入 {len(plan.narrations)} 条"
                f"已审核{_LABELS[plan.language]}旁白。"
            ),
            input_asset_ids=scene_final_input_asset_ids(plan),
            sample_text=None,
            seed=None,
            plugin_id=None,
            plugin_version=None,
            external_id=None,
            output_asset_id=None,
            error_code=None,
            cancellation_requested=False,
            retry_of=None,
            duration_seconds=starts[-1] + clip_durations[-1],
            language=plan.language,
            provider_snapshot=ProviderSnapshot(
                provider.plugin_id,
                SCENE_ASSEMBLY_RECIPE,
                tuple(sorted(settings.items())),
                mode_label[settings["subtitle_mode"]],
            ),
        )
        return await self._submit_assembly_request(
            document,
            provider=provider,
            generation=generation,
            clip_inputs=tuple(clip_inputs),
            narration_inputs=tuple(narration_inputs),
            retry_of=retry_of,
            video_audio_volume=video_audio_volume,
            narration_audio_volume=narration_audio_volume,
            subtitles=subtitles,
            seam_repairs=repairs,
            capability="FFmpeg Scene 成片装配",
            queued_message="Scene 成片装配任务已提交。",
        )

    async def _submit_final_assembly(
        self,
        document: StructuredDirectorDocument,
        plan: FinalAssemblyPlan,
        *,
        language: NarrationLanguage,
        retry_of: ReferenceGeneration | None,
    ) -> StructuredDirectorDocument:
        """某一语言的最终成片只按脚本顺序拼接该语言的 Scene 成片，不重新混入旁白。"""
        provider = self._final_assembly_provider
        if provider is None:
            raise RuntimeError("FFmpeg 成片装配服务尚未配置。")
        input_asset_ids = [item.asset_id(language) for item in plan.clips]
        assets = {item.id: item for item in document.assets}
        clip_durations = [assets[asset_id].duration_seconds or 0.0 for asset_id in input_asset_ids]
        if any(duration <= 0 for duration in clip_durations):
            raise ValueError("Scene 成片缺少真实时长，请重新生成对应 Scene 成片。")
        clip_inputs = []
        for item, asset_id, duration in zip(
            plan.clips, input_asset_ids, clip_durations, strict=True
        ):
            transition = (
                None
                if item.transition_from_previous is None
                else item.transition_from_previous.value
            )
            if isinstance(provider, LocalFinalAssemblyProvider):
                render_input = LocalAssemblyClip(
                    partial(self._store.stage_verified_asset, assets[asset_id]),
                    transition,
                    duration,
                )
            else:
                _asset, content = self._store.read_asset(asset_id)
                render_input = AssemblyClip(content, transition, duration)
            clip_inputs.append(render_input)
        starts = _clip_starts(
            clip_durations,
            _ASSEMBLY_TRANSITION_SECONDS,
            [clip.transition_from_previous for clip in plan.clips],
        )
        generation = ReferenceGeneration(
            id=uuid4().hex,
            kind=ReferenceGenerationKind.FINAL_VIDEO,
            operation=GenerationOperation.ASSEMBLE,
            target_id=document.project_id,
            phase=ReferenceGenerationPhase.SUBMITTING,
            progress=0.0,
            message=f"正在提交{_LABELS[language]}最终成片装配任务。",
            prompt_text=(
                f"按脚本顺序拼接 {len(plan.clips)} 个{_LABELS[language]} Scene 成片；"
                "Scene 内转场与旁白已固化在成片字节里；"
                "跨 Scene 的共享边界使用短接缝融合，否则硬切。"
            ),
            input_asset_ids=tuple(dict.fromkeys(input_asset_ids)),
            sample_text=None,
            seed=None,
            plugin_id=None,
            plugin_version=None,
            external_id=None,
            output_asset_id=None,
            error_code=None,
            cancellation_requested=False,
            retry_of=None,
            duration_seconds=starts[-1] + clip_durations[-1],
            language=language,
        )
        return await self._submit_assembly_request(
            document,
            provider=provider,
            generation=generation,
            clip_inputs=tuple(clip_inputs),
            narration_inputs=(),
            retry_of=retry_of,
            video_audio_volume=1.0,
            narration_audio_volume=1.0,
            capability="FFmpeg 成片装配",
            queued_message="最终成片装配任务已提交。",
        )

    async def _submit_assembly_request(
        self,
        document: StructuredDirectorDocument,
        *,
        provider: FinalAssemblyProvider,
        generation: ReferenceGeneration,
        clip_inputs: tuple[AssemblyClip | LocalAssemblyClip, ...],
        narration_inputs: tuple[AssemblyNarration, ...],
        retry_of: ReferenceGeneration | None,
        video_audio_volume: float,
        narration_audio_volume: float,
        capability: str,
        queued_message: str,
        subtitles: AssemblySubtitles | None = None,
        seam_repairs: tuple[AssemblySeamRepair, ...] = (),
    ) -> StructuredDirectorDocument:
        generation = _link_generation_retry(document, generation, retry_of)
        args = (
            clip_inputs,
            narration_inputs,
            document.aspect_ratio.value,
            _ASSEMBLY_TRANSITION_SECONDS,
            video_audio_volume,
            narration_audio_volume,
        )
        if any(isinstance(clip, LocalAssemblyClip) for clip in clip_inputs):
            request = LocalFinalAssemblyRequest(*args, seam_repairs=seam_repairs)
        elif subtitles is None:
            request = FinalAssemblyRequest(*args, seam_repairs=seam_repairs)
        else:
            request = SubtitleAssemblyRequest(*args, subtitles=subtitles, seam_repairs=seam_repairs)

        self._store.create_generation(generation, expected_revision=document.revision)
        try:
            handle = await asyncio.to_thread(provider.submit, request)
        except Exception as exc:
            return self._store.update_generation(
                _submission_failure(generation, exc, capability=capability)
            )
        return self._store.update_generation(
            transition_generation(
                generation,
                ReferenceGenerationPhase.QUEUED,
                message=queued_message,
                plugin_id=handle.plugin_id,
                plugin_version=handle.plugin_version,
                external_id=handle.external_id,
            )
        )
