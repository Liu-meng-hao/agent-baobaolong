#!/usr/bin/env python3
"""逐个下载全部依赖 wheel（现场断网兜底）。

为什么不用 `pip download -r requirements.lock`
--------------------------------------------
实测这条路会卡死：108 个包一次性解析时 pip 长时间占满 CPU 且零产出。
而**单包下载只要 1.9 秒**。

所以改成逐包独立进程：每个包一次 pip 调用，互不影响，
某包失败不会拖垮整批，进度可见，可断点续传。
"""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

MIRROR = "https://pypi.tuna.tsinghua.edu.cn/simple"
ROOT = Path(__file__).resolve().parent.parent
VENV_PY = ROOT / ".venv" / "Scripts" / "python.exe"
OUT = ROOT / "wheels"


def download_one(spec: str, timeout: int = 180) -> tuple[bool, str]:
    cmd = [
        str(VENV_PY),
        "-m",
        "pip",
        "download",
        "-d",
        str(OUT),
        spec,
        "--index-url",
        MIRROR,
        "--only-binary=:all:",
        "--no-deps",
        "--no-input",
        "--progress-bar",
        "off",
        "--disable-pip-version-check",
    ]
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout, encoding="utf-8", errors="replace"
        )
    except subprocess.TimeoutExpired:
        return False, "超时"

    if proc.returncode == 0 or "already been downloaded" in (proc.stdout or "") + (proc.stderr or ""):
        return True, ""
    tail = ((proc.stderr or "") + (proc.stdout or "")).strip().splitlines()
    return False, tail[-1] if tail else "未知错误"


def main() -> None:
    lock = ROOT / "requirements.lock"
    if not lock.exists():
        print("缺少 requirements.lock，先跑 scripts/fetch_wheels.py 的 freeze 步骤", file=sys.stderr)
        raise SystemExit(1)

    specs = [
        ln.strip()
        for ln in lock.read_text(encoding="utf-8").splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    ]
    OUT.mkdir(parents=True, exist_ok=True)

    print(f"共 {len(specs)} 个包，逐包下载到 {OUT.name}/")
    ok = failed = 0
    failures: list[tuple[str, str]] = []
    started = time.perf_counter()

    for i, spec in enumerate(specs, 1):
        name = spec.split("==")[0]
        success, err = download_one(spec)
        if success:
            ok += 1
            print(f"  [{i:3d}/{len(specs)}] OK   {name}")
        else:
            failed += 1
            failures.append((spec, err))
            print(f"  [{i:3d}/{len(specs)}] FAIL {name}  ({err})")

    elapsed = time.perf_counter() - started
    wheels = list(OUT.glob("*.whl"))
    total_mb = sum(w.stat().st_size for w in wheels) / 1024 / 1024

    print(f"\n完成：{ok} 成功 / {failed} 失败，耗时 {elapsed:.0f}s")
    print(f"wheel 文件 {len(wheels)} 个，合计 {total_mb:.1f} MB")

    if failures:
        print("\n失败的包（可重跑本脚本补齐）：")
        for spec, err in failures:
            print(f"  {spec}  —— {err}")
        raise SystemExit(1)

    print("\n现场离线安装：")
    print("  python -m pip install --no-index --find-links wheels -r requirements.lock")


if __name__ == "__main__":
    main()