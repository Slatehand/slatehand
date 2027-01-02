"""有限生产工具的完整输入 schema 与固定 HTTP 命令翻译；无 Core/Store 依赖。"""

from functools import reduce
from operator import or_
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, create_model, model_validator

ID = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
IDs = Annotated[list[ID], Field(max_length=100)]
Targets = Annotated[list[ID], Field(min_length=1, max_length=100)]
Text = Annotated[str, Field(max_length=20000)]
# 与 Core 的 generation.dismiss 上限一致（测试守护）；MCP 进程不导入 Core。
DISMISS_MAX_TARGETS = 20
# 与 Core 的 IMAGE_ASPECT_RATIOS 一致（测试守护）；MCP 进程不导入 Core。
AspectRatio = Literal[
    "16:9",
    "9:16",
    "2:1",
    "1:2",
    "1:1",
    "3:2",
    "2:3",
    "4:3",
    "3:4",
    "5:4",
    "4:5",
    "21:9",
    "9:21",
    "3:1",
    "1:3",
]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Request(Strict):
    project_id: ID
    expected_revision: Annotated[int, Field(ge=1)]
    idempotency_key: Annotated[str, Field(min_length=1, max_length=200)]


class ReadRequest(Strict):
    project_id: ID
    expected_revision: Annotated[int, Field(ge=1)] | None = None
    idempotency_key: Annotated[str, Field(min_length=1, max_length=200)] = "read"


class AudioTrim(Request):
    asset_id: ID
    start_seconds: Annotated[float, Field(ge=0, allow_inf_nan=False)]
    end_seconds: Annotated[float, Field(gt=0, allow_inf_nan=False)]
    name: Annotated[str, Field(max_length=120)] | None = None


class ProjectExperienceAdd(Request):
    text: Annotated[str, Field(min_length=1, max_length=4000, pattern=r"\S")]


class ProjectExperienceUpdate(ProjectExperienceAdd):
    entry_id: ID


class ProjectExperienceDelete(Request):
    entry_id: ID


def object_model(name, properties, optional=()):
    return create_model(
        name,
        __base__=Strict,
        **{key: (value, None if key in optional else ...) for key, value in properties.items()},
    )


def operation(name, fields):
    return object_model(name, {"op": Literal[name], **fields})


# 说话者三选一：单个角色、临时说话者或多个齐声角色。
Dialogue = object_model(
    "Dialogue",
    {
        "id": ID | None,
        "character_id": ID | None,
        "chorus_character_ids": list[ID],
        "speaker_label": Annotated[str, Field(min_length=1, max_length=60, pattern=r"\S")] | None,
        "voice_description": Annotated[str, Field(min_length=1, max_length=500, pattern=r"\S")]
        | None,
        "text": Text,
        "delivery": Text,
    },
    optional=("id", "speaker_label", "voice_description", "chorus_character_ids"),
)
BoundaryReason = Literal[
    "model_constraint",
    "continuity_anchor",
    "control_boundary",
    "failure_cost",
]
Boundary = object_model("Boundary", {"reason": BoundaryReason, "continuity_instruction": Text})
segment_fields = {
    # 只要求不短于 0.2 秒；15 秒是 Agent 侧软约束（超过可能 OOM），Core 与适配层都不设上限。
    "duration_estimate_seconds": Annotated[float, Field(ge=0.2, allow_inf_nan=False)],
    "action": Text,
    "dialogue_lines": list[Dialogue],
    "boundary_from_previous": Boundary | None,
}
shot_fields = {
    "visible_character_ids": IDs,
    "composition": Text,
    "camera_movement": Text,
    "action": Text,
    "audio_direction": Text,
    "transition_in": str | None,
}
# 已有 Scene 内的 Segment 用已有 Shot ID 表达覆盖。
Segment = object_model(
    "Segment",
    {"shot_ids": Annotated[list[ID], Field(min_length=1, max_length=100)], **segment_fields},
)
# 随新 Scene 一起创建的 Segment 用新 shots 数组的序号表达覆盖。
NewSegment = object_model(
    "NewSegment",
    {
        "shot_indexes": Annotated[
            list[Annotated[int, Field(ge=0)]], Field(min_length=1, max_length=100)
        ],
        **segment_fields,
    },
)
Shot = object_model("Shot", shot_fields)
ShotFields = object_model("ShotFields", shot_fields, shot_fields)
scene_fields = {
    "title": Annotated[str, Field(min_length=1, max_length=300)],
    "summary": Annotated[str, Field(min_length=1, max_length=4000)],
    "setting": Annotated[str, Field(min_length=1, max_length=4000)],
}
SceneFields = object_model("SceneFields", scene_fields, scene_fields)
Language = Literal["zh", "en"]
RecipeParams = dict[str, dict[str, str | int | float | bool | list[float] | None]]
Seed = Annotated[int, Field(ge=0, le=2**63 - 1)]
NarrationTrackInput = object_model(
    "NarrationTrackInput",
    {
        "text": Annotated[str, Field(min_length=1, max_length=4000)],
        "seed": Seed,
        "recipe_params": RecipeParams,
    },
    ("recipe_params",),
)
# 两个键都必填，未选语言显式传 null。Core 按项目的 narration_languages 校验。
SceneNarrationCue = object_model(
    "SceneNarrationCue", {"zh": NarrationTrackInput | None, "en": NarrationTrackInput | None}
)
scene_insert_optional = {
    "driver": Literal["drama", "narration"],
    "shots": Annotated[list[Shot], Field(max_length=100)],
    "segments": Annotated[list[NewSegment], Field(max_length=100)],
    "narration_cue": SceneNarrationCue,
}
SceneInsert = object_model(
    "SceneInsert", {**scene_fields, **scene_insert_optional}, scene_insert_optional
)
SegmentFields = object_model(
    "SegmentFields",
    {"shot_ids": Annotated[list[ID], Field(min_length=1, max_length=100)], **segment_fields},
    ("shot_ids", *segment_fields),
)


