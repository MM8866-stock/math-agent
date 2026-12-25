"""新解析版的批量定位、转写缓存和任务恢复，所有外部边界均离线替代。"""

from copy import deepcopy
import json
from types import SimpleNamespace

import pymupdf
import pytest
from sqlalchemy import select

from app.config import settings
from app.models import CandidateStatus, ImportBatch, ImportBatchItem, ImportJob, ImportJobStage, ImportJobStatus, QuestionCandidate
from app.pipeline.mineru_client import MinerUClient
from app.services.imports import batch_execution
from app.services.imports.mineru_snapshot import mineru_config_snapshot
from app.services.zjw import question_llm as pipeline
from app.services.zjw.question_cookie import ZjwCookieJar
from app.services.zjw.solution_figure_detection import SOLUTION_FIGURE_FIELD
from tests.conftest import TestSessionLocal
from tests.test_import_batch_execution import advance, finish, identity, retry_batch_item, skip_preflight, start
from tests.test_import_batch_execution import manifest as manifest
from tests.test_zjw_question_mvp import make_job
from tests.test_zjw_solution_figure_detection import _response
from tests.test_zjw_solution_figures import _png
from tests.test_zjw_solution_mineru import _block, _result, _rgb_png


_DB_BASELINE_MODULE: object = None


@pytest.fixture
def db(setup_database, sync_session_factory, request, monkeypatch, tmp_path, no_outbound_model_calls):
    """复用共享同步会话工厂并按模块建立一次基线、每例结束后独占清理（2N→N+1）。

    多个组卷网测试模块直接 ``from tests.test_zjw_solution_batches import db``；
    在夹具内部复用 ``committed_support._clean`` 可使全部复用方自动获得 ``2N→N+1``
    清理语义，无需每个外部模块重复注册 ``committed_case``。
    """
    global _DB_BASELINE_MODULE
    from tests.committed_support import _clean

    if _DB_BASELINE_MODULE is not request.module:
        _clean(setup_database, request)
        _DB_BASELINE_MODULE = request.module
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    monkeypatch.setattr(settings, "MINERU_MODEL_VERSION", "vlm")
    monkeypatch.setattr(settings, "MINERU_TOKEN", "offline-test-token")
    monkeypatch.setattr(settings, "MINERU_MAX_POLLS", 3)
    try:
        with sync_session_factory() as session:
            yield session
    finally:
        try:
            _clean(setup_database, request)
        except Exception:
            _DB_BASELINE_MODULE = None
            raise


def _setup(db, monkeypatch, count=1, version=6, *, flat_blocks=None, distinct_stems=False):
    job, _ = make_job(db)
    edition = "student" if version == 3 else "annotated"
    inputs = {**job.stage_inputs, "source_edition": edition, "extract_prompt_version": f"zjw-question-vision-v{version}"}
    if version == 6:
        inputs.update(solution_locator="zjw-mineru-v1", mineru_config=mineru_config_snapshot())
    job.stage_inputs = inputs
    db.commit()
    questions = [
        {"question_key": f"q{i:04d}", "question_no": str(i), "source_order": i,
         "content_html": f"<p>第{i}题</p>", "content_hash": str(i), "detail_url": f"https://zujuan.xkw.com/11q{i}.html"}
        for i in range(1, count + 1)
    ]
    monkeypatch.setattr(pipeline, "_questions", lambda *_: questions)
    monkeypatch.setattr(pipeline, "_cookie_for", lambda *_: ZjwCookieJar({"zujuan.xkw.com": "user_token=offline"}))
    calls = {"submit": [], "poll": [], "extract": []}

    async def submit(self, file_path, **_kwargs):
        with pymupdf.open(file_path) as pdf:
            calls["submit"].append(pdf.page_count)
            assert pdf.page_count == count
            for index, page in enumerate(pdf, start=1):
                assert page.get_pixmap(matrix=pymupdf.Matrix(2, 2)).samples == pymupdf.Pixmap(_rgb_png(index)).samples
        return "offline-mineru-fixture"

    async def poll(self, batch_id, output_dir, **_kwargs):
        calls["poll"].append(batch_id)
        output_dir.mkdir(parents=True, exist_ok=True)
        blocks = [_block("image" if i % 2 == 0 else "text", i, [i, 20, 700, 900]) for i in reversed(range(count))]
        return _result(output_dir, flat_blocks if flat_blocks is not None else blocks, count)

    monkeypatch.setattr(MinerUClient, "submit_file", submit)
    monkeypatch.setattr(MinerUClient, "poll_result", poll)

    class Fetcher:
        def fetch_html(self, *_):
            return '<html><div class="zjw-question">1. 测试题</div></html>'

        def fetch_answer(self, url, *_):
            assert edition == "annotated"
            return _rgb_png(int(url.split("11q")[1].split(".")[0]))

    def extractor(bundle, images):
        calls["extract"].append(bundle["question_key"])
        raw = {**_response(), "question_key": bundle["question_key"], "question_no": bundle["question_no"]}
        if distinct_stems:
            raw["stem_markdown"] = f"求函数 f(x) = x + {bundle['question_no']} 的零点。"
        if edition == "student":
            raw.update(answer="", solution="", source_refs={"stem_markdown": ["stem"], "answer": [], "solution": []})
        if version == 5:
            raw[SOLUTION_FIGURE_FIELD] = {"status": "none", "regions": []}
        return raw

    def run(*, concurrent=False):
        pipeline.run_zjw_question_extract(
            db, job.id, extractor=None if concurrent else extractor, fetcher=Fetcher(), renderer=lambda *_a, **_kw: _png(), sleeper=lambda _: None,
        )
        db.refresh(job)

    return job, calls, run


