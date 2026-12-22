"""题目库细筛选回归测试：来源标题、正文有无、知识点/难度状态与组合筛选。"""

from datetime import datetime, timedelta, timezone
import uuid

import pytest
from sqlalchemy import func, select

from app.models import ModelBinding, Paper, PaperQuestion
from tests.test_question_api import _make_question_with_source


async def _make_question(
    db_session,
    *,
    region,
    marker,
    title=None,
    exam_year=2025,
    exam_type="一模",
    stem_text=None,
    answer_text=None,
    solution_text=None,
    knowledge_review_status=None,
    knowledge_applicability=None,
    difficulty_review_status=None,
    difficulty_applicability=None,
    created_at=None,
):
    """在独立来源下建题，并按用例需要覆盖正文与知识点/难度状态。"""
    question, paper, job = await _make_question_with_source(
        db_session,
        stem_text=stem_text or f"筛选题干-{marker}",
        exam_year=exam_year,
        region=region,
        exam_type=exam_type,
        created_at=created_at,
    )
    if title is not None:
        paper.paper_title = title
    question.answer_text = answer_text
    question.solution_text = solution_text
    question.knowledge_review_status = knowledge_review_status
    question.knowledge_applicability = knowledge_applicability
    question.difficulty_review_status = difficulty_review_status
    question.difficulty_applicability = difficulty_applicability
    await db_session.flush()
    return question, paper, job


async def _add_reference(
    db_session,
    question,
    job,
    *,
    marker,
    title,
    exam_year,
    region,
    exam_type,
    question_no="18",
):
    """为已有题目追加一张来源试卷及引用关系。"""
    paper = Paper(
        paper_title=title,
        source_provider="zjw",
        source_external_id=f"{marker}-{uuid.uuid4().hex[:6]}",
        subject="math",
        grade="grade_11",
        exam_year=exam_year,
        region=region,
        exam_type=exam_type,
    )
    db_session.add(paper)
    await db_session.flush()
    db_session.add(
        PaperQuestion(
            paper_id=paper.id,
            question_id=question.id,
            source_order=5,
            question_no=question_no,
            linked_by_job_id=job.id,
        )
    )
    await db_session.flush()
    return paper


def _ids(response):
    assert response.status_code == 200, response.text
    return {item["id"] for item in response.json()["items"]}


@pytest.mark.asyncio
async def test_english_matches_options_and_requires_one_source_for_grade_and_region(client, db_session):
    question, original, job = await _make_question_with_source(db_session, region="上海浦东新区")
    other = await _add_reference(
        db_session, question, job, marker="other-grade", title="高二英语",
        exam_year=2026, region="上海徐汇区", exam_type="期末",
    )
    question.subject = original.subject = other.subject = "english"
    question.grade = original.grade = "高一"
    other.grade = "高二"
    question.options_json = {"options": [{"label": "A", "text": "Independent evidence"}]}
    math, _, _ = await _make_question_with_source(db_session, region="上海徐汇区")
    math.options_json = question.options_json
    await db_session.flush()

    async def search(grade, region):
        return _ids(await client.get("/api/v1/questions", params={
            "q": "independent evidence", "subject": "english", "grade": grade, "region": region,
        }))

    assert await search("高二", "上海徐汇区") == {str(question.id)}
    assert await search("高一", "上海浦东新区") == {str(question.id)}
    assert await search("高一", "上海徐汇区") == set()


@pytest.mark.asyncio
async def test_english_written_kind_is_stored_and_filterable(client, db_session):
    question, paper, _ = await _make_question_with_source(db_session, region="上海")
    question.subject = paper.subject = "english"
    question.english_question_kind = "translation"
    await db_session.flush()

    async def search(kind, **params):
        return await client.get("/api/v1/questions", params={"english_question_kind": kind, **params})

    response = await search("translation")
    assert _ids(response) == {str(question.id)}
    assert response.json()["items"][0]["english_question_kind"] == "translation"
    assert _ids(await search("grammar_fill", subject="english")) == set()
    assert (await search("translation", subject="math")).status_code in (400, 422)
    assert (await search("speaking")).status_code in (400, 422)


@pytest.mark.asyncio
@pytest.mark.parametrize("entity", ["papers", "questions"])
async def test_english_linked_source_cannot_change_subject_unilaterally(client, db_session, entity):
    question, paper, _ = await _make_question_with_source(db_session)
    question.subject = paper.subject = "english"
    await db_session.commit()
    target = paper if entity == "papers" else question
    response = await client.patch(
        f"/api/v1/{entity}/{target.id}",
        json={"version": target.version, "subject": "math"},
    )
    assert response.status_code in (400, 409), response.text
    await db_session.refresh(target)
    assert target.subject == "english"


