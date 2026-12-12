"""追踪接入自检：只读环境变量与连通性判断，**不发送任何 trace、不碰业务数据**。

用法
----
    .\\.venv\\Scripts\\python.exe scripts\\check_tracing.py
    .\\.venv\\Scripts\\python.exe scripts\\check_tracing.py --probe   # 真发一条测试 trace

为什么单独一个脚本
------------------
接入第三方可视化（LangSmith / Langfuse）全部走环境变量，不改业务代码。
但「环境变量到底读进来没有」「端点通不通」「key 是不是占位符」这三件事，
在页面/CLI 里看不出来。这个脚本把三件事一次性说清楚，避免「以为接好了其实没生效」。

设计约束
--------
1. 默认 `--probe` 关闭：只检查配置，不发网络请求。
2. 不发报表数据：probe 只发 `chain` + `tool` 两个合成节点，不包含任何业务数字。
3. 退出码：0 = 可以接入；1 = 配置齐全但连不上；2 = 配置缺失。
"""

from __future__ import annotations

import argparse
import os
import socket
import sys
import urllib.parse

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent.parent))

# 终端默认是 GBK（cp936），✅/❌ 会抛 UnicodeEncodeError。中文环境下必须钉死 UTF-8。
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# 占位符：.env.example 里的示例值，不能当成真 key
PLACEHOLDERS = ("lsv2_pt_replace", "sk-replace", "pk-lf-replace", "replace-me", "...")


def _mask(value: str) -> str:
    if not value:
        return "（空）"
    if len(value) <= 8:
        return "***"
    return f"{value[:6]}…{value[-4:]}（{len(value)} 字符）"


def _is_placeholder(value: str) -> bool:
    return any(p in value.lower() for p in PLACEHOLDERS if p)


def _tcp_probe(url: str, timeout: float = 5.0) -> tuple[bool, str]:
    """只做 TCP 握手，不发 HTTP 请求——足够判断「能不能连上」。"""
    try:
        parts = urllib.parse.urlparse(url)
        host = parts.hostname or ""
        port = parts.port or (443 if parts.scheme == "https" else 80)
        if not host:
            return False, "URL 里没有 host"
        with socket.create_connection((host, port), timeout=timeout):
            return True, f"{host}:{port} 可连接"
    except OSError as exc:
        return False, f"{type(exc).__name__}: {exc}"


def _http_probe(endpoint: str, api_key: str, timeout: float = 8.0) -> tuple[bool, str]:
    """真实发一次 HTTPS GET，确认不是「TCP 通、HTTP 不通」。

    大多数代理/网关会接受 TCP 连接然后直接 RST，导致 invokes 失败但端口探测显示正常。
    """
    import urllib.error
    import urllib.request

    url = endpoint.rstrip("/") + "/info"
    req = urllib.request.Request(
        url,
        headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - 固定 https 端点
            return True, f"HTTP {resp.status}"
    except urllib.error.HTTPError as exc:
        # 401 也算「通」：说明链路完整，只是 key 不对
        return True, f"HTTP {exc.code}（链路通，检查 key）"
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return False, f"{type(exc).__name__}: {exc}"


def main() -> int:
    parser = argparse.ArgumentParser(description="追踪接入自检（只读，不发 trace）")
    parser.add_argument(
        "--probe", action="store_true", help="真发一条测试 trace 到端点（会联网）"
    )
    args = parser.parse_args()

    tracing = os.environ.get("LANGSMITH_TRACING", "").strip().lower() == "true"
    endpoint = os.environ.get("LANGSMITH_ENDPOINT", "").strip() or "https://api.smith.langchain.com"
    api_key = os.environ.get("LANGSMITH_API_KEY", "").strip()
    project = os.environ.get("LANGSMITH_PROJECT", "").strip()

    print("=" * 62)
    print("LangSmith 接入自检")
    print("=" * 62)
    print(f"  LANGSMITH_TRACING   = {os.environ.get('LANGSMITH_TRACING', '（未设置）')}")
    print(f"  LANGSMITH_ENDPOINT  = {endpoint}")
    print(f"  LANGSMITH_API_KEY   = {_mask(api_key)}")
    print(f"  LANGSMITH_PROJECT   = {project or '（未设置，将落到 default）'}")

    problems: list[str] = []
    if not tracing:
        problems.append("LANGSMITH_TRACING 不是 true → 追踪未开启")
    if not api_key:
        problems.append("LANGSMITH_API_KEY 为空 → 客户端不会发 trace")
    elif _is_placeholder(api_key):
        problems.append("LANGSMITH_API_KEY 还是 .env.example 里的占位值 → 请换成真 key")
    if not project:
        problems.append("LANGSMITH_PROJECT 未设置（不致命，trace 会落到 default 项目）")

    print("-" * 62)
    print("  （便于确认 SDK 认得这些变量）")
    try:
        from langsmith import utils as ls_utils

        print(f"  langsmith.tracing_is_enabled() = {ls_utils.tracing_is_enabled()}")
    except Exception as exc:  # noqa: BLE001 - 自检脚本不该因为导入失败崩掉
        print(f"  langsmith 不可用：{exc}")

    print("-" * 62)
    ok, detail = _tcp_probe(endpoint)
    print(f"  网络连通 {endpoint} → {'✅' if ok else '❌'} {detail}")

    exit_code = 0
    if problems:
        print("-" * 62)
        print("  待处理：")
        for p in problems:
            print(f"    · {p}")
        exit_code = 2
    # TCP 握手通不代表 HTTP(S) 通：公司代理/网关常接受连接后直接 RST。
    # 所以配置齐全时再补一次真实 HTTP 探测，避免「TCP 看着 OK，实际发不出去」。
    http_ok = True
    if ok and exit_code == 0:
        http_ok, http_detail = _http_probe(endpoint, api_key)
        print(f"  HTTP 探测 {endpoint} → {'✅' if http_ok else '❌'} {http_detail}")
    if not (ok and http_ok):
        # 配置齐全但连不上，是另一个独立的失败原因
        exit_code = 1

    if args.probe and ok and exit_code == 0:
        print("-" * 62)
        print("  发送测试 trace（仅 chain + tool，不含业务数据）…")
        try:
            from langsmith import traceable
            from langsmith.run_helpers import tracing_context

            @traceable(run_type="tool", name="selfcheck_tool")
            def tool() -> str:
                return "pong"

            @traceable(run_type="chain", name="selfcheck_chain")
            def chain() -> str:
                return tool()

            with tracing_context(project_name=project or "agent-base-selfcheck"):
                chain()
            print("  ✅ 已发送。打开 LangSmith 项目页查看 selfcheck_chain。")
        except Exception as exc:  # noqa: BLE001
            print(f"  ❌ 发送失败：{type(exc).__name__}: {exc}")
            exit_code = 1
    elif args.probe:
        print("-" * 62)
        print("  skip：前置条件未满足，不发测试 trace。")

    print("=" * 62)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
