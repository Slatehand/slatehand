"""外部工作区的固定 MCP 客户端，不拥有 Core 文件或管理身份。"""

import asyncio
import json
import os
import re
import subprocess
import sys
import time
import warnings
from getpass import GetPassWarning, getpass
from pathlib import Path

from mcp import Client
from mcp.client.stdio import StdioServerParameters


def _render_tool_listing(listed, tool_name=None):
    if tool_name is None:
        return json.dumps({"tools": [tool.name for tool in listed.tools]}, ensure_ascii=False)
    matches = [tool for tool in listed.tools if tool.name == tool_name]
    if not matches:
        raise ValueError(f"未知工具：{tool_name}")
    return listed.model_copy(update={"tools": matches}).model_dump_json()


def write_workspace_file(path, text, mode=None):
    """同一项目可同时启动多个 Agent 并共用工作区卷；原子替换，其它实例不会读到半截内容。"""
    temporary = Path(f"{path}.{os.urandom(6).hex()}.tmp")
    temporary.write_text(text, encoding="utf-8")
    if mode is not None:
        temporary.chmod(mode)
    temporary.replace(Path(path))


def connection_scope(config):
    """连接配置没有 scope 键时视为项目连接；只接受两种已知范围。"""
    scope = config.get("scope", "project")
    if scope not in ("project", "playground"):
        raise ValueError("连接范围不受支持。")
    return scope


DEBUG_PROMPT = "/app/integrations/slatehand_mcp/debug_prompt.md"


def debug_mode():
    """调试模式由本次 start 写入 startup.json；原生 Agent 随后启动的 MCP 据此注入同一提示词。"""
    startup = Path("/workspace/startup.json")
    return startup.exists() and json.loads(startup.read_text()).get("debug") is True


def agents_prompt(source, debug):
    prompt = Path(source).read_text()
    return Path(DEBUG_PROMPT).read_text() + "\n\n" + prompt if debug else prompt


def mcp_arguments(config, token, scope, debug=False, flat_tool_schemas=False):
    """原生 MCP 启动参数；playground 追加 --scope playground，调试模式追加 --debug。"""
    arguments = [
        "-m",
        "integrations.slatehand_mcp",
        "--core-origin",
        config["origin"],
        "--token-file",
        str(token),
        "--media-directory",
        "/tmp",
    ]
    if scope == "playground":
        arguments += ["--scope", "playground"]
    if debug:
        arguments.append("--debug")
    if flat_tool_schemas:
        arguments.append("--flat-tool-schemas")
    return arguments


def codex_command():
    # MCP 启动参数只有固定客户端路径；不含 Token、模型或初始任务。
    return [
        "codex",
        "--cd",
        "/workspace",
        "--sandbox",
        "danger-full-access",
        "--ask-for-approval",
        "never",
        "-c",
        'cli_auth_credentials_store="file"',
        "-c",
        'mcp_servers.slatehand.command="' + sys.executable + '"',
        "-c",
        'mcp_servers.slatehand.args=["/app/client.py","mcp"]',
        "-c",
        'mcp_servers.slatehand.cwd="/app"',
        "-c",
        "mcp_servers.slatehand.required=true",
    ]


AGY_HOME = Path("/agy")
# 含对象数组的写工具使用原生声明，避开 call_mcp_tool 无内部 schema 的 Arguments。
AGY_EAGER_TOOLS = (
    "edit_keyframes",
    "edit_locations",
    "edit_references",
    "edit_script",
    "save_reference_image_plan",
    "save_video_prompt",
    "submit_proposal",
)


def prompt_agy_api_key():
    print("选择 Antigravity CLI 登录方式\n  1. Google 账号登录（订阅）\n  2. Gemini API Key")
    while True:
        choice = input("请选择 [1/2，默认 1]：").strip()
        if choice in ("", "1"):
            return None
        if choice == "2":
            break
        print("请输入 1 或 2。")

    # getpass 在无法关闭回显时会尝试明文读取；遇到该情况直接停止。
    with warnings.catch_warnings():
        warnings.simplefilter("error", GetPassWarning)
        while True:
            key = getpass("请输入 Gemini API Key（输入不显示）：").strip()
            if key:
                return key
            print("API Key 不能为空，请重新输入。")


