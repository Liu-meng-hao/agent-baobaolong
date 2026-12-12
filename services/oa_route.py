"""OA 流程路由：把「审核与发布流程路由」从死数据变成写操作的准入关。

题面依据（packs/wx/data/06_OA审核与发布/OA接入与留痕约定.md）：
「使用其中的 action（操作）、actor_role（允许角色）、object_type（对象类型）
判断当前业务操作是否在配置范围内」「生效的操作须同时符合路由配置、身份绑定、
对象状态及业务确认要求」。

在这层之前，`oa_OA流程配置` 只是一张被 COUNT 行数的只读视图，没有任何业务代码
读它——主管审核/签发实际上只看了 scope，没看「题给的流程配置」。本模块补上这一闸：
每次写操作（提交/重提/退回/审核/发布）先查路由表，不在配置内的一律拒绝。

actor_role 是「岗位族」而非具体 role_id
----------------------------------------
路由表按岗位族授权（filler=填报员、supervisor=主管），而 wx 包把填报员拆成了
line_a / line_b 两个产线身份。所以这里做一次「身份 → 岗位族」的映射：
绑产线的身份属于 filler；其余用 role_id 本身。manager 等只读身份不在任何
写路由里，自然被这张表挡下（与「管理人员无写权限」的题面一致）。

包无关性
--------
default 等没有 OA 流程配置的包：引擎里没有这张视图，校验直接跳过，不强制。
"""

from __future__ import annotations

from typing import Any

OA_VIEW = "oa_OA流程配置"


def actor_role_of(policy: Any) -> str:
    """pack 的 role_id → OA 路由的 actor_role（岗位族）。

    绑产线的身份（line_a/line_b）是填报员族 filler；其余用 role_id 本身
    （supervisor→supervisor）。只读身份（manager）不在任何写路由里。
    """
    if getattr(policy, "line", None):
        return "filler"
    return str(getattr(policy, "role_id", ""))


def has_route_table(engine: Any) -> bool:
    """该包的引擎里有没有 OA 路由视图。没有则不强制（包无关）。"""
    return engine is not None and OA_VIEW in getattr(engine, "views", [])


def route_allowed(
    engine: Any, *, action: str, actor_role: str, object_type: str
) -> bool:
    """(action, actor_role, object_type) 是否在路由配置内。无配置表则放行。"""
    if not has_route_table(engine):
        return True
    sql = (
        f"SELECT COUNT(*) FROM {OA_VIEW} "
        "WHERE action = $action AND actor_role = $actor_role AND object_type = $object_type"
    )
    _cols, rows = engine.query(
        sql, {"action": action, "actor_role": actor_role, "object_type": object_type}
    )
    return bool(rows and rows[0][0])


def require_route(engine: Any, policy: Any, *, action: str, object_type: str) -> None:
    """操作必须在 OA 路由配置内；不在则抛 PermissionDenied，业务状态保持原样。

    在既有 scope 校验之后调用：scope 管「有没有这类权限」，路由管「题给的流程
    配置里允不允许这个岗位族对这类对象做这个动作」。两者是叠加的纵深。
    """
    if not has_route_table(engine):
        return
    role = actor_role_of(policy)
    if not route_allowed(
        engine, action=action, actor_role=role, object_type=object_type
    ):
        from semantic.policy import PermissionDenied

        raise PermissionDenied(
            f"oa.route:{action}",
            getattr(policy, "role_id", "?"),
            target=f"{object_type}（OA 流程配置未授权岗位族 {role} 执行 {action}）",
        )
