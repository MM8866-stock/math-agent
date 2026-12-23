"""标准 PDF 准备阶段测试。"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

import fitz
import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.config import settings
import app.services.imports.stages.prepare_pdf as prepare_pdf_module
from app.models import (
    AuditEvent,
    File,
    ImportBatch,
    ImportBatchDiscoveryStatus,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    ImportJobType,
    Paper,
    ProcessingArtifact,
)
from app.services.imports.stages.prepare_pdf import prepare_standard_pdf
from app.services.imports.stages.prepare_pdf import ImportStageError
from app.services.imports.artifacts import get_or_create_artifact
from app.services.zjw.collector import FetchedHtml
from app.services.zjw.paper_renderer import PaperRenderScriptReport, ZjwPaperRenderError


USER_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")


@pytest.fixture(autouse=True)
def _disable_real_source_waits(monkeypatch):
    monkeypatch.setattr(prepare_pdf_module.time, "sleep", lambda _seconds: None)


class FakeFetcher:
    """记录调用次数的假抓取器，固定返回同一份 HTML。"""
    def __init__(self, html: str):
        self.html = html
        self.calls = 0
        self._lock = threading.Lock()

    async def __call__(self, url: str) -> FetchedHtml:
        with self._lock:
            self.calls += 1
        return FetchedHtml(url=url, html=self.html, status_code=200, headers={})


class FakeRenderer:
    """记录调用次数并写出固定内容 PDF 的假渲染器。"""
    def __init__(self):
        self.calls = 0
        self._lock = threading.Lock()

    def render_pdf(
        self,
        *,
        html_fd: int,
        pdf_fd: int,
        viewport: dict,
        cancel_requested=None,
    ):
        """写出固定内容的 PDF 并返回一页渲染报告。"""
        with self._lock:
            self.calls += 1
        html = os.pread(html_fd, 2 * 1024 * 1024, 0).decode("utf-8")
        assert "完整页面试卷" in html
        content = _pdf_bytes("rendered")
        os.ftruncate(pdf_fd, 0)
        os.pwrite(pdf_fd, content, 0)
        os.fsync(pdf_fd)
        return PaperRenderScriptReport(page_count=1, raw={"fake": True})


class FailingFetcher:
    """调用即抛错的假抓取器，用于验证抓取失败路径。"""
    def __init__(self, message: str):
        self.message = message
        self.calls = 0

    async def __call__(self, url: str) -> FetchedHtml:
        self.calls += 1
        raise RuntimeError(self.message)


class FailingRenderer:
    """写出部分内容后抛错的假渲染器，用于验证失败清理。"""
    def __init__(self, message: str = "renderer exploded"):
        self.message = message
        self.calls = 0

    def render_pdf(
        self,
        *,
        html_fd: int,
        pdf_fd: int,
        viewport: dict,
        cancel_requested=None,
    ):
        """写入部分 PDF 内容后抛错，模拟渲染中途失败。"""
        self.calls += 1
        os.ftruncate(pdf_fd, 0)
        os.pwrite(pdf_fd, b"partial secret output", 0)
        raise RuntimeError(self.message)


def _pdf_bytes(text: str) -> bytes:
    document = fitz.open()
    page = document.new_page()
    page.insert_text((72, 72), text)
    content = document.tobytes()
    document.close()
    return content


def _create_job(
    session: Session,
    *,
    source_provider: str,
    paper_title: str,
    source_external_id: str | None = None,
    source_url: str | None = None,
    canonical_url: str | None = None,
) -> tuple[Paper, ImportJob]:
    batch = ImportBatch(
        created_by=USER_ID,
        source=source_provider,
        input_payload={},
    )
    paper = Paper(
        paper_title=paper_title,
        source_provider=source_provider,
        source_external_id=source_external_id,
        source_url=source_url,
        canonical_url=canonical_url,
    )
    session.add_all([batch, paper])
    session.flush()
    job = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.initial_import,
        source_url=source_url,
        status=ImportJobStatus.queued,
        current_stage=ImportJobStage.preparing_pdf,
        stage_states={},
        stage_inputs=(
            {"source_request_policy": {"min_seconds": 10, "max_seconds": 20}}
            if source_provider == "zjw"
            else {}
        ),
        stage_outputs={},
    )
    session.add(job)
    session.flush()
    paper.created_by_job_id = job.id
    session.commit()
    return paper, job


def _create_local_job(session: Session, storage_root: Path) -> tuple[Paper, ImportJob, File]:
    content = _pdf_bytes("local")
    file_id = uuid.uuid4()
    storage_key = f"uploads/{file_id}.pdf"
    path = storage_root / storage_key
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    file_rec = File(
        id=file_id,
        storage_key=storage_key,
        original_filename="本地试卷.pdf",
        mime_type="application/pdf",
        size_bytes=len(content),
        sha256=hashlib.sha256(content).hexdigest(),
        file_type="standard_pdf",
    )
    session.add(file_rec)
    session.flush()
    paper, job = _create_job(
        session,
        source_provider="local_upload",
        paper_title="本地试卷",
    )
    paper.standard_file_id = file_rec.id
    paper.content_hash = file_rec.sha256
    paper.original_filename = file_rec.original_filename
    session.add(
        ProcessingArtifact(
            import_job_id=job.id,
            file_id=file_rec.id,
            stage=ImportJobStage.preparing_pdf,
            artifact_type="standard_pdf",
            artifact_version="1",
            checksum=file_rec.sha256,
            artifact_metadata={"size_bytes": file_rec.size_bytes},
        )
    )
    session.commit()
    return paper, job, file_rec


def test_prepare_pdf_reuses_same_version_artifact(
    sync_session_factory,
    tmp_path,
    monkeypatch,
):
    """确认同版本再次准备时复用既有产物，并只写开始与成功审计。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    source_url = "https://zujuan.xkw.com/gzsx/shijuan/11p10001.html"
    html = """<!doctype html><html><head>
    <link rel="canonical" href="https://zujuan.xkw.com/gzsx/shijuan/11p10001.html">
    <title>完整页面试卷</title></head><body><h1>完整页面试卷</h1>
    <div class="info-list"><span class="item">上海</span><span class="item">高二</span>
    <span class="item">学业考试</span><span class="item">2026-04-05</span></div>
    <div class='tk-quest-item'><div class='exam-item__cnt'>完整页面试卷</div></div></body></html>"""
    fetcher = FakeFetcher(html)
    renderer = FakeRenderer()

    with sync_session_factory() as session:
        paper, job = _create_job(
            session,
            source_provider="zjw",
            paper_title="组卷网试卷 10001",
            source_external_id="10001",
            source_url=source_url,
            canonical_url=source_url,
        )
        first = prepare_standard_pdf(
            session,
            job.id,
            fetcher=fetcher,
            renderer=renderer,
        )
        second = prepare_standard_pdf(
            session,
            job.id,
            fetcher=fetcher,
            renderer=renderer,
        )

        assert second.file_id == first.file_id
        assert fetcher.calls == 1
        assert renderer.calls == 1
        session.refresh(paper)
        session.refresh(job)
        assert paper.source_title == "完整页面试卷"
        assert (paper.source_raw_province, paper.source_raw_grade) == ("上海", "高二")
        assert (paper.source_raw_exam_type, paper.source_info_date) == ("学业考试", "2026-04-05")
        assert paper.source_raw_captured_at is not None
        assert (paper.grade, paper.exam_type) == ("高二", "学业水平考试")
        assert paper.paper_title == "完整页面试卷"
        assert paper.original_filename == "10001.pdf"
        assert paper.standard_file_id == first.file_id
        assert paper.content_hash == first.checksum
        assert job.status is ImportJobStatus.running
        assert job.current_stage is ImportJobStage.mineru
        assert job.stage_states["preparing_pdf"]["status"] == "succeeded"
        assert job.progress > 0

        artifacts = list(
            session.scalars(
                select(ProcessingArtifact)
                .where(ProcessingArtifact.import_job_id == job.id)
                .order_by(ProcessingArtifact.artifact_type)
            )
        )
        assert [artifact.artifact_type for artifact in artifacts] == [
            "source_html",
            "standard_pdf",
        ]
        file_rec = session.get(File, first.file_id)
        pdf_path = settings.STORAGE_ROOT / file_rec.storage_key
        assert file_rec.sha256 == hashlib.sha256(pdf_path.read_bytes()).hexdigest()
        with fitz.open(pdf_path) as document:
            assert document.page_count == 1

        actions = set(
            session.scalars(
                select(AuditEvent.action)
                .where(AuditEvent.import_job_id == job.id)
            )
        )
        assert actions == {"import.prepare_pdf_started", "import.prepare_pdf_succeeded"}


