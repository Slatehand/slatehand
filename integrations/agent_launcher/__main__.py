"""由用户粘贴执行；准备独立 Agent 容器，不读取或写入项目业务文件。"""

import argparse
import fcntl
import hashlib
import json
import os
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import webbrowser
from pathlib import Path
from urllib.parse import urlsplit

from .clipboard import run_interactive
from .shell_session import AGENT_LABELS

# 构建上下文与镜像摘要共用一份列表；新增提示词文件时同时触发镜像重建。
BUILD_CONTEXT_FILES = (
    "Dockerfile",
    "client.py",
    "gateway.py",
    "clipboard_input.py",
    "shell_session.py",
    "PROMPT.md",
    "PLAYGROUND_PROMPT.md",
    "dsh-slatehand.cordis.yml",
)
# MCP adapter 引用的 Core 单一事实源文本；只复制这些纯文本，不带 Core 代码或作品。
CORE_TEXT_FILES = ("core/director_proposals/skills/consistency_instruction.md",)
AGENT_IMAGE = "slatehand-external-agents:latest-v1"
BUILD_MIRROR_VARIABLE = "SLATEHAND_AGENT_BUILD_MIRROR"
# official 不传参数，使用 Dockerfile 的官方默认值。
# 镜像站同步不全的包（Grok）在 Dockerfile 里固定走官方源。
BUILD_MIRRORS = {
    "china": {
        "APT_MIRROR": "mirrors.aliyun.com",
        "NPM_REGISTRY": "https://registry.npmmirror.com",
        "PIP_INDEX_URL": "https://mirrors.aliyun.com/pypi/simple",
    },
    "official": {},
}


def host_proxy_port(environment):
    """仅读取宿主本机无认证 HTTP 代理地址；不把原始环境或凭据交给容器。"""
    value = next(
        (
            environment[key]
            for key in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy")
            if environment.get(key)
        ),
        None,
    )
    if value is None:
        return None
    try:
        proxy = urlsplit(value)
        port = 80 if proxy.port is None else proxy.port
        valid = (
            proxy.scheme == "http"
            and proxy.hostname in {"localhost", "127.0.0.1", "::1"}
            and proxy.username is None
            and proxy.password is None
            and proxy.path in {"", "/"}
            and not proxy.query
            and not proxy.fragment
            and 1 <= port <= 65535
        )
    except ValueError:
        valid = False
    if not valid:
        raise ValueError("Agent 宿主代理须为无认证的本机 HTTP 代理；请检查 HTTPS_PROXY。")
    return str(port)


def effective_host_proxy_port(environment):
    """环境变量优先；macOS 新终端未继承变量时读取当前系统 HTTP 代理。"""
    port = host_proxy_port(environment)
    if port is not None or sys.platform != "darwin":
        return port
    try:
        result = subprocess.run(
            ["scutil", "--proxy"], capture_output=True, text=True, check=True, timeout=5
        )
    except (OSError, subprocess.SubprocessError):
        raise ValueError("无法读取 macOS 系统代理，请检查系统代理或设置 HTTPS_PROXY。") from None
    # 只读取顶层生效配置，不把 __SCOPED__ 内其它接口的代理当作全局代理。
    settings = dict(re.findall(r"^  (\w+) : ([^\r\n]+)$", result.stdout, re.MULTILINE))
    for scheme in ("HTTPS", "HTTP"):
        if settings.get(scheme + "Enable") != "1":
            continue
        host = settings.get(scheme + "Proxy", "")
        port = settings.get(scheme + "Port", "")
        if not host or not port:
            raise ValueError("macOS 系统 HTTP 代理缺少地址或端口，请检查系统代理。")
        if ":" in host:
            host = "[" + host + "]"
        return host_proxy_port({"HTTPS_PROXY": f"http://{host}:{port}"})
    return None


def control(path, request):
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(20)
        client.connect(str(path))
        client.sendall(json.dumps(request).encode() + b"\n")
        with client.makefile("rb") as source:
            value = json.loads(source.readline(65537))
    if "error" in value:
        raise ValueError(value["error"])
    return value


