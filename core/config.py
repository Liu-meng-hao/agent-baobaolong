"""配置与路径。

原则：所有可变量都从环境变量来，代码里不出现硬编码的路径、密钥、模型名。
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    """从 .env 读取的运行时配置。

    字段名与 .env 的键一一对应（大小写不敏感）。
    """

    model_config = SettingsConfigDict(
        env_file=str(ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # ---- 模型接入（第三方 OpenAI 兼容）----
    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_model: str = "deepseek-v4-pro"

    # ---- 业务时钟 ----
    business_now: str = ""

    # ---- 领域包 ----
    pack: str = "default"

    # ---- 存储 ----
    db_path: str = "./var/agent.db"

    # ---- 派生路径 ----
    @property
    def root(self) -> Path:
        return ROOT

    @property
    def config_dir(self) -> Path:
        return ROOT / "config"

    @property
    def packs_dir(self) -> Path:
        return ROOT / "packs"

    @property
    def pack_dir(self) -> Path:
        """当前领域包目录。"""
        return self.packs_dir / self.pack

    @property
    def models_file(self) -> Path:
        return self.config_dir / "models.yaml"

    @property
    def db_file(self) -> Path:
        path = Path(self.db_path)
        if not path.is_absolute():
            path = ROOT / path
        return path

    @property
    def has_llm_credentials(self) -> bool:
        """是否配好了可用的模型凭据（用于冒烟用例的 skip 判定）。"""
        return bool(self.llm_base_url and self.llm_api_key and self.llm_model)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