# 新 Shot 必须同时说明它如何进入覆盖：并入已有 Segment，或新建一个只覆盖它的 Segment。
# 公开 schema 用 oneOf 发布二选一；定义名与其它 operation 一样取 wire name。
class _InsertShot(Strict):
    model_config = ConfigDict(
        json_schema_extra={
            "oneOf": [
                {
                    "required": ["attach_to_segment_id"],
                    "properties": {
                        "attach_to_segment_id": {"type": "string"},
                        "new_segment": {"type": "null"},
                    },
                },
                {
                    "required": ["new_segment"],
                    "properties": {
                        "new_segment": {"type": "object"},
                        "attach_to_segment_id": {"type": "null"},
                    },
                },
            ]
        },
    )

    op: Literal["insert_shot"]
    scene_id: ID
    after_shot_id: ID | None
    shot: Shot
    attach_to_segment_id: ID | None = None
    new_segment: NewSegment | None = None

    @model_validator(mode="after")
    def exact_coverage(self):
        if (self.attach_to_segment_id is None) == (self.new_segment is None):
            raise ValueError(
                "insert_shot 必须且只能给出 attach_to_segment_id 或 new_segment 之一。"
            )
        return self


InsertShot = create_model("insert_shot", __base__=_InsertShot)

ScriptOperation = reduce(
    or_,
    (InsertShot,)
    + tuple(
        operation(name, fields)
        for name, fields in {
            "update_scene_fields": {"scene_id": ID, "fields": SceneFields},
            "insert_scene": {"after_scene_id": ID | None, "scene": SceneInsert},
            "move_scene": {"scene_id": ID, "after_scene_id": ID | None},
            "delete_scene": {"scene_id": ID},
            "merge_adjacent_scenes": {"left_scene_id": ID, "right_scene_id": ID},
            "update_shot_fields": {"shot_id": ID, "fields": ShotFields},
            "delete_shot": {"scene_id": ID, "shot_id": ID},
            "update_segment_fields": {"segment_id": ID, "fields": SegmentFields},
            "insert_segment": {
                "scene_id": ID,
                "after_segment_id": ID | None,
                "segment": Segment,
            },
            "move_segment": {"scene_id": ID, "segment_id": ID, "after_segment_id": ID | None},
            "delete_segment": {"scene_id": ID, "segment_id": ID},
            "split_segment": {
                "segment_id": ID,
                "preserve_id": Literal["first", "second"],
                "first": Segment,
                "second": Segment,
            },
            "merge_adjacent_segments": {
                "left_segment_id": ID,
                "right_segment_id": ID,
                "preserve_id": Literal["left", "right"],
                "merged": Segment,
            },
        }.items()
    ),
)
CharacterReference = object_model(
    "CharacterReference",
    {"character_id": ID, "look_id": ID | None},
)
FrameFields = object_model(
    "FrameFields",
    {
        "prompt_text": Text,
        "visible_character_ids": IDs,
        # 本帧每个可见角色提交的角色卡参考图；空 asset_ids 表示不提交该角色图片。
        "character_references": list[CharacterReference],
        # 整体替换本帧参考的其它 Keyframe；只能引用已有选中图的 Keyframe。
        "reference_keyframe_ids": Annotated[list[ID], Field(max_length=4)],
        # 整体替换本帧参考的地点库普通图片条目 ID；只能引用已有选中图的条目。
        "reference_location_image_ids": Annotated[list[ID], Field(max_length=4)],
        # 建议本帧从视频抽帧获得（例如上一段视频尚未生成）；批量生图跳过它，单帧生成照常。
        "extraction_suggested": bool,
        # 建议本帧原样复用另一 Keyframe 的已选图（来源可尚未选图），null 取消；批量生图跳过它。
        "reuse_keyframe_id": ID | None,
    },
    (
        "prompt_text",
        "visible_character_ids",
        "character_references",
        "reference_keyframe_ids",
        "reference_location_image_ids",
        "extraction_suggested",
        "reuse_keyframe_id",
    ),
)
FrameOperation = reduce(
    or_,
    tuple(
        operation(name, fields)
        for name, fields in {
            "update_frame_fields": {"keyframe_id": ID, "fields": FrameFields},
            "set_activation": {"segment_id": ID, "start_enabled": bool, "end_enabled": bool},
            "set_aux_references": {"segment_id": ID, "asset_ids": IDs},
            "bind_slot": {"segment_id": ID, "slot": Literal["start", "end"], "keyframe_id": ID},
            "share_boundary": {
                "left_segment_id": ID,
                "right_segment_id": ID,
                "source_keyframe_id": ID | None,
                "expected_adjacency": Literal["cross_shot", "intra_shot"] | None,
            },
            "split_boundary": {
                "left_segment_id": ID,
                "right_segment_id": ID,
                "clone_side": Literal["left_end", "right_start"],
                "copy_selection": bool,
            },
        }.items()
    ),
)


