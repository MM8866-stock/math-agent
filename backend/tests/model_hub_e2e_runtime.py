"""Opt-in test process factory: real app/Celery, local OCR and ZJW fixtures.

Not imported by app code. Every entrypoint checks the fixed disposable database,
Redis databases and loopback-only model targets before installing any fixture.
"""

import hashlib
import html
import json
import os
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit
import uuid

from tests.e2e_setup import _require_testing_environment

SOURCE = (
    "Fixture paper instructions.\n"
    "1. Evaluate $x^2$ at $x=2$. ![fixture](images/fixture.png)\n"
    "Ans1: 4\n"
    "2. Find the minimum of $(x+1)^2$.\n"
    "Ans2: 0\n"
)


def require_runtime():
    _require_testing_environment()
    prefix = os.environ.get("MODEL_HUB_E2E_NAMESPACE", "")
    if (
        os.environ.get("E2E_START_FAKE_PROVIDER") != "1"
        or not prefix.startswith("math-agent:diagnostic:test:")
        or not re.fullmatch(r"[a-zA-Z0-9:_-]{1,128}", prefix)
    ):
        raise RuntimeError("Fixture runtime requires an isolated namespace")
    for key, database in (("REDIS_URL", "/15"), ("MODEL_HUB_TEST_REDIS_URL", "/14")):
        parsed = urlsplit(os.environ.get(key, ""))
        if (
            parsed.scheme != "redis"
            or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
            or parsed.path != database
        ):
            raise RuntimeError("Fixture runtime requires isolated Redis")
    targets = json.loads(os.environ.get("MATH_AGENT_INTRANET_ALLOWLIST", "[]"))
    if not targets or any(
        target.get("hostname") not in {"127.0.0.1", "localhost"}
        or target.get("scheme") != "http"
        or target.get("target_id")
        not in {"e2e-fake-provider", "e2e-production-provider"}
        or type(target.get("port")) is not int
        or not 0 < target["port"] <= 65535
        for target in targets
    ):
        raise RuntimeError("Fixture runtime requires loopback fake providers only")
    return prefix


def _pdf_bytes(text):
    import fitz

    with fitz.open() as document:
        page = document.new_page()
        page.insert_text((72, 72), text)
        return document.tobytes()


class FixtureFetcher:
    async def __call__(self, url):
        from app.services.zjw.collector import FetchedHtml

        return FetchedHtml(
            url=url,
            status_code=200,
            headers={},
            html=(
                '<!doctype html><html><head><link rel="canonical" href="'
                + html.escape(url, quote=True)
                + '"><title>E2E fixture paper</title></head><body><h1>E2E fixture paper</h1></body></html>'
            ),
        )


class FixtureRenderer:
    def render_pdf(self, *, html_fd, pdf_fd, viewport, cancel_requested=None):
        from app.services.zjw.paper_renderer import PaperRenderScriptReport

        if cancel_requested and cancel_requested():
            raise RuntimeError("fixture rendering cancelled")
        content = _pdf_bytes(
            "E2E ZJW " + hashlib.sha256(os.pread(html_fd, 1024 * 1024, 0)).hexdigest()
        )
        os.ftruncate(pdf_fd, 0)
        os.pwrite(pdf_fd, content, 0)
        os.fsync(pdf_fd)
        return PaperRenderScriptReport(page_count=1, raw={"fixture": True})


class FixtureMinerU:
    def __init__(self):
        self.sources = {}

    async def submit_file(self, file_path, **kwargs):
        if kwargs.get("cancel_requested") and kwargs["cancel_requested"]():
            raise RuntimeError("fixture OCR cancelled")
        import asyncio
        import fitz

        with fitz.open(file_path) as pdf:
            marker = pdf[0].get_text()
        if "REVOCATION" in marker:
            await asyncio.sleep(2)
        batch_id = f"fixture-ocr-{uuid.uuid4()}"
        self.sources[batch_id] = (
            (
                "Fixture paper instructions.\n"
                + "".join(
                    f"{i}. {'bounded fixture text ' * 90}\nAns{i}: x\n"
                    for i in range(1, 25)
                )
            )
            if "BUDGET" in marker
            else SOURCE
        )
        return batch_id

    async def poll_result(self, batch_id, output_dir, **kwargs):
        from app.pipeline.mineru_client import MinerUResult
        import fitz

        source = self.sources.pop(batch_id, SOURCE)

        output_dir.mkdir(parents=True, exist_ok=True)
        image_dir = output_dir / "images"
        image_dir.mkdir()
        # A real tiny PNG allows the production artifact/serving checks to run.
        pixmap = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 8, 8))
        pixmap.clear_with(230)
        (image_dir / "fixture.png").write_bytes(pixmap.tobytes("png"))
        markdown, content = output_dir / "full.md", output_dir / "content_list.json"
        blocks = [
            {"type": "text", "page_idx": 0, "id": f"b{i}", "text": value}
            for i, value in enumerate(source.splitlines(keepends=True))
        ]
        markdown.write_text(source, encoding="utf-8")
        content.write_text(json.dumps(blocks), encoding="utf-8")
        return MinerUResult(
            batch_id=batch_id,
            markdown_path=markdown,
            content_list_path=content,
            asset_dir=output_dir,
            full_md=source,
            content_list_v2=blocks,
            raw_json_paths=(content,),
            total_pages=1,
        )


