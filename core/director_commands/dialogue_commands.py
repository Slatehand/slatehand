from __future__ import annotations

import re
from dataclasses import dataclass
from math import isfinite

from slatehand_contracts.fields import require_fields

from .models import InvalidArgumentsError

_ID = re.compile(r"[0-9a-f]{32}")


@dataclass(frozen=True, slots=True)
class DialogueTimingUpdate:
    scope_scene_ids: tuple[str, ...]
    segment_id: str
    starts: tuple[tuple[str, float], ...]
    duration_seconds: float


def parse_dialogue_timing_update(value: object) -> DialogueTimingUpdate:
    require_fields(
        "dialogue.set_timing.arguments",
        value,
        {"scope", "segment_id", "starts", "duration_seconds"},
        error=InvalidArgumentsError,
    )
    scope = value["scope"]
    if not isinstance(scope, dict) or set(scope) != {"scene_ids"}:
        raise InvalidArgumentsError("dialogue.set_timing scope 字段不合法。")
    scene_ids = scope["scene_ids"]
    if (
        not isinstance(scene_ids, list)
        or not scene_ids
        or any(not isinstance(item, str) or _ID.fullmatch(item) is None for item in scene_ids)
        or len(scene_ids) != len(set(scene_ids))
    ):
        raise InvalidArgumentsError("dialogue.set_timing scope.scene_ids 不合法。")
    segment_id = value["segment_id"]
    if not isinstance(segment_id, str) or _ID.fullmatch(segment_id) is None:
        raise InvalidArgumentsError("dialogue.set_timing segment_id 不合法。")
    raw_starts = value["starts"]
    if not isinstance(raw_starts, dict) or not raw_starts:
        raise InvalidArgumentsError("dialogue.set_timing starts 必须是非空对象。")
    starts = []
    for line_id, start in raw_starts.items():
        if not isinstance(line_id, str) or _ID.fullmatch(line_id) is None:
            raise InvalidArgumentsError("dialogue.set_timing starts 包含非法 DialogueLine ID。")
        if (
            isinstance(start, bool)
            or not isinstance(start, int | float)
            or not isfinite(start)
            or start < 0
        ):
            raise InvalidArgumentsError("dialogue.set_timing starts 必须是非负有限秒数。")
        starts.append((line_id, float(start)))
    duration = value["duration_seconds"]
    if (
        isinstance(duration, bool)
        or not isinstance(duration, int | float)
        or not isfinite(duration)
        or duration < 0.2
    ):
        raise InvalidArgumentsError("dialogue.set_timing duration_seconds 不合法。")
    return DialogueTimingUpdate(tuple(scene_ids), segment_id, tuple(starts), float(duration))


@dataclass(frozen=True, slots=True)
class DialogueCandidateSelection:
    dialogue_line_id: str
    generation_id: str | None = None
    asset_id: str | None = None
    mix_starts: tuple[tuple[str, float], ...] | None = None


def parse_dialogue_candidate_selection(value: object) -> DialogueCandidateSelection:
    fields = require_fields(
        "dialogue.select_candidate.arguments",
        value,
        {"dialogue_line_id"},
        {"generation_id", "asset_id", "mix_starts"},
        error=InvalidArgumentsError,
    )
    if len(fields) != 2:
        raise InvalidArgumentsError(
            "对白选择必须且只能给出 generation_id 或 asset_id 或 mix_starts。"
        )
    if "mix_starts" in fields:
        starts = fields["mix_starts"]
        if (
            not isinstance(starts, dict)
            or len(starts) < 2
            or any(
                not isinstance(k, str)
                or not _ID.fullmatch(k)
                or type(v) not in (int, float)
                or v < 0
                or (isinstance(v, int) and v.bit_length() > 1023)
                or not isfinite(v)
                for k, v in starts.items()
            )
        ):
            raise InvalidArgumentsError("mix_starts 必须按每个声部 target_id 给出非负有限秒数。")
        fields = {**fields, "mix_starts": tuple((k, float(v)) for k, v in starts.items())}
    for key, item in fields.items():
        if key == "mix_starts":
            continue
        if not isinstance(item, str) or _ID.fullmatch(item) is None:
            raise InvalidArgumentsError(f"dialogue.select_candidate {key} 不合法。")
    return DialogueCandidateSelection(**fields)
