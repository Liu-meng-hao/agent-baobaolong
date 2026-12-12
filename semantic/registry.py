"""指标定义与注册表。

指标定义住在领域包 `metrics/*.yaml`，不写在代码里。
加载后成为强类型对象，供编译器与报表共用。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from data.pack import PackSpec


@dataclass
class MetricDef:
    id: str
    name: str
    entity: str
    formula: str
    scope: str
    unit: str | None = None
    # 时间窗口语义
    window: str = "none"          # day | month | period | none
    time_field: str | None = None
    # 额外过滤条件（SQL 片段，写死在领域包里，不来自模型）
    filters: list[str] = field(default_factory=list)
    # 口径原文：会被拼进报表脚注与工具描述
    rule_doc: str = ""
    rule_id: str | None = None
    # 显式要求固定的参数（如利润的 period）
    params: list[str] = field(default_factory=list)
    # 展示优先级
    order: int = 100
    group: str = ""
    # 空值语义：True 表示「没有数据时保持 NULL」而不是补 0。
    # 比率这类指标必须开：分母为零应显示「不适用」，
    # 若被 COALESCE 成 0，就会被误读成「产量为 0 / 合格率 0%」。
    null_if_empty: bool = False

    @property
    def view(self) -> str:
        """主实体对应的视图名（`erp.order` → `erp_order`）。"""
        return self.entity.replace(".", "_")

    @property
    def alias(self) -> str:
        """公式里使用的别名，与实体名一致（`shipment.qty` 里的 shipment）。"""
        return self.entity.split(".", 1)[1]

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "entity": self.entity,
            "scope": self.scope,
            "unit": self.unit,
            "window": self.window,
            "rule_doc": self.rule_doc,
        }


class MetricRegistry:
    """指标注册表。

    支持**运行时口径覆盖**（`metric_overrides` 表）。
    这是「口径变更提案」生效的落点：YAML 是基线，覆盖是显式增量，
    两者都在语义层，不存在第二真相源。
    """

    def __init__(self, metrics: list[MetricDef]) -> None:
        self._by_id = {m.id: m for m in metrics}
        self._order = metrics
        self.overridden: dict[str, dict[str, Any]] = {}

    # ---------- 覆盖 ----------

    def apply_overrides(self, overrides: dict[str, dict[str, Any]]) -> list[str]:
        """应用覆盖，返回被改动的指标 id。

        只允许覆盖白名单字段——防止把 `formula` 改坏导致报表全错。
        """
        allowed = {"name", "unit", "rule_doc", "rule_id", "order", "threshold"}
        changed: list[str] = []
        for metric_id, fields in overrides.items():
            metric = self._by_id.get(metric_id)
            if metric is None:
                continue
            for field_name, value in fields.items():
                if field_name not in allowed:
                    continue
                if field_name == "threshold":
                    # 阈值不是指标属性，记进 params 供公式/说明使用
                    metric.rule_doc = f"{metric.rule_doc}\n【阈值】{value}".strip()
                else:
                    setattr(metric, field_name, value)
            self.overridden[metric_id] = dict(fields)
            changed.append(metric_id)
        return changed

    @classmethod
    def from_pack(cls, pack: PackSpec, overrides: dict[str, dict[str, Any]] | None = None) -> MetricRegistry:
        metrics: list[MetricDef] = []
        for group, items in pack.metrics.items():
            for raw in items:
                if not raw.get("id"):
                    continue
                metrics.append(
                    MetricDef(
                        id=raw["id"],
                        name=raw.get("name", raw["id"]),
                        entity=raw.get("entity", ""),
                        formula=raw.get("formula", "COUNT(*)"),
                        scope=raw.get("scope", "ops.read"),
                        unit=raw.get("unit"),
                        window=str(raw.get("window", "none")),
                        time_field=raw.get("time_field"),
                        filters=[str(f) for f in raw.get("filters", []) or []],
                        rule_doc=str(raw.get("rule_doc", "")).strip(),
                        rule_id=str(raw["rule_id"]) if raw.get("rule_id") else None,
                        params=[str(p) for p in raw.get("params", []) or []],
                        order=int(raw.get("order", 100)),
                        group=group,
                        null_if_empty=bool(raw.get("null_if_empty", False)),
                    )
                )
        metrics.sort(key=lambda m: (m.group, m.order, m.id))
        registry = cls(metrics)
        if overrides:
            registry.apply_overrides(overrides)
        return registry

    # ---------- 查询 ----------

    def get(self, metric_id: str) -> MetricDef:
        try:
            return self._by_id[metric_id]
        except KeyError as exc:
            raise KeyError(
                f"未定义指标 {metric_id!r}，可用：{sorted(self._by_id)[:10]}"
            ) from exc

    def all(self) -> list[MetricDef]:
        return list(self._order)

    def in_group(self, group: str) -> list[MetricDef]:
        return [m for m in self._order if m.group == group]

    def __len__(self) -> int:
        return len(self._by_id)

    def __contains__(self, metric_id: str) -> bool:
        return metric_id in self._by_id