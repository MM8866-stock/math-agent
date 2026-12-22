"""模块职责：后端自动化测试（backend/tests/test_paper_api.py）。"""

from datetime import datetime, timedelta, timezone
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
from app.services.questions.normalization import extract_answer_solution
from app.utils.errors import ErrorCode
from tests.committed_support import (  # noqa: F401
    committed_case as _committed_case,
    committed_module_baseline,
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
    school=None,
    exam_type="期末",
    source_provider="zjw",
    created_at=None,
    succeeded=True,
):
    unique = uuid.uuid4().hex[:8]
    batch = ImportBatch(
        created_by=USER_ID,
        source=source_provider,
        input_payload={"marker": unique},
    )
    paper = Paper(
        paper_title=title or f"高二数学试卷-{unique}",
        source_provider=source_provider,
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
        school=school,
        exam_type=exam_type,
    )
    if created_at is not None:
        paper.created_at = created_at
    db_session.add_all([batch, paper])
    await db_session.flush()
    job = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.initial_import,
        status=(
            ImportJobStatus.succeeded if succeeded else ImportJobStatus.running
        ),
    )
    db_session.add(job)
    await db_session.flush()
    paper.current_result_job_id = job.id if succeeded else None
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
    paper, _ = await _make_paper(db_session, title="筛选目标试卷", school="上海市位育中学")

    response = await client.get(
        "/api/v1/papers",
        params={
            "subject": "math",
            "grade": "grade_11",
            "exam_year": 2026,
            "region": "徐汇",
            "school": "位育",
            "exam_type": "期末",
            "source": "zjw",
            "q": "筛选目标",
        },
    )

    assert response.status_code == 200
    assert response.json()["items"][0]["id"] == str(paper.id)
    assert response.json()["items"][0]["paper_title"] == "筛选目标试卷"
    assert response.json()["items"][0]["school"] == "上海市位育中学"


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
            "school": "延安中学",
            "exam_type": "期中",
        },
    )

    assert response.status_code == 200
    assert response.json()["paper_title"] == "2026届高二数学期末试卷"
    assert response.json()["school"] == "延安中学"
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
            "has_zjw_annotated_source": False,
            "solution_source_id": None,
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


async def _make_ordered_papers(db_session):
    """建三张标题顺序与入库时间顺序交错、且同属唯一区域的试卷。

    标题顺序与时间顺序必须交错（而不是简单相反），四种排序组合才会给出四个
    互不相同的全局顺序；否则「只排当前页」的回归会因为首页内容恰好相同而漏检。
    唯一区域让列表查询只落在这三张试卷上，断言不受同库其他测试残留数据影响。
    """
    marker = uuid.uuid4().hex[:8]
    region = f"排序区-{marker}"
    base = datetime(2026, 3, 1, 12, 0, tzinfo=timezone(timedelta(hours=8)))
    # 标题升序：AAA < MMM < ZZZ；入库时间倒序：MMM > ZZZ > AAA。
    layout = (("AAA", 0), ("MMM", 2), ("ZZZ", 1))
    papers = {}
    for prefix, hours in layout:
        paper, _ = await _make_paper(
            db_session,
            title=f"{prefix}-{marker}",
            region=region,
            created_at=base + timedelta(hours=hours),
        )
        papers[prefix] = paper
    return region, papers


