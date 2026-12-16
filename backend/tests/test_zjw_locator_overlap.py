"""隔离库与确定性屏障：新解析版的末批重叠、检查点及重领。"""

from copy import deepcopy
import json
from threading import Event
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.models import File, ImportJob, ImportJobStage, ImportJobStatus, ProcessingArtifact, QuestionCandidate
from app.pipeline.mineru_client import MinerUClient
from app.services.imports.ai_review_transcription_v7 import TRANSCRIPTION_V7_SCHEMA
from app.services.zjw import question_llm as pipeline
from app.services.zjw import solution_mineru
from tests.test_ai_review_config import _inputs
from tests.test_zjw_solution_batches import _record, _setup, db as db  # noqa: F401
from tests.test_zjw_solution_figure_detection import _response


def _parallel(db, monkeypatch, *, count=3):
    job, calls, run = _setup(db, monkeypatch, count=count)
    contract = _inputs("zjw-question-llm-v1")
    contract["ai_review"].update(
        response_schema=TRANSCRIPTION_V7_SCHEMA,
        secondary_review=None, secondary_review_skip_reason="secondary_review_unconfigured",
    )
    job.stage_inputs = {**job.stage_inputs, **contract, "zjw_locator_overlap_policy": "zjw-overlap-v1"}
    db.commit()
    monkeypatch.setenv("ZJW_EXTRACT_MAX_CONCURRENCY", "2")
    model = SimpleNamespace(
        api_url="https://offline.invalid", api_key="never-used", model_name="fixture",
        max_output_tokens=1000, api_path="/chat/completions", timeout_seconds=600,
        api_style="chat_completions", custom_headers={},
    )
    monkeypatch.setattr(pipeline, "load_frozen_model", lambda *_a, **_kw: model)
    uploaded = Event()
    submit = MinerUClient.submit_file

    async def upload(self, *args, **kwargs):
        try:
            return await submit(self, *args, **kwargs)
        finally:
            uploaded.set()

    async def chat(**kwargs):
        prompt = kwargs["messages"][0]["content"][0]["text"]
        [key] = [line.removeprefix("question_key: ") for line in prompt.splitlines() if line.startswith("question_key: ")]
        calls["extract"].append(key)
        if key == f"q{count:04d}":
            assert uploaded.wait(5), "若定位未在末题返回前启动，此断言失败"
        raw = {**_response(), "question_key": key, "question_no": str(int(key[1:]))}
        return {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(raw)}}]}

    monkeypatch.setattr(MinerUClient, "submit_file", upload)
    monkeypatch.setattr(pipeline, "get_model_http_gateway", lambda: SimpleNamespace(chat=chat))
    return job, calls, run, uploaded


def test_last_wave_seals_before_upload_and_saves_while_polling(db, monkeypatch, sync_session_factory):
    job, calls, run, _ = _parallel(db, monkeypatch)
    job_id = job.id
    saved = Event()
    save_question = pipeline._save_question
    submit = MinerUClient.submit_file
    poll = MinerUClient.poll_result
    captured = {}

    def save(*args, **kwargs):
        save_question(*args, **kwargs)
        if args[3] == "q0003":
            saved.set()

    async def observe_submit(self, *args, **kwargs):
        with sync_session_factory() as peer:
            current = peer.get(ImportJob, job_id, with_for_update=True)
            assert _record(current)["status"] == "reserved"
            assert "q0003" not in current.stage_outputs["zjw_questions"]["questions"]
            for artifact in peer.scalars(select(ProcessingArtifact).where(
                ProcessingArtifact.import_job_id == job_id, ProcessingArtifact.artifact_type == "zjw_question_image",
            )):
                if artifact.artifact_metadata["part_id"] == "answer":
                    captured[artifact.artifact_metadata["question_key"]] = str(artifact.id)
        return await submit(self, *args, **kwargs)

    async def observe_poll(self, *args, **kwargs):
        assert saved.wait(5), "定位轮询期间主线程必须能提交转写"
        return await poll(self, *args, **kwargs)

    monkeypatch.setattr(pipeline, "_save_question", save)
    monkeypatch.setattr(MinerUClient, "submit_file", observe_submit)
    monkeypatch.setattr(MinerUClient, "poll_result", observe_poll)
    run(concurrent=True)
    assert job.current_stage is ImportJobStage.embedding, job.error_detail
    assert calls["submit"] == [3] and len(calls["poll"]) == 1
    assert sorted(calls["extract"]) == ["q0001", "q0002", "q0003"]
    questions = job.stage_outputs["zjw_questions"]["questions"]
    assert {k: v["bundle"]["parts"][1]["image_artifact_id"] for k, v in questions.items()} == captured
    assert len(list(db.scalars(select(File).where(File.file_type == "zjw_question_image",
                                                  File.original_filename.like("%answer%"))))) == 3


