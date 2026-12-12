"""Web 层：页面 + JSON 接口。

核心设计：**页面、接口、智能体共用同一套权限**
--------------------------------------------
`/ui/*`（HTML 片段）与 `/api/*`（JSON）都走同一个 `current_session` 依赖，
而 session 里带着角色与 scope。所以：

- 换角色后，页面看不到的报表卡片，接口也一定拿不到；
- 不是「前端隐藏按钮」，是**服务端直接拒绝**。

这正是题面第 7 条「页面、接口、智能体须执行同一权限限制」的实现方式。
"""

from __future__ import annotations

import html
import json
import re
from collections.abc import Iterator
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as pkg_version
from typing import Any
from urllib.parse import quote, unquote, urlencode

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from api.chat import build_router
from core.config import Settings, get_settings
from core.llm import get_registry
from core.logging import get_logger
from semantic.policy import GUEST_ROLE_ID, PermissionDenied
from services.asker import answer_question
from services.session import Session, open_session

log = get_logger("api")
settings: Settings = get_settings()
templates = Jinja2Templates(directory=str(settings.root / "api" / "templates"))

app = FastAPI(title="Agent Base", version="1.0.0")


@app.middleware("http")
async def _no_store_frontend(request, call_next):
    """前端模块不缓存:保证改代码后刷新即生效(避免浏览器拿旧 ES module)。"""
    resp = await call_next(request)
    if request.url.path.startswith(("/d1static", "/webstatic")) or request.url.path in ("/", "/d1"):
        resp.headers["Cache-Control"] = "no-store"
    return resp


@app.on_event("startup")
def _import_source_daily() -> None:
    """启动导入给定日报(暂停自动执行:与 overlay 类型冲突待修;改用 CLI 手动导入)。"""
    return

# 静态资源本地化：断网也能跑，不依赖 CDN
_static_dir = settings.root / "api" / "static"
if _static_dir.is_dir():
    app.mount("/static", StaticFiles(directory=str(_static_dir)), name="static")

# D1 前端 v4:独立单文件应用(对话图/调用链/非线性追问),同源接 /api
_d1_dir = settings.root / "frontend" / "d1"
if _d1_dir.is_dir():
    app.mount("/d1static", StaticFiles(directory=str(_d1_dir)), name="d1static")

    @app.get("/d1", response_class=HTMLResponse)
    def d1_page() -> HTMLResponse:
        return HTMLResponse((_d1_dir / "index.html").read_text(encoding="utf-8"))

# 正式交付前端 frontend/web（零构建 ES modules，同源接 /api）
_web_dir = settings.root / "frontend" / "web"
if _web_dir.is_dir():
    app.mount("/webstatic", StaticFiles(directory=str(_web_dir)), name="webstatic")

    @app.get("/web", response_class=HTMLResponse)
    def web_page() -> HTMLResponse:
        return HTMLResponse((_web_dir / "index.html").read_text(encoding="utf-8"))

ROLE_COOKIE = "role"
ACTOR_COOKIE = "actor"


# ---------- 会话依赖（唯一权限入口）----------


def current_session(request: Request) -> Iterator[Session]:
    """按 cookie 里的角色开一次会话，请求结束即关。

    未选择身份 / 角色非法，一律落到 **guest（零权限）**：
    - 不给 manager：wx 包里 manager 能读正式报表，默认成 manager 等于
      未登录访客直接拿到管理权限，与「出错时给最小权限」相反；
    - 也不退到包内「第一顺位角色」：wx 包第一顺位是 line_a（有写权限），
      按声明顺序回落同样会放大权限；
    - guest 在角色表里不存在，所以不能交给 build_role，必须显式构造
      （否则每次请求都会抛 ValueError 变成 500）。

    用户从页面上选一次身份后才会带上 cookie，之后走正常角色路径。
    """
    role_id = request.cookies.get(ROLE_COOKIE) or GUEST_ROLE_ID
    actor = _decode_cookie(request.cookies.get(ACTOR_COOKIE) or "")

    try:
        session = open_session(role_id=role_id, actor=actor, settings=settings)
    except ValueError:
        # cookie 过期 / 角色被领域包删掉：退回 guest，并把脏 cookie 当成没选身份
        session = open_session(role_id=GUEST_ROLE_ID, actor="", settings=settings)

    try:
        yield session
    finally:
        session.close()


def _encode_cookie(value: str) -> str:
    """Cookie 头只能是 latin-1，中文姓名必须百分号编码。

    直接 set_cookie("刘洋") 会在 Starlette 里抛 UnicodeEncodeError —— 
    这类问题在本地中文环境才暴露，用测试钉死。
    """
    return quote(value, safe="")


def _decode_cookie(value: str) -> str:
    try:
        return unquote(value)
    except Exception:  # noqa: BLE001
        return value


# D1 对话会话/调用链路由(新增,不改资产);依赖注入避免循环导入
app.include_router(build_router(current_session))


def _session_info(session: Session) -> dict[str, Any]:
    return {
        "role": session.policy.role_id,
        "label": session.policy.label,
        "scopes": sorted(session.policy.scopes),
        "as_of": session.ctx.as_of,
        "stat_date": session.ctx.stat_date,
        "data_version": session.engine.data_version(),
        "data_time": session.engine.data_time(),
        "pack": session.pack.name,
        "pack_display": session.pack.display_name,
    }


# ---------- 健康检查 ----------


@app.get("/health")
def health() -> dict[str, Any]:
    pkgs: dict[str, str | None] = {}
    for name in ("langchain", "langgraph", "deepagents", "duckdb", "fastapi"):
        try:
            pkgs[name] = pkg_version(name)
        except PackageNotFoundError:
            pkgs[name] = None
    return {"status": "ok", "packages": pkgs, "business_now": settings.business_now}


# ---------- 会话 ----------


class RoleBody(BaseModel):
    role: str
    actor: str = ""


@app.get("/api/session")
def api_session(session: Session = Depends(current_session)) -> dict[str, Any]:
    return _session_info(session)


@app.post("/api/session/role")
def api_set_role(body: RoleBody) -> JSONResponse:
    role, actor, code = _validate_role(body.role, body.actor)
    if code:
        raise HTTPException(status_code=400, detail=_ROLE_ERRORS[code])

    resp = JSONResponse({"role": role, "actor": actor})
    resp.set_cookie(ROLE_COOKIE, role, httponly=True, samesite="lax")
    _write_actor_cookie(resp, actor)
    return resp


