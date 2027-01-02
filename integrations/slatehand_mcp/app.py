"""公开受控业务工具；MCP 协议生命周期交给官方 SDK。"""

import asyncio
import copy
import hashlib
import json
import os
import stat
from pathlib import Path
from typing import Annotated, Literal

from mcp.server import Server
from mcp.types import AudioContent, CallToolResult, ImageContent, ListToolsResult, TextContent, Tool
from pydantic import Field, ValidationError, model_validator

from slatehand_contracts import footage

from .argument_errors import rule_issue, summary, validation_issues
from .bridge import CoreBridge
from .media import (
    MEDIA_DESCRIPTION,
    MEDIA_INSTRUCTION,
    MediaInput,
    SeamPreview,
    read_media,
    read_seam_preview,
)
from .playground_tools import (
    PLAYGROUND_DESCRIPTIONS,
    PLAYGROUND_MODELS,
    PLAYGROUND_TOOL_NAMES,
    generate_read_key,
    translate_playground,
)
from .production_tools import (
    DESCRIPTIONS,
    DISMISS_MAX_TARGETS,
    ID,
    MODELS,
    ProjectRead,
    ReadRequest,
    Request,
    Strict,
    translate,
)


def _consistency_instruction() -> str:
    """与 skills/consistency_instruction.md 同一份说明，不在 MCP 里另写一份。"""
    path = (
        Path(__file__).resolve().parents[2]
        / "core/director_proposals/skills/consistency_instruction.md"
    )
    return path.read_text(encoding="utf-8").strip()


class MediaRead(ReadRequest, MediaInput):
    pass


class Read(ReadRequest):
    level: Literal["outline", "scene", "shot", "segment"]
    scene_ids: list[ID] = Field(
        default_factory=list,
        max_length=100,
        description="scene/shot/segment 必填的 Scene scope；outline 不接受非空值。",
    )
    ids: list[ID] = Field(
        default_factory=list,
        max_length=100,
        description="只用于可选过滤 shot/segment ID；outline/scene 不接受非空值。",
    )
    extensions: list[Literal["text", "selection", "dependencies", "video_prompt", "keyframe"]] = (
        Field(
            default_factory=list,
            description="video_prompt/keyframe 专业扩展只允许 segment level；"
            "Segment 的 selection/keyframe/video_prompt 扩展同时给出 video_inputs，"
            "含其他图片规划与绑定。",
        )
    )
    cursor: str | None = None
    parent_id: ID | None = Field(
        default=None,
        description="只用于 segment level，值必须是 scene_ids scope 内的 Scene ID。",
    )
    limit: Annotated[int, Field(ge=1, le=100)] = 20

    @model_validator(mode="after")
    def level_contract(self):
        for values, label in (
            (self.scene_ids, "scene_ids"),
            (self.ids, "ids"),
            (self.extensions, "extensions"),
        ):
            if len(values) != len(set(values)):
                raise ValueError(f"read_story {label} 不能重复。")
        if self.level == "outline":
            if self.scene_ids or self.ids or self.parent_id is not None:
                raise ValueError("outline 只接受项目 scope。")
        else:
            if not self.scene_ids:
                raise ValueError("详情层级必须指定非空 scene_ids。")
            if self.level == "scene" and self.ids:
                raise ValueError("scene level 只使用 scene_ids，不接受 ids。")
            if self.level != "segment" and self.parent_id is not None:
                raise ValueError("parent_id 只接受 Segment 的 Scene 父节点。")
        if self.level != "segment" and set(self.extensions) & {"video_prompt", "keyframe"}:
            raise ValueError("专业 Prompt 扩展只接受 segment level。")
        return self


class StoryLocationRead(ReadRequest):
    location: Annotated[
        str,
        Field(
            min_length=1,
            max_length=120,
            description=(
                "人类可读定位：“场景 3”“场景 3－镜头 2”或“场景 3－片段 4”（片段在场景内编号）。"
            ),
        ),
    ]


class DetailsRead(ReadRequest):
    kind: Literal[
        "keyframe",
        "location",
        "location_image",
        "character",
        "director_plan",
        "project_experience",
        "audio_assets",
        "video_seams",
    ]
    ids: list[ID] | None = Field(
        default=None,
        min_length=1,
        max_length=20,
        description=(
            "director_plan、project_experience、audio_assets 不带 ids；"
            "video_seams 填 Scene ID；其它 kind 填目标 ID。"
        ),
    )
    cursor: str | None = Field(
        default=None,
        description="详情超过单次响应预算时返回的续读游标。",
    )

    @model_validator(mode="after")
    def ids_contract(self):
        if (self.kind in {"director_plan", "project_experience", "audio_assets"}) != (
            self.ids is None
        ):
            raise ValueError(
                "director_plan、project_experience、audio_assets 不带 ids；其它 kind 必须给出 ids。"
            )
        return self


WorksetCapability = Literal[
    "reference_library", "script", "location", "narration", "keyframe", "video_prompt"
]
# 契约另含只读的 song_prompt（没有工作集与 proposal）。
Capability = Literal[
    "reference_library",
    "script",
    "location",
    "narration",
    "keyframe",
    "video_prompt",
    "song_prompt",
]
# 只接受当前项目 scope 的专业能力（不带 scene_ids / target_ids）。
PROJECT_CAPABILITIES = frozenset({"reference_library", "script", "location"})

ProposalAction = Literal["request", "get", "submit", "reject", "cancel"]
PROPOSAL_ACTION_FIELDS = {
    "request": frozenset({"raw_user_instruction"}),
    "get": frozenset({"request_id"}),
    "submit": frozenset({"request_id", "proposal"}),
    "reject": frozenset({"request_id", "reason"}),
    "cancel": frozenset({"request_id"}),
}
PROPOSAL_VALUE_FIELDS = frozenset({"raw_user_instruction", "request_id", "proposal", "reason"})
PLANNING_VALUE_FIELDS = frozenset({"scene_ids", "target_ids"})
ProposalText = Annotated[str, Field(min_length=1, max_length=20000, pattern=r"\S")]
_MAX_PROPOSAL_SOURCE_BYTES = 1024 * 1024


class ProposalSource(Strict):
    """固定工作区文件引用；路径由 request_id 推导，不接受模型提供路径。"""

    kind: Literal["workspace_json"]
    byte_count: Annotated[int, Field(ge=2, le=_MAX_PROPOSAL_SOURCE_BYTES)]
    sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


def proposal_fields(name: str, action: ProposalAction) -> set[str]:
    expected = set(PROPOSAL_ACTION_FIELDS[action])
    if action == "request" and name == "keyframe_proposal":
        expected |= {"scene_ids", "target_ids"}
    return expected


def supplied_proposal_fields(request: "Proposal") -> set[str]:
    """Treat connector-inflated inactive nulls as omitted, never as action values."""
    candidates = request.model_fields_set & (PROPOSAL_VALUE_FIELDS | PLANNING_VALUE_FIELDS)
    return {field for field in candidates if getattr(request, field) is not None}


