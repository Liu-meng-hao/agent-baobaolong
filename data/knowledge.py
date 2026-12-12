"""制度知识库：把口径文档切成可引用的条款（P2）。

为什么要有这一层
---------------
指标 YAML 里的 `rule_doc` 是「人写的一行摘要」，而制度原文在 docx 里。
评审问「合格率怎么算」时，只回一句摘要没有说服力；能给出
「《生产指标口径》KN-01 v2 §1.2」+ 原文，才算「有出处」。

三条设计约束
-----------
1. **停用版默认不检索**：素材里 `KN-01 v1（已停用）` 与 v2 同时存在，
   拿停用口径回答比说「没查到」更糟。`status: historical` 的文档默认排除，
   只有显式 `include_historical=True` 才出现在结果里，且带「已停用」标记。
2. **条款级引用**：按 `1.2 两项指标` 这样的编号切块，引用键是 `KN-01.1.2`，
   与报表脚注里的 `[KN-01.1.3]` 对得上。
3. **不引新依赖**：docx 就是 zip + XML，用标准库解析，离线现场也能跑。
"""

from __future__ import annotations

import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from core.logging import get_logger

log = get_logger("data.knowledge")

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_SECTION = re.compile(r"^(\d+(?:\.\d+)+)\s*[、. ]?\s*(.*)$")
_MD_HEADING = re.compile(r"^#{1,4}\s+(.+)$")
_DOC_CODE = re.compile(r"^(KN-\d+)")
_VERSION = re.compile(r"_v(\d+)")
_PUNCT = re.compile(r"[\s，。；：、,.;:!?？！“”\"'（）()《》【】\-—_/]+")

STATUS_LABEL = {"current": "现行", "historical": "已停用"}


@dataclass
class Clause:
    """一条可独立引用的制度条款。"""

    doc_id: str  # KN-01 / 数据字典
    title: str  # 生产指标口径
    version: str  # v2
    status: str  # current | historical
    section: str  # 1.2
    heading: str  # 两项指标
    text: str
    path: str
    audience: str = "public"  # public | lead（主管专用，KN-03 §3.1）

    @property
    def status_label(self) -> str:
        return STATUS_LABEL.get(self.status, self.status)

    @property
    def key(self) -> str:
        base = f"{self.doc_id}.{self.section}" if self.section else self.doc_id
        # 停用版与现行版条款号相同；不把版本写进键会在引用时指向错的原文
        if self.status == "current":
            return base
        return f"{self.doc_id}({self.version})" + (f".{self.section}" if self.section else "")

    def cite(self) -> str:
        where = f"§{self.section} " if self.section else ""
        mark = "" if self.status == "current" else "（已停用）"
        head = self.title if self.title != self.doc_id else self.doc_id
        if self.title == self.doc_id:
            return f"《{head}》{self.version}{mark} {where}{self.heading}".strip()
        return f"《{head}》{self.doc_id} {self.version}{mark} {where}{self.heading}".strip()

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "cite": self.cite(),
            "heading": self.heading,
            "text": self.text,
            "status": self.status,
            "status_label": self.status_label,
            "audience": self.audience,
            "path": self.path,
        }


@dataclass
class KnowledgeBase:
    clauses: list[Clause] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    # ---------- 构造 ----------

    @classmethod
    def from_pack(cls, pack: Any) -> KnowledgeBase:
        kb = cls()
        root = Path(getattr(pack, "data_root", Path(".")))
        for doc in getattr(pack, "docs", []) or []:
            path = root / doc.path
            if not path.exists():
                kb.warnings.append(f"制度文件不存在：{doc.path}")
                continue
            try:
                kb.clauses.extend(_parse_doc(path, doc.status, doc.audience))
            except Exception as exc:  # noqa: BLE001 - 单个文档坏了不应拖垮整包
                kb.warnings.append(f"制度解析失败 {doc.path}：{exc}")
                log.warning("knowledge.parse_failed", path=str(path), error=str(exc))
        return kb

    # ---------- 检索 ----------

    def search(
        self,
        query: str,
        *,
        top_k: int = 3,
        include_historical: bool = False,
        doc_id: str | None = None,
        audiences: set[str] | None = None,
    ) -> list[tuple[Clause, int]]:
        """关键词检索（中文按二字切分），返回 [(条款, 得分)]。

        为什么不用向量：制度只有十几条条款，关键词+编号命中已经足够；
        离线环境也不该为了检索再引一个 embedding 依赖。

        `audiences` 为 None 表示不按身份收窄（内部调用）；传入集合时只返回
        该身份可见的制度（公开 / 主管专用）。
        """
        terms = _terms(query)
        if not terms:
            return []
        hits: list[tuple[Clause, int]] = []
        for c in self.clauses:
            if c.status != "current" and not include_historical:
                continue
            if doc_id and c.doc_id != doc_id:
                continue
            if audiences is not None and c.audience not in audiences:
                continue
            score = _score(c, terms)
            if score > 0:
                hits.append((c, score))
        hits.sort(key=lambda x: (-x[1], x[0].key))
        return hits[:top_k]

    def get(self, key: str) -> Clause | None:
        key = key.strip()
        for c in self.clauses:
            if c.key.lower() == key.lower():
                return c
        # 允许只写 "KN-01 1.2" 或 "1.2"
        return None

    def listing(
        self, *, include_historical: bool = False, audiences: set[str] | None = None
    ) -> list[dict[str, Any]]:
        return [
            {
                "key": c.key,
                "cite": c.cite(),
                "heading": c.heading,
                "status": c.status,
                "status_label": c.status_label,
                "audience": c.audience,
            }
            for c in self.clauses
            if (c.status == "current" or include_historical)
            and (audiences is None or c.audience in audiences)
        ]


