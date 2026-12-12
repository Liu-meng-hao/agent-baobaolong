#!/usr/bin/env python3
"""下载全部依赖 wheel 到本地，供现场断网安装。

为什么必须做
------------
现场网络不可控：可能限速、可能被墙、可能直接断。
底座再好，装不上依赖就开不了工。

策略
----
1. 从**已装好的** venv 里导出精确版本（`pip freeze`），保证离线包与验证过的版本一致；
2. 用镜像源下载 wheel 到 `wheels/`；
3. 现场用 `--no-index --find-links wheels/` 安装，完全不访问网络。

用法
----
    python scripts/fetch_wheels.py                 # 下载到 wheels/
    python scripts/fetch_wheels.py --dir wheels    # 指定目录
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

MIRROR = "https://pypi.tuna.tsinghua.edu.cn/simple"
ROOT = Path(__file__).resolve().parent.parent
VENV_PY = ROOT / ".venv" / "Scripts" / "python.exe"


def freeze() -> str:
    """导出当前 venv 的精确版本。"""
    out = subprocess.run(
        [str(VENV_PY), "-m", "pip", "freeze"],
        capture_output=True,
        text=True,
        check=True,
        encoding="utf-8",
    )
    return out.stdout


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default="wheels", help="wheel 输出目录")
    ap.add_argument("--mirror", default=MIRROR, help="镜像源")
    args = ap.parse_args()

    out_dir = ROOT / args.dir
    out_dir.mkdir(parents=True, exist_ok=True)

    req = freeze()
    req_file = ROOT / "requirements.lock"
    req_file.write_text(req, encoding="utf-8")
    lines = [ln for ln in req.splitlines() if ln.strip() and not ln.startswith("#")]
    print(f"锁定 {len(lines)} 个包 → {req_file.name}")

    cmd = [
        str(VENV_PY),
        "-m",
        "pip",
        "download",
        "-d",
        str(out_dir),
        "-r",
        str(req_file),
        "--index-url",
        args.mirror,
        "--only-binary=:all:",
        "--no-input",
    ]
    print("开始下载 wheel（约 280 MB，视网络 3–10 分钟）…")
    proc = subprocess.run(cmd, check=False)
    if proc.returncode != 0:
        print("下载失败。检查网络或换镜像源后重试。", file=sys.stderr)
        raise SystemExit(proc.returncode)

    wheels = sorted(out_dir.glob("*.whl"))
    total = sum(w.stat().st_size for w in wheels)
    print(f"\n完成：{len(wheels)} 个 wheel，合计 {total / 1024 / 1024:.1f} MB")
    print(f"目录：{out_dir}")
    print("\n现场安装命令（不访问网络）：")
    print(f"  python -m pip install --no-index --find-links {args.dir} -r requirements.lock")


if __name__ == "__main__":
    main()