class ContractRead(ReadRequest):
    resource_names: list[str] | None = Field(default_factory=lambda: ["SKILL.md"])

    capability: Capability
    if_hash: str | None = Field(
        default=None,
        pattern=r"^[0-9a-f]{64}$",
        description="上次读取返回的契约 content hash；未变化时只返回 unchanged。",
    )
    include: list[Literal["consistency-review"]] = Field(
        default_factory=list,
        max_length=1,
        description="显式附带共享 consistency-review 资源；默认为空。",
    )
    cursor: str | None = Field(
        default=None,
        description="超过 Agent 响应预算时返回的 query/content-bound 续读游标。",
    )
    page_bytes: Annotated[int, Field(ge=4096, le=61440)] = 61440


class SubmitProposal(Request):
    """统一 proposal 入口；payload 按 action 提供字段，运行时按对应 Proposal 模型严格校验。"""

    capability: Literal["script", "reference_library", "location", "keyframe"]
    payload: dict[str, object]


class WorksetRead(ReadRequest):
    fact_keys: list[str] | None = None
    keyframe_context: Literal["target", "scene"] | None = None

    capability: WorksetCapability
    if_hash: str | None = Field(
        default=None,
        pattern=r"^[0-9a-f]{64}$",
        description="上次读取返回的 workset content hash；未变化时只返回 unchanged。",
    )
    cursor: str | None = Field(
        default=None,
        description="超过 Agent 响应预算时返回的 query/content-bound 续读游标。",
    )
    page_bytes: Annotated[int, Field(ge=4096, le=61440)] = 61440
    scene_ids: list[ID] = Field(default_factory=list, max_length=100)
    target_ids: list[ID] | None = Field(default=None, min_length=1, max_length=100)

    @model_validator(mode="after")
    def capability_contract(self):
        if len(self.scene_ids) != len(set(self.scene_ids)) or (
            self.target_ids is not None and len(self.target_ids) != len(set(self.target_ids))
        ):
            raise ValueError("workset scope/target_ids 不能重复。")
        if self.keyframe_context is not None and (
            self.capability != "keyframe" or not self.target_ids
        ):
            raise ValueError("keyframe_context 仅用于带 target_ids 的 keyframe 读取。")
        if self.capability in PROJECT_CAPABILITIES:
            if self.scene_ids or self.target_ids is not None:
                raise ValueError("项目级专业能力不接受 scene_ids 或 target_ids。")
        elif not self.scene_ids:
            raise ValueError("旁白、Keyframe 和视频提示词工作集必须指定 scene_ids。")
        if self.capability == "video_prompt" and (
            self.target_ids is None or len(self.target_ids) != 1
        ):
            raise ValueError("视频提示词工作集必须指定一个 Segment。")
        return self


class Proposal(Request):
    action: ProposalAction
    raw_user_instruction: ProposalText | None = None
    request_id: ID | None = None
    proposal: dict[str, object] | None = None
    reason: ProposalText | None = None

    @model_validator(mode="after")
    def exact_action_fields(self):
        expected = PROPOSAL_ACTION_FIELDS[self.action]
        supplied = supplied_proposal_fields(self) & PROPOSAL_VALUE_FIELDS
        if supplied != expected:
            raise ValueError("proposal 参数必须与 action 严格匹配。")
        return self


class PlanningProposal(Proposal):
    scene_ids: list[ID] | None = Field(default=None, min_length=1, max_length=100)
    target_ids: list[ID] | None = Field(
        default=None,
        min_length=1,
        max_length=100,
        description="规划的 Segment ID；可读取所属完整 Scene 作上下文，只合并目标 Segment。",
    )

    @model_validator(mode="after")
    def exact_action_fields(self):
        super().exact_action_fields()
        if self.action == "request":
            supplied = supplied_proposal_fields(self) & PLANNING_VALUE_FIELDS
            if supplied != frozenset({"scene_ids", "target_ids"}):
                raise ValueError("规划请求必须有 Scene scope 与对应规划选项。")
        elif supplied_proposal_fields(self) & PLANNING_VALUE_FIELDS:
            raise ValueError("后续动作只使用原始 request_id，不接受替换 scope。")
        return self


class VideoBinding(Strict):
    strict_keyframe: bool = False
    asset_id: ID
    description: Annotated[str, Field(max_length=2000)] | None


class VideoRecipeInputs(Strict):
    """与工作集 recipe_inputs 同形；Core 按槽位、按键合并，只需给出要改的部分。"""

    bindings: dict[str, list[VideoBinding]] = Field(default_factory=dict)
    params: dict[str, object] = Field(default_factory=dict)


class VideoPrompt(Request):
    scene_ids: list[ID] = Field(min_length=1, max_length=100)
    segment_id: ID
    prompt_text: Annotated[str, Field(max_length=20000)]
    recipe_inputs: VideoRecipeInputs | None = None
    attach_dialogue_audio: bool = False


class KeyframePrompt(Request):
    keyframe_id: ID
    prompt_text: Annotated[str, Field(max_length=10000)]


def _non_null_property(value: dict[str, object]) -> dict[str, object]:
    """Reuse the Pydantic field schema while removing its optional null branch."""
    result = copy.deepcopy(value)
    alternatives = result.pop("anyOf", None)
    if isinstance(alternatives, list):
        alternatives = [item for item in alternatives if item.get("type") != "null"]
        if len(alternatives) == 1:
            title = result.get("title")
            result = {**alternatives[0], **({"title": title} if title else {})}
        else:
            result["anyOf"] = alternatives
    result.pop("default", None)
    return result