# 身份切换的失败原因。用固定枚举而不是把用户输入回显到页面，免得变成反射面。
_ROLE_ERRORS = {
    "unknown_role": "未知角色，身份未切换（可选角色以领域包声明为准）",
    "missing_actor": "该身份需要填写姓名（如：刘洋），否则按人名过滤与留档都对不上",
}


def _validate_role(role: str, actor: str) -> tuple[str, str, str | None]:
    """校验切换身份。返回 (role, actor, 错误码)。

    两道闸：
    1. 角色必须在领域包里声明过——不能靠 cookie 自封身份；
    2. **声明了 `needs_actor` 的身份**必须有姓名。用包里的声明判断，
       不写死 `role == "employee"`：换包后角色体系不同（wx 包没有 employee），
       写死的判断会让「需要署名」的规则悄悄失效。
    """
    actor = (actor or "").strip()
    declared = {r.id: r for r in settings_role_list()}
    spec = declared.get(role)
    if spec is None:
        return role, actor, "unknown_role"
    if spec.needs_actor and not actor:
        return role, actor, "missing_actor"
    # 不需要署名的身份（如管理者）清掉残留姓名，避免审计把角色记成某个人
    return role, (actor if spec.needs_actor else ""), None


def _write_actor_cookie(resp: Response, actor: str) -> None:
    """需要署名的身份写 cookie；其余身份删掉，避免审计把角色记成某个人。"""
    if actor:
        resp.set_cookie(ACTOR_COOKIE, _encode_cookie(actor), httponly=True, samesite="lax")
    else:
        resp.delete_cookie(ACTOR_COOKIE)


def settings_role_list():
    from data.pack import PackSpec

    return PackSpec.load(settings.pack_dir).roles


# ---------- 时钟 ----------


class ClockBody(BaseModel):
    hours: float = 0
    days: float = 0
    when: str | None = None


@app.get("/api/clock")
def api_clock(session: Session = Depends(current_session)) -> dict[str, Any]:
    clock = session.ctx.clock
    return {"now": clock.timestamp(), "business_date": clock.business_date()}


@app.post("/api/clock")
def api_clock_change(body: ClockBody, session: Session = Depends(current_session)) -> dict[str, Any]:
    clock = session.ctx.clock
    if body.when:
        from datetime import datetime

        from core.clock import TZ

        dt = datetime.fromisoformat(body.when)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=TZ)
        now = clock.set(dt)
    else:
        now = clock.advance(days=body.days, hours=body.hours)

    if session.ctx.storage is not None:
        session.ctx.storage.log_audit(
            "clock.advance",
            decision="ok",
            detail={"hours": body.hours, "days": body.days, "now": now.isoformat()},
        )
    # 会话是按请求重建的，时钟变更要写回进程级配置才能跨请求生效
    settings.business_now = now.isoformat(timespec="seconds")
    return {"now": now.isoformat(timespec="seconds")}


# ---------- 模型 ----------


@app.get("/api/models")
def api_models(discover: bool = True, force: bool = False) -> dict[str, Any]:
    reg = get_registry()
    if discover:
        reg.discover(force=force)
    return {
        "slots": reg.slots,
        "selected": reg.resolve("primary"),
        "models": [
            {"id": m.id, "label": m.label, "tier": m.tier, "available": m.available}
            for m in reg.list_models()
        ],
    }


class ModelBody(BaseModel):
    model_id: str


@app.post("/api/model")
def api_set_model(body: ModelBody, session: Session = Depends(current_session)):
    """切换主模型。只影响 Agent 车道的推理，不影响报表数字（报表走语义层）。"""
    reg = get_registry()
    actor = _actor_of(session)
    try:
        before = reg.set_primary(body.model_id, actor=actor)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)

    _audit_model_change(session, before, body.model_id)
    return {"slots": reg.slots, "selected": reg.resolve("primary")}


def _actor_of(session: Session) -> str:
    """审计用的操作者。管理者没有个人姓名，退回角色 id。"""
    return str(session.policy.row_params.get("actor") or session.policy.role_id)


def _audit_model_change(session: Session, before: str, after: str) -> None:
    if session.ctx.storage is None:
        return
    session.ctx.storage.log_audit(
        "model.primary.changed",
        actor=_actor_of(session),
        role=session.policy.role_id,
        decision="ok",
        detail={"before": before, "after": after},
    )


def _audit_denied(session: Session, exc: PermissionDenied, action: str) -> None:
    """越权留痕。R6 要求「越权不生效」，但留不下痕迹就无法自证。

    与 CLI/智能体共用同一个事件名 `permission.denied`，演示时一条命令就能查。
    产线越权用 `target` 单独记，不与「缺某个 scope」混为一类。
    """
    if session.ctx.storage is None:
        return
    session.ctx.storage.log_audit(
        "permission.denied",
        actor=_actor_of(session),
        role=session.policy.role_id,
        decision="denied",
        detail={"scope": exc.scope, "target": exc.target, "action": action},
    )


# ---------- 报表（JSON）----------


class ReportBody(BaseModel):
    kind: str
    date: str | None = None
    period: str | None = None
    line: str | None = None
    detail_limit: int = 10
    version: int | None = None


@app.post("/api/report")
def api_report(body: ReportBody, session: Session = Depends(current_session)):
    from semantic.policy import PermissionDenied
    from services.publish import NotPublished

    try:
        return build_report(
            session,
            body.kind,
            date=body.date,
            period=body.period,
            line=body.line,
            detail_limit=body.detail_limit,
            version=body.version,
        )
    except PermissionDenied as exc:
        _audit_denied(session, exc, "report.api")
        return JSONResponse(
            {"error": str(exc), "scope": getattr(exc, "scope", None), "role": session.policy.role_id},
            status_code=403,
        )
    except NotPublished as exc:
        return JSONResponse({"error": str(exc), "kind": "not_published"}, status_code=404)


