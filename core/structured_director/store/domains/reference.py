"""store/domains/reference：reference 域 collaborator（P2-D1）。

方法体自 store facade 逐字迁移（行为保持）；未在域上定义的名字经
__getattr__ 回退到 StructuredDirectorStore（read/_editable_document/
persistence 私有助手等）。"""

from __future__ import annotations

from dataclasses import replace
from uuid import uuid4

from core.director_commands import CommandReceipt
from core.director_commands.reference_commands import ReferenceOperationsPatch
from core.director_proposals import ReferenceLibraryProposal
from core.structured_director.models import (
    CharacterCard,
    CharacterLook,
    DirectorRunKind,
    NarratorProfile,
    NarratorVoice,
    ReferenceLibrary,
    StructuredDirectorDocument,
    StructuredDirectorStatus,
)
from core.structured_director.mutations import reference as _reference
from core.structured_director.reference_proposals import can_request_references, reference_gaps
from core.structured_director.run_state import _active_run_is as _active_run_is
from core.structured_director.run_state import _start_director_run as _start_director_run
from core.structured_director.script_mutations import _finish_director_run as _finish_director_run
from core.structured_director.store.pipeline import (
    MutationResult as MutationResult,
)
from core.structured_director.store.pipeline import (
    commit_mutation as commit_mutation,
)


class _DomainBase:
    def __init__(self, store) -> None:
        object.__setattr__(self, "_store", store)

    def __getattr__(self, name):
        if name == "_store":
            raise AttributeError(name)
        return getattr(object.__getattribute__(self, "_store"), name)


class ReferenceDomain(_DomainBase):
    def apply_reference_operations(
        self,
        patch: ReferenceOperationsPatch,
        *,
        expected_revision: int,
        command_id: str,
    ) -> tuple[StructuredDirectorDocument, CommandReceipt, dict[str, object]]:
        """原子应用引用库编辑；返回局部 key 到正式 ID 的映射。"""
        created: dict[str, str] = {}

        def mutate(document: StructuredDirectorDocument) -> MutationResult:
            outcome = _reference.apply_reference_operations(document, patch, command_id)
            created.update(outcome.created_ids)
            return MutationResult(outcome.document, outcome.receipt, write=outcome.write)

        document, receipt = commit_mutation(
            self,
            loader=lambda: self._editable_document(expected_revision),
            mutator=mutate,
        )
        return document, receipt, {"created_ids": dict(created)}

    def begin_reference_proposal(
        self, *, raw_user_request: str = "生成引用库 proposal"
    ) -> tuple[StructuredDirectorDocument, bool]:
        aux_cell: dict[str, bool] = {}

        def mutate(document: StructuredDirectorDocument) -> MutationResult:
            active = document.active_director_run
            if active is not None:
                if active.kind is not DirectorRunKind.REFERENCE_PROPOSAL:
                    raise ValueError("另一个 Director Agent 任务正在执行。")
                aux_cell["already_active"] = True
                return MutationResult(document, None, write=False)
            if not can_request_references(document):
                raise ValueError("引用库 proposal 已经完成。")
            started = _start_director_run(
                document,
                DirectorRunKind.REFERENCE_PROPOSAL,
                goal="生成项目引用库 proposal",
                raw_user_request=raw_user_request,
            )
            updated = replace(
                document,
                revision=document.revision + 1,
                director_runs=started.runs,
                director_directives=started.directives,
            )
            aux_cell["already_active"] = False
            return MutationResult(updated, None)

        updated, _receipt = commit_mutation(self, loader=self.read, mutator=mutate)
        return updated, aux_cell["already_active"]

    def apply_reference_proposal(
        self, proposal: ReferenceLibraryProposal
    ) -> StructuredDirectorDocument:
        def mutate(document: StructuredDirectorDocument) -> MutationResult:
            if not can_request_references(document) or not _active_run_is(
                document, DirectorRunKind.REFERENCE_PROPOSAL
            ):
                raise ValueError("当前没有等待保存的引用库 proposal。")
            library = _materialize_reference_proposal(document, proposal)
            updated = replace(
                document,
                revision=document.revision + 1,
                status=(
                    document.status
                    if document.workspace_layers.narration_unlocked
                    else StructuredDirectorStatus.REVIEWING
                ),
                reference_library=library,
                director_runs=_finish_director_run(document, DirectorRunKind.REFERENCE_PROPOSAL),
            )
            return MutationResult(updated, None)

        updated, _receipt = commit_mutation(self, loader=self.read, mutator=mutate)
        return updated


def _materialize_reference_proposal(document, proposal):
    existing = document.reference_library
    pending, needs_narrator = reference_gaps(document)
    script = document.director_script
    pending_by_id = {card.id: card for card in pending}
    if script is None:
        raise ValueError("请先确认结构化脚本。")
    supplied = [item.character_id for item in proposal.characters]
    if len(supplied) != len(pending) or set(supplied) != pending_by_id.keys():
        raise ValueError("引用库 proposal 必须且只能按 ID 补全当前脚本使用的待设计角色。")
    if needs_narrator != (proposal.narrator is not None):
        raise ValueError("只在当前脚本有旁白且缺独立旁白身份时提交 narrator。")
    visible = {
        i for scene in script.scenes for shot in scene.shots for i in shot.visible_character_ids
    }
    speaking = {
        line.character_id
        for scene in script.scenes
        for segment in scene.segments
        for line in segment.dialogue_lines
        if line.character_id is not None
    }
    cards = []
    for item in proposal.characters:
        identity = pending_by_id[item.character_id]
        if item.visual_description is None and not item.voice_description.strip():
            raise ValueError("引用库 proposal 须补全角色的外形或音色描述。")
        if item.name.strip() != identity.name:
            raise ValueError("引用卡名称必须与脚本角色一致。")
        if item.character_id in visible and (item.visual_description is None or not item.looks):
            raise ValueError("脚本出镜角色须有外形和至少一套造型。")
        if item.character_id in speaking and not item.voice_description.strip():
            raise ValueError("脚本中有对白的角色须有音色描述。")
        cards.append(
            CharacterCard(
                id=identity.id,
                name=item.name.strip(),
                visual_description=None
                if item.visual_description is None
                else item.visual_description.strip(),
                voice_description=item.voice_description.strip(),
                looks=tuple(
                    CharacterLook(
                        uuid4().hex, look.name.strip(), look.appearance.strip(), look.usage.strip()
                    )
                    for look in item.looks
                ),
            )
        )
    narrator = proposal.narrator
    if narrator is not None:
        profile = NarratorProfile(
            id=uuid4().hex,
            name=narrator.name.strip(),
            zh=None
            if narrator.zh_voice_description is None
            else NarratorVoice(narrator.zh_voice_description.strip()),
            en=None
            if narrator.en_voice_description is None
            else NarratorVoice(narrator.en_voice_description.strip()),
        )
    else:
        profile = existing.narrator
    updated_by_id = {card.id: card for card in cards}
    return ReferenceLibrary(
        tuple(updated_by_id.get(card.id, card) for card in existing.characters), profile
    )
