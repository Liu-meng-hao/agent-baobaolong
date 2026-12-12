"""agentctl —— 底座命令行。

用途有三：
1. 快速验证：不碰 UI 就能跑通核心链路；
2. 自动演示：`agentctl demo` 一条命令跑完整剧本（P6 实现）；
3. 对照计时：`agentctl bench` 产出「人工 vs 智能体」的耗时与入口数（P6 实现）。
"""

from __future__ import annotations

import json
import os
from datetime import datetime

import typer

from cli.memory_cli import register as _register_memory
from core.clock import TZ, build_clock
from core.config import get_settings
from core.logging import get_logger
from core.storage import Storage
from data.pack import PackSpec

app = typer.Typer(add_completion=False, help="通用智能体底座 CLI")
model_app = typer.Typer(help="模型目录与槽位")
clock_app = typer.Typer(help="业务时钟")
pack_app = typer.Typer(help="领域包")

app.add_typer(model_app, name="model")
app.add_typer(clock_app, name="clock")
app.add_typer(pack_app, name="pack")

settings = get_settings()
log = get_logger("cli")


def _clock():
    """业务时钟。

    `.env` 的 `BUSINESS_NOW` 是**默认值**，领域包 `pack.yaml` 的 `business_now`
    优先：新题包的时点（2026-12-06）写在包里，换包即换时点，不必改 `.env`，
    否则一次 `--pack wx` 会把原包的时点带进来，几十行数据被误判越界。
    """
    declared = None
    pack_dir = settings.pack_dir
    if (pack_dir / "pack.yaml").exists():
        from data.pack import PackSpec

        declared = PackSpec.load(pack_dir).business_now
    return build_clock(declared or settings.business_now)


@app.callback()
def _main(
    ctx: typer.Context,
    pack: str = typer.Option(
        None,
        "--pack",
        "-p",
        help="指定领域包（覆盖 .env 的 PACK），如 --pack wx",
        show_default=False,
    ),
) -> None:
    """全局选项：命令行 --pack 优先，否则用 .env 的 PACK。

    为什么不改 .env：
      同一套底座要能同时演示原包与新题包，改 .env 是全局副作用，
      一次误切会让所有后续命令都跑错包。放在命令行上，作用域只在这一条命令。

    为什么同时切数据库文件：
      `report_snapshots` 只按 (kind, business_date) 索引，不含包名。
      两个包都把周报写进同一个 `agent.db` 时会互相覆盖、回查时串包。
      `DB_PATH` 本就是可配置项，按包分库最小改动且无需动 storage（资产）。
      显式指定过 `DB_PATH` 的环境变量时尊重原设置，不擅自覆盖。
    """
    if pack is None:
        return
    pack_dir = settings.packs_dir / pack
    if not pack_dir.is_dir():
        typer.echo(f"领域包不存在：{pack_dir}", err=True)
        raise typer.Exit(code=2)

    # 显式指定过 DB_PATH 就不改，避免覆盖用户的部署配置
    if not os.environ.get("DB_PATH"):
        base = settings.db_path
        stem, suffix = os.path.splitext(base)
        settings.db_path = f"{stem}.{pack}{suffix}"

    # Settings 是 lru_cache 的单例；只在本进程内改写，不落盘
    settings.pack = pack

    # 领域包声明的业务时点优先（与 `_clock()` 同一规则）。
    # 否则 `--pack wx serve` 会用 .env 的旧时点建会话，
    # 12 月的数据全被「越界防护」滤掉，页面看着像没数据。
    from data.pack import PackSpec

    declared_now = PackSpec.load(pack_dir).business_now
    if declared_now:
        settings.business_now = declared_now


# ============================== 基础 ==============================


@app.command()
def version() -> None:
    """打印各核心包版本，用于核对是否与锁定清单一致。"""
    from importlib.metadata import PackageNotFoundError
    from importlib.metadata import version as pkg_version

    wanted = [
        "langchain",
        "langchain-core",
        "langgraph",
        "deepagents",
        "langchain-openai",
        "langchain-mcp-adapters",
        "langgraph-checkpoint-sqlite",
        "duckdb",
        "fastapi",
        "pydantic",
    ]
    for name in wanted:
        try:
            print(f"{name:32s} {pkg_version(name)}")
        except PackageNotFoundError:
            print(f"{name:32s} (未安装)")


@app.command()
def init() -> None:
    """初始化运行目录与数据库表。"""
    clock = _clock()
    storage = Storage(settings, clock)
    print(f"业务时点 : {clock.timestamp()}")
    print(f"数据库   : {settings.db_file}")
    print(f"领域包   : {settings.pack_dir}")
    print(f"表已就绪 : {storage._path.name}")


# ============================== 模型 ==============================


@model_app.command("list")
def model_list(discover: bool = typer.Option(True, help="是否调用端点做运行时发现")) -> None:
    """列出可用模型与当前槽位。"""
    from core.llm import get_registry

    reg = get_registry()
    if discover:
        reg.discover()
    print(f"{'模型 id':28s} {'层级':10s} {'可用':6s} 说明")
    for m in reg.list_models():
        print(f"{m.id:28s} {m.tier:10s} {('是' if m.available else '否'):6s} {m.note}")
    print("\n槽位：")
    for slot, mid in reg.slots.items():
        print(f"  {slot:10s} -> {mid}")
    if reg.state_path.exists():
        print(f"\n当前选择来自本机持久化：{reg.state_path}（agentctl model reset 可清除）")


@model_app.command("set")
def model_set(model_id: str = typer.Argument(..., help="模型 id")) -> None:
    """切换主模型并持久化（只影响 Agent 推理，不影响报表数字）。"""
    from core.llm import get_registry

    reg = get_registry()
    before = reg.set_primary(model_id, actor="cli")
    _audit_model_change(before, model_id)
    print(f"primary -> {reg.resolve('primary')}（已持久化，重启仍生效）")


@model_app.command("reset")
def model_reset() -> None:
    """清除持久化的模型选择，回到 .env 的 LLM_MODEL。"""
    from core.llm import get_registry

    reg = get_registry()
    before = reg.resolve("primary")
    after = reg.clear_persisted()
    if before != after:
        _audit_model_change(before, after)
    print(f"primary -> {after}（已回到 .env 的 LLM_MODEL）")


def _audit_model_change(before: str, after: str) -> None:
    Storage(settings, _clock()).log_audit(
        "model.primary.changed",
        actor="cli",
        decision="ok",
        detail={"before": before, "after": after},
    )


# ============================== 时钟 ==============================


@clock_app.command("show")
def clock_show() -> None:
    clock = _clock()
    print(f"业务时点 : {clock.timestamp()}")
    print(f"统计日   : {clock.business_date()}")
    print(f"快照前缀 : {clock.snapshot_id()}")


@clock_app.command("advance")
def clock_advance(
    days: float = 0.0,
    hours: float = 0.0,
    minutes: float = 0.0,
) -> None:
    """推进演示时钟（示例：--hours 8）。"""
    clock = _clock()
    new_now = clock.advance(days=days, hours=hours, minutes=minutes)
    print(f"推进后   : {new_now.isoformat(timespec='seconds')}")