@pytest.mark.parametrize("phase", ["unknown", "submitted", "changed"])
def test_overlap_recovery_preserves_receipt_and_never_repacks(db, monkeypatch, phase):
    job, calls, run, uploaded = _parallel(db, monkeypatch, count=2)

    async def interrupted(self, *args, **kwargs):
        uploaded.set()
        raise TimeoutError()

    with monkeypatch.context() as patch:
        patch.setattr(MinerUClient, "submit_file" if phase == "unknown" else "poll_result", interrupted)
        run(concurrent=True)
    assert job.status is ImportJobStatus.failed
    assert job.error_code == ("ZJW_MINERU_SUBMIT_UNKNOWN" if phase == "unknown" else "ZJW_MINERU_POLL_FAILED")
    assert len(job.stage_outputs["zjw_questions"]["questions"]) == 2
    if phase == "changed":
        outputs = deepcopy(job.stage_outputs)
        [record] = outputs["zjw_questions"]["solution_batches"].values()
        record["pages"][0]["image_sha256"] = "a" * 64
        job.stage_outputs = outputs
        db.commit()
    monkeypatch.setattr(solution_mineru, "write_batch", lambda *_: pytest.fail("不得重打包"))
    job.status = ImportJobStatus.queued
    db.commit()
    run(concurrent=True)
    assert len(calls["extract"]) == 2
    if phase == "submitted":
        assert job.current_stage is ImportJobStage.embedding, job.error_detail
        assert _record(job)["poll_count"] == 2 and calls["poll"] == ["offline-mineru-fixture"]
        assert calls["submit"] == [2]
    else:
        assert job.status is ImportJobStatus.failed
        assert job.error_code == ("ZJW_MINERU_SUBMIT_UNKNOWN" if phase == "unknown" else "ZJW_MINERU_BATCH_CHANGED")
        assert not calls["poll"]
        assert calls["submit"] == ([] if phase == "unknown" else [2])
        assert db.scalar(select(QuestionCandidate.id)) is None


@pytest.mark.parametrize("cancel", [False, True])
def test_overlap_rejects_late_result(db, monkeypatch, sync_session_factory, cancel):
    job, calls, run, _ = _parallel(db, monkeypatch)
    job_id = job.id
    poll = MinerUClient.poll_result

    async def lose_lease(self, *args, **kwargs):
        result = await poll(self, *args, **kwargs)
        with sync_session_factory() as peer:
            row = peer.get(ImportJob, job_id, with_for_update=True)
            if cancel:
                row.cancel_requested = True
            else:
                states = deepcopy(row.stage_states)
                states["extracting_questions"]["attempt_token"] = "new-owner"
                row.stage_states = states
            peer.commit()
        return result

    monkeypatch.setattr(MinerUClient, "poll_result", lose_lease)
    run(concurrent=True)
    assert len(calls["poll"]) == 1
    assert job.status == (ImportJobStatus.cancelled if cancel else ImportJobStatus.running)
    assert _record(job)["status"] == "submitted" and not _record(job)["detections"]
    assert db.scalar(select(QuestionCandidate.id)) is None