def build_report(
    session: Session,
    kind: str,
    *,
    date: str | None = None,
    period: str | None = None,
    line: str | None = None,
    detail_limit: int = 10,
    version: int | None = None,
) -> dict[str, Any]:
    """生成报表 dict。越权抛 PermissionDenied，由调用方决定怎么表达。

    `week/weekly` 与 `month/monthly` 走周期报表：wx 包只有周报/月报，
    若不接进这里，管理人员在页面和接口上根本看不到报表（只能走 CLI）。
    """
    from reports.approval_daily import build_approval_daily
    from reports.ops_daily import build_ops_daily
    from reports.profit_monthly import build_profit_monthly
    from services.publish import Publisher

    ctx = session.ctx
    publisher = Publisher(ctx)
    if kind in ("week", "weekly"):
        # 主管（report.write）看实时；管理者（只有 report.read）读已发布正式版。
        # 未发布时抛 NotPublished，由调用方决定是 404 还是页面提示。
        pv = date or ctx.stat_date or ""
        if version is not None:
            return publisher.read_published(kind="week", period_value=pv, version=version).to_dict()
        return publisher.view(
            kind="week",
            period_value=pv,
            line=line or None,
            detail_limit=detail_limit,
        ).to_dict()
    if kind in ("month", "monthly"):
        pv = period or (ctx.stat_date or "")[:7]
        if version is not None:
            return publisher.read_published(kind="month", period_value=pv, version=version).to_dict()
        return publisher.view(
            kind="month",
            period_value=pv,
            line=line or None,
            detail_limit=detail_limit,
        ).to_dict()
    if kind == "ops":
        return build_ops_daily(ctx, stat_date=date, detail_limit=detail_limit).to_dict()
    if kind == "approval":
        return build_approval_daily(ctx, stat_date=date, detail_limit=detail_limit).to_dict()
    if kind == "profit":
        from reports.profit_monthly import latest_closed_period

        return build_profit_monthly(
            ctx, period=period or latest_closed_period(ctx)
        ).to_dict()
    raise HTTPException(status_code=400, detail=f"未知报表类型：{kind}")


@app.get("/api/reports")
def api_reports_index(session: Session = Depends(current_session)) -> dict[str, Any]:
    """列出当前角色可访问的报表（接口与页面共用同一判定）。"""
    return {"allowed": allowed_reports(session.policy)}


# ---------- 报表发布 ----------


class PublishBody(BaseModel):
    kind: str
    date: str | None = None
    period: str | None = None
    line: str | None = None
    note: str = ""
    oa_no: str = ""


@app.post("/api/publish")
def api_publish(body: PublishBody, session: Session = Depends(current_session)):
    """签发正式版。只有 report.write（主管）能发；管理者 403。"""
    from services.publish import Publisher

    kind = {"weekly": "week", "week": "week", "monthly": "month", "month": "month"}.get(
        body.kind
    )
    if kind is None:
        return JSONResponse({"error": f"未知报表类型：{body.kind}"}, status_code=400)

    value = (body.date if kind == "week" else body.period) or (
        session.ctx.stat_date if kind == "week" else (session.ctx.stat_date or "")[:7]
    )
    try:
        info = Publisher(session.ctx).publish(
            kind=kind,
            period_value=value or "",
            line=body.line or None,
            note=body.note,
            oa_no=body.oa_no,
        )
    except PermissionDenied as exc:
        _audit_denied(session, exc, "report.publish")
        return JSONResponse({"error": str(exc), "kind": "permission_denied"}, status_code=403)
    except ValueError as exc:
        return JSONResponse({"error": str(exc), "kind": "invalid"}, status_code=422)
    return info


@app.get("/api/publications")
def api_publications(
    kind: str = "",
    limit: int = 20,
    session: Session = Depends(current_session),
):
    from services.publish import Publisher

    # 存储层 kind 为 weekly/monthly;兼容 week/month 写法,与 read_published 同映射
    norm = {"week": "weekly", "month": "monthly", "weekly": "weekly", "monthly": "monthly"}.get(kind, kind)
    try:
        rows = Publisher(session.ctx).publications(kind=norm or None, limit=limit)
    except PermissionDenied as exc:
        _audit_denied(session, exc, "report.publications")
        return JSONResponse({"error": str(exc), "kind": "permission_denied"}, status_code=403)
    return {"count": len(rows), "items": rows}


def allowed_reports(policy) -> list[dict[str, str]]:
    """当前角色可访问的报表。

    按 scope 映射，不按包名写死：wx 包用 `report.read` 打开周报/月报，
    默认包用 ops/approval/profit 三个域；两套身份体系共用这一个函数。
    """
    mapping = [
        ("weekly", "生产运营周报", "report.read"),
        ("monthly", "生产运营月报", "report.read"),
        ("ops", "企业运营日报", "ops.read"),
        ("approval", "企业审批监控日报", "approval.read"),
        ("profit", "企业利润月报", "profit.read"),
    ]
    return [{"kind": k, "label": label, "scope": scope}
            for k, label, scope in mapping if policy.can(scope)]


# ---------- 提问（JSON）----------


class AskBody(BaseModel):
    question: str
    with_agent: bool = True
    history: list[dict[str, Any]] = []


MAX_HISTORY_TURNS = 8
MAX_HISTORY_CHARS = 800


def _clean_history(raw: Any) -> list[dict[str, str]]:
    """清洗对话历史：只留 user/assistant、限条数与长度、非字符串一律丢弃。

    历史来自客户端，**不可信**：它只用来让 Agent 理解「那 B 线呢」这类指代，
    绝不作为数字依据（提示词要求重新取数）。这里做长度与角色白名单，
    避免有人塞超长内容把上下文撑爆，或用 system 角色改写规则。
    """
    if isinstance(raw, str):
        try:
            raw = json.loads(raw or "[]")
        except (ValueError, TypeError):
            return []
    if not isinstance(raw, list):
        return []

    turns: list[dict[str, str]] = []
    for item in raw[-MAX_HISTORY_TURNS:]:
        if not isinstance(item, dict):
            continue
        role = item.get("role")
        content = item.get("content")
        if role not in ("user", "assistant") or not isinstance(content, str):
            continue
        text = content.strip()[:MAX_HISTORY_CHARS]
        if text:
            turns.append({"role": role, "content": text})
    return turns


@app.post("/api/ask")
def api_ask(body: AskBody, session: Session = Depends(current_session)) -> dict[str, Any]:
    # user_id 必须传：不传则记忆注入与记忆类工具全部失效（写了等于没写）。
    # 身份即用户：声明了 needs_actor 的角色用姓名，否则退到 role_id。
    ans = answer_question(
        session,
        body.question,
        with_agent=body.with_agent,
        user_id=_actor_of(session),
        history=_clean_history(body.history),
    )
    payload = {
        "question": ans.question,
        "route": ans.route_dict(),
        "lane": ans.lane,
        "role": ans.role,
        "ok": ans.ok,
        "text": ans.text,
        "error": ans.error,
        "tool_calls": ans.tool_calls,
        "data": ans.data,
    }
    status = 200
    if ans.lane == "denied":
        status = 403
    elif ans.lane == "error" and ans.error:
        status = 422
    return JSONResponse(payload, status_code=status)