@clock_app.command("set")
def clock_set(when: str = typer.Argument(..., help="ISO 时间，如 2026-09-17T08:30:00+08:00")) -> None:
    clock = _clock()
    dt = datetime.fromisoformat(when)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TZ)
    print(f"设置后   : {clock.set(dt).isoformat(timespec='seconds')}")


# ============================== 领域包 ==============================


@pack_app.command("list")
def pack_list() -> None:
    if not settings.packs_dir.exists():
        print("packs/ 不存在")
        return
    for p in sorted(settings.packs_dir.iterdir()):
        if p.is_dir():
            mark = "*" if p.name == settings.pack else " "
            print(f"{mark} {p.name}")


@pack_app.command("show")
def pack_show() -> None:
    """打印当前领域包的配置摘要。"""
    import yaml

    pack_dir = settings.pack_dir
    if not pack_dir.exists():
        raise typer.BadParameter(f"领域包不存在：{pack_dir}")
    meta_file = pack_dir / "pack.yaml"
    meta = yaml.safe_load(meta_file.read_text(encoding="utf-8")) if meta_file.exists() else {}
    print(json.dumps(meta, ensure_ascii=False, indent=2))


# ============================== 服务 ==============================


@app.command()
def serve(host: str = "127.0.0.1", port: int = 8000, reload: bool = False) -> None:
    """启动 Web 服务。"""
    import uvicorn

    uvicorn.run("api.app:app", host=host, port=port, reload=reload)


# ============================== 占位（后续阶段实现）==============================


