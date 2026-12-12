"""报表层：运营日报、审批监控日报、利润月报。

报表不做计算——计算全在语义层。
这一层只做四件事：
1. 选指标、选维度、选窗口；
2. 把结果整理成稳定的展示结构；
3. 附加口径原文与数据时间（题面硬要求）；
4. 冻结快照（已投递的日报保留发送时的样子）。
"""

from reports.approval_daily import build_approval_daily
from reports.base import ReportContext, ReportResult
from reports.ops_daily import build_ops_daily
from reports.profit_monthly import build_profit_monthly

__all__ = [
    "ReportResult",
    "ReportContext",
    "build_ops_daily",
    "build_approval_daily",
    "build_profit_monthly",
]