# 地点操作：同一 patch 内新建项用局部 key 引用，Core 分配正式 ID；角度与上限由 Core 模型校验。
Ref = Annotated[str, Field(pattern=r"^(?:[0-9a-f]{32}|[a-z][a-z0-9_-]{0,63})$")]
Key = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")]
Degrees = Annotated[float, Field(allow_inf_nan=False)]
Name = Annotated[str, Field(min_length=1, max_length=200)]
KeyLight = object_model("KeyLight", {"description": Text})
location_fields = {
    "name": Name,
    "description": Text,
    "key_light": KeyLight | None,
}
LocationFields = object_model("LocationFields", location_fields, location_fields)
CaptureSource = object_model(
    "CaptureSource",
    {
        "panorama_image_id": Ref,
        "yaw_deg": Degrees,
        "pitch_deg": Degrees,
        "hfov_deg": Degrees,
    },
)
image_fields = {
    "name": Name,
    "kind": Literal["image", "panorama"],
    "description": Text,
    "prompt_text": Text,
    "reference_asset_ids": Annotated[list[ID], Field(max_length=5)],
    "source": CaptureSource | None,
}
ImageFields = object_model("ImageFields", image_fields, image_fields)
LocationOperation = reduce(
    or_,
    tuple(
        operation(name, fields)
        for name, fields in {
            "create_location": {
                "key": Key,
                "name": Name,
                "description": Text,
            },
            "update_location": {"location_id": Ref, "fields": LocationFields},
            "delete_location": {"location_id": ID},
            "upsert_fixture": {
                "location_id": Ref,
                "fixture": Ref,
                "name": Name,
                "description": Text,
            },
            "delete_fixture": {"location_id": Ref, "fixture_id": ID},
            "upsert_state": {"location_id": Ref, "state": Ref, "name": Name, "description": Text},
            "delete_state": {"location_id": Ref, "state_id": ID},
            "create_image": {"location_id": Ref, "key": Key, "fields": ImageFields},
            "update_image": {"image_id": Ref, "fields": ImageFields},
            "delete_image": {"image_id": ID},
            "bind_scene": {"scene_id": ID, "location_id": Ref | None, "state_id": Ref | None},
            "clear_image_selection": {"image_id": ID},
        }.items()
    ),
)


class ScriptEdit(Request):
    scene_ids: Targets
    operations: Annotated[
        list[Annotated[ScriptOperation, Field(discriminator="op")]],
        Field(min_length=1, max_length=100),
    ]
    # 已有对白只能显式删除：写入后消失却未列在这里的 DialogueLine 会让 Core 拒绝整个 patch。
    dialogue_removals: IDs = []


class FrameEdit(Request):
    operations: Annotated[
        list[Annotated[FrameOperation, Field(discriminator="op")]],
        Field(min_length=1, max_length=100),
    ]


class ReferenceImagePlan(Request):
    strict_keyframe: bool = Field(
        default=False,
        description="段内须复现该镜头构图和姿态时设 true，普通参考设 false。省略沿用已有用途。",
    )
    scene_ids: Targets
    segment_id: ID
    slot_index: Annotated[int, Field(ge=0, le=8, description="其他图片子卡片，0–8。")]
    prompt_text: Annotated[str, Field(min_length=1, max_length=18000, pattern=r"\S")]
    description: Annotated[str, Field(min_length=1, max_length=2000, pattern=r"\S")]
    visible_character_ids: IDs
    character_references: list[CharacterReference]
    reference_asset_ids: Annotated[list[ID], Field(max_length=5)]


class LocationEdit(Request):
    location_ids: IDs
    scene_ids: IDs
    operations: Annotated[
        list[Annotated[LocationOperation, Field(discriminator="op")]],
        Field(min_length=1, max_length=100),
    ]


# 引用库：角色卡、造型、造型图、参考音色与旁白身份；Core 分配 ID，同一 patch 新建项用局部 key 互引。
look_fields = {
    "name": Annotated[str, Field(min_length=1, max_length=100)],
    "appearance": Annotated[str, Field(min_length=1, max_length=2000)],
    "usage": Annotated[str, Field(min_length=1, max_length=1000)],
}
LookFields = object_model("LookFields", look_fields, look_fields)
NewLook = object_model("NewLook", {"key": Key, **look_fields})
VoiceDescription = Annotated[str, Field(max_length=500)]
Transcript = Annotated[str, Field(min_length=1, max_length=20000, pattern=r"\S")]
CharacterName = Annotated[str, Field(min_length=1, max_length=200, pattern=r"\S")]
character_fields = {
    "name": CharacterName,
    "visual_description": Annotated[str, Field(min_length=1, max_length=4000)] | None,
    "voice_description": VoiceDescription,
    "voice_reference_transcript": Transcript | None,
}
CharacterFields = object_model("CharacterFields", character_fields, character_fields)
narrator_voice_fields = {
    "voice_description": Annotated[str, Field(min_length=1, max_length=500, pattern=r"\S")],
    "voice_reference_transcript": Transcript | None,
}
NarratorVoiceFields = object_model(
    "NarratorVoiceFields", narrator_voice_fields, narrator_voice_fields
)
NarratorFields = object_model(
    "NarratorFields",
    {"name": CharacterName, "zh": NarratorVoiceFields, "en": NarratorVoiceFields},
    ("name", "zh", "en"),
)
ImageSource = Literal["generation", "asset"]
ReferenceOperation = reduce(
    or_,
    (
        operation(name, fields)
        for name, fields in {
            "add_character": {
                "key": Key,
                "name": CharacterName,
                "visual_description": character_fields["visual_description"],
                "voice_description": VoiceDescription,
                "looks": Annotated[list[NewLook], Field(max_length=8)],
            },
            "update_character": {"character_id": Ref, "fields": CharacterFields},
            "delete_character": {"character_id": ID},
            "add_look": {"character_id": Ref, "key": Key, **look_fields},
            "update_look": {"look_id": Ref, "fields": LookFields},
            "delete_look": {"look_id": ID},
            "select_look_image": {"look_id": Ref, "source": ImageSource, "source_id": ID},
            "clear_look_image": {"look_id": ID},
            "select_voice": {
                "character_id": Ref | None,
                "language": Language | None,
                "source": ImageSource,
                "source_id": ID,
                "transcript": Transcript | None,
            },
            "clear_voice": {"character_id": Ref | None, "language": Language | None},
            "update_narrator": {"fields": NarratorFields},
        }.items()
    ),
)


