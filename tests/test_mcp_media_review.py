"""通过真实 Core HTTP 和 MCP stdio 审看可解码的项目与 Playground 媒体。"""

import asyncio
import base64
import hashlib
import io
import json
import shutil
import struct
import subprocess
import sys
import wave
from pathlib import Path

import pytest
from conftest import AGENT_TOKEN
from mcp import Client
from mcp.client.stdio import StdioServerParameters


@pytest.fixture
def review_video(tmp_path):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("需要 FFmpeg 和 ffprobe")
    source = tmp_path / "source.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=s=160x90:r=24:d=3",
            "-itsoffset",
            "1",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=1",
            "-c:v",
            "libx264",
            "-threads",
            "1",
            "-c:a",
            "aac",
            str(source),
        ],
        check=True,
        capture_output=True,
        timeout=20,
    )
    # 合法的 MP4 padding box，覆盖旧 MCP 图片/音频的 8 MiB 上限。
    padding = 9 * 1024 * 1024
    return source.read_bytes() + struct.pack(">I4s", padding + 8, b"free") + bytes(padding)


@pytest.mark.parametrize("scope", ["project", "playground"])
def test_review_video_across_mcp_and_core(http_server, journey, tmp_path, review_video, scope):
    journey.create_project()
    project_store = http_server.workspaces.structured_director_store(journey.project_id)
    project = project_store.import_media_asset(
        media_type="video/mp4", content=review_video, expected_revision=1
    )
    playground = http_server._playground_service()
    playground_asset = asyncio.run(
        playground.import_asset(
            media_type="video/mp4",
            content=review_video + struct.pack(">I4s", 8, b"free"),
            filename="video.mp4",
        )
    )
    scope_args = {"project_id": journey.project_id} if scope == "project" else {}
    token = AGENT_TOKEN
    if scope == "playground":
        token = "fixture_playground_" + "x" * 32
        policy = json.loads(http_server.policy_path.read_bytes())
        policy["callers"].append(
            {
                "id": "media-playground",
                "role": "agent",
                "grants": [],
                "project_ids": [],
                "capabilities": ["playground.use"],
                "expires_at": 4102444800,
                "token_sha256": hashlib.sha256(token.encode()).hexdigest(),
            }
        )
        http_server.policy_path.write_text(json.dumps(policy))
    token_file = tmp_path / "media-token"
    token_file.write_text(token)
    token_file.chmod(0o600)
    own, other = (project.assets[-1], playground_asset)
    if scope == "playground":
        own, other = other, own
    before = (project_store.read().revision, playground.snapshot().revision)
    params = StdioServerParameters(
        command=sys.executable,
        args=[
            "-m",
            "integrations.slatehand_mcp",
            "--scope",
            scope,
            "--core-origin",
            http_server.base_url,
            "--token-file",
            str(token_file),
        ],
        cwd=Path(__file__).resolve().parents[1],
    )

    async def review():
        async with Client(params) as client:
            tool = "read_media_input"
            args = {**scope_args, "asset_id": own.id}
            window = await client.call_tool(
                tool, {**args, "start_seconds": 0.5, "duration_seconds": 1.0, "frame_count": 4}
            )
            assert not window.is_error, window.structured_content
            info = window.structured_content["preview"]
            assert info["frame_times_seconds"] == pytest.approx([0.5, 0.75, 1, 1.25], abs=0.045)
            assert info["next_start_seconds"] == 1.5
            assert info["has_audio"] is True
            assert [block.type for block in window.content] == ["text", *(["image"] * 4), "audio"]
            assert all(
                base64.b64decode(block.data).startswith(b"\xff\xd8")
                for block in window.content[1:5]
            )
            with wave.open(io.BytesIO(base64.b64decode(window.content[-1].data))) as audio:
                assert audio.getnframes() / audio.getframerate() == pytest.approx(1, abs=0.01)
                assert set(audio.readframes(9600)) == {0}
                audio.setpos(14400)
                assert len(set(audio.readframes(2400))) > 10
            tail = await client.call_tool(tool, {**args, "start_seconds": 1.5, "tracks": "audio"})
            assert not tail.is_error, tail.structured_content
            assert tail.structured_content["preview"]["next_start_seconds"] is None
            assert [block.type for block in tail.content] == ["text", "audio"]
            with wave.open(io.BytesIO(base64.b64decode(tail.content[-1].data))) as audio:
                audio.setpos(24000)
                assert set(audio.readframes(2400)) == {0}
            full = await client.call_tool(tool, {**args, "delivery": "file"})
            assert not full.is_error, full.structured_content
            local_file = Path(full.structured_content["file_path"])
            assert local_file.suffix == ".mp4"
            assert hashlib.sha256(local_file.read_bytes()).hexdigest() == own.sha256
            for invalid in (
                {**args, "asset_id": other.id},
                {**args, "start_seconds": 5},
                {**args, "delivery": "file", "start_seconds": 0},
                {**args, "path": "../other.mp4"},
            ):
                rejected = await client.call_tool(tool, invalid)
                assert rejected.is_error, invalid
                assert [block.type for block in rejected.content] == ["text"]
        assert not local_file.exists()

    asyncio.run(review())
    assert before == (project_store.read().revision, playground.snapshot().revision)
