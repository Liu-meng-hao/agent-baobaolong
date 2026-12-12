"""日报状态机：补报 → 提交 → 审核通过 / 退回（KN-02 / KN-04）。

与 `services/oa.py` 的关系
-------------------------
复用同一套「写入闭环」范式：先落库、人工确认、幂等、审计留痕。
但对象从「一条待办」换成「一天一线的一条日报」，状态机也从两态换成四态：

    draft ──submit──► submitted ──approve──► approved（锁定）
       ▲                  │
       └─────return───────┘  （带退回理由，沿用原 report_id）

三条必须守住的约束
-----------------
1. **源文件只读**：素材 xlsx 一个字节都不改；补报与审核结论落 `daily_reports`，
   报表通过「源视图 + 写入层」的叠加视图读取（`data/overlay.py`）。
2. **缺必填不落占位**：四量缺失一律拒收并列出缺项，不写 0 占位——
   「0 件」与「没填」是两件事，写 0 会污染实绩。
3. **审核/退回只有主管能做**：`daily.audit` 与 `daily.write` 分开；
   填报员若能审自己的报表，「审核」这一环就形同虚设。

为什么业务键是 (date, line_id) 而不是 report_id
-----------------------------------------------
KN-02 规定一天一条线只有一条日报，且退回后要沿用原 report_id。
若用 report_id 做主键，退回后重新提交会变成「新的一条日报」，
同一天同一线出现两条记录，报表就只能靠去重猜哪条算数。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date as _date
from typing import Any

from core.clock import BusinessClock
from core.logging import get_logger
from core.storage import Storage
from semantic.policy import PermissionDenied, RoleContext
from services.oa_route import require_route

log = get_logger("services.daily_report")

WRITE_SCOPE = "daily.write"
AUDIT_SCOPE = "daily.audit"

LINES = ("A", "B")
STATUS_LABEL = {
    "draft": "草稿",
    "submitted": "待审核",
    "approved": "已通过",
    "returned": "已退回",
}

QTY_FIELDS = ("planned_qty", "completed_qty", "inspected_qty", "qualified_qty")
QTY_LABEL = {
    "planned_qty": "计划量",
    "completed_qty": "完工量",
    "inspected_qty": "检验量",
    "qualified_qty": "合格量",
}


@dataclass
class DailyDraft:
    """补报草稿。四量与日期/产线齐全才算合法草稿。"""

    date: str
    line_id: str
    report_id: str
    planned_qty: int
    completed_qty: int
    inspected_qty: int
    qualified_qty: int
    note: str = ""
    status: str = "draft"
    created_by: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "date": self.date,
            "line_id": self.line_id,
            "report_id": self.report_id,
            "planned_qty": self.planned_qty,
            "completed_qty": self.completed_qty,
            "inspected_qty": self.inspected_qty,
            "qualified_qty": self.qualified_qty,
            "note": self.note,
            "status": self.status,
            "status_label": STATUS_LABEL.get(self.status, self.status),
            "created_by": self.created_by,
        }


@dataclass
class DailyReceipt:
    date: str
    line_id: str
    report_id: str
    status: str
    changed: bool
    record: dict[str, Any] = field(default_factory=dict)
    message: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "date": self.date,
            "line_id": self.line_id,
            "report_id": self.report_id,
            "status": self.status,
            "status_label": STATUS_LABEL.get(self.status, self.status),
            "changed": self.changed,
            "message": self.message,
            "record": self.record,
        }


def report_id_for(day: str, line: str) -> str:
    """补报的日报编号：与素材同构（`WX-A-20261202`），便于人工对照。"""
    return f"WX-{line}-{day.replace('-', '')}"


def check_quantities(
    planned_qty: Any, completed_qty: Any, inspected_qty: Any, qualified_qty: Any
) -> dict[str, int]:
    """校验四量：必填、非负整数、且 qualified ≤ inspected ≤ completed。

    `completed` 允许超过 `planned`（KN-02：允许超产），所以不设 upper bound。
    """
    raw = {
        "planned_qty": planned_qty,
        "completed_qty": completed_qty,
        "inspected_qty": inspected_qty,
        "qualified_qty": qualified_qty,
    }
    missing = [QTY_LABEL[k] for k, v in raw.items() if v is None or v == ""]
    if missing:
        raise ValueError("缺必填：" + "、".join(missing))

    clean: dict[str, int] = {}
    for key, value in raw.items():
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"{QTY_LABEL[key]}必须是非负整数，收到：{value!r}")
        if value < 0:
            raise ValueError(f"{QTY_LABEL[key]}不能为负数，收到：{value}")
        clean[key] = value

    if clean["qualified_qty"] > clean["inspected_qty"]:
        raise ValueError(
            f"合格量（{clean['qualified_qty']}）不能大于检验量（{clean['inspected_qty']}）"
        )
    if clean["inspected_qty"] > clean["completed_qty"]:
        raise ValueError(
            f"检验量（{clean['inspected_qty']}）不能大于完工量（{clean['completed_qty']}）"
        )
    return clean


def _parse_date(day: str) -> str:
    try:
        return _date.fromisoformat(str(day)).isoformat()
    except ValueError as exc:
        raise ValueError(f"日期必须是 YYYY-MM-DD，收到：{day!r}") from exc


def _check_line_value(line: str) -> str:
    line = str(line or "").strip().upper()
    if line not in LINES:
        raise ValueError(f"产线只能是 {' / '.join(LINES)}，收到：{line!r}")
    return line


class DailyReportWriter:
    def __init__(
        self,
        storage: Storage,
        clock: BusinessClock,
        policy: RoleContext,
        engine: Any = None,
    ) -> None:
        self.storage = storage
        self.clock = clock
        self.policy = policy
        # engine 用于两件事：核对应报日历、把源里的待审日报「抄」进写入层再审核。
        self.engine = engine

    # ---------- 起草（补报） ----------

    def draft(
        self,
        *,
        date: str,
        line_id: str,
        planned_qty: Any,
        completed_qty: Any,
        inspected_qty: Any,
        qualified_qty: Any,
        note: str = "",
    ) -> DailyDraft:
        """补报草稿，落库为 `draft`。**不进入实绩**（草稿算未报）。"""
        self.policy.require(WRITE_SCOPE)
        day = self._own_date(date, line_id)
        line = self._own_line(line_id)

        # 已退回的日报：用户点「补报」其实是要改这一条（KN-02：沿用原记录）。
        # 自动转成 revise，前端/接口不必按状态换按钮，也不会多出一条日报。
        existing = self.storage.get_daily_report(day, line)
        if existing is not None and existing["status"] == "returned":
            return self.revise(
                date=day,
                line_id=line,
                planned_qty=planned_qty,
                completed_qty=completed_qty,
                inspected_qty=inspected_qty,
                qualified_qty=qualified_qty,
                note=note,
            )

        qty = check_quantities(planned_qty, completed_qty, inspected_qty, qualified_qty)
        self._assert_fillable(day, line)

        ts = self.clock.timestamp()
        draft = DailyDraft(
            date=day,
            line_id=line,
            report_id=report_id_for(day, line),
            note=note or "",
            created_by=self.policy.role_id,
            **qty,
        )
        self.storage.save_daily_report(
            {
                "date": day,
                "line_id": line,
                "report_id": draft.report_id,
                "note": draft.note,
                "status": "draft",
                "created_by": self.policy.role_id,
                "created_at": ts,
                "updated_at": ts,
                **qty,
            }
        )
        self.storage.log_audit(
            "daily.draft",
            actor=self.policy.role_id,
            role=self.policy.role_id,
            decision="pending",
            params={"date": day, "line_id": line, **qty},
            detail={"report_id": draft.report_id, "note": draft.note},
        )
        return draft

    # ---------- 修改（退回后） ----------

    def revise(
        self,
        *,
        date: str,
        line_id: str,
        planned_qty: Any,
        completed_qty: Any,
        inspected_qty: Any,
        qualified_qty: Any,
        note: str = "",
    ) -> DailyDraft:
        """退回后修改：沿用原 report_id 与原始提交人，状态仍为 `returned`。

        不直接把状态改回 `draft`：`draft` 在覆盖口径里算「未报」，
        退回待改是「未过审」，两者在报表上是不同的数（KN-01 §1.3）。
        """
        self.policy.require(WRITE_SCOPE)
        day = self._own_date(date, line_id)
        line = self._own_line(line_id)
        qty = check_quantities(planned_qty, completed_qty, inspected_qty, qualified_qty)

        row = self.storage.get_daily_report(day, line)
        if row is None:
            raise ValueError(f"{day} {line} 线写入层没有可修改的日报；缺报请先补报")
        if row["status"] != "returned":
            raise ValueError(
                f"{day} {line} 线当前状态为「{STATUS_LABEL.get(row['status'], row['status'])}」，"
                "只有「已退回」的日报可以修改"
            )

        ts = self.clock.timestamp()
        updated = {
            **row,
            "note": note or "",
            "updated_at": ts,
            **qty,
        }
        self.storage.save_daily_report(updated)
        self.storage.log_audit(
            "daily.revise",
            actor=self.policy.role_id,
            role=self.policy.role_id,
            decision="ok",
            params={"date": day, "line_id": line, **qty},
            detail={"report_id": row["report_id"]},
        )
        return DailyDraft(
            date=day,
            line_id=line,
            report_id=row["report_id"],
            note=updated["note"],
            status="returned",
            created_by=row.get("created_by") or "",
            **qty,
        )

    # ---------- 提交待审 ----------

    def submit(self, *, date: str, line_id: str = "") -> DailyReceipt:
        """草稿 / 已退回 → 待审核。重复提交幂等（不报错、不改时间戳）。"""
        self.policy.require(WRITE_SCOPE)
        # OA 流程路由：提交/重提日报须在配置内（submit|resubmit / filler / daily）。
        # submit 与 resubmit 对填报员族均授权、权限等价，此处统一按 submit 校验。
        require_route(self.engine, self.policy, action="submit", object_type="daily")
        day = self._own_date(date, line_id)
        line = self._own_line(line_id)

        row = self.storage.get_daily_report(day, line)
        if row is None:
            src = self._source_row(day, line)
            if src is None:
                raise ValueError(f"{day} {line} 线没有日报可提交；缺报请先补报")
            # 源里本来就是待审/已通过：提交是幂等的，不用再造一条
            return self._receipt(row=src, changed=False, message="该日报在源数据中已是待审/已通过，无需重复提交")

        if row["status"] == "submitted":
            return self._receipt(row=row, changed=False, message="已处于待审核，无需重复提交")
        if row["status"] == "approved":
            raise ValueError(f"{day} {line} 线日报已审核通过并锁定，不能再提交")

        ts = self.clock.timestamp()
        updated = {**row, "status": "submitted", "submitted_at": ts, "updated_at": ts}
        self.storage.save_daily_report(updated)
        self.storage.log_audit(
            "daily.submit",
            actor=self.policy.role_id,
            role=self.policy.role_id,
            decision="ok",
            params={"date": day, "line_id": line},
            detail={"report_id": row["report_id"], "from": row["status"], "to": "submitted"},
        )
        return self._receipt(row=updated, changed=True, message="已提交待审核")

    # ---------- 审核通过 ----------

    def approve(self, *, date: str, line_id: str = "") -> DailyReceipt:
        """待审核 → 已通过（锁定，进入实绩）。重复审核幂等。"""
        self.policy.require(AUDIT_SCOPE)
        # OA 流程路由：审核日报须在配置内（approve / supervisor / daily）。
        require_route(self.engine, self.policy, action="approve", object_type="daily")
        day = _parse_date(date)
        line = _check_line_value(line_id)

        row = self.storage.get_daily_report(day, line)
        if row is None:
            src = self._source_row(day, line)
            if src is None:
                raise ValueError(f"{day} {line} 线没有可审核的日报（缺报需先补报）")
            if src["status"] == "approved":
                return self._receipt(row=src, changed=False, message="该日报在源数据中已审核通过")
            row = self._seed_from_source(src)

        if row["status"] == "approved":
            return self._receipt(row=row, changed=False, message="已审核通过，无需重复审核")
        if row["status"] != "submitted":
            raise ValueError(
                f"{day} {line} 线当前状态为「{STATUS_LABEL.get(row['status'], row['status'])}」，"
                "只有「待审核」可以审核通过"
            )

        ts = self.clock.timestamp()
        updated = {
            **row,
            "status": "approved",
            "audited_by": self.policy.role_id,
            "audited_at": ts,
            "audit_note": "",
            "updated_at": ts,
        }
        self.storage.save_daily_report(updated)
        self.storage.log_audit(
            "daily.approve",
            actor=self.policy.role_id,
            role=self.policy.role_id,
            decision="ok",
            params={"date": day, "line_id": line},
            detail={"report_id": row["report_id"], "from": row["status"], "to": "approved"},
        )
        return self._receipt(row=updated, changed=True, message="已审核通过，进入实绩统计")

    # ---------- 退回 ----------

    def return_back(self, *, date: str, reason: str, line_id: str = "") -> DailyReceipt:
        """待审核 → 已退回（必须写理由）。退回后沿用原 report_id。"""
        self.policy.require(AUDIT_SCOPE)
        # OA 流程路由：退回日报须在配置内（return / supervisor / daily）。
        require_route(self.engine, self.policy, action="return", object_type="daily")
        day = _parse_date(date)
        line = _check_line_value(line_id)
        reason = (reason or "").strip()
        if not reason:
            raise ValueError("退回必须填写理由（说明哪里不对、需要怎么改）")

        row = self.storage.get_daily_report(day, line)
        if row is None:
            src = self._source_row(day, line)
            if src is None:
                raise ValueError(f"{day} {line} 线没有可退回的日报（缺报需先补报）")
            if src["status"] != "submitted":
                raise ValueError(
                    f"{day} {line} 线源数据状态为「{STATUS_LABEL.get(src['status'], src['status'])}」，"
                    "只有「待审核」可以退回"
                )
            row = self._seed_from_source(src)

        if row["status"] == "returned":
            return self._receipt(row=row, changed=False, message="已处于退回状态，无需重复退回")
        if row["status"] == "approved":
            raise ValueError(f"{day} {line} 线日报已审核通过并锁定，不能退回")
        if row["status"] != "submitted":
            raise ValueError(
                f"{day} {line} 线当前状态为「{STATUS_LABEL.get(row['status'], row['status'])}」，"
                "只有「待审核」可以退回"
            )

        ts = self.clock.timestamp()
        updated = {
            **row,
            "status": "returned",
            "audited_by": self.policy.role_id,
            "audited_at": ts,
            "audit_note": reason,
            "updated_at": ts,
        }
        self.storage.save_daily_report(updated)
        self.storage.log_audit(
            "daily.return",
            actor=self.policy.role_id,
            role=self.policy.role_id,
            decision="returned",
            params={"date": day, "line_id": line},
            detail={"report_id": row["report_id"], "reason": reason},
        )
        return self._receipt(row=updated, changed=True, message=f"已退回：{reason}")

    # ---------- 回查 ----------

    def get(self, *, date: str, line_id: str = "") -> dict[str, Any] | None:
        """回查一天一线：写入层优先，没有则回落到源数据（只读）。"""
        self.policy.require("daily.read")
        day = _parse_date(date)
        line = self._own_line(line_id)
        row = self.storage.get_daily_report(day, line)
        if row is not None:
            return {**row, "source_layer": "write"}
        src = self._source_row(day, line)
        return {**src, "source_layer": "source"} if src else None

    def list_mine(
        self,
        *,
        status: str | None = None,
        limit: int = 50,
        include_source: bool = False,
    ) -> list[dict[str, Any]]:
        """列出本线（或全部，主管）的日报。

        默认只看**写入层**（本队补报/审核过的），这是页面「我的办理记录」的语义。
        `include_source=True` 时再回落只读源数据——只有智能体的
        `daily_list_reports` 需要它：题面示例「哪一条线还有日报没通过审核」
        问的是**全部**未过审日报，而写入层只有「本队碰过」的那几条，
        只查写入层会让智能体回答「没有」，而源数据里实际有 9 条 submitted。
        """
        self.policy.require("daily.read")
        line = self.policy.line
        statuses = (status,) if status else None
        written = self.storage.list_daily_reports(
            line_id=line, statuses=statuses, limit=limit
        )
        if self.engine is None or not include_source:
            return written

        # 写入层已覆盖的业务键要排除，否则同一天同一条线会出现两次
        seen = {
            (r["date"], r["line_id"])
            for r in self.storage.list_daily_reports(limit=10000)
        }

        sql = (
            "SELECT report_id, CAST(date AS VARCHAR) AS date, line_id, planned_qty,"
            " completed_qty, inspected_qty, qualified_qty, note, status"
            " FROM mes_产线日报与应报日历 WHERE 1 = 1"
        )
        params: dict[str, Any] = {}
        if line:
            sql += " AND line_id = $line_id"
            params["line_id"] = line
        if status:
            sql += " AND status = $status"
            params["status"] = status
        sql += " ORDER BY date DESC LIMIT $limit"
        params["limit"] = int(limit)

        try:
            cols, rows = self.engine.query(sql, params)
        except Exception:  # noqa: BLE001 - 源查询失败不该让列表整体崩
            return written

        out = list(written)
        for raw in rows:
            rec = dict(zip(cols, raw, strict=False))
            rec["date"] = str(rec["date"])[:10]
            if (rec["date"], rec["line_id"]) in seen:
                continue
            rec["source_layer"] = "source"
            out.append(rec)

        out.sort(
            key=lambda r: (str(r.get("date") or ""), str(r.get("line_id") or "")),
            reverse=True,
        )
        return out[:limit]

    # ---------- 内部 ----------

    def _own_line(self, line_id: str) -> str:
        """绑线身份只能操作本线；越线请求明确拒答并留痕。

        KN-02 §2.1：产线从登录身份取得。因此绑线身份**不传产线**时
        默认落到本线，而不是报「缺参数」——填报员根本没机会选别的线。
        """
        bound = self.policy.line
        if not line_id and bound:
            return bound
        line = _check_line_value(line_id)
        if bound and line != bound:
            # R6 要求「越权不生效」，但没有痕迹就无法自证拦截发生过。
            self.storage.log_audit(
                "permission.denied",
                actor=self.policy.role_id,
                role=self.policy.role_id,
                decision="denied",
                detail={"scope": "daily.line", "target": line, "bound": bound},
            )
            raise PermissionDenied(
                "daily.line",
                self.policy.role_id,
                target=f"{line} 线（本身份只允许操作 {bound} 线）",
            )
        return line

    def _own_date(self, day: str, line_id: str) -> str:
        """日期合法性 + 不能为未来 + 必须是应报日。"""
        day = _parse_date(day)
        if day > self.clock.business_date():
            raise ValueError(
                f"不能为未来日期补报：{day} 晚于业务时点 {self.clock.business_date()}"
            )
        self._assert_required_day(day, _check_line_value(line_id))
        return day

    def _assert_required_day(self, day: str, line: str) -> None:
        if self.engine is None:
            return
        _cols, rows = self.engine.query(
            "SELECT required FROM cal_产线日报与应报日历"
            " WHERE date = $date AND line_id = $line_id",
            {"date": day, "line_id": line},
        )
        if not rows:
            raise ValueError(f"{day} 不在应报日历内（{line} 线）")
        if not rows[0][0]:
            raise ValueError(f"{day} {line} 线是免报日，无需补报")

    def _assert_fillable(self, day: str, line: str) -> None:
        """同一业务键只能有一条「活」的日报：避免补报与源数据打架。"""
        row = self.storage.get_daily_report(day, line)
        if row is not None:
            raise ValueError(
                f"{day} {line} 线写入层已有日报（{STATUS_LABEL.get(row['status'], row['status'])}），"
                "请走对应动作（提交 / 修改 / 审核），不要重复补报"
            )
        src = self._source_row(day, line)
        if src is None:
            return
        if src["status"] == "approved":
            raise ValueError(f"{day} {line} 线日报已审核通过，无需补报")
        raise ValueError(
            f"{day} {line} 线已有待审日报（{src['report_id']}），"
            "请由主管审核或退回，不要重复补报"
        )

    def _source_row(self, day: str, line: str) -> dict[str, Any] | None:
        """读源里的那一天（只读）。"""
        if self.engine is None:
            return None
        cols, rows = self.engine.query(
            "SELECT report_id, CAST(date AS VARCHAR) AS date, line_id, planned_qty,"
            " completed_qty, inspected_qty, qualified_qty, note, status"
            " FROM mes_产线日报与应报日历 WHERE date = $date AND line_id = $line_id",
            {"date": day, "line_id": line},
        )
        if not rows:
            return None
        row = dict(zip(cols, rows[0], strict=False))
        row["date"] = str(row["date"])[:10]
        return row

    def _seed_from_source(self, src: dict[str, Any]) -> dict[str, Any]:
        """把源里的待审日报复制进写入层，以便审核/退回。

        这不是「再写一条日报」——业务键相同，写入层会覆盖源视图里的那一条；
        report_id 沿用源编号，审计里能看出这条结论是针对哪张单子做的。
        """
        ts = self.clock.timestamp()
        row = {
            **src,
            "created_by": "source",
            "created_at": ts,
            "updated_at": ts,
        }
        self.storage.save_daily_report(row)
        self.storage.log_audit(
            "daily.seed",
            actor=self.policy.role_id,
            role=self.policy.role_id,
            decision="ok",
            params={"date": src["date"], "line_id": src["line_id"]},
            detail={"report_id": src["report_id"], "status": src["status"]},
        )
        return row

    def _receipt(
        self, *, row: dict[str, Any], changed: bool, message: str
    ) -> DailyReceipt:
        return DailyReceipt(
            date=str(row.get("date"))[:10],
            line_id=str(row.get("line_id") or ""),
            report_id=str(row.get("report_id") or ""),
            status=str(row.get("status") or ""),
            changed=changed,
            record=row,
            message=message,
        )


def describe_draft(draft: DailyDraft) -> str:
    """把草稿渲染成「确认卡」——用户确认后才提交。"""
    lines = [
        "补报确认",
        f"  日期    : {draft.date}",
        f"  产线    : {draft.line_id} 线",
        f"  计划量  : {draft.planned_qty}",
        f"  完工量  : {draft.completed_qty}",
        f"  检验量  : {draft.inspected_qty}",
        f"  合格量  : {draft.qualified_qty}",
        f"  异常说明: {draft.note or '（无）'}",
        f"  日报编号: {draft.report_id}（沿用素材编号规则）",
        f"  当前状态: {STATUS_LABEL.get(draft.status, draft.status)}（尚未提交，不进实绩）",
    ]
    return "\n".join(lines)


def check_scope(policy: RoleContext) -> None:
    """显式检查写权限，便于上层给出清晰提示。"""
    if not policy.can(WRITE_SCOPE):
        raise PermissionDenied(WRITE_SCOPE, policy.role_id)