@pytest.mark.asyncio
async def test_source_title_matches_paper_title_literal_substring_case_insensitively(
    client, db_session
):
    """来源标题按 paper_title 做去空白、忽略大小写的字面片段匹配。"""
    marker = uuid.uuid4().hex[:8]
    region = f"来源标题区-{marker}"
    hit, hit_paper, _ = await _make_question(
        db_session,
        region=region,
        marker=marker,
        title=f"MidTerm  Algebra 2025-{marker}",
    )
    other, other_paper, _ = await _make_question(
        db_session,
        region=region,
        marker=marker,
        title=f"Final  Exam 2025-{marker}",
    )
    # Paper.source_title 与 Paper.paper_title 是不同字段：只改 source_title 不应命中。
    hit_paper.source_title = "原始来源标题"
    other_paper.source_title = "MidTerm  Algebra"
    await db_session.flush()

    trimmed = await client.get(
        "/api/v1/questions",
        params={"region": region, "source_title": "  midterm  algebra  "},
    )
    substring = await client.get(
        "/api/v1/questions",
        params={"region": region, "source_title": f"2025-{marker}"},
    )

    assert _ids(trimmed) == {str(hit.id)}
    assert _ids(substring) == {str(hit.id), str(other.id)}


@pytest.mark.asyncio
async def test_source_title_treats_like_wildcards_and_backslash_literally(
    client, db_session
):
    """%/_/\\ 必须按字面匹配，不能当作 LIKE 通配或转义前缀。"""
    marker = uuid.uuid4().hex[:8]
    region = f"来源转义区-{marker}"
    percent_hit, _, _ = await _make_question(
        db_session, region=region, marker=marker, title=f"命中 50% 折扣-{marker}"
    )
    await _make_question(
        db_session, region=region, marker=marker, title=f"干扰 50X 折扣-{marker}"
    )
    underscore_hit, _, _ = await _make_question(
        db_session, region=region, marker=marker, title=f"a_b 标记-{marker}"
    )
    await _make_question(
        db_session, region=region, marker=marker, title=f"axb 标记-{marker}"
    )
    backslash_hit, _, _ = await _make_question(
        db_session, region=region, marker=marker, title=f"C:\\Temp 标记-{marker}"
    )
    await _make_question(
        db_session, region=region, marker=marker, title=f"C:Temp 标记-{marker}"
    )

    for value, expected in (
        (f"50% 折扣-{marker}", percent_hit),
        (f"a_b 标记-{marker}", underscore_hit),
        (f"C:\\Temp 标记-{marker}", backslash_hit),
    ):
        response = await client.get(
            "/api/v1/questions",
            params={"region": region, "source_title": value},
        )
        assert _ids(response) == {str(expected.id)}, value


@pytest.mark.asyncio
async def test_source_title_blank_is_noop_and_over_120_chars_is_rejected(
    client, db_session
):
    """空白来源标题不参与筛选；超过 120 字符由接口返回 422。"""
    marker = uuid.uuid4().hex[:8]
    region = f"来源空白区-{marker}"
    first, _, _ = await _make_question(
        db_session, region=region, marker=marker, title=f"来源一-{marker}"
    )
    second, _, _ = await _make_question(
        db_session, region=region, marker=marker, title=f"来源二-{marker}"
    )
    expected = {str(first.id), str(second.id)}

    baseline = await client.get("/api/v1/questions", params={"region": region})
    blank = await client.get(
        "/api/v1/questions", params={"region": region, "source_title": " \u3000\u00a0 "}
    )
    empty = await client.get(
        "/api/v1/questions", params={"region": region, "source_title": ""}
    )
    longest_allowed = await client.get(
        "/api/v1/questions", params={"region": region, "source_title": "x" * 120}
    )
    too_long = await client.get(
        "/api/v1/questions", params={"region": region, "source_title": "x" * 121}
    )

    assert _ids(baseline) == expected
    assert _ids(blank) == expected
    assert _ids(empty) == expected
    assert longest_allowed.status_code == 200
    assert longest_allowed.json()["total"] == 0
    assert too_long.status_code == 422


@pytest.mark.asyncio
async def test_invalid_fine_filter_values_are_rejected_with_422(client):
    """非法正文/元数据状态（含 skipped）必须返回 422，不能被当成有效筛选。"""
    for params in (
        {"answer_text_status": "yes"},
        {"answer_text_status": "PRESENT"},
        {"solution_text_status": "empty"},
        {"knowledge_state": "skipped"},
        {"knowledge_state": "unknown"},
        {"difficulty_state": "skipped"},
        {"difficulty_state": "unknown"},
    ):
        response = await client.get("/api/v1/questions", params=params)
        assert response.status_code == 422, (params, response.text)


