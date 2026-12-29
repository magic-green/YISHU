"""忆述 · 全局配置。

所有敏感配置都通过环境变量或项目根目录的 `.env` 注入，
仓库内不包含任何真实密钥、账号或域名。
"""
import os
from pathlib import Path
from typing import Optional

from pydantic_settings import BaseSettings, SettingsConfigDict

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_DATA_DIR = Path(os.getenv("YISHU_DATA_DIR", str(_PROJECT_ROOT / "data")))
_DATA_DIR.mkdir(parents=True, exist_ok=True)
_DB_FILE = _DATA_DIR / "yishu.db"


class Settings(BaseSettings):
    """应用配置中心。"""

    # 基础信息
    APP_NAME: str = "忆述 YISHU"
    APP_VERSION: str = "1.0.0"
    DEBUG: bool = False

    # 数据库（默认 SQLite，位于 data/yishu.db；可用 DATABASE_URL 覆盖）
    DATABASE_URL: str = f"sqlite+aiosqlite:///{_DB_FILE}"

    # 管理端 JWT 签名密钥（请务必在部署时通过环境变量替换）
    SECRET_KEY: str = "replace-this-secret-in-production"

    # LLM 配置（OpenAI 兼容接口；默认 DeepSeek）
    LLM_API_BASE: str = "https://api.deepseek.com/v1"
    LLM_API_KEY: str = ""
    LLM_MODEL: str = "deepseek-chat"

    # 成文 / 抽取可指定独立模型；留空则复用上面的默认 LLM
    MEMOIR_LLM_API_BASE: Optional[str] = None
    MEMOIR_LLM_API_KEY: Optional[str] = None
    MEMOIR_LLM_MODEL: Optional[str] = None

    # 语音识别（云端兜底）
    DASHSCOPE_API_KEY: str = ""

    # Vosk 离线识别模型路径（可选）
    VOSK_MODEL_DE: str = ""

    model_config = SettingsConfigDict(
        env_file=str(_PROJECT_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )


settings = Settings()