def test_annotated_20_one_submit(db, monkeypatch):
    job, calls, run = _setup(db, monkeypatch, count=20)
    run()
    assert job.current_stage is ImportJobStage.embedding, job.error_detail
    assert calls["submit"] == [20] and calls["poll"] == ["offline-mineru-fixture"]
    store = job.stage_outputs["zjw_questions"]
    assert len(store["solution_batches"]) == 1
    assert "offline-test-token" not in json.dumps(store)
    candidates = db.scalars(select(QuestionCandidate).order_by(QuestionCandidate.source_order)).all()
    assert len(candidates) == 20
    for index, candidate in enumerate(candidates):
        evidence = candidate.split_evidence
        detection = evidence[SOLUTION_FIGURE_FIELD]
        if index % 2 == 0:
            assert detection["status"] == "found"
            assert detection["regions"] == [{"source_part_id": "answer", "rect": [index, 20, 700, 900]}]
            assert evidence["requires_human_review"] is True
            assert [figure["role"] for figure in candidate.figures] == ["solution"]
        else:
            assert detection["status"] == "none" and not candidate.figures
            assert not evidence.get("requires_human_review")


@pytest.mark.parametrize("version", [3, 5])
def test_student_and_v5_do_not_submit(db, monkeypatch, version):
    job, calls, run = _setup(db, monkeypatch, version=version)
    monkeypatch.setattr(settings, "MINERU_TOKEN", "")
    run()
    assert job.current_stage is ImportJobStage.embedding, job.error_detail
    assert not calls["submit"] and not calls["poll"]
    assert "solution_batches" not in job.stage_outputs["zjw_questions"]
    candidate = db.scalars(select(QuestionCandidate)).one()
    if version == 5:
        assert candidate.split_evidence[SOLUTION_FIGURE_FIELD]["status"] == "none"
    else:
        assert SOLUTION_FIGURE_FIELD not in candidate.split_evidence


async def _failed_manifest(manifest, sync_session_factory, monkeypatch):
    skip_preflight(monkeypatch)
    # 试卷级失败默认不暂停批次；这些用例验证暂停后的清单重试。
    monkeypatch.setattr(batch_execution, "ITEM_FAILURE_STREAK_LIMIT", 1)
    monkeypatch.setattr(settings, "MINERU_MODEL_VERSION", "vlm")
    monkeypatch.setattr(settings, "MINERU_TOKEN", "offline-test-token")
    with sync_session_factory() as db:
        batch = db.get(ImportBatch, manifest)
        batch.input_payload = {
            **batch.input_payload, "source_edition": "annotated", "extract_prompt_version": "zjw-question-vision-v6",
            "solution_locator": "zjw-mineru-v1", "mineru_config": mineru_config_snapshot(),
        }
        db.commit()
    await start(manifest)
    first = advance(sync_session_factory, manifest)
    assert first
    receipt = {"zjw_questions": {"solution_batches": {"a" * 64: {"batch_id": "remote-id", "status": "submitted"}}}}
    with sync_session_factory() as db:
        job = db.get(ImportJob, first)
        snapshot = job.stage_inputs
        retries = job.retry_count
        assert snapshot["solution_locator"] == "zjw-mineru-v1"
        assert snapshot["mineru_config"] == mineru_config_snapshot()
        job.stage_outputs = receipt
        db.commit()
    assert finish(sync_session_factory, first, ImportJobStatus.failed) == (manifest, False)

    return first, snapshot, retries, receipt


