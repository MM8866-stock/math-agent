"""Application configuration loaded from environment variables."""

from pathlib import Path
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    # --- Database (async for FastAPI, sync for Celery) ---
    DATABASE_URL_ASYNC: str = "postgresql+asyncpg://postgres:postgres@localhost:5432/questionbank"
    DATABASE_URL_SYNC: str = "postgresql+psycopg2://postgres:postgres@localhost:5432/questionbank"

    # --- Redis ---
    REDIS_URL: str = "redis://localhost:6379/0"

    # --- MinerU API ---
    MINERU_BASE_URL: str = "https://mineru.net"
    MINERU_TOKEN: str = ""
    MINERU_MODEL_VERSION: str = "vlm"
    MINERU_POLL_INTERVAL: int = 10  # seconds
    MINERU_POLL_TIMEOUT: int = 300  # 5 minutes per file

    # --- File storage ---
    STORAGE_ROOT: Path = Path("storage")
    MAX_FILE_SIZE_MB: int = 100
    MAX_PAGES: int = 200

    # --- Document conversion ---
    LIBREOFFICE_PATH: str = ""
    DOCX_CONVERSION_TIMEOUT: int = 120

    # --- LLM: shared defaults (used by any role that has no own endpoint) ---
    LLM_API_URL: str = ""
    LLM_API_KEY: str = ""
    LLM_MODEL: str = "gpt-5.5"
    LLM_TEMPERATURE: float = 0.1
    LLM_TIMEOUT: int = 120
    LLM_MAX_TOKENS: int = 12000
    LLM_MAX_ATTEMPTS: int = 3
    LLM_SPLIT_ROUTER_MODEL: str = "gpt-5.4-mini"
    LLM_SPLIT_MODEL: str = "gpt-5.4"
    LLM_CLASSIFICATION_MODEL: str = "gpt-5.5"
    LLM_SPLIT_ROUTER_ENABLED: bool = True
    LLM_CLASSIFICATION_BATCH_SIZE: int = 4
    LLM_CLASSIFICATION_MAX_CONCURRENCY: int = 3
    LLM_CLASSIFICATION_BATCH_MAX_PROMPT_CHARS: int = 24000

    # --- LLM role: analyzer (deepseek-v4-pro, 首轮结构化分析) ---
    # Leave LLM_ANALYZER_API_URL empty to fall back to the shared LLM_* config.
    # Numeric overrides left as None inherit the shared value.
    LLM_ANALYZER_API_URL: str = ""
    LLM_ANALYZER_API_KEY: str = ""
    LLM_ANALYZER_MODEL: str = ""
    LLM_ANALYZER_TEMPERATURE: float | None = None
    LLM_ANALYZER_MAX_TOKENS: int | None = None
    LLM_ANALYZER_TIMEOUT: int | None = None
    LLM_ANALYZER_MAX_ATTEMPTS: int | None = None

    # --- LLM role: auditor (gpt 本地反代, 复核 / 冲突检测) ---
    LLM_AUDITOR_API_URL: str = ""
    LLM_AUDITOR_API_KEY: str = ""
    LLM_AUDITOR_MODEL: str = ""
    LLM_AUDITOR_TEMPERATURE: float | None = None
    LLM_AUDITOR_MAX_TOKENS: int | None = None
    LLM_AUDITOR_TIMEOUT: int | None = None
    LLM_AUDITOR_MAX_ATTEMPTS: int | None = None

    # --- Auth (MVP: simple JWT) ---
    JWT_SECRET: str = "dev-secret-change-in-production"
    JWT_ALGORITHM: str = "HS256"

    # --- App ---
    APP_NAME: str = "QuestionBank MVP"
    DEBUG: bool = True
    CORS_ORIGINS: list[str] = [
        "http://localhost:3000",
        "http://127.0.0.1:3000",
    ]  # Next.js dev

    model_config = {"env_file": ".env", "env_file_encoding": "utf-8"}


settings = Settings()
