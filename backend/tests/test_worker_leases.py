"""本机 worker 退出凭据与导入租约恢复回归。"""
import os
from datetime import datetime, timedelta, timezone

from app.services.imports import worker_leases as leases
from app.models import ImportBatch, ImportJob, ImportJobStage, ImportJobStatus, ImportJobType, Paper
from tests.conftest import sync_session_factory  # noqa: F401, F811
from tests.conftest import USER_ID


def test_lifetime_lock_includes_forked_executor(tmp_path):
    owner, fd = leases.register_instance(tmp_path)
    read, write = os.pipe()
    pid = os.fork()
    if pid == 0:
        os.close(write)
        os.read(read, 1)
        os._exit(0)
    os.close(read)
    os.close(fd)
    try:
        assert leases.dead_instances(tmp_path) == []
    finally:
        os.close(write)
        os.waitpid(pid, 0)
    assert leases.dead_instances(tmp_path) == [owner]


def test_unknown_registry_and_live_owner_are_conservative(tmp_path):
    owner, fd = leases.register_instance(tmp_path)
    try:
        assert leases.dead_instances(tmp_path) == []
        assert leases.dead_instances(tmp_path / 'missing') == []
    finally:
        os.close(fd)
    assert leases.dead_instances(tmp_path) == [owner]


def test_recovery_preserves_results_and_fences_old_attempt(
    clean_business_tables, sync_session_factory, tmp_path,  # noqa: F811
):
    """对账会扫描全库，已提交的恢复任务必须在用例前后清理。"""
    owner, fd = leases.register_instance(tmp_path)
    with sync_session_factory() as db:
        batch = ImportBatch(created_by=USER_ID, source='local_upload', input_payload={})
        paper = Paper(paper_title='worker recovery', source_provider='local_upload')
        db.add_all([batch, paper])
        db.flush()
        job = ImportJob(batch_id=batch.id, paper_id=paper.id, job_type=ImportJobType.initial_import,
                        status=ImportJobStatus.running, current_stage=ImportJobStage.extracting_questions,
                        stage_states={'extracting_questions': {'status': 'running', 'attempt_token': 'old',
                                      'attempt_owner': owner, 'attempt_expires_at': (datetime.now(timezone.utc) + timedelta(hours=4)).isoformat(),
                                      'questions': {'q1': {'status': 'succeeded'}}}},
                        stage_outputs={'recognition_review': {'questions': {'q1': {'recheck': {'status': 'claimed', 'call_count': 1, 'attempt_token': 'old'}}}}, 'human': 'keep'})
        db.add(job)
        db.commit()
        calls = []
        assert leases.recover_dead_leases(db, directory=tmp_path, dispatcher=calls.append) == 0
        os.close(fd)
        def unavailable(job_id):
            # Must already be committed before publishing.
            with sync_session_factory() as other:
                assert other.get(ImportJob, job.id).stage_states['extracting_questions']['attempt_token'] != 'old'
            raise ConnectionError('broker down')
        assert leases.recover_dead_leases(db, directory=tmp_path, dispatcher=unavailable) == 1
        db.refresh(job)
        state = job.stage_states['extracting_questions']
        assert state['attempt_token'] != 'old'
        assert state['questions']['q1']['status'] == 'succeeded'
        assert job.stage_outputs['human'] == 'keep'
        assert job.stage_outputs['recognition_review']['questions']['q1']['recheck']['call_count'] == 1
        assert leases.recover_dead_leases(db, directory=tmp_path, dispatcher=calls.append) == 0
        from app.tasks.parse_tasks import reconcile_import_jobs
        assert reconcile_import_jobs(db, dispatcher=calls.append, minimum_age_seconds=0)['dispatched'] == 1
        job.status = ImportJobStatus.succeeded
        db.commit()


