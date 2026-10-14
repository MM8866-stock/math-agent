"""临时双路识别对照：开关冻结、逐题两路执行、结果与评价保存。"""

from __future__ import annotations


import json
import uuid
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from app.config import settings
from app.models import (
    ImportBatch,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    ImportJobType,
    Paper,
    ProcessingArtifact,
    QuestionCandidate,
)
from app.services.imports import recognition_eval
from app.services.imports.recognition import (
    EVALUATION_FLAG,
    EVALUATION_TEXT_BINDING,
    MODE_VISION,
    PIPELINE_LEGACY,
    PIPELINE_MINERU_REGION,
    PIPELINE_REGION,
    PIPELINE_ZJW_QUESTION,
    SINGLE_VISION_STRATEGY,
    evaluation_enabled,
    freeze_region_selection,
    recognition_fields,
)
from app.services.imports.stages import extract as extract_stage
from app.services.imports.stages.prepare_pdf import ImportStageError
from app.utils.errors import BusinessError

HASH = "ab" * 32
PNG = b"\x89PNG\r\n\x1a\nquestion"

ZJW_URL = "https://zujuan.xkw.com/11p123.html"
# 组卷网原卷页的最小真实结构：parse_zjw_html 能从 section.exam-list 里读出一题。
ZJW_PAPER_HTML = """
<main class="page exam-detail">
  <h2><span class="txt">识别对照组卷网样卷</span></h2>
  <section class="exam-list">
    <div class="sec-item">
      <h4 class="sec-title"><span>一、解答题</span></h4>
      <div class="sec-list">
        <div class="tk-quest-item quesroot" questionid="30151948">
          <div class="msg-box">
            <div class="left-msg">
              <span class="addi-info"><span class="info-cnt">解答题-证明题</span></span>
            </div>
          </div>
          <div class="wrapper quesdiv">
            <div class="exam-item__cnt">1. 如图，求证：AB 平面 C。</div>
          </div>
        </div>
      </div>
    </div>
  </section>
</main>
"""


def _binding(name: str) -> dict:
    return {
        "binding_id": str(uuid.uuid4()),
        "config_version": 1,
        "purpose": "question_extract_vision",
        "model_name": name,
        "supports_images": True,
        "request_parameters": {},
    }


def _artifact_id(kind: str, question_key: str = "") -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"recognition-eval/{kind}/{question_key}"))


MANIFEST_ID = _artifact_id("manifest")
CROP_PDF = b"%PDF-1.4 question"


def _manifest() -> dict:
    """region-v1 裁剪清单：题目的 part 只有页号、矩形和角色。"""

    return {
        "schema_version": "question-regions-v1",
        "questions": [
            {
                "question_key": "q1",
                "source_order": 1,
                "question_no": "1",
                "confidence": 0.95,
                "valid": True,
                "parts": [{"page_no": 1, "rect": [0, 0, 1000, 400], "role": "question"}],
            },
            {
                "question_key": "q2",
                "source_order": 2,
                "question_no": "2",
                "confidence": 0.5,
                "valid": True,
                "parts": [{"page_no": 1, "rect": [0, 600, 1000, 1000], "role": "question"}],
            },
        ],
    }


def _regions() -> dict:
    """确认后的 region-v1 裁剪：只有清单和逐题裁剪产物，没有材料包索引。"""

    return {
        "revision": 1,
        "confirmed_revision": 1,
        "source_sha256": HASH,
        "manifest_artifact_id": MANIFEST_ID,
        "questions": [
            {"question_key": "q1", "source_order": 1},
            {"question_key": "q2", "source_order": 2},
        ],
        "crops": {
            question_key: {
                "pdf_artifact_id": _artifact_id("crop-pdf", question_key),
                "preview_artifact_ids": [_artifact_id("crop-preview", question_key)],
                "checksum": HASH,
                "crop_profile": "region-v1",
            }
            for question_key in ("q1", "q2")
        },
    }


def _artifact_bytes(_db, artifact_id) -> bytes:
    """字节读取替身：只认已确认裁剪的产物编号，未知编号按生产错误处理。"""

    key = str(artifact_id)
    if key == MANIFEST_ID:
        return json.dumps(_manifest(), ensure_ascii=False).encode()
    for question_key in ("q1", "q2"):
        if key == _artifact_id("crop-pdf", question_key):
            return CROP_PDF
        if key == _artifact_id("crop-preview", question_key):
            return PNG
    raise ImportStageError("CROP_ARTIFACT_MISSING", "裁剪产物不存在", retryable=False)


def _jpeg() -> bytes:
    """用 PyMuPDF 造一张真实 JPEG：MinerU 的图片不一定是 PNG。"""

    import fitz

    document = fitz.open()
    try:
        page = document.new_page(width=40, height=30)
        page.insert_text((4, 18), "JPEG", fontsize=10)
        content = page.get_pixmap().tobytes("jpg")
    finally:
        document.close()
    assert content.startswith(b"\xff\xd8\xff")
    return content


def _rendered_png() -> bytes:
    """渲染一张真实 PNG：组卷网渲染器与逐题 PDF 封装都要求真 PNG。"""

    import fitz

    document = fitz.open()
    try:
        page = document.new_page(width=40, height=40)
        return page.get_pixmap().tobytes("png")
    finally:
        document.close()


def _raw(question_key: str) -> dict:
    return {
        "question_key": question_key,
        "question_no": question_key[-1],
        "stem_markdown": f"题干 {question_key}",
        "options": [],
        "answer": "",
        "solution": "",
        "formulas": [],
        "figure_refs": [],
        "source_refs": {"stem_markdown": ["p01"], "options": [], "answer": [], "solution": [], "formulas": []},
        "problems": [],
    }


