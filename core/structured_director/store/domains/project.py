"""项目级设置与经验条目。"""

from __future__ import annotations

from dataclasses import replace
from uuid import uuid4

from core.director_commands import CommandReceipt
from core.structured_director.errors import RevisionConflictError
from core.structured_director.models import ProjectExperienceEntry, StructuredDirectorDocument
from core.structured_director.store.pipeline import MutationResult, commit_mutation


class _DomainBase:
    def __init__(self, store) -> None:
        object.__setattr__(self, "_store", store)

    def __getattr__(self, name):
        if name == "_store":
            raise AttributeError(name)
        return getattr(object.__getattribute__(self, "_store"), name)


class ProjectDomain(_DomainBase):
    def add_project_experience_command(
        self, text: str, *, expected_revision: int, command_id: str
    ) -> tuple[StructuredDirectorDocument, CommandReceipt]:
        updated = self.change_project_experience(None, text, expected_revision=expected_revision)
        return updated, CommandReceipt(
            command_id,
            "succeeded",
            expected_revision,
            updated.revision,
            changed_ids=(updated.project_experience[-1].id,),
            decision_summary="已新增一条项目经验。",
        )

    def change_project_experience(
        self,
        entry_id: str | None,
        text: str | None,
        *,
        expected_revision: int,
    ) -> StructuredDirectorDocument:
        # 注记与生产无关，在 Agent 工作中或成片批准后仍可保存。
        def load() -> StructuredDirectorDocument:
            document = self.read()
            # 新条目还没有实体 ID；同一 revision 重放新增时不能追加第二条。
            matches = (
                document.revision == expected_revision
                if entry_id is None
                else self.revision_matches(document, expected_revision)
            )
            if not matches:
                raise RevisionConflictError("项目经验已更新，请重新读取后再保存。")
            return document

        def mutate(document: StructuredDirectorDocument) -> MutationResult:
            entries = document.project_experience
            if entry_id is not None and all(entry.id != entry_id for entry in entries):
                raise ValueError("项目经验条目不存在。")
            if text is None:
                if entry_id is None:
                    raise ValueError("删除项目经验时必须指定条目。")
                updated = tuple(entry for entry in entries if entry.id != entry_id)
            elif entry_id is None:
                updated = (*entries, ProjectExperienceEntry(uuid4().hex, text.strip()))
            else:
                replacement = ProjectExperienceEntry(entry_id, text.strip())
                updated = tuple(replacement if entry.id == entry_id else entry for entry in entries)
            if updated == entries:
                return MutationResult(document, None, write=False)
            return MutationResult(
                replace(document, revision=document.revision + 1, project_experience=updated),
                None,
            )

        updated, _receipt = commit_mutation(self, loader=load, mutator=mutate)
        return updated

    def update_director_plan(
        self,
        director_plan_markdown: str,
        *,
        expected_revision: int,
    ) -> StructuredDirectorDocument:
        plan = director_plan_markdown.strip()
        if not plan:
            raise ValueError("原始导演方案不能为空。")
        if len(plan) > 50_000:
            raise ValueError("原始导演方案不能超过 50000 个字符。")

        def mutate(document: StructuredDirectorDocument) -> MutationResult:
            if document.director_plan_markdown == plan:
                return MutationResult(document, None, write=False)
            return MutationResult(
                replace(
                    document,
                    revision=document.revision + 1,
                    director_plan_markdown=plan,
                ),
                None,
            )

        updated, _receipt = commit_mutation(
            self,
            loader=lambda: self._unlocked_document(expected_revision),
            mutator=mutate,
        )
        return updated