def test_local_upload_reuses_existing_pdf_without_copy_or_render(
    sync_session_factory,
    tmp_path,
    monkeypatch,
):
    """确认本地上传已有 PDF 时直接复用，不复制也不渲染。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    fetcher = FailingFetcher("must not fetch")
    renderer = FailingRenderer("must not render")

    with sync_session_factory() as session:
        paper, job, file_rec = _create_local_job(session, settings.STORAGE_ROOT)

        first = prepare_standard_pdf(
            session,
            job.id,
            fetcher=fetcher,
            renderer=renderer,
        )
        second = prepare_standard_pdf(
            session,
            job.id,
            fetcher=fetcher,
            renderer=renderer,
        )

        assert first.file_id == second.file_id == file_rec.id
        assert fetcher.calls == 0
        assert renderer.calls == 0
        assert list((settings.STORAGE_ROOT / "uploads").glob("*.pdf")) == [
            settings.STORAGE_ROOT / file_rec.storage_key
        ]
        session.refresh(paper)
        assert paper.standard_file_id == file_rec.id


def test_zjw_renderer_failure_persists_nothing_and_retry_refetches(
    sync_session_factory,
    tmp_path,
    monkeypatch,
):
    """确认 ZJW 渲染失败不落任何产物，重试会重新抓取。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    source_url = "https://zujuan.xkw.com/gzsx/shijuan/11p20002.html"
    html = "<html><head><title>失败重试试卷</title></head><body><div class='tk-quest-item'><div class='exam-item__cnt'>完整页面试卷</div></div></body></html>"
    fetcher = FakeFetcher(html)
    failing_renderer = FailingRenderer(str(tmp_path / "secret-render-path"))

    with sync_session_factory() as session:
        paper, job = _create_job(
            session,
            source_provider="zjw",
            paper_title="组卷网试卷 20002",
            source_external_id="20002",
            source_url=source_url,
            canonical_url=source_url,
        )

        with pytest.raises(ImportStageError) as raised:
            prepare_standard_pdf(
                session,
                job.id,
                fetcher=fetcher,
                renderer=failing_renderer,
            )

        assert raised.value.code == "ZJW_RENDER_FAILED"
        assert fetcher.calls == 1
        assert failing_renderer.calls == 1
        session.refresh(job)
        assert job.status is ImportJobStatus.failed
        assert job.current_stage is ImportJobStage.preparing_pdf
        assert job.stage_states["preparing_pdf"]["status"] == "failed"
        serialized_error = json.dumps(job.error_detail, ensure_ascii=False)
        assert str(tmp_path) not in serialized_error
        assert html not in serialized_error
        assert not list((settings.STORAGE_ROOT / "uploads").glob("*.html"))
        assert not list((settings.STORAGE_ROOT / "uploads").glob("*.pdf"))
        assert not list((settings.STORAGE_ROOT / "uploads").glob("*.staging"))

        artifact = prepare_standard_pdf(
            session,
            job.id,
            fetcher=fetcher,
            renderer=FakeRenderer(),
        )

        assert artifact.artifact_type == "standard_pdf"
        assert fetcher.calls == 2
        session.refresh(paper)
        assert paper.standard_file_id == artifact.file_id


