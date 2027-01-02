"""Authorized footage operations and atomic adoption into the project authority."""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from collections import defaultdict
from dataclasses import asdict, replace
from pathlib import Path

from core.application.caller import AccessDenied, authorize_command, current_caller
from core.application.requests import canonical
from core.director_commands.models import (
    CommandExecution,
    CommandReceipt,
    DirectorCommand,
    director_command_id,
)
from core.director_commands.video_commands import VideoSelectionClear
from core.media_assets.mp4_frames import (
    mp4_matches_frame_grid,
    read_mp4_video_frames,
    read_mp4_video_size,
)
from core.media_tools.ffmpeg import OUTPUT_CANVAS
from core.model_providers.footage import MAX_CLIP_BYTES, FootageError, FootagePort
from core.structured_director.application_requests import (
    commit_application_result,
    execution_from,
    existing_request,
    request_for,
)
from core.structured_director.assembly_timeline import (
    _align_duration_ranges,
    _clip_starts,
    _scene_clip_transitions,
)
from core.structured_director.errors import RevisionConflictError
from core.structured_director.media_submission.support import _ASSEMBLY_TRANSITION_SECONDS
from core.structured_director.models import StructuredDirectorStatus
from core.structured_director.narration_timing import (
    narration_audio_seconds,
    narration_scene_visual_seconds,
    narration_start_offset_seconds,
)
from core.structured_director.reads.workflow_state import require_workflow_action
from core.structured_director.video_inputs import effective_video
from core.structured_director.video_mutations import _reject_active_segment_video_generation

_FPS = 24
_US = 1_000_000
_WRITE = {
    "attach_footage_candidate": "footage.attach",
    "select_footage_candidate": "footage.select",
}


def _us(seconds: float) -> int:
    return round(seconds * _US)


def _revision(document, expected):
    if expected is not None and document.revision != expected:
        raise RevisionConflictError(
            "项目已修改，请重新读取目标。",
            expected_revision=expected,
            current_revision=document.revision,
        )


def _scope(port, project_id, collection):
    scope = next(
        (item for item in _scopes(port, project_id) if item.collection == collection), None
    )
    if scope is None:
        raise AccessDenied("footage_denied", "当前项目素材库未授权。")
    return scope


def _scopes(port, project_id):
    caller = current_caller.get()
    if (
        port is None
        or caller is None
        or caller.expires_at <= time.time()
        or project_id not in caller.project_ids
        or "project.read" not in caller.capabilities
    ):
        return ()
    return tuple(
        replace(scope, index=False, attach=False)
        if scope.project_owned
        and caller.role == "agent"
        and "project.execute" not in caller.capabilities
        else scope
        for scope in port.collections(project_id, caller.id, caller.role)
    )


def _permissions(scope):
    return {
        "collection": scope.collection,
        "index": scope.index,
        "preview": scope.preview,
        "attach": scope.attach,
        "original_audio": scope.original_audio,
        **({"project_owned": True} if scope.project_owned else {}),
    }


def access(port: FootagePort | None, project_id: str | None = None) -> dict:
    caller = current_caller.get()
    if caller is None:
        return {"projects": []}
    ids = [project_id] if project_id else sorted(caller.project_ids)
    result = []
    for key in ids:
        scopes = _scopes(port, key)
        if scopes:
            result.append(
                {"project_id": key, "collections": [_permissions(scope) for scope in scopes]}
            )
    return {"projects": result}


def _scene(document, scene_id):
    script = document.director_script
    scene = next((item for item in script.scenes if item.id == scene_id), None) if script else None
    if scene is None:
        raise FootageError("footage_target_missing", "目标 Scene 不存在。")
    return scene


