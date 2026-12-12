#!/usr/bin/env python3
"""用 curl 直接从镜像索引抓取 wheel（绕开 pip）。

为什么需要这个
--------------
实测 pip download 对某些小包会长时间无响应（超时 420s 仍无产出），
而同一个 URL 用 curl 几秒就能下完。所以对失败的包用 curl 直取。

做法：
1. 从 `simple/<包>/` 索引页里找到 `== 版本` 对应的 .whl 链接；
2. curl 下载到 wheels/；
3. 校验文件是合法 zip（wheel 就是 zip）。
"""

from __future__ import annotations

import html
import re
import subprocess
import sys
import zipfile
from pathlib import Path

MIRRORS = [
    "https://pypi.tuna.tsinghua.edu.cn/simple",
    "https://mirrors.ustc.edu.cn/pypi/simple",
    "https://mirrors.aliyun.com/pypi/simple",
]
ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "wheels"


def fetch_index(pkg: str) -> str:
    for mirror in MIRRORS:
        url = f"{mirror}/{pkg}/"
        proc = subprocess.run(
            ["curl.exe", "-sSL", "-m", "60", url],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if proc.returncode == 0 and proc.stdout:
            return proc.stdout
    return ""


def pick_wheel(index_html: str, pkg: str, version: str) -> str | None:
    """从未转义的索引页里挑选匹配版本与当前平台的 wheel。"""
    text = html.unescape(index_html)
    # 链接形如 .../click-8.5.1-py3-none-any.whl#sha256=...
    pat = re.compile(
        rf'href="([^"]*?/{re.escape(pkg)}-{re.escape(version)}-[^"#]*?\.whl)',
        re.IGNORECASE,
    )
    urls = pat.findall(text)
    if not urls:
        return None

    # 优先纯 Python（py3-none-any）或 win_amd64 的 cp312
    def rank(u: str) -> int:
        low = u.lower()
        if "py3-none-any" in low:
            return 0
        if "win_amd64" in low and "cp312" in low:
            return 1
        if "win_amd64" in low:
            return 2
        return 9

    urls.sort(key=rank)
    return urls[0]


def download(url: str, dest: Path) -> bool:
    for mirror in MIRRORS:
        # 索引里的链接可能指向原镜像，换镜像时保留路径部分
        candidate = url if url.startswith("http") else mirror + url
        proc = subprocess.run(
            ["curl.exe", "-sSL", "-m", "120", "-o", str(dest), candidate],
            capture_output=True,
            text=True,
        )
        if proc.returncode == 0 and dest.exists() and dest.stat().st_size > 1000:
            # wheel 必须是合法 zip
            try:
                with zipfile.ZipFile(dest) as zf:
                    if zf.namelist():
                        return True
            except zipfile.BadZipFile:
                pass
            dest.unlink(missing_ok=True)
    return False


def main() -> None:
    if len(sys.argv) < 2:
        print("用法: python scripts/curl_wheels.py 'click==8.5.1' ['jinja2==3.1.6' ...]")
        raise SystemExit(2)

    OUT.mkdir(parents=True, exist_ok=True)
    failed: list[str] = []

    for spec in sys.argv[1:]:
        if "==" not in spec:
            print(f"跳过（需写成 包==版本）：{spec}")
            continue
        pkg, _, version = spec.partition("==")
        norm = pkg.lower().replace("-", "_")

        index = fetch_index(norm)
        if not index:
            print(f"  FAIL {spec}  索引获取失败")
            failed.append(spec)
            continue

        url = pick_wheel(index, norm, version)
        if not url:
            print(f"  FAIL {spec}  索引里找不到该版本的 wheel")
            failed.append(spec)
            continue

        filename = url.rsplit("/", 1)[-1].split("#")[0]
        dest = OUT / filename
        if dest.exists() and dest.stat().st_size > 1000:
            print(f"  SKIP {spec}  已存在")
            continue

        if download(url, dest):
            print(f"  OK   {spec}  {filename}  {dest.stat().st_size // 1024} KB")
        else:
            print(f"  FAIL {spec}  下载或校验失败")
            failed.append(spec)

    total = len(list(OUT.glob("*.whl")))
    print(f"\nwheels/ 共 {total} 个文件")
    if failed:
        print("失败：", failed)
        raise SystemExit(1)


if __name__ == "__main__":
    main()