@pytest.mark.asyncio
async def test_manifest_retry_resumes_same_job_and_receipt(manifest, sync_session_factory, monkeypatch):
    from app.services.imports import batch_config_refresh as refresh

    first, snapshot, retries, receipt = await _failed_manifest(manifest, sync_session_factory, monkeypatch)

    async def new_budget(_db, original, _pipeline):
        changed = deepcopy(original)
        changed["mineru_config"]["max_polls"] += 1
        return changed

    monkeypatch.setattr(refresh, "current_config", new_budget)
    async with TestSessionLocal() as db:
        preview = await refresh.preview_batch_config_refresh(db, batch_id=manifest, identity=identity, include_failed=True)
        assert preview["failed_count"] == 0 and preview["eligible_count"] == 2
        changed = await refresh.refresh_batch_execution_config(
            db, batch_id=manifest, identity=identity, version=preview["version"],
            confirmation_token=preview["confirmation_token"], include_failed=True,
        )
        items = list(await db.scalars(select(ImportBatchItem).where(ImportBatchItem.batch_id == manifest)
                                     .order_by(ImportBatchItem.source_order)))
        item = items[0]
        assert item.job_id == first
        budgets = [refresh.item_execution_payload(changed.input_payload, row.id)["mineru_config"]["max_polls"]
                   for row in items]
        original = snapshot["mineru_config"]["max_polls"]
        assert budgets == [original, original + 1, original + 1]
        retried = await retry_batch_item(db, item_id=item.id, identity=identity)
        assert retried.job_id == first
    assert advance(sync_session_factory, manifest) == first
    with sync_session_factory() as db:
        job = db.get(ImportJob, first)
        assert job.status == ImportJobStatus.queued
        assert job.stage_inputs == snapshot and job.stage_outputs == receipt
        assert job.retry_count == retries + 1


def _record(job):
    [record] = job.stage_outputs["zjw_questions"]["solution_batches"].values()
    return record