class _EvaluationDatabase:
    """纯测试替身：按提交可见状态模拟 ImportJob 的行锁读取。"""

    def __init__(self, job, paper=None):
        self.job = job
        self.paper = paper or SimpleNamespace(paper_title="评估样卷")
        self.stored = deepcopy(vars(job))
        self.added = []

    def get(self, model, _ident, *, with_for_update=False, populate_existing=False):
        """按主键返回替身行；论文与产物返回占位对象，导入任务可按需刷新为已提交状态。"""
        del with_for_update
        if model is Paper:
            return self.paper
        if model is ProcessingArtifact:
            # 裁剪清单的读取只需要产物编号，字节仍由 _artifact_bytes 提供。
            return SimpleNamespace(id=_ident)
        assert model is ImportJob
        if populate_existing:
            self.job.__dict__.update(deepcopy(self.stored))
        return self.job

    def commit(self):
        """把当前任务状态快照为已提交，供后续刷新读取。"""
        self.stored = deepcopy(vars(self.job))

    def rollback(self):
        """把任务状态回滚到最近一次提交的快照。"""
        self.job.__dict__.update(deepcopy(self.stored))

    def add(self, row):
        """记录新增行，不做持久化。"""
        self.added.append(row)

    def flush(self):
        """空实现的 flush，用于对齐会话协议。"""
        return None


def _job(**overrides) -> SimpleNamespace:
    job = SimpleNamespace(
        id=uuid.uuid4(),
        batch_id=uuid.uuid4(),
        paper_id=uuid.uuid4(),
        status=ImportJobStatus.queued,
        current_stage=ImportJobStage.extracting_questions,
        cancel_requested=False,
        progress=Decimal("0.4000"),
        error_code=None,
        error_detail=None,
        created_at=datetime.now(timezone.utc) - timedelta(minutes=10),
        started_at=None,
        finished_at=None,
        stage_inputs={
            "pipeline_version": PIPELINE_REGION,
            "recognition_mode": "vision_llm",
            "extract_binding": _binding("vision"),
            EVALUATION_TEXT_BINDING: _binding("text"),
            EVALUATION_FLAG: True,
        },
        stage_outputs={"regions": _regions()},
        stage_states={
            "preparing_pdf": {
                "started_at": "2026-01-01T00:00:00+00:00",
                "finished_at": "2026-01-01T00:00:04+00:00",
            },
            "locating_questions": {
                "started_at": "2026-01-01T00:00:04+00:00",
                "finished_at": "2026-01-01T00:00:10+00:00",
            },
        },
    )
    job.__dict__.update(overrides)
    return job


def _patch_region_materials(monkeypatch):
    """只替代文件读取：材料选择仍走生产 region-v1 路径（清单 + 逐题裁剪产物）。"""

    monkeypatch.setattr(recognition_eval, "_artifact_bytes", _artifact_bytes)
    monkeypatch.setattr(extract_stage, "_artifact_bytes", _artifact_bytes)
    monkeypatch.setattr(
        recognition_eval,
        "_persist_mineru_image",
        lambda *_args, **_kwargs: SimpleNamespace(id=uuid.uuid4()),
    )
    # B 路的文本整理只看 MinerU 输出；测试替身不触网。
    monkeypatch.setattr(
        recognition_eval,
        "_text_structure",
        lambda _db, _job, _markdown: {
            "stem_markdown": "题干",
            "options": [{"label": "A", "text": "选项"}],
            "answer": "",
            "solution": "",
            "formulas": [],
        },
    )


def test_import_list_marks_evaluation_jobs():
    """导入列表据此显示「识别对比」入口。"""

    from app.services.imports.queries import _serialize

    def serialized(**overrides):
        job = SimpleNamespace(**{**vars(_job()), "retry_count": 0, "cancel_requested": False, "error_code": None, **overrides})
        paper = SimpleNamespace(id=job.paper_id, paper_title="样卷", source_provider="local_upload")
        return _serialize(job, paper)

    assert serialized()["recognition_evaluation"] is True
    assert serialized(stage_inputs={"pipeline_version": PIPELINE_REGION})["recognition_evaluation"] is False


def test_switch_is_frozen_only_when_present():
    """验证只有开关字段为真值时才认为识别对比已启用。"""
    assert evaluation_enabled({EVALUATION_FLAG: True}) is True
    assert evaluation_enabled({"pipeline_version": PIPELINE_REGION}) is False
    assert evaluation_enabled(None) is False
    assert evaluation_enabled({EVALUATION_FLAG: "true"}) is False


def test_recognition_fields_carry_both_bindings_for_evaluation_tasks():
    """验证对比任务的识别字段同时保留视觉与文本绑定，关闭时两者都被剔除。"""
    payload = {
        "pipeline_version": PIPELINE_ZJW_QUESTION,
        "recognition_mode": "vision_llm",
        "review_mode": "manual",
        "source_edition": "student",
        "extract_binding": _binding("vision"),
        EVALUATION_TEXT_BINDING: _binding("text"),
        EVALUATION_FLAG: True,
    }
    fields = recognition_fields(payload)
    assert fields[EVALUATION_FLAG] is True
    assert fields[EVALUATION_TEXT_BINDING]["model_name"] == "text"

    plain = recognition_fields({**payload, EVALUATION_FLAG: False})
    assert EVALUATION_FLAG not in plain
    assert EVALUATION_TEXT_BINDING not in plain


def test_evaluation_task_without_text_binding_is_rejected():
    """验证开启对比却缺少文本绑定时直接报错。"""
    payload = {
        "pipeline_version": PIPELINE_ZJW_QUESTION,
        "recognition_mode": "vision_llm",
        "review_mode": "manual",
        "source_edition": "student",
        "extract_binding": _binding("vision"),
        EVALUATION_FLAG: True,
    }
    with pytest.raises(BusinessError):
        recognition_fields(payload)


