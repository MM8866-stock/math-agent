"""浏览器 E2E 的元数据种子：发布目录/规则种子、写入假模型绑定并建一道可分析的题。

只在 `E2E_METADATA_ANALYSIS=1` 且 `ENV=testing` 时由 `tests/e2e_setup.py` 调用，
目标库必须正好是本机 `questionbank_e2e`。目录发布走显式命令
`scripts/initialize_question_metadata.py`（应用启动不会自动发布），
假模型凭证使用测试占位值，不读取也不引用任何真实密钥。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import uuid
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

E2E_DATABASE_NAME = "questionbank_e2e"
CATALOG_VERSION_KEY = "hs_math_v1"
RUBRIC_VERSION_KEY = "hs_math_rubric_v1"
COURSE_SCOPE = "hs_required"
FAKE_MODEL_NAME = "e2e-fake-model"
OPERATOR_ID = uuid.UUID("00000000-0000-0000-0000-0000000000aa")
SEED_FILE_NAME = "metadata-e2e-seed.json"


def _require_local_e2e_database(database_url: URL) -> None:
    if database_url.get_backend_name() != "postgresql":
        raise RuntimeError("metadata E2E seed requires a PostgreSQL URL")
    if database_url.host not in {"localhost", "127.0.0.1", "::1"}:
        raise RuntimeError("metadata E2E seed requires a local database host")
    if database_url.database != E2E_DATABASE_NAME:
        raise RuntimeError(f"metadata E2E seed requires {E2E_DATABASE_NAME}")


def _require_fake_model_configuration() -> tuple[str, str]:
    base_url = os.environ.get("E2E_METADATA_FAKE_MODEL_BASE_URL", "").strip()
    if not base_url.startswith("http://127.0.0.1:") and not base_url.startswith("http://localhost:"):
        raise RuntimeError("E2E_METADATA_FAKE_MODEL_BASE_URL must be a local http URL")
    api_key = os.environ.get("E2E_METADATA_FAKE_MODEL_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("E2E_METADATA_FAKE_MODEL_API_KEY must be configured")
    if not os.environ.get("MODEL_SECRET_ENCRYPTION_KEY", "").strip():
        raise RuntimeError("MODEL_SECRET_ENCRYPTION_KEY must hold the E2E placeholder key")
    return base_url, api_key


def publish_seeds(database_url: URL) -> None:
    """显式调用初始化命令发布目录与规则种子（只针对测试库）。"""

    result = subprocess.run(
        [
            sys.executable,
            "scripts/initialize_question_metadata.py",
            "--publish-taxonomy",
            CATALOG_VERSION_KEY,
            "--publish-rubric",
            RUBRIC_VERSION_KEY,
            "--database-url",
            database_url.render_as_string(hide_password=False),
        ],
        cwd=str(BACKEND_ROOT),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(
            "metadata seed publishing failed: "
            f"{result.stdout.strip()} {result.stderr.strip()}".strip()
        )


def _seed_fake_model_bindings(session: Session, base_url: str, api_key: str) -> list[uuid.UUID]:
    from app.models import ModelProvider, ModelProviderRevision
    from app.models.model_binding import ModelBinding, ModelBindingStatus
    from app.services.secrets import encrypt_secret, mask_secret

    provider = ModelProvider(
        display_name=f"e2e-fake-metadata-provider-{uuid.uuid4().hex[:8]}",
        provider_type="openai_compatible",
        api_base_url=base_url,
        api_key_ciphertext=encrypt_secret(api_key),
        api_key_mask=mask_secret(api_key),
        is_enabled=True,
        version=1,
        created_by=OPERATOR_ID,
        updated_by=OPERATOR_ID,
    )
    session.add(provider)
    session.flush()

    revision = ModelProviderRevision(
        provider_id=provider.id,
        provider_version=provider.version,
        provider_type=provider.provider_type,
        api_base_url=base_url,
        api_key_ciphertext=encrypt_secret(api_key),
        api_key_mask=mask_secret(api_key),
        api_style="chat_completions",
        created_by=OPERATOR_ID,
    )
    session.add(revision)
    session.flush()

    binding_ids: list[uuid.UUID] = []
    for purpose in ("metadata_analyze", "metadata_review"):
        binding = ModelBinding(
            purpose=purpose,
            status=ModelBindingStatus.active,
            provider_id=provider.id,
            provider_revision_id=revision.id,
            model_name=FAKE_MODEL_NAME,
            parameters={"max_attempts": 1, "timeout_seconds": 30},
            config_version=1,
            is_enabled=True,
            created_by=OPERATOR_ID,
            updated_by=OPERATOR_ID,
        )
        session.add(binding)
        session.flush()
        binding_ids.append(binding.id)
    return binding_ids


def _seed_question(session: Session) -> uuid.UUID:
    from app.models import Question, QuestionQuality, QuestionType

    question = Question(
        question_type=QuestionType.subjective,
        stem_text="设集合 A={1,2}，B={2,3}，求 A∩B。",
        answer_text="{2}",
        solution_text="两集合公共元素为 2。",
        content_fingerprint=uuid.uuid4().hex.ljust(64, "0"),
        subject="math",
        stage="高一",
        quality_status=QuestionQuality.active,
    )
    session.add(question)
    session.flush()
    return question.id


def seed_metadata_e2e(database_url: URL) -> dict[str, object]:
    """发布种子并写入假模型绑定与题目，返回给 Playwright 读取的种子信息。"""

    if os.environ.get("ENV", "").strip().lower() != "testing":
        raise RuntimeError("metadata E2E seed requires ENV=testing")
    if os.environ.get("AUTH_BYPASS_FOR_TEST") != "1":
        raise RuntimeError("metadata E2E seed requires AUTH_BYPASS_FOR_TEST=1")
    _require_local_e2e_database(database_url)
    base_url, api_key = _require_fake_model_configuration()

    publish_seeds(database_url)

    engine = create_engine(database_url, poolclass=NullPool)
    try:
        session_factory = sessionmaker(bind=engine, expire_on_commit=False)
        with session_factory() as session:
            connected_database = session.execute(text("SELECT current_database()")).scalar_one()
            if connected_database != E2E_DATABASE_NAME:
                raise RuntimeError(f"Refusing to seed a database other than {E2E_DATABASE_NAME}")
            binding_ids = _seed_fake_model_bindings(session, base_url, api_key)
            question_id = _seed_question(session)
            session.commit()
    finally:
        engine.dispose()

    seed = {
        "question_id": str(question_id),
        "catalog_version_key": CATALOG_VERSION_KEY,
        "rubric_version_key": RUBRIC_VERSION_KEY,
        "course_scope": COURSE_SCOPE,
        "model_name": FAKE_MODEL_NAME,
        "binding_ids": [str(binding_id) for binding_id in binding_ids],
    }
    storage_root = os.environ.get("STORAGE_ROOT", "").strip()
    if storage_root:
        target = Path(storage_root) / SEED_FILE_NAME
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(seed, ensure_ascii=False, indent=2), encoding="utf-8")
    return seed