def test_zjw_fetch_failure_leaves_no_file_and_records_safe_failure(
    sync_session_factory,
    tmp_path,
    monkeypatch,
):
    """确认 ZJW 抓取失败不留文件，并记录不含本地路径的安全失败原因。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    source_url = "https://zujuan.xkw.com/gzsx/shijuan/11p30003.html"
    fetcher = FailingFetcher(f"secret html at {tmp_path}")

    with sync_session_factory() as session:
        _, job = _create_job(
            session,
            source_provider="zjw",
            paper_title="组卷网试卷 30003",
            source_external_id="30003",
            source_url=source_url,
            canonical_url=source_url,
        )

        with pytest.raises(ImportStageError) as raised:
            prepare_standard_pdf(session, job.id, fetcher=fetcher, renderer=FakeRenderer())

        assert raised.value.code == "ZJW_FETCH_FAILED"
        session.refresh(job)
        assert str(tmp_path) not in json.dumps(job.error_detail, ensure_ascii=False)
        assert not settings.STORAGE_ROOT.exists()
        failure = session.scalar(
            select(AuditEvent).where(
                AuditEvent.import_job_id == job.id,
                AuditEvent.action == "import.prepare_pdf_failed",
            )
        )
        assert failure.reason == "ZJW_FETCH_FAILED"
        assert str(tmp_path) not in json.dumps(failure.evidence, ensure_ascii=False)


def test_zjw_does_not_overwrite_user_title_or_original_filename(
    sync_session_factory,
    tmp_path,
    monkeypatch,
):
    """确认 ZJW 准备流程不改写人工设置的标题与原始文件名。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    source_url = "https://zujuan.xkw.com/gzsx/shijuan/11p40004.html"
    fetcher = FakeFetcher(
        "<html><head><title>页面来源标题</title></head><body><div class='tk-quest-item'><div class='exam-item__cnt'>完整页面试卷</div></div></body></html>"
    )

    with sync_session_factory() as session:
        paper, job = _create_job(
            session,
            source_provider="zjw",
            paper_title="人工编辑标题",
            source_external_id="40004",
            source_url=source_url,
            canonical_url=source_url,
        )
        paper.original_filename = "人工固定名.pdf"
        session.commit()

        prepare_standard_pdf(session, job.id, fetcher=fetcher, renderer=FakeRenderer())

        session.refresh(paper)
        assert paper.source_title == "页面来源标题"
        assert paper.paper_title == "人工编辑标题"
        assert paper.original_filename == "人工固定名.pdf"
        assert paper.source_external_id == "40004"
        assert paper.canonical_url == source_url


def test_zjw_detail_title_refreshes_previous_automatic_source_title(
    sync_session_factory,
    tmp_path,
    monkeypatch,
):
    """确认详情页标题会刷新此前自动写入的来源标题与试卷标题。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    source_url = "https://zujuan.xkw.com/gzsx/shijuan/11p41004.html"
    fetcher = FakeFetcher(
        "<html><head><title>详情页准确标题</title></head><body><div class='tk-quest-item'><div class='exam-item__cnt'>完整页面试卷</div></div></body></html>"
    )

    with sync_session_factory() as session:
        paper, job = _create_job(
            session,
            source_provider="zjw",
            paper_title="列表页暂定标题",
            source_external_id="41004",
            source_url=source_url,
            canonical_url=source_url,
        )
        paper.source_title = "列表页暂定标题"
        session.commit()

        prepare_standard_pdf(session, job.id, fetcher=fetcher, renderer=FakeRenderer())

        session.refresh(paper)
        assert paper.source_title == "详情页准确标题"
        assert paper.paper_title == "详情页准确标题"


def test_concurrent_prepare_creates_one_artifact_and_renders_once(
    sync_session_factory,
    tmp_path,
    monkeypatch,
):
    """确认并发准备只创建一个产物且只渲染一次。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    source_url = "https://zujuan.xkw.com/gzsx/shijuan/11p50005.html"
    fetcher = FakeFetcher(
        "<html><head><title>并发试卷</title></head><body><div class='tk-quest-item'><div class='exam-item__cnt'>完整页面试卷</div></div></body></html>"
    )
    renderer = FakeRenderer()
    with sync_session_factory() as session:
        _, job = _create_job(
            session,
            source_provider="zjw",
            paper_title="组卷网试卷 50005",
            source_external_id="50005",
            source_url=source_url,
            canonical_url=source_url,
        )
        job_id = job.id

    barrier = threading.Barrier(2)

    def run_stage():
        with sync_session_factory() as session:
            barrier.wait(timeout=5)
            return prepare_standard_pdf(
                session,
                job_id,
                fetcher=fetcher,
                renderer=renderer,
            ).file_id

    with ThreadPoolExecutor(max_workers=2) as executor:
        file_ids = list(executor.map(lambda _: run_stage(), range(2)))

    assert len(set(file_ids)) == 1
    assert fetcher.calls == 1
    assert renderer.calls == 1
    with sync_session_factory() as session:
        assert len(
            list(
                session.scalars(
                    select(ProcessingArtifact).where(
                        ProcessingArtifact.import_job_id == job_id,
                        ProcessingArtifact.artifact_type == "standard_pdf",
                    )
                )
            )
        ) == 1
        assert len(list((settings.STORAGE_ROOT / "uploads").glob("*.pdf"))) == 1


def test_pdf_staging_symlink_is_rejected_and_cleaned(
    sync_session_factory,
    tmp_path,
    monkeypatch,
):
    """确认暂存文件是符号链接时被拒绝并清理，不覆盖链接目标。"""
    from app.services.imports.stages import prepare_pdf as prepare_pdf_module

    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    source_url = "https://zujuan.xkw.com/gzsx/shijuan/11p60006.html"
    fetcher = FakeFetcher(
        "<html><head><title>链接攻击试卷</title></head><body><div class='tk-quest-item'><div class='exam-item__cnt'>完整页面试卷</div></div></body></html>"
    )
    original_new_asset = prepare_pdf_module._new_asset
    target = tmp_path / "outside.pdf"
    target.write_bytes(b"sentinel")

    def attacked_asset(suffix: str):
        if suffix != ".pdf":
            return original_new_asset(suffix)
        uploads = settings.STORAGE_ROOT / "uploads"
        uploads.mkdir(parents=True, exist_ok=True)
        staging_name = ".attacked.pdf.staging"
        (uploads / staging_name).symlink_to(target)
        return prepare_pdf_module._StagedAsset(
            storage_key="uploads/attacked.pdf",
            staging_name=staging_name,
            final_name="attacked.pdf",
        )

    monkeypatch.setattr(prepare_pdf_module, "_new_asset", attacked_asset)
    with sync_session_factory() as session:
        _, job = _create_job(
            session,
            source_provider="zjw",
            paper_title="组卷网试卷 60006",
            source_external_id="60006",
            source_url=source_url,
            canonical_url=source_url,
        )

        with pytest.raises(ImportStageError):
            prepare_standard_pdf(session, job.id, fetcher=fetcher, renderer=FakeRenderer())

    assert target.read_bytes() == b"sentinel"
    assert not (settings.STORAGE_ROOT / "uploads" / ".attacked.pdf.staging").exists()