class ReferenceEdit(Request):
    operations: Annotated[
        list[Annotated[ReferenceOperation, Field(discriminator="op")]],
        Field(min_length=1, max_length=64),
    ]


narration_track_fields = {
    "text": Text,
    "recipe_params": RecipeParams,
    "seed": Seed,
}
NarrationTrackFields = object_model(
    "NarrationTrackFields", narration_track_fields, narration_track_fields
)
narration_fields = {
    "zh": NarrationTrackFields,
    "en": NarrationTrackFields,
    "clear_selected_audio": Annotated[
        Language | None,
        Field(
            default=None,
            description="指定 zh 或 en 时，只解除该语言对已选音频资产的引用。",
        ),
    ],
}
NarrationFields = object_model("NarrationFields", narration_fields, narration_fields)


class NarrationEdit(Request):
    scene_ids: Targets
    cue_id: ID
    fields: NarrationFields

    @model_validator(mode="after")
    def exact_action(self):
        supplied = self.fields.model_fields_set
        clear = self.fields.clear_selected_audio
        if clear is not None:
            if supplied != {"clear_selected_audio"}:
                raise ValueError("clear_selected_audio 只接受独立的语言解绑动作。")
        elif not supplied - {"clear_selected_audio"}:
            raise ValueError("旁白编辑至少需要一个字段。")
        for language in ("zh", "en"):
            track = getattr(self.fields, language)
            if language in supplied and (track is None or not track.model_fields_set):
                raise ValueError(f"fields.{language} 至少需要一个字段。")
        return self


class Generate(Request):
    kind: Literal[
        "narration",
        "dialogue",
        "keyframe",
        "reference_image",
        "video",
        "upscale",
        "look_sheet",
        "voice",
        "location_image",
        "panorama_capture",
        "frame_extraction",
    ]
    target_id: ID
    language: Annotated[
        Language | None,
        Field(
            description=(
                "旁白生成必填：zh 或 en，两种语言各自合成；voice 设计旁白音色时也必填，"
                "设计角色音色时省略。"
            )
        ),
    ] = None
    identity_asset_ids: Annotated[
        list[ID] | None,
        Field(
            max_length=4,
            description="仅 look_sheet（target_id 为造型 ID）：身份参考图 Asset，可为空列表。",
        ),
    ] = None
    prompt_text: Annotated[
        str | None,
        Field(
            min_length=1,
            max_length=20000,
            description="仅 look_sheet：完整设定图提示词，原样提交；省略时由 Core 编译。",
        ),
    ] = None
    voice_description: Annotated[
        str | None,
        Field(
            min_length=1,
            max_length=500,
            description="仅 voice（target_id 为角色卡或旁白身份 ID）：本次试听的音色描述。",
        ),
    ] = None
    sample_text: Annotated[
        str | None,
        Field(min_length=1, max_length=2000, description="仅 voice：试听朗读文本。"),
    ] = None
    seed: Annotated[
        int | None,
        Field(ge=0, le=2**32 - 1, description="仅 voice：起始 seed，省略为 42；Core 逐次递增。"),
    ] = None
    frame_index: Annotated[
        int | None,
        Field(
            ge=0,
            description=(
                "仅 frame_extraction（target_id 为 Segment 首帧 Keyframe ID）：上一段视频的帧号，"
                "范围 0-(N-1)；省略时 Core 取倒数第 5 帧。"
            ),
        ),
    ] = None

    @model_validator(mode="after")
    def kind_specific_fields(self):
        if self.kind == "narration" and self.language is None:
            raise ValueError("旁白生成必须指定 language（zh 或 en）。")
        if self.kind not in {"narration", "voice"} and self.language is not None:
            raise ValueError("只有旁白生成与旁白音色设计接受 language。")
        if (self.kind == "look_sheet") != (self.identity_asset_ids is not None):
            raise ValueError("只有 look_sheet 需要且必须提供 identity_asset_ids。")
        if self.kind != "look_sheet" and self.prompt_text is not None:
            raise ValueError("只有 look_sheet 接受 prompt_text。")
        voice = (self.voice_description, self.sample_text)
        if self.kind == "voice" and None in voice:
            raise ValueError("voice 必须提供 voice_description 与 sample_text。")
        if self.kind != "voice" and (voice != (None, None) or self.seed is not None):
            raise ValueError("只有 voice 接受 voice_description、sample_text 与 seed。")
        if self.kind != "frame_extraction" and self.frame_index is not None:
            raise ValueError("只有 frame_extraction 接受 frame_index。")
        return self


