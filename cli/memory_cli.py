"""记忆与口径提案的 CLI 子命令。

这些命令给现场演示用，也是「人工确认」动作的入口：
Agent 只能提议，必须由人在这里点确认。
"""

from __future__ import annotations

import json
from pathlib import Path

import typer

from core.config import get_settings
from core.logging import get_logger

log = get_logger("cli.memory")


def register(app: typer.Typer) -> None:
    mem_app = typer.Typer(help="记忆：偏好 / 别名 / 经验草稿")
    rule_app = typer.Typer(help="口径变更提案")
    app.add_typer(mem_app, name="memory")
    app.add_typer(rule_app, name="rule")

    settings = get_settings()

    def _session(role: str = "manager", actor: str = ""):
        from services.session import open_session

        return open_session(role_id=role, actor=actor or None, settings=settings)

    # ============ 记忆 ============

    @mem_app.command("list")
    def memory_list(
        user: str = typer.Option("u_001", help="用户 id"),
        show_drafts: bool = typer.Option(True, help="是否显示 Agent 草稿"),
    ) -> None:
        """列出某用户的全部记忆与草稿。"""
        s = _session()
        try:
            entries = s.memory.store.list("user", user)
            typer.echo(f"用户 {user} 的记忆（{len(entries)} 条）：")
            for e in entries:
                typer.echo(f"  [{e.authority}] {e.key:26s} {json.dumps(e.value, ensure_ascii=False)}")
            if not entries:
                typer.echo("  （空）")

            if show_drafts:
                drafts = s.memory.store.list_by_status("draft")
                typer.echo(f"\nAgent 经验草稿（{len(drafts)} 条，需人工采纳）：")
                for d in drafts:
                    typer.echo(f"  #{d.id}  {d.key:20s} {d.value.get('text')}")
                if not drafts:
                    typer.echo("  （空）")

            typer.echo("\n注入预览（会进 Agent 上下文的部分）：")
            inj = s.memory.build_injection(user, allowed_scopes=set(s.policy.scopes))
            typer.echo("  " + (inj.text or "（无）").replace("\n", "\n  "))
        finally:
            s.close()

    @mem_app.command("pref")
    def memory_pref(
        key: str = typer.Argument(..., help="偏好键，如 granularity"),
        value: str = typer.Argument(..., help="偏好值，如 quarter"),
        user: str = typer.Option("u_001", help="用户 id"),
    ) -> None:
        """记住一条用户偏好（演示时视为已回显确认）。"""
        s = _session()
        try:
            typer.echo(f"我理解为：以后 {key} 固定为「{value}」。")
            typer.echo("（演示模式：视为已确认）")
            e = s.memory.remember_preference(user, key, value, confirmed_by=user)
            typer.echo(f"已记住，条目 #{e.id}")
        finally:
            s.close()

    @mem_app.command("alias")
    def memory_alias(
        alias: str = typer.Argument(..., help="口语说法，如 大单"),
        target: str = typer.Argument(..., help="实际含义"),
        user: str = typer.Option("u_001", help="用户 id"),
    ) -> None:
        """记住一个实体别名。"""
        s = _session()
        try:
            typer.echo(f"我理解为：你说的「{alias}」= {target}。")
            e = s.memory.remember_alias(user, alias, target, confirmed_by=user)
            typer.echo(f"已记住，条目 #{e.id}")
        finally:
            s.close()

    @mem_app.command("approve")
    def memory_approve(
        entry_id: int = typer.Argument(..., help="草稿条目 id"),
        by: str = typer.Option("manager", help="采纳人"),
    ) -> None:
        """采纳一条 Agent 经验草稿。"""
        s = _session()
        try:
            ok = s.memory.approve_note(entry_id, approved_by=by)
            typer.echo("已采纳，后续回答会带上这条经验。" if ok else "未找到该草稿或状态不允许。")
        finally:
            s.close()

    @mem_app.command("reject")
    def memory_reject(
        entry_id: int = typer.Argument(..., help="草稿条目 id"),
        by: str = typer.Option("manager", help="驳回人"),
        reason: str = typer.Option("", help="驳回理由"),
    ) -> None:
        """驳回一条 Agent 经验草稿。"""
        s = _session()
        try:
            ok = s.memory.reject_note(entry_id, rejected_by=by, reason=reason)
            typer.echo("已驳回。" if ok else "未找到该草稿或状态不允许。")
        finally:
            s.close()

    # ============ 口径提案 ============

    @rule_app.command("list")
    def rule_list(
        status: str = typer.Option("", help="pending | approved | rejected"),
    ) -> None:
        """列出口径变更提案。"""
        s = _session()
        try:
            items = s.proposals.list(status or None)
            if not items:
                typer.echo("（无提案）")
                return
            for p in items:
                typer.echo(
                    f"  #{p.id}  {p.status:9s} {p.metric_id}.{p.field}"
                    f"  → {p.new_value[:40]}"
                )
        finally:
            s.close()

    @rule_app.command("propose")
    def rule_propose(
        metric: str = typer.Argument(..., help="指标 id"),
        new_value: str = typer.Argument(..., help="新的口径描述"),
        field: str = typer.Option("rule_doc", help="要改的字段"),
        reason: str = typer.Option("", help="理由"),
        by: str = typer.Option("manager", help="提议人"),
    ) -> None:
        """发起一个口径变更提案（不生效）。"""
        s = _session()
        try:
            if metric not in s.ctx.registry:
                typer.echo(f"未定义指标：{metric}", err=True)
                raise typer.Exit(code=1)
            m = s.ctx.registry.get(metric)
            impact = s.proposals.compute_impact(s.ctx.registry, metric)
            p = s.proposals.propose(
                metric_id=metric,
                field=field,
                new_value=new_value,
                old_value=str(getattr(m, field, "") or ""),
                reason=reason,
                proposed_by=by,
                impact=impact,
            )
            typer.echo(p.card())
            typer.echo(f"\n确认后执行：agentctl rule approve {p.id}")
        finally:
            s.close()

    @rule_app.command("approve")
    def rule_approve(
        proposal_id: int = typer.Argument(..., help="提案号"),
        by: str = typer.Option("manager", help="确认人"),
    ) -> None:
        """确认口径变更（立即生效，已投递快照不追改）。"""
        s = _session()
        try:
            res = s.proposals.approve(proposal_id, approved_by=by)
            typer.echo(f"口径已更新：{res['metric_id']}.{res['field']} → v{res['version']}")
            typer.echo(f"  {res['value']}")
            typer.echo(f"  注：{res['note']}")
            typer.echo("\n验证：下一次报表/追问会使用新口径。")
        except ValueError as exc:
            typer.echo(f"无法确认：{exc}", err=True)
            raise typer.Exit(code=1) from exc
        finally:
            s.close()

    @rule_app.command("reject")
    def rule_reject(
        proposal_id: int = typer.Argument(..., help="提案号"),
        by: str = typer.Option("manager", help="驳回人"),
        reason: str = typer.Option("", help="理由"),
    ) -> None:
        """驳���口径变更提案。"""
        s = _session()
        try:
            ok = s.proposals.reject(proposal_id, rejected_by=by, reason=reason)
            typer.echo("已驳回。" if ok else "未找到该提案或状态不允许。")
        finally:
            s.close()

    @rule_app.command("show")
    def rule_show(proposal_id: int = typer.Argument(..., help="提案号")) -> None:
        """查看一个提案的详情与影响面。"""
        s = _session()
        try:
            p = s.proposals.get(proposal_id)
            if p is None:
                typer.echo(f"提案不存在：{proposal_id}", err=True)
                raise typer.Exit(code=1)
            typer.echo(p.card())
        finally:
            s.close()


def memory_path() -> Path:
    return get_settings().db_file