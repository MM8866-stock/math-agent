"""词频词典与既有 CLI 共用排行口径。"""

import csv
import io
import json

import pytest

from app import cli
from app.clients.split_constants import ENGLISH_GRADING_VERSION
from app.models.english_vocabulary import (
    ENGLISH_COLLOCATION_CATEGORIES,
    EnglishCollocationGrade,
    EnglishCollocationOccurrence,
    EnglishQuestionSentence,
    EnglishQuestionVocabularyState,
    EnglishWordOccurrence,
)
from app.services.questions.english_vocabulary import ANALYZER_VERSION
from tests.test_english_vocabulary_persistence import (
    _create_english_question,
    _create_paper_link,
)

BASE = "/api/v1/english-vocabulary"
pytestmark = pytest.mark.asyncio


METRIC_FIELDS = ("paper_count", "question_count", "total_count", "tested_count")


def assert_rows_match_detail(db, rows, filters, level):
    """detail() 直接从出现记录聚合，作为快照与逐题投影的独立对照。"""
    from app.services.questions import english_families as families

    assert rows or filters.prefix or level != "none"
    for row in rows:
        detail = families.detail(db, row["headword"], filters, None, level)
        assert {k: row[k] for k in METRIC_FIELDS} == {k: detail[k] for k in METRIC_FIELDS}
        counted = {m["lemma"] for m in detail["members"] if not m["excluded"]}
        assert set(row["members"]) == counted


@pytest.fixture
def ranked(clean_business_tables, sync_session_factory, monkeypatch):
    monkeypatch.setattr(cli, "SyncSessionLocal", sync_session_factory)
    with sync_session_factory() as db:
        for index, kind in enumerate(
            ["cloze", "reading_comprehension", "translation", "guided_writing"]
        ):
            q = _create_english_question(
                db, stem_text="They depend on us.", english_question_kind=kind
            )
            db.add(
                EnglishQuestionVocabularyState(
                    question_id=q.id,
                    analyzer_version=ANALYZER_VERSION,
                    text_hash="0" * 64,
                )
            )
            for year in [2024, 2025] if index == 0 else [2023]:
                _create_paper_link(
                    db, title=f"卷{year}-{index}", question=q
                ).exam_year = year
            for n, (key, role) in enumerate(
                [
                    ("depend on", "option"),
                    ("depend on", "passage"),
                    ("rely on", "given_word"),
                    ("year ago", "word_bank"),
                    ("rely on", "option"),
                ]
                if index != 1
                else [("depend on", "passage")]
            ):
                loc = dict(question_id=q.id, sentence_index=n, segment_role=role)
                phrase = "years ago" if key == "year ago" else key
                db.add(EnglishQuestionSentence(**loc, text=phrase))
                db.flush()
                lemma = key.split()[0]
                surface = phrase.split()[0]
                db.add(
                    EnglishWordOccurrence(
                        **loc,
                        char_start=0,
                        char_end=len(surface),
                        surface=surface,
                        lemma=lemma,
                        pos="NOUN" if lemma == "year" else "VERB",
                    )
                )
                db.add(
                    EnglishCollocationOccurrence(
                        **loc,
                        char_start=0,
                        char_end=len(phrase),
                        matched_text=phrase,
                        collocation_key=key,
                        category="quantity_time" if lemma == "year" else "verb_prep",
                        display=key,
                        sources=["test"],
                    )
                )
        for key, verdict in (
            ("depend on", "gaokao"),
            ("rely on", "rare"),
            ("year ago", "rare"),
        ):
            db.add(
                EnglishCollocationGrade(
                    collocation_key=key,
                    verdict=verdict,
                    model="fixture",
                    prompt_version="old"
                    if key == "year ago"
                    else ENGLISH_GRADING_VERSION,
                )
            )
        from app.services.questions.english_rank_counts import rebuild

        rebuild(db)
        db.commit()


async def get(client, route, **params):
    result = await client.get(f"{BASE}/{route}", params=params)
    assert result.status_code == 200, result.text
    return result.json()


