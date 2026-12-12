"""口径变更提案：运行时改口径的唯一合法通道。

为什么不做 `org` 记忆命名空间
---------------------------
原设计把「赛中澄清的口径结论」存进记忆，会制造**两个口径真相源**——
一个在语义层 YAML，一个在 Store。两边打架时要写一套裁决逻辑，
而这恰恰违反「口径必须唯一」。

改为：口径只住语义层；运行时的新口径走「提案 → 确认 → 写 override」。

流程
----
    用户说「我们的大单是 50 万以上」
      → 生成 MetricChangeProposal（含影响面）
      → UI 展示确认卡：「将修改 big_order 阈值 30万→50万，影响 3 张报表」
      → 确认 → 写 metric_overrides + 记 metric_versions（版本+1）
      → 全系统立即生效；已投递快照不追改
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from core.clock import BusinessClock
from core.logging import get_logger
from core.storage import Storage

log = get_logger("memory.proposal")

SCHEMA = """
CREATE TABLE IF NOT EXISTS metric_proposals (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    metric_id    TEXT NOT NULL,
    field        TEXT NOT NULL,
    old_value    TEXT,
    new_value    TEXT NOT NULL,
    impact       TEXT,                -- JSON: 受影响的报表/技能
    reason       TEXT,
    proposed_by  TEXT,
    thread       TEXT,
    status       TEXT NOT NULL DEFAULT 'pending',   -- pending | approved | rejected
    created_at   TEXT NOT NULL,
    decided_at   TEXT,
    decided_by   TEXT
);

