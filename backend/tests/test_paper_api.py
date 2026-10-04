"""模块职责：后端自动化测试（backend/tests/test_paper_api.py）。"""

import uuid

import pytest

from app.config import settings
from app.models import (
    CandidateStatus,
    File,
    ImportBatch,
    ImportJob,
    ImportJobStatus,
    ImportJobType,
    Paper,
    PaperQuestion,
    Question,
    QuestionCandidate,
    QuestionQuality,
    QuestionType,
)
from tests.conftest import USER_ID


async def _make_paper(
    db_session,
    *,
    title=None,
    source_title="组卷网页面标题",
    original_filename="高二数学期末卷.pdf",
    exam_year=2026,
    region="徐汇",
    exam_type="期末",
):
    unique = uuid.uuid4().hex[:8]
    batch = ImportBatch(
        created_by=USER_ID,
        source="zjw",
        input_payload={"marker": unique},
    )
    paper = Paper(
        paper_title=title or f"高二数学试卷-{unique}",
        source_provider="zjw",
        source_external_id=unique,
        source_url=f"https://zujuan.xkw.com/paper/{unique}",
        canonical_url=f"https://zujuan.xkw.com/paper/{unique}",
        source_title=source_title,
        original_filename=original_filename,
        content_hash=unique.ljust(64, "0"),
        subject="math",
        stage="high_school",
        grade="grade_11",
        semester="second",
        exam_year=exam_year,
        region=region,
        exam_type=exam_type,
    )
    db_session.add_all([batch, paper])
    await db_session.flush()
    job = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.initial_import,
        status=ImportJobStatus.succeeded,
    )
    db_session.add(job)
    await db_session.flush()
    paper.current_result_job_id = job.id
    paper.created_by_job_id = job.id
    await db_session.flush()
    return paper, job


async def _add_question(db_session, paper, job):
    candidate = QuestionCandidate(
        import_job_id=job.id,
        source_order=3,
        question_no="三、2",
        question_type=QuestionType.subjective,
        stem_text="求函数的单调区间。",
        options_json=None,
        content_fingerprint="c" * 64,
        status=CandidateStatus.duplicate,
    )
    question = Question(
        question_type=QuestionType.subjective,
        stem_text=candidate.stem_text,
        options_json=None,
        content_fingerprint=candidate.content_fingerprint,
        quality_status=QuestionQuality.active,
    )
    db_session.add_all([candidate, question])
    await db_session.flush()
    candidate.duplicate_of_question_id = question.id
    relation = PaperQuestion(
        paper_id=paper.id,
        question_id=question.id,
        candidate_id=candidate.id,
        source_order=3,
        question_no="三、2",
        linked_by_job_id=job.id,
    )
    db_session.add(relation)
    await db_session.flush()
    return question, candidate


@pytest.mark.asyncio
async def test_paper_standard_pdf_streams_only_the_associated_file(
    client,
    db_session,
    tmp_path,
    monkeypatch,
):
    """确认试卷标准 PDF 只流式返回关联文件并带内联下载头。"""
    storage_root = tmp_path / "storage"
    pdf_path = storage_root / "uploads" / "standard.pdf"
    pdf_path.parent.mkdir(parents=True)
    pdf_path.write_bytes(b"%PDF-1.4\nshared-paper\n%%EOF")
    monkeypatch.setattr(settings, "STORAGE_ROOT", storage_root)
    file_record = File(
        storage_key="uploads/standard.pdf",
        original_filename="2026年徐汇期末.pdf",
        mime_type="application/pdf",
        size_bytes=pdf_path.stat().st_size,
        sha256="d" * 64,
        file_type="standard_pdf",
    )
    paper, _ = await _make_paper(db_session)
    db_session.add(file_record)
    await db_session.flush()
    paper.standard_file_id = file_record.id
    await db_session.flush()

    response = await client.get(f"/api/v1/papers/{paper.id}/standard-pdf")

    assert response.status_code == 200
    assert response.content == pdf_path.read_bytes()
    assert response.headers["content-type"].startswith("application/pdf")
    assert response.headers["content-disposition"].startswith("inline;")


@pytest.mark.asyncio
async def test_paper_standard_pdf_rejects_storage_path_escape(
    client,
    db_session,
    tmp_path,
    monkeypatch,
):
    """确认存储路径越界时返回 404 且不泄露文件内容。"""
    storage_root = tmp_path / "storage"
    storage_root.mkdir()
    secret_path = tmp_path / "secret.pdf"
    secret_path.write_bytes(b"not-public")
    monkeypatch.setattr(settings, "STORAGE_ROOT", storage_root)
    file_record = File(
        storage_key="../secret.pdf",
        original_filename="secret.pdf",
        mime_type="application/pdf",
        size_bytes=secret_path.stat().st_size,
        sha256="e" * 64,
        file_type="standard_pdf",
    )
    paper, _ = await _make_paper(db_session)
    db_session.add(file_record)
    await db_session.flush()
    paper.standard_file_id = file_record.id
    await db_session.flush()

    response = await client.get(f"/api/v1/papers/{paper.id}/standard-pdf")

    assert response.status_code == 404
    assert response.content != secret_path.read_bytes()


@pytest.mark.asyncio
async def test_list_papers_searches_source_title_and_filename(client, db_session):
    """确认试卷列表支持按来源标题与原始文件名搜索。"""
    paper, _ = await _make_paper(
        db_session,
        source_title="上海市徐汇区统考",
        original_filename="内部归档名称.pdf",
    )

    by_source = await client.get("/api/v1/papers", params={"q": "徐汇区统考"})
    by_filename = await client.get("/api/v1/papers", params={"q": "内部归档"})

    assert by_source.status_code == 200
    assert [item["id"] for item in by_source.json()["items"]] == [str(paper.id)]
    assert [item["id"] for item in by_filename.json()["items"]] == [str(paper.id)]