class GenerationAction(ReadRequest):
    # wait 只观察 Provider 状态，不受项目 revision 约束；cancel/retry/dismiss 是写入，仍需两者。
    action: Literal["wait", "cancel", "retry", "dismiss"]
    generation_ids: Targets

    @model_validator(mode="after")
    def one_target(self):
        if len(self.generation_ids) != len(set(self.generation_ids)):
            raise ValueError("Generation ID 不能重复。")
        if self.action != "wait":
            if self.action == "dismiss" and len(self.generation_ids) > DISMISS_MAX_TARGETS:
                raise ValueError(f"dismiss 一次至多 {DISMISS_MAX_TARGETS} 个目标。")
            if self.action in {"cancel", "retry"} and len(self.generation_ids) != 1:
                raise ValueError("cancel/retry 只接受 1 个目标。")
            if self.expected_revision is None or "idempotency_key" not in self.model_fields_set:
                raise ValueError(
                    "cancel/retry/dismiss 必须提供 expected_revision 与 idempotency_key。"
                )
        return self


class Batch(Request):
    kind: Literal["keyframe", "location", "video"]
    action: Literal["start", "continue"]
    target_ids: Targets | None = None
    run_id: ID | None = None
    scope: Literal["scene", "project"] | None = None
    scene_id: ID | None = None
    include_selected: bool | None = None

    @model_validator(mode="after")
    def exact(self):
        if self.kind == "video":
            if (
                self.action != "start"
                or self.target_ids is not None
                or self.run_id is not None
                or self.scope is None
                or (self.scope == "scene") != (self.scene_id is not None)
            ):
                raise ValueError("视频批次只支持 start，须指定 scope，scene 范围须提供 scene_id。")
            return self
        if self.scope is not None or self.scene_id is not None or self.include_selected is not None:
            raise ValueError("scope、scene_id 与 include_selected 只用于视频批次。")
        if self.target_ids is not None and len(self.target_ids) != len(set(self.target_ids)):
            raise ValueError("批次目标 ID 不能重复。")
        if (self.action == "start") != (self.target_ids is not None) or (
            self.action == "continue"
        ) != (self.run_id is not None):
            raise ValueError("start 只带目标，continue 只带原 batch_id 或 execution_run_id。")
        return self


class Unlock(Request):
    action: Literal["unlock_visual_production"]


class Assemble(Request):
    kind: Literal["animatic", "scene", "final"]
    scene_id: ID | None = None
    subtitle_mode: Literal["off", "separate", "burn"] | None = None

    @model_validator(mode="after")
    def exact(self):
        if (self.kind != "final") != (self.scene_id is not None):
            raise ValueError("Scene 装配须指定 Scene；全片装配不能带 Scene。")
        if self.kind != "scene" and self.subtitle_mode is not None:
            raise ValueError("只有 Scene 成片支持 subtitle_mode。")
        return self


class RunRead(ReadRequest):
    run_id: ID


class RunAction(Request):
    run_id: ID


class RequestRead(ReadRequest):
    request_key: Annotated[str, Field(min_length=1, max_length=200)]


class ProjectRead(ReadRequest):
    cursor: str | None = None
    limit: Annotated[int, Field(ge=1, le=100)] | None = None


class Candidates(ReadRequest):
    kind: Literal[
        "video_reference_image",
        "character_look_sheet",
        "character_voice",
        "narrator_voice",
        "narration_audio",
        "dialogue_audio",
        "location_image",
        "panorama_capture",
        "keyframe_image",
        "segment_video",
        "video_upscale",
        "video_seam_repair",
        "final_video",
        "scene_final_video",
        "scene_animatic",
    ]
    target_ids: Targets
    cursor: str | None = None
    limit: Annotated[int, Field(ge=1, le=100)] = 30


class KeyframeSelection(Request):
    keyframe_id: ID
    source: Literal["generation", "keyframe", "asset"] = Field(
        description=(
            "generation：本帧成功未隐藏的 keyframe_image 或抽帧候选；"
            "keyframe：另一 Keyframe 当前选中图，原样复用；asset：任一项目图片 Asset。"
        )
    )
    source_id: ID = Field(description="generation_id / 来源 keyframe_id / asset_id。")


class DialogueSelection(Request):
    dialogue_line_id: ID
    generation_id: ID | None = Field(
        default=None, description="该句成功、未隐藏的 dialogue_audio Generation。"
    )
    asset_id: ID | None = Field(default=None, description="本项目内带时长的 WAV Asset。")

    mix_starts: dict[ID, Annotated[float, Field(ge=0, allow_inf_nan=False, strict=True)]] | None = (
        Field(
            default=None,
            description=(
                "齐声对白用整句 ID 和各声部 target_id 到组内起点秒数的映射合成并采用。"
                "先用各声部 target_id 作为 dialogue_line_id 分别选音。"
            ),
        )
    )

    @model_validator(mode="after")
    def one_source(self):
        if (
            sum(value is not None for value in (self.generation_id, self.asset_id, self.mix_starts))
            != 1
        ):
            raise ValueError("必须且只能提供 generation_id 或 asset_id 或 mix_starts。")
        return self