def create_app():
    prefix = require_runtime()
    from functools import partial
    from app.main import app
    from app.tasks.celery_app import celery_app
    from app.tasks.import_pipeline import dispatcher
    from app.services.imports.stages.mineru import run_mineru
    from app.services.imports.stages.prepare_pdf import prepare_standard_pdf

    celery_app.conf.broker_transport_options = {"global_keyprefix": f"{prefix}:worker:"}
    celery_app.conf.result_backend_transport_options = {
        "global_keyprefix": f"{prefix}:worker:"
    }
    dispatcher._RUNNERS["mineru"] = partial(run_mineru, client=FixtureMinerU())
    dispatcher._RUNNERS["preparing_pdf"] = partial(
        prepare_standard_pdf,
        fetcher=FixtureFetcher(),
        renderer=FixtureRenderer(),
        sleeper=lambda _delay: None,
        random_wait=lambda: 0,
    )
    return app


def reset_diagnostics():
    prefix = require_runtime()
    import redis

    client = redis.Redis.from_url(
        os.environ["MODEL_HUB_TEST_REDIS_URL"],
        socket_connect_timeout=1,
        socket_timeout=1,
    )
    try:
        # Only diagnostic frequency keys. Production prefix is separate;
        # durable attempts and counters are never erased between cases.
        keys = list(client.scan_iter(match=f"{prefix}:rate:*"))
        if keys:
            client.delete(*keys)
    finally:
        client.close()


def main():
    require_runtime()
    if len(sys.argv) == 3 and sys.argv[1] == "revoke-revision":
        from datetime import datetime, timezone
        from app.database import SyncSessionLocal
        from app.models import ModelProviderRevision
        from app.clients.provider_targets import reference_target_id

        with SyncSessionLocal() as db:
            revision = db.get(
                ModelProviderRevision, uuid.UUID(sys.argv[2]), with_for_update=True
            )
            if (
                revision is None
                or reference_target_id(revision.api_base_url)
                != "e2e-production-provider"
            ):
                raise RuntimeError("Refusing to revoke a non-fixture revision")
            revision.revoked_at = datetime.now(timezone.utc)
            db.commit()
        return
    if len(sys.argv) == 3 and sys.argv[1] == "inspect-job":
        from sqlalchemy import select
        from app.database import SyncSessionLocal
        from app.models import (
            ImportJob,
            ImportSplitWindow,
            ModelCallAttempt,
            QuestionCandidate,
        )

        identifier = uuid.UUID(sys.argv[2])
        with SyncSessionLocal() as db:
            job = db.get(ImportJob, identifier)
            attempts = list(
                db.scalars(
                    select(ModelCallAttempt)
                    .where(
                        ModelCallAttempt.task_id == identifier,
                        ModelCallAttempt.purpose == "llm_analyzer",
                    )
                    .order_by(ModelCallAttempt.created_at, ModelCallAttempt.attempt_id)
                )
            )
            print(
                json.dumps(
                    {
                        "job_id": str(identifier),
                        "status": job.status.value if job else None,
                        "llm_attempts": len(attempts),
                        "actual_models": [row.model for row in attempts],
                        "fallback_attempts": sum(
                            row.fallback_reason is not None for row in attempts
                        ),
                        "candidate_ids": [
                            str(value)
                            for value in db.scalars(
                                select(QuestionCandidate.id).where(
                                    QuestionCandidate.import_job_id == identifier
                                )
                            )
                        ],
                        "window_states": list(
                            db.scalars(
                                select(ImportSplitWindow.state).where(
                                    ImportSplitWindow.job_id == identifier
                                )
                            )
                        ),
                    }
                )
            )
        return
    if len(sys.argv) != 2 or sys.argv[1] not in {
        "worker",
        "fixtures",
        "reset-diagnostics",
    }:
        raise SystemExit("Unsupported fixture command")
    if sys.argv[1] == "reset-diagnostics":
        reset_diagnostics()
    elif sys.argv[1] == "fixtures":
        import tempfile

        root = Path(os.environ["STORAGE_ROOT"]).resolve()
        if not root.name.startswith("math-agent-e2e-") or not any(
            root.is_relative_to(Path(base).resolve())
            for base in (tempfile.gettempdir(), "/tmp")
        ):
            raise RuntimeError("Refusing fixture file outside isolated storage")
        root.mkdir(parents=True, exist_ok=True)
        with (root / "input.pdf").open("xb") as file:
            file.write(_pdf_bytes("E2E PDF source fixture"))
        for name, marker in (
            ("budget.pdf", "BUDGET"),
            ("revocation.pdf", "REVOCATION"),
        ):
            with (root / name).open("xb") as file:
                file.write(_pdf_bytes(f"E2E {marker} source fixture"))
    else:
        create_app()
        from app.tasks.celery_app import celery_app

        celery_app.worker_main(
            [
                "worker",
                "--pool=solo",
                "--loglevel=INFO",
                "--without-gossip",
                "--without-mingle",
                "--without-heartbeat",
                "-n",
                "model-hub-e2e@%h",
            ]
        )


if __name__ == "__main__":
    main()