def test_local_pdf_checksum_mismatch_fails_without_replacing_asset(
    sync_session_factory,
    tmp_path,
    monkeypatch,
):
    """确认本地 PDF 校验和不符时报错且不替换原有文件。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    with sync_session_factory() as session:
        paper, job, file_rec = _create_local_job(session, settings.STORAGE_ROOT)
        original_file_id = paper.standard_file_id
        file_rec.sha256 = "0" * 64
        session.commit()

        with pytest.raises(ImportStageError) as raised:
            prepare_standard_pdf(session, job.id)

        assert raised.value.code == "INVALID_FILE_CHECKSUM"
        session.refresh(paper)
        assert paper.standard_file_id == original_file_id
        assert len(list((settings.STORAGE_ROOT / "uploads").glob("*.pdf"))) == 1


def test_get_or_create_artifact_reuses_unique_job_type_version(
    sync_session_factory,
):
    """确认按任务、类型与版本复用唯一产物，不重复创建。"""
    with sync_session_factory() as session:
        _, job = _create_job(
            session,
            source_provider="local_upload",
            paper_title="产物唯一测试",
        )
        files = [
            File(
                storage_key=f"uploads/{uuid.uuid4()}.pdf",
                original_filename=f"artifact-{index}.pdf",
                mime_type="application/pdf",
                size_bytes=1,
                sha256=str(index) * 64,
                file_type="standard_pdf",
            )
            for index in (1, 2)
        ]
        session.add_all(files)
        session.flush()

        first = get_or_create_artifact(
            session,
            job.id,
            "standard_pdf",
            "unique-v1",
            file_id=files[0].id,
            checksum=files[0].sha256,
        )
        second = get_or_create_artifact(
            session,
            job.id,
            "standard_pdf",
            "unique-v1",
            file_id=files[1].id,
            checksum=files[1].sha256,
        )

        assert second.id == first.id
        assert second.file_id == files[0].id
        assert len(
            list(
                session.scalars(
                    select(ProcessingArtifact).where(
                        ProcessingArtifact.import_job_id == job.id,
                        ProcessingArtifact.artifact_type == "standard_pdf",
                        ProcessingArtifact.artifact_version == "unique-v1",
                    )
                )
            )
        ) == 1


@pytest.mark.asyncio
async def test_sync_fetch_bridge_rejects_running_event_loop():
    """确认在事件循环中调用同步抓取桥接时报 ASYNC_CONTEXT_UNSUPPORTED。"""
    from app.services.imports.stages import prepare_pdf as prepare_pdf_module

    # 事件循环守卫在任何 db/snapshot 访问之前触发，因此可以传 None。
    with pytest.raises(ImportStageError) as raised:
        prepare_pdf_module._run_zjw_source_fetch(
            None,
            None,
            FakeFetcher("<html></html>"),
            "https://zujuan.xkw.com/gzsx/shijuan/11p70007.html",
        )

    assert raised.value.code == "ASYNC_CONTEXT_UNSUPPORTED"


def test_commit_failure_rolls_back_rows_and_removes_new_final_assets(
    sync_session_factory,
    tmp_path,
    monkeypatch,
):
    """确认提交失败时回滚业务行并删除本次新增的最终文件。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    source_url = "https://zujuan.xkw.com/gzsx/shijuan/11p80008.html"
    fetcher = FakeFetcher(
        "<html><head><title>提交失败试卷</title></head><body><div class='tk-quest-item'><div class='exam-item__cnt'>完整页面试卷</div></div></body></html>"
    )

    with sync_session_factory() as session:
        paper, job = _create_job(
            session,
            source_provider="zjw",
            paper_title="组卷网试卷 80008",
            source_external_id="80008",
            source_url=source_url,
            canonical_url=source_url,
        )
        baseline_file_count = session.scalar(select(func.count()).select_from(File))
        real_commit = session.commit
        commit_calls = 0

        def fail_first_commit():
            nonlocal commit_calls
            commit_calls += 1
            if commit_calls == 2:
                raise RuntimeError("forced commit failure")
            return real_commit()

        monkeypatch.setattr(session, "commit", fail_first_commit)

        with pytest.raises(ImportStageError) as raised:
            prepare_standard_pdf(
                session,
                job.id,
                fetcher=fetcher,
                renderer=FakeRenderer(),
            )

        assert raised.value.code == "PREPARE_PDF_COMMIT_FAILED"
        assert session.scalar(
            select(ProcessingArtifact).where(ProcessingArtifact.import_job_id == job.id)
        ) is None
        assert session.scalar(select(func.count()).select_from(File)) == baseline_file_count
        session.refresh(paper)
        assert paper.standard_file_id is None
        assert paper.content_hash is None
        assert not list(settings.STORAGE_ROOT.rglob("*.staging"))
        assert not list(settings.STORAGE_ROOT.rglob("*.pdf"))
        assert not list(settings.STORAGE_ROOT.rglob("*.html"))


