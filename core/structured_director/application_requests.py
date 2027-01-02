"""在现有 Store 提交点附加原子回执；不另建持久层或领域 validator。"""

from __future__ import annotations

from dataclasses import asdict, replace

from core.application.caller import PROPOSAL_KINDS, authorize_command, request_identity
from core.application.requests import ApplicationRequest, canonical, current_request
from core.audio_effects import AudioTrimRequest
from core.director_commands import DirectorCommandRegistry
from core.director_commands.models import (
    CommandExecution,
    CommandReceipt,
    InvalidArgumentsError,
    RepairOperation,
    RepairReceipt,
)
from core.director_commands.video_commands import parse_seam_target

from .change_journal import RebaseScope, argument_ids, rebase_scope
from .errors import RevisionConflictError
from .models import NarrationLanguage
from .proposal_request_guard import owned_request
from .reads.batch_observation import current_batch_execution
from .reads.common import _asset_summary, _id
from .reads.entity_locator import describe_entities
from .reads.proposal_scope import proposal_request_record, require_scene_edit_allowed
from .reads.workflow_state import require_workflow_action
from .seam_repair import require_boundary

_TRACKED_SUBMISSION_BATCHES = {
    "keyframe.generate_batch",
    "keyframe.continue_batch",
    "location.generate_set",
}
_MULTI_SUBMISSION_OPERATIONS = _TRACKED_SUBMISSION_BATCHES | {"video.generate_batch"}


def prune_generation_references(records, deleted_generation_ids):
    """Remove hard-deleted Generation links while preserving request identity.

    The command receipt remains an audit record, but its current result payload
    must not advertise Generation IDs that were explicitly purged later.
    """

    deleted = set(deleted_generation_ids)
    if not deleted:
        return tuple(records)
    updated = []
    for record in records:
        generation_ids = tuple(item for item in record.generation_ids if item not in deleted)
        if generation_ids == record.generation_ids:
            updated.append(record)
            continue
        receipt_json = record.receipt_json
        if receipt_json is not None:
            import json

            receipt = json.loads(receipt_json)
            data = receipt.get("data") if isinstance(receipt, dict) else None
            if isinstance(data, dict) and isinstance(data.get("generation_ids"), list):
                if record.operation == "video.generate_batch" and "accepted" in data:
                    data["accepted"] = [
                        item for item in data["accepted"] if item["generation_id"] not in deleted
                    ]
                receipt = {
                    **receipt,
                    "data": {
                        **data,
                        "generation_ids": [
                            item for item in data["generation_ids"] if item not in deleted
                        ],
                    },
                }
                receipt_json = canonical(receipt)
        updated.append(replace(record, generation_ids=generation_ids, receipt_json=receipt_json))
    return tuple(updated)


def request_for(caller, command, project_id):
    namespace, digest = request_identity(
        caller,
        project_id,
        command.idempotency_key,
        command.name,
        command.arguments,
        command.expected_revision,
    )
    return ApplicationRequest(
        namespace,
        caller.id,
        project_id,
        command.idempotency_key,
        digest,
        command.name,
        command.expected_revision,
        canonical(
            {
                "caller_id": caller.id,
                "role": caller.role,
                "project_ids": sorted(caller.project_ids),
                "capabilities": sorted(caller.capabilities),
                "grants": [asdict(g) for g in caller.grants],
            }
        ),
    )


def existing_request(document, request):
    previous = next(
        (item for item in document.application_requests if item.request_id == request.request_id),
        None,
    )
    if previous is not None and previous.request_digest != request.request_digest:
        raise RevisionConflictError("幂等键已用于不同请求，请使用新的键。")
    return previous


def execution_from(document, record, *, replay):
    import json

    if record.receipt_json is None:
        receipt = CommandReceipt(
            record.request_id[:32],
            "noop",
            record.expected_revision,
            document.revision,
            warnings=("提交结果待恢复；禁止自动重复提交。",),
        )
        return CommandExecution(
            document,
            receipt,
            data={"phase": record.phase, "generation_ids": list(record.generation_ids)},
            application_request_id=record.request_id,
            replay=replay,
        )
    value = json.loads(record.receipt_json)
    receipt = value["receipt"]
    for key in (
        "changed_ids",
        "invalidated",
        "preserved",
        "assumptions",
        "next_allowed_actions",
        "warnings",
    ):
        receipt[key] = tuple(receipt[key])
    repair = value["repair_receipt"]
    if repair is not None:
        repair = RepairReceipt(
            repair["gap_id"],
            repair["missing_command"],
            tuple(RepairOperation(**item) for item in repair["normalized_operations"]),
            tuple(RepairOperation(**item) for item in repair["reverse_operations"]),
        )
    return CommandExecution(
        document, CommandReceipt(**receipt), value["data"], repair, record.request_id, replay
    )


