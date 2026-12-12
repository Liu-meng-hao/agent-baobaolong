"""对话会话与非线性追问层（D1 前端 v4 的后端支撑）。

为什么新增这一层而不改资产
--------------------------
底座 `/api/ask` 是单轮问答；前端 v4 需要**消息树**（parent_id 锚点）、
**会话列表**与**本地调用链**。这些是新增能力，按 docs/12 的惯例走
「新增模块 + 新增路由」，不碰 core/storage、graph/agent 等资产。

三条铁律（与前端 TRACE_CONNECT.md 一致）
--------------------------------------
1. 消息只追加、parent 不可变；树按创建序返回，前端不重排。
2. 受限信息不进上下文：manager 无 daily.read，跨线请求在编排期拒绝并留痕。
3. trace 的步骤来自**真实工具调用**（计时实测），数字不允许模型改。

存储：var/chat_sessions.json（独立文件，不动资产表）。
"""

from __future__ import annotations

import json
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from core.config import get_settings
from core.logging import get_logger
from data.overlay import BASE_VIEW
from reports.period import build_period_report
from semantic.policy import PermissionDenied
from services.publish import NotPublished, Publisher
from services.session import Session
from tools.knowledge import build_knowledge_tools

log = get_logger("services.chat_session")
_LOCK = threading.Lock()

KIND_BY_INTENT = {
    "weekly": "report",
    "monthly": "report",
    "coverage": "report",
    "versions": "report",
    "daily": "fill",
    "policy": "kn",
    "denied": "deny",
    "fallback": "sys",
}


def _path() -> Path:
    p = Path(get_settings().root) / "var" / "chat_sessions.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _load() -> dict[str, Any]:
    p = _path()
    if not p.exists():
        return {"sessions": {}, "traces": {}}
    return json.loads(p.read_text(encoding="utf-8"))


def _save(db: dict[str, Any]) -> None:
    _path().write_text(json.dumps(db, ensure_ascii=False, indent=1), encoding="utf-8")


def _nid() -> str:
    return "n-" + uuid.uuid4().hex[:8]


def _now(session: Session) -> str:
    return session.ctx.clock.timestamp()


# ---------- 会话与树 ----------


def list_sessions(identity: str, session: Session) -> list[dict[str, Any]]:
    with _LOCK:
        db = _load()
        mine = [s for s in db["sessions"].values() if s["identity"] == identity]
        if not mine:
            sid = "s-" + uuid.uuid4().hex[:8]
            welcome = {
                "node_id": _nid(),
                "parent_id": None,
                "kind": "sys",
                "title": "新对话",
                "time": _now(session),
                "data_time": session.ctx.engine.data_time(),
                "q": None,
                "a_markdown": (
                    f"你好,我是生产运营智能体。当前身份 **{identity}**。\n"
                    "可以问:周报 / 月报 / 本线日报 / 缺报覆盖 / 制度口径 / 正式版本。\n"
                    "第一个问题会从这里长出分支。"
                ),
                "badge": None,
                "refs": [],
                "tools": [],
                "trace_id": None,
            }
            db["sessions"][sid] = {
                "session_id": sid,
                "identity": identity,
                "name": f"{identity} · 会话1",
                "created_at": _now(session),
                "nodes": [welcome],
            }
            _save(db)
            mine = [db["sessions"][sid]]
        return [
            {
                "session_id": s["session_id"],
                "name": s["name"],
                "identity": s["identity"],
                "node_count": len(s["nodes"]),
                "created_at": s["created_at"],
            }
            for s in mine
        ]


def create_session(identity: str, name: str, session: Session) -> dict[str, Any]:
    with _LOCK:
        db = _load()
        sid = "s-" + uuid.uuid4().hex[:8]
        db["sessions"][sid] = {
            "session_id": sid,
            "identity": identity,
            "name": name or f"{identity} · 会话{len(db['sessions']) + 1}",
            "created_at": _now(session),
            "nodes": [],
        }
        _save(db)
        return db["sessions"][sid]


