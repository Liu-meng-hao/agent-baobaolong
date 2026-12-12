"""溯源对象 —— 底座里「数值」的统一形状。

为什么不用裸 float
------------------
题面要求「展示明细与数据时间」「汇总可追溯至源单」「追溯至 ERP 财务科目」。
如果计算结果只是一个数字，这三件事都无处附着，只能事后另加一套日志。

把溯源做进返回类型，任何人拿到一个数值时，Sources 一定在它身上。
这是本底座与其他实现最本质的差别之一。
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class SourceRef(BaseModel):
    """指向一条源记录。"""

    system: str = Field(description="源系统，如 ERP / MES / OA")
    entity: str = Field(description="实体名，如 order")
    file: str = Field(description="源文件（相对数据根）")
    row: int | None = Field(default=None, description="行序（视图内序号，非物理行号）")
    key: str | None = Field(default=None, description="业务主键值，如 SO-202609-0001")


class Evidence(BaseModel):
    """一次取数的证据集。"""

    as_of: str = Field(description="计算时使用的业务时点")
    data_version: str = Field(description="数据版本哈希，用于缓存失效判定")
    data_time: str | None = Field(default=None, description="数据截至时间（源内最大 updated_at）")
    sources: list[SourceRef] = Field(default_factory=list)


class MetricValue(BaseModel):
    """一个可追溯的数值。"""

    metric_id: str
    name: str
    value: float | None = Field(default=None, description="缺失时为 None，绝不补 0")
    unit: str | None = None
    status: str = Field(default="ok", description="ok | pending_verify | no_data | conflict")
    rule_id: str | None = Field(default=None, description="口径条款标识")
    note: str | None = Field(default=None, description="缺失/冲突时的说明")
    evidence: Evidence


class RowSet(BaseModel):
    """明细行集。"""

    columns: list[str]
    rows: list[dict[str, Any]]
    total: int
    evidence: Evidence


class QueryResult(BaseModel):
    """查询结果：要么是聚合值，要么是明细。"""

    values: list[MetricValue] = Field(default_factory=list)
    table: RowSet | None = None
    evidence: Evidence