def _rebase_scope(store, caller, command, document):
    """请求 revision 落后时判定能否按当前文档执行；不能则抛出带冲突明细的 revision_conflict。

    只有人类与持项目执行委托的调用方可以 rebase；
    精确 grant 绑定的是原 revision 下的命令，保持严格 CAS。
    """
    if document.revision == command.expected_revision:
        return None
    targets = argument_ids(command.arguments)
    if command.name in {"video.generate_seam_repair", "video.select_seam_repair"}:
        boundary = require_boundary(
            document, command.arguments.get("right_segment_id"), command.arguments.get("scene_id")
        )
        targets |= {boundary.source.left_segment_id, *boundary.asset_ids}
    scope = RebaseScope(
        command.expected_revision,
        command.expected_revision,
        targets,
    )
    if caller.role != "human" and "project.execute" not in caller.capabilities:
        scope.reason = "exact_grant"
        raise rebase_conflict(document, command.expected_revision, scope)
    if not store.accept_rebase(scope, document):
        raise rebase_conflict(document, command.expected_revision, scope)
    return scope


def rebase_conflict(document, expected_revision, scope):
    """把 rebase 判定失败翻译成带原因与冲突定位的 revision_conflict。"""
    messages = {
        "entities_changed": (
            "项目在你读取之后修改了本次请求涉及的对象，请重新读取这些对象后再决定。"
        ),
        "journal_unavailable": "项目已被更新且无法判断变化范围，请重新读取。",
        "exact_grant": "项目已被更新，精确授权的请求必须在原 revision 上执行，请重新读取。",
    }
    return RevisionConflictError(
        messages[scope.reason],
        expected_revision=expected_revision,
        current_revision=document.revision,
        conflict_reason=scope.reason,
        conflicts=describe_entities(document, scope.conflicts),
    )


def execute_atomic_request(store, command, caller):
    document = store.read()
    request = request_for(caller, command, document.project_id)
    previous = existing_request(document, request)
    if previous is not None:
        return execution_from(document, previous, replay=True)
    scope = _rebase_scope(store, caller, command, document)
    effective = command if scope is None else replace(command, expected_revision=document.revision)
    if store._application_capture is not None:
        raise RuntimeError("不允许嵌套应用事务。")
    require_scene_edit_allowed(document, command)
    if command.name in {"run.cancel", "run.resume"}:
        run_id = command.arguments.get("run_id")
        run = next((item for item in document.director_runs if item.id == run_id), None)
        if run is not None:
            record, _ = proposal_request_record(document, run)
            if record is not None:
                owned_request(document, run.id, record.operation.removesuffix(".request_proposal"))
    require_workflow_action(document, command.name)
    captured = []
    store._application_capture = captured
    try:
        result = DirectorCommandRegistry(store).execute(effective)
    finally:
        store._application_capture = None
    if len(captured) > 1:
        raise RuntimeError("同步命令必须只有一个 Store 提交。")
    changed = captured[0] if captured else document
    if scope is not None and store.concurrent_write_conflicts(scope, document, changed):
        # 本次写入实际改动（含级联失效）与期间他人的改动相交：不落盘。
        raise rebase_conflict(document, command.expected_revision, scope)
    return commit_application_result(
        store,
        changed,
        request,
        result,
        revision=document.revision + 1,
        rebased_from_revision=None if scope is None else command.expected_revision,
    )


def commit_application_result(
    store,
    changed,
    request,
    result,
    *,
    revision,
    rebased_from_revision=None,
    generation_ids=(),
):
    """Commit a prepared document and its permanent command receipt together."""
    receipt = replace(
        result.receipt,
        new_revision=revision,
        rebased_from_revision=rebased_from_revision,
    )
    record = replace(
        request,
        phase="committed",
        result_revision=revision,
        generation_ids=generation_ids,
        receipt_json=canonical(
            {
                "receipt": asdict(receipt),
                "data": result.data,
                "repair_receipt": None
                if result.repair_receipt is None
                else asdict(result.repair_receipt),
            }
        ),
    )
    changed = replace(
        changed, revision=revision, application_requests=(*changed.application_requests, record)
    )
    store._atomic_write(changed)
    return execution_from(changed, record, replay=False)