# ---------- 待办 ----------


class DraftBody(BaseModel):
    title: str
    owner: str
    due_at: str
    requirement: str
    related_no: str | None = None
    dept: str | None = None


@app.post("/api/todo/draft")
def api_todo_draft(body: DraftBody, session: Session = Depends(current_session)):
    from services.oa import OAWriter, describe_draft

    writer = OAWriter(session.ctx.storage, session.ctx.clock, session.policy)
    try:
        draft = writer.draft(**body.model_dump())
    except Exception as exc:  # noqa: BLE001 - 越权与参数错误都返回可读信息
        return JSONResponse({"error": str(exc), "kind": type(exc).__name__}, status_code=403)
    return {
        "draft_id": draft.draft_id,
        "status": "pending_confirmation",
        "card": describe_draft(draft),
        "fields": draft.to_dict(),
    }


class ConfirmBody(BaseModel):
    draft_id: str


@app.post("/api/todo/confirm")
def api_todo_confirm(body: ConfirmBody, session: Session = Depends(current_session)):
    from services.oa import OAWriter

    writer = OAWriter(session.ctx.storage, session.ctx.clock, session.policy)
    try:
        receipt = writer.commit(body.draft_id)
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"error": str(exc)}, status_code=422)
    return receipt.to_dict()


@app.get("/api/todo/{todo_no}")
def api_todo_get(todo_no: str, session: Session = Depends(current_session)):
    from services.oa import OAWriter

    writer = OAWriter(session.ctx.storage, session.ctx.clock, session.policy)
    rec = writer.get(todo_no)
    if rec is None:
        raise HTTPException(status_code=404, detail=f"未找到待办 {todo_no}")
    return rec


# ---------- 日报状态机（补报 / 提交 / 审核 / 退回）----------
#
# 与页面、智能体共用同一套权限：这里的每个动作都会先过 `session.policy`
# （`daily.write` 本线 / `daily.audit` 主管），越权直接 403，不靠前端隐藏按钮。


class DailyDraftBody(BaseModel):
    date: str
    line: str
    planned_qty: int
    completed_qty: int
    inspected_qty: int
    qualified_qty: int
    note: str = ""


class DailyActionBody(BaseModel):
    date: str
    line: str


class DailyReturnBody(BaseModel):
    date: str
    line: str
    reason: str


def _daily_writer(session: Session):
    from services.daily_report import DailyReportWriter

    return DailyReportWriter(
        session.ctx.storage, session.ctx.clock, session.policy, session.engine
    )


@app.post("/api/daily/draft")
def api_daily_draft(body: DailyDraftBody, session: Session = Depends(current_session)):
    from services.daily_report import describe_draft

    try:
        draft = _daily_writer(session).draft(
            date=body.date,
            line_id=body.line,
            planned_qty=body.planned_qty,
            completed_qty=body.completed_qty,
            inspected_qty=body.inspected_qty,
            qualified_qty=body.qualified_qty,
            note=body.note,
        )
    except PermissionDenied as exc:
        _audit_denied(session, exc, "daily.draft")
        return JSONResponse({"error": str(exc), "kind": "permission_denied"}, status_code=403)
    except ValueError as exc:
        return JSONResponse({"error": str(exc), "kind": "invalid"}, status_code=422)
    return {
        "status": "draft",
        "card": describe_draft(draft),
        "fields": draft.to_dict(),
        "next_step": f"确认后 POST /api/daily/submit date={draft.date} line={draft.line_id}",
    }


@app.post("/api/daily/submit")
def api_daily_submit(body: DailyActionBody, session: Session = Depends(current_session)):
    return _daily_action(session, "submit", body.date, body.line)


@app.post("/api/daily/approve")
def api_daily_approve(body: DailyActionBody, session: Session = Depends(current_session)):
    return _daily_action(session, "approve", body.date, body.line)


@app.post("/api/daily/return")
def api_daily_return(body: DailyReturnBody, session: Session = Depends(current_session)):
    return _daily_action(session, "return", body.date, body.line, reason=body.reason)


def _daily_action(session: Session, action: str, date: str, line: str, **kwargs):
    # 路径里用 return（HTTP 语义），服务方法名是 return_back（避免关键字冲突）
    method = "return_back" if action == "return" else action
    try:
        receipt = getattr(_daily_writer(session), method)(date=date, line_id=line, **kwargs)
    except PermissionDenied as exc:
        _audit_denied(session, exc, f"daily.{action}")
        return JSONResponse({"error": str(exc), "kind": "permission_denied"}, status_code=403)
    except ValueError as exc:
        return JSONResponse({"error": str(exc), "kind": "invalid"}, status_code=422)
    return receipt.to_dict()


@app.get("/api/daily/{date}/{line}")
def api_daily_get(date: str, line: str, session: Session = Depends(current_session)):
    try:
        rec = _daily_writer(session).get(date=date, line_id=line)
    except PermissionDenied as exc:
        _audit_denied(session, exc, "daily.get")
        return JSONResponse({"error": str(exc), "kind": "permission_denied"}, status_code=403)
    except ValueError as exc:
        return JSONResponse({"error": str(exc), "kind": "invalid"}, status_code=422)
    if rec is None:
        raise HTTPException(status_code=404, detail=f"未找到 {date} {line} 线的日报")
    return rec


@app.get("/api/daily")
def api_daily_list(
    status: str = "",
    limit: int = 60,
    include_source: int = 0,
    session: Session = Depends(current_session),
):
    """日报列表。默认只写入层（本队办理过的）；include_source=1 时回落只读源，
    返回「源 + 写入层叠加」的全量明细（写入层整键覆盖源），供前端日报页展示。
    行过滤仍由 policy 决定：填报员仅本线，主管两线。"""
    try:
        items = _daily_writer(session).list_mine(
            status=status or None, limit=limit, include_source=bool(include_source)
        )
    except PermissionDenied as exc:
        _audit_denied(session, exc, "daily.list")
        return JSONResponse({"error": str(exc), "kind": "permission_denied"}, status_code=403)
    return {"count": len(items), "items": items}


class DailyReviseBody(BaseModel):
    date: str
    line: str
    planned_qty: int
    completed_qty: int
    inspected_qty: int
    qualified_qty: int
    note: str = ""


