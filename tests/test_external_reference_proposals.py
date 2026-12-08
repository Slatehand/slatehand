"""无内置 runtime 的正式引用库入口、审核衔接、原子回放与恢复。"""

import asyncio
import copy
import json
from dataclasses import replace

import pytest
from test_application_requests import human
from test_external_script_proposals import agent, confirm_references, http, mixed_proposal
from test_external_script_proposals import command as script_command

from core.director_commands import DirectorCommand
from core.project_workspaces import ProjectWorkspaceStore
from core.structured_director import (
    StructuredDirectorService,
    StructuredDirectorStore,
)
from server.api import SlatehandApi

PROPOSAL = {
    "characters": [
        {
            "name": "小满",
            "visual_description": "蓝色外套，短发。",
            "voice_description": "自然",
            "looks": [{"name": "日常", "appearance": "蓝色外套", "usage": "全片"}],
        }
    ],
    "narrator": {
        "name": "旁白",
        "zh_voice_description": "低沉平静",
        "en_voice_description": "Low, calm narrator.",
    },
}


def command(action, revision, key, **arguments):
    return DirectorCommand(f"reference.{action}_proposal", revision, key, arguments)


async def empty_project(tmp_path, *, awaiting_references=True):
    workspaces = ProjectWorkspaceStore(tmp_path)
    api = SlatehandApi(
        workspaces, lambda pid: StructuredDirectorService(workspaces.structured_director_store(pid))
    )
    created = await api.handle(
        "POST",
        "/api/projects",
        json.dumps(
            {
                "title": "外部冷启动",
                "aspect_ratio": "16:9",
                "director_plan_markdown": "# 末班车\n小满等车，画外旁白描述告别。",
                "narration_languages": ["zh", "en"],
            }
        ).encode(),
    )
    assert created.status == 201, created.body
    project_id = created.body["project"]["id"]
    store = workspaces.structured_director_store(project_id)
    assert not store.read().director_runs

    service = StructuredDirectorService(store)
    if awaiting_references:
        doc, _ = store.begin_script_proposal(expected_revision=store.read().revision)
        proposal = mixed_proposal("new:xiaoman")
        proposal["characters"] = [{"key": "new:xiaoman", "name": "小满"}]
        from core.director_proposals.script_codec import parse_structured_director_script_proposal

        doc = store.apply_script_proposal(
            parse_structured_director_script_proposal(json.dumps(proposal))
        )
        await service.confirm_script(expected_revision=doc.revision)
    return store, service


def reference_payload(document):
    proposal = copy.deepcopy(PROPOSAL)
    proposal["characters"][0]["character_id"] = document.reference_library.characters[0].id
    return proposal


def restart(store):
    return StructuredDirectorService(
        StructuredDirectorStore(store.path.parent, store.read().project_id)
    )


def test_new_project_uses_script_identity_for_reference_library(tmp_path):
    async def run():
        store, service = await empty_project(tmp_path, awaiting_references=False)
        doc = store.read()
        caller = human(doc.project_id)
        early = command("request", doc.revision, "early", raw_user_instruction="整理引用")
        assert (await http(service, caller, early)).status == 409
        request = script_command("request", doc.revision, "script", raw_user_instruction="规划分镜")
        started = await http(service, caller, request)
        assert started.status == 200, started.body
        assert started.body["data"]["core_facts"]["characters"] == []
        script = mixed_proposal("new:xiaoman")
        script["characters"] = [{"key": "new:xiaoman", "name": "小满"}]
        script["scenes"][0]["segments"][0]["dialogue_lines"] = [
            {"character_id": "new:xiaoman", "text": "车还来吗？", "delivery": "轻声"}
        ]
        saved = await http(
            service,
            caller,
            script_command(
                "submit",
                store.read().revision,
                "save-script",
                request_id=started.body["data"]["request_id"],
                proposal=script,
            ),
        )
        assert saved.status == 200, saved.body
        doc = store.read()
        (role,) = doc.reference_library.characters
        scene = doc.director_script.scenes[0]
        assert role.reference_pending and scene.shots[0].visible_character_ids == (role.id,)
        assert scene.segments[0].dialogue_lines[0].character_id == role.id
        assert (
            doc.reference_library.narrator is None and not doc.workspace_layers.narration_unlocked
        )
        approved = await http(
            service, caller, DirectorCommand("script.confirm", doc.revision, "review-script", {})
        )
        assert approved.status == 200, approved.body
        doc = store.read()
        assert not doc.workspace_layers.narration_unlocked
        reference_request = command(
            "request", doc.revision, "reference", raw_user_instruction="补齐引用"
        )
        reference = await http(restart(store), caller, reference_request)
        assert reference.status == 200, reference.body
        facts = reference.body["data"]["core_facts"]
        assert facts["pending_character_ids"] == [role.id] and facts["needs_narrator"]
        assert facts["script_scenes"][0]["id"] == scene.id
        proposal = copy.deepcopy(PROPOSAL)
        proposal["characters"][0]["character_id"] = role.id
        args = {"request_id": reference.body["data"]["request_id"], "proposal": proposal}
        reference_saved = await http(
            service, caller, command("submit", store.read().revision, "save-ref", **args)
        )
        assert reference_saved.status == 200, reference_saved.body
        doc = store.read()
        assert not doc.workspace_layers.narration_unlocked
        assert doc.reference_library.characters[0].id == role.id
        assert doc.reference_library.characters[0].looks and doc.reference_library.narrator
        assert doc.director_script.scenes[0] == scene
        await confirm_references(store, service)
        doc = store.read()
        assert doc.workspace_layers.narration_unlocked
        previous = doc.reference_library
        add = DirectorCommand(
            "reference.apply_operations",
            doc.revision,
            "add-role",
            {
                "operations": [
                    {
                        "op": "add_character",
                        "key": "porter",
                        "name": "站务员",
                        "visual_description": None,
                        "voice_description": "",
                        "looks": [],
                    }
                ]
            },
        )
        added = await http(service, caller, add)
        assert added.status == 200, added.body
        new_id = added.body["data"]["created_ids"]["porter"]
        changed = await http(
            service,
            caller,
            DirectorCommand(
                "script.apply_operations",
                store.read().revision,
                "use-role",
                {
                    "scope": {"scene_ids": [scene.id]},
                    "operations": [
                        {
                            "op": "update_shot_fields",
                            "shot_id": scene.shots[0].id,
                            "fields": {"visible_character_ids": [role.id, new_id]},
                        }
                    ],
                },
            ),
        )
        assert changed.status == 200, changed.body
        later = await http(
            service,
            caller,
            command(
                "request",
                store.read().revision,
                "fill-role",
                raw_user_instruction="为新增角色补引用",
            ),
        )
        assert later.status == 200, later.body
        assert later.body["data"]["core_facts"]["pending_character_ids"] == [new_id]
        supplement = {
            "characters": [{**PROPOSAL["characters"][0], "character_id": new_id, "name": "站务员"}],
            "narrator": None,
        }
        result = await http(
            service,
            caller,
            command(
                "submit",
                store.read().revision,
                "save-role",
                request_id=later.body["data"]["request_id"],
                proposal=supplement,
            ),
        )
        assert result.status == 200, result.body
        doc = store.read()
        assert doc.workspace_layers.narration_unlocked
        assert doc.reference_library.characters[0] == previous.characters[0]
        assert doc.reference_library.narrator == previous.narrator
        assert not doc.reference_library.characters[1].reference_pending

    asyncio.run(run())


