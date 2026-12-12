"""报表公共结构。

一致性的两个要求（题面明说）
--------------------------
1. **每个数字可追溯**：MetricValue 自带 evidence；
2. **必须标数据时间**：as_of（业务时点）与 data_time（数据截至）都要展示。

所以报表结果不是一个 dict，而是一个带证据的结构。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from data.engine import DataEngine
from data.provenance import Evidence, MetricValue
from semantic.compiler import Compiler
from semantic.registry import MetricRegistry


@dataclass
class ReportContext:
    """生成一份报表所需的全部依赖。"""

    pack: Any
    registry: MetricRegistry
    compiler: Compiler
    engine: DataEngine
    as_of: str                      # 业务时点
    stat_date: str | None = None    # 统计日（运营/审批日报用）
    period: str | None = None       # 月份（利润月报用）
    # 审计与写入需要；报表本身不强制使用（便于单元测试构造轻量 ctx）
    storage: Any = None
    clock: Any = None
    # 角色策略。为 None 表示「不做权限校验」（仅限内部单测）。
    # 生产路径必须传：报表层是三层 RBAC 的第三道关口。
    policy: Any = None

    def require(self, scope: str) -> None:
        """报表级权限检查。

        为什么报表层也要查一次
        --------------------
        工具层已经查过，但页面与接口是**绕过工具层**直接调报表函数的。
        只在工具层收口，就会出现「员工调 /api/report 能拿到利润」的漏洞。
        三层都要查，才叫「页面、接口、智能体执行同一权限限制」。
        """
        if self.policy is None:
            return
        self.policy.require(scope)

    def metric(self, metric_id: str) -> MetricValue | None:
        """从注册表取口径，便于报表在脚注里引用原文。"""
        if metric_id not in self.registry:
            return None
        m = self.registry.get(metric_id)
        return MetricValue(
            metric_id=m.id,
            name=m.name,
            value=None,
            unit=m.unit,
            rule_id=m.rule_id,
            evidence=Evidence(as_of=self.as_of, data_version=""),
        )


@dataclass
class Section:
    """报表中的一组指标。"""

    title: str
    metrics: list[MetricValue] = field(default_factory=list)
    note: str | None = None


@dataclass
class ReportResult:
    kind: str
    title: str
    as_of: str
    data_time: str | None
    data_version: str
    sections: list[Section] = field(default_factory=list)
    rows: list[dict[str, Any]] = field(default_factory=list)
    rules: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    snapshot_id: str | None = None

    # ---------- 便捷访问 ----------

    def value(self, metric_id: str) -> float | None:
        for sec in self.sections:
            for m in sec.metrics:
                if m.metric_id == metric_id:
                    return m.value
        return None

    def metric(self, metric_id: str) -> MetricValue | None:
        for sec in self.sections:
            for m in sec.metrics:
                if m.metric_id == metric_id:
                    return m
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "title": self.title,
            "as_of": self.as_of,
            "data_time": self.data_time,
            "data_version": self.data_version,
            "snapshot_id": self.snapshot_id,
            "sections": [
                {
                    "title": s.title,
                    "note": s.note,
                    "metrics": [m.model_dump() for m in s.metrics],
                }
                for s in self.sections
            ],
            "rows": self.rows,
            "rules": self.rules,
            "warnings": self.warnings,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ReportResult:
        """从已冻结的 payload 还原报表。

        读正式版必须**只还原、不重算**：重算一次就把新数据混进了历史版本，
        「保留发布时数据」也就名存实亡了。
        """
        sections = [
            Section(
                title=s["title"],
                note=s.get("note"),
                metrics=[MetricValue(**m) for m in s.get("metrics", [])],
            )
            for s in data.get("sections", [])
        ]
        return cls(
            kind=data["kind"],
            title=data["title"],
            as_of=data["as_of"],
            data_time=data.get("data_time"),
            data_version=data.get("data_version") or "",
            sections=sections,
            rows=list(data.get("rows") or []),
            rules=list(data.get("rules") or []),
            warnings=list(data.get("warnings") or []),
            snapshot_id=data.get("snapshot_id"),
        )


def collect_rules(ctx: ReportContext, metric_ids: list[str]) -> list[str]:
    """收集口径原文，用于报表脚注。

    题面要求「说明业务口径」，把口径写死在报表代码里就必然会与 YAML 漂移。
    这里统一从指标定义取，改口径只改一处。
    """
    rules: list[str] = []
    seen: set[str] = set()
    for mid in metric_ids:
        if mid not in ctx.registry:
            continue
        m = ctx.registry.get(mid)
        if not m.rule_doc or m.rule_doc in seen:
            continue
        seen.add(m.rule_doc)
        prefix = f"[{m.rule_id}] " if m.rule_id else ""
        rules.append(f"{prefix}{m.name}：{m.rule_doc}")
    return rules