@pytest.mark.asyncio
async def test_fine_filters_require_authentication(unauthenticated_client):
    response = await unauthenticated_client.get(
        "/api/v1/questions",
        params={
            "source_title": "合成来源",
            "answer_text_status": "present",
            "solution_text_status": "missing",
            "knowledge_state": "confirmed_current",
            "difficulty_state": "pending_review",
        },
    )

    assert response.status_code == 401


@pytest.mark.asyncio
async def test_text_presence_uses_non_whitespace_characters_and_list_booleans(
    client, db_session
):
    """正文有无只取决于是否存在非空白字符，并在列表返回对应布尔值。"""
    marker = uuid.uuid4().hex[:8]
    region = f"正文状态区-{marker}"
    specs = {
        "both": ("答案正文", "解析正文", True, True),
        "answer_only": ("答案", None, True, False),
        "solution_only": (None, "解析", False, True),
        # 空白字符包含普通空白、NBSP、EM SPACE 与 U+3000 全角空格。
        "whitespace": (" \u3000\t\n", "\u00a0\u2003", False, False),
        "empty": ("", "", False, False),
        "mixed": ("  \u3000实际答案  ", "\u3000实际解析", True, True),
    }
    ids = {}
    for name, (answer_text, solution_text, _has_answer, _has_solution) in specs.items():
        question, _, _ = await _make_question(
            db_session,
            region=region,
            marker=marker,
            stem_text=f"正文-{name}-{marker}",
            answer_text=answer_text,
            solution_text=solution_text,
        )
        ids[name] = str(question.id)

    listed = await client.get(
        "/api/v1/questions", params={"region": region, "page_size": 100}
    )
    assert listed.status_code == 200, listed.text
    items = {item["id"]: item for item in listed.json()["items"]}
    assert set(items) == set(ids.values())
    for name, (_, _, has_answer, has_solution) in specs.items():
        item = items[ids[name]]
        assert item["has_answer_text"] is has_answer, name
        assert item["has_solution_text"] is has_solution, name

    cases = (
        ({"answer_text_status": "present"}, {"both", "answer_only", "mixed"}),
        (
            {"answer_text_status": "missing"},
            {"solution_only", "whitespace", "empty"},
        ),
        ({"solution_text_status": "present"}, {"both", "solution_only", "mixed"}),
        (
            {"solution_text_status": "missing"},
            {"answer_only", "whitespace", "empty"},
        ),
        (
            {
                "answer_text_status": "present",
                "solution_text_status": "present",
            },
            {"both", "mixed"},
        ),
        (
            {
                "answer_text_status": "missing",
                "solution_text_status": "missing",
            },
            {"whitespace", "empty"},
        ),
        (
            {
                "answer_text_status": "present",
                "solution_text_status": "missing",
            },
            {"answer_only"},
        ),
        (
            {
                "answer_text_status": "missing",
                "solution_text_status": "present",
            },
            {"solution_only"},
        ),
    )
    for params, expected in cases:
        response = await client.get(
            "/api/v1/questions", params={"region": region, **params}
        )
        assert _ids(response) == {ids[name] for name in expected}, params


