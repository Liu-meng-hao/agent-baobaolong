"""以模块方式启动：python -m mcp_server.semantic_server [--transport stdio|http]"""

from __future__ import annotations

import argparse

from mcp_server.semantic_server import run


def main() -> None:
    ap = argparse.ArgumentParser(description="Agent Base 语义层 MCP 服务端")
    ap.add_argument(
        "--transport",
        default="stdio",
        choices=["stdio", "http", "sse"],
        help="传输方式；http 对应 streamable-http",
    )
    ap.add_argument("--role", default="manager", help="服务端身份角色")
    ap.add_argument("--port", type=int, default=9100, help="http/sse 端口")
    args = ap.parse_args()
    run(transport=args.transport, role_id=args.role, port=args.port)


if __name__ == "__main__":
    main()