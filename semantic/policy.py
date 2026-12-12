"""权限策略 —— 三层 RBAC 的唯一实现点。

三层（P3 先做前两层，第三层在 P5 补齐）
--------------------------------------
1. **数据层**：编译期注入行过滤（员工只看自己的待办）与列掩码（利润字段）；
2. **工具层**：按角色裁剪工具白名单——agent 物理上拿不到越权工具；
3. **输出层**：响应后置过滤 + 拒答留痕（P5）。

为什么必须在编译期而不是提示词里
--------------------------------
提示词里的「请不要输出利润数据」是可以被绕过的（换个说法、换个问法）。
放在编译期，SQL 里根本没有那些行/列，绕不过去。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from data.pack import PackSpec


class PermissionDenied(Exception):
    """越权访问。捕获后应「拒答 + 留痕」，不要静默降级。

    `scope` 表示缺哪个权限（如 `profit.read`）；
    `target` 表示这次请求瞄准的具体对象（如某条产线）。
    产线越权**不是**缺权限，把它塞进 scope 会让审计分类失真，
    所以用独立字段表达。
    """

    def __init__(self, scope: str, role: str, *, target: str | None = None) -> None:
        text = f"角色 {role!r} 无权访问 {scope!r}"
        if target:
            text += f"（{target}）"
        super().__init__(text)
        self.scope = scope
        self.role = role
        self.target = target


@dataclass
class RoleContext:
    """一次访问的角色上下文。

    `scopes` 来自领域包 `pack.yaml` 的 roles 声明，
    不由模型或前端传入——这是权限收口的前提。
    """

    role_id: str
    label: str
    scopes: set[str] = field(default_factory=set)
    # 产线绑定：非空表示该身份只属于一条线（填报员），空表示不绑单线
    line: str | None = None
    # 行过滤：SQL 片段 + 命名参数。为空表示不限制
    row_filter: str | None = None
    row_params: dict[str, Any] = field(default_factory=dict)
    # 列掩码：结果中不允许出现的列名
    col_mask: set[str] = field(default_factory=set)

    # ---------- 判定 ----------

    def can(self, scope: str) -> bool:
        return scope in self.scopes

    def require(self, scope: str) -> None:
        if not self.can(scope):
            raise PermissionDenied(scope, self.role_id)

    def mask_row(self) -> str | None:
        return self.row_filter

    def to_dict(self) -> dict[str, Any]:
        return {
            "role": self.role_id,
            "label": self.label,
            "scopes": sorted(self.scopes),
            "line": self.line,
        }


# ============ 从领域包构造 ============

# 未选择身份：零权限。
#
# 为什么需要它
# -----------
# HTTP 请求在用户还没选身份时也必须开一个 session。此前默认给了 `manager`，
# 而 manager 在 wx 包里能读正式报表——等于未登录访客直接拿到管理权限，
# 与「默认最小权限」的原则相反。这里用 guest 表达「谁都不是」：
# scopes 为空，任何数据动作都会在权限层被否决，页面上只剩身份选择。
GUEST_ROLE_ID = "guest"
GUEST_LABEL = "未选择身份"


def build_guest_role() -> RoleContext:
    return RoleContext(role_id=GUEST_ROLE_ID, label=GUEST_LABEL, scopes=set())


# 员工视角的行过滤：只能看属于自己名下的待办
EMPLOYEE_ROW_FILTER = "owner = $actor"

# 产线视角的行过滤：填报员只能看自己那条线
LINE_ROW_FILTER = "line_id = $line_id"


def build_role(pack: PackSpec, role_id: str, *, actor: str | None = None) -> RoleContext:
    """按领域包声明的角色构造上下文。

    找不到角色时抛错而不是给一个「默认全权」——默认放行是最危险的写法。
    """
    spec = next((r for r in pack.roles if r.id == role_id), None)
    if spec is None:
        raise ValueError(
            f"未定义角色 {role_id!r}，可选：{[r.id for r in pack.roles]}"
        )

    ctx = RoleContext(
        role_id=spec.id, label=spec.label, scopes=set(spec.scopes), line=spec.line
    )

    # 产线绑定（如 line_a / line_b）：B 线数据在编译期就不进 SQL，
    # 而不是查出来再靠前端隐藏——越权提问也拿不到另一条线的数字。
    if spec.line:
        ctx.row_filter = LINE_ROW_FILTER
        ctx.row_params = {"line_id": spec.line}

    # 员工：行级过滤到本人；利润列一律掩码
    if role_id == "employee":
        ctx.row_filter = EMPLOYEE_ROW_FILTER
        ctx.row_params = {"actor": actor or ""}
        ctx.col_mask = {"amount", "profit", "revenue", "cost", "expense"}

    return ctx


def available_roles(pack: PackSpec) -> list[tuple[str, str]]:
    return [(r.id, r.label) for r in pack.roles]