@pytest.mark.asyncio
async def test_metadata_state_filters_follow_contract_and_stay_independent(
    client, db_session
):
    """知识点/难度状态各自按 confirmed/pending/stale/unrecorded 判定，skipped 不推断。"""
    marker = uuid.uuid4().hex[:8]
    region = f"元数据状态区-{marker}"
    specs = {
        "confirmed": {
            "knowledge_review_status": "confirmed",
            "knowledge_applicability": "current",
            "difficulty_review_status": "confirmed",
            "difficulty_applicability": "current",
        },
        "pending": {
            "knowledge_review_status": "suggested",
            "knowledge_applicability": "current",
            "difficulty_review_status": "needs_review",
            "difficulty_applicability": "current",
        },
        "mixed_states": {
            "knowledge_review_status": "needs_review",
            "knowledge_applicability": "current",
            "difficulty_applicability": "stale",
        },
        "difficulty_pending": {
            "knowledge_review_status": "confirmed",
            "difficulty_review_status": "suggested",
            "difficulty_applicability": "current",
        },
        "stale": {
            "knowledge_review_status": "needs_review",
            "knowledge_applicability": "stale",
            "difficulty_review_status": "confirmed",
            "difficulty_applicability": "stale",
        },
        "unrecorded": {},
        # skipped 是审核结果，不是四种筛选状态之一；不因当前有效就归入 confirmed。
        "skipped": {
            "knowledge_review_status": "skipped",
            "knowledge_applicability": "current",
            "difficulty_review_status": "skipped",
            "difficulty_applicability": "current",
        },
        # 只有一半字段时既不是 unrecorded，也不满足 pending 的 current 条件。
        "partial": {
            "knowledge_applicability": "current",
            "difficulty_review_status": "suggested",
        },
    }
    ids = {}
    for name, fields in specs.items():
        question, _, _ = await _make_question(
            db_session,
            region=region,
            marker=marker,
            stem_text=f"元数据-{name}-{marker}",
            **fields,
        )
        ids[name] = str(question.id)

    cases = (
        ("knowledge_state", "confirmed_current", {"confirmed"}),
        ("knowledge_state", "pending_review", {"pending", "mixed_states"}),
        ("knowledge_state", "stale", {"stale"}),
        ("knowledge_state", "unrecorded", {"unrecorded"}),
        ("difficulty_state", "confirmed_current", {"confirmed"}),
        ("difficulty_state", "pending_review", {"pending", "difficulty_pending"}),
        ("difficulty_state", "stale", {"stale", "mixed_states"}),
        ("difficulty_state", "unrecorded", {"unrecorded"}),
        (
            "combined",
            {"knowledge_state": "confirmed_current", "difficulty_state": "confirmed_current"},
            {"confirmed"},
        ),
        (
            "combined",
            {"knowledge_state": "pending_review", "difficulty_state": "pending_review"},
            {"pending"},
        ),
        (
            "combined",
            {"knowledge_state": "stale", "difficulty_state": "stale"},
            {"stale"},
        ),
        (
            "combined",
            {"knowledge_state": "unrecorded", "difficulty_state": "unrecorded"},
            {"unrecorded"},
        ),
        (
            "combined",
            {"knowledge_state": "pending_review", "difficulty_state": "stale"},
            {"mixed_states"},
        ),
        (
            "combined",
            {"knowledge_state": "unrecorded", "difficulty_state": "confirmed_current"},
            set(),
        ),
        (
            "combined",
            {"knowledge_state": "confirmed_current", "difficulty_state": "stale"},
            set(),
        ),
    )
    for kind, value, expected in cases:
        params = value if kind == "combined" else {kind: value}
        response = await client.get(
            "/api/v1/questions",
            params={"region": region, "page_size": 100, **params},
        )
        assert _ids(response) == {ids[name] for name in expected}, (kind, value)


@pytest.mark.asyncio
async def test_source_filters_require_one_matching_paper_and_count_question_once(
    client, db_session
):
    """来源条件必须在同一张试卷上同时成立，且重复引用只计一道题。"""
    marker = uuid.uuid4().hex[:8]
    title = f"跨卷冲突-{marker}"
    region_one = f"来源组合一-{marker}"
    region_two = f"来源组合二-{marker}"

    only_title_on_first, _, first_job = await _make_question(
        db_session,
        region=region_one,
        marker=marker,
        title=title,
        exam_year=2025,
        exam_type="一模",
    )
    # 同一道题另有 2024/二模/区域二的来源，但标题不匹配；组合筛选不得跨卷拼条件。
    await _add_reference(
        db_session,
        only_title_on_first,
        first_job,
        marker=marker,
        title=f"无关标题-{marker}",
        exam_year=2024,
        region=region_two,
        exam_type="二模",
    )

    matched, matched_paper, matched_job = await _make_question(
        db_session,
        region=region_two,
        marker=marker,
        title=title,
        exam_year=2024,
        exam_type="二模",
    )
    # 同一张匹配试卷内再次引用：结果仍只有一道题，paper_count 按出现次数计。
    db_session.add(
        PaperQuestion(
            paper_id=matched_paper.id,
            question_id=matched.id,
            source_order=7,
            question_no="19",
            linked_by_job_id=matched_job.id,
        )
    )
    another_matching_paper = await _add_reference(
        db_session,
        matched,
        matched_job,
        marker=marker,
        title=f"{title}（第二份）",
        exam_year=2024,
        region=region_two,
        exam_type="二模",
    )
    nonmatching_paper = await _add_reference(
        db_session,
        matched,
        matched_job,
        marker=marker,
        title=f"另一份来源-{marker}",
        exam_year=2023,
        region=region_one,
        exam_type="期末",
    )

    all_facets = await client.get(
        "/api/v1/questions",
        params={
            "source_title": title,
            "exam_year": 2024,
            "region": region_two,
            "exam_type": "二模",
            "page_size": 100,
        },
    )
    assert all_facets.status_code == 200, all_facets.text
    body = all_facets.json()
    assert body["total"] == 1
    assert [item["id"] for item in body["items"]] == [str(matched.id)]
    assert body["items"][0]["paper_count"] == 4
    # 来源按年份降序，同年才按 ID 排序。旧年份不能因随机 UUID 较小而排到前面。
    assert [source["paper_id"] for source in body["items"][0]["sources"]] == [
        *sorted((str(matched_paper.id), str(another_matching_paper.id))),
        str(nonmatching_paper.id),
    ]

    for params, expected in (
        ({"source_title": title}, {only_title_on_first, matched}),
        ({"source_title": title, "region": region_two}, {matched}),
        ({"source_title": title, "exam_year": 2024}, {matched}),
        ({"source_title": title, "exam_type": "二模"}, {matched}),
        (
            {
                "source_title": title,
                "region": region_one,
                "exam_year": 2025,
                "exam_type": "一模",
            },
            {only_title_on_first},
        ),
        ({"source_title": title, "region": region_one, "exam_year": 2024}, set()),
        ({"source_title": title, "region": region_two, "exam_year": 2025}, set()),
    ):
        response = await client.get(
            "/api/v1/questions", params={**params, "page_size": 100}
        )
        assert _ids(response) == {str(item.id) for item in expected}, params
        if params == {"source_title": title}:
            assert response.json()["total"] == 2


