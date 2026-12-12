"""数据体检器 —— `agentctl profile` 的实现。

为什么值得单独做
----------------
比赛现场第一件事是「摸数据」。人工做要 30–40 分钟：看文件、数行、猜主键、
猜时间列、发现空值、发现重复、发现关联不上。而且**容易漏**——
漏掉一个「已出库但无工单」，后面报表就会静默丢单，答辩时被问住。

这里把这件事压到一条命令，并且结论是**可断言的**（写进 profile.json）。

体检五项
--------
1. **结构**：行数、列数、类型推断；
2. **主键**：声明的主键是否唯一、是否为空；
3. **时间列**：声明字段是否可解析、范围、是否有越界（晚于业务时点）；
4. **脏数据**：空值率、重复率、越界行数；
5. **关联**：每个 join 的命中率与孤立行数。

最后给一个健康度评分与整改建议。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from data.engine import DataEngine
from data.pack import PackSpec

BIZ_NOW_FALLBACK = "2026-09-16 08:30:00+08"


@dataclass
class ColumnProfile:
    name: str
    dtype: str
    non_null: int
    null_rate: float
    distinct: int
    samples: list[str] = field(default_factory=list)


@dataclass
class EntityProfile:
    ref: str
    view: str
    file: str
    rows: int
    columns: list[ColumnProfile] = field(default_factory=list)
    key: str | None = None
    key_unique: bool | None = None
    key_duplicates: int = 0
    key_null: int = 0
    time_field: str | None = None
    time_kind: str = "actual"
    time_parseable: bool | None = None
    time_min: str | None = None
    time_max: str | None = None
    time_beyond_biz: int = 0
    findings: list[str] = field(default_factory=list)


@dataclass
class JoinProfile:
    left: str
    right: str
    on: list[str]
    left_rows: int = 0
    matched: int = 0
    unmatched: int = 0
    match_rate: float = 0.0
    optional: bool = False
    expect_ok: bool | None = None
    findings: list[str] = field(default_factory=list)


@dataclass
class ProfileReport:
    pack: str
    business_now: str
    data_version: str
    data_time: str | None
    entities: list[EntityProfile] = field(default_factory=list)
    joins: list[JoinProfile] = field(default_factory=list)
    health: dict[str, Any] = field(default_factory=dict)
    advice: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "pack": self.pack,
            "business_now": self.business_now,
            "data_version": self.data_version,
            "data_time": self.data_time,
            "entities": [
                {
                    "ref": e.ref,
                    "file": e.file,
                    "rows": e.rows,
                    "columns": [
                        {
                            "name": c.name,
                            "dtype": c.dtype,
                            "null_rate": round(c.null_rate, 4),
                            "distinct": c.distinct,
                            "samples": c.samples,
                        }
                        for c in e.columns
                    ],
                    "key": e.key,
                    "key_unique": e.key_unique,
                    "key_duplicates": e.key_duplicates,
                    "key_null": e.key_null,
                    "time_field": e.time_field,
                    "time_kind": e.time_kind,
                    "time_parseable": e.time_parseable,
                    "time_min": e.time_min,
                    "time_max": e.time_max,
                    "time_beyond_biz": e.time_beyond_biz,
                    "findings": e.findings,
                }
                for e in self.entities
            ],
            "joins": [
                {
                    "left": j.left,
                    "right": j.right,
                    "on": j.on,
                    "left_rows": j.left_rows,
                    "matched": j.matched,
                    "unmatched": j.unmatched,
                    "match_rate": round(j.match_rate, 4),
                    "optional": j.optional,
                    "expect_ok": j.expect_ok,
                    "findings": j.findings,
                }
                for j in self.joins
            ],
            "health": self.health,
            "advice": self.advice,
        }


class Profiler:
    def __init__(self, pack: PackSpec, engine: DataEngine, business_now: str | None = None) -> None:
        self.pack = pack
        self.engine = engine
        self.business_now = business_now or pack.business_now or BIZ_NOW_FALLBACK

    # ============ 主入口 ============

    def run(self, sample_rows: int = 3) -> ProfileReport:
        report = ProfileReport(
            pack=self.pack.name,
            business_now=self.business_now,
            data_version=self.engine.data_version(),
            data_time=self.engine.data_time(),
        )

        for src in self.pack.sources:
            for ent in src.entities:
                view = f"{src.id}_{ent.name}"
                if view not in self.engine.views:
                    report.entities.append(
                        EntityProfile(
                            ref=f"{src.id}.{ent.name}",
                            view=view,
                            file="(缺失)",
                            rows=0,
                            findings=["文件缺失，无法接入"],
                        )
                    )
                    continue
                report.entities.append(
                    self._profile_entity(
                        f"{src.id}.{ent.name}",
                        view,
                        ent.key,
                        ent.time_field,
                        sample_rows,
                        time_kind=ent.time_kind,
                    )
                )

        for j in self.pack.joins:
            report.joins.append(self._profile_join(j))

        report.health = self._health(report)
        report.advice = self._advice(report)
        return report

    # ============ 实体 ============

    def _profile_entity(
        self,
        ref: str,
        view: str,
        key: str | None,
        time_field: str | None,
        sample_rows: int,
        time_kind: str = "actual",
    ) -> EntityProfile:
        file = self.engine.file_of(view)
        ep = EntityProfile(
            ref=ref,
            view=view,
            file=file.name if file else "(未知)",
            rows=self.engine.count(view),
            key=key,
            time_field=time_field,
            time_kind=time_kind,
        )

        for name, dtype in self.engine.columns(view):
            non_null = self.engine.scalar(
                f'SELECT COUNT(*) FROM {view} WHERE "{name}" IS NOT NULL'
            ) or 0
            distinct = self.engine.scalar(
                f'SELECT COUNT(DISTINCT "{name}") FROM {view} WHERE "{name}" IS NOT NULL'
            ) or 0
            samples = [
                str(r[0])
                for r in self.engine.query(
                    f'SELECT DISTINCT "{name}" FROM {view} WHERE "{name}" IS NOT NULL LIMIT {sample_rows}'
                )[1]
            ]
            null_rate = 1.0 - (non_null / ep.rows) if ep.rows else 0.0
            ep.columns.append(
                ColumnProfile(
                    name=name,
                    dtype=str(dtype),
                    non_null=non_null,
                    null_rate=null_rate,
                    distinct=distinct,
                    samples=samples,
                )
            )

        # ---- 主键 ----
        if key:
            cols = {c.name for c in ep.columns}
            if key not in cols:
                ep.key_unique = False
                ep.findings.append(f"声明主键 `{key}` 不在列中")
            else:
                ep.key_null = self.engine.scalar(
                    f'SELECT COUNT(*) FROM {view} WHERE "{key}" IS NULL'
                ) or 0
                ep.key_duplicates = (
                    self.engine.scalar(
                        f"""SELECT COALESCE(SUM(n - 1), 0) FROM (
                              SELECT COUNT(*) AS n FROM {view}
                              WHERE "{key}" IS NOT NULL GROUP BY "{key}" HAVING COUNT(*) > 1
                            )"""
                    )
                    or 0
                )
                ep.key_unique = ep.key_duplicates == 0 and ep.key_null == 0
                if ep.key_duplicates:
                    ep.findings.append(f"主键重复 {ep.key_duplicates} 行（需去重并说明依据）")
                if ep.key_null:
                    ep.findings.append(f"主键为空 {ep.key_null} 行")

        # ---- 时间列 ----
        if time_field:
            cols = {c.name for c in ep.columns}
            if time_field not in cols:
                ep.time_parseable = False
                ep.findings.append(f"声明时间字段 `{time_field}` 不在列中")
            else:
                try:
                    rng = self.engine.query(
                        f"""SELECT MIN(CAST("{time_field}" AS TIMESTAMPTZ)),
                                   MAX(CAST("{time_field}" AS TIMESTAMPTZ))
                            FROM {view} WHERE "{time_field}" IS NOT NULL"""
                    )[1][0]
                    ep.time_parseable = True
                    ep.time_min = str(rng[0]) if rng[0] else None
                    ep.time_max = str(rng[1]) if rng[1] else None
                except Exception as exc:  # noqa: BLE001 - 类型不可转即报告，不中断体检
                    ep.time_parseable = False
                    ep.findings.append(f"时间字段 `{time_field}` 无法解析为时间：{exc}")

                if ep.time_parseable:
                    try:
                        ep.time_beyond_biz = (
                            self.engine.scalar(
                                f"""SELECT COUNT(*) FROM {view}
                                    WHERE "{time_field}" IS NOT NULL
                                      AND CAST("{time_field}" AS TIMESTAMPTZ)
                                          > CAST(? AS TIMESTAMPTZ)""",
                                [self.business_now],
                            )
                            or 0
                        )
                    except Exception:  # noqa: BLE001
                        ep.time_beyond_biz = 0

                    # 时间语义决定「越界」是不是问题：
                    #   actual  = 已发生的事件，晚于业务时点即为异常
                    #   planned = 计划时间，晚于业务时点天经地义
                    if ep.time_beyond_biz and time_kind == "actual":
                        ep.findings.append(
                            f"{ep.time_beyond_biz} 行晚于业务时点（不计入当期，但需提示存在）"
                        )
                    elif ep.time_beyond_biz and time_kind == "planned":
                        ep.findings.append(
                            f"{ep.time_beyond_biz} 行为未来计划时间（planned，正常，不计入异常）"
                        )

            if ep.time_min is None and ep.time_parseable:
                ep.findings.append("时间字段全为空")

        else:
            ep.findings.append("未声明时间字段，无法按统计日归集")

        # ---- 空值提醒 ----
        heavy_null = [c for c in ep.columns if c.null_rate > 0.5 and c.name != key]
        for c in heavy_null:
            ep.findings.append(f"列 `{c.name}` 空值率 {c.null_rate:.0%}（不得补值，应标待核实）")

        return ep

    # ============ 关联 ============

    def _profile_join(self, j) -> JoinProfile:
        left_view = j.left.replace(".", "_")
        right_view = j.right.replace(".", "_")
        jp = JoinProfile(left=j.left, right=j.right, on=list(j.on), optional=bool(j.optional))

        if left_view not in self.engine.views or right_view not in self.engine.views:
            jp.findings.append("关联两端存在未接入的实体")
            return jp

        on_clause = " AND ".join(f"l.{c} = r.{c}" for c in j.on)
        jp.left_rows = self.engine.count(left_view)
        try:
            matched = (
                self.engine.scalar(
                    f"""SELECT COUNT(*) FROM {left_view} l
                        WHERE EXISTS (SELECT 1 FROM {right_view} r WHERE {on_clause})"""
                )
                or 0
            )
        except Exception as exc:  # noqa: BLE001
            jp.findings.append(f"关联查询失败：{exc}")
            return jp

        jp.matched = matched
        jp.unmatched = jp.left_rows - matched
        jp.match_rate = matched / jp.left_rows if jp.left_rows else 0.0

        # 用领域包声明的预期判定，而不是固定阈值：
        # 订单→出库 70% 是正常的（不是所有订单都已发货），
        # 但订单→工单 55% 就说明关联键或数据出了问题。
        expect = getattr(j, "expect", None)
        min_cov = expect.min_coverage if expect else 0.85
        max_cov = expect.max_coverage if expect else 1.0

        if jp.unmatched:
            severity = "关联不明" if not j.optional else "可空关联"
            jp.findings.append(
                f"{jp.unmatched} 行未匹配（{severity}，需说明影响，不得静默丢弃）"
            )

        if jp.match_rate < min_cov:
            jp.findings.append(
                f"命中率 {jp.match_rate:.0%} 低于预期下限 {min_cov:.0%}"
                + (f"（{expect.note}）" if expect and expect.note else "")
            )
            jp.expect_ok = False
        elif jp.match_rate > max_cov:
            jp.findings.append(f"命中率 {jp.match_rate:.0%} 高于预期上限 {max_cov:.0%}")
            jp.expect_ok = False
        else:
            jp.expect_ok = True

        return jp

    # ============ 评分与建议 ============

    def _health(self, r: ProfileReport) -> dict[str, Any]:
        checks: list[dict[str, Any]] = []

        missing = [e.ref for e in r.entities if e.rows == 0]
        checks.append(
            {"name": "所有实体可接入", "ok": not missing, "detail": f"缺失：{missing}" if missing else "全部可用"}
        )

        no_key = [e.ref for e in r.entities if not e.key]
        checks.append({"name": "主键已声明", "ok": not no_key, "detail": f"未声明：{no_key}" if no_key else "全部声明"})

        bad_time = [e.ref for e in r.entities if e.time_field and not e.time_parseable]
        checks.append(
            {"name": "时间列可解析", "ok": not bad_time, "detail": f"异常：{bad_time}" if bad_time else "全部可解析"}
        )

        # 字典表（如 OA 流程路由）没有统计日语义，「未声明时间字段」对它不成立。
        # 之前一律按事实表判定，会把正常配置表报成待处理，逼调用方在展示层打补丁；
        # 实体性质在领域包里已声明，就在体检器里按 kind 豁免，只留一处判定。
        dict_refs = {
            f"{s.id}.{e.name}"
            for s in self.pack.sources
            for e in s.entities
            if e.kind == "dictionary"
        }
        no_time = [
            e.ref for e in r.entities if not e.time_field and e.ref not in dict_refs
        ]
        checks.append(
            {
                "name": "时间列已声明",
                "ok": not no_time,
                "detail": (
                    f"未声明：{no_time}"
                    if no_time
                    else ("全部声明（字典表已豁免）" if dict_refs else "全部声明")
                ),
            }
        )

        low_join = [
            f"{j.left}→{j.right}"
            for j in r.joins
            if j.left_rows and j.expect_ok is False
        ]
        checks.append(
            {
                "name": "关联命中率符合预期",
                "ok": not low_join,
                "detail": f"偏离预期：{low_join}" if low_join else "全部符合领域包声明的预期",
            }
        )

        passed = sum(1 for c in checks if c["ok"])
        return {
            "score": round(passed / len(checks), 2) if checks else 0.0,
            "passed": passed,
            "total": len(checks),
            "checks": checks,
        }

    def _advice(self, r: ProfileReport) -> list[str]:
        tips: list[str] = []
        for e in r.entities:
            if e.key_duplicates:
                tips.append(f"{e.ref}: 主键有重复，报表前必须先定去重规则，并在页面上说明")
            # 只有「已发生」的时间越界才是问题；planned 时间本就可以在未来
            if e.time_field and e.time_beyond_biz and e.time_kind == "actual":
                tips.append(
                    f"{e.ref}: 有 {e.time_beyond_biz} 行晚于业务时点，统计时排除但需提示"
                )
            heavy = [c for c in e.columns if c.null_rate > 0.5 and c.name != e.key]
            if heavy:
                names = "、".join(c.name for c in heavy)
                tips.append(f"{e.ref}: 列 {names} 空值率高，必须标「待核实」，禁止补值")
        for j in r.joins:
            if j.expect_ok is False:
                tips.append(
                    f"{j.left}→{j.right}: 命中率 {j.match_rate:.0%} 偏离预期，"
                    f"先确认关联键是否选对，再谈报表"
                )
            elif j.unmatched and not j.optional:
                tips.append(
                    f"{j.left}→{j.right}: {j.unmatched} 行未匹配，"
                    f"若属预期内请更新 sources.yaml 的 expect.min_coverage，"
                    f"否则输出时单列并说明影响"
                )
        if not tips:
            tips.append("未发现结构性问题；下一步核对口径文档与指标定义是否一致")
        return tips


def profile_pack(pack: PackSpec, business_now: str | None = None, sample_rows: int = 3) -> ProfileReport:
    engine = DataEngine(pack)
    try:
        return Profiler(pack, engine, business_now).run(sample_rows=sample_rows)
    finally:
        engine.close()


def write_report(report: ProfileReport, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(report.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8"
    )