def attach_submission_request(store, document):
    import json

    request = current_request.get()
    if request is None or request.project_id != document.project_id:
        return document
    previous_doc = store.read()
    previous = existing_request(previous_doc, request)
    batch = request.operation in _MULTI_SUBMISSION_OPERATIONS
    if previous is not None and previous.phase == "committed" and not batch:
        return document
    old_ids = {item.id for item in previous_doc.generations}
    ids = tuple(
        dict.fromkeys(
            (
                *(previous.generation_ids if previous else ()),
                *(item.id for item in document.generations if item.id not in old_ids),
            )
        )
    )
    generations = [item for item in document.generations if item.id in ids]
    phase = "pending"
    if generations and all(item.external_id is not None for item in generations):
        phase = "committed"
    elif any(item.phase.value in {"submission_uncertain", "failed"} for item in generations):
        phase = "uncertain"
    record = replace(
        request, generation_ids=ids, phase="pending" if phase == "committed" else phase
    )
    if phase == "committed":
        scope = rebase_scope.get()
        receipt = CommandReceipt(
            request.request_id[:32],
            "succeeded",
            request.expected_revision,
            document.revision,
            changed_ids=ids,
            rebased_from_revision=None if scope is None else scope.expected_revision,
        )
        data = {"phase": phase, "generation_ids": list(ids)}
        if request.operation == "asset.trim_audio":
            # 本地截取一次提交即完成，直接返回资产，不要求 Agent 轮询隐藏的 Generation。
            output_id = generations[0].output_asset_id
            output = next(asset for asset in document.assets if asset.id == output_id)
            data["output_asset"] = _asset_summary(output)
            data["reused"] = any(asset.id == output_id for asset in previous_doc.assets)
        record = replace(
            record,
            phase="committed",
            result_revision=document.revision,
            receipt_json=canonical(
                {
                    "receipt": asdict(receipt),
                    "data": data,
                    "repair_receipt": None,
                }
            ),
        )
    if request.operation in _TRACKED_SUBMISSION_BATCHES:
        batch_context = current_batch_execution.get()
        previous_data = (
            json.loads(previous.receipt_json)["data"] if previous and previous.receipt_json else {}
        )
        batch_data = (
            batch_context.data()
            if batch_context is not None
            else {
                key: previous_data.get(key)
                for key in (
                    "batch_id",
                    "execution_run_id",
                    "batch_run_id",
                    "root_execution_run_id",
                    "previous_execution_run_id",
                    "target_ids",
                    "source_revision",
                )
            }
        )
        record = replace(
            record,
            phase="uncertain" if phase == "uncertain" else "pending",
            result_revision=document.revision,
            receipt_json=canonical(
                {
                    "receipt": asdict(
                        CommandReceipt(
                            request.request_id[:32],
                            "noop",
                            request.expected_revision,
                            document.revision,
                        )
                    ),
                    "data": {
                        **batch_data,
                        "generation_ids": list(ids),
                        "phase": "pending",
                    },
                    "repair_receipt": None,
                }
            ),
        )
    records = tuple(
        item for item in document.application_requests if item.request_id != record.request_id
    )
    return replace(document, application_requests=(*records, record))


def _look_sheet_arguments(arguments):
    """造型设定图：造型 ID、显式身份参考与可选完整提示词（省略或 null 时由 Core 编译）。"""
    if (
        not {"look_id", "identity_asset_ids"}
        <= set(arguments)
        <= {
            "look_id",
            "identity_asset_ids",
            "prompt_text",
        }
    ):
        raise InvalidArgumentsError(
            "造型设定图只接受 look_id、identity_asset_ids 与可选 prompt_text。"
        )
    assets = arguments["identity_asset_ids"]
    prompt_text = arguments.get("prompt_text")
    if (
        not isinstance(arguments["look_id"], str)
        or not isinstance(assets, list)
        or not all(isinstance(item, str) for item in assets)
        or (
            prompt_text is not None
            and (not isinstance(prompt_text, str) or not prompt_text.strip())
        )
    ):
        raise InvalidArgumentsError("造型设定图生成参数不合法。")
    return {
        "look_id": arguments["look_id"],
        "identity_asset_ids": tuple(assets),
        "prompt_text": prompt_text,
    }


_DEFAULT_VOICE_SEED = 42