def agy_command(*, api_key=None):
    os.environ["HOME"] = str(AGY_HOME)
    path = AGY_HOME / ".gemini/config/mcp_config.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    config = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    config.setdefault("mcpServers", {})["slatehand"] = {
        "command": sys.executable,
        "args": ["/app/client.py", "mcp"],
        "tools": {name: {"eager": True} for name in AGY_EAGER_TOOLS},
    }
    write_workspace_file(path, json.dumps(config, ensure_ascii=False, indent=2) + "\n", 0o600)
    settings_path = AGY_HOME / ".gemini/antigravity-cli/settings.json"
    native_settings = (
        json.loads(settings_path.read_text(encoding="utf-8")) if settings_path.exists() else {}
    )
    if "statusLine" not in native_settings:
        native_settings["statusLine"] = {
            "type": "command",
            "command": "/usr/bin/env -u GEMINI_API_KEY /usr/local/bin/agy-powerline render",
        }
        settings_path.parent.mkdir(parents=True, exist_ok=True)
        write_workspace_file(
            settings_path, json.dumps(native_settings, ensure_ascii=False, indent=2) + "\n", 0o600
        )
    # 使用原生会话级设置，避免同一配置卷中的两种登录模式互相覆盖。
    if api_key is None:
        os.environ.pop("GEMINI_API_KEY", None)
    else:
        os.environ["GEMINI_API_KEY"] = api_key
    settings = json.dumps({"modelProvider": "gemini" if api_key is not None else ""})
    return ["agy", "--dangerously-skip-permissions", "--settings", settings]


def kimi_command():
    """Write only the fixed Slatehand MCP and start Kimi Code without approvals."""
    kimi_home = Path(os.environ.get("KIMI_CODE_HOME", "/kimi-code"))
    kimi_home.mkdir(parents=True, exist_ok=True)
    (kimi_home / "mcp.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "slatehand": {
                        "command": sys.executable,
                        "args": ["/app/client.py", "mcp"],
                    }
                }
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    os.environ["KIMI_CODE_HOME"] = str(kimi_home)
    return ["kimi", "--auto"]


