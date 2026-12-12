"""业务时钟的单元测试。

时钟是「推进演示时钟触发推送」这一验收动作的地基，必须自己可靠。
"""

from __future__ import annotations

from datetime import datetime, timedelta

from core.clock import TZ, BusinessClock, build_clock


def test_build_from_iso() -> None:
    clock = build_clock("2026-09-16T08:30:00+08:00")
    assert clock.business_date() == "2026-09-16"
    assert clock.now().hour == 8
    assert clock.now().minute == 30


def test_advance_changes_date() -> None:
    clock = build_clock("2026-09-16T08:30:00+08:00")
    clock.advance(hours=8)
    assert clock.now() == datetime(2026, 9, 16, 16, 30, tzinfo=TZ)


def test_advance_crosses_midnight() -> None:
    clock = build_clock("2026-09-16T20:00:00+08:00")
    clock.advance(hours=6)
    assert clock.business_date() == "2026-09-17"


def test_reset_returns_to_origin() -> None:
    clock = build_clock("2026-09-16T08:30:00+08:00")
    origin = clock.now()
    clock.advance(days=3)
    assert clock.reset() == origin


def test_naive_datetime_is_treated_as_business_tz() -> None:
    clock = BusinessClock(datetime(2026, 9, 16, 8, 30))
    assert clock.now().tzinfo is not None
    assert clock.business_date() == "2026-09-16"


def test_snapshot_id_format() -> None:
    clock = build_clock("2026-09-16T08:30:00+08:00")
    assert clock.snapshot_id() == "snap-20260916-0830"


def test_monotonic_advance() -> None:
    clock = build_clock("2026-09-16T08:30:00+08:00")
    prev = clock.now()
    for _ in range(3):
        now = clock.advance(minutes=1)
        assert now == prev + timedelta(minutes=1)
        prev = now
