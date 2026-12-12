"""P4 的接口层测试：/api/daily/*（CLI/页面/接口共用同一服务，此处锁住 HTTP 契约）。

为什么单独补
------------
日报的权限与状态机在 `test_wx_daily.py` 已覆盖，但接口层还有一层
「HTTP 状态码 + 越权留痕 + 错误码」的契约，之前只手工冒烟过。
现场演示与第三方调用都走这层，必须固化。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

AS_OF = "2026-12-06T23:59:59+08:00"
FILL = {
    "date": "2026-12-02",
    "line": "A",
    "planned_qty": 612,
    "completed_qty": 598,
    "inspected_qty": 566,
    "qualified_qty": 549,
}


@pytest.fixture()
def wx_client(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient

    from api.app import app
    from core.config import get_settings

    settings = get_settings()
    monkeypatch.setattr(settings, "pack", "wx")
    monkeypatch.setattr(settings, "business_now", AS_OF)
    monkeypatch.setattr(settings, "db_path", tmp_path / "wx_api.db")
    with TestClient(app) as c:
        yield c


def as_role(client, role: str) -> None:
    r = client.post("/api/session/role", json={"role": role, "actor": ""})
    assert r.status_code == 200, r.text


def test_draft_submit_approve_roundtrip(wx_client):
    as_role(wx_client, "line_a")
    drafted = wx_client.post("/api/daily/draft", json=FILL)
    assert drafted.status_code == 200
    assert drafted.json()["status"] == "draft"
    assert "补报确认" in drafted.json()["card"]

    submitted = wx_client.post(
        "/api/daily/submit", json={"date": FILL["date"], "line": "A"}
    )
    assert submitted.status_code == 200
    assert submitted.json()["status"] == "submitted"

    # 填报员不能审自己的报表
    denied = wx_client.post("/api/daily/approve", json={"date": FILL["date"], "line": "A"})
    assert denied.status_code == 403

    as_role(wx_client, "supervisor")
    approved = wx_client.post("/api/daily/approve", json={"date": FILL["date"], "line": "A"})
    assert approved.status_code == 200
    assert approved.json()["status"] == "approved"

    got = wx_client.get(f"/api/daily/{FILL['date']}/A")
    assert got.status_code == 200
    assert got.json()["status"] == "approved"
    assert got.json()["qualified_qty"] == 549

    listing = wx_client.get("/api/daily")
    assert listing.status_code == 200
    # 列表=源+写入层叠加:给定素材可见,且含本条已审补报
    items = listing.json()["items"]
    rid = "WX-A-" + FILL["date"].replace("-", "")
    assert any(i["report_id"] == rid and i["status"] == "approved" for i in items)


def test_return_then_revise_and_resubmit(wx_client):
    as_role(wx_client, "line_a")
    wx_client.post("/api/daily/draft", json=FILL)
    wx_client.post("/api/daily/submit", json={"date": FILL["date"], "line": "A"})

    as_role(wx_client, "supervisor")
    returned = wx_client.post(
        "/api/daily/return",
        json={"date": FILL["date"], "line": "A", "reason": "完工量与排产不符"},
    )
    assert returned.status_code == 200
    assert returned.json()["status"] == "returned"
    assert "完工量与排产不符" in (returned.json().get("message") or "")

    # 退回后修改沿用原日报号，再提交、审核
    as_role(wx_client, "line_a")
    revised = wx_client.post("/api/daily/draft", json={**FILL, "qualified_qty": 540})
    assert revised.status_code == 200
    resubmitted = wx_client.post(
        "/api/daily/submit", json={"date": FILL["date"], "line": "A"}
    )
    assert resubmitted.json()["status"] == "submitted"
    as_role(wx_client, "supervisor")
    ok = wx_client.post("/api/daily/approve", json={"date": FILL["date"], "line": "A"})
    assert ok.json()["report_id"] == resubmitted.json()["report_id"]


def test_manager_has_no_daily_access(wx_client):
    as_role(wx_client, "manager")
    assert wx_client.get("/api/daily").status_code == 403
    assert wx_client.get(f"/api/daily/{FILL['date']}/A").status_code == 403
    assert wx_client.post("/api/daily/submit", json={"date": FILL["date"], "line": "A"}).status_code == 403


def test_cross_line_is_denied_and_audited(wx_client):
    as_role(wx_client, "line_a")
    r = wx_client.post("/api/daily/draft", json={**FILL, "line": "B"})
    assert r.status_code == 403
    assert r.json()["kind"] == "permission_denied"

    from core.config import get_settings
    from core.storage import Storage

    storage = Storage(get_settings())
    with storage.connect() as conn:
        row = conn.execute(
            "SELECT event, decision FROM audit_log WHERE event = 'permission.denied'"
            " ORDER BY id DESC LIMIT 1"
        ).fetchone()
    assert row is not None and row["decision"] == "denied"


def test_ui_publish_then_manager_reads_formal(wx_client):
    """页面签发入口：页面上点一下就冻结正式版，管理人员回查拿到同一版。"""
    as_role(wx_client, "line_a")
    wx_client.post("/api/daily/draft", json=FILL)
    wx_client.post("/api/daily/submit", json={"date": FILL["date"], "line": "A"})

    as_role(wx_client, "supervisor")
    wx_client.post("/api/daily/approve", json={"date": FILL["date"], "line": "A"})

    # 主管首页要能看见签发入口（模板渲染一并锁住）
    dashboard = wx_client.get("/legacy")
    assert dashboard.status_code == 200 and "签发周报（正式版）" in dashboard.text

    page = wx_client.post("/ui/publish/weekly", data={"date": FILL["date"]})
    assert page.status_code == 200
    assert "已签发" in page.text and "正式版 v1" in page.text

    as_role(wx_client, "manager")
    seen = wx_client.get(f"/ui/report/week?date={FILL['date']}")
    assert seen.status_code == 200
    assert "正式版 v1" in seen.text and "发布人 supervisor" in seen.text

    # 签发要 report.write：管理人员的页面请求同样被服务端拒绝
    denied = wx_client.post("/ui/publish/weekly", data={"date": FILL["date"]})
    assert denied.status_code == 403


def test_quantity_rules_are_enforced(wx_client):
    as_role(wx_client, "line_a")
    # 合格量 > 检验量：量纲倒挂，直接 422，不写 0 也不猜
    bad = wx_client.post("/api/daily/draft", json={**FILL, "qualified_qty": 900})
    assert bad.status_code == 422
    assert bad.json()["kind"] == "invalid"

    # 缺字段由 pydantic 拦住
    assert wx_client.post("/api/daily/draft", json={"date": "2026-12-02"}).status_code == 422
