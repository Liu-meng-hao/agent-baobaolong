"""模型目录与用途槽位。

设计
----
1. `config/models.yaml` 声明 catalog（展示名、用途建议）与 slots（哪个模型干哪件事）。
2. 启动时调第三方 `/models` 端点做**运行时发现**：端点决定「能不能用」，
   catalog 决定「怎么展示」；端点不可达时退回 catalog。
   发现结果按 `DISCOVERY_TTL` 缓存，避免每次请求都吃一次网络超时。
3. 代码里只引用槽位名（primary / router / verifier / fallback），
   不写死模型 id，换模型只改配置。
4. 用户在页面 / CLI 选的 primary 落 `var/model_state.json`，重启仍生效。
   优先级：yaml slots < `.env` 的 LLM_MODEL < 用户选择（持久化）。
   要回到 .env，用 `agentctl model reset`。

为什么缓存用 `time.monotonic()`
------------------------------
它是「进程内计时器」，不是业务时点，不参与任何报表计算，
因此不受 `tests/test_no_wallclock.py` 的禁令影响（那条禁令针对的是墙上时钟）。
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from core.config import Settings, get_settings
from core.logging import get_logger

log = get_logger("llm")

# 端点发现结果的缓存时长（秒）。失败也缓存，避免端点不可达时每个请求都等 15 秒。
DISCOVERY_TTL = 300.0


@dataclass
class ModelInfo:
    id: str
    label: str = ""
    tier: str = "unknown"
    note: str = ""
    strengths: list[str] = field(default_factory=list)
    available: bool = True

    def __post_init__(self) -> None:
        if not self.label:
            self.label = self.id


class ModelRegistry:
    """模型目录 + 槽位解析 + 客户端构造。"""

    def __init__(self, settings: Settings | None = None, state_path: Path | None = None) -> None:
        self._settings = settings or get_settings()
        self._state_path = (
            Path(state_path) if state_path else self._settings.root / "var" / "model_state.json"
        )
        self._catalog: list[ModelInfo] = []
        self._slots: dict[str, str] = {}
        self._discovered: list[str] = []
        self._discovered_at: float | None = None
        self._load()

    # ---------- 加载 ----------

    def _load(self) -> None:
        path: Path = self._settings.models_file
        data: dict[str, Any] = {}
        if path.exists():
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}

        for item in data.get("catalog", []) or []:
            if not item.get("id"):
                continue
            self._catalog.append(
                ModelInfo(
                    id=item["id"],
                    label=item.get("label", ""),
                    tier=item.get("tier", "unknown"),
                    note=item.get("note", ""),
                    strengths=list(item.get("strengths", []) or []),
                )
            )

        self._slots = dict(data.get("slots", {}) or {})

        # .env 的 LLM_MODEL 优先于 yaml 的 slots.primary（便于现场临时切换）
        if self._settings.llm_model:
            self._slots["primary"] = self._settings.llm_model

        # 用户在页面 / CLI 的选择优先于 .env：显式点过就以它为准，重启不丢
        persisted = self._read_state().get("primary")
        if persisted:
            self._slots["primary"] = persisted

    # ---------- 选择的持久化 ----------

    def _read_state(self) -> dict[str, Any]:
        try:
            if self._state_path.exists():
                return json.loads(self._state_path.read_text(encoding="utf-8")) or {}
        except (OSError, json.JSONDecodeError) as exc:
            log.warning("model.state.unreadable", error=str(exc), path=str(self._state_path))
        return {}

    def _write_state(self, state: dict[str, Any]) -> None:
        try:
            self._state_path.parent.mkdir(parents=True, exist_ok=True)
            self._state_path.write_text(
                json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except OSError as exc:
            # 写不进去只影响「重启后还记得」，不该让切换动作失败
            log.warning("model.state.write_failed", error=str(exc), path=str(self._state_path))

    # ---------- 发现 ----------

    def discover(self, timeout: float = 15.0, *, force: bool = False) -> list[ModelInfo]:
        """调第三方 `/models` 端点，标记真实可用性。失败不抛异常。

        `force=False` 时命中缓存直接返回；缓存时长见 `DISCOVERY_TTL`。
        """
        if not force and self._discovered_at is not None:
            if (time.monotonic() - self._discovered_at) < DISCOVERY_TTL:
                return self.list_models()

        base = self._settings.llm_base_url.rstrip("/")
        key = self._settings.llm_api_key
        if not (base and key):
            log.warning("model.discover.skipped", reason="缺少 base_url 或 api_key")
            return self.list_models()

        # 先盖时间戳：无论成败都在 TTL 内不再重试，否则端点挂掉会拖慢每个请求
        self._discovered_at = time.monotonic()

        req = urllib.request.Request(
            f"{base}/models",
            headers={"Authorization": f"Bearer {key}", "Accept": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
            log.warning("model.discover.failed", error=str(exc), fallback="use_catalog")
            return self.list_models()

        ids = [m.get("id") for m in payload.get("data", []) if m.get("id")]
        self._discovered = ids

        known = {m.id for m in self._catalog}
        for mid in ids:
            if mid not in known:
                # 端点有、catalog 没有 → 自动补进目录（展示名用 id）
                self._catalog.append(ModelInfo(id=mid, label=mid, tier="discovered"))

        for m in self._catalog:
            m.available = (m.id in ids) if ids else True

        log.info("model.discover.ok", count=len(ids), models=ids)
        return self.list_models()

    # ---------- 查询 ----------

    def list_models(self) -> list[ModelInfo]:
        return list(self._catalog)

    def available_models(self) -> list[ModelInfo]:
        return [m for m in self._catalog if m.available]

    @property
    def slots(self) -> dict[str, str]:
        return dict(self._slots)

    def resolve(self, slot: str = "primary") -> str:
        """槽位 → 模型 id。槽位缺失时退回 primary，再退回 .env 的 LLM_MODEL。"""
        model_id = self._slots.get(slot) or self._slots.get("primary") or self._settings.llm_model
        if not model_id:
            raise RuntimeError(f"槽位 {slot!r} 无可用模型，请检查 config/models.yaml 与 .env")
        return model_id

    def set_primary(self, model_id: str, *, actor: str = "", persist: bool = True) -> str:
        """切换主模型（页面下拉 / CLI 调用）。返回切换前的模型 id，供调用方审计。

        `persist=True` 时写入 `var/model_state.json`，重启后仍是这个模型。
        """
        known = {m.id for m in self._catalog}
        if known and model_id not in known:
            raise ValueError(f"未知模型 {model_id!r}，可选：{sorted(known)}")

        before = self._slots.get("primary", "")
        self._slots["primary"] = model_id
        if persist:
            self._write_state({"primary": model_id, "updated_by": actor})
        log.info("model.primary.changed", model=model_id, before=before, actor=actor)
        return before

    def clear_persisted(self) -> str:
        """删除持久化选择，回退到 `.env` 的 LLM_MODEL。返回回退后的模型 id。"""
        before = self._slots.get("primary", "")
        try:
            self._state_path.unlink(missing_ok=True)
        except OSError as exc:
            log.warning("model.state.clear_failed", error=str(exc), path=str(self._state_path))
        self._slots["primary"] = self._settings.llm_model or before
        log.info("model.primary.reset", model=self._slots["primary"], before=before)
        return self._slots["primary"]

    @property
    def state_path(self) -> Path:
        return self._state_path

    # ---------- 客户端 ----------

    def get_llm(self, slot: str = "primary", **kwargs: Any) -> Any:
        """按槽位构造 ChatOpenAI（OpenAI 兼容协议）。"""
        from langchain_openai import ChatOpenAI

        model_id = self.resolve(slot)
        params: dict[str, Any] = {
            "model": model_id,
            "base_url": self._settings.llm_base_url,
            "api_key": self._settings.llm_api_key,
            "temperature": 0,
            "timeout": 60,
            "max_retries": 2,
        }
        params.update(kwargs)
        ov = _load_override()
        if ov:
            if ov.get("base_url"):
                params["base_url"] = ov["base_url"]
            if ov.get("api_key"):
                params["api_key"] = ov["api_key"]
            if ov.get("model"):
                params["model"] = ov["model"]
        return ChatOpenAI(**params)


def _load_override() -> dict:
    """用户在前端「设置」里自配的模型端点(var/llm_override.json),优先于 .env。"""
    import json

    from core.config import get_settings

    p = Path(get_settings().root) / "var" / "llm_override.json"
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


_registry: ModelRegistry | None = None


def get_registry() -> ModelRegistry:
    global _registry
    if _registry is None:
        _registry = ModelRegistry()
    return _registry