def _voice_design_arguments(arguments):
    """音色设计：角色卡（language 为 null）或旁白某语言（target_id 为旁白身份）的试听候选。"""
    required = {"target_id", "language", "voice_description", "sample_text"}
    if not required <= set(arguments) <= {*required, "seed"}:
        raise InvalidArgumentsError(
            "音色设计只接受 target_id、language、voice_description、sample_text 与可选 seed。"
        )
    language = arguments["language"]
    seed = arguments.get("seed", _DEFAULT_VOICE_SEED)
    if (
        not isinstance(arguments["target_id"], str)
        or language not in {None, "zh", "en"}
        or not all(
            isinstance(arguments[name], str) and arguments[name].strip()
            for name in ("voice_description", "sample_text")
        )
        or isinstance(seed, bool)
        or not isinstance(seed, int)
    ):
        raise InvalidArgumentsError("音色设计参数不合法。")
    return {
        "card_id": arguments["target_id"],
        "voice_description": arguments["voice_description"],
        "sample_text": arguments["sample_text"],
        "seed": seed,
        "narrator_language": None if language is None else NarrationLanguage(language),
    }


def _audio_trim_arguments(arguments):
    required = {"asset_id", "start_seconds", "end_seconds"}
    if not required <= set(arguments) <= required | {"name"}:
        raise InvalidArgumentsError("截取只接受 asset_id、start_seconds、end_seconds 和可选 name。")
    try:
        request = AudioTrimRequest(arguments["start_seconds"], arguments["end_seconds"])
    except (ValueError, OverflowError) as exc:
        raise InvalidArgumentsError("截取时间必须是有限秒数，满足 0 ≤ 起点 < 终点。") from exc
    return {
        "source_asset_id": _id(arguments["asset_id"], "asset_id"),
        "request": request,
        "name": arguments.get("name"),
    }


def _frame_extraction_arguments(arguments):
    """首帧抽帧只接受 Keyframe ID 与可选帧号；来源视频由 Core 按脚本顺序解析。"""
    if not set(arguments) <= {"keyframe_id", "frame_index"} or "keyframe_id" not in arguments:
        raise InvalidArgumentsError("抽帧命令只接受 keyframe_id 与可选 frame_index。")
    frame_index = arguments.get("frame_index")
    if not isinstance(arguments["keyframe_id"], str) or (
        frame_index is not None
        and (isinstance(frame_index, bool) or not isinstance(frame_index, int) or frame_index < 0)
    ):
        raise InvalidArgumentsError("抽帧参数不合法：frame_index 必须是非负整数或省略。")
    return {
        "keyframe_id": arguments["keyframe_id"],
        "frame_index": frame_index,
        "expected_source_video_asset_id": None,
    }


