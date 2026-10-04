"""并发保存与重复确认的证据。

第一个用例不连接仓库测试库：共享内存 SQLite 加 NullPool，让两个 Session 各用一条连接，
证明 expire_on_commit=False 时 FOR UPDATE 仍可能返回旧对象；这不是 C/D 或 PostgreSQL 集成。
第二个用例（test_db_ 前缀）用真实测试库的两个 Session 证明乐观锁：两个会话拿同一
expected_revision 保存时只有一个成功，重复确认只调度一次有效识别。
"""

import json
import sqlite3
import uuid

import pytest
from sqlalchemy import Column, Integer, create_engine
from sqlalchemy.orm import declarative_base, sessionmaker
from sqlalchemy.pool import NullPool

from app.config import settings
from app.models import ImportJob, ImportJobStage, ImportJobStatus
from app.services.imports.region_review import confirm_regions, region_detail, save_regions
from app.services.imports.stages.extract import run_extracting_questions
from app.services.imports.stages.layout import run_locating_questions
from app.services.imports.stages.mineru import run_mineru
from app.utils.errors import BusinessError, ErrorCode
from tests.conftest import TEST_DB_SYNC_URL
from tests.mineru_region_fixtures import (
    ADMIN,
    FakeMinerUClient,
    RecordingGateway,
    confirm_kwargs,
    install_gateway,
    manifest_payload,
    mineru_result,
    seed_region_job,
)


def test_locked_get_without_populate_existing_keeps_the_stale_value():
    """校验加锁读取且未 populate_existing 时会保留会话中的过期值。"""
    name = f"file:mineru-region-lock-{uuid.uuid4().hex}?mode=memory&cache=shared"
    anchor = sqlite3.connect(name, uri=True, check_same_thread=False)
    engine = create_engine(
        "sqlite://",
        creator=lambda: sqlite3.connect(name, uri=True, check_same_thread=False),
        poolclass=NullPool,
    )
    Base = declarative_base()

    class State(Base):
        __tablename__ = "state"
        id = Column(Integer, primary_key=True)
        value = Column(Integer, nullable=False)

    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    first = sessions()
    second = sessions()
    try:
        first.add(State(id=1, value=1))
        first.commit()
        loaded = first.get(State, 1)
        assert loaded.value == 1
        current = second.get(State, 1)
        current.value = 2
        second.commit()
        assert loaded.value == 1
        assert first.get(State, 1) is loaded
        assert first.get(State, 1).value == 1
        assert first.get(State, 1, with_for_update=True).value == 1
        # 锁内必须 populate_existing，才能看到另一个 Session 已经提交的值。
        locked = first.get(State, 1, with_for_update=True, populate_existing=True)
        assert locked.value == 2
        assert first.get(State, 1, populate_existing=True).value == 2
    finally:
        first.rollback()
        second.close()
        first.close()
        engine.dispose()
        anchor.close()


@pytest.fixture
def db_sessions(clean_business_tables):
    """真实测试库的同步 Session 工厂：每个 Session 各用一条 NullPool 连接。"""

    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        engine.dispose()


