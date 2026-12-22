"""正式入库同题归并（import_identity + publishing）真实数据库回归测试。"""

from __future__ import annotations

from hashlib import sha256
from pathlib import Path
import threading
import uuid

import pytest
from sqlalchemy import select

from app.config import settings
from app.models import (
    CandidateStatus,
    File,
    ImportBatch,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    ImportJobType,
    Paper,
    PaperQuestion,
    ProcessingArtifact,
    Question,
    QuestionCandidate,
    QuestionType,
)
from app.services.questions.import_identity import find_exact_target, lock_import_identity
from app.services.questions.publishing import publish_candidate
from tests.committed_support import (  # noqa: F401
    committed_case as _committed_case,
    committed_module_baseline,
)
from tests.conftest import USER_ID

pytestmark = pytest.mark.usefixtures("committed_case")

def _make_png(size: int) -> bytes:
    import fitz

    doc = fitz.open()
    page = doc.new_page(width=size, height=size)
    data = page.get_pixmap().tobytes("png")
    doc.close()
    return data


_PNG_1 = _make_png(16)
_PNG_2 = _make_png(24)


def _stub_enqueues(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[uuid.UUID]]:
    calls: dict[str, list[uuid.UUID]] = {"processing": [], "textbook": [], "metadata": []}

    from app.services.metadata import import_queue
    from app.services.question_processing import jobs as qp_jobs
    from app.services.textbooks import jobs as tb_jobs

    monkeypatch.setattr(qp_jobs, "enqueue_on_publish_sync", lambda _db, q: calls["processing"].append(q.id))
    monkeypatch.setattr(tb_jobs, "enqueue_on_publish_sync", lambda _db, q: calls["textbook"].append(q.id))
    monkeypatch.setattr(
        import_queue, "enqueue_import_metadata_sync", lambda _db, *, question, job: calls["metadata"].append(question.id)
    )
    return calls


def _seed_paper_and_job(session, *, paper_title: str = "测试卷", subject: str = "math") -> tuple[Paper, ImportJob]:
    batch = ImportBatch(created_by=USER_ID, source="local_upload", input_payload={})
    paper = Paper(paper_title=paper_title, source_provider="local_upload", subject=subject, stage="高一")
    session.add_all([batch, paper])
    session.flush()
    job = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.initial_import,
        status=ImportJobStatus.running,
        current_stage=ImportJobStage.routing,
        stage_inputs={},
        stage_states={},
        stage_outputs={},
    )
    session.add(job)
    session.flush()
    return paper, job


def _add_candidate(
    session,
    job: ImportJob,
    *,
    stem_text: str,
    question_type: QuestionType = QuestionType.subjective,
    options_json: dict | list | None = None,
    answer_text: str | None = "1",
    solution_text: str | None = "解析",
    formulas: dict | None = None,
    figures: list[dict] | None = None,
    fingerprint: str | None = None,
    source_order: int = 1,
) -> QuestionCandidate:
    cand = QuestionCandidate(
        import_job_id=job.id,
        source_order=source_order,
        question_no=str(source_order),
        question_type=question_type,
        stem_text=stem_text,
        options_json=options_json,
        answer_text=answer_text,
        solution_text=solution_text,
        formulas=formulas,
        figures=figures,
        content_fingerprint=fingerprint or uuid.uuid4().hex.ljust(64, "0"),
        status=CandidateStatus.processing,
    )
    session.add(cand)
    session.flush()
    return cand


def _seed_image_figure(
    session,
    root: Path,
    *,
    job_id: uuid.UUID,
    data: bytes,
    role: str = "stem",
    option_label: str | None = None,
    filename: str = "fig.png",
    corrupt_disk: bool = False,
) -> dict[str, str]:
    digest = sha256(data).hexdigest()
    storage_key = f"test-figures/{uuid.uuid4()}-{filename}"
    target = root / storage_key
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"corrupted" if corrupt_disk else data)

    file_row = File(
        storage_key=storage_key,
        original_filename=filename,
        mime_type="image/png",
        size_bytes=len(data),
        sha256=digest,
        file_type="mineru_image",
    )
    session.add(file_row)
    session.flush()
    artifact = ProcessingArtifact(
        import_job_id=job_id,
        file_id=file_row.id,
        stage=ImportJobStage.routing,
        artifact_type="mineru_image",
        artifact_version=str(uuid.uuid4()),
        checksum=digest,
    )
    session.add(artifact)
    session.flush()
    entry: dict[str, str] = {"artifact_id": str(artifact.id), "path": filename, "role": role}
    if option_label is not None:
        entry["option_label"] = option_label
    return entry


def _publish(session, *, paper: Paper, job: ImportJob, candidate: QuestionCandidate):
    return publish_candidate(
        session,
        candidate=candidate,
        paper_id=paper.id,
        job_id=job.id,
        kind="active",
        embedding_version=None,
        copy_embedding=False,
    )


@pytest.mark.parametrize(
    ("label", "base_kwargs", "other_kwargs"),
    [
        (
            "math_symbol",
            dict(stem_text="若 $x<1$，求 $x$ 的范围。"),
            dict(stem_text=r"若 $x\le 1$，求 $x$ 的范围。"),
        ),
        (
            "condition",
            dict(stem_text="已知 $x>0$，求 $x^2$。"),
            dict(stem_text="已知 $x<0$，求 $x^2$。"),
        ),
        (
            "option_order",
            dict(
                stem_text="选出正确项。",
                question_type=QuestionType.choice,
                options_json={"options": [{"label": "A", "text": "1"}, {"label": "B", "text": "2"}]},
                answer_text="A",
            ),
            dict(
                stem_text="选出正确项。",
                question_type=QuestionType.choice,
                options_json={"options": [{"label": "A", "text": "2"}, {"label": "B", "text": "1"}]},
                answer_text="A",
            ),
        ),
        (
            "type_diff",
            dict(
                stem_text="求值：__。",
                question_type=QuestionType.fill_blank,
            ),
            dict(
                stem_text="求值：__。",
                question_type=QuestionType.subjective,
            ),
        ),
        (
            "missing_image",
            dict(stem_text="如图，求三角形面积。"),
            dict(stem_text="如图，求三角形面积。"),
        ),
    ],
)
def test_rejects_merge_despite_same_fingerprint(sync_session_factory, monkeypatch, label, base_kwargs, other_kwargs):
    """相同指纹下，数学符号/条件/选项顺序/题型不同/缺图均不得归并。"""
    _stub_enqueues(monkeypatch)
    same_fp = uuid.uuid4().hex.ljust(64, "a")

    with sync_session_factory() as db:
        p1, j1 = _seed_paper_and_job(db, paper_title=f"卷1-{label}")
        c1 = _add_candidate(db, j1, fingerprint=same_fp, **base_kwargs)
        pub1 = _publish(db, paper=p1, job=j1, candidate=c1)
        assert pub1.created_question is True

        p2, j2 = _seed_paper_and_job(db, paper_title=f"卷2-{label}")
        c2 = _add_candidate(db, j2, fingerprint=same_fp, **other_kwargs)
        pub2 = _publish(db, paper=p2, job=j2, candidate=c2)
        assert pub2.created_question is True, f"{label} should not merge"
        assert pub2.question_id != pub1.question_id
        db.commit()


