"""英语正式题句子与逐次分词持久化、触发链路与 CLI 定向测试。"""

from __future__ import annotations

from collections import defaultdict
import json
from unittest.mock import Mock
import uuid

import pytest
from sqlalchemy import delete, func, select

from app import cli as cli_module
from app.api.dependencies import Identity, UserRole
from app.models import (
    EnglishCollocationOccurrence,
    EnglishQuestionSentence,
    EnglishQuestionVocabularyState,
    EnglishWordOccurrence,
    ImportBatch,
    ImportJob,
    ImportJobType,
    Paper,
    PaperQuestion,
    Question,
    QuestionCandidate,
    QuestionQuality,
    QuestionType,
)
from app.models.english_vocabulary import EnglishCollocationCount, EnglishFamilyCount
from app.services.questions import english_grading, english_rank_counts
from app.services.questions import english_vocabulary_store as store_module
from app.services.questions.editing import update_question
from app.services.questions.english_vocabulary import ANALYZER_VERSION
from app.services.questions.english_vocabulary_store import (
    backfill_english_vocabulary,
    query_top_english_collocations,
    query_top_english_words,
    refresh_question_english_vocabulary,
)
from app.services.questions.publishing import publish_candidate
from app.tasks import english_vocabulary_tasks as task_module

ADMIN_IDENTITY = Identity(
    user_id=uuid.UUID("00000000-0000-0000-0000-000000000001"),
    role=UserRole.admin,
)


@pytest.fixture
def scheduled(monkeypatch, sync_session_factory):
    """仅模拟 Redis 标记与投递，所有工作会话和凭据查询均指向隔离测试库。"""
    values = {}
    client = Mock()

    def put(key, value, *, ex, nx=False):
        if nx and key in values:
            return False
        values[key] = value
        return True

    def remove(*keys):
        for key in keys:
            values.pop(key, None)

    client.set.side_effect = put
    client.get.side_effect = values.get
    client.mget.side_effect = lambda keys: [values.get(k) for k in keys]
    client.delete.side_effect = remove
    monkeypatch.setattr(task_module, "_redis_client", lambda: client)
    monkeypatch.setattr(task_module, "SyncSessionLocal", sync_session_factory)
    monkeypatch.setattr(english_grading, "SyncSessionLocal", sync_session_factory)
    grade, snapshot = Mock(), Mock()
    monkeypatch.setattr(task_module.dispatch_english_grading, "apply_async", grade)
    monkeypatch.setattr(task_module.refresh_english_rank_snapshot, "apply_async", snapshot)
    return client, grade, snapshot


def _create_english_question(
    session,
    *,
    stem_text: str,
    english_question_kind: str | None = "reading_comprehension",
    question_type: QuestionType = QuestionType.subjective,
    options_json: dict | None = None,
    answer_text: str | None = None,
    solution_text: str | None = None,
    analysis_text: str | None = None,
) -> Question:
    question = Question(
        question_type=question_type,
        subject="english",
        stage="high_school",
        grade="高三",
        english_question_kind=english_question_kind,
        stem_text=stem_text,
        options_json=options_json,
        answer_text=answer_text,
        solution_text=solution_text,
        analysis_text=analysis_text,
        content_fingerprint=uuid.uuid4().hex.ljust(64, "0"),
        quality_status=QuestionQuality.active,
    )
    session.add(question)
    session.flush()
    return question


def _create_paper_link(
    session,
    *,
    title: str,
    question: Question,
    source_order: int = 1,
) -> Paper:
    paper = Paper(
        paper_title=title,
        source_provider="local_upload",
        subject="english",
        stage="high_school",
        grade="高三",
        region="上海",
    )
    session.add(paper)
    session.flush()
    session.add(
        PaperQuestion(
            paper_id=paper.id,
            question_id=question.id,
            source_order=source_order,
        )
    )
    session.flush()
    return paper


def _load_word_map(
    session, question_id: uuid.UUID
) -> dict[tuple[str, str], tuple[int, list[str]]]:
    rows = session.scalars(
        select(EnglishWordOccurrence).where(
            EnglishWordOccurrence.question_id == question_id
        )
    ).all()
    counts: dict[tuple[str, str], int] = defaultdict(int)
    surfaces: dict[tuple[str, str], set[str]] = defaultdict(set)
    for row in rows:
        key = (row.lemma, row.pos)
        counts[key] += 1
        surfaces[key].add(row.surface)
    return {k: (counts[k], sorted(surfaces[k])) for k in counts}


def _assert_persisted_offsets_and_sentences(
    session, question_id: uuid.UUID
) -> tuple[list[EnglishQuestionSentence], list[EnglishWordOccurrence]]:
    sents = list(
        session.scalars(
            select(EnglishQuestionSentence)
            .where(EnglishQuestionSentence.question_id == question_id)
            .order_by(EnglishQuestionSentence.sentence_index)
        ).all()
    )
    occs = list(
        session.scalars(
            select(EnglishWordOccurrence)
            .where(EnglishWordOccurrence.question_id == question_id)
            .order_by(
                EnglishWordOccurrence.sentence_index,
                EnglishWordOccurrence.char_start,
            )
        ).all()
    )
    sent_by_idx = {s.sentence_index: s for s in sents}
    for occ in occs:
        sent = sent_by_idx[occ.sentence_index]
        assert sent.text[occ.char_start : occ.char_end].lower() == occ.surface
    return sents, occs