def _planning(document, scene_id):
    scene = _scene(document, scene_id)
    script = document.director_script
    videos = (
        {item.segment_id: item for item in document.video_plan.segments}
        if document.video_plan
        else {}
    )
    bindings = (
        {item.segment_id: item for item in document.keyframe_plan.segments}
        if document.keyframe_plan
        else {}
    )
    assets = {item.id: item for item in document.assets}
    tracks = []
    pending = False
    for cue in scene.narration_cues:
        for language, track in cue.tracks:
            try:
                duration = narration_audio_seconds(cue, language, assets)
            except ValueError:
                duration = None
                pending = True
            tracks.append(
                {
                    "cue_id": cue.id,
                    "language": language.value,
                    "asset_id": track.selected_audio_asset_id,
                    "duration_us": None if duration is None else _us(duration),
                }
            )
    narration_start = None
    if tracks and not pending:
        longest = max(track["duration_us"] for track in tracks)
        narration_start = _us(narration_start_offset_seconds(script.scenes, scene, longest / _US))
    transitions = _scene_clip_transitions(scene.segments, videos, bindings)
    issues = []
    durations = []
    effective_ids = []
    for segment in scene.segments:
        selected = effective_video(document, segment.id)
        effective_ids.append(selected)
        selected_asset = assets.get(selected)
        actual = None if selected_asset is None else selected_asset.duration_seconds
        if selected and not actual:
            issues.append({"code": "missing_video_duration", "segment_id": segment.id})
        durations.append(actual or segment.duration_estimate_seconds)
    if tracks and not pending and durations:
        required = narration_scene_visual_seconds(script.scenes, scene, longest / _US)
        try:
            durations = _align_duration_ranges(
                durations,
                [(0, len(durations) - 1, required)],
                _ASSEMBLY_TRANSITION_SECONDS,
                transitions,
            )
        except ValueError as exc:
            issues.append({"code": "narration_timing_conflict", "message": str(exc)})
    starts = _clip_starts(durations, _ASSEMBLY_TRANSITION_SECONDS, transitions)
    segments = []
    for segment, duration, start, transition, selected in zip(
        scene.segments,
        durations,
        starts,
        transitions,
        effective_ids,
        strict=True,
    ):
        video = videos.get(segment.id)
        first_frame = round(start * _FPS)
        last_frame = round((start + duration) * _FPS)
        segments.append(
            {
                "segment_id": segment.id,
                "shot_ids": list(segment.shot_ids),
                "start_us": _us(first_frame / _FPS),
                "frames": last_frame - first_frame,
                "transition": transition,
                "duration_us": _us(duration),
                "source_duration_us": (
                    _us(assets[selected].duration_seconds)
                    if selected in assets and assets[selected].duration_seconds
                    else None
                ),
                "has_scripted_dialogue": bool(segment.dialogue_lines),
                "selected_asset_id": None if video is None else video.selected_asset_id,
                "upscaled_asset_id": None if video is None else video.upscaled_asset_id,
            }
        )
    return {
        "scene_id": scene.id,
        "fps": _FPS,
        "segments": segments,
        "narration": {"tracks": tracks, "start_us": narration_start, "ready": not pending},
        "timing_ready": script.production_baseline_revision == script.revision
        and not pending
        and not issues,
        "timing_issues": issues,
    }


