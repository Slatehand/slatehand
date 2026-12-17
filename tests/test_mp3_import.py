"""用真实 MP3 通过项目与 Playground 的 HTTP 接口导入并试听。"""

import io
import subprocess
import wave
from urllib.request import Request, urlopen

import pytest
from conftest import HUMAN_TOKEN

from core.media_tools.ffmpeg import FFmpeg


@pytest.fixture
def mp3(tmp_path):
    tools = FFmpeg.discover()
    if tools is None:
        pytest.skip("需要 ffmpeg 和 ffprobe")
    path = tmp_path / "tone.mp3"
    subprocess.run(
        [
            tools.ffmpeg,
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=duration=1.25",
            "-ac",
            "2",
            "-ar",
            "44100",
            "-metadata",
            "title=test",
            str(path),
        ],
        check=True,
    )
    return path.read_bytes()


def test_mp3_upload_and_preview(http_server, journey, mp3):
    journey.create_project()
    project_path = f"{journey.resource}/assets/media?expected_revision=1&filename=tone.MP3"
    status, project = http_server.upload(project_path, mp3, "audio/mpeg")
    assert status == 200, project
    project_asset = project["assets"][0]
    assert project_asset["display_name"] == "tone.wav"

    status, playground = http_server.upload(
        "/api/playground/assets/media?filename=tone.mp3", mp3, "audio/mp3"
    )
    assert status == 200, playground
    assert playground["asset"]["relative_path"].endswith(".wav")

    for asset in (project_asset, playground["asset"]):
        assert asset["media_type"] == "audio/wav"
        assert asset["duration_seconds"] == pytest.approx(1.25)
        request = Request(
            http_server.base_url + asset["content_url"],
            headers={"Authorization": f"Bearer {HUMAN_TOKEN}"},
        )
        with urlopen(request, timeout=5) as response:
            assert response.headers.get_content_type() == "audio/wav"
            content = response.read()
        assert len(content) == asset["byte_count"]
        with wave.open(io.BytesIO(content)) as audio:
            assert (audio.getnchannels(), audio.getframerate(), audio.getsampwidth()) == (
                2,
                44100,
                2,
            )
            assert audio.getnframes() == 55125
            assert any(audio.readframes(audio.getnframes()))


def test_oversized_decoded_mp3_is_rejected_without_partial_asset(
    http_server, journey, mp3, monkeypatch
):
    journey.create_project()
    monkeypatch.setattr("core.media_tools.audio_import.max_media_bytes", lambda _: 8192)
    status, error = http_server.upload(
        f"{journey.resource}/assets/media?expected_revision=1", mp3, "audio/mpeg"
    )
    assert status == 400
    assert "分段导入" in error["error"]["message"]
    assert journey.snapshot()["assets"] == []
