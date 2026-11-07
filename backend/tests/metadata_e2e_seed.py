"""Closed metadata seed compatibility entry; it never connects, publishes, or writes.

A same-name database, URL, or environment flag cannot authorize the old metadata
seed/reset path. A future owned metadata lifecycle needs a separate integration;
ordinary browser authentication setup does not call this module.
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, NoReturn

if TYPE_CHECKING:
    from sqlalchemy.engine import URL
    from sqlalchemy.orm import Session

BACKEND_ROOT = Path(__file__).resolve().parents[1]
E2E_DATABASE_NAME = "questionbank_e2e"
CATALOG_VERSION_KEY = "hs_math_v1"
RUBRIC_VERSION_KEY = "hs_math_rubric_v1"
COURSE_SCOPE = "hs_required"
FAKE_MODEL_NAME = "e2e-fake-model"
OPERATOR_ID = uuid.UUID("00000000-0000-0000-0000-0000000000aa")
SEED_FILE_NAME = "metadata-e2e-seed.json"


def _reject_metadata_runtime() -> NoReturn:
    sys.path.insert(0, str(BACKEND_ROOT.parent / "scripts"))
    from e2e_backend import require_setup_context
    require_setup_context()
    raise RuntimeError("E2E_CONTROL: metadata runtime is disabled pending an owned lifecycle")


def _require_local_e2e_database(database_url: URL) -> None:
    _reject_metadata_runtime()


def _require_fake_model_configuration() -> tuple[str, str]:
    _reject_metadata_runtime()


def publish_seeds(database_url: URL) -> None:
    _reject_metadata_runtime()


def _seed_fake_model_bindings(session: Session, base_url: str, api_key: str) -> list[uuid.UUID]:
    _reject_metadata_runtime()


def _seed_question(session: Session) -> uuid.UUID:
    _reject_metadata_runtime()


def seed_metadata_e2e(database_url: URL) -> dict[str, object]:
    _reject_metadata_runtime()


if __name__ == "__main__":
    _reject_metadata_runtime()