def test_first_analysis_persists_sentences_offsets_glosses_and_skips_unchanged(
    clean_business_tables,
    sync_session_factory,
    monkeypatch,
) -> None:
    with sync_session_factory() as session:
        question = _create_english_question(
            session,
            english_question_kind="single_choice",
            stem_text=(
                "Directions: Read the sentence carefully.\n\n"
                "The children rescued a hare(野兔) and wrote three stories while writing notes."
            ),
            options_json={
                "options": [
                    {"label": "A", "text": "Creative stories"},
                    {"label": "B", "text": "Rapid progress"},
                ]
            },
            answer_text="uncounted_answer_vocabulary elephant",
            solution_text="uncounted_solution_vocabulary giraffe",
            analysis_text="uncounted_analysis_vocabulary zebra",
        )
        first = refresh_question_english_vocabulary(session, question.id)
        session.commit()

        assert first.status == "analyzed"
        assert first.sentence_count == 3
        sents, occs = _assert_persisted_offsets_and_sentences(session, question.id)
        assert [s.segment_role for s in sents] == ["item_stem", "option", "option"]

        hare_occ = next(o for o in occs if o.lemma == "hare")
        assert hare_occ.glossed is True
        assert hare_occ.gloss_text == "野兔"
        assert hare_occ.segment_role == "item_stem"

        words = _load_word_map(session, question.id)
        assert words[("child", "NOUN")] == (1, ["children"])
        assert words[("hare", "NOUN")] == (1, ["hare"])
        assert words[("write", "VERB")] == (2, ["writing", "wrote"])
        assert words[("story", "NOUN")] == (2, ["stories"])
        assert words[("creative", "ADJ")] == (1, ["creative"])
        assert words[("rapid", "ADJ")] == (1, ["rapid"])

        lemmas = {lemma for lemma, _pos in words}
        for excluded in ("elephant", "giraffe", "zebra", "sentence", "carefully"):
            assert excluded not in lemmas

        state = session.get(EnglishQuestionVocabularyState, question.id)
        assert state is not None
        assert state.analyzer_version == ANALYZER_VERSION
        first_analyzed_at = state.analyzed_at
        first_hash = state.text_hash

    # 修改不纳入统计的 answer/solution/analysis 或 Directions 说明段时，text_hash 不变，直接跳过重算
    with sync_session_factory() as session:
        question = session.get(Question, question.id)
        assert question is not None
        question.answer_text = "changed answer whale"
        question.solution_text = "changed solution dolphin"
        question.analysis_text = "changed analysis penguin"
        question.stem_text = (
            "Directions: Completely different exam direction text here.\n\n"
            "The children rescued a hare(野兔) and wrote three stories while writing notes."
        )
        session.flush()

        def fail_if_called(*_args, **_kwargs):
            pytest.fail("text_hash 与 analyzer_version 未变时不应重新调用 spaCy 分析")

        monkeypatch.setattr(
            store_module, "analyze_english_question_content", fail_if_called
        )
        second = refresh_question_english_vocabulary(session, question.id)
        session.commit()

        assert second.status == "skipped"
        state = session.get(EnglishQuestionVocabularyState, question.id)
        assert state is not None
        assert state.text_hash == first_hash
        assert state.analyzed_at == first_analyzed_at


def test_recomputes_on_text_or_version_change_and_is_idempotent(
    clean_business_tables,
    sync_session_factory,
    monkeypatch,
) -> None:
    with sync_session_factory() as session:
        question = _create_english_question(
            session,
            stem_text="Scientists are building fragile habitats.",
            english_question_kind="summary_writing",
        )
        initial = refresh_question_english_vocabulary(session, question.id)
        session.commit()
        assert initial.status == "analyzed"
        initial_words = _load_word_map(session, question.id)
        assert ("scientist", "NOUN") in initial_words
        assert ("build", "VERB") in initial_words
        assert ("fragile", "ADJ") in initial_words
        initial_hash = initial.text_hash

    with sync_session_factory() as session:
        question = session.get(Question, question.id)
        assert question is not None
        question.stem_text = "Engineers construct taller buildings."
        session.flush()

        updated = refresh_question_english_vocabulary(session, question.id)
        session.commit()
        assert updated.status == "analyzed"
        assert updated.text_hash != initial_hash
        _assert_persisted_offsets_and_sentences(session, question.id)
        updated_words = _load_word_map(session, question.id)
        assert ("scientist", "NOUN") not in updated_words
        assert updated_words[("engineer", "NOUN")] == (1, ["engineers"])
        assert updated_words[("construct", "VERB")] == (1, ["construct"])
        assert updated_words[("tall", "ADJ")] == (1, ["taller"])
        assert updated_words[("building", "NOUN")] == (1, ["buildings"])

    with sync_session_factory() as session:
        forced_one = refresh_question_english_vocabulary(
            session, question.id, force=True
        )
        forced_two = refresh_question_english_vocabulary(
            session, question.id, force=True
        )
        assert forced_one.status == "analyzed"
        assert forced_two.status == "analyzed"
        assert _load_word_map(session, question.id) == updated_words

        monkeypatch.setattr(store_module, "ANALYZER_VERSION", ANALYZER_VERSION + 1)
        bumped = refresh_question_english_vocabulary(session, question.id)
        session.commit()
        assert bumped.status == "analyzed"
        state = session.get(EnglishQuestionVocabularyState, question.id)
        assert state is not None
        assert state.analyzer_version == ANALYZER_VERSION + 1
        assert _load_word_map(session, question.id) == updated_words