@pytest.mark.asyncio
async def test_freeze_keeps_normal_selection_when_switch_is_off(
    clean_business_tables, db_session, active_embedding_binding, monkeypatch
):
    """验证开关关闭时冻结结果退回旧版流水线且不带对比字段。"""
    # active_embedding_binding 只为副作用：冻结向量快照要求存在可用的 question_embedding 绑定。
    monkeypatch.setattr(settings, "RECOGNITION_EVAL_ENABLED", False)

    async def _binding_for(_db, purpose, *, images):
        return _binding(purpose)

    monkeypatch.setattr("app.services.imports.recognition._freeze_binding", _binding_for)

    selection = await freeze_region_selection(db_session, None, version=PIPELINE_LEGACY)

    assert selection["pipeline_version"] == PIPELINE_LEGACY
    assert EVALUATION_FLAG not in selection
    # 旧实验开关关闭后不再拼装双路识别快照；执行配置本身仍完整冻结
    # （review_policy_snapshot / embedding_binding_snapshot / mineru_config / split_binding）。
    assert "recognition_review" not in selection
    assert selection["split_binding"]["model_name"] == "question_split"
    assert selection["execution_config_schema"] == "execution-config-v1"


@pytest.mark.asyncio
async def test_default_pdf_resolves_to_mineru_v4_and_retired_region_pipeline_is_refused(
    clean_business_tables, db_session, active_embedding_binding, monkeypatch
):
    """旧实验开关不再创建实验；缺省解析为当前 MinerU v4，已退役的 region-v1 不再冻结。"""
    monkeypatch.setattr(settings, "MINERU_REGION_ENABLED", True)
    monkeypatch.setattr(settings, "RECOGNITION_EVAL_ENABLED", True)
    monkeypatch.setattr(settings, "MINERU_TOKEN", "token")

    async def _binding_for(_db, purpose, *, images):
        return _binding(purpose)

    monkeypatch.setattr("app.services.imports.recognition._freeze_binding", _binding_for)

    with pytest.raises(BusinessError, match="已退役"):
        await freeze_region_selection(db_session, None, version=PIPELINE_REGION, source_edition="student")

    selection = await freeze_region_selection(db_session, None, version=None, source_edition="student")
    # 新默认：单路视觉识别 + 视觉绑定，不再冻结复用策略或双路快照。
    assert selection["recognition_mode"] == MODE_VISION
    assert selection["recognition_strategy"] == SINGLE_VISION_STRATEGY
    assert selection["extract_binding"]["model_name"] == "question_extract_vision"
    for absent in ("reuse_policy", "reuse_extraction_version", "recognition_review"):
        assert absent not in selection
    assert EVALUATION_FLAG not in selection
    assert selection["layout_binding"]["model_name"] == "question_layout"
    assert selection["mineru_config"]["config_ref"] == "application_mineru"
    assert selection["source_edition"] == "student"



@pytest.mark.asyncio
async def test_new_whole_mineru_pdf_freezes_single_vision_route(
    clean_business_tables, db_session, active_embedding_binding, monkeypatch
):
    """新版整卷 MinerU 的新 PDF 默认单路视觉识别，不冻结复用策略也不拼装双路快照。"""
    monkeypatch.setattr(settings, "MINERU_REGION_ENABLED", True)
    monkeypatch.setattr(settings, "RECOGNITION_EVAL_ENABLED", True)
    monkeypatch.setattr(settings, "MINERU_TOKEN", "token")

    async def _binding_for(_db, purpose, *, images):
        return _binding(purpose)

    monkeypatch.setattr("app.services.imports.recognition._freeze_binding", _binding_for)

    selection = await freeze_region_selection(
        db_session, None, version=PIPELINE_MINERU_REGION, source_edition="student"
    )
    assert selection["pipeline_version"] == PIPELINE_MINERU_REGION
    assert selection["recognition_mode"] == MODE_VISION
    assert selection["recognition_strategy"] == SINGLE_VISION_STRATEGY
    assert selection["review_policy"] == "two-human-gates-v1"
    assert selection["review_mode"] == "manual"
    assert selection["extract_binding"]["model_name"] == "question_extract_vision"
    assert "reuse_policy" not in selection and "reuse_extraction_version" not in selection
    assert EVALUATION_FLAG not in selection
    assert "recognition_review" not in selection
    assert selection["layout_binding"]["model_name"] == "question_layout"
    assert selection["mineru_config"]["config_ref"] == "application_mineru"
    assert selection["source_edition"] == "student"


@pytest.mark.asyncio
async def test_new_zjw_freezes_single_vision_route_without_mineru_token(
    clean_business_tables, db_session, active_embedding_binding, monkeypatch
):
    """组卷网逐题默认单路视觉；冻结不需要 MinerU 凭证，也不拼装双路快照。"""
    monkeypatch.setattr(settings, "RECOGNITION_EVAL_ENABLED", True)
    monkeypatch.setattr(settings, "MINERU_TOKEN", "")

    async def _binding_for(_db, purpose, *, images):
        return _binding(purpose)

    monkeypatch.setattr("app.services.imports.recognition._freeze_binding", _binding_for)

    selection = await freeze_region_selection(
        db_session, None, version=PIPELINE_ZJW_QUESTION, source_edition="annotated"
    )
    assert selection["pipeline_version"] == PIPELINE_ZJW_QUESTION
    assert selection["recognition_mode"] == MODE_VISION
    assert selection["recognition_strategy"] == SINGLE_VISION_STRATEGY
    assert selection["extract_binding"]["model_name"] == "question_extract_vision"
    assert selection["source_edition"] == "annotated"
    assert EVALUATION_FLAG not in selection
    assert "recognition_review" not in selection


@pytest.mark.asyncio
async def test_freeze_evaluation_requires_mineru_service(monkeypatch):
    """验证缺少 MinerU 令牌时无法开启对比任务。"""
    monkeypatch.setattr(settings, "RECOGNITION_EVAL_ENABLED", True)
    monkeypatch.setattr(settings, "MINERU_TOKEN", "")

    async def _binding_for(_db, purpose, *, images):
        return _binding(purpose)

    monkeypatch.setattr("app.services.imports.recognition._freeze_binding", _binding_for)
    with pytest.raises(BusinessError):
        await freeze_region_selection(None, None)