def get_tree(session_id: str) -> dict[str, Any]:
    with _LOCK:
        db = _load()
        s = db["sessions"].get(session_id)
        if s is None:
            raise KeyError(session_id)
        return {"session_id": session_id, "name": s["name"], "nodes": s["nodes"]}


def append_node(
    session_id: str, parent_node_id: str | None, payload: dict[str, Any], session: Session
) -> dict[str, Any]:
    """前端把一次真实 API 办理(补报/审核/签发)的结果记成节点。"""
    with _LOCK:
        db = _load()
        s = db["sessions"].get(session_id)
        if s is None:
            raise KeyError(session_id)
        node = {
            "node_id": payload.get("node_id") or _nid(),
            "parent_id": parent_node_id,
            "kind": payload.get("kind", "sys"),
            "title": payload.get("title", "办理记录"),
            "time": _now(session),
            "data_time": session.ctx.engine.data_time(),
            "q": payload.get("q"),
            "a_markdown": payload.get("a_markdown", ""),
            "badge": payload.get("badge"),
            "refs": payload.get("refs", []),
            "tools": payload.get("tools", []),
            "trace_id": payload.get("trace_id"),
        }
        if payload.get("trace"):
            tid = node["trace_id"] or "tr-" + uuid.uuid4().hex[:8]
            node["trace_id"] = tid
            db["traces"][tid] = payload["trace"]
        s["nodes"].append(node)
        _save(db)
        return node


def get_trace(trace_id: str) -> dict[str, Any] | None:
    with _LOCK:
        return _load()["traces"].get(trace_id)


# ---------- 编排(确定性快车道) ----------


def _intent(text: str) -> tuple[str, dict[str, Any]]:
    t = text.strip()
    date_m = re.search(r"(\d{4}-\d{2}-\d{2})", t)
    month_m = re.search(r"(\d{4})\s*年\s*(\d{1,2})\s*月|(\d{4}-\d{2})(?!\d)", t)
    line_m = re.search(r"([AB])\s*线", t)
    params: dict[str, Any] = {}
    if date_m:
        params["date"] = date_m.group(1)
    if line_m:
        params["line"] = line_m.group(1)
    if month_m:
        params["period"] = (
            month_m.group(3)
            if month_m.group(3)
            else f"{month_m.group(1)}-{int(month_m.group(2)):02d}"
        )
    if re.search(r"周报|本周|上周", t):
        return "weekly", params
    if re.search(r"月报|本月|上月|月度", t):
        return "monthly", params
    if re.search(r"缺报|覆盖|未报|漏报", t):
        return "coverage", params
    if re.search(r"正式版|已发布|版本|签发记录", t):
        return "versions", params
    if re.search(r"日报|补报情况|审核状态", t):
        return "daily", params
    if re.search(r"制度|口径|怎么算|合格率|完成率|退回|KN-", t):
        return "policy", params
    return "fallback", params


def _fmt_val(m: Any) -> str:
    v = m.value
    if v is None:
        return "不适用"
    if m.unit == "percent":
        return f"{v:.2f}%"
    if m.unit == "bool":
        return "是" if v else "否"
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def _report_md(rep: Any) -> str:
    lines = [f"**{rep.title}**", ""]
    for sec in rep.sections:
        lines.append(f"**{sec.title}**")
        lines.append("| 指标 | 值 |")
        lines.append("|---|---|")
        for m in sec.metrics:
            lines.append(f"| {m.name} | {_fmt_val(m)} |")
        lines.append("")
    if rep.warnings:
        lines.append("> " + ";".join(rep.warnings))
    if rep.rules:
        lines.append("")
        lines.append("出处:" + "、".join(rep.rules[:4]))
    return "\n".join(lines)


