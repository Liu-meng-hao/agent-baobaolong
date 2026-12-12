"""不依赖 openpyxl 的情况下查看 xlsx 结构？——需要 openpyxl，先检测可用性。

实际上本项目 venv 里已装了 openpyxl（数据层依赖），这里直接用它做结构分析。
只读，不修改原文件。
"""

from __future__ import annotations

import sys
from pathlib import Path

import openpyxl


def dump_sheet(path: Path, max_rows: int = 12) -> None:
    wb = openpyxl.load_workbook(path, data_only=True)
    print(f"文件: {path.name}")
    print(f"工作表: {wb.sheetnames}\n")

    for name in wb.sheetnames:
        ws = wb[name]
        print(f"=== 工作表 [{name}]  行数={ws.max_row}  列数={ws.max_column} ===")
        rows = list(ws.iter_rows(min_row=1, max_row=min(max_rows, ws.max_row), values_only=True))
        for i, row in enumerate(rows, start=1):
            cells = ["" if v is None else str(v) for v in row]
            line = " | ".join(cells)
            print(f"  {i:3d}: {line[:200]}")
        print()


if __name__ == "__main__":
    for p in sys.argv[1:]:
        dump_sheet(Path(p))
        print("-" * 70)