def test_release_checks_owner_token_and_terminal_state():
    from types import SimpleNamespace
    job = SimpleNamespace(status=ImportJobStatus.running, cancel_requested=False,
                          current_stage=ImportJobStage.embedding,
                          stage_states={'embedding': {'status': 'running', 'attempt_owner': 'dead', 'attempt_token': 'new'}})
    assert not leases.release_attempt(job, 'dead', 'old')
    assert not leases.release_attempt(job, 'live', 'new')
    job.status = ImportJobStatus.succeeded
    assert not leases.release_attempt(job, 'dead', 'new')
    job.status = ImportJobStatus.running
    del job.stage_states['embedding']['attempt_owner']
    assert not leases.release_attempt(job, 'dead', 'new')


def test_review_claim_is_not_reissued_after_release():
    from tests.test_recognition_review import setup_claim
    from app.services.imports.recognition_review import (
        ReviewIdentity, ReviewSuperseded, claim_recheck, finish_recheck, recover_claim,
    )
    import pytest
    db, identity, _ = setup_claim()
    job = db.job
    job.status = ImportJobStatus.running
    state = job.stage_states['extracting_questions']
    state.update(status='running', attempt_owner='dead')
    claimed = claim_recheck(db, identity)
    assert job.stage_outputs['recognition_review']['questions']['q1']['recheck']['attempt_owner'] == 'dead'
    assert leases.release_attempt(job, 'dead', identity.attempt_token)
    token = job.stage_states['extracting_questions']['attempt_token']
    next_identity = ReviewIdentity(identity.job_id, token, 'q1', '1', 'digest')
    with pytest.raises(ReviewSuperseded):
        finish_recheck(db, identity, claimed, {'status': 'succeeded'})
    assert recover_claim(db, next_identity)['status'] == 'outcome_unknown'
    assert claim_recheck(db, next_identity) is None
    assert job.stage_outputs['recognition_review']['questions']['q1']['recheck']['call_count'] == 1


def test_initialization_is_idempotent_and_not_an_import_side_effect(tmp_path, monkeypatch):
    register = leases.register_instance
    monkeypatch.setattr(leases, '_owner', None)
    monkeypatch.setattr(leases, '_lifetime_fd', None)
    monkeypatch.setattr(leases, 'register_instance', lambda: register(tmp_path))
    assert leases.attempt_owner() is None
    leases.initialize_worker()
    owner, fd = leases._owner, leases._lifetime_fd
    try:
        leases.initialize_worker()
        assert (leases._owner, leases._lifetime_fd) == (owner, fd)
        assert leases.dead_instances(tmp_path) == []
        assert len(list(tmp_path.iterdir())) == 1
    finally:
        os.close(fd)


def test_worker_ready_broker_failure_is_deferred(monkeypatch):
    from app.tasks import parse_tasks
    class Context:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
    calls = []
    monkeypatch.setattr(parse_tasks, 'SyncSessionLocal', Context)
    monkeypatch.setattr(leases, 'recover_dead_leases', lambda db: calls.append('recover'))
    def unavailable():
        raise ConnectionError('broker down')
    monkeypatch.setattr(parse_tasks.reconcile_import_jobs_task, 'delay', unavailable)
    parse_tasks._reconcile_import_jobs_on_worker_ready()
    assert calls == ['recover']


def test_controlled_stop_identifies_before_term_and_never_releases_api(tmp_path):
    """Exercise actual shell function bodies with mock PIDs, no real signals/services."""
    import subprocess
    from pathlib import Path
    source = (Path(__file__).resolve().parents[2] / 'scripts/app-services.sh').read_text()
    assert source.count('command_name="${1-}"') == 1
    prefix = source.split('command_name="${1-}"')[0]
    script = tmp_path / 'stop-test.sh'
    # function override avoids invoking Python, DB, ps or kill.
    script.write_text(prefix + r'''
PID_DIR="$TEST_DIR"
BACKEND_DIR="$TEST_DIR"
VENV_PYTHON=mock_python
STOP_TIMEOUT_SECONDS=0
service_pid() { printf '12345'; }
service_port() { printf ''; }
kill() { return 1; }
terminate_tree() { echo term >> "$TEST_DIR/events"; }
mock_python() {
  case "$*" in
    *--identify-pid*) echo identify >> "$TEST_DIR/events"; echo test-owner ;;
    *--owner*) echo release >> "$TEST_DIR/events" ;;
    *) return 3 ;;
  esac
}
stop_service worker
stop_service api
''')
    env = {**os.environ, 'TEST_DIR': str(tmp_path)}
    subprocess.run(['bash', str(script)], env=env, check=True, capture_output=True)
    assert (tmp_path / 'events').read_text().splitlines() == ['identify', 'term', 'release', 'term']