@pytest.mark.parametrize("excluded_kind", ["translation", "guided_writing"])
def test_switching_to_and_from_excluded_kinds_clears_sentences_and_words(
    clean_business_tables,
    sync_session_factory,
    excluded_kind: str,
) -> None:
    with sync_session_factory() as session:
        question = _create_english_question(
            session,
            stem_text="Researchers discovered sustainable agriculture methods.",
            english_question_kind="summary_writing",
        )
        analyzed = refresh_question_english_vocabulary(session, question.id)
        assert analyzed.status == "analyzed"
        sents, occs = _assert_persisted_offsets_and_sentences(session, question.id)
        assert len(sents) == 1 and len(occs) >= 4
        assert session.get(EnglishQuestionVocabularyState, question.id) is not None

        question.english_question_kind = excluded_kind
        session.flush()
        cleared = refresh_question_english_vocabulary(session, question.id)
        assert cleared.status == "cleared"
        sents_after, occs_after = _assert_persisted_offsets_and_sentences(
            session, question.id
        )
        assert sents_after == [] and occs_after == []
        assert session.get(EnglishQuestionVocabularyState, question.id) is None

        question.english_question_kind = "summary_writing"
        session.flush()
        restored = refresh_question_english_vocabulary(session, question.id)
        assert restored.status == "analyzed"
        assert ("researcher", "NOUN") in _load_word_map(session, question.id)

        canonical = _create_english_question(
            session,
            stem_text="Canonical shared English question.",
            english_question_kind="summary_writing",
        )
        question.merged_into_id = canonical.id
        session.flush()
        merged_cleared = refresh_question_english_vocabulary(session, question.id)
        session.commit()
        assert merged_cleared.status == "cleared"
        assert _load_word_map(session, question.id) == {}


@pytest.mark.asyncio
async def test_publish_and_edit_dispatch_only_after_root_commit(
    clean_business_tables,
    scheduled,
    db_session,
    sync_session_factory,
    monkeypatch,
) -> None:
    dispatched: list[str] = []
    monkeypatch.setattr(
        task_module,
        "try_dispatch_english_vocabulary_refresh",
        lambda qid, **_kwargs: dispatched.append(str(qid)) or True,
    )

    with sync_session_factory() as session:
        batch = ImportBatch(
            created_by=ADMIN_IDENTITY.user_id,
            source="local_upload",
            input_payload={"filenames": ["english.pdf"]},
        )
        paper = Paper(
            paper_title="上海高三英语测试卷",
            source_provider="local_upload",
            subject="english",
            stage="high_school",
            grade="高三",
            region="上海",
        )
        session.add_all([batch, paper])
        session.flush()
        job = ImportJob(
            batch_id=batch.id,
            paper_id=paper.id,
            job_type=ImportJobType.initial_import,
            stage_inputs={"subject": "english", "grade": "高三"},
        )
        session.add(job)
        session.flush()

        with pytest.raises(RuntimeError, match="abort_savepoint"):
            with session.begin_nested():
                aborted_cand = QuestionCandidate(
                    import_job_id=job.id,
                    source_order=1,
                    question_type=QuestionType.subjective,
                    stem_text="Aborted candidate stem.",
                    split_evidence={"english_question_kind": "summary_writing"},
                    content_fingerprint=uuid.uuid4().hex.ljust(64, "0"),
                )
                session.add(aborted_cand)
                session.flush()
                publish_candidate(
                    session,
                    candidate=aborted_cand,
                    paper_id=paper.id,
                    job_id=job.id,
                    kind="active",
                    embedding_version=None,
                    copy_embedding=False,
                )
                raise RuntimeError("abort_savepoint")

        assert dispatched == []

        approved_cand = QuestionCandidate(
            import_job_id=job.id,
            source_order=2,
            question_type=QuestionType.subjective,
            stem_text="Students are discussing renewable energy.",
            split_evidence={"english_question_kind": "summary_writing"},
            content_fingerprint=uuid.uuid4().hex.ljust(64, "0"),
        )
        session.add(approved_cand)
        session.flush()
        pub = publish_candidate(
            session,
            candidate=approved_cand,
            paper_id=paper.id,
            job_id=job.id,
            kind="active",
            embedding_version=None,
            copy_embedding=False,
        )
        assert pub.created_question is True
        assert pub.question_id is not None
        assert dispatched == []
        session.commit()
        published_qid = pub.question_id

    assert dispatched == [str(published_qid)]

    worker_res = task_module.dispatch_question_english_vocabulary_refresh.run(
        str(published_qid)
    )
    assert worker_res["status"] == "analyzed"
    from app.models.english_vocabulary import EnglishFamilyCount, EnglishCollocationCount

    with sync_session_factory() as session:
        assert session.scalar(select(EnglishFamilyCount).filter_by(question_id=published_qid)) is not None

    dispatched.clear()
    question = await db_session.get(Question, published_qid)
    assert question is not None

    await update_question(
        db_session,
        question=question,
        values={"answer_text": "Only answer updated"},
        identity=ADMIN_IDENTITY,
    )
    await db_session.commit()
    assert dispatched == []

    question = await db_session.get(Question, published_qid)
    assert question is not None
    await update_question(
        db_session,
        question=question,
        values={"english_question_kind": "translation"},
        identity=ADMIN_IDENTITY,
    )
    assert dispatched == []
    await db_session.commit()
    assert dispatched == [str(published_qid)]

    cleared_res = task_module.dispatch_question_english_vocabulary_refresh.run(
        str(published_qid)
    )
    assert cleared_res["status"] == "cleared"
    with sync_session_factory() as session:
        assert _load_word_map(session, published_qid) == {}
        for table in (EnglishFamilyCount, EnglishCollocationCount):
            assert session.scalar(select(table).filter_by(question_id=published_qid)) is None


