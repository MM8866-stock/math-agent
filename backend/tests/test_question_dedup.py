"""正式题自动化查重归并引擎、语义裁决分流、互补收敛与冲突队列测试。"""

from __future__ import annotations

import json
import uuid

import pytest
from sqlalchemy import select

from app.api.dependencies import Identity, UserRole
from app.models import (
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
    PaperQuestion,
    Question,
    QuestionQuality,
    QuestionType,
)
from app.schemas.question_dedup import DedupConfigUpdateRequest, ResolveDedupCaseRequest
from app.services.questions.deduplication.adjudicator import _parse_and_enforce
from app.services.questions.deduplication.merger import choose_authoritative_winner
from app.services.questions.deduplication.service import (
    execute_run,
    get_overview,
    list_cases,
    resolve_case,
    start_run,
    update_config,
)
from app.utils.errors import BusinessError, ErrorCode
from tests.committed_support import (  # noqa: F401
    committed_case as _committed_case,
    committed_module_baseline,
)
from tests.conftest import USER_ID

pytestmark = pytest.mark.usefixtures("committed_case")


def _seed_paper_and_job(db, title: str = "测试卷") -> tuple[Paper, ImportJob]:
    batch = ImportBatch(created_by=USER_ID, source="local_upload", input_payload={})
    paper = Paper(paper_title=title, source_provider="local_upload", subject="math", stage="高三")
    db.add_all([batch, paper])
    db.flush()
    job = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.initial_import,
        status=ImportJobStatus.succeeded,
        current_stage=ImportJobStage.routing,
        stage_inputs={},
        stage_states={},
        stage_outputs={},
    )
    db.add(job)
    db.flush()
    return paper, job


def _seed_question(
    db,
    paper: Paper,
    job: ImportJob,
    *,
    stem_text: str,
    answer_text: str | None = None,
    solution_text: str | None = None,
    notes_text: str | None = None,
    formulas=None,
    stage: str | None = "high_school",
    grade: str | None = "高三",
    provenance: dict | None = None,
    question_type: QuestionType = QuestionType.subjective,
    options_json=None,
    source_order: int = 1,
) -> Question:
    q = Question(
        subject="math",
        question_type=question_type,
        stage=stage,
        grade=grade,
        stem_text=stem_text,
        options_json=options_json,
        answer_text=answer_text,
        solution_text=solution_text,
        notes_text=notes_text,
        formulas=formulas,
        content_provenance=provenance,
        content_fingerprint=uuid.uuid4().hex.ljust(64, "0"),
        quality_status=QuestionQuality.active,
        created_by_job_id=job.id,
    )
    db.add(q)
    db.flush()
    db.add(
        PaperQuestion(
            paper_id=paper.id,
            question_id=q.id,
            source_order=source_order,
            linked_by_job_id=job.id,
        )
    )
    db.flush()
    return q


def test_parse_and_enforce_downgrades_inconsistent_llm_auto_merge():
    qid_a, qid_b = str(uuid.uuid4()), str(uuid.uuid4())
    raw = {
        "choices": [
            {
                "finish_reason": "stop",
                "message": {
                    "role": "assistant",
                    "content": json.dumps(
                        {
                            "stem_relation": "identical",
                            "formula_status": "compatible",
                            "answer_relation": "conflict_or_error",
                            "final_decision": "auto_merge",
                            "preferred_question_id": qid_a,
                            "reason": "一方答674一方答626",
                        }
                    ),
                },
            }
        ]
    }
    verdict = _parse_and_enforce(raw, {qid_a, qid_b})
    assert verdict.final_decision == "needs_human_review"


