"""逐题简版的离线取材与真实测试库闭环；不调用外站或模型。"""
import uuid
from urllib.parse import parse_qs

import fitz
import httpx
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.config import settings
from app.models import ImportBatch, ImportJob, ImportJobStage, ImportJobStatus, ImportJobType, Paper, QuestionCandidate
from app.services.zjw.question_fetch import QuestionFetcher, ZjwQuestionFetchError, _merge_cookies
from app.services.zjw.question_cookie import load_cookie_jar, ZjwCookieError
from app.services.zjw import question_llm as pipeline
from app.services.questions.source_review import build_source_comparison, load_current_bundle, read_source_material, assert_mineru_actor
from app.api.dependencies import Identity, UserRole
from app.utils.errors import BusinessError
from tests.conftest import TEST_DB_SYNC_URL, USER_ID

URL = "https://zujuan.xkw.com/11p123.html"
DETAIL = "https://zujuan.xkw.com/11q456.html"


def png():
    """生成一张 40×40 的 PNG 字节，作为图片素材替身。"""
    doc = fitz.open()
    page = doc.new_page(width=40, height=40)
    data = page.get_pixmap().tobytes("png")
    doc.close()
    return data


class Resolver:
    """网络解析器替身：把任意主机解析为固定公网地址。"""
    async def resolve(self, host, port=443):
        """返回固定的公网地址，替代真实 DNS 解析。"""
        return ["93.184.216.34"]


@pytest.mark.parametrize("allowed", [True, False])
def test_dynamic_answer_normal_permission_flow(allowed):
    """验证取答案流程按权限走通，受限时以 source_restricted 失败，并保留原 cookie。"""
    requests = []
    def handler(request):
        requests.append(request)
        if request.url.path.endswith("check_ques_parse"):
            assert request.method == "POST"
            assert parse_qs(request.content.decode()) == {"quesId": ["456"], "bankId": ["11"]}
            assert "user_token=fake-token" in request.headers["cookie"]
            assert "challenge=ok" in request.headers["cookie"]
            return httpx.Response(200, json={"key": "fake-key" if allowed else ""})
        if request.url.path == "/zujuan-api/base":
            return httpx.Response(200, text='window.answerAndParse="https://imzujuan.xkw.com/answer";', headers={"content-type": "text/javascript"})
        assert request.url.host == "imzujuan.xkw.com"
        assert request.url.path == "/answer/456/11/fake-key"
        assert "cookie" not in request.headers
        return httpx.Response(200, content=png(), headers={"content-type": "image/png"})
    fetcher = QuestionFetcher(transport=httpx.MockTransport(handler), resolver=Resolver())
    fetcher.page_cookie = "challenge=ok"
    if allowed:
        assert fetcher.fetch_answer(DETAIL, "", "user_token=fake-token; bankId=11").startswith(b"\x89PNG")
        assert len(requests) == 3
    else:
        with pytest.raises(ZjwQuestionFetchError, match="source_restricted"):
            fetcher.fetch_answer(DETAIL, "", "user_token=fake-token; bankId=11")
        assert len(requests) == 1
    assert "user_token=original" in _merge_cookies("user_token=original", "user_token=other; challenge=ok")


def test_cookie_owner_and_private_mode(monkeypatch, tmp_path):
    """验证 cookie 只对归属用户开放，权限位过宽时拒绝加载。"""
    path = tmp_path / "cookie.txt"
    path.write_text("user_token=fake-token; bankId=11")
    path.chmod(0o600)
    monkeypatch.setattr(settings, "ZJW_COOKIE_FILE", str(path))
    monkeypatch.setattr(settings, "ZJW_COOKIE_OWNER_ID", str(USER_ID))
    assert load_cookie_jar(USER_ID).header_for("zujuan.xkw.com")
    with pytest.raises(ZjwCookieError):
        load_cookie_jar(uuid.uuid4())
    path.chmod(0o644)
    with pytest.raises(ZjwCookieError):
        load_cookie_jar(USER_ID)