def test_scoped_recovery_respects_row_lock_owner_and_status(sync_session_factory, tmp_path):  # noqa: F811
    from copy import deepcopy
    dead, dead_fd = leases.register_instance(tmp_path)
    live, live_fd = leases.register_instance(tmp_path)
    os.close(dead_fd)
    try:
        with sync_session_factory() as db:
            batch = ImportBatch(created_by=USER_ID, source='local_upload', input_payload={})
            db.add(batch)
            db.flush()
            jobs = []
            cases = [(dead, status, False) for status in (
                ImportJobStatus.running, ImportJobStatus.succeeded, ImportJobStatus.failed,
                ImportJobStatus.cancelled, ImportJobStatus.awaiting_region_review,
            )] + [(None, ImportJobStatus.running, False), (live, ImportJobStatus.running, False),
                 (dead, ImportJobStatus.running, True)]
            for owner, status, cancelled in cases:
                paper = Paper(paper_title='scope', source_provider='local_upload')
                db.add(paper)
                db.flush()
                job = ImportJob(batch_id=batch.id, paper_id=paper.id, job_type=ImportJobType.initial_import,
                                status=status, cancel_requested=cancelled, current_stage=ImportJobStage.embedding,
                                stage_states={'embedding': {'status': 'running', 'attempt_token': 'token',
                                              'attempt_owner': owner, 'attempt_expires_at': '2099-01-01T00:00:00+00:00'}},
                                stage_outputs={'human': 'preserved'})
                db.add(job)
                jobs.append(job)
            db.commit()
            before = [deepcopy(job.stage_states) for job in jobs]
            calls = []
            # A competing transaction may be claiming/updating a token: skip it,
            # and verify its latest owner after it commits instead of using stale ORM JSON.
            with sync_session_factory() as other:
                row = other.get(ImportJob, jobs[0].id, with_for_update=True)
                assert leases.recover_dead_leases(db, directory=tmp_path, dispatcher=calls.append) == 0
                row.stage_states = {'embedding': {**row.stage_states['embedding'], 'attempt_owner': live, 'attempt_token': 'replacement'}}
                other.commit()
            assert leases.recover_dead_leases(db, directory=tmp_path, dispatcher=calls.append) == 0
            db.refresh(jobs[0])
            assert jobs[0].stage_states['embedding']['attempt_token'] == 'replacement'
            for job, original in zip(jobs[1:], before[1:]):
                db.refresh(job)
                assert job.stage_states == original
                assert job.stage_outputs == {'human': 'preserved'}
            # Targeting the live instance never releases the dead one's state.
            jobs[0].stage_states = before[0]
            db.commit()
            assert leases.recover_dead_leases(db, directory=tmp_path, owner=live, dispatcher=calls.append) == 0
            assert leases.recover_dead_leases(db, directory=tmp_path, owner=dead, dispatcher=calls.append) == 1
            assert calls == [str(jobs[0].id)]
            for job in jobs:
                job.status = ImportJobStatus.succeeded
            db.commit()
    finally:
        os.close(live_fd)


def test_production_double_recognition_claim_has_owner(monkeypatch):
    from tests.test_recognition_execution import install
    from app.services.imports.stages.extract import run_extracting_questions
    db, calls = install(monkeypatch)
    monkeypatch.setattr(leases, '_owner', 'managed-worker')
    run_extracting_questions(db, db.job.id)
    assert db.job.stage_states['extracting_questions']['attempt_owner'] == 'managed-worker'
    entry = db.job.stage_outputs['recognition_review']['questions']['q1']
    assert entry['recheck']['attempt_owner'] == 'managed-worker'
    assert entry['recheck']['call_count'] == 1