def test_choose_authoritative_winner_prefers_human_then_original_over_ai():
    q_ai = {
        "id": uuid.uuid4(),
        "question_number": 100,
        "human_content": False,
        "manual": False,
        "original": False,
        "original_solution": False,
        "solution_images": False,
        "has_answer": True,
        "has_solution": True,
        "composer_eligible": True,
        "ready": True,
        "assessed": True,
        "difficulty": True,
        "knowledge": True,
        "linked": True,
        "edited": False,
        "has_notes": False,
        "level": "中等",
        "difficulty_label": "中等",
    }
    q_orig = {**q_ai, "id": uuid.uuid4(), "question_number": 200, "original": True, "ready": False, "assessed": False, "difficulty": False, "knowledge": False, "linked": False}
    q_human = {**q_orig, "id": uuid.uuid4(), "question_number": 300, "original": False, "human_content": True}
    assert choose_authoritative_winner([q_ai, q_orig])["id"] == q_orig["id"]
    assert choose_authoritative_winner([q_ai, q_orig, q_human])["id"] == q_human["id"]


def test_deterministic_auto_merge_missing_answers_and_complementary_consolidation(sync_session_factory):
    with sync_session_factory() as sync_db:
        p1, j1 = _seed_paper_and_job(sync_db, "模拟卷A")
        p2, j2 = _seed_paper_and_job(sync_db, "模拟卷B")

        # 组1：单边缺答案 + 排版符号差异 + 冗余独立公式 + 互补可组卷学段与备注
        q_orig = _seed_question(
            sync_db,
            p1,
            j1,
            stem_text=r"已知集合 $A=\left\{x\middle| x>0\right\}$，求 $\lim\limits_{n\to\infty}\frac{1}{n}$。",
            answer_text="$0$",
            solution_text="极限为0。",
            formulas={"items": [r"A=\{x\mid x>0\}"]},
            stage=None,
            grade=None,
            provenance={"answer": {"source": "original", "content_hash": "h1"}},
        )
        q_blank = _seed_question(
            sync_db,
            p2,
            j2,
            stem_text=r"已知集合 $A=\{x\mid x>0\}$，求 $\lim_{n→∞}\frac1n$.",
            answer_text=None,
            solution_text=None,
            notes_text="补充教学提示：基础极限",
            formulas=[],
            stage="high_school",
            grade="高三",
            source_order=2,
        )

        # 组2：双边缺答案完全同题 -> 自动合并为一题
        q_empty1 = _seed_question(sync_db, p1, j1, stem_text="求函数 $f(x)=x^2+3$ 的最小值______。", source_order=3)
        q_empty2 = _seed_question(
            sync_db, p2, j2, stem_text=r"求函数 $f(x)=x^{2}+3$ 的最小值\underline{\hspace{2em}}。", source_order=4
        )
        sync_db.commit()

        scope = {q_orig.id, q_blank.id, q_empty1.id, q_empty2.id}
        run = start_run(sync_db, mode="apply", triggered_by=USER_ID)
        sync_db.commit()
        done = execute_run(sync_db, run_id=run.id, target_question_ids=scope)
        assert done.status == "succeeded"
        assert done.deterministic_merged_groups == 2
        assert done.archived_questions == 2

        refreshed_orig = sync_db.get(Question, q_orig.id, populate_existing=True)
        refreshed_blank = sync_db.scalar(
            select(Question)
            .where(Question.id == q_blank.id)
            .execution_options(include_merged_questions=True, populate_existing=True)
        )
        assert refreshed_orig is not None and refreshed_orig.merged_into_id is None
        assert refreshed_orig.stage == "high_school" and refreshed_orig.grade == "高三"
        assert refreshed_orig.notes_text == "补充教学提示：基础极限"
        assert refreshed_blank is not None and refreshed_blank.merged_into_id == q_orig.id

        pq_count = sync_db.scalars(select(PaperQuestion).where(PaperQuestion.question_id == q_orig.id)).all()
        assert len(pq_count) == 2


