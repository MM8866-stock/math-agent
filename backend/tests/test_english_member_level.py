"""排除基础词汇按成员有效课标等级判断，列表、详情、导出与快照同一口径。"""

import csv
import io

import pytest
from sqlalchemy import delete, select

from app.models.english_vocabulary import (
    EnglishQuestionSentence,
    EnglishQuestionVocabularyState,
    EnglishRankSnapshot,
    EnglishWordOccurrence,
)
from app.services.questions import (
    english_families as families,
    english_rank_counts as counts,
    english_vocabulary_store as store,
)
from app.services.questions.english_vocabulary import (
    ANALYZER_VERSION,
    _attested_lemmas,
    audited_spelling_errors,
)
from app.tasks import english_vocabulary_tasks
from tests.test_english_ranking import BASE, assert_rows_match_detail, get
from tests.test_english_vocabulary_persistence import (
    _create_english_question,
    _create_paper_link,
)

# (原形, 词性, 角色)。出处见各题的试卷年份。
QUESTIONS = (
    (
        (2025, 2024),
        (
            ("differ", "VERB", "passage"),
            ("different", "ADJ", "option"),
            ("sure", "ADJ", "passage"),
            ("following", "ADJ", "passage"),
        ),
    ),
    (
        (2025,),
        (
            ("different", "ADJ", "option"),
            ("ensure", "VERB", "option"),
            ("sure", "ADJ", "passage"),
            ("follow", "VERB", "passage"),
        ),
    ),
    (
        (2023,),
        (
            ("difference", "NOUN", "passage"),
            ("ensure", "VERB", "passage"),
            ("following", "ADJ", "passage"),
            ("ftting", "NOUN", "passage"),
        ),
    ),
)


@pytest.fixture
def scheduled(monkeypatch):
    calls = []
    monkeypatch.setattr(
        english_vocabulary_tasks,
        "schedule_english_rank_snapshot_refresh",
        lambda **_: calls.append(True),
    )
    return calls


@pytest.fixture
def members(clean_business_tables, sync_session_factory, scheduled):
    with sync_session_factory() as db:
        for index, (years, words) in enumerate(QUESTIONS):
            question = _create_english_question(
                db, stem_text="Members.", english_question_kind="cloze"
            )
            db.add(
                EnglishQuestionVocabularyState(
                    question_id=question.id,
                    analyzer_version=ANALYZER_VERSION,
                    text_hash="0" * 64,
                )
            )
            for year in years:
                _create_paper_link(
                    db, title=f"卷{year}-{index}", question=question
                ).exam_year = year
            for n, (lemma, pos, role) in enumerate(words):
                location = dict(question_id=question.id, sentence_index=n, segment_role=role)
                db.add(EnglishQuestionSentence(**location, text=lemma))
                db.flush()
                db.add(
                    EnglishWordOccurrence(
                        **location,
                        char_start=0,
                        char_end=len(lemma),
                        surface=lemma,
                        lemma=lemma,
                        pos=pos,
                    )
                )
        counts.rebuild(db)
        db.commit()


def heads(result):
    return {row["headword"]: row for row in result["items"]}


def metrics(row):
    return tuple(
        row[k] for k in ("paper_count", "question_count", "total_count", "tested_count")
    )


def read_csv(response):
    return list(csv.DictReader(io.StringIO(response.content.decode("utf-8-sig"))))


@pytest.mark.asyncio
async def test_only_surviving_members_are_counted(client, members):
    whole = heads(await get(client, "families"))
    assert metrics(whole["differ"]) == (4, 3, 4, 2)
    assert whole["differ"]["representative"] is None
    assert metrics(whole["follow"]) == (4, 3, 3, 0)

    result = await get(client, "families", exclude_level="junior")
    rows = heads(result)
    # different、difference 被剔除，只剩 differ 自身
    assert rows["differ"]["members"] == ["differ"]
    assert metrics(rows["differ"]) == (2, 1, 1, 0)
    assert rows["differ"]["representative"] is None
    # 词头 sure 是小学词，ensure 被救回并代表该族
    assert rows["sure"]["representative"] == "ensure"
    assert rows["sure"]["members"] == ["ensure"]
    assert rows["sure"]["curriculum_level"] == "senior_required"
    assert metrics(rows["sure"]) == (2, 2, 2, 1)
    # following、ftting 未收录，分别随 follow（初中）与 fit（初中）整族排除
    assert not {"follow", "fit"} & rows.keys()
    assert result["excluded_count"] == 2

    for params in (
        dict(prefix="follo"),
        dict(prefix="follo", tested_only=True),
    ):
        hidden = await get(client, "families", exclude_level="junior", **params)
        assert hidden["total"] == 0
    assert (await get(client, "families", exclude_level="junior", prefix="follo"))[
        "excluded_count"
    ] == 1
    # 前缀匹配词头或存活成员，不匹配已剔除成员
    assert (await get(client, "families", exclude_level="junior", prefix="sur"))["total"] == 1
    assert (await get(client, "families", exclude_level="junior", prefix="differen"))[
        "total"
    ] == 0
    # 词性只看存活成员：differ 族仅剩动词，sure 族仅剩 ensure
    assert (await get(client, "families", exclude_level="junior", pos="ADJ"))["total"] == 0
    assert set(heads(await get(client, "families", exclude_level="junior", pos="VERB"))) == {
        "differ",
        "sure",
    }
    # 区间筛选作用于存活行
    assert set(
        heads(await get(client, "families", exclude_level="junior", min_questions=2))
    ) == {"sure"}
    ordered = await get(client, "families", exclude_level="junior", sort_by="alphabetical")
    assert [r["representative"] or r["headword"] for r in ordered["items"]] == [
        "differ",
        "ensure",
    ]