def test_resume_after_upload(db, monkeypatch, sync_session_factory):
    job, calls, run = _setup(db, monkeypatch)
    job_id = job.id
    observed = []

    async def interrupted(self, batch_id, output_dir, **kwargs):
        # 用第二连接取行锁，证明受理回执已提交，网络轮询时不持有行锁。
        with sync_session_factory() as peer:
            other = peer.get(ImportJob, job_id, with_for_update={"nowait": True})
            assert _record(other)["batch_id"] == batch_id
            assert _record(other)["status"] == "submitted"
        assert kwargs["cancel_requested"]() is False
        observed.append(batch_id)
        raise TimeoutError("offline poll interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(MinerUClient, "poll_result", interrupted)
        run()
    assert job.status == ImportJobStatus.failed and job.error_code == "ZJW_MINERU_POLL_FAILED"
    assert observed == ["offline-mineru-fixture"]
    assert _record(job)["poll_count"] == 1 and _record(job)["submit_attempt_count"] == 1
    assert db.scalar(select(QuestionCandidate.id)) is None
    monkeypatch.setattr(pipeline, "_cookie_for", lambda *_: pytest.fail("已封存的转写不再需要来源 Cookie"))
    job.status = ImportJobStatus.queued
    db.commit()
    run()
    assert job.current_stage == ImportJobStage.embedding, job.error_detail
    assert calls["submit"] == [1] and calls["extract"] == ["q0001"]
    assert calls["poll"] == ["offline-mineru-fixture"]
    assert _record(job)["status"] == "succeeded" and _record(job)["poll_count"] == 2


def test_unknown_submit_not_replayed(db, monkeypatch, sync_session_factory):
    job, calls, run = _setup(db, monkeypatch)
    job_id = job.id

    async def lost_receipt(self, file_path, **kwargs):
        with sync_session_factory() as peer:
            other = peer.get(ImportJob, job_id, with_for_update={"nowait": True})
            calls["submit"].append(_record(other)["status"])
        raise TimeoutError("receipt lost; https://example.invalid/private-url")

    monkeypatch.setattr(MinerUClient, "submit_file", lost_receipt)
    for _ in range(2):
        run()
        assert job.status == ImportJobStatus.failed and job.error_code == "ZJW_MINERU_SUBMIT_UNKNOWN"
        assert job.error_detail["retryable"] is False
        assert _record(job)["status"] == "reserved" and not _record(job)["batch_id"]
        assert "private-url" not in json.dumps([job.stage_outputs, job.stage_states, job.error_detail])
    assert calls == {"submit": ["reserved"], "poll": [], "extract": ["q0001"]}
    assert db.scalar(select(QuestionCandidate.id)) is None


@pytest.mark.parametrize("cancel", [True, False], ids=["cancelled", "taken-over"])
def test_late_result_after_cancel(db, monkeypatch, sync_session_factory, cancel):
    job, calls, run = _setup(db, monkeypatch)
    job_id = job.id
    poll = MinerUClient.poll_result

    async def late(self, *args, **kwargs):
        result = await poll(self, *args, **kwargs)
        with sync_session_factory() as peer:
            other = peer.get(ImportJob, job_id, with_for_update={"nowait": True})
            if cancel:
                other.cancel_requested = True
            else:
                states = deepcopy(other.stage_states)
                states["extracting_questions"]["attempt_token"] = "new-owner"
                other.stage_states = states
            peer.commit()
        return result

    monkeypatch.setattr(MinerUClient, "poll_result", late)
    run()
    assert len(calls["poll"]) == 1
    if cancel:
        assert job.status == ImportJobStatus.cancelled
    else:
        assert job.status == ImportJobStatus.running
        assert job.stage_states["extracting_questions"]["attempt_token"] == "new-owner"
    assert _record(job)["status"] == "submitted" and not _record(job)["detections"]
    assert db.scalar(select(QuestionCandidate.id)) is None


@pytest.mark.parametrize("protected", [True, False], ids=["human", "automatic"])
def test_cached_budget_and_changed_boxes(db, monkeypatch, protected):
    job, calls, run = _setup(db, monkeypatch)
    run()
    assert job.current_stage == ImportJobStage.embedding, job.error_detail
    first = db.scalars(select(QuestionCandidate)).one()
    first_id = first.id
    fingerprint = first.split_evidence["input_fingerprint"]
    if protected:
        first.split_evidence = {**first.split_evidence, "human_content_edited": True}
    outputs = deepcopy(job.stage_outputs)
    store = outputs["zjw_questions"]
    cached = store["questions"]["q0001"]["result"]
    expected = len(_png()) + len(pipeline.normalize_png(_rgb_png(1)))
    assert cached["materials"].pop("source_image_bytes") == expected
    assert cached["input_fingerprint"] != fingerprint
    [saved] = store["solution_batches"].values()
    saved["detections"]["q0001"]["regions"][0]["rect"] = [20, 20, 500, 500]
    job.stage_outputs = outputs
    job.current_stage = ImportJobStage.extracting_questions
    db.commit()
    run()
    assert calls == {"submit": [1], "poll": ["offline-mineru-fixture"], "extract": ["q0001"]}
    result = job.stage_outputs["zjw_questions"]["questions"]["q0001"]["result"]
    assert result["materials"]["source_image_bytes"] == expected
    assert result["input_fingerprint"] == cached["input_fingerprint"]
    current = db.scalars(select(QuestionCandidate).where(QuestionCandidate.status != CandidateStatus.superseded)).one()
    if protected:
        # eb5b832d：人工编辑候选以同源材料（bundle_hash）受保护，仅定位框变化时保留人工候选。
        assert job.current_stage == ImportJobStage.embedding and job.error_code is None
        assert current.id == first_id
        assert current.split_evidence["input_fingerprint"] == fingerprint
        assert current.split_evidence[SOLUTION_FIGURE_FIELD]["regions"][0]["rect"] == [0, 20, 700, 900]
        # 若封存材料 bundle_hash 实际变更，仍必须拒绝覆盖并报 ZJW_SOURCE_CHANGED。
        current.split_evidence = {**current.split_evidence, "bundle_hash": "0" * 64}
        job.current_stage = ImportJobStage.extracting_questions
        job.status = ImportJobStatus.queued
        db.commit()
        run()
        assert job.status == ImportJobStatus.failed and job.error_code == "ZJW_SOURCE_CHANGED"
        kept = db.scalars(select(QuestionCandidate).where(QuestionCandidate.status != CandidateStatus.superseded)).one()
        assert kept.id == first_id and kept.split_evidence["input_fingerprint"] == fingerprint
    else:
        assert job.current_stage == ImportJobStage.embedding and current.id != first_id
        assert current.split_evidence["input_fingerprint"] != fingerprint
        assert current.split_evidence[SOLUTION_FIGURE_FIELD]["regions"][0]["rect"] == [20, 20, 500, 500]


def test_concurrent_transcription_uses_one_locator_batch(db, monkeypatch):
    job, calls, run = _setup(db, monkeypatch, count=3)
    monkeypatch.setenv("ZJW_EXTRACT_MAX_CONCURRENCY", "3")
    model = SimpleNamespace(
        api_url="https://offline.invalid", api_key="never-used", model_name="fixture",
        max_output_tokens=1000, api_path="/chat/completions", timeout_seconds=600,
        api_style="chat_completions", custom_headers={},
    )
    monkeypatch.setattr(pipeline, "load_frozen_model", lambda *_a, **_kw: model)

    async def fake_chat(**kwargs):
        prompt = kwargs["messages"][0]["content"][0]["text"]
        assert SOLUTION_FIGURE_FIELD not in prompt
        [key] = [line.removeprefix("question_key: ") for line in prompt.splitlines() if line.startswith("question_key: ")]
        calls["extract"].append(key)
        raw = {**_response(), "question_key": key, "question_no": str(int(key[1:]))}
        return {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(raw)}}]}

    monkeypatch.setattr(pipeline, "get_model_http_gateway", lambda: SimpleNamespace(chat=fake_chat))
    run(concurrent=True)
    assert job.current_stage == ImportJobStage.embedding, job.error_detail
    assert sorted(calls["extract"]) == ["q0001", "q0002", "q0003"]
    assert calls["submit"] == [3] and calls["poll"] == ["offline-mineru-fixture"]
    assert [page["question_key"] for page in _record(job)["pages"]] == sorted(calls["extract"])


