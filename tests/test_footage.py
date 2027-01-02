"""Project timing and authenticated MCP contract for the optional footage toolset."""

import asyncio
import http.client
import sys
import threading
from contextlib import contextmanager
from dataclasses import replace
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest
from conftest import AGENT_TOKEN
from mcp import Client
from mcp.client.stdio import StdioServerParameters
from test_director_commands import _ScriptCompiler, _visual_project

from core.model_providers.footage import FootageError, FootageScope
from core.structured_director.footage import _binding, _planning
from integrations.agent_launcher import gateway
from integrations.agent_launcher.__main__ import prepare_build_context


class _FootageFixture:
    def __init__(self, *project_ids):
        self.project_ids = frozenset(project_ids)

    def collections(self, project_id, caller_id, role):
        if project_id in self.project_ids and caller_id == "oracle-agent":
            return (FootageScope("demo", "fixture-actor", "current", True, False, False, True),)
        return ()

    def search(self, _scope, queries, _images):
        return {
            "rows": [{"key": query["key"], "issues": ["no_match"], "hits": []} for query in queries]
        }

    def inspect(self, _scope, request):
        assert request["view"] == "overview"
        return {"mime_type": "image/jpeg", "data": "/9j/2Q==", "windows": []}


@contextmanager
def _gateway(monkeypatch, http_server, project_id):
    real_connection = http.client.HTTPConnection
    monkeypatch.setenv("SLATEHAND_SCOPE", "project")
    monkeypatch.setenv("PROJECT_ID", project_id)
    monkeypatch.setenv("CORE_PORT", http_server.base_url.rsplit(":", 1)[1])
    forward = []

    def connection(host, port, timeout):
        assert host == "host.docker.internal"
        forward.append(timeout)
        return real_connection("127.0.0.1", port, timeout=timeout)

    monkeypatch.setattr(gateway.http.client, "HTTPConnection", connection)
    with ThreadingHTTPServer(("127.0.0.1", 0), gateway.Gateway) as relay:
        worker = threading.Thread(target=relay.serve_forever, daemon=True)
        worker.start()
        try:
            yield relay.server_port, real_connection, forward
        finally:
            relay.shutdown()
            worker.join()


def test_footage_mcp_scopes_tool_visibility_and_strict_request(
    http_server,
    journey,
    tmp_path,
    monkeypatch,
):
    journey.create_project()
    project_id = journey.project_id
    other_project = "b" * 32
    http_server.authorize_project(other_project)
    token = tmp_path / "mcp-token"
    token.write_text(AGENT_TOKEN)
    token.chmod(0o600)

    def configuration(origin):
        return StdioServerParameters(
            command=sys.executable,
            args=[
                "-m",
                "integrations.slatehand_mcp",
                "--flat-tool-schemas",
                "--core-origin",
                origin,
                "--token-file",
                str(token),
            ],
            cwd=Path(__file__).resolve().parents[1],
        )

    async def run(origin):
        async with Client(configuration(origin)) as client:
            assert "search_footage" not in {tool.name for tool in (await client.list_tools()).tools}
            assert not (
                await client.call_tool("read_workflow", {"project_id": project_id})
            ).is_error
            http_server._server.api._footage_port = _FootageFixture(project_id, other_project)
            listed = {tool.name: tool for tool in (await client.list_tools()).tools}
            assert {"inspect_footage", "search_footage", "footage_job"} <= listed.keys()
            assert "attach_footage_candidate" not in listed
            assert "oneOf" not in listed["inspect_footage"].input_schema
            workflow = await client.call_tool("read_workflow", {"project_id": project_id})
            assert workflow.structured_content["footage_collections"][0]["collection"] == "demo"
            skill = await client.call_tool(
                "inspect_footage", {"project_id": project_id, "view": "workflow"}
            )
            assert "slatehand-footage-editing" in skill.structured_content["skill"]
            overview = await client.call_tool(
                "inspect_footage",
                {
                    "project_id": project_id,
                    "view": "overview",
                    "collection": "demo",
                    "origin_id": "1" * 32,
                    "range_us": [0, 4_000_000],
                    "frames": 3,
                },
            )
            assert not overview.is_error
            assert [block.type for block in overview.content] == ["text", "image"]
            search = {
                "project_id": project_id,
                "collection": "demo",
                "queries": [{"key": "test", "text": "train"}],
            }
            result = await client.call_tool("search_footage", search)
            assert result.structured_content["rows"][0]["issues"] == ["no_match"]
            for overreach in ({"collection": "private"}, {"project_id": other_project}):
                denied = await client.call_tool("search_footage", {**search, **overreach})
                assert denied.is_error
                assert denied.structured_content["http_status"] == 403
            result = await client.call_tool("search_footage", {**search, "source_path": "/private"})
            assert result.is_error
            result = await client.call_tool(
                "search_footage",
                {**search, "queries": [{"key": "a", "text": "x", "similar_hit": "p"}]},
            )
            assert result.is_error

    with _gateway(monkeypatch, http_server, project_id) as (port, real_connection, forward):
        asyncio.run(run(f"http://127.0.0.1:{port}"))
        assert {5, 30, 35, 65} <= set(forward)

        def post(path):
            conn = real_connection("127.0.0.1", port, timeout=5)
            try:
                conn.request("POST", path, "{}", {"Authorization": f"Bearer {AGENT_TOKEN}"})
                response = conn.getresponse()
                return response.status, response.read()
            finally:
                conn.close()

        status, body = post("/api/footage/access")
        assert status == 200 and project_id.encode() in body and other_project.encode() not in body
        prefix = f"/api/projects/{project_id}/structured-director/footage/"
        before = len(forward)
        for malformed in (
            prefix + "not_a_tool",
            prefix + "other/footage_access",
            prefix + "footage_access?x=1",
            prefix + "%66ootage_access",
            "/" + prefix + "footage_access",
            "/api/playground/commands",
        ):
            assert post(malformed)[0] == 403
        monkeypatch.setenv("SLATEHAND_SCOPE", "playground")
        assert post("/api/footage/access")[0] == 403
        assert post(prefix + "footage_access")[0] == 403
        assert len(forward) == before