def _binding(document, request, *, writable=False):
    scene_id = request["scene_id"]
    segment_id = request["segment_id"]
    scene = _scene(document, scene_id)
    plan = _planning(document, scene_id)
    target = next(
        (segment for segment in plan["segments"] if segment["segment_id"] == segment_id), None
    )
    if target is None:
        raise FootageError("footage_target_missing", "目标 Segment 不属于该 Scene。")
    segment = next(item for item in scene.segments if item.id == segment_id)
    if segment.dialogue_lines:
        raise FootageError(
            "footage_scripted_dialogue", "含脚本对白的 Segment 请沿用正式对白与视频制作。"
        )
    if plan["timing_issues"]:
        issue = plan["timing_issues"][0]
        raise FootageError(issue["code"], issue.get("message", "已有视频缺少可用的真实时长。"))
    if target["frames"] < 5:
        raise FootageError(
            "footage_target_duration", "目标时长不足五帧，请先调整 Scene 的片段时序。"
        )
    if (
        not plan["timing_ready"]
        or not document.workspace_layers.videos_unlocked
        or document.video_plan is None
    ):
        raise FootageError(
            "footage_timing_not_ready", "请先完成所需旁白选用、生产时序和视频层解锁。"
        )
    if target["selected_asset_id"] != request["expected_previous_asset_id"]:
        raise FootageError("footage_selection_changed", "当前 Segment 选用与预期不符，请重新读取。")
    if writable:
        if document.active_director_run is not None:
            raise FootageError(
                "action_not_allowed", "当前工作任务占用项目写入，请待任务完成后再挂接实录。"
            )
        if document.status is StructuredDirectorStatus.APPROVED:
            raise FootageError("action_not_allowed", "请先显式重新开放生产。")
        require_workflow_action(document, "video.select_candidate")
        _reject_active_segment_video_generation(document, segment_id)
    covered_shots = [asdict(shot) for shot in scene.shots if shot.id in target["shot_ids"]]
    keyframe_binding = (
        next(
            (
                asdict(item)
                for item in document.keyframe_plan.segments
                if item.segment_id == segment_id
            ),
            None,
        )
        if document.keyframe_plan
        else None
    )
    data = {
        "scene_id": scene_id,
        "project_id": document.project_id,
        "aspect_ratio": document.aspect_ratio.value,
        "target": target,
        "segment": asdict(segment),
        "scene": {
            key: getattr(scene, key)
            for key in ("title", "summary", "setting", "location_id", "state_id", "driver")
        },
        "shots": covered_shots,
        "narration": plan["narration"],
        "keyframe_binding": keyframe_binding,
    }
    return hashlib.sha256(canonical(data).encode()).hexdigest(), target


def _history(document):
    current_generations = {generation.id for generation in document.generations}
    present = {asset.id for asset in document.assets}
    scenes = (
        {
            segment.id: scene.id
            for scene in document.director_script.scenes
            for segment in scene.segments
        }
        if document.director_script
        else {}
    )
    for record in document.application_requests:
        if record.operation != "footage.attach" or record.receipt_json is None:
            continue
        data = json.loads(record.receipt_json)["data"]
        if data["asset_id"] not in present or not any(
            item in current_generations for item in data["generation_ids"]
        ):
            continue
        yield {
            **data,
            "receipt_id": record.request_id[:32],
            "revision": record.result_revision,
            "scene_id": scenes.get(data["segment_id"], data["scene_id"]),
        }


def _usage(document, arguments):
    vids = (
        {item.segment_id: item for item in document.video_plan.segments}
        if document.video_plan
        else {}
    )
    rows = []
    for row in _history(document):
        if "scene_ids" in arguments and row["scene_id"] not in arguments["scene_ids"]:
            continue
        if "segment_ids" in arguments and row["segment_id"] not in arguments["segment_ids"]:
            continue
        current = vids.get(row["segment_id"])
        selected = current is not None and current.selected_asset_id == row["asset_id"]
        if arguments.get("mode", "selected") == "selected" and not selected:
            continue
        rows.append({**row, "selected": selected})
    possible = defaultdict(set)
    for row in rows:
        possible[(row["segment_id"], row["asset_id"])].add(row["provenance"]["origin_id"])
    if "cursor" in arguments:
        offset = next(
            (i for i, item in enumerate(rows) if item["receipt_id"] == arguments["cursor"]), None
        )
        if offset is None:
            raise FootageError("footage_cursor_stale", "素材用量游标已过期，请重新读取。")
        rows = rows[offset + 1 :]
    limit = arguments.get("limit", 20)
    return {
        "revision": document.revision,
        "rows": [
            {**row, "ambiguous_origin": len(possible[(row["segment_id"], row["asset_id"])]) > 1}
            for row in rows[:limit]
        ],
        "next_cursor": rows[limit - 1]["receipt_id"] if len(rows) > limit else None,
    }


def _reserved(document):
    current = (
        {item.segment_id: item.selected_asset_id for item in document.video_plan.segments}
        if document.video_plan
        else {}
    )
    return [
        (row["segment_id"], row["provenance"])
        for row in _history(document)
        if current.get(row["segment_id"]) == row["asset_id"]
    ]