def test_rejects_merge_when_multiple_main_records_exist(sync_session_factory, monkeypatch):
    """库中已存在多条相同主记录时，存在歧义，拒绝归并并新建主记录。"""
    _stub_enqueues(monkeypatch)
    fp = uuid.uuid4().hex.ljust(64, "b")

    with sync_session_factory() as db:
        _, j0 = _seed_paper_and_job(db, paper_title="历史卷")
        for idx in range(2):
            db.add(
                Question(
                    question_type=QuestionType.subjective,
                    stem_text="已知 $a=1$，求 $a+2$。",
                    answer_text="3",
                    content_fingerprint=fp,
                    subject="math",
                    created_by_job_id=j0.id,
                )
            )
        db.flush()

        p1, j1 = _seed_paper_and_job(db, paper_title="新卷")
        c1 = _add_candidate(db, j1, stem_text="已知 $a=1$，求 $a+2$。", answer_text="3", fingerprint=fp)
        pub = _publish(db, paper=p1, job=j1, candidate=c1)
        assert pub.created_question is True
        mains = db.scalars(select(Question).where(Question.merged_into_id.is_(None))).all()
        assert len(mains) == 3
        assert find_exact_target(db, mains[-1]) is None
        db.commit()


@pytest.mark.parametrize(
    ("left_stem", "right_stem"),
    [
        (r"若 $x=()$，求值。", r"若 $x=$()，求值。"),
        (r"已知 $x + 1$，求值______。", r"已知\(x+1\),求值___"),
        (r"计算 $\dfrac{1}{2}$ 的值。", r"计算 $$\frac{1}{2}$$ 的值"),
    ],
)
def test_merges_only_typography_differences(sync_session_factory, monkeypatch, left_stem, right_stem):
    """不同指纹下，仅排版差异归一化一致时可自动归并。"""
    _stub_enqueues(monkeypatch)
    with sync_session_factory() as db:
        p1, j1 = _seed_paper_and_job(db, paper_title="排版卷1")
        c1 = _add_candidate(db, j1, stem_text=left_stem, fingerprint=uuid.uuid4().hex.ljust(64, "1"))
        pub1 = _publish(db, paper=p1, job=j1, candidate=c1)
        assert pub1.created_question is True

        p2, j2 = _seed_paper_and_job(db, paper_title="排版卷2")
        c2 = _add_candidate(db, j2, stem_text=right_stem, fingerprint=uuid.uuid4().hex.ljust(64, "2"))
        pub2 = _publish(db, paper=p2, job=j2, candidate=c2)
        assert pub2.created_question is False
        assert pub2.question_id == pub1.question_id
        assert pub2.paper_question is not None
        assert pub2.paper_question.question_id == pub1.question_id
        db.commit()


def test_concurrent_reverse_order_papers_first_publish_and_replay(sync_session_factory, monkeypatch):
    """反序两份不同卷并发首发同题：整卷加锁无死锁、主/归档数正确、只派发主记录 AI、保留原解、重放幂等。"""
    calls = _stub_enqueues(monkeypatch)
    stem_1 = "设 $f(x)=x^2+1$，求 $f(2)$。"
    stem_2 = "设 $g(x)=2x-1$，求 $g(3)$。"

    with sync_session_factory() as db:
        pa, ja = _seed_paper_and_job(db, paper_title="正序卷A")
        ca1 = _add_candidate(db, ja, stem_text=stem_1, answer_text="5", solution_text="解法A1", source_order=1)
        ca2 = _add_candidate(db, ja, stem_text=stem_2, answer_text="5", solution_text="解法A2", source_order=2)

        pb, jb = _seed_paper_and_job(db, paper_title="反序卷B")
        cb1 = _add_candidate(db, jb, stem_text=stem_2, answer_text="5", solution_text="解法B2", source_order=1)
        cb2 = _add_candidate(db, jb, stem_text=stem_1, answer_text="5", solution_text="解法B1", source_order=2)

        pa_id, ja_id, ca_ids = pa.id, ja.id, [ca1.id, ca2.id]
        pb_id, jb_id, cb_ids = pb.id, jb.id, [cb1.id, cb2.id]
        db.commit()

    barrier = threading.Barrier(2)
    errors: list[BaseException] = []

    def _worker(paper_id: uuid.UUID, job_id: uuid.UUID, cand_ids: list[uuid.UUID]) -> None:
        try:
            with sync_session_factory() as session:
                paper = session.get(Paper, paper_id)
                job = session.get(ImportJob, job_id)
                cands = [session.get(QuestionCandidate, cid) for cid in cand_ids]
                barrier.wait(timeout=10)
                lock_import_identity(session, cands)
                for cand in cands:
                    _publish(session, paper=paper, job=job, candidate=cand)
                session.commit()
        except BaseException as exc:  # pragma: no cover - 失败时收集并在主线程断言
            errors.append(exc)

    t1 = threading.Thread(target=_worker, args=(pa_id, ja_id, ca_ids))
    t2 = threading.Thread(target=_worker, args=(pb_id, jb_id, cb_ids))
    t1.start()
    t2.start()
    t1.join(timeout=15)
    t2.join(timeout=15)
    assert not t1.is_alive()
    assert not t2.is_alive()
    assert not errors

    with sync_session_factory() as db:
        all_questions = db.scalars(
            select(Question).execution_options(include_merged_questions=True)
        ).all()
        mains = [q for q in all_questions if q.merged_into_id is None]
        archived = [q for q in all_questions if q.merged_into_id is not None]
        assert len(mains) == 2
        assert len(archived) == 2

        main_ids = {q.id for q in mains}
        archived_ids = {q.id for q in archived}
        assert {q.merged_into_id for q in archived} == main_ids
        assert {q.solution_text for q in all_questions} == {"解法A1", "解法A2", "解法B1", "解法B2"}

        pqs_a = db.scalars(select(PaperQuestion).where(PaperQuestion.paper_id == pa_id)).all()
        pqs_b = db.scalars(select(PaperQuestion).where(PaperQuestion.paper_id == pb_id)).all()
        assert len(pqs_a) == 2 and {pq.question_id for pq in pqs_a} == main_ids
        assert len(pqs_b) == 2 and {pq.question_id for pq in pqs_b} == main_ids

        # 三类 AI 任务只派发给 2 条主记录，绝不派发给归档记录。
        for key in ("processing", "textbook", "metadata"):
            assert len(calls[key]) == 2
            assert set(calls[key]) == main_ids
            assert not (set(calls[key]) & archived_ids)

        # 重放幂等：再次发布同一批候选，不新建主记录或归档记录，也不重复派发 AI。
        for paper_id, job_id, cand_ids in [(pa_id, ja_id, ca_ids), (pb_id, jb_id, cb_ids)]:
            paper = db.get(Paper, paper_id)
            job = db.get(ImportJob, job_id)
            for cid in cand_ids:
                cand = db.get(QuestionCandidate, cid)
                replay = _publish(db, paper=paper, job=job, candidate=cand)
                assert replay.created_question is False
                assert replay.question_id in main_ids
        db.commit()

        after_questions = db.scalars(
            select(Question).execution_options(include_merged_questions=True)
        ).all()
        assert len(after_questions) == 4
        for key in ("processing", "textbook", "metadata"):
            assert len(calls[key]) == 2


