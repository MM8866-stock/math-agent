"""同一候选的题次、题包和解析原图须与发布时的显式证据一致。"""

import pytest
from sqlalchemy import delete, select

from app.models import ImportJob, PaperQuestion, QuestionCandidate, QuestionSolutionSource
from app.services.questions.solution_sources import backfill_solution_sources, bind_solution_source
from app.utils.errors import BusinessError, ErrorCode
from tests.committed_support import committed_case as _committed_case, committed_module_baseline  # noqa: F401
from tests.test_question_solution_sources import _assert_png, _sources, published as published

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("no_outbound_model_calls")]


@pytest.fixture(autouse=True)
def _source_identity_tables(committed_case):
    """先建立清理边界，待 published、client 和 db_session 全部退出后再清表。"""


@pytest.mark.parametrize("conflict", ["relation_hash", "source_order", "answer_digest", "legacy_without_hash"])
async def test_source_identity_matches_publication(client, db_session, published, conflict):
    paper, job_id, (source, sibling), png = published
    job = await db_session.get(ImportJob, job_id)
    candidate = await db_session.get(QuestionCandidate, source.candidate_id)
    relation = await db_session.scalar(select(PaperQuestion).where(PaperQuestion.candidate_id == candidate.id))
    question_id, source_id = source.question_id, source.id
    if conflict == "relation_hash":
        relation.source_evidence = {**relation.source_evidence, "bundle_hash": sibling.bundle_hash}
    elif conflict == "source_order":
        relation.source_order += 10
    elif conflict == "answer_digest":
        candidate.split_evidence = {
            **candidate.split_evidence,
            "materials": {**candidate.split_evidence["materials"], "solution_image_sha256": "0" * 64},
        }
    else:
        relation.source_evidence = {}
    await db_session.commit()

    items = await _sources(client, question_id)
    rows = (await client.get(f"/api/v1/papers/{paper.id}/questions")).json()["items"]
    occurrence = next(row for row in rows if row["question_id"] == str(question_id))
    assert occurrence["has_zjw_annotated_source"] is True
    await _assert_png(client, sibling.question_id, sibling.id, png)
    if conflict == "legacy_without_hash":
        assert [item["id"] for item in items] == [str(source_id)]
        assert occurrence["solution_source_id"] == str(source_id)
        await _assert_png(client, question_id, source_id, png)
        await db_session.run_sync(bind_solution_source, job, candidate, question_id)
    else:
        assert items == [] and occurrence["solution_source_id"] is None
        image = await client.get(f"/api/v1/questions/{question_id}/solution-sources/{source_id}/image")
        assert image.status_code == 404 and png not in image.content
        with pytest.raises(BusinessError) as exc:
            await db_session.run_sync(bind_solution_source, job, candidate, question_id)
        assert exc.value.code == ErrorCode.VERSION_CONFLICT

    await db_session.execute(delete(QuestionSolutionSource).where(QuestionSolutionSource.id == source_id))
    preview = await db_session.run_sync(backfill_solution_sources)
    assert preview["existing"] == 1
    assert preview["eligible"] == int(conflict == "legacy_without_hash")
    assert preview["ambiguous"] == int(conflict != "legacy_without_hash")
