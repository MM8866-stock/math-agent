"""导入 deduplicating 阶段语义等价复核、下游防线与锁内版本防漂移集成测试。"""

from __future__ import annotations

import json
import uuid

import pytest

from app.models import (
    CandidateStatus,
    ImportBatch,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    ImportJobType,
    ModelBinding,
    ModelBindingStatus,
    ModelProvider,
    ModelProviderModel,
    ModelProviderRevision,
    Paper,
    Question,
    QuestionCandidate,
    QuestionQuality,
    QuestionType,
)
from app.services.imports.stages.deduplicate import (
    parse_and_enforce_import_verdict,
    run_deduplicating,
)
from app.services.questions.import_identity import lock_import_identity
from app.services.questions.publishing import publish_candidate
from app.services.secrets import encrypt_secret
from tests.committed_support import (  # noqa: F401
    committed_case as _committed_case,
    committed_module_baseline,
)
from tests.conftest import USER_ID

pytestmark = pytest.mark.usefixtures("committed_case")


def _stub_enqueues(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[uuid.UUID]]:
    calls: dict[str, list[uuid.UUID]] = {"processing": [], "metadata": []}
    from app.services.metadata import import_queue
    from app.services.question_processing import jobs as qp_jobs

    monkeypatch.setattr(qp_jobs, "enqueue_on_publish_sync", lambda _db, q: calls["processing"].append(q.id))
    monkeypatch.setattr(
        import_queue, "enqueue_import_metadata_sync", lambda _db, *, question, job: calls["metadata"].append(question.id)
    )
    try:
        from app.services.textbooks import jobs as tb_jobs

        monkeypatch.setattr(tb_jobs, "enqueue_on_publish_sync", lambda _db, _q: None)
    except ImportError:
        pass
    return calls


def _seed_review_model(db) -> ModelBinding:
    enc = encrypt_secret("mock-dedup-key")
    provider = ModelProvider(
        display_name=f"dedup-test-provider-{uuid.uuid4().hex[:6]}",
        provider_type="openai_compatible",
        api_base_url="http://127.0.0.1:11434/v1",
        api_style="chat_completions",
        api_key_ciphertext=enc,
        api_key_mask="mock****",
        is_enabled=True,
        version=1,
        created_by=USER_ID,
        updated_by=USER_ID,
    )
    db.add(provider)
    db.flush()
    rev = ModelProviderRevision(
        provider_id=provider.id,
        provider_version=1,
        provider_type="openai_compatible",
        api_base_url="http://127.0.0.1:11434/v1",
        api_style="chat_completions",
        api_key_ciphertext=enc,
        api_key_mask="mock****",
        created_by=USER_ID,
    )
    db.add(rev)
    db.flush()
    db.add(
        ModelProviderModel(
            provider_id=provider.id,
            model_id="mock-math-judge",
            display_name="Mock Judge",
            is_configured=True,
            supports_chat=True,
            max_output_tokens=4096,
        )
    )
    binding = ModelBinding(
        purpose="question_review",
        provider_id=provider.id,
        provider_revision_id=rev.id,
        model_name="mock-math-judge",
        parameters={},
        config_version=1,
        status=ModelBindingStatus.active,
        is_enabled=True,
        created_by=USER_ID,
        updated_by=USER_ID,
    )
    db.add(binding)
    db.flush()
    return binding


def _seed_job(db, title: str, *, stage: ImportJobStage = ImportJobStage.deduplicating) -> tuple[Paper, ImportJob]:
    batch = ImportBatch(created_by=USER_ID, source="local_upload", input_payload={})
    paper = Paper(paper_title=title, source_provider="local_upload", subject="math", stage="高三")
    db.add_all([batch, paper])
    db.flush()
    job = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.initial_import,
        status=ImportJobStatus.running,
        current_stage=stage,
        stage_inputs={},
        stage_states={"embedding": {"status": "succeeded"}},
        stage_outputs={},
    )
    db.add(job)
    db.flush()
    return paper, job