def _assign(rows, queries):
    """Reserve scarce hits first. Return suggestions, leaving unsupported demands unresolved."""
    occupied = []
    # Equal availability preserves the input order. Individual alternatives remain reviewable.
    by_key = {query["key"]: query for query in queries}
    ready = [row for row in rows if by_key[row["key"]].get("fit")]
    for row in sorted(ready, key=lambda r: len(r["hits"])):
        fit = by_key[row["key"]]["fit"]
        row["suggested_hit"] = None
        if fit["selected_asset_id"] is not None:
            row["issues"].append("existing_selection_protected")
            continue
        for hit in row["hits"]:
            timing = hit["fit"]
            if timing["state"] != "ok" or hit["missing"]:
                continue
            a, b = timing["range_us"]
            overlap = any(
                digest == hit["source_sha256"] and a < end and b > start
                for digest, start, end in occupied
            )
            if not fit["allow_reuse"] and (overlap or timing["reused_us"]):
                continue
            row["suggested_hit"] = hit["hit"]
            occupied.append((hit["source_sha256"], a, b))
            break
        if row["suggested_hit"] is None:
            row["issues"].append("unresolved")


def _search(port, scope, store, document, arguments):
    queries = []
    images = {}
    reserved = _reserved(document)
    for query in arguments["queries"]:
        copied = {"limit": 3, **query}
        if "fit" in query:
            fit = query["fit"]
            plan = _planning(document, fit["scene_id"])
            target = next(
                (item for item in plan["segments"] if item["segment_id"] == fit["segment_id"]), None
            )
            if target is None:
                raise FootageError("footage_target_missing", "匹配目标不属于指定 Scene。")
            if (
                plan["timing_ready"]
                and target["frames"] >= 5
                and not target["has_scripted_dialogue"]
            ):
                anchor = fit.get("anchor_us")
                length = round(target["frames"] * _US / _FPS)
                offset = None if anchor is None else anchor - target["start_us"]
                if offset is not None and not 0 <= offset < length:
                    raise FootageError(
                        "invalid_footage_anchor", "旁白锚点不在目标 Segment 的时间范围内。"
                    )
                copied["fit"] = {
                    "frames": target["frames"],
                    "offset_us": offset,
                    "selected_asset_id": target["selected_asset_id"],
                    "allow_reuse": fit.get("allow_reuse", False),
                    "reserved": [
                        {"source_sha256": item["source_sha256"], "range_us": item["range_us"]}
                        for segment, item in reserved
                        if segment != target["segment_id"]
                    ],
                }
            else:
                copied.pop("fit")
                copied["_fit_issue"] = (
                    "footage_scripted_dialogue"
                    if target["has_scripted_dialogue"]
                    else "timing_not_ready"
                )
        if (asset_id := query.get("image_asset_id")) and asset_id not in images:
            asset = next(
                (
                    item
                    for item in document.assets
                    if item.id == asset_id and item.media_type.startswith("image/")
                ),
                None,
            )
            if asset is None or asset.byte_count > 16 * 1024 * 1024:
                raise FootageError(
                    "footage_reference_unavailable", "参考图须为不超过 16 MiB 的项目图片。"
                )
            images[asset_id] = store.read_asset_content(asset)
        queries.append(copied)
    result = port.search(scope, queries, images)
    _assign(result["rows"], queries)
    for row, request, query in zip(result["rows"], arguments["queries"], queries, strict=True):
        if "fit" in request and "fit" not in query:
            row["issues"].append(query["_fit_issue"])
    return {"revision": document.revision, **result}


def _inspect(port, document, scope, arguments):
    request = {**arguments}
    if request["view"] == "sources":
        request.setdefault("limit", 12)
    if request["view"] == "relink":
        applicable = [
            item["provenance"]
            for item in _history(document)
            if item["segment_id"] == request["segment_id"]
            and item["asset_id"] == request["asset_id"]
            and item["provenance"]["collection"] == scope.collection
            and request.get("origin_id", item["provenance"]["origin_id"])
            == item["provenance"]["origin_id"]
        ]
        options = {
            (item["origin_id"], item["source_sha256"], tuple(item["range_us"]))
            for item in applicable
        }
        if len(options) != 1:
            raise FootageError(
                "footage_origin_ambiguous" if options else "footage_origin_missing",
                "请选择唯一可确认的素材来源和区间。",
            )
        origin, source, interval = options.pop()
        request = {
            "view": "relink",
            "origin_id": origin,
            "source_sha256": source,
            "range_us": list(interval),
        }
    return {"revision": document.revision, **port.inspect(scope, request)}


