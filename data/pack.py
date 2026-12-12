"""领域包加载与校验。

设计原则
--------
比赛当天只改 `packs/<包>/`，底座代码不动。因此这里做两件事：
1. 把 YAML 解析成强类型对象，让下游不碰裸 dict；
2. **主动校验**引用完整性（实体是否存在、join 指向是否成立），
   把「拼错一个字段名」的代价从比赛中段提前到加载时。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


def _join_on(raw: dict[str, Any]) -> list[str]:
    """取 join 的关联字段。

    YAML 1.1 把裸键 `on` 解析成布尔 True（`on` 是 `true` 的同义词），
    所以 `on: [order_no]` 会变成 `{True: ['order_no']}`。
    这里同时兼容 `on` / `True` / `keys` 三种写法，并在 sources.yaml 里
    用 `keys` 作为推荐写法避免踩坑。
    """
    for key in ("on", True, "keys"):
        if key in raw:
            value = raw[key]
            return [str(v) for v in value] if isinstance(value, list) else [str(value)]
    return []


@dataclass
class EntitySpec:
    name: str
    key: str | None = None
    time_field: str | None = None
    # 时间语义：actual=已发生的事件（不得晚于业务时点）；planned=计划时间（可为未来）
    time_kind: str = "actual"
    # 该实体对外的主要统计日字段（可比 time_field 更合适）
    time_role: str | None = None
    # 字段级时间语义。
    # 同一张表里常同时存在「已发生」与「计划」两种时间：
    #   订单同时有 order_date（已发生）与 planned_ship_date（计划承诺日）；
    #   把 planned_ship_date 当 actual 会导致它被业务时点挡掉，
    #   当天的计划发货量恒为 0 —— 这个坑必须能表达出来。
    time_fields: dict[str, str] = field(default_factory=dict)
    # 视图前置清洗规则（见 data/clean.py）。为空表示原样直读。
    # 关联到多 sheet 的 xlsx 时，sheet 名也在这里声明——
    # sources.yaml 只认文件名，不认 sheet，否则一张簿只能接入一张表。
    clean: dict[str, Any] = field(default_factory=dict)
    # 业务主键（去重时作分区键用；留空表示不做业务去重）
    unique_key: list[str] = field(default_factory=list)
    # 实体性质：fact（业务事实，可按时间归集）| dictionary（字典/配置表，无时间语义）
    # 字典表本就不该有统计日，体检器「未声明时间字段」对它不适用。
    kind: str = "fact"

    def kind_of(self, field_name: str) -> str:
        """取某个时间字段的语义。"""
        if field_name in self.time_fields:
            return self.time_fields[field_name]
        if field_name == self.time_field:
            return self.time_kind
        # 未声明时按命名推断，避免「计划字段被当已发生」这类静默错误
        lowered = field_name.lower()
        if lowered.startswith(("planned", "due", "expected", "target")):
            return "planned"
        return "actual"


@dataclass
class JoinExpectation:
    """关联的预期命中率。

    体检器无法自己判断「这个命中率算不算低」——
    订单→出库 70% 是正常的（不是所有订单都已发货），
    订单→工单 93% 里有 12% 本就该没有工单，也不算异常。
    所以预期必须由领域包声明，否则体检器只会制造噪音。
    """

    min_coverage: float = 0.85
    max_coverage: float = 1.0
    note: str = ""


@dataclass
class SourceSpec:
    id: str
    system: str
    path: str
    desc: str = ""
    format: str = "json"
    entities: list[EntitySpec] = field(default_factory=list)
    data_time_field: str = "updated_at"
    # 源级清洗声明（可作为实体级 clean 的公共缺省）
    clean: dict[str, Any] = field(default_factory=dict)


@dataclass
class JoinSpec:
    left: str
    right: str
    on: list[str]
    cardinality: str = "1:n"
    optional: bool = False
    expect: JoinExpectation = field(default_factory=JoinExpectation)


@dataclass
class DocSpec:
    path: str
    purpose: str = ""
    # current（现行）| historical（已停用，仅留档）
    # 检索默认只查现行版：拿停用口径回答，比说「不知道」更糟。
    status: str = "current"
    # public（公开制度）| lead（主管专用制度）——KN-03 §3.1 的可见范围
    audience: str = "public"


@dataclass
class RoleSpec:
    id: str
    label: str
    scopes: list[str] = field(default_factory=list)
    # 产线绑定：填报员只能看/改自己那条线（A / B）。
    # 留空表示该角色不绑单线，可见范围由岗位权限决定（主管看两线、管理看正式版）。
    line: str | None = None
    # 该身份是否需要署名（如普通员工按人名过滤待办）。
    # 用它替代「role == 'employee'」这类写死判断：换包时角色体系不同，
    # 写死角色名会让新包里的署名/过滤逻辑悄悄失效。
    needs_actor: bool = False


@dataclass
class PackSpec:
    name: str
    dir: Path
    display_name: str = ""
    version: str = "0"
    timezone: str = "Asia/Shanghai"
    business_now: str | None = None
    data_root: Path = field(default=Path("."))
    roles: list[RoleSpec] = field(default_factory=list)
    sources: list[SourceSpec] = field(default_factory=list)
    joins: list[JoinSpec] = field(default_factory=list)
    docs: list[DocSpec] = field(default_factory=list)
    metrics: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    # 本包**实际具备**的快车道固定动作（L0/L1）。None = 不限制（默认包）；
    # 空列表 = 全走 Agent。换包后某些意图在新包里没有对应工具，
    # 若不过滤，会把「本包没这个能力」误报成「当前角色越权」。
    fast_lane_intents: list[str] | None = None
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    # ---------- 便捷访问 ----------

    def source(self, source_id: str) -> SourceSpec | None:
        return next((s for s in self.sources if s.id == source_id), None)

    def entity(self, ref: str) -> EntitySpec | None:
        """按 `system.entity` 取实体声明。"""
        if "." not in ref:
            return None
        source_id, name = ref.split(".", 1)
        src = self.source(source_id)
        if not src:
            return None
        return next((e for e in src.entities if e.name == name), None)

    def entity_refs(self) -> list[str]:
        return [f"{s.id}.{e.name}" for s in self.sources for e in s.entities]

    def data_files(self) -> list[Path]:
        """展开所有源声明的文件（按 glob）。"""
        files: list[Path] = []
        for src in self.sources:
            files.extend(sorted(self.data_root.glob(src.path)))
        return [p for p in files if p.is_file()]

    # ---------- 加载 ----------

    @classmethod
    def load(cls, pack_dir: Path) -> PackSpec:
        pack_dir = Path(pack_dir)
        errors: list[str] = []
        warnings: list[str] = []

        if not pack_dir.is_dir():
            raise FileNotFoundError(f"领域包不存在：{pack_dir}")

        meta: dict[str, Any] = {}
        meta_file = pack_dir / "pack.yaml"
        if meta_file.exists():
            meta = yaml.safe_load(meta_file.read_text(encoding="utf-8")) or {}
        else:
            warnings.append("缺少 pack.yaml，使用默认元信息")

        spec = cls(
            name=meta.get("name", pack_dir.name),
            dir=pack_dir,
            display_name=meta.get("display_name", "") or meta.get("name", pack_dir.name),
            version=str(meta.get("version", "0")),
            timezone=meta.get("timezone", "Asia/Shanghai"),
            business_now=meta.get("business_now"),
        )

        data_root = Path(meta.get("data_root", "./data"))
        spec.data_root = data_root if data_root.is_absolute() else (pack_dir / data_root)

        # 快车道意图白名单：`agent.intents` 存在即启用限制（空列表 = 全走 Agent）。
        # 不写这一项表示「不限制」，保持默认包的行为不变。
        agent_meta = meta.get("agent") or {}
        if "intents" in agent_meta:
            spec.fast_lane_intents = [str(i) for i in (agent_meta.get("intents") or [])]

        spec.roles = [
            RoleSpec(
                id=r["id"],
                label=r.get("label", r["id"]),
                scopes=list(r.get("scopes", [])),
                line=(r.get("line") or None),
                needs_actor=bool(r.get("needs_actor", False)),
            )
            for r in meta.get("roles", []) or []
            if r.get("id")
        ]

        # ---- sources ----
        src_file = pack_dir / "sources.yaml"
        if not src_file.exists():
            errors.append("缺少 sources.yaml")
        else:
            raw = yaml.safe_load(src_file.read_text(encoding="utf-8")) or {}
            for s in raw.get("sources", []) or []:
                if not s.get("id"):
                    errors.append("存在缺少 id 的数据源")
                    continue
                spec.sources.append(
                    SourceSpec(
                        id=s["id"],
                        system=s.get("system", s["id"].upper()),
                        path=s.get("path", ""),
                        desc=s.get("desc", ""),
                        format=s.get("format", "json"),
                        data_time_field=s.get("data_time_field", "updated_at"),
                        clean=dict(s.get("clean") or {}),
                        entities=[
                            EntitySpec(
                                name=e["name"],
                                key=e.get("key"),
                                time_field=e.get("time_field"),
                                time_kind=e.get("time_kind", "actual"),
                                time_role=e.get("time_role"),
                                time_fields={
                                    str(k): str(v)
                                    for k, v in (e.get("time_fields") or {}).items()
                                },
                                clean=dict(e.get("clean") or {}),
                                unique_key=[str(k) for k in (e.get("unique_key") or [])],
                                kind=str(e.get("kind", "fact")),
                            )
                            for e in s.get("entities", []) or []
                            if e.get("name")
                        ],
                    )
                )
            spec.joins = [
                JoinSpec(
                    left=j["left"],
                    right=j["right"],
                    on=_join_on(j),
                    cardinality=j.get("cardinality", "1:n"),
                    optional=bool(j.get("optional", False)),
                    expect=JoinExpectation(
                        min_coverage=float((j.get("expect") or {}).get("min_coverage", 0.85)),
                        max_coverage=float((j.get("expect") or {}).get("max_coverage", 1.0)),
                        note=str((j.get("expect") or {}).get("note", "")),
                    ),
                )
                for j in raw.get("joins", []) or []
                if j.get("left") and j.get("right")
            ]
            spec.docs = [
                DocSpec(
                    path=d["path"],
                    purpose=d.get("purpose", ""),
                    status=d.get("status", "current"),
                    audience=d.get("audience", "public"),
                )
                for d in raw.get("docs", []) or []
                if d.get("path")
            ]

        # ---- metrics ----
        metrics_dir = pack_dir / "metrics"
        if metrics_dir.is_dir():
            for mf in sorted(metrics_dir.glob("*.yaml")):
                raw = yaml.safe_load(mf.read_text(encoding="utf-8")) or {}
                spec.metrics[mf.stem] = [
                    m for m in raw.get("metrics", []) or [] if m.get("id")
                ]

        spec._validate(errors, warnings)
        spec.errors = errors
        spec.warnings = warnings
        return spec

    # ---------- 校验 ----------

    def _validate(self, errors: list[str], warnings: list[str]) -> None:
        if not self.sources:
            errors.append("未声明任何数据源")
        if not self.data_root.is_dir():
            errors.append(f"数据目录不存在：{self.data_root}")

        seen_sources: set[str] = set()
        for src in self.sources:
            if src.id in seen_sources:
                errors.append(f"数据源 id 重复：{src.id}")
            seen_sources.add(src.id)

            if not src.path:
                errors.append(f"数据源 {src.id} 缺少 path")
                continue

            files = sorted(self.data_root.glob(src.path))
            if not files:
                warnings.append(f"数据源 {src.id} 的 glob `{src.path}` 未匹配到文件")

            names = [e.name for e in src.entities]
            dup = {n for n in names if names.count(n) > 1}
            if dup:
                errors.append(f"数据源 {src.id} 实体名重复：{sorted(dup)}")

            # 声明了实体但找不到同名文件
            stems = {p.stem for p in files}
            for e in src.entities:
                if e.name not in stems:
                    errors.append(
                        f"实体 {src.id}.{e.name} 已声明，但未找到 {e.name}.{src.format} 文件"
                    )

            # 有文件但未声明（值得提醒，不阻断）
            for stem in sorted(stems - set(names)):
                warnings.append(
                    f"文件 {stem}.{src.format} 未在 sources.yaml 声明为实体（不会自动接入）"
                )

        # ---- join 引用完整性 ----
        if self.sources:
            for j in self.joins:
                for side in (j.left, j.right):
                    if "." not in side:
                        errors.append(f"join 引用格式应为 `源.实体`：{side}")
                    elif self.entity(side) is None:
                        errors.append(f"join 引用了未声明的实体：{side}")
                if not j.on:
                    errors.append(f"join {j.left} → {j.right} 缺少关联字段")
                if j.left == j.right:
                    errors.append(f"join 两端相同：{j.left}")

        # ---- 清洗声明完整性 ----
        # 多 sheet 的 xlsx 必须逐实体声明 sheet：sources.yaml 只认文件名，
        # 不声明就会静默读到默认 sheet（且报错形态极隐蔽，见 data/clean.py 顶注）。
        for src in self.sources:
            if src.format.lower() != "xlsx" or len(src.entities) <= 1:
                continue
            missing = [e.name for e in src.entities if not {**src.clean, **e.clean}.get("sheet")]
            if missing:
                errors.append(
                    f"数据源 {src.id} 是多 sheet 工作簿，实体 {missing} 缺少 clean.sheet"
                )

        # ---- 指标引用完整性 ----
        refs = set(self.entity_refs())
        for items in self.metrics.values():
            for m in items:
                dep = m.get("entity")
                if dep and refs and dep not in refs:
                    warnings.append(f"指标 {m['id']} 的 entity `{dep}` 不在已声明实体中")