def _add_cand(
    db,
    job: ImportJob,
    *,
    stem_text: str,
    answer_text: str | None,
    question_type: QuestionType = QuestionType.subjective,
    options_json=None,
    source_order: int = 1,
) -> QuestionCandidate:
    c = QuestionCandidate(
        import_job_id=job.id,
        source_order=source_order,
        question_no=str(source_order),
        question_type=question_type,
        stem_text=stem_text,
        options_json=options_json,
        answer_text=answer_text,
        solution_text="解析",
        content_fingerprint=uuid.uuid4().hex.ljust(64, "0"),
        status=CandidateStatus.processing,
    )
    db.add(c)
    db.flush()
    return c


def test_parse_and_enforce_blocks_choice_letter_and_alias_hallucinations():
    """下游防线必须拦截模型对选择题异字母及历史别名双答案冲突的错误 auto_merge（Codex C3）。"""
    hallucinated_equiv = {
        "choices": [
            {
                "finish_reason": "stop",
                "message": {
                    "content": json.dumps(
                        {
                            "stem_relation": "identical",
                            "formula_status": "compatible",
                            "answer_relation": "equivalent",
                            "final_decision": "auto_merge",
                            "reason": "误判A和B等价",
                        }
                    )
                },
            }
        ]
    }
    opts = {"options": [{"label": "A", "text": "1"}, {"label": "B", "text": "2"}]}
    verdict_choice = parse_and_enforce_import_verdict(
        hallucinated_equiv,
        [
            {"question_type": "choice", "options_json": opts, "answer_text": "A"},
            {"question_type": "choice", "options_json": opts, "answer_text": None},
            {"question_type": "choice", "options_json": opts, "answer_text": "B"},  # 历史别名冲突
        ],
        question_type="choice",
        options_json=opts,
    )
    assert verdict_choice.final_decision == "needs_human_review"

    hallucinated_no_dual = {
        "choices": [
            {
                "finish_reason": "stop",
                "message": {
                    "content": json.dumps(
                        {
                            "stem_relation": "identical",
                            "formula_status": "compatible",
                            "answer_relation": "no_dual_answers",
                            "final_decision": "auto_merge",
                            "reason": "误报无双答案",
                        }
                    )
                },
            }
        ]
    }
    verdict_dual = parse_and_enforce_import_verdict(
        hallucinated_no_dual,
        [
            {"question_type": "subjective", "answer_text": "674"},
            {"question_type": "subjective", "answer_text": None},
            {"question_type": "subjective", "answer_text": "626"},  # 历史别名非空答案
        ],
        question_type="subjective",
        options_json=None,
    )
    assert verdict_dual.final_decision == "needs_human_review"