def _validate_artifact(artifact, frames, aspect_ratio):
    if (
        not 0 < len(artifact.content) <= MAX_CLIP_BYTES
        or hashlib.sha256(artifact.content).hexdigest() != artifact.sha256
    ):
        raise FootageError("footage_artifact_invalid", "裁片摘要或大小校验失败。")
    metadata = read_mp4_video_frames(artifact.content)
    if (
        metadata is None
        or metadata.duration_seconds is None
        or abs(metadata.duration_seconds - frames / _FPS) > 1 / _FPS
        or read_mp4_video_size(artifact.content) != OUTPUT_CANVAS[aspect_ratio]
        or not mp4_matches_frame_grid(artifact.content, frame_count=frames, fps=_FPS)
    ):
        raise FootageError("footage_artifact_invalid", "裁片的 MP4 时长或 24 fps 帧网格不匹配。")


def _write_result(execution):
    data = execution.data
    if "generation_ids" in data and not data["generation_ids"]:
        data = {**data, "asset_id": None, "historical": True}
    return {
        "revision": execution.document.revision,
        "receipt": asdict(execution.receipt),
        "replay": execution.replay,
        "data": data,
    }


async def _write(service, port, project_id, name, arguments):
    caller = current_caller.get()
    command = DirectorCommand(
        _WRITE[name],
        arguments["expected_revision"],
        arguments["idempotency_key"],
        {
            key: value
            for key, value in arguments.items()
            if key not in {"expected_revision", "idempotency_key"}
        },
    )
    if caller is None:
        raise AccessDenied("footage_denied", "素材写入需要授权。")
    authorize_command(caller, project_id, asdict(command))
    store = service._store
    document = store.read()
    previous = existing_request(document, request_for(caller, command, project_id))
    if previous is not None:
        return _write_result(execution_from(document, previous, replay=True))
    scope = _scope(port, project_id, arguments["collection"])
    if not scope.attach:
        raise AccessDenied("footage_denied", "此素材集合未授权挂接到项目。")
    _revision(document, command.expected_revision)
    binding, target = _binding(document, arguments, writable=True)
    artifact = None
    if name == "attach_footage_candidate":
        artifact = await asyncio.to_thread(port.redeem, scope, arguments["ticket"], binding)
        await asyncio.to_thread(
            _validate_artifact, artifact, target["frames"], document.aspect_ratio.value
        )

    def apply(old):
        segment_id = arguments["segment_id"]
        scene_id = arguments["scene_id"]
        old_asset_id = arguments["expected_previous_asset_id"]
        command_id = director_command_id(command)
        if artifact is not None:
            if any(
                row["provenance"].get("render_job_id") == artifact.provenance.get("render_job_id")
                for row in _history(old)
                if artifact.provenance.get("render_job_id")
            ):
                raise FootageError("footage_ticket_used", "该裁片票据已挂接，请使用原幂等键重放。")

            updated, asset_id, generation_id = store.ingest_footage_candidate(
                segment_id=segment_id,
                content=artifact.content,
                expected_revision=old.revision,
            )
            result = {
                "segment_id": segment_id,
                "scene_id": scene_id,
                "asset_id": asset_id,
                "generation_ids": [generation_id],
                "provenance": artifact.provenance,
                "previous_asset_id": old_asset_id,
                "selected": False,
            }
            receipt = CommandReceipt(
                command_id,
                "succeeded",
                old.revision,
                updated.revision,
                (result["asset_id"], *result["generation_ids"]),
            )
            return CommandExecution(updated, receipt, result)

        asset_id = arguments["asset_id"]
        history = [
            row
            for row in _history(old)
            if row["segment_id"] == segment_id
            and row["provenance"]["collection"] == scope.collection
        ]
        if not (
            any(
                row["asset_id"] == asset_id
                and (asset_id == old_asset_id or row["previous_asset_id"] == old_asset_id)
                for row in history
            )
            or any(
                row["asset_id"] == old_asset_id and row["previous_asset_id"] == asset_id
                for row in history
            )
        ):
            raise FootageError(
                "footage_selection_denied", "只能选择该段的实录候选，或恢复挂接时记录的原选择。"
            )
        if asset_id == old_asset_id:
            updated = old
        elif asset_id is None:
            updated, _ = store.clear_segment_video_selection(
                VideoSelectionClear((scene_id,), segment_id),
                expected_revision=old.revision,
                command_id=command_id,
            )
        else:
            updated = store.select_segment_video(
                segment_id=segment_id,
                asset_id=asset_id,
                scope_scene_ids=(scene_id,),
                expected_revision=old.revision,
            )
        receipt = CommandReceipt(
            command_id,
            "noop" if updated is old else "succeeded",
            old.revision,
            updated.revision,
            (segment_id,),
        )
        return CommandExecution(
            updated,
            receipt,
            {
                "segment_id": segment_id,
                "asset_id": asset_id,
                "previous_asset_id": old_asset_id,
            },
        )

    async with service._lock:
        authorize_command(caller, project_id, asdict(command))
        document = store.read()
        request = request_for(caller, command, project_id)
        previous = existing_request(document, request)
        if previous is not None:
            return _write_result(execution_from(document, previous, replay=True))
        _revision(document, command.expected_revision)
        if _scope(port, project_id, arguments["collection"]) != scope:
            raise AccessDenied("footage_denied", "素材集合授权已修改。")
        current_binding, _ = _binding(document, arguments, writable=True)
        if current_binding != binding:
            raise FootageError("footage_target_changed", "素材目标已修改。")
        if store._application_capture is not None:
            raise RuntimeError("不允许嵌套应用事务。")
        captured = []
        store._application_capture = captured
        try:
            result = apply(document)
        finally:
            store._application_capture = None
        if len(captured) > 1:
            raise RuntimeError("素材命令必须只有一个 Store 提交。")
        return _write_result(
            commit_application_result(
                store,
                captured[0] if captured else document,
                request,
                result,
                revision=document.revision + 1,
                generation_ids=tuple(result.data.get("generation_ids", ())),
            )
        )


