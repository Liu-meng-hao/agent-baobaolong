"""记忆存储：SQLite 落地，四个命名空间。

为什么不用向量库
----------------
记忆条目少（几十到几百条）、查询是「按命名空间 + key 精确取」或「按用户列全部」，
SQLite 的主键与索引完全够。上向量库是给演示加故障点，不是加能力。

为什么带 authority 与 valid_to
------------------------------
同一条事实可能被多处来源陈述（用户说的、Agent 猜的、口径规定的）。
没有权威性排序，冲突时无法裁决；没有有效期，旧结论会一直污染新回答。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import IntEnum, StrEnum
from typing import Any

from core.clock import BusinessClock
from core.config import Settings, get_settings
from core.logging import get_logger
from core.storage import Storage

log = get_logger("memory.store")


class Namespace(StrEnum):
    THREAD = "thread"
    USER = "user"
    AGENTS = "agents"
    FACT = "fact"


class Authority(IntEnum):
    """权威性：数字越大越优先。冲突时高权威覆盖低权威。"""

    AGENTS_NOTE = 1     # Agent 经验备忘（最弱）
    USER_INFERRED = 2   # 系统从对话推断的偏好
    USER_EXPLICIT = 3   # 用户明确确认的偏好
    SEMANTIC = 4        # 语义层口径（最高，但不在记忆里）


class MemoryStatus(StrEnum):
    DRAFT = "draft"         # Agent 提议，未采纳
    PROPOSED = "proposed"   # 已提交待人工确认
    APPROVED = "approved"   # 人工采纳，正式生效
    REJECTED = "rejected"
    EXPIRED = "expired"     # 超过 valid_to，保留但降权


SCHEMA = """
CREATE TABLE IF NOT EXISTS memory_entries (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ns          TEXT NOT NULL,           -- thread | user | agents
    ns_key      TEXT NOT NULL,           -- 命名空间内的归属键（如 user_id）
    key         TEXT NOT NULL,           -- 条目键
    value       TEXT NOT NULL,           -- JSON
    authority   INTEGER NOT NULL DEFAULT 2,
    status      TEXT NOT NULL DEFAULT 'approved',
    source      TEXT,                    -- 来源（会话号/消息号）
    confidence  REAL,
    created_by  TEXT,
    approved_by TEXT,
    created_at  TEXT NOT NULL,
    valid_from  TEXT,
    valid_to    TEXT,
    supersedes  INTEGER                  -- 被哪条取代
);
CREATE INDEX IF NOT EXISTS idx_mem_ns ON memory_entries(ns, ns_key);
CREATE INDEX IF NOT EXISTS idx_mem_key ON memory_entries(ns, ns_key, key);
CREATE UNIQUE INDEX IF NOT EXISTS idx_mem_active
    ON memory_entries(ns, ns_key, key)
    WHERE status = 'approved';
