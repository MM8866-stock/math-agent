"""模块职责：后端自动化测试（backend/tests/test_question_api.py）。"""

from datetime import datetime, timedelta, timezone
import uuid

import pytest
from sqlalchemy import event, select

from app.models import (
    CandidateStatus,
    ImportBatch,
    ImportJob,
    ImportJobStatus,
    ImportJobType,
    ModelBinding,
    ModelBindingStatus,
    Paper,
    PaperQuestion,
    Question,
    QuestionCandidate,
    QuestionEmbedding,
    QuestionQuality,
    QuestionType,
)
from tests.conftest import USER_ID, engine


async def _make_question_with_source(
    db_session,
    *,
    stem_text=None,
    question_type=QuestionType.choice,
    quality_status=QuestionQuality.active,
    exam_year=2026,
    region=None,
    school=None,
    exam_type="期末",
    question_no="二、1",
    created_at=None,
):
    marker = uuid.uuid4().hex[:8]
    batch = ImportBatch(
        created_by=USER_ID,
        source="zjw",
        input_payload={"marker": marker},
    )
    paper = Paper(
        paper_title=f"来源试卷-{marker}",
        source_provider="zjw",
        source_external_id=marker,
        subject="math",
        grade="grade_11",
        exam_year=exam_year,
        region=region or f"区域-{marker}",
        school=school,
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
    question = Question(
        question_type=question_type,
        stem_text=stem_text or f"唯一题干-{marker}",
        options_json=(
            [{"key": "A", "text": "1"}, {"key": "B", "text": "2"}]
            if question_type is QuestionType.choice
            else None
        ),
        answer_text=None,
        solution_text=None,
        formulas=None,
        figures=None,
        content_fingerprint=marker.ljust(64, "d"),
        subject="math",
        grade="grade_11",
        quality_status=quality_status,
        created_by_job_id=job.id,
    )
    db_session.add(question)
    await db_session.flush()
    relation = PaperQuestion(
        paper_id=paper.id,
        question_id=question.id,
        source_order=2,
        question_no=question_no,
        linked_by_job_id=job.id,
    )
    db_session.add(relation)
    if created_at is not None:
        question.created_at = created_at
    await db_session.flush()
    return question, paper, job


@pytest.mark.asyncio
async def test_list_questions_searches_stem_and_secondary_number(client, db_session):
    """确认题目列表支持按题干与副题号搜索。"""
    question, _, _ = await _make_question_with_source(
        db_session,
        stem_text="只用于题干检索的函数题",
    )

    by_stem = await client.get(
        "/api/v1/questions", params={"q": "题干检索"}
    )
    by_number = await client.get(
        "/api/v1/questions", params={"q": str(question.question_number)}
    )

    assert by_stem.status_code == 200
    assert [item["id"] for item in by_stem.json()["items"]] == [str(question.id)]
    assert [item["id"] for item in by_number.json()["items"]] == [
        str(question.id)
    ]


@pytest.mark.asyncio
async def test_list_questions_filters_through_paper_sources(client, db_session):
    """确认题目列表可通过试卷来源条件筛选并返回试卷数。"""
    region = f"来源筛选-{uuid.uuid4().hex[:8]}"
    question, _, _ = await _make_question_with_source(
        db_session,
        region=region,
        school="复旦大学附属中学",
        exam_year=2025,
        exam_type="期中",
    )

    response = await client.get(
        "/api/v1/questions",
        params={
            "subject": "math",
            "question_type": "choice",
            "grade": "grade_11",
            "exam_year": 2025,
            "region": region,
            "school": "复旦附中",
            "exam_type": "期中",
        },
    )

    assert response.status_code == 200
    assert [item["id"] for item in response.json()["items"]] == [str(question.id)]
    assert response.json()["items"][0]["paper_count"] == 1
    assert response.json()["items"][0]["sources"][0]["school"] == "复旦大学附属中学"


@pytest.mark.asyncio
async def test_question_detail_returns_low_weight_number_and_full_content(
    client, db_session
):
    """确认题目详情返回低权重题号与完整内容字段。"""
    question, _, _ = await _make_question_with_source(db_session)

    response = await client.get(f"/api/v1/questions/{question.id}")

    assert response.status_code == 200
    body = response.json()
    assert body["id"] == str(question.id)
    assert body["question_number"] == question.question_number
    assert body["options_json"] == question.options_json
    assert body["answer_text"] is None
    assert body["solution_text"] is None
    assert body["paper_count"] == 1


@pytest.mark.asyncio
async def test_patch_question_updates_fingerprint_and_nullable_content(
    clean_business_tables, client, db_session, monkeypatch
):
    """确认修改题目会更新指纹与可空内容，并触发向量刷新派发。"""
    question, _, _ = await _make_question_with_source(db_session)
    old_fingerprint = question.content_fingerprint
    db_session.add(
        QuestionEmbedding(
            question_id=question.id,
            embedding_model="BAAI/bge-m3",
            embedding_dimension=1024,
            output_dtype="float32",
            embedding_version="siliconflow:bge-m3:v1",
            content_hash=question.content_fingerprint,
            embedding=[1.0] + [0.0] * 1023,
        )
    )
    await db_session.flush()

    calls = []
    monkeypatch.setattr(
        "app.api.questions.dispatch_question_embedding_refresh.delay",
        lambda question_id: calls.append(question_id),
    )
    response = await client.patch(
        f"/api/v1/questions/{question.id}",
        json={
            "version": question.version,
            "stem_text": "修改后的正式题题干",
            "answer_text": None,
            "solution_text": None,
        },
    )

    assert response.status_code == 200
    assert response.json()["stem_text"] == "修改后的正式题题干"
    assert response.json()["content_fingerprint"] != old_fingerprint
    assert response.json()["answer_text"] is None
    assert response.json()["solution_text"] is None
    embedding = await db_session.scalar(
        select(QuestionEmbedding).where(
            QuestionEmbedding.question_id == question.id
        )
    )
    assert embedding is None
    assert calls == [str(question.id)]


@pytest.mark.asyncio
async def test_patch_content_edit_bumps_version_exactly_once(clean_business_tables, client, db_session):
    """内容编辑一次只递增一个版本，不因内部 flush 顺序多算一次。"""
    question, _, _ = await _make_question_with_source(db_session)
    old_fingerprint = question.content_fingerprint
    db_session.add(
        QuestionEmbedding(
            question_id=question.id,
            embedding_model="BAAI/bge-m3",
            embedding_dimension=1024,
            output_dtype="float32",
            embedding_version="siliconflow:bge-m3:v1",
            content_hash=question.content_fingerprint,
            embedding=[1.0] + [0.0] * 1023,
        )
    )
    await db_session.flush()
    version_before = question.version
    assert question.updated_by is None

    response = await client.patch(
        f"/api/v1/questions/{question.id}",
        json={"version": version_before, "stem_text": "版本号只应加一"},
    )

    assert response.status_code == 200
    assert response.json()["version"] == version_before + 1
    assert response.json()["stem_text"] == "版本号只应加一"
    assert response.json()["content_fingerprint"] != old_fingerprint


@pytest.mark.asyncio
async def test_patch_choice_question_requires_options(clean_business_tables, client, db_session):
    """确认选择题缺少选项时返回 400 VALIDATION_ERROR。"""
    question, _, _ = await _make_question_with_source(db_session)

    response = await client.patch(
        f"/api/v1/questions/{question.id}",
        json={"version": question.version, "options_json": None},
    )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"


@pytest.mark.asyncio
async def test_patch_question_rejects_stale_version(clean_business_tables, client, db_session):
    """确认版本过期时返回 409 VERSION_CONFLICT。"""
    question, _, _ = await _make_question_with_source(db_session)

    response = await client.patch(
        f"/api/v1/questions/{question.id}",
        json={"version": 999, "stem_text": "不会保存"},
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "VERSION_CONFLICT"


@pytest.mark.asyncio
async def test_question_embedding_refresh_endpoint_dispatches_single_question(
    client,
    db_session,
    monkeypatch,
):
    """确认单题向量刷新接口派发一次任务并返回排队状态。"""
    question, _, _ = await _make_question_with_source(db_session)
    calls = []
    monkeypatch.setattr(
        "app.api.questions.dispatch_question_embedding_refresh.delay",
        lambda question_id: calls.append(question_id),
    )

    response = await client.post(f"/api/v1/questions/{question.id}/embedding/refresh")

    assert response.status_code == 202
    assert response.json() == {
        "question_id": str(question.id),
        "queued": True,
        "dispatch_pending": False,
    }
    assert calls == [str(question.id)]


@pytest.mark.asyncio
async def test_question_embedding_refresh_endpoint_survives_broker_failure(
    client,
    db_session,
    monkeypatch,
):
    """确认 broker 失败时接口仍返回成功并标记待派发。"""
    question, _, _ = await _make_question_with_source(db_session)
    monkeypatch.setattr(
        "app.api.questions.dispatch_question_embedding_refresh.delay",
        lambda _question_id: (_ for _ in ()).throw(RuntimeError("broker unavailable")),
    )

    response = await client.post(f"/api/v1/questions/{question.id}/embedding/refresh")

    assert response.status_code == 202
    assert response.json() == {
        "question_id": str(question.id),
        "queued": False,
        "dispatch_pending": True,
    }


@pytest.mark.asyncio
async def test_question_papers_return_every_occurrence_and_original_number(
    client, db_session
):
    """确认题目试卷接口返回每次出现及各自原始题号与来源引用。"""
    question, first_paper, first_job = await _make_question_with_source(db_session)
    marker = uuid.uuid4().hex[:8]
    second_paper = Paper(
        paper_title=f"第二来源-{marker}",
        source_provider="zjw",
        source_external_id=marker,
        exam_year=2024,
        region="浦东",
        school="建平中学",
        exam_type="一模",
    )
    db_session.add(second_paper)
    await db_session.flush()
    db_session.add(
        PaperQuestion(
            paper_id=second_paper.id,
            question_id=question.id,
            source_order=5,
            question_no="18",
            linked_by_job_id=first_job.id,
        )
    )
    await db_session.flush()

    response = await client.get(f"/api/v1/questions/{question.id}/papers")

    assert response.status_code == 200
    items = {item["paper_id"]: item for item in response.json()["items"]}
    assert items[str(first_paper.id)]["question_no"] == "二、1"
    assert items[str(second_paper.id)]["question_no"] == "18"
    assert items[str(second_paper.id)]["school"] == "建平中学"
    assert items[str(second_paper.id)]["source_citation"] == "2024年浦东一模"


@pytest.mark.asyncio
async def test_duplicate_candidates_preserve_candidate_history(client, db_session):
    """确认重复候选保留候选历史与重复证据。"""
    question, _, job = await _make_question_with_source(db_session)
    candidate = QuestionCandidate(
        import_job_id=job.id,
        source_order=9,
        question_no="9",
        question_type=question.question_type,
        stem_text="重复导入时的原始候选",
        options_json=question.options_json,
        content_fingerprint="e" * 64,
        status=CandidateStatus.duplicate,
        duplicate_of_question_id=question.id,
        duplicate_evidence={"similarity": 0.999},
    )
    db_session.add(candidate)
    await db_session.flush()

    response = await client.get(
        f"/api/v1/questions/{question.id}/duplicate-candidates"
    )

    assert response.status_code == 200
    assert response.json()["items"][0]["id"] == str(candidate.id)
    assert response.json()["items"][0]["stem_text"] == "重复导入时的原始候选"
    assert response.json()["items"][0]["duplicate_evidence"] == {
        "similarity": 0.999
    }


@pytest.mark.asyncio
async def test_similar_questions_use_same_embedding_version(
    client,
    db_session,
    active_embedding_binding,
):
    """确认相似题检索使用同一嵌入版本并返回相似度与结构匹配标记。"""
    source, _, _ = await _make_question_with_source(db_session)
    target, _, _ = await _make_question_with_source(
        db_session,
        stem_text="同版本的相似题",
    )
    other_version, _, _ = await _make_question_with_source(
        db_session,
        stem_text="不同版本不参与比较",
    )
    binding = await db_session.get(ModelBinding, active_embedding_binding)
    version = binding.embedding_version
    retired_version = f"{version}:retired"
    db_session.add(
        ModelBinding(
            purpose="question_embedding",
            provider_id=binding.provider_id,
            provider_revision_id=binding.provider_revision_id,
            model_name=binding.model_name,
            parameters=binding.parameters,
            embedding_version=retired_version,
            config_version=binding.config_version + 1,
            status=ModelBindingStatus.retired,
            created_by=USER_ID,
            updated_by=USER_ID,
        )
    )
    db_session.add_all(
        [
            QuestionEmbedding(
                question_id=source.id,
                embedding_model="BAAI/bge-m3",
                embedding_dimension=1024,
                output_dtype="float32",
                embedding_version=version,
                content_hash=source.content_fingerprint,
                embedding=[1.0] + [0.0] * 1023,
                created_at=datetime.now(timezone.utc) - timedelta(days=1),
            ),
            QuestionEmbedding(
                question_id=source.id,
                embedding_model="BAAI/bge-m3",
                embedding_dimension=1024,
                output_dtype="float32",
                embedding_version=retired_version,
                content_hash=source.content_fingerprint,
                embedding=[0.0, 1.0] + [0.0] * 1022,
                created_at=datetime.now(timezone.utc),
            ),
            QuestionEmbedding(
                question_id=target.id,
                embedding_model="BAAI/bge-m3",
                embedding_dimension=1024,
                output_dtype="float32",
                embedding_version=version,
                content_hash=target.content_fingerprint,
                embedding=[0.99, 0.01] + [0.0] * 1022,
            ),
            QuestionEmbedding(
                question_id=other_version.id,
                embedding_model="BAAI/bge-m3",
                embedding_dimension=1024,
                output_dtype="float32",
                embedding_version=f"{version}:other",
                content_hash=other_version.content_fingerprint,
                embedding=[1.0] + [0.0] * 1023,
            ),
        ]
    )
    await db_session.flush()

    response = await client.get(
        f"/api/v1/questions/{source.id}/similar", params={"limit": 5}
    )

    assert response.status_code == 200
    assert [item["id"] for item in response.json()["items"]] == [str(target.id)]
    assert response.json()["items"][0]["similarity"] > 0.99
    assert response.json()["items"][0]["structural_match"] is True


@pytest.mark.asyncio
async def test_similar_questions_reject_quarantined_namespace(
    client,
    db_session,
    active_embedding_binding,
):
    """确认相似题检索遇到隔离命名空间时返回不可重试的隔离错误。"""
    source, _, _ = await _make_question_with_source(db_session)
    binding = await db_session.get(ModelBinding, active_embedding_binding)
    binding.embedding_namespace_state = "quarantined"
    await db_session.flush()

    response = await client.get(f"/api/v1/questions/{source.id}/similar")

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "EMBEDDING_NAMESPACE_QUARANTINED"
    assert response.json()["error"]["details"] == {
        "retryable": False,
        "reprocess_required": True,
    }


@pytest.mark.asyncio
async def test_question_audit_events_include_editor_identity(client, db_session):
    """确认题目审计事件包含编辑者身份与字段变更。"""
    question, _, _ = await _make_question_with_source(db_session)
    update = await client.patch(
        f"/api/v1/questions/{question.id}",
        json={"version": question.version, "stem_text": "写入审计的题干"},
    )

    response = await client.get(f"/api/v1/questions/{question.id}/audit-events")

    assert update.status_code == 200
    assert response.status_code == 200
    event = response.json()["items"][0]
    assert event["action"] == "question.updated"
    assert event["actor_user_id"] == str(USER_ID)
    assert event["actor_role"] == "admin"
    assert event["changes"]["stem_text"]["new"] == "写入审计的题干"


async def _make_ordered_questions(db_session):
    """建三道题干顺序与创建时间顺序相反、且同属唯一区域的题目。

    题干顺序与时间顺序必须交错（而不是简单相反），四种排序组合才会给出四个
    互不相同的全局顺序；否则「只排当前页」的回归会因为首页内容恰好相同而漏检。
    唯一区域让列表只落在这三道题上，断言不受同库其他数据影响。
    """
    marker = uuid.uuid4().hex[:8]
    region = f"题目排序区-{marker}"
    base = datetime(2026, 3, 1, 12, 0, tzinfo=timezone(timedelta(hours=8)))
    # 题干升序：AAA < MMM < ZZZ；创建时间倒序：MMM > ZZZ > AAA。
    layout = (("AAA", 0), ("MMM", 2), ("ZZZ", 1))
    questions = {}
    for prefix, hours in layout:
        question, _, _ = await _make_question_with_source(
            db_session,
            stem_text=f"{prefix}-题干-{marker}",
            region=region,
            created_at=base + timedelta(hours=hours),
        )
        questions[prefix] = question
    return region, questions


async def _collect_question_ids(client, params, page_size):
    """逐页拉取全部结果，返回 (id 顺序, total)。"""
    ids: list[str] = []
    page = 1
    while True:
        response = await client.get(
            "/api/v1/questions",
            params={**params, "page": page, "page_size": page_size},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        ids.extend(item["id"] for item in body["items"])
        if page * page_size >= body["total"]:
            return ids, body["total"]
        page += 1


@pytest.mark.asyncio
async def test_question_list_supports_all_four_sort_combinations(client, db_session):
    """确认题目列表四种排序组合都按全局顺序生效，而非只排当前页。"""
    region, questions = await _make_ordered_questions(db_session)

    for sort_by, sort_order, expected in (
        ("name", "asc", ("AAA", "MMM", "ZZZ")),
        ("name", "desc", ("ZZZ", "MMM", "AAA")),
        ("created_at", "asc", ("AAA", "ZZZ", "MMM")),
        ("created_at", "desc", ("MMM", "ZZZ", "AAA")),
    ):
        # page_size=2 让顺序必须跨页成立：只排当前页会在这里露出来。
        ids, total = await _collect_question_ids(
            client,
            {"region": region, "sort_by": sort_by, "sort_order": sort_order},
            page_size=2,
        )
        assert total == 3
        assert ids == [str(questions[prefix].id) for prefix in expected], (
            sort_by,
            sort_order,
        )


@pytest.mark.asyncio
async def test_question_list_defaults_to_created_at_desc(client, db_session):
    """确认题目列表不传排序参数时按创建时间倒序。"""
    region, questions = await _make_ordered_questions(db_session)

    response = await client.get(
        "/api/v1/questions", params={"region": region, "page_size": 100}
    )

    assert response.status_code == 200
    assert [item["id"] for item in response.json()["items"]] == [
        str(questions["MMM"].id),
        str(questions["ZZZ"].id),
        str(questions["AAA"].id),
    ]


@pytest.mark.asyncio
async def test_question_list_name_sort_uses_raw_stem_not_displayed_text(
    client, db_session
):
    """确认 name 排序取原始 stem_text，不受展示层题号规范化影响。"""
    marker = uuid.uuid4().hex[:8]
    region = f"原题干排序区-{marker}"
    base = datetime(2026, 6, 1, 8, 0, tzinfo=timezone(timedelta(hours=8)))
    # 原始题干 "18. ZZZ-…" 规范化后展示为 "ZZZ-…"；对照题未规范化，展示为 "AAA-…"。
    # 原始值升序把带 "18." 的排在前面，展示值升序则相反——两种实现结果不同。
    prefixed, _, _ = await _make_question_with_source(
        db_session,
        stem_text=f"18. ZZZ-{marker}",
        region=region,
        question_no="18",
        created_at=base,
    )
    plain, _, _ = await _make_question_with_source(
        db_session,
        stem_text=f"AAA-{marker}",
        region=region,
        created_at=base + timedelta(hours=1),
    )

    response = await client.get(
        "/api/v1/questions",
        params={
            "region": region,
            "sort_by": "name",
            "sort_order": "asc",
            "page_size": 100,
        },
    )

    assert response.status_code == 200
    items = response.json()["items"]
    assert [item["id"] for item in items] == [str(prefixed.id), str(plain.id)]
    # 展示层确实做了规范化：原值带 "18." 前缀，展示值没有。
    assert items[0]["stem_text"] == f"ZZZ-{marker}"


@pytest.mark.asyncio
async def test_question_list_breaks_ties_by_id_in_the_same_direction(client, db_session):
    """确认同题干同创建时间的题目按 id 同方向兜底，分页不重不漏。"""
    marker = uuid.uuid4().hex[:8]
    region = f"题目同序区-{marker}"
    stamp = datetime(2026, 4, 1, 9, 30, tzinfo=timezone(timedelta(hours=8)))
    question_ids = []
    for _ in range(4):
        question, _, _ = await _make_question_with_source(
            db_session,
            stem_text=f"完全相同的题干-{marker}",
            region=region,
            created_at=stamp,
        )
        question_ids.append(str(question.id))

    ascending, total = await _collect_question_ids(
        client,
        {"region": region, "sort_by": "name", "sort_order": "asc"},
        page_size=3,
    )
    descending, _ = await _collect_question_ids(
        client,
        {"region": region, "sort_by": "name", "sort_order": "desc"},
        page_size=3,
    )

    assert total == 4
    assert ascending == sorted(question_ids)
    assert descending == sorted(question_ids, reverse=True)


@pytest.mark.asyncio
async def test_question_list_sort_keeps_filters_and_normalized_number(
    client, db_session
):
    """确认排序不改变来源 EXISTS 过滤结果，也不改变题号与试卷数投影。"""
    marker = uuid.uuid4().hex[:8]
    region = f"题目组合区-{marker}"
    base = datetime(2026, 5, 1, 8, 0, tzinfo=timezone(timedelta(hours=8)))
    matched = []
    for offset, prefix in enumerate(("AAA", "BBB")):
        question, _, _ = await _make_question_with_source(
            db_session,
            stem_text=f"18. {prefix}-组合-{marker}",
            region=region,
            exam_type="期末",
            question_no="18",
            created_at=base + timedelta(hours=offset),
        )
        matched.append(question)
    # 同区域但 exam_type 不同：必须被 EXISTS 过滤掉，与排序无关。
    await _make_question_with_source(
        db_session,
        stem_text=f"CCC-组合-{marker}",
        region=region,
        exam_type="期中",
        created_at=base + timedelta(hours=5),
    )

    forward = await client.get(
        "/api/v1/questions",
        params={
            "region": region,
            "exam_type": "期末",
            "quality_status": "active",
            "sort_by": "name",
            "sort_order": "asc",
            "page_size": 100,
        },
    )
    backward = await client.get(
        "/api/v1/questions",
        params={
            "region": region,
            "exam_type": "期末",
            "quality_status": "active",
            "sort_by": "name",
            "sort_order": "desc",
            "page_size": 100,
        },
    )

    assert forward.status_code == 200
    assert backward.status_code == 200
    assert forward.json()["total"] == 2
    assert [item["id"] for item in forward.json()["items"]] == [
        str(matched[0].id),
        str(matched[1].id),
    ]
    assert [item["id"] for item in backward.json()["items"]] == [
        str(matched[1].id),
        str(matched[0].id),
    ]
    for item in forward.json()["items"]:
        # 唯一的独立原卷题号一致，因此被规范化进题干；paper_count 仍是关联出现数。
        assert "18" not in item["stem_text"]
        assert item["paper_count"] == 1


@pytest.mark.asyncio
async def test_question_list_rejects_invalid_sort_parameters(client, db_session):
    """确认非法排序字段与方向都被接口以 422 拒绝。"""
    bad_field = await client.get(
        "/api/v1/questions", params={"sort_by": "stem_text"}
    )
    bad_order = await client.get(
        "/api/v1/questions", params={"sort_order": "ASC"}
    )

    assert bad_field.status_code == 422
    assert bad_order.status_code == 422


@pytest.mark.asyncio
async def test_question_list_sources_dedupe_same_paper_and_count_occurrences(
    client, db_session
):
    """确认 sources 按试卷去重，而 paper_count 仍按原关联出现次数计数。"""
    marker = uuid.uuid4().hex[:8]
    question, first_paper, job = await _make_question_with_source(
        db_session, stem_text=f"多来源-{marker}"
    )
    second_paper = Paper(
        paper_title=f"第二来源-{marker}",
        source_provider="local_upload",
        source_external_id=marker,
        exam_year=2024,
        region="浦东",
        exam_type="一模",
    )
    db_session.add(second_paper)
    await db_session.flush()
    db_session.add_all(
        [
            PaperQuestion(
                paper_id=second_paper.id,
                question_id=question.id,
                source_order=5,
                question_no="18",
                linked_by_job_id=job.id,
            ),
            # 同一张试卷内再次出现：sources 必须折叠成一条，paper_count 仍计 3。
            PaperQuestion(
                paper_id=first_paper.id,
                question_id=question.id,
                source_order=7,
                question_no="18",
                linked_by_job_id=job.id,
            ),
        ]
    )
    await db_session.flush()

    response = await client.get(
        "/api/v1/questions", params={"q": f"多来源-{marker}"}
    )

    assert response.status_code == 200
    item = response.json()["items"][0]
    assert item["paper_count"] == 3
    assert sorted(
        (source["paper_id"], source["paper_title"], source["source_provider"])
        for source in item["sources"]
    ) == sorted(
        [
            (str(first_paper.id), first_paper.paper_title, "zjw"),
            (str(second_paper.id), second_paper.paper_title, "local_upload"),
        ]
    )


@pytest.mark.asyncio
async def test_question_list_sources_empty_for_unlinked_and_empty_page(
    client, db_session
):
    """确认无关联题目 sources 为 []，且空页返回 200 空列表。"""
    marker = uuid.uuid4().hex[:8]
    orphan = Question(
        question_type=QuestionType.subjective,
        stem_text=f"无来源题干-{marker}",
        content_fingerprint=marker.ljust(64, "a"),
        quality_status=QuestionQuality.active,
    )
    db_session.add(orphan)
    await db_session.flush()

    listed = await client.get("/api/v1/questions", params={"q": f"无来源题干-{marker}"})
    empty_page = await client.get(
        "/api/v1/questions", params={"q": f"无来源题干-{marker}", "page": 5}
    )

    assert listed.status_code == 200
    item = listed.json()["items"][0]
    assert item["id"] == str(orphan.id)
    assert item["sources"] == []
    assert item["paper_count"] == 0
    assert empty_page.status_code == 200
    assert empty_page.json()["items"] == []


@pytest.mark.asyncio
async def test_question_list_fetches_sources_in_one_query_per_page(client, db_session):
    """确认当前页来源一次批量查询，不随页内题目数量线性增长。"""
    marker = uuid.uuid4().hex[:8]
    region = f"批量来源区-{marker}"
    for index in range(4):
        await _make_question_with_source(
            db_session,
            stem_text=f"批量-{index}-{marker}",
            region=region,
        )

    async def count_source_queries(page_size):
        statements: list[str] = []

        def observe(_conn, _cursor, statement, _params, _context, _many):
            normalized = " ".join(statement.split())
            # 来源批量查询是唯一选取 papers.paper_title 的语句；过滤用的 EXISTS
            # 只引用 paper_questions 与 papers 的筛选列，不会落进这个匹配。
            if "papers.paper_title" in normalized:
                statements.append(normalized)

        event.listen(engine.sync_engine, "before_cursor_execute", observe)
        try:
            response = await client.get(
                "/api/v1/questions",
                params={"region": region, "page_size": page_size},
            )
        finally:
            event.remove(engine.sync_engine, "before_cursor_execute", observe)
        assert response.status_code == 200, response.text
        assert len(response.json()["items"]) == page_size
        assert all(item["sources"] for item in response.json()["items"])
        return len(statements)

    assert await count_source_queries(1) == 1
    assert await count_source_queries(4) == 1


@pytest.mark.asyncio
async def test_question_list_and_detail_agree_on_projection(client, db_session):
    """确认列表与详情对同一题目的题号规范化与试卷数投影一致。"""
    question, _, _ = await _make_question_with_source(
        db_session, stem_text="18. 投影一致题干", question_no="18"
    )

    listed = await client.get("/api/v1/questions", params={"q": "投影一致题干"})
    detail = await client.get(f"/api/v1/questions/{question.id}")

    assert listed.status_code == 200
    assert detail.status_code == 200
    item = listed.json()["items"][0]
    body = detail.json()
    assert item["id"] == body["id"] == str(question.id)
    # 唯一一致的独立原卷题号会被用于规范化题干，列表与详情同源。
    assert item["stem_text"] == body["stem_text"] == "投影一致题干"
    assert item["paper_count"] == body["paper_count"] == 1
    assert item["question_number"] == body["question_number"]
