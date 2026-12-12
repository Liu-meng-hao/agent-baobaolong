"""Skills：声明式能力包 + 渐进披露。

为什么需要它
------------
如果把三张报表的「怎么解读」全塞进系统提示，提示词会膨胀到几千字，
而且每轮都要付这份 token。更糟的是：绝大多数问题根本用不到，属于纯浪费。

渐进披露的做法
--------------
1. 系统提示里只放**清单**：`name + description`（一行一句）；
2. 命中某个技能时，才把该技能的完整正文注入上下文。

这是「上下文经济」：把昂贵的长文本变成按需加载的资源。
同时每个 SKILL.md 都是**可评测单元**——改一次话术，可以单独回归。

格式
----
```
---
name: xxx
description: 何时使用（这一句会进清单）
version: 1
allowed_tools: [tool_a, tool_b]
---

正文（Markdown，含口径要点、回答结构、红线）
```
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import yaml


class SkillError(Exception):
    pass


@dataclass
class SkillMeta:
    name: str
    description: str
    version: str = "1"
    allowed_tools: list[str] = field(default_factory=list)
    path: Path | None = None
    body: str = ""

    # ---------- 渐进披露的两级视图 ----------

    def summary(self) -> dict:
        """清单级视图：只给 name + description，不含正文。"""
        return {"name": self.name, "description": self.description}

    def full(self) -> str:
        """加载级视图：正文全文。"""
        return self.body


def _split_frontmatter(text: str) -> tuple[dict, str]:
    """切出 YAML frontmatter 与正文。"""
    if not text.startswith("---"):
        raise SkillError("缺少 frontmatter（应以 --- 开头）")
    parts = text.split("---", 2)
    if len(parts) < 3:
        raise SkillError("frontmatter 未闭合")
    meta = yaml.safe_load(parts[1]) or {}
    if not isinstance(meta, dict):
        raise SkillError("frontmatter 必须是映射")
    return meta, parts[2].strip()


class SkillRegistry:
    def __init__(self, skills_dir: Path) -> None:
        self.dir = skills_dir
        self._skills: dict[str, SkillMeta] = {}
        self.errors: list[str] = []
        self._load()

    def _load(self) -> None:
        if not self.dir.is_dir():
            self.errors.append(f"技能目录不存在：{self.dir}")
            return

        for entry in sorted(self.dir.iterdir()):
            if not entry.is_dir():
                continue
            manifest = entry / "SKILL.md"
            if not manifest.exists():
                self.errors.append(f"{entry.name}：缺少 SKILL.md")
                continue
            try:
                meta, body = _split_frontmatter(manifest.read_text(encoding="utf-8"))
            except SkillError as exc:
                self.errors.append(f"{entry.name}：{exc}")
                continue

            name = str(meta.get("name") or entry.name)
            if not meta.get("description"):
                self.errors.append(f"{name}：缺少 description（清单里会没有提示语）")
                continue
            if name in self._skills:
                self.errors.append(f"{name}：技能名重复")
                continue

            self._skills[name] = SkillMeta(
                name=name,
                description=str(meta["description"]).strip(),
                version=str(meta.get("version", "1")),
                allowed_tools=[str(t) for t in meta.get("allowed_tools", []) or []],
                path=manifest,
                body=body,
            )

    # ---------- 清单级 ----------

    def summaries(self) -> list[dict]:
        return [s.summary() for s in self._skills.values()]

    def prompt_block(self) -> str:
        """生成可塞进系统提示的技能清单（只有一行一条）。"""
        if not self._skills:
            return ""
        lines = ["## 可用技能（按需加载）", ""]
        for s in self._skills.values():
            lines.append(f"- `{s.name}`：{s.description}")
        lines.append("")
        lines.append("判断某个技能适用时，调用 `load_skill` 取它的完整说明，再按其中步骤回答。")
        return "\n".join(lines)

    # ---------- 加载级 ----------

    def load(self, name: str) -> SkillMeta:
        if name not in self._skills:
            raise SkillError(
                f"未定义技能 {name!r}，可用：{sorted(self._skills)}"
            )
        return self._skills[name]

    def __len__(self) -> int:
        return len(self._skills)

    def __contains__(self, name: str) -> bool:
        return name in self._skills

    @property
    def names(self) -> list[str]:
        return sorted(self._skills)


def load_skills(pack_dir: Path) -> SkillRegistry:
    return SkillRegistry(pack_dir / "skills")