"""


@dataclass
class MemoryEntry:
    id: int | None
    ns: str
    ns_key: str
    key: str
    value: Any
    authority: int = int(Authority.USER_INFERRED)
    status: str = MemoryStatus.APPROVED.value
    source: str = ""
    confidence: float | None = None
    created_by: str = "system"
    approved_by: str | None = None
    created_at: str = ""
    valid_from: str | None = None
    valid_to: str | None = None
    supersedes: int | None = None
    extra: dict = field(default_factory=dict)

    def is_expired(self, now: str) -> bool:
        return bool(self.valid_to and self.valid_to < now)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "ns": self.ns,
            "ns_key": self.ns_key,
            "key": self.key,
            "value": self.value,
            "authority": self.authority,
            "status": self.status,
            "source": self.source,
            "confidence": self.confidence,
            "created_by": self.created_by,
            "approved_by": self.approved_by,
            "created_at": self.created_at,
            "valid_from": self.valid_from,
            "valid_to": self.valid_to,
        }


class MemoryStore:
    def __init__(
        self,
        storage: Storage,
        clock: BusinessClock,
        settings: Settings | None = None,
    ) -> None:
        self.storage = storage
        self.clock = clock
        self.settings = settings or get_settings()
        self._init()

    def _init(self) -> None:
        with self.storage.connect() as conn:
            conn.executescript(SCHEMA)

    # ---------- 写 ----------

    def put(self, entry: MemoryEntry) -> int:
        """写入一条记忆。

        同 (ns, ns_key, key) 的既有 approved 条目会被标记为 expired
        （而不是删除）——保留历史，便于解释「为什么这次答案变了」。
        """
        now = self.clock.timestamp()
        with self.storage.connect() as conn:
            old = conn.execute(
                "SELECT id FROM memory_entries WHERE ns=? AND ns_key=? AND key=?"
                " AND status='approved'",
                (entry.ns, entry.ns_key, entry.key),
            ).fetchone()

            if old:
                if entry.authority < self._authority_of(old["id"]):
                    # 低权威不得覆盖高权威
                    log.info(
                        "memory.rejected.lower_authority",
                        key=entry.key,
                        new=entry.authority,
                    )
                    return -1
                conn.execute(
                    "UPDATE memory_entries SET status='expired', valid_to=? WHERE id=?",
                    (now, old["id"]),
                )
                entry.supersedes = old["id"]

            cur = conn.execute(
                "INSERT INTO memory_entries"
                " (ns, ns_key, key, value, authority, status, source, confidence,"
                "  created_by, approved_by, created_at, valid_from, valid_to, supersedes)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    entry.ns,
                    entry.ns_key,
                    entry.key,
                    json.dumps(entry.value, ensure_ascii=False),
                    entry.authority,
                    entry.status,
                    entry.source,
                    entry.confidence,
                    entry.created_by,
                    entry.approved_by,
                    entry.created_at or now,
                    entry.valid_from or now,
                    entry.valid_to,
                    entry.supersedes,
                ),
            )
            return int(cur.lastrowid or 0)

    def _authority_of(self, entry_id: int) -> int:
        with self.storage.connect() as conn:
            row = conn.execute(
                "SELECT authority FROM memory_entries WHERE id=?", (entry_id,)
            ).fetchone()
        return int(row["authority"]) if row else 0

    def expire(self, entry_id: int) -> bool:
        with self.storage.connect() as conn:
            cur = conn.execute(
                "UPDATE memory_entries SET status='expired', valid_to=? WHERE id=?",
                (self.clock.timestamp(), entry_id),
            )
            return cur.rowcount > 0

    # ---------- 读 ----------

    def get(self, ns: str, ns_key: str, key: str) -> MemoryEntry | None:
        with self.storage.connect() as conn:
            row = conn.execute(
                "SELECT * FROM memory_entries WHERE ns=? AND ns_key=? AND key=?"
                " AND status='approved'",
                (ns, ns_key, key),
            ).fetchone()
        return self._row(row) if row else None

    def list(self, ns: str, ns_key: str, *, include_expired: bool = False) -> list[MemoryEntry]:
        sql = "SELECT * FROM memory_entries WHERE ns=? AND ns_key=?"
        if not include_expired:
            sql += " AND status='approved'"
        sql += " ORDER BY authority DESC, created_at DESC"
        with self.storage.connect() as conn:
            rows = conn.execute(sql, (ns, ns_key)).fetchall()
        return [self._row(r) for r in rows]

    def list_by_status(self, status: str) -> list[MemoryEntry]:
        with self.storage.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM memory_entries WHERE status=? ORDER BY created_at DESC",
                (status,),
            ).fetchall()
        return [self._row(r) for r in rows]

    def all_user_ids(self) -> list[str]:
        with self.storage.connect() as conn:
            rows = conn.execute(
                "SELECT DISTINCT ns_key FROM memory_entries WHERE ns='user'"
            ).fetchall()
        return [r["ns_key"] for r in rows]

    # ---------- 清理 ----------

    def purge_expired(self, *, older_than_days: int = 180) -> int:
        """物理清理很久以前的过期条目。演示环境通常不需要。"""
        cutoff = (
            datetime.fromisoformat(self.clock.timestamp()[:19])
            - timedelta(days=older_than_days)
        ).isoformat()
        with self.storage.connect() as conn:
            cur = conn.execute(
                "DELETE FROM memory_entries WHERE status='expired' AND valid_to < ?",
                (cutoff,),
            )
            return cur.rowcount

    @staticmethod
    def _row(row) -> MemoryEntry:
        return MemoryEntry(
            id=row["id"],
            ns=row["ns"],
            ns_key=row["ns_key"],
            key=row["key"],
            value=json.loads(row["value"]),
            authority=row["authority"],
            status=row["status"],
            source=row["source"] or "",
            confidence=row["confidence"],
            created_by=row["created_by"] or "system",
            approved_by=row["approved_by"],
            created_at=row["created_at"],
            valid_from=row["valid_from"],
            valid_to=row["valid_to"],
            supersedes=row["supersedes"],
        )