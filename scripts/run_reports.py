"""三张报表的生成与核对脚本。

P2 的验收标准：三张报表的数字必须与 `_manifest.json` 的 expectations 一致。
这个脚本把「生成 + 比对」合成一步，避免靠肉眼对。
"""

import json
from pathlib import Path

from data.engine import DataEngine
from data.pack import PackSpec
from reports.approval_daily import build_approval_daily
from reports.base import ReportContext
from reports.ops_daily import build_ops_daily
from reports.profit_monthly import build_profit_monthly, latest_closed_period
from semantic.compiler import Compiler
from semantic.registry import MetricRegistry

PACK = Path("packs/default")
BIZ = "2026-09-16T08:30:00+08:00"


def fmt(v, unit="") -> str:
    if v is None:
        return "   —    "
    if abs(v) >= 1000:
        return f"{v:>12,.0f}{unit}"
    return f"{v:>12,.2f}{unit}"


def show(rep) -> None:
    print(f"\n【{rep.title}】")
    print(f"  业务时点 {rep.as_of}   数据截至 {rep.data_time}")
    for sec in rep.sections:
        print(f"  ── {sec.title}")
        if sec.note:
            print(f"     （{sec.note}）")
        for m in sec.metrics:
            flag = "" if m.status == "ok" else f"  [{m.status}]"
            print(f"     {m.name:26s} {fmt(m.value)}{flag}")
    if rep.warnings:
        print("  提示：")
        for w in rep.warnings:
            print(f"    - {w}")


def main() -> None:
    pack = PackSpec.load(PACK)
    registry = MetricRegistry.from_pack(pack)
    engine = DataEngine(pack)
    ctx = ReportContext(
        pack=pack,
        registry=registry,
        compiler=Compiler(registry, pack),
        engine=engine,
        as_of=BIZ,
        stat_date=BIZ[:10],
    )

    manifest = json.loads((PACK / "data" / "_manifest.json").read_text(encoding="utf-8"))
    exp = manifest["expectations"]

    # ============ 运营日报 ============
    ops = build_ops_daily(ctx, detail_limit=20)
    show(ops)

    print("\n  ── 与期望值比对（manifest）")
    checks = [
        ("planned_ship_orders", exp["ops"]["2026-09-16"]["planned_ship_orders"]),
        ("shipped_orders", exp["ops"]["2026-09-16"]["shipped_orders"]),
        ("finished_passed_on_day", exp["ops"]["2026-09-16"]["finished_passed_on_day"]),
        ("ready_to_ship_orders", exp["ops"]["ready_to_ship_orders"]),
        ("pending_verify_orders", exp["ops"]["verify_pending_orders"]),
    ]
    all_ok = True
    for mid, want in checks:
        got = ops.value(mid)
        ok = got is not None and abs(float(got) - float(want)) < 0.01
        all_ok &= ok
        print(f"     {mid:26s} got={got!s:>8s} want={want!s:>8s}  {'OK' if ok else 'MISMATCH'}")
    print(f"  运营日报：{'全部一致' if all_ok else '存在不一致'}")

    # ============ 审批监控日报 ============
    ap = build_approval_daily(ctx, detail_limit=15)
    show(ap)

    print("\n  ── 与期望值比对（manifest）")
    ap_checks = [
        ("approval_new_today", exp["approval"]["new_today"]),
        ("approval_closed_today", exp["approval"]["closed_today"]),
        ("approval_pending", exp["approval"]["pending"]),
        ("approval_overdue", exp["approval"]["overdue"]),
        ("approval_due_soon", exp["approval"]["due_soon"]),
        ("approval_due_unknown", exp["approval"]["due_unknown"]),
    ]
    ap_ok = True
    for mid, want in ap_checks:
        got = ap.value(mid)
        ok = got is not None and abs(float(got) - float(want)) < 0.01
        ap_ok &= ok
        print(f"     {mid:26s} got={got!s:>8s} want={want!s:>8s}  {'OK' if ok else 'MISMATCH'}")
    print(f"  审批日报：{'全部一致' if ap_ok else '存在不一致'}")

    # ============ 利润月报 ============
    print(f"\n最近已结账月：{latest_closed_period(ctx)}")
    profit = build_profit_monthly(ctx, period="2026-08")
    show(profit)

    print("\n  ── 与期望值比对（manifest）")
    p_ok = True
    for mid, key in [
        ("revenue", "revenue"),
        ("cost", "cost"),
        ("expense", "expense"),
        ("profit", "profit"),
    ]:
        got = profit.value(mid)
        want = exp["profit"]["2026-08"][key]
        ok = got is not None and abs(float(got) - float(want)) < 1.0
        p_ok &= ok
        print(f"     {mid:26s} got={got!s:>16s} want={want!s:>16s}  {'OK' if ok else 'MISMATCH'}")
    got_delta = profit.value("delta_profit")
    want_delta = exp["profit"]["delta_profit"]
    ok = got_delta is not None and abs(float(got_delta) - float(want_delta)) < 1.0
    p_ok &= ok
    print(
        f"     {'delta_profit':26s} got={got_delta!s:>16s} want={want_delta!s:>16s}"
        f"  {'OK' if ok else 'MISMATCH'}"
    )
    print(f"  利润月报：{'全部一致' if p_ok else '存在不一致'}")

    # ============ 未结账月应被拒绝 ============
    print("\n  ── 未结账月应被拒绝")
    try:
        build_profit_monthly(ctx, period="2026-09")
        print("     FAIL：未结账月未被拒绝")
    except ValueError as exc:
        print(f"     拒绝正确：{exc}")

    engine.close()


if __name__ == "__main__":
    main()