async def test_scope_and_pagination(client, ranked):
    summary = await get(client, "summary")
    assert (summary["paper_count"], summary["question_count"], summary["versions"]) == (
        3,
        2,
        [ANALYZER_VERSION],
    )
    assert set(summary["categories"]) == set(ENGLISH_COLLOCATION_CATEGORIES)
    assert (await get(client, "summary", year_from=2024))["question_count"] == 1
    for route, field in (("words", "lemma"), ("collocations", "display")):
        result = await get(client, route)
        first = result["items"][0]
        assert (
            first["paper_count"],
            first["question_count"],
            first["total_count"],
            first["tested_count"],
        ) == (3, 2, 3, 1)
        for sort in ("tested", "occurrences", "questions", "papers"):
            pages = [
                await get(client, route, page=p, page_size=1, sort_by=sort)
                for p in range(1, 5)
            ]
            assert all(p["total"] == 3 for p in pages)
            expected = [x[field] for x in result["items"]]
            if sort == "tested":
                expected[0], expected[1] = expected[1], expected[0]
            assert [x[field] for p in pages for x in p["items"]] == expected
            assert not pages[-1]["items"]
        # cloze 的考查位置中 depend 与 year 各一题、两卷、一次。
        tied = [
            await get(
                client,
                route,
                english_question_kind="cloze",
                tested_only=True,
                page=n,
                page_size=1,
            )
            for n in ((2, 3) if route == "words" else (1, 3))
        ]
        assert [r["items"][0][field] for r in tied] == (
            ["depend", "year"] if route == "words" else ["depend on", "years ago"]
        )
        filtered = await get(
            client,
            route,
            prefix="De",
            year_from=2024,
            year_to=2024,
            english_question_kind="cloze",
            tested_only=True,
        )
        (row,) = filtered["items"]
        assert (
            row["paper_count"],
            row["question_count"],
            row["total_count"],
            row["tested_count"],
        ) == (1, 1, 1, 1)
        assert not (await get(client, route, year_to=2022))["items"]
        assert (
            await get(client, route, english_question_kind="reading_comprehension")
        )["items"][0]["tested_count"] == 0
    assert (await get(client, "words", pos="NOUN"))["items"][0]["surface_forms"] == [
        "years"
    ]
    assert (await get(client, "collocations", prefix="years"))["items"][0][
        "display"
    ] == "years ago"
    assert (await get(client, "collocations", category="verb_prep"))["total"] == 2


async def test_grades_cli_and_export(client, ranked, capsys):
    for verdict, keys in (
        ("all", ["depend on", "rely on", "year ago"]),
        ("gaokao", ["depend on"]),
        ("rare", ["rely on"]),
        ("ungraded", ["year ago"]),
    ):
        result = await get(client, "collocations", include=verdict)
        assert [r["collocation_key"] for r in result["items"]] == keys
    for route, command in (
        ("words", "top-english-vocabulary"),
        ("collocations", "top-english-collocations"),
    ):
        assert cli.main([command, "--sort-by", "papers", "--json"]) == 0
        report = json.loads(capsys.readouterr().out)
        params = {} if route == "words" else {"include": "gaokao"}
        data = await get(client, route, **params)
        if route == "collocations":
            assert data["items"][0].pop("gloss")
        assert data["items"] == report["items"]
        csv_result = await client.get(
            f"{BASE}/{route}",
            params={"format": "csv", "page_size": 1, "page": 3, "prefix": "r"},
        )
        assert csv_result.headers["content-type"].startswith("text/csv")
        header, entry = list(
            csv.reader(io.StringIO(csv_result.content.decode("utf-8-sig")))
        )
        assert (
            header[-1] == "考查次数"
            and entry[0].startswith("rely")
            and entry[-1] == "2"
        )
        full = await client.get(
            f"{BASE}/{route}", params={"format": "csv", "page_size": 1}
        )
        assert len(list(csv.reader(io.StringIO(full.content.decode("utf-8-sig"))))) == 4


async def test_invalid_filters(client):
    for path in (
        "words?page_size=101",
        "words?prefix=%25",
        "words?pos=invalid",
        "words?sort_by=x",
        "summary?year_from=2026&year_to=2024",
        "collocations?include=x",
        "collocations?category=x",
    ):
        assert (await client.get(f"{BASE}/{path}")).status_code == 422


