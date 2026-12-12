"""查询规格（QuerySpec）与时间窗口。

这是「模型」与「数据库」之间的唯一边界：
模型只允许产出 QuerySpec，永远不产出 SQL。
正确性因此可以被校验——schema 校验 + 指标存在性 + 参数合法性。
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from pydantic import BaseModel, Field, field_validator


class TimeWindow(BaseModel):
    """时间窗口。

    两个时间概念必须分开，否则一定算错：
      * `as_of` 业务时点 —— 全局固定（题面给 2026-09-16 08:30），表「现在是什么时候」
      * `date`  统计日   —— 表「要看哪一天」，可以是过去的某天

    把两者混成一个，会出现「看昨天报表时用今天 08:30 当上界」的错误，
    导致昨天下午的出货被挡掉，昨日发货量恒为 0。

    周窗口（`kind="week"`）
    ----------------------
    自然周按**周一至周日**切，跨月取整周——这是周报与月报必须分开的原因：
    统一周报是 2026-11-30（周一）至 12-06（周日），横跨 11 月与 12 月。
    `week_of` 接受周内任意一天，自动归到该周周一；
    不传则用 `date`，再没有就用业务时点当天。

    新增字段都带默认值，40+ 处既有 `TimeWindow(kind=..., as_of=...)`
    调用无需改动。
    """

    kind: str = Field(
        default="day",
        description="day（按统计日）| week（自然周）| month（YYYY-MM）| period（同 month）| all",
    )
    as_of: str = Field(description="业务时点，ISO 格式带时区；一般由 BusinessClock 提供")
    date: str | None = Field(
        default=None, description="统计日 YYYY-MM-DD；留空则取业务时点当天"
    )
    period: str | None = Field(default=None, description="kind=month/period 时的 YYYY-MM")
    week_of: str | None = Field(
        default=None,
        description="周内任意一天 YYYY-MM-DD；自动归到该周周一（kind=week 时使用）",
    )

    @field_validator("kind")
    @classmethod
    def _check_kind(cls, v: str) -> str:
        allowed = {"day", "month", "period", "week", "all"}
        if v not in allowed:
            raise ValueError(f"kind 必须是 {sorted(allowed)} 之一")
        return v

    @field_validator("date")
    @classmethod
    def _check_date(cls, v: str | None) -> str | None:
        if v is None:
            return None
        try:
            datetime.strptime(v, "%Y-%m-%d")
        except ValueError as exc:
            raise ValueError("date 必须是 YYYY-MM-DD") from exc
        return v

    @field_validator("period")
    @classmethod
    def _check_period(cls, v: str | None) -> str | None:
        if v is None:
            return None
        parts = v.split("-")
        if len(parts) != 2 or not all(p.isdigit() for p in parts):
            raise ValueError("period 必须是 YYYY-MM")
        return v

    @field_validator("week_of")
    @classmethod
    def _check_week_of(cls, v: str | None) -> str | None:
        if v is None:
            return None
        try:
            datetime.strptime(v, "%Y-%m-%d")
        except ValueError as exc:
            raise ValueError("week_of 必须是 YYYY-MM-DD") from exc
        return v

    @property
    def stat_date(self) -> str:
        """统计日（默认业务时点当天）。"""
        return self.date or self.as_of[:10]

    @property
    def stat_period(self) -> str:
        return self.period or self.as_of[:7]

    # ---------- 周窗口 ----------

    @property
    def week_anchor(self) -> str:
        """归周所用的锚点日：week_of → date → 业务时点当天。"""
        return self.week_of or self.date or self.as_of[:10]

    @property
    def stat_week_start(self) -> str:
        """该周周一（`date.weekday()` 周一为 0）。"""
        anchor = date.fromisoformat(self.week_anchor)
        return (anchor - timedelta(days=anchor.weekday())).isoformat()

    @property
    def stat_week_end(self) -> str:
        """该周周日 = 周一 + 6 天。"""
        start = date.fromisoformat(self.stat_week_start)
        return (start + timedelta(days=6)).isoformat()

    @property
    def week_label(self) -> str:
        """ISO 周标签，如 2026-W49（便于报表标题与快照命名）。"""
        anchor = date.fromisoformat(self.week_anchor)
        iso = anchor.isocalendar()
        return f"{iso.year}-W{iso.week:02d}"


class QuerySpec(BaseModel):
    """一次取数请求。"""

    metrics: list[str] = Field(min_length=1, description="指标 id 列表")
    window: TimeWindow
    dimensions: list[str] = Field(default_factory=list, description="分组维度")
    filters: dict[str, Any] = Field(
        default_factory=dict, description="受限过滤，键必须是白名单内的字段"
    )
    limit: int = Field(default=200, ge=1, le=5000)
    detail: bool = Field(default=False, description="是否返回明细行而非仅聚合")

    @field_validator("metrics")
    @classmethod
    def _dedupe(cls, v: list[str]) -> list[str]:
        seen: list[str] = []
        for m in v:
            if m not in seen:
                seen.append(m)
        return seen


# 允许出现在 filters 里的字段（白名单，防止模型自由编字段）
ALLOWED_FILTER_FIELDS = {
    "status",
    "customer_code",
    "material_code",
    "workshop",
    "order_no",
    "wo_no",
    "approval_no",
    "type",
    "node",
    "approver",
    "submitter",
    "owner",
    "dept",
    "account_code",
    "period",
    # 产线：周报/月报按单线取数用（万新电气）
    "line_id",
}


def validate_spec(spec: QuerySpec, registry) -> list[str]:
    """校验 spec 是否可执行，返回错误列表（空表示通过）。"""
    errors: list[str] = []

    for mid in spec.metrics:
        if mid not in registry:
            errors.append(f"未定义指标：{mid}")

    for f in spec.filters:
        if f not in ALLOWED_FILTER_FIELDS:
            errors.append(f"不允许的过滤字段：{f}")

    for dim in spec.dimensions:
        if not dim.replace("_", "").isalnum():
            errors.append(f"非法维度名：{dim}")

    # 指标要求固定参数时，窗口必须与之匹配
    for mid in spec.metrics:
        if mid not in registry:
            continue
        metric = registry.get(mid)
        for required_param in metric.params:
            if required_param in self_param_names():
                if spec.window.kind not in {"month", "period", "week"}:
                    errors.append(
                        f"指标 {mid} 需要 {required_param}，窗口必须是 month/period/week"
                    )

    # 窗口语义匹配（反向校验）：按日指标（window=day）的公式写死「统计日 = $biz_date」，
    # 给它 month/week/period 这类「区间聚合」窗口并不会按区间求和，只会算业务时点
    # 当天——返回一个看似合理却错误的数（或 0）。必须在编译前拦下，而不是静默算错。
    # day/all 窗口放行：那两种是「看当天 / 不按区间聚合」的合法用法（如按维度分组）。
    # 反向（周期指标配 day 窗口）已被上方「指标需要 period 参数」的校验覆盖，不重复。
    for mid in spec.metrics:
        if mid not in registry:
            continue
        mw = getattr(registry.get(mid), "window", "none")
        if mw == "day" and spec.window.kind in {"month", "period", "week"}:
            errors.append(
                f"指标 {mid} 是按日指标（window=day），公式只取统计日当天，"
                f"无法按 {spec.window.kind} 区间聚合；请改用 day/all 窗口，或改用周期指标"
            )
    return errors


def self_param_names() -> set[str]:
    """指标公式里可用的系统参数名。"""
    return {
        "period",
        "biz_date",
        "biz_now",
        "week_start",
        "week_end",
        "period_start",
        "period_end",
        "window_end",
    }