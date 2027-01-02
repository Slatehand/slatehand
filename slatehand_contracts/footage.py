"""Strict JSON shapes shared by the optional footage HTTP routes and MCP."""

import math
import re


def _text(maximum=200, *, pattern=None):
    result = {"type": "string", "minLength": 1, "maxLength": maximum}
    if pattern:
        result["pattern"] = pattern
    return result


def _integer(minimum=0, maximum=259_200_000_000):
    return {"type": "integer", "minimum": minimum, "maximum": maximum}


def _array(items, minimum=0, maximum=12):
    return {"type": "array", "items": items, "minItems": minimum, "maxItems": maximum}


def _object(required, optional=None):
    return {
        "type": "object",
        "properties": {**required, **(optional or {})},
        "required": list(required),
        "additionalProperties": False,
    }


def _alternatives(branches):
    return {"oneOf": branches}


def _nullable(shape):
    return _alternatives([shape, {"type": "null"}])


_ID = _text(32, pattern="^[a-f0-9]{32}$")
_HASH = _text(64, pattern="^[a-f0-9]{64}$")
_COLLECTION = _text(64, pattern="^[a-zA-Z0-9_-]{1,64}$")
_HANDLE = _text(2048, pattern="^[a-zA-Z0-9_-]+[.][a-f0-9]{64}$")
_RANGE = _array(_integer(), 2, 2)
_CROP = _array({"type": "number", "minimum": 0, "maximum": 1}, 4, 4)
_REVISION = _integer(1, 2**53 - 1)
_JOB_KEY = _text(128)
_TARGET = {"scene_id": _ID, "segment_id": _ID}
_COMMON = {"collection": _COLLECTION}
_CHANGE = {"expected_revision": _REVISION, "idempotency_key": _text()}
_QUERY_REQUIRED = {"key": _text(80)}
_QUERY_OPTIONAL = {
    "limit": _integer(1, 6),
    "origin_id": _ID,
    "within_us": _RANGE,
    "must": _array(_text(100), 1, 6),
    "exclude": _array(_text(100), 1, 6),
    "fit": _object(_TARGET, {"anchor_us": _integer(), "allow_reuse": {"type": "boolean"}}),
}
_QUERY = _alternatives(
    [
        _object({**_QUERY_REQUIRED, field: shape}, _QUERY_OPTIONAL)
        for field, shape in (
            ("text", _text(240)),
            ("image_asset_id", _ID),
            ("similar_hit", _HANDLE),
        )
    ]
)


def _value(const):
    return {"type": "string", "const": const}


SCHEMAS = {
    "footage_job": _alternatives(
        [
            _object(
                {**_COMMON, "action": _value("index"), "job_key": _JOB_KEY},
                {"retry_failed": {"type": "boolean"}, "initialize_if_new": {"type": "boolean"}},
            ),
            _object(
                {
                    **_COMMON,
                    "action": _value("refine"),
                    "job_key": _JOB_KEY,
                    "hit": _HANDLE,
                    "range_us": _RANGE,
                }
            ),
            _object(
                {
                    **_COMMON,
                    **_TARGET,
                    "action": _value("render"),
                    "job_key": _JOB_KEY,
                    "hit": _HANDLE,
                    "range_us": _RANGE,
                    "expected_revision": _REVISION,
                    "expected_previous_asset_id": _nullable(_ID),
                },
                {
                    "crop": _CROP,
                    "audio_db": {"type": "number", "minimum": -60, "maximum": 0},
                },
            ),
            _object({**_COMMON, "action": _value("status"), "job_id": _ID}),
            _object({**_COMMON, "action": _value("latest")}),
            *[
                _object(
                    {
                        **_COMMON,
                        "action": _value(action),
                        "job_id": _ID,
                        "expected_job_version": _REVISION,
                    }
                )
                for action in ("pause", "resume", "cancel")
            ],
        ]
    ),
    "search_footage": _object(
        {**_COMMON, "queries": _array(_QUERY, 1, 12)}, {"expected_revision": _REVISION}
    ),
    "inspect_footage": _alternatives(
        [
            _object(
                {**_COMMON, "view": _value("sheet"), "hit": _HANDLE},
                {
                    "range_us": _RANGE,
                    "frames": _integer(1, 9),
                    "crop": _CROP,
                },
            ),
            _object({**_COMMON, "view": _value("audio"), "hit": _HANDLE}, {"range_us": _RANGE}),
            _object(
                {**_COMMON, "view": _value("sources")}, {"after": _ID, "limit": _integer(1, 20)}
            ),
            _object({**_COMMON, "view": _value("inventory")}, {"limit": _integer(1, 20)}),
            _object(
                {**_COMMON, "view": _value("relink"), "segment_id": _ID, "asset_id": _ID},
                {"origin_id": _ID},
            ),
            _object({"view": _value("plan"), "scene_id": _ID}, {"expected_revision": _REVISION}),
            _object(
                {**_COMMON, "view": _value("overview"), "origin_id": _ID},
                {"range_us": _RANGE, "frames": _integer(1, 9)},
            ),
            _object({"view": _value("workflow")}),
        ]
    ),
    "attach_footage_candidate": _object(
        {
            **_COMMON,
            **_TARGET,
            **_CHANGE,
            "ticket": _HANDLE,
            "expected_previous_asset_id": _nullable(_ID),
        }
    ),
    "select_footage_candidate": _object(
        {
            **_COMMON,
            **_TARGET,
            **_CHANGE,
            "asset_id": _nullable(_ID),
            "expected_previous_asset_id": _nullable(_ID),
        }
    ),
    "get_footage_usage": _object(
        {},
        {
            "scene_ids": _array(_ID, 1),
            "segment_ids": _array(_ID, 1),
            "mode": {"type": "string", "enum": ["selected", "history"]},
            "limit": _integer(1, 20),
            "cursor": _ID,
            "expected_revision": _REVISION,
        },
    ),
    "footage_access": _object({}),
}


