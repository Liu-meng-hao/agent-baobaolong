"""报表发布：主管签发后冻结成正式版，管理者只读正式版。

为什么必须有两层
---------------
题面要求「已签发的报表要保留发布时的数据」。如果管理者点开报表时现算，
数字会跟着源数据/补报变——那就不叫「保留发布时数据」，只是「碰巧相等」。
所以：

    主管（report.write）：实时算 → 审阅 → publish() 冻结
    管理者（report.read）：只读最新发布版本，未发布就明确说「暂无正式版」

发布本身是**只追加**：同一周期每次发布都是一个新版本，历史版本可回查；
内容完全相同（payload 哈希 + data_version 相同）时重复发布不产生新版本，
返回既有版本（created=False）——与 OA 待办的幂等约定一致。

权限
----
发布要 `report.write`（主管），读取正式版要 `report.read`（主管/管理）。
读快照不重算任何指标：`ReportResult.from_dict` 只做结构还原。
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from core.storage import Storage
from reports.base import ReportResult
from reports.period import build_period_report, period_key, window_for
from semantic.policy import PermissionDenied
from services.oa_route import require_route

PUBLISH_SCOPE = "report.write"
READ_SCOPE = "report.read"


class NotPublished(LookupError):
    """该周期还没有正式版。管理者看到它时应得到「待主管发布」的提示。"""


def _payload_hash(payload: dict[str, Any]) -> str:
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]


def _scoped_key(base: str, line: str | None) -> str:
    """发布业务键必须含统计范围（题面「版本含统计范围」）。

    两线合计沿用周期键本身（`2026-W49`，兼容既有发布记录）；
    单线追加 `:A` / `:B`。否则单线发布与两线合计共用同一键，
    A 线一发布就把合计的最新版顶掉——管理者会读到「A 线」而不是合计。
    """
    return f"{base}:{line}" if line else base


class Publisher:
    def __init__(self, ctx: Any) -> None:
        self.ctx = ctx
        self.storage: Storage = ctx.storage
        self.policy = ctx.policy
        self.pack = getattr(ctx.pack, "name", "default")

    # ---------- 发布 ----------

    def publish(
        self,
        *,
        kind: str,
        period_value: str,
        line: str | None = None,
        note: str = "",
        oa_no: str = "",
    ) -> dict[str, Any]:
        """生成并冻结一个正式版。返回 {version, created, ...}。"""
        self.policy.require(PUBLISH_SCOPE)
        # 题面「主管按题给配置签发」：发布动作必须在 OA 流程路由内
        # （publish / supervisor / weekly|monthly）。无 OA 配置的包不强制。
        require_route(
            self.ctx.engine,
            self.policy,
            action="publish",
            object_type="weekly" if kind in ("week", "weekly") else "monthly",
        )

        result = build_period_report(
            self.ctx, kind=kind, period_value=period_value, line=line, detail_limit=0
        )
        window = window_for(self.ctx, kind, period_value)
        key = _scoped_key(period_key(kind, window), line)
        payload = result.to_dict()
        payload_hash = _payload_hash(payload)

        latest = self.storage.latest_publication(self.pack, result.kind, key)
        if (
            latest is not None
            and latest.get("payload_hash") == payload_hash
            and latest.get("data_version") == result.data_version
        ):
            # 同样的数再发一次：不制造新版本，避免「版本号通胀」
            return {
                "kind": result.kind,
                "period_key": key,
                "version": latest["version"],
                "created": False,
                "publisher": latest["publisher"],
                "published_at": latest["published_at"],
                "data_version": latest["data_version"],
                "message": "内容与最新正式版一致，未产生新版本",
            }

        version = self.storage.next_publication_version(self.pack, result.kind, key)
        published_at = self.ctx.clock.timestamp()
        self.storage.save_publication(
            {
                "pack": self.pack,
                "kind": result.kind,
                "period_key": key,
                "version": version,
                "payload": payload,
                "payload_hash": payload_hash,
                "data_version": result.data_version,
                "publisher": self.policy.role_id,
                "published_at": published_at,
                "detail": {"line": line, "note": note, "title": result.title, "oa_no": oa_no},
            }
        )
        self.storage.log_audit(
            "report.publish",
            actor=self.policy.role_id,
            role=self.policy.role_id,
            decision="published",
            params={"kind": result.kind, "period_key": key, "version": version},
            detail={"line": line, "data_version": result.data_version, "note": note,
                    "oa_no": oa_no},
        )
        return {
            "kind": result.kind,
            "period_key": key,
            "version": version,
            "created": True,
            "publisher": self.policy.role_id,
            "published_at": published_at,
            "data_version": result.data_version,
            "message": f"已发布正式版 v{version}",
        }

    # ---------- 读取 ----------

    def read_published(
        self,
        *,
        kind: str,
        period_value: str,
        version: int | None = None,
        line: str | None = None,
    ) -> ReportResult:
        """读正式版（不重算）。没有发布过就抛 NotPublished。

        line 缺省读两线合计；传 "A"/"B" 读该线的正式版（与发布键同口径）。
        """
        self.policy.require(READ_SCOPE)
        window_kind = "week" if kind in ("week", "weekly") else "month"
        stored_kind = "weekly" if window_kind == "week" else "monthly"
        window = window_for(self.ctx, window_kind, period_value)
        key = _scoped_key(period_key(window_kind, window), line)
        if version is None:
            row = self.storage.latest_publication(self.pack, stored_kind, key)
        else:
            row = self.storage.get_publication(self.pack, stored_kind, key, version)
        if row is None:
            raise NotPublished(
                f"{key} 的{'周报' if window_kind == 'week' else '月报'}还没有正式版，请主管先发布"
            )
        result = ReportResult.from_dict(row["payload"])
        # 让调用方一眼看出「这是正式版、第几版」，而不是当成实时数
        result.snapshot_id = f"{stored_kind}:{key}:v{row['version']}"
        result.warnings = [
            f"正式版 v{row['version']}，发布于 {row['published_at']}（发布人 {row['publisher']}）；"
            "以下数字为发布时冻结值，不随后续数据变化"
        ] + list(result.warnings)
        return result

    def publications(self, *, kind: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        self.policy.require(READ_SCOPE)
        return self.storage.list_publications(self.pack, kind=kind, limit=limit)

    # ---------- 分流 ----------

    def can_publish(self) -> bool:
        return self.policy.can(PUBLISH_SCOPE)

    def view(self, *, kind: str, period_value: str, line: str | None = None,
             detail_limit: int = 0) -> ReportResult:
        """①主管看实时（可审阅后发布）；②管理者看正式版。

        依据是「有没有发布权」，而不是角色名：换包/换岗位名都不会错。
        """
        if self.can_publish():
            return build_period_report(
                self.ctx, kind=kind, period_value=period_value, line=line,
                detail_limit=detail_limit,
            )
        return self.read_published(kind=kind, period_value=period_value)


def require_publish(policy: Any) -> None:
    if not policy.can(PUBLISH_SCOPE):
        raise PermissionDenied(PUBLISH_SCOPE, policy.role_id)
