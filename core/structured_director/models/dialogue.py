"""对白 TTS 生产计划：逐句选择、合成参数与 Segment 内发声起点。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from math import isfinite

from core.model_providers.recipe import RecipeParams

from ._shared import _require_id

# 只处理表演与音色提示。台词和参考录音原文即便提到齐声也必须逐字保留。
_GROUP_CUE = re.compile(
    r"(?:不要|避免|禁止)?(?:众人|大家|所有人|全体|[多几两二三四五六七八九十0-9]+个?人)?"
    r"(?:齐声|齊聲|异口同声|同声(?!音)|一齐|合唱|合声|一起(?!一伏)|一同)地?"
    r"|\b(?:in unison|in chorus|together)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class ChorusTrack:
    target_id: str
    character_id: str
    selected_audio_asset_id: str | None = None
    offset_seconds: float = 0.0

    def __post_init__(self):
        _require_id(self.target_id, "chorus.target_id")
        _require_id(self.character_id, "chorus.character_id")
        if self.selected_audio_asset_id is not None:
            _require_id(self.selected_audio_asset_id, "chorus.selected_audio_asset_id")
        if (
            isinstance(self.offset_seconds, bool)
            or not isinstance(self.offset_seconds, (float, int))
            or not isfinite(self.offset_seconds)
            or self.offset_seconds < 0
        ):
            raise ValueError("组内起点必须是非负有限秒数。")


@dataclass(frozen=True, slots=True)
class DialogueAudio:
    dialogue_line_id: str
    seed: int
    recipe_params: RecipeParams = RecipeParams()
    selected_audio_asset_id: str | None = None
    start_seconds: float | None = None
    tracks: tuple[ChorusTrack, ...] = ()
    mix_current: bool = False

    def tts_direction(self, value: str) -> str:
        """声部独立录制，群体效果只在混音时产生。"""
        value = value.strip()
        if not self.tracks or not _GROUP_CUE.search(value):
            return value
        solo = _GROUP_CUE.sub("", value)
        solo = re.sub(r"[（(]\s*[）)]|(?<=[，,、])[，,、]+", "", solo)
        return solo.lstrip(" ，,、。.!！；;：:\n\t").rstrip(" ，,、；;：:\n\t")

    @property
    def sources(self) -> tuple[ChorusTrack | DialogueAudio, ...]:
        return self.tracks or (self,)

    @property
    def target_id(self) -> str:
        return self.dialogue_line_id

    def __post_init__(self) -> None:
        if self.mix_current and (
            not self.tracks
            or not self.selected_audio_asset_id
            or not all(t.selected_audio_asset_id for t in self.tracks)
        ):
            raise ValueError("齐声合成记录缺少人声或混合音频。")
        _require_id(self.dialogue_line_id, "dialogue_audio.dialogue_line_id")
        if (
            isinstance(self.seed, bool)
            or not isinstance(self.seed, int)
            or not 0 <= self.seed <= 2**32 - 1
        ):
            raise ValueError("dialogue_audio.seed 不合法。")
        if not isinstance(self.recipe_params, RecipeParams):
            raise ValueError("dialogue_audio.recipe_params 不合法。")
        if self.selected_audio_asset_id is not None:
            _require_id(self.selected_audio_asset_id, "dialogue_audio.selected_audio_asset_id")
        if self.start_seconds is not None and (
            isinstance(self.start_seconds, bool)
            or not isinstance(self.start_seconds, int | float)
            or not isfinite(self.start_seconds)
            or self.start_seconds < 0
        ):
            raise ValueError("dialogue_audio.start_seconds 必须是非负有限数值。")
        if self.start_seconds is not None and self.selected_audio_asset_id is None:
            raise ValueError("对白未选择音频时不能保存发声起点。")


@dataclass(frozen=True, slots=True)
class DialoguePlan:
    source_script_revision: int
    items: tuple[DialogueAudio, ...]

    def __post_init__(self) -> None:
        if isinstance(self.source_script_revision, bool) or self.source_script_revision < 1:
            raise ValueError("dialogue_plan.source_script_revision 不合法。")
        ids = [item.dialogue_line_id for item in self.items]
        if len(ids) != len(set(ids)):
            raise ValueError("对白生产计划不能包含重复 DialogueLine。")


def _voice_design_dialogue_prompt(description: str, delivery: str) -> str:
    """Voice Design 一步完成音色与本句表演：音色描述在前，剧本表演要求在后并覆盖其中的朗读状态。

    角色卡音色描述按参考音录制要求以“语调平淡”类句子收尾；直接朗读剧情台词时，
    本句表演要求必须优先于这类中性朗读状态，否则模型会按平淡基线念高潮戏。
    """
    description = description or "自然清晰的嗓音"
    performance = delivery.strip()
    if not performance:
        return description
    return (
        f"{description}\n\n本句表演（以此为准，覆盖上文关于语速、语调与情绪的描述）：{performance}"
    )
