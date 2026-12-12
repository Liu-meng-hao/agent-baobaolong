"""模型选择：持久化、优先级、端点发现缓存。

这一层要守的三件事：
1. **选择要活过重启**——不能只改进程内存（原实现的最大问题）；
2. **优先级明确**——yaml < .env 的 LLM_MODEL < 用户显式选择；
3. **发现结果要缓存**——端点不可达时不能把每个请求都拖 15 秒。
"""

from __future__ import annotations

import json

import pytest

from core.config import Settings
from core.llm import DISCOVERY_TTL, ModelRegistry

IDS = ["deepseek-v4-pro", "deepseek-v4.1-flash", "deepseek-v4-flash"]


def _settings() -> Settings:
    """不依赖 .env 的设置：base_url / api_key 给假值，只测逻辑。"""
    return Settings(llm_base_url="http://fake.local/v1", llm_api_key="test-key")


# ============ 持久化 ============


def test_selection_survives_restart(tmp_path):
    state = tmp_path / "model_state.json"
    reg = ModelRegistry(_settings(), state_path=state)
    before = reg.resolve("primary")

    reg.set_primary("deepseek-v4-flash", actor="tester")
    assert state.exists()

    # 新实例 = 重启：选择要还在
    again = ModelRegistry(_settings(), state_path=state)
    assert again.resolve("primary") == "deepseek-v4-flash"
    assert again.resolve("primary") != before
    assert json.loads(state.read_text(encoding="utf-8"))["primary"] == "deepseek-v4-flash"


def test_persisted_overrides_env(tmp_path):
    """页面点过就以用户为准，否则改 .env 会被静默覆盖一半、留一半。"""
    state = tmp_path / "model_state.json"
    state.write_text(json.dumps({"primary": "deepseek-v4.1-flash"}), encoding="utf-8")
    reg = ModelRegistry(_settings(), state_path=state)
    assert reg.resolve("primary") == "deepseek-v4.1-flash"
    # 其他槽位不受影响
    assert reg.resolve("router") == "deepseek-v4.1-flash"


def test_reset_falls_back_to_env(tmp_path):
    state = tmp_path / "model_state.json"
    reg = ModelRegistry(_settings(), state_path=state)
    reg.set_primary("deepseek-v4-flash")
    assert state.exists()

    reg.clear_persisted()
    assert not state.exists()
    assert reg.resolve("primary") == _settings().llm_model


def test_unknown_model_rejected(tmp_path):
    reg = ModelRegistry(_settings(), state_path=tmp_path / "s.json")
    with pytest.raises(ValueError, match="未知模型"):
        reg.set_primary("gpt-does-not-exist")


def test_set_primary_returns_previous(tmp_path):
    reg = ModelRegistry(_settings(), state_path=tmp_path / "s.json")
    before = reg.resolve("primary")
    assert reg.set_primary("deepseek-v4-flash") == before


# ============ 发现缓存 ============


class _FakeResponse:
    def __init__(self, ids: list[str]) -> None:
        self._body = json.dumps({"data": [{"id": i} for i in ids]}).encode("utf-8")

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *exc: object) -> bool:
        return False


def test_discovery_is_cached(monkeypatch, tmp_path):
    calls: list[str] = []

    def fake_urlopen(req, timeout=15.0):  # noqa: ANN001, ARG001
        calls.append(req.full_url)
        return _FakeResponse(IDS)

    monkeypatch.setattr("core.llm.urllib.request.urlopen", fake_urlopen)
    reg = ModelRegistry(_settings(), state_path=tmp_path / "s.json")

    reg.discover()
    reg.discover()
    assert len(calls) == 1, "TTL 内第二次 discover 不应再打端点"

    reg.discover(force=True)
    assert len(calls) == 2, "force=True 必须绕过缓存"

    assert all(m.available for m in reg.list_models())
    assert DISCOVERY_TTL > 0


def test_discovery_failure_is_cached_too(monkeypatch, tmp_path):
    """端点挂掉时也要缓存失败，否则每个请求都要等一次超时。"""
    calls: list[str] = []

    def boom(req, timeout=15.0):  # noqa: ANN001, ARG001
        calls.append(req.full_url)
        raise OSError("network down")

    monkeypatch.setattr("core.llm.urllib.request.urlopen", boom)
    reg = ModelRegistry(_settings(), state_path=tmp_path / "s.json")

    assert reg.discover()            # 失败也要返回 catalog
    assert reg.discover()
    assert len(calls) == 1
