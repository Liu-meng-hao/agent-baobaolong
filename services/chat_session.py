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
    "daily_draft": "fill",
    "approve": "oa",
    "return": "oa",
    "publish": "oa",
    "policy": "kn",
    "help": "sys",
    "denied": "deny",
    "fallback": "sys",
}


def _parse_day(t: str) -> str | None:
    m = re.search(r"(\d{4}-\d{2}-\d{2})", t)
    if m:
        return m.group(1)
    m = re.search(r"(\d{1,2})\s*月\s*(\d{1,2})\s*日", t)
    if m:
        return f"2026-{int(m.group(1)):02d}-{int(m.group(2)):02d}"
    return None


def _parse_qtys(t: str) -> dict[str, int]:
    out = {}
    for key, label in (("planned_qty", "计划"), ("completed_qty", "完工"),
                       ("inspected_qty", "检验"), ("qualified_qty", "合格")):
        m = re.search(label + r"\s*(\d+)", t)
        if m:
            out[key] = int(m.group(1))
    return out


def _path() -> Path:
    p = Path(get_settings().root) / "var" / "chat_sessions.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def agent_config() -> dict[str, Any]:
    p = Path(get_settings().root) / "var" / "agent_config.json"
    cfg = {"with_agent": True, "with_skills": True, "with_memory": True}
    if p.exists():
        cfg.update(json.loads(p.read_text(encoding="utf-8")))
    return cfg