async def execute_application_command(service, caller, command):
    project_id = service._store.read().project_id
    authorize_command(caller, project_id, asdict(command))
    if command.name == "generation.wait":
        # wait 是当前 Provider 观察，不是应被幂等键冻结的写回执，也不校验 revision：
        # Generation 回调本身会推进 revision。真实 phase/Asset 变化仍由
        # GenerationObserver 经同一 Store 原子持久化。
        async with service._application_lock:
            require_workflow_action(service._store.read(), command.name)
            return await service.execute_generation_command(command)
    if command.name in {
        f"{kind}.{action}_proposal"
        for kind in PROPOSAL_KINDS
        for action in ("submit", "reject", "cancel")
    }:
        owned_request(
            service._store.read(), command.arguments.get("request_id"), command.name.split(".")[0]
        )
    generation_methods = {
        "asset.trim_audio": (service.trim_audio, {"asset_id", "start_seconds", "end_seconds"}),
        "keyframe.generate": (service.generate_keyframe, {"keyframe_id"}),
        "keyframe.extract_frame": (
            service._media.extract_keyframe_video_frame,
            {"keyframe_id", "frame_index"},
        ),
        "video.generate_reference_image": (
            service._media.generate_video_reference_image,
            {"image_id"},
        ),
        "video.generate": (service._media.generate_segment_video, {"segment_id"}),
        "video.generate_seam_repair": (
            service.generate_seam_repair,
            {"scene_id", "right_segment_id"},
        ),
        "location.generate_image": (service.generate_location_image, {"image_id"}),
        "location.capture_panorama": (service.generate_location_capture, {"image_id"}),
        "video.upscale": (service._media.upscale_segment_video, {"segment_id"}),
        "narration.generate": (service.generate_narration, {"cue_id", "language"}),
        "dialogue.generate": (service.generate_dialogue, {"dialogue_line_id"}),
        "reference.generate_look_sheet": (
            service.generate_look_sheet,
            {"look_id", "identity_asset_ids"},
        ),
        "reference.design_voice": (
            service._media.design_voice,
            {"target_id", "language", "voice_description", "sample_text"},
        ),
    }
    if (
        command.name not in generation_methods
        and not command.name.startswith("generation.")
        and command.name
        not in _MULTI_SUBMISSION_OPERATIONS
        | {
            "animatic.generate_scene",
            "final.assemble_scene",
            "final.assemble",
        }
    ):
        async with service._lock:
            return execute_atomic_request(service._store, command, caller)
    async with service._application_lock:
        document = service._store.read()
        request = request_for(caller, command, project_id)
        previous = existing_request(document, request)
        if previous is not None:
            if previous.phase == "pending":
                # 被中断的请求只恢复观察，不重复提交。提交窗口事实由 Generation 保留。
                previous = replace(previous, phase="uncertain")
                document = replace(
                    document,
                    revision=document.revision + 1,
                    application_requests=tuple(
                        previous if r.request_id == previous.request_id else r
                        for r in document.application_requests
                    ),
                )
                service._store._atomic_write(document)
            return execution_from(document, previous, replay=True)
        scope = _rebase_scope(service._store, caller, command, document)
        effective = (
            command if scope is None else replace(command, expected_revision=document.revision)
        )
        require_workflow_action(document, command.name)
        context = current_request.set(request)
        # 生成类方法在自己的写锁内再做一次判定（revision_matches），覆盖判定到加锁之间的写入。
        scope_token = rebase_scope.set(scope)
        try:
            if command.name in generation_methods:
                method, fields = generation_methods[command.name]
                if command.name == "asset.trim_audio":
                    arguments = _audio_trim_arguments(command.arguments)
                elif command.name == "keyframe.extract_frame":
                    arguments = _frame_extraction_arguments(command.arguments)
                elif command.name == "reference.generate_look_sheet":
                    arguments = _look_sheet_arguments(command.arguments)
                elif command.name == "reference.design_voice":
                    arguments = _voice_design_arguments(command.arguments)
                elif command.name == "video.generate_seam_repair":
                    try:
                        arguments = parse_seam_target(command.arguments)
                    except ValueError as exc:
                        raise InvalidArgumentsError(str(exc)) from exc
                elif set(command.arguments) != fields or any(
                    not isinstance(v, str) for v in command.arguments.values()
                ):
                    raise InvalidArgumentsError("生成命令只接受明确目标 ID。")
                else:
                    arguments = command.arguments
                await method(**arguments, expected_revision=effective.expected_revision)
                result = None
            else:
                result = await service._execute_internal_director_command(effective)
        except Exception as exc:
            if scope is not None and scope.reason is not None:
                raise rebase_conflict(
                    service._store.read(), command.expected_revision, scope
                ) from exc
            raise
        finally:
            rebase_scope.reset(scope_token)
            current_request.reset(context)
        document = service._store.read()
        record = existing_request(document, request)
        if (
            record is None
            or (record.phase == "pending" and not record.generation_ids)
            or command.name in _MULTI_SUBMISSION_OPERATIONS
        ):
            # 无新 Generation 的 cancel/dismiss 用例保存稳定返回；wait 已走动态观察分支。
            revision = document.revision + 1
            receipt = (
                replace(result.receipt, new_revision=revision)
                if result is not None
                else CommandReceipt(
                    request.request_id[:32], "noop", command.expected_revision, revision
                )
            )
            if scope is not None:
                receipt = replace(receipt, rebased_from_revision=command.expected_revision)
            record = replace(
                request,
                generation_ids=() if record is None else record.generation_ids,
                phase="uncertain" if record and record.phase == "uncertain" else "committed",
                result_revision=revision,
                receipt_json=canonical(
                    {
                        "receipt": asdict(receipt),
                        "data": None if result is None else result.data,
                        "repair_receipt": None,
                    }
                ),
            )
            document = replace(
                document,
                revision=revision,
                application_requests=(
                    *(
                        r
                        for r in document.application_requests
                        if r.request_id != record.request_id
                    ),
                    record,
                ),
            )
            service._store._atomic_write(document)
        return execution_from(document, record, replay=False)