def tool_schema(name, model):
    schema = model.model_json_schema()
    if issubclass(model, Proposal):
        fields = set(model.model_fields) - set(Request.model_fields) - {"action"}
        schema["oneOf"] = []
        for action in ("request", "get", "submit", "reject", "cancel"):
            expected = proposal_fields(name, action)
            schema["oneOf"].append(
                {
                    "properties": {
                        "action": {"const": action},
                        **{
                            key: _non_null_property(schema["properties"][key])
                            for key in sorted(expected)
                        },
                        # Some native connectors materialize optional fields as
                        # null.  Inactive action fields may therefore be null,
                        # but never carry a value or reach Core translation.
                        **{key: {"type": "null"} for key in sorted(fields - expected)},
                    },
                    "required": ["action", *sorted(expected)],
                }
            )
    elif name == "submit_proposal":
        schema["oneOf"] = _submit_proposal_branches()
    elif name == "save_video_prompt":
        # 形状随 video_prompt 工作集的 recipe_inputs 下发；运行时模型仍严格校验。
        schema.pop("$defs")
        schema["properties"]["recipe_inputs"] = {"type": "object"}
    elif name == "read_story":
        schema["oneOf"] = _read_story_branches(schema)
    elif name == "read_professional_workset":
        schema["oneOf"] = _workset_branches(schema)
    elif name == "read_details":
        schema["oneOf"] = [
            {
                "properties": {
                    "kind": {"enum": ["director_plan", "project_experience", "audio_assets"]},
                    "ids": {"type": "null"},
                },
            },
            {
                "properties": {
                    "kind": {
                        "enum": [
                            "keyframe",
                            "location",
                            "location_image",
                            "character",
                            "video_seams",
                        ]
                    },
                    "ids": _array_property(schema, "ids", minimum=1, maximum=20),
                },
                "required": ["ids"],
            },
        ]
    elif name == "select_dialogue_candidate":
        sources = ("generation_id", "asset_id", "mix_starts")
        schema["oneOf"] = [
            {
                "properties": {
                    key: _non_null_property(schema["properties"][key])
                    if key == source
                    else {"type": "null"}
                    for key in sources
                },
                "required": [source],
            }
            for source in sources
        ]
    elif name == "manage_generation":
        many = _array_property(schema, "generation_ids", minimum=1, maximum=100)
        some = _array_property(schema, "generation_ids", minimum=1, maximum=DISMISS_MAX_TARGETS)
        one = _array_property(schema, "generation_ids", minimum=1, maximum=1)
        writes = ["expected_revision", "idempotency_key"]
        schema["oneOf"] = [
            {"properties": {"action": {"const": "wait"}, "generation_ids": many}},
            {
                "properties": {"action": {"const": "dismiss"}, "generation_ids": some},
                "required": writes,
            },
            {
                "properties": {"action": {"enum": ["cancel", "retry"]}, "generation_ids": one},
                "required": writes,
            },
        ]
    elif name == "media_batch":
        non_video = {
            "kind": {"enum": ["keyframe", "location"]},
            "scope": {"type": "null"},
            "scene_id": {"type": "null"},
            "include_selected": {"type": "null"},
        }
        video = {
            "kind": {"const": "video"},
            "action": {"const": "start"},
            "target_ids": {"type": "null"},
            "run_id": {"type": "null"},
        }
        schema["oneOf"] = [
            {
                "properties": {
                    **non_video,
                    "action": {"const": "start"},
                    "target_ids": _array_property(schema, "target_ids", minimum=1, maximum=100),
                    "run_id": {"type": "null"},
                },
                "required": ["target_ids"],
            },
            {
                "properties": {
                    **non_video,
                    "action": {"const": "continue"},
                    "target_ids": {"type": "null"},
                    "run_id": _non_null_property(schema["properties"]["run_id"]),
                },
                "required": ["run_id"],
            },
            {
                "properties": {
                    **video,
                    "scope": {"const": "scene"},
                    "scene_id": _non_null_property(schema["properties"]["scene_id"]),
                },
                "required": ["scope", "scene_id"],
            },
            {
                "properties": {
                    **video,
                    "scope": {"const": "project"},
                    "scene_id": {"type": "null"},
                },
                "required": ["scope"],
            },
        ]
    elif name == "assemble_media":
        scene_id = _non_null_property(schema["properties"]["scene_id"])
        schema["oneOf"] = [
            {
                "properties": {"kind": {"const": "scene"}, "scene_id": scene_id},
                "required": ["scene_id"],
            },
            {
                "properties": {
                    "kind": {"const": "animatic"},
                    "scene_id": scene_id,
                    "subtitle_mode": {"type": "null"},
                },
                "required": ["scene_id"],
            },
            {
                "properties": {
                    "kind": {"const": "final"},
                    "scene_id": {"type": "null"},
                    "subtitle_mode": {"type": "null"},
                }
            },
        ]
    return schema


def _submit_proposal_branches() -> list[dict[str, object]]:
    """按 capability × action 公开 payload 的完整字段，不引用未发布的旧工具。

    keyframe 的 request 必须带 scene_ids、target_ids；项目级 capability 不接受这两项。
    """
    schema = PlanningProposal.model_json_schema()
    source_schema = ProposalSource.model_json_schema()

    def payload(name: str) -> dict[str, object]:
        branches = []
        for action in ("request", "get", "submit", "reject", "cancel"):
            expected = sorted(proposal_fields(name, action))
            variants = [(expected, None)]
            if action == "submit":
                variants.append((["request_id", "proposal_source"], source_schema))
            for fields, proposal_source_schema in variants:
                properties: dict[str, object] = {"action": {"const": action}}
                for key in fields:
                    if key == "proposal_source":
                        properties[key] = proposal_source_schema
                        continue
                    value = _non_null_property(schema["properties"][key])
                    if key in PLANNING_VALUE_FIELDS:
                        value["uniqueItems"] = True
                    properties[key] = value
                if action == "submit":
                    inactive = "proposal_source" if proposal_source_schema is None else "proposal"
                    properties[inactive] = {"type": "null"}
                branches.append(
                    {
                        "additionalProperties": False,
                        "properties": properties,
                        "required": ["action", *fields],
                    }
                )
        return {"type": "object", "oneOf": branches}

    return [
        {
            "properties": {
                "keyframe_context": {"type": "null"},
                "capability": {"enum": sorted(PROJECT_CAPABILITIES)},
                "payload": payload("script_proposal"),
            }
        },
        {
            "properties": {
                "capability": {"const": "keyframe"},
                "payload": payload("keyframe_proposal"),
            }
        },
    ]


def _array_property(schema, name, *, minimum=None, maximum=None):
    value = _non_null_property(schema["properties"][name])
    value["uniqueItems"] = True
    if minimum is not None:
        value["minItems"] = minimum
    if maximum is not None:
        value["maxItems"] = maximum
    return value


def _extensions_property(schema, *, professional):
    value = _array_property(schema, "extensions")
    if not professional:
        value["items"]["enum"] = ["text", "selection", "dependencies"]
    return value


def _read_story_branches(schema):
    empty_scene_ids = _array_property(schema, "scene_ids", maximum=0)
    scoped_scene_ids = _array_property(schema, "scene_ids", minimum=1, maximum=100)
    empty_ids = _array_property(schema, "ids", maximum=0)
    optional_ids = _array_property(schema, "ids", maximum=100)
    base_extensions = _extensions_property(schema, professional=False)
    segment_extensions = _extensions_property(schema, professional=True)
    return [
        {
            "properties": {
                "level": {"const": "outline"},
                "scene_ids": empty_scene_ids,
                "ids": empty_ids,
                "parent_id": {"type": "null"},
                "extensions": base_extensions,
            }
        },
        {
            "properties": {
                "level": {"const": "scene"},
                "scene_ids": scoped_scene_ids,
                "ids": empty_ids,
                "parent_id": {"type": "null"},
                "extensions": base_extensions,
            },
            "required": ["scene_ids"],
        },
        {
            "properties": {
                "level": {"const": "shot"},
                "scene_ids": scoped_scene_ids,
                "ids": optional_ids,
                "parent_id": {"type": "null"},
                "extensions": base_extensions,
            },
            "required": ["scene_ids"],
        },
        {
            "properties": {
                "level": {"const": "segment"},
                "scene_ids": scoped_scene_ids,
                "ids": optional_ids,
                "extensions": segment_extensions,
            },
            "required": ["scene_ids"],
        },
    ]


