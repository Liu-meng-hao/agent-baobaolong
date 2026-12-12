"""回查 LangSmith 项目里是否真的落盘了 trace（只读，不发业务数据）。

用法
----
    $env:LANGSMITH_API_KEY="..."   # 或已写进 .env
    python scripts\\verify_langsmith.py
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def main() -> int:
    from langsmith import Client

    project = os.environ.get("LANGSMITH_PROJECT", "yubei-agent-base")
    client = Client()

    # 1) 确认项目存在
    try:
        projects = client.list_projects()
        names = []
        for p in projects:
            name = getattr(p, "name", None) or (p.get("name") if isinstance(p, dict) else None)
            if name:
                names.append(name)
        print(f"项目列表（前 20）：{names[:20]}")
    except Exception as exc:  # noqa: BLE001
        print(f"列项目失败：{type(exc).__name__}: {exc}")

    # 2) 拉最近 20 条 trace，看 selfcheck / ask 有没有落进来
    try:
        runs = list(client.list_runs(project_name=project, limit=20))
    except Exception as exc:  # noqa: BLE001
        print(f"拉取 {project} 失败：{type(exc).__name__}: {exc}")
        return 1

    print(f"项目 {project} 最近 runs：{len(runs)} 条")
    for r in runs[:20]:
        name = getattr(r, "name", "?")
        rtype = getattr(r, "run_type", "?")
        status = getattr(r, "status", "?")
        print(f"  · {name:32} {rtype:10} {status}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