@app.command()
def profile(
    source: str = typer.Argument("", help="数据目录（留空用领域包的 data_root）"),
    write: bool = typer.Option(True, help="是否把体检报告写到 var/profile.json"),
    as_json: bool = typer.Option(False, "--json", help="输出原始 JSON"),
    samples: int = typer.Option(3, help="每列抽样展示条数"),
) -> None:
    """[P1] 数据体检：结构、主键、时间列、脏数据、关联命中率。"""
    from data.pack import PackSpec
    from data.profile import profile_pack, write_report

    pack = PackSpec.load(settings.pack_dir)
    if pack.errors:
        typer.echo("领域包有错误，先修 sources.yaml：", err=True)
        for e in pack.errors:
            typer.echo(f"  - {e}", err=True)
        raise typer.Exit(code=1)

    if source:
        from pathlib import Path

        pack.data_root = Path(source)

    # 领域包声明的业务时点优先于 .env：时点属于业务事实，写在包里才对得上数据
    business_now = pack.business_now or settings.business_now
    report = profile_pack(pack, business_now=business_now, sample_rows=samples)

    if as_json:
        typer.echo(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    else:
        _print_profile(report)

    if write:
        out = settings.root / "var" / "profile.json"
        write_report(report, out)
        typer.echo(f"\n报告已写入：{out}")


def _print_profile(report) -> None:
    """人读格式：先表格，再结论，最后建议。"""
    typer.echo(f"领域包   : {report.pack}")
    typer.echo(f"业务时点 : {report.business_now}")
    typer.echo(f"数据版本 : {report.data_version}")
    typer.echo(f"数据截至 : {report.data_time or '(未声明 updated_at)'}")

    typer.echo("\n【结构】")
    header = f"  {'实体':22s} {'行数':>6s} {'列':>4s} {'主键唯一':>8s} {'时间范围':>28s}"
    typer.echo(header)
    typer.echo("  " + "-" * (len(header) - 2))
    for e in report.entities:
        key_ok = "是" if e.key_unique else ("空" if e.key_unique is None else "否")
        rng = f"{e.time_min or '-'} ~ {e.time_max or '-'}"
        typer.echo(f"  {e.ref:22s} {e.rows:6d} {len(e.columns):4d} {key_ok:>8s} {rng:>28s}")

    typer.echo("\n【关联命中】")
    for j in report.joins:
        typer.echo(
            f"  {j.left} → {j.right}  [{', '.join(j.on)}]\n"
            f"      左表 {j.left_rows} 行，命中 {j.matched}，未匹配 {j.unmatched}"
            f"（{j.match_rate:.1%}）"
        )

    typer.echo("\n【健康检查】")
    for c in report.health["checks"]:
        mark = "通过" if c["ok"] else "关注"
        typer.echo(f"  [{mark}] {c['name']}：{c['detail']}")
    typer.echo(f"  得分 {report.health['passed']}/{report.health['total']}")

    typer.echo("\n【需要处理】")
    for tip in report.advice:
        typer.echo(f"  - {tip}")

    typer.echo("\n【字段明细】")
    for e in report.entities:
        if not e.columns:
            continue
        typer.echo(f"  {e.ref}（{e.rows} 行）")
        for c in e.columns:
            flag = "  ← 空值多" if c.null_rate > 0.5 else ""
            typer.echo(
                f"    {c.name:22s} {c.dtype:14s} 空值 {c.null_rate:5.1%}"
                f"  唯一 {c.distinct:5d}{flag}"
            )
        for f in e.findings:
            typer.echo(f"    ! {f}")


@app.command()
def weekly(
    week: str = typer.Option(
        "", "--week", "--week-of", help="周内任意一天 YYYY-MM-DD；留空取业务时点所在周"
    ),
    line: str = typer.Option("", help="产线 A / B；留空为两线合计"),
    detail: int = typer.Option(0, help="缺报与未过审明细行数上限，0 表示不要明细"),
    as_json: bool = typer.Option(False, "--json", help="输出 JSON"),
    snapshot: bool = typer.Option(True, help="是否冻结快照"),
    role: str = typer.Option(
        "manager", "--role", "-r", help="按演示身份出报表：line_a / line_b / supervisor / manager"
    ),
) -> None:
    """[P1] 生产运营周报（自然周，周一~周日，跨月取整周）。"""
    _period_report_cmd("week", week, line, detail, as_json, snapshot, role)


@app.command()
def monthly(
    period: str = typer.Option("", help="月份 YYYY-MM；留空取业务时点所在月"),
    line: str = typer.Option("", help="产线 A / B；留空为两线合计"),
    detail: int = typer.Option(0, help="缺报与未过审明细行数上限，0 表示不要明细"),
    as_json: bool = typer.Option(False, "--json", help="输出 JSON"),
    snapshot: bool = typer.Option(True, help="是否冻结快照"),
    role: str = typer.Option(
        "manager", "--role", "-r", help="按演示身份出报表：line_a / line_b / supervisor / manager"
    ),
) -> None:
    """[P1] 生产运营月报（自然月）。"""
    _period_report_cmd("month", period, line, detail, as_json, snapshot, role)


def _period_report_cmd(
    kind: str,
    value: str,
    line: str,
    detail: int,
    as_json: bool,
    snapshot: bool,
    role: str = "manager",
) -> None:
    """周报/月报共用的命令装配。

    两者只是周期不同，取数、渲染、快照完全一致，所以共用一条路径——
    这样「改了周报的打印方式却忘了月报」这类不一致不会再发生。
    默认周期取业务时点：时点已由领域包给定，不猜。
    """
    from data.engine import DataEngine
    from data.pack import PackSpec
    from reports.base import ReportContext
    from semantic.compiler import Compiler
    from semantic.policy import PermissionDenied, build_role
    from semantic.registry import MetricRegistry

    pack = PackSpec.load(settings.pack_dir)
    if pack.errors:
        for e in pack.errors:
            typer.echo(f"领域包错误：{e}", err=True)
        raise typer.Exit(code=1)

    # 身份决定可见范围：管理器看两线正式版，填报员连 report.read 都没有。
    # 角色不在包里就直接拒，不做「默认最大权限」的回退。
    try:
        policy = build_role(pack, role)
    except ValueError as exc:
        typer.echo(f"拒答：{exc}", err=True)
        raise typer.Exit(code=2) from exc

    registry = MetricRegistry.from_pack(pack)
    engine = DataEngine(pack)
    clock = _clock()
    storage = Storage(settings, clock)

    # 补报/审核过的日报要能出现在周报里：把写入层叠加到源视图上
    from data.overlay import attach_daily_overlay

    attach_daily_overlay(engine, storage)

    # 留空时用业务时点推默认周期：周取其所在周，月取其所在月
    value = value or clock.business_date()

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

    from services.publish import NotPublished, Publisher

    try:
        # 有发布权（主管）= 看实时数；没有（管理）= 只读已发布正式版。
        # 用权限分流而不是角色名：换包/换岗位名都不会错。
        result = Publisher(ctx).view(
            kind=kind, period_value=value, line=line or None, detail_limit=detail
        )
    except PermissionDenied as exc:
        # 越权（如 A 线填报员查周报、或指定 B 线）一律拒答并明确原因，
        # 不能静默退化成空报表——空报表会被当成「这条线没数据」。
        typer.echo(f"拒答：{exc}", err=True)
        raise typer.Exit(code=2) from exc
    except NotPublished as exc:
        typer.echo(f"暂无正式版：{exc}", err=True)
        raise typer.Exit(code=3) from exc
    except ValueError as exc:
        typer.echo(f"无法生成：{exc}", err=True)
        raise typer.Exit(code=1) from exc
    finally:
        engine.close()

    if snapshot:
        result.snapshot_id = _freeze(result, clock)

    if as_json:
        typer.echo(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
    else:
        _print_report(result)

    if snapshot:
        typer.echo(f"\n快照已冻结：{result.snapshot_id}")


@app.command()
def report(
    kind: str = typer.Argument(..., help="ops | approval | profit"),
    date: str = typer.Option("", help="统计日 YYYY-MM-DD（运营/审批日报）"),
    period: str = typer.Option("", help="月份 YYYY-MM（利润月报）"),
    detail: int = typer.Option(20, help="明细行数上限，0 表示不要明细"),
    as_json: bool = typer.Option(False, "--json", help="输出 JSON"),
    snapshot: bool = typer.Option(True, help="是否冻结快照"),
) -> None:
    """[P2] 生成报表：ops（运营日报）| approval（审批监控日报）| profit（利润月报）。"""
    from data.engine import DataEngine
    from data.pack import PackSpec
    from reports.approval_daily import build_approval_daily
    from reports.base import ReportContext
    from reports.ops_daily import build_ops_daily
    from reports.profit_monthly import build_profit_monthly, latest_closed_period
    from semantic.compiler import Compiler
    from semantic.registry import MetricRegistry

    pack = PackSpec.load(settings.pack_dir)
    if pack.errors:
        for e in pack.errors:
            typer.echo(f"领域包错误：{e}", err=True)
        raise typer.Exit(code=1)

    registry = MetricRegistry.from_pack(pack)
    engine = DataEngine(pack)
    clock = _clock()

    ctx = ReportContext(
        pack=pack,
        registry=registry,
        compiler=Compiler(registry, pack),
        engine=engine,
        as_of=clock.timestamp(),
        stat_date=date or clock.business_date(),
        period=period or None,
        storage=Storage(settings, clock),
        clock=clock,
    )

    try:
        if kind == "ops":
            result = build_ops_daily(ctx, detail_limit=detail)
        elif kind == "approval":
            result = build_approval_daily(ctx, detail_limit=max(detail, 0) or 100)
        elif kind == "profit":
            if not period:
                typer.echo(f"最近已结账月：{latest_closed_period(ctx)}")
            result = build_profit_monthly(ctx, period=period or None)
        else:
            typer.echo(f"未知报表类型：{kind}（可选 ops / approval / profit）", err=True)
            raise typer.Exit(code=2)
    except ValueError as exc:
        typer.echo(f"无法生成：{exc}", err=True)
        raise typer.Exit(code=1) from exc
    finally:
        engine.close()

    if snapshot:
        result.snapshot_id = _freeze(result, clock)

    if as_json:
        typer.echo(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
    else:
        _print_report(result)

    if snapshot:
        typer.echo(f"\n快照已冻结：{result.snapshot_id}")


def _freeze(result, clock) -> str:
    """冻结报表快照。

    题面：「已投递的日报保留发送时的快照；即时答复以重新读取的数据为准」。
    所以推送那一刻必须把渲染结果存下来，之后数据变了也不改它。
    """
    storage = Storage(settings, clock)
    # 必须用返回值：同一分钟内重复冻结时，存储层会给 id 补 `-2/-3` 序号，
    # 忽略返回值会导致审计里记的 id 与实际落库 id 对不上，事后查不到快照。
    snapshot_id = storage.save_snapshot(
        snapshot_id=clock.snapshot_id(),
        kind=result.kind,
        business_date=clock.business_date(),
        payload=result.to_dict(),
        data_version=result.data_version,
    )
    storage.log_audit(
        "report.snapshot",
        decision="ok",
        detail={"snapshot_id": snapshot_id, "kind": result.kind},
    )
    return snapshot_id


def _print_report(result) -> None:
    typer.echo(f"\n【{result.title}】")
    typer.echo(f"  业务时点 {result.as_of}   数据截至 {result.data_time}")
    typer.echo(f"  数据版本 {result.data_version}")
    for sec in result.sections:
        typer.echo(f"\n  ── {sec.title}")
        if sec.note:
            typer.echo(f"     （{sec.note}）")
        for m in sec.metrics:
            flag = "" if m.status == "ok" else f"  [{m.status}]"
            value = "—" if m.value is None else _fmt_value(m.value, m.unit)
            # 布尔标注不带单位（「是 bool」没有意义）
            unit = "" if m.unit == "bool" else (m.unit or "")
            typer.echo(f"     {m.name:24s} {value:>16s} {unit}{flag}")
            if m.note:
                typer.echo(f"       · {m.note}")
    if result.rows:
        typer.echo(f"\n  ── 明细（{len(result.rows)} 行）")
        _print_rows(result.rows)
    if result.rules:
        typer.echo("\n  ── 口径依据")
        for r in result.rules:
            typer.echo(f"     {r}")
    if result.warnings:
        typer.echo("\n  ── 提示")
        for w in result.warnings:
            typer.echo(f"     - {w}")


def _fmt_value(value, unit: str | None) -> str:
    """按单位挑小数位。

    比率固定两位（口径要求）；计件/条数按整数显示，
    否则「计划量 4865」会印成「4,865.00」，读者会以为它有小数精度。
    布尔型标注（如「部分数据」）显示 是/否，而不是 1.00。
    """
    if unit == "bool":
        return "是" if value else "否"
    if unit == "%":
        return f"{value:,.2f}"
    if unit in ("件", "张", "条"):
        return f"{value:,.0f}"
    return f"{value:,.2f}"


def _print_rows(rows: list[dict]) -> None:
    cols = list(rows[0].keys())
    widths = {c: max(len(str(c)), *(len(str(r.get(c, ""))) for r in rows)) for c in cols}
    widths = {c: min(w, 26) for c, w in widths.items()}
    header = "  ".join(str(c)[: widths[c]].ljust(widths[c]) for c in cols)
    typer.echo("     " + header)
    typer.echo("     " + "-" * len(header))
    for r in rows[:20]:
        line = "  ".join(str(r.get(c, ""))[: widths[c]].ljust(widths[c]) for c in cols)
        typer.echo("     " + line)


@app.command()
def ask(
    question: str = typer.Argument(..., help="自然语言问题"),
    role: str = typer.Option("manager", help="角色：manager | employee"),
    actor: str = typer.Option("", help="员工角色时的登录人"),
    no_agent: bool = typer.Option(False, help="只用快车道，不启用 Agent"),
    show_trace: bool = typer.Option(False, help="显示工具调用轨迹"),
) -> None:
    """[P3] 自然语言追问：快车道优先，其余交 deepagents。"""
    from data.engine import DataEngine
    from data.pack import PackSpec
    from graph.router import route
    from reports.base import ReportContext
    from semantic.compiler import Compiler
    from semantic.policy import PermissionDenied, build_role
    from semantic.registry import MetricRegistry

    pack = PackSpec.load(settings.pack_dir)
    registry = MetricRegistry.from_pack(pack)
    engine = DataEngine(pack)
    clock = _clock()
    policy = build_role(pack, role, actor=actor)
    storage = Storage(settings, clock)

    from data.overlay import attach_daily_overlay

    attach_daily_overlay(engine, storage)

    ctx = ReportContext(
        pack=pack,
        registry=registry,
        compiler=Compiler(registry, pack),
        engine=engine,
        as_of=clock.timestamp(),
        stat_date=clock.business_date(),
        storage=storage,
        clock=clock,
        # 报表工具（report_period）要按身份分流：主管看实时、管理读正式版。
        # 不传 policy 会让 Publisher 拿到 None 而崩，也让行过滤失效。
        policy=policy,
    )

    decision = route(
        question,
        clock.timestamp(),
        allowed_intents=(
            None if pack.fast_lane_intents is None else set(pack.fast_lane_intents)
        ),
    )
    storage.log_route(
        raw_input=question,
        intent=decision.intent,
        level=decision.level,
        confidence=None,
    )

    typer.echo(f"问题：{question}")
    typer.echo(f"角色：{policy.label}（{policy.role_id}）")
    typer.echo(f"路由：{decision.level} → {decision.intent}　（{decision.reason}）\n")

    try:
        if decision.is_fast_lane:
            _run_fast_lane(
                decision, ctx, policy, storage, question=question, show_trace=show_trace
            )
        elif no_agent:
            typer.echo("未启用 Agent，且该问题不在快车道范围内。", err=True)
            raise typer.Exit(code=3)
        else:
            _run_agent(question, ctx, policy, storage, show_trace=show_trace)
    except PermissionDenied as exc:
        storage.log_audit(
            "permission.denied",
            role=policy.role_id,
            decision="denied",
            detail={"scope": exc.scope, "question": question},
        )
        typer.echo(f"\n拒绝：当前角色无权查看该数据（{exc.scope}）。", err=True)
        typer.echo("如需访问，请联系管理者或切换角色。", err=True)
        raise typer.Exit(code=4) from exc
    finally:
        engine.close()


def _run_fast_lane(
    decision, ctx, policy, storage, *, question: str = "", show_trace: bool = False
) -> None:
    """快车道：零 LLM，直接调用确定性工具。"""
    from tools.semantic import build_semantic_tools

    tools = {t.name: t for t in build_semantic_tools(ctx, policy)}

    plan = {
        # 万新电气：周报/月报走快车道（零模型调用，数字必须确定）
        "period_report": (
            "report_period",
            {
                "kind": decision.params.get("kind", "week"),
                "period_value": decision.params.get("period_value"),
                "detail_limit": 10,
            },
        ),
        "ops_daily": ("report_ops_daily", {"date": decision.params.get("date"), "detail_limit": 10}),
        "approval_daily": ("report_approval_daily", {"date": decision.params.get("date"), "detail_limit": 10}),
        "profit_monthly": ("report_profit_monthly", {"period": decision.params.get("period")}),
        "my_todos": ("list_my_todos", {}),
        "list_metrics": ("list_metrics", {}),
    }

    entry = plan.get(decision.intent)
    if entry is None:
        typer.echo("该问题需要 Agent 处理。", err=True)
        raise typer.Exit(code=3)

    name, args = entry
    if name not in tools:
        from semantic.policy import PermissionDenied
        from tools.semantic import TOOL_SCOPES
        from tools.semantic import _allowed as scope_allows

        if not scope_allows(name, policy):
            # 工具存在但被角色裁剪掉了 —— 这不是「需要 Agent」，而是**越权**
            raise PermissionDenied(TOOL_SCOPES.get(name) or "unknown", policy.role_id)

        # 本包没有这个工具（万新包没有待办/运营日报）：降级给 Agent 正常回答。
        # 报成越权会把「本场景没这个能力」说成「你越权了」，很难解释。
        typer.echo("本场景没有该工具，转交 Agent 处理…\n", err=True)
        _run_agent(question, ctx, policy, storage, show_trace=show_trace)
        return

    result = tools[name].invoke(args)

    if isinstance(result, dict) and result.get("error"):
        storage.log_audit("tool.error", tool=name, decision="error", detail={"error": result["error"]})
        if result.get("kind") == "not_published":
            # 业务状态，不是故障：管理人员只读已签发版本，没签发就是没有。
            typer.echo(f"\n{result['error']}")
            typer.echo("说明：管理人员只能回查已签发的正式版，需主管先发布。")
            return
        typer.echo(f"无法回答：{result['error']}", err=True)
        raise typer.Exit(code=1)

    if isinstance(result, dict) and "sections" in result:
        _print_report_dict(result)
    elif isinstance(result, dict) and "items" in result:
        typer.echo(f"待办 {len(result['items'])} 条（过滤条件：{result.get('row_filter')}）")
        _print_rows(result["items"])
    elif isinstance(result, list):
        for m in result:
            typer.echo(f"  {m['id']:26s} {m.get('name',''):24s} {m.get('unit') or ''}")
    else:
        typer.echo(json.dumps(result, ensure_ascii=False, indent=2))

    storage.log_audit("ask.fastlane", tool=name, decision="ok", detail={"intent": decision.intent})


def _print_report_dict(data: dict) -> None:
    """把报表 dict 渲染成人读格式（与 CLI 报表输出一致）。"""
    typer.echo(f"\n【{data.get('title')}】")
    typer.echo(f"  业务时点 {data.get('as_of')}   数据截至 {data.get('data_time')}")
    for sec in data.get("sections", []):
        typer.echo(f"\n  ── {sec.get('title')}")
        for m in sec.get("metrics", []):
            value = m.get("value")
            shown = "—" if value is None else f"{value:,.2f}"
            flag = "" if m.get("status") == "ok" else f"  [{m.get('status')}]"
            typer.echo(f"     {m.get('name'):24s} {shown:>16s} {m.get('unit') or ''}{flag}")
    if data.get("warnings"):
        typer.echo("\n  ── 提示")
        for w in data["warnings"]:
            typer.echo(f"     - {w}")


def _run_agent(question: str, ctx, policy, storage, *, show_trace: bool) -> None:
    """Agent 车道：deepagents 主 Agent + 子 Agent + 技能渐进披露。"""
    from graph.agent import ask as agent_ask
    from graph.agent import build_context_block
    from skills.registry import load_skills
    from tools.semantic import build_semantic_tools
    from tools.skills import build_skill_tools

    skills = load_skills(settings.pack_dir)
    tools = build_semantic_tools(ctx, policy) + build_skill_tools(skills)

    typer.echo(f"已装载工具 {len(tools)} 个、技能 {len(skills)} 个，正在推理…\n")

    answer = agent_ask(
        question,
        tools,
        policy=policy,
        skill_prompt=skills.prompt_block(),
        context_block=build_context_block(ctx.pack, policy, ctx.as_of, tools),
    )

    if show_trace and answer.tool_calls:
        typer.echo("工具调用轨迹：")
        for call in answer.tool_calls:
            typer.echo(f"  · {call['name']}({json.dumps(call['args'], ensure_ascii=False)})")
        typer.echo("")

    typer.echo(answer.text or "（模型未给出文字回答）")

    storage.log_audit(
        "ask.agent",
        decision="ok",
        detail={"question": question, "tools": len(tools), "calls": len(answer.tool_calls)},
    )


todo_app = typer.Typer(help="OA 待办：起草 → 确认 → 回查")
app.add_typer(todo_app, name="todo")


@todo_app.command("draft")
def todo_draft(
    title: str = typer.Option(..., help="待办标题"),
    owner: str = typer.Option(..., help="负责人"),
    due: str = typer.Option(..., help="期限 ISO，如 2026-09-18T18:00:00+08:00"),
    requirement: str = typer.Option(..., help="处理要求"),
    related: str = typer.Option("", help="关联单号"),
    role: str = typer.Option("manager", help="角色"),
) -> None:
    """起草一条待办（**不写入**）。"""
    from semantic.policy import PermissionDenied, build_role
    from services.oa import OAWriter, describe_draft

    pack = PackSpec.load(settings.pack_dir)
    clock = _clock()
    policy = build_role(pack, role)
    writer = OAWriter(Storage(settings, clock), clock, policy)

    try:
        draft = writer.draft(
            title=title,
            owner=owner,
            due_at=due,
            requirement=requirement,
            related_no=related or None,
        )
    except PermissionDenied as exc:
        typer.echo(f"拒绝：{exc}", err=True)
        raise typer.Exit(code=4) from exc

    typer.echo(describe_draft(draft))
    typer.echo(f"\n确认后执行：agentctl todo confirm {draft.draft_id}")


@todo_app.command("confirm")
def todo_confirm(
    draft_id: str = typer.Argument(..., help="草稿号"),
    role: str = typer.Option("manager", help="角色"),
) -> None:
    """授权确认并写入。重复确认返回同一编号。"""
    from semantic.policy import PermissionDenied, build_role
    from services.oa import OAWriter

    pack = PackSpec.load(settings.pack_dir)
    clock = _clock()
    policy = build_role(pack, role)
    writer = OAWriter(Storage(settings, clock), clock, policy)

    try:
        receipt = writer.commit(draft_id)
    except PermissionDenied as exc:
        typer.echo(f"拒绝：{exc}", err=True)
        raise typer.Exit(code=4) from exc
    except ValueError as exc:
        typer.echo(f"无法确认：{exc}", err=True)
        raise typer.Exit(code=1) from exc

    if receipt.created:
        typer.echo(f"已创建待办：{receipt.todo_no}")
    else:
        typer.echo(f"该事项已存在，返回原编号：{receipt.todo_no}（未重复创建）")
    rec = receipt.record or {}
    typer.echo(f"  负责人 {rec.get('owner')}  期限 {rec.get('due_at')}  状态 {rec.get('status')}")


@todo_app.command("get")
def todo_get(todo_no: str = typer.Argument(..., help="待办编号")) -> None:
    """回查已写入的待办。"""
    from semantic.policy import build_role
    from services.oa import OAWriter

    pack = PackSpec.load(settings.pack_dir)
    clock = _clock()
    policy = build_role(pack, "manager")
    writer = OAWriter(Storage(settings, clock), clock, policy)

    rec = writer.get(todo_no)
    if rec is None:
        typer.echo(f"未找到待办 {todo_no}", err=True)
        raise typer.Exit(code=1)
    typer.echo(json.dumps(rec, ensure_ascii=False, indent=2))


@todo_app.command("list")
def todo_list(limit: int = typer.Option(20, help="条数上限")) -> None:
    """列出本队写入的待办（不含素材自带历史待办）。"""
    from semantic.policy import build_role
    from services.oa import OAWriter

    pack = PackSpec.load(settings.pack_dir)
    clock = _clock()
    policy = build_role(pack, "manager")
    writer = OAWriter(Storage(settings, clock), clock, policy)

    items = writer.list_mine(limit=limit)
    if not items:
        typer.echo("尚未写入任何待办。")
        return
    typer.echo(f"共 {len(items)} 条：")
    _print_rows(items)


daily_app = typer.Typer(help="日报状态机：补报 → 提交 → 审核 / 退回")
app.add_typer(daily_app, name="daily")


def _daily_writer(role: str):
    """装配日报写入器（含叠加视图），返回 (writer, engine)。

    调用方负责 `engine.close()`：DuckDB 连接与视图是进程内资源，
    不关会在同一次演示里越积越多。
    """
    from data.engine import DataEngine
    from data.overlay import attach_daily_overlay
    from semantic.policy import build_role
    from services.daily_report import DailyReportWriter

    pack = PackSpec.load(settings.pack_dir)
    clock = _clock()
    engine = DataEngine(pack)
    storage = Storage(settings, clock)
    attach_daily_overlay(engine, storage)
    return DailyReportWriter(storage, clock, build_role(pack, role), engine), engine


@daily_app.command("draft")
def daily_draft(
    date: str = typer.Option(..., help="日期 YYYY-MM-DD"),
    line: str = typer.Option(..., help="产线 A / B"),
    planned: int = typer.Option(..., help="计划量（件）"),
    completed: int = typer.Option(..., help="完工量（件）"),
    inspected: int = typer.Option(..., help="检验量（件）"),
    qualified: int = typer.Option(..., help="合格量（件）"),
    note: str = typer.Option("", help="异常说明（可空）"),
    role: str = typer.Option("line_a", help="角色：line_a / line_b / supervisor"),
) -> None:
    """补报日报草稿（**不提交、不进实绩**）。"""
    from semantic.policy import PermissionDenied
    from services.daily_report import describe_draft

    writer, engine = _daily_writer(role)
    try:
        draft = writer.draft(
            date=date,
            line_id=line,
            planned_qty=planned,
            completed_qty=completed,
            inspected_qty=inspected,
            qualified_qty=qualified,
            note=note,
        )
    except PermissionDenied as exc:
        typer.echo(f"拒绝：{exc}", err=True)
        raise typer.Exit(code=4) from exc
    except ValueError as exc:
        typer.echo(f"无法补报：{exc}", err=True)
        raise typer.Exit(code=1) from exc
    finally:
        engine.close()

    typer.echo(describe_draft(draft))
    typer.echo(
        f"\n确认后执行：agentctl --pack wx daily submit --date {draft.date} --line {draft.line_id}"
    )


@daily_app.command("submit")
def daily_submit(
    date: str = typer.Option(..., help="日期 YYYY-MM-DD"),
    line: str = typer.Option(..., help="产线 A / B"),
    role: str = typer.Option("line_a", help="角色：line_a / line_b / supervisor"),
) -> None:
    """提交待审（草稿 / 已退回 → 待审核）。重复提交幂等。"""
    _daily_action("submit", role=role, date=date, line=line)


@daily_app.command("approve")
def daily_approve(
    date: str = typer.Option(..., help="日期 YYYY-MM-DD"),
    line: str = typer.Option(..., help="产线 A / B"),
    role: str = typer.Option("supervisor", help="角色：supervisor"),
) -> None:
    """主管审核通过（待审核 → 已通过，进入实绩）。重复审核幂等。"""
    _daily_action("approve", role=role, date=date, line=line)


@daily_app.command("return")
def daily_return(
    date: str = typer.Option(..., help="日期 YYYY-MM-DD"),
    line: str = typer.Option(..., help="产线 A / B"),
    reason: str = typer.Option(..., help="退回理由（必填）"),
    role: str = typer.Option("supervisor", help="角色：supervisor"),
) -> None:
    """主管退回（待审核 → 已退回，沿用原 report_id）。"""
    _daily_action("return", role=role, date=date, line=line, reason=reason)


@daily_app.command("revise")
def daily_revise(
    date: str = typer.Option(..., help="日期 YYYY-MM-DD"),
    line: str = typer.Option(..., help="产线 A / B"),
    planned: int = typer.Option(..., help="计划量（件）"),
    completed: int = typer.Option(..., help="完工量（件）"),
    inspected: int = typer.Option(..., help="检验量（件）"),
    qualified: int = typer.Option(..., help="合格量（件）"),
    note: str = typer.Option("", help="异常说明（可空）"),
    role: str = typer.Option("line_a", help="角色：line_a / line_b / supervisor"),
) -> None:
    """退回后修改（沿用原 report_id，状态仍为已退回）。"""
    from semantic.policy import PermissionDenied
    from services.daily_report import describe_draft

    writer, engine = _daily_writer(role)
    try:
        draft = writer.revise(
            date=date,
            line_id=line,
            planned_qty=planned,
            completed_qty=completed,
            inspected_qty=inspected,
            qualified_qty=qualified,
            note=note,
        )
    except PermissionDenied as exc:
        typer.echo(f"拒绝：{exc}", err=True)
        raise typer.Exit(code=4) from exc
    except ValueError as exc:
        typer.echo(f"无法修改：{exc}", err=True)
        raise typer.Exit(code=1) from exc
    finally:
        engine.close()

    typer.echo(describe_draft(draft))
    typer.echo(f"\n修改后执行：agentctl --pack wx daily submit --date {date} --line {line}")


def _daily_action(action: str, *, role: str, date: str, line: str, **kwargs) -> None:
    """submit / approve / return 共用的装配与输出（三者的差别只在服务方法）。"""
    from semantic.policy import PermissionDenied

    writer, engine = _daily_writer(role)
    try:
        receipt = getattr(writer, action)(date=date, line_id=line, **kwargs)
    except PermissionDenied as exc:
        typer.echo(f"拒绝：{exc}", err=True)
        raise typer.Exit(code=4) from exc
    except ValueError as exc:
        typer.echo(f"无法{action}：{exc}", err=True)
        raise typer.Exit(code=1) from exc
    finally:
        engine.close()

    mark = "完成" if receipt.changed else "无变化"
    typer.echo(
        f"[{mark}] {receipt.date} {receipt.line_id} 线 "
        f"{receipt.report_id} → {receipt.status}"
        f"（{receipt.to_dict()['status_label']}）：{receipt.message}"
    )


@daily_app.command("get")
def daily_get(
    date: str = typer.Option(..., help="日期 YYYY-MM-DD"),
    line: str = typer.Option(..., help="产线 A / B"),
    role: str = typer.Option("line_a", help="角色：line_a / line_b / supervisor"),
) -> None:
    """回查一天一线：写入层优先，没有则回落源数据。"""
    from semantic.policy import PermissionDenied

    writer, engine = _daily_writer(role)
    try:
        rec = writer.get(date=date, line_id=line)
    except PermissionDenied as exc:
        typer.echo(f"拒绝：{exc}", err=True)
        raise typer.Exit(code=4) from exc
    except ValueError as exc:
        typer.echo(f"查询失败：{exc}", err=True)
        raise typer.Exit(code=1) from exc
    finally:
        engine.close()

    if rec is None:
        typer.echo(f"未找到 {date} {line} 线的日报")
        raise typer.Exit(code=1)
    typer.echo(json.dumps(rec, ensure_ascii=False, indent=2))


@daily_app.command("list")
def daily_list(
    status: str = typer.Option("", help="按状态过滤：draft / submitted / approved / returned"),
    limit: int = typer.Option(20, help="条数上限"),
    role: str = typer.Option("supervisor", help="角色：line_a / line_b / supervisor"),
) -> None:
    """列出写入层的日报（填报员只看本线）。"""
    from semantic.policy import PermissionDenied

    writer, engine = _daily_writer(role)
    try:
        items = writer.list_mine(status=status or None, limit=limit)
    except PermissionDenied as exc:
        typer.echo(f"拒绝：{exc}", err=True)
        raise typer.Exit(code=4) from exc
    finally:
        engine.close()

    if not items:
        typer.echo("写入层暂无日报记录。")
        return
    typer.echo(f"共 {len(items)} 条（写入层）：")
    _print_rows(items)


@daily_app.command("seed")
def daily_seed(
    date: str = typer.Option("2026-12-02", help="补报日期（题面锚点：12 月 2 日 A 线缺报）"),
    line: str = typer.Option("A", help="产线 A / B"),
    planned: int = typer.Option(612, help="计划量（件）"),
    completed: int = typer.Option(598, help="完工量（件）"),
    inspected: int = typer.Option(566, help="检验量（件）"),
    qualified: int = typer.Option(549, help="合格量（件）"),
    source_date: str = typer.Option("2026-12-03", help="顺带审核的源待审日报日期"),
    approve_source: bool = typer.Option(
        True, "--approve-source/--no-approve-source", help="是否顺带审核源里的待审日报"
    ),
) -> None:
    """把演示库推到可演示状态（幂等，可反复执行）。

    做的事：补报 → 提交 → 审核；若源里还有一条待审日报，再顺带审核。
    只写本队的写入层（`var/agent.wx.db`），不改素材 xlsx。
    """
    from semantic.policy import PermissionDenied

    line_role = f"line_{line.lower()}"
    writer, engine_line = _daily_writer(line_role)
    boss, engine_boss = _daily_writer("supervisor")
    try:
        rec = boss.get(date=date, line_id=line)
        if rec is not None and rec["status"] == "approved":
            typer.echo(f"跳过：{date} {line} 线已审核通过")
        else:
            if rec is None:
                writer.draft(
                    date=date,
                    line_id=line,
                    planned_qty=planned,
                    completed_qty=completed,
                    inspected_qty=inspected,
                    qualified_qty=qualified,
                    note="演示：补报缺报日",
                )
                typer.echo(f"1. 已补报草稿 {date} {line} 线")
            elif rec["status"] == "returned":
                writer.revise(
                    date=date,
                    line_id=line,
                    planned_qty=planned,
                    completed_qty=completed,
                    inspected_qty=inspected,
                    qualified_qty=qualified,
                    note="演示：按退回意见修改",
                )
                typer.echo(f"1. 已修改退回日报 {date} {line} 线")

            if rec is None or rec["status"] != "submitted":
                writer.submit(date=date, line_id=line)
                typer.echo(f"2. 已提交待审 {date} {line} 线")

            receipt = boss.approve(date=date, line_id=line)
            typer.echo(f"3. {receipt.message} {date} {line} 线 → {receipt.status}")

        if approve_source:
            try:
                seeded = boss.approve(date=source_date, line_id=line)
                mark = "已审核" if seeded.changed else "无需处理"
                typer.echo(f"4. 源待审日报 {source_date} {line} 线：{mark}")
            except ValueError as exc:
                typer.echo(f"4. 源待审日报跳过：{exc}")
    except PermissionDenied as exc:
        typer.echo(f"拒绝：{exc}", err=True)
        raise typer.Exit(code=4) from exc
    except ValueError as exc:
        typer.echo(f"初始化失败：{exc}", err=True)
        raise typer.Exit(code=1) from exc
    finally:
        engine_line.close()
        engine_boss.close()

    typer.echo(
        f"\n下一步：agentctl --pack wx weekly --week {date} --role manager"
    )


publish_app = typer.Typer(help="报表发布：主管签发正式版，管理者只读正式版")
app.add_typer(publish_app, name="publish")


def _publish_ctx(role: str):
    """装配周期报表上下文（发布与查版本共用），返回 (ctx, engine)。"""
    from data.engine import DataEngine
    from data.overlay import attach_daily_overlay
    from reports.base import ReportContext
    from semantic.compiler import Compiler
    from semantic.policy import build_role
    from semantic.registry import MetricRegistry

    pack = PackSpec.load(settings.pack_dir)
    if pack.errors:
        for e in pack.errors:
            typer.echo(f"领域包错误：{e}", err=True)
        raise typer.Exit(code=1)

    policy = build_role(pack, role)
    registry = MetricRegistry.from_pack(pack)
    engine = DataEngine(pack)
    clock = _clock()
    storage = Storage(settings, clock)
    attach_daily_overlay(engine, storage)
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
    return ctx, engine


@publish_app.command("weekly")
def publish_weekly(
    week: str = typer.Option("", help="周内任意一天 YYYY-MM-DD，留空取业务时点"),
    line: str = typer.Option("", help="只发布某条线：A / B（留空为全线）"),
    note: str = typer.Option("", help="发布说明"),
    oa_no: str = typer.Option("", help="关联 OA 办理记录号（KN-03 §3.2）"),
    role: str = typer.Option("supervisor", help="角色：supervisor"),
) -> None:
    """把本周周报签发为正式版（版本号自增，内容相同不重复发版）。"""
    _publish("week", week, line=line, note=note, oa_no=oa_no, role=role)


@publish_app.command("monthly")
def publish_monthly(
    period: str = typer.Option("", help="月份 YYYY-MM，留空取业务时点所在月"),
    line: str = typer.Option("", help="只发布某条线：A / B（留空为全线）"),
    note: str = typer.Option("", help="发布说明"),
    oa_no: str = typer.Option("", help="关联 OA 办理记录号（KN-03 §3.2）"),
    role: str = typer.Option("supervisor", help="角色：supervisor"),
) -> None:
    """把本月月报签发为正式版。"""
    _publish("month", period, line=line, note=note, oa_no=oa_no, role=role)


def _publish(
    kind: str, value: str, *, line: str, note: str, oa_no: str, role: str
) -> None:
    from semantic.policy import PermissionDenied
    from services.publish import Publisher

    value = value or _clock().business_date()
    if kind == "month" and len(value) == 10:
        value = value[:7]  # 允许传日期，自动归到月

    ctx, engine = _publish_ctx(role)
    try:
        info = Publisher(ctx).publish(
            kind=kind, period_value=value, line=line or None, note=note, oa_no=oa_no
        )
    except PermissionDenied as exc:
        typer.echo(f"拒答：{exc}", err=True)
        raise typer.Exit(code=4) from exc
    except ValueError as exc:
        typer.echo(f"无法发布：{exc}", err=True)
        raise typer.Exit(code=1) from exc
    finally:
        engine.close()

    typer.echo(
        f"[{'已发布' if info['created'] else '无变化'}] {info['kind']} "
        f"{info['period_key']} v{info['version']} · {info['publisher']}"
        f" · {info['published_at']}"
    )
    typer.echo(info["message"])


@publish_app.command("list")
def publish_list(
    kind: str = typer.Option("", help="weekly / monthly，留空为全部"),
    limit: int = typer.Option(20, help="条数上限"),
    role: str = typer.Option("supervisor", help="角色：supervisor / manager"),
) -> None:
    """列出已发布的正式版（只显示元信息，不含报表内容）。"""
    from semantic.policy import PermissionDenied
    from services.publish import Publisher

    ctx, engine = _publish_ctx(role)
    try:
        rows = Publisher(ctx).publications(
            kind={"weekly": "weekly", "monthly": "monthly"}.get(kind) or None, limit=limit
        )
    except PermissionDenied as exc:
        typer.echo(f"拒答：{exc}", err=True)
        raise typer.Exit(code=4) from exc
    finally:
        engine.close()

    if not rows:
        typer.echo("暂无发布记录。")
        return
    typer.echo(f"共 {len(rows)} 条：")
    for r in rows:
        typer.echo(
            f"  {r['kind']:<8} {r['period_key']:<9} v{r['version']:<3} "
            f"{r['published_at']}  {r['publisher']}"
        )


policy_app = typer.Typer(help="制度检索：按身份可见范围检索口径原文")
app.add_typer(policy_app, name="policy")


def _knowledge_pack():
    from data.knowledge import load
    from semantic.policy import build_role

    pack = PackSpec.load(settings.pack_dir)
    return pack, load(pack), build_role


def _indent(text: str, prefix: str) -> str:
    return "\n".join(prefix + line for line in text.splitlines())


@policy_app.command("search")
def policy_search(
    query: str = typer.Argument(..., help="关键词，如「合格率」「退回」「发布版本」"),
    top_k: int = typer.Option(3, help="返回条款数上限"),
    include_historical: bool = typer.Option(False, help="包含已停用版本（默认不包含）"),
    role: str = typer.Option("manager", help="角色：line_a / supervisor / manager"),
) -> None:
    """检索制度原文；停用版默认排除，避免拿旧口径回答。"""
    from semantic.policy import PermissionDenied

    pack, kb, build_role = _knowledge_pack()
    try:
        policy = build_role(pack, role)
        policy.require("policy.read")
    except (ValueError, PermissionDenied) as exc:
        typer.echo(f"拒答：{exc}", err=True)
        raise typer.Exit(code=4) from exc

    audiences = {"public"} | ({"lead"} if policy.can("policy.read.lead") else set())
    hits = kb.search(
        query,
        top_k=top_k,
        include_historical=include_historical,
        audiences=audiences,
    )
    if not hits:
        typer.echo("未检索到相关条款（可换关键词，或加 --include-historical 查停用版）。")
        raise typer.Exit(code=1)

    for clause, score in hits:
        typer.echo(f"[命中 {score}] {clause.cite()}   键：{clause.key}")
        typer.echo(_indent(clause.text, "    "))
        typer.echo()


@policy_app.command("show")
def policy_show(
    clause: str = typer.Argument(..., help="条款键，如 KN-01.1.2"),
    role: str = typer.Option("manager", help="角色：line_a / supervisor / manager"),
) -> None:
    """按条款键查看原文（核对引用是否准确）。"""
    from semantic.policy import PermissionDenied

    pack, kb, build_role = _knowledge_pack()
    try:
        policy = build_role(pack, role)
        policy.require("policy.read")
    except (ValueError, PermissionDenied) as exc:
        typer.echo(f"拒答：{exc}", err=True)
        raise typer.Exit(code=4) from exc

    found = kb.get(clause)
    if found is None:
        typer.echo(f"未找到条款：{clause}", err=True)
        raise typer.Exit(code=1)
    audiences = {"public"} | ({"lead"} if policy.can("policy.read.lead") else set())
    if found.audience not in audiences:
        typer.echo(f"拒答：{clause} 属于主管专用制度", err=True)
        raise typer.Exit(code=4)

    typer.echo(found.cite())
    typer.echo(_indent(found.text, "  "))


@policy_app.command("list")
def policy_list(
    include_historical: bool = typer.Option(False, help="包含已停用版本"),
    role: str = typer.Option("manager", help="角色：line_a / supervisor / manager"),
) -> None:
    """列出当前身份可见的制度条款清单。"""
    from semantic.policy import PermissionDenied

    pack, kb, build_role = _knowledge_pack()
    try:
        policy = build_role(pack, role)
        policy.require("policy.read")
    except (ValueError, PermissionDenied) as exc:
        typer.echo(f"拒答：{exc}", err=True)
        raise typer.Exit(code=4) from exc

    audiences = {"public"} | ({"lead"} if policy.can("policy.read.lead") else set())
    rows = kb.listing(include_historical=include_historical, audiences=audiences)
    if not rows:
        typer.echo("没有可见的制度条款。")
        return
    for r in rows:
        typer.echo(f"  {r['key']:<18} {r['cite']}")


@publish_app.command("show")
def publish_show(
    period: str = typer.Option(..., help="周期：周用周内日期 YYYY-MM-DD，月用 YYYY-MM"),
    kind: str = typer.Option("weekly", help="weekly / monthly"),
    version: int = typer.Option(0, help="版本号，0 表示最新版"),
    role: str = typer.Option("manager", help="角色：supervisor / manager"),
) -> None:
    """按「类型 + 期间 + 版本」查看正式版（KN-03 §3.3）。"""
    from semantic.policy import PermissionDenied
    from services.publish import NotPublished, Publisher

    periods = {"weekly": "week", "monthly": "month"}
    if kind not in periods:
        typer.echo("kind 只支持 weekly / monthly", err=True)
        raise typer.Exit(code=1)

    ctx, engine = _publish_ctx(role)
    try:
        result = Publisher(ctx).read_published(
            kind=periods[kind], period_value=period, version=version or None
        )
    except PermissionDenied as exc:
        typer.echo(f"拒答：{exc}", err=True)
        raise typer.Exit(code=4) from exc
    except NotPublished as exc:
        typer.echo(f"暂无正式版：{exc}", err=True)
        raise typer.Exit(code=3) from exc
    finally:
        engine.close()

    typer.echo(f"{result.title}  [{result.snapshot_id}]")
    for warning in result.warnings:
        typer.echo(f"  ! {warning}")
    for section in result.sections:
        typer.echo(f"\n{section.title}")
        for m in section.metrics:
            shown = "—（无数据）" if m.value is None else f"{m.value:g}"
            typer.echo(f"  {m.name:<14} {shown:<12} {m.unit or '':<6} {m.metric_id}")


@app.command()
def mcp(
    transport: str = typer.Option("stdio", help="stdio | http | sse"),
    role: str = typer.Option("manager", help="服务端身份角色"),
    port: int = typer.Option(9100, help="http/sse 端口"),
) -> None:
    """[P4] 启动语义层 MCP 服务端（只读，无写入工具）。"""
    from mcp_server.semantic_server import run as run_server

    typer.echo(f"启动 MCP 服务端：transport={transport} role={role} port={port}")
    typer.echo("注意：服务端只暴露只读工具；写入必须走进程内 HITL 闭环。")
    run_server(transport=transport, role_id=role, port=port)


@app.command()
def demo(
    no_agent: bool = typer.Option(False, help="跳过 Agent 环节（无网络时用）"),
) -> None:
    """[P6] 一键演示剧本：报表 · 快车道 · 权限 · HITL · 时钟 · 数据重取。"""
    from services.demo import run_demo

    raise typer.Exit(code=run_demo(with_agent=not no_agent))


@app.command()
def bench(
    human: str = typer.Option("", help="人工实测耗时，如 q1=180,q2=95,w1=240"),
    out: str = typer.Option("var/bench.md", help="输出路径"),
    no_agent: bool = typer.Option(False, help="跳过 Agent（仅生成模板）"),
) -> None:
    """[P6] 同任务对照计时：人工 vs 智能体。"""
    from services.bench import (
        apply_human_times,
        parse_human_times,
        run_agent_side,
        save,
        summary_dict,
    )

    results = run_agent_side(with_agent=not no_agent)
    times = parse_human_times(human)
    if times:
        apply_human_times(results, times)
    elif not no_agent:
        typer.echo("提示：未提供 --human，人工耗时列将标「待录入」。")
        typer.echo("      现场实测后可用 --human q1=180,q2=95,w1=240 重新生成。\n")

    path = settings.root / out
    save(results, path)

    for r in results:
        status = "OK" if r.agent_ok else f"FAIL({r.error})"
        typer.echo(
            f"  {r.id:3s} 智能体 {r.agent_seconds:6.1f}s / {r.agent_entries} 入口   {status}"
        )
    typer.echo(f"\n{json.dumps(summary_dict(results), ensure_ascii=False)}")
    typer.echo(f"对照记录已写入：{path}")


# ---------- 记忆与口径变更提案（P5 剩余部分）----------
_register_memory(app)


def main() -> None:
    """`agentctl` 控制台入口，与 `python -m cli.main` 完全等价。"""
    app()


if __name__ == "__main__":
    main()