def browser(path, project=None):
    login = control(path, {"action": "browser"})
    webbrowser.open(
        "http://127.0.0.1:5173/"
        + ("?project=" + project if project else "")
        + "#slatehand-login="
        + login["login"]
    )


def checked(args, **kwargs):
    result = subprocess.run(args, capture_output=True, **kwargs)
    if result.returncode:
        # 子进程输出可能含模型凭据，不回显。
        if args[:3] == ["docker", "network", "create"] and (
            b"all predefined address pools have been fully subnetted" in result.stderr
        ):
            raise ValueError("Docker 网络地址池已耗尽，请清理未使用的临时网络后重试。")
        raise ValueError("启动准备失败，请确认 Docker 已运行、所选 Agent 已安装，再重试此命令。")
    return result.stdout


def prepare_build_context(root, context):
    """镜像内 /app 的完整布局；MCP adapter 启动所需的每个文件都必须从这里进入。"""
    shutil.copytree(
        root / "integrations" / "slatehand_mcp",
        context / "integrations" / "slatehand_mcp",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    shutil.copyfile(root / "integrations" / "__init__.py", context / "integrations" / "__init__.py")
    shutil.copytree(
        root / "slatehand_contracts",
        context / "slatehand_contracts",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    for name in CORE_TEXT_FILES:
        target = context / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(root / name, target)
    for name in BUILD_CONTEXT_FILES:
        source = Path(__file__).parent / name
        if source.is_file():
            shutil.copyfile(source, context / name)


def agent_build_digest(root):
    digest = hashlib.sha256()
    paths = [Path(__file__).with_name(name) for name in BUILD_CONTEXT_FILES]
    paths.extend((root / "integrations" / "slatehand_mcp").rglob("*"))
    paths.extend((root / "slatehand_contracts").rglob("*"))
    paths.append(root / "integrations" / "__init__.py")
    paths.extend(root / name for name in CORE_TEXT_FILES)
    for path in sorted(
        path for path in paths if path.is_file() and "__pycache__" not in path.parts
    ):
        digest.update(str(path.relative_to(root)).encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def build_mirror_arguments(root, environment):
    """启动命令在新终端运行，读不到 start.sh 的环境：环境变量优先，其次 start.local.env。"""
    name = environment.get(BUILD_MIRROR_VARIABLE)
    local_env = root / "start.local.env"
    if name is None and local_env.is_file():
        match = re.search(
            rf"^\s*(?:export\s+)?{BUILD_MIRROR_VARIABLE}=[\"']?(\w*)[\"']?\s*$",
            local_env.read_text(),
            re.MULTILINE,
        )
        name = match.group(1) if match else None
    name = name or "china"
    if name not in BUILD_MIRRORS:
        raise ValueError(f"{BUILD_MIRROR_VARIABLE} 只能是 china 或 official。")
    return [
        argument
        for key, value in BUILD_MIRRORS[name].items()
        for argument in ("--build-arg", f"{key}={value}")
    ]


def prepare_agent_image(root, state_directory, *, update=False):
    """所有 Agent 共用同一镜像；构建锁跨项目、跨 Agent，等待后重新检查摘要。"""
    descriptor = os.open(
        state_directory / "agents-image.build.lock",
        os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW,
        0o600,
    )
    with os.fdopen(descriptor, "w") as build_lock:
        fcntl.flock(build_lock, fcntl.LOCK_EX)
        source_digest = agent_build_digest(root)
        try:
            installed_digest = (
                checked(
                    [
                        "docker",
                        "image",
                        "inspect",
                        "--format",
                        '{{index .Config.Labels "slatehand.agent.source"}}',
                        AGENT_IMAGE,
                    ]
                )
                .decode()
                .strip()
            )
        except ValueError:
            installed_digest = ""
        if not update and installed_digest == source_digest:
            print("正在复用通用 Agent 镜像……", flush=True)
            return AGENT_IMAGE
        mirror_arguments = build_mirror_arguments(root, os.environ)
        print(
            "正在构建通用 Agent 镜像（Pi、Codex、AGY、Kimi、DeepSeek、Grok、Claude Code）……",
            flush=True,
        )
        # 依赖安装层先于源码 COPY；普通源码变化复用依赖，显式更新才重新下载 latest。
        with tempfile.TemporaryDirectory(prefix="slatehand-agents-build-") as temporary:
            context = Path(temporary)
            prepare_build_context(root, context)
            try:
                checked(
                    [
                        "docker",
                        "build",
                        *(["--no-cache"] if update else []),
                        *mirror_arguments,
                        "--label",
                        f"slatehand.agent.source={source_digest}",
                        "-t",
                        AGENT_IMAGE,
                        str(context),
                    ]
                )
            except ValueError:
                raise ValueError(
                    "Agent 镜像构建失败。请确认 Docker 已运行；"
                    "如果是软件源问题，可在 start.local.env 设置 "
                    f"{BUILD_MIRROR_VARIABLE}=official 改用官方源后重试。"
                ) from None
    return AGENT_IMAGE


_PROFILE_DIRECTORIES = {
    "pi": "/pi",
    "codex": "/codex",
    "agy": "/agy",
    "kimi": "/kimi-code",
    "dsh": "/dsh",
    "grok": "/grok",
    "claude": "/claude",
}
_CONTAINER_SECURITY = [
    "--read-only",
    "--cap-drop=ALL",
    "--security-opt=no-new-privileges",
    "--user",
    "10002:10002",
]


def volume_mount(volume, target):
    return f"type=volume,source={volume},target={target}"


def prepare_workspace(image, volume, connection=None):
    checked(["docker", "volume", "create", volume])
    code = "import os; os.chown('/workspace',10002,10002)"
    if connection is not None:
        code += (
            "; import sys; from pathlib import Path; "
            "p=Path('/workspace/connection.json'); t=p.with_name(p.name+'.'+os.urandom(6).hex()); "
            "t.write_bytes(sys.stdin.buffer.read()); os.chmod(t,0o600); os.chown(t,10002,10002); "
            "os.replace(t,p)"
        )
    else:
        # Docker may repopulate an empty volume on its next mount, resetting its owner.
        code += (
            "; from pathlib import Path; p=Path('/workspace/.shell'); "
            "p.mkdir(mode=0o700,exist_ok=True); assert not p.is_symlink(); "
            "os.chmod(p,0o700,follow_symlinks=False); "
            "os.chown(p,10002,10002,follow_symlinks=False)"
        )
    checked(
        [
            "docker",
            "run",
            "--rm",
            "-i",
            "--network",
            "none",
            "--user",
            "0:0",
            "--mount",
            volume_mount(volume, "/workspace"),
            image,
            "python",
            "-c",
            code,
        ],
        **({"input": json.dumps(connection).encode()} if connection is not None else {}),
    )


def prepare_profile(image, agent):
    volume = f"slatehand-native-{agent}-profile"
    target = _PROFILE_DIRECTORIES[agent]
    checked(["docker", "volume", "create", volume])
    profile = {}
    if agent in {"pi", "codex"}:
        names = (
            ("auth.json",) if agent == "codex" else ("auth.json", "models.json", "settings.json")
        )
        env_name = "CODEX_HOME" if agent == "codex" else "PI_CODING_AGENT_DIR"
        default = Path.home() / (".codex" if agent == "codex" else ".pi/agent")
        profile_root = Path(os.environ.get(env_name, str(default))).expanduser()
        for name in names:
            source = profile_root / name
            if source.is_file():
                value = json.loads(source.read_text())
                if not isinstance(value, dict):
                    raise ValueError(f"{AGENT_LABELS[agent]} 配置格式不正确，请检查配置后重试。")
                profile[name] = value
    checked(
        [
            "docker",
            "run",
            "--rm",
            "-i",
            "--network",
            "none",
            "--user",
            "0:0",
            "--mount",
            volume_mount(volume, target),
            image,
            "python",
            "-c",
            "import json,os,sys;from pathlib import Path;"
            f"root=Path({target!r}); data=json.load(sys.stdin);"
            "[((root/n).write_text(json.dumps(v)),os.chmod(root/n,0o600),"
            "os.chown(root/n,10002,10002)) "
            "for n,v in data.items() if not (root/'.initialized').exists()];"
            "(root/'.initialized').touch();os.chmod(root,0o700);os.chown(root,10002,10002)",
        ],
        input=json.dumps(profile).encode(),
    )
    return volume_mount(volume, target)


def interactive_container(name, network):
    return [
        "docker",
        "run",
        "--rm",
        "-it",
        "--name",
        name,
        *_CONTAINER_SECURITY,
        "--network",
        network,
        "--tmpfs",
        "/tmp:rw,mode=1777",
        "--env",
        "HTTPS_PROXY",
    ]


def prepare_dsh_web(image, network, container, proxy):
    with socket.socket() as port_socket:
        port_socket.bind(("127.0.0.1", 0))
        port = port_socket.getsockname()[1]
    checked(
        [
            "docker",
            "create",
            "--name",
            proxy,
            *_CONTAINER_SECURITY,
            "--network",
            "bridge",
            "--publish",
            f"127.0.0.1:{port}:3081",
            image,
            "socat",
            "TCP-LISTEN:3081,fork,reuseaddr,bind=0.0.0.0",
            f"TCP:{container}:3081",
        ]
    )
    checked(["docker", "network", "connect", network, proxy])
    checked(["docker", "start", proxy])
    return port


def run_agent(image, network, environment, connection, scope_key, debug, agent, arguments):
    # Only a foreground request starts the selected Agent and grants its existing workspace/profile.
    volume = f"slatehand-{agent}-{scope_key}"
    prepare_workspace(image, volume, connection)
    profile = prepare_profile(image, agent)
    container = network + "-agent-" + secrets.token_hex(4)
    web_proxy = None
    environment = dict(environment)
    dsh_port = None
    try:
        if agent == "dsh" and arguments not in (["--help"], ["-h"], ["--version"]):
            web_proxy = container + "-web"
            dsh_port = prepare_dsh_web(image, network, container, web_proxy)
            environment["SLATEHAND_DSH_HOST_PORT"] = str(dsh_port)
        command = [
            *interactive_container(container, network),
            *(["--env", "SLATEHAND_DSH_HOST_PORT"] if dsh_port is not None else []),
            "--mount",
            volume_mount(volume, "/workspace"),
            "--mount",
            profile,
            image,
            "python",
            "/app/client.py",
            "start",
            agent,
            *(["--debug"] if debug else []),
            "--",
            *arguments,
        ]
        if dsh_port is not None:
            print(f"DeepSeek Harness 将在浏览器打开：http://127.0.0.1:{dsh_port}", flush=True)
        return run_interactive(
            command,
            env=environment,
            container=container,
            agent=agent,
            ready_url=f"http://127.0.0.1:{dsh_port}" if dsh_port is not None else None,
        )
    finally:
        subprocess.run(["docker", "rm", "-f", container], capture_output=True)
        if web_proxy is not None:
            subprocess.run(["docker", "rm", "-f", web_proxy], capture_output=True)


def main():
    parser = argparse.ArgumentParser(description="进入 Slatehand 隔离容器")
    parser.add_argument("--socket", type=Path, required=True)
    parser.add_argument("--core-port", type=int, default=8765)
    parser.add_argument("--project")
    parser.add_argument("--playground", action="store_true")
    # Historical copied commands still enter the same shell.
    parser.add_argument("--agent", choices=AGENT_LABELS, help=argparse.SUPPRESS)
    parser.add_argument("--open-browser", action="store_true")
    parser.add_argument(
        "--update-agents", action="store_true", help="更新通用镜像中的全部 Agent 至 latest"
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="调试模式：要求 Agent 以第一优先级主动汇报 Core 的错误与不合理设计",
    )
    args = parser.parse_args()
    try:
        if args.open_browser:
            browser(args.socket)
            return
        if bool(args.project) == bool(args.playground) or (
            args.project is not None and not re.fullmatch(r"[0-9a-f]{32}", args.project)
        ):
            raise ValueError("请从项目页面或 Playground 页面重新复制启动命令。")
        scope_key = args.project if not args.playground else "playground"
        if not 1 <= args.core_port <= 65535:
            raise ValueError("服务端口不合法。")
        if not shutil.which("docker"):
            raise ValueError("请先安装并打开 Docker Desktop，再粘贴同一条命令。")
        proxy_port = effective_host_proxy_port(os.environ)
        checked(["docker", "info"])
        root = Path(__file__).resolve().parents[2]
        image = prepare_agent_image(root, args.socket.parent, update=args.update_agents)
        connection = control(
            args.socket,
            {"action": "connect_playground"}
            if args.playground
            else {"action": "connect", "project_id": args.project},
        )
        connection["origin"] = "http://gateway:8080"
        volume = "slatehand-shell-" + scope_key
        prepare_workspace(image, volume)
        network = "slatehand-shell-" + secrets.token_hex(8)
        gateway = network + "-gateway"
        shell_container = network + "-terminal"
        nonce = secrets.token_hex(16)
        environment = {
            **os.environ,
            "CORE_PORT": str(args.core_port),
            "GATEWAY_TOKEN": secrets.token_urlsafe(32),
            "SLATEHAND_SHELL_NONCE": nonce,
        }
        environment.pop("SLATEHAND_HOST_PROXY_PORT", None)
        environment.pop("PROJECT_ID", None)
        environment.pop("SLATEHAND_SCOPE", None)
        if proxy_port is not None:
            environment["SLATEHAND_HOST_PROXY_PORT"] = proxy_port
        if args.playground:
            environment["SLATEHAND_SCOPE"] = "playground"
        else:
            environment["PROJECT_ID"] = args.project
        environment["HTTPS_PROXY"] = "http://pi:" + environment["GATEWAY_TOKEN"] + "@gateway:8080"
        checked(["docker", "network", "create", "--internal", network])
        previous_handlers = {}
        if threading.current_thread() is threading.main_thread():
            handled_signals = [
                sig for sig in (signal.SIGTERM, getattr(signal, "SIGHUP", None)) if sig is not None
            ]

            def handle_termination(signum, _frame):
                for sig in handled_signals:
                    signal.signal(sig, signal.SIG_IGN)
                raise SystemExit(128 + signum)

            for sig in handled_signals:
                previous_handlers[sig] = signal.signal(sig, handle_termination)
        try:
            checked(
                [
                    "docker",
                    "run",
                    "-d",
                    "--name",
                    gateway,
                    *_CONTAINER_SECURITY,
                    "--env",
                    "CORE_PORT",
                    "--env",
                    "SLATEHAND_SCOPE" if args.playground else "PROJECT_ID",
                    "--env",
                    "GATEWAY_TOKEN",
                    *(["--env", "SLATEHAND_HOST_PROXY_PORT"] if proxy_port is not None else []),
                    image,
                    "python",
                    "/app/gateway.py",
                ],
                env=environment,
            )
            checked(["docker", "network", "connect", "--alias", "gateway", network, gateway])

            def launch_agent(agent, arguments):
                return run_agent(
                    image,
                    network,
                    environment,
                    connection,
                    scope_key,
                    args.debug,
                    agent,
                    arguments,
                )

            shell_command = [
                *interactive_container(shell_container, network),
                "--env",
                "SLATEHAND_SHELL_NONCE",
                "--mount",
                volume_mount(volume, "/workspace"),
                image,
                "python",
                "/app/shell_session.py",
                "entry",
                scope_key,
            ]
            if sys.platform == "darwin":
                print("在 Agent 中可按 Ctrl+V 粘贴图片。", flush=True)
            raise SystemExit(
                run_interactive(
                    shell_command,
                    env=environment,
                    container=shell_container,
                    shell_nonce=nonce,
                    launch_agent=launch_agent,
                )
            )
        finally:
            try:
                subprocess.run(["docker", "rm", "-f", shell_container], capture_output=True)
                subprocess.run(["docker", "rm", "-f", gateway], capture_output=True)
                subprocess.run(["docker", "network", "rm", network], capture_output=True)
            finally:
                for sig, previous in previous_handlers.items():
                    signal.signal(sig, previous)
    except KeyboardInterrupt:
        print("已关闭 Slatehand 容器，会话和工作区保留。")
        raise SystemExit(130) from None
    except (OSError, ValueError) as exc:
        print(str(exc))
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
