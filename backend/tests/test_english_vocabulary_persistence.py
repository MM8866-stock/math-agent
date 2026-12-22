"""英语正式题分词与词形还原持久化、触发链路与 CLI 定向测试。"""

from __future__ import annotations

import json
import uuid

import pytest
from sqlalchemy import select

from app import cli as cli_module
from app.api.dependencies import Identity, UserRole
from app.models import (
    EnglishQuestionVocabularyState,
    EnglishWordOccurrence,
    ImportBatch,
    ImportJob,
    ImportJobType,
    Paper,
    Question,
    QuestionCandidate,
    QuestionQuality,
    QuestionType,
)
from app.services.questions import english_vocabulary_store as store_module
from app.services.questions.editing import update_question
from app.services.questions.english_vocabulary import ANALYZER_VERSION
from app.services.questions.english_vocabulary_store import (
    backfill_english_vocabulary,
    query_top_english_words,
    refresh_question_english_vocabulary,
)
from app.services.questions.publishing import publish_candidate
from app.tasks import english_vocabulary_tasks as task_module

ADMIN_IDENTITY = Identity(
    user_id=uuid.UUID("00000000-0000-0000-0000-000000000001"),
    role=UserRole.admin,
)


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


def _load_word_map(
    session, question_id: uuid.UUID
) -> dict[tuple[str, str], tuple[int, list[str]]]:
    rows = session.scalars(
        select(EnglishWordOccurrence).where(
            EnglishWordOccurrence.question_id == question_id
        )
    ).all()
    return {(row.lemma, row.pos): (row.count, list(row.surface_forms)) for row in rows}