def test_cli_refuses_live_or_unknown_owner_before_database(tmp_path, monkeypatch):
    import sys
    import pytest
    owner, fd = leases.register_instance(tmp_path)
    monkeypatch.setattr(leases, 'DIRECTORY', tmp_path)
    # Default args are bound at definition time; pin the probe to the test directory.
    probe = leases.dead_instances
    monkeypatch.setattr(leases, 'dead_instances', lambda directory=None: probe(directory or tmp_path))
    monkeypatch.setattr(sys, 'argv', ['worker_leases', '--owner', owner, '--wait', '0'])
    try:
        with pytest.raises(SystemExit) as exc:
            leases.main()
        assert exc.value.code == 1
    finally:
        os.close(fd)


def test_all_new_stage_lease_tokens_record_owner():
    """Guard every real claim dictionary, including independent review entry.

    Renewal/evidence dictionaries do not create a new token and are excluded.
    """
    import ast
    from pathlib import Path
    root = Path(__file__).resolve().parents[1] / 'app/services'
    paths = list((root / 'imports/stages').glob('*.py')) + [
        root / 'zjw/question_llm.py', root / 'imports/recognition_execution.py']
    claims = []
    for path in paths:
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if not isinstance(node, ast.Dict):
                continue
            fields = {key.value: value for key, value in zip(node.keys, node.values) if isinstance(key, ast.Constant)}
            if 'attempt_token' not in fields or 'attempt_expires_at' not in fields:
                continue
            token = fields['attempt_token']
            if not isinstance(token, ast.Name) or token.id not in {'token', 'attempt_token'}:
                continue
            # ZJW progress refresh uses the already-claimed token, not a new lease.
            if 'questions' in fields and 'finished_count' in fields:
                continue
            assert 'attempt_owner' in fields, (path, node.lineno)
            claims.append(path.name)
    assert len(claims) == 9, claims