def test_reference_restart_replay_and_review(tmp_path):
    async def run():
        store, service = await empty_project(tmp_path)
        original = store.read()
        request = command(
            "request", original.revision, "initial", raw_user_instruction="按脚本整理"
        )
        caller = agent(original, request)
        first = await http(service, caller, request)
        assert first.status == 200, first.body
        rid = first.body["data"]["request_id"]
        observation = first.body["data"]["proposal_observation"]
        assert observation["phase"] == "awaiting_agent_submission"
        assert observation["actions"][0]["action"] == "reference.submit_proposal"
        assert first.body["workflow"]["required_next_actions"] == [observation["actions"][0]]
        assert first.body["data"]["core_facts"]["pending_character_ids"] == [
            original.reference_library.characters[0].id
        ]
        replay = await http(restart(store), caller, request)
        assert replay.body["replay"] and replay.body["data"] == first.body["data"]
        get = command("get", store.read().revision, "read", request_id=rid)
        assert (await http(restart(store), caller, get)).status == 200
        assert (await http(service, replace(caller, id="other"), get)).status == 403
        proposal = reference_payload(original)
        missing = copy.deepcopy(proposal)
        del missing["characters"][0]["character_id"]
        revision = store.read().revision
        bad = await http(
            service, caller, command("submit", revision, "bad", request_id=rid, proposal=missing)
        )
        assert bad.status == 400 and store.read().revision == revision
        save = command("submit", revision, "save", request_id=rid, proposal=proposal)
        submitted = await http(service, caller, save)
        assert submitted.status == 200, submitted.body
        again = await http(restart(store), caller, save)
        assert again.body["replay"]
        current = store.read()
        assert (
            current.reference_library.characters[0].id
            == original.reference_library.characters[0].id
        )
        assert current.director_script == original.director_script
        review = DirectorCommand("reference.confirm_review", current.revision, "review", {})
        assert (await http(service, caller, review)).status == 403
        await confirm_references(store, service)

    asyncio.run(run())


@pytest.mark.parametrize("action", ["cancel", "reject"])
def test_reference_cancel_reject_stale_and_new_request(tmp_path, action):
    async def run():
        store, service = await empty_project(tmp_path)
        req = command("request", store.read().revision, "first", raw_user_instruction="整理")
        caller = agent(store.read(), req)
        started = await http(service, caller, req)
        rid = started.body["data"]["request_id"]
        end = command(
            action,
            store.read().revision,
            "end",
            request_id=rid,
            **({"reason": "用户要求重做"} if action == "reject" else {}),
        )
        assert (
            await http(service, caller, replace(end, expected_revision=end.expected_revision - 1))
        ).status == 409
        ended = await http(restart(store), caller, end)
        assert ended.status == 200, ended.body
        assert (await http(restart(store), caller, end)).body["replay"]
        assert store.read().active_director_run is None
        late = command(
            "submit",
            store.read().revision,
            "late",
            request_id=rid,
            proposal=reference_payload(store.read()),
        )
        late_response = await http(service, caller, late)
        assert late_response.status == 409
        assert late_response.body["error"]["code"] == "business_rule_rejected"
        again = command("request", store.read().revision, "again", raw_user_instruction="重做")
        new = await http(restart(store), agent(store.read(), again), again)
        assert new.status == 200 and new.body["data"]["request_id"] != rid

    asyncio.run(run())
