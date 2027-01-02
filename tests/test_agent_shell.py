"""Foreground agent frames carry names and literal argv over only the shell PTY."""

import base64

import pytest

from integrations.agent_launcher.shell_session import (
    MAX_FRAME,
    TERMINATOR,
    RequestFrames,
    encode_request,
    parse_request,
    request_prefix,
)


def test_agent_request_preserves_literal_args_and_terminal_output_across_reads():
    prefix = request_prefix("abc")
    frames = RequestFrames("abc")
    argv = ["--resume", "session with spaces", "$(never-on-host)", "换行\n保留"]
    first = list(frames.feed(b"normal\r\n" + prefix[:5]))
    second = list(frames.feed(prefix[5:] + encode_request("codex", argv)[:3]))
    third = list(frames.feed(encode_request("codex", argv)[3:] + TERMINATOR + b"next"))
    assert first == [(b"normal\r\n", None)]
    assert second == []
    assert parse_request(third[0][1]) == ("codex", argv)
    assert third[1] == (b"next", None)


def test_foreground_protocol_rejects_wrong_nonce_oversize_and_unsupported_executables():
    frame = RequestFrames("current-terminal")
    mismatched = request_prefix("different-terminal") + b"any" + TERMINATOR
    assert list(frame.feed(mismatched)) == [(mismatched, None)]
    oversized = request_prefix("current-terminal") + (b"a" * (MAX_FRAME + 1))
    assert list(frame.feed(oversized)) == [(b"", b"")]
    assert list(frame.feed(b"ready\n")) == [(b"ready\n", None)]
    for request in (b'["bash", ["-c", "ls"]]', b'["pi", [1]]', b'["codex", "\\u0000"]'):
        with pytest.raises(ValueError, match="Agent 请求格式不合法"):
            parse_request(base64.b64encode(request))
    with pytest.raises(ValueError, match="参数过长"):
        encode_request("pi", ["a" * MAX_FRAME])
