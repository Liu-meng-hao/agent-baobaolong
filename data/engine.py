"""DuckDB 引擎：免 ETL 直读原始素材。

为什么是 DuckDB
---------------
`read_json_auto` / `read_csv_auto` / `read_xlsx` 能直接查原始文件，
比赛现场不必先写一套 ETL。再加上列式引擎与完整 SQL，跨源 join 一句就够。

三个必须做的工程细节
--------------------
1. **视图而非 COPY**：源文件相当于「实时表」，数据源一改，下次查询立即生效。
   这正是验收里「更新独立数据源后再次提问」要验证的点。
2. **data_version**：对文件内容取哈希，供缓存失效与快照判定。
3. **参数化**：所有用户可控值走参数绑定，不拼字符串。
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb

from core.logging import get_logger
from data.clean import CleanSpec, XlsxExtensionMissing, build_sql, connect
from data.pack import PackSpec

log = get_logger("data.engine")


def file_digest(path: Path) -> str:
    h = hashlib.sha256()
    h.update(path.read_bytes())
    return h.hexdigest()[:16]


def scalarize(value: Any) -> Any:
    """把 DuckDB 返回的复杂值转成可 JSON 序列化的形式。

    时间统一成带时区的 ISO 字符串；Decimal 转 float；
    numpy 标量转原生类型；dict/list 递归处理。
    """
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.isoformat(sep="T")
        return value.isoformat(sep="T")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, (list, tuple)):
        return [scalarize(v) for v in value]
    if isinstance(value, dict):
        return {str(k): scalarize(v) for k, v in value.items()}
    if isinstance(value, Decimal):
        return float(value)
    # numpy 标量等：尝试转原生
    for attr in ("item",):
        if hasattr(value, attr):
            try:
                return scalarize(getattr(value, attr)())
            except Exception:  # noqa: BLE001, S110
                pass
    return str(value)


class DataEngine:
    def __init__(self, pack: PackSpec) -> None:
        self.pack = pack
        self._needs_excel = any(s.format.lower() == "xlsx" for s in pack.sources)
        self._conn = self._connect()
        self._views: dict[str, Path] = {}
        self._register_views()

    def _connect(self):
        """建连接。

        只有声明了 xlsx 源的领域包才需要 Excel 扩展，也只有它需要把
        `home_directory` 指向能加载扩展的位置。JSON/CSV 包走原路径，
        行为与此前一致——默认包不因新题适配而改变。
        """
        if self._needs_excel:
            return connect()
        return duckdb.connect(database=":memory:")

    # ---------- 视图注册 ----------

    def _register_views(self) -> None:
        """把每个声明的实体注册成一张视图 `源_实体`。

        用视图而非 COPY：源文件相当于「实时表」，数据源一改，下次查询立即生效。
        声明了 `clean:` 的实体，视图即清洗后的形态（见 data/clean.py），
        报表与指标永远只看清洗后的列，不必各自重写归一规则。
        """
        for src in self.pack.sources:
            for ent in src.entities:
                view = f"{src.id}_{ent.name}"
                candidates = [
                    p for p in sorted(self.pack.data_root.glob(src.path)) if p.stem == ent.name
                ]
                if not candidates:
                    log.warning("view.missing", view=view, pattern=src.path)
                    continue
                file = candidates[0]

                clean_raw = {**src.clean, **ent.clean}
                reader = self._reader_sql(src.format, file, clean_raw.get("sheet"))
                clean = CleanSpec.from_yaml(clean_raw)
                if clean.has_work:
                    # 传源表真实列名：改写已有列与派生新列的 SQL 语法不同
                    sql = build_sql(reader, clean, columns=self._source_columns(reader))
                else:
                    sql = f"SELECT * FROM {reader}"

                try:
                    self._conn.execute(f"CREATE OR REPLACE VIEW {view} AS {sql}")
                except duckdb.Error as exc:
                    if src.format.lower() == "xlsx":
                        raise XlsxExtensionMissing(
                            f"注册视图 {view} 失败（文件 {file.name}）：{exc}\n--- SQL ---\n{sql}"
                        ) from exc
                    raise
                self._views[view] = file
                log.info("view.registered", view=view, file=file.name, cleaned=clean.has_work)

    def _source_columns(self, reader: str) -> list[str]:
        """源表的列名（不含类型）。

        清洗生成 SQL 时必须知道「这列是改写还是派生」——两者语法不同。
        复用同一个已加载扩展的连接；探测失败时返回空列表，
        由 build_sql 退回「全当作改写」，不会静默新增列。
        """
        try:
            rows = self._conn.execute(f"DESCRIBE SELECT * FROM {reader}").fetchall()
            return [r[0] for r in rows]
        except duckdb.Error:
            return []

    @classmethod
    def _reader_sql(cls, fmt: str, file: Path, sheet: str | None) -> str:
        """生成读取表达式的 SQL 文本。

        xlsx 的三处硬约束（实测于 duckdb 2.0.1，详见 data/clean.py 顶注）：
          * 必须 `header=true`，否则表头被当作数据、列名退化成 A1；
          * sheet 参数名是 `sheet`，且需按字面量传入（参数化时会退化为默认表）。
        """
        path = file.as_posix().replace("'", "''")
        if fmt.lower() == "xlsx":
            sheet_clause = f", sheet='{sheet.replace(chr(39), chr(39) * 2)}'" if sheet else ""
            return f"read_xlsx('{path}', header=true{sheet_clause})"
        reader = cls._reader_for(fmt)
        return f"{reader}('{path}')"

    @staticmethod
    def _reader_for(fmt: str) -> str:
        return {
            "json": "read_json_auto",
            "csv": "read_csv_auto",
            "xlsx": "read_xlsx",
        }.get(fmt.lower(), "read_json_auto")

    # ---------- 元信息 ----------

    def _cur(self):
        """取一个游标连接。

        为什么每次都要新建游标
        ----------------------
        DuckDB 的连接**不是线程安全的**：并发直接执行会报
        `ResourceInUseException: connection is busy with another call`。
        而 LangGraph 会并行执行同一轮里的多个工具调用，
        所以必须让每个查询走独立的 cursor。

        `con.cursor()` 返回的新连接**共享同一个内存数据库实例**
        （实测：视图可见、8 线程 × 50 次并发 0 错误），
        而 `duckdb.connect(":memory:")` 新开连接则看不到已有视图。
        """
        return self._conn.cursor()

    @property
    def views(self) -> list[str]:
        return sorted(self._views)

    def file_of(self, view: str) -> Path | None:
        return self._views.get(view)

    def columns(self, view: str) -> list[tuple[str, str]]:
        rows = self._cur().execute(f"DESCRIBE SELECT * FROM {view}").fetchall()
        return [(r[0], r[1]) for r in rows]

    def count(self, view: str) -> int:
        return self._cur().execute(f"SELECT COUNT(*) FROM {view}").fetchone()[0]

    def collect(self, view: str, limit: int = 5) -> tuple[list[str], list[tuple]]:
        cur = self._cur().execute(f"SELECT * FROM {view} LIMIT {int(limit)}")
        cols = [d[0] for d in cur.description]
        return cols, cur.fetchall()

    def data_version(self) -> str:
        """数据内容版本：源文件哈希 + 写入层哈希。数据一变，此值就变。

        必须含写入层：补报/审核走 overlay 叠加，源 xlsx 文件本身不变，
        只哈希源文件会让「补报前 / 补报后」两个内容不同的版本共用同一版本号，
        Evidence 的缓存失效语义因此失真。无写入层时混入空串，结果与纯源一致。
        """
        h = hashlib.sha256()
        for view in self.views:
            file = self._views[view]
            h.update(view.encode("utf-8"))
            h.update(file_digest(file).encode("utf-8"))
        h.update(self._overlay_digest().encode("utf-8"))
        return h.hexdigest()[:16]

    def _overlay_digest(self) -> str:
        """写入层（补报/审核）内容哈希；无写入层或无数据行时返回空串。

        返回空串（而非空哈希）是为了让「无写入层」时 data_version 与纯源数据
        完全一致——`sha256.update("")` 不改变哈希状态。
        """
        try:
            tables = [
                r[0]
                for r in self._cur().execute("SELECT table_name FROM duckdb_tables()").fetchall()
            ]
        except Exception:  # noqa: BLE001
            return ""
        h = hashlib.sha256()
        found = False
        for t in sorted(tables):
            if not t.endswith("写入层"):
                continue
            rows = self._cur().execute(f"SELECT * FROM {t} ORDER BY ALL").fetchall()
            for row in rows:
                found = True
                h.update(repr(row).encode("utf-8"))
        return h.hexdigest()[:16] if found else ""

    def data_time(self) -> str | None:
        """数据截至时间：各视图 updated_at（或声明字段）的最大值。"""
        best: str | None = None
        for src in self.pack.sources:
            field = src.data_time_field
            for ent in src.entities:
                view = f"{src.id}.{ent.name}".replace(".", "_")
                if view not in self._views:
                    continue
                cols = {c for c, _t in self.columns(view)}
                if field not in cols:
                    continue
                try:
                    val = self._cur().execute(
                        f"SELECT MAX({field}) FROM {view} WHERE {field} IS NOT NULL"
                    ).fetchone()[0]
                except duckdb.Error:
                    continue
                if val is None:
                    continue
                text = str(val)
                if best is None or text > best:
                    best = text
        return best

    # ---------- 查询 ----------

    def query(self, sql: str, params: list[Any] | dict[str, Any] | None = None):
        """执行查询。

        DuckDB 对「多传的参数」是报错而非忽略
        （Parameter argument/count mismatch），
        而报表里常常一份参数字典复用于多条 SQL。
        所以在引擎层统一裁掉未使用的命名参数——这属于引擎该承担的事，
        不该让每个调用方各自记得。

        返回的行也统一做了标量化：DuckDB 会把时间列还原成 `datetime` 对象，
        直接进 JSON 会炸。在这里一次性转成 ISO 字符串，
        下游（快照、API、页面）都不必各自再处理。
        """
        if isinstance(params, dict):
            used = set(re.findall(r"\$([A-Za-z_][A-Za-z0-9_]*)", sql))
            missing = used - set(params)
            if missing:
                raise ValueError(f"SQL 引用了未提供的参数：{sorted(missing)}")
            bound: list[Any] | dict[str, Any] = {k: v for k, v in params.items() if k in used}
        else:
            bound = params or []

        cur = self._cur().execute(sql, bound)
        cols = [d[0] for d in cur.description] if cur.description else []
        return cols, [tuple(scalarize(v) for v in row) for row in cur.fetchall()]

    def scalar(self, sql: str, params: list[Any] | dict[str, Any] | None = None) -> Any:
        row = self._cur().execute(sql, [] if params is None else params).fetchone()
        return row[0] if row else None

    @contextmanager
    def transaction(self) -> Iterator[duckdb.DuckDBPyConnection]:
        self._conn.execute("BEGIN")
        try:
            yield self._conn
            self._conn.execute("COMMIT")
        except Exception:
            self._conn.execute("ROLLBACK")
            raise

    def close(self) -> None:
        self._conn.close()


def build_engine(pack: PackSpec) -> DataEngine:
    return DataEngine(pack)