def test_footage_wire_module_is_in_agent_build_context(tmp_path):
    root = Path(__file__).resolve().parents[1]
    prepare_build_context(root, tmp_path)
    assert (tmp_path / "slatehand_contracts" / "footage.py").read_bytes() == (
        root / "slatehand_contracts" / "footage.py"
    ).read_bytes()


def test_footage_binding_accounts_for_scripted_dialogue_and_same_length_rewrites(tmp_path):
    _, _, document, _ = asyncio.run(_visual_project(str(tmp_path)))
    script = document.director_script
    scene = script.scenes[0]
    first, second = scene.segments
    target = {
        "scene_id": scene.id,
        "segment_id": first.id,
        "expected_previous_asset_id": None,
    }
    with pytest.raises(FootageError) as error:
        _binding(document, target, writable=True)
    assert error.value.code == "footage_scripted_dialogue"

    class SilentScriptCompiler(_ScriptCompiler):
        async def propose(self, **kwargs):
            proposal = await super().propose(**kwargs)
            scenes = tuple(
                replace(
                    row, segments=tuple(replace(item, dialogue_lines=()) for item in row.segments)
                )
                for row in proposal.scenes
            )
            return replace(proposal, scenes=scenes)

    silent_directory = tmp_path / "silent"
    silent_directory.mkdir()
    _, _, document, _ = asyncio.run(
        _visual_project(str(silent_directory), script_proposer=SilentScriptCompiler())
    )
    script = document.director_script
    original = script.scenes[0]
    silent, second = original.segments
    target = {"scene_id": original.id, "segment_id": silent.id, "expected_previous_asset_id": None}

    def change(one_scene):
        return replace(document, director_script=replace(script, scenes=(one_scene,)))

    bound, old_target = _binding(change(original), target)
    for edited in (
        replace(original, setting="前台灯光转为夜间照明。"),
        replace(original, segments=(replace(silent, action="转身取下桌上的外套。"), second)),
    ):
        rebound, new_target = _binding(change(edited), target)
        assert old_target["frames"] == new_target["frames"]
        assert bound != rebound


def test_footage_scene_fit_uses_already_selected_clip_duration(tmp_path):
    store, _, document, _ = asyncio.run(_visual_project(str(tmp_path)))
    scene = document.director_script.scenes[0]
    first, second = scene.segments
    updated, asset = store._ingest_asset(
        document,
        "video/mp4",
        b"\x00\x00\x00\x18ftypisomvideo",
        duration_seconds=4.5,
        directory="videos/imported",
        label="已有 4.5 秒片段",
    )
    store._atomic_write(replace(updated, revision=updated.revision + 1))
    attached = store.attach_segment_video_candidate(
        segment_id=first.id,
        asset_id=asset.id,
        expected_revision=updated.revision + 1,
    )
    selected = store.select_segment_video(
        segment_id=first.id,
        asset_id=asset.id,
        expected_revision=attached.revision,
    )
    result = _planning(selected, scene.id)
    assert result["segments"][0]["source_duration_us"] == 4_500_000
    assert result["segments"][1]["segment_id"] == second.id
    assert result["segments"][1]["start_us"] == 4_500_000


def test_footage_narration_fit_matches_actual_scene_assembly(tmp_path):
    from test_architecture_acceptance import mixed_acceptance

    from core.structured_director.assembly_timeline import (
        _align_clip_durations_to_narration,
        _build_scene_final_plan,
        _clip_starts,
    )
    from core.structured_director.models import NarrationLanguage

    document = asyncio.run(mixed_acceptance(tmp_path))
    scene = document.director_script.scenes[0]
    final_plan = _build_scene_final_plan(document, scene.id, NarrationLanguage.ZH)
    assets = {asset.id: asset for asset in document.assets}
    actual = [assets[item.asset_id].duration_seconds for item in final_plan.clips]
    revised = _align_clip_durations_to_narration(
        document,
        final_plan,
        actual,
        {item.cue_id: item.timing_seconds for item in final_plan.narrations},
        0.1,
        scene_ids={scene.id},
    )
    starts = _clip_starts(
        revised, 0.1, [item.transition_from_previous for item in final_plan.clips]
    )
    plan = _planning(document, scene.id)
    assert plan["timing_ready"]
    for clip, start, duration in zip(plan["segments"], starts, revised, strict=True):
        assert clip["start_us"] / 1_000_000 == pytest.approx(start, abs=1 / 48)
        assert clip["duration_us"] / 1_000_000 == pytest.approx(duration, abs=0.000001)
    assert plan["narration"]["start_us"] == round(
        final_plan.narrations[0].start_offset_seconds * 1_000_000
    )
