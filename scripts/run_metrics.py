"""指标编译与执行的冒烟脚本。

P2 的第一道关卡：先让「指标 → SQL → 数值」这条链路单点跑通，
再去组装报表。否则报表一错，不知道是编译错还是拼装错。
"""

from pathlib import Path

from data.engine import DataEngine
from data.pack import PackSpec
from semantic.compiler import Compiler
from semantic.query import QuerySpec, TimeWindow
from semantic.registry import MetricRegistry

PACK = Path("packs/default")
BIZ = "2026-09-16T08:30:00+08:00"


def main() -> None:
    pack = PackSpec.load(PACK)
    registry = MetricRegistry.from_pack(pack)
    compiler = Compiler(registry, pack)
    engine = DataEngine(pack)

    print("指标清单：")
    for m in registry.all():
        print(f"  {m.id:26s} {m.entity:16s} window={m.window:5s} unit={m.unit}")

    ops_metrics = [
        "planned_ship_qty",
        "planned_ship_orders",
        "shipped_qty",
        "shipped_orders",
        "finished_passed_on_day",
        "ready_to_ship_orders",
        "pending_verify_orders",
    ]
    for day in ("2026-09-16", "2026-09-15"):
        # as_of 永远业务时点；date 才是「要看哪天」
        spec = QuerySpec(
            metrics=ops_metrics,
            window=TimeWindow(kind="day", as_of=BIZ, date=day),
        )
        values, table, ev = compiler.run(spec, engine)
        print(f"\n=== 统计日 {day}（窗口上界见下）===")
        for v in values:
            print(f"  {v.metric_id:26s} {v.value:>10}  {v.status}")
        print(f"  data_version={ev.data_version}")

    # 期望值对照（来自 _manifest.json）
    m = __import__("json").loads((Path("packs/default/data/_manifest.json")).read_text(encoding="utf-8"))
    print("\n=== 期望值对照（manifest）===")
    for day in ("2026-09-16", "2026-09-15"):
        exp = m["expectations"]["ops"][day]
        print(
            f"  {day}: planned_ship_orders={exp['planned_ship_orders']}"
            f"  shipped_orders={exp['shipped_orders']}"
            f"  finished_passed_on_day={exp['finished_passed_on_day']}"
        )
    print(
        f"  累计: ready_to_ship={m['expectations']['ops']['ready_to_ship_orders']}"
        f"  pending_verify={m['expectations']['ops']['verify_pending_orders']}"
        f"  finished_passed_cumulative={m['expectations']['ops']['2026-09-16']['finished_passed_cumulative']}"
    )

    engine.close()


if __name__ == "__main__":
    main()