def test_confirmed_missing_receipt_uses_remaining_budget_only(db, monkeypatch, sync_session_factory):
    from app.models import AuditEvent
    from scripts import confirm_zjw_solution_not_submitted as cli

    monkeypatch.setattr(settings, "MINERU_MAX_SUBMITS", 2)
    job, calls, run = _setup(db, monkeypatch)
    monkeypatch.setattr(cli, "SyncSessionLocal", sync_session_factory)

    async def lost(self, *args, **kwargs):
        calls["submit"].append("timeout")
        raise TimeoutError()

    monkeypatch.setattr(MinerUClient, "submit_file", lost)
    run()
    [fingerprint] = job.stage_outputs["zjw_questions"]["solution_batches"]
    argv = ["confirm", str(job.id), "--fingerprint", fingerprint, "--attempt", "1"]
    monkeypatch.setattr(cli.sys, "argv", argv)
    with pytest.raises(SystemExit) as denied:
        cli.main()
    assert denied.value.code != 0
    monkeypatch.setattr(cli.sys, "argv", [*argv, "--c"])
    with pytest.raises(SystemExit) as abbreviated:
        cli.main()
    assert abbreviated.value.code != 0
    db.refresh(job)
    assert _record(job)["status"] == "reserved"
    monkeypatch.setattr(cli.sys, "argv", [*argv, "--confirm-not-submitted"])
    cli.main()
    db.refresh(job)
    assert _record(job)["status"] == "confirmed_unsubmitted" and job.status == ImportJobStatus.failed
    assert calls["submit"] == ["timeout"]
    with pytest.raises(SystemExit) as repeated:
        cli.main()
    assert repeated.value.code != 0
    job.status = ImportJobStatus.queued
    db.commit()
    run()
    assert _record(job)["submit_attempt_count"] == 2 and _record(job)["status"] == "reserved"
    monkeypatch.setattr(cli.sys, "argv", [*argv[:-1], "2", "--confirm-not-submitted"])
    with pytest.raises(SystemExit) as exhausted:
        cli.main()
    assert exhausted.value.code != 0
    job.status = ImportJobStatus.queued
    db.commit()
    run()
    assert calls["submit"] == ["timeout", "timeout"]
    assert db.scalars(select(AuditEvent.evidence).where(
        AuditEvent.action == "import.solution_upload_confirmed_unsubmitted",
    )).one() == {"fingerprint": fingerprint, "attempt": 1}


