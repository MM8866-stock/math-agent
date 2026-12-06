"""重新解析复用标准 PDF 的回归测试，不连接数据库或调用渲染服务。"""

from copy import deepcopy
import hashlib
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock
import uuid

import pymupdf
import pytest

from app.api.dependencies import Identity, UserRole
from app.models import File, ImportJob, ImportJobStage, ImportJobStatus, Paper, ProcessingArtifact
from app.services.imports import question_source_bundle_io, reprocessing
from app.services.imports.artifact_versions import MINERU_ARTIFACT_VERSION, STANDARD_PDF_ARTIFACT_VERSION
from app.services.imports.recognition import MODE_VISION, PIPELINE_LEGACY, PIPELINE_MINERU_REGION, PIPELINE_REGION
from app.services.imports.stages import layout, mineru
from app.tasks.import_pipeline.dispatcher import dispatch_decision


class ReprocessSession:
    """内存版异步会话替身：按模型类与主键存放行，用预置序列返回标量查询结果。"""
    def __init__(self, parent, paper, standard, pdf_file, source, html_file):
        self.parent = parent
        self.rows = {
            (type(row), row.id): row
            for row in (parent, paper, standard, pdf_file, source, html_file)
        }
        self.scalar_results = iter((paper, standard, source))
        self.added = []
        self.committed = False

    async def scalars(self, _statement):
        """返回父任务列表，模拟按语句查询多行结果。"""
        return [self.parent]

    async def scalar(self, _statement):
        """按预置顺序依次返回标量查询结果，模拟一次解析查询多行。"""
        return next(self.scalar_results)

    def lookup(self, model, ident):
        """按模型类与主键从内存行表取记录，未命中返回空。"""
        return self.rows.get((model, ident))

    async def get(self, model, ident):
        """异步主键查询，直接复用同步 lookup 的实现。"""
        return self.lookup(model, ident)

    def add(self, row):
        """记录新增行，暂不写入内存行表。"""
        self.added.append(row)

    async def flush(self):
        """为新增行补上主键并写入内存行表，模拟 flush 后主键可用。"""
        for row in self.added:
            if row.id is None:
                row.id = uuid.uuid4()
            self.rows[type(row), row.id] = row

    async def commit(self):
        """先执行 flush 再标记已提交，供测试断言事务提交确实发生。"""
        await self.flush()
        self.committed = True