class ReferenceImageSelection(Request):
    strict_keyframe: bool = Field(
        default=False,
        description="段内须复现该镜头构图和姿态时设 true，普通参考设 false。省略沿用已有用途。",
    )
    scene_ids: Targets
    segment_id: ID
    slot_index: Annotated[int, Field(ge=0, le=8, description="其他图片子卡片，0–8。")]
    source: Literal["generation", "keyframe", "asset", "remove"] = Field(
        description=(
            "generation：成功未隐藏的 Generation 产物（如本卡 video_reference_image 候选）；"
            "keyframe：该 Keyframe 当前选中图；asset：任一项目图片 Asset；remove：移除该卡图片。"
        )
    )
    source_id: ID | None = Field(
        default=None,
        description="generation_id / keyframe_id / asset_id；remove 时省略。",
    )
    description: Annotated[
        str,
        Field(
            max_length=2000,
            description="这张图实际画了什么、在视频中参考什么；留空沿用已绑定说明或本卡规划的参考用途。",
        ),
    ] = ""

    @model_validator(mode="after")
    def exact(self):
        if (self.source == "remove") != (self.source_id is None):
            raise ValueError("remove 不带 source_id，其它来源必须给 source_id。")
        return self


class LocationImageSelection(Request):
    image_id: ID = Field(description="地点图片条目 ID（普通图、全景图或全景取景子图）。")
    asset_id: ID = Field(
        description=(
            "要采用的图片 Asset：该条目成功未隐藏候选的 output_asset.id（list_candidates），"
            "或任一项目图片 Asset；全景取景子图只接受自己的裁切候选。"
        )
    )


AlarmMessage = Annotated[
    str,
    Field(
        min_length=1,
        max_length=200,
        pattern=r"\S",
        description="对话框里给用户看的一句话：做完了什么、失败在哪或需要用户决定什么。",
    ),
]


class Alarm(ReadRequest):
    message: AlarmMessage


class VideoSeamGeneration(Request):
    scene_id: ID
    right_segment_id: ID


class VideoSeamSelection(VideoSeamGeneration):
    generation_id: ID | None


class VideoCandidateSelection(Request):
    scene_id: ID
    segment_id: ID
    asset_id: ID | None


class VideoRecipe(Request):
    scene_ids: Targets
    segment_id: ID
    recipe_id: Annotated[str, Field(min_length=1, max_length=128)]


class DialogueTiming(Request):
    scene_ids: Targets
    segment_id: ID
    starts: dict[ID, Annotated[float, Field(ge=0, allow_inf_nan=False)]] = Field(
        description=(
            "逐句发声起点（秒）；键为 dialogue_line_id，键本身不含引号或空白；"
            "必须覆盖该 Segment 全部对白。"
        ),
        json_schema_extra={"additionalProperties": False},
    )
    duration_seconds: Annotated[float, Field(ge=0.2, allow_inf_nan=False)]