# --------------------------------------------------------------------------
# 解析
# --------------------------------------------------------------------------


def _parse_doc(path: Path, status: str, audience: str = "public") -> list[Clause]:
    stem = path.stem
    code_match = _DOC_CODE.match(stem)
    doc_id = code_match.group(1) if code_match else stem
    version_match = _VERSION.search(stem)
    version = f"v{version_match.group(1)}" if version_match else "v1"

    paragraphs = _docx_paragraphs(path) if path.suffix.lower() == ".docx" else _md_paragraphs(path)
    paragraphs = [p.strip() for p in paragraphs if p and p.strip()]
    if not paragraphs:
        return []

    title = _doc_title(paragraphs, stem)
    return _split_sections(paragraphs, doc_id=doc_id, title=title, version=version,
                           status=status, path=str(path), audience=audience)


def _docx_paragraphs(path: Path) -> list[str]:
    """docx = zip + word/document.xml；按文档顺序取所有段落文本（含表格单元格）。"""
    with zipfile.ZipFile(path) as zf:
        xml = zf.read("word/document.xml")
    root = ET.fromstring(xml)
    out: list[str] = []
    for para in root.iter(f"{_W}p"):
        text = "".join(node.text or "" for node in para.iter(f"{_W}t")).strip()
        if text:
            out.append(text)
    return out


def _md_paragraphs(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8").splitlines()


def _doc_title(paragraphs: list[str], stem: str) -> str:
    """标题取第一段；首段若像「KN-01 v2 现行」这种元信息就退回文件名。"""
    first = paragraphs[0] if paragraphs else stem
    first = first.lstrip("# ").strip()
    if _DOC_CODE.search(first) or len(first) > 30:
        return _DOC_CODE.sub("", stem).lstrip("_") or stem
    return first


def _split_sections(
    paragraphs: list[str],
    *,
    doc_id: str,
    title: str,
    version: str,
    status: str,
    path: str,
    audience: str = "public",
) -> list[Clause]:
    """按条款号切块：`1.2 两项指标` 起新块，后续正文归入该块。"""
    clauses: list[Clause] = []
    section, heading, body = "", "", []

    def flush() -> None:
        # 首个条款号之前的内容是文档元信息（如「KN-01 v2 现行 全角色可查」），
        # 不成条款，否则检索会把「现行」当成正文命中。
        if body and (section or heading):
            clauses.append(
                Clause(
                    doc_id=doc_id,
                    title=title,
                    version=version,
                    status=status,
                    section=section,
                    heading=heading,
                    text="\n".join(body),
                    path=path,
                    audience=audience,
                )
            )

    for para in paragraphs[1:]:
        matched = _SECTION.match(para) or _MD_HEADING.match(para)
        if matched:
            flush()
            if _SECTION.match(para):
                section = matched.group(1)
                heading = matched.group(2).strip()
            else:
                section = ""
                heading = matched.group(1).strip()
            body = []
            continue
        body.append(para)
    flush()

    # markdown 文档没有条款号：给个稳定键，引用时用标题
    if clauses and not any(c.section for c in clauses):
        for i, clause in enumerate(clauses, start=1):
            clause.section = f"H{i}"
    return clauses


# --------------------------------------------------------------------------
# 打分
# --------------------------------------------------------------------------


def _terms(query: str) -> set[str]:
    """中文按二字切分；英文/数字保留整词。"""
    cleaned = _PUNCT.sub(" ", query or "").strip()
    if not cleaned:
        return set()
    terms: set[str] = set()
    for chunk in cleaned.split():
        if re.fullmatch(r"[A-Za-z0-9_.%-]+", chunk):
            terms.add(chunk.lower())
        else:
            if len(chunk) <= 2:
                terms.add(chunk)
            terms.update(chunk[i : i + 2] for i in range(len(chunk) - 1))
    return {t for t in terms if t}


def _score(clause: Clause, terms: set[str]) -> int:
    text = clause.text.lower()
    heading = clause.heading.lower()
    score = 0
    for term in terms:
        t = term.lower()
        score += text.count(t)
        # 标题命中权重更高：问「合格率」时先给「两项指标」
        if t in heading:
            score += 4
        if t in clause.key.lower():
            score += 2
    return score


# --------------------------------------------------------------------------
# 缓存：制度是静态文件，一次进程解析一次
# --------------------------------------------------------------------------

_CACHE: dict[str, KnowledgeBase] = {}


def load(pack: Any, *, refresh: bool = False) -> KnowledgeBase:
    key = str(Path(getattr(pack, "data_root", Path("."))).resolve())
    if refresh or key not in _CACHE:
        _CACHE[key] = KnowledgeBase.from_pack(pack)
    return _CACHE[key]
