"""记忆策略：写入通道、注入预算、冲突裁决。

三类写入者（只有这三类）
------------------------
1. **用户显式**：偏好、别名、更正 → 解析 → 回显确认 → 写入（记 approved_by）
2. **系统自动**：快照、审计、幂等、会话 → 代码直写，不经 LLM
3. **Agent 提议**：经验 → **不直接落库**，先写草稿区，人工采纳后才生效

第三条是给 deepagents 的 `AGENTS.md` 上的锁：它默认可写，
一次幻觉就会污染长期记忆。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from core.clock import BusinessClock
from core.logging import get_logger
from memory.store import Authority, MemoryEntry, MemoryStatus, MemoryStore

log = get_logger("memory.policy")

# 注入预算：系统提示里记忆部分的上限（token 估算按字符/2 粗算）
INJECTION_BUDGET_CHARS = 3000


@dataclass
class InjectionResult:
    text: str
    entries: list[MemoryEntry] = field(default_factory=list)
    dropped: list[MemoryEntry] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)

    @property
    def chars(self) -> int:
        return len(self.text)


class MemoryPolicy:
    """记忆的读写规则与注入策略。"""

    def __init__(self, store: MemoryStore, clock: BusinessClock) -> None:
        self.store = store
        self.clock = clock

    # ============ 写入通道 1：用户显式 ============

    def remember_preference(
        self,
        user_id: str,
        key: str,
        value: Any,
        *,
        source: str = "",
        confirmed_by: str | None = None,
    ) -> MemoryEntry:
        """记一条用户偏好。**必须已经过回显确认**。

        调用方（CLI/页面）应先展示「我理解为：X，确认吗？」，
        用户点了确认再调这里，并把确认人写进 approved_by。
        """
        entry = MemoryEntry(
            id=None,
            ns="user",
            ns_key=user_id,
            key=f"pref.{key}",
            value=value,
            authority=int(Authority.USER_EXPLICIT),
            status=MemoryStatus.APPROVED.value,
            source=source,
            created_by=user_id,
            approved_by=confirmed_by or user_id,
        )
        entry.id = self.store.put(entry)
        self._audit("memory.write.preference", user_id, key, entry)
        return entry

    def remember_alias(
        self, user_id: str, alias: str, target: str, *, confirmed_by: str | None = None
    ) -> MemoryEntry:
        """记一个实体别名，如「大单」= 金额 > 50 万。"""
        entry = MemoryEntry(
            id=None,
            ns="user",
            ns_key=user_id,
            key=f"alias.{alias}",
            value={"alias": alias, "target": target},
            authority=int(Authority.USER_EXPLICIT),
            status=MemoryStatus.APPROVED.value,
            created_by=user_id,
            approved_by=confirmed_by or user_id,
            valid_to=self._days_later(180),
        )
        entry.id = self.store.put(entry)
        self._audit("memory.write.alias", user_id, alias, entry)
        return entry

    # ============ 写入通道 2：系统自动 ============

    def remember_pointer(
        self, user_id: str, key: str, snapshot_id: str, *, thread_id: str = ""
    ) -> MemoryEntry:
        """记一个**指针**（指向快照），而不是数值。

        这是铁律的具体落地：存「上次分析见 snap-0915-ops」，
        而不是把整张表贴进记忆。
        """
        entry = MemoryEntry(
            id=None,
            ns="user",
            ns_key=user_id,
            key=f"ptr.{key}",
            value={"snapshot_id": snapshot_id, "thread": thread_id},
            authority=int(Authority.USER_INFERRED),
            status=MemoryStatus.APPROVED.value,
            created_by="system",
            valid_to=self._days_later(30),
        )
        entry.id = self.store.put(entry)
        return entry

    # ============ 写入通道 3：Agent 提议 ============

    def propose_note(self, key: str, text: str, *, source: str = "") -> MemoryEntry:
        """Agent 提议一条经验。**写入 draft 状态，不生效**。"""
        entry = MemoryEntry(
            id=None,
            ns="agents",
            ns_key="global",
            key=f"note.{key}",
            value={"text": text},
            authority=int(Authority.AGENTS_NOTE),
            status=MemoryStatus.DRAFT.value,
            source=source,
            created_by="agent",
            confidence=0.6,
        )
        entry.id = self.store.put(entry)
        self._audit("memory.propose", "agent", key, entry)
        return entry

    def approve_note(self, entry_id: int, *, approved_by: str) -> bool:
        """人工采纳一条 Agent 提议。"""
        with self.store.storage.connect() as conn:
            cur = conn.execute(
                "UPDATE memory_entries SET status=?, approved_by=? WHERE id=? AND status=?",
                (
                    MemoryStatus.APPROVED.value,
                    approved_by,
                    entry_id,
                    MemoryStatus.DRAFT.value,
                ),
            )
            ok = cur.rowcount > 0
        if ok:
            self._audit("memory.approve", approved_by, str(entry_id), None)
        return ok

    def reject_note(self, entry_id: int, *, rejected_by: str, reason: str = "") -> bool:
        with self.store.storage.connect() as conn:
            cur = conn.execute(
                "UPDATE memory_entries SET status=?, approved_by=? WHERE id=? AND status=?",
                (
                    MemoryStatus.REJECTED.value,
                    rejected_by,
                    entry_id,
                    MemoryStatus.DRAFT.value,
                ),
            )
            ok = cur.rowcount > 0
        if ok:
            self._audit("memory.reject", rejected_by, str(entry_id), None, {"reason": reason})
        return ok

    # ============ 注入 ============

    def build_injection(
        self,
        user_id: str,
        *,
        allowed_scopes: set[str] | None = None,
        budget_chars: int = INJECTION_BUDGET_CHARS,
    ) -> InjectionResult:
        """构造要注入系统提示的记忆片段。

        三件事按顺序做：
        1. **权限过滤先行**——员工上下文里绝不出现利润相关记忆；
        2. **按权威性与时近性排序**；
        3. **超预算就丢弃低优先项**，并记录丢弃了什么（可解释）。
        """
        entries = self.store.list("user", user_id)
        entries += self.store.list("agents", "global")

        now = self.clock.timestamp()
        scored: list[tuple[float, MemoryEntry]] = []
        for e in entries:
            if not self._permitted(e, allowed_scopes):
                continue
            score = self._score(e, now)
            scored.append((score, e))
        scored.sort(key=lambda x: x[0], reverse=True)

        lines: list[str] = []
        kept: list[MemoryEntry] = []
        dropped: list[MemoryEntry] = []
        conflicts: list[str] = []

        # 预算要按**整段注入文本**算，不能只算正文：
        # 标题与脚注同样占上下文，漏算就会稳定超出预算。
        header = "## 已知的用户偏好与经验\n"
        footer = "\n\n（以上是记忆，仅供参考；口径与数值一律以工具返回为准。）"
        reserved = len(header) + len(footer)
        limit = max(0, budget_chars - reserved)

        used = 0
        for _score, e in scored:
            line = self._render(e)
            if not line:
                continue
            cost = len(line) + 3  # "- " 前缀与换行
            if used + cost > limit:
                dropped.append(e)
                continue
            if e.is_expired(now):
                line = f"{line}（注意：该结论基于较早时间，可能已过时）"
                cost = len(line) + 3
                if used + cost > limit:
                    dropped.append(e)
                    continue
            lines.append(line)
            kept.append(e)
            used += cost

        text = ""
        if lines:
            text = header + "\n".join(f"- {x}" for x in lines) + footer

        return InjectionResult(text=text, entries=kept, dropped=dropped, conflicts=conflicts)

    def _permitted(self, entry: MemoryEntry, scopes: set[str] | None) -> bool:
        """权限过滤。记忆条目可声明 `requires_scope`。

        注意 value 不一定是 dict：偏好常是纯字符串（如 `"quarter"`），
        别名/经验才是 dict。按 dict 取会直接崩，这里统一走安全访问。
        """
        if not scopes:
            return True
        if not isinstance(entry.value, dict):
            return True
        requires = entry.value.get("requires_scope")
        return not requires or requires in scopes

    def _score(self, entry: MemoryEntry, now: str) -> float:
        """相关度 × 时近性 × 权威性。这里相关度按 1 处理（无检索场景）。"""
        base = float(entry.authority) / 4.0
        if entry.is_expired(now):
            base *= 0.4
        # 越新越高：按 valid_from 与现在的天数差衰减
        try:
            from datetime import datetime

            created = datetime.fromisoformat((entry.valid_from or entry.created_at)[:19])
            current = datetime.fromisoformat(now[:19])
            days = max(0.0, (current - created).total_seconds() / 86400)
            recency = 1.0 / (1.0 + days / 90.0)
        except Exception:  # noqa: BLE001
            recency = 0.5
        return base * recency

    def _render(self, entry: MemoryEntry) -> str:
        """把一条记忆渲染成提示词里的一行。

        value 有三种形态，必须分别处理：
          pref.*  → 纯字符串或 {"value": ...}
          alias.* → {"alias": ..., "target": ...}
          note.*  → {"text": ...}
        """
        value = entry.value
        if entry.key.startswith("pref."):
            name = entry.key[5:]
            if isinstance(value, dict):
                value = value.get("value", value)
            return f"偏好：{name} = {value}"
        if entry.key.startswith("alias."):
            if isinstance(value, dict):
                return f"别名：「{value.get('alias')}」指 {value.get('target')}"
            return f"别名：{value}"
        if entry.key.startswith("note."):
            if isinstance(value, dict):
                return f"经验：{value.get('text')}"
            return f"经验：{value}"
        if entry.key.startswith("ptr."):
            if isinstance(value, dict):
                return f"上次分析见快照 {value.get('snapshot_id')}"
            return f"上次分析见快照 {value}"
        return ""

    # ============ 冲突裁决 ============

    def resolve_conflict(self, entries: list[MemoryEntry]) -> tuple[MemoryEntry | None, list[str]]:
        """同一 key 的多条记忆，按权威性取最高。

        注意：这里**只裁决记忆之间**的冲突。
        记忆与语义层冲突时，语义层永远赢（见文档 02 的裁决矩阵）。
        """
        if not entries:
            return None, []
        ranked = sorted(entries, key=lambda e: e.authority, reverse=True)
        notes: list[str] = []
        winner = ranked[0]
        for loser in ranked[1:]:
            if loser.authority < winner.authority:
                notes.append(
                    f"本次回答忽略记忆 {loser.key}={loser.value}，"
                    f"因为更高权威来源（{winner.key}）已给出结论"
                )
        return winner, notes

    # ============ 内部 ============

    def _days_later(self, days: int) -> str:
        from datetime import datetime, timedelta

        dt = datetime.fromisoformat(self.clock.timestamp()[:19]) + timedelta(days=days)
        return dt.isoformat(timespec="seconds")

    def _audit(
        self,
        event: str,
        actor: str,
        key: str,
        entry: MemoryEntry | None,
        extra: dict | None = None,
    ) -> None:
        detail = {"key": key}
        if entry and entry.id:
            detail["entry_id"] = entry.id
        if extra:
            detail.update(extra)
        self.store.storage.log_audit(
            event, actor=actor, decision="ok", detail=detail
        )