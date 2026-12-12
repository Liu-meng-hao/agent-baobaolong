"""SQLite 存储：审计 / 快照 / 幂等 / 路由决策 / 口径版本。

原则
----
* `audit_log`、`report_snapshots`、`metric_versions` 都是**只追加**，永不覆盖；
* `idempotency` 是唯一的「查-写」表，靠主键冲突实现幂等；
* 所有写入都不经过 LLM。
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from core.clock import BusinessClock, build_clock
from core.config import Settings, get_settings
from core.logging import get_logger

log = get_logger("storage")

SCHEMA = """
CREATE TABLE IF NOT EXISTS audit_log (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    ts           TEXT NOT NULL,
    event        TEXT NOT NULL,
    actor        TEXT,
    role         TEXT,
    tool         TEXT,
    params_hash  TEXT,
    result_hash  TEXT,
    decision     TEXT,
    latency_ms   INTEGER,
    tokens       INTEGER,
    trace_id     TEXT,
    detail       TEXT
);
CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit_log(ts);
CREATE INDEX IF NOT EXISTS idx_audit_event ON audit_log(event);

CREATE TABLE IF NOT EXISTS route_decisions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          TEXT NOT NULL,
    raw_input   TEXT NOT NULL,
    intent      TEXT,
    level       TEXT,
    confidence  REAL,
    latency_ms  INTEGER
);