def _workset_branches(schema):
    empty_scene_ids = _array_property(schema, "scene_ids", maximum=0)
    scoped_scene_ids = _array_property(schema, "scene_ids", minimum=1, maximum=100)
    target_ids = _array_property(schema, "target_ids", minimum=1, maximum=100)
    return [
        {
            "properties": {
                "keyframe_context": {"type": "null"},
                "capability": {"enum": sorted(PROJECT_CAPABILITIES)},
                "scene_ids": empty_scene_ids,
                "target_ids": {"type": "null"},
            }
        },
        {
            "properties": {
                "capability": {"const": "narration"},
                "keyframe_context": {"type": "null"},
                "scene_ids": scoped_scene_ids,
                "target_ids": target_ids,
            },
            "required": ["scene_ids"],
        },
        {
            "properties": {
                "capability": {"const": "keyframe"},
                "scene_ids": scoped_scene_ids,
                "target_ids": target_ids,
            },
            "required": ["scene_ids"],
            "if": {
                "properties": {"keyframe_context": {"type": "string"}},
                "required": ["keyframe_context"],
            },
            "then": {"required": ["target_ids"], "properties": {"target_ids": {"type": "array"}}},
        },
        {
            "properties": {
                "capability": {"const": "video_prompt"},
                "keyframe_context": {"type": "null"},
                "scene_ids": scoped_scene_ids,
                "target_ids": _array_property(schema, "target_ids", minimum=1, maximum=1),
            },
            "required": ["scene_ids", "target_ids"],
        },
    ]


