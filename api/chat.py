"""D1 前端 v4 的 JSON 路由:会话树 / 追问 / 办理记节点 / 调用链。

只新增,不改资产。装配依赖由 app.py 注入(current_session),避免循环导入。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from core.config import get_settings
from services import chat_session as cs
from services.session import Session


class SendBody(BaseModel):
    session_id: str
    parent_node_id: str | None = None
    text: str


class AppendBody(BaseModel):
    session_id: str
    parent_node_id: str | None = None
    kind: str = "sys"
    title: str = "办理记录"
    q: str | None = None
    a_markdown: str = ""
    badge: str | None = None
    refs: list[str] = []
    tools: list[str] = []
    trace: dict[str, Any] | None = None


def build_router(current_session) -> APIRouter:
    r = APIRouter()

    @r.get("/api/chat/bootstrap")
    def bootstrap(identity: str = "", session: Session = Depends(current_session)):
        """一次往返返回 会话信息+会话列表+当前树,减少首屏串行请求。"""
        ident = identity or session.policy.role_id
        items = cs.list_sessions(ident, session)
        sid = items[0]["session_id"]
        tree = cs.get_tree(sid)
        return {
            "session": {
                "role": session.policy.role_id, "label": session.policy.label,
                "scopes": sorted(session.policy.scopes), "pack": session.pack.name,
                "as_of": session.ctx.as_of, "stat_date": session.ctx.stat_date,
                "data_time": session.ctx.engine.data_time(),
            },
            "sessions": items,
            "tree": tree,
        }

    @r.get("/api/chat/sessions")
    def sessions(identity: str = "", new: int = 0, session: Session = Depends(current_session)):
        ident = identity or session.policy.role_id
        if new:
            s = cs.create_session(ident, "", session)
            return {"count": 1, "items": [s]}
        items = cs.list_sessions(ident, session)
        return {"count": len(items), "items": items}

    @r.get("/api/chat/tree")
    def tree(session_id: str, session: Session = Depends(current_session)):
        try:
            return cs.get_tree(session_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="会话不存在") from None

    @r.post("/api/chat/send")
    def send(body: SendBody, session: Session = Depends(current_session)):
        try:
            return cs.send(body.session_id, body.parent_node_id, body.text, session)
        except KeyError:
            raise HTTPException(status_code=404, detail="会话不存在") from None

    @r.post("/api/chat/append")
    def append(body: AppendBody, session: Session = Depends(current_session)):
        try:
            node = cs.append_node(
                body.session_id, body.parent_node_id, body.model_dump(), session
            )
        except KeyError:
            raise HTTPException(status_code=404, detail="会话不存在") from None
        return {"node": node}

    @r.get("/api/traces/{trace_id}")
    def trace(trace_id: str, session: Session = Depends(current_session)):
        t = cs.get_trace(trace_id)
        if t is None:
            return JSONResponse({"error": "trace 不存在"}, status_code=404)
        return t

    @r.post("/api/policy/search")
    def policy_search(body: dict, session: Session = Depends(current_session)):
        from tools.knowledge import build_knowledge_tools

        tools = {t.name: t for t in build_knowledge_tools(session.ctx, session.policy)}
        return tools["policy_search"].invoke(
            {"query": body.get("query", ""), "top_k": int(body.get("top_k", 3))}
        )

    @r.get("/api/policy/list")
    def policy_list(include_historical: int = 0, session: Session = Depends(current_session)):
        from tools.knowledge import build_knowledge_tools

        tools = {t.name: t for t in build_knowledge_tools(session.ctx, session.policy)}
        return tools["policy_list"].invoke({"include_historical": bool(include_historical)})

    @r.get("/api/policy/clause")
    def policy_clause(key: str, session: Session = Depends(current_session)):
        """按条款键取制度原文（如 KN-01.1.2），供前端展开引用核对。"""
        from tools.knowledge import build_knowledge_tools

        tools = {t.name: t for t in build_knowledge_tools(session.ctx, session.policy)}
        res = tools["policy_get"].invoke({"clause": key})
        if res.get("error"):
            code = 403 if res.get("kind") == "permission_denied" else 404
            return JSONResponse(res, status_code=code)
        return res

    @r.get("/api/publication")
    def publication(kind: str, period_key: str, version: int,
                    session: Session = Depends(current_session)):
        """按 (kind, period_key, version) 直读已冻结的正式版快照（不重算）。
        kind: weekly|monthly；供管理人员回查任意历史版本与版本对比。"""
        from semantic.policy import PermissionDenied

        try:
            session.policy.require("report.read")
        except PermissionDenied as exc:
            return JSONResponse({"error": str(exc), "kind": "permission_denied"}, status_code=403)
        norm = {"week": "weekly", "month": "monthly", "weekly": "weekly", "monthly": "monthly"}.get(kind)
        if norm is None:
            return JSONResponse({"error": f"未知报表类型：{kind}"}, status_code=400)
        row = session.ctx.storage.get_publication(session.pack.name, norm, period_key, version)
        if row is None:
            return JSONResponse({"error": f"未找到 {norm} {period_key} v{version} 的正式版"}, status_code=404)
        return row

    @r.get("/api/audit")
    def audit(limit: int = 40, session: Session = Depends(current_session)):
        import sqlite3
        from pathlib import Path

        if not session.policy.can("daily.audit"):
            return JSONResponse({"error": "越权:办理记录仅主管可查"}, status_code=403)
        db = Path(get_settings().root) / "var" / f"agent.{session.pack.name}.db"
        if not db.exists():
            db = Path(get_settings().root) / "var" / "agent.db"
        if not db.exists():
            return {"count": 0, "items": []}
        conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT ts, event, actor, role, decision, tool, detail FROM audit_log ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        conn.close()
        return {"count": len(rows), "items": [dict(r) for r in rows]}

    @r.post("/api/auth/login")
    def auth_login(body: dict):
        """演示身份登录:题面允许无真实密码;若配置了 demo 密码则校验。留痕 auth.login。"""
        from urllib.parse import quote

        from data.pack import PackSpec
        from services.session import open_session

        role = (body.get("role") or "").strip()
        actor = (body.get("actor") or "").strip()
        password = body.get("password") or ""
        pk = PackSpec.load(get_settings().pack_dir)
        spec = next((x for x in pk.roles if x.id == role), None)
        if spec is None:
            return JSONResponse({"error": "未知身份"}, status_code=400)
        if getattr(spec, "needs_actor", False) and not actor:
            return JSONResponse({"error": "该身份需要署名"}, status_code=400)
        pw_file = Path(get_settings().root) / "var" / "demo_passwords.json"
        if pw_file.exists():
            import json as _json

            pws = _json.loads(pw_file.read_text(encoding="utf-8"))
            if role in pws and pws[role] != password:
                return JSONResponse({"error": "密码不正确"}, status_code=401)
        resp = JSONResponse({"role": role, "actor": actor, "label": spec.label})
        resp.set_cookie("role", role, httponly=True, samesite="lax")
        if actor:
            resp.set_cookie("actor", quote(actor, safe=""), httponly=True, samesite="lax")
        else:
            resp.delete_cookie("actor")
        try:
            s = open_session(role_id=role, actor=actor)
            if s.ctx.storage is not None:
                s.ctx.storage.log_audit("auth.login", actor=actor or role, role=role,
                                        decision="ok", detail={"label": spec.label})
            s.close()
        except Exception:  # noqa: BLE001 - 留痕失败不挡登录
            pass
        return resp

    @r.post("/api/auth/logout")
    def auth_logout():
        resp = JSONResponse({"ok": True})
        resp.delete_cookie("role")
        resp.delete_cookie("actor")
        return resp

    @r.get("/api/model/custom")
    def model_custom_get(session: Session = Depends(current_session)):
        from core.llm import _load_override

        ov = _load_override()
        return {"base_url": ov.get("base_url", ""), "model": ov.get("model", ""),
                "has_key": bool(ov.get("api_key"))}

    @r.post("/api/model/custom")
    def model_custom_set(body: dict, session: Session = Depends(current_session)):
        """开放给所有登录用户自配模型端点(题面允许合法 AI 工具,如实说明)。"""
        import json

        base_url = (body.get("base_url") or "").strip()
        model = (body.get("model") or "").strip()
        api_key = (body.get("api_key") or "").strip()
        if not base_url or not model:
            return JSONResponse({"error": "base_url 与 model 必填"}, status_code=400)
        p = Path(get_settings().root) / "var" / "llm_override.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        cur = {}
        if p.exists():
            cur = json.loads(p.read_text(encoding="utf-8"))
        cur.update({"base_url": base_url, "model": model})
        if api_key:
            cur["api_key"] = api_key
        p.write_text(json.dumps(cur, ensure_ascii=False, indent=1), encoding="utf-8")
        if session.ctx.storage is not None:
            session.ctx.storage.log_audit("model.custom.changed", actor=session.policy.role_id,
                                          role=session.policy.role_id, decision="ok",
                                          detail={"base_url": base_url, "model": model})
        return {"base_url": base_url, "model": model, "has_key": bool(cur.get("api_key"))}

    @r.get("/api/roles")
    def roles(session: Session = Depends(current_session)):
        from data.pack import PackSpec

        pk = PackSpec.load(get_settings().pack_dir)
        return {
            "pack": pk.name,
            "roles": [
                {"id": r.id, "label": r.label, "line": getattr(r, "line", None),
                 "scopes": sorted(r.scopes), "needs_actor": bool(getattr(r, "needs_actor", False))}
                for r in pk.roles
            ],
        }

    @r.get("/api/agent/config")
    def agent_config_get(session: Session = Depends(current_session)):
        return cs.agent_config()

    @r.post("/api/agent/config")
    def agent_config_set(body: dict, session: Session = Depends(current_session)):
        if not session.policy.can("daily.audit"):
            return JSONResponse({"error": "越权:Agent 配置仅主管可改"}, status_code=403)
        return cs.set_agent_config(body)

    return r