def test_dispatcher_routes_evaluation_jobs_to_the_comparison_runner(monkeypatch):
    """验证派发器把对比任务交给对比执行器而不是生产抽取。"""
    from app.tasks.import_pipeline import dispatcher

    called: list[str] = []
    job = _job()
    monkeypatch.setattr(
        "app.services.imports.recognition_eval.run_recognition_evaluation",
        lambda *_args, **_kwargs: called.append("evaluation"),
    )
    monkeypatch.setattr(dispatcher, "_RUNNERS", {"extracting_questions": lambda *_a: called.append("production")})

    class Database:
        def get(self, _model, _ident):
            return job

    dispatcher._run_stage(Database(), job.id, "extracting_questions")
    assert called == ["evaluation"]


def test_dispatcher_keeps_production_extraction_for_normal_jobs(monkeypatch):
    """验证普通任务仍走生产抽取流程。"""
    from app.tasks.import_pipeline import dispatcher

    called: list[str] = []
    job = _job(stage_inputs={"pipeline_version": PIPELINE_REGION, "recognition_mode": "vision_llm"})
    monkeypatch.setattr(
        "app.services.imports.recognition_eval.run_recognition_evaluation",
        lambda *_args, **_kwargs: called.append("evaluation"),
    )
    monkeypatch.setattr(dispatcher, "_RUNNERS", {"extracting_questions": lambda *_a: called.append("production")})

    class Database:
        def get(self, _model, _ident):
            return job

    dispatcher._run_stage(Database(), job.id, "extracting_questions")
    assert called == ["production"]


def test_one_failed_side_does_not_stop_the_other_side_or_later_questions(monkeypatch):
    """验证一路失败不影响另一路与后续题目，且错误不泄露敏感信息。"""
    _patch_region_materials(monkeypatch)
    job = _job()
    db = _EvaluationDatabase(job)
    calls: list[str] = []

    def a_call(_db, _job, question, images):
        calls.append(f"a-{question['question_key']}")
        assert images == [PNG]
        if question["question_key"] == "q1":
            raise ImportStageError("QUESTION_EXTRACT_FAILED", "视觉请求失败 https://x.test/?token=secret")
        return _raw(question["question_key"])

    def b_call(_db, _job, key, _pdf):
        calls.append(f"b-{key}")
        return ("![图](images/f0.jpg) 题干", [("images/f0.jpg", PNG)])

    recognition_eval.run_recognition_evaluation(db, job.id, a_call=a_call, b_call=b_call)

    stored = job.stage_outputs[EVALUATION_FLAG]
    assert calls == ["a-q1", "b-q1", "a-q2", "b-q2"]
    q1 = stored["questions"]["q1"]
    assert q1["a"]["status"] == "failed"
    assert q1["a"]["error"]["code"] == "QUESTION_EXTRACT_FAILED"
    assert "secret" not in q1["a"]["error"]["message"]
    assert q1["b"]["status"] == "succeeded"
    assert q1["b"]["result"]["stem_markdown"] == "题干"
    assert q1["b"]["markdown"] == (
        f"![图](/api/v1/imports/{job.id}/recognition-evaluation/q1/assets/mineru-0) 题干"
    )
    assert stored["questions"]["q2"]["a"]["status"] == "succeeded"
    assert stored["shared_prep_seconds"] == 10.0
    assert stored["document_wait_seconds"] >= 600
    assert isinstance(q1["b"]["mineru_seconds"], float) and isinstance(q1["b"]["llm_seconds"], float)
    assert job.status is ImportJobStatus.succeeded
    assert job.progress == 1
    assert job.current_stage is ImportJobStage.extracting_questions
    assert [row for row in db.added if isinstance(row, QuestionCandidate)] == []


def test_saved_results_and_verdict_survive_a_rerun_without_new_calls(monkeypatch):
    """验证重跑复用已保存结果与人工结论，不产生新的外部调用。"""
    _patch_region_materials(monkeypatch)
    job = _job()
    db = _EvaluationDatabase(job)
    calls: list[str] = []

    def a_call(_db, _job, question, _images):
        calls.append(f"a-{question['question_key']}")
        return _raw(question["question_key"])

    def b_call(_db, _job, key, _pdf):
        calls.append(f"b-{key}")
        return ("题干", [])

    recognition_eval.run_recognition_evaluation(db, job.id, a_call=a_call, b_call=b_call)
    job.stage_outputs[EVALUATION_FLAG]["questions"]["q1"]["evaluation"] = {"verdict": "b_better", "note": "下标错"}
    db.commit()

    recognition_eval.run_recognition_evaluation(db, job.id, a_call=a_call, b_call=b_call)
    assert calls == ["a-q1", "b-q1", "a-q2", "b-q2"]
    assert job.stage_outputs[EVALUATION_FLAG]["questions"]["q1"]["evaluation"] == {
        "verdict": "b_better",
        "note": "下标错",
    }


def test_missing_crop_is_recorded_per_question_and_run_continues(monkeypatch):
    """验证裁剪产物缺失按题记录错误，其余题目继续执行。"""
    _patch_region_materials(monkeypatch)
    job = _job()
    db = _EvaluationDatabase(job)
    original = recognition_eval._artifact_bytes
    monkeypatch.setattr(
        recognition_eval,
        "_artifact_bytes",
        lambda _db, artifact_id: (
            (_ for _ in ()).throw(ImportStageError("CROP_ARTIFACT_MISSING", "裁剪产物不存在", retryable=False))
            if str(artifact_id) == _artifact_id("crop-pdf", "q1")
            else original(_db, artifact_id)
        ),
    )

    recognition_eval.run_recognition_evaluation(
        db,
        job.id,
        a_call=lambda _d, _j, question, _i: _raw(question["question_key"]),
        b_call=lambda _d, _j, key, _p: ("题干", []),
    )
    questions = job.stage_outputs[EVALUATION_FLAG]["questions"]
    assert questions["q1"]["a"]["error"]["code"] == "CROP_ARTIFACT_MISSING"
    assert questions["q1"]["b"]["status"] == "failed"
    assert questions["q2"]["a"]["status"] == "succeeded"
    assert job.status is ImportJobStatus.succeeded


