"""不依赖任何第三方库，从 docx 的 XML 中提取文本与表格。

只用标准库（zipfile + xml.etree），保证在任何 venv 里都能跑通。
只读，不修改原文件。
"""

from __future__ import annotations

import sys
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def para_text(p: ET.Element) -> str:
    parts: list[str] = []
    for node in p.iter():
        if node.tag == f"{W}t":
            parts.append(node.text or "")
        elif node.tag == f"{W}tab":
            parts.append("\t")
        elif node.tag == f"{W}br":
            parts.append("\n")
    return "".join(parts).strip()


def style_of(p: ET.Element) -> str:
    ppr = p.find(f"{W}pPr")
    if ppr is None:
        return ""
    st = ppr.find(f"{W}pStyle")
    if st is None:
        return ""
    return st.get(f"{W}val", "") or ""


def dump(path: Path) -> str:
    with zipfile.ZipFile(path) as zf:
        xml = zf.read("word/document.xml")
    root = ET.fromstring(xml)
    body = root.find(f"{W}body")
    out: list[str] = []
    if body is None:
        return "(空文档)"

    for child in body:
        if child.tag == f"{W}p":
            text = para_text(child)
            if text:
                style = style_of(child)
                out.append(f"[{style}] {text}" if style else text)
        elif child.tag == f"{W}tbl":
            out.append("=== TABLE ===")
            for row in child.findall(f"{W}tr"):
                cells = []
                for cell in row.findall(f"{W}tc"):
                    texts = [para_text(p) for p in cell.findall(f"{W}p")]
                    cells.append(" / ".join(t for t in texts if t))
                out.append(" | ".join(cells))
            out.append("=== END TABLE ===")
    return "\n".join(out)


if __name__ == "__main__":
    print(dump(Path(sys.argv[1])))
