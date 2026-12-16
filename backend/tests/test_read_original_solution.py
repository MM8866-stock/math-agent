"""离线只读核对原卷答解脚本测试，仅使用隔离 questionbank_test 与 tmp_path。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path
import stat
from types import SimpleNamespace
import uuid

import pytest
from sqlalchemy import text

from app.models import (
    CandidateStatus,
    File,
    ImportJob,
    ProcessingArtifact,
    Question,
    QuestionQuality,
    QuestionSolutionSource,
    QuestionType,
)
from app.services.questions.content_provenance import field_content_hash
from app.services.questions.source_review import _finalize_zjw_import
from scripts import read_original_solution as cli
from tests import conftest
from tests.committed_support import committed_case, committed_module_baseline  # noqa: F401
from tests.test_question_solution_sources import _decide, _paper, _shared_question
from tests.test_zjw_solution_mineru import _rgb_png

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("committed_case", "no_outbound_model_calls")]


def _original_provenance(**fields: str) -> dict:
    key_map = {"answer_text": "answer", "analysis_text": "analysis", "solution_text": "solution"}
    return {
        key_map[field]: {"source": "original", "content_hash": field_content_hash(value)}
        for field, value in fields.items()
    }


async def _make_approved_question(db, client, monkeypatch, tmp_path, index: int = 1):
    paper, rows, png = await _paper(db, monkeypatch, tmp_path, index=index)
    for row in rows:
        await _decide(client, row, "approve")
    sources = [
        await db.get(
            QuestionSolutionSource,
            (await db.execute(
                text("SELECT id FROM question_solution_sources WHERE candidate_id = :cid"),
                {"cid": row.id},
            )).scalar_one(),
        )
        for row in rows
    ]
    question = await db.get(Question, sources[0].question_id)
    question.answer_text = "原卷答案"
    question.analysis_text = "原卷分析"
    question.solution_text = "原卷解析"
    question.content_provenance = _original_provenance(
        answer_text=question.answer_text,
        analysis_text=question.analysis_text,
        solution_text=question.solution_text,
    )
    await db.commit()
    return paper, question, sources[0], sources[1], png


async def test_lookup_validates_question_and_filters(client, db_session, monkeypatch, tmp_path):
    paper, question, first_source, second_source, _ = await _make_approved_question(
        db_session, client, monkeypatch, tmp_path,
    )

    with pytest.raises(ValueError, match="未找到有效正式题"):
        await cli.lookup(db_session, uuid.uuid4())

    provisional = Question(
        question_type=QuestionType.subjective,
        stem_text="暂定题",
        content_fingerprint="b" * 64,
        quality_status=QuestionQuality.provisional,
    )
    db_session.add(provisional)
    await db_session.commit()
    with pytest.raises(ValueError, match="未找到有效正式题"):
        await cli.lookup(db_session, provisional.id)

    for kwargs in (
        {"paper_id": paper.id},
        {"source_order": 1},
        {"paper_id": paper.id, "source_order": 0},
        {"paper_id": paper.id, "source_order": 99},
        {"paper_id": uuid.uuid4(), "source_order": 1},
        {"source_id": uuid.uuid4()},
        {"source_id": second_source.id},
        {"paper_id": paper.id, "source_order": 2, "source_id": first_source.id},
    ):
        with pytest.raises(ValueError):
            await cli.lookup(db_session, question.id, **kwargs)


@pytest.mark.parametrize("tamper", ["original", "ai_generated", "human", "hash_mismatch", "missing"])
async def test_lookup_solution_text_requires_valid_original_provenance(
    client, db_session, monkeypatch, tmp_path, tamper,
):
    paper, question, source, _, png = await _make_approved_question(db_session, client, monkeypatch, tmp_path)
    if tamper == "ai_generated":
        question.content_provenance = {
            **question.content_provenance,
            "solution": {"source": "ai_generated", "content_hash": field_content_hash(question.solution_text)},
        }
    elif tamper == "human":
        question.content_provenance = {
            **question.content_provenance,
            "solution": {"source": "human", "content_hash": field_content_hash(question.solution_text)},
        }
    elif tamper == "hash_mismatch":
        question.content_provenance = {
            **question.content_provenance,
            "solution": {"source": "original", "content_hash": "0" * 64},
        }
    elif tamper == "missing":
        provenance = dict(question.content_provenance)
        provenance.pop("solution")
        question.content_provenance = provenance
    await db_session.commit()

    result, image = await cli.lookup(db_session, question.id, image=False)
    assert image is None
    assert result["question_id"] == str(question.id)
    assert result["version"] == question.version
    assert result["text_scope"] == "question"
    assert result["image_status"] == "not_requested"
    assert result["answer_text"] == "原卷答案"
    assert result["analysis_text"] == "原卷分析"
    assert result["solution_text"] == ("原卷解析" if tamper == "original" else None)
    assert result["sources"] == [
        {
            "id": str(source.id),
            "paper_id": str(paper.id),
            "paper_title": paper.paper_title,
            "source_order": 1,
            "question_no": "1",
        }
    ]

    with_image, verified_png = await cli.lookup(
        db_session, question.id, paper_id=paper.id, source_order=1, image=True,
    )
    assert verified_png == png
    assert with_image["image_status"] == "verified"
    assert with_image["image_sha256"] == hashlib.sha256(png).hexdigest()
    assert with_image["text_scope"] == "occurrence"
    assert with_image["solution_text"] == ("原卷解析" if tamper == "original" else None)


async def test_lookup_no_source_and_corrupt_png(client, db_session, monkeypatch, tmp_path):
    from app.config import settings
    from app.utils.errors import BusinessError

    standalone = Question(
        question_type=QuestionType.subjective,
        stem_text="无原图来源正式题",
        answer_text="答案",
        content_fingerprint="c" * 64,
        content_provenance=_original_provenance(answer_text="答案"),
    )
    db_session.add(standalone)
    await db_session.commit()

    result, image = await cli.lookup(db_session, standalone.id, image=True)
    assert image is None
    assert result["sources"] == []
    assert result["image_status"] == "no_source"
    assert result["answer_text"] == "答案"
    assert result["solution_text"] is None

    _, question, source, _, _ = await _make_approved_question(db_session, client, monkeypatch, tmp_path)
    artifact = await db_session.get(ProcessingArtifact, source.artifact_id)
    record = await db_session.get(File, artifact.file_id)
    (settings.STORAGE_ROOT / record.storage_key).unlink()
    with pytest.raises(BusinessError):
        await cli.lookup(db_session, question.id, image=True)


async def test_lookup_multi_source_selection_and_occurrence_scope(client, db_session, monkeypatch, tmp_path):
    question_id = await _shared_question(db_session)
    question = await db_session.get(Question, question_id)
    question.answer_text = "共享题答案"
    question.analysis_text = "共享题分析"
    question.solution_text = "共享题解析"
    question.content_provenance = _original_provenance(
        answer_text=question.answer_text,
        analysis_text=question.analysis_text,
        solution_text=question.solution_text,
    )
    await db_session.commit()

    paper1, rows1, png1 = await _paper(db_session, monkeypatch, tmp_path, index=1)
    await _decide(client, rows1[0], "link-duplicate", question_id=str(question_id))
    await _decide(client, rows1[1], "approve")

    paper2, rows2, png2 = await _paper(db_session, monkeypatch, tmp_path, index=2)
    await _decide(client, rows2[0], "link-duplicate", question_id=str(question_id))
    await _decide(client, rows2[1], "approve")

    # 多来源未指定时：不返回图片，列出全部来源
    multi, image = await cli.lookup(db_session, question_id, image=True)
    assert image is None
    assert multi["image_status"] == "select_source"
    assert multi["text_scope"] == "question"
    assert multi["solution_text"] == "共享题解析"
    assert {s["paper_id"] for s in multi["sources"]} == {str(paper1.id), str(paper2.id)}

    # 按纸卷 + 题序筛选：因题干非该卷建题任务创建，text_scope 为 unverified_occurrence 且文字置空
    filtered, filtered_png = await cli.lookup(
        db_session, question_id, paper_id=paper2.id, source_order=1, image=True,
    )
    assert filtered_png == png2
    assert filtered["text_scope"] == "unverified_occurrence"
    assert filtered["answer_text"] is None
    assert filtered["analysis_text"] is None
    assert filtered["solution_text"] is None
    assert [s["paper_id"] for s in filtered["sources"]] == [str(paper2.id)]

    # 按 source_id 精确指定
    source1_id = uuid.UUID(next(s["id"] for s in multi["sources"] if s["paper_id"] == str(paper1.id)))
    by_source, by_source_png = await cli.lookup(db_session, question_id, source_id=source1_id, image=True)
    assert by_source_png == png1
    assert by_source["image_status"] == "verified"
    assert [s["id"] for s in by_source["sources"]] == [str(source1_id)]


async def test_lookup_single_other_paper_source_with_image_does_not_leak_text(
    client, db_session, monkeypatch, tmp_path,
):
    question_id = await _shared_question(db_session)
    question = await db_session.get(Question, question_id)
    question.answer_text = "独立题答案"
    question.analysis_text = "独立题分析"
    question.solution_text = "独立题解析"
    question.content_provenance = _original_provenance(
        answer_text=question.answer_text,
        analysis_text=question.analysis_text,
        solution_text=question.solution_text,
    )
    await db_session.commit()

    paper, rows, png = await _paper(db_session, monkeypatch, tmp_path, index=1)
    await _decide(client, rows[0], "link-duplicate", question_id=str(question_id))
    await _decide(client, rows[1], "approve")

    without_image, none_png = await cli.lookup(db_session, question_id, image=False)
    assert none_png is None
    assert without_image["text_scope"] == "question"
    assert without_image["solution_text"] == "独立题解析"
    assert [s["paper_id"] for s in without_image["sources"]] == [str(paper.id)]

    # 单 UUID --image 命中唯一他卷原图时，也必须核验文字归属，不得把本题文本混成该卷原文
    with_image, verified_png = await cli.lookup(db_session, question_id, image=True)
    assert verified_png == png
    assert with_image["image_status"] == "verified"
    assert with_image["text_scope"] == "unverified_occurrence"
    assert with_image["answer_text"] is None
    assert with_image["analysis_text"] is None
    assert with_image["solution_text"] is None


async def test_lookup_same_paper_same_job_duplicate_does_not_mix_text(
    client, db_session, monkeypatch, tmp_path,
):
    question_id = await _shared_question(db_session)
    paper, rows, png = await _paper(db_session, monkeypatch, tmp_path, index=1)
    for row in rows:
        await _decide(client, row, "link-duplicate", question_id=str(question_id))
    await db_session.refresh(rows[0])
    rows[0].status = CandidateStatus.approved
    question = await db_session.get(Question, question_id)
    question.created_by_job_id = rows[0].import_job_id
    question.answer_text = "同卷首题答案"
    question.analysis_text = "同卷首题分析"
    question.solution_text = "同卷首题解析"
    question.content_provenance = _original_provenance(
        answer_text=question.answer_text,
        analysis_text=question.analysis_text,
        solution_text=question.solution_text,
    )
    await db_session.commit()

    multi, no_png = await cli.lookup(db_session, question.id, image=True)
    assert no_png is None
    assert multi["image_status"] == "select_source"
    assert [s["source_order"] for s in multi["sources"]] == [1, 2]

    approved_occ, approved_png = await cli.lookup(
        db_session, question.id, paper_id=paper.id, source_order=1, image=True,
    )
    assert approved_png == png
    assert approved_occ["text_scope"] == "occurrence"
    assert approved_occ["answer_text"] == "同卷首题答案"
    assert approved_occ["analysis_text"] == "同卷首题分析"
    assert approved_occ["solution_text"] == "同卷首题解析"

    dup_occ, dup_png = await cli.lookup(
        db_session, question.id, paper_id=paper.id, source_order=2, image=True,
    )
    assert dup_png == png
    assert dup_occ["image_status"] == "verified"
    assert dup_occ["text_scope"] == "unverified_occurrence"
    assert dup_occ["answer_text"] is None
    assert dup_occ["analysis_text"] is None
    assert dup_occ["solution_text"] is None


async def test_lookup_historical_source_without_paper_question(client, db_session, monkeypatch, tmp_path):
    paper, (first, second), png = await _paper(db_session, monkeypatch, tmp_path)
    question_id = await _shared_question(db_session)
    await _decide(client, first, "link-duplicate", question_id=str(question_id))
    await _decide(client, second, "reject", reason="题干不全")
    await db_session.refresh(first)
    job = await db_session.get(ImportJob, first.import_job_id)
    question = await db_session.get(Question, question_id)
    await db_session.run_sync(_finalize_zjw_import, job, paper, {}, [(first, question)], 1)
    await db_session.commit()
    assert await db_session.scalar(text("SELECT id FROM paper_questions LIMIT 1")) is None

    result, image = await cli.lookup(db_session, question_id, paper_id=paper.id, source_order=1, image=True)
    assert image == png
    assert result["text_scope"] == "unverified_occurrence"
    assert result["image_status"] == "verified"


async def test_read_only_enforces_isolation_and_localhost(client, db_session, monkeypatch, tmp_path):
    _, question, _, _, png = await _make_approved_question(db_session, client, monkeypatch, tmp_path)
    assert conftest.TEST_DATABASE_NAME == "questionbank_test"
    monkeypatch.setattr(cli, "AsyncSessionLocal", conftest.TestSessionLocal)

    observed = {}
    real_lookup = cli.lookup

    async def inspect_lookup(db, qid, **kwargs):
        observed["read_only"] = await db.scalar(text("SHOW transaction_read_only"))
        observed["isolation"] = await db.scalar(text("SHOW transaction_isolation"))
        return await real_lookup(db, qid, **kwargs)

    monkeypatch.setattr(cli, "lookup", inspect_lookup)
    result, image = await cli.read_only(question.id, image=True)
    assert observed == {"read_only": "on", "isolation": "repeatable read"}
    assert image == png
    assert result["solution_text"] == "原卷解析"

    class RemoteSession:
        def __init__(self, **_kwargs):
            self.bind = SimpleNamespace(url=SimpleNamespace(host="db.remote.invalid"))

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

    monkeypatch.setattr(cli, "AsyncSessionLocal", RemoteSession)
    with pytest.raises(ValueError, match="只支持本机 MathAgent 题库"):
        await cli.read_only(question.id)


async def test_save_image_and_main_cli(client, db_session, monkeypatch, tmp_path, capsys):
    _, question, _, _, png = await _make_approved_question(db_session, client, monkeypatch, tmp_path)
    runtime_dir = tmp_path / "runtime"
    monkeypatch.setattr(cli, "RUNTIME", runtime_dir)
    monkeypatch.setattr(cli, "AsyncSessionLocal", conftest.TestSessionLocal)

    saved = cli.save_image(png)
    assert saved.parent == runtime_dir / "original-solution-images"
    assert saved.suffix == ".png"
    assert saved.read_bytes() == png
    assert stat.S_IMODE(saved.stat().st_mode) == 0o600
    assert stat.S_IMODE(saved.parent.stat().st_mode) == 0o700

    # 组/其他可写的不安全目录必须被拒绝
    os.chmod(saved.parent, 0o777)
    with pytest.raises(ValueError, match="原图临时目录不安全"):
        cli.save_image(_rgb_png(2))
    os.chmod(saved.parent, 0o700)

    # 非目录（符号链接）也必须被拒绝
    symlink_runtime = tmp_path / "symlink-runtime"
    symlink_runtime.symlink_to(runtime_dir)
    monkeypatch.setattr(cli, "RUNTIME", symlink_runtime)
    with pytest.raises(ValueError, match="原图临时目录不安全"):
        cli.save_image(png)

    monkeypatch.setattr(cli, "RUNTIME", runtime_dir)
    monkeypatch.setattr(cli.sys, "argv", ["read_original_solution", str(question.id), "--image"])
    assert await asyncio.to_thread(cli.main) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["question_id"] == str(question.id)
    assert out["solution_text"] == "原卷解析"
    assert out["image_sha256"] == hashlib.sha256(png).hexdigest()
    assert out["image_path"].startswith(str(runtime_dir))
    saved_cli_path = Path(out["image_path"])
    assert saved_cli_path.read_bytes() == png
    assert stat.S_IMODE(saved_cli_path.stat().st_mode) == 0o600

    monkeypatch.setattr(cli.sys, "argv", ["read_original_solution", str(uuid.uuid4())])
    assert await asyncio.to_thread(cli.main) == 1
    err = json.loads(capsys.readouterr().err)
    assert err["error"] == "未找到有效正式题"

    monkeypatch.setattr(cli.sys, "argv", ["read_original_solution", str(question.id), "--imag"])
    with pytest.raises(SystemExit) as exc:
        await asyncio.to_thread(cli.main)
    assert exc.value.code != 0