def test_cancelled_job_stops_without_marking_success(monkeypatch):
    """验证取消后保留本题结果并停止后续题目，不标记成功。"""
    _patch_region_materials(monkeypatch)
    job = _job()
    db = _EvaluationDatabase(job)

    def a_call(_db, _job, question, _images):
        # 取消请求由另一个会话提交：本题结果要保留，后续题不再开始。
        job.cancel_requested = True
        db.commit()
        return _raw(question["question_key"])

    recognition_eval.run_recognition_evaluation(
        db, job.id, a_call=a_call, b_call=lambda _d, _j, key, _p: ("题干", [])
    )
    assert job.status is ImportJobStatus.cancelled
    assert job.finished_at is not None
    assert job.stage_outputs[EVALUATION_FLAG]["questions"]["q1"]["a"]["status"] == "succeeded"
    assert "q2" not in job.stage_outputs[EVALUATION_FLAG]["questions"]


def test_mineru_jpeg_image_is_converted_and_saved(monkeypatch):
    """MinerU 返回 JPEG 时 B 路照常保存并显示：转成 PNG 落库，不是整题失败。"""

    _patch_region_materials(monkeypatch)
    job = _job()
    db = _EvaluationDatabase(job)
    saved: list[bytes] = []
    monkeypatch.setattr(
        recognition_eval,
        "_persist_mineru_image",
        lambda _db, _job, png, *_args: saved.append(png) or SimpleNamespace(id=uuid.uuid4()),
    )

    def b_call(_db, _job, _key, _pdf):
        return ("![图](images/f0.jpg) 题干", [("images/f0.jpg", _jpeg())])

    recognition_eval.run_recognition_evaluation(
        db,
        job.id,
        a_call=lambda _d, _j, question, _i: _raw(question["question_key"]),
        b_call=b_call,
    )
    b_side = job.stage_outputs[EVALUATION_FLAG]["questions"]["q1"]["b"]
    assert b_side["status"] == "succeeded"
    assert b_side["skipped_images"] == []
    assert [item["asset_key"] for item in b_side["markdown_images"]] == ["mineru-0"]
    assert b_side["markdown"] == (
        f"![图](/api/v1/imports/{job.id}/recognition-evaluation/q1/assets/mineru-0) 题干"
    )
    assert saved and saved[0].startswith(b"\x89PNG\r\n\x1a\n")
    import fitz

    with fitz.open(stream=saved[0], filetype="png") as image:
        assert image[0].rect.width > 0


def test_undecodable_mineru_image_is_skipped_and_recorded(monkeypatch):
    """坏图只跳过并记录：不能因为它让整题 B 路失败，更不能让整卷失败。"""

    _patch_region_materials(monkeypatch)

    def persist(_db, _job, content, *_args):
        # 模拟落库前的 PNG 校验：非 PNG 或坏图会在这里抛错（生产 normalize_png 的行为）。
        if not content.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ImportStageError("ZJW_ASSET_UNAVAILABLE", "题目图片无效或过大", retryable=True)
        return SimpleNamespace(id=uuid.uuid4())

    monkeypatch.setattr(recognition_eval, "_persist_mineru_image", persist)
    job = _job()
    db = _EvaluationDatabase(job)

    def b_call(_db, _job, _key, _pdf):
        return ("题干", [("images/bad.jpg", b"not an image"), ("images/f0.png", PNG)])

    recognition_eval.run_recognition_evaluation(
        db,
        job.id,
        a_call=lambda _d, _j, question, _i: _raw(question["question_key"]),
        b_call=b_call,
    )
    questions = job.stage_outputs[EVALUATION_FLAG]["questions"]
    assert sorted(questions) == ["q1", "q2"]
    b_side = questions["q1"]["b"]
    assert b_side["status"] == "succeeded"
    assert b_side["skipped_images"] == ["images/bad.jpg"]
    assert [item["asset_key"] for item in b_side["markdown_images"]] == ["mineru-1"]
    assert questions["q2"]["b"]["status"] == "succeeded"
    assert job.status is ImportJobStatus.succeeded


@pytest.mark.parametrize("failure", ["store", "text"])
def test_b_side_failure_is_isolated_to_that_question(monkeypatch, failure):
    """B 路保存或整理抛错只让该题 B 失败：A 结果保留，后续题照常跑完。"""

    _patch_region_materials(monkeypatch)
    job = _job()
    db = _EvaluationDatabase(job)
    calls: list[str] = []

    if failure == "store":
        monkeypatch.setattr(
            recognition_eval,
            "_persist_mineru_image",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(
                ImportStageError("ZJW_ASSET_UNAVAILABLE", "题目图片无效或过大", retryable=True)
            ),
        )
    else:
        monkeypatch.setattr(
            recognition_eval,
            "_text_structure",
            lambda _db, _job, markdown: (
                (_ for _ in ()).throw(ImportStageError("QUESTION_EXTRACT_INVALID", "文本整理失败", retryable=True))
                if markdown == "整理失败"
                else {"stem_markdown": "题干", "options": [], "answer": "", "solution": "", "formulas": []}
            ),
        )

    def a_call(_db, _job, question, _images):
        calls.append(f"a-{question['question_key']}")
        return _raw(question["question_key"])

    def b_call(_db, _job, key, _pdf):
        calls.append(f"b-{key}")
        if failure == "store":
            return ("题干", [("images/f0.jpg", PNG)] if key == "q1" else [])
        return ("整理失败" if key == "q1" else "题干", [])

    recognition_eval.run_recognition_evaluation(db, job.id, a_call=a_call, b_call=b_call)

    questions = job.stage_outputs[EVALUATION_FLAG]["questions"]
    assert calls == ["a-q1", "b-q1", "a-q2", "b-q2"]
    assert questions["q1"]["b"]["status"] == "failed"
    assert questions["q1"]["b"]["error"]["code"] == {
        "store": "ZJW_ASSET_UNAVAILABLE",
        "text": "QUESTION_EXTRACT_INVALID",
    }[failure]
    assert questions["q1"]["a"]["status"] == "succeeded"
    assert questions["q1"]["a"]["result"]["stem_markdown"] == "题干 q1"
    assert questions["q2"]["a"]["status"] == "succeeded"
    assert questions["q2"]["b"]["status"] == "succeeded"
    assert job.status is ImportJobStatus.succeeded


