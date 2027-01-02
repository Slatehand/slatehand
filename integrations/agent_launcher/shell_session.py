"""Container shell entry and the bounded foreground Agent request protocol."""

import base64
import binascii
import json
import os
import sys
import termios
import tty
from pathlib import Path

AGENT_LABELS = {
    "codex": "Codex CLI",
    "claude": "Claude Code",
    "agy": "Antigravity CLI",
    "kimi": "Kimi Code",
    "grok": "Grok Build",
    "pi": "Pi",
    "dsh": "DeepSeek Harness",
}
MAX_FRAME = 32 * 1024
STATUS_PREFIX = b"\x1eslatehand:"
TERMINATOR = b"\x07"


def request_prefix(nonce):
    return b"\x1b]777;slatehand:" + nonce.encode("ascii") + b":"


def encode_request(agent, arguments):
    if agent not in AGENT_LABELS or len(arguments) > 64:
        raise ValueError("Agent 名称或参数数量不合法。")
    if any(not isinstance(value, str) or "\x00" in value for value in arguments):
        raise ValueError("Agent 参数不合法。")
    payload = base64.b64encode(json.dumps([agent, arguments], ensure_ascii=False).encode())
    if len(payload) > MAX_FRAME:
        raise ValueError("Agent 参数过长。")
    return payload


def parse_request(payload):
    try:
        agent, arguments = json.loads(base64.b64decode(payload, validate=True))
        if not isinstance(agent, str) or not isinstance(arguments, list):
            raise ValueError
        encode_request(agent, arguments)
    except (ValueError, TypeError, UnicodeError, binascii.Error, RecursionError):
        raise ValueError("Agent 请求格式不合法。") from None
    return agent, arguments


class RequestFrames:
    """Only the shell's own PTY stream is parsed. Unrelated terminal bytes pass through."""

    def __init__(self, nonce):
        self.prefix = request_prefix(nonce)
        self.pending = b""

    def feed(self, data):
        self.pending += data
        while self.pending:
            index = self.pending.find(self.prefix)
            if index < 0:
                # Retain only a possible split marker at the end of this read.
                length = min(len(self.pending), len(self.prefix) - 1)
                while length and not self.prefix.startswith(self.pending[-length:]):
                    length -= 1
                output = self.pending[:-length] if length else self.pending
                self.pending = self.pending[-length:] if length else b""
                if output:
                    yield output, None
                return
            if index:
                yield self.pending[:index], None
            remaining = self.pending[index + len(self.prefix) :]
            end = remaining.find(TERMINATOR)
            if end < 0 and len(remaining) <= MAX_FRAME:
                self.pending = self.prefix + remaining
                return
            if end < 0:
                self.pending = b""
                yield b"", b""
                return
            self.pending = remaining[end + 1 :]
            yield b"", remaining[:end] if end <= MAX_FRAME else b""


def launch_request(agent, arguments):
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise ValueError("请在当前容器 Shell 的前台运行 Agent。")
    payload = encode_request(agent, arguments)
    nonce = os.environ["SLATEHAND_SHELL_NONCE"]
    fd = sys.stdin.fileno()
    original = termios.tcgetattr(fd)
    try:
        tty.setraw(fd)
        sys.stdout.buffer.write(request_prefix(nonce) + payload + TERMINATOR)
        sys.stdout.buffer.flush()
        line = bytearray()
        while byte := os.read(fd, 1):
            if byte in {b"\x03", b"\x04"}:
                return 130
            if byte == STATUS_PREFIX[:1]:
                line.clear()
            line.extend(byte)
            if byte == b"\n" and line.startswith(STATUS_PREFIX):
                try:
                    return int(line[len(STATUS_PREFIX) :].strip())
                except ValueError:
                    return 1
            if len(line) > 64:
                line.clear()
        return 1
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, original)


def print_help():
    print("可用 Agent 启动命令：")
    for command, label in AGENT_LABELS.items():
        print(f"  {command:<7} {label}")
    print("可在命令后加原生参数，例如 codex --help。退出 Agent 后回到本 Shell，exit 关闭容器。")
    print("输入 slatehand-help 重看命令。Shell 与各 Agent 的工作目录独立。")


def enter_shell(scope):
    os.environ["HOME"] = "/workspace/.shell"
    home = Path(os.environ["HOME"])
    home.mkdir(mode=0o700, exist_ok=True)
    os.environ["HISTFILE"] = str(home / ".bash_history")
    os.chdir("/workspace")
    rcfile = Path("/tmp/slatehand-shell.bashrc")
    functions = [
        f'{agent}() {{ command python /app/shell_session.py launch {agent} "$@"; }}'
        for agent in AGENT_LABELS
    ]
    rcfile.write_text(
        "\n".join(
            [
                "shopt -s histappend",
                "PROMPT_COMMAND='history -a'",
                r"PS1='slatehand:\w\$ '",
                "slatehand-help() { command python /app/shell_session.py help; }",
                *functions,
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    print(f"当前目录：{Path.cwd()}", flush=True)
    print("范围：Playground" if scope == "playground" else f"项目：{scope}", flush=True)
    print_help()
    sys.stdout.flush()
    os.execv("/bin/bash", ["bash", "--noprofile", "--rcfile", str(rcfile), "-i"])


if __name__ == "__main__":
    try:
        operation, *arguments = sys.argv[1:]
        if operation == "launch" and arguments:
            raise SystemExit(launch_request(arguments[0], arguments[1:]))
        if operation == "entry" and len(arguments) == 1:
            enter_shell(arguments[0])
        elif operation == "help" and not arguments:
            print_help()
        else:
            raise ValueError("Slatehand 容器操作不合法。")
    except (OSError, ValueError) as error:
        print(str(error), file=sys.stderr)
        raise SystemExit(1) from None
