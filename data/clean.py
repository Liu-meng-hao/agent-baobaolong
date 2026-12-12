"""清洗层 —— xlsx 源「视图前置清洗」的通用机制。

为什么需要这一层
----------------
DuckDB 的 `read_xlsx` 能直读 Excel，但直读结果会带着**源系统的原始形态**：
日期混着 Excel 日期单元格与 `YYYY/MM/DD` 文本、产线写成 `A线`、
状态是中文且与标准键并存、还存在完全重复行。
把这些用正则硬拼进每一条业务 SQL，等于把清洗规则散落到报表层——
改一处口径要改十个文件，且必然会漏。

做法（与 docs/12 第 6.2 节一致）
--------------------------------
对 `sources.yaml` 里声明了 `clean` 的实体，注册为：

    CREATE OR REPLACE VIEW <源>_<实体> AS SELECT <清洗表达式> FROM read_xlsx(...)

清洗规则由**领域包 YAML 声明**，本模块只提供机制：
  * 列级替换 `columns`：`A线`→`A`、`已审核`→`approved`（自动兼容「原值±线」写法）
  * 表达式改写 `expr`：日期统一、数值转整型、布尔归一
  * 去重 `dedupe`：按业务键保留排序靠前的一条

顺序固定为「先归一，再去重」。按原始形态去重会漏：
`2026/06/04` 与 `2026-06-04` 是同一业务键，却是两个不同的字符串。
所以去重必须发生在**外层**，作用在已归一的行上。

两个必须记下的坑（实测于 duckdb 2.0.1）
------------------------------------
1. `read_xlsx` 必须显式 `header=true`，否则表头被当作数据行，
   列名退化成 `A1`/`B1`…，任何按列名的引用都会 BinderException
   （而 `COUNT(*)` 仍能成功，所以这个坑极难从报错看出来）。
2. 参数名是 `header`，**不是** `header_row`；`sheet` 而不是 `sheet_name`。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# --------------------------------------------------------------------------
# Excel 扩展：定位与离线加载
# --------------------------------------------------------------------------

#: 项目内置的扩展仓库（与 duckdb 大版本绑定）
VENDOR_HOME = Path(__file__).resolve().parent.parent / "vendor" / "duckdb"

#: `read_xlsx` 所在扩展名
XLSX_EXTENSION = "excel"


class XlsxExtensionMissing(RuntimeError):
    """Excel 扩展无处加载时的明确报错（而不是让用户看到 BinderException）。"""


def extension_file(home: Path) -> Path | None:
    """在某个 duckdb home 下定位 `excel` 扩展文件。"""
    root = Path(home) / ".duckdb" / "extensions"
    if not root.is_dir():
        return None
    pattern = f"{XLSX_EXTENSION}.duckdb_extension"
    found = sorted(root.rglob(pattern))
    return found[-1] if found else None


def _user_duckdb_home() -> Path | None:
    """DuckDB 默认 home（扩展落在其下的 `.duckdb/extensions`）。"""
    home = os.environ.get("DUCKDB_HOME") or str(Path.home())
    return Path(home) if home else None


def resolve_home(preferred: Path | None = None) -> Path | None:
    """选择一个能加载 Excel 扩展的 duckdb `home_directory`。

    顺序：显式指定 → 项目内置 → 用户 home。都找不到时返回 None，
    交给 `LOAD` 自己报错并被翻译成可操作提示。
    """
    for cand in (preferred, VENDOR_HOME, _user_duckdb_home()):
        if cand is None:
            continue
        if extension_file(cand):
            return Path(cand)
    return None


def connect(**config: Any):
    """建连接并把 Excel 扩展准备好。

    扩展问题只在此处收口：要么加载成功，要么给出「怎么补」的可执行提示。
    """
    import duckdb

    home = resolve_home(config.pop("home_directory", None))
    if home is not None:
        config["home_directory"] = str(home)

    con = duckdb.connect(database=":memory:", config=config)
    try:
        con.execute(f"LOAD {XLSX_EXTENSION}")
    except Exception as exc:  # noqa: BLE001 - 统一转成可操作报错
        where = VENDOR_HOME / ".duckdb" / "extensions"
        raise XlsxExtensionMissing(
            "DuckDB 未加载 Excel 扩展，无法读取 xlsx。任选其一：\n"
            f"  1. 把 {XLSX_EXTENSION}.duckdb_extension 放入 {where}（离线首选）；\n"
            "  2. 联网执行：python -c \"import duckdb; "
            f"duckdb.connect().execute('INSTALL {XLSX_EXTENSION}')\"；\n"
            "  3. 只接入 JSON/CSV 源（领域包不声明 format: xlsx）。"
        ) from exc
    return con


# --------------------------------------------------------------------------
# 清洗声明
# --------------------------------------------------------------------------


@dataclass
class CleanSpec:
    """一个实体的清洗规则（来自领域包 `sources.yaml` 的 `clean:` 段）。"""

    sheet: str | None = None
    cased_columns: dict[str, list[tuple[str, str]]] = field(default_factory=dict)
    dedupe: dict[str, Any] | None = None
    expressions: dict[str, dict[str, Any]] = field(default_factory=dict)

    @property
    def has_work(self) -> bool:
        return bool(self.cased_columns or self.expressions or self.dedupe)

    @classmethod
    def from_yaml(cls, raw: dict[str, Any] | None) -> CleanSpec:
        raw = raw or {}
        cased: dict[str, list[tuple[str, str]]] = {}
        for col, rule in (raw.get("columns") or {}).items():
            pairs: list[tuple[str, str]] = []
            if isinstance(rule, dict):
                for src_val, dst_val in (rule.get("cases") or {}).items():
                    pairs.append((str(src_val), str(dst_val)))
            elif isinstance(rule, list):
                pairs.extend((str(p[0]), str(p[1])) for p in rule)
            cased[str(col)] = pairs
        return cls(
            sheet=raw.get("sheet"),
            cased_columns=cased,
            dedupe=raw.get("dedupe"),
            expressions=dict(raw.get("expr") or raw.get("expressions") or {}),
        )


def quote(text: str) -> str:
    return str(text).replace("'", "''")


def _case_sql(col: str, pairs: list[tuple[str, str]]) -> str:
    """列级替换。

    自动兼容两种写法：源值 `A线` 同时也命中 `A`（去掉尾部「线」后同义），
    这样领域包只需声明脏值，不必穷举「A/A线」四种组合。
    """
    if not pairs:
        return f'CAST("{col}" AS VARCHAR)'
    branches: list[str] = []
    for src_val, dst_val in pairs:
        alias = src_val[:-1] if src_val.endswith("线") else f"{src_val}线"
        branches.append(
            f"    WHEN TRIM(CAST(\"{col}\" AS VARCHAR)) IN ('{quote(src_val)}', "
            f"'{quote(alias)}') THEN '{quote(dst_val)}'"
        )
    return "CASE\n" + "\n".join(branches) + (
        f'\n    ELSE CAST("{col}" AS VARCHAR)\n  END'
    )


def _expr_sql(col: str, spec: dict[str, Any]) -> str | None:
    """表达式改写。"""
    kind = (spec or {}).get("kind")
    if kind == "date":
        formats = spec.get("formats") or ["%Y-%m-%d", "%Y/%m/%d"]
        tries = ",\n         ".join(
            f"TRY_STRPTIME(CAST(\"{col}\" AS VARCHAR), '{quote(f)}')" for f in formats
        )
        return (
            f'CAST(COALESCE(TRY_CAST("{col}" AS DATE),\n         {tries}\n       ) AS DATE)'
        )
    if kind == "int":
        return f'CAST(TRY_CAST("{col}" AS BIGINT) AS BIGINT)'
    if kind == "bool":
        # 源里可能是 1/0、true/false 或「是/否」；统一成真正的 BOOLEAN，
        # 否则下游 `required = true` 的比较会因类型退化而静默失配。
        text = f'LOWER(TRIM(CAST("{col}" AS VARCHAR)))'
        return (
            f"CAST(CASE WHEN {text} IN ('true','1','是','y','yes') THEN 1 "
            f"WHEN {text} IN ('false','0','否','n','no') THEN 0 "
            "END AS BOOLEAN)"
        )
    if kind == "sql":
        return str(spec.get("sql"))
    return None


def _order_term(col: str) -> str:
    """`-col` 表示降序，`col` 表示升序。"""
    if col.startswith("-"):
        return f'"{col[1:]}" DESC NULLS LAST'
    return f'"{col}" ASC NULLS LAST'


def build_sql(reader_sql: str, clean: CleanSpec, *, columns: list[str] | None = None) -> str:
    """组装「读取 → 归一 → 去重」的完整 SELECT。

    返回值可直接用于 `CREATE OR REPLACE VIEW ... AS <sql>`。

    Parameters
    ----------
    columns
        源表已有的列名。清洗既可能**改写**已有列（日期/产线/状态），
        也可能**派生**新列（合成主键）。两者语法不同：
          * 改写走 `SELECT * REPLACE (...)`（保留其它列原样）；
          * 派生只能显式追加，因为 REPLACE 不能新增列。
        不传 columns 时按「全为改写」处理（旧调用兼容）。
    """
    known = set(columns) if columns is not None else None
    replaces: list[str] = []
    derives: list[tuple[str, str]] = []

    def place(col: str, expr: str) -> None:
        if known is None or col in known:
            replaces.append(f'{expr} AS "{col}"')
        else:
            derives.append((col, expr))

    for col, pairs in clean.cased_columns.items():
        place(col, _case_sql(col, pairs))
    for col, spec in clean.expressions.items():
        expr = _expr_sql(col, spec)
        if expr:
            place(col, expr)

    # 第一层：改写已有列（REPLACE 保留其余列原样）
    base = f"{reader_sql} AS t"
    if replaces:
        inner = (
            "SELECT * REPLACE (\n    "
            + ",\n    ".join(replaces)
            + f"\n  ) FROM {base}"
        )
    else:
        inner = f"SELECT * FROM {base}"

    # 第二层：派生新列（REPLACE 不能新增列，只能显式列举）
    if derives:
        extra = ",\n    ".join(f'{expr} AS "{col}"' for col, expr in derives)
        inner = f"SELECT *, \n    {extra}\n  FROM ({inner}) AS _d"

    if not clean.dedupe:
        return inner

    keys = list(clean.dedupe.get("keys") or [])
    if not keys:
        return inner
    order = list(clean.dedupe.get("order_by") or keys)
    partition = ", ".join(f'"{k}"' for k in keys)
    order_sql = ", ".join(_order_term(o) for o in order)
    # 第三层：去重放在最外——此时 date/line_id 都已归一，判重才准
    return (
        "SELECT * FROM (\n"
        f"  {inner}\n"
        ") AS n\n"
        f"QUALIFY ROW_NUMBER() OVER (PARTITION BY {partition} ORDER BY {order_sql}) = 1"
    )