@app.post("/api/daily/revise")
def api_daily_revise(body: DailyReviseBody, session: Session = Depends(current_session)):
    """退回后修订：沿用原 report_id 与原始提交人，状态仍为 returned，待再次提交。"""
    from services.daily_report import describe_draft

    try:
        draft = _daily_writer(session).revise(
            date=body.date,
            line_id=body.line,
            planned_qty=body.planned_qty,
            completed_qty=body.completed_qty,
            inspected_qty=body.inspected_qty,
            qualified_qty=body.qualified_qty,
            note=body.note,
        )
    except PermissionDenied as exc:
        _audit_denied(session, exc, "daily.revise")
        return JSONResponse({"error": str(exc), "kind": "permission_denied"}, status_code=403)
    except ValueError as exc:
        return JSONResponse({"error": str(exc), "kind": "invalid"}, status_code=422)
    return {"status": "returned", "card": describe_draft(draft), "fields": draft.to_dict()}


# ---------- 页面 ----------


TAB_LABELS = {
    "chat": "对话",
    "daily": "日报",
    "report": "报表中心",
    "oa": "办理记录",
    "kn": "制度",
}


@app.get("/", response_class=HTMLResponse)
def page_product() -> HTMLResponse:
    """正式产品前端:frontend/web(完整业务工作台,全真数据)。旧版 d1 保留在 /d1。"""
    web_index = _web_dir / "index.html"
    if web_index.exists():
        return HTMLResponse(web_index.read_text(encoding="utf-8"))
    return HTMLResponse((_d1_dir / "index.html").read_text(encoding="utf-8"))


@app.get("/legacy", response_class=HTMLResponse)
def page_dashboard(request: Request, session: Session = Depends(current_session)):
    return templates.TemplateResponse(
        request=request,
        name="dashboard.html",
        context=_page_context(
            session, request, tab=tab, period=period, period_value=date
        ),
    )


@app.get("/enter", response_class=HTMLResponse)
def page_enter(request: Request, session: Session = Depends(current_session)):
    """身份选择页。已选身份时也允许进来重新选（演示时频繁切换）。"""
    return templates.TemplateResponse(
        request=request,
        name="enter.html",
        context=_page_context(session, request) | {"next_url": _next_url(request)},
    )


def _next_url(request: Request) -> str:
    """选择身份后回到原来的页签，只认 tab/period/date 三个参数。

    不直接回显整段 query：`role_error` 之类的提示参数带着走会让人以为又错了，
    也让「登录后跳转」的入口可以塞任意参数。
    """
    keep = {
        k: v
        for k, v in request.query_params.items()
        if k in ("tab", "period", "date") and v
    }
    return "/" + (f"?{urlencode(keep)}" if keep else "")


def _page_context(
    session: Session,
    request: Request,
    *,
    as_of: str | None = None,
    tab: str = "chat",
    period: str = "week",
    period_value: str | None = None,
) -> dict[str, Any]:
    """页面上下文。

    `as_of` 用于「刚推进完时钟」的场景：session 是在请求开始时按旧时点建的，
    直接复用它会让 header 显示推进前的时间，看起来像按钮没生效。
    """
    info = _session_info(session)
    if as_of:
        info["as_of"] = as_of

    can = session.policy.can
    reports = allowed_reports(session.policy)
    kn_docs = _knowledge_docs(session)
    can_daily_read = can("daily.read")

    tabs = _tabs_for(session, reports, kn_docs)
    if tab not in {t["key"] for t in tabs}:
        tab = tabs[0]["key"]

    daily_rows: list[dict[str, Any]] = []
    if can_daily_read and session.ctx.storage is not None:
        # 填报员只看本线（policy.line），主管看两线
        daily_rows = session.ctx.storage.list_daily_reports(
            line_id=session.policy.line, limit=10
        )

    period = "month" if period == "month" else "week"
    stat_date = session.ctx.stat_date or info["as_of"][:10]
    period_value = (period_value or "").strip() or (
        stat_date if period == "week" else _previous_month(stat_date)
    )

    report: dict[str, Any] | None = None
    report_error = ""
    versions: list[dict[str, Any]] = []
    if tab == "report":
        report, report_error = _report_for(session, period, period_value)
        versions = _versions(session, "weekly" if period == "week" else "monthly")

    return {
        "info": info,
        "tab": tab,
        "tabs": tabs,
        "actor": str(session.policy.row_params.get("actor") or ""),
        "role_error": _ROLE_ERRORS.get(request.query_params.get("role_error", ""), ""),
        "reports": reports,
        "roles": [
            {
                "id": r.id,
                "label": r.label,
                "needs_actor": r.needs_actor,
                "hint": _role_hint(r),
                "active": r.id == info["role"],
            }
            for r in session.pack.roles
        ],
        "show_actor": any(r.needs_actor for r in session.pack.roles),
        # 绑定产线的身份不许在表单里自选线，页面直接锁成本线
        "my_line": session.policy.line,
        "models": get_registry().list_models(),
        "primary_model": get_registry().resolve("primary"),
        "scope_hint": _scope_hint(session),
        "can_write": can("oa.write"),
        "can_daily_read": can_daily_read,
        "can_daily_write": can("daily.write"),
        "can_daily_audit": can("daily.audit"),
        # 签发正式版要 report.write（主管）；管理人员只有 report.read，页面上不出现按钮
        "can_publish": can("report.write"),
        "daily_rows": daily_rows,
        "pending_rows": _daily_pending(session) if can_daily_read else [],
        "daily_message": "",
        "period": period,
        "period_value": period_value,
        "report": report,
        "report_error": report_error,
        "versions": versions,
        "oa_rows": _oa_rows(session) if tab == "oa" else [],
        "todo_rows": _todo_rows(session) if can("oa.write") else [],
        "kn_docs": kn_docs,
    }


def _role_hint(spec: Any) -> str:
    """身份能看什么。由包里声明的 scopes 推导，不写死角色名。"""
    scopes = set(spec.scopes or [])
    parts: list[str] = []
    if spec.line:
        parts.append(f"{spec.line} 线日报与补报")
    elif "daily.read" in scopes:
        parts.append("两线日报")
    if "daily.audit" in scopes:
        parts.append("审核/退回")
    if "report.write" in scopes:
        parts.append("签发正式版")
    elif "report.read" in scopes:
        parts.append("正式报表")
    if "policy.read.lead" in scopes:
        parts.append("主管专用制度")
    elif "policy.read" in scopes:
        parts.append("公开制度")
    if "oa.write" in scopes:
        parts.append("待办写入")
    elif "todo.read.self" in scopes:
        parts.append("本人待办")
    return " · ".join(parts) or "仅公开信息"


