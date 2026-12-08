"""首次引用库的无 runtime 业务入口；ID 与审核状态仍由原 Store 管理。"""

from dataclasses import asdict

from core.director_proposals.reference_library_codec import (
    REFERENCE_LIBRARY_OUTPUT_SCHEMA,
)
from core.director_proposals.reference_library_codec import (
    parse_reference_library_proposal as parse_proposal,
)
from core.director_proposals.schema_gen import ProposalError, narration_language_schema

from .errors import RevisionConflictError
from .models import DirectorRunKind, StructuredDirectorStatus


def begin(store, *, expected_revision, raw_user_instruction, recovery=False):
    document = store.read()
    if document.revision != expected_revision:
        raise RevisionConflictError("项目已变化，请重新读取引用库请求。")
    if not can_request_references(document):
        raise ValueError("当前没有待补充的脚本引用。")
    if not recovery and document.active_director_run is not None:
        raise ValueError("已有任务正在执行，请恢复原请求。")
    return store.begin_reference_proposal(raw_user_request=raw_user_instruction)


def submit(store, proposal, *, request_id, expected_revision):
    document = store.read()
    if document.revision != expected_revision:
        raise RevisionConflictError("项目已变化，请重新读取引用库请求。")
    run = document.active_director_run
    if run is None or run.id != request_id or run.kind is not DirectorRunKind.REFERENCE_PROPOSAL:
        raise ValueError("引用库 proposal 请求不存在或已经结束。")
    if run.last_project_revision != expected_revision:
        raise RevisionConflictError("proposal 工作集已变化，请结束原请求并重新申请。")
    return store.apply_reference_proposal(proposal)


def workset(document, raw):
    return {
        "request_id": document.active_director_run.id,
        "scope": {"project_id": document.project_id, "operation": "initial_reference_library"},
        "source_revision": document.revision,
        "core_facts": reference_facts(document),
        "raw_user_instruction": raw,
        "output_schema": narration_language_schema(
            REFERENCE_LIBRARY_OUTPUT_SCHEMA, document.narration_languages
        ),
        "constraints": [
            "按当前脚本的角色 ID 提交待设计的引用卡。仅为有旁白 Cue 且缺身份的项目补 narrator。",
            "保留已有引用卡和素材，不选择候选、不调用 Provider。",
        ],
    }


def reference_gaps(document):
    script = document.director_script
    if script is None:
        return (), False
    pending = tuple(
        card for card in document.reference_library.characters if card.reference_pending
    )
    if pending:
        used = {
            character_id for scene in script.scenes for character_id in _scene_character_ids(scene)
        }
        pending = tuple(card for card in pending if card.id in used)
    needs_narrator = document.reference_library.narrator is None and any(
        scene.narration_cues for scene in script.scenes
    )
    return pending, needs_narrator


def can_request_references(document):
    if document.status is StructuredDirectorStatus.AWAITING_PROPOSAL:
        return True
    pending, needs_narrator = reference_gaps(document)
    return (
        document.status is not StructuredDirectorStatus.APPROVED
        and (
            document.status is StructuredDirectorStatus.REVIEWING
            or document.workspace_layers.narration_unlocked
        )
        and bool(pending or needs_narrator)
    )


def reference_facts(document):
    pending, needs_narrator = reference_gaps(document)
    script = document.director_script
    base = {
        "director_plan_markdown": document.director_plan_markdown,
        "narration_languages": [item.value for item in document.narration_languages],
    }
    pending_ids = {card.id for card in pending}
    return {
        **base,
        "script_scenes": [
            asdict(scene)
            for scene in (() if script is None else script.scenes)
            if (needs_narrator and scene.narration_cues)
            or pending_ids.intersection(_scene_character_ids(scene))
        ],
        "characters": [
            {"id": card.id, "name": card.name} for card in document.reference_library.characters
        ],
        "pending_character_ids": [card.id for card in pending],
        "needs_narrator": needs_narrator,
    }


def _scene_character_ids(scene):
    return {i for shot in scene.shots for i in shot.visible_character_ids} | {
        line.character_id
        for segment in scene.segments
        for line in segment.dialogue_lines
        if line.character_id is not None
    }


__all__ = ["ProposalError", "parse_proposal"]