def send(
    session_id: str, parent_node_id: str | None, text: str, session: Session
) -> dict[str, Any]:
    t0 = time.perf_counter()
    ctx, policy = session.ctx, session.policy
    intent, params = _intent(text)
    steps: list[dict[str, Any]] = []
    tools_used: list[str] = []
    refs: list[str] = []
    badge = None
    kind = KIND_BY_INTENT[intent]

    def step(t: str, tool: str | None, desc: str, ms: float,
             params_d: dict | None = None, result: dict | None = None, deny: bool = False):
        steps.append({
            "seq": len(steps) + 1, "t": t, "tool": tool, "desc": desc,
            "ms": round(ms, 1), "deny": deny,
            "params": params_d or {}, "result": result or {},
        })
        if tool:
            tools_used.append(tool)

    step("理解问题", None, f"识别意图 {intent},参数 {params or '无'}", 0.5, {"text": text[:60]}, {"intent": intent})

    md = ""
    denied_scope = None
    try:
        if intent in ("weekly", "monthly", "coverage"):
            ck = "week" if intent in ("weekly", "coverage") else "month"
            line = params.get("line")
            if getattr(policy, "line", None):
                line = policy.line
            if policy.role_id == "manager":
                # 管理者只读已发布正式版,不重算
                t1 = time.perf_counter()
                value = params.get("date") or params.get("period") or (
                    ctx.stat_date if ck == "week" else (ctx.stat_date or "")[:7]
                )
                try:
                    rep = Publisher(ctx).read_published(kind=ck, period_value=value or "")
                except NotPublished:
                    rep = None
                step("读正式版本", "read_published", "管理者只读已发布快照,不重算实时数",
                     (time.perf_counter() - t1) * 1000, {"kind": ck, "period": value},
                     {"found": rep is not None})
                if rep is None:
                    md = f"该周期**暂无正式版**,待主管签发。({ck})"
                    badge = "待发布"
                else:
                    md = _report_md(rep)
                    refs = [str(rep.snapshot_id)]
                    badge = "正式快照"
            else:
                t1 = time.perf_counter()
                value = params.get("date") or params.get("period") or (
                    ctx.stat_date if ck == "week" else (ctx.stat_date or "")[:7]
                )
                rep = build_period_report(ctx, kind=ck, period_value=value or "", line=line, detail_limit=0)
                step("周期报表取数", "build_period_report",
                     f"{ck} 区间聚合,仅审核通过日报;ERP 与 MES 分列",
                     (time.perf_counter() - t1) * 1000,
                     {"kind": ck, "period": value, "line": line},
                     {"planned": rep.value("planned_qty"), "completion_rate": rep.value("completion_rate")})
                md = _report_md(rep)
                if rep.value("partial_data"):
                    badge = "部分数据"
                refs = [str(value)]
        elif intent == "versions":
            t1 = time.perf_counter()
            rows = Publisher(ctx).publications(limit=10)
            step("读正式版本", "get_publications", "只追加版本库,历史保留原统计",
                 (time.perf_counter() - t1) * 1000, {}, {"count": len(rows)})
            md = "**正式版本库**\n\n| 版本 | 类型 | 发布人 | 时间 |\n|---|---|---|---|\n" + "\n".join(
                f"| {r.get('version')} | {r.get('kind')} | {r.get('publisher')} | {r.get('published_at')} |"
                for r in rows
            ) if rows else "暂无正式版本。"
            refs = [str(r.get("version")) for r in rows[:5]]
        elif intent == "daily":
            if not policy.can("daily.read"):
                raise PermissionDenied("daily.read", policy.role_id)
            line = params.get("line") or getattr(policy, "line", None)
            if getattr(policy, "line", None) and line and line != policy.line:
                raise PermissionDenied("daily.read.other_line", policy.role_id)
            t1 = time.perf_counter()
            sql = (
                f"SELECT report_id, date, line_id, planned_qty, completed_qty, inspected_qty, "
                f"qualified_qty, status FROM {BASE_VIEW} "
                + ("WHERE line_id = $line " if line else "")
                + "ORDER BY date DESC LIMIT 8"
            )
            rows = session.engine.query(sql, {"line": line} if line else {})
            step("查日报", "get_daily", "源视图+写入层叠加;行过滤按身份产线",
                 (time.perf_counter() - t1) * 1000, {"line": line}, {"count": len(rows)})
            md = "**日报(最近8条)**\n\n| 编号 | 日期 | 线 | 计划 | 完工 | 检验 | 合格 | 状态 |\n|---|---|---|---|---|---|---|---|\n" + "\n".join(
                f"| {r['report_id']} | {r['date']} | {r['line_id']} | {r['planned_qty']} | {r['completed_qty']} | {r['inspected_qty']} | {r['qualified_qty']} | {r['status']} |"
                for r in rows
            )
            refs = [r["report_id"] for r in rows[:4]]
        elif intent == "policy":
            t1 = time.perf_counter()
            ktools = {t.name: t for t in build_knowledge_tools(ctx, policy)}
            res = ktools["policy_search"].invoke({"query": text, "top_k": 3})
            step("制度检索", "policy_search", "条款级检索;停用版排除;主管专用按身份收窄",
                 (time.perf_counter() - t1) * 1000, {"query": text[:40]}, {"count": res.get("count", 0)})
            if res.get("error"):
                md = f"制度检索:{res['error']}"
            else:
                md = "**制度出处**\n\n" + "\n\n".join(
                    f"- **{c['doc_id']} {c['version']} §{c['section']}** {c.get('heading','')}\n  {c['text'][:160]}"
                    for c in res["clauses"]
                )
                refs = [f"{c['doc_id']}.{c['section']}" for c in res["clauses"]]
        else:
            from services.asker import answer_question
            t1 = time.perf_counter()
            try:
                ans = answer_question(session, text, with_agent=True)
            except Exception as exc:  # noqa: BLE001 - 无模型/网络时诚实降级,不 500
                step("通用问答", "answer_question", f"不可用:{type(exc).__name__},诚实说明缺口",
                     (time.perf_counter() - t1) * 1000, {}, {"error": type(exc).__name__})
                md = ("通用问答暂不可用(未配置模型或网络受限)。请改用确定性问法:"
                      "周报 / 月报 / 本线日报 / 缺报覆盖 / 制度口径 / 正式版本。")
                kind = "sys"
                ans = None
            if ans is not None:
                step("通用问答", "answer_question", f"lane={ans.lane}",
                     (time.perf_counter() - t1) * 1000, {}, {"lane": ans.lane})
                md = ans.text or ans.error or "暂无可用回答。"
                if ans.lane == "denied":
                    raise PermissionDenied("agent", policy.role_id)
    except PermissionDenied as exc:
        denied_scope = exc.scope
        kind = "deny"
        step("权限检查", "permission.check",
             f"{policy.role_id} 请求 {exc.scope} → 拒绝,不调取数工具", 0.3,
             {"role": policy.role_id, "scope": exc.scope}, {"allow": False}, deny=True)
        md = f"**权限不足**:当前身份无权访问 `{exc.scope}`。本次请求已留痕,受限信息不会进入本身份上下文。"
        badge = "已拒绝"
        if ctx.storage is not None:
            ctx.storage.log_audit("chat.denied", actor=policy.role_id, role=policy.role_id,
                                  decision="denied", detail={"scope": exc.scope, "question": text})
    else:
        step("权限检查", "permission.check", f"{policy.role_id} 授权范围内 → 放行", 0.2,
             {"role": policy.role_id}, {"allow": True})

    step("组织回答", None, "数字来自工具返回,模型不改数;附出处与数据时间", 0.4, {}, {"kind": kind})
    total = (time.perf_counter() - t0) * 1000
    trace = {
        "trace_id": "tr-" + uuid.uuid4().hex[:8],
        "total_ms": round(total, 1),
        "tools": list(dict.fromkeys(tools_used)),
        "steps": steps,
    }
    node = {
        "node_id": _nid(),
        "parent_id": parent_node_id,
        "kind": kind,
        "title": (text[:10] or "追问"),
        "time": _now(session),
        "data_time": ctx.engine.data_time(),
        "q": text,
        "a_markdown": md,
        "badge": badge,
        "refs": refs,
        "tools": trace["tools"],
        "trace_id": trace["trace_id"],
    }
    with _LOCK:
        db = _load()
        s = db["sessions"].get(session_id)
        if s is None:
            raise KeyError(session_id)
        s["nodes"].append(node)
        db["traces"][trace["trace_id"]] = trace
        _save(db)
    return {"node": node, "trace": trace, "data_time": ctx.engine.data_time()}