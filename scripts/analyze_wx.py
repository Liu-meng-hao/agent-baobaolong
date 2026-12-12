"""分析万新电气数据包的真实结构与脏数据，为底座改造提供依据。

输出：
1. 每张表的行数、列、唯一性、取值范围
2. 数据质量问题（日期格式、重复行、缺报、状态映射、越界）
3. 关键统计口径的可算性验证
4. 与现有底座领域包契约的差距
"""

from __future__ import annotations

import json
from collections import Counter
from datetime import date, datetime
from pathlib import Path

import openpyxl

BASE = Path(
    "D1_智能体开发_万新电气/选手素材/生产运营数据包（竞赛仿真版）"
)


def norm_date(v) -> str | None:
    """把 Excel 日期单元格 / YYYY-MM-DD / YYYY/MM/DD 文本统一成 YYYY-MM-DD。"""
    if v is None:
        return None
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%d")
    if isinstance(v, date):
        return v.strftime("%Y-%m-%d")
    s = str(v).strip()
    if not s:
        return None
    s = s.replace("/", "-")
    for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(s, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


def norm_line(v) -> str | None:
    if v is None:
        return None
    s = str(v).strip()
    if s in ("A", "B"):
        return s
    if s in ("A线", "B线"):
        return s[0]
    return None


def norm_status(v) -> str | None:
    if v is None:
        return None
    s = str(v).strip()
    return {"已审核": "approved", "待审核": "submitted"}.get(s, s)


def load(path: Path, sheet: str) -> list[dict]:
    wb = openpyxl.load_workbook(path, data_only=True)
    ws = wb[sheet]
    rows = list(ws.iter_rows(values_only=True))
    header = [str(h).strip() if h else "" for h in rows[0]]
    return [dict(zip(header, r, strict=False)) for r in rows[1:]]


def main() -> None:
    print("=" * 74)
    print("一、表结构与规模")
    print("=" * 74)

    daily_raw = load(BASE / "01_产线日报与日历/产线日报与应报日历.xlsx", "产线日报")
    cal_raw = load(BASE / "01_产线日报与日历/产线日报与应报日历.xlsx", "应报日历")
    erp_raw = load(BASE / "05_ERP工单与交期/ERP工单计划.xlsx", "工单计划")
    oa_raw = load(BASE / "06_OA审核与发布/OA流程配置.xlsx", "流程路由")

    for name, rows in [
        ("产线日报", daily_raw),
        ("应报日历", cal_raw),
        ("ERP工单计划", erp_raw),
        ("OA流程路由", oa_raw),
    ]:
        print(f"  {name:12s} {len(rows):5d} 行  字段: {list(rows[0].keys())}")

    # ---------- 清洗 ----------
    print()
    print("=" * 74)
    print("二、MES 日报清洗")
    print("=" * 74)

    date_kinds = Counter()
    line_kinds = Counter()
    status_kinds = Counter()

    cleaned: list[dict] = []
    for r in daily_raw:
        date_kinds[type(r.get("date")).__name__] += 1
        raw_status = r.get("status")
        status_kinds[str(raw_status)] += 1
        raw_line = r.get("line_id")
        line_kinds[str(raw_line)] += 1

        cleaned.append(
            {
                "report_id": str(r.get("report_id")).strip() if r.get("report_id") else "",
                "date": norm_date(r.get("date")),
                "line_id": norm_line(raw_line),
                "planned_qty": r.get("planned_qty"),
                "completed_qty": r.get("completed_qty"),
                "inspected_qty": r.get("inspected_qty"),
                "qualified_qty": r.get("qualified_qty"),
                "note": r.get("note"),
                "status": norm_status(raw_status),
            }
        )

    print(f"  date 单元格类型分布: {dict(date_kinds)}")
    print(f"  line_id 原始取值   : {dict(line_kinds)}")
    print(f"  status 原始取值    : {dict(status_kinds)}")

    # 完全重复行
    full_dup = Counter(
        tuple(str(r[k]) for k in ("date", "line_id", "planned_qty", "completed_qty",
                                   "inspected_qty", "qualified_qty", "note", "status"))
        for r in cleaned
    )
    dup_cnt = sum(v - 1 for v in full_dup.values() if v > 1)
    print(f"  完全重复行         : {dup_cnt} 行")

    # 按（日期, 产线）唯一性
    key_cnt = Counter((r["date"], r["line_id"]) for r in cleaned)
    multi = {k: v for k, v in key_cnt.items() if v > 1}
    print(f"  (日期,产线) 重复组数: {len(multi)}")
    for k, v in list(multi.items())[:6]:
        print(f"      {k} -> {v} 条")

    # 日期格式错误
    bad_date = [r for r in cleaned if r["date"] is None]
    print(f"  日期解析失败       : {len(bad_date)} 行")

    # 数值一致性
    bad_qty = [
        r for r in cleaned
        if isinstance(r["inspected_qty"], (int, float))
        and isinstance(r["completed_qty"], (int, float))
        and r["inspected_qty"] > r["completed_qty"]
    ]
    bad_q2 = [
        r for r in cleaned
        if isinstance(r["qualified_qty"], (int, float))
        and isinstance(r["inspected_qty"], (int, float))
        and r["qualified_qty"] > r["inspected_qty"]
    ]
    print(f"  检验量>完工量      : {len(bad_qty)} 行")
    print(f"  合格量>检验量      : {len(bad_q2)} 行")

    # 日期范围
    dates = [r["date"] for r in cleaned if r["date"]]
    print(f"  日期范围           : {min(dates)} ~ {max(dates)}")

    # ---------- 应报日历 ----------
    print()
    print("=" * 74)
    print("三、应报日历与缺报")
    print("=" * 74)
    cal = [{"date": norm_date(r.get("date")), "line_id": norm_line(r.get("line_id")),
            "required": bool(r.get("required"))} for r in cal_raw]
    req_true = sum(1 for c in cal if c["required"])
    req_false = len(cal) - req_true
    print(f"  日历记录           : {len(cal)} 条（应报 {req_true} / 免报 {req_false}）")

    # 去重后日报
    by_key: dict[tuple, dict] = {}
    for r in cleaned:
        key = (r["date"], r["line_id"])
        if key not in by_key:
            by_key[key] = r
    print(f"  去重后日报         : {len(by_key)} 条")

    missing, draft_only, not_approved = [], [], []
    for c in cal:
        if not c["required"]:
            continue
        rec = by_key.get((c["date"], c["line_id"]))
        if rec is None:
            missing.append(c)
        elif rec["status"] == "draft":
            draft_only.append(c)
        elif rec["status"] != "approved":
            not_approved.append(c)

    print(f"  应报无记录（缺报） : {len(missing)} 条")
    for m in missing[:8]:
        print(f"      {m['date']} {m['line_id']}")
    print(f"  仅草稿             : {len(draft_only)} 条")
    print(f"  未通过审核         : {len(not_approved)} 条")
    for m in not_approved[:8]:
        rec = by_key[(m["date"], m["line_id"])]
        print(f"      {m['date']} {m['line_id']} status={rec['status']}")

    # 免报日却有日报
    extra = []
    for c in cal:
        if c["required"]:
            continue
        if (c["date"], c["line_id"]) in by_key:
            extra.append(c)
    print(f"  免报日却有日报     : {len(extra)} 条")

    # 状态分布（去重后）
    print(f"  去重后状态分布     : {dict(Counter(r['status'] for r in by_key.values()))}")

    # ---------- ERP ----------
    print()
    print("=" * 74)
    print("四、ERP 工单")
    print("=" * 74)
    erp = [{"order_id": str(r["order_id"]), "line_id": norm_line(r["line_id"]),
            "due_date": norm_date(r["due_date"]), "order_qty": r["order_qty"],
            "status": str(r["status"]).strip()} for r in erp_raw]
    print(f"  工单总数           : {len(erp)}")
    print(f"  状态分布           : {dict(Counter(e['status'] for e in erp))}")
    print(f"  产线分布           : {dict(Counter(e['line_id'] for e in erp))}")
    edates = [e["due_date"] for e in erp if e["due_date"]]
    print(f"  交期范围           : {min(edates)} ~ {max(edates)}")

    # ---------- 周报口径验证 ----------
    print()
    print("=" * 74)
    print("五、统一周报（2026-11-30 ~ 12-06，两线合计）可算性验证")
    print("=" * 74)

    def in_range(d: str, lo: str, hi: str) -> bool:
        return bool(d) and lo <= d <= hi

    lo, hi = "2026-11-30", "2026-12-06"
    approved = [r for r in by_key.values() if r["status"] == "approved" and in_range(r["date"], lo, hi)]
    req = [c for c in cal if c["required"] and in_range(c["date"], lo, hi)]

    print(f"  期内已通过日报     : {len(approved)} 条")
    print(f"  期内应报项         : {len(req)} 条")
    for k in ("planned_qty", "completed_qty", "inspected_qty", "qualified_qty"):
        total = sum(r[k] or 0 for r in approved)
        print(f"    {k:15s} 合计 {total:8d}")
    tp = sum(r["planned_qty"] or 0 for r in approved)
    tc = sum(r["completed_qty"] or 0 for r in approved)
    ti = sum(r["inspected_qty"] or 0 for r in approved)
    tq = sum(r["qualified_qty"] or 0 for r in approved)
    print(f"    计划完成率       {(tc/tp*100) if tp else float('nan'):.2f}%")
    print(f"    检验合格率       {(tq/ti*100) if ti else float('nan'):.2f}%")

    erp_in = [e for e in erp if e["status"] == "active" and in_range(e["due_date"], lo, hi)]
    print(f"  期内有效到期工单   : {len(erp_in)} 张, 工单量 {sum(e['order_qty'] or 0 for e in erp_in)}")

    # 覆盖率
    ok_keys = {(c["date"], c["line_id"]) for c in req} & {(r["date"], r["line_id"]) for r in approved}
    print(f"  覆盖: 已通过 {len(ok_keys)} / 应报 {len(req)}；未报 {len(req)-len(ok_keys)}")

    # ---------- 11 月月报 ----------
    print()
    print("=" * 74)
    print("六、11 月月报（2026-11-01 ~ 11-30，两线合计）")
    print("=" * 74)
    nov = [r for r in by_key.values()
           if r["status"] == "approved" and in_range(r["date"], "2026-11-01", "2026-11-30")]
    req_nov = [c for c in cal if c["required"] and in_range(c["date"], "2026-11-01", "2026-11-30")]
    print(f"  已通过日报 {len(nov)} 条 / 应报 {len(req_nov)} 条")
    for k in ("planned_qty", "completed_qty", "inspected_qty", "qualified_qty"):
        print(f"    {k:15s} 合计 {sum(r[k] or 0 for r in nov):8d}")
    erp_nov = [e for e in erp if e["status"] == "active" and in_range(e["due_date"], "2026-11-01", "2026-11-30")]
    print(f"  期内有效到期工单 {len(erp_nov)} 张, 工单量 {sum(e['order_qty'] or 0 for e in erp_nov)}")

    # 导出清洗结果供后续使用
    out = Path("var/wx_analysis.json")
    out.parent.mkdir(exist_ok=True)
    out.write_text(
        json.dumps(
            {
                "daily_rows": len(daily_raw),
                "daily_dedup": len(by_key),
                "calendar_rows": len(cal),
                "erp_rows": len(erp),
                "oa_rows": len(oa_raw),
                "missing": [dict(m) for m in missing],
                "not_approved": [dict(m) for m in not_approved],
                "extra_reports": [dict(m) for m in extra],
            },
            ensure_ascii=False,
            indent=2,
            default=str,
        ),
        encoding="utf-8",
    )
    print(f"\n分析结果已写入 {out}")


if __name__ == "__main__":
    main()