async def _collect_paper_ids(client, params, page_size):
    """逐页拉取全部结果，返回 (id 顺序, total)。"""
    ids: list[str] = []
    page = 1
    while True:
        response = await client.get(
            "/api/v1/papers",
            params={**params, "page": page, "page_size": page_size},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        ids.extend(item["id"] for item in body["items"])
        if page * page_size >= body["total"]:
            return ids, body["total"]
        page += 1


@pytest.mark.asyncio
async def test_paper_list_supports_all_four_sort_combinations(client, db_session):
    """确认试卷列表四种排序组合都按全局顺序生效，而非只排当前页。"""
    region, papers = await _make_ordered_papers(db_session)

    for sort_by, sort_order, expected in (
        ("name", "asc", ("AAA", "MMM", "ZZZ")),
        ("name", "desc", ("ZZZ", "MMM", "AAA")),
        ("created_at", "asc", ("AAA", "ZZZ", "MMM")),
        ("created_at", "desc", ("MMM", "ZZZ", "AAA")),
    ):
        # page_size=2 让顺序必须跨页成立：只排当前页会在这里露出来。
        ids, total = await _collect_paper_ids(
            client,
            {"region": region, "sort_by": sort_by, "sort_order": sort_order},
            page_size=2,
        )
        assert total == 3
        assert ids == [str(papers[prefix].id) for prefix in expected], (
            sort_by,
            sort_order,
        )


@pytest.mark.asyncio
async def test_paper_list_defaults_to_created_at_desc(client, db_session):
    """确认试卷列表不传排序参数时按入库时间倒序。"""
    region, papers = await _make_ordered_papers(db_session)

    response = await client.get(
        "/api/v1/papers", params={"region": region, "page_size": 100}
    )

    assert response.status_code == 200
    assert [item["id"] for item in response.json()["items"]] == [
        str(papers["MMM"].id),
        str(papers["ZZZ"].id),
        str(papers["AAA"].id),
    ]


@pytest.mark.asyncio
async def test_paper_list_breaks_ties_by_id_in_the_same_direction(client, db_session):
    """确认同名同入库时间的试卷按 id 同方向兜底，分页不重不漏。"""
    marker = uuid.uuid4().hex[:8]
    region = f"同序区-{marker}"
    stamp = datetime(2026, 4, 1, 9, 30, tzinfo=timezone(timedelta(hours=8)))
    paper_ids = []
    for _ in range(4):
        paper, _ = await _make_paper(
            db_session,
            title=f"同题名-{marker}",
            region=region,
            created_at=stamp,
        )
        paper_ids.append(str(paper.id))

    ascending, total = await _collect_paper_ids(
        client,
        {"region": region, "sort_by": "created_at", "sort_order": "asc"},
        page_size=3,
    )
    descending, _ = await _collect_paper_ids(
        client,
        {"region": region, "sort_by": "created_at", "sort_order": "desc"},
        page_size=3,
    )

    assert total == 4
    assert ascending == sorted(paper_ids)
    assert descending == sorted(paper_ids, reverse=True)
    assert sorted(ascending) == sorted(descending) == sorted(paper_ids)


@pytest.mark.asyncio
async def test_paper_list_sort_combines_with_existing_filters(client, db_session):
    """确认排序与既有结构化筛选、关键字搜索同时生效。"""
    marker = uuid.uuid4().hex[:8]
    region = f"组合区-{marker}"
    base = datetime(2026, 5, 1, 8, 0, tzinfo=timezone(timedelta(hours=8)))
    first, _ = await _make_paper(
        db_session,
        title=f"AAA-组合-{marker}",
        region=region,
        exam_year=2026,
        created_at=base,
    )
    second, _ = await _make_paper(
        db_session,
        title=f"BBB-组合-{marker}",
        region=region,
        exam_year=2026,
        created_at=base + timedelta(hours=1),
    )
    await _make_paper(
        db_session,
        title=f"CCC-组合-{marker}",
        region=region,
        exam_year=2025,
        created_at=base + timedelta(hours=2),
    )

    response = await client.get(
        "/api/v1/papers",
        params={
            "region": region,
            "exam_year": 2026,
            "q": f"组合-{marker}",
            "sort_by": "name",
            "sort_order": "asc",
            "page_size": 100,
        },
    )

    assert response.status_code == 200
    assert response.json()["total"] == 2
    assert [item["id"] for item in response.json()["items"]] == [
        str(first.id),
        str(second.id),
    ]


@pytest.mark.asyncio
async def test_paper_list_filters_created_range_half_open_in_shanghai_time(
    client, db_session
):
    """确认入库时间范围含下界不含上界，且上海零点边界按同一时刻比较。"""
    marker = uuid.uuid4().hex[:8]
    region = f"时间区-{marker}"
    shanghai = timezone(timedelta(hours=8))
    before, _ = await _make_paper(
        db_session,
        title=f"前一日-{marker}",
        region=region,
        created_at=datetime(2026, 10, 13, 23, 59, 59, tzinfo=shanghai),
    )
    start, _ = await _make_paper(
        db_session,
        title=f"当日零点-{marker}",
        region=region,
        created_at=datetime(2026, 10, 14, 0, 0, 0, tzinfo=shanghai),
    )
    middle, _ = await _make_paper(
        db_session,
        title=f"当日中午-{marker}",
        region=region,
        created_at=datetime(2026, 10, 14, 12, 0, 0, tzinfo=shanghai),
    )
    next_day, _ = await _make_paper(
        db_session,
        title=f"次日零点-{marker}",
        region=region,
        created_at=datetime(2026, 10, 15, 0, 0, 0, tzinfo=shanghai),
    )

    async def ids(params):
        response = await client.get(
            "/api/v1/papers",
            params={
                **params,
                "region": region,
                "sort_by": "created_at",
                "sort_order": "asc",
                "page_size": 100,
            },
        )
        assert response.status_code == 200, response.text
        return [item["id"] for item in response.json()["items"]]

    bounded = await ids(
        {
            "created_from": "2026-10-14T00:00:00+08:00",
            "created_to": "2026-10-15T00:00:00+08:00",
        }
    )
    # 混用 Z 与 +08:00 表示同一时刻，结果必须一致。
    mixed_offsets = await ids(
        {
            "created_from": "2026-10-13T16:00:00Z",
            "created_to": "2026-10-14T16:00:00Z",
        }
    )
    only_from = await ids({"created_from": "2026-10-15T00:00:00+08:00"})
    only_to = await ids({"created_to": "2026-10-14T00:00:00+08:00"})

    assert bounded == [str(start.id), str(middle.id)]
    assert mixed_offsets == bounded
    assert only_from == [str(next_day.id)]
    assert only_to == [str(before.id)]


@pytest.mark.asyncio
async def test_paper_list_rejects_naive_reversed_and_equal_created_range(
    client, db_session
):
    """确认 naive 时间 422，反向或等值的时间范围 400 VALIDATION_ERROR。"""
    naive = await client.get(
        "/api/v1/papers", params={"created_from": "2026-10-14T00:00:00"}
    )
    reversed_range = await client.get(
        "/api/v1/papers",
        params={
            "created_from": "2026-10-15T00:00:00+08:00",
            "created_to": "2026-10-14T00:00:00+08:00",
        },
    )
    equal_range = await client.get(
        "/api/v1/papers",
        params={
            "created_from": "2026-10-14T00:00:00+08:00",
            "created_to": "2026-10-14T00:00:00+08:00",
        },
    )

    assert naive.status_code == 422
    assert reversed_range.status_code == 400
    assert reversed_range.json()["error"]["code"] == "VALIDATION_ERROR"
    assert equal_range.status_code == 400
    assert equal_range.json()["error"]["code"] == "VALIDATION_ERROR"


@pytest.mark.asyncio
async def test_paper_list_rejects_invalid_sort_parameters(client, db_session):
    """确认非法排序字段与方向都被接口以 422 拒绝。"""
    bad_field = await client.get("/api/v1/papers", params={"sort_by": "question_count"})
    bad_order = await client.get("/api/v1/papers", params={"sort_order": "ascending"})

    assert bad_field.status_code == 422
    assert bad_order.status_code == 422


@pytest.mark.asyncio
async def test_paper_list_projects_source_fields_without_hash_or_storage_path(
    client, db_session
):
    """确认列表投影新增顶层来源字段，且不暴露 hash 与存储路径。"""
    paper, _ = await _make_paper(
        db_session,
        title="投影试卷",
        source_title="组卷网原始标题",
        original_filename="本地归档.pdf",
    )

    response = await client.get(
        "/api/v1/papers", params={"q": "投影试卷", "page_size": 100}
    )

    assert response.status_code == 200
    item = response.json()["items"][0]
    assert item["id"] == str(paper.id)
    assert item["source_title"] == "组卷网原始标题"
    assert item["original_filename"] == "本地归档.pdf"
    assert "source_info" not in item
    for leaked in (
        "content_hash",
        "source_url",
        "canonical_url",
        "standard_file_id",
        "source_external_id",
    ):
        assert leaked not in item


@pytest.mark.asyncio
async def test_paper_list_source_fields_stay_nullable_and_detail_keeps_source_info(
    client, db_session
):
    """确认无来源信息时列表字段为 null，详情 source_info 结构保持兼容。"""
    paper, _ = await _make_paper(
        db_session,
        title="空来源试卷",
        source_title=None,
        original_filename=None,
    )

    listed = await client.get("/api/v1/papers", params={"q": "空来源试卷"})
    detail = await client.get(f"/api/v1/papers/{paper.id}")

    assert listed.status_code == 200
    item = listed.json()["items"][0]
    assert item["source_title"] is None
    assert item["original_filename"] is None
    assert detail.status_code == 200
    body = detail.json()
    assert body["source_title"] is None
    assert body["original_filename"] is None
    assert set(body["source_info"]) == {
        "source_external_id",
        "source_title",
        "original_filename",
        "source_url",
        "canonical_url",
        "standard_file_id",
        "content_hash",
    }


@pytest.mark.asyncio
async def test_paper_list_source_filter_is_exact_and_only_imported(
    client, db_session
):
    """确认来源筛选精确匹配 local_upload/zjw，且只列出已入库试卷。"""
    marker = uuid.uuid4().hex[:8]
    region = f"来源区-{marker}"
    local, _ = await _make_paper(
        db_session,
        title=f"本地上传-{marker}",
        region=region,
        source_provider="local_upload",
    )
    zjw, _ = await _make_paper(
        db_session,
        title=f"组卷网-{marker}",
        region=region,
        source_provider="zjw",
    )
    pending, _ = await _make_paper(
        db_session,
        title=f"未入库-{marker}",
        region=region,
        source_provider="local_upload",
        succeeded=False,
    )

    async def ids(source):
        response = await client.get(
            "/api/v1/papers",
            params={"region": region, "source": source, "page_size": 100},
        )
        assert response.status_code == 200, response.text
        return [item["id"] for item in response.json()["items"]]

    assert await ids("local_upload") == [str(local.id)]
    assert await ids("zjw") == [str(zjw.id)]
    assert await ids("local") == []
    assert str(pending.id) not in await ids("local_upload")
    unfiltered = await client.get(
        "/api/v1/papers", params={"region": region, "page_size": 100}
    )
    assert unfiltered.status_code == 200, unfiltered.text
    unfiltered_ids = {item["id"] for item in unfiltered.json()["items"]}
    assert unfiltered_ids == {str(local.id), str(zjw.id)}
    assert str(pending.id) not in unfiltered_ids


@pytest.mark.asyncio
async def test_paper_list_search_escapes_wildcards(client, db_session):
    """确认关键字搜索把 % 与 _ 当字面量，不扩大匹配范围。"""
    marker = uuid.uuid4().hex[:8]
    literal, _ = await _make_paper(
        db_session, title=f"完成率{marker}%达标", region=f"转义区-{marker}"
    )
    await _make_paper(
        db_session, title=f"完成率{marker}X达标", region=f"转义区-{marker}"
    )
    underscore, _ = await _make_paper(
        db_session, title=f"编号{marker}_一", region=f"转义区-{marker}"
    )
    await _make_paper(
        db_session, title=f"编号{marker}A一", region=f"转义区-{marker}"
    )

    percent = await client.get("/api/v1/papers", params={"q": f"{marker}%"})
    under = await client.get("/api/v1/papers", params={"q": f"{marker}_"})

    assert percent.status_code == 200
    assert [item["id"] for item in percent.json()["items"]] == [str(literal.id)]
    assert under.status_code == 200
    assert [item["id"] for item in under.json()["items"]] == [str(underscore.id)]


@pytest.mark.asyncio
async def test_batch_delete_removes_selected_papers_and_reports_missing(
    committed_case, client, db_session
):
    """校验批量删除试卷支持重复 ID 去重并逐条报告不存在的 ID。"""
    del committed_case
    first, _ = await _make_paper(
        db_session, title=f"批量甲-{uuid.uuid4().hex[:8]}", succeeded=True
    )
    second, _ = await _make_paper(
        db_session, title=f"批量乙-{uuid.uuid4().hex[:8]}", succeeded=True
    )
    missing = uuid.uuid4()

    response = await client.post(
        "/api/v1/papers/batch-delete",
        json={
            "paper_ids": [str(first.id), str(second.id), str(missing), str(first.id)]
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["deleted_count"] == 2
    assert body["failed_count"] == 1
    assert await db_session.get(Paper, first.id) is None
    assert await db_session.get(Paper, second.id) is None
    failed = next(item for item in body["results"] if item["status"] == "failed")
    assert failed["paper_id"] == str(missing)
    assert failed["code"] == ErrorCode.RESOURCE_NOT_FOUND.value


def test_split_text_keeps_labeled_answer_and_solution():
    """校验带标签的答案与解析被正确提取，无标签时为 None。"""
    answer, solution = extract_answer_solution(
        "1. 求解 2x+3=7。\n【答案】x=2\n【解析】移项后得到 2x=4。"
    )
    assert answer == "x=2"
    assert solution == "移项后得到 2x=4。"

    unlabeled_answer, unlabeled_solution = extract_answer_solution(
        "只有题干，没有标签。"
    )
    assert unlabeled_answer is None
    assert unlabeled_solution is None