@pytest.mark.asyncio
async def test_list_papers_applies_structured_filters(client, db_session):
    """确认试卷列表应用结构化筛选条件。"""
    paper, _ = await _make_paper(db_session, title="筛选目标试卷")

    response = await client.get(
        "/api/v1/papers",
        params={
            "subject": "math",
            "grade": "grade_11",
            "exam_year": 2026,
            "region": "徐汇",
            "exam_type": "期末",
            "source": "zjw",
            "q": "筛选目标",
        },
    )

    assert response.status_code == 200
    assert response.json()["items"][0]["id"] == str(paper.id)
    assert response.json()["items"][0]["paper_title"] == "筛选目标试卷"


@pytest.mark.asyncio
async def test_paper_detail_returns_source_information_and_citation_preview(
    client, db_session
):
    """确认试卷详情返回来源信息与引用预览。"""
    paper, _ = await _make_paper(db_session, title="详情试卷")

    response = await client.get(f"/api/v1/papers/{paper.id}")

    assert response.status_code == 200
    body = response.json()
    assert body["paper_title"] == "详情试卷"
    assert body["source_citation"] == "2026年徐汇期末"
    assert body["source_info"]["original_filename"] == "高二数学期末卷.pdf"
    assert body["source_info"]["source_url"].startswith("https://zujuan.xkw.com/")


@pytest.mark.asyncio
async def test_paper_detail_omits_citation_when_all_source_parts_missing(
    client, db_session
):
    """确认来源信息全部缺失时详情不生成引用串。"""
    paper, _ = await _make_paper(
        db_session,
        exam_year=None,
        region=None,
        exam_type=None,
    )

    response = await client.get(f"/api/v1/papers/{paper.id}")

    assert response.status_code == 200
    assert response.json()["source_citation"] is None


@pytest.mark.asyncio
async def test_patch_paper_updates_metadata_with_optimistic_version(
    client, db_session
):
    """确认修改试卷元数据按乐观版本号递增保存。"""
    paper, _ = await _make_paper(db_session)
    current_version = paper.version

    response = await client.patch(
        f"/api/v1/papers/{paper.id}",
        json={
            "version": current_version,
            "paper_title": "2026届高二数学期末试卷",
            "exam_year": 2025,
            "region": "长宁",
            "exam_type": "期中",
        },
    )

    assert response.status_code == 200
    assert response.json()["paper_title"] == "2026届高二数学期末试卷"
    assert response.json()["source_citation"] == "2025年长宁期中"
    assert response.json()["version"] == current_version + 1


@pytest.mark.asyncio
async def test_patch_paper_rejects_stale_version(client, db_session):
    """确认版本过期时返回 409 VERSION_CONFLICT。"""
    paper, _ = await _make_paper(db_session)

    response = await client.patch(
        f"/api/v1/papers/{paper.id}",
        json={"version": 99, "paper_title": "不会保存"},
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "VERSION_CONFLICT"


@pytest.mark.asyncio
async def test_paper_questions_preserve_original_number_and_candidate_state(
    client, db_session
):
    """确认试卷题目列表保留原始题号与候选状态。"""
    paper, job = await _make_paper(db_session)
    question, candidate = await _add_question(db_session, paper, job)

    response = await client.get(f"/api/v1/papers/{paper.id}/questions")

    assert response.status_code == 200
    assert response.json()["items"] == [
        {
            "question_id": str(question.id),
            "question_number": question.question_number,
            "source_order": 3,
            "question_no": "三、2",
            "question_type": "subjective",
            "stem_text": question.stem_text,
            "quality_status": "active",
            "candidate_id": str(candidate.id),
            "candidate_status": "duplicate",
            "duplicate_of_question_id": str(question.id),
        }
    ]


@pytest.mark.asyncio
async def test_processing_history_marks_current_result(client, db_session):
    """确认处理历史标记当前结果并区分任务类型。"""
    paper, current = await _make_paper(db_session)
    historical = ImportJob(
        batch_id=current.batch_id,
        paper_id=paper.id,
        job_type=ImportJobType.resplit,
        parent_job_id=current.id,
        status=ImportJobStatus.failed,
    )
    db_session.add(historical)
    await db_session.flush()

    response = await client.get(
        f"/api/v1/papers/{paper.id}/processing-history"
    )

    assert response.status_code == 200
    items = {item["id"]: item for item in response.json()["items"]}
    assert items[str(current.id)]["is_current_result"] is True
    assert items[str(historical.id)]["is_current_result"] is False
    assert items[str(historical.id)]["job_type"] == "resplit"


@pytest.mark.asyncio
async def test_paper_audit_events_include_metadata_edit_actor(client, db_session):
    """确认试卷审计事件包含编辑者身份与字段变更。"""
    paper, _ = await _make_paper(db_session)
    update = await client.patch(
        f"/api/v1/papers/{paper.id}",
        json={"version": paper.version, "paper_title": "审计后的标题"},
    )

    response = await client.get(f"/api/v1/papers/{paper.id}/audit-events")

    assert update.status_code == 200
    assert response.status_code == 200
    event = response.json()["items"][0]
    assert event["action"] == "paper.updated"
    assert event["actor_user_id"] == str(USER_ID)
    assert event["actor_role"] == "admin"
    assert event["changes"]["paper_title"]["new"] == "审计后的标题"