@pytest.fixture
def db(clean_business_tables, monkeypatch, tmp_path):
    """提供绑定测试库的同步会话，并把存储根目录指向临时路径。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path)
    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    with Session(engine, expire_on_commit=False) as session:
        yield session
    engine.dispose()


def make_job(db):
    """创建一个 ZJW 逐题抽取任务与配套试卷，返回两者。"""
    batch = ImportBatch(created_by=USER_ID, source="zjw", input_payload={})
    paper = Paper(paper_title="mock paper", subject="math", source_provider="zjw", source_url=URL)
    db.add_all([batch, paper])
    db.flush()
    job = ImportJob(batch_id=batch.id, paper_id=paper.id, job_type=ImportJobType.initial_import,
                    current_stage=ImportJobStage.extracting_questions, status=ImportJobStatus.queued,
                    stage_inputs={"pipeline_version": "zjw-question-llm-v1", "recognition_mode": "vision_llm",
                                  "review_mode": "manual", "extract_binding": {"purpose": "question_extract_vision", "requested_purpose": "question_extract_vision",
                                      "request_parameters": {}, "provider_version": 1, "process_policy_version": 1},
                                  "source_edition": "student", "source_url": URL}, stage_states={}, stage_outputs={})
    db.add(job)
    db.commit()
    return job, paper


def test_student_paused_after_admission_returns_to_queue_without_retry(db):
    from app.services.zjw import source_gate
    from app.services.imports.zjw_admission import admit_zjw_import

    job, _ = make_job(db)
    job.stage_states = {"extracting_questions": {"questions": {"q0001": {"status": "succeeded"}}}}
    job.status = ImportJobStatus.running
    db.commit()
    source_gate.pause()
    pipeline.run_zjw_question_extract(db, job.id)
    db.refresh(job)
    assert job.status == ImportJobStatus.queued and job.retry_count == 0
    assert job.error_code is None
    state = job.stage_states["extracting_questions"]
    assert state["status"] == "pending" and state["attempt_token"] is None
    assert state["questions"]["q0001"]["status"] == "succeeded"
    assert not admit_zjw_import(db, job.stage_inputs, job=job)
    assert not admit_zjw_import(db, job.stage_inputs)
    assert source_gate.resume()
    assert admit_zjw_import(db, job.stage_inputs, job=job)
    assert job.status == ImportJobStatus.running and job.retry_count == 0


def _requeue_failed(db, job):
    assert job.status == ImportJobStatus.failed
    job.retry_count += 1
    job.status = ImportJobStatus.queued
    job.finished_at = job.error_code = job.error_detail = None
    db.commit()


def test_student_retry_cache_candidates_and_image_review(db, monkeypatch):
    """验证学生版抽取的缓存重试、候选落库、图片来源校验与人工修改保留的完整闭环。"""
    job, paper = make_job(db)
    questions = [{"question_key": f"q{i:04}", "question_no": str(i), "source_order": i,
                  "content_html": f'<p>{i}. test stem</p><img src="https://staticzujuan.xkw.com/formula.png">', "content_hash": str(i), "detail_url": DETAIL}
                 for i in (1, 2)]
    monkeypatch.setattr(pipeline, "_questions", lambda *_: questions)
    class Fetcher:
        def fetch_html(self, url, header):
            assert url == URL and header is None
            return "<html>mock</html>"
        def fetch_image(self, url, header):
            return png()
        def fetch_answer(self, *_):
            pytest.fail("student must never request answers")
    calls = []
    fail = True
    def extractor(bundle, images):
        nonlocal fail
        calls.append(bundle["question_key"])
        assert all(image.startswith(b"\x89PNG") for image in images)
        assert len(images) == 1
        if bundle["question_key"] == "q0002" and fail:
            fail = False
            raise ValueError("mock transient")
        return {"question_key": bundle["question_key"], "stem_markdown": "test stem", "answer": "",
                "figure_refs": [{"figure_id": bundle["figure_assets"][0]["figure_id"], "source_part_id": "stem", "role": "stem"}],
                "asset_decisions": [{"figure_id": bundle["figure_assets"][0]["figure_id"], "kind": "figure"}],
                "solution": "", "source_refs": {"stem_markdown": ["stem"], "answer": [], "solution": []}}
    kwargs = dict(extractor=extractor, fetcher=Fetcher(), renderer=lambda *_args, **_kw: png(), sleeper=lambda _: None)
    pipeline.run_zjw_question_extract(db, job.id, **kwargs)
    db.refresh(job)
    assert job.status == ImportJobStatus.failed, job.error_detail
    assert list(job.stage_outputs["zjw_questions"]["questions"]) == ["q0001"]
    assert not list(db.scalars(select(QuestionCandidate).where(QuestionCandidate.import_job_id == job.id)))
    _requeue_failed(db, job)
    pipeline.run_zjw_question_extract(db, job.id, **kwargs)
    db.refresh(job)
    assert job.current_stage == ImportJobStage.embedding, job.error_detail
    assert calls == ["q0001", "q0002", "q0002"]
    rows = list(db.scalars(select(QuestionCandidate).where(QuestionCandidate.import_job_id == job.id).order_by(QuestionCandidate.source_order)))
    assert len(rows) == 2 and paper.current_result_job_id is None
    candidate = rows[0]
    bundle = load_current_bundle(db, job, candidate, expected_hash=candidate.split_evidence["bundle_hash"])
    comparison = build_source_comparison(candidate, job.id, bundle)
    assert comparison["source_type"] == "zjw_question"
    assert all(comparison[key] is None for key in ("crop_pdf_path", "crop_pdf_sha256", "region_revision", "bound_region_revision"))
    assert comparison["parts"][0]["page_no"] is None and comparison["parts"][0]["rect"] is None
    assert read_source_material(db, job, candidate, kind="part", part_id="stem")[0] == png()
    figure = comparison["figure_assets"][0]
    assert figure["path"] == f"/api/v1/question-candidates/{candidate.id}/source-materials/figures/q0001-f0001"
    assert read_source_material(db, job, candidate, kind="figure", part_id="q0001-f0001")[0] == png()
    with pytest.raises(BusinessError):
        read_source_material(db, job, candidate, kind="figure", part_id="unknown")
    from app.api.question_figures import referenced_figure_bytes
    from app.models import ProcessingArtifact, File
    artifact = db.get(ProcessingArtifact, uuid.UUID(figure["artifact_id"]))
    file_record = db.get(File, artifact.file_id)
    assert referenced_figure_bytes(artifact, file_record, png()) == png()
    original_metadata = artifact.artifact_metadata
    for changes in ({"question_key": "q0002"}, {"source_part_id": "other"}, {"derived_from": "other"}):
        artifact.artifact_metadata = {**original_metadata, **changes}
        with pytest.raises(BusinessError):
            read_source_material(db, job, candidate, kind="figure", part_id="q0001-f0001")
    artifact.artifact_metadata = original_metadata
    original_job_id = artifact.import_job_id
    artifact.import_job_id = uuid.uuid4()
    with pytest.raises(BusinessError):
        read_source_material(db, job, candidate, kind="figure", part_id="q0001-f0001")
    artifact.import_job_id = original_job_id
    original_checksum = artifact.checksum
    artifact.checksum = "0" * 64
    with pytest.raises(BusinessError):
        read_source_material(db, job, candidate, kind="figure", part_id="q0001-f0001")
    artifact.checksum = original_checksum
    with pytest.raises(BusinessError):
        referenced_figure_bytes(artifact, file_record, png() + b"tampered")
    with pytest.raises(BusinessError):
        read_source_material(db, job, candidate, kind="pdf")
    assert_mineru_actor(db, job, Identity(user_id=USER_ID, role=UserRole.user))
    assert_mineru_actor(db, job, Identity(user_id=uuid.uuid4(), role=UserRole.admin))
    with pytest.raises(BusinessError):
        assert_mineru_actor(db, job, Identity(user_id=uuid.uuid4(), role=UserRole.user))
    # Route actual persisted candidate vectors, but never call an embedding provider.
    from app.models import QuestionEmbedding, Question, PaperQuestion
    from app.services.imports.stages import route
    from app.tasks.import_pipeline.dispatcher import run_import_job
    from app.services.questions.publishing import _require_mineru_source
    _require_mineru_source(db, job, candidate)
    for row in rows:
        db.add(QuestionEmbedding(candidate_id=row.id, embedding_model="mock", embedding_dimension=1024,
            output_dtype="float32", embedding_version="mock-v1", content_hash="a" * 64, embedding=[1.0] + [0.0] * 1023))
    job.stage_inputs = {**job.stage_inputs, "embedding_binding_snapshot": {"embedding_version": "mock-v1"},
        "review_policy_snapshot": {"version": 1, "auto_approve_enabled": True,
            "auto_approve_min_confidence": "0.1", "provisional_min_confidence": "0.1", "random_sample_rate": "0"}}
    job.stage_states = {**job.stage_states, "embedding": {"status": "succeeded"}}
    job.current_stage = ImportJobStage.routing
    db.commit()
    monkeypatch.setattr(route, "assert_embedding_namespace_readable", lambda *_args: None)
    assert run_import_job(db, job.id) is False
    db.refresh(job)
    db.refresh(paper)
    assert job.stage_states["question_review"]["status"] == "pending"
    assert paper.current_result_job_id is None
    assert not list(db.scalars(select(PaperQuestion).where(PaperQuestion.paper_id == paper.id)))
    assert not list(db.scalars(select(Question).where(Question.created_by_job_id == job.id)))
    candidate.stem_text = "human corrected"
    candidate.split_evidence = {**candidate.split_evidence, "human_content_edited": True}
    job.current_stage = ImportJobStage.extracting_questions
    db.commit()
    pipeline.run_zjw_question_extract(db, job.id, **kwargs)
    db.refresh(candidate)
    assert candidate.stem_text == "human corrected"
    assert calls == ["q0001", "q0002", "q0002"]
    job.stage_outputs["zjw_questions"]["questions"]["q0001"]["bundle"]["parts"][0]["image_sha256"] = "0" * 64
    with pytest.raises(BusinessError):
        load_current_bundle(db, job, candidate, expected_hash=candidate.split_evidence["bundle_hash"])


@pytest.mark.asyncio
async def test_submission_freezes_new_version_and_dispatch_skips_pdf(
    clean_business_tables, db_session, active_embedding_binding, monkeypatch
):
    """验证提交冻结新版本配置，逐题流水线跳过 PDF 阶段直接进入抽题。"""
    from app.services.imports import submission, recognition
    from app.services.imports.zjw_discovery import DiscoveredPaper
    from app.tasks.import_pipeline.dispatcher import next_stage, dispatch_decision
    # 向量快照必须是真实存在的绑定：批次推进时要按 binding_id 反查用途并加锁
    # （app/services/settings/binding_references.py:100），伪造的字符串会在那里被判为非法快照。
    frozen = {"pipeline_version": "zjw-question-llm-v1", "recognition_mode": "vision_llm",
              "review_mode": "manual", "source_edition": "student", "extract_binding": {"purpose": "question_extract_vision", "requested_purpose": "question_extract_vision",
                                      "request_parameters": {}, "provider_version": 1, "process_policy_version": 1},
              "embedding_binding_snapshot": {"binding_id": str(active_embedding_binding)}}
    async def freeze(*_args, **_kwargs):
        return dict(frozen)
    monkeypatch.setattr(submission, "freeze_region_selection", freeze)
    batch = await submission.create_zjw_batch(db_session, urls=[URL], raw_subject="math", normalized_subject="math",
                                              auto_paginate=False, identity=Identity(user_id=USER_ID, role=UserRole.user),
                                              pipeline_version=frozen["pipeline_version"], source_edition="student")
    outcome, item_id = await submission._persist_zjw_paper(db_session, batch_id=batch.id, source_order=1,
        paper=DiscoveredPaper(URL, URL, "123", "mock", URL), subject="math", identity=None)
    assert outcome == "created"
    from app.models import ImportBatchExecutionStatus, ImportBatchItem
    from app.services.imports import batch_execution
    assert (await db_session.get(ImportBatchItem, item_id)).job_id is None
    # 批次冻结向量配置现在随批次 input_payload 一起落库（由 execution_config 解析），
    # advance_batch 只读取已冻结内容，不再自己补一次模型探测。
    batch.execution_status = ImportBatchExecutionStatus.running
    await db_session.flush()
    job_id = await db_session.run_sync(lambda db: batch_execution.advance_batch(db, batch.id))
    job = await db_session.get(ImportJob, job_id)
    assert job.current_stage == ImportJobStage.extracting_questions
    assert job.stage_inputs["extract_binding"] == frozen["extract_binding"]
    assert job.stage_inputs["embedding_binding_snapshot"] == {"binding_id": str(active_embedding_binding)}
    assert next_stage(None, pipeline=frozen["pipeline_version"]) == "extracting_questions"
    assert dispatch_decision("extracting_questions", job.stage_inputs, "queued") == "run"
    assert dispatch_decision("preparing_pdf", job.stage_inputs, "queued") == "fail"
    assert recognition.pipeline_version({}) == "legacy_markdown"
    assert next_stage(None) == "preparing_pdf"


@pytest.mark.asyncio
async def test_options_only_need_vision_embedding_not_layout_or_cookie(monkeypatch):
    """验证逐题模式只依赖视觉模型、独立审核模型与嵌入绑定，不要求版面或 cookie 可用。"""
    from app.services.imports import recognition, embedding_snapshot, metadata_analysis
    from app.services.zjw import question_cookie
    async def resolve(_db, purpose, **_kwargs):
        if purpose == recognition.VISION_PURPOSE:
            return {"supports_images": True, "model_name": "mock-vision"}, None
        if purpose == recognition.REVIEW_PURPOSE:
            return {"supports_images": True, "model_name": "mock-review"}, None
        return None, "not configured"
    async def embedding(_db):
        return {"binding_id": "frozen"}
    async def stub_metadata_analysis(_db):
        return {}
    monkeypatch.setattr(recognition, "_resolve_binding", resolve)
    monkeypatch.setattr(embedding_snapshot, "freeze_embedding_binding_snapshot", embedding)
    monkeypatch.setattr(metadata_analysis, "describe_metadata_analysis", stub_metadata_analysis)
    monkeypatch.setattr(question_cookie, "cookie_availability", lambda _: question_cookie.CookieAvailability(False, "absent"))
    options = (await recognition.describe_recognition_options(None, USER_ID))["zjw_question"]
    # 新策略冻结字段与两个模型名是本次新增的投影；版面与 cookie 仍不参与可用性判定。
    assert options == {
        "pipeline_version": "zjw-question-llm-v1", "recognition_mode": "vision_llm",
        "recognition_strategy": recognition.RECOGNITION_STRATEGY,
        "review_policy": recognition.REVIEW_POLICY,
        "review_mode": "automatic",
        "available": True, "reason": None,
        "model_name": "mock-vision", "review_model_name": "mock-review",
        "cookie_available": False,
    }
    # 缺独立审核模型时逐题入口必须不可用，而不是回退视觉模型。
    async def vision_only(_db, purpose, **_kwargs):
        if purpose == recognition.VISION_PURPOSE:
            return {"supports_images": True, "model_name": "mock-vision"}, None
        return None, "not configured"
    monkeypatch.setattr(recognition, "_resolve_binding", vision_only)
    without_review = (await recognition.describe_recognition_options(None, USER_ID))["zjw_question"]
    assert without_review["available"] is False
    assert without_review["reason"] == "not configured"
    assert without_review["review_model_name"] is None


def test_annotated_materials_are_local_images(monkeypatch):
    """验证标注版直接凭 detail_url 获取答案图（不发多余单题详情 HTML 请求），且不落库链接与 cookie。"""
    from app.services.zjw.question_cookie import ZjwCookieJar
    class Fetcher:
        def fetch_html(self, url, header):
            pytest.fail(f"annotated mode must not issue redundant detail HTML GET: {url}")
        def fetch_answer(self, url, page, header):
            assert url == DETAIL and page == "" and header == "user_token=fake"
            return png()
    question = {"question_key": "q0001", "question_no": "1", "source_order": 1,
                "content_html": "<p>stem</p>", "content_hash": "mock", "detail_url": DETAIL}
    prepared = pipeline._prepare_question(question, edition="annotated", jar=ZjwCookieJar({"zujuan.xkw.com": "user_token=fake"}),
        fetcher=Fetcher(), renderer=lambda *_args, **_kwargs: png(), cancel_requested=lambda: False)
    assert len(prepared["images"]) == 2
    assert [part["role"] for part in prepared["bundle"]["parts"]] == ["question", "answer_solution"]
    assert prepared["bundle"]["answer_state"] == "selected"
    assert "user_token" not in str(prepared["bundle"]) and "https://" not in str(prepared["bundle"])


def test_student_retry_reuses_persisted_paper_html_deduplicates_images_and_skips_idle_sleep(db, monkeypatch):
    """验证重试复用已持久化试卷 HTML（零主站重抓）、整卷图片按 URL 去重且学生版不做无意义题间休眠。"""
    job, _paper = make_job(db)
    shared_img = "https://staticzujuan.xkw.com/quesimg/Upload/formula/shared.png"
    questions = [
        {"question_key": f"q{i:04}", "question_no": str(i), "source_order": i,
         "content_html": f'<p>{i}. test</p><img src="{shared_img}"><img src="{shared_img}">',
         "content_hash": str(i), "detail_url": DETAIL}
        for i in (1, 2)
    ]
    monkeypatch.setattr(pipeline, "_questions", lambda *_: questions)
    html_fetches = []
    image_fetches = []
    sleeps = []

    class Fetcher:
        def fetch_html(self, url, header):
            html_fetches.append(url)
            return "<html>mock paper</html>"

        def fetch_image(self, url, header):
            image_fetches.append(url)
            return png()

    fail_once = True

    def extractor(bundle, images):
        nonlocal fail_once
        if bundle["question_key"] == "q0002" and fail_once:
            fail_once = False
            raise ValueError("transient extract failure")
        return {
            "question_key": bundle["question_key"],
            "stem_markdown": "test",
            "answer": "",
            "solution": "",
            "figure_refs": [],
            "asset_decisions": [],
            "source_refs": {"stem_markdown": ["stem"], "answer": [], "solution": []},
        }

    kwargs = dict(
        extractor=extractor,
        fetcher=Fetcher(),
        renderer=lambda *_args, **_kw: png(),
        sleeper=lambda secs: sleeps.append(secs),
    )
    pipeline.run_zjw_question_extract(db, job.id, **kwargs)
    db.refresh(job)
    assert job.status == ImportJobStatus.failed
    assert html_fetches == [URL]
    assert image_fetches == [shared_img]  # Q1 两张同 URL 只拉 1 次，Q2 复用整卷内存缓存不再拉
    assert sleeps == []  # 学生版不睡题间间隔

    # 第二次重试：直接读落盘的 zjw_source_html 产物，对主站零请求！
    _requeue_failed(db, job)
    pipeline.run_zjw_question_extract(db, job.id, **kwargs)
    db.refresh(job)
    assert job.current_stage == ImportJobStage.embedding, job.error_detail
    assert html_fetches == [URL]
    assert sleeps == []


@pytest.mark.offline_e2e
def test_real_question_renderer_keeps_javascript_disabled():
    """验证真实渲染器在关闭 JavaScript 时仍能输出完整宽度的题目图片。"""
    from app.services.zjw.question_render import render_question_png
    # Previously hung in addStyleTag when the context disabled JavaScript.
    image = render_question_png(pipeline._document("<p>1. 求 2 + 2</p>"))
    pixmap = fitz.Pixmap(image)
    assert pixmap.width == 1832
    assert pixmap.height > 0


@pytest.mark.offline_e2e
def test_real_question_renderer_downscales_tall_question_within_pixel_limit():
    """验证超长合法题（如含大表格的统计大题）自适应降 DPR，完整渲染且总像素不超上限。"""
    from app.services.zjw.question_render import render_question_png

    tall_html = pipeline._document("<div style='height:3600px'>长题统计表</div>")
    image = render_question_png(tall_html)
    pixmap = fitz.Pixmap(image)
    assert 916 <= pixmap.width < 1832
    assert pixmap.height > 3600
    assert pixmap.width * pixmap.height <= 8_000_000


@pytest.mark.offline_e2e
def test_real_question_renderer_still_rejects_excessive_css_area():
    """验证即使降到 1x 仍超像素上限的异常长页面仍会被拒绝。"""
    from app.services.zjw.question_render import ZjwQuestionRenderError, render_question_png

    huge_html = pipeline._document("<div style='height:10000px'>异常超长</div>")
    with pytest.raises(ZjwQuestionRenderError, match="超出像素上限"):
        render_question_png(huge_html)


def test_svg_formula_is_normalized_without_losing_transparency():
    """验证 SVG 公式被栅格化为保留透明通道的 PNG。"""
    svg = b'<svg xmlns="http://www.w3.org/2000/svg" width="80" height="30"><path d="M0 0 L80 30" stroke="black"/></svg>'
    image = pipeline.normalize_png(svg)
    pixmap = fitz.Pixmap(image)
    assert image.startswith(b"\x89PNG")
    assert (pixmap.width, pixmap.height, pixmap.alpha) == (80, 30, 1)


def test_oversized_svg_is_rejected_before_rasterizing():
    """验证超大 SVG 在栅格化之前就被拒绝。"""
    svg = b'<svg xmlns="http://www.w3.org/2000/svg" width="10000" height="10000"></svg>'
    with pytest.raises(pipeline.ImportStageError, match="题目图片无效或过大"):
        pipeline.normalize_png(svg)


@pytest.mark.asyncio
async def test_model_rejected_http_request_retries_once(monkeypatch):
    """验证模型瞬时 HTTP 失败只重试一次并返回结果。"""
    from unittest.mock import AsyncMock
    import asyncio
    import httpx
    request = httpx.Request("POST", "https://model.example/chat?token=private")
    response = httpx.Response(429, request=request)
    gateway = type("Gateway", (), {})()
    gateway.chat = AsyncMock(side_effect=[httpx.HTTPStatusError("private", request=request, response=response), {"ok": True}])
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    assert await pipeline._chat_with_retry(gateway, cancelled=lambda: False) == {"ok": True}
    assert gateway.chat.await_count == 2


@pytest.mark.asyncio
async def test_model_auth_failure_is_safe_and_not_retried():
    """验证模型鉴权失败不重试，且安全信息不泄露请求细节。"""
    from unittest.mock import AsyncMock
    import httpx
    request = httpx.Request("POST", "https://model.example/chat?token=private")
    response = httpx.Response(401, request=request)
    gateway = type("Gateway", (), {})()
    gateway.chat = AsyncMock(side_effect=httpx.HTTPStatusError("private", request=request, response=response))
    with pytest.raises(pipeline.ImportStageError) as caught:
        await pipeline._chat_with_retry(gateway, cancelled=lambda: False)
    assert caught.value.code == "QUESTION_EXTRACT_FAILED"
    assert "401" in caught.value.safe_message
    assert "private" not in caught.value.safe_message
    assert gateway.chat.await_count == 1


def test_labeled_string_options_are_converted_without_guessing():
    """验证带标签的字符串选项被转成对象且不改动原输入，无标签时保持原样。"""
    raw = {"options": ["A. $a^{\\frac{3}{2}}$", "B． $a$", {"label": "C", "text": "$b$"}]}
    normalized = pipeline._normalize_model_options(raw)
    assert normalized["options"] == [
        {"label": "A", "text": "$a^{\\frac{3}{2}}$"},
        {"label": "B", "text": "$a$"},
        {"label": "C", "text": "$b$"},
    ]
    assert isinstance(raw["options"][0], str)
    ambiguous = {"options": ["an unlabeled choice"]}
    assert pipeline._normalize_model_options(ambiguous) == ambiguous


def test_visual_prompt_declares_option_element_fields():
    """验证视觉提示词声明选项字段结构，且不向模型示范不存在的选项条目。"""
    prompt = pipeline._vision_prompt({"question_key": "q0013", "question_no": "13", "parts": [], "figure_assets": []})
    assert "options 为对象数组，每项 label 和 text 均为字符串" in prompt
    assert '"options":[]' in prompt
    assert '"label":"A"' not in prompt


def test_model_figure_ids_use_server_owned_source_mapping():
    """验证模型给出的图形编号一律换成服务端来源映射，非法项保持原样。"""
    bundle = {"figure_assets": [{"figure_id": "f0001", "source_part_id": "stem"}]}
    raw = {"figure_refs": ["f0001", {"figure_id": "f0001"}, {"figure_id": "f0001", "source_part_id": "wrong"}, "unknown"]}
    fixed = pipeline._normalize_model_figures(raw, bundle)
    assert fixed["figure_refs"][:2] == [{"figure_id": "f0001", "source_part_id": "stem"}] * 2
    assert fixed["figure_refs"][2:] == raw["figure_refs"][2:]


def test_visual_prompt_declares_figure_element_fields():
    """验证视觉提示词声明配图字段与角色取值，且不示范不存在的 figure_id。"""
    prompt = pipeline._vision_prompt({"question_key": "q0014", "question_no": "14", "parts": [], "figure_assets": []})
    assert "figure_refs 为对象数组，每项 figure_id 和 source_part_id 均为字符串" in prompt
    assert "配图角色词只用 stem 或 solution" in prompt
    assert '"figure_id":"f0001"' not in prompt
    assert '"figure_refs":[]' in prompt


@pytest.mark.parametrize("recovers", [True, False])
def test_invalid_model_shape_gets_one_correction_attempt(recovers):
    """验证模型结构非法时只给一次纠正机会，纠正失败即报错。"""
    bundle = {"question_key": "q0001", "question_no": "1", "parts": [{"part_id": "stem", "role": "question"}],
              "figure_assets": [], "answer_state": "not_selected", "solution_state": "not_selected", "bundle_hash": "test"}
    corrections = []
    def invoke(correction):
        corrections.append(correction)
        refs = ["stem"] if recovers and len(corrections) == 2 else ["unknown"]
        return {"stem_markdown": "stem", "source_refs": {"stem_markdown": refs}}
    if recovers:
        result = pipeline._recognize_prepared(bundle, invoke, source_order=1, edition="student")
        assert result["source_refs"]["stem_markdown"] == ["stem"]
    else:
        with pytest.raises(pipeline.ImportStageError):
            pipeline._recognize_prepared(bundle, invoke, source_order=1, edition="student")
    assert len(corrections) == 2
    assert corrections[0] is None
    assert corrections[1] == "题目来源引用无效"


def test_xkw_editor_image_host_is_asset_only():
    """验证编辑器图片域名只作为素材来源，相似域名与文档链接都不被误判。"""
    from app.services.zjw.url_rules import classify_source_url, is_supported_asset_host
    from app.services.zjw.html_sanitizer import sanitize_html_fragment
    url = "https://img.xkw.com/dksih/QBM/editorImg/2026/6/9/figure.png?x-oss-process=image/resize,w_500"
    material = sanitize_html_fragment(f'<img src="{url}">', base_url=URL)
    assert material.asset_urls == [url]
    assert "data-zjw-missing-asset" not in material.html
    assert is_supported_asset_host("img.xkw.com")
    assert not is_supported_asset_host("img.xkw.com.evil.example")
    assert not classify_source_url("https://img.xkw.com/11p123.html").accepted


def test_student_edition_reuses_owner_cookie_when_available_and_falls_back_when_missing(db, monkeypatch):
    """验证普通版在归属账号有本地 Cookie 时优先复用，不可用时回退匿名抓取。"""
    from app.services.zjw.question_cookie import ZjwCookieError, ZjwCookieJar

    job, _ = make_job(db)
    batch = db.get(ImportBatch, job.batch_id)
    seen_owners = []

    def fake_load_ok(owner):
        seen_owners.append(owner)
        return ZjwCookieJar(headers={"zujuan.xkw.com": "user_token=ok; acw_tc=123"})

    monkeypatch.setattr(pipeline, "load_cookie_jar", fake_load_ok)
    jar = pipeline._optional_cookie_for(db, job)
    assert seen_owners == [batch.created_by]
    assert jar is not None
    assert jar.header_for("zujuan.xkw.com") == "user_token=ok; acw_tc=123"

    def fake_load_missing(_owner):
        raise ZjwCookieError("组卷网授权 Cookie 文件不存在")

    monkeypatch.setattr(pipeline, "load_cookie_jar", fake_load_missing)
    assert pipeline._optional_cookie_for(db, job) is None


def test_page_fetch_sends_browser_accept_headers_with_host_only_cookie(monkeypatch):
    """验证页面抓取附带标准浏览器 Accept/Accept-Language 头并保持 identity 与仅主站 Cookie。"""
    import asyncio
    from types import SimpleNamespace
    import httpx
    from app.services.zjw import question_fetch, source_gate

    monkeypatch.setattr(source_gate, "paused", lambda: False)
    seen_headers = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.update(dict(request.headers))
        return httpx.Response(200, text="<html>ok</html>", headers={"content-type": "text/html"})

    target = SimpleNamespace(hostname="zujuan.xkw.com", port=443)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await question_fetch._stream_on_client_with_cookies(
                client,
                URL,
                target=target,
                cookie_header="user_token=ok; acw_tc=123",
                kind="page",
            )

    res = asyncio.run(run())
    assert res.status_code == 200
    assert seen_headers["accept-encoding"] == "identity"
    assert "text/html" in seen_headers["accept"]
    assert "zh-CN" in seen_headers["accept-language"]
    assert seen_headers["cookie"] == "user_token=ok; acw_tc=123"
