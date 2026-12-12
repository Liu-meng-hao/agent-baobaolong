"""报告上下文工厂：按角色装配一次会话所需的全部依赖。

抽出来的原因：CLI、MCP 服务端、API 都需要「同一套装配」。
如果各自拼一遍，迟早会出现「页面用 A 口径、接口用 B 口径」的漂移。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from core.clock import BusinessClock, build_clock
from core.config import Settings, get_settings
from core.storage import Storage
from data.engine import DataEngine
from data.pack import PackSpec
from reports.base import ReportContext
from semantic.compiler import Compiler
from semantic.policy import RoleContext, build_role
from semantic.registry import MetricRegistry


@dataclass
class Session:
    """一次会话的全部依赖。用完要 `close()`。"""

    ctx: ReportContext
    policy: RoleContext
    engine: DataEngine
    pack: PackSpec
    memory: Any = None            # MemoryPolicy
    proposals: Any = None         # ProposalQueue

    def close(self) -> None:
        self.engine.close()


def open_session(
    *,
    role_id: str = "manager",
    actor: str | None = None,
    settings: Settings | None = None,
    clock: BusinessClock | None = None,
    pack: PackSpec | None = None,
) -> Session:
    from memory.policy import MemoryPolicy
    from memory.proposal import ProposalQueue
    from memory.store import MemoryStore

    settings = settings or get_settings()
    pack = pack or PackSpec.load(settings.pack_dir)
    # 时钟优先级:显式 clock > settings.business_now(承载 /ui/clock 推进) > 领域包时点。
    # .env 不写 BUSINESS_NOW 时由领域包供初始时点(wx=12-06 / default=09-16),
    # 推进后 settings.business_now 被写值,后续会话必须跟随,否则 header 与 /api/clock 漂移。
    clock = clock or build_clock(settings.business_now or pack.business_now)

    storage = Storage(settings, clock)
    proposals = ProposalQueue(storage, clock)

    # 语义层基线 + 运行时口径覆盖（口径只有一处真相：都在语义层）
    registry = MetricRegistry.from_pack(pack, overrides=proposals.active_overrides())

    engine = DataEngine(pack)
    # 源文件只读：补报/审核结论落在写入层，报表读「源视图 + 写入层」的叠加视图。
    # 写入层为空时该调用直接返回 0，不改变任何基线数字。
    from data.overlay import attach_daily_overlay

    attach_daily_overlay(engine, storage)
    # guest 表示「还没选身份」：零权限，不走包内角色。
    # 让 guest 落在一个不存在的角色上会抛 ValueError，HTTP 层就只能 500。
    from semantic.policy import GUEST_ROLE_ID, build_guest_role

    if role_id == GUEST_ROLE_ID:
        policy = build_guest_role()
    else:
        policy = build_role(pack, role_id, actor=actor)

    mem_store = MemoryStore(storage, clock, settings)
    memory = MemoryPolicy(mem_store, clock)

    ctx = ReportContext(
        pack=pack,
        registry=registry,
        compiler=Compiler(registry, pack),
        engine=engine,
        as_of=clock.timestamp(),
        stat_date=clock.business_date(),
        storage=storage,
        clock=clock,
        policy=policy,
    )
    return Session(
        ctx=ctx,
        policy=policy,
        engine=engine,
        pack=pack,
        memory=memory,
        proposals=proposals,
    )


def describe_session(session: Session) -> dict[str, Any]:
    return {
        "pack": session.pack.name,
        "role": session.policy.role_id,
        "scopes": sorted(session.policy.scopes),
        "as_of": session.ctx.as_of,
        "data_version": session.engine.data_version(),
    }