@pytest.mark.asyncio
async def test_list_detail_export_and_words_agree(client, members, sync_session_factory):
    with sync_session_factory() as db:
        for filters in (
            store.RankingFilters(),
            store.RankingFilters(tested_only=True),
            store.RankingFilters(year_from=2025),
        ):
            for level in ("none", "primary", "junior"):
                options = dict(filters=filters, limit=None, offset=0, sort_by="papers")
                cached = counts.ranking(db, **options, exclude_level=level)
                assert_rows_match_detail(db, cached["items"], filters, level)
                db.execute(delete(EnglishRankSnapshot).where(EnglishRankSnapshot.kind == "scope"))
                live = counts.ranking(db, **options, exclude_level=level)
                assert live == cached
                db.rollback()

    detail = await get(client, "families/sure", exclude_level="junior")
    row = heads(await get(client, "families", exclude_level="junior"))["sure"]
    assert metrics(detail) == metrics(row)
    assert detail["years"] == {"2023": 1, "2025": 1}
    flags = {m["lemma"]: m["excluded"] for m in detail["members"]}
    assert flags == {"sure": True, "ensure": False}
    # 整族被排除时详情仍可查看全部成员
    empty = await get(client, "families/follow", exclude_level="junior")
    assert metrics(empty) == (0, 0, 0, 0)
    following = next(m for m in empty["members"] if m["lemma"] == "following")
    assert following["excluded"] and following["curriculum_source"] == "inherited"
    assert following["curriculum_level"] == "junior"

    exported = await client.get(
        f"{BASE}/families", params={"format": "csv", "exclude_level": "junior"}
    )
    line = next(r for r in read_csv(exported) if "sure" in r["词头"])
    assert line["词头"] == "ensure（sure 族）" and line["课标等级"] == "高中必修"
    assert (line["题数"], line["总次数"], line["考查次数"]) == ("2", "2", "1")
    member_csv = await client.get(
        f"{BASE}/families/sure", params={"export": "members", "exclude_level": "junior"}
    )
    assert {r["原形"]: r["计入统计"] for r in read_csv(member_csv)} == {
        "sure": "否",
        "ensure": "是",
    }

    words = await get(client, "words", exclude_level="junior")
    assert {r["lemma"] for r in words["items"]} == {"differ", "ensure"}
    summary = await get(client, "summary", exclude_level="junior")
    assert words["excluded_count"] == summary["excluded_count"] > 0


@pytest.mark.asyncio
async def test_curriculum_override_wins_and_invalidates_snapshot(
    client, members, scheduled, sync_session_factory
):
    def current():
        with sync_session_factory() as db:
            return db.scalar(select(counts.snapshot_current()))

    assert current() is True
    # 显式 unlisted 覆盖“随词族”的默认继承
    response = await client.put(
        f"{BASE}/curriculum-override",
        json={"lemma": "following", "curriculum_level": "unlisted"},
    )
    assert response.status_code == 200, response.text
    assert current() is False and len(scheduled) == 1

    def check_follow(result):
        row = heads(result)["follow"]
        assert row["representative"] == "following" and row["members"] == ["following"]
        assert row["curriculum_level"] == "unlisted"
        assert row["curriculum_source"] == "manual"
        assert metrics(row) == (3, 2, 2, 0)

    check_follow(await get(client, "families", exclude_level="junior"))
    with sync_session_factory() as db:
        assert counts.refresh_snapshot(db) is True
        db.commit()
    assert current() is True
    check_follow(await get(client, "families", exclude_level="junior"))

    response = await client.delete(
        f"{BASE}/curriculum-override", params={"lemma": "following"}
    )
    assert response.status_code == 200, response.text
    assert "reset" not in response.json()
    assert current() is False and len(scheduled) == 2
    assert "follow" not in heads(await get(client, "families", exclude_level="junior"))
    # 没有覆写可清除时不作废快照也不调度
    with sync_session_factory() as db:
        counts.refresh_snapshot(db)
        db.commit()
    await client.delete(f"{BASE}/curriculum-override", params={"lemma": "following"})
    assert current() is True and len(scheduled) == 2


@pytest.mark.asyncio
async def test_headword_override_drives_inheritance(client, members):
    await client.put(
        f"{BASE}/curriculum-override",
        json={"lemma": "follow", "curriculum_level": "senior_required"},
    )
    row = heads(await get(client, "families", exclude_level="junior"))["follow"]
    assert set(row["members"]) == {"follow", "following"}
    assert row["representative"] is None


@pytest.mark.asyncio
async def test_misspellings_are_marked_and_not_attested(client, members):
    detail = await get(client, "families/fit")
    (member,) = detail["members"]
    assert member["misspelling"]["correct_form"] == "fitting"
    assert member["misspelling"]["source"]
    assert detail["total_count"] == 1
    assert "ftting" in audited_spelling_errors()
    assert not _attested_lemmas() & audited_spelling_errors().keys()


def test_family_patches_are_compiled():
    heads_by_lemma = families.family_index()[0].heads

    def head(word):
        return heads_by_lemma.get(word, word)

    for word, target in {
        "participant": "participate",
        "maintenance": "maintain",
        "comparison": "compare",
        "anxiety": "anxious",
        "length": "long",
        "wiih": "with",
        "scovile": "scoville",
        "stationarie": "stationery",
    }.items():
        assert head(word) == target, word
        assert head(target) == target, target
    resolved = families.resolve_families()
    excluded = families.excluded_lemmas("junior", resolved)
    assert "length" not in excluded and "long" in excluded
    assert "ensure" not in excluded and "following" in excluded