def test_db_two_sessions_share_expected_revision_and_only_dispatch_once(
    db_sessions, tmp_path, monkeypatch
):
    """两个真实 Session 持同一 expected_revision：后到的保存被拒且不覆盖，确认只调度一次。"""

    gateway = RecordingGateway()
    install_gateway(monkeypatch, gateway)
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    with db_sessions() as session:
        seeded = seed_region_job(session, settings.STORAGE_ROOT)
        job_id = seeded["job_id"]
        run_mineru(session, job_id, client=FakeMinerUClient(mineru_result(tmp_path)))
        run_locating_questions(session, job_id)
        job = session.get(ImportJob, job_id)
        assert job.status is ImportJobStatus.awaiting_region_review, job.error_detail
        detail = region_detail(session, job_id, ADMIN)
        assert detail["hard_errors"] == [], detail["hard_errors"]
        expected_revision = detail["revision"]
        block_id = _question_block_id(detail, "q0002")
        winner = manifest_payload(
            detail,
            manual_regions=[_manual_region(block_id, "manual-winner", [90, 470, 520, 680])],
        )
        loser = manifest_payload(
            detail,
            manual_regions=[_manual_region(block_id, "manual-loser", [95, 300, 520, 690])],
        )

    # 两个会话同时打开（各一条连接），都拿着同一个 expected_revision 提交保存。
    with db_sessions() as first, db_sessions() as second:
        saved = save_regions(first, job_id, expected_revision, winner, ADMIN)
        assert saved["revision"] == expected_revision + 1
        with pytest.raises(BusinessError) as conflict:
            save_regions(second, job_id, expected_revision, loser, ADMIN)
        assert conflict.value.code is ErrorCode.VERSION_CONFLICT
        # 拒绝原因必须是修订号已被别人推进，不是载荷不合法。
        assert "已被其他人更新" in conflict.value.message

    with db_sessions() as check:
        stored = region_detail(check, job_id, ADMIN)
        # 失败方既没有推进修订，也没有把自己的框写进清单。
        assert stored["revision"] == expected_revision + 1
        assert [region["manual_id"] for region in stored["manual_regions"]] == ["manual-winner"]
        assert stored["manual_regions"][0]["rect"] == [90.0, 470.0, 520.0, 680.0]
        assert stored["draft_bundle_hashes"] == saved["draft_bundle_hashes"]

    with db_sessions() as first, db_sessions() as second:
        current = region_detail(first, job_id, ADMIN)
        accepted = list(current["warning_tokens"])
        dispatched = confirm_regions(
            first, job_id, current["revision"], accepted, ADMIN, **confirm_kwargs(current)
        )
        assert dispatched["dispatched"] is True
        queued = _job_snapshot(first, job_id)
        assert (queued["status"], queued["current_stage"]) == (
            ImportJobStatus.queued.value,
            ImportJobStage.extracting_questions.value,
        )
        repeated = confirm_regions(
            second, job_id, current["revision"], accepted, ADMIN, **confirm_kwargs(current)
        )
        # 重复确认幂等：不再第二次调度识别，也不改写任何任务状态。
        assert repeated["dispatched"] is False
        assert _job_snapshot(second, job_id) == queued
        # 另一会话拿同一修订、不同证据摘要确认：乐观锁拒绝，也不会第二次调度。
        with pytest.raises(BusinessError) as stale:
            confirm_regions(
                second,
                job_id,
                current["revision"],
                accepted,
                ADMIN,
                **{**confirm_kwargs(current), "evidence_hash": "0" * 64},
            )
        assert stale.value.code is ErrorCode.VERSION_CONFLICT
        assert stale.value.message == "证据摘要与当前修订不一致"
        assert _job_snapshot(second, job_id) == queued

    with db_sessions() as check:
        run_extracting_questions(check, job_id)
        job = check.get(ImportJob, job_id)
        assert job.status is not ImportJobStatus.failed, job.error_detail
    # 一次调度只带来一轮识别：两道题各认一次，没有第二轮。
    assert gateway.vision_calls == 2


def _question_block_id(detail: dict, question_key: str) -> str:
    question = next(item for item in detail["questions"] if item["question_key"] == question_key)
    return question["parts"][0]["block_ids"][0]


def _manual_region(block_id: str, manual_id: str, rect: list[float]) -> dict:
    return {
        "manual_id": manual_id,
        "page_no": 1,
        "rect": rect,
        "role": "question",
        "reason": f"并发保存用例 {manual_id}",
        "owner_type": "question",
        "owner_key": "q0002",
        "question_key": "q0002",
        "replaces_block_ids": [block_id],
    }


def _job_snapshot(session, job_id) -> dict:
    """任务上可观测的调度状态：状态、阶段与已落库的识别进度。"""

    job = session.get(ImportJob, job_id)
    session.refresh(job)
    return json.loads(
        json.dumps(
            {
                "status": job.status.value,
                "current_stage": job.current_stage.value,
                "progress": str(job.progress),
                "stage_states": job.stage_states,
                "stage_outputs": job.stage_outputs,
            },
            sort_keys=True,
            default=str,
        )
    )