def test_llm_adjudication_cache_and_conflict_case_resolution(sync_session_factory):
    with sync_session_factory() as sync_db:
        p1, j1 = _seed_paper_and_job(sync_db, "争议卷1")
        p2, j2 = _seed_paper_and_job(sync_db, "争议卷2")

        # 组1：语义等价非选择题答案 -> LLM 判 auto_merge
        q_eq1 = _seed_question(sync_db, p1, j1, stem_text="解不等式 $x^2-3x+2<0$。", answer_text="$(1,2)$")
        q_eq2 = _seed_question(sync_db, p2, j2, stem_text="解不等式 $x^2-3x+2<0$。", answer_text="$1<x<2$")

        # 组2：真实答案冲突 -> LLM 判 needs_human_review -> 进入冲突队列 -> 管理员在线修订并合并
        q_c1 = _seed_question(sync_db, p1, j1, stem_text="求数列前 $25$ 项最大和。", answer_text="$674$", source_order=2)
        q_c2 = _seed_question(sync_db, p2, j2, stem_text="求数列前 $25$ 项最大和。", answer_text="$626$", source_order=2)

        # 组3：管理员判异（永久不再提示）
        q_d1 = _seed_question(sync_db, p1, j1, stem_text="已知 $abc$ 满足 $b^2=ac$，判断是否成等比。", answer_text="D", source_order=3)
        q_d2 = _seed_question(sync_db, p2, j2, stem_text="已知 $abc$ 满足 $b^2=ac$，判断是否成等比。", answer_text="B", source_order=3)

        # 配置一个启用的虚拟聊天模型绑定
        from app.services.secrets import encrypt_secret

        enc_key = encrypt_secret("mock-test-key")
        provider = ModelProvider(
            display_name="test-dedup-provider",
            provider_type="openai_compatible",
            api_base_url="http://127.0.0.1:11434/v1",
            api_style="chat_completions",
            api_key_ciphertext=enc_key,
            api_key_mask="mock****",
            is_enabled=True,
            version=1,
            created_by=USER_ID,
            updated_by=USER_ID,
        )
        sync_db.add(provider)
        sync_db.flush()
        rev = ModelProviderRevision(
            provider_id=provider.id,
            provider_version=1,
            provider_type="openai_compatible",
            api_base_url="http://127.0.0.1:11434/v1",
            api_style="chat_completions",
            api_key_ciphertext=enc_key,
            api_key_mask="mock****",
            created_by=USER_ID,
        )
        sync_db.add(rev)
        sync_db.flush()
        sync_db.add(
            ModelProviderModel(
                provider_id=provider.id,
                model_id="mock-math-judge",
                display_name="Mock Math Judge",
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
        sync_db.add(binding)
        sync_db.flush()

        # 配置解耦局部更新测试
        cfg_resp = update_config(
            sync_db,
            DedupConfigUpdateRequest(llm_adjudication_enabled=True, model_binding_id=binding.id, daily_llm_limit=50),
        )
        assert cfg_resp.llm_adjudication_enabled is True
        assert cfg_resp.daily_llm_limit == 50
        assert cfg_resp.patrol_enabled is False
        cfg_resp2 = update_config(sync_db, DedupConfigUpdateRequest(batch_group_limit=100))
        assert cfg_resp2.batch_group_limit == 100
        assert cfg_resp2.llm_adjudication_enabled is True  # 无关字段保持不变
        assert cfg_resp2.daily_llm_limit == 50
        sync_db.commit()

        calls = {"count": 0}

        class FakeGateway:
            async def chat(self, **kwargs):
                calls["count"] += 1
                prompt = kwargs["messages"][1]["content"]
                if "x^2-3x+2" in prompt:
                    body = {
                        "stem_relation": "identical",
                        "formula_status": "compatible",
                        "answer_relation": "equivalent",
                        "final_decision": "auto_merge",
                        "preferred_question_id": None,
                        "reason": "区间与不等式写法完全等价",
                    }
                else:
                    body = {
                        "stem_relation": "identical",
                        "formula_status": "compatible",
                        "answer_relation": "conflict_or_error",
                        "final_decision": "needs_human_review",
                        "preferred_question_id": None,
                        "reason": "两份非空答案数值或选项冲突，需人工确认",
                    }
                return {"choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": json.dumps(body)}}]}

        scope = {q_eq1.id, q_eq2.id, q_c1.id, q_c2.id, q_d1.id, q_d2.id}
        run1 = start_run(sync_db, mode="apply", triggered_by=USER_ID)
        sync_db.commit()
        done1 = execute_run(sync_db, run_id=run1.id, gateway=FakeGateway(), target_question_ids=scope)
        assert done1.status == "succeeded"
        assert done1.llm_adjudicated_groups == 3
        assert done1.llm_merged_groups == 1
        assert done1.routed_to_review_groups == 2
        assert calls["count"] == 3

        # 第二次扫描：缓存命中，零重复 LLM 调用！
        run2 = start_run(sync_db, mode="preview", triggered_by=USER_ID)
        sync_db.commit()
        done2 = execute_run(sync_db, run_id=run2.id, gateway=FakeGateway(), target_question_ids=scope)
        assert done2.llm_adjudicated_groups == 0
        assert calls["count"] == 3

        cases_resp = list_cases(sync_db, status="awaiting_review")
        assert cases_resp.total == 2

        admin_id = Identity(user_id=USER_ID, role=UserRole.admin)
        for case in cases_resp.items:
            mids = {m.id for m in case.members}
            if q_c1.id in mids:
                res = resolve_case(
                    sync_db,
                    case_id=case.id,
                    body=ResolveDedupCaseRequest(
                        action="merge",
                        winner_question_id=q_c2.id,
                        answer_text="$626$",
                        notes_text="人工核验确认626正确",
                        resolution_note="订正并合并",
                    ),
                    identity=admin_id,
                )
                assert res["status"] == "resolved_merged"
            else:
                res = resolve_case(
                    sync_db,
                    case_id=case.id,
                    body=ResolveDedupCaseRequest(action="mark_distinct", resolution_note="前提不同，保留为两题"),
                    identity=admin_id,
                )
                assert res["status"] == "resolved_distinct"
        sync_db.commit()

        # 判异后再次扫描：不再生成冲突单，且计入 marked_distinct_groups
        run3 = start_run(sync_db, mode="preview", triggered_by=USER_ID)
        sync_db.commit()
        done3 = execute_run(sync_db, run_id=run3.id, gateway=FakeGateway(), target_question_ids=scope)
        assert done3.marked_distinct_groups == 1
        assert done3.routed_to_review_groups == 0
        assert list_cases(sync_db, status="awaiting_review").total == 0

        overview = get_overview(sync_db)
        assert overview.resolved_merged_cases == 1
        assert overview.resolved_distinct_cases == 1
        assert overview.cached_verdicts >= 3


def test_enable_llm_without_binding_rejected(sync_session_factory):
    with sync_session_factory() as sync_db:
        with pytest.raises(BusinessError) as exc:
            update_config(sync_db, DedupConfigUpdateRequest(llm_adjudication_enabled=True))
        assert exc.value.code == ErrorCode.VALIDATION_ERROR


async def test_dedup_api_requires_admin(client):
    from app.api.dependencies import get_current_identity
    from app.main import app

    res_admin = await client.get("/api/v1/question-dedup/overview")
    assert res_admin.status_code == 200
    body = res_admin.json()
    assert "config" in body and "active_math_questions" in body

    prev = app.dependency_overrides.get(get_current_identity)
    app.dependency_overrides[get_current_identity] = lambda: Identity(user_id=USER_ID, role=UserRole.user)
    try:
        res_user = await client.get("/api/v1/question-dedup/overview")
        assert res_user.status_code == 403
    finally:
        if prev is not None:
            app.dependency_overrides[get_current_identity] = prev
        else:
            app.dependency_overrides.pop(get_current_identity, None)