async def test_auth(unauthenticated_client):
    for path in ("words", "collocations?format=csv", "summary"):
        response = await unauthenticated_client.get(
            f"{BASE}/{path}", headers={"Authorization": "Bearer invalid"}
        )
        assert response.status_code == 401


async def test_curriculum_filter_cli_summary_and_csv(client, ranked, capsys):
    expected = {"depend": "junior", "rely": "senior_elective", "year": "primary"}
    for level, keep in (
        ("none", ["depend", "rely", "year"]),
        ("primary", ["depend", "rely"]),
        ("junior", ["rely"]),
    ):
        result = await get(client, "words", exclude_level=level)
        assert [r["lemma"] for r in result["items"]] == keep
        assert [r["curriculum_level"] for r in result["items"]] == [
            expected[k] for k in keep
        ]
        summary = await get(client, "summary", exclude_level=level)
        assert result["excluded_count"] == summary["excluded_count"] == 3 - len(keep)
        assert (
            cli.main(
                [
                    "top-english-vocabulary",
                    "--exclude-level",
                    level,
                    "--sort-by",
                    "papers",
                    "--json",
                ]
            )
            == 0
        )
        report = json.loads(capsys.readouterr().out)
        assert report["items"] == result["items"]
        assert report["excluded_count"] == result["excluded_count"]
    assert (await get(client, "words"))["total"] == 3
    assert (await get(client, "words", exclude_level="junior", page_size=1))["items"][
        0
    ]["lemma"] == "rely"
    for route in ("words", "summary"):
        filtered = await get(
            client,
            route,
            exclude_level="junior",
            prefix="de",
            pos="VERB",
            tested_only=True,
        )
        assert filtered["excluded_count"] == 1
        if route == "words":
            assert filtered["total"] == 0
        assert (
            await client.get(f"{BASE}/{route}?exclude_level=bad")
        ).status_code == 422
    assert (
        await client.get(f"{BASE}/collocations?exclude_level=primary")
    ).status_code == 422
    csv_result = await client.get(f"{BASE}/words?format=csv&exclude_level=junior")
    header, entry = list(
        csv.reader(io.StringIO(csv_result.content.decode("utf-8-sig")))
    )
    assert header[2] == "课标等级" and entry[:3] == ["rely", "动词", "高中选修"]


async def test_derived_word_levels_and_export(
    client, ranked, capsys, sync_session_factory
):
    with sync_session_factory() as db:
        q = _create_english_question(db, stem_text="Researchers work happily.")
        loc = dict(question_id=q.id, sentence_index=0, segment_role="passage")
        db.add(EnglishQuestionSentence(**loc, text=q.stem_text))
        db.flush()
        for lemma, pos, start, end in (
            ("researcher", "NOUN", 0, 11),
            ("happily", "ADV", 17, 24),
        ):
            db.add(
                EnglishWordOccurrence(
                    **loc,
                    lemma=lemma,
                    pos=pos,
                    surface=q.stem_text[start:end].lower(),
                    char_start=start,
                    char_end=end,
                )
            )
        db.commit()
    for level, removed in (("none", 0), ("primary", 2), ("junior", 4)):
        result = await get(client, "words", exclude_level=level)
        assert result["excluded_count"] == removed
        assert (await get(client, "summary", exclude_level=level))[
            "excluded_count"
        ] == removed
        assert (
            cli.main(
                [
                    "top-english-vocabulary",
                    "--sort-by",
                    "papers",
                    "--exclude-level",
                    level,
                    "--json",
                ]
            )
            == 0
        )
        assert json.loads(capsys.readouterr().out)["items"] == result["items"]
        mapped = {r["lemma"]: r["derived_from"] for r in result["items"]}
        assert ("happily" in mapped) == (level == "none")
        assert ("researcher" in mapped) == (level != "junior")
        if level != "junior":
            assert mapped["researcher"] == "research"
    response = await client.get(f"{BASE}/words?format=csv&prefix=research")
    _, entry = list(csv.reader(io.StringIO(response.content.decode("utf-8-sig"))))
    assert entry[2] == "初中（派生自 research）"