def _tabs_for(
    session: Session, reports: list[dict[str, str]], kn_docs: list[dict[str, Any]]
) -> list[dict[str, str]]:
    """可见页签。

    与 mockup 的四身份页签一致，但按**权限**而不是角色名推导：
    filler=对话/日报/制度、主管=对话/日报/报表/办理/制度、管理=对话/报表/制度。
    """
    can = session.policy.can
    keys = ["chat"]
    if can("daily.read"):
        keys.append("daily")
    if reports:
        keys.append("report")
    if can("oa.write") or can("daily.audit") or can("report.write"):
        keys.append("oa")
    if kn_docs:
        keys.append("kn")
    return [{"key": k, "label": TAB_LABELS[k]} for k in keys]


def _scope_hint(session: Session) -> str:
    """页头那行「当前身份 · 能看什么」，与 KN-03 §3.1 的角色边界对应。"""
    policy = session.policy
    if policy.line:
        return f"{policy.line} 线 · 仅本线日报、退回意见与公开制度"
    if policy.can("daily.audit"):
        return "两线 · 审核/退回/预览/签发与主管专用制度"
    if policy.can("report.read"):
        return "正式报表 · 已发布周报/月报与公开制度"
    return "仅本人待办与公开信息"


def _previous_month(stat_date: str) -> str:
    """月报默认取上一自然月：未过完的月份拿来说「月报」只会得到部分数据。"""
    from datetime import date as _date
    from datetime import timedelta

    try:
        anchor = _date.fromisoformat(stat_date[:10])
    except ValueError:
        return stat_date[:7]
    return (anchor.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")


def _report_for(
    session: Session, period: str, period_value: str
) -> tuple[dict[str, Any] | None, str]:
    """报表页签的数据。越权/未发布/参数错都落成一句可读提示，不抛 500。"""
    from services.publish import NotPublished

    kind = "week" if period == "week" else "month"
    try:
        data = build_report(
            session,
            kind,
            date=period_value if kind == "week" else None,
            period=period_value if kind == "month" else None,
            detail_limit=8,
        )
    except PermissionDenied as exc:
        _audit_denied(session, exc, "report.tab")
        return None, f"当前角色无权查看该报表：{exc}"
    except NotPublished as exc:
        return None, f"暂无正式版：{exc}"
    except ValueError as exc:
        return None, _friendly_error(exc)
    return data, ""


def _versions(session: Session, kind: str) -> list[dict[str, Any]]:
    """正式版本库。拿不到就空列表——版本库读不到不该拖垮整页。"""
    from services.publish import Publisher

    try:
        return Publisher(session.ctx).publications(kind=kind, limit=10)
    except PermissionDenied:
        return []


def _daily_pending(session: Session) -> list[dict[str, Any]]:
    """待审核队列：写入层 + 源数据里 status=submitted 的日报。

    页面明细只列写入层（本队碰过的），源里已提交未审的日报不出现，
    主管会误以为「没有可审核的日报」。这里复用 `list_mine(include_source=True)`，
    审核时服务层会把源行抄进写入层再改状态，源文件本身不动。
    """
    if session.ctx.storage is None:
        return []
    from services.daily_report import DailyReportWriter

    writer = DailyReportWriter(
        session.ctx.storage, session.ctx.clock, session.policy, session.engine
    )
    try:
        return writer.list_mine(status="submitted", limit=10, include_source=True)
    except PermissionDenied:
        return []


def _oa_rows(session: Session) -> list[dict[str, Any]]:
    """办理留痕：日报提交/审核 + 报表签发，按时间倒序。

    数据全部来自写入层（daily_reports / report_publications），
    不做「操作流水」的二次存储：状态变化本身就是留痕。
    """
    rows: list[dict[str, Any]] = []
    storage = session.ctx.storage
    if storage is None:
        return rows

    action_label = {"approved": "approve", "returned": "return", "submitted": "submit"}
    if session.policy.can("daily.read"):
        for r in storage.list_daily_reports(line_id=session.policy.line, limit=30):
            if r.get("submitted_at"):
                rows.append(
                    {
                        "at": r["submitted_at"],
                        "actor": r.get("created_by") or "—",
                        "action": "submit",
                        "obj": f"daily {r.get('report_id')}",
                        "chg": "draft→submitted",
                        "result": "生效",
                    }
                )
            if r.get("audited_at"):
                status = r.get("status") or ""
                rows.append(
                    {
                        "at": r["audited_at"],
                        "actor": r.get("audited_by") or "—",
                        "action": action_label.get(status, status),
                        "obj": f"daily {r.get('report_id')}",
                        "chg": f"submitted→{status}",
                        "result": "生效" if status in ("approved", "returned") else status,
                    }
                )

    for p in _versions_all(session):
        rows.append(
            {
                "at": p["published_at"],
                "actor": p["publisher"],
                "action": "publish",
                "obj": f"{p['kind']} {p['period_key']} v{p['version']}",
                "chg": "预览→正式",
                "result": "生效·快照定格",
            }
        )

    rows.sort(key=lambda r: str(r["at"] or ""), reverse=True)
    return rows[:40]


def _versions_all(session: Session) -> list[dict[str, Any]]:
    from services.publish import Publisher

    try:
        return Publisher(session.ctx).publications(limit=20)
    except PermissionDenied:
        return []


def _todo_rows(session: Session) -> list[dict[str, Any]]:
    if session.ctx.storage is None:
        return []
    return session.ctx.storage.list_written_todos(limit=10)


def _knowledge_docs(session: Session) -> list[dict[str, Any]]:
    """制度页签：按文档聚合并按身份收窄（公开 / 主管专用）。

    停用版也列出来但标注「已停用·不参与检索」——演示时要能说明
    「旧口径为什么不能用」，藏起来反而像没有这回事。
    """
    if not session.policy.can("policy.read"):
        return []
    from data.knowledge import load

    audiences = {"public"}
    if session.policy.can("policy.read.lead"):
        audiences.add("lead")

    grouped: dict[tuple[str, str, str], dict[str, Any]] = {}
    for clause in load(session.pack).clauses:
        if clause.audience not in audiences:
            continue
        key = (clause.doc_id, clause.version, clause.status)
        doc = grouped.setdefault(
            key,
            {
                "doc_id": clause.doc_id,
                "title": clause.title,
                "version": clause.version,
                "status": clause.status,
                "status_label": clause.status_label,
                "audience": clause.audience,
                "clauses": [],
            },
        )
        doc["clauses"].append(clause)

    return sorted(
        grouped.values(),
        key=lambda d: (d["status"] != "current", d["doc_id"], d["version"]),
    )


@app.get("/ui/versions", response_class=HTMLResponse)
def ui_versions(
    request: Request,
    kind: str = "weekly",
    session: Session = Depends(current_session),
):
    """签发后刷新版本库卡片（htmx 局部替换）。"""
    stored = "weekly" if kind in ("weekly", "week") else "monthly"
    return templates.TemplateResponse(
        request=request,
        name="_versions.html",
        context={"versions": _versions(session, stored)},
    )


@app.get("/ui/header", response_class=HTMLResponse)
def ui_header(request: Request, session: Session = Depends(current_session)):
    return templates.TemplateResponse(
        request=request, name="_header.html", context=_page_context(session, request)
    )


@app.post("/ui/clock", response_class=HTMLResponse)
def ui_clock(
    request: Request,
    hours: float = Form(0),
    days: float = Form(0),
    session: Session = Depends(current_session),
):
    clock = session.ctx.clock
    now = clock.advance(days=days, hours=hours)
    stamps = now.isoformat(timespec="seconds")
    settings.business_now = stamps
    if session.ctx.storage is not None:
        session.ctx.storage.log_audit(
            "clock.advance", decision="ok", detail={"hours": hours, "days": days}
        )
    return templates.TemplateResponse(
        request=request,
        name="_header.html",
        # as_of 必须显式传新时点：session 里的时钟还是推进前的
        context=_page_context(session, request, as_of=stamps)
        | {"clock_note": f"已推进到 {now:%m-%d %H:%M}"},
    )


@app.post("/ui/role")
def ui_role(
    role: str = Form(...),
    actor: str = Form(""),
    next: str = Form(""),
):
    """选择 / 切换身份。

    非法角色或员工缺姓名时**不写 cookie**，带着提示回到身份选择页——
    静默写一个非法值会让每个后续请求都走一次「回落最小权限」的异常分支，
    页面看着像切换成功了，实际身份和 cookie 已经不一致。
    """
    role, actor, code = _validate_role(role, actor)
    if code:
        return RedirectResponse(url=f"/enter?role_error={code}", status_code=303)

    resp = RedirectResponse(url="/legacy", status_code=303)
    resp.set_cookie(ROLE_COOKIE, role, httponly=True, samesite="lax")
    _write_actor_cookie(resp, actor)
    return resp


def _safe_next(url: str) -> str:
    """只接受站内路径，避免 `next=//evil.com` 变成开放重定向。"""
    url = (url or "").strip()
    if url.startswith("/") and not url.startswith("//") and "\\" not in url:
        return url
    return "/"


@app.post("/ui/model", response_class=HTMLResponse)
def ui_model(
    request: Request,
    model_id: str = Form(...),
    session: Session = Depends(current_session),
):
    """页面切换主模型：只改 Agent 的解释用模型，不碰报表口径。"""
    reg = get_registry()
    try:
        before = reg.set_primary(model_id, actor=_actor_of(session))
        _audit_model_change(session, before, model_id)
        note = f"模型已切换：{model_id}"
    except ValueError as exc:
        note = str(exc)

    return templates.TemplateResponse(
        request=request,
        name="_header.html",
        context=_page_context(session, request) | {"model_note": note},
    )


@app.get("/ui/report/{kind}", response_class=HTMLResponse)
def ui_report(
    request: Request,
    kind: str,
    date: str | None = None,
    period: str | None = None,
    line: str | None = None,
    session: Session = Depends(current_session),
):
    from semantic.policy import PermissionDenied
    from services.publish import NotPublished

    try:
        data = build_report(
            session, kind, date=date, period=period, line=line, detail_limit=8
        )
    except PermissionDenied as exc:
        _audit_denied(session, exc, "report.ui")
        return HTMLResponse(
            _denied_html(session, str(exc)), status_code=403
        )
    except NotPublished as exc:
        return HTMLResponse(_notice_html(f"暂无正式版：{exc}"), status_code=200)
    except ValueError as exc:
        return HTMLResponse(_notice_html(_friendly_error(exc)), status_code=200)

    return templates.TemplateResponse(
        request=request, name="_report.html", context={"report": data}
    )


@app.post("/ui/publish/{kind}", response_class=HTMLResponse)
def ui_publish(
    request: Request,
    kind: str,
    date: str = Form(""),
    period: str = Form(""),
    note: str = Form(""),
    session: Session = Depends(current_session),
):
    """页面签发正式版（主管）。

    与 `/api/publish` 走同一个 `Publisher.publish`：权限、幂等、审计一处实现。
    签发后**回读已发布版本**而不是再算一遍实时数——页面上看到的就是冻结值，
    和事后管理人员回查的结果必然一致。
    """
    from services.publish import NotPublished, Publisher

    window_kind = {"weekly": "week", "week": "week", "monthly": "month", "month": "month"}.get(
        kind
    )
    if window_kind is None:
        return HTMLResponse(_notice_html(f"未知报表类型：{kind}"), status_code=200)

    value = date if window_kind == "week" else period
    value = value or (
        session.ctx.stat_date if window_kind == "week" else (session.ctx.stat_date or "")[:7]
    )

    publisher = Publisher(session.ctx)
    try:
        info = publisher.publish(kind=window_kind, period_value=value, note=note)
    except PermissionDenied as exc:
        _audit_denied(session, exc, "report.publish.ui")
        return HTMLResponse(_denied_html(session, str(exc)), status_code=403)
    except ValueError as exc:
        return HTMLResponse(_notice_html(f"无法签发：{exc}"), status_code=200)

    try:
        report = publisher.read_published(kind=window_kind, period_value=value).to_dict()
    except NotPublished as exc:  # 刚发布成功却读不到，属装配问题，如实提示
        return HTMLResponse(_notice_html(f"已签发但回读失败：{exc}"), status_code=200)

    return templates.TemplateResponse(
        request=request,
        name="_report.html",
        context={
            "report": report,
            "publish_note": (
                f"{'已签发' if info['created'] else '无变化'}："
                f"{info['period_key']} 正式版 v{info['version']} · "
                f"发布人 {info['publisher']} · 发布于 {info['published_at']}"
            ),
        },
    )


@app.post("/ui/ask", response_class=HTMLResponse)
def ui_ask(
    request: Request,
    question: str = Form(...),
    history: str = Form("[]"),
    session: Session = Depends(current_session),
):
    ans = answer_question(
        session,
        question,
        user_id=_actor_of(session),
        history=_clean_history(history),
    )
    return templates.TemplateResponse(
        request=request, name="_answer.html", context={"ans": ans}
    )


@app.post("/ui/todo/draft", response_class=HTMLResponse)
def ui_todo_draft(
    request: Request,
    title: str = Form(...),
    owner: str = Form(...),
    due_at: str = Form(...),
    requirement: str = Form(...),
    related_no: str = Form(""),
    session: Session = Depends(current_session),
):
    from services.oa import OAWriter, describe_draft

    writer = OAWriter(session.ctx.storage, session.ctx.clock, session.policy)
    try:
        draft = writer.draft(
            title=title,
            owner=owner,
            due_at=due_at,
            requirement=requirement,
            related_no=related_no or None,
        )
    except Exception as exc:  # noqa: BLE001
        return HTMLResponse(_notice_html(f"无法起草：{exc}"), status_code=200)

    return templates.TemplateResponse(
        request=request, name="_confirm.html", context={"card": describe_draft(draft),
                                                        "draft": draft.to_dict()}
    )


@app.post("/ui/todo/confirm", response_class=HTMLResponse)
def ui_todo_confirm(
    request: Request,
    draft_id: str = Form(...),
    session: Session = Depends(current_session),
):
    from services.oa import OAWriter

    writer = OAWriter(session.ctx.storage, session.ctx.clock, session.policy)
    try:
        receipt = writer.commit(draft_id)
    except Exception as exc:  # noqa: BLE001
        return HTMLResponse(_notice_html(f"无法确认：{exc}"), status_code=200)

    return templates.TemplateResponse(
        request=request, name="_receipt.html", context={"receipt": receipt.to_dict()}
    )


# ---------- 日报：补报 / 提交 / 审核 / 退回 ----------
#
# 页面表单与 CLI/API 走同一个 DailyReportWriter：权限、校验、审计一处实现，
# 页面只负责把「谁在什么状态下能点哪个按钮」摆对。


def _daily_render(request: Request, session: Session, message: str):
    context = _page_context(session, request)
    context["daily_message"] = message
    return templates.TemplateResponse(request=request, name="_daily.html", context=context)


def _daily_writer(session: Session):
    from services.daily_report import DailyReportWriter

    return DailyReportWriter(session.ctx.storage, session.ctx.clock, session.policy, session.engine)


@app.post("/ui/daily/draft", response_class=HTMLResponse)
def ui_daily_draft(
    request: Request,
    date: str = Form(...),
    line: str = Form(...),
    planned_qty: int = Form(...),
    completed_qty: int = Form(...),
    inspected_qty: int = Form(...),
    qualified_qty: int = Form(...),
    note: str = Form(""),
    session: Session = Depends(current_session),
):
    from services.daily_report import describe_draft

    try:
        draft = _daily_writer(session).draft(
            date=date,
            line_id=line,
            planned_qty=planned_qty,
            completed_qty=completed_qty,
            inspected_qty=inspected_qty,
            qualified_qty=qualified_qty,
            note=note,
        )
    except PermissionDenied as exc:
        _audit_denied(session, exc, "daily.draft.ui")
        return _daily_render(request, session, f"拒绝：{exc}")
    except ValueError as exc:
        return _daily_render(request, session, f"无法补报：{exc}")
    return _daily_render(request, session, describe_draft(draft))


@app.post("/ui/daily/submit", response_class=HTMLResponse)
def ui_daily_submit(
    request: Request,
    date: str = Form(...),
    line: str = Form(...),
    session: Session = Depends(current_session),
):
    return _ui_daily_action(session, request, "submit", date=date, line=line)


@app.post("/ui/daily/approve", response_class=HTMLResponse)
def ui_daily_approve(
    request: Request,
    date: str = Form(...),
    line: str = Form(...),
    session: Session = Depends(current_session),
):
    return _ui_daily_action(session, request, "approve", date=date, line=line)


@app.post("/ui/daily/return", response_class=HTMLResponse)
def ui_daily_return(
    request: Request,
    date: str = Form(...),
    line: str = Form(...),
    reason: str = Form(...),
    session: Session = Depends(current_session),
):
    return _ui_daily_action(session, request, "return", date=date, line=line, reason=reason)


def _ui_daily_action(session: Session, request: Request, action: str, *, date: str, line: str, **kwargs):
    # 同 _daily_action：路径用 return，服务方法名是 return_back
    method = "return_back" if action == "return" else action
    try:
        receipt = getattr(_daily_writer(session), method)(
            date=date, line_id=line, **kwargs
        )
    except PermissionDenied as exc:
        _audit_denied(session, exc, f"daily.{action}.ui")
        return _daily_render(request, session, f"拒绝：{exc}")
    except ValueError as exc:
        return _daily_render(request, session, f"未执行：{exc}")
    label = "完成" if receipt.changed else "无变化"
    return _daily_render(
        request,
        session,
        f"{label}：{receipt.date} {receipt.line_id} 线 {receipt.report_id} → {receipt.status}；{receipt.message}",
    )


# ---------- 片段 ----------


def _notice_html(message: str) -> str:
    # 这里的 message 可能含用户输入（如 /ui/report?date=...），必须转义后再拼 HTML
    return f'<div class="notice">{html.escape(message)}</div>'


def _denied_html(session: Session, message: str) -> str:
    return (
        '<div class="notice notice-warn">'
        f"<strong>拒绝：</strong>{html.escape(message)}<br>"
        f"当前角色 <code>{html.escape(session.policy.label)}</code> 无权查看该数据。"
        "如需访问请联系管理者或切换角色。"
        "</div>"
    )


def _friendly_error(exc: Exception) -> str:
    """把 Pydantic 的长校验信息压成一句人话。

    原始信息是 `1 validation error for TimeWindow / date / Value error, date 必须是 ...`，
    直接铺到页面上既难读，又会把用户输入原样带出来。
    """
    text = str(exc)
    match = re.search(r"Value error,\s*([^\[]+)", text)
    if match:
        return match.group(1).strip()
    return text.splitlines()[0] if text else "参数有误"