def test_exception_after_artifact_flush_rolls_back_and_cleans_new_assets(
    sync_session_factory,
    tmp_path,
    monkeypatch,
):
    """确认产物落库后出现异常仍会回滚并清理新增文件。"""
    from app.services.imports.stages import prepare_pdf as prepare_pdf_module

    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    source_url = "https://zujuan.xkw.com/gzsx/shijuan/11p90009.html"
    fetcher = FakeFetcher(
        "<html><head><title>Flush 后失败试卷</title></head><body><div class='tk-quest-item'><div class='exam-item__cnt'>完整页面试卷</div></div></body></html>"
    )

    with sync_session_factory() as session:
        paper, job = _create_job(
            session,
            source_provider="zjw",
            paper_title="组卷网试卷 90009",
            source_external_id="90009",
            source_url=source_url,
            canonical_url=source_url,
        )
        baseline_file_count = session.scalar(select(func.count()).select_from(File))

        def fail_after_flush(db, import_job, artifact):
            db.flush()
            raise RuntimeError("forced post-flush failure")

        monkeypatch.setattr(prepare_pdf_module, "_mark_succeeded", fail_after_flush)

        with pytest.raises(ImportStageError) as raised:
            prepare_standard_pdf(
                session,
                job.id,
                fetcher=fetcher,
                renderer=FakeRenderer(),
            )

        assert raised.value.code == "PREPARE_PDF_FAILED"
        assert session.scalar(
            select(ProcessingArtifact).where(ProcessingArtifact.import_job_id == job.id)
        ) is None
        assert session.scalar(select(func.count()).select_from(File)) == baseline_file_count
        session.refresh(paper)
        assert paper.standard_file_id is None
        assert paper.content_hash is None
        assert not list(settings.STORAGE_ROOT.rglob("*.staging"))
        assert not list(settings.STORAGE_ROOT.rglob("*.pdf"))
        assert not list(settings.STORAGE_ROOT.rglob("*.html"))


@pytest.mark.parametrize(
    "html",
    [
        '<html><head><title>空页面</title></head><body><div class="tk-quest-item"></div></body></html>',
        '<html><body><div class="tk-quest-item">ab</div></body></html>',
    ],
)
def test_invalid_html_is_not_persisted_and_retry_refetches(
    sync_session_factory,
    tmp_path,
    monkeypatch,
    html,
):
    """确认有题目节点但正文过短的 HTML 不落库且重试会重新抓取。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    source_url = f"https://zujuan.xkw.com/gzsx/shijuan/{uuid.uuid4().int % 10**12}p1.html"
    fetcher = FakeFetcher(html)
    with sync_session_factory() as session:
        _, job = _create_job(
            session,
            source_provider="zjw",
            paper_title="组卷网试卷 invalid",
            source_url=source_url,
            canonical_url=source_url,
        )

        for _ in range(2):
            with pytest.raises(ImportStageError) as raised:
                prepare_standard_pdf(
                    session,
                    job.id,
                    fetcher=fetcher,
                    renderer=FakeRenderer(),
                )
            assert raised.value.code == "ZJW_HTML_INVALID"

        assert fetcher.calls == 2
        assert session.scalar(
            select(ProcessingArtifact).where(ProcessingArtifact.import_job_id == job.id)
        ) is None
        assert not list(settings.STORAGE_ROOT.rglob("*.html"))
        assert not list(settings.STORAGE_ROOT.rglob("*.pdf"))
        assert not list(settings.STORAGE_ROOT.rglob("*.staging"))


@pytest.mark.parametrize(
    ("html", "reason"),
    [
        ("<html><body>请输入验证码</body></html>", "unexpected_page"),
        ("<html><head><title>空页面</title></head><body></body></html>", "unexpected_page"),
        (
            '<html><body onload="check()"><input type="hidden" id="parm_0" value="1">'
            "<script>function check(){}</script></body></html>",
            "javascript_challenge",
        ),
    ],
)
def test_restricted_html_pauses_batch_and_is_not_retryable(
    sync_session_factory,
    tmp_path,
    monkeypatch,
    html,
    reason,
):
    """确认缺少题目节点或为校验页的 HTML 暂停批次且标记不可重试。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    source_url = f"https://zujuan.xkw.com/gzsx/shijuan/{uuid.uuid4().int % 10**12}p1.html"
    fetcher = FakeFetcher(html)
    with sync_session_factory() as session:
        _, job = _create_job(
            session,
            source_provider="zjw",
            paper_title="组卷网试卷 restricted",
            source_url=source_url,
            canonical_url=source_url,
        )
        batch_id = job.batch_id
        job_id = job.id
        with pytest.raises(ImportStageError) as raised:
            prepare_standard_pdf(
                session,
                job.id,
                fetcher=fetcher,
                renderer=FakeRenderer(),
                sleeper=lambda _: None,
            )
        assert raised.value.code == "ZJW_ACCESS_RESTRICTED"
        assert raised.value.retryable is False
        assert fetcher.calls == 1
        session.refresh(job)
        assert job.error_code == "ZJW_ACCESS_RESTRICTED"
        assert job.error_detail == {
            "message": "组卷网详情访问受限",
            "retryable": False,
        }
        detail_dump = json.dumps(job.error_detail, ensure_ascii=False)
        assert "请输入" not in detail_dump
        assert "请先登录" not in detail_dump

    with sync_session_factory() as session:
        batch = session.get(ImportBatch, batch_id)
        assert batch.discovery_status is ImportBatchDiscoveryStatus.paused
        assert batch.error_summary["reason"] == reason
        assert batch.restricted_count == 1
        assert session.scalar(
            select(ProcessingArtifact).where(
                ProcessingArtifact.import_job_id == job_id
            )
        ) is None
        assert not list(settings.STORAGE_ROOT.rglob("*.html"))
        assert not list(settings.STORAGE_ROOT.rglob("*.pdf"))
        assert not list(settings.STORAGE_ROOT.rglob("*.staging"))