@pytest.mark.asyncio
async def test_combined_fine_filters_apply_before_count_and_pagination(
    client, db_session
):
    """来源、正文和复核状态共同筛选后，再计数并按入库时间分页。"""
    marker = uuid.uuid4().hex[:8]
    region = f"来源分页区-{marker}"
    title = f"分页来源-{marker}"
    base = datetime(2026, 7, 1, 8, 0, tzinfo=timezone(timedelta(hours=8)))
    requirements = {
        "title": title,
        "answer_text": "答案正文",
        "solution_text": "\u3000",
        "difficulty_review_status": "needs_review",
        "difficulty_applicability": "current",
    }
    created = []
    for index in range(5):
        question, _, _ = await _make_question(
            db_session,
            region=region,
            marker=marker,
            created_at=base + timedelta(hours=index),
            **requirements,
        )
        created.append(question)

    for difference in (
        {"title": f"其他来源-{marker}"},
        {"answer_text": None},
        {"solution_text": "解析正文"},
        {"difficulty_review_status": "confirmed"},
    ):
        await _make_question(
            db_session,
            region=region,
            marker=marker,
            created_at=base + timedelta(days=1),
            **(requirements | difference),
        )

    pages = []
    for page in (1, 2, 3):
        response = await client.get(
            "/api/v1/questions",
            params={
                "region": region,
                "source_title": title,
                "answer_text_status": "present",
                "solution_text_status": "missing",
                "difficulty_state": "pending_review",
                "page": page,
                "page_size": 2,
            },
        )
        assert response.status_code == 200, response.text
        pages.append(response.json())

    assert [page["total"] for page in pages] == [5, 5, 5]
    assert [len(page["items"]) for page in pages] == [2, 2, 1]
    ids = [item["id"] for page in pages for item in page["items"]]
    assert ids == [str(question.id) for question in reversed(created)]


@pytest.mark.asyncio
async def test_keyword_search_without_model_binding_combines_with_fine_filters(
    clean_business_tables, client, db_session, monkeypatch
):
    """无检索模型时关键词检索仍可用，并能与来源标题/正文/元数据条件组合。"""
    async def unexpected_semantic_query(*_args, **_kwargs):
        pytest.fail("关键词检索不应进入语义检索")

    monkeypatch.setattr(
        "app.services.questions.queries.semantic_query", unexpected_semantic_query
    )
    marker = uuid.uuid4().hex[:8]
    question, _, _ = await _make_question(
        db_session,
        region=f"无模型区-{marker}",
        marker=marker,
        title=f"无模型来源-{marker}",
        stem_text=f"无模型关键词题干-{marker}",
    )
    bindings = await db_session.scalar(
        select(func.count()).select_from(ModelBinding)
    )
    assert bindings == 0

    response = await client.get(
        "/api/v1/questions",
        params={
            "q": f"无模型关键词题干-{marker}",
            "source_title": f"无模型来源-{marker}",
            "answer_text_status": "missing",
            "solution_text_status": "missing",
            "knowledge_state": "unrecorded",
            "difficulty_state": "unrecorded",
        },
    )

    assert _ids(response) == {str(question.id)}
