"""导入任务 MinerU 阶段与质量门禁测试。"""

from __future__ import annotations

import json
from pathlib import Path
import hashlib
import uuid
from datetime import datetime, timedelta, timezone

import fitz
import pytest
from sqlalchemy import func, select

from app.api.dependencies import Identity, UserRole
from app.config import settings
from app.models import (
    AuditEvent,
    File,
    ImportBatch,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    ImportJobType,
    ModelBinding,
    ModelBindingStatus,
    ModelProviderModel,
    Paper,
    ProcessingArtifact,
)
from app.pipeline.mineru_client import MinerUError, MinerUResult
from app.services.imports.mineru_quality import validate_mineru_result
from app.services.imports.mineru_quality import _formula_delimiters_balanced
from app.services.imports.mineru_snapshot import (
    frozen_mineru_limits,
    mineru_config_snapshot,
    require_mineru_snapshot,
)
from app.services.imports.recognition import PIPELINE_MINERU_REGION
from app.services.imports.reprocessing import create_reprocess_job, reprocess_plan
from app.services.imports.stages.mineru import (
    _select_content_list,
    _Attempt,
    _lease_expired,
    _local_error,
    _localize_error,
    _mark_external_started,
    run_mineru,
)
from app.services.imports.stages.prepare_pdf import ImportStageError
from app.utils.errors import BusinessError
from tests.conftest import TestSessionLocal


USER_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")


def _result(tmp_path: Path, *, markdown: str = "# 试卷\n\n第 1 题：$x+1=2$\n") -> MinerUResult:
    root = tmp_path / "result"
    (root / "images").mkdir(parents=True)
    (root / "images" / "p1.png").write_bytes(b"png")
    markdown_path = root / "full.md"
    markdown_path.write_text(markdown, encoding="utf-8")
    content_path = root / "content_list.json"
    content_path.write_text(
        json.dumps(
            [
                {
                    "page_idx": 0,
                    "type": "text",
                    "text": "第 1 题：x+1=2",
                }
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    model_path = root / "model.json"
    model_path.write_text('[{"layout": "question"}]', encoding="utf-8")
    return MinerUResult(
        batch_id="batch-1",
        request_id="request-1",
        markdown_path=markdown_path,
        content_list_path=content_path,
        asset_dir=root,
        raw_json_paths=(model_path,),
    )


def test_complete_mineru_output_passes_quality_gate(tmp_path):
    """确认完整 MinerU 输出通过质量门禁并汇总页覆盖、图片与正文字数。"""
    summary = validate_mineru_result(_result(tmp_path), pdf_page_count=1)

    assert summary["markdown_chars"] > 10
    assert summary["covered_pages"] == [1]
    assert summary["image_count"] == 0


def test_rich_content_list_v2_passes_quality_gate(tmp_path):
    """确认内容更丰富的 content_list_v2 输出可通过质量门禁并统计覆盖页与内容块数。"""
    result = _result(
        tmp_path,
        markdown="# 试卷\n\n第 1 页完整内容。\n\n第 2 页最后一道题完整结束。\n",
    )
    result.content_list_path.write_text(
        json.dumps(
            [
                [
                    {
                        "type": "title",
                        "content": {
                            "level": 1,
                            "title_content": [
                                {"type": "text", "content": "第 1 页标题"}
                            ],
                        },
                    },
                    {
                        "type": "paragraph",
                        "content": {
                            "paragraph_content": [
                                {"type": "text", "content": "第 1 页完整内容。"}
                            ]
                        },
                    },
                ],
                [
                    {
                        "type": "paragraph",
                        "content": {
                            "paragraph_content": [
                                {
                                    "type": "text",
                                    "content": "第 2 页最后一道题完整结束。",
                                }
                            ]
                        },
                    }
                ],
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    summary = validate_mineru_result(result, pdf_page_count=2)

    assert summary["covered_pages"] == [1, 2]
    assert summary["content_blocks"] == 3


@pytest.mark.parametrize(
    ("mutate", "code"),
    [
        (lambda result: result.markdown_path.unlink(), "MINERU_OUTPUT_INCOMPLETE"),
        (
            lambda result: result.content_list_path.write_text("not-json", encoding="utf-8"),
            "MINERU_OUTPUT_INCOMPLETE",
        ),
        (
            lambda result: result.content_list_path.write_text(
                '[{"page_idx": 2, "type": "text", "text": "x"}]', encoding="utf-8"
            ),
            "MINERU_QUALITY_FAILED",
        ),
        (
            lambda result: result.markdown_path.write_text(
                "# 试卷\n\n![](images/missing.png)\n", encoding="utf-8"
            ),
            "MINERU_QUALITY_FAILED",
        ),
        (
            lambda result: result.markdown_path.write_text(
                "# 试卷\n\n公式 $x+1=2\n", encoding="utf-8"
            ),
            "MINERU_QUALITY_FAILED",
        ),
        (
            lambda result: result.markdown_path.write_text(
                "# 试卷\n\n第 1 题：内容...", encoding="utf-8"
            ),
            "MINERU_QUALITY_FAILED",
        ),
    ],
)
def test_invalid_mineru_outputs_fail_quality_gate(tmp_path, mutate, code):
    """确认产物缺失或非法时质量门禁抛出对应的不可重试错误码。"""
    result = _result(tmp_path)
    mutate(result)

    with pytest.raises(ImportStageError) as raised:
        validate_mineru_result(result, pdf_page_count=1)

    assert raised.value.code == code
    assert raised.value.retryable is False


def test_content_list_with_only_page_metadata_fails(tmp_path):
    """确认 content_list 只有页元数据没有正文时判定质量失败。"""
    result = _result(tmp_path)
    result.content_list_path.write_text(
        json.dumps(
            [
                {
                    "page_idx": 0,
                    "type": "page_info",
                    "page_size": [1000, 1400],
                    "page_no": 1,
                }
            ]
        ),
        encoding="utf-8",
    )

    with pytest.raises(ImportStageError) as raised:
        validate_mineru_result(result, pdf_page_count=1)

    assert raised.value.code == "MINERU_QUALITY_FAILED"


def test_last_page_text_missing_from_markdown_is_silent_truncation(tmp_path):
    """确认末页正文未进入 Markdown 时按静默截断判失败。"""
    result = _result(tmp_path, markdown="# 试卷\n\n第 1 页完整内容。\n")
    result.content_list_path.write_text(
        json.dumps(
            [
                {"page_idx": 0, "type": "text", "text": "第 1 页完整内容。"},
                {
                    "page_idx": 1,
                    "type": "text",
                    "text": "第 2 页最后一道题完整结束。",
                    "bbox": [20, 100, 900, 500],
                    "page_size": [1000, 1400],
                },
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    with pytest.raises(ImportStageError) as raised:
        validate_mineru_result(result, pdf_page_count=2)

    assert raised.value.code == "MINERU_QUALITY_FAILED"


def test_middle_page_metadata_only_does_not_count_as_page_coverage(tmp_path):
    """确认中间页只有页元数据不算页覆盖，质量门禁判失败且不可重试。"""
    result = _result(
        tmp_path,
        markdown="# 试卷\n\n第 1 页完整内容。\n\n第 3 页完整内容。\n",
    )
    result.content_list_path.write_text(
        json.dumps(
            [
                {"page_idx": 0, "type": "text", "text": "第 1 页完整内容。"},
                {"page_idx": 1, "type": "page_info", "page_size": [1000, 1400]},
                {"page_idx": 2, "type": "text", "text": "第 3 页完整内容。"},
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    with pytest.raises(ImportStageError) as raised:
        validate_mineru_result(result, pdf_page_count=3)

    assert raised.value.code == "MINERU_QUALITY_FAILED"
    assert raised.value.retryable is False


@pytest.mark.parametrize("reference", ["images/missing.png", "../outside.png"])
def test_content_list_image_reference_must_be_safe_existing_file(
    tmp_path, reference
):
    """确认 content_list 图片引用必须是指向解包目录内的已存在文件，否则判失败。"""
    result = _result(tmp_path, markdown="# 试卷\n\n第 1 页图片题。\n")
    result.content_list_path.write_text(
        json.dumps(
            [{"page_idx": 0, "type": "image", "img_path": reference}],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    with pytest.raises(ImportStageError) as raised:
        validate_mineru_result(result, pdf_page_count=1)

    assert raised.value.code == "MINERU_QUALITY_FAILED"
    assert raised.value.retryable is False


@pytest.mark.parametrize("reference", ["images/missing.png", "../outside.png"])
def test_markdown_image_reference_must_be_safe_existing_file(tmp_path, reference):
    """确认 Markdown 图片引用缺失或越界时质量门禁判失败且不可重试。"""
    result = _result(
        tmp_path,
        markdown=f"# 试卷\n\n第 1 题：$x+1=2$\n\n![]({reference})\n",
    )

    with pytest.raises(ImportStageError) as raised:
        validate_mineru_result(result, pdf_page_count=1)

    assert raised.value.code == "MINERU_QUALITY_FAILED"
    assert raised.value.retryable is False


def test_markdown_image_symlink_outside_unpack_root_fails(tmp_path):
    """确认 Markdown 图片指向解包目录外的符号链接时判失败。"""
    result = _result(
        tmp_path,
        markdown="# 试卷\n\n第 1 题：$x+1=2$\n\n![](images/link.png)\n",
    )
    outside = tmp_path / "outside.png"
    outside.write_bytes(b"png")
    (result.asset_dir / "images" / "link.png").symlink_to(outside)

    with pytest.raises(ImportStageError) as raised:
        validate_mineru_result(result, pdf_page_count=1)

    assert raised.value.code == "MINERU_QUALITY_FAILED"
    assert raised.value.retryable is False


def test_image_block_caption_does_not_bypass_invalid_reference(tmp_path):
    """确认图片块说明文字不能绕过非法图片引用校验。"""
    result = _result(tmp_path, markdown="# 试卷\n\n第 1 页图片题说明。\n")
    result.content_list_path.write_text(
        json.dumps(
            [
                {
                    "page_idx": 0,
                    "type": "image",
                    "caption": "第 1 页图片题说明。",
                    "img_path": "images/missing.png",
                }
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    with pytest.raises(ImportStageError) as raised:
        validate_mineru_result(result, pdf_page_count=1)

    assert raised.value.code == "MINERU_QUALITY_FAILED"
    assert raised.value.retryable is False


@pytest.mark.parametrize("flag", ["is_truncated", "truncated"])
def test_content_list_explicit_truncation_marker_fails(tmp_path, flag):
    """确认 content_list 显式截断标记会让质量门禁判失败。"""
    result = _result(tmp_path)
    result.content_list_path.write_text(
        json.dumps(
            [{"page_idx": 0, "type": "text", "text": "第 1 题完整内容", flag: True}],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    with pytest.raises(ImportStageError) as raised:
        validate_mineru_result(result, pdf_page_count=1)

    assert raised.value.code == "MINERU_QUALITY_FAILED"


@pytest.mark.parametrize(
    "markdown",
    [
        "# 试卷\n\n公式 $x+1=2",
        "# 试卷\n\n公式 \\(x+1=2",
        "# 试卷\n\n公式 \\[x+1=2\\)",
        "# 试卷\n\n公式 \\)x+1=2\\(",
        "# 试卷\n\n公式 $x \\(y$ z\\)",
    ],
)
def test_all_markdown_formula_delimiters_must_be_balanced(tmp_path, markdown):
    """确认 Markdown 各类公式定界符必须成对闭合，未闭合即判失败。"""
    result = _result(tmp_path, markdown=markdown)

    with pytest.raises(ImportStageError) as raised:
        validate_mineru_result(result, pdf_page_count=1)

    assert raised.value.code == "MINERU_QUALITY_FAILED"


def test_naive_lease_timestamp_is_recoverable():
    """确认无时区的租约过期时间按可解析时间处理并判定已过期。"""
    assert _lease_expired({"attempt_expires_at": "2026-01-01T00:00:00"}) is True


def test_crossed_formula_delimiters_are_rejected():
    """确认交叉嵌套的公式定界符被判为不平衡。"""
    assert _formula_delimiters_balanced("$x \\(y$ z\\)") is False


@pytest.mark.parametrize(
    "code",
    [
        "MINERU_FAILED",
        "MINERU_CANCELLED",
        "MINERU_COMMIT_FAILED",
        "MINERU_OUTPUT_INCOMPLETE",
        "MINERU_ATTEMPT_STALE",
    ],
)
def test_local_mineru_stage_errors_are_not_retryable(code):
    """确认本地 MinerU 阶段错误码一律标记为不可重试。"""
    assert _local_error(code, "本地错误").retryable is False


@pytest.mark.parametrize(
    "code",
    ["INVALID_PDF", "INVALID_FILE_CHECKSUM", "FILE_NOT_READABLE"],
)
def test_local_file_validation_errors_are_not_retryable(code):
    """确认本地文件校验错误经本地化处理后统一置为不可重试并保留安全文案。"""
    source = ImportStageError(code, "本地文件校验失败", retryable=True)

    normalized = _localize_error(source)

    assert normalized.code == code
    assert normalized.safe_message == source.safe_message
    assert normalized.retryable is False


class FakeClient:
    """模拟 MinerU 客户端：记录提交与轮询次数，并按需抛出轮询错误。"""
    def __init__(self, result: MinerUResult, *, poll_error: Exception | None = None):
        self.result = result
        self.poll_error = poll_error
        self.submit_calls = 0
        self.poll_calls = 0

    async def submit_file(
        self,
        file_path,
        *,
        content_factory=None,
        cancel_requested=None,
    ):
        """校验待上传 PDF 内容并支持内容工厂重放，返回固定 batch_id。"""
        self.submit_calls += 1
        if content_factory is None:
            content = file_path.read_bytes()
        else:
            content = b"".join([chunk async for chunk in content_factory()])
            replay = b"".join([chunk async for chunk in content_factory()])
            assert replay == content
        assert content.startswith(b"%PDF")
        assert cancel_requested is None or not cancel_requested()
        return self.result.batch_id

    async def poll_result(self, batch_id, output_dir, *, cancel_requested=None):
        """累加轮询次数并校验 batch_id，按配置抛出轮询错误或返回结果。"""
        self.poll_calls += 1
        assert batch_id == self.result.batch_id
        if self.poll_error:
            raise self.poll_error
        return self.result


def test_run_mineru_persists_complete_result_and_is_idempotent(
    sync_session_factory, tmp_path, monkeypatch
):
    """确认 MinerU 成功结果落库并写入质量摘要，重复执行保持幂等。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    result = _result(tmp_path)
    client = FakeClient(result)
    with sync_session_factory() as session:
        job_id = _create_ready_job(session, settings.STORAGE_ROOT)
        artifact = run_mineru(session, job_id, client=client)
        repeated = run_mineru(session, job_id, client=client)

        assert artifact.id == repeated.id
        assert client.submit_calls == 1
        assert client.poll_calls == 1
        artifacts = session.scalars(
            select(ProcessingArtifact).where(ProcessingArtifact.import_job_id == job_id)
        ).all()
        assert {item.artifact_type for item in artifacts} == {
            "standard_pdf",
            "mineru_markdown",
            "mineru_content_list",
            "mineru_image",
            "mineru_raw_json",
        }
        raw_artifacts = [
            item for item in artifacts if item.artifact_type == "mineru_raw_json"
        ]
        assert len(raw_artifacts) == 1
        assert raw_artifacts[0].artifact_metadata["relative_path"] == "model.json"
        job = session.get(ImportJob, job_id)
        assert job.current_stage == ImportJobStage.splitting
        assert job.status == ImportJobStatus.running
        assert job.stage_states["mineru"]["quality"]["covered_pages"] == [1]
        assert job.stage_outputs["mineru"]["raw_json"] == [
            str(raw_artifacts[0].id)
        ]


def test_mineru_commit_failure_cleans_raw_json_rows_and_files(
    sync_session_factory, tmp_path, monkeypatch
):
    """确认 MinerU 提交失败时回滚产物行并清理已写出的 json 与 md 文件。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    with sync_session_factory() as session:
        job_id = _create_ready_job(session, settings.STORAGE_ROOT)
        baseline_files = session.scalar(select(func.count()).select_from(File))
        real_commit = session.commit
        commit_calls = 0

        def fail_publish_commit():
            nonlocal commit_calls
            commit_calls += 1
            if commit_calls == 4:
                raise RuntimeError("forced publish commit failure")
            return real_commit()

        monkeypatch.setattr(session, "commit", fail_publish_commit)

        with pytest.raises(ImportStageError) as raised:
            run_mineru(session, job_id, client=FakeClient(_result(tmp_path)))

        assert raised.value.code == "MINERU_COMMIT_FAILED"
        assert session.scalar(select(func.count()).select_from(File)) == baseline_files
        assert session.scalars(
            select(ProcessingArtifact).where(
                ProcessingArtifact.import_job_id == job_id,
                ProcessingArtifact.artifact_type != "standard_pdf",
            )
        ).all() == []
        assert not list(settings.STORAGE_ROOT.rglob("*.json"))
        assert not list(settings.STORAGE_ROOT.rglob("*.md"))


def test_submit_success_then_poll_failure_keeps_external_call_marker(
    sync_session_factory, tmp_path, monkeypatch
):
    """确认提交成功但轮询失败时保留外部调用标记与 batch_id，且错误详情不含敏感路径。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    result = _result(tmp_path)
    client = FakeClient(result, poll_error=RuntimeError("token=/secret absolute=/tmp/private"))
    with sync_session_factory() as session:
        job_id = _create_ready_job(session, settings.STORAGE_ROOT)

        with pytest.raises(ImportStageError) as raised:
            run_mineru(session, job_id, client=client)

        assert raised.value.code == "MINERU_FAILED"
        job = session.get(ImportJob, job_id)
        assert job.stage_states["mineru"]["external_call_started"] is True
        assert job.stage_states["mineru"]["batch_id"] == "batch-1"
        assert "/tmp/private" not in str(job.error_detail)
        assert "secret" not in str(job.error_detail)


def test_active_mineru_lease_cannot_be_reclaimed(
    sync_session_factory, tmp_path, monkeypatch
):
    """确认活跃 MinerU 租约不可被抢占，抛 MINERU_IN_PROGRESS 且不发起提交。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    client = FakeClient(_result(tmp_path))
    token = str(uuid.uuid4())
    with sync_session_factory() as session:
        job_id = _create_ready_job(session, settings.STORAGE_ROOT)
        job = session.get(ImportJob, job_id, with_for_update=True)
        job.stage_states = {
            **job.stage_states,
            "mineru": {
                "status": "running",
                "attempt_token": token,
                "attempt_expires_at": (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat(),
            },
        }
        session.commit()

        with pytest.raises(ImportStageError) as raised:
            run_mineru(session, job_id, client=client)

        assert raised.value.code == "MINERU_IN_PROGRESS"
        assert client.submit_calls == 0
        session.refresh(job)
        assert job.stage_states["mineru"]["attempt_token"] == token


def test_expired_mineru_lease_can_be_reclaimed(
    sync_session_factory, tmp_path, monkeypatch
):
    """确认过期 MinerU 租约可被重新领取并成功完成阶段。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    client = FakeClient(_result(tmp_path))
    old_token = str(uuid.uuid4())
    with sync_session_factory() as session:
        job_id = _create_ready_job(session, settings.STORAGE_ROOT)
        job = session.get(ImportJob, job_id, with_for_update=True)
        job.stage_states = {
            **job.stage_states,
            "mineru": {
                "status": "running",
                "attempt_token": old_token,
                "attempt_expires_at": (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(),
            },
        }
        session.commit()

        run_mineru(session, job_id, client=client)

        session.refresh(job)
        assert job.stage_states["mineru"]["attempt_token"] != old_token
        assert job.stage_states["mineru"]["status"] == "succeeded"


def test_submit_then_cancel_still_persists_external_call_evidence(
    sync_session_factory, tmp_path, monkeypatch
):
    """确认提交后被取消仍持久化外部调用证据与 batch_id。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    result = _result(tmp_path)
    with sync_session_factory() as session:
        job_id = _create_ready_job(session, settings.STORAGE_ROOT)

        class CancellingAfterSubmit(FakeClient):
            async def submit_file(
                self,
                file_path,
                *,
                content_factory=None,
                cancel_requested=None,
            ):
                batch_id = await super().submit_file(
                    file_path,
                    content_factory=content_factory,
                    cancel_requested=cancel_requested,
                )
                with sync_session_factory() as other:
                    job = other.get(ImportJob, job_id, with_for_update=True)
                    job.cancel_requested = True
                    other.commit()
                return batch_id

        with pytest.raises(ImportStageError) as raised:
            run_mineru(session, job_id, client=CancellingAfterSubmit(result))

        assert raised.value.code == "MINERU_CANCELLED"
        job = session.get(ImportJob, job_id)
        assert job.stage_states["mineru"]["external_call_started"] is True
        assert job.stage_states["mineru"]["mineru_batch_id"] == "batch-1"


def test_pdf_validation_failure_marks_job_failed_and_audited(
    sync_session_factory, tmp_path, monkeypatch
):
    """确认 PDF 校验失败时任务置失败并写 import.mineru_failed 审计。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    with sync_session_factory() as session:
        job_id = _create_ready_job(session, settings.STORAGE_ROOT)
        artifact = session.scalar(
            select(ProcessingArtifact).where(
                ProcessingArtifact.import_job_id == job_id,
                ProcessingArtifact.artifact_type == "standard_pdf",
            )
        )
        file_rec = session.get(File, artifact.file_id)
        (settings.STORAGE_ROOT / file_rec.storage_key).write_bytes(b"not a pdf")

        with pytest.raises(ImportStageError):
            run_mineru(session, job_id, client=FakeClient(_result(tmp_path)))

        job = session.get(ImportJob, job_id)
        assert job.status == ImportJobStatus.failed
        assert job.current_stage == ImportJobStage.mineru
        assert session.scalar(
            select(AuditEvent).where(
                AuditEvent.import_job_id == job_id,
                AuditEvent.action == "import.mineru_failed",
            )
        ) is not None


def _create_ready_job(session, storage_root: Path) -> uuid.UUID:
    document = fitz.open()
    page = document.new_page()
    page.insert_text((72, 72), "paper")
    content = document.tobytes()
    document.close()
    file_id = uuid.uuid4()
    storage_key = f"uploads/{file_id}.pdf"
    path = storage_root / storage_key
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    file_rec = File(
        id=file_id,
        storage_key=storage_key,
        original_filename="paper.pdf",
        mime_type="application/pdf",
        size_bytes=len(content),
        sha256=hashlib.sha256(content).hexdigest(),
        file_type="standard_pdf",
    )
    batch = ImportBatch(created_by=USER_ID, source="local_upload", input_payload={})
    paper = Paper(paper_title="测试试卷", source_provider="local_upload", standard_file_id=file_id)
    session.add_all([file_rec, batch, paper])
    session.flush()
    job = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.initial_import,
        status=ImportJobStatus.running,
        current_stage=ImportJobStage.mineru,
        stage_states={"preparing_pdf": {"status": "succeeded"}},
        stage_inputs={},
        stage_outputs={},
    )
    session.add(job)
    session.flush()
    paper.created_by_job_id = job.id
    session.add(
        ProcessingArtifact(
            import_job_id=job.id,
            file_id=file_id,
            stage=ImportJobStage.preparing_pdf,
            artifact_type="standard_pdf",
            artifact_version="1",
            checksum=file_rec.sha256,
            artifact_metadata={"page_count": 1},
        )
    )
    session.commit()
    return job.id


def _region_layout(backend: str = "vlm") -> dict:
    return {
        "_version_name": "3.4.4",
        "_backend": backend,
        "pdf_info": [
            {
                "page_idx": 0,
                "page_size": [595, 842],
                "para_blocks": [],
                "discarded_blocks": [],
            }
        ],
    }


def _region_result(tmp_path: Path, *, markdown: str = "$x", backend: str = "vlm") -> MinerUResult:
    result = _result(tmp_path, markdown=markdown)
    (result.asset_dir / "layout.json").write_text(
        json.dumps(_region_layout(backend)), encoding="utf-8"
    )
    return result


def _use_region_pipeline(session, job_id: uuid.UUID) -> None:
    job = session.get(ImportJob, job_id)
    job.stage_inputs = {
        "pipeline_version": "mineru-region-v1",
        "recognition_mode": "vision_llm",
        "review_policy": "two-human-gates-v1",
        "mineru_config": mineru_config_snapshot(),
    }
    session.commit()


@pytest.mark.parametrize("backend", ["hybrid", "vlm"])
def test_region_mineru_keeps_formula_errors_and_routes_to_locating(
    sync_session_factory, tmp_path, monkeypatch, backend
):
    """确认新流水线保留公式错误不阻断，并记录解析版本与指纹后进入定位阶段。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    result = _region_result(tmp_path, markdown="# 试卷\n\n公式 $x+1=2", backend=backend)
    with pytest.raises(ImportStageError) as legacy:
        validate_mineru_result(result, pdf_page_count=1)
    assert legacy.value.code == "MINERU_QUALITY_FAILED"
    client = FakeClient(result)
    with sync_session_factory() as session:
        job_id = _create_ready_job(session, settings.STORAGE_ROOT)
        _use_region_pipeline(session, job_id)
        run_mineru(session, job_id, client=client)
        repeated = run_mineru(session, job_id, client=client)
        job = session.get(ImportJob, job_id)
        assert repeated.artifact_type == "mineru_markdown"
        assert client.submit_calls == 1
        assert client.poll_calls == 1
        assert job.current_stage == ImportJobStage.locating_questions
        assert job.stage_states["mineru"]["quality"]["text_quality_gate"] == "not_applied"
        assert job.stage_states["mineru"]["quality"]["parser_version"] == "3.4.4"
        assert job.stage_states["mineru"]["quality"]["parser_backend"] == backend
        assert job.stage_states["mineru"]["mineru_fingerprint"]


def test_submitted_batch_is_polled_again_instead_of_reuploaded(
    sync_session_factory, tmp_path, monkeypatch
):
    """确认已提交批次重试时只再次轮询，不重复上传 PDF。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    result = _result(tmp_path)

    class PollOnce(FakeClient):
        async def poll_result(self, batch_id, output_dir, *, cancel_requested=None):
            if self.poll_calls == 0:
                self.poll_calls += 1
                raise MinerUError("MINERU_POLL_TIMEOUT", "MinerU 轮询超过总时限", retryable=True)
            return await super().poll_result(
                batch_id, output_dir, cancel_requested=cancel_requested
            )

    client = PollOnce(result)
    with sync_session_factory() as session:
        job_id = _create_ready_job(session, settings.STORAGE_ROOT)
        with pytest.raises(ImportStageError):
            run_mineru(session, job_id, client=client)
        run_mineru(session, job_id, client=client)
        job = session.get(ImportJob, job_id)
        assert client.submit_calls == 1
        assert client.poll_calls == 2
        assert job.stage_states["mineru"]["submit_count"] == 1
        assert job.stage_states["mineru"]["poll_count"] == 2
        assert job.current_stage == ImportJobStage.splitting


def test_region_poll_budget_does_not_upload_the_pdf_again(
    sync_session_factory, tmp_path, monkeypatch
):
    """确认轮询预算耗尽时报 MINERU_POLL_BUDGET 且不再上传 PDF。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    monkeypatch.setattr(settings, "MINERU_MAX_POLLS", 1)
    result = _region_result(tmp_path, markdown="# 试卷\n\n第 1 题：$x+1=2$\n")
    client = FakeClient(result, poll_error=MinerUError("MINERU_POLL_TIMEOUT", "超时", retryable=True))
    with sync_session_factory() as session:
        job_id = _create_ready_job(session, settings.STORAGE_ROOT)
        _use_region_pipeline(session, job_id)
        with pytest.raises(ImportStageError):
            run_mineru(session, job_id, client=client)
        with pytest.raises(ImportStageError) as raised:
            run_mineru(session, job_id, client=client)
        assert raised.value.code == "MINERU_POLL_BUDGET"
        assert client.submit_calls == 1
        assert client.poll_calls == 1


def test_region_fingerprint_mismatch_does_not_reuse_or_resubmit(
    sync_session_factory, tmp_path, monkeypatch
):
    """确认指纹不匹配时既不复用既有批次也不重新提交。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    result = _region_result(tmp_path, markdown="# 试卷\n\n第 1 题：$x+1=2$\n")
    client = FakeClient(result)
    with sync_session_factory() as session:
        job_id = _create_ready_job(session, settings.STORAGE_ROOT)
        _use_region_pipeline(session, job_id)
        run_mineru(session, job_id, client=client)
        job = session.get(ImportJob, job_id, with_for_update=True)
        state = dict(job.stage_states["mineru"])
        state["mineru_fingerprint"] = "0" * 64
        job.stage_states = {**job.stage_states, "mineru": state}
        session.commit()
        with pytest.raises(ImportStageError) as raised:
            run_mineru(session, job_id, client=client)
        assert raised.value.code == "MINERU_FINGERPRINT_MISMATCH"
        assert client.submit_calls == 1


def test_late_external_start_does_not_overwrite_a_new_attempt(
    sync_session_factory, tmp_path, monkeypatch
):
    """确认迟到的外部调用开始标记不会覆盖新尝试的 token 与 batch_id。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    with sync_session_factory() as session:
        job_id = _create_ready_job(session, settings.STORAGE_ROOT)
        job = session.get(ImportJob, job_id, with_for_update=True)
        job.stage_states = {
            **job.stage_states,
            "mineru": {
                "status": "running",
                "attempt_token": "current-token",
                "batch_id": "old-batch",
                "mineru_batch_id": "old-batch",
            },
        }
        session.commit()
        attempt = _Attempt(
            job.id,
            job.paper_id,
            "stale-token",
            "mineru-v2",
            uuid.uuid4(),
            "2",
            uuid.uuid4(),
            "a" * 64,
            1,
        )
        with pytest.raises(ImportStageError) as raised:
            _mark_external_started(session, attempt, "new-batch")
        assert raised.value.code == "MINERU_ATTEMPT_STALE"
        session.refresh(job)
        assert job.stage_states["mineru"]["attempt_token"] == "current-token"
        assert job.stage_states["mineru"]["batch_id"] == "old-batch"



def test_same_pipeline_choice_does_not_choose_configuration_source():
    """流水线选择与参数来源正交，省略／显式同版本具有同一计划。"""
    parent = {
        "pipeline_version": PIPELINE_MINERU_REGION,
        "mineru_config": {"max_submits": 2, "max_polls": 4},
    }
    original = dict(parent)
    kept = reprocess_plan(parent, None, "reparse")
    assert kept == {"pipeline_version": PIPELINE_MINERU_REGION}
    explicit = reprocess_plan(parent, PIPELINE_MINERU_REGION, "reparse")
    assert explicit == kept
    assert parent == original


def test_select_content_list_rejects_same_priority_duplicates(tmp_path):
    """确认同优先级出现多个 content_list 时判 MINERU_OUTPUT_AMBIGUOUS。"""
    root = tmp_path / "out"
    (root / "a").mkdir(parents=True)
    (root / "b").mkdir()
    (root / "a" / "content_list.json").write_text("[1]", encoding="utf-8")
    (root / "b" / "content_list.json").write_text("[2]", encoding="utf-8")
    with pytest.raises(ImportStageError) as raised:
        _select_content_list(root)
    assert raised.value.code == "MINERU_OUTPUT_AMBIGUOUS"


def test_historical_mineru_budget_is_not_replaced_by_live_settings(monkeypatch):
    """确认历史任务预算不被在线设置覆盖，缺失预算时拒绝改写。"""
    snapshot = mineru_config_snapshot()
    historical = {**snapshot, "max_submits": 2, "max_polls": 4}
    monkeypatch.setattr(settings, "MINERU_MAX_SUBMITS", 9)
    monkeypatch.setattr(settings, "MINERU_MAX_POLLS", 9)
    kept = require_mineru_snapshot(historical)
    assert kept is historical
    assert frozen_mineru_limits(historical) == (2, 4)
    missing = dict(snapshot)
    missing.pop("max_submits")
    with pytest.raises(BusinessError, match="未改写历史预算"):
        require_mineru_snapshot(missing)


def test_region_content_list_metadata_names_the_selected_file(
    sync_session_factory, tmp_path, monkeypatch
):
    """确认选用 content_list_v2 时元数据与落盘内容都指向该文件。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    result = _region_result(tmp_path, markdown="# 试卷\n\n第 1 题：$x+1=2$\n")
    (result.asset_dir / "content_list.json").unlink()
    (result.asset_dir / "content_list_v2.json").write_text(
        '[{"page_idx": 0, "type": "text", "text": "selected-v2"}]',
        encoding="utf-8",
    )
    nested = result.asset_dir / "nested"
    nested.mkdir()
    (nested / "content_list.json").write_text(
        '[{"page_idx": 0, "type": "text", "text": "decoy"}]',
        encoding="utf-8",
    )
    with sync_session_factory() as session:
        job_id = _create_ready_job(session, settings.STORAGE_ROOT)
        _use_region_pipeline(session, job_id)
        run_mineru(session, job_id, client=FakeClient(result))
        content = session.scalar(
            select(ProcessingArtifact).where(
                ProcessingArtifact.import_job_id == job_id,
                ProcessingArtifact.artifact_type == "mineru_content_list",
            )
        )
        assert content.artifact_metadata["content_list_file"] == "content_list_v2.json"
        stored = session.get(File, content.file_id)
        text = (settings.STORAGE_ROOT / stored.storage_key).read_text(encoding="utf-8")
        assert "selected-v2" in text
        assert "decoy" not in text
        job = session.get(ImportJob, job_id)
        assert job.stage_states["mineru"]["quality"]["content_list_file"] == "content_list_v2.json"


def test_region_config_or_cancel_does_not_count_as_submit(
    sync_session_factory, tmp_path, monkeypatch
):
    """确认配置校验失败或任务已取消都不计入提交次数。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    client = FakeClient(_region_result(tmp_path))
    with sync_session_factory() as session:
        job_id = _create_ready_job(session, settings.STORAGE_ROOT)
        _use_region_pipeline(session, job_id)
        job = session.get(ImportJob, job_id, with_for_update=True)
        inputs = dict(job.stage_inputs)
        config = dict(inputs["mineru_config"])
        config["request_parameters"] = {"is_ocr": False, "model_version": "other"}
        inputs["mineru_config"] = config
        job.stage_inputs = inputs
        session.commit()
        with pytest.raises(ImportStageError) as raised:
            run_mineru(session, job_id, client=client)
        assert raised.value.code == "MINERU_CONFIG_MISMATCH"
        assert client.submit_calls == 0
        assert client.poll_calls == 0
        session.refresh(job)
        state = job.stage_states["mineru"]
        assert state.get("submit_count", 0) == 0
        assert state.get("submit_attempt_count", 0) == 0
        assert state.get("poll_count", 0) == 0

        cancelled_id = _create_ready_job(session, settings.STORAGE_ROOT)
        _use_region_pipeline(session, cancelled_id)
        cancelled = session.get(ImportJob, cancelled_id, with_for_update=True)
        cancelled.cancel_requested = True
        session.commit()
        with pytest.raises(ImportStageError) as cancelled_error:
            run_mineru(session, cancelled_id, client=client)
        assert cancelled_error.value.code == "MINERU_CANCELLED"
        assert client.submit_calls == 0
        session.refresh(cancelled)
        cancelled_state = cancelled.stage_states["mineru"]
        assert cancelled_state.get("submit_count", 0) == 0
        assert cancelled_state.get("submit_attempt_count", 0) == 0


def test_failed_submit_reserves_attempt_but_not_successful_batch(
    sync_session_factory, tmp_path, monkeypatch
):
    """确认提交失败占用尝试额度但不计成功提交，超限报 MINERU_SUBMIT_BUDGET。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    monkeypatch.setattr(settings, "MINERU_MAX_SUBMITS", 1)

    class FailSubmit(FakeClient):
        async def submit_file(self, file_path, *, content_factory=None, cancel_requested=None):
            self.submit_calls += 1
            raise MinerUError("MINERU_UPSTREAM", "上传失败", retryable=True)

    client = FailSubmit(_region_result(tmp_path))
    with sync_session_factory() as session:
        job_id = _create_ready_job(session, settings.STORAGE_ROOT)
        _use_region_pipeline(session, job_id)
        with pytest.raises(ImportStageError):
            run_mineru(session, job_id, client=client)
        job = session.get(ImportJob, job_id)
        assert job.stage_states["mineru"]["submit_attempt_count"] == 1
        assert job.stage_states["mineru"]["submit_count"] == 0
        assert job.stage_states["mineru"]["poll_count"] == 0
        assert client.poll_calls == 0
        with pytest.raises(ImportStageError) as raised:
            run_mineru(session, job_id, client=client)
        assert raised.value.code == "MINERU_SUBMIT_BUDGET"
        assert client.submit_calls == 1


def test_region_poll_budget_stays_frozen_when_settings_change(
    sync_session_factory, tmp_path, monkeypatch
):
    """确认在线设置变化不影响已冻结的历史轮询预算。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    client = FakeClient(
        _region_result(tmp_path),
        poll_error=MinerUError("MINERU_POLL_TIMEOUT", "超时", retryable=True),
    )
    with sync_session_factory() as session:
        job_id = _create_ready_job(session, settings.STORAGE_ROOT)
        _use_region_pipeline(session, job_id)
        monkeypatch.setattr(settings, "MINERU_MAX_POLLS", 1)
        with pytest.raises(ImportStageError):
            run_mineru(session, job_id, client=client)
        with pytest.raises(ImportStageError) as raised:
            run_mineru(session, job_id, client=client)
        assert raised.value.code != "MINERU_POLL_BUDGET"
        job = session.get(ImportJob, job_id)
        assert client.submit_calls == 1
        assert client.poll_calls == 2
        assert job.stage_states["mineru"]["submit_count"] == 1
        assert job.stage_states["mineru"]["poll_count"] == 2
        assert job.stage_states["mineru"]["submit_attempt_count"] == 1


def _parent_region_inputs() -> dict:
    return {
        "pipeline_version": PIPELINE_MINERU_REGION,
        "recognition_mode": "vision_llm",
        "review_policy": "two-human-gates-v1",
        "mineru_config": {
            "config_ref": "application_mineru",
            "config_revision": "parent-revision",
            "request_parameters": {"is_ocr": True, "model_version": "vlm-parent"},
            "artifact_schema_version": "mineru-layout-3.4.4-v1",
            "parser_version": None,
            "max_submits": 2,
            "max_polls": 4,
        },
        "layout_config": {"marker": "parent-layout"},
        "layout_binding": {"binding_id": "parent-layout"},
        "extract_binding": {"binding_id": "parent-extract"},
    }


async def _region_parent(session, stage_inputs: dict) -> uuid.UUID:
    payload = b"%PDF-1.4 parent"
    digest = hashlib.sha256(payload).hexdigest()
    file_id = uuid.uuid4()
    session.add(
        File(
            id=file_id,
            storage_key=f"uploads/{file_id}.pdf",
            original_filename="paper.pdf",
            mime_type="application/pdf",
            size_bytes=len(payload),
            sha256=digest,
            file_type="standard_pdf",
        )
    )
    batch = ImportBatch(created_by=USER_ID, source="local_upload", input_payload={})
    paper = Paper(
        paper_title="重新处理",
        source_provider="local_upload",
        standard_file_id=file_id,
    )
    session.add_all([batch, paper])
    await session.flush()
    job = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.initial_import,
        status=ImportJobStatus.succeeded,
        current_stage=ImportJobStage.mineru,
        stage_inputs=stage_inputs,
        stage_states={},
        stage_outputs={},
    )
    session.add(job)
    await session.flush()
    session.add(
        ProcessingArtifact(
            import_job_id=job.id,
            file_id=file_id,
            stage=ImportJobStage.preparing_pdf,
            artifact_type="standard_pdf",
            artifact_version="2",
            checksum=digest,
            artifact_metadata={"page_count": 1},
        )
    )
    await session.commit()
    return job.id


@pytest.mark.asyncio
async def test_reprocess_incomplete_legacy_requires_explicit_current(
    active_embedding_binding, monkeypatch
):
    """历史不完整快照不能默认继承，也不改写父任务或其预算。"""
    del active_embedding_binding
    parent_inputs = _parent_region_inputs()
    async with TestSessionLocal() as session:
        parent_id = await _region_parent(session, parent_inputs)
    monkeypatch.setattr(settings, "MINERU_MODEL_VERSION", "vlm-live")
    monkeypatch.setattr(settings, "MINERU_MAX_SUBMITS", 9)
    monkeypatch.setattr(settings, "MINERU_MAX_POLLS", 9)
    async with TestSessionLocal() as session:
        with pytest.raises(BusinessError, match="current"):
            await create_reprocess_job(
                session,
                job_id=parent_id,
                mode="reparse",
                identity=Identity(user_id=USER_ID, role=UserRole.admin),
            )
    async with TestSessionLocal() as session:
        parent = await session.get(ImportJob, parent_id)
        assert parent.stage_inputs == parent_inputs


@pytest.mark.asyncio
async def test_explicit_reprocess_freezes_new_config_without_changing_parent(
    active_embedding_binding, monkeypatch
):
    """确认显式重跑冻结新的 MinerU 配置与定位绑定，且不改动父任务快照。"""
    from cryptography.fernet import Fernet
    from app.services.secrets import encrypt_secret
    monkeypatch.setattr(settings, "MODEL_SECRET_ENCRYPTION_KEY", Fernet.generate_key().decode())
    parent_inputs = _parent_region_inputs()
    async with TestSessionLocal() as session:
        embedding = await session.get(ModelBinding, active_embedding_binding)
        from app.models import ModelProviderRevision
        revision = await session.get(ModelProviderRevision, embedding.provider_revision_id)
        revision.api_key_ciphertext = encrypt_secret("offline-placeholder")
        revision.model_configs = [{"id": "vision-current", "supports_images": True, "supports_chat": True, "max_output_tokens": 32768}]
        session.add(
            ModelProviderModel(
                provider_id=embedding.provider_id,
                model_id="vision-current",
                display_name="vision-current",
                supports_images=True,
                max_output_tokens=32768,
            )
        )
        session.add_all(
            [
                ModelBinding(
                    purpose="question_extract_vision",
                    provider_id=embedding.provider_id,
                    provider_revision_id=embedding.provider_revision_id,
                    model_name="vision-current",
                    parameters={"supports_images": True, "timeout_seconds": 30},
                    config_version=1000,
                    status=ModelBindingStatus.active,
                    is_enabled=True,
                    created_by=USER_ID,
                    updated_by=USER_ID,
                ),
                ModelBinding(
                    purpose="question_review",
                    provider_id=embedding.provider_id,
                    provider_revision_id=embedding.provider_revision_id,
                    model_name="vision-current",
                    parameters={"supports_images": True, "timeout_seconds": 30},
                    config_version=1001,
                    status=ModelBindingStatus.active,
                    is_enabled=True,
                    created_by=USER_ID,
                    updated_by=USER_ID,
                ),
            ]
        )
        parent_id = await _region_parent(session, parent_inputs)
    monkeypatch.setattr(settings, "MINERU_REGION_ENABLED", True)
    monkeypatch.setattr(settings, "MINERU_TOKEN", "test-token")
    monkeypatch.setattr(settings, "MINERU_MODEL_VERSION", "vlm-current")
    monkeypatch.setattr(settings, "MINERU_MAX_SUBMITS", 7)
    monkeypatch.setattr(settings, "MINERU_MAX_POLLS", 8)
    async with TestSessionLocal() as session:
        child = await create_reprocess_job(
            session,
            job_id=parent_id,
            mode="reparse",
            identity=Identity(user_id=USER_ID, role=UserRole.admin),
            pipeline_version=PIPELINE_MINERU_REGION,
            configuration_mode="current",
        )
        await session.refresh(child)
        child_config = child.stage_inputs["mineru_config"]
        child_layout = child.stage_inputs["layout_binding"]
    async with TestSessionLocal() as session:
        parent = await session.get(ImportJob, parent_id)
        assert parent.stage_inputs == parent_inputs
        assert parent.status == ImportJobStatus.succeeded
        assert child_config["max_submits"] == 7
        assert child_config["max_polls"] == 8
        assert child_config["request_parameters"]["model_version"] == "vlm-current"
        assert child_config != parent.stage_inputs["mineru_config"]
        # 现行默认 PDF 规则组装：显式重跑冻结定位与审核绑定，不再冻结逐题 extract_binding。
        from app.services.imports.reuse_versions import BLOCK_FIELDS_VERSION

        assert child.stage_inputs["recognition_strategy"] == "rule-assembly-ai-review-v1"
        assert "extract_binding" not in child.stage_inputs
        assert child.stage_inputs["reuse_extraction_version"] == BLOCK_FIELDS_VERSION
        assert child.stage_inputs["ai_review"]["binding"]["model_name"] == "vision-current"
        assert child_layout["model_name"] == "vision-current"
        assert parent.stage_inputs["extract_binding"]["binding_id"] == "parent-extract"


def test_new_legacy_execution_uses_frozen_ocr_remaining_budget(sync_session_factory, tmp_path, monkeypatch):
    from app.services.imports.mineru_snapshot import mineru_config_snapshot
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    monkeypatch.setattr(settings, "MINERU_MAX_SUBMITS", 1)
    monkeypatch.setattr(settings, "MINERU_MAX_POLLS", 2)
    client = FakeClient(_region_result(tmp_path), poll_error=MinerUError("MINERU_POLL_TIMEOUT", "超时", retryable=True))
    with sync_session_factory() as session:
        job_id = _create_ready_job(session, settings.STORAGE_ROOT)
        job = session.get(ImportJob, job_id)
        job.stage_inputs = {**(job.stage_inputs or {}), "execution_config_schema": "execution-config-v1", "mineru_config": mineru_config_snapshot()}
        session.commit()
        monkeypatch.setattr(settings, "MINERU_MAX_POLLS", 99)
        for _ in range(2):
            with pytest.raises(ImportStageError):
                run_mineru(session, job_id, client=client)
        session.refresh(job)
        assert job.stage_states["mineru"]["submit_attempt_count"] == 1
        assert job.stage_states["mineru"]["submit_count"] == 1
        assert job.stage_states["mineru"]["poll_count"] == 2
        with pytest.raises(ImportStageError) as raised:
            run_mineru(session, job_id, client=client)
        assert raised.value.code == "MINERU_POLL_BUDGET"
        assert (client.submit_calls, client.poll_calls) == (1, 2)