MODELS = {
    "edit_script": ScriptEdit,
    "edit_narration": NarrationEdit,
    "edit_keyframes": FrameEdit,
    "edit_locations": LocationEdit,
    "edit_references": ReferenceEdit,
    "generate_media": Generate,
    "manage_generation": GenerationAction,
    "media_batch": Batch,
    "unlock_production": Unlock,
    "assemble_media": Assemble,
    "read_run": RunRead,
    "cancel_run": RunAction,
    "read_request": RequestRead,
    "read_human_handoff": ProjectRead,
    "read_workflow_state": ProjectRead,
    "list_candidates": Candidates,
    "select_keyframe_candidate": KeyframeSelection,
    "select_dialogue_candidate": DialogueSelection,
    "select_reference_image": ReferenceImageSelection,
    "select_location_image": LocationImageSelection,
    "set_video_recipe": VideoRecipe,
    "set_dialogue_timing": DialogueTiming,
    "trim_audio": AudioTrim,
    "save_reference_image_plan": ReferenceImagePlan,
    "ring_alarm": Alarm,
    "add_project_experience": ProjectExperienceAdd,
    "update_project_experience": ProjectExperienceUpdate,
    "delete_project_experience": ProjectExperienceDelete,
}
DESCRIPTIONS = {
    name: description
    for name, description in zip(
        MODELS,
        (
            "局部脚本类型化编辑，Core分配新ID；保留已有对白须回传其id，"
            "删除已有对白须经用户确认后把id列入dialogue_removals。",
            "局部更新旁白正文/参数，或解除当前音频引用；不自动生成。",
            "更新 Keyframe 计划/辅助图/边界，不生成。",
            "编辑地点语义、独立图片条目与可选Scene关系；新建项以key互引；"
            "采用图片候选用 select_location_image。",
            "编辑已建立的引用库：增删改角色卡与造型、选定或取消造型图、选定或取消参考音色、"
            "修改旁白身份；同一 patch 新建项以 key 互引；不生成。",
            "生成明确授权的图片、音频或视频候选，或执行一次全景取景；"
            "kind=voice 为角色卡或旁白某语言设计参考音色试听候选；"
            "其他图片用 kind=reference_image，target_id 为 reference_image_plans 中的规划 ID；"
            "kind=frame_extraction 从上一 Segment 当前视频抽一帧作为该首帧候选"
            "（默认倒数第 5 帧）；不自动选择。",
            "观察/取消/重试/隐藏指定 Generation。用户要求等到完成且 wait_again=true 时续调 wait。"
            "清理候选用 dismiss，可一次传多个 generation_ids，只隐藏未被采用或引用的候选。",
            "视频批量前按 keyframe_review 复查镜头。按授权范围成套生成。"
            "keyframe 波次或 location 成套参考图可用 continue "
            "和原批次 ID 继续。video 用 start，scope=scene 并传 scene_id 或 scope=project；"
            "默认跳过已有选中视频的 Segment，include_selected=true 也为它们生成新候选。"
            "返回接受的 Generation ID 和跳过原因，保留已有候选和选择。",
            "解锁视觉生产，只建首尾空卡与视频计划。按 keyframe 契约判断镜头需求。",
            "提交Scene Animatic、Scene成片或全片装配，不自动批准。",
            "只读指定run状态。",
            "显式取消指定领域run。",
            "按原请求key恢复本caller的应用回执。",
            "读取人类审核入口与Core允许动作，不授予人类权限。",
            "读取主流程阶段、必需下一步、可选准备和阻塞原因；按技术目标和镜头复查提示推进。",
            "分页核对同一 revision 下指定目标的 candidate_count，只计 reviewable=true、"
            "未隐藏且有有效 output_asset 的候选。为空时检查依赖，版本变化先重读 workflow。",
            "为一个 Keyframe 选定图片，成为后续生成与引用的选中图："
            "本帧候选（keyframe_image 或抽帧）、另一 Keyframe 当前选中图（原样复用）"
            "或任一项目图片 Asset；选前用 read_media_input 看图；人类可随时改选。",
            "为一句对白选用 WAV。generation_id 采用本句候选，asset_id 复用项目音频。"
            "可用 read_story 的 selection 扩展寻找其他对白的已选 Asset。"
            "换选会清空该 Segment 全部发声起点，之后用 set_dialogue_timing 重新校准。",
            "把一张项目图片选入 Segment 其他图片的 slot_index 卡片（成为实际视频输入），或移除；"
            "来源可为生成候选、关键帧已选图或任一项目图片 Asset，选前用 read_media_input 看图；"
            "已启用的首尾帧不能重复选入；人类可随时改选。",
            "为一张地点图片条目采用图片，成为 Keyframe 可参考的地点图："
            "该条目成功未隐藏的 location_image / panorama_capture 候选产物，或任一项目图片 Asset；"
            "全景条目须是 2:1 等距柱状全景；选前用 read_media_input 看图；人类可随时改选。",
            "设置单Segment视频模式，不生成。",
            "按已选对白 WAV 的真实时长设置逐句发声起点与 Segment 视频时长。",
            "从项目 WAV 截取一段，name 可选，保留原件和已有选择。"
            "用 read_details(kind=audio_assets) 找源，回执 data.output_asset 给出实际名称和 ID。"
            "相同内容复用原资产。",
            "新建或编辑一个 Segment 的其他图片规划，slot_index 为 0–8；"
            "可规划任意画面内容，不限角色或地点，无时间位置；不生成、不选择。"
            "用 read_story 的 selection/keyframe 扩展读取 video_inputs 中的规划 ID 和实际绑定。",
            "像闹钟一样叫用户回来：在 Core 主机上循环响提示音并弹出带 message 的对话框，"
            "用户点“知道了”或 2 分钟后停止；不改项目。长线任务完成、失败或需要用户决定时，"
            "在结束本轮回复前调用。",
            "按用户要求将一条教训或原则添加到当前项目的「项目经验」板。"
            "用 read_details(kind=project_experience) 查看已有条目。",
            "按用户要求修改当前项目的一条经验。"
            "用 read_details(kind=project_experience) 取得条目 ID。",
            "按用户要求删除当前项目的一条经验。"
            "用 read_details(kind=project_experience) 取得条目 ID。",
        ),
        strict=True,
    )
}
MODELS.update(
    {
        "generate_seam_repair": VideoSeamGeneration,
        "select_seam_repair": VideoSeamSelection,
        "select_video_candidate": VideoCandidateSelection,
    }
)
DESCRIPTIONS.update(
    {
        "generate_seam_repair": (
            "用 read_details(kind=video_seams) 按 Scene 定位边界。用右侧 Segment ID 提交接缝候选，"
            "返回 Generation ID；用 manage_generation 等待。"
        ),
        "select_seam_repair": (
            "显式采用同一接缝的完成候选，下一次 Scene 装配才回贴。"
            "generation_id=null 撤下当前补片；选前用 preview_seam_repair 查看。"
        ),
        "select_video_candidate": (
            "用 list_candidates(kind=segment_video) 查该 Segment 的成功可用候选，"
            "传产物 asset_id 选用。"
            "asset_id=null 清除视频及超分选择。换片会使基于旧素材的接缝采用失效。"
        ),
    }
)