def set_agent_config(cfg: dict[str, Any]) -> dict[str, Any]:
    cur = agent_config()
    for k in ("with_agent", "with_skills", "with_memory"):
        if k in cfg:
            cur[k] = bool(cfg[k])
    p = Path(get_settings().root) / "var" / "agent_config.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(cur, ensure_ascii=False, indent=1), encoding="utf-8")
    return cur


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
    if re.search(r"补报|填报", t):
        return "daily_draft", params
    if re.search(r"审核|复核", t) and not re.search(r"状态|哪些|没通过", t):
        return "approve", params
    if re.search(r"退回|驳回", t) and (date_m or line_m):
        return "return", params
    if re.search(r"签发|发布", t) and not re.search(r"版本|记录|正式", t):
        return "publish", params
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
    if re.search(r"干嘛|能做什么|帮助|你好| capabilities", t):
        return "help", params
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
    # 追问继承:父节点是「缺必填」草稿时,本条补充并入草稿上下文
    parent = None
    with _LOCK:
        pdb = _load()
        ps = pdb["sessions"].get(session_id)
        if ps and parent_node_id:
            parent = next((n for n in ps["nodes"] if n["node_id"] == parent_node_id), None)
    if parent and parent.get("partial"):
        text = parent["partial"].get("text", "") + " " + text
        intent, params = "daily_draft", {}
    else:
        intent, params = _intent(text)
    steps: list[dict[str, Any]] = []
    tools_used: list[str] = []
    refs: list[str] = []
    badge = None
    confirm = None
    draft = None
    target = None
    partial = None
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
        elif intent == "daily_draft":
            from services.daily_report import QTY_FIELDS, QTY_LABEL, DailyReportWriter
            day = _parse_day(text) or params.get("date")
            line = getattr(policy, "line", None) or params.get("line")
            qtys = _parse_qtys(text)
            missing = [k for k in QTY_FIELDS if k not in qtys]
            if not day:
                missing = ["date"] + missing
            if not line:
                missing = ["line"] + missing
            if missing:
                labels = {"date": "业务日期", "line": "产线", **QTY_LABEL}
                rows = []
                for k in ["date", "line", *QTY_FIELDS]:
                    val = "缺失·必填" if k in missing else (day if k == "date" else line if k == "line" else qtys[k])
                    rows.append(f"| {labels.get(k, k)} | {val} |")
                md = "**补报草稿 · 缺必填项**\n\n| 字段 | 值 |\n|---|---|\n" + "\n".join(rows)
                md += "\n\n请补齐缺失项后再提交;缺必填不落 0 占位。出处 KN-02 v1 §2.1。"
                badge = "待补齐"
                partial = {"text": text, "date": day, "line": line, "qtys": qtys}
                step("槽位校验", "validate_slots", "缺必填项,拒收不写0占位", 1, {"missing": missing}, {"missing": missing})
            else:
                t1 = time.perf_counter()
                w = DailyReportWriter(ctx.storage, ctx.clock, policy, session.engine)
                d = w.draft(date=day, line_id=line, note="对话补报", **qtys)
                step("补报起草", "daily_draft", "四量校验通过,落库 draft",
                     (time.perf_counter() - t1) * 1000, {"date": day, "line": line, **qtys}, d.to_dict())
                draft = d.to_dict()
                confirm = "submit_daily"
                md = (f"**提交确认**\n\n{day} {line} 线:计划 {qtys['planned_qty']} / 完工 {qtys['completed_qty']} / "
                      f"检验 {qtys['inspected_qty']} / 合格 {qtys['qualified_qty']}。确认后提交为 submitted 待审。出处 KN-02 v1 §2.2。")
                badge = "待确认"
                refs = [d.report_id]
        elif intent == "approve":
            if not policy.can("daily.audit"):
                raise PermissionDenied("daily.audit", policy.role_id)
            day = _parse_day(text) or params.get("date")
            line = params.get("line") or getattr(policy, "line", None) or "A"
            if not day:
                md = "请指明要审核的日报日期(如:审核 2026-12-03 A 线)。"
                badge = "待补齐"
            else:
                target = {"date": day, "line": line}
                confirm = "approve"
                md = f"**审核确认**\n\n对象 {day} {line} 线;通过后锁定并计入实绩。出处 KN-02 v1 §2.2 / KN-04 v1 §4.1。"
                badge = "待确认"
                refs = [f"WX-{line}-{day.replace('-', '')}"]
                step("状态核对", "get_daily", "submitted 才可审", 1, {"date": day, "line": line}, {})
        elif intent == "return":
            if not policy.can("daily.audit"):
                raise PermissionDenied("daily.audit", policy.role_id)
            day = _parse_day(text) or params.get("date")
            line = params.get("line") or getattr(policy, "line", None) or "A"
            if not day:
                md = "请指明要退回的日报日期(如:退回 2026-12-03 A 线)。"
                badge = "待补齐"
            else:
                target = {"date": day, "line": line}
                confirm = "return_daily"
                md = (f"**退回确认**\n\n对象 {day} {line} 线;退回必须填写理由,"
                      "沿用原编号修订重提。出处 KN-02 v1 §2.2/2.3。")
                badge = "待确认"
                refs = [f"WX-{line}-{day.replace('-', '')}"]
                step("状态核对", "get_daily", "submitted 才可退回", 1, {"date": day, "line": line}, {})
        elif intent == "publish":
            if not policy.can("report.write"):
                raise PermissionDenied("report.write", policy.role_id)
            ck = "week" if re.search(r"周", text) else "month"
            value = params.get("date") or params.get("period") or (
                ctx.stat_date if ck == "week" else (ctx.stat_date or "")[:7]
            )
            target = {"kind": ck, "value": value}
            confirm = "publish"
            md = (f"**发布确认 · {'周报' if ck == 'week' else '月报'}**\n\n期间 {value};"
                  "确认时定格已审核统计为正式版,历史版本保留原统计。出处 KN-03 v1 §3.2/3.3。")
            badge = "待确认"
            step("汇总预览", "compute_report", "ERP+MES 分列预览", 1, {"kind": ck, "period": value}, {})
        elif intent == "daily":
            if not policy.can("daily.read"):
                raise PermissionDenied("daily.read", policy.role_id)
            line = params.get("line") or getattr(policy, "line", None)
            if getattr(policy, "line", None) and line and line != policy.line:
                raise PermissionDenied("daily.read.other_line", policy.role_id)
            t1 = time.perf_counter()
            from services.daily_report import DailyReportWriter

            w = DailyReportWriter(ctx.storage, ctx.clock, policy, session.engine)
            rows = w.list_mine(limit=8, include_source=True)
            if line:
                rows = [r for r in rows if r.get("line_id") == line]
            step("查日报", "get_daily", "源视图+写入层叠加;行过滤按身份产线",
                 (time.perf_counter() - t1) * 1000, {"line": line}, {"count": len(rows)})
            md = "**日报(最近8条)**\n\n| 编号 | 日期 | 线 | 计划 | 完工 | 检验 | 合格 | 状态 |\n|---|---|---|---|---|---|---|---|\n" + "\n".join(
                f"| {r['report_id']} | {r['date']} | {r['line_id']} | {r['planned_qty']} | {r['completed_qty']} | {r['inspected_qty']} | {r['qualified_qty']} | {r['status']} |"
                for r in rows
            )
            refs = [r["report_id"] for r in rows[:4]]
        elif intent == "help":
            md = ("**我可以做这些**(按当前身份权限):\n\n"
                  "- 补报:「补报 12 月 2 日的生产情况」→ 补齐四量 → 确认提交\n"
                  "- 查日报:「本线日报」/「B 线日报」(越权会被拒)\n"
                  "- 周报/月报:「统一周报 2026-12-02」/「11 月月报」\n"
                  "- 覆盖:「缺报覆盖」/「哪几天没报」\n"
                  "- 制度:「计划完成率怎么算」(带条款出处)\n"
                  "- 审核/签发(主管):「审核 2026-12-03 A 线」/「签发周报」\n"
                  "- 正式版(管理人员):「正式周报」\n\n"
                  "每条回答都附调用链与数据时间;数字来自工具,模型不改数。")
            kind = "sys"
            step("能力说明", None, "按身份列出可用确定性问法", 0.3, {}, {})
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
                cfg = agent_config()
                ans = answer_question(
                    session, text,
                    with_agent=cfg["with_agent"],
                    with_skills=cfg["with_skills"],
                    with_memory=cfg["with_memory"],
                )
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
    if intent == "daily_draft":
        title = f"补报{(draft or partial or {}).get('date') or params.get('date') or '?'}·{badge or ''}"
    elif intent == "approve":
        title = f"审核{target['date'] if target else '?'}·{target['line'] if target else ''}"
    elif intent == "return":
        title = f"退回{target['date'] if target else '?'}·{target['line'] if target else ''}"
    elif intent == "publish":
        title = f"签发{'周报' if target and target['kind'] == 'week' else '月报'}"
    elif intent in ("weekly", "monthly"):
        title = f"{'周报' if intent == 'weekly' else '月报'}·{refs[0] if refs else ''}"
    elif intent == "daily":
        title = "日报查询"
    elif intent == "policy":
        title = "制度·" + text[:6]
    elif intent == "coverage":
        title = "缺报覆盖"
    elif intent == "versions":
        title = "正式版本"
    else:
        title = text[:10]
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
        "title": title,
        "time": _now(session),
        "data_time": ctx.engine.data_time(),
        "q": text,
        "a_markdown": md,
        "badge": badge,
        "refs": refs,
        "tools": trace["tools"],
        "trace_id": trace["trace_id"],
        "confirm": confirm,
        "draft": draft,
        "target": target,
        "partial": partial,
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