async def test_projection_matches_occurrences_and_rebuild(
    client, ranked, sync_session_factory
):
    from sqlalchemy import select
    from app.models import Question
    from app.services.questions import (
        english_rank_counts as counts,
        english_vocabulary_store as store,
    )

    def compare(db):
        for filters in (
            store.RankingFilters(),
            store.RankingFilters(2024, 2025, "cloze", True, "de"),
            store.RankingFilters(year_to=2024),
            store.RankingFilters(tested_only=True),
            store.RankingFilters(prefix="years"),
        ):
            opts = dict(filters=filters, limit=None, offset=0, sort_by="papers")
            for pos, level in [(None, "none"), (None, "primary"), ("VERB", "junior")]:
                result = counts.ranking(db, **opts, pos=pos, exclude_level=level)
                assert_rows_match_detail(db, result["items"], filters, level)
            for verdict in ("all", "gaokao", "rare", "ungraded"):
                old = store.query_top_english_collocations(db, include=verdict, **opts)
                new = counts.ranking(db, phrases=True, include=verdict, **opts)
                assert new["total"] == old["distinct_collocations"]

                def indexed(rows):
                    return {(x["collocation_key"], x["category"]): x for x in rows}

                assert indexed(old["items"]) == indexed(new["items"])

    assert cli.main(["rebuild-english-rankings"]) == 0
    with sync_session_factory() as db:
        compare(db)
        q = db.scalar(select(Question).where(Question.english_question_kind == "cloze"))
        _create_paper_link(db, title="追加卷", question=q).exam_year = 2025
        db.flush()
        # 改卷使快照失效，仍能实时查到正确的卷数。
        assert (
            counts.ranking(
                db, filters=store.RankingFilters(), limit=1, offset=0, sort_by="papers"
            )["items"][0]["paper_count"]
            == 4
        )
        row = db.scalar(
            select(EnglishWordOccurrence).where(
                EnglishWordOccurrence.question_id == q.id,
                EnglishWordOccurrence.lemma == "rely",
            )
        )
        row.lemma = "dependent"
        counts.rebuild(db, q.id)
        compare(db)
        counts.refresh_snapshot(db)
        compare(db)
        db.rollback()
    assert (await get(client, "families"))["items"][0]["paper_count"] == 3


@pytest.mark.parametrize("route", ["families", "collocations"])
async def test_table_ranges_sort_and_coverage(route, client, ranked):
    from app.services.questions.english_dictionary import coverage

    assert coverage(1, 16) == ["6.3%"]
    assert coverage(0, 0) == ["—"]
    for name in ("papers", "questions", "occurrences", "tested"):
        for invalid in (
            {f"min_{name}": -1},
            {f"max_{name}": "1.5"},
            {f"min_{name}": 1, f"max_{name}": 0},
        ):
            assert (
                await client.get(f"{BASE}/{route}", params=invalid)
            ).status_code == 422
    for sort in ("alphabetical", "papers", "questions", "occurrences", "tested"):
        field = dict(
            alphabetical="headword" if route == "families" else "display",
            papers="paper_count",
            questions="question_count",
            occurrences="total_count",
            tested="tested_count",
        )[sort]
        for direction in ("asc", "desc"):
            result = await get(client, route, sort_by=sort, sort_dir=direction)
            values = [row[field] for row in result["items"]]
            assert values == sorted(values, reverse=direction == "desc")
    params = dict(
        min_papers=2,
        max_papers=2,
        min_questions=1,
        max_questions=1,
        min_occurrences=2,
        max_occurrences=2,
        min_tested=1,
        max_tested=1,
        year_from=2024,
        english_question_kind="cloze",
        prefix="de",
    )
    assert (await get(client, route, **params))["total"] == 1
    assert (await get(client, route, max_tested=0))["total"] == 0
    result = await client.get(
        f"{BASE}/{route}", params={"format": "csv", "prefix": "re"}
    )
    assert (
        list(csv.DictReader(io.StringIO(result.content.decode("utf-8-sig"))))[0][
            "覆盖率"
        ]
        == "66.7%"
    )
    assert (await get(client, "families/depend", year_from=2024))["paper_total"] == 2