def test_locator_success_survives_incomplete_vision(db, monkeypatch):
    """定位已被受理、末题转写落盘前中断。续跑只恢复缺失转写，不重传/重查。"""
    job, calls, run, _ = _parallel(db, monkeypatch, count=3)
    save = pipeline._save_question

    def fail_last(*args, **kwargs):
        if args[3] == "q0003":
            raise pipeline.ImportStageError("OFFLINE_INTERRUPT", "模拟末题落库前中断")
        return save(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(pipeline, "_save_question", fail_last)
        run(concurrent=True)
    assert job.error_code == "OFFLINE_INTERRUPT"
    assert _record(job)["status"] == "succeeded"
    assert db.scalar(select(QuestionCandidate.id)) is None
    assert "q0003" not in job.stage_outputs["zjw_questions"]["questions"]
    monkeypatch.setattr(solution_mineru, "write_batch", lambda *_: pytest.fail("不得重打包"))
    before = {key: calls["extract"].count(key) for key in job.stage_outputs["zjw_questions"]["questions"]}
    job.status = ImportJobStatus.queued
    job.retry_count += 1
    db.commit()
    run(concurrent=True)
    assert job.current_stage is ImportJobStage.embedding, job.error_detail
    assert calls["submit"] == [3] and calls["poll"] == ["offline-mineru-fixture"]
    assert calls["extract"].count("q0003") == 2
    assert all(calls["extract"].count(key) == count for key, count in before.items())


def test_unknown_receipt_stops_before_refetch_and_vision(db, monkeypatch):
    job, calls, run, uploaded = _parallel(db, monkeypatch, count=2)

    async def missing_receipt(*args, **kwargs):
        uploaded.set()
        raise TimeoutError()

    monkeypatch.setattr(MinerUClient, "submit_file", missing_receipt)
    run(concurrent=True)
    assert job.error_code == "ZJW_MINERU_SUBMIT_UNKNOWN"
    outputs = deepcopy(job.stage_outputs)
    del outputs["zjw_questions"]["questions"]["q0002"]
    job.stage_outputs = outputs
    job.status = ImportJobStatus.queued
    db.commit()
    monkeypatch.setattr(pipeline, "_cookie_for", lambda *_: pytest.fail("未核实回执前不能再抓来源"))
    run(concurrent=True)
    assert job.error_code == "ZJW_MINERU_SUBMIT_UNKNOWN" and len(calls["extract"]) == 2


def test_resume_honors_old_split_even_if_pack_sizes_would_change(monkeypatch):
    from app.services.zjw import solution_batches as batches

    pages = [solution_mineru.SolutionPage(f"q{i}", i, str(i) * 64, str(i) * 64) for i in range(1, 5)]
    snapshot = {"max_submits": 2, "max_polls": 3}
    saved = {}
    for group in [pages[2:], pages[:2]]:
        record = batches.SolutionBatch(
            schema_version="zjw-solution-batch-v1", pages=group, status="succeeded",
            submit_attempt_count=1, poll_count=1, batch_id=f"b{group[0].source_order}",
            detections={p.question_key: {"status": "none", "regions": []} for p in group},
        )
        saved[batches._fingerprint(group, snapshot)] = record.model_dump(mode="json")
    job = SimpleNamespace(stage_outputs={"zjw_questions": {"solution_batches": saved}})
    monkeypatch.setattr(solution_mineru, "write_batch", lambda *_: pytest.fail("不得重打包"))
    verified = []
    assert list(batches._resume_batches(job, pages, verified.append, snapshot)) == [
        (tuple(pages[:2]), None), (tuple(pages[2:]), None),
    ]
    assert verified == pages
    with pytest.raises(pipeline.ImportStageError, match="历史定位页表"):
        list(batches._resume_batches(job, pages[1:], verified.append, snapshot))