CREATE TABLE IF NOT EXISTS metric_overrides (
    metric_id    TEXT NOT NULL,
    field        TEXT NOT NULL,
    value        TEXT NOT NULL,
    version      INTEGER NOT NULL DEFAULT 1,
    reason       TEXT,
    changed_by   TEXT,
    changed_at   TEXT NOT NULL,
    PRIMARY KEY (metric_id, field)
);
"""


@dataclass
class MetricChangeProposal:
    metric_id: str
    field: str
    new_value: str
    old_value: str | None = None
    reason: str = ""
    proposed_by: str = ""
    thread: str = ""
    impact: list[dict[str, str]] = field(default_factory=list)
    id: int | None = None
    status: str = "pending"
    created_at: str = ""

    def card(self) -> str:
        """给人工看的确认卡——必须展示影响面。"""
        lines = [
            "口径变更确认",
            f"  指标    : {self.metric_id}",
            f"  字段    : {self.field}",
            f"  原值    : {self.old_value or '（未设置）'}",
            f"  新值    : {self.new_value}",
        ]
        if self.impact:
            lines.append(f"  影响面  : {len(self.impact)} 项")
            for item in self.impact:
                lines.append(f"            · {item.get('report') or item.get('metric')}")
        if self.reason:
            lines.append(f"  理由    : {self.reason}")
        lines.append(f"  提案号  : {self.id}")
        lines.append("")
        lines.append("  确认后立即生效；已投递的报表快照不追改。")
        return "\n".join(lines)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "metric_id": self.metric_id,
            "field": self.field,
            "old_value": self.old_value,
            "new_value": self.new_value,
            "impact": self.impact,
            "reason": self.reason,
            "proposed_by": self.proposed_by,
            "status": self.status,
            "created_at": self.created_at,
        }


# 指标分组 → 报表名称（用于计算影响面）
GROUP_REPORT = {
    "ops": "企业运营日报",
    "approval": "企业审批监控日报",
    "profit": "企业利润月报",
}


def _encode(value: Any) -> str:
    """覆盖值统一序列化。

    口径字段多是纯文本（如 rule_doc 的一句话），
    直接 json.dumps 会多一层引号，读回时又要区分情况。
    这里统一约定：非字符串才走 JSON，字符串原样存。
    """
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def _decode(raw: str) -> Any:
    """读回覆盖值：能当 JSON 解析就解析，否则当纯文本。"""
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return raw


class ProposalQueue:
    def __init__(self, storage: Storage, clock: BusinessClock) -> None:
        self.storage = storage
        self.clock = clock
        with self.storage.connect() as conn:
            conn.executescript(SCHEMA)

    # ---------- 创建 ----------

    def propose(
        self,
        *,
        metric_id: str,
        field: str,
        new_value: str,
        old_value: str | None = None,
        reason: str = "",
        proposed_by: str = "",
        thread: str = "",
        impact: list[dict[str, str]] | None = None,
    ) -> MetricChangeProposal:
        now = self.clock.timestamp()
        with self.storage.connect() as conn:
            cur = conn.execute(
                "INSERT INTO metric_proposals"
                " (metric_id, field, old_value, new_value, impact, reason,"
                "  proposed_by, thread, status, created_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    metric_id,
                    field,
                    old_value,
                    new_value,
                    json.dumps(impact or [], ensure_ascii=False),
                    reason,
                    proposed_by,
                    thread,
                    "pending",
                    now,
                ),
            )
            pid = int(cur.lastrowid or 0)

        proposal = MetricChangeProposal(
            id=pid,
            metric_id=metric_id,
            field=field,
            new_value=new_value,
            old_value=old_value,
            reason=reason,
            proposed_by=proposed_by,
            thread=thread,
            impact=impact or [],
            created_at=now,
        )
        self.storage.log_audit(
            "metric.proposal",
            actor=proposed_by or "system",
            decision="pending",
            detail={"proposal_id": pid, "metric": metric_id, "field": field},
        )
        return proposal

    # ---------- 查询 ----------

    def list(self, status: str | None = None) -> list[MetricChangeProposal]:
        sql = "SELECT * FROM metric_proposals"
        params: list[Any] = []
        if status:
            sql += " WHERE status = ?"
            params.append(status)
        sql += " ORDER BY id DESC"
        with self.storage.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._row(r) for r in rows]

    def get(self, proposal_id: int) -> MetricChangeProposal | None:
        with self.storage.connect() as conn:
            row = conn.execute(
                "SELECT * FROM metric_proposals WHERE id = ?", (proposal_id,)
            ).fetchone()
        return self._row(row) if row else None

    # ---------- 决策 ----------

    def approve(self, proposal_id: int, *, approved_by: str) -> dict[str, Any]:
        """确认变更：写 override + 记版本。"""
        proposal = self.get(proposal_id)
        if proposal is None:
            raise ValueError(f"提案不存在：{proposal_id}")
        if proposal.status != "pending":
            raise ValueError(f"提案 {proposal_id} 状态为 {proposal.status}，不能重复确认")

        now = self.clock.timestamp()
        with self.storage.connect() as conn:
            conn.execute(
                "UPDATE metric_proposals SET status='approved', decided_at=?, decided_by=?"
                " WHERE id=? AND status='pending'",
                (now, approved_by, proposal_id),
            )
            row = conn.execute(
                "SELECT version FROM metric_overrides WHERE metric_id=? AND field=?",
                (proposal.metric_id, proposal.field),
            ).fetchone()
            version = (int(row["version"]) + 1) if row else 1
            conn.execute(
                "INSERT INTO metric_overrides"
                " (metric_id, field, value, version, reason, changed_by, changed_at)"
                " VALUES (?,?,?,?,?,?,?)"
                " ON CONFLICT(metric_id, field) DO UPDATE SET"
                "   value=excluded.value, version=excluded.version,"
                "   reason=excluded.reason, changed_by=excluded.changed_by,"
                "   changed_at=excluded.changed_at",
                (
                    proposal.metric_id,
                    proposal.field,
                    _encode(proposal.new_value),
                    version,
                    proposal.reason,
                    approved_by,
                    now,
                ),
            )

        # 口径变更记进审计，且**不追改已投递快照**
        self.storage.log_audit(
            "metric.changed",
            actor=approved_by,
            decision="ok",
            detail={
                "proposal_id": proposal_id,
                "metric": proposal.metric_id,
                "field": proposal.field,
                "old": proposal.old_value,
                "new": proposal.new_value,
                "version": version,
                "note": "已投递快照不追改，新口径只影响后续计算",
            },
        )
        log.info(
            "metric.override.applied",
            metric=proposal.metric_id,
            field=proposal.field,
            version=version,
        )
        return {
            "proposal_id": proposal_id,
            "metric_id": proposal.metric_id,
            "field": proposal.field,
            "value": proposal.new_value,
            "version": version,
            "note": "已投递的报表快照不追改；新口径影响后续计算",
        }

    def reject(self, proposal_id: int, *, rejected_by: str, reason: str = "") -> bool:
        now = self.clock.timestamp()
        with self.storage.connect() as conn:
            cur = conn.execute(
                "UPDATE metric_proposals SET status='rejected', decided_at=?, decided_by=?"
                " WHERE id=? AND status='pending'",
                (now, rejected_by, proposal_id),
            )
            ok = cur.rowcount > 0
        if ok:
            self.storage.log_audit(
                "metric.proposal.rejected",
                actor=rejected_by,
                decision="rejected",
                detail={"proposal_id": proposal_id, "reason": reason},
            )
        return ok

    # ---------- 生效 ----------

    def active_overrides(self) -> dict[str, dict[str, Any]]:
        """当前生效的覆盖：`{metric_id: {field: value}}`。"""
        with self.storage.connect() as conn:
            rows = conn.execute("SELECT * FROM metric_overrides").fetchall()
        out: dict[str, dict[str, Any]] = {}
        for r in rows:
            out.setdefault(r["metric_id"], {})[r["field"]] = _decode(r["value"])
        return out

    # ---------- 影响面 ----------

    @staticmethod
    def compute_impact(registry, metric_id: str) -> list[dict[str, str]]:
        """计算改这个指标会影响哪些报表。"""
        if metric_id not in registry:
            return []
        metric = registry.get(metric_id)
        report = GROUP_REPORT.get(metric.group)
        impact = [{"metric": metric.id, "group": metric.group}]
        if report:
            impact.append({"report": report, "group": metric.group})
        return impact

    @staticmethod
    def _row(row) -> MetricChangeProposal:
        return MetricChangeProposal(
            id=row["id"],
            metric_id=row["metric_id"],
            field=row["field"],
            new_value=row["new_value"],
            old_value=row["old_value"],
            reason=row["reason"] or "",
            proposed_by=row["proposed_by"] or "",
            thread=row["thread"] or "",
            impact=json.loads(row["impact"] or "[]"),
            status=row["status"],
            created_at=row["created_at"],
        )