async def test_snapshot_weights_variants_after_filtering(
    client, ranked, sync_session_factory
):
    from sqlalchemy import select

    from app.models import Question
    from app.services.questions.english_rank_counts import rebuild

    with sync_session_factory() as db:
        q = db.scalar(select(Question).where(Question.english_question_kind == "cloze"))
        # 两卷共用一道题。保留展示候选频数，避免按题内众数再求众数。
        for index, spelling in enumerate(["year ago", "year ago"], 10):
            loc = dict(question_id=q.id, sentence_index=index, segment_role="passage")
            db.add(EnglishQuestionSentence(**loc, text=spelling))
            db.flush()
            db.add(
                EnglishCollocationOccurrence(
                    **loc,
                    char_start=0,
                    char_end=len(spelling),
                    matched_text=spelling,
                    collocation_key="year ago",
                    category="quantity_time",
                    display="year ago",
                    sources=["test"],
                )
            )
        rebuild(db)
        db.commit()
    (row,) = (await get(client, "collocations", category="quantity_time"))["items"]
    assert (
        row["display"],
        row["paper_count"],
        row["question_count"],
        row["total_count"],
        row["tested_count"],
    ) == ("year ago", 2, 1, 3, 1)
    assert (await get(client, "collocations", prefix="years"))["total"] == 0
    assert (await get(client, "collocations", prefix="years", tested_only=True))[
        "items"
    ][0]["display"] == "years ago"


async def test_snapshot_variants_and_upgrade_from_legacy_scope(
    client, ranked, sync_session_factory
):
    from sqlalchemy import select, update

    from app.models.english_vocabulary import EnglishRankSnapshot
    from app.services.questions import (
        english_rank_counts as counts,
        english_vocabulary_store as store,
    )

    with sync_session_factory() as db:
        kinds = set(db.scalars(select(EnglishRankSnapshot.kind).distinct()).all())
        assert kinds == {
            "scope",
            "family",
            "family_tested",
            "family:primary",
            "family_tested:primary",
            "family:junior",
            "family_tested:junior",
            "phrase",
            "phrase_tested",
        }
        scope_row = db.scalar(
            select(EnglishRankSnapshot).where(EnglishRankSnapshot.kind == "scope")
        )
        assert scope_row is not None and scope_row.category == "v3"

        for filters in (
            store.RankingFilters(tested_only=True),
            store.RankingFilters(tested_only=True, prefix="de"),
            store.RankingFilters(tested_only=True, prefix="years"),
        ):
            opts = dict(filters=filters, limit=None, offset=0, sort_by="papers")
            for level in ("none", "junior"):
                cached = counts.ranking(db, **opts, exclude_level=level)
                assert_rows_match_detail(db, cached["items"], filters, level)
            old_p = store.query_top_english_collocations(db, include="all", **opts)
            new_p = counts.ranking(db, phrases=True, include="all", **opts)
            assert new_p["total"] == old_p["distinct_collocations"]
            assert {(x["collocation_key"], x["category"]): x for x in old_p["items"]} == {
                (x["collocation_key"], x["category"]): x for x in new_p["items"]
            }

        # 模拟旧结构快照（category="v2"）：查询回退到逐题投影，无 force 刷新自动升级
        db.execute(
            update(EnglishRankSnapshot)
            .where(EnglishRankSnapshot.kind == "scope")
            .values(category="v2")
        )
        db.flush()
        fallback = counts.ranking(
            db,
            filters=store.RankingFilters(tested_only=True),
            limit=None,
            offset=0,
            sort_by="papers",
        )
        assert fallback["total"] > 0
        assert counts.refresh_snapshot(db) is True
        upgraded = db.scalar(
            select(EnglishRankSnapshot).where(EnglishRankSnapshot.kind == "scope")
        )
        assert upgraded is not None and upgraded.category == "v3"
        db.rollback()