def grok_command():
    """Register only the fixed Slatehand MCP in Grok's isolated profile."""
    grok_home = Path(os.environ.get("GROK_HOME", "/grok"))
    grok_home.mkdir(parents=True, exist_ok=True)
    os.environ["GROK_HOME"] = str(grok_home)
    # The profile volume survives reconnects. Replace only our fixed server so
    # reconnects stay idempotent without touching unrelated Grok settings.
    subprocess.run(
        ["grok", "mcp", "remove", "slatehand"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    subprocess.run(
        ["grok", "mcp", "add", "slatehand", "--", sys.executable, "/app/client.py", "mcp"],
        check=True,
        stdout=subprocess.DEVNULL,
    )
    return ["grok", "--permission-mode", "bypassPermissions", "--sandbox", "disabled"]


def claude_command():
    """Start Claude Code with only the fixed Slatehand MCP; login stays in the profile volume."""
    # 只读根下没有可写 HOME；配置与登录都落在隔离 profile 卷。
    os.environ["HOME"] = os.environ.get("CLAUDE_CONFIG_DIR", "/claude")
    return [
        "claude",
        "--dangerously-skip-permissions",
        "--strict-mcp-config",
        "--mcp-config",
        json.dumps(
            {
                "mcpServers": {
                    "slatehand": {
                        "command": sys.executable,
                        # Claude Code 静默丢弃带顶层 oneOf 的工具。
                        "args": ["/app/client.py", "mcp", "--flat-tool-schemas"],
                    }
                }
            }
        ),
    ]


def dsh_command():
    """Expose the loopback-only Web UI through Docker and use the fixed MCP patch."""
    # Load the native addon from the image; Docker's /tmp tmpfs is noexec.
    os.environ["NARB_DISABLE_NATIVE_CACHE"] = "1"
    dsh_home = Path(os.environ.get("DSH_HOME", "/dsh"))
    dsh_home.mkdir(parents=True, exist_ok=True)
    (dsh_home / "cordis.patch.yml").write_text(
        Path("/app/dsh-slatehand.cordis.yml").read_text(), encoding="utf-8"
    )
    host_port = os.environ["SLATEHAND_DSH_HOST_PORT"]
    subprocess.Popen(
        [
            "socat",
            "TCP-LISTEN:3081,fork,reuseaddr,bind=0.0.0.0",
            "TCP:127.0.0.1:3080",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return [
        "node",
        "--expose-internals",
        "/usr/local/lib/node_modules/@deepseek-ai/dsh/lib/bin.js",
        "--profile",
        "web",
        "--port",
        "3080",
        "--trusted-host",
        f"127.0.0.1:{host_port}",
        "--no-open",
    ]


def run_dsh_web(arguments=()):
    process = subprocess.Popen(
        [*dsh_command(), *arguments],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )
    assert process.stdout is not None
    host_port = os.environ["SLATEHAND_DSH_HOST_PORT"]
    for line in process.stdout:
        # dsh 打印的是容器内回环端口；改写成宿主发布端口，终端里的链接才能直接打开。
        line = re.sub(r"(dsh web: http://127\.0\.0\.1:)\d+/", rf"\g<1>{host_port}/", line)
        print(line, end="", flush=True)
        match = re.search(r"dsh web: http://127\.0\.0\.1:\d+/\?token=([A-Za-z0-9_-]+)", line)
        if match:
            # 令牌只属于本容器的 dsh 实例，写在容器私有 /tmp，避免同项目多开时互相覆盖。
            Path("/tmp/dsh-browser-token").write_text(match.group(1), encoding="utf-8")
    return process.wait()


def start_agent(config, scope):
    agent = sys.argv[2] if len(sys.argv) > 2 else "pi"
    flags = sys.argv[3:]
    separator = flags.index("--") if "--" in flags else len(flags)
    custom = flags[separator + 1 :]
    if agent not in {"codex", "claude", "agy", "kimi", "dsh", "grok", "pi"}:
        raise ValueError("不支持的 Agent。")
    if custom in (["--help"], ["-h"], ["--version"]):
        os.execvp(agent, [agent, *custom])
    os.environ["DISPLAY"] = ":99"
    display = subprocess.Popen(
        ["Xvfb", ":99", "-screen", "0", "1x1x24", "-nolisten", "tcp"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    for _ in range(100):
        if Path("/tmp/.X11-unix/X99").exists():
            break
        if display.poll() is not None:
            raise ValueError("图片粘贴服务启动失败。")
        time.sleep(0.02)
    else:
        raise ValueError("图片粘贴服务启动超时。")
    debug = "--debug" in flags[:separator]
    if scope == "playground":
        startup = {"scope": "playground"}
        prompt = "/app/PLAYGROUND_PROMPT.md"
    else:
        startup = {"project_id": config["project_id"], "revision": config["revision"]}
        prompt = "/app/PROMPT.md"
    if debug:
        startup["debug"] = True
    write_workspace_file("/workspace/startup.json", json.dumps(startup, ensure_ascii=False))
    write_workspace_file("/workspace/AGENTS.md", agents_prompt(prompt, debug))
    if agent == "claude":
        # Claude Code 只读 CLAUDE.md，不读 AGENTS.md。
        write_workspace_file("/workspace/CLAUDE.md", agents_prompt(prompt, debug))
        os.execvp("claude", [*claude_command(), *custom])
    if agent == "codex":
        os.execvp("codex", [*codex_command(), *custom])
    if agent == "agy":
        try:
            api_key = prompt_agy_api_key()
        except (EOFError, KeyboardInterrupt):
            print("\n已取消 Antigravity CLI 启动。")
            raise SystemExit(130) from None
        except GetPassWarning:
            print("无法关闭输入回显，请在交互式终端中重新启动 AGY。", file=sys.stderr)
            raise SystemExit(1) from None
        os.execvp("agy", [*agy_command(api_key=api_key), *custom])
    if agent == "kimi":
        os.execvp("kimi", [*kimi_command(), *custom])
    if agent == "grok":
        os.execvp("grok", [*grok_command(), *custom])
    if agent == "dsh":
        os.execvp(sys.executable, [sys.executable, "/app/client.py", "dsh-web", *custom])
    os.execvp("pi", ["pi", "--session-dir", "/workspace/sessions", *custom])


async def main():
    config = json.loads(Path("/workspace/connection.json").read_text())
    scope = connection_scope(config)
    if sys.argv[1] == "dsh-web":
        raise SystemExit(run_dsh_web(sys.argv[2:]))
    if sys.argv[1] == "start":
        start_agent(config, scope)
    token = Path("/workspace/core-token")
    write_workspace_file(token, config["token"], 0o600)
    arguments = mcp_arguments(
        config, token, scope, debug_mode(), "--flat-tool-schemas" in sys.argv[2:]
    )
    if sys.argv[1] == "mcp":
        os.execv(sys.executable, [sys.executable, *arguments])
    params = StdioServerParameters(
        command=sys.executable,
        cwd="/app",
        args=arguments,
    )
    async with Client(params) as client:
        if sys.argv[1] == "list":
            listed = await client.list_tools()
            tool_name = sys.argv[2] if len(sys.argv) > 2 else None
            print(_render_tool_listing(listed, tool_name))
            return
        request = json.loads(Path(sys.argv[1]).read_text())
        if scope == "playground":
            if "project_id" in request["arguments"]:
                raise ValueError("请求超出 Playground 范围。")
        elif request["arguments"].get("project_id") != config["project_id"]:
            raise ValueError("请求超出当前项目。")
        result = await client.call_tool(request["tool"], request["arguments"])
        print(result.model_dump_json())
        if result.is_error:
            raise SystemExit(1)


if __name__ == "__main__":
    # Interactive input and DSH's blocking output pipe need synchronous Ctrl+C.
    try:
        if len(sys.argv) >= 2 and sys.argv[1] == "start":
            connection = json.loads(Path("/workspace/connection.json").read_text())
            start_agent(connection, connection_scope(connection))
        elif len(sys.argv) >= 2 and sys.argv[1] == "dsh-web":
            raise SystemExit(run_dsh_web(sys.argv[2:]))
        else:
            asyncio.run(main())
    except KeyboardInterrupt:
        raise SystemExit(130) from None