def test_non_evaluation_job_is_ignored():
    """验证非对比任务被忽略，状态与输出都不变。"""
    job = _job(stage_inputs={"pipeline_version": PIPELINE_REGION})
    db = _EvaluationDatabase(job)
    recognition_eval.run_recognition_evaluation(db, job.id)
    assert job.status is ImportJobStatus.queued
    assert EVALUATION_FLAG not in (job.stage_outputs or {})


def test_markdown_image_rewrite_only_replaces_known_assets():
    """验证 Markdown 图片改写只替换已知资产链接，未知链接保持原样。"""
    urls = {"images/f0.jpg": "/api/v1/x", "f1.jpg": "/api/v1/y"}
    markdown = "![](images/f0.jpg)\n![](f1.jpg)\n![](other.jpg)"
    assert recognition_eval._rewrite_images(markdown, urls) == (
        "![](/api/v1/x)\n![](/api/v1/y)\n![](other.jpg)"
    )


def test_summary_counts_sides_and_keeps_unknown_durations_empty():
    """验证汇总按路统计成功失败与耗时，未知耗时保持为空。"""
    rows = [
        {"a": {"status": "succeeded", "seconds": 2.0}, "b": {"status": "failed", "seconds": 1.0}, "evaluation": {"verdict": "a_better"}},
        {"a": {"status": "failed", "seconds": None}, "b": {"status": "succeeded", "seconds": 3.5, "mineru_seconds": 2.5, "llm_seconds": 1.0}, "evaluation": {"verdict": "pending"}},
    ]
    summary = recognition_eval.summarize(rows, None, 120.0)
    assert summary["question_count"] == 2
    assert (summary["a_succeeded"], summary["a_failed"], summary["b_succeeded"], summary["b_failed"]) == (1, 1, 1, 1)
    assert summary["a_seconds_total"] == 2.0
    assert summary["b_seconds_total"] == 4.5
    assert summary["b_mineru_seconds_total"] == 2.5
    assert summary["shared_prep_seconds"] is None
    assert (summary["evaluated"], summary["pending_evaluation"]) == (1, 1)


@pytest.fixture
def evaluation_sessions(setup_database):
    """提供绑定测试库的会话工厂，用例结束后释放引擎。"""
    from tests.conftest import TEST_DB_SYNC_URL

    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    try:
        yield sessionmaker(bind=engine, expire_on_commit=False)
    finally:
        engine.dispose()


def _database_job(db, *, evaluation=True) -> ImportJob:
    from tests.conftest import USER_ID

    batch = ImportBatch(created_by=USER_ID, source="local_upload", input_payload={})
    paper = Paper(paper_title="识别对照数据库用例", source_provider="local_upload", content_hash=uuid.uuid4().hex)
    db.add_all([batch, paper])
    db.flush()
    inputs = {
        "pipeline_version": PIPELINE_REGION,
        "recognition_mode": "vision_llm",
        "extract_binding": _binding("vision"),
        EVALUATION_TEXT_BINDING: _binding("text"),
        "layout_config": {},
    }
    if evaluation:
        inputs[EVALUATION_FLAG] = True
    job = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.initial_import,
        status=ImportJobStatus.queued,
        current_stage=ImportJobStage.extracting_questions,
        stage_inputs=inputs,
        stage_outputs={},
        stage_states={},
    )
    db.add(job)
    db.commit()
    return job


def _zjw_job(db) -> ImportJob:
    """组卷网逐题实验任务：来源版本与地址都冻结在 stage_inputs 里。"""

    from tests.conftest import USER_ID

    batch = ImportBatch(created_by=USER_ID, source="zjw", input_payload={})
    paper = Paper(
        paper_title="识别对照组卷网用例",
        source_provider="zjw",
        source_url=ZJW_URL,
        content_hash=uuid.uuid4().hex,
    )
    db.add_all([batch, paper])
    db.flush()
    job = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.initial_import,
        status=ImportJobStatus.queued,
        current_stage=ImportJobStage.extracting_questions,
        stage_inputs={
            "pipeline_version": PIPELINE_ZJW_QUESTION,
            "recognition_mode": "vision_llm",
            "extract_binding": _binding("vision"),
            EVALUATION_TEXT_BINDING: _binding("text"),
            EVALUATION_FLAG: True,
            "source_edition": "student",
            "source_url": ZJW_URL,
        },
        stage_outputs={},
        stage_states={},
    )
    db.add(job)
    db.commit()
    return job


def _seed_confirmed_regions(db, job) -> dict:
    """用生产写入路径生成 region-v1 确认裁剪：清单产物加逐题裁剪产物，不含材料包索引。"""

    from app.services.imports.stages.layout import _store_json, _store_question

    manifest = _manifest()
    artifact = _store_json(db, job, manifest, 1, HASH)
    crops = {
        question["question_key"]: _store_question(db, job, question, CROP_PDF, [PNG], HASH, 1)
        for question in manifest["questions"]
    }
    regions = {
        "revision": 1,
        "confirmed_revision": 1,
        "source_sha256": HASH,
        "manifest_artifact_id": str(artifact.id),
        "questions": manifest["questions"],
        "crops": crops,
    }
    job.stage_outputs = {"regions": regions}
    db.commit()
    return regions