def test_recovered_job_resumes_through_task_without_reextracting_completed_question(
    clean_business_tables, sync_session_factory, tmp_path, monkeypatch,  # noqa: F811
):
    """历史定位已完成：恢复提交 → 正式 task 重领 → 只抽剩余题 → 发布并派发下一阶段。"""
    from copy import deepcopy
    import pytest
    from sqlalchemy import select
    from app.models import QuestionCandidate
    from app.services.imports.stages import extract
    from app.tasks import parse_tasks
    from app.tasks.import_pipeline import dispatcher
    from tests.test_region_history_regressions import _confirmed_history

    owner, fd = leases.register_instance(tmp_path / 'leases')
    os.close(fd)
    monkeypatch.setattr(leases, '_owner', 'replacement-worker')
    monkeypatch.setattr(parse_tasks, 'SyncSessionLocal', sync_session_factory)
    next_tasks = []
    monkeypatch.setattr(parse_tasks.dispatch_import_job, 'delay', next_tasks.append)
    calls = []

    def extractor(question, images, pdf, mode):
        calls.append(question['question_key'])
        assert images and pdf and mode == 'mineru_llm'
        return {'stem_markdown': '剩余题', 'answer': 'B'}

    monkeypatch.setitem(
        dispatcher._RUNNERS, 'extracting_questions',
        lambda db, job_id: extract.run_extracting_questions(db, job_id, extractor=extractor),
    )
    with sync_session_factory() as db:
        # 直接持久化并确认已有历史材料，不调用已退役的 locator= 定位入口。
        job = _confirmed_history(db, tmp_path, monkeypatch)
        assert next_tasks == []
        frozen_inputs = deepcopy(job.stage_inputs)
        regions = job.stage_outputs['regions']
        first = extract._manifest(db, regions)['questions'][0]
        saved = extract._validated_result(
            first, {'stem_markdown': '已完成题', 'answer': 'A'}, regions['crops']['q0001'],
        )
        job.stage_states = {
            **job.stage_states,
            'extracting_questions': {
                'status': 'running', 'attempt_owner': owner, 'attempt_token': 'old',
                'attempt_expires_at': (datetime.now(timezone.utc) + timedelta(hours=4)).isoformat(),
                'questions': {'q0001': {'status': 'succeeded', 'revision': regions['revision'], 'result': saved}},
            },
        }
        job.stage_outputs = {**job.stage_outputs, 'human': {'note': '保留人工内容'}}
        job.status = ImportJobStatus.running
        db.commit()
        job_id = job.id
        dispatches = []
        assert leases.recover_dead_leases(db, directory=tmp_path / 'leases', dispatcher=dispatches.append) == 1
        assert dispatches == [str(job_id)]
        db.refresh(job)
        state = job.stage_states['extracting_questions']
        assert state['attempt_token'] != 'old'
        assert state['questions']['q0001']['result'] == saved
        assert job.stage_inputs == frozen_inputs
        with pytest.raises(extract.ImportStageSuperseded):
            extract._record_progress(db, {'job_id': job_id, 'token': 'old'}, {}, 0, 2)

    # Invoke the real Celery task body synchronously; no worker/broker is started.
    parse_tasks.dispatch_import_job(str(job_id))
    assert calls == ['q0002']
    assert next_tasks == [str(job_id)]
    with sync_session_factory() as db:
        job = db.get(ImportJob, job_id)
        assert job.status is ImportJobStatus.running
        assert job.current_stage is ImportJobStage.embedding
        assert job.stage_states['extracting_questions']['status'] == 'succeeded'
        assert job.stage_states['extracting_questions']['finished_count'] == 2
        assert job.stage_inputs == frozen_inputs
        assert job.stage_outputs['human'] == {'note': '保留人工内容'}
        assert job.stage_outputs['regions'] == regions
        rows = db.scalars(
            select(QuestionCandidate).where(QuestionCandidate.import_job_id == job_id)
            .order_by(QuestionCandidate.source_order)
        ).all()
        assert [(row.stem_text, row.answer_text) for row in rows] == [('已完成题', 'A'), ('剩余题', 'B')]
        # Leave no recoverable job behind for subsequent reconciliation tests.
        job.status = ImportJobStatus.succeeded
        db.commit()


def test_dead_instances_ignores_non_regular_registry_entries(tmp_path, monkeypatch, capsys):
    """损坏的 UUID 凭据不能阻塞 ready/stop，也不能被当成死亡证明。"""
    import stat
    import sys
    import uuid

    owner, fd = leases.register_instance(tmp_path)
    os.close(fd)
    os.mkfifo(tmp_path / str(uuid.uuid4()), mode=0o600)
    (tmp_path / str(uuid.uuid4())).mkdir()
    (tmp_path / str(uuid.uuid4())).symlink_to(tmp_path / owner)
    read = os.read

    def read_regular_only(fd, size):
        # Fail instead of actually blocking on an empty FIFO in the red test.
        assert stat.S_ISREG(os.fstat(fd).st_mode), 'registry attempted to read a non-regular credential'
        return read(fd, size)

    monkeypatch.setattr(leases.os, 'read', read_regular_only)
    assert leases.dead_instances(tmp_path) == [owner]
    # --identify-pid used by stop/restart must use the same nonblocking probe.
    probe = leases.dead_instances
    monkeypatch.setattr(leases, 'DIRECTORY', tmp_path)
    monkeypatch.setattr(leases, 'dead_instances', lambda directory=None: probe(directory or tmp_path))
    monkeypatch.setattr(sys, 'argv', ['worker_leases', '--identify-pid', str(os.getpid())])
    leases.main()
    assert capsys.readouterr().out == '\n'
    live, live_fd = leases.register_instance(tmp_path)
    try:
        leases.main()
        assert capsys.readouterr().out == live + '\n'
    finally:
        os.close(live_fd)
