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
            raise HTTPException(status_code=404, detail="会话不存在")

    @r.post("/api/chat/send")
    def send(body: SendBody, session: Session = Depends(current_session)):
        try:
            return cs.send(body.session_id, body.parent_node_id, body.text, session)
        except KeyError:
            raise HTTPException(status_code=404, detail="会话不存在")

    @r.post("/api/chat/append")
    def append(body: AppendBody, session: Session = Depends(current_session)):
        try:
            node = cs.append_node(
                body.session_id, body.parent_node_id, body.model_dump(), session
            )
        except KeyError:
            raise HTTPException(status_code=404, detail="会话不存在")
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
    def policy_list(session: Session = Depends(current_session)):
        from tools.knowledge import build_knowledge_tools

        tools = {t.name: t for t in build_knowledge_tools(session.ctx, session.policy)}
        return tools["policy_list"].invoke({})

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