def test_first_analysis_skip_unchanged_and_ignore_non_exam_fields(
    clean_business_tables,
    sync_session_factory,
    monkeypatch,
) -> None:
    with sync_session_factory() as session:
        question = _create_english_question(
            session,
            stem_text=(
                "Directions: Read the passage carefully.\n\n"
                "The children went home and wrote three stories while writing notes."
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
        words = _load_word_map(session, question.id)
        assert words[("child", "NOUN")] == (1, ["children"])
        assert words[("go", "VERB")] == (1, ["went"])
        assert words[("write", "VERB")] == (2, ["writing", "wrote"])
        assert words[("story", "NOUN")] == (2, ["stories"])
        assert words[("creative", "ADJ")] == (1, ["creative"])
        assert words[("rapid", "ADJ")] == (1, ["rapid"])

        # answer_text / solution_text / analysis_text 与 Directions 段均不进入统计
        lemmas = {lemma for lemma, _pos in words}
        for excluded in ("elephant", "giraffe", "zebra", "passage", "carefully"):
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
            "The children went home and wrote three stories while writing notes."
        )
        session.flush()

        def fail_if_called(*_args, **_kwargs):
            pytest.fail("text_hash 与 analyzer_version 未变时不应重新调用 spaCy 分析")

        monkeypatch.setattr(store_module, "analyze_english_text", fail_if_called)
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

    # 题干改变后重算：旧词删除、新词写入、哈希推进
    with sync_session_factory() as session:
        question = session.get(Question, question.id)
        assert question is not None
        question.stem_text = "Engineers construct taller buildings."
        session.flush()

        updated = refresh_question_english_vocabulary(session, question.id)
        session.commit()
        assert updated.status == "analyzed"
        assert updated.text_hash != initial_hash
        updated_words = _load_word_map(session, question.id)
        assert ("scientist", "NOUN") not in updated_words
        assert ("fragile", "ADJ") not in updated_words
        assert updated_words[("engineer", "NOUN")] == (1, ["engineers"])
        assert updated_words[("construct", "VERB")] == (1, ["construct"])
        assert updated_words[("tall", "ADJ")] == (1, ["taller"])
        assert updated_words[("building", "NOUN")] == (1, ["buildings"])

    # 重复执行 force=True 与模拟 analyzer_version 升级均保持严格幂等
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
def test_switching_to_and_from_excluded_kinds_clears_and_restores_records(
    clean_business_tables,
    sync_session_factory,
    excluded_kind: str,
) -> None:
    with sync_session_factory() as session:
        question = _create_english_question(
            session,
            stem_text="Researchers discovered sustainable agriculture methods.",
            english_question_kind="sentence_restoration",
        )
        analyzed = refresh_question_english_vocabulary(session, question.id)
        assert analyzed.status == "analyzed"
        assert len(_load_word_map(session, question.id)) >= 4
        assert session.get(EnglishQuestionVocabularyState, question.id) is not None

        # 切换为排除题型（translation / guided_writing）后清空词项与状态
        question.english_question_kind = excluded_kind
        session.flush()
        cleared = refresh_question_english_vocabulary(session, question.id)
        assert cleared.status == "cleared"
        assert _load_word_map(session, question.id) == {}
        assert session.get(EnglishQuestionVocabularyState, question.id) is None

        # 从排除题型改回可统计题型后重新建档
        question.english_question_kind = "cloze"
        session.flush()
        restored = refresh_question_english_vocabulary(session, question.id)
        assert restored.status == "analyzed"
        assert ("researcher", "NOUN") in _load_word_map(session, question.id)
        assert session.get(EnglishQuestionVocabularyState, question.id) is not None

        # 题目被归并（merged_into_id 非空）后同样清空派生记录
        canonical = _create_english_question(
            session,
            stem_text="Canonical shared English question.",
            english_question_kind="cloze",
        )
        question.merged_into_id = canonical.id
        session.flush()
        merged_cleared = refresh_question_english_vocabulary(session, question.id)
        session.commit()
        assert merged_cleared.status == "cleared"
        assert _load_word_map(session, question.id) == {}
        assert session.get(EnglishQuestionVocabularyState, question.id) is None


@pytest.mark.asyncio
async def test_publish_and_edit_dispatch_only_after_root_commit(
    clean_business_tables,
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

    # 1. publish_candidate：未提交时不触发、保存点回滚不触发、根事务提交后恰好触发一次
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

        # 保存点内建题并回滚：不得误触发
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
            split_evidence={"english_question_kind": "reading_comprehension"},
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
        # 提交前绝不提前投递 Celery 任务
        assert dispatched == []
        session.commit()
        published_qid = pub.question_id

    assert dispatched == [str(published_qid)]

    # 模拟 Worker 消费该异步任务落库
    monkeypatch.setattr(task_module, "SyncSessionLocal", sync_session_factory)
    worker_res = task_module.dispatch_question_english_vocabulary_refresh.run(
        str(published_qid)
    )
    assert worker_res["status"] == "analyzed"

    # 2. update_question：仅编辑 answer_text 不触发；编辑 stem_text 与改为 translation 均在提交后触发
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
        english_question_kind="reading_comprehension",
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

    # HTTP PATCH 切换 english_question_kind 为 guided_writing：提交后触发词汇刷新
    resp = await client.patch(
        f"/api/v1/questions/{english_q.id}",
        json={"version": english_q.version, "english_question_kind": "guided_writing"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["english_question_kind"] == "guided_writing"
    assert dispatched == [str(english_q.id)]

    # 数学题禁止写入 english_question_kind
    bad_resp = await client.patch(
        f"/api/v1/questions/{math_q.id}",
        json={"version": math_q.version, "english_question_kind": "translation"},
    )
    assert bad_resp.status_code == 400, bad_resp.text


def test_cli_backfill_and_top_words_commands(
    clean_business_tables,
    sync_session_factory,
    monkeypatch,
    capsys,
) -> None:
    monkeypatch.setattr(cli_module, "SyncSessionLocal", sync_session_factory)

    with sync_session_factory() as session:
        _create_english_question(
            session,
            stem_text="Researchers study climate patterns and publish findings.",
            english_question_kind="reading_comprehension",
        )
        _create_english_question(
            session,
            stem_text="Other researchers studied marine patterns.",
            english_question_kind="cloze",
        )
        _create_english_question(
            session,
            stem_text="这块布料最适合做运动装。(cloth) (汉译英)",
            english_question_kind="translation",
        )
        _create_english_question(
            session,
            stem_text="Write an English composition according to instructions.",
            english_question_kind="guided_writing",
        )
        session.commit()

    assert cli_module.main(["backfill-english-vocabulary"]) == 0
    first_report = json.loads(capsys.readouterr().out)
    assert first_report == {
        "analyzed": 2,
        "analyzer_version": ANALYZER_VERSION,
        "cleared": 0,
        "eligible_questions": 2,
        "excluded_questions": 2,
        "skipped": 0,
    }

    # 第二次默认回填全部命中哈希缓存跳过
    assert cli_module.main(["backfill-english-vocabulary"]) == 0
    second_report = json.loads(capsys.readouterr().out)
    assert second_report["analyzed"] == 0
    assert second_report["skipped"] == 2

    # --force 忽略哈希强制重算
    assert cli_module.main(["backfill-english-vocabulary", "--force"]) == 0
    forced_report = json.loads(capsys.readouterr().out)
    assert forced_report["analyzed"] == 2
    assert forced_report["skipped"] == 0

    # 只读高频词 Top-N（JSON 与文本表格两种输出）
    assert (
        cli_module.main(["top-english-vocabulary", "--limit", "3", "--json"]) == 0
    )
    top_json = json.loads(capsys.readouterr().out)
    assert top_json["analyzed_questions"] == 2
    assert len(top_json["items"]) == 3
    top_by_lemma = {
        (item["lemma"], item["pos"]): item for item in top_json["items"]
    }
    assert top_by_lemma[("researcher", "NOUN")]["question_count"] == 2
    assert top_by_lemma[("study", "VERB")]["surface_forms"] == ["studied", "study"]

    assert cli_module.main(["top-english-vocabulary", "--limit", "5"]) == 0
    table_out = capsys.readouterr().out
    assert "analyzed_questions=2" in table_out
    assert "researcher" in table_out

    # 非法 limit 返回业务校验错误码 2
    assert cli_module.main(["top-english-vocabulary", "--limit", "0"]) == 2
    err_out = capsys.readouterr().err
    assert "error=VALIDATION_ERROR" in err_out

    # 直接验证聚合排序口径切换（occurrences vs questions）
    with sync_session_factory() as session:
        occ_sorted = query_top_english_words(
            session, limit=5, sort_by="occurrences"
        )
        assert occ_sorted["sort_by"] == "occurrences"
        backfill_summary = backfill_english_vocabulary(session)
        assert backfill_summary["skipped"] == 2