@pytest.mark.asyncio
async def test_manifest_retry_refuses_unfinished_ai_review_recovery(manifest, sync_session_factory, monkeypatch):
    from app.models import ImportBatchItemStatus
    from app.utils.errors import BusinessError, ErrorCode

    job_id, _, retries, receipt = await _failed_manifest(manifest, sync_session_factory, monkeypatch)
    async with TestSessionLocal() as db:
        item = await db.scalar(select(ImportBatchItem).where(ImportBatchItem.job_id == job_id))
        job = await db.get(ImportJob, job_id)
        job.current_stage = ImportJobStage.embedding
        job.stage_states = {"ai_review_recovery": {
            "operation_id": "f57da9cc-27e5-415b-b073-c72ccd75616f", "status": "succeeded",
            "manifest_item_id": str(item.id),
        }}
        await db.commit()
        with pytest.raises(BusinessError) as denied:
            await retry_batch_item(db, item_id=item.id, identity=identity)
        assert denied.value.code == ErrorCode.TASK_NOT_RETRYABLE and "original job" in denied.value.message
        assert item.job_id == job_id and item.status == ImportBatchItemStatus.failed
        assert not db.dirty
    assert advance(sync_session_factory, manifest) is None
    with sync_session_factory() as db:
        job = db.get(ImportJob, job_id)
        assert job.retry_count == retries and job.stage_outputs == receipt and job.status == ImportJobStatus.failed


@pytest.mark.asyncio
async def test_embedding_retry_does_not_require_current_mineru_token(manifest, sync_session_factory, monkeypatch):
    job_id, snapshot, retries, receipt = await _failed_manifest(manifest, sync_session_factory, monkeypatch)
    monkeypatch.setattr(settings, "MINERU_TOKEN", "")
    async with TestSessionLocal() as db:
        item = await db.scalar(select(ImportBatchItem).where(ImportBatchItem.job_id == job_id))
        job = await db.get(ImportJob, job_id)
        job.current_stage = ImportJobStage.embedding
        await db.commit()
        retried = await retry_batch_item(db, item_id=item.id, identity=identity)
        assert retried.job_id == job_id
    assert advance(sync_session_factory, manifest) == job_id
    with sync_session_factory() as db:
        job = db.get(ImportJob, job_id)
        assert job.status == ImportJobStatus.queued and job.current_stage == ImportJobStage.embedding
        assert job.stage_inputs == snapshot and job.stage_outputs == receipt
        assert job.retry_count == retries + 1


@pytest.mark.parametrize("boundary", ["upload", "poll", "poll_error", "publish", "paused"])
def test_parent_batch_cancel_before_job_flag(db, monkeypatch, sync_session_factory, boundary):
    """模拟取消的第一笔事务已提交，尚未给运行中的子任务写 cancel_requested。"""
    from app.models import ImportBatchExecutionStatus as Execution

    job, calls, run = _setup(db, monkeypatch)
    parent = db.get(ImportBatch, job.batch_id)  # 保持主会话中的旧对象，不能依赖它判断取消。
    batch_id = parent.id

    def change_parent():
        with sync_session_factory() as peer:
            batch = peer.get(ImportBatch, batch_id, with_for_update={"nowait": True})
            batch.execution_status = Execution.paused if boundary == "paused" else Execution.cancelled
            peer.commit()

    if boundary in {"upload", "paused"}:
        submit = MinerUClient.submit_file

        async def before_upload(self, path, **kwargs):
            change_parent()
            kwargs["cancel_requested"]()  # 客户端在实际请求前调用；预占已经保存。
            return await submit(self, path, **kwargs)

        monkeypatch.setattr(MinerUClient, "submit_file", before_upload)
    elif boundary in {"poll", "poll_error"}:
        poll = MinerUClient.poll_result

        async def late(self, *args, **kwargs):
            result = await poll(self, *args, **kwargs)
            change_parent()
            if boundary == "poll_error":
                raise TimeoutError("offline poll interrupted")
            return result

        monkeypatch.setattr(MinerUClient, "poll_result", late)
    else:
        publish = pipeline._publish

        def before_publish(*args, **kwargs):
            change_parent()
            return publish(*args, **kwargs)

        monkeypatch.setattr(pipeline, "_publish", before_publish)

    run()
    if boundary == "paused":
        assert not job.cancel_requested and job.current_stage == ImportJobStage.embedding
        assert calls["submit"] == [1] and _record(job)["status"] == "succeeded"
        return
    assert job.status == ImportJobStatus.cancelled and job.cancel_requested
    assert db.scalar(select(QuestionCandidate.id)) is None
    if boundary == "upload":
        assert not calls["submit"] and not calls["poll"]
        assert _record(job)["status"] == "reserved"
    elif boundary == "publish":
        assert _record(job)["status"] == "succeeded"
    else:
        assert _record(job)["status"] == "submitted" and not _record(job)["detections"]