def _source_job(monkeypatch, *, provider, complete_assets=False):
    with pymupdf.open() as document:
        document.new_page()
        content = document.tobytes()
    pdf_file = File(
        id=uuid.uuid4(),
        storage_key="uploads/standard.pdf",
        original_filename="standard.pdf",
        file_type="standard_pdf",
        mime_type="application/pdf",
        size_bytes=len(content),
        sha256=hashlib.sha256(content).hexdigest(),
    )
    html_file = File(
        id=uuid.uuid4(),
        size_bytes=10,
        sha256="c" * 64,
    )
    paper = Paper(id=uuid.uuid4(), source_provider=provider, standard_file_id=pdf_file.id)
    parent = ImportJob(
        id=uuid.uuid4(),
        batch_id=uuid.uuid4(),
        paper_id=paper.id,
        status=ImportJobStatus.succeeded,
        stage_inputs={
            "pipeline_version": PIPELINE_MINERU_REGION,
            "recognition_mode": MODE_VISION,
            "review_policy": "two-human-gates-v1",
            "source_edition": "annotated",
            "layout_binding": {"binding_id": "parent-layout"},
            "extract_binding": {"binding_id": "parent-extract"},
            "mineru_config": {"max_polls": 4},
            "layout_config": {"profile": "parent"},
        },
        stage_states={"preparing_pdf": {"status": "succeeded"}},
    )
    metadata = {"page_count": 1}
    if complete_assets:
        metadata["zjw_render_assets"] = {
            "mode": "data_uri",
            "missing_count": 0,
            "inlined_count": 1,
            "render_byte_size": len(content),
            "assets": [],
        }
    standard = ProcessingArtifact(
        id=uuid.uuid4(),
        import_job_id=parent.id,
        file_id=pdf_file.id,
        stage=ImportJobStage.preparing_pdf,
        artifact_type="standard_pdf",
        artifact_version=STANDARD_PDF_ARTIFACT_VERSION,
        checksum=pdf_file.sha256,
        artifact_metadata=metadata,
    )
    source = ProcessingArtifact(
        id=uuid.uuid4(),
        import_job_id=parent.id,
        file_id=html_file.id,
        stage=ImportJobStage.preparing_pdf,
        artifact_type="source_html",
        artifact_version="1",
        checksum=html_file.sha256,
        artifact_metadata={"provider": "zjw"},
    )
    parent.stage_outputs = {
        "preparing_pdf": {
            "artifact_id": str(standard.id),
            "file_id": str(pdf_file.id),
            "artifact_version": standard.artifact_version,
            "checksum": standard.checksum,
        },
        "mineru": {"artifact_id": str(uuid.uuid4())},
    }
    # Artifact tests isolate configuration resolution; its real behavior is covered separately.
    monkeypatch.setattr("app.services.imports.execution_config.inherit_config", AsyncMock(return_value=deepcopy(parent.stage_inputs)))
    async def current(_db, inputs, target, *, requested_pipeline=None, source_provider=None):
        return {"pipeline_version": target, **({"source_edition": inputs["source_edition"]} if inputs.get("source_edition") else {})}
    monkeypatch.setattr("app.services.imports.execution_config.current_config", current)
    db = ReprocessSession(parent, paper, standard, pdf_file, source, html_file)
    return db, parent, standard, source, pdf_file, content


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["local_upload", "zjw"])
async def test_reparse_reused_pdf_is_readable_by_layout_and_source_bundle(monkeypatch, tmp_path, provider):
    """验证重解析复用标准 PDF 时复制工件、父任务不变，且布局与来源包仍能读取该 PDF。"""
    db, parent, standard, _source, pdf_file, content = _source_job(
        monkeypatch, provider=provider, complete_assets=provider == "zjw"
    )
    parent_inputs = deepcopy(parent.stage_inputs)
    parent_outputs = deepcopy(parent.stage_outputs)
    parent_metadata = deepcopy(standard.artifact_metadata)

    child = await reprocessing.create_reprocess_job(
        db,
        job_id=parent.id,
        mode="reparse",
        identity=Identity(user_id=uuid.uuid4(), role=UserRole.admin),
    )

    assert db.committed
    assert child.current_stage is ImportJobStage.mineru
    assert child.status is ImportJobStatus.queued
    assert child.stage_inputs["standard_file_id"] == str(pdf_file.id)
    assert child.stage_inputs["source_edition"] == "annotated"
    assert "render_upgrade_source_html_artifact_id" not in child.stage_inputs
    copied, = [row for row in db.added if isinstance(row, ProcessingArtifact)]
    assert copied.id != standard.id
    assert copied.import_job_id == child.id
    assert copied.file_id == standard.file_id
    assert child.stage_outputs == {
        "preparing_pdf": {
            "artifact_id": str(copied.id),
            "file_id": str(copied.file_id),
            "artifact_version": STANDARD_PDF_ARTIFACT_VERSION,
            "checksum": pdf_file.sha256,
        }
    }
    assert copied.artifact_metadata == parent_metadata
    assert standard.artifact_metadata == parent_metadata
    assert standard.import_job_id == parent.id
    assert db.lookup(ProcessingArtifact, standard.id) is standard
    assert parent.stage_inputs == parent_inputs
    assert parent.stage_outputs == parent_outputs
    assert parent.status is ImportJobStatus.succeeded

    path = tmp_path / "standard.pdf"
    path.write_bytes(content)

    def open_standard(file_rec):
        assert file_rec is pdf_file
        return os.open(path, os.O_RDONLY)

    monkeypatch.setattr(layout, "_open_file_record", open_standard)
    monkeypatch.setattr(question_source_bundle_io, "_open_file_record", open_standard)
    reader = SimpleNamespace(get=db.lookup)
    assert mineru._select_standard_pdf(reader, child) is copied
    assert layout._read_standard_pdf(reader, {"job_id": child.id}) == (content, pdf_file.sha256)
    assert question_source_bundle_io.current_source_sha256(reader, child) == pdf_file.sha256


