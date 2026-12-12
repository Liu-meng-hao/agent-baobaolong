"""快车道漏斗 —— 高频、固定、高风险的动作不走 LLM。

为什么要存在
------------
题面验收会「推进时钟触发推送、改数据源后重问、确认回查、切角色」。
这四个都是**考动作**，不能有 5% 概率让主 Agent 走了别的路。
而且主 Agent + 子 Agent 一轮要 10–30 秒，快车道 1–2 秒。

四级漏斗（逐级下探）
--------------------
L0 精确匹配：关键词表命中 → 直接执行
L1 模板匹配：关键词 + 日期槽位 → 直接执行
L2 结构化分类：小模型 + Pydantic，置信 ≥ 0.85 → 直接执行（在 agent 模块里）
L3 其余 → deepagents 主 Agent
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

# ---------- 意图关键词 ----------
# 每个意图一组强信号词。命中即进入快车道候选。
INTENT_KEYWORDS: dict[str, list[str]] = {
    # 万新电气：生产运营周报/月报（题面要求 3、5、6）。
    # 放在最高优先级：这些是本题的核心动作，且必须零模型调用、结果确定。
    "period_report": [
        "生产周报", "生产月报", "周报", "月报",
        "本周生产", "上周生产", "本月生产", "上月生产",
        "这周产量", "上周产量", "本周产量", "缺报情况",
    ],
    "ops_daily": [
        "运营日报", "运营情况", "发货情况", "发货怎么样", "发了多少",
        "计划发货", "可发货", "待核实", "交付情况",
    ],
    "approval_daily": [
        "审批日报", "审批监控", "审批情况", "审批积压", "超时审批",
        "哪些审批", "审批待办", "即将超时",
    ],
    "profit_monthly": [
        "利润月报", "利润", "经营利润", "赚了多少", "营收", "营业收入",
        "营业成本", "经营费用", "亏损",
    ],
    "my_todos": ["我的待办", "我的任务", "待办事项", "待办", "跟进事项"],
    "list_metrics": ["有哪些指标", "指标清单", "能看什么", "有什么指标"],
}

# 这些信号说明用户在「问原因/问口径/做假设」，必须交给 Agent
AGENT_SIGNALS = ["为什么", "怎么算", "怎么来的", "如何理解", "如果", "会不会", "差在哪", "归因", "解释"]

# 写动作一律不走纯快车道（需要 HITL）
WRITE_SIGNALS = ["派给", "创建", "新建", "建一个", "改成", "删除", "提交"]


@dataclass
class RouteDecision:
    intent: str
    level: str                      # L0 / L1 / L2 / L3
    keywords: list[str] = field(default_factory=list)
    params: dict = field(default_factory=dict)
    reason: str = ""

    @property
    def is_fast_lane(self) -> bool:
        return self.level in {"L0", "L1", "L2"}

    def to_dict(self) -> dict:
        return {
            "intent": self.intent,
            "level": self.level,
            "keywords": self.keywords,
            "params": self.params,
            "reason": self.reason,
        }


# ---------- 日期槽位 ----------

_DATE_PATTERNS = [
    (re.compile(r"(\d{4})-(\d{1,2})-(\d{1,2})"), "ymd"),
    (re.compile(r"(\d{4})年(\d{1,2})月(\d{1,2})[日号]"), "ymd"),
    (re.compile(r"(\d{1,2})月(\d{1,2})[日号]"), "md"),
]

_RELATIVE = {
    "今天": 0, "今日": 0, "本日": 0,
    "昨天": 1, "昨日": 1,
    "前天": 2,
    "大前天": 3,
}

#: 产线槽位。只认「A 线 / A产线 / a 线」这种明确说法；
#: 「两条线」「两线合计」「全部产线」视为不限定（返回 None）。
_LINE_PATTERNS = [
    re.compile(r"([ABab])\s*(?:产线|线)"),
]
_LINE_ALL = re.compile(r"两[条个]?\s*线|双线|全部产线|所有产线|两线合计|合计")


def parse_line(text: str) -> str | None:
    """从文本里解析产线（A / B）。无法判定或明确说「两线」时返回 None。

    为什么必须有这一步：快车道会在 Agent 之前处理周报/月报问题。
    快车道不解析产线，主管问「A 线本周周报」就会拿到两线合计——
    标题写着「两线合计」，数字也大了一倍。绑线身份被 policy.line 兜住了，
    受害的恰好是看两线的主管/管理人员。
    """
    if _LINE_ALL.search(text or ""):
        return None
    m = _LINE_PATTERNS[0].search(text or "")
    return m.group(1).upper() if m else None


def parse_date(text: str, as_of: str) -> str | None:
    """从文本里解析统计日。解析不出返回 None（由调用方决定默认值）。"""
    base = datetime.fromisoformat(as_of[:19])

    for name, offset in _RELATIVE.items():
        if name in text:
            return (base.date() - timedelta(days=offset)).isoformat()

    for pattern, kind in _DATE_PATTERNS:
        m = pattern.search(text)
        if not m:
            continue
        try:
            if kind == "ymd":
                return date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
            if kind == "md":
                year = base.year
                candidate = date(year, int(m.group(1)), int(m.group(2)))
                # 若推到未来，说明说的是去年
                if candidate > base.date():
                    candidate = date(year - 1, int(m.group(1)), int(m.group(2)))
                return candidate.isoformat()
        except ValueError:
            continue

    return None


def parse_period(text: str, as_of: str) -> str | None:
    """解析月份。支持「8月」「2026-08」「上个月」「上月」。"""
    m = re.search(r"(\d{4})-(\d{1,2})", text)
    if m:
        return f"{int(m.group(1))}-{int(m.group(2)):02d}"

    m = re.search(r"(\d{1,2})月", text)
    if m:
        month = int(m.group(1))
        if 1 <= month <= 12:
            return f"{as_of[:4]}-{month:02d}"

    base = date.fromisoformat(as_of[:10])
    if "上个月" in text or "上月" in text:
        first = base.replace(day=1)
        prev = first - timedelta(days=1)
        return prev.strftime("%Y-%m")
    if "本月" in text or "这个月" in text:
        return base.strftime("%Y-%m")

    return None


def parse_period_report(text: str, as_of: str) -> dict:
    """周报/月报的槽位：kind + period_value + line（业务时点所在周期为默认值）。

    「上周」在业务时点是周日 23:59 时就是**当周**（周一~周日已走完），
    与题面「统一周报 = 2026-11-30 ~ 12-06」一致：周期报表按自然周切，
    不按「昨天往前数七天」切，否则跨月周会被切成两个半周。
    """
    month_sig = any(k in text for k in ("月报", "本月", "这个月", "上个月", "上月"))
    if month_sig:
        params = {
            "kind": "month",
            "period_value": parse_period(text, as_of) or as_of[:7],
        }
    else:
        params = {
            "kind": "week",
            "period_value": parse_date(text, as_of) or as_of[:10],
        }
    line = parse_line(text)
    if line:
        params["line"] = line
    return params


# ---------- 路由 ----------


def route(text: str, as_of: str, allowed_intents: set[str] | None = None) -> RouteDecision:
    """四级漏斗的前两级（L0/L1）与 L3 判定。

    L2 需要模型，放在 `graph/classifier.py`，由 agent 模块按需调用。

    `allowed_intents` 是本领域包**实际具备**的固定动作集合（None = 全量）。
    命中关键词但包里没有这个能力时必须退回 L3 交给 Agent，而不是报「越权」：
    「我的待办」在万新包里根本没有待办工具，那是**本包没有该能力**，
    与「这个身份没权限」是两回事——混在一起会把正常提问说成越权，非常难解释。
    """
    raw = (text or "").strip()
    if not raw:
        return RouteDecision(intent="help", level="L0", reason="空输入")

    # 写动作：不走快车道，交 Agent 走 HITL
    if any(sig in raw for sig in WRITE_SIGNALS):
        return RouteDecision(
            intent="write_todo", level="L3", reason="含写动作，需人工确认，交 Agent 处理"
        )

    # 问原因/口径/假设：交 Agent（它的强项）
    agent_sig = [s for s in AGENT_SIGNALS if s in raw]
    if agent_sig:
        return RouteDecision(
            intent="agent",
            level="L3",
            keywords=agent_sig,
            reason=f"含开放式信号 {agent_sig}，交 Agent 解释",
        )

    hits: dict[str, list[str]] = {}
    for intent, words in INTENT_KEYWORDS.items():
        found = [w for w in words if w in raw]
        if found:
            hits[intent] = found

    if not hits:
        return RouteDecision(intent="agent", level="L3", reason="未命中任何固定动作")

    if allowed_intents is not None:
        unsupported = sorted(set(hits) - set(allowed_intents))
        hits = {i: w for i, w in hits.items() if i in allowed_intents}
        if not hits:
            return RouteDecision(
                intent="agent",
                level="L3",
                keywords=[w for words in (INTENT_KEYWORDS[i] for i in unsupported) for w in words
                          if w in raw],
                reason=f"命中 {unsupported}，但当前领域包没有该能力，交 Agent 处理",
            )

    # 多个意图同时命中时按优先级取（周期报表 > 利润 > 审批 > 运营 > 其他）
    priority = [
        "profit_monthly",
        "period_report",
        "approval_daily",
        "ops_daily",
        "my_todos",
        "list_metrics",
    ]
    intent = next(i for i in priority if i in hits)
    words = hits[intent]

    params: dict = {}
    if intent in {"ops_daily", "approval_daily"}:
        parsed = parse_date(raw, as_of)
        if parsed:
            params["date"] = parsed
    if intent == "profit_monthly":
        period = parse_period(raw, as_of)
        if period:
            params["period"] = period
    if intent == "period_report":
        params.update(parse_period_report(raw, as_of))

    # L0 = 纯关键词无槽位；L1 = 关键词 + 解析出的日期槽位
    level = "L1" if params else "L0"
    reason = f"命中关键词 {words}" + (f"，解析出 {params}" if params else "")
    return RouteDecision(intent=intent, level=level, keywords=words, params=params, reason=reason)