def test_import_deduplicating_semantic_linking_and_lock_version_guard(sync_session_factory, monkeypatch):
    """端到端测试：语义等价答案精准关联跳过 AI 补跑；并发改题或编辑候选均触发凭证失效（Codex C2）。"""
    calls = _stub_enqueues(monkeypatch)

    class FakeGateway:
        def __init__(self):
            self.calls = 0

        async def chat(self, **kwargs):
            self.calls += 1
            body = {
                "stem_relation": "identical",
                "formula_status": "compatible",
                "answer_relation": "equivalent",
                "final_decision": "auto_merge",
                "reason": "区间与不等式写法完全等价",
            }
            return {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(body)}}]}

    gw = FakeGateway()

    with sync_session_factory() as db:
        _seed_review_model(db)

        # 1. 底库已发布三道题
        p0, j0 = _seed_job(db, "底库卷", stage=ImportJobStage.routing)
        q1_c = _add_cand(db, j0, stem_text="解不等式 $x^2-3x+2<0$。", answer_text="$(1,2)$", source_order=1)
        q2_c = _add_cand(db, j0, stem_text="解不等式 $x^2-5x+6<0$。", answer_text="$(2,3)$", source_order=2)
        q3_c = _add_cand(db, j0, stem_text="解不等式 $x^2-7x+12<0$。", answer_text="$(3,4)$", source_order=3)
        pub1 = publish_candidate(db, candidate=q1_c, paper_id=p0.id, job_id=j0.id, kind="active", embedding_version=None, copy_embedding=False)
        pub2 = publish_candidate(db, candidate=q2_c, paper_id=p0.id, job_id=j0.id, kind="active", embedding_version=None, copy_embedding=False)
        pub3 = publish_candidate(db, candidate=q3_c, paper_id=p0.id, job_id=j0.id, kind="active", embedding_version=None, copy_embedding=False)
        assert pub1.created_question and pub2.created_question and pub3.created_question
        db.commit()

        # 2. 新卷导入两道语义等价题 + 1 道确定性同题（确定性同题不得耗费 LLM）
        p1, j1 = _seed_job(db, "新卷", stage=ImportJobStage.deduplicating)
        c_sem1 = _add_cand(db, j1, stem_text="解不等式 $x^2-3x+2<0$。", answer_text="$1<x<2$", source_order=1)
        c_sem2 = _add_cand(db, j1, stem_text="解不等式 $x^2-5x+6<0$。", answer_text="$2<x<3$", source_order=2)
        c_det = _add_cand(db, j1, stem_text="解不等式 $x^{2}-7x+12<0$", answer_text="$(3,4)$", source_order=3)
        db.commit()

        run_deduplicating(db, j1.id, gateway=gw)
        assert gw.calls == 2  # c_det 已被确定性预筛跳过！

        reloaded_job = db.get(ImportJob, j1.id, populate_existing=True)
        assert reloaded_job.current_stage == ImportJobStage.routing
        assert reloaded_job.stage_states["deduplicating"]["status"] == "succeeded"
        assert reloaded_job.stage_outputs["deduplicating"]["stats"]["semantic_matched"] == 2
        assert reloaded_job.stage_outputs["deduplicating"]["stats"]["deterministic_ready"] == 1

        # 3. 模拟并发改题（Codex C2）：在 deduplicating 之后、publish 之前，管理员修改了 q2 的题干！
        q2_main = db.get(Question, pub2.question_id, populate_existing=True)
        q2_main.stem_text = "解不等式 $x^2-5x+6>0$。"
        db.commit()

        # 4. 正式发布新卷
        c_sem1 = db.get(QuestionCandidate, c_sem1.id, populate_existing=True)
        c_sem2 = db.get(QuestionCandidate, c_sem2.id, populate_existing=True)
        c_det = db.get(QuestionCandidate, c_det.id, populate_existing=True)
        lock_import_identity(db, [c_sem1, c_sem2, c_det])

        res1 = publish_candidate(db, candidate=c_sem1, paper_id=p1.id, job_id=j1.id, kind="active", embedding_version=None, copy_embedding=False)
        res2 = publish_candidate(db, candidate=c_sem2, paper_id=p1.id, job_id=j1.id, kind="active", embedding_version=None, copy_embedding=False)
        res3 = publish_candidate(db, candidate=c_det, paper_id=p1.id, job_id=j1.id, kind="active", embedding_version=None, copy_embedding=False)
        db.commit()

        # c_sem1 成功语义关联到 pub1，且不触发冗余 AI 初加工/元数据入队！
        assert res1.created_question is False
        assert res1.question_id == pub1.question_id
        # c_sem2 因目标主记录版本与快照在锁内已漂移，必须拒绝归并并安全新建主记录！
        assert res2.created_question is True
        assert res2.question_id != pub2.question_id
        # c_det 通过确定性路径直接关联到 pub3！
        assert res3.created_question is False
        assert res3.question_id == pub3.question_id
        assert set(calls["processing"]) == {pub1.question_id, pub2.question_id, pub3.question_id, res2.question_id}

        # 5. 后续试卷再导入与 q1 题面一致的新题（此时 q1 已挂有语义别名 c_sem1），去重阶段会带上历史别名核验并安全关联。
        p2, j2 = _seed_job(db, "第三卷", stage=ImportJobStage.deduplicating)
        c_after = _add_cand(db, j2, stem_text="解不等式 $x^{2}-3x+2<0$", answer_text="$(1,2)$", source_order=1)
        db.commit()
        run_deduplicating(db, j2.id, gateway=gw)
        assert gw.calls == 3
        c_after = db.get(QuestionCandidate, c_after.id, populate_existing=True)
        res4 = publish_candidate(db, candidate=c_after, paper_id=p2.id, job_id=j2.id, kind="active", embedding_version=None, copy_embedding=False)
        db.commit()
        assert res4.created_question is False
        assert res4.question_id == pub1.question_id