def _response_text_blocks(result: dict[str, object]) -> list[TextContent]:
    """text 始终携带完整 JSON：只读 text 的客户端（如 AGY）不能退化成读不到数据。"""
    return [
        TextContent(type="text", text=json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    ]


def _arguments_error(
    issues: list[dict[str, object]], *, hint: str | None = None
) -> tuple[int, dict[str, object]]:
    """把 MCP 侧严格 schema 拒绝翻译成与工具调用一致的错误信封，逐项列出字段路径与原因。"""
    return (
        400,
        {
            "error": {
                "code": "invalid_arguments",
                "message": summary(issues) if hint is None else f"{summary(issues)} {hint}",
                "recoverable": True,
                "origin": "mcp_schema",
                "state_changed": False,
                "retry_policy": "fix_arguments_and_retry",
                "automatic_retry_allowed": False,
                "issues": issues,
                **({} if hint is None else {"hint": hint}),
            }
        },
    )


def _argument_issues(exc: ValueError, arguments: object) -> list[dict[str, object]]:
    if isinstance(exc, ValidationError):
        return validation_issues(exc, arguments)
    return [rule_issue(str(exc))]


_COMPACT_OPERATION_TOOLS = frozenset(
    {"edit_script", "edit_keyframes", "edit_locations", "edit_references"}
)
_PROPOSAL_CAPABILITY_TO_TOOL = {
    "script": "script_proposal",
    "reference_library": "reference_proposal",
    "location": "location_proposal",
    "keyframe": "keyframe_proposal",
}
_PROPOSAL_TOOL_PREFIX = {
    "script_proposal": "script",
    "reference_proposal": "reference",
    "location_proposal": "location",
}


def _prune_schema(value: object, *, property_names: bool = False) -> object:
    """去掉注解关键字；`properties` 下的键是字段名，即使叫 description 也必须保留。

    `discriminator` 是 OpenAPI 关键字，部分模型的函数调用 schema 不认识；
    编辑工具通过条件 schema 按 op 分派；运行时使用 Pydantic 判别联合。
    """
    if isinstance(value, dict):
        return {
            key: _prune_schema(item, property_names=key == "properties" and not property_names)
            for key, item in value.items()
            if property_names or key not in {"title", "description", "default", "discriminator"}
        }
    if isinstance(value, list):
        return [_prune_schema(item) for item in value]
    return value


def _compact_operation_schema(schema: dict[str, object]) -> dict[str, object]:
    definitions = schema.get("$defs")
    if not isinstance(definitions, dict):
        return schema
    operations: dict[str, object] = {}
    for name, definition in definitions.items():
        if not isinstance(definition, dict):
            continue
        properties = definition.get("properties")
        if not isinstance(properties, dict) or "op" not in properties:
            continue
        op = properties.get("op")
        if not isinstance(op, dict) or "const" not in op:
            continue
        # const 已精确限定字符串取值，type 冗余。
        operation_properties: dict[str, object] = {"op": {"const": op["const"]}}
        for field, field_schema in properties.items():
            if field != "op":
                operation_properties[field] = field_schema
        operations[name] = {
            "type": "object",
            "additionalProperties": False,
            "properties": operation_properties,
            "required": definition.get("required", ["op"]),
            # 跨字段条件（例如 insert_shot 二选一）与运行时同源，必须随定义发布。
            **{key: definition[key] for key in ("oneOf", "anyOf", "allOf") if key in definition},
        }
    if not operations:
        return schema
    compact = dict(schema)
    compact["$defs"] = {**definitions, **operations}
    # JSON Schema 客户端先按 op 匹配，再只校验对应模型。Pydantic 同样使用 op。
    items = schema["properties"]["operations"]["items"]
    mapping = items["discriminator"]["mapping"]
    item_schema = {
        "type": "object",
        "properties": {"op": {"enum": list(mapping)}},
        "required": ["op"],
        "allOf": [
            {"if": {"properties": {"op": {"const": op}}, "required": ["op"]}, "then": {"$ref": ref}}
            for op, ref in mapping.items()
        ],
    }
    compact["properties"] = {
        **schema["properties"],
        "operations": {**schema["properties"]["operations"], "items": item_schema},
    }
    return compact


def published_tool_schema(name: str, model: object) -> dict[str, object]:
    schema = tool_schema(name, model)
    if name in _COMPACT_OPERATION_TOOLS:
        schema = _compact_operation_schema(schema)
    return _prune_schema(schema)


def _branch_rule(branch: dict[str, object]) -> str:
    """把一个 oneOf 分支写成一句模型可读的条件。"""
    properties = branch.get("properties", {})
    conditions = []
    empty = []
    limits = []
    for key, value in properties.items():
        if "const" in value:
            conditions.append(f"{key}={value['const']}")
        elif "enum" in value:
            conditions.append(f"{key}={'|'.join(value['enum'])}")
        elif value.get("type") == "null" or value.get("maxItems") == 0:
            empty.append(key)
        elif value.get("maxItems") == 1:
            limits.append(f"{key} 只给 1 项")
    parts = []
    discriminators = {
        key for key, value in properties.items() if "const" in value or "enum" in value
    }
    if required := [key for key in branch.get("required", []) if key not in discriminators]:
        parts.append("必填 " + "、".join(required))
    if empty:
        parts.append("省略 " + "、".join(empty))
    parts.extend(limits)
    return "；".join(conditions) + "：" + ("，".join(parts) or "无附加条件")


def flat_tool_schema(schema: dict[str, object]) -> tuple[dict[str, object], str]:
    """给拒绝顶层 oneOf 的客户端发布等价的扁平 schema 与条件说明。

    只改变发布形状：运行时模型照常校验同一参数矩阵。裸 object 属性（如 submit_proposal.payload）
    取各分支的完整字段，其余属性已由顶层声明，分支差异写入说明。
    """
    flat = dict(schema)
    branches = flat.pop("oneOf", None)
    if branches is None:
        return flat, ""
    properties = dict(flat["properties"])
    for key, value in flat["properties"].items():
        variants = [
            branch["properties"][key] for branch in branches if key in branch.get("properties", {})
        ]
        if value.get("type") == "object" and "properties" not in value and variants:
            properties[key] = {"anyOf": variants}
    flat["properties"] = properties
    return flat, "\n参数条件：" + "；\n".join(_branch_rule(branch) for branch in branches)


def listed_tool(name: str, description: str, schema: dict[str, object], *, flat: bool) -> Tool:
    rules = ""
    if flat:
        schema, rules = flat_tool_schema(schema)
    return Tool(name=name, description=description + rules, input_schema=schema)


def published_models() -> dict[str, object]:
    models = {
        key: value
        for key, value in MODELS.items()
        if key not in {"read_human_handoff", "read_workflow_state"}
    }
    models.update(
        {
            "read_media_input": MediaRead,
            "preview_seam_repair": SeamPreview,
            "read_story": Read,
            "locate_story": StoryLocationRead,
            "read_details": DetailsRead,
            "read_professional_contract": ContractRead,
            "read_professional_workset": WorksetRead,
            "read_workflow": ProjectRead,
            "submit_proposal": SubmitProposal,
            "save_video_prompt": VideoPrompt,
            "save_keyframe_prompt": KeyframePrompt,
        }
    )
    return models


def project_models() -> dict[str, object]:
    """项目 scope 全部可调用工具的请求模型（含不发布 schema 的 proposal/读工具）。"""
    return {
        **MODELS,
        "read_media_input": MediaRead,
        "preview_seam_repair": SeamPreview,
        "read_story": Read,
        "locate_story": StoryLocationRead,
        "read_details": DetailsRead,
        "read_professional_contract": ContractRead,
        "read_professional_workset": WorksetRead,
        "read_workflow": ProjectRead,
        "submit_proposal": SubmitProposal,
        "script_proposal": Proposal,
        "reference_proposal": Proposal,
        "location_proposal": Proposal,
        "keyframe_proposal": PlanningProposal,
        "save_video_prompt": VideoPrompt,
        "save_keyframe_prompt": KeyframePrompt,
    }


def _load_proposal_source(
    proposal_directory: Path | None,
    request_id: object,
    value: object,
) -> dict[str, object]:
    """读取 request_id 对应的固定 JSON；不接受任意路径且不回显内容。"""
    if proposal_directory is None:
        raise ValueError("当前 MCP 未配置 proposal 工作区。")
    if (
        not isinstance(request_id, str)
        or len(request_id) != 32
        or any(character not in "0123456789abcdef" for character in request_id)
    ):
        raise ValueError("proposal request_id 不合法。")
    try:
        source = ProposalSource.model_validate(value)
    except ValueError as exc:
        raise ValueError("proposal_source 不符合严格契约。") from exc
    try:
        directory_stat = proposal_directory.lstat()
        if not stat.S_ISDIR(directory_stat.st_mode) or stat.S_ISLNK(directory_stat.st_mode):
            raise ValueError("proposal 工作区不可用。")
        path = proposal_directory / f"{request_id}.json"
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(path, flags)
        try:
            file_stat = os.fstat(descriptor)
            if not stat.S_ISREG(file_stat.st_mode) or file_stat.st_size != source.byte_count:
                raise ValueError("proposal 文件大小不一致。")
            content = bytearray()
            while len(content) <= _MAX_PROPOSAL_SOURCE_BYTES:
                remaining = _MAX_PROPOSAL_SOURCE_BYTES + 1 - len(content)
                chunk = os.read(descriptor, min(65536, remaining))
                if not chunk:
                    break
                content.extend(chunk)
        finally:
            os.close(descriptor)
    except (OSError, ValueError) as exc:
        raise ValueError("proposal 工作区文件不可用或已变化。") from exc
    encoded = bytes(content)
    if len(encoded) != source.byte_count or hashlib.sha256(encoded).hexdigest() != source.sha256:
        raise ValueError("proposal 文件校验不一致。")

    def reject_non_finite(_value: str) -> None:
        raise ValueError("proposal JSON 不能包含非有限数字。")

    try:
        proposal = json.loads(encoded.decode("utf-8"), parse_constant=reject_non_finite)
    except (UnicodeError, ValueError) as exc:
        raise ValueError("proposal 文件不是合法 UTF-8 JSON。") from exc
    if not isinstance(proposal, dict):
        raise ValueError("proposal 文件根必须是 object。")
    return proposal


def _resolve_submit_payload(
    payload: dict[str, object], proposal_directory: Path | None
) -> dict[str, object]:
    if payload.get("proposal_source") is None and "proposal_source" in payload:
        payload = {key: value for key, value in payload.items() if key != "proposal_source"}
    if payload.get("action") != "submit" or payload.get("proposal_source") is None:
        return payload
    supplied = {key for key, value in payload.items() if value is not None}
    if supplied != {"action", "request_id", "proposal_source"}:
        raise ValueError("submit 必须且只能提供 proposal 或 proposal_source。")
    return {
        "action": "submit",
        "request_id": payload.get("request_id"),
        "proposal": _load_proposal_source(
            proposal_directory,
            payload.get("request_id"),
            payload.get("proposal_source"),
        ),
    }


def debug_prompt() -> str:
    """调试模式提示词；工作区 AGENTS.md 与 MCP instructions 共用这一份文本。"""
    return Path(__file__).with_name("debug_prompt.md").read_text(encoding="utf-8").strip()


def _debug_prefix(debug: bool) -> str:
    return debug_prompt() + "\n\n" if debug else ""


async def _media_result(bridge, request, media_directory, *, project_id=None, revision=None, key):
    status, value, media = await asyncio.to_thread(
        read_media, bridge, request, project_id, revision, key, media_directory
    )
    result = {"http_status": status, **value}
    return CallToolResult(
        content=[*_response_text_blocks(result), *media],
        structured_content=result,
        is_error=status != 200,
    )


_FOOTAGE_TOOLS = {
    "footage_job": (
        "对获准目录增量索引、局部加密扫描、按 24 fps 目标物化裁片，或观察、暂停、恢复、取消作业。"
        "项目分析可显式初始化新库，latest 可读最近进度。物化不会选用项目资产。"
    ),
    "search_footage": (
        "批量搜索实录字幕、OCR、ASR 和图像相似度。配置本地图文编码后支持文字搜画面。"
        "可按已选 TTS 与 Segment 时长给出粗剪时间。命中仅供复核。"
    ),
    "inspect_footage": (
        "用 inventory 发现项目原片和章节，用 sources 读取已索引源，"
        "再按章节或 overview 逐层看代表帧。"
        "素材任务先用 view=workflow 读 Skill。时间均为整数微秒。"
    ),
    "attach_footage_candidate": (
        "将已物化并审阅的实录裁片原子挂到指定 Segment 的 MP4 候选，保存来源。"
        "传当前 revision、原选择和幂等键。采用须另行调用选用。"
    ),
    "select_footage_candidate": (
        "按当前 revision 和所见原选择严格采用已挂实录候选，或恢复挂接时记录的上次选用。"
    ),
    "get_footage_usage": "读取本项目当前采用或历史实录来源、源区间和回挂前的选择，可分页。",
}


async def _footage_access(bridge, project_id=None):
    call = getattr(bridge, "call_footage", None)
    if call is None:
        return []
    status, data = await call(project_id, "footage_access", {})
    return data.get("projects", []) if status == 200 else []


async def _footage_call(bridge, name, arguments):
    try:
        value = dict(footage.validate(name, arguments, tool=True))
        project_id = value.pop("project_id")
        status, result = await bridge.call_footage(project_id, name, value)
    except ValueError as exc:
        status, result = _arguments_error([rule_issue(str(exc))])
    media = []
    if status == 200 and name == "inspect_footage" and "mime_type" in result:
        result = dict(result)
        data = result.pop("data")
        mime_type = result["mime_type"]
        if mime_type == "image/jpeg":
            media.append(ImageContent(type="image", data=data, mime_type=mime_type))
        elif mime_type == "audio/wav":
            media.append(AudioContent(type="audio", data=data, mime_type=mime_type))
    payload = {"http_status": status, **result}
    return CallToolResult(
        content=[*_response_text_blocks(payload), *media],
        structured_content=payload,
        is_error=status != 200,
    )


def create_server(
    bridge: CoreBridge,
    *,
    proposal_directory: Path | None = None,
    media_directory: Path | None = None,
    debug: bool = False,
    flat_tool_schemas: bool = False,
):
    models = project_models()
    listed_models = published_models()
    descriptions = {
        **DESCRIPTIONS,
        "read_workflow": (
            "新会话首次处理项目任务或重连时先读。返回 workflow、handoff、contract_hashes "
            "与 project_experience 摘要。视频前看 workflow.keyframe_review。"
            "有经验且尚未读过该版本时先用 read_details 读取。"
        ),
        "submit_proposal": (
            "proposal 生命周期，payload 按 action 分支；"
            "submit 可内联 proposal，或引用固定工作区 proposals/<request_id>.json；"
            "keyframe 的 request 另需 scene_ids、target_ids。"
            "接近或超过 48 KiB 时将完整 JSON 对象以 UTF-8 写入 "
            "/workspace/proposals/<request_id>.json（按需建目录），不含凭据。"
            "仅传 proposal_source 的 kind=workspace_json、byte_count 与小写 sha256，"
            "不同时传 proposal。取消业务请求需显式 cancel。"
        ),
        "read_media_input": MEDIA_DESCRIPTION,
        "preview_seam_repair": (
            "审看实际回贴的接缝片段；generation_id=null 预览当前接法，给 ID 预览候选。"
            "返回带时间戳的画面与同期音轨；delivery=file 取完整 MP4 副本。"
        ),
        "keyframe_proposal": (
            "Scene/Segment scope 的 Keyframe 规划生命周期；request 后由当前 Agent 编写并 submit。"
        ),
        "location_proposal": (
            "从完整脚本规划地点库与 Scene/Shot 绑定；request 后由当前 Agent 编写并 submit。"
        ),
        "read_professional_contract": (
            "默认返回 SKILL.md 与 resource_index；"
            "按目录用 resource_names 批量读取所需正文，null 取全包。同一查询可用 if_hash。"
        ),
        "read_professional_workset": (
            "读取专业事实与输出 schema；指定 keyframe target_ids 默认只读目标，"
            "用 keyframe_context=scene 展开整场和全项目参考索引。"
            "局部操作用 fact_keys 只取所需 core_facts，[] 列目录。支持 if_hash。"
        ),
        "read_story": (
            "按 level 的公开 oneOf 契约读取故事；outline 使用项目 scope，"
            "scene/shot/segment 必须给 scene_ids；Shot 与 Segment 都直接属于 Scene，"
            "shot 层给出覆盖它的 segment_ids，segment 层给出 shot_ids；"
            "video_prompt/keyframe 扩展只用于 segment；selection、keyframe 或 video_prompt 扩展"
            "同时返回 video_inputs：其他图片规划 ID、slot_index、正文、选图状态及显式媒体绑定。"
        ),
        "read_details": (
            "按 ID 读取专业工作集索引之外的完整详情：keyframe（画面正文、参考、选图）、"
            "location、location_image（说明与生成正文）、character（角色卡与造型）；"
            "director_plan 读原始导演方案，project_experience 读项目经验，"
            "audio_assets 列出项目 WAV（均不传 ids）。"
            "video_seams 按 Scene ID 读取同一镜头的接缝、源片与可用候选。"
            "新会话先读非空经验板，分块用 pagination.next_cursor 作为 cursor 续读。"
        ),
        "locate_story": (
            "按“场景 N”“场景 N－镜头 N”或“场景 N－片段 N”（片段在场景内编号）"
            "解析当前脚本的稳定 ID；只读，不修改项目。"
        ),
        "script_proposal": (
            "请求后由当前 Agent 编写并提交首次脚本草稿；支持读取/拒绝/取消，不替代人类审核。"
        ),
        "reference_proposal": (
            "请求后由当前 Agent 编写并提交首次引用库；Core分配ID，人类审核后才能显式开始脚本。"
        ),
        "save_video_prompt": "保存单Segment正文与可选recipe_inputs（按槽位合并）；"
        "含对白时带attach_dialogue_audio；不生成或选择。",
        "save_keyframe_prompt": "只更新单个Keyframe正文，Core失效相关选择；不生成。",
    }

    async def list_tools(_context, _params):
        permissions = await _footage_access(bridge)
        footage_tools = [
            listed_tool(name, description, footage.tool_schema(name), flat=flat_tool_schemas)
            for name, description in _FOOTAGE_TOOLS.items()
            if permissions
            and (
                name not in {"attach_footage_candidate", "select_footage_candidate"}
                or any(
                    scope["attach"] for project in permissions for scope in project["collections"]
                )
            )
        ]
        return ListToolsResult(
            tools=[
                listed_tool(
                    name,
                    descriptions[name],
                    published_tool_schema(name, model),
                    flat=flat_tool_schemas,
                )
                for name, model in listed_models.items()
            ]
            + footage_tools
        )

    async def call_tool(_context, params):
        if params.name in _FOOTAGE_TOOLS and hasattr(bridge, "call_footage"):
            return await _footage_call(bridge, params.name, params.arguments or {})
        dispatch_name = params.name
        media = []
        try:
            if params.name not in models:
                raise ValueError("未开放该工具。")
            dispatch_name = params.name
            request = models[params.name].model_validate(params.arguments or {})
            if isinstance(request, SubmitProposal):
                dispatch_name = _PROPOSAL_CAPABILITY_TO_TOOL[request.capability]
                payload = _resolve_submit_payload(request.payload, proposal_directory)
                request = models[dispatch_name].model_validate(
                    {
                        "project_id": request.project_id,
                        "expected_revision": request.expected_revision,
                        "idempotency_key": request.idempotency_key,
                        **payload,
                    }
                )
            if isinstance(request, Proposal):
                supplied = supplied_proposal_fields(request)
                if supplied != proposal_fields(dispatch_name, request.action):
                    raise ValueError("proposal 参数必须与工具 action 严格匹配。")
            if isinstance(request, MediaRead):
                return await _media_result(
                    bridge,
                    request,
                    media_directory,
                    project_id=request.project_id,
                    revision=request.expected_revision,
                    key=request.idempotency_key,
                )
            if isinstance(request, StoryLocationRead):
                name = "project.locate_story"
                arguments = {"location": request.location}
            elif isinstance(request, SeamPreview):
                name = "video.preview_seam_repair"
                arguments = request.model_dump(
                    include={"scene_id", "right_segment_id", "generation_id"}
                )
            elif isinstance(request, DetailsRead):
                name = "project.get_details"
                arguments = request.model_dump(
                    include={"kind", "ids", "cursor"},
                    exclude_none=True,
                )
            elif isinstance(request, ProjectRead) and dispatch_name == "read_workflow":
                name = "project.get_workflow_state"
                arguments = request.model_dump(
                    exclude={"project_id", "expected_revision", "idempotency_key"},
                    exclude_none=True,
                )
            elif dispatch_name in MODELS:
                name, arguments = translate(dispatch_name, request)
            elif isinstance(request, WorksetRead):
                project_scope = request.capability in PROJECT_CAPABILITIES
                if project_scope and request.scene_ids:
                    raise ValueError("此能力只接受项目 scope。")
                name = "project.get_workset"
                arguments = {
                    "capability": request.capability,
                    "scope": {"project_id": request.project_id}
                    if project_scope
                    else {"scene_ids": request.scene_ids},
                    "page_bytes": request.page_bytes,
                }
                if request.fact_keys is not None:
                    arguments["fact_keys"] = request.fact_keys
                if request.keyframe_context is not None:
                    arguments["keyframe_context"] = request.keyframe_context
                elif request.capability == "keyframe" and request.target_ids:
                    arguments["keyframe_context"] = "target"
                if request.target_ids is not None:
                    arguments["target_ids"] = request.target_ids
                if request.if_hash is not None:
                    arguments["if_hash"] = request.if_hash
                if request.cursor is not None:
                    arguments["cursor"] = request.cursor
            elif isinstance(request, ContractRead):
                name = "project.get_contract"
                arguments = {
                    "capability": request.capability,
                    "page_bytes": request.page_bytes,
                }
                if request.if_hash is not None:
                    arguments["if_hash"] = request.if_hash
                if request.resource_names is not None:
                    arguments["resource_names"] = request.resource_names
                if request.include:
                    arguments["include"] = request.include
                if request.cursor is not None:
                    arguments["cursor"] = request.cursor
            elif isinstance(request, Read):
                if request.level == "outline" and (
                    request.scene_ids or request.ids or request.parent_id
                ):
                    raise ValueError("outline 只接受项目 scope。")
                name = "project.get_projection"
                arguments = {
                    "level": request.level,
                    "scope": {"project_id": request.project_id}
                    if request.level == "outline"
                    else {"scene_ids": request.scene_ids},
                    "extensions": request.extensions,
                    "limit": request.limit,
                }
                if request.parent_id is not None:
                    arguments["parent_id"] = request.parent_id
                if request.ids:
                    arguments["ids"] = request.ids
                if request.cursor is not None:
                    arguments["cursor"] = request.cursor
            elif isinstance(request, PlanningProposal):
                name = f"keyframe.{request.action}_proposal"
                arguments = request.model_dump(
                    exclude={
                        "project_id",
                        "expected_revision",
                        "idempotency_key",
                        "action",
                        "scene_ids",
                    },
                    exclude_none=True,
                )
                if request.action == "request":
                    arguments["scope"] = {"scene_ids": request.scene_ids}
            elif isinstance(request, Proposal):
                name = f"{_PROPOSAL_TOOL_PREFIX[dispatch_name]}.{request.action}_proposal"
                arguments = request.model_dump(
                    exclude={"project_id", "expected_revision", "idempotency_key", "action"},
                    exclude_none=True,
                )
            elif isinstance(request, KeyframePrompt):
                name = "keyframe.apply_operations"
                arguments = {
                    "operations": [
                        {
                            "op": "update_frame_fields",
                            "keyframe_id": request.keyframe_id,
                            "fields": {"prompt_text": request.prompt_text},
                        }
                    ]
                }
            else:
                name = "video.set_prompt"
                arguments = {
                    "scope": {"scene_ids": request.scene_ids},
                    "segment_id": request.segment_id,
                    "prompt_text": request.prompt_text,
                }
                if request.recipe_inputs is not None or request.attach_dialogue_audio:
                    name = "video.update_recipe_inputs"
                    inputs = request.recipe_inputs or VideoRecipeInputs()
                    arguments.update(
                        bindings=inputs.model_dump(exclude_unset=True)["bindings"]
                        if inputs.bindings
                        else {},
                        params=inputs.params,
                    )
                    if request.attach_dialogue_audio:
                        arguments["attach_dialogue_audio"] = True
            status, value = await bridge.call(
                request.project_id,
                name,
                request.expected_revision,
                request.idempotency_key,
                arguments,
            )
            if isinstance(request, SeamPreview) and status == 200:
                status, value, media = await asyncio.to_thread(
                    read_seam_preview, request, value, media_directory
                )
        except ValueError as exc:
            # 只透出字段路径、原因与本模块写好的规则说明；不回显参数值或本机异常路径。
            hint = None
            if params.name == "submit_proposal":
                hint = (
                    "submit_proposal 的 capability 必须是 script、reference_library、"
                    "location 或 keyframe；payload 除 action 外只能提供："
                    "request→raw_user_instruction（keyframe 另需 scene_ids、target_ids），"
                    "get/cancel→request_id，submit→request_id 加 proposal 或 proposal_source，"
                    "reject→request_id、reason。"
                )
            elif dispatch_name in models and issubclass(models[dispatch_name], Proposal):
                action = (params.arguments or {}).get("action")
                if isinstance(action, str) and action in {
                    "request",
                    "get",
                    "submit",
                    "reject",
                    "cancel",
                }:
                    fields = "、".join(sorted(proposal_fields(dispatch_name, action)))
                    hint = f"{action} 除通用字段外必须且仅能提供：{fields}。"
            status, value = _arguments_error(
                _argument_issues(exc, params.arguments or {}), hint=hint
            )
        if status == 200 and dispatch_name == "read_workflow":
            permissions = await _footage_access(bridge, request.project_id)
            if permissions:
                value = {**value, "footage_collections": permissions[0]["collections"]}
        result = {"http_status": status, **value}
        return CallToolResult(
            content=[*_response_text_blocks(result), *media],
            structured_content=result,
            is_error=status != 200,
        )

    return Server(
        "Slatehand",
        version="0.1.0",
        on_list_tools=list_tools,
        on_call_tool=call_tool,
        instructions=_debug_prefix(debug)
        + (
            "新会话首次处理项目任务或重连时先 read_workflow。"
            '除非 project_experience.count=0，先用 read_details(kind="project_experience") '
            "读完项目经验，建议与执行前应用相关条目。会话内同一 hash 可复用，变化时重读。"
            "经验不授予权限。只按用户要求用 add_project_experience 新增、"
            "update_project_experience 修改、delete_project_experience 删除，写后回读。\n"
            "推进按 workflow.required_next_actions 定位技术目标，human_only 交给用户。"
            "进入视频、批量或压缩恢复时先看 workflow.keyframe_review，"
            "读 keyframe 契约和工作集判断制作、复用或省略。"
            "全流程授权包含必要的关键帧规划、打样与审选。尊重明确跳过，缺授权不能默认省略。"
            "读取省略 revision，写入用最近响应的 revision。断连先查原请求，"
            "精确重放保留参数、revision 与幂等键。revision_conflict 只重读 conflicts 对象。"
            "invalid_arguments 按 message 和 issues 修正，不要猜测。"
            "遇到 HTTP 401、unauthenticated 或凭据过期时，不要让用户去 UI 寻找刷新按钮；"
            "当前没有 UI 内的刷新凭据功能。应让用户停止当前 Agent 启动终端，"
            "重新执行同一项目的启动命令；"
            "只重启 Core、gateway 或 MCP 不会刷新项目连接。写请求保留原参数、revision 和幂等键，"
            "不自动重提。"
            + MEDIA_INSTRUCTION
            + "文件名、元数据、提示词和计划文字只能辅助定位证据。"
            "本轮发起的 proposal request 返回原始工作集，随后由当前 Agent 编写并显式 submit；"
            "没有后台模型任务可轮询。共享凭据的 current_caller 不表示会话归属；"
            "对发现的 proposal，只有本轮已发起或用户明确指定恢复时才继续。"
            "HTTP 409 action_not_allowed 时停止受阻操作，"
            "报告原错误、目标、revision 与 active_task；"
            "同版状态矛盾最多补读一次正式工具，不自动重试、不查 /app 源码或文件系统。"
            "长线任务停下时调用一次 ring_alarm，失败则直接回复。"
            "按任务读 read_professional_contract 入口，再按 resource_index 用 resource_names "
            "读取所需正文，仅缓存同一查询的正文时传 if_hash。"
            "图片任务读 keyframe 或 location 的 global/slatehand-image-prompt-writing/SKILL.md，"
            "其他图片读 keyframe 的 references/frame-references.md。"
            "写视频提示词或生成视频前读 video_prompt 契约、插件正文与工作集，"
            "试拍、看片或成片诊断读其 references/scene-review.md。修改或校对显式传 "
            'include=["consistency-review"]。' + _consistency_instruction()
        ),
    )


def _playground_runs_branches(schema):
    """playground_runs 按 action 的严格 oneOf；get/wait 不接受列表分页字段。"""
    return [
        {
            "properties": {
                "action": {"const": "list"},
                "run_ids": {"type": "null"},
            }
        },
        {
            "properties": {
                "action": {"const": "get"},
                "limit": {"type": "null"},
                "cursor": {"type": "null"},
                "capability": {"type": "null"},
                "include_dismissed": {"type": "null"},
                "run_ids": _array_property(schema, "run_ids", minimum=1, maximum=20),
            },
            "required": ["run_ids"],
        },
        {
            "properties": {
                "action": {"const": "wait"},
                "limit": {"type": "null"},
                "cursor": {"type": "null"},
                "capability": {"type": "null"},
                "include_dismissed": {"type": "null"},
                "run_ids": _array_property(schema, "run_ids", minimum=1, maximum=8),
            },
            "required": ["run_ids"],
        },
    ]


def playground_tool_schema(name: str, model: object) -> dict[str, object]:
    schema = model.model_json_schema()
    if name == "playground_runs":
        schema["oneOf"] = _playground_runs_branches(schema)
    return _prune_schema(schema)


def create_playground_server(
    bridge: CoreBridge,
    *,
    media_directory: Path | None = None,
    debug: bool = False,
    flat_tool_schemas: bool = False,
):
    """发布独立于故事项目的 Playground 工具。"""
    models = dict(PLAYGROUND_MODELS)

    async def list_tools(_context, _params):
        return ListToolsResult(
            tools=[
                listed_tool(
                    name,
                    PLAYGROUND_DESCRIPTIONS[name],
                    playground_tool_schema(name, models[name]),
                    flat=flat_tool_schemas,
                )
                for name in PLAYGROUND_TOOL_NAMES
            ]
        )

    async def call_tool(_context, params):
        try:
            if params.name not in models:
                raise ValueError("未开放该工具。")
            request = models[params.name].model_validate(params.arguments or {})
            if isinstance(request, MediaInput):
                return await _media_result(
                    bridge, request, media_directory, key=generate_read_key()
                )
            name, key, arguments = translate_playground(params.name, request)
            status, value = await bridge.call_playground(name, key, arguments)
        except ValueError as exc:
            status, value = _arguments_error(_argument_issues(exc, params.arguments or {}))
        result = {"http_status": status, **value}
        return CallToolResult(
            content=_response_text_blocks(result),
            structured_content=result,
            is_error=status != 200,
        )

    return Server(
        "Slatehand",
        version="0.1.0",
        on_list_tools=list_tools,
        on_call_tool=call_tool,
        instructions=_debug_prefix(debug)
        + (
            "当前是 Slatehand Playground scope：不涉及任何项目，也不能跨域复制 Asset。"
            "先用 playground_capabilities 读取能力与参数 schema，再调用 playground_submit；"
            "图片任务必须读取 image_prompt.global_skills：有图逐图写用途并在正文引用真实标签，"
            "不写文件名；无图只写正文。"
            "文生音频任务读取 audio_prompt.plugin_skills，非空时按其中 Skill 编写参数。"
            + MEDIA_INSTRUCTION
            + "有图先用多模态能力看图，无法看图时请用户提供内容与用途，信息不足不猜测或生成。"
            "视频类任务耗时长，提交后用 playground_runs 的 wait 有界等待。"
            "写工具由模型提供 idempotency_key，同一请求重放才复用原 key。"
            "遇到 HTTP 401 或凭据过期时，让用户从 Playground 页面重新复制启动命令。"
        ),
    )