def translate(name, request):
    args = request.model_dump(
        exclude={"project_id", "expected_revision", "idempotency_key"}, exclude_unset=True
    )
    if isinstance(request, LocationEdit):
        args["scope"] = {key: args.pop(key) for key in ("location_ids", "scene_ids")}
    elif "scene_ids" in args:
        args["scope"] = {"scene_ids": args.pop("scene_ids")}
    if isinstance(request, Alarm):
        return "alarm.ring", {"message": request.message}
    if isinstance(request, KeyframeSelection):
        source = args.pop("source")
        key = {"generation": "generation_id", "keyframe": "source_keyframe_id"}.get(
            source, "asset_id"
        )
        args[key] = args.pop("source_id")
        return "keyframe.select_candidate", args
    if isinstance(request, DialogueSelection):
        return "dialogue.select_candidate", {
            key: value for key, value in args.items() if value is not None
        }
    if isinstance(request, VideoCandidateSelection):
        target = {"scope": {"scene_ids": [request.scene_id]}, "segment_id": request.segment_id}
        if request.asset_id is None:
            return "video.clear_selection", target
        return "video.select_candidate", {**target, "asset_id": request.asset_id}
    if isinstance(request, ReferenceImageSelection):
        source = args.pop("source")
        source_id = args.pop("source_id", None)
        key = {"generation": "generation_id", "keyframe": "keyframe_id"}.get(source, "asset_id")
        args[key] = source_id
        args.setdefault("description", "")
        return "video.select_reference_image", args
    if isinstance(request, NarrationEdit):
        if request.fields.clear_selected_audio is not None:
            args.pop("fields")
            args["language"] = request.fields.clear_selected_audio
            return "narration.clear_selection", args
        args["fields"].pop("clear_selected_audio", None)
    direct = {
        "edit_script": "script.apply_operations",
        "edit_narration": "narration.update_cue",
        "edit_keyframes": "keyframe.apply_operations",
        "edit_locations": "location.apply_operations",
        "edit_references": "reference.apply_operations",
        "read_run": "run.get_status",
        "cancel_run": "run.cancel",
        "read_request": "project.get_request",
        "add_project_experience": "project.add_experience",
        "update_project_experience": "project.update_experience",
        "delete_project_experience": "project.delete_experience",
        "read_human_handoff": "project.get_handoff",
        "read_workflow_state": "project.get_workflow_state",
        "list_candidates": "project.list_candidates",
        "set_video_recipe": "video.set_recipe",
        "set_dialogue_timing": "dialogue.set_timing",
        "trim_audio": "asset.trim_audio",
        "generate_seam_repair": "video.generate_seam_repair",
        "select_seam_repair": "video.select_seam_repair",
        "save_reference_image_plan": "video.save_reference_image_plan",
        "select_location_image": "location.select_image",
    }
    if name in direct:
        return direct[name], args
    if isinstance(request, Generate):
        command, target = {
            "narration": ("narration.generate", "cue_id"),
            "dialogue": ("dialogue.generate", "dialogue_line_id"),
            "keyframe": ("keyframe.generate", "keyframe_id"),
            "reference_image": ("video.generate_reference_image", "image_id"),
            "video": ("video.generate", "segment_id"),
            "upscale": ("video.upscale", "segment_id"),
            "look_sheet": ("reference.generate_look_sheet", "look_id"),
            "voice": ("reference.design_voice", "target_id"),
            "location_image": ("location.generate_image", "image_id"),
            "panorama_capture": ("location.capture_panorama", "image_id"),
            "frame_extraction": ("keyframe.extract_frame", "keyframe_id"),
        }[request.kind]
        if request.kind == "narration":
            return command, {target: request.target_id, "language": request.language}
        if request.kind == "look_sheet":
            return command, {
                target: request.target_id,
                "identity_asset_ids": request.identity_asset_ids,
                **({} if request.prompt_text is None else {"prompt_text": request.prompt_text}),
            }
        if request.kind == "voice":
            return command, {
                target: request.target_id,
                "language": request.language,
                "voice_description": request.voice_description,
                "sample_text": request.sample_text,
                **({} if request.seed is None else {"seed": request.seed}),
            }
        if request.kind == "frame_extraction" and request.frame_index is not None:
            return command, {target: request.target_id, "frame_index": request.frame_index}
        return command, {target: request.target_id}
    if isinstance(request, GenerationAction):
        return f"generation.{request.action}", (
            {"generation_ids": request.generation_ids}
            if request.action in {"wait", "dismiss"}
            else {"generation_id": request.generation_ids[0]}
        )
    if isinstance(request, Batch):
        if request.kind == "video":
            return "video.generate_batch", {
                "scope": request.scope,
                "include_selected": request.include_selected is True,
                **({} if request.scene_id is None else {"scene_id": request.scene_id}),
            }
        commands = {
            "keyframe": ("keyframe.generate_batch", "keyframe.continue_batch"),
            "location": ("location.generate_set", "location.generate_set"),
        }[request.kind]
        return (
            (commands[0], {"target_ids": request.target_ids})
            if request.action == "start"
            else (commands[1], {"run_id": request.run_id})
        )
    if isinstance(request, Unlock):
        return "visual_production.unlock", {}
    if isinstance(request, Assemble):
        return {
            "animatic": "animatic.generate_scene",
            "scene": "final.assemble_scene",
            "final": "final.assemble",
        }[request.kind], (
            {}
            if request.kind == "final"
            else {
                "scene_id": request.scene_id,
                **(
                    {"subtitle_mode": request.subtitle_mode}
                    if request.subtitle_mode is not None
                    else {}
                ),
            }
        )
    raise ValueError("未开放该生产工具。")