def test_same_paper_duplicate_semantic_candidates_and_bucket_uniqueness_guard(sync_session_factory, monkeypatch):
    """验证 Codex H-04：同卷两道相同语义候选均可关联唯一目标；若并发新增同骨架第二主记录则拒绝消费旧语义凭证。"""
    _stub_enqueues(monkeypatch)

    class FakeGateway:
        def __init__(self):
            self.calls = 0

        async def chat(self, **kwargs):
            self.calls += 1
            body = {
                "stem_relation": "identical",
                "formula_status": "compatible",
                "answer_relation": "equivalent",
                "final_decision": "auto_merge",
                "reason": "数学等价",
            }
            return {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(body)}}]}

    gw = FakeGateway()
    with sync_session_factory() as db:
        _seed_review_model(db)
        p0, j0 = _seed_job(db, "底库卷", stage=ImportJobStage.routing)
        q_a = _add_cand(db, j0, stem_text="求方程 $x^2-9=0$ 的解。", answer_text="$x=\\pm 3$", source_order=1)
        q_b = _add_cand(db, j0, stem_text="求方程 $x^2-16=0$ 的解。", answer_text="$x=\\pm 4$", source_order=2)
        pub_a = publish_candidate(db, candidate=q_a, paper_id=p0.id, job_id=j0.id, kind="active", embedding_version=None, copy_embedding=False)
        pub_b = publish_candidate(db, candidate=q_b, paper_id=p0.id, job_id=j0.id, kind="active", embedding_version=None, copy_embedding=False)
        db.commit()

        # 同卷含两道完全相同的语义候选（针对 pub_a）与一道针对 pub_b 的语义候选。
        p1, j1 = _seed_job(db, "同卷重复语义卷", stage=ImportJobStage.deduplicating)
        c_a1 = _add_cand(db, j1, stem_text="求方程 $x^2-9=0$ 的解。", answer_text="$3$ 或 $-3$", source_order=1)
        c_a2 = _add_cand(db, j1, stem_text="求方程 $x^2-9=0$ 的解。", answer_text="$3$ 或 $-3$", source_order=2)
        c_b1 = _add_cand(db, j1, stem_text="求方程 $x^2-16=0$ 的解。", answer_text="$4$ 或 $-4$", source_order=3)
        db.commit()

        run_deduplicating(db, j1.id, gateway=gw)
        assert gw.calls == 2  # c_a1 与 c_a2 共享同一 cand_hash，只调 1 次模型！

        # 模拟在 deduplicating 之后、publish 之前，同桶并发插入第二条同骨架主记录 U（针对 pub_b）！
        u_q = Question(
            question_type=QuestionType.subjective,
            stem_text="求方程 x^2-16=0 的解。",
            answer_text="$x=\\pm 4$",
            content_fingerprint=uuid.uuid4().hex.ljust(64, "0"),
            subject="math",
            stage="senior_high",
            grade="senior_3",
            quality_status=QuestionQuality.active,
            created_by_job_id=j0.id,
        )
        db.add(u_q)
        db.commit()

        c_a1 = db.get(QuestionCandidate, c_a1.id, populate_existing=True)
        c_a2 = db.get(QuestionCandidate, c_a2.id, populate_existing=True)
        c_b1 = db.get(QuestionCandidate, c_b1.id, populate_existing=True)
        lock_import_identity(db, [c_a1, c_a2, c_b1])
        ra1 = publish_candidate(db, candidate=c_a1, paper_id=p1.id, job_id=j1.id, kind="active", embedding_version=None, copy_embedding=False)
        ra2 = publish_candidate(db, candidate=c_a2, paper_id=p1.id, job_id=j1.id, kind="active", embedding_version=None, copy_embedding=False)
        rb1 = publish_candidate(db, candidate=c_b1, paper_id=p1.id, job_id=j1.id, kind="active", embedding_version=None, copy_embedding=False)
        db.commit()

        # 同卷两道相同语义候选均成功关联 pub_a（不因首题新增同任务别名而退回重复建题）！
        assert ra1.created_question is False and ra1.question_id == pub_a.question_id
        assert ra2.created_question is False and ra2.question_id == pub_a.question_id
        # pub_b 桶内出现第二条同骨架主记录 U，锁内唯一性复核必须拒绝消费旧语义凭证！
        assert rb1.created_question is True and rb1.question_id != pub_b.question_id


