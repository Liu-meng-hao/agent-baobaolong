"""演示剧本按包切换：wx 包要跑通「补报 → 审签 → 回查正式版 → 越权拦截」。

为什么固化成用例
----------------
`demo` 是现场唯一会「一口气跑完主线」的入口。它之前绑死默认包的
ops/approval/profit 三张报表，换到 wx 包第二步就 PermissionDenied 退出，
演示当场断在半路。这里锁住三件事：

1. 按包内能力切换剧本（不看包名）；
2. 全程退出码 0（不因某一步异常中断），且可重复执行；
3. 补报的数字真的进了统一周报（计划量 4,865 → 5,477），
   签发的正式版 v1 由主管署名、可回查。

断言直接查库而不是抓 stdout：日志与打印格式会变，落库结果才是验收对象。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

AS_OF = "2026-12-06T23:59:59+08:00"
WEEK_KEY = "2026-W49"


def _settings(monkeypatch, tmp_path):
    from core.config import get_settings

    settings = get_settings()
    monkeypatch.setattr(settings, "pack", "wx")
    monkeypatch.setattr(settings, "business_now", AS_OF)
    monkeypatch.setattr(settings, "db_path", str(tmp_path / "wx_demo.db"))
    return settings


def _published_metrics(storage) -> dict[str, float | None]:
    row = storage.latest_publication("wx", "weekly", WEEK_KEY)
    assert row is not None, "演示应当签发 2026-W49 正式版"
    payload = row["payload"]
    return {
        m["metric_id"]: m["value"]
        for sec in payload["sections"]
        for m in sec["metrics"]
    }


def test_demo_runs_daily_loop(monkeypatch, tmp_path):
    from core.storage import Storage
    from services.demo import run_demo

    settings = _settings(monkeypatch, tmp_path)
    assert run_demo(with_agent=False) == 0

    storage = Storage(settings)
    # 补报被审核：写入层留下 12-02 A 的 approved 记录
    row = storage.get_daily_report("2026-12-02", "A")
    assert row is not None and row["status"] == "approved"
    assert row["planned_qty"] == 612 and row["qualified_qty"] == 549

    # 补报进入统一周报：4,865 + 612 = 5,477
    metrics = _published_metrics(storage)
    assert metrics["planned_qty"] == 5477
    assert metrics["approved_reports"] == 9

    # 正式版由主管签发
    pub = storage.latest_publication("wx", "weekly", WEEK_KEY)
    assert pub["version"] == 1 and pub["publisher"] == "supervisor"

    # 越权也留了痕：拒绝发生在服务层，不是页面隐藏
    with storage.connect() as conn:
        denied = conn.execute(
            "SELECT COUNT(*) FROM audit_log WHERE event = 'permission.denied'"
        ).fetchone()[0]
    assert denied >= 1


def test_demo_is_rerunnable(monkeypatch, tmp_path):
    """重复执行不炸（现场彩排后要能再跑一遍）。

    第二次跑时数据已经变成 10/10，会发生一次新版本（v2）；
    第三次以后内容不变，不再涨版本。
    """
    from core.storage import Storage
    from services.demo import run_demo

    settings = _settings(monkeypatch, tmp_path)
    assert run_demo(with_agent=False) == 0
    assert run_demo(with_agent=False) == 0
    assert run_demo(with_agent=False) == 0

    storage = Storage(settings)
    latest = storage.latest_publication("wx", "weekly", WEEK_KEY)
    assert latest["version"] == 2
    assert latest["payload"]["title"].startswith("生产运营周报")