def test_database_run_writes_results_without_candidates_or_paper_switch(
    evaluation_sessions, monkeypatch, tmp_path
):
    """验证真实库运行时写出对比结果，但不生成候选也不切换试卷结果。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path)
    with evaluation_sessions() as worker:
        job = _database_job(worker)
        _seed_confirmed_regions(worker, job)
        paper_id = job.paper_id
        recognition_eval.run_recognition_evaluation(
            worker,
            job.id,
            a_call=lambda _d, _j, question, _i: _raw(question["question_key"]),
            b_call=lambda _d, _j, key, _p: ("题干", []),
        )
    with evaluation_sessions() as reader:
        stored = reader.get(ImportJob, job.id)
        assert stored.status is ImportJobStatus.succeeded
        assert stored.stage_outputs[EVALUATION_FLAG]["questions"]["q1"]["a"]["status"] == "succeeded"
        assert reader.scalars(select(QuestionCandidate).where(QuestionCandidate.import_job_id == job.id)).all() == []
        paper = reader.get(Paper, paper_id)
        assert paper.current_result_job_id is None
        detail = recognition_eval.evaluation_detail(
            reader, job.id, SimpleNamespace(user_id=None, role="admin")
        )
    assert detail["summary"]["question_count"] == 2
    assert detail["summary"]["a_succeeded"] == 2
    assert detail["questions"][0]["images"][0]["url"] == (
        f"/api/v1/imports/{job.id}/recognition-evaluation/q1/assets/p01"
    )
    assert detail["source"] == "pdf"


def test_database_verdict_keeps_only_the_current_value_and_assets_are_scoped(
    evaluation_sessions, monkeypatch, tmp_path
):
    """验证人工结论只保留最新取值，且资产按题目范围提供。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path)
    admin = SimpleNamespace(user_id=None, role="admin")
    with evaluation_sessions() as worker:
        job = _database_job(worker)
        _seed_confirmed_regions(worker, job)
        recognition_eval.run_recognition_evaluation(
            worker,
            job.id,
            a_call=lambda _d, _j, question, _i: _raw(question["question_key"]),
            b_call=lambda _d, _j, key, _p: ("题干", []),
        )
    with evaluation_sessions() as db:
        first = recognition_eval.save_evaluation(db, job.id, "q1", "a_better", "A 更完整", admin)
        assert first["evaluation"] == {"verdict": "a_better", "note": "A 更完整"}
        second = recognition_eval.save_evaluation(db, job.id, "q1", "both_wrong", "", admin)
        assert second["evaluation"] == {"verdict": "both_wrong", "note": ""}
    with evaluation_sessions() as db:
        detail = recognition_eval.evaluation_detail(db, job.id, admin)
        assert [row["evaluation"]["verdict"] for row in detail["questions"]] == ["both_wrong", "pending"]
        assert recognition_eval.evaluation_asset(db, job.id, "q1", "p01", admin) == PNG
        with pytest.raises(BusinessError):
            recognition_eval.save_evaluation(db, job.id, "q1", "unknown", "", admin)
        with pytest.raises(BusinessError):
            recognition_eval.evaluation_asset(db, job.id, "q1", "mineru-9", admin)
        with pytest.raises(BusinessError):
            recognition_eval.evaluation_asset(db, job.id, "q9", "p01", admin)
        with pytest.raises(BusinessError):
            recognition_eval.evaluation_detail(db, uuid.uuid4(), admin)


def test_database_region_job_without_bundle_index_reads_confirmed_crops(
    evaluation_sessions, monkeypatch, tmp_path
):
    """回归：region-v1 确认只写 confirmed_revision 与 crops，没有 regions["bundles"]。"""

    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path)
    with evaluation_sessions() as worker:
        job = _database_job(worker)
        regions = _seed_confirmed_regions(worker, job)
        assert "bundles" not in regions

        def a_call(_db, _job, question, images):
            assert images == [PNG]
            return _raw(question["question_key"])

        recognition_eval.run_recognition_evaluation(
            worker,
            job.id,
            a_call=a_call,
            b_call=lambda _d, _j, key, _p: ("题干", []),
        )
    with evaluation_sessions() as reader:
        stored = reader.get(ImportJob, job.id)
        assert stored.status is ImportJobStatus.succeeded
        assert stored.error_code is None
        assert "bundles" not in stored.stage_outputs["regions"]
        questions = stored.stage_outputs[EVALUATION_FLAG]["questions"]
        assert sorted(questions) == ["q1", "q2"]
        assert [entry["a"]["status"] for entry in questions.values()] == ["succeeded", "succeeded"]
        assert questions["q1"]["parts"] == [{"part_id": "p01", "role": "question", "page_no": 1}]
        assert questions["q1"]["images"] == [
            {
                "part_id": "p01",
                "role": "question",
                "asset_key": "p01",
                "artifact_id": regions["crops"]["q1"]["preview_artifact_ids"][0],
            }
        ]
        assert stored.stage_states["extracting_questions"]["status"] == "succeeded"


def test_database_question_image_materials_are_committed_and_served(
    evaluation_sessions, monkeypatch, tmp_path
):
    """回归：本题新创建的图片产物必须先落盘，否则保存的 artifact_id 指向不存在的行。

    PDF 分支带一张 MinerU 图片：题图（裁剪产物）与 B 路图片都要能在库里查到，
    并且对比页按 asset_key 能读回真实字节。
    """

    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path)
    monkeypatch.setattr(
        recognition_eval,
        "_text_structure",
        lambda _db, _job, _markdown: {
            "stem_markdown": "文本整理题干",
            "options": [],
            "answer": "",
            "solution": "",
            "formulas": [],
        },
    )
    admin = SimpleNamespace(user_id=None, role="admin")
    with evaluation_sessions() as worker:
        job = _database_job(worker)
        _seed_confirmed_regions(worker, job)
        recognition_eval.run_recognition_evaluation(
            worker,
            job.id,
            a_call=lambda _d, _j, question, _i: _raw(question["question_key"]),
            b_call=lambda _d, _j, _key, _pdf: (
                "![图](images/f0.png) 题干",
                [("images/f0.png", PNG)],
            ),
        )
    with evaluation_sessions() as reader:
        stored = reader.get(ImportJob, job.id)
        assert stored.status is ImportJobStatus.succeeded
        entry = stored.stage_outputs[EVALUATION_FLAG]["questions"]["q1"]
        crop_artifact_id = entry["images"][0]["artifact_id"]
        mineru_artifact_id = entry["b"]["markdown_images"][0]["artifact_id"]
        crop_artifact = reader.get(ProcessingArtifact, uuid.UUID(crop_artifact_id))
        mineru_artifact = reader.get(ProcessingArtifact, uuid.UUID(mineru_artifact_id))
        assert crop_artifact is not None and crop_artifact.import_job_id == job.id
        assert mineru_artifact is not None and mineru_artifact.import_job_id == job.id
        assert mineru_artifact.artifact_type == "recognition_eval_mineru_image"
        assert recognition_eval.evaluation_asset(reader, job.id, "q1", "p01", admin) == PNG
        assert recognition_eval.evaluation_asset(reader, job.id, "q1", "mineru-0", admin) == PNG