@pytest.mark.asyncio
async def test_patch_question_api_supports_english_kind_and_rejects_math_kind(
    clean_business_tables,
    client,
    db_session,
    monkeypatch,
) -> None:
    dispatched: list[str] = []
    monkeypatch.setattr(
        task_module,
        "try_dispatch_english_vocabulary_refresh",
        lambda qid, **_kwargs: dispatched.append(str(qid)) or True,
    )
    monkeypatch.setattr(
        "app.api.questions.dispatch_question_embedding_refresh.delay",
        lambda *_a, **_kw: None,
    )

    english_q = Question(
        question_type=QuestionType.subjective,
        subject="english",
        stage="high_school",
        grade="高二",
        english_question_kind="summary_writing",
        stem_text="Volunteers protected coastal wetlands.",
        content_fingerprint=uuid.uuid4().hex.ljust(64, "0"),
        quality_status=QuestionQuality.active,
    )
    math_q = Question(
        question_type=QuestionType.subjective,
        subject="math",
        stem_text="求函数 f(x)=x^2 的最小值。",
        content_fingerprint=uuid.uuid4().hex.ljust(64, "0"),
        quality_status=QuestionQuality.active,
    )
    db_session.add_all([english_q, math_q])
    await db_session.commit()

    resp = await client.patch(
        f"/api/v1/questions/{english_q.id}",
        json={"version": english_q.version, "english_question_kind": "guided_writing"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["english_question_kind"] == "guided_writing"
    assert dispatched == [str(english_q.id)]

    bad_resp = await client.patch(
        f"/api/v1/questions/{math_q.id}",
        json={"version": math_q.version, "english_question_kind": "translation"},
    )
    assert bad_resp.status_code == 400, bad_resp.text


def test_cli_backfill_and_top_words_with_paper_count_and_sort_modes(
    clean_business_tables,
    sync_session_factory,
    monkeypatch,
    capsys,
) -> None:
    monkeypatch.setattr(cli_module, "SyncSessionLocal", sync_session_factory)

    with sync_session_factory() as session:
        # q1 关联两套试卷（验证 paper_questions 多对一关联不会放大 total_count），其中 marine 出现 1 次
        q1 = _create_english_question(
            session,
            stem_text="Marine biologists protect fragile reefs.",
            english_question_kind="summary_writing",
        )
        _create_paper_link(session, title="2025 上海一模英语 A", question=q1)
        _create_paper_link(session, title="2025 上海一模英语 B", question=q1)

        # q2 与 q3 共属同一套试卷：pattern 在 q2/q3 各出现 1 次（2 题、1 卷、2 次）
        q2 = _create_english_question(
            session,
            stem_text="Researchers analyze climate patterns.",
            english_question_kind="summary_writing",
        )
        q3 = _create_english_question(
            session,
            stem_text="Students observe seasonal patterns.",
            english_question_kind="summary_writing",
        )
        shared_paper = _create_paper_link(
            session, title="2026 上海二模英语", question=q2, source_order=1
        )
        session.add(
            PaperQuestion(
                paper_id=shared_paper.id,
                question_id=q3.id,
                source_order=2,
            )
        )

        # q4 无关联试卷，但 signal 在单题内出现 4 次（1 题、0 卷、4 次）
        _create_english_question(
            session,
            stem_text="Weak signals and strong signals match digital signals and radio signals.",
            english_question_kind="summary_writing",
        )

        # 排除题型
        _create_english_question(
            session,
            stem_text="这块布料最适合做运动装。(cloth) (汉译英)",
            english_question_kind="translation",
        )
        session.commit()

    assert cli_module.main(["backfill-english-vocabulary"]) == 0
    first_report = json.loads(capsys.readouterr().out)
    assert first_report == {
        "analyzed": 4,
        "analyzer_version": ANALYZER_VERSION,
        "cleared": 0,
        "eligible_questions": 4,
        "excluded_questions": 1,
        "skipped": 0,
    }

    # 1. --sort-by papers：q1 内的单词（2 卷、1 题、1 次）排第一，且 total_count 不因 2 套卷关联翻倍
    assert (
        cli_module.main(
            [
                "top-english-vocabulary",
                "--limit",
                "10",
                "--sort-by",
                "papers",
                "--json",
            ]
        )
        == 0
    )
    papers_json = json.loads(capsys.readouterr().out)
    assert papers_json["sort_by"] == "papers"
    first_by_paper = papers_json["items"][0]
    assert first_by_paper["paper_count"] == 2
    assert first_by_paper["question_count"] == 1
    assert first_by_paper["total_count"] == 1

    # 2. --sort-by questions：pattern（2 题、1 卷、2 次）排第一
    assert (
        cli_module.main(
            [
                "top-english-vocabulary",
                "--limit",
                "5",
                "--sort-by",
                "questions",
                "--json",
            ]
        )
        == 0
    )
    questions_json = json.loads(capsys.readouterr().out)
    assert questions_json["items"][0]["lemma"] == "pattern"
    assert questions_json["items"][0]["paper_count"] == 1
    assert questions_json["items"][0]["question_count"] == 2
    assert questions_json["items"][0]["total_count"] == 2

    # 3. --sort-by occurrences：signal（4 次、1 题、0 卷）排第一
    assert (
        cli_module.main(
            [
                "top-english-vocabulary",
                "--limit",
                "5",
                "--sort-by",
                "occurrences",
                "--json",
            ]
        )
        == 0
    )
    occ_json = json.loads(capsys.readouterr().out)
    assert occ_json["items"][0]["lemma"] == "signal"
    assert occ_json["items"][0]["paper_count"] == 0
    assert occ_json["items"][0]["question_count"] == 1
    assert occ_json["items"][0]["total_count"] == 4

    # 表格模式包含 PAPERS 列
    assert (
        cli_module.main(
            ["top-english-vocabulary", "--limit", "5", "--sort-by", "papers"]
        )
        == 0
    )
    table_out = capsys.readouterr().out
    assert "PAPERS" in table_out
    assert "sort_by=papers" in table_out

    with sync_session_factory() as session:
        direct_papers = query_top_english_words(
            session, limit=3, sort_by="papers"
        )
        assert direct_papers["items"][0]["paper_count"] == 2
        assert backfill_english_vocabulary(session)["skipped"] == 4


def test_collocations_persisted_with_vocabulary_and_top_collocations_cli(
    clean_business_tables,
    scheduled,
    sync_session_factory,
    monkeypatch,
    capsys,
) -> None:
    monkeypatch.setattr(cli_module, "SyncSessionLocal", sync_session_factory)

    with sync_session_factory() as session:
        q1 = _create_english_question(
            session,
            stem_text=(
                "According to the report, scientists picked it up in advance "
                "and made a decision."
            ),
            english_question_kind="summary_writing",
        )
        _create_paper_link(session, title="2026 一模 A", question=q1)
        _create_paper_link(session, title="2026 一模 B", question=q1)

        q2 = _create_english_question(
            session,
            stem_text="Travelers booked tickets in advance and focused on safety.",
            english_question_kind="summary_writing",
        )
        _create_paper_link(session, title="2026 二模", question=q2)
        session.commit()

    assert cli_module.main(["backfill-english-vocabulary"]) == 0
    capsys.readouterr()

    with sync_session_factory() as session:
        q1_collocs = list(
            session.scalars(
                select(EnglishCollocationOccurrence)
                .where(EnglishCollocationOccurrence.question_id == q1.id)
                .order_by(EnglishCollocationOccurrence.char_start)
            ).all()
        )
        displays = {c.display: c for c in q1_collocs}
        assert "according to" in displays
        assert "pick up" in displays
        assert "in advance" in displays
        assert "make a decision" in displays

        # 搭配中的实词动词（pick / make）与名词（decision）照常在单词出现表独立记账
        q1_words = _load_word_map(session, q1.id)
        assert ("pick", "VERB") in q1_words
        assert ("make", "VERB") in q1_words
        assert ("decision", "NOUN") in q1_words

    from app.services.questions import english_grading

    assert cli_module.main(["grade-english-collocations", "--dry-run"]) == 0
    dry = json.loads(capsys.readouterr().out)
    assert dry["pending"] >= 5 and dry["estimated_calls"] == 1
    with sync_session_factory() as session:
        before = query_top_english_collocations(session)
        assert before["items"] == [] and before["ungraded_count"] == dry["pending"]
        assert query_top_english_collocations(session, include="ungraded")["items"]
    assert cli_module.main(["grade-english-collocations"]) == 2
    assert "english_collocation_grading" in capsys.readouterr().err

    def fake_request(db, entries):
        expected_keys = {"key", "display", "zh", "categories", "paper_count", "question_count", "top_forms", "examples"}
        assert all(set(e) == expected_keys for e in entries)
        in_adv = next(e for e in entries if e["key"] == "in advance")
        assert in_adv["paper_count"] == 3 and in_adv["question_count"] == 2
        assert in_adv["top_forms"] and in_adv["examples"]
        return "fixture", json.dumps({"items": [
            {"key": e["key"], "verdict": "rare" if e["key"] == "focus on" else "gaokao"} for e in entries
        ]})

    monkeypatch.setattr(english_grading, "_request", fake_request)
    assert cli_module.main(["grade-english-collocations"]) == 0
    assert json.loads(capsys.readouterr().out)["written"] == dry["pending"]
    with sync_session_factory() as session:
        assert english_grading.grade_collocations(session)["calls"] == 0
        assert query_top_english_collocations(session)["ungraded_count"] == 0
        rare = query_top_english_collocations(session, include="rare")
        assert [r["collocation_key"] for r in rare["items"]] == ["focus on"]
        assert "focus on" not in {r["collocation_key"] for r in query_top_english_collocations(session)["items"]}

    # CLI: top-english-collocations 支持 --category 与 --sort-by papers|questions|occurrences
    assert (
        cli_module.main(
            [
                "top-english-collocations",
                "--limit",
                "10",
                "--sort-by",
                "papers",
                "--json",
            ]
        )
        == 0
    )
    all_json = json.loads(capsys.readouterr().out)
    assert all_json["analyzed_questions"] == 2
    assert all_json["items"][0]["display"] == "in advance"
    assert all_json["items"][0]["paper_count"] == 3
    assert all_json["items"][0]["question_count"] == 2
    assert all_json["items"][0]["total_count"] == 2

    assert (
        cli_module.main(
            [
                "top-english-collocations",
                "--category",
                "phrasal_verb",
                "--sort-by",
                "questions",
                "--json",
            ]
        )
        == 0
    )
    pv_json = json.loads(capsys.readouterr().out)
    assert pv_json["category"] == "phrasal_verb"
    assert [item["display"] for item in pv_json["items"]] == ["pick up"]

    assert (
        cli_module.main(
            [
                "top-english-collocations",
                "--limit",
                "5",
                "--sort-by",
                "occurrences",
            ]
        )
        == 0
    )
    table_out = capsys.readouterr().out
    assert "in advance" in table_out
    assert "PAPERS" in table_out

    with sync_session_factory() as session:
        direct_vn = query_top_english_collocations(
            session, category="verb_noun", sort_by="occurrences"
        )
        assert [x["display"] for x in direct_vn["items"]] == ["make a decision"]

        # 改为排除题型 translation 后，搭配出现表随句子表和单词表一同清空
        q1_row = session.get(Question, q1.id)
        assert q1_row is not None
        q1_row.english_question_kind = "translation"
        session.flush()
        cleared = refresh_question_english_vocabulary(session, q1.id)
        session.commit()
        assert cleared.status == "cleared"
        remaining_collocs = session.scalars(
            select(EnglishCollocationOccurrence).where(
                EnglishCollocationOccurrence.question_id == q1.id
            )
        ).all()
        assert remaining_collocs == []


def test_incremental_grading_context_counts_and_stale_cache(
    clean_business_tables, sync_session_factory, monkeypatch, scheduled
):
    from app.models import EnglishCollocationGrade
    from app.services.questions import english_grading

    _, queued, snapshot = scheduled
    with sync_session_factory() as db:
        q = _create_english_question(
            db, stem_text="They depend on you. Depending on demand, prices vary. They depend on us.",
            english_question_kind="summary_writing",
        )
        _create_paper_link(db, title="分级", question=q)
        qid = str(q.id)
        db.add(EnglishCollocationGrade(collocation_key="depend on", verdict="rare",
                                       model="old", prompt_version="old"))
        db.commit()
    task_module.dispatch_question_english_vocabulary_refresh.run(qid)
    queued.assert_called_once_with(args=[], countdown=15, retry=False)
    snapshot.assert_called_once_with(kwargs={"respect_debounce": True}, countdown=15, retry=False)
    with sync_session_factory() as db:
        assert not query_top_english_collocations(db, include="rare")["items"]

    def fake(db, entries):
        assert not db.in_transaction()
        entry = next(e for e in entries if e["key"] == "depend on")
        assert entry["categories"] == ["prep_phrase", "verb_prep"]
        assert entry["zh"]
        return "fixture", json.dumps({"items": [{"key": e["key"], "verdict": "gaokao"} for e in entries]})

    monkeypatch.setattr(english_grading, "_request", fake)
    assert task_module.dispatch_english_grading.run(qid)["calls"] == 1
    assert task_module.dispatch_english_grading.run(qid)["calls"] == 0
    task_module.dispatch_question_english_vocabulary_refresh.run(qid, force=True)
    queued.assert_called_once()
    with sync_session_factory() as db:
        rows = [r for r in query_top_english_collocations(db)["items"] if r["collocation_key"] == "depend on"]
        assert {(r["category"], r["display"], r["paper_count"], r["total_count"]) for r in rows} == {
            ("prep_phrase", "depending on", 1, 1), ("verb_prep", "depend on", 1, 2),
        }


def test_top_collocations_keep_canonical_display_for_patterns_and_verbs(
    clean_business_tables, sync_session_factory, scheduled
):
    """句型占位和动词类搭配显示规范写法，只有名词类原形拼接才改用原文写法。"""
    from app.models import EnglishCollocationGrade
    from app.services.questions.english_grading import ENGLISH_GRADING_VERSION

    with sync_session_factory() as db:
        q = _create_english_question(
            db,
            stem_text="Teachers help us find answers. She depends on him. Thousands of birds came. They are more likely to win.",
            english_question_kind="summary_writing",
        )
        qid = str(q.id)
        db.commit()
    task_module.dispatch_question_english_vocabulary_refresh.run(qid)
    with sync_session_factory() as db:
        keys = {r[0] for r in db.execute(
            select(EnglishCollocationOccurrence.collocation_key)).all()}
        for key in keys:
            db.add(EnglishCollocationGrade(collocation_key=key, verdict="gaokao",
                                           model="fixture", prompt_version=ENGLISH_GRADING_VERSION))
        db.commit()
        displays = {r["collocation_key"]: r["display"]
                    for r in query_top_english_collocations(db)["items"]}
    assert displays["help sb do"] == "help sb do"
    assert displays["depend on"] == "depend on"
    assert displays["thousand of"] == "thousands of"
    assert displays["be likely to"] == "be likely to"


def test_reconcile_stale_projections_and_pending_questions(
    clean_business_tables, sync_session_factory, scheduled, monkeypatch, caplog
):
    with sync_session_factory() as db:
        failed, missing, old, current, merged, excluded, other = [
            _create_english_question(db, stem_text="They depend on us.") for _ in range(7)
        ]
        for q in (old, current, merged, excluded, other):
            refresh_question_english_vocabulary(db, q.id)
        db.get(EnglishQuestionVocabularyState, old.id).analyzer_version = ANALYZER_VERSION - 1
        current.answer_text = "Only the answer changed."
        merged.merged_into_id = current.id
        excluded.english_question_kind = "translation"
        other.english_question_kind = None
        other.subject = "math"
        # 两道题各仅保留一类投影，覆盖无 state、无原始命中记录的清理。
        for q, to_remove in ((excluded, EnglishFamilyCount), (other, EnglishCollocationCount)):
            for table in (EnglishQuestionSentence, EnglishQuestionVocabularyState, to_remove):
                db.execute(delete(table).where(table.question_id == q.id))
        db.commit()
        stale, pending = store_module.find_reconcile_english_vocabulary_ids(db, limit=4)
        assert set(stale) == {merged.id, excluded.id, other.id}
        assert pending == [failed.id]
        assert store_module.find_reconcile_english_vocabulary_ids(db)[1] == [failed.id, missing.id, old.id]

    def refresh(session, qid):
        if qid == failed.id:
            session.execute(select(func.sqrt(-1.0)))  # PostgreSQL 事务进入失败态
        return refresh_question_english_vocabulary(session, qid)

    monkeypatch.setattr(task_module, "refresh_question_english_vocabulary", refresh)
    assert task_module.reconcile_english_vocabulary.run() == {"analyzed": 2, "cleared": 3, "failed": 1}
    assert any(getattr(record, "question_id", None) == str(failed.id) for record in caplog.records)
    _, grade, snapshot = scheduled
    grade.assert_called_once()
    snapshot.assert_called_once()
    with sync_session_factory() as db:
        assert store_module.find_reconcile_english_vocabulary_ids(db) == ([], [failed.id])
        for table in (EnglishFamilyCount, EnglishCollocationCount, EnglishQuestionVocabularyState,
                      EnglishQuestionSentence, EnglishWordOccurrence, EnglishCollocationOccurrence):
            assert not db.scalar(select(table.question_id).where(
                table.question_id.in_([merged.id, excluded.id, other.id])))


def test_reconcile_grading_idle_unconfigured_cooldown_and_batch_limit(
    clean_business_tables, sync_session_factory, scheduled, monkeypatch
):
    reconcile = task_module.reconcile_english_collocation_grading.run
    assert reconcile() == {"status": "idle", "pending": 0}
    with sync_session_factory() as db:
        q = _create_english_question(db, stem_text="They depend on us and book tickets in advance.")
        refresh_question_english_vocabulary(db, q.id)
        db.commit()
        total = len(list(db.scalars(english_grading.pending_statement())))
        assert total >= 2
    assert reconcile() == {"status": "model_not_configured"}
    monkeypatch.setattr(english_grading, "is_grading_model_configured", lambda db: True)
    monkeypatch.setattr(english_grading, "BATCH_SIZE", 1)

    def fake_request(db, entries):
        assert not db.in_transaction()
        # 读事务已结束，另一条物理连接仍无法拿到正在使用的会话锁。
        with sync_session_factory() as other:
            assert english_grading.grade_collocations(other, blocking=False)["status"] == "locked"
        return "fixture", json.dumps({"items": [{"key": entries[0]["key"], "verdict": "gaokao"}]})

    monkeypatch.setattr(english_grading, "_request", fake_request)
    assert reconcile(max_batches=1)["written"] == 1
    broken = Mock(side_effect=RuntimeError("offline"))
    monkeypatch.setattr(english_grading, "_request", broken)
    assert task_module.dispatch_english_grading.run() == {"status": "failed"}
    client, _, _ = scheduled
    client.set.assert_called_with("mathagent:english_vocab:grading_cooldown", 1, ex=180)
    assert reconcile() == {"status": "cooldown"}
    broken.assert_called_once()
    client.delete("mathagent:english_vocab:grading_cooldown")
    monkeypatch.setattr(english_grading, "_request", fake_request)
    assert reconcile(max_batches=total)["written"] == total - 1
    assert reconcile() == {"status": "idle", "pending": 0}


def test_english_scheduling_quiet_window_and_deadline(
    clean_business_tables, scheduled, monkeypatch
):
    client, grade, snapshot = scheduled
    assert task_module.schedule_english_collocation_grading()
    assert not task_module.schedule_english_collocation_grading()
    grade.assert_called_once_with(args=[], countdown=15, retry=False)
    client.set.assert_called_with("mathagent:english_vocab:grading_scheduled", 1, nx=True, ex=30)
    now = 100
    monkeypatch.setattr(task_module, "time", lambda: now)
    schedule = task_module.schedule_english_rank_snapshot_refresh
    run = task_module.refresh_english_rank_snapshot.run
    assert schedule()
    now = 110
    assert not schedule()
    snapshot.assert_called_once_with(kwargs={"respect_debounce": True}, countdown=15, retry=False)
    now = 115
    assert run(respect_debounce=True) == {"status": "deferred"}
    snapshot.assert_called_with(kwargs={"respect_debounce": True}, countdown=10, retry=False)
    for now in (124, 138, 152, 159):
        assert not schedule()
        assert run(respect_debounce=True) == {"status": "deferred"}
    snapshot.assert_called_with(kwargs={"respect_debounce": True}, countdown=1, retry=False)
    now = 160
    assert run(respect_debounce=True) == {"status": "ok"}
    assert client.mget([task_module._DIRTY, task_module._FIRST_DIRTY, task_module._SNAPSHOT_SCHEDULED]) == [None] * 3
    assert schedule()
    now = 175
    assert run(respect_debounce=True) == {"status": "ok"}


def test_scheduling_redis_failure_is_best_effort(monkeypatch, caplog):
    client = Mock()
    client.set.side_effect = task_module.redis.ConnectionError("offline")
    monkeypatch.setattr(task_module, "_redis_client", lambda: client)
    assert not task_module.schedule_english_collocation_grading()
    assert not task_module.schedule_english_rank_snapshot_refresh()
    assert client.close.call_count == 2
    assert "调度暂不可用" in caplog.text


def test_vocabulary_health_preserves_analyzed_scope_and_counts_distinct_keys(
    clean_business_tables, sync_session_factory
):
    from app.models import EnglishCollocationGrade

    with sync_session_factory() as db:
        missing, old, current = [
            _create_english_question(db, stem_text="They depend on us. We depend on them.") for _ in range(3)
        ]
        for q, year in ((missing, 2026), (old, 2025), (old, 2024), (current, 2023)):
            _create_paper_link(db, title=f"卷{year}", question=q).exam_year = year
        for q in (old, current):
            refresh_question_english_vocabulary(db, q.id)
        db.get(EnglishQuestionVocabularyState, old.id).analyzer_version = ANALYZER_VERSION - 1
        grade = EnglishCollocationGrade(collocation_key="depend on", verdict="rare", model="fixture",
                                        prompt_version="old")
        db.add(grade)
        db.flush()
        summary = store_module.vocabulary_summary(db)
        assert summary == {
            "paper_count": 3, "question_count": 2, "years": [2025, 2024, 2023],
            "versions": [ANALYZER_VERSION - 1, ANALYZER_VERSION], "analyzer_version": ANALYZER_VERSION,
            "excluded_count": 0, "pending_question_count": 2, "ungraded_collocation_count": 1,
            "unclassified_question_count": 2,
        }
        missing_only = store_module.vocabulary_summary(db, store_module.RankingFilters(year_from=2026))
        assert missing_only["paper_count"] == missing_only["question_count"] == 0
        assert missing_only["years"] == missing_only["versions"] == []
        assert missing_only["pending_question_count"] == 1
        assert missing_only["ungraded_collocation_count"] == 0
        grade.prompt_version = english_grading.ENGLISH_GRADING_VERSION
        db.flush()
        assert store_module.vocabulary_summary(db)["ungraded_collocation_count"] == 0


def test_background_locks_skip_busy_reconcile_and_snapshot(
    clean_business_tables, sync_session_factory, scheduled
):
    with sync_session_factory() as db, store_module.vocabulary_session_lock(db, 6_210_024_016) as acquired:
        assert acquired
        assert task_module.reconcile_english_vocabulary.run() == {"status": "locked"}
        assert english_rank_counts.refresh_snapshot(db, non_blocking=True)
        assert task_module.refresh_english_rank_snapshot.run() == {"status": "locked"}
        db.commit()
    assert task_module.refresh_english_rank_snapshot.run() == {"status": "ok"}


@pytest.mark.asyncio
async def test_manual_collocation_grade_auth(unauthenticated_client):
    assert (await unauthenticated_client.put(
        "/api/v1/english-vocabulary/collocations/grade",
        json={"collocation_key": "depend on", "verdict": "gaokao"},
        headers={"Authorization": "Bearer invalid"},
    )).status_code == 401
    assert (await unauthenticated_client.delete(
        "/api/v1/english-vocabulary/collocations/grade",
        params={"collocation_key": "depend on"},
        headers={"Authorization": "Bearer invalid"},
    )).status_code == 401


@pytest.mark.asyncio
async def test_manual_collocation_grade_api_protects_override_and_updates_ranking_immediately(
    clean_business_tables, sync_session_factory, client, monkeypatch
):
    from app.models import EnglishCollocationGrade
    from app.services.questions import english_grading

    with sync_session_factory() as db:
        q = _create_english_question(
            db,
            stem_text="They depend on us. She focuses on reading.",
            english_question_kind="summary_writing",
        )
        _create_paper_link(db, title="人工改判卷", question=q)
        refresh_question_english_vocabulary(db, q.id)
        db.add(EnglishCollocationGrade(
            collocation_key="depend on", verdict="rare", model="fixture",
            prompt_version=english_grading.ENGLISH_GRADING_VERSION, source="model",
        ))
        english_rank_counts.refresh_snapshot(db, force=True)
        db.commit()

    # 不存在的搭配 404
    assert (await client.put(
        "/api/v1/english-vocabulary/collocations/grade",
        json={"collocation_key": "nonexistent phrase", "verdict": "gaokao"},
    )).status_code == 404

    # 人工改判立即在快照榜单生效（不重建快照）
    put_res = await client.put(
        "/api/v1/english-vocabulary/collocations/grade",
        json={"collocation_key": "depend on", "verdict": "gaokao"},
    )
    assert put_res.status_code == 200
    assert put_res.json() == {"collocation_key": "depend on", "verdict": "gaokao", "grade_source": "manual"}

    gaokao_list = (await client.get("/api/v1/english-vocabulary/collocations", params={"include": "gaokao"})).json()
    dep_row = next(item for item in gaokao_list["items"] if item["collocation_key"] == "depend on")
    assert dep_row["verdict"] == "gaokao" and dep_row["grade_source"] == "manual"

    # --regrade-rare 和自动分级均不得覆盖人工改判
    seen_keys = []

    def fake_request(db, entries):
        seen_keys.extend(e["key"] for e in entries)
        return "fixture", json.dumps({"items": [{"key": e["key"], "verdict": "rare"} for e in entries]})

    monkeypatch.setattr(english_grading, "_request", fake_request)
    with sync_session_factory() as db:
        english_grading.grade_collocations(db, regrade_rare=True)
        grade = db.get(EnglishCollocationGrade, "depend on")
        assert grade is not None and grade.verdict == "gaokao" and grade.source == "manual"
    assert "depend on" not in seen_keys

    # 清除人工改判后重新触发自动分级队列
    scheduled_calls = []
    monkeypatch.setattr(
        task_module, "schedule_english_collocation_grading",
        lambda: scheduled_calls.append(True) or True,
    )
    del_res = await client.delete(
        "/api/v1/english-vocabulary/collocations/grade",
        params={"collocation_key": "depend on"},
    )
    assert del_res.status_code == 200
    assert del_res.json() == {"collocation_key": "depend on", "verdict": None, "grade_source": None}
    assert scheduled_calls == [True]
    ungraded_list = (await client.get("/api/v1/english-vocabulary/collocations", params={"include": "ungraded"})).json()
    assert any(item["collocation_key"] == "depend on" for item in ungraded_list["items"])