def test_image_bytes_verification_and_option_only_figure_rejection(sync_session_factory, tmp_path, monkeypatch):
    """用 tmp_path 校验真实题图字节：同字节可合，异字节或磁盘损坏拒合；有'如图'但缺主图只有选项图拒合。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path)
    _stub_enqueues(monkeypatch)

    with sync_session_factory() as db:
        # 1. 真实题图字节相同 -> 可合；字节不同或磁盘损坏 -> 拒合。
        p1, j1 = _seed_paper_and_job(db, paper_title="图卷1")
        f1 = _seed_image_figure(db, tmp_path, job_id=j1.id, data=_PNG_1, filename="stem1.png")
        c1 = _add_candidate(db, j1, stem_text="如图，求 $x$ 的值。", figures=[f1])
        pub1 = _publish(db, paper=p1, job=j1, candidate=c1)
        assert pub1.created_question is True

        p2, j2 = _seed_paper_and_job(db, paper_title="图卷2-同图")
        f2 = _seed_image_figure(db, tmp_path, job_id=j2.id, data=_PNG_1, filename="stem2.png")
        c2 = _add_candidate(db, j2, stem_text="如图，求 $x$ 的值。", figures=[f2])
        pub2 = _publish(db, paper=p2, job=j2, candidate=c2)
        assert pub2.created_question is False
        assert pub2.question_id == pub1.question_id

        p3, j3 = _seed_paper_and_job(db, paper_title="图卷3-异图")
        f3 = _seed_image_figure(db, tmp_path, job_id=j3.id, data=_PNG_2, filename="stem3.png")
        c3 = _add_candidate(db, j3, stem_text="如图，求 $x$ 的值。", figures=[f3])
        pub3 = _publish(db, paper=p3, job=j3, candidate=c3)
        assert pub3.created_question is True
        assert pub3.question_id != pub1.question_id

        p4, j4 = _seed_paper_and_job(db, paper_title="图卷4-坏图")
        f4 = _seed_image_figure(db, tmp_path, job_id=j4.id, data=_PNG_1, filename="stem4.png", corrupt_disk=True)
        c4 = _add_candidate(db, j4, stem_text="如图，求 $x$ 的值。", figures=[f4])
        pub4 = _publish(db, paper=p4, job=j4, candidate=c4)
        assert pub4.created_question is True
        assert pub4.question_id != pub1.question_id

        # 2. 有"如图"但缺独立主图、只有选项图 -> 拒合。
        opts = {"options": [{"label": "A", "text": ""}, {"label": "B", "text": "2"}]}
        p5, j5 = _seed_paper_and_job(db, paper_title="选项图卷1")
        fa5 = _seed_image_figure(db, tmp_path, job_id=j5.id, data=_PNG_1, option_label="A", filename="opt_a1.png")
        c5 = _add_candidate(
            db,
            j5,
            stem_text="如图，选出正确选项。",
            question_type=QuestionType.choice,
            options_json=opts,
            answer_text="A",
            figures=[fa5],
        )
        pub5 = _publish(db, paper=p5, job=j5, candidate=c5)
        assert pub5.created_question is True

        p6, j6 = _seed_paper_and_job(db, paper_title="选项图卷2")
        fa6 = _seed_image_figure(db, tmp_path, job_id=j6.id, data=_PNG_1, option_label="A", filename="opt_a2.png")
        c6 = _add_candidate(
            db,
            j6,
            stem_text="如图，选出正确选项。",
            question_type=QuestionType.choice,
            options_json=opts,
            answer_text="A",
            figures=[fa6],
        )
        pub6 = _publish(db, paper=p6, job=j6, candidate=c6)
        assert pub6.created_question is True
        assert pub6.question_id != pub5.question_id
        db.commit()


def test_archive_rollback_and_retry_leaves_no_dirty_links(sync_session_factory, monkeypatch):
    """归档发布后事务回滚，不留归档题与试卷脏关联；重试发布可干净归并到同一主记录。"""
    calls = _stub_enqueues(monkeypatch)
    stem = "已知 $x+2=5$，求 $x$。"

    with sync_session_factory() as db:
        p1, j1 = _seed_paper_and_job(db, paper_title="主卷")
        c1 = _add_candidate(db, j1, stem_text=stem, answer_text="3", solution_text="主解")
        pub1 = _publish(db, paper=p1, job=j1, candidate=c1)
        assert pub1.created_question is True
        main_id = pub1.question_id

        p2, j2 = _seed_paper_and_job(db, paper_title="回滚卷")
        c2 = _add_candidate(db, j2, stem_text=stem, answer_text="3", solution_text="回滚卷解")
        p2_id, j2_id, c2_id = p2.id, j2.id, c2.id
        db.commit()

    # 第一次尝试归并发布，但在提交前事务回滚。
    with sync_session_factory() as db:
        p2 = db.get(Paper, p2_id)
        j2 = db.get(ImportJob, j2_id)
        c2 = db.get(QuestionCandidate, c2_id)
        pub_aborted = _publish(db, paper=p2, job=j2, candidate=c2)
        assert pub_aborted.created_question is False
        assert pub_aborted.question_id == main_id
        db.rollback()

    # 校验回滚后无归档题、无 p2 试卷关联、候选仍为 processing。
    with sync_session_factory() as db:
        all_questions = db.scalars(select(Question).execution_options(include_merged_questions=True)).all()
        assert [q.id for q in all_questions] == [main_id]
        assert db.scalars(select(PaperQuestion).where(PaperQuestion.paper_id == p2_id)).all() == []
        assert db.get(QuestionCandidate, c2_id).status == CandidateStatus.processing

        # 重试归并发布并提交。
        p2 = db.get(Paper, p2_id)
        j2 = db.get(ImportJob, j2_id)
        c2 = db.get(QuestionCandidate, c2_id)
        pub_retry = _publish(db, paper=p2, job=j2, candidate=c2)
        assert pub_retry.created_question is False
        assert pub_retry.question_id == main_id
        db.commit()

    with sync_session_factory() as db:
        all_questions = db.scalars(select(Question).execution_options(include_merged_questions=True)).all()
        mains = [q for q in all_questions if q.merged_into_id is None]
        archived = [q for q in all_questions if q.merged_into_id is not None]
        assert len(mains) == 1 and mains[0].id == main_id
        assert len(archived) == 1 and archived[0].merged_into_id == main_id
        assert archived[0].solution_text == "回滚卷解"

        pqs_p2 = db.scalars(select(PaperQuestion).where(PaperQuestion.paper_id == p2_id)).all()
        assert len(pqs_p2) == 1 and pqs_p2[0].question_id == main_id
        for key in ("processing", "textbook", "metadata"):
            assert calls[key] == [main_id]


def test_math_ignores_derived_fields_and_preserves_archived_data(sync_session_factory, monkeypatch):
    calls = _stub_enqueues(monkeypatch)
    with sync_session_factory() as db:
        def publish(stem, answer, formula):
            paper, job = _seed_paper_and_job(db)
            candidate = _add_candidate(db, job, stem_text=stem, answer_text=answer, formulas={"items": [formula]})
            return _publish(db, paper=paper, job=job, candidate=candidate)

        first = publish(r"已知 $x^{2}\geq 0$，求值______。", "1", r"$x^{2}\geq 0$")
        alias = publish(r"已知 $x^2≥0$,求值___", "$1$", "x^2≥0")
        assert first.created_question and not alias.created_question
        assert first.question_id == alias.question_id
        assert calls["processing"] == [first.question_id]
        old = db.scalar(select(Question).where(Question.merged_into_id == first.question_id)
                        .execution_options(include_merged_questions=True))
        assert old is not None
        old.formulas = {"items": ["x>0"]}
        db.flush()
        new = publish(r"已知 $x^2\ge 0$，求值___。", "99", "x^2≥0")
        assert not new.created_question and new.question_id == first.question_id
        assert db.get(Question, first.question_id).answer_text == "1"
        copies = db.scalars(select(Question).where(Question.merged_into_id == first.question_id)
                            .execution_options(include_merged_questions=True)).all()
        assert {q.answer_text for q in copies} == {"$1$", "99"}
        assert old.formulas == {"items": ["x>0"]}
        db.commit()


def test_edited_main_cannot_silently_absorb_old_alias(sync_session_factory, monkeypatch):
    _stub_enqueues(monkeypatch)
    with sync_session_factory() as db:
        def publish(stem):
            paper, job = _seed_paper_and_job(db)
            candidate = _add_candidate(db, job, stem_text=stem, answer_text=None, formulas=None)
            return _publish(db, paper=paper, job=job, candidate=candidate)

        first = publish("求 $x>0$ 的解集")
        assert publish("求 $x>0$ 的解集。").question_id == first.question_id
        main = db.get(Question, first.question_id)
        main.stem_text = "求 $x<0$ 的解集"
        db.flush()
        new = publish("求 $x<0$ 的解集")
        assert new.created_question and new.question_id != first.question_id
        db.commit()


def test_explicit_high_school_question_is_not_hidden_by_unknown_stage(sync_session_factory, monkeypatch):
    _stub_enqueues(monkeypatch)
    with sync_session_factory() as db:
        results = []
        for stage in (None, "高中"):
            paper, job = _seed_paper_and_job(db)
            paper.stage = stage
            cand = _add_candidate(db, job, stem_text="已知 $a=2$，求 $2a$。", answer_text="4")
            results.append(_publish(db, paper=paper, job=job, candidate=cand))
        assert results[0].created_question and results[1].created_question
        assert results[0].question_id != results[1].question_id


def test_hspace_blank_shares_import_bucket_and_links_deterministically(sync_session_factory, monkeypatch):
    """\\underline{\\hspace{2em}} 与 ______ 必须落入同一入库分桶与事务锁并确定性关联（Codex H5）。"""
    from app.services.questions.import_identity import _bucket

    _stub_enqueues(monkeypatch)
    stem_tex = r"求函数 $f(x)=x^2+1$ 的最小值 \underline{\hspace{2em}}。"
    stem_line = r"求函数 $f(x)=x^{2}+1$ 的最小值 ______"
    assert _bucket(stem_tex) == _bucket(stem_line)

    with sync_session_factory() as db:
        p1, j1 = _seed_paper_and_job(db, paper_title="填空卷1")
        c1 = _add_candidate(db, j1, stem_text=stem_tex, answer_text=r"\frac{1}{1}")
        pub1 = _publish(db, paper=p1, job=j1, candidate=c1)
        assert pub1.created_question is True

        p2, j2 = _seed_paper_and_job(db, paper_title="填空卷2")
        c2 = _add_candidate(db, j2, stem_text=stem_line, answer_text=r"$\dfrac11$")
        pub2 = _publish(db, paper=p2, job=j2, candidate=c2)
        assert pub2.created_question is False
        assert pub2.question_id == pub1.question_id
        db.commit()


def test_math_ignores_missing_answer_in_both_directions(
    sync_session_factory, monkeypatch
):
    """两种导入顺序都复用唯一题面，主记录与归档各自保存原答解。"""
    _stub_enqueues(monkeypatch)
    stem = "已知等差数列首项为 3，公差为 2，求第 10 项。"

    with sync_session_factory() as db:
        p1, j1 = _seed_paper_and_job(db, paper_title="学生无答卷")
        c1 = _add_candidate(db, j1, stem_text=stem, answer_text=None, solution_text=None)
        pub_blank = _publish(db, paper=p1, job=j1, candidate=c1)
        assert pub_blank.created_question is True

        p2, j2 = _seed_paper_and_job(db, paper_title="教师带答卷")
        c2 = _add_candidate(db, j2, stem_text=stem, answer_text="$21$", solution_text="3+9*2=21")
        pub_ans = _publish(db, paper=p2, job=j2, candidate=c2)
        assert pub_ans.created_question is False
        assert pub_ans.question_id == pub_blank.question_id
        assert db.get(Question, pub_blank.question_id).answer_text is None
        archived = db.scalar(select(Question).where(Question.merged_into_id == pub_blank.question_id)
                             .execution_options(include_merged_questions=True))
        assert (archived.answer_text, archived.solution_text) == ("$21$", "3+9*2=21")

        p3, j3 = _seed_paper_and_job(db, paper_title="模拟卷带答")
        c3 = _add_candidate(db, j3, stem_text=stem, answer_text="21", solution_text="解析2")
        pub_ans2 = _publish(db, paper=p3, job=j3, candidate=c3)
        assert pub_ans2.created_question is False
        assert pub_ans2.question_id == pub_ans.question_id
        db.commit()

    # 独立场景：先入带答案主记录，再入无答案学生卷 -> 直接关联到带答案主记录。
    with sync_session_factory() as db:
        p4, j4 = _seed_paper_and_job(db, paper_title="先答卷")
        c4 = _add_candidate(db, j4, stem_text="求 $2^5$ 的值。", answer_text="32")
        pub4 = _publish(db, paper=p4, job=j4, candidate=c4)
        p5, j5 = _seed_paper_and_job(db, paper_title="后空卷")
        c5 = _add_candidate(db, j5, stem_text="求 $2^5$ 的值。", answer_text=None, solution_text=None)
        pub5 = _publish(db, paper=p5, job=j5, candidate=c5)
        assert pub5.created_question is False
        assert pub5.question_id == pub4.question_id
        db.commit()


def test_batch_lock_prefetch_eliminates_per_question_lock_and_bucket_queries(sync_session_factory, monkeypatch):
    """整卷 lock_import_identity 预取后，逐题 publish_candidate 不再重复发 advisory lock 与分桶查询。"""
    from sqlalchemy import event

    _stub_enqueues(monkeypatch)
    with sync_session_factory() as db:
        p1, j1 = _seed_paper_and_job(db, paper_title="底库卷")
        for idx in range(1, 6):
            c = _add_candidate(db, j1, stem_text=f"计算 ${idx}^2+{idx}$ 的值。", answer_text=str(idx * idx + idx), source_order=idx)
            _publish(db, paper=p1, job=j1, candidate=c)
        db.commit()

        p2, j2 = _seed_paper_and_job(db, paper_title="批量导入卷")
        cands = [
            _add_candidate(
                db,
                j2,
                stem_text=f"计算 ${idx}^2+{idx}$ 的值。" if idx <= 5 else f"新题编号 {idx}：求 ${idx}+1$。",
                answer_text=str(idx * idx + idx) if idx <= 5 else str(idx + 1),
                source_order=idx,
            )
            for idx in range(1, 11)
        ]
        db.commit()

        sql_log: list[str] = []

        def _capture(_conn, _cursor, statement, _params, _ctx, _many):
            sql_log.append(statement)

        event.listen(db.bind, "before_cursor_execute", _capture)
        try:
            lock_import_identity(db, cands)
            advisory_after_lock = sum("pg_advisory_xact_lock" in s for s in sql_log)
            bucket_after_lock = sum("regexp_replace" in s for s in sql_log)
            assert advisory_after_lock == 1
            assert bucket_after_lock == 1

            linked = 0
            for c in cands:
                with db.begin_nested():
                    pub = _publish(db, paper=p2, job=j2, candidate=c)
                if not pub.created_question:
                    linked += 1
            assert linked == 5
            # 10 题在 SAVEPOINT 内逐个发布期间不再重复发 advisory lock，也不再按单题查分桶！
            assert sum("pg_advisory_xact_lock" in s for s in sql_log) == 1
            assert sum("regexp_replace" in s for s in sql_log) == 1

            # 内部 SAVEPOINT 回滚后，事务级上下文必须自动失效，后续单题重新安全加锁。
            try:
                with db.begin_nested():
                    extra = _add_candidate(db, j2, stem_text="回滚测试题：求 $99+1$。", answer_text="100", source_order=99)
                    lock_import_identity(db, [extra])
                    raise RuntimeError("trigger savepoint rollback")
            except RuntimeError:
                pass
            before_relock = sum("pg_advisory_xact_lock" in s for s in sql_log)
            lock_import_identity(db, [cands[0]])
            assert sum("pg_advisory_xact_lock" in s for s in sql_log) == before_relock + 1
        finally:
            event.remove(db.bind, "before_cursor_execute", _capture)
        db.commit()


def test_python_and_postgresql_bucket_parity_for_unicode_whitespace(sync_session_factory):
    """Python _bucket 与 PostgreSQL COLLATE C 表达式对全角空格/NBSP/制表符分桶必须 100% 一致（Codex M-02）。"""
    from sqlalchemy import text
    from app.services.questions.import_identity import _BUCKET_SQL_EXPR, bucket_md5

    samples = [
        r"求值 \underline{\hspace{2em}}",
        "求值 \\hspace\u3000{2em}",
        "求值 \\hspace\u00a0{2em}",
        "求值 \\hspace\t\n{2em}",
        "求值 \\kern\u30001.5em",
        "求值 ______",
    ]
    with sync_session_factory() as db:
        digests = set()
        for sample in samples:
            py_digest = bucket_md5(sample)
            pg_digest = db.execute(
                text("SELECT " + _BUCKET_SQL_EXPR.replace("questions.stem_text", "CAST(:s AS text)")),
                {"s": sample},
            ).scalar_one()
            assert py_digest == pg_digest
            digests.add(py_digest)
        assert len(digests) == 1


def test_contingent_choice_answer_does_not_change_math_identity(sync_session_factory, monkeypatch):
    """选择题的答案是否存在分歧不影响题面身份。"""
    _stub_enqueues(monkeypatch)
    opts = {"options": ["A. 选项1", "B. 选项2", "C. 选项3", "D. 选项4"]}
    stem = "“$a、b、c$成等比数列”是“$b=\\sqrt{ac}$”的（　　）"
    contingent_ans = "D（按所录无非零前提）；若原题另有限定 $abc\\ne0$，则为 B。"

    with sync_session_factory() as db:
        p1, j1 = _seed_paper_and_job(db, paper_title="原卷")
        c1 = _add_candidate(
            db, j1, question_type=QuestionType.choice, stem_text=stem, options_json=opts, answer_text=contingent_ans, source_order=1
        )
        pub1 = _publish(db, paper=p1, job=j1, candidate=c1)
        assert pub1.created_question is True
        db.commit()

        p2, j2 = _seed_paper_and_job(db, paper_title="无答案卷")
        c_blank = _add_candidate(
            db, j2, question_type=QuestionType.choice, stem_text=stem, options_json=opts, answer_text=None, source_order=1
        )
        pub_blank = _publish(db, paper=p2, job=j2, candidate=c_blank)
        assert pub_blank.created_question is False and pub_blank.question_id == pub1.question_id
        db.commit()

        p3, j3 = _seed_paper_and_job(db, paper_title="同分叉答案卷")
        c_same = _add_candidate(
            db, j3, question_type=QuestionType.choice, stem_text=stem, options_json=opts, answer_text=contingent_ans, source_order=1
        )
        pub_same = _publish(db, paper=p3, job=j3, candidate=c_same)
        assert pub_same.created_question is False and pub_same.question_id == pub1.question_id
        db.commit()


def test_batch_detects_drift_and_rolls_back_all_links(sync_session_factory, tmp_path, monkeypatch):
    from app.models import PaperQuestion
    from scripts import merge_questions as merge

    with sync_session_factory() as db:
        paper, job = _seed_paper_and_job(db)
        job.status = ImportJobStatus.succeeded

        def add(number):
            q = Question(question_type=QuestionType.subjective, stem_text="已知 $x^2≥0$，求值。",
                         content_fingerprint=uuid.uuid4().hex.ljust(64, "0"), subject="math", created_by_job_id=job.id)
            db.add(q)
            db.flush()
            db.add(PaperQuestion(question_id=q.id, paper_id=paper.id, source_order=number, linked_by_job_id=job.id))
            db.flush()
            return q.id

        keep, old = add(1), add(2)
        db.commit()
        rows, stages, _, _ = merge.plan(db)
        pairs = merge.mappings(stages)
        assert [(p["old_id"], p["final_id"]) for p in pairs] == [(old, keep)]
        db.commit()
        add(3)
        with pytest.raises(RuntimeError, match="同组新增"):
            merge.revalidate(db, rows, {keep, old})
        db.rollback()
        occurrence = db.scalar(select(PaperQuestion).where(PaperQuestion.question_id == old))
        occurrence.question_no = "变动"
        db.flush()
        with pytest.raises(RuntimeError, match="引用已改变"):
            merge.revalidate(db, rows, {keep, old})
        db.rollback()

        def fail_revision(*args):
            raise RuntimeError("回滚验证")

        monkeypatch.setattr(merge, "bump_question_corpus_revision", fail_revision)
        with pytest.raises(RuntimeError, match="回滚验证"), db.begin():
            merge.apply_plan(db, rows, pairs, tmp_path, str(uuid.uuid4()))
        assert db.get(Question, old).merged_into_id is None
        assert set(db.scalars(select(PaperQuestion.question_id))) == {keep, old}


def test_semantic_bucket_index_covers_rewrites(sync_session_factory):
    from sqlalchemy import text
    from app.services.questions.import_identity import _SEMANTIC_BUCKET_SQL_EXPR, semantic_bucket_md5

    groups = [
        ("已知 $2x+1=5$，求 $x$。", "若 $x=2$，试求 $x$ 的值。"),
        ("有3个球，用掉2个，还有几个球？", "有3个球，用掉2个，还剩几个？"),
        (r"$\sqrt{8}$", r"$2\sqrt{2}$"),
    ]
    with sync_session_factory() as db:
        assert db.scalar(text("SELECT to_regclass('idx_questions_import_semantic_bucket') IS NOT NULL"))
        expr = _SEMANTIC_BUCKET_SQL_EXPR.replace("questions.stem_text", "CAST(:s AS text)")
        for group in groups:
            for stem in group:
                digest = db.scalar(text("SELECT " + expr), {"s": stem})
                assert digest == semantic_bucket_md5(stem) == semantic_bucket_md5(group[0])


def test_math_option_images_always_skip_automatic_merge(sync_session_factory, tmp_path, monkeypatch):
    _stub_enqueues(monkeypatch)
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path)
    with sync_session_factory() as db:
        def publish(data):
            paper, job = _seed_paper_and_job(db)
            fig = _seed_image_figure(db, tmp_path, job_id=job.id, data=data, option_label="A")
            cand = _add_candidate(
                db, job, stem_text="请选择正确的函数图像。", question_type=QuestionType.choice,
                options_json={"options": [{"label": "A", "text": ""}, {"label": "B", "text": "不存在"}]},
                figures=[fig],
            )
            return _publish(db, paper=paper, job=job, candidate=cand)

        original, copy, different = publish(_PNG_1), publish(_PNG_1), publish(_PNG_2)
        assert original.created_question and copy.created_question and different.created_question
        assert len({original.question_id, copy.question_id, different.question_id}) == 3


def test_english_batch_does_not_lock_math_semantic_bucket(sync_session_factory):
    from app.services.questions.import_identity import _get_ctx, _lock_key_for_bucket

    with sync_session_factory() as db:
        _, job = _seed_paper_and_job(db, subject="english")
        candidates = [_add_candidate(db, job, stem_text=f"Choose item {i}.", source_order=i) for i in (1, 2)]
        lock_import_identity(db, candidates)
        assert _get_ctx(db).locked_keys == {_lock_key_for_bucket("1"), _lock_key_for_bucket("2")}


def _marked_png(*, transparent=False, mark=b"\x00\x00\x00", width=64, height=64):
    """同一可见笔画的 RGB/RGBA 两种编码，支持改变一个像素或画布尺寸。"""
    import struct
    import zlib

    def chunk(name, data):
        return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))

    white = bytes(4) if transparent else b"\xff" * 3
    ink = mark + (b"\xff" if transparent else b"")
    rows = [b"\0" + white * width] * height
    rows[2] = b"\0" + white * 2 + ink + white * (width - 3)
    rows[4] = b"\0" + (bytes(3) + (b"\xff" if transparent else b"")) * width
    header = struct.pack(">IIBBBBB", width, height, 8, 6 if transparent else 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(b"".join(rows))) + chunk(b"IEND", b""))


def test_math_pixel_identity_conserves_sources_and_small_changes(sync_session_factory, tmp_path, monkeypatch):
    _stub_enqueues(monkeypatch)
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path)
    with sync_session_factory() as db:
        def publish(*images):
            paper, job = _seed_paper_and_job(db)
            figures = [_seed_image_figure(db, tmp_path, job_id=job.id, data=image, filename=f"{i}.png")
                       for i, image in enumerate(images)]
            cand = _add_candidate(db, job, stem_text="求区间内函数的零点个数。", figures=figures)
            return _publish(db, paper=paper, job=job, candidate=cand), figures

        a = _marked_png()
        b = _marked_png(transparent=True)
        c = _marked_png(mark=b"\xff\x00\x00")
        assert a != b
        root, orig = publish(a)
        copy, stored = publish(b)
        assert root.created_question and not copy.created_question and root.question_id == copy.question_id
        assert db.get(Question, root.question_id).figures == orig
        alias = db.scalar(select(Question).where(Question.merged_into_id == root.question_id)
                          .execution_options(include_merged_questions=True))
        assert alias.figures == stored
        assert publish(c)[0].created_question
        assert publish(_marked_png(width=32, height=128))[0].created_question
        assert publish(a, c)[0].created_question
        assert publish(c, a)[0].created_question
        assert publish(a, _marked_png(width=9, height=17))[0].created_question
        assert publish()[0].created_question
        assert not publish(b, c)[0].created_question
        db.commit()


def test_non_math_retains_original_file_signatures(sync_session_factory, tmp_path, monkeypatch):
    from app.services.questions.import_identity import verify_question_images

    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path)
    with sync_session_factory() as db:
        _, job = _seed_paper_and_job(db, subject="english")
        for transparent in (False, True):
            raw = _marked_png(transparent=transparent)
            fig = _seed_image_figure(db, tmp_path, job_id=job.id, data=raw, option_label="A")
            q = Question(subject="english", created_by_job_id=job.id, figures=[fig])
            assert verify_question_images(db, q) == (("A", sha256(raw).hexdigest()),)


def test_math_alias_with_changed_mark_blocks_new_merge(sync_session_factory, tmp_path, monkeypatch):
    from app.services.questions.figure_references import replace_question_figure_references_sync

    _stub_enqueues(monkeypatch)
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path)
    with sync_session_factory() as db:
        def publish():
            paper, job = _seed_paper_and_job(db)
            fig = _seed_image_figure(db, tmp_path, job_id=job.id, data=_marked_png())
            c = _add_candidate(db, job, stem_text="如图，判断零点个数。", figures=[fig])
            return _publish(db, paper=paper, job=job, candidate=c)

        root = publish()
        assert publish().question_id == root.question_id
        db.commit()
        alias = db.scalar(select(Question).where(Question.merged_into_id == root.question_id)
                          .execution_options(include_merged_questions=True))
        changed = _seed_image_figure(db, tmp_path, job_id=alias.created_by_job_id,
                                     data=_marked_png(mark=b"\xff\xff\xff"))
        alias.figures = [changed]
        replace_question_figure_references_sync(db, question_id=alias.id, figures=alias.figures)
        db.commit()
        assert publish().created_question


@pytest.mark.parametrize("kind", ["formula_asset", "question_render"])
def test_metadata_kind_alone_cannot_hide_math_conditions(sync_session_factory, tmp_path, monkeypatch, kind):
    _stub_enqueues(monkeypatch)
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path)
    with sync_session_factory() as db:
        def publish(data):
            paper, job = _seed_paper_and_job(db)
            figures = []
            if data:
                fig = _seed_image_figure(db, tmp_path, job_id=job.id, data=data)
                artifact = db.get(ProcessingArtifact, uuid.UUID(fig["artifact_id"]))
                artifact.artifact_metadata = {"kind": kind}
                figures.append(fig)
            candidate = _add_candidate(db, job, stem_text="求参数的范围。", figures=figures)
            return _publish(db, paper=paper, job=job, candidate=candidate)

        assert publish(_marked_png()).created_question
        assert publish(_marked_png(mark=b"\xff\xff\xff")).created_question
        assert publish(None).created_question


def test_local_pixel_changes_are_diagnostic_only():
    from app.services.questions.figure_identity import figure_block_difference, math_image_fingerprint

    a = math_image_fingerprint(_marked_png())
    b = math_image_fingerprint(_marked_png(transparent=True))
    c = math_image_fingerprint(_marked_png(mark=b"\xff\x00\x00"))
    assert a and b and c
    assert a.digest == b.digest != c.digest
    assert figure_block_difference([a], [c]) == {"differing_blocks": 1, "total_blocks": 64}
    assert figure_block_difference([a], [b]) == {"differing_blocks": 0, "total_blocks": 64}
    assert figure_block_difference([a], [math_image_fingerprint(_marked_png(height=63))]) is None


@pytest.mark.parametrize("tag", [b"acTL", b"eXIf"])
def test_animation_and_orientation_are_not_flattened(tag):
    import struct
    import zlib

    from app.services.questions.figure_identity import math_image_fingerprint

    raw = _marked_png()
    body = struct.pack(">II", 2, 0)
    chunk = struct.pack(">I", len(body)) + tag + body + struct.pack(">I", zlib.crc32(tag + body))
    assert math_image_fingerprint(raw[:33] + chunk + raw[33:]) is None


@pytest.mark.parametrize("color_type", [2, 3, 6])
def test_oversized_math_png_is_not_reusable(sync_session_factory, tmp_path, monkeypatch, color_type):
    import struct
    import zlib

    from app.services.questions.import_identity import verify_question_images

    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path)
    raw = _marked_png()
    header = b"IHDR" + struct.pack(">IIBBBBB", 5000, 5000, 8, color_type, 0, 0, 0)
    damaged = raw[:12] + header + struct.pack(">I", zlib.crc32(header)) + raw[33:]
    with sync_session_factory() as db:
        _, job = _seed_paper_and_job(db)
        fig = _seed_image_figure(db, tmp_path, job_id=job.id, data=damaged)
        q = Question(subject="math", created_by_job_id=job.id, figures=[fig])
        assert verify_question_images(db, q) is None


def _write_count_proof(db, first, second):
    from app.models import ReviewedFigurePairProof
    from app.services.questions import import_identity as identity

    (a, short), (b, long) = sorted(
        [(q, identity._key(db, q)) for q in (first, second)], key=lambda item: len(item[1][-1])
    )
    proof = ReviewedFigurePairProof(
        digest=identity.reviewed_figure_pair_digest(short, short[-1], long[-1]),
        short_question_id=a.id, long_question_id=b.id,
        short_figure_count=len(short[-1]), long_figure_count=len(long[-1]),
        identity_version=identity.IDENTITY_VERSION, figure_version=identity.FIGURE_IDENTITY_VERSION,
        source="test",
    )
    db.add(proof)
    db.flush()
    return proof


def _published_variant(db, tmp_path, count, stem="求函数的零点个数。"):
    paper, job = _seed_paper_and_job(db)
    figures = [_seed_image_figure(db, tmp_path, job_id=job.id, data=_marked_png(width=20 + i),
                                  filename=f"{i}.png") for i in range(count)]
    cand = _add_candidate(db, job, stem_text=stem, figures=figures or None)
    result = _publish(db, paper=paper, job=job, candidate=cand)
    assert result.created_question
    return db.get(Question, result.question_id)


def test_reviewed_counts_scoped_to_group_versions_and_transaction(sync_session_factory, tmp_path, monkeypatch):
    from app.models import ReviewedFigurePairProof
    from app.services.questions import import_identity as identity

    _stub_enqueues(monkeypatch)
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path)
    with sync_session_factory() as db:
        root = _published_variant(db, tmp_path, 2)
        alias = Question(subject=root.subject, question_type=root.question_type, stem_text=root.stem_text,
                         content_fingerprint="a" * 64, created_by_job_id=root.created_by_job_id)
        db.add(alias)
        other = _published_variant(db, tmp_path, 2, "不同题面")
        other.stem_text = root.stem_text
        alias.merged_into_id = root.id
        db.flush()
        left, right = identity._key(db, alias), identity._key(db, root)
        assert identity._key(db, other) == right
        proof_id = _write_count_proof(db, alias, root).id
        db.commit()

        def matches(target, key=right):
            return identity.deterministic_keys_match(db, identity._get_ctx(db), key, left, root_id=target.id)

        assert matches(root)
        assert not matches(other)
        assert not matches(root, (*right[:-1], right[-1][::-1]))
        assert not matches(root, (*right[:-1], right[-1][:1]))
        assert not matches(root, (*right[:2], ("乙",), *right[3:]))
        for version in ("IDENTITY_VERSION", "FIGURE_IDENTITY_VERSION"):
            with monkeypatch.context() as patch:
                patch.setattr(identity, version, "future")
                assert not matches(root)
        with pytest.raises(ValueError):
            identity.reviewed_figure_pair_digest(left, (), (("A", "a" * 64),))
        with pytest.raises(ValueError):
            identity.reviewed_figure_pair_digest(left, (), ())
        alias.merged_into_id = None
        db.flush()
        # 模拟初筛后重新加锁发现别名已撤销，不能沿用本事务缓存的阳性结果。
        assert not identity.deterministic_group_compatible(
            db, question=alias, cand_key=left, target=root, aliases=[], ctx=identity._get_ctx(db),
            fig_map=identity.batch_load_figure_rows(db, [root.id]),
        )
        db.commit()
        assert not matches(root)
        assert db.scalar(select(ReviewedFigurePairProof.id)) == proof_id
        db.delete(alias)
        db.commit()
        assert db.scalar(select(ReviewedFigurePairProof.id)) is None


@pytest.mark.parametrize("same_job", [False, True])
def test_count_proof_cannot_chain_through_an_alias(sync_session_factory, tmp_path, monkeypatch, same_job):
    _stub_enqueues(monkeypatch)
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path)
    with sync_session_factory() as db:
        def make(count, prior=None):
            paper, job = (prior["paper"], prior["job"]) if prior else _seed_paper_and_job(db)
            figures = [_seed_image_figure(db, tmp_path, job_id=job.id, data=_marked_png(width=20 + i),
                                          filename=f"{i}.png") for i in range(count)]
            cand = _add_candidate(db, job, stem_text="求函数的零点个数。", figures=figures or None,
                                  source_order=2 if prior else 1)
            return dict(paper=paper, job=job, candidate=cand)

        root = make(1)
        empty = make(0)
        extra = make(2, empty if same_job else None)
        target = _publish(db, **root)
        main = db.get(Question, target.question_id)
        historical = _published_variant(db, tmp_path, 0)
        historical.merged_into_id = main.id
        _write_count_proof(db, main, historical)
        db.commit()
        assert _publish(db, **empty).question_id == target.question_id
        third = _published_variant(db, tmp_path, 2, "另一道题")
        third.stem_text = main.stem_text
        third.merged_into_id = main.id
        _write_count_proof(db, main, third)
        if not same_job:
            db.commit()
        assert _publish(db, **extra).created_question


def test_archive_issues_all_direct_pairs_and_skips_unmapped(sync_session_factory, tmp_path, monkeypatch):
    import json

    from app.models import ReviewedFigurePairProof
    from app.services.questions import import_identity as identity
    from scripts.build_reviewed_figure_pairs import build

    _stub_enqueues(monkeypatch)
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path)
    with sync_session_factory() as db:
        zero, root, two = [_published_variant(db, tmp_path, n) for n in range(3)]
        zero.merged_into_id = two.merged_into_id = root.id
        db.flush()
        members = [zero, root, two]
        refs = identity.batch_load_figure_rows(db, [q.id for q in members])
        figures = {str(q.question_number): [[r.option_label, r.sha256] for r in refs[q.id]] for q in members}
        figures["999999999"] = []
        pairs = [dict(stage=1, old_id=str(q.id), old_no=q.question_number,
                      final_id=str(root.id), new_id=str(root.id),
                      final_no=root.question_number, new_no=root.question_number) for q in (zero, two)]
        archive = tmp_path / "strict-test"
        (archive / "live-strict").mkdir(parents=True)
        checksums = {}

        def write(name, data):
            raw = json.dumps(data).encode()
            (archive / name).write_bytes(raw)
            checksums[name] = sha256(raw).hexdigest()

        write("live-strict/pairs.json", pairs)
        write("live-strict/rollback.json", dict(
            tier="strict", pairs_sha256=checksums["live-strict/pairs.json"],
            state={"versions": {str(q.id): q.version for q in members}},
        ))
        def write_figures(record):
            write("figures.json", [dict(same=True, figures=record)])
            (archive / "SHA256SUMS").write_text("".join(f"{v}  ./{k}\n" for k, v in checksums.items()))

        db.commit()
        # 三道归档题图数相同时，连数据库会话都不需要。
        write_figures({str(q.question_number): figures[str(root.question_number)] for q in members})
        assert build(None, archive, apply=True) == (0, 0, {"图数相同": 3})

        skipped = {"图数相同": 1, "未参与严格归并": 2}
        stale = {**skipped, "归档后版本或核图记录已变更": 2}
        write_figures({**figures, str(root.question_number): [[None, "f" * 64]]})
        assert build(db, archive) == (1, 0, stale)
        write_figures(figures)
        with db.begin_nested() as savepoint:
            zero.version += 1
            db.flush()
            assert build(db, archive, apply=True) == (1, 0, stale)
            proof = db.scalars(select(ReviewedFigurePairProof)).one()
            assert (proof.short_question_id, proof.long_question_id) == (root.id, two.id)
            savepoint.rollback()

        assert build(db, archive) == (3, 0, skipped)
        assert db.scalar(select(ReviewedFigurePairProof.id)) is None
        assert build(db, archive, apply=True) == (3, 0, skipped)
        db.commit()
        assert build(db, archive, apply=True) == (0, 3, skipped)
        proofs = db.scalars(select(ReviewedFigurePairProof)).all()
        assert {(p.short_question_id, p.long_question_id) for p in proofs} == {
            (zero.id, root.id), (zero.id, two.id), (root.id, two.id),
        }
        assert all(p.source == archive.name for p in proofs)

        def compatible():
            return identity.deterministic_group_compatible(
                db, question=zero, cand_key=identity._key(db, zero), target=root,
                aliases=[zero, two], ctx=identity._get_ctx(db), fig_map=refs,
            )

        assert compatible()
        db.commit()
        for proof in proofs:
            with db.begin_nested() as savepoint:
                db.delete(proof)
                db.flush()
                assert not compatible()
                savepoint.rollback()
        assert compatible()
        (archive / "figures.json").write_text("[]")
        with pytest.raises(ValueError, match="归档校验失败"):
            build(db, archive)