def tool_schema(name):
    schema = SCHEMAS[name]

    def with_project(branch):
        return _object(
            {
                "project_id": _ID,
                **{field: branch["properties"][field] for field in branch["required"]},
            },
            {
                key: value
                for key, value in branch["properties"].items()
                if key not in branch["required"]
            },
        )

    if "oneOf" not in schema:
        return with_project(schema)
    branches = [with_project(branch) for branch in schema["oneOf"]]
    properties = {}
    for branch in branches:
        for field, value in branch["properties"].items():
            if field not in properties:
                properties[field] = value
            elif properties[field] != value:
                properties[field] = _text(40) if field in {"action", "view"} else value
    return {
        "type": "object",
        "properties": properties,
        "required": ["project_id"],
        "additionalProperties": False,
        "oneOf": branches,
    }


def validate(name, arguments, *, tool=False):
    schema = tool_schema(name) if tool else SCHEMAS[name]
    issue = _issue(schema, arguments, "")
    if issue:
        raise ValueError(issue)
    _validate_geometry(arguments)
    return arguments


def _validate_geometry(arguments):
    if "range_us" in arguments or "within_us" in arguments:
        start, end = arguments.get("range_us", arguments.get("within_us"))
        if start >= end:
            raise ValueError("素材范围须满足起点小于终点。")
    if "crop" in arguments:
        x, y, width, height = arguments["crop"]
        if min(width, height) < 0.05 or x + width > 1.000000001 or y + height > 1.000000001:
            raise ValueError("素材裁剪区须在画幅内，宽和高至少占原画的 5%。")
    if "queries" in arguments:
        queries = arguments["queries"]
        if len({query["key"] for query in queries}) != len(queries):
            raise ValueError("同一批素材需求的 key 不得重复。")
        if sum(query.get("limit", 3) for query in queries) > 36:
            raise ValueError("一批素材查询至多请求 36 条命中。")
        for query in queries:
            _validate_geometry(query)


def _issue(schema, value, path):
    if "oneOf" in schema:
        for branch in schema["oneOf"]:
            if branch.get("type") == "object" and isinstance(value, dict):
                discriminator = next(
                    (
                        (key, field["const"])
                        for key, field in branch["properties"].items()
                        if "const" in field
                    ),
                    None,
                )
                if discriminator and value.get(discriminator[0]) == discriminator[1]:
                    return _issue(branch, value, path)
        if sum(_issue(branch, value, path) is None for branch in schema["oneOf"]) == 1:
            return None
        return f"{path or 'arguments'} 参数不符合对应操作契约。"
    kind = schema["type"]
    if kind == "object" and isinstance(value, dict):
        fields = schema["properties"]
        if not set(schema["required"]) <= value.keys() <= fields.keys():
            missing = set(schema["required"]) - value.keys()
            return (
                f"{path or 'arguments'} 缺少字段 {'、'.join(sorted(missing))}。"
                if missing
                else f"{path or 'arguments'} 含未声明字段。"
            )
        for key, item in value.items():
            issue = _issue(fields[key], item, f"{path}.{key}".lstrip("."))
            if issue:
                return issue
        return None
    if (
        kind == "array"
        and isinstance(value, list)
        and schema["minItems"] <= len(value) <= schema["maxItems"]
    ):
        return next(
            (
                issue
                for index, item in enumerate(value)
                if (issue := _issue(schema["items"], item, f"{path}[{index}]"))
            ),
            None,
        )
    if kind == "null" and value is None or kind == "boolean" and type(value) is bool:
        return None
    if kind == "string" and isinstance(value, str):
        try:
            value.encode("utf-8")
        except UnicodeError:
            return f"{path} 不是有效 Unicode 文本。"
        if not (
            "const" in schema
            and value != schema["const"]
            or "enum" in schema
            and value not in schema["enum"]
            or "minLength" in schema
            and not schema["minLength"] <= len(value.strip()) <= schema["maxLength"]
            or "pattern" in schema
            and re.fullmatch(schema["pattern"], value) is None
        ):
            return None
    if (
        kind in {"integer", "number"}
        and type(value) in ({int} if kind == "integer" else {int, float})
        and schema["minimum"] <= value <= schema["maximum"]
        and math.isfinite(value)
    ):
        return None
    return f"{path or 'arguments'} 类型或范围不合法。"
