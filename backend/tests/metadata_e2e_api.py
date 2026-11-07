"""Closed metadata E2E compatibility entry: no owned metadata lifecycle exists yet.

Ordinary browser E2E starts through the trusted backend bootstrap, not this
legacy launcher. Keep these callable names for a deterministic fail-closed error;
no queue/application import or service startup may precede the rejection.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import NoReturn

BACKEND_ROOT = Path(__file__).resolve().parents[1]
E2E_DATABASE_NAME = "questionbank_e2e"
DEDICATED_TASK_ROUTES = (
    "app.tasks.execute_metadata_run",
    "app.tasks.reconcile_metadata_runs",
)


def _reject_metadata_runtime() -> NoReturn:
    sys.path.insert(0, str(BACKEND_ROOT.parent / "scripts"))
    from e2e_backend import require_backend_context
    require_backend_context()
    raise RuntimeError("E2E_CONTROL: metadata runtime is disabled pending an owned lifecycle")


def _require_testing_environment() -> str:
    _reject_metadata_runtime()


def configure_metadata_queue(queue: str) -> dict[str, dict[str, str]]:
    _reject_metadata_runtime()


def main() -> int:
    _reject_metadata_runtime()


if __name__ == "__main__":
    raise SystemExit(main())
