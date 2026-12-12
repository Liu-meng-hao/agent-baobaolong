"""OA 写入闭环：起草 → 授权确认 → 幂等写入 → 回执 → 回查。

题面第 6 条的四条要求，逐条对应
------------------------------
1. 「从自然语言起草 OA 跟进待办，展示关联对象、负责人、期限及处理要求」
   → `draft()` 产出一个结构化草稿，字段齐全，UI/CLI 展示给用户。
2. 「得到授权确认才写入」
   → 草稿先落库为 `pending`，`commit()` 只能作用于 pending 草稿。
     没有确认这一步，任何路径都写不进去。
3. 「返回待办编号，支持回查」
   → `Receipt.todo_no` + `get(todo_no)`。
4. 「重复确认不重复创建」
   → 幂等键 = 内容哈希；第二次确认返回**同一个编号**，`created=False`。

为什么要落库而不是靠进程内状态
------------------------------
「确认」是一个独立动作，人可能隔一分钟才点，甚至换个会话/换台终端。
草稿只放内存，重启即丢，用户点确认时会莫名失败。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any

from core.clock import BusinessClock
from core.logging import get_logger
from core.storage import Storage
from semantic.policy import PermissionDenied, RoleContext

log = get_logger("services.oa")

WRITE_SCOPE = "oa.write"


@dataclass
class TodoDraft:
    """待办草稿。字段与题面要求的「关联对象/负责人/期限/处理要求」一一对应。"""

    draft_id: str
    title: str
    owner: str
    due_at: str
    requirement: str
    related_no: str | None = None
    dept: str | None = None
    idem_key: str = ""
    status: str = "pending"
    created_by: str = ""
    source_utterance: str = ""
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "draft_id": self.draft_id,
            "title": self.title,
            "owner": self.owner,
            "due_at": self.due_at,
            "requirement": self.requirement,
            "related_no": self.related_no,
            "dept": self.dept,
            "idem_key": self.idem_key,
            "status": self.status,
            "created_by": self.created_by,
            "source_utterance": self.source_utterance,
            "notes": self.notes,
        }


@dataclass
class Receipt:
    todo_no: str
    created: bool
    idem_key: str
    record: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "todo_no": self.todo_no,
            "created": self.created,
            "idem_key": self.idem_key,
            "status": "created" if self.created else "already_exists",
            "record": self.record,
        }


def compute_idem_key(
    *, actor: str, title: str, owner: str, due_at: str, related_no: str | None, requirement: str
) -> str:
    """幂等键 = 内容指纹。

    只取「业务语义」不取时间戳：同一个跟进事项不论被确认多少次，
    都应当落到同一条待办上。
    """
    payload = "|".join(
        [
            actor.strip(),
            title.strip(),
            owner.strip(),
            (due_at or "").strip(),
            (related_no or "").strip(),
            requirement.strip(),
        ]
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


class OAWriter:
    def __init__(self, storage: Storage, clock: BusinessClock, policy: RoleContext) -> None:
        self.storage = storage
        self.clock = clock
        self.policy = policy

    # ---------- 起草 ----------

    def draft(
        self,
        *,
        title: str,
        owner: str,
        due_at: str,
        requirement: str,
        related_no: str | None = None,
        dept: str | None = None,
        source_utterance: str = "",
    ) -> TodoDraft:
        """生成草稿并落库为 pending。**不写入 OA**。"""
        self.policy.require(WRITE_SCOPE)

        notes: list[str] = []
        if not owner:
            notes.append("缺少负责人，确认前请补充")
        if not due_at:
            notes.append("缺少期限，确认前请补充")

        idem = compute_idem_key(
            actor=self.policy.role_id,
            title=title,
            owner=owner,
            due_at=due_at,
            related_no=related_no,
            requirement=requirement,
        )
        draft_id = hashlib.sha256(f"{idem}{self.clock.timestamp()}".encode()).hexdigest()[:12]

        draft = TodoDraft(
            draft_id=draft_id,
            title=title,
            owner=owner,
            due_at=due_at,
            requirement=requirement,
            related_no=related_no,
            dept=dept,
            idem_key=idem,
            created_by=self.policy.role_id,
            source_utterance=source_utterance,
            notes=notes,
        )

        self.storage.save_draft(draft_id, draft.to_dict(), created_by=self.policy.role_id)
        self.storage.log_audit(
            "todo.draft",
            actor=self.policy.role_id,
            role=self.policy.role_id,
            decision="pending",
            params={"title": title, "owner": owner, "due_at": due_at, "related_no": related_no},
            detail={"draft_id": draft_id, "idem_key": idem},
        )
        return draft

    # ---------- 确认并写入 ----------

    def commit(self, draft_id: str) -> Receipt:
        """授权确认后写入。幂等：重复确认返回同一编号。"""
        self.policy.require(WRITE_SCOPE)

        raw = self.storage.get_draft(draft_id)
        if raw is None:
            raise ValueError(f"草稿不存在：{draft_id}")

        if raw["status"] == "committed":
            existing = self.storage.idem_lookup(raw["payload"]["idem_key"])
            if existing:
                return self._receipt(existing, created=False, idem=raw["payload"]["idem_key"])
            raise ValueError(f"草稿 {draft_id} 已确认但找不到对应待办（数据不一致）")

        if raw["status"] != "pending":
            raise ValueError(f"草稿 {draft_id} 状态为 {raw['status']}，不能再确认")

        payload = raw["payload"]
        idem = payload["idem_key"]

        # 幂等第一道：同一内容已写过
        hit = self.storage.idem_lookup(idem)
        if hit:
            self.storage.decide_draft(draft_id, "committed")
            self.storage.log_audit(
                "todo.idem_hit",
                actor=self.policy.role_id,
                decision="reused",
                detail={"draft_id": draft_id, "todo_no": hit, "idem_key": idem},
            )
            return self._receipt(hit, created=False, idem=idem)

        # 写入
        todo_no = self.storage.next_todo_no()
        record = {
            "todo_no": todo_no,
            "title": payload["title"],
            "owner": payload["owner"],
            "dept": payload.get("dept"),
            "due_at": payload.get("due_at"),
            "related_no": payload.get("related_no"),
            "requirement": payload.get("requirement"),
            "status": "进行中",
            "created_by": self.policy.role_id,
            "created_at": self.clock.timestamp(),
            "idem_key": idem,
            "source": "agent",
        }

        if not self.storage.create_todo(record):
            # 主键冲突（并发下的第二道防线）
            hit = self.storage.idem_lookup(idem)
            if hit:
                self.storage.decide_draft(draft_id, "committed")
                return self._receipt(hit, created=False, idem=idem)
            raise ValueError(f"待办编号冲突且无幂等记录：{todo_no}")

        # 幂等第二道：登记键值，供下次命中
        self.storage.idem_put(idem, todo_no, payload)
        self.storage.decide_draft(draft_id, "committed")

        self.storage.log_audit(
            "todo.write",
            actor=self.policy.role_id,
            role=self.policy.role_id,
            decision="ok",
            params={"draft_id": draft_id},
            result={"todo_no": todo_no},
            detail={"idem_key": idem, "owner": payload["owner"]},
        )
        return self._receipt(todo_no, created=True, idem=idem)

    # ---------- 拒绝 ----------

    def reject(self, draft_id: str, reason: str = "") -> bool:
        self.policy.require(WRITE_SCOPE)
        ok = self.storage.decide_draft(draft_id, "rejected")
        self.storage.log_audit(
            "todo.reject",
            actor=self.policy.role_id,
            role=self.policy.role_id,
            decision="rejected",
            detail={"draft_id": draft_id, "reason": reason},
        )
        return ok

    # ---------- 回查 ----------

    def get(self, todo_no: str) -> dict[str, Any] | None:
        """回查已写入的待办。任何角色都能查自己写过的（不额外限制读）。"""
        return self.storage.get_todo(todo_no)

    def list_mine(self, limit: int = 50) -> list[dict[str, Any]]:
        return self.storage.list_written_todos(limit=limit)

    # ---------- 内部 ----------

    def _receipt(self, todo_no: str, *, created: bool, idem: str) -> Receipt:
        return Receipt(
            todo_no=todo_no,
            created=created,
            idem_key=idem,
            record=self.storage.get_todo(todo_no) or {},
        )


def check_scope(policy: RoleContext) -> None:
    """显式检查写权限，便于在上层给出清晰提示。"""
    if not policy.can(WRITE_SCOPE):
        raise PermissionDenied(WRITE_SCOPE, policy.role_id)


def describe_draft(draft: TodoDraft) -> str:
    """把草稿渲染成「确认卡」文本——题面要求展示这四项。"""
    lines = [
        "待办确认",
        f"  标题    : {draft.title}",
        f"  关联对象: {draft.related_no or '（未指定）'}",
        f"  负责人  : {draft.owner or '（未指定）'}",
        f"  期限    : {draft.due_at or '（未指定）'}",
        f"  处理要求: {draft.requirement or '（未指定）'}",
    ]
    if draft.notes:
        lines.append("  提示    : " + "；".join(draft.notes))
    lines.append(f"  草稿号  : {draft.draft_id}")
    return "\n".join(lines)


def draft_from_llm_json(text: str) -> dict[str, Any]:
    """从模型返回的 JSON 里安全地取出草稿字段。

    模型可能返回 ```json 包裹、可能字段缺失。这里做一次容错，
    缺字段就留空，由 `draft()` 打上「确认前请补充」的提示——
    不要替模型猜。
    """
    raw = text.strip()
    if raw.startswith("```"):
        raw = raw.split("```")[1] if "```" in raw else raw
        if raw.lstrip().lower().startswith("json"):
            raw = raw.lstrip()[4:]
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    if not isinstance(data, dict):
        return {}
    return {
        "title": str(data.get("title", "") or ""),
        "owner": str(data.get("owner", "") or ""),
        "due_at": str(data.get("due_at", "") or ""),
        "requirement": str(data.get("requirement", "") or ""),
        "related_no": str(data["related_no"]) if data.get("related_no") else None,
        "dept": str(data["dept"]) if data.get("dept") else None,
    }