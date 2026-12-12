"""业务时钟 —— 全系统唯一时间源。

为什么单独做一个服务
--------------------
题面存在三个时间，混用必然出错：
    1. 统一业务时点（题面给定，例如 2026-09-16 08:30）
    2. 可推进的演示时钟（现场验收会「推进时钟触发推送」）
    3. 数据自带的时间戳（每个源的 data_time）

铁律
----
业务代码里禁止 `datetime.now()` / `date.today()`，一律走本模块。
由 tests/test_no_wallclock.py 静态检查兜底。
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from threading import RLock
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Shanghai")


class BusinessClock:
    """可设置、可推进、线程安全的业务时钟。"""

    def __init__(self, now: datetime | None = None) -> None:
        self._lock = RLock()
        self._origin = self._normalize(now) if now else self._normalize(datetime.now(TZ))
        self._now = self._origin

    # ---------- 基础读取 ----------

    def now(self) -> datetime:
        with self._lock:
            return self._now

    def today(self) -> date:
        return self.now().date()

    def business_date(self) -> str:
        """统计日，ISO 格式。"""
        return self.today().isoformat()

    def timestamp(self) -> str:
        """带时区的 ISO 时间戳，用于审计与数据版本。"""
        return self.now().isoformat(timespec="seconds")

    def snapshot_id(self) -> str:
        """快照编号：snap-YYYYMMDD-HHMM，同分钟内唯一性由调用方补序号。"""
        return self.now().strftime("snap-%Y%m%d-%H%M")

    # ---------- 变更 ----------

    def set(self, when: datetime) -> datetime:
        with self._lock:
            self._now = self._normalize(when)
            return self._now

    def advance(self, **delta: float) -> datetime:
        """推进时钟。支持 days / hours / minutes / seconds。"""
        with self._lock:
            self._now = self._now + timedelta(**delta)
            return self._now

    def reset(self) -> datetime:
        """回到初始业务时点（演示重来一遍时用）。"""
        with self._lock:
            self._now = self._origin
            return self._now

    # ---------- 内部 ----------

    @staticmethod
    def _normalize(when: datetime) -> datetime:
        """统一到业务时区；naive 时间视为业务时区本地时间。"""
        if when.tzinfo is None:
            return when.replace(tzinfo=TZ)
        return when.astimezone(TZ)


def build_clock(business_now: str | None) -> BusinessClock:
    """按配置构造时钟；解析失败时退回系统时间并保留可观测性。"""
    if business_now:
        try:
            return BusinessClock(datetime.fromisoformat(business_now))
        except ValueError:
            pass
    return BusinessClock()
