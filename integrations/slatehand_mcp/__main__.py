"""启动 stdio adapter；启动配置不成为模型工具参数。"""

import argparse
import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory

from mcp.server.stdio import stdio_server

from .app import create_playground_server, create_server
from .bridge import CoreBridge


def main():
    parser = argparse.ArgumentParser(description="Slatehand 受限 MCP stdio adapter")
    parser.add_argument("--core-origin", required=True)
    parser.add_argument("--token-file", type=Path, required=True)
    parser.add_argument("--scope", choices=["project", "playground"], default="project")
    parser.add_argument(
        "--media-directory",
        type=Path,
        help="原文件副本的固定父目录；默认使用仅在 MCP 进程存续期间有效的私有临时目录。",
    )
    parser.add_argument(
        "--proposal-directory",
        type=Path,
        default=Path("/workspace/proposals"),
        help="项目 Agent 大型 proposal 的固定工作区目录。",
    )
    parser.add_argument(
        "--debug", action="store_true", help="在 instructions 最前面注入调试模式提示词。"
    )
    parser.add_argument(
        "--flat-tool-schemas",
        action="store_true",
        help="为不接受顶层 oneOf 的客户端发布扁平 schema，条件写入工具说明。",
    )
    args = parser.parse_args()
    try:
        bridge = CoreBridge(args.core_origin, args.token_file)
    except ValueError as exc:
        parser.error(str(exc))

    async def serve(media_directory: Path):
        settings = {
            "media_directory": media_directory,
            "debug": args.debug,
            "flat_tool_schemas": args.flat_tool_schemas,
        }
        if args.scope == "playground":
            server = create_playground_server(bridge, **settings)
        else:
            server = create_server(bridge, proposal_directory=args.proposal_directory, **settings)
        async with stdio_server() as (reader, writer):
            await server.run(reader, writer, server.create_initialization_options())

    if args.media_directory is not None:
        asyncio.run(serve(args.media_directory.resolve()))
    else:
        with TemporaryDirectory(prefix="slatehand-review-") as directory:
            asyncio.run(serve(Path(directory)))


if __name__ == "__main__":
    main()
