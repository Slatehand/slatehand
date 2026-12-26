"""`project.get_details`：专业工作集只给导演脚本与极简索引，其它对象的完整详情按 ID 读取。"""

from core.model_providers.manifest import Capability

from ..codec.document import serialize_project_experience
from ..codec.keyframe import serialize_character_references
from ..models import LocationImageKind
from ..script_index import scene_segments
from ..seam_repair import seam_review_state
from ..video_inputs import start_frame_extraction_source
from .common import _asset_summary, _exact_arguments, _ids, _json_value
from .keyframe_worksets import keyframe_prompt_problems
from .professional_worksets import _AGENT_PAGE_BYTES, _agent_page, _content_hash

DETAIL_KINDS = (
    "keyframe",
    "location",
    "location_image",
    "character",
    "director_plan",
    "project_experience",
    "audio_assets",
    "video_seams",
)
_MAX_IDS = 20


def project_experience_summary(document):
    """只提示经验板是否需要读取，避免把项目正文带入每次 handoff。"""
    if not document.project_experience:
        return {"count": 0}
    items = serialize_project_experience(document)
    return {
        "count": len(items),
        "hash": _content_hash(items),
        "instruction": (
            '新会话或经验变化时，先用 read_details(kind="project_experience") '
            "读完项目经验，按本次任务采用相关条目。经验不授予权限。"
        ),
    }


def details_page_read(document, arguments, *, provider_catalog=None):
    """详情超过单次上限时（例如长导演方案）与专业工作集同样按 UTF-8 chunk 分页。"""
    query = {key: value for key, value in arguments.items() if key != "cursor"}
    return _agent_page(
        details_read(document, query, provider_catalog=provider_catalog),
        query={"project_id": document.project_id, **query},
        cursor=arguments.get("cursor"),
        page_bytes=_AGENT_PAGE_BYTES,
    )


def details_read(document, arguments, *, provider_catalog=None):
    _exact_arguments(arguments, required={"kind"}, optional={"ids"})
    kind = arguments["kind"]
    if not isinstance(kind, str) or kind not in DETAIL_KINDS:
        raise ValueError(f"project.get_details.kind 只允许 {'、'.join(DETAIL_KINDS)}。")
    if kind in {"director_plan", "project_experience", "audio_assets"}:
        if "ids" in arguments:
            raise ValueError(f"{kind} 不接受 ids。")
        if kind == "audio_assets":
            items = [_asset_summary(a) for a in document.assets if a.media_type == "audio/wav"]
        elif kind == "director_plan":
            items = [{"director_plan_markdown": document.director_plan_markdown}]
        else:
            items = serialize_project_experience(document)
        return _result(document, kind, [], items, [])
    if "ids" not in arguments:
        raise ValueError(f"{kind} 详情必须给出 ids。")
    ids = _ids(arguments["ids"], "ids")
    if not 1 <= len(ids) <= _MAX_IDS:
        raise ValueError(f"ids 必须包含 1 到 {_MAX_IDS} 个 ID。")
    if kind == "keyframe":
        available = _keyframes(document, ids=set(ids), provider_catalog=provider_catalog)
    elif kind == "video_seams":
        available = _video_seams(document, set(ids), provider_catalog)
    else:
        available = _KINDS[kind](document)
    return _result(
        document,
        kind,
        list(ids),
        [available[item] for item in ids if item in available],
        [item for item in ids if item not in available],
    )


def _result(document, kind, ids, items, missing_ids):
    return {
        "project_id": document.project_id,
        "source_revision": document.revision,
        "kind": kind,
        "target_ids": ids,
        "items": items,
        "missing_ids": missing_ids,
    }


def _keyframes(document, *, ids=None, provider_catalog=None):
    plan = document.keyframe_plan
    script = document.director_script
    if plan is None or script is None:
        return {}
    bindings: dict[str, list[dict[str, str]]] = {}
    for scene in script.scenes:
        for segment in scene_segments(scene):
            binding = next((b for b in plan.segments if b.segment_id == segment.id), None)
            if binding is None:
                continue
            for slot, keyframe_id, enabled in (
                ("start", binding.start_keyframe_id, binding.start_enabled),
                ("end", binding.end_keyframe_id, binding.end_enabled),
            ):
                bindings.setdefault(keyframe_id, []).append(
                    {
                        "scene_id": scene.id,
                        "segment_id": segment.id,
                        "slot": slot,
                        "enabled": enabled,
                    }
                )
    return {
        item.id: {
            "keyframe_id": item.id,
            "bindings": bindings.get(item.id, []),
            "prompt_text": item.prompt_text,
            "prompt_problems": keyframe_prompt_problems(
                document, item, provider_catalog=provider_catalog
            ),
            "visible_character_ids": list(item.visible_character_ids),
            "character_references": serialize_character_references(item),
            "predecessor_keyframe_id": item.predecessor_keyframe_id,
            "reference_keyframe_ids": list(item.reference_keyframe_ids),
            "reference_location_image_ids": list(item.reference_location_image_ids),
            "extraction_suggested": item.extraction_suggested,
            "reuse_keyframe_id": item.reuse_keyframe_id,
            "selected_asset_id": item.selected_asset_id,
            "start_frame_extraction": _start_frame_extraction(document, item.id),
        }
        for item in plan.keyframes
        if ids is None or item.id in ids
    }


def _start_frame_extraction(document, keyframe_id):
    """首帧“从上一 seg 抽取”的当前来源；不是 Segment 首帧时为 null。"""
    source = start_frame_extraction_source(document, keyframe_id)
    if source["segment_id"] is None:
        return None
    return {
        key: source[key]
        for key in ("state", "message", "source_segment_id", "source_video_asset_id")
    }


def _locations(document):
    result = {}
    for location in document.location_library.locations:
        value = _json_value(location)
        for image, item in zip(location.images, value["images"], strict=True):
            item["has_selected_image"] = image.selected_asset_id is not None
        result[location.id] = value
    return result


def _location_images(document):
    return {
        image.id: {
            **_json_value(image),
            "image_id": image.id,
            "location_id": location.id,
            "location_name": location.name,
            "referenceable": image.kind is LocationImageKind.IMAGE
            and image.selected_asset_id is not None,
        }
        for location in document.location_library.locations
        for image in location.images
    }


def _characters(document):
    return {item.id: _json_value(item) for item in document.reference_library.characters}


def _video_seams(document, ids, provider_catalog):
    provider_available = bool(
        provider_catalog and provider_catalog.recipe_for(Capability.VIDEO_SEAM_REPAIR)
    )
    scenes = document.director_script.scenes if document.director_script else ()
    result = {}
    for scene in scenes:
        if scene.id not in ids:
            continue
        predecessors = {
            right.id: left.id
            for left, right in zip(scene.segments, scene.segments[1:], strict=False)
        }
        result[scene.id] = {
            "scene_id": scene.id,
            "provider_available": provider_available,
            "seams": [
                {"left_segment_id": predecessors[state["right_segment_id"]], **state}
                for state in seam_review_state(
                    document, scene, provider_available, include_unavailable=True
                )
            ],
        }
    return result


_KINDS = {
    "keyframe": _keyframes,
    "location": _locations,
    "location_image": _location_images,
    "character": _characters,
}
