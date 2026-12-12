"""语义层：指标定义、查询规格、编译器。

这一层是「口径的唯一真相」——
报表、自然语言追问、工具描述三处都从这里取定义，
任何地方都不许再写一遍「已发货怎么算」。
"""

from __future__ import annotations

from semantic.query import QuerySpec, TimeWindow
from semantic.registry import MetricDef, MetricRegistry

__all__ = ["MetricDef", "MetricRegistry", "QuerySpec", "TimeWindow"]