def test_prepare_releases_job_and_paper_locks_before_http_and_render(
    sync_session_factory,
    tmp_path,
    monkeypatch,
):
    """确认发起 HTTP 与渲染前已释放任务与试卷行锁。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    source_url = "https://zujuan.xkw.com/gzsx/shijuan/11p81008.html"
    lock_checks: list[str] = []
    with sync_session_factory() as session:
        _, job = _create_job(
            session,
            source_provider="zjw",
            paper_title="组卷网试卷 lockcheck",
            source_url=source_url,
            canonical_url=source_url,
        )
        job_id = job.id
        paper_id = job.paper_id

    def assert_locks_available(label: str) -> None:
        with sync_session_factory() as other:
            try:
                other.scalar(select(ImportJob).where(ImportJob.id == job_id).with_for_update(nowait=True))
                other.scalar(select(Paper).where(Paper.id == paper_id).with_for_update(nowait=True))
            except OperationalError as exc:
                pytest.fail(f"{label} still holds a database row lock: {exc}")
            finally:
                other.rollback()
        lock_checks.append(label)

    class LockCheckingFetcher(FakeFetcher):
        async def __call__(self, url: str) -> FetchedHtml:
            assert_locks_available("http")
            return await super().__call__(url)

    class LockCheckingRenderer(FakeRenderer):
        def render_pdf(self, **kwargs):
            assert_locks_available("render")
            return super().render_pdf(**kwargs)

    fetcher = LockCheckingFetcher(
        "<html><head><title>无长锁试卷</title></head><body><div class='tk-quest-item'><div class='exam-item__cnt'>完整页面试卷</div></div></body></html>"
    )
    with sync_session_factory() as session:
        prepare_standard_pdf(
            session,
            job_id,
            fetcher=fetcher,
            renderer=LockCheckingRenderer(),
        )

    assert lock_checks == ["http", "render"]


def test_stale_attempt_token_discards_rendered_assets_without_publishing(
    sync_session_factory,
    tmp_path,
    monkeypatch,
):
    """确认尝试 token 过期时丢弃已渲染文件且不发布产物。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    source_url = "https://zujuan.xkw.com/gzsx/shijuan/11p91009.html"
    with sync_session_factory() as session:
        _, job = _create_job(
            session,
            source_provider="zjw",
            paper_title="组卷网试卷 stale",
            source_url=source_url,
            canonical_url=source_url,
        )
        job_id = job.id

    class SupersedingRenderer(FakeRenderer):
        def render_pdf(self, **kwargs):
            result = super().render_pdf(**kwargs)
            with sync_session_factory() as other:
                current = other.get(ImportJob, job_id, with_for_update=True)
                states = dict(current.stage_states)
                preparing = dict(states["preparing_pdf"])
                preparing["attempt_token"] = str(uuid.uuid4())
                states["preparing_pdf"] = preparing
                current.stage_states = states
                other.commit()
            return result

    with sync_session_factory() as session:
        with pytest.raises(ImportStageError) as raised:
            prepare_standard_pdf(
                session,
                job_id,
                fetcher=FakeFetcher(
                    "<html><head><title>旧尝试试卷</title></head><body><div class='tk-quest-item'><div class='exam-item__cnt'>完整页面试卷</div></div></body></html>"
                ),
                renderer=SupersedingRenderer(),
            )

        assert raised.value.code == "PREPARE_PDF_ATTEMPT_STALE"
        assert session.scalar(
            select(ProcessingArtifact).where(ProcessingArtifact.import_job_id == job_id)
        ) is None
        assert not list(settings.STORAGE_ROOT.rglob("*.html"))
        assert not list(settings.STORAGE_ROOT.rglob("*.pdf"))
        assert not list(settings.STORAGE_ROOT.rglob("*.staging"))


def test_cancelled_attempt_cleans_assets_and_retry_can_claim_new_token(
    sync_session_factory,
    tmp_path,
    monkeypatch,
):
    """确认取消的尝试清理文件，重试可领取新 token 并完成。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    source_url = "https://zujuan.xkw.com/gzsx/shijuan/11p92009.html"
    fetcher = FakeFetcher(
        "<html><head><title>取消重试试卷</title></head><body><div class='tk-quest-item'><div class='exam-item__cnt'>完整页面试卷</div></div></body></html>"
    )
    with sync_session_factory() as session:
        _, job = _create_job(
            session,
            source_provider="zjw",
            paper_title="组卷网试卷 92009",
            source_external_id="92009",
            source_url=source_url,
            canonical_url=source_url,
        )
        job_id = job.id

    class CancellingRenderer(FakeRenderer):
        def render_pdf(self, *, cancel_requested=None, **kwargs):
            with sync_session_factory() as other:
                current = other.get(ImportJob, job_id, with_for_update=True)
                current.cancel_requested = True
                other.commit()
            assert cancel_requested is not None and cancel_requested()
            raise ZjwPaperRenderError("cancelled")

    with sync_session_factory() as session:
        with pytest.raises(ImportStageError) as raised:
            prepare_standard_pdf(
                session,
                job_id,
                fetcher=fetcher,
                renderer=CancellingRenderer(),
            )
        assert raised.value.code == "PREPARE_PDF_CANCELLED"
        assert not list(settings.STORAGE_ROOT.rglob("*.html"))
        assert not list(settings.STORAGE_ROOT.rglob("*.pdf"))

    with sync_session_factory() as session:
        current = session.get(ImportJob, job_id, with_for_update=True)
        current.cancel_requested = False
        session.commit()
        artifact = prepare_standard_pdf(
            session,
            job_id,
            fetcher=fetcher,
            renderer=FakeRenderer(),
        )

    assert artifact.artifact_type == "standard_pdf"
    assert fetcher.calls == 2


def _create_zjw_job_with_policy(
    session: Session,
    *,
    source_external_id: str,
    source_url: str,
    min_seconds: int = 10,
    max_seconds: int = 20,
) -> tuple[Paper, ImportJob]:
    """创建带冻结访问等待策略的组卷网 job。"""

    paper, job = _create_job(
        session,
        source_provider="zjw",
        paper_title=f"组卷网试卷 {source_external_id}",
        source_external_id=source_external_id,
        source_url=source_url,
        canonical_url=source_url,
    )
    locked = session.get(ImportJob, job.id, with_for_update=True)
    locked.stage_inputs = {
        "source_request_policy": {"min_seconds": min_seconds, "max_seconds": max_seconds}
    }
    session.commit()
    return paper, job


def _seed_source_html_artifact(
    session: Session,
    job: ImportJob,
    storage_root: Path,
    html: str,
) -> File:
    """预置已保存的来源 HTML 产物，用于验证缓存复用路径。"""

    content = html.encode("utf-8")
    file_id = uuid.uuid4()
    storage_key = f"uploads/{file_id}.html"
    path = storage_root / storage_key
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    file_rec = File(
        id=file_id,
        storage_key=storage_key,
        original_filename=f"{job.id}.html",
        mime_type="text/html; charset=utf-8",
        size_bytes=len(content),
        sha256=hashlib.sha256(content).hexdigest(),
        file_type="source_html",
    )
    session.add(file_rec)
    session.flush()
    session.add(
        ProcessingArtifact(
            import_job_id=job.id,
            file_id=file_rec.id,
            stage=ImportJobStage.preparing_pdf,
            artifact_type="source_html",
            artifact_version=prepare_pdf_module.DEFAULT_ARTIFACT_VERSION,
            checksum=file_rec.sha256,
            artifact_metadata={
                "mime_type": "text/html; charset=utf-8",
                "size_bytes": file_rec.size_bytes,
            },
        )
    )
    session.commit()
    return file_rec


class _RestrictedFetcher:
    """首次抓取即抛出注入的 httpx 异常，用于验证受限映射。"""

    def __init__(self, error: Exception):
        self.error = error
        self.calls = 0

    async def __call__(self, url: str) -> FetchedHtml:
        self.calls += 1
        raise self.error


def test_zjw_waits_per_job_policy_before_first_fetch(
    sync_session_factory,
    tmp_path,
    monkeypatch,
):
    """确认 ZJW 首次抓取前按任务策略等待。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    source_url = "https://zujuan.xkw.com/gzsx/shijuan/11p50501.html"
    fetcher = FakeFetcher(
        "<html><head><title>页面来源标题</title></head><body><div class='tk-quest-item'><div class='exam-item__cnt'>完整页面试卷</div></div></body></html>"
    )
    waits: list[float] = []

    with sync_session_factory() as session:
        _, job = _create_zjw_job_with_policy(
            session,
            source_external_id="50501",
            source_url=source_url,
        )
        prepare_standard_pdf(
            session,
            job.id,
            fetcher=fetcher,
            renderer=FakeRenderer(),
            sleeper=lambda seconds: waits.append(seconds),
            random_wait=lambda: 12.0,
        )

    # 首次抓取前恰好等待一次，使用注入值；抓取真实发生。
    assert waits == [12.0]
    assert fetcher.calls == 1


@pytest.mark.parametrize(
    "policy",
    [
        None,
        {},
        {"min_seconds": 0, "max_seconds": 20},
        {"min_seconds": 10, "max_seconds": 21},
        {"min_seconds": 20, "max_seconds": 10},
    ],
)
def test_zjw_invalid_or_missing_policy_fails_closed_before_fetch(
    sync_session_factory,
    tmp_path,
    monkeypatch,
    policy,
):
    """确认请求策略非法或缺失时在抓取前失败关闭。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    external_id = str(uuid.uuid4().int % 1_000_000_000_000)
    source_url = f"https://zujuan.xkw.com/gzsx/shijuan/{external_id}p1.html"
    fetcher = FakeFetcher("<html><body><div class='tk-quest-item'><div class='exam-item__cnt'>完整页面试卷</div></div></body></html>")

    with sync_session_factory() as session:
        _, job = _create_job(
            session,
            source_provider="zjw",
            paper_title="组卷网策略损坏",
            source_external_id=external_id,
            source_url=source_url,
            canonical_url=source_url,
        )
        current = session.get(ImportJob, job.id, with_for_update=True)
        current.stage_inputs = (
            {} if policy is None else {"source_request_policy": policy}
        )
        session.commit()

        with pytest.raises(ImportStageError) as raised:
            prepare_standard_pdf(
                session,
                job.id,
                fetcher=fetcher,
                renderer=FakeRenderer(),
                sleeper=lambda _: None,
            )

        assert raised.value.code == "ZJW_REQUEST_POLICY_INVALID"
        assert raised.value.retryable is False
        assert fetcher.calls == 0
        session.refresh(current)
        assert current.status is ImportJobStatus.failed
        assert current.error_code == "ZJW_REQUEST_POLICY_INVALID"


def test_zjw_reuses_cached_source_html_without_waiting_or_fetching(
    sync_session_factory,
    tmp_path,
    monkeypatch,
):
    """确认已有缓存来源 HTML 时不再等待也不重新抓取。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    source_url = "https://zujuan.xkw.com/gzsx/shijuan/11p50502.html"
    html = "<html><head><title>页面来源标题</title></head><body><div class='tk-quest-item'><div class='exam-item__cnt'>完整页面试卷</div></div></body></html>"
    fetcher = FakeFetcher(html)
    waits: list[float] = []

    with sync_session_factory() as session:
        _, job = _create_zjw_job_with_policy(
            session,
            source_external_id="50502",
            source_url=source_url,
        )
        _seed_source_html_artifact(session, job, settings.STORAGE_ROOT, html)
        artifact = prepare_standard_pdf(
            session,
            job.id,
            fetcher=fetcher,
            renderer=FakeRenderer(),
            sleeper=lambda seconds: waits.append(seconds),
            random_wait=lambda: 15.0,
        )

    assert artifact.artifact_type == "standard_pdf"
    # 复用已保存 source HTML：不等待、不联网。
    assert waits == []
    assert fetcher.calls == 0