async def execute(service, port, project_id, name, arguments):
    if name == "footage_access":
        return access(port, project_id)
    caller = current_caller.get()
    if (
        caller is None
        or caller.expires_at <= time.time()
        or project_id not in caller.project_ids
        or "project.read" not in caller.capabilities
    ):
        raise AccessDenied("footage_denied", "当前项目素材未授权。")
    if name in _WRITE:
        return await _write(service, port, project_id, name, arguments)
    store = service._store
    document = store.read()
    _revision(document, arguments.get("expected_revision"))
    if name == "get_footage_usage":
        return _usage(document, arguments)
    if name == "inspect_footage" and arguments["view"] in {"plan", "workflow"}:
        if not _scopes(port, project_id):
            raise AccessDenied("footage_denied", "当前项目素材库未授权。")
        if arguments["view"] == "workflow":
            skill = Path(__file__).resolve().parents[1] / "director_proposals" / "skills"
            return {
                "revision": document.revision,
                "skill": (skill / "slatehand-footage-editing" / "SKILL.md").read_text(
                    encoding="utf-8"
                ),
            }
        return {"revision": document.revision, **_planning(document, arguments["scene_id"])}
    scope = _scope(port, project_id, arguments["collection"])
    if name == "search_footage":
        return await asyncio.to_thread(_search, port, scope, store, document, arguments)
    if name == "inspect_footage":
        return await asyncio.to_thread(_inspect, port, document, scope, arguments)
    request = {key: value for key, value in arguments.items() if key != "collection"}
    if request["action"] == "render":
        binding, target = _binding(document, request)
        request = {
            key: value
            for key, value in request.items()
            if key
            not in {"scene_id", "segment_id", "expected_previous_asset_id", "expected_revision"}
        }
        request.update(
            {
                "binding": binding,
                "frames": target["frames"],
                "aspect_ratio": document.aspect_ratio.value,
            }
        )
    return await asyncio.to_thread(port.job, scope, request)