def test_prefilter_alias_key_consistency_and_stale_worker_exception_isolation(sync_session_factory, monkeypatch):
    """验证 Codex M-01（别名题面键不同不误判确定性跳过）、M-04（总提示预算）与 H-03（迟到异常不覆写新执行者）。"""
    from app.services.imports.stages.prepare_pdf import ImportStageSuperseded

    _stub_enqueues(monkeypatch)

    class FakeGateway:
        def __init__(self):
            self.calls = 0

        async def chat(self, **kwargs):
            self.calls += 1
            body = {
                "stem_relation": "identical",
                "formula_status": "compatible",
                "answer_relation": "equivalent",
                "final_decision": "auto_merge",
                "reason": "语义一致",
            }
            return {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(body)}}]}

    gw = FakeGateway()
    with sync_session_factory() as db:
        _seed_review_model(db)
        p0, j0 = _seed_job(db, "含语义别名底库卷", stage=ImportJobStage.routing)
        q_main = Question(
            question_type=QuestionType.subjective,
            stem_text="解方程 $x+1=2$。",
            answer_text="$1$",
            content_fingerprint=uuid.uuid4().hex.ljust(64, "0"),
            subject="math",
            stage="senior_high",
            grade="senior_3",
            quality_status=QuestionQuality.active,
            created_by_job_id=j0.id,
        )
        db.add(q_main)
        db.flush()
        # 挂一条“答案相同但题面未加 $ 定界符（formal_identity 不同）”的历史语义别名
        q_alias = Question(
            question_type=QuestionType.subjective,
            stem_text="解方程 x+1=2。",
            answer_text="$1$",
            content_fingerprint=uuid.uuid4().hex.ljust(64, "0"),
            subject="math",
            stage="senior_high",
            grade="senior_3",
            quality_status=QuestionQuality.active,
            merged_into_id=q_main.id,
            created_by_job_id=j0.id,
        )
        db.add(q_alias)
        db.commit()

        # M-01：新导入候选与 q_main 题面一致，但因历史别名 q_alias 题面规范键不同，预筛不得误标 deterministic_ready 跳过 LLM！
        p1, j1 = _seed_job(db, "复核别名卷", stage=ImportJobStage.deduplicating)
        c1 = _add_cand(db, j1, stem_text="解方程 $x+1=2$。", answer_text="$1$", source_order=1)
        db.commit()
        run_deduplicating(db, j1.id, gateway=gw)
        assert gw.calls == 1
        c1 = db.get(QuestionCandidate, c1.id, populate_existing=True)
        res = publish_candidate(db, candidate=c1, paper_id=p1.id, job_id=j1.id, kind="active", embedding_version=None, copy_embedding=False)
        db.commit()
        assert res.created_question is False and res.question_id == q_main.id

        # H-03：迟到执行者发生未分类异常时，如果新执行者已接管 attempt_token，必须抛出 Superseded 而不得将任务标成 failed！
        p2, j2 = _seed_job(db, "迟到异常测试卷", stage=ImportJobStage.deduplicating)
        _add_cand(db, j2, stem_text="解方程 $x+1=2$。", answer_text="$1$", source_order=1)
        db.commit()

        async def _hijack_then_crash(*args, **kwargs):
            with sync_session_factory() as other_db:
                j_other = other_db.get(ImportJob, j2.id, with_for_update=True, populate_existing=True)
                st = dict(j_other.stage_states or {})
                st["deduplicating"] = {
                    **dict(st.get("deduplicating") or {}),
                    "attempt_token": "newer-worker-token",
                    "attempt_owner": "worker-b",
                }
                j_other.stage_states = st
                other_db.commit()
            raise RuntimeError("late worker boom")

        monkeypatch.setattr("app.services.imports.stages.deduplicate._adjudicate_pairs_async", _hijack_then_crash)
        with pytest.raises(ImportStageSuperseded):
            run_deduplicating(db, j2.id, gateway=gw)
        refreshed = db.get(ImportJob, j2.id, populate_existing=True)
        assert refreshed.status == ImportJobStatus.running
        assert refreshed.stage_states["deduplicating"]["attempt_token"] == "newer-worker-token"

        # 阶段不适用时直接抛出 ImportStageSuperseded
        p3, j3 = _seed_job(db, "已完成卷", stage=ImportJobStage.routing)
        db.commit()
        with pytest.raises(ImportStageSuperseded):
            run_deduplicating(db, j3.id, gateway=gw)