def test_zjw_cancel_during_wait_before_fetch(
    sync_session_factory,
    tmp_path,
    monkeypatch,
):
    """确认等待期间取消会中止流程且不发起抓取。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    source_url = "https://zujuan.xkw.com/gzsx/shijuan/11p50503.html"
    fetcher = FakeFetcher(
        "<html><head><title>取消等待</title></head><body><div class='tk-quest-item'><div class='exam-item__cnt'>完整页面试卷</div></div></body></html>"
    )

    with sync_session_factory() as session:
        _, job = _create_zjw_job_with_policy(
            session,
            source_external_id="50503",
            source_url=source_url,
        )
        job_id = job.id

        def cancel_during_wait(_seconds: float) -> None:
            current = session.get(ImportJob, job_id, with_for_update=True)
            current.cancel_requested = True
            session.commit()

        with pytest.raises(ImportStageError) as raised:
            prepare_standard_pdf(
                session,
                job_id,
                fetcher=fetcher,
                renderer=FakeRenderer(),
                sleeper=cancel_during_wait,
                random_wait=lambda: 10.0,
            )
        assert raised.value.code == "PREPARE_PDF_CANCELLED"
        assert fetcher.calls == 0


@pytest.mark.parametrize(
    ("status_code", "reason"),
    [(401, "login_required"), (403, "access_restricted"), (429, "rate_limited")],
)
def test_zjw_restricted_status_pauses_batch_and_is_not_retryable(
    sync_session_factory,
    tmp_path,
    monkeypatch,
    status_code,
    reason,
):
    """确认受限状态码暂停批次、标记不可重试且审计不含敏感信息。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    external_id = f"5060{status_code}"
    source_url = (
        f"https://zujuan.xkw.com/gzsx/shijuan/{external_id}p1.html?token=secret-token"
    )
    request = httpx.Request("GET", source_url)
    response = httpx.Response(status_code, request=request)
    fetcher = _RestrictedFetcher(
        httpx.HTTPStatusError(
            "blocked secret-body",
            request=request,
            response=response,
        )
    )

    with sync_session_factory() as session:
        _, job = _create_zjw_job_with_policy(
            session,
            source_external_id=external_id,
            source_url=source_url,
        )
        batch_id = job.batch_id
        job_id = job.id
        with pytest.raises(ImportStageError) as raised:
            prepare_standard_pdf(
                session,
                job.id,
                fetcher=fetcher,
                renderer=FakeRenderer(),
                sleeper=lambda _: None,
            )
        assert raised.value.code == "ZJW_ACCESS_RESTRICTED"
        assert raised.value.retryable is False
        assert fetcher.calls == 1
        session.refresh(job)
        assert job.error_code == "ZJW_ACCESS_RESTRICTED"
        assert job.error_detail == {
            "message": "组卷网详情访问受限",
            "retryable": False,
        }
        serialized = json.dumps(
            {
                "error_detail": job.error_detail,
                "exception": str(raised.value),
            },
            ensure_ascii=False,
        )
        assert "secret-token" not in serialized
        assert "secret-body" not in serialized
        assert "Cookie" not in serialized
        assert "Authorization" not in serialized

    with sync_session_factory() as session:
        batch = session.get(ImportBatch, batch_id)
        assert batch.discovery_status is ImportBatchDiscoveryStatus.paused
        assert batch.error_summary["reason"] == reason
        assert batch.error_summary["paused_by_detail_job"] == str(job_id)
        assert batch.restricted_count == 1
        audit = session.scalar(
            select(AuditEvent).where(
                AuditEvent.entity_id == batch_id,
                AuditEvent.action == "import.zjw_detail_restricted",
            )
        )
        assert audit is not None
        assert audit.reason == reason
        assert audit.evidence == {"retryable": False}
        audit_dump = json.dumps(audit.evidence, ensure_ascii=False)
        assert "secret" not in audit_dump
        assert "token" not in audit_dump


def test_zjw_timeout_pauses_batch_and_is_not_retryable(
    sync_session_factory,
    tmp_path,
    monkeypatch,
):
    """确认请求超时暂停批次、计入受限次数且不可重试。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    source_url = "https://zujuan.xkw.com/gzsx/shijuan/11p50701.html"
    fetcher = _RestrictedFetcher(httpx.TimeoutException("slow-secret-path"))

    with sync_session_factory() as session:
        _, job = _create_zjw_job_with_policy(
            session,
            source_external_id="50701",
            source_url=source_url,
        )
        batch_id = job.batch_id
        with pytest.raises(ImportStageError) as raised:
            prepare_standard_pdf(
                session,
                job.id,
                fetcher=fetcher,
                renderer=FakeRenderer(),
                sleeper=lambda _: None,
            )
        assert raised.value.code == "ZJW_ACCESS_RESTRICTED"
        assert raised.value.retryable is False
        assert "slow-secret-path" not in str(raised.value)
        session.refresh(job)
        assert job.error_detail == {
            "message": "组卷网详情访问受限",
            "retryable": False,
        }

    with sync_session_factory() as session:
        batch = session.get(ImportBatch, batch_id)
        assert batch.discovery_status is ImportBatchDiscoveryStatus.paused
        assert batch.error_summary["reason"] == "request_timeout"
        assert batch.restricted_count == 1


def test_zjw_detail_restriction_pauses_completed_discovery_batch(
    sync_session_factory,
    tmp_path,
    monkeypatch,
):
    """发现阶段已完成后，详情受限仍能把父 batch 标为 paused。"""

    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    source_url = "https://zujuan.xkw.com/gzsx/shijuan/11p50801.html"
    request = httpx.Request("GET", source_url)
    response = httpx.Response(403, request=request)
    fetcher = _RestrictedFetcher(
        httpx.HTTPStatusError("blocked", request=request, response=response)
    )

    with sync_session_factory() as session:
        _, job = _create_zjw_job_with_policy(
            session,
            source_external_id="50801",
            source_url=source_url,
        )
        batch = session.get(ImportBatch, job.batch_id, with_for_update=True)
        batch.discovery_status = ImportBatchDiscoveryStatus.completed
        batch.created_count = 1
        session.commit()
        batch_id = batch.id

        with pytest.raises(ImportStageError) as raised:
            prepare_standard_pdf(
                session,
                job.id,
                fetcher=fetcher,
                renderer=FakeRenderer(),
                sleeper=lambda _: None,
            )
        assert raised.value.code == "ZJW_ACCESS_RESTRICTED"

    with sync_session_factory() as session:
        batch = session.get(ImportBatch, batch_id)
        assert batch.discovery_status is ImportBatchDiscoveryStatus.paused
        assert batch.error_summary["reason"] == "access_restricted"