CREATE TABLE IF NOT EXISTS report_snapshots (
    id            TEXT PRIMARY KEY,
    kind          TEXT NOT NULL,
    business_date TEXT NOT NULL,
    pack_version  TEXT,
    data_version  TEXT,
    payload       TEXT NOT NULL,
    created_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_snap_kind_date ON report_snapshots(kind, business_date);

CREATE TABLE IF NOT EXISTS idempotency (
    key         TEXT PRIMARY KEY,
    todo_no     TEXT NOT NULL,
    payload     TEXT,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS metric_versions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    metric_id   TEXT NOT NULL,
    version     INTEGER NOT NULL,
    definition  TEXT NOT NULL,
    reason      TEXT,
    changed_by  TEXT,
    changed_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_metric_ver ON metric_versions(metric_id, version);

-- ---------- 写入闭环：起草 → 确认 → 落库 ----------
-- 草稿必须先落库再确认：确认是一个独立动作（人可以隔一分钟才点），
-- 不能依赖进程内内存，否则重启或换会话就丢了。
CREATE TABLE IF NOT EXISTS todo_drafts (
    id          TEXT PRIMARY KEY,
    payload     TEXT NOT NULL,
    status      TEXT NOT NULL,          -- pending | committed | rejected
    created_by  TEXT,
    created_at  TEXT NOT NULL,
    decided_at  TEXT
);

-- 本队写入 OA 的待办（源数据只读，写只写这里）
CREATE TABLE IF NOT EXISTS oa_todos (
    todo_no     TEXT PRIMARY KEY,
    title       TEXT NOT NULL,
    owner       TEXT,
    dept        TEXT,
    due_at      TEXT,
    related_no  TEXT,
    requirement TEXT,
    status      TEXT NOT NULL DEFAULT '进行中',
    created_by  TEXT,
    created_at  TEXT NOT NULL,
    idem_key    TEXT,
    source      TEXT
);
CREATE INDEX IF NOT EXISTS idx_oa_todos_owner ON oa_todos(owner);
CREATE INDEX IF NOT EXISTS idx_oa_todos_idem ON oa_todos(idem_key);

-- ---------- 日报状态机：补报 → 提交 → 审核通过 / 退回 ----------
-- 源 xlsx 只读，补报与审核结论只能落在这一层；
-- 报表侧通过「源视图 + 写入层」的叠加视图读取，不改素材本身。
-- 业务键是 (date, line_id)：一天一条线只有一条日报（KN-02），
-- 退回后要沿用原 report_id，所以主键不能是 report_id。
CREATE TABLE IF NOT EXISTS daily_reports (
    date          TEXT NOT NULL,
    line_id       TEXT NOT NULL,
    report_id     TEXT NOT NULL,
    planned_qty   INTEGER NOT NULL,
    completed_qty INTEGER NOT NULL,
    inspected_qty INTEGER NOT NULL,
    qualified_qty INTEGER NOT NULL,
    note          TEXT,
    status        TEXT NOT NULL,      -- draft | submitted | approved | returned
    created_by    TEXT,
    created_at    TEXT NOT NULL,
    submitted_at  TEXT,
    audited_by    TEXT,
    audited_at    TEXT,
    audit_note    TEXT,
    updated_at    TEXT NOT NULL,
    PRIMARY KEY (date, line_id)
);
CREATE INDEX IF NOT EXISTS idx_daily_status ON daily_reports(status);

-- ---------- 报表发布版本 ----------
-- 为什么不扩 `report_snapshots`：它是「生成/推送即冻结」的审计快照，
-- 而发布是「主管确认后才算正式版」的另一层语义（版本号、发布人、可回查）。
-- 混在一张表里会让「即时答复的快照」和「正式发布的版本」分不清。
-- 历史版本只追加不覆盖：同一周期每次发布都是一个新版本。
CREATE TABLE IF NOT EXISTS report_publications (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    pack         TEXT NOT NULL,
    kind         TEXT NOT NULL,          -- weekly | monthly
    period_key   TEXT NOT NULL,          -- 2026-W49 / 2026-11
    version      INTEGER NOT NULL,
    status       TEXT NOT NULL DEFAULT 'published',
    payload      TEXT NOT NULL,
    payload_hash TEXT,
    data_version TEXT,
    publisher    TEXT NOT NULL,
    published_at TEXT NOT NULL,
    detail       TEXT,
    UNIQUE (pack, kind, period_key, version)
);
CREATE INDEX IF NOT EXISTS idx_pub_period ON report_publications(pack, kind, period_key);
"""


def sha256_of(value: Any) -> str:
    """对任意可序列化对象取稳定哈希（用于审计与幂等键）。"""
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]


class Storage:
    def __init__(self, settings: Settings | None = None, clock: BusinessClock | None = None) -> None:
        self._settings = settings or get_settings()
        # 时间一律来自业务时钟，禁止回落到系统时间（见 tests/test_no_wallclock.py）
        self._clock: BusinessClock = clock or build_clock(self._settings.business_now)
        self._path: Path = self._settings.db_file
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self.init_schema()

    # ---------- 连接 ----------

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self._path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(SCHEMA)
        log.info("storage.schema.ready", path=str(self._path))

    # ---------- 审计 ----------

    def log_audit(
        self,
        event: str,
        *,
        actor: str | None = None,
        role: str | None = None,
        tool: str | None = None,
        params: Any = None,
        result: Any = None,
        decision: str | None = None,
        latency_ms: int | None = None,
        tokens: int | None = None,
        trace_id: str | None = None,
        detail: dict[str, Any] | None = None,
    ) -> None:
        ts = self._clock.timestamp()
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO audit_log (ts, event, actor, role, tool, params_hash, result_hash,"
                " decision, latency_ms, tokens, trace_id, detail)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    ts,
                    event,
                    actor,
                    role,
                    tool,
                    sha256_of(params) if params is not None else None,
                    sha256_of(result) if result is not None else None,
                    decision,
                    latency_ms,
                    tokens,
                    trace_id,
                    json.dumps(detail, ensure_ascii=False) if detail else None,
                ),
            )

    def log_route(
        self,
        raw_input: str,
        intent: str | None,
        level: str,
        confidence: float | None,
        latency_ms: int | None = None,
    ) -> None:
        ts = self._clock.timestamp()
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO route_decisions (ts, raw_input, intent, level, confidence, latency_ms)"
                " VALUES (?,?,?,?,?,?)",
                (ts, raw_input, intent, level, confidence, latency_ms),
            )

    # ---------- 快照 ----------

    def save_snapshot(
        self,
        snapshot_id: str,
        kind: str,
        business_date: str,
        payload: dict[str, Any],
        *,
        pack_version: str | None = None,
        data_version: str | None = None,
    ) -> str:
        ts = self._clock.timestamp()
        with self.connect() as conn:
            # 业务时钟固定时 snapshot_id 是分钟级（snap-YYYYMMDD-HHMM），
            # 同一分钟内的多次快照会得到同一个 id。报表快照的约定是
            # 「只追加，永不覆盖」，所以冲突时补序号，而不是 INSERT OR REPLACE
            # 把历史快照抹掉。id 格式本身不变，只在碰撞时追加 -2 / -3。
            final_id = snapshot_id
            seq = 2
            while conn.execute(
                "SELECT 1 FROM report_snapshots WHERE id = ?", (final_id,)
            ).fetchone():
                final_id = f"{snapshot_id}-{seq}"
                seq += 1
            conn.execute(
                "INSERT INTO report_snapshots"
                " (id, kind, business_date, pack_version, data_version, payload, created_at)"
                " VALUES (?,?,?,?,?,?,?)",
                (
                    final_id,
                    kind,
                    business_date,
                    pack_version,
                    data_version,
                    json.dumps(payload, ensure_ascii=False),
                    ts,
                ),
            )
        return final_id

    def get_snapshot(self, snapshot_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM report_snapshots WHERE id = ?", (snapshot_id,)
            ).fetchone()
        if not row:
            return None
        data = dict(row)
        data["payload"] = json.loads(data["payload"])
        return data

    # ---------- 幂等 ----------

    def idem_lookup(self, key: str) -> str | None:
        """命中返回既有待办号；未命中返回 None。"""
        with self.connect() as conn:
            row = conn.execute(
                "SELECT todo_no FROM idempotency WHERE key = ?", (key,)
            ).fetchone()
        return row["todo_no"] if row else None

    def idem_put(self, key: str, todo_no: str, payload: Any = None) -> bool:
        """写入幂等键。已存在返回 False（表示这次是重复提交）。"""
        ts = self._clock.timestamp()
        try:
            with self.connect() as conn:
                conn.execute(
                    "INSERT INTO idempotency (key, todo_no, payload, created_at) VALUES (?,?,?,?)",
                    (key, todo_no, json.dumps(payload, ensure_ascii=False) if payload else None, ts),
                )
            return True
        except sqlite3.IntegrityError:
            return False

    # ---------- 口径版本 ----------

    def record_metric_version(
        self,
        metric_id: str,
        definition: dict[str, Any],
        *,
        reason: str = "",
        changed_by: str = "system",
    ) -> int:
        ts = self._clock.timestamp()
        with self.connect() as conn:
            row = conn.execute(
                "SELECT MAX(version) AS v FROM metric_versions WHERE metric_id = ?", (metric_id,)
            ).fetchone()
            next_version = (row["v"] or 0) + 1
            conn.execute(
                "INSERT INTO metric_versions (metric_id, version, definition, reason, changed_by,"
                " changed_at) VALUES (?,?,?,?,?,?)",
                (
                    metric_id,
                    next_version,
                    json.dumps(definition, ensure_ascii=False),
                    reason,
                    changed_by,
                    ts,
                ),
            )
        return next_version

    # ---------- 待办草稿 ----------

    def save_draft(
        self, draft_id: str, payload: dict[str, Any], *, created_by: str = "system"
    ) -> str:
        ts = self._clock.timestamp()
        with self.connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO todo_drafts"
                " (id, payload, status, created_by, created_at, decided_at)"
                " VALUES (?,?,?,?,?,NULL)",
                (
                    draft_id,
                    json.dumps(payload, ensure_ascii=False),
                    "pending",
                    created_by,
                    ts,
                ),
            )
        return draft_id

    def get_draft(self, draft_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM todo_drafts WHERE id = ?", (draft_id,)
            ).fetchone()
        if not row:
            return None
        data = dict(row)
        data["payload"] = json.loads(data["payload"])
        return data

    def decide_draft(self, draft_id: str, status: str) -> bool:
        """把草稿标记为 committed / rejected。只能从 pending 迁移一次。"""
        ts = self._clock.timestamp()
        with self.connect() as conn:
            cur = conn.execute(
                "UPDATE todo_drafts SET status = ?, decided_at = ?"
                " WHERE id = ? AND status = 'pending'",
                (status, ts, draft_id),
            )
            return cur.rowcount > 0

    # ---------- 日报写入层 ----------

    def save_daily_report(self, record: dict[str, Any]) -> None:
        """写入/更新「一天一线」的日报。

        冲突（同 date + line_id）时覆盖业务字段，但保留 `created_by/created_at`：
        退回后要沿用原 report_id 与原始提交人，不能因为改了一次就变成「新日报」。
        """
        ts = self._clock.timestamp()
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO daily_reports (date, line_id, report_id, planned_qty,"
                " completed_qty, inspected_qty, qualified_qty, note, status, created_by,"
                " created_at, submitted_at, audited_by, audited_at, audit_note, updated_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT(date, line_id) DO UPDATE SET"
                "  report_id=excluded.report_id,"
                "  planned_qty=excluded.planned_qty,"
                "  completed_qty=excluded.completed_qty,"
                "  inspected_qty=excluded.inspected_qty,"
                "  qualified_qty=excluded.qualified_qty,"
                "  note=excluded.note,"
                "  status=excluded.status,"
                "  submitted_at=excluded.submitted_at,"
                "  audited_by=excluded.audited_by,"
                "  audited_at=excluded.audited_at,"
                "  audit_note=excluded.audit_note,"
                "  updated_at=excluded.updated_at",
                (
                    record["date"],
                    record["line_id"],
                    record["report_id"],
                    record["planned_qty"],
                    record["completed_qty"],
                    record["inspected_qty"],
                    record["qualified_qty"],
                    record.get("note"),
                    record["status"],
                    record.get("created_by"),
                    record.get("created_at") or ts,
                    record.get("submitted_at"),
                    record.get("audited_by"),
                    record.get("audited_at"),
                    record.get("audit_note"),
                    record.get("updated_at") or ts,
                ),
            )

    def get_daily_report(self, date: str, line_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM daily_reports WHERE date = ? AND line_id = ?", (date, line_id)
            ).fetchone()
        return dict(row) if row else None

    def list_daily_reports(
        self,
        *,
        line_id: str | None = None,
        statuses: tuple[str, ...] | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        sql = "SELECT * FROM daily_reports WHERE 1=1"
        params: list[Any] = []
        if line_id:
            sql += " AND line_id = ?"
            params.append(line_id)
        if statuses:
            sql += f" AND status IN ({','.join('?' * len(statuses))})"
            params.extend(statuses)
        sql += " ORDER BY date DESC, line_id LIMIT ?"
        params.append(int(limit))
        with self.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    # ---------- 报表发布版本 ----------

    def next_publication_version(self, pack: str, kind: str, period_key: str) -> int:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT MAX(version) AS v FROM report_publications"
                " WHERE pack = ? AND kind = ? AND period_key = ?",
                (pack, kind, period_key),
            ).fetchone()
        return (row["v"] or 0) + 1

    def save_publication(self, record: dict[str, Any]) -> int:
        """写入一个发布版本。只追加，不覆盖历史版本。"""
        with self.connect() as conn:
            cur = conn.execute(
                "INSERT INTO report_publications (pack, kind, period_key, version, status,"
                " payload, payload_hash, data_version, publisher, published_at, detail)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (
                    record["pack"],
                    record["kind"],
                    record["period_key"],
                    record["version"],
                    record.get("status", "published"),
                    json.dumps(record["payload"], ensure_ascii=False),
                    record.get("payload_hash"),
                    record.get("data_version"),
                    record["publisher"],
                    record["published_at"],
                    json.dumps(record.get("detail") or {}, ensure_ascii=False),
                ),
            )
            return int(cur.lastrowid or 0)

    def latest_publication(self, pack: str, kind: str, period_key: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM report_publications"
                " WHERE pack = ? AND kind = ? AND period_key = ?"
                " ORDER BY version DESC LIMIT 1",
                (pack, kind, period_key),
            ).fetchone()
        return self._publication_row(row)

    def get_publication(
        self, pack: str, kind: str, period_key: str, version: int
    ) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM report_publications"
                " WHERE pack = ? AND kind = ? AND period_key = ? AND version = ?",
                (pack, kind, period_key, version),
            ).fetchone()
        return self._publication_row(row)

    def list_publications(
        self, pack: str, *, kind: str | None = None, period_key: str | None = None, limit: int = 20
    ) -> list[dict[str, Any]]:
        sql = "SELECT id, pack, kind, period_key, version, status, data_version, publisher," \
              " published_at FROM report_publications WHERE pack = ?"
        params: list[Any] = [pack]
        if kind:
            sql += " AND kind = ?"
            params.append(kind)
        if period_key:
            sql += " AND period_key = ?"
            params.append(period_key)
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(int(limit))
        with self.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    @staticmethod
    def _publication_row(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        data = dict(row)
        data["payload"] = json.loads(data["payload"])
        data["detail"] = json.loads(data["detail"]) if data.get("detail") else {}
        return data

    # ---------- 写入的待办 ----------

    def next_todo_no(self, prefix: str = "OA-TD-2026") -> str:
        """生成下一个待办编号。

        从 20001 起，避开源数据里已有的 OA-TD-2026-00001..00120，
        免得「本队写入的」和「素材自带」的混在一起分不清。
        """
        with self.connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM oa_todos WHERE todo_no LIKE ?", (f"{prefix}%",)
            ).fetchone()
        return f"{prefix}-{20001 + int(row['n']):05d}"

    def create_todo(self, record: dict[str, Any]) -> bool:
        """写入待办。主键冲突返回 False（表示已存在，调用方应走幂等分支）。"""
        try:
            with self.connect() as conn:
                conn.execute(
                    "INSERT INTO oa_todos (todo_no, title, owner, dept, due_at, related_no,"
                    " requirement, status, created_by, created_at, idem_key, source)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        record["todo_no"],
                        record["title"],
                        record.get("owner"),
                        record.get("dept"),
                        record.get("due_at"),
                        record.get("related_no"),
                        record.get("requirement"),
                        record.get("status", "进行中"),
                        record.get("created_by"),
                        record.get("created_at"),
                        record.get("idem_key"),
                        record.get("source", "agent"),
                    ),
                )
            return True
        except sqlite3.IntegrityError:
            return False

    def get_todo(self, todo_no: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM oa_todos WHERE todo_no = ?", (todo_no,)
            ).fetchone()
        return dict(row) if row else None

    def list_written_todos(self, limit: int = 50) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM oa_todos ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) for r in rows]

    def count_written_todos(self) -> int:
        with self.connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS n FROM oa_todos").fetchone()
        return int(row["n"])
