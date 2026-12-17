"""人和 Agent 共源的只读故事投影；不承担授权、状态迁移或媒体寻址。"""

from __future__ import annotations

import hashlib
import json

from ..codec.dialogue import chorus_fields
from ..models import StructuredDirectorDocument
from ..prompt_worksets import keyframe_workset, video_prompt_workset
from ..script_index import shot_segments
from .common import (
    ReadResultTooLarge,
    _ids,
    _json_value,
    _validate_result_bounds,
)
from .dependencies import _get_dependencies
from .video_recipes import keyframe_video_context

PROJECTION_VERSION = 2
_TEXT_PREVIEW = 240


def build_semantic_projection(
    document: StructuredDirectorDocument,
    request: dict[str, object],
    *,
    provider_recipes=None,
    provider_catalog=None,
) -> dict[str, object]:
    """严格显式 scope；分页游标绑定项目、revision 和完整查询，不能作为授权凭证。"""
    if (
        not isinstance(request, dict)
        or not {"level", "scope"} <= request.keys()
        or (
            request.keys() - {"level", "scope", "ids", "parent_id", "extensions", "limit", "cursor"}
        )
    ):
        raise ValueError("semantic projection 请求缺少 scope/level 或含未声明字段。")
    level = request["level"]
    if not isinstance(level, str) or level not in {"outline", "scene", "shot", "segment"}:
        raise ValueError("semantic projection level 不合法。")
    extensions = request.get("extensions", [])
    if (
        not isinstance(extensions, list)
        or any(
            not isinstance(item, str)
            or item not in {"text", "selection", "dependencies", "video_prompt", "keyframe"}
            for item in extensions
        )
        or len(extensions) != len(set(extensions))
    ):
        raise ValueError("semantic projection extensions 不合法或重复。")
    if set(extensions) & {"video_prompt", "keyframe"} and level != "segment":
        raise ValueError("专业Prompt扩展只接受Segment层级。")
    scope = request["scope"]
    scenes = () if document.director_script is None else document.director_script.scenes
    if level == "outline":
        if scope != {"project_id": document.project_id} or "ids" in request:
            raise ValueError("outline 必须显式指定当前 project_id scope，不能带 ids。")
    else:
        if not isinstance(scope, dict) or set(scope) != {"scene_ids"}:
            raise ValueError("详情必须显式指定 scene_ids scope。")
        scene_ids = _ids(scope["scene_ids"], "scope.scene_ids")
        if len(scene_ids) > 100:
            raise ValueError("scope 最多包含 100 个 Scene。")
        if set(scene_ids) - {scene.id for scene in scenes}:
            raise ValueError("scope 包含未知 Scene ID。")
        scenes = tuple(scene for scene in scenes if scene.id in scene_ids)
    parent_id = request.get("parent_id")
    if "parent_id" in request:
        if level != "segment":
            raise ValueError("parent_id 只接受 Segment 的 Scene 父节点。")
        _ids([parent_id], "parent_id")
        if parent_id not in {scene.id for scene in scenes}:
            raise ValueError("parent_id 未知或越出显式 Scene scope。")
    if level in {"outline", "scene"}:
        if level == "scene" and "ids" in request:
            raise ValueError("Scene 层仅使用 scene_ids scope，不接受 ids。")
        nodes = [(scene, scene) for scene in scenes]
    else:
        ids = _ids(request["ids"], "ids") if "ids" in request else None
        if ids is not None and len(ids) > 100:
            raise ValueError("ids 最多包含 100 个节点。")
        nodes = [
            (scene, node)
            for scene in scenes
            if parent_id is None or scene.id == parent_id
            for node in (scene.shots if level == "shot" else scene.segments)
            if ids is None or node.id in ids
        ]
        if ids is not None and set(ids) != {node.id for _, node in nodes}:
            raise ValueError("节点 ID 未知或越出 scene_ids scope。")
    limit = request.get("limit", 30)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ValueError("limit 必须为 1 到 100 的整数。")
    query_digest = hashlib.sha256(
        json.dumps(
            {
                "project_id": document.project_id,
                # cursor 只绑定查询与有序节点列表：无关写入推进 revision 不让续读失效。
                "node_ids": [node.id for _, node in nodes],
                "version": PROJECTION_VERSION,
                "request": {key: value for key, value in request.items() if key != "cursor"},
            },
            sort_keys=True,
            ensure_ascii=False,
        ).encode()
    ).hexdigest()
    offset = 0
    if "cursor" in request:
        cursor = request["cursor"]
        if not isinstance(cursor, str):
            raise ValueError("cursor 不合法。")
        parts = cursor.split(":")
        if (
            len(parts) != 2
            or parts[0] != query_digest
            or not parts[1].isascii()
            or (not parts[1].isdigit())
        ):
            raise ValueError("cursor 不属于当前查询，或节点列表已变化，请重新读取。")
        offset = int(parts[1])
        if offset >= len(nodes):
            raise ValueError("cursor 超出结果范围。")
    assets = {asset.id: asset for asset in document.assets}

    def text(value):
        return value if "text" in extensions or value is None else value[:_TEXT_PREVIEW]

    items = []
    for scene, node in nodes[offset : offset + limit]:
        kind = "scene" if level == "outline" else level
        source = f"director_script.scenes[id={scene.id}]"
        if kind != "scene":
            source += f".{kind}s[id={node.id}]"
        item = {
            "id": node.id,
            "kind": kind,
            "scene_id": scene.id,
            "driver": scene.driver,
            "parent": {"kind": "project", "id": document.project_id}
            if kind == "scene"
            else {"kind": "scene", "id": scene.id},
            "provenance": {"source": "project.json", "field": source},
        }
        if kind == "scene":
            item.update(
                title=scene.title,
                summary=text(scene.summary),
                shot_count=len(scene.shots),
                segment_count=len(scene.segments),
            )
            item["narration"] = [
                {
                    "id": cue.id,
                    **{
                        language.value: {
                            "text": text(track.text),
                            "selected_audio_asset_id": track.selected_audio_asset_id,
                            "duration_seconds": assets[
                                track.selected_audio_asset_id
                            ].duration_seconds
                            if track.selected_audio_asset_id in assets
                            else None,
                            "duration_source": "selected_audio_asset"
                            if track.selected_audio_asset_id
                            else None,
                        }
                        for language, track in cue.tracks
                    },
                    "timing": (
                        "旁白覆盖本 Scene 全部 Segment，以所选语言已选音频中最长的一条为时间基准。"
                    ),
                }
                for cue in scene.narration_cues
            ]
            if level == "scene":
                item["setting"] = text(scene.setting)
        elif kind == "shot":
            item.update(
                action=text(node.action),
                composition=text(node.composition),
                camera_movement=text(node.camera_movement),
                audio_direction=text(node.audio_direction),
                visible_character_ids=list(node.visible_character_ids),
                transition_in=text(node.transition_in),
                segment_ids=[segment.id for segment in shot_segments(scene, node.id)],
            )
        else:
            item.update(
                shot_ids=list(node.shot_ids),
                action=text(node.action),
                duration_estimate_seconds=node.duration_estimate_seconds,
                dialogue_lines=[
                    {
                        "id": line.id,
                        "character_id": line.character_id,
                        "speaker_label": line.speaker_label,
                        **(
                            {"chorus_character_ids": list(line.chorus_character_ids)}
                            if line.chorus_character_ids
                            else {}
                        ),
                        "voice_description": text(line.voice_description),
                        "text": text(line.text),
                        "delivery": text(line.delivery),
                    }
                    for line in node.dialogue_lines
                ],
                boundary_from_previous=None
                if node.boundary_from_previous is None
                else {
                    "reason": node.boundary_from_previous.reason.value,
                    "continuity_instruction": text(
                        node.boundary_from_previous.continuity_instruction
                    ),
                },
            )
        if "selection" in extensions:
            item["selection"] = _selection(document, kind, node)
        if "dependencies" in extensions:
            item["dependencies"] = _dependencies(document, kind, node.id, catalog=provider_catalog)
        if "video_prompt" in extensions:
            item["video_prompt"] = _optional_workset(
                _projected_video_prompt,
                document,
                node.id,
                provider_recipes=provider_recipes,
                provider_catalog=provider_catalog,
            )
        if "keyframe" in extensions:
            item["keyframe"] = _optional_workset(
                keyframe_workset, document, node.id, provider_catalog=provider_catalog
            )
        if kind == "segment" and set(extensions) & {"selection", "keyframe", "video_prompt"}:
            item["video_inputs"] = keyframe_video_context(
                document, node.id, provider_recipes, provider_catalog
            )
        items.append(item)
    next_offset = offset + len(items)
    result = {
        "projection_version": PROJECTION_VERSION,
        "project_id": document.project_id,
        "revision": document.revision,
        "script_revision": None
        if document.director_script is None
        else document.director_script.revision,
        "level": level,
        "scope": _json_value(scope),
        "extensions": list(extensions),
        "text_mode": "full" if "text" in extensions else "preview",
        "text_preview_characters": _TEXT_PREVIEW,
        "items": items,
        "total": len(nodes),
        "next_cursor": f"{query_digest}:{next_offset}" if next_offset < len(nodes) else None,
    }
    if parent_id is not None:
        result["parent_id"] = parent_id
    # 页超出结果界时从尾部折半收缩，余下节点经 next_cursor 续读；只有单个节点超界才拒绝。
    while len(items) > 1:
        try:
            _validate_result_bounds(result)
            return result
        except ReadResultTooLarge:
            del items[max(1, len(items) // 2) :]
            result["next_cursor"] = f"{query_digest}:{offset + len(items)}"
    _validate_result_bounds(result)
    return result


def _optional_workset(build, *args, **kwargs):
    """扩展只是读取：生产前置未满足时标记未就绪并给出原因，不让整次读取失败。"""
    try:
        return build(*args, **kwargs)
    except ValueError as exc:
        return {"available": False, "reason": str(exc)}


def _projected_video_prompt(document, segment_id, **options):
    """故事投影里的视频工作集不重复 Segment 级 video_inputs，也不内联可绑定 Asset 清单。

    绑定素材时读取 read_professional_workset(capability="video_prompt") 的完整 bindable_assets。
    """
    workset = video_prompt_workset(document, segment_id, **options)
    projected = {
        key: value
        for key, value in workset.items()
        if key not in {"bindable_assets", "video_inputs"}
    }
    projected["bindable_assets_tool"] = "read_professional_workset"
    return projected


def _selection(document, kind, node):
    if kind == "scene":
        location_id = node.location_id
        location = None if location_id is None else document.location_library.location(location_id)
        return {
            "location_id": location_id,
            "state_id": node.state_id,
            "location_image_asset_ids": []
            if location is None
            else [
                image.selected_asset_id
                for image in location.images
                if image.selected_asset_id is not None
            ],
        }
    if kind == "shot":
        return {"detail_level": "segment"}
    node_id = node.id
    line_ids = {line.id for line in node.dialogue_lines}
    dialogue_items = () if document.dialogue_plan is None else document.dialogue_plan.items
    plan = document.keyframe_plan
    binding = next(
        (x for x in (() if plan is None else plan.segments) if x.segment_id == node_id), None
    )
    frames = {} if plan is None else {frame.id: frame for frame in plan.keyframes}
    video_plan = document.video_plan
    video = next(
        (x for x in (() if video_plan is None else video_plan.segments) if x.segment_id == node_id),
        None,
    )
    return {
        "dialogue_audio": [
            {
                "dialogue_line_id": item.dialogue_line_id,
                **chorus_fields(item),
                "selected_audio_asset_id": item.selected_audio_asset_id,
                "start_seconds": item.start_seconds,
            }
            for item in dialogue_items
            if item.dialogue_line_id in line_ids
        ],
        "keyframes": []
        if binding is None
        else [
            {
                "slot": slot,
                "enabled": enabled,
                "keyframe_id": frame_id,
                "selected_asset_id": frames[frame_id].selected_asset_id,
            }
            for slot, enabled, frame_id in (
                ("start", binding.start_enabled, binding.start_keyframe_id),
                ("end", binding.end_enabled, binding.end_keyframe_id),
            )
        ],
        "video_asset_id": None if video is None else video.selected_asset_id,
        "upscaled_asset_id": None if video is None else video.upscaled_asset_id,
    }


def _dependencies(document, kind, node_id, *, catalog=None):
    if kind == "scene":
        return {"detail_level": "shot"}
    if kind == "shot":
        return {"detail_level": "segment"}
    action = "video.generate"
    # 与 read_tools 的 project.get_dependencies reader 走同一实现（含参数校验与结果界）。
    result = _get_dependencies(
        document, {"action": action, "target_ids": [node_id]}, catalog=catalog
    )
    _validate_result_bounds(result)
    return {
        "informational_only": True,
        "source": "project.get_dependencies",
        "result": result,
    }


def build_semantic_tree(
    document: StructuredDirectorDocument,
    scene_ids: tuple[str, ...],
    *,
    full_text: bool = False,
) -> dict[str, object]:
    """将显式 scope 的分页事实组装成任务所需树；保留源元数据，不引入新领域事实。"""
    if not scene_ids:
        raise ValueError("任务上下文缺少 Scene scope，不能扩大为全项目。")
    scope = {"scene_ids": list(scene_ids)}
    extensions = ["text"] if full_text else []

    def read(level):
        # 过大的页由投影自动收缩，这里只沿 cursor 续读。
        request = {"level": level, "scope": scope, "extensions": extensions, "limit": 25}
        values = []
        while True:
            page = build_semantic_projection(document, request)
            values.extend(page["items"])
            if page["next_cursor"] is None:
                return values
            request["cursor"] = page["next_cursor"]

    scenes, shots, segments = read("scene"), read("shot"), read("segment")
    shots_by_scene: dict[str, list] = {}
    segments_by_scene: dict[str, list] = {}
    for shot in shots:
        shots_by_scene.setdefault(shot["scene_id"], []).append(shot)
    for segment in segments:
        segments_by_scene.setdefault(segment["scene_id"], []).append(segment)
    for scene in scenes:
        scene["narration_cues"] = scene.pop("narration")
        scene["shots"] = shots_by_scene.get(scene["id"], [])
        scene["segments"] = segments_by_scene.get(scene["id"], [])
    return {
        "projection_version": PROJECTION_VERSION,
        "project_id": document.project_id,
        "scope": scope,
        "text_mode": "full" if full_text else "preview",
        "scenes": scenes,
    }