def test_database_zjw_run_fetches_the_paper_page_with_the_real_fetch_page(
    evaluation_sessions, monkeypatch, tmp_path
):
    """回归：_run_zjw 必须能用真实的 _fetch_page 抓到原卷页并跑出逐题结果。

    只在测试里替身 fetcher 与渲染器，不替身 _fetch_page：缺少该名字时整卷会以
    RECOGNITION_EVALUATION_FAILED 结束（真实任务 6 毫秒即失败）。
    """

    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path)
    monkeypatch.setattr(
        recognition_eval,
        "_text_structure",
        lambda _db, _job, _markdown: {
            "stem_markdown": "文本整理题干",
            "options": [],
            "answer": "",
            "solution": "",
            "formulas": [],
        },
    )
    rendered = _rendered_png()
    fetched: list[tuple[str, object]] = []

    class Fetcher:
        def fetch_html(self, url, header):
            fetched.append((url, header))
            return ZJW_PAPER_HTML

        def fetch_image(self, url, header):
            return rendered

        def fetch_answer(self, *_args):
            pytest.fail("student 版本不应请求答案页")

    def a_call(_db, _job, bundle, _images):
        return {
            "question_key": bundle["question_key"],
            "stem_markdown": "1. 如图，求证：AB 平面 C。",
            "options": [],
            "answer": "",
            "solution": "",
            "formulas": [],
            "figure_refs": [],
            "asset_decisions": [],
            "source_refs": {"stem_markdown": ["stem"], "answer": [], "solution": []},
        }

    with evaluation_sessions() as worker:
        job = _zjw_job(worker)
        recognition_eval.run_recognition_evaluation(
            worker,
            job.id,
            a_call=a_call,
            b_call=lambda _d, _j, _key, _pdf: ("MinerU 正文", []),
            fetcher=Fetcher(),
            renderer=lambda *_args, **_kwargs: rendered,
        )
    with evaluation_sessions() as reader:
        stored = reader.get(ImportJob, job.id)
        assert stored.status is ImportJobStatus.succeeded
        assert stored.error_code is None
        state = stored.stage_states["extracting_questions"]
        assert state["status"] == "succeeded"
        assert state["question_count"] == 1
        evaluation = stored.stage_outputs[EVALUATION_FLAG]
        assert evaluation["source"] == "zjw"
        questions = evaluation["questions"]
        assert sorted(questions) == ["q0001"]
        entry = questions["q0001"]
        assert entry["source_order"] == 1
        assert entry["question_no"] == "1"
        assert entry["a"]["status"] == "succeeded"
        assert entry["a"]["result"]["stem_markdown"] == "1. 如图，求证：AB 平面 C。"
        assert entry["b"]["status"] == "succeeded"
        assert entry["b"]["result"]["stem_markdown"] == "文本整理题干"
        assert entry["parts"] == [{"part_id": "stem", "role": "question", "page_no": None}]
        assert entry["images"][0]["asset_key"] == "part-stem"
        # A 路片段图是本题新创建的产物：必须已落盘，且对比页能按 asset_key 读回字节。
        part_artifact = reader.get(
            ProcessingArtifact, uuid.UUID(entry["images"][0]["artifact_id"])
        )
        assert part_artifact is not None and part_artifact.import_job_id == job.id
        assert recognition_eval.evaluation_asset(
            reader, job.id, "q0001", "part-stem", SimpleNamespace(user_id=None, role="admin")
        ) == rendered
        detail = recognition_eval.evaluation_detail(
            reader, job.id, SimpleNamespace(user_id=None, role="admin")
        )
    assert detail["source"] == "zjw"
    assert detail["summary"]["question_count"] == 1
    assert detail["summary"]["a_succeeded"] == 1
    assert detail["summary"]["b_succeeded"] == 1
    assert detail["summary"]["shared_prep_seconds"] is not None
    # 原卷页必须经真实 _fetch_page 取到（替身只到 fetcher 为止）。
    assert fetched == [(ZJW_URL, None)]


def test_database_non_evaluation_job_has_no_comparison(evaluation_sessions):
    """验证非对比任务查询对比详情时报错。"""
    with evaluation_sessions() as db:
        job = _database_job(db, evaluation=False)
        with pytest.raises(BusinessError):
            recognition_eval.evaluation_detail(db, job.id, SimpleNamespace(user_id=None, role="admin"))


@pytest.mark.asyncio
async def test_reprocess_api_rejects_evaluation_job(client, db_session, clean_business_tables):
    """重新处理会把结果推进正式流水线，实验任务必须被拒绝。"""

    from app.api.dependencies import Identity, UserRole, get_current_identity
    from app.main import app

    batch = ImportBatch(created_by=uuid.uuid4(), source="local_upload", input_payload={})
    paper = Paper(paper_title="识别对照重处理", source_provider="local_upload")
    db_session.add_all([batch, paper])
    await db_session.flush()
    job = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.initial_import,
        status=ImportJobStatus.succeeded,
        current_stage=ImportJobStage.extracting_questions,
        stage_inputs={
            "pipeline_version": PIPELINE_REGION,
            EVALUATION_TEXT_BINDING: _binding("text"),
            EVALUATION_FLAG: True,
        },
        stage_outputs={},
        stage_states={},
    )
    db_session.add(job)
    await db_session.commit()
    app.dependency_overrides[get_current_identity] = lambda: Identity(user_id=uuid.uuid4(), role=UserRole.admin)

    response = await client.post(f"/api/v1/imports/{job.id}/reprocess", json={"mode": "reparse"})

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    assert "识别对照" in response.json()["error"]["message"]
