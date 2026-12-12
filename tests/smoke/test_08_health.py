"""冒烟 08：Web 服务可起，健康检查与时钟接口正常。

对应 docs/01 第 9 节第 8 条。

注意：P6 之后 `/health` 不再依赖会话（它是给探活用���），
时钟接口统一为 `POST /api/clock`（支持 hours/days 与 when 两种入参）。
"""

from __future__ import annotations

import pytest


def test_health_endpoint() -> None:
    pytest.importorskip("httpx", reason="TestClient 需要 httpx")
    from fastapi.testclient import TestClient

    from api.app import app

    r = TestClient(app).get("/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert "packages" in body


def test_clock_endpoints() -> None:
    pytest.importorskip("httpx", reason="TestClient 需要 httpx")
    from fastapi.testclient import TestClient

    from api.app import app

    client = TestClient(app)

    r = client.get("/api/clock")
    assert r.status_code == 200
    before = r.json()["now"]

    r2 = client.post("/api/clock", json={"hours": 8})
    assert r2.status_code == 200
    after = r2.json()["now"]
    assert after != before


def test_index_page_renders() -> None:
    pytest.importorskip("httpx", reason="TestClient 需要 httpx")
    from fastapi.testclient import TestClient

    from api.app import app

    r = TestClient(app).get("/")
    assert r.status_code == 200
    # 根路由现为正式模块化前端(旧 htmx 界面在 /legacy)
    assert "src/main.js" in r.text
    assert "万新电气" in r.text


def test_models_endpoint_shape() -> None:
    pytest.importorskip("httpx", reason="TestClient 需要 httpx")
    from fastapi.testclient import TestClient

    from api.app import app

    r = TestClient(app).get("/api/models?discover=false")
    assert r.status_code == 200
    body = r.json()
    assert "slots" in body and "models" in body
    assert isinstance(body["models"], list)