@pytest.mark.asyncio
async def test_reparse_incomplete_zjw_assets_still_starts_with_rerender(monkeypatch):
    """验证 ZJW 资产不完整时重解析从重渲染开始，并复制来源 HTML 工件。"""
    db, parent, standard, source, _pdf_file, _content = _source_job(monkeypatch, provider="zjw")
    parent_outputs = deepcopy(parent.stage_outputs)

    child = await reprocessing.create_reprocess_job(
        db,
        job_id=parent.id,
        mode="reparse",
        identity=Identity(user_id=uuid.uuid4(), role=UserRole.admin),
    )

    assert child.current_stage is ImportJobStage.preparing_pdf
    assert child.stage_outputs == {}
    assert "standard_file_id" not in child.stage_inputs
    copied, = [row for row in db.added if isinstance(row, ProcessingArtifact)]
    assert copied.artifact_type == "source_html"
    assert copied.id != source.id
    assert copied.import_job_id == child.id
    assert copied.file_id == source.file_id
    assert child.stage_inputs["render_upgrade_source_html_artifact_id"] == str(copied.id)
    assert db.lookup(ProcessingArtifact, standard.id) is standard
    assert db.lookup(ProcessingArtifact, source.id) is source
    assert parent.stage_outputs == parent_outputs

@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("parent_version", "requested", "mode", "edition"),
    [
        (PIPELINE_REGION, PIPELINE_LEGACY, "reparse", "annotated"),
        (PIPELINE_REGION, PIPELINE_LEGACY, "resplit", "student"),
        (PIPELINE_MINERU_REGION, PIPELINE_LEGACY, "resplit", None),
        (PIPELINE_REGION, PIPELINE_LEGACY, "reparse", None),
    ],
)
async def test_reprocess_explicit_legacy_current_keeps_only_source_edition(
    monkeypatch, parent_version, requested, mode, edition,
):
    """验证旧流水线回退只保留来源版本，不写入识别模式且派发决策为运行。"""
    db, parent, standard, _source, pdf_file, _content = _source_job(monkeypatch, provider="local_upload")
    parent.stage_inputs["pipeline_version"] = parent_version
    if edition is None:
        parent.stage_inputs.pop("source_edition")
    else:
        parent.stage_inputs["source_edition"] = edition
    if mode == "resplit":
        artifacts = [
            ProcessingArtifact(
                id=uuid.uuid4(), import_job_id=parent.id, file_id=pdf_file.id,
                stage=ImportJobStage.mineru, artifact_type=kind,
                artifact_version=MINERU_ARTIFACT_VERSION if kind != "mineru_raw_json" else f"{MINERU_ARTIFACT_VERSION}:raw",
                checksum=pdf_file.sha256, artifact_metadata={},
            )
            for kind in ("mineru_markdown", "mineru_content_list", "mineru_raw_json")
        ]
        db.scalar_results = iter((db.rows[(Paper, parent.paper_id)], standard, *artifacts))
        db.scalars = AsyncMock(side_effect=[[parent], SimpleNamespace(all=lambda: [])])
        db.add_all = lambda rows: db.added.extend(rows)

    child = await reprocessing.create_reprocess_job(
        db, job_id=parent.id, mode=mode,
        identity=Identity(user_id=uuid.uuid4(), role=UserRole.admin),
        pipeline_version=requested,
        configuration_mode="current",
    )

    assert child.current_stage is (ImportJobStage.mineru if mode == "reparse" else ImportJobStage.splitting)
    assert child.stage_inputs.get("pipeline_version", PIPELINE_LEGACY) == PIPELINE_LEGACY
    assert child.stage_inputs.get("source_edition") == edition
    assert "recognition_mode" not in child.stage_inputs
    assert dispatch_decision(child.current_stage.value, child.stage_inputs, child.status.value) == "run"
