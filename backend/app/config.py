"""从环境变量和 .env 文件加载应用配置。"""

from pathlib import Path

from cryptography.fernet import Fernet
from pydantic import Field, model_validator
from pydantic_settings import BaseSettings

from app._isolated_settings import current as _isolated_settings

# 开发用弱密钥占位；生产环境必须覆盖，否则令牌可被任何人伪造。
WEAK_JWT_SECRET = "dev-secret-change-in-production"
MIN_PRODUCTION_JWT_SECRET_BYTES = 32


class Settings(BaseSettings):
    """应用运行所需的集中配置。

    字段说明:
    DATABASE_URL_ASYNC / DATABASE_URL_SYNC: FastAPI 和 Celery 分别使用的数据库连接。
    REDIS_URL: Celery 消息队列和结果后端地址。
    MINERU_*: OCR 解析服务地址、令牌、轮询间隔和超时配置。
    STORAGE_ROOT: 上传文件和解析产物的本地存储根目录。
    LLM_*: 默认大模型接口和各业务角色的模型参数。
    JWT_*: 当前简化鉴权使用的令牌签名配置。
    CORS_ORIGINS: 允许访问后端接口的前端来源。
    """
    def __init__(self, **values):
        isolated = _isolated_settings()
        if isolated is not None:
            # Before BaseSettings constructs its dotenv source, not after the
            # module-level settings singleton has already read daily config.
            if values:
                raise RuntimeError("TEST_BOOTSTRAP_CONFIG_OVERRIDE")
            super().__init__(_env_file=None, **dict(isolated))
        else:
            super().__init__(**values)

    @classmethod
    def settings_customise_sources(
        cls, settings_cls, init_settings, env_settings, dotenv_settings, file_secret_settings
    ):
        """隔离引导已启用时只保留 init_settings，忽略环境变量与 dotenv，避免回退到宿主配置。"""
        if _isolated_settings() is not None:
            return (init_settings,)
        return super().settings_customise_sources(
            settings_cls, init_settings, env_settings, dotenv_settings, file_secret_settings
        )


    # 数据库连接：FastAPI 使用异步连接，Celery 任务使用同步连接。
    POSTGRES_USER: str = "postgres"
    POSTGRES_PASSWORD: str = Field(default="postgres", repr=False)
    POSTGRES_DB: str = "questionbank"
    DATABASE_URL_ASYNC: str = "postgresql+asyncpg://postgres:postgres@localhost:5432/questionbank"
    DATABASE_URL_SYNC: str = "postgresql+psycopg2://postgres:postgres@localhost:5432/questionbank"
    # 与 DEBUG 解耦，避免开发模式下全量 SQL 刷盘导致 GB 级日志膨胀；排查 SQL 时显式开启。
    SQLALCHEMY_ECHO: bool = False

    # Redis 用于 Celery 队列和任务状态通信。
    REDIS_URL: str = "redis://localhost:6379/0"

    # 本机开发的显式鉴权旁路；保持字符串以确保只有严格值 "1" 才开启。
    AUTH_BYPASS_FOR_TEST: str = "0"
    # Empty disables browser sessions. HTTP requires an explicit loopback-only opt-in.
    BROWSER_AUTH_ORIGIN: str = ""
    BROWSER_AUTH_ALLOW_LOCAL_HTTP: bool = False
    # Base64url of 32 independently generated random bytes; never reuse JWT_SECRET.
    BROWSER_AUTH_FAMILY_KEY: str = Field(default="", repr=False)

    # MinerU 负责把上传资料解析成 Markdown、页面图片和结构化块。
    MINERU_BASE_URL: str = "https://mineru.net"
    MINERU_TOKEN: str = ""
    MINERU_MODEL_VERSION: str = "vlm"
    MINERU_POLL_INTERVAL: int = 10  # 轮询间隔，单位秒。
    MINERU_POLL_TIMEOUT: int = 300  # 单文件轮询超时，默认 5 分钟。
    # 新版整卷 MinerU 双审核入口默认关闭；只影响显式 mineru-region-v1，不改变旧任务。
    MINERU_REGION_ENABLED: bool = False
    # 临时双路识别对照：开启后新建的 PDF/组卷网导入只做 A/B 识别评估，不进入题库。
    RECOGNITION_EVAL_ENABLED: bool = False
    # 组卷网逐题解析版使用的服务器私有 Cookie。不提供配置 API，文件必须是 0600。
    ZJW_COOKIE_FILE: str = Field(default="", repr=False)
    ZJW_COOKIE_OWNER_ID: str = ""
    # 后台定时自动巡检本机组卷网登录态；默认关闭，仅在管理员点击「立即检测」时按需探测。
    ZJW_COOKIE_AUTO_CHECK_ENABLED: bool = False
    # 失效/临期按需调用本机持久化浏览器与凭据半自动续登；默认关闭，遇验证码立即停止。
    ZJW_COOKIE_AUTO_RENEW_ENABLED: bool = False
    ZJW_CREDENTIALS_FILE: str = Field(default="", repr=False)
    ZJW_BROWSER_PROFILE_DIR: str = Field(default="", repr=False)
    # 须大于定时巡检间隔（2 小时），否则两次巡检之间可能直接过期。
    ZJW_COOKIE_RENEW_LEAD_MINUTES: int = Field(default=180, ge=0, le=720)
    # 仅在新建组卷网解析版时冻结，默认关闭供隔离对照。
    ZJW_ENABLE_AUDIT_CONTRACT: bool = False
    ZJW_ENABLE_READY_PIPELINE: bool = False
    ZJW_ENABLE_LOCATOR_OVERLAP: bool = False
    ZJW_ENABLE_NOTES_CONTRACT: bool = False
    MINERU_MAX_SUBMITS: int = 3  # 新建任务时冻结的上传预占上限，运行中不再动态改历史任务。
    MINERU_MAX_POLLS: int = 6  # 新建任务时冻结的 poll_result 启动次数，不是单次轮询内部的 HTTP 次数。

    # 文件存储和上传限制。
    STORAGE_ROOT: Path = Path("storage")
    IMPORT_STORAGE_RECONCILE_GRACE_SECONDS: int = 3600
    MAX_FILE_SIZE_MB: int = 100
    MAX_PAGES: int = Field(default=40, ge=1, le=40, description="上传页数只能收紧，不能超过共享硬上限40页")

    # 文档转 PDF 配置，主要用于 DOCX 导入前置转换。
    LIBREOFFICE_PATH: str = ""
    DOCX_CONVERSION_TIMEOUT: int = 120

    # 大模型共享默认配置；没有单独配置的业务角色会继承这些值。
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
    # 导入切题 LLM 开关；默认关闭，避免未明确配置时触发额外模型调用。
    LLM_IMPORT_SPLIT_ENABLED: bool = False
    LLM_SPLIT_JOB_UNITS: int = Field(default=100_000, ge=1, le=100_000)
    LLM_SPLIT_BATCH_UNITS: int = Field(default=300_000, ge=1, le=300_000)
    LLM_SPLIT_ACTOR_DAILY_UNITS: int = Field(default=500_000, ge=1, le=500_000)
    LLM_SPLIT_GLOBAL_DAILY_UNITS: int = Field(default=2_000_000, ge=1, le=2_000_000)
    LLM_SPLIT_JOB_RUNTIME_MS: int = Field(default=900_000, ge=1, le=900_000)
    MODEL_HUB_SPLIT_REDIS_URL: str = Field(default="", repr=False)
    MODEL_HUB_SPLIT_REDIS_PREFIX: str = "math-agent"
    # 旧环境变量兼容入口（已弃用）：仅在新开关未显式设置时作为回退。
    LLM_SPLIT_ROUTER_ENABLED: bool = False
    LLM_CLASSIFICATION_BATCH_SIZE: int = 4
    LLM_CLASSIFICATION_MAX_CONCURRENCY: int = 3
    LLM_CLASSIFICATION_BATCH_MAX_PROMPT_CHARS: int = 24000

    # 发布后自动初加工独立启用，手动发起初加工不依赖此开关。
    QUESTION_PROCESSING_AUTO_ON_PUBLISH: bool = False

    # 题目元数据分析：首版默认关闭。下列限额是待实测调整的安全默认值，不是性能承诺。
    TEXTBOOK_MODEL_BINDING_ID: str = ""
    TEXTBOOK_CONTENTS_SOURCE_DIR: Path | None = None
    TEXTBOOK_AUTO_LINK_ON_PUBLISH: bool = False
    TEXTBOOK_DAILY_MODEL_CALL_LIMIT: int = Field(default=0, ge=0, le=10000)

    METADATA_ANALYSIS_ENABLED: bool = False
    METADATA_MAX_CALLS_PER_RUN: int = Field(default=4, ge=1, le=20)
    METADATA_RUN_DEADLINE_SECONDS: int = Field(default=180, ge=10, le=3600)
    METADATA_GLOBAL_CONCURRENCY: int = Field(default=2, ge=1, le=20)
    METADATA_BATCH_LIMIT: int = Field(default=20, ge=1, le=100)
    # 目录注入上限：超过时明确失败，不静默截断（实际生效值还受绑定 max_input_chars 约束）。
    METADATA_CATALOG_CONTEXT_LIMIT_CHARS: int = Field(default=64000, ge=1000, le=200000)
    # 元数据分析接受的单张附图上限；只接受 png/jpeg/webp。
    METADATA_IMAGE_MAX_BYTES: int = Field(default=8 * 1024 * 1024, ge=1024, le=33554432)

    # 模型服务 API Key 的 Fernet 主密钥；开发环境可暂不配置。
    MODEL_SECRET_ENCRYPTION_KEY: str = ""
    MODEL_SECRET_PREVIOUS_ENCRYPTION_KEYS: list[str] = Field(default_factory=list)
    # 完整 A 阶段完成前关闭新的模型中心写入 API；读取仍走显式用途控制。
    MODEL_HUB_ENABLED: bool = False
    # 部署方登记内网服务；API 只能选择 target_id，不能覆盖 URL、端口或网络。
    MATH_AGENT_INTRANET_ALLOWLIST: list[dict] = Field(default_factory=list, repr=False)
    MODEL_PROVIDER_CONNECTION_MAX_AGE_SECONDS: float = Field(default=60, gt=0, le=60)
    # 生产模型出站跨进程并发限流（按服务商与重型用途双维度原子占槽；0 表示关闭对应维度）。
    LLM_OUTBOUND_PROVIDER_MAX_CONCURRENCY: int = Field(default=12, ge=0, le=128)
    LLM_OUTBOUND_LAYOUT_MAX_CONCURRENCY: int = Field(default=3, ge=0, le=64)
    LLM_OUTBOUND_LIMITER_REDIS_PREFIX: str = "math-agent:llm-outbound"
    LLM_OUTBOUND_LIMITER_REDIS_TIMEOUT_SECONDS: float = Field(default=0.5, gt=0, le=5.0)
    LLM_OUTBOUND_LIMITER_POLL_INTERVAL_SECONDS: float = Field(default=0.25, gt=0, le=5.0)
    # 大 PDF 分页滑窗版面定位：小卷保持单次整卷定位，大卷按页均衡切窗并传递只读前序索引。
    LLM_LAYOUT_WINDOW_ENABLED: bool = True
    LLM_LAYOUT_WINDOW_TRIGGER_PAGES: int = Field(default=10, ge=2, le=40)
    LLM_LAYOUT_WINDOW_TRIGGER_BLOCKS: int = Field(default=160, ge=20, le=600)
    LLM_LAYOUT_WINDOW_MAX_PAGES: int = Field(default=8, ge=2, le=20)
    LLM_LAYOUT_WINDOW_MAX_BLOCKS: int = Field(default=140, ge=20, le=300)
    # 模型诊断走独立 Redis key namespace；测试专用 URL 仅允许 loopback 的 DB 14。
    MODEL_HUB_DIAGNOSTIC_REDIS_URL: str = Field(default="", repr=False)
    MODEL_HUB_TEST_REDIS_URL: str = Field(default="", repr=False)
    MODEL_HUB_DIAGNOSTIC_REDIS_PREFIX: str = "math-agent:diagnostic"
    MODEL_HUB_DIAGNOSTIC_REDIS_TIMEOUT_SECONDS: float = Field(
        default=0.5, gt=0, le=5
    )
    MODEL_HUB_DIAGNOSTIC_MAX_CONCURRENT: int = Field(default=3, ge=1, le=100)
    MODEL_HUB_DIAGNOSTIC_ACTOR_PER_MINUTE: int = Field(default=20, ge=1, le=10_000)
    MODEL_HUB_DIAGNOSTIC_IP_PER_MINUTE: int = Field(default=20, ge=1, le=10_000)
    MODEL_HUB_DIAGNOSTIC_ACTOR_DAILY_UNITS: int = Field(
        default=100_000, ge=1, le=10_000_000
    )
    MODEL_HUB_DIAGNOSTIC_GLOBAL_DAILY_UNITS: int = Field(
        default=500_000, ge=1, le=100_000_000
    )
    MODEL_HUB_DIAGNOSTIC_PROBE_DEADLINE_SECONDS: int = Field(
        default=10, ge=1, le=30
    )
    MODEL_HUB_TRUSTED_PROXY_CIDRS: list[str] = Field(default_factory=list)

    # Only a separately authenticated maintenance worker may purge audit data.

    # 分析角色：用于首轮结构化分析；接口地址留空时继承共享 LLM 配置。
    # 数值类覆盖项为 None 时也继承共享配置。
    LLM_ANALYZER_API_URL: str = ""
    LLM_ANALYZER_API_KEY: str = ""
    LLM_ANALYZER_MODEL: str = ""
    LLM_ANALYZER_TEMPERATURE: float | None = None
    LLM_ANALYZER_MAX_TOKENS: int | None = None
    LLM_ANALYZER_TIMEOUT: int | None = None
    LLM_ANALYZER_MAX_ATTEMPTS: int | None = None
    SILICONFLOW_API_KEY: str = Field(default="", repr=False)
    # 临时向量绑定初始化使用的硅基流动 embedding 接口地址（完整 base URL）。
    SILICONFLOW_API_URL: str = "https://api.siliconflow.cn/v1"

    # 复核角色：用于分类复核和冲突检测。
    LLM_AUDITOR_API_URL: str = ""
    LLM_AUDITOR_API_KEY: str = ""
    LLM_AUDITOR_MODEL: str = ""
    LLM_AUDITOR_TEMPERATURE: float | None = None
    LLM_AUDITOR_MAX_TOKENS: int | None = None
    LLM_AUDITOR_TIMEOUT: int | None = None
    LLM_AUDITOR_MAX_ATTEMPTS: int | None = None

    # 当前版本的简化令牌签名配置。
    JWT_SECRET: str = WEAK_JWT_SECRET
    JWT_ALGORITHM: str = "HS256"

    # 应用元信息和跨域来源。
    APP_NAME: str = "QuestionBank MVP"
    # 运行环境标识；仅当显式设为 "production" 才按生产环境收紧安全校验。
    # 默认 development，避免忘设时把开发默认值误当生产处理或反过来放行。
    ENV: str = "development"
    DEBUG: bool = True
    CORS_ORIGINS: list[str] = [
        "http://localhost:3000",
        "http://127.0.0.1:3000",
    ]  # Next.js 本地开发地址。

    model_config = {
        "env_file": ".env",
        "env_file_encoding": "utf-8",
    }


    @model_validator(mode="after")
    def _reject_weak_jwt_secret(self) -> "Settings":
        """生产环境拒绝启动在弱默认 JWT 密钥上。

        返回:
            校验通过后的配置实例。

        异常:
            ValueError: 生产环境仍使用开发用弱默认密钥。
        """

        from app.clients.provider_targets import validate_deployment_targets

        try:
            validate_deployment_targets(self.MATH_AGENT_INTRANET_ALLOWLIST)
        except (ValueError, TypeError):
            raise ValueError("Invalid MATH_AGENT_INTRANET_ALLOWLIST configuration") from None

        # 只认显式的 ENV=production，不再搭 DEBUG 便车：DEBUG 默认 True 时
        # 生产忘设会静默放行弱密钥，而独立标识默认非生产、需显式声明才收紧。
        is_production = self.ENV.strip().lower() == "production"
        jwt_secret = self.JWT_SECRET.strip()
        if is_production and (
            self.JWT_SECRET == WEAK_JWT_SECRET
            or len(jwt_secret.encode("utf-8")) < MIN_PRODUCTION_JWT_SECRET_BYTES
        ):
            raise ValueError(
                "JWT_SECRET must contain at least 32 bytes of non-whitespace "
                "secret material before running in production."
            )
        if is_production and not self.MODEL_SECRET_ENCRYPTION_KEY.strip():
            raise ValueError(
                "MODEL_SECRET_ENCRYPTION_KEY must be configured before running "
                "in production."
            )
        if self.MODEL_SECRET_ENCRYPTION_KEY.strip():
            try:
                Fernet(self.MODEL_SECRET_ENCRYPTION_KEY.encode())
            except (TypeError, ValueError) as exc:
                raise ValueError(
                    "MODEL_SECRET_ENCRYPTION_KEY must be a valid Fernet key"
                ) from exc
        for previous_key in self.MODEL_SECRET_PREVIOUS_ENCRYPTION_KEYS:
            try:
                Fernet(previous_key.encode())
            except (AttributeError, TypeError, ValueError) as exc:
                raise ValueError(
                    "MODEL_SECRET_PREVIOUS_ENCRYPTION_KEYS must contain only "
                    "valid Fernet keys"
                ) from exc
        return self


settings = Settings()
