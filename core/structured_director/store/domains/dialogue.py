"""store dialogue 域：对白 WAV 选择与真实时序写入。"""

from __future__ import annotations

from core.director_commands import (
    CommandReceipt,
    DialogueCandidateSelection,
    DialogueTimingUpdate,
)
from core.media_tools.dialogue_mix import mix_dialogue
from core.model_providers.recipe import RecipeParams
from core.structured_director.errors import RevisionConflictError
from core.structured_director.models import StructuredDirectorDocument
from core.structured_director.mutations import dialogue as _dialogue
from core.structured_director.repair_mutations import _repair_invalidated_items
from core.structured_director.store.pipeline import MutationResult, commit_mutation


class _DomainBase:
    def __init__(self, store) -> None:
        object.__setattr__(self, "_store", store)

    def __getattr__(self, name):
        if name == "_store":
            raise AttributeError(name)
        return getattr(object.__getattribute__(self, "_store"), name)


class DialogueDomain(_DomainBase):
    def update_dialogue_recipe_params(
        self,
        *,
        dialogue_line_id: str,
        recipe_params: RecipeParams,
        expected_revision: int,
    ) -> StructuredDirectorDocument:
        return self._commit(
            expected_revision,
            lambda document: _dialogue.update_dialogue_recipe_params(
                document,
                dialogue_line_id=dialogue_line_id,
                recipe_params=recipe_params,
            ),
        )

    def _apply_selection(self, document, selection, *, reset=False):
        if selection.mix_starts is None:
            return _dialogue.select_dialogue_audio(
                document,
                dialogue_line_id=selection.dialogue_line_id,
                generation_id=selection.generation_id,
                asset_id=selection.asset_id,
                reset_timing_on_reselect=reset,
            )
        if selection.asset_id is not None or selection.generation_id is not None:
            raise ValueError("合成齐声不能同时选择其他音频。")
        segment, item, tracks = _dialogue.prepare_mix(
            document, selection.dialogue_line_id, dict(selection.mix_starts)
        )
        if item.mix_current and tracks == item.tracks:
            return document
        assets = {a.id: a for a in document.assets}
        content = mix_dialogue(
            [
                (self.read_asset_content(assets[t.selected_audio_asset_id]), t.offset_seconds)
                for t in tracks
            ]
        )
        line = next(line for line in segment.dialogue_lines if line.id == item.dialogue_line_id)
        document, output = self._ingest_asset(
            document,
            "audio/wav",
            content,
            directory="audio/dialogue",
            label="齐声-" + line.text[:30],
        )
        return _dialogue.adopt_mix(document, segment, item, tracks, output)

    def select_dialogue_audio(
        self,
        *,
        dialogue_line_id: str,
        expected_revision: int,
        generation_id: str | None = None,
        asset_id: str | None = None,
        mix_starts: tuple[tuple[str, float], ...] | None = None,
    ) -> StructuredDirectorDocument:
        return self._commit(
            expected_revision,
            lambda document: self._apply_selection(
                document,
                DialogueCandidateSelection(dialogue_line_id, generation_id, asset_id, mix_starts),
                reset=generation_id is not None,
            ),
        )

    def clear_dialogue_audio_selection(
        self, *, dialogue_line_id: str, expected_revision: int
    ) -> StructuredDirectorDocument:
        return self._commit(
            expected_revision,
            lambda document: _dialogue.clear_dialogue_audio_selection(
                document, dialogue_line_id=dialogue_line_id
            ),
        )

    def set_dialogue_timing(
        self,
        *,
        segment_id: str,
        starts: dict[str, float],
        duration_seconds: float,
        expected_revision: int,
    ) -> StructuredDirectorDocument:
        return self._commit(
            expected_revision,
            lambda document: _dialogue.set_dialogue_timing(
                document,
                segment_id=segment_id,
                starts=starts,
                duration_seconds=duration_seconds,
            ),
        )

    def auto_calibrate_dialogue_timings(
        self, *, expected_revision: int
    ) -> StructuredDirectorDocument:
        return self._commit(
            expected_revision,
            _dialogue.auto_calibrate_dialogue_timings,
        )

    def set_dialogue_timing_command(
        self,
        update: DialogueTimingUpdate,
        *,
        expected_revision: int,
        command_id: str,
    ) -> tuple[StructuredDirectorDocument, CommandReceipt]:
        def mutate(document):
            containing = (
                next(
                    (
                        scene.id
                        for scene in document.director_script.scenes
                        for segment in scene.segments
                        if segment.id == update.segment_id
                    ),
                    None,
                )
                if document.director_script is not None
                else None
            )
            if containing is None or containing not in update.scope_scene_ids:
                raise ValueError("dialogue.set_timing 超出已授权 Scene scope。")
            updated = _dialogue.set_dialogue_timing(
                document,
                segment_id=update.segment_id,
                starts=dict(update.starts),
                duration_seconds=update.duration_seconds,
            )
            return MutationResult(
                updated,
                CommandReceipt(
                    command_id,
                    "succeeded",
                    document.revision,
                    updated.revision,
                    changed_ids=(update.segment_id, *(line_id for line_id, _ in update.starts)),
                    invalidated=_repair_invalidated_items(document, updated),
                    preserved=("asset_history", "generation_history"),
                    decision_summary="已按真实 WAV 时长保存对白起点并校准 Segment 时长。",
                    next_allowed_actions=("video.generate",),
                ),
            )

        return commit_mutation(
            self,
            loader=lambda: self._editable_document(expected_revision),
            mutator=mutate,
        )

    def select_dialogue_candidate(
        self,
        selection: DialogueCandidateSelection,
        *,
        expected_revision: int,
        command_id: str,
    ) -> tuple[StructuredDirectorDocument, CommandReceipt]:
        """Agent 与人类按同一规则选择对白 WAV。"""

        def mutate(document):
            updated = self._apply_selection(document, selection)
            track_only = any(
                t.target_id == selection.dialogue_line_id
                for item in updated.dialogue_plan.items
                for t in item.tracks
            )
            if updated is document:
                return MutationResult(
                    document,
                    CommandReceipt(
                        command_id,
                        "noop",
                        document.revision,
                        document.revision,
                        preserved=("dialogue_selection", "dialogue_timing"),
                        decision_summary="该 WAV 已经是当前选择。",
                    ),
                    write=False,
                )
            return MutationResult(
                updated,
                CommandReceipt(
                    command_id,
                    "succeeded",
                    document.revision,
                    updated.revision,
                    changed_ids=(selection.dialogue_line_id,),
                    invalidated=_repair_invalidated_items(document, updated),
                    preserved=("asset_history", "generation_history"),
                    decision_summary=(
                        "已选定声部，合成并采用后更新正式对白。"
                        if track_only
                        else "已采用对白 WAV，换音后需按真实时长重新校准。"
                    ),
                    next_allowed_actions=(
                        "dialogue.select_candidate" if track_only else "dialogue.set_timing",
                    ),
                ),
            )

        return commit_mutation(
            self,
            loader=lambda: self._editable_document(expected_revision),
            mutator=mutate,
        )

    def _commit(self, expected_revision, mutate):
        def load():
            document = self.read()
            if not self.revision_matches(document, expected_revision):
                raise RevisionConflictError("项目已更新，请刷新后重试对白操作。")
            return document

        def apply(document):
            candidate = mutate(document)
            return MutationResult(candidate, None, write=candidate is not document)

        updated, _receipt = commit_mutation(
            self,
            loader=load,
            mutator=apply,
        )
        return updated
