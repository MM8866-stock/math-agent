"""AI 审核失败重试的独立验收：真实失败间隔、真实调用次数与严格解析。

按本轮已确认合同编写：
- 单个候选最多 5 次真实调用（含首次）。网络失败或超时按冻结间隔退避，
  JSON 契约错误立即带诊断重试。
- 历史快照缺 ``retry_delay_seconds`` 按 0 解释，不能被新默认值隐式升级。
- 只有网络/超时/无效输出格式可重试；``needs_review`` 语义疑问、身份不符、
  图片覆盖不足、配置问题都不技术重试。
- 严格 JSON 解析：LaTeX 反斜杠未转义即非法，不宽松解析、不自动修复。
- 等待期间不持事务与行锁；``logical_call_id``、冻结模型与审计计数保持真实。

复用 ``tests.test_ai_review_engine`` 的真实数据库 fixture（真图、真候选、
真绑定行、真发布门禁），只注入 ``reviewer`` 替换外部模型 HTTP。
"""

from __future__ import annotations

import asyncio
from copy import deepcopy
import json
import threading
import time as real_time
from types import SimpleNamespace
import uuid

import pytest
from sqlalchemy import text

from app.clients.split_constants import SECONDARY_REVIEW_PROMPT_VERSION, SECONDARY_REVIEW_PURPOSE
from app.models import ImportJob, ImportJobStatus, QuestionCandidate
from app.services.imports import ai_review as ai_review_module
from app.services.imports.ai_review import is_ai_review_retryable, run_ai_review
from app.services.imports.ai_review_config import AI_REVIEW_PROMPT_VERSION
from app.services.imports.ai_review_contract import SYSTEM_PROMPT
from app.services.imports.ai_review_safeguards import POST_REPAIR_VERIFY_SCHEMA
from app.services.imports.stages.prepare_pdf import ImportStageSuperseded
from tests import conftest, mineru_region_fixtures
from tests.committed_support import (  # noqa: F401
    committed_case as _committed_case,
    committed_module_baseline,
)
from tests.test_ai_review_current_model_recovery import _v6_pass, _v6_response
from tests.test_ai_review_engine import (
    _confirmed_candidates,
    _seed_review_binding,
)
from tests.test_ai_review_recovery import _build_recoverable, _submit
from tests.test_transcription_v6_contract import token_response


@pytest.fixture
def sessions(committed_case):
    """同步会话工厂：模块基线 + 每例结束后独占清理（N+1），每会话独立连接。"""
    del committed_case
    return conftest._get_sync_session_factory()

# 数据库用例由 ``sessions`` fixture 自行依赖 ``committed_case``；纯提示词
# 契约用例不连库，因此这里不放模块级 usefixtures，避免把不依赖数据库的断言也拖进
# 迁移引导。

RETRY_DELAY = 10
MAX_ATTEMPTS = 5


def _printed_answer(monkeypatch, answer, solution):
    """真实合成 PDF 的题干框内放入原文，即便历史粗定位没有另选答案框也不可改用生成。"""
    original = mineru_region_fixtures.standard_pdf

    def with_printed_line():
        import pymupdf

        with pymupdf.open(stream=original(), filetype="pdf") as doc:
            line = f"{answer}  {solution}".strip()
            for y in (133, 473):
                doc[0].insert_text((70, y), line, fontsize=5.5, fontname="china-s")
                # 确保完整测试文字实际落在两题各自的裁片框内。
                assert line in doc[0].get_text(clip=pymupdf.Rect(60, y - 8, 280, y + 5))
            return doc.tobytes()

    monkeypatch.setattr(mineru_region_fixtures, "standard_pdf", with_printed_line)


def _transcribed(request, answer, solution):
    """无 response_schema 的历史快照按 v6 重试；原图可见的漏转内容只走 original 修正。"""
    evidence = {"image_ids": [image["image_id"] for image in request["images"]],
                "observation": "本题题干下方的原文在初次识别时漏转"}
    payload = _v6_response(request, content_checks={"transcription": "needs_correction"})
    for field, value in (("answer", answer), ("solution", solution)):
        if value is None:
            continue
        payload["source_content"][field] = "present"
        payload["field_checks"][field + "_text"] = "missing"
        payload["corrections"].append({
            "field": field + "_text", "value": value, "source": "original", "certainty": "confirmed",
            "reason": "按同一张原图补回漏转字段", "evidence": evidence,
        })
        declared = request["bundle"].get(field + "_state")
        if declared == "source_absent":
            payload["source_conflicts"].append({
                "field": f"bundle.{field}_state", "declared": declared, "observed": "present", "evidence": evidence,
            })
    return payload


class _RecordingClock:
    """替换 ``ai_review.time``：记录真实等待秒数，不真的睡。

    ``probe`` 在每次「等待」发生时被调用，用来在同一时刻检查是否有事务/行锁。
    """

    def __init__(self, probe=None):
        self.waits: list[float] = []
        self.probe = probe

    def sleep(self, seconds: float) -> None:
        self.waits.append(seconds)
        if self.probe is not None:
            self.probe(seconds)

    def __getattr__(self, name):
        return getattr(real_time, name)


def _set_review_parameters(session, job, **parameters) -> dict:
    """改写冻结快照的请求预算；返回写入后的快照。"""

    inputs = dict(job.stage_inputs or {})
    review = dict(inputs["ai_review"])
    binding = dict(review["binding"])
    binding["request_parameters"] = {**binding["request_parameters"], **parameters}
    review["binding"] = binding
    inputs["ai_review"] = review
    job.stage_inputs = inputs
    session.commit()
    return binding


def _review_failure(request, *, code: str):
    """构造一个映射到给定问题码的注入失败。

    注入点与生产 ``_call_failure`` 的分类保持一致：``TimeoutError`` → 超时，
    ``OSError`` → 网络调用失败，非 JSON 文本 → 无效输出格式。
    """

    if code == "ai_review_timeout":
        raise TimeoutError("injected timeout")
    if code == "ai_review_call_failed":
        raise OSError("injected transport failure")
    if code == "ai_review_invalid_response":
        return "not json"
    raise AssertionError(f"unsupported injected code {code}")


def _assert_delays(waits: list[float], expected_count: int, *, delay: int = RETRY_DELAY) -> None:
    """断言等待次数与间隔长度；实际等待是 deadline 减去已流逝时间，故留毫秒级容差。"""

    assert len(waits) == expected_count, waits
    for value in waits:
        assert delay - 0.5 <= value <= delay, value


# --------------------------------------------------------------- 失败间隔与次数


def test_failure_waits_ten_seconds_between_calls_and_recovers(sessions, tmp_path, monkeypatch):
    """前四次超时各等待 10 秒，第五次成功；总调用 5 次、等待 4 次。"""

    _printed_answer(monkeypatch, "42", "")
    clock = _RecordingClock()
    monkeypatch.setattr(ai_review_module, "time", clock)

    with sessions() as session:
        seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        _seed_review_binding(session, session.get(ImportJob, job_id))
        job = session.get(ImportJob, job_id)
        _set_review_parameters(
            session, job, max_attempts=MAX_ATTEMPTS, retry_delay_seconds=RETRY_DELAY
        )

        # 每个候选各自前四次超时、第五次成功；逐题计数，避免把两个候选混在一起。
        calls: dict[str, int] = {}

        def reviewer(request):
            key = request["candidate_id"]
            calls[key] = calls.get(key, 0) + 1
            if calls[key] <= 4:
                return _review_failure(request, code="ai_review_timeout")
            return _transcribed(request, "42", None)

        run_ai_review(session, job_id, reviewer=reviewer)
        session.expire_all()

        # 每题 4 次失败 + 1 次成功 = 5 次真实调用；未耗尽的失败后各等待 10 秒。
        assert sorted(calls.values()) == [5, 5]
        _assert_delays(clock.waits, 8)
        for row in candidates:
            session.refresh(row)
            assert row.answer_text == "42" and not row.solution_text
            record = row.split_evidence["ai_review"]
            assert record["status"] == "passed"
            # 审计计数是真实调用次数，不是「1 次尝试」。
            assert record["model_calls"] == 5
        state = session.get(ImportJob, job_id).stage_states["ai_review"]
        assert state["status"] == "succeeded" and state["passed_count"] == 2


def test_exhausted_budget_stops_after_five_calls_and_fails_closed(sessions, tmp_path, monkeypatch):
    """一直超时时恰好 5 次真实调用、4 次等待，耗尽后失败关闭且不自动通过。"""

    clock = _RecordingClock()
    monkeypatch.setattr(ai_review_module, "time", clock)

    with sessions() as session:
        seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        _seed_review_binding(session, session.get(ImportJob, job_id))
        job = session.get(ImportJob, job_id)
        _seed = _set_review_parameters(
            session, job, max_attempts=MAX_ATTEMPTS, retry_delay_seconds=RETRY_DELAY
        )
        calls: list[str] = []

        def reviewer(request):
            calls.append(request["candidate_id"])
            raise TimeoutError("injected timeout")

        run_ai_review(session, job_id, reviewer=reviewer)
        session.expire_all()

        # 两个候选各 5 次真实调用；每个候选各 4 次失败间隔等待。
        assert len(calls) == 2 * MAX_ATTEMPTS
        _assert_delays(clock.waits, 4 * 2)
        for row in candidates:
            session.refresh(row)
            assert row.answer_text in (None, "")
            record = row.split_evidence["ai_review"]
            assert record["status"] == "failed"
            assert {issue["code"] for issue in record["issues"]} == {"ai_review_timeout"}
            assert record["model_calls"] == MAX_ATTEMPTS
            assert len(record["_attempts"]) == MAX_ATTEMPTS
            assert [item["status"] for item in record["_attempts"]] == ["failed"] * MAX_ATTEMPTS
        job = session.get(ImportJob, job_id)
        assert job.status is not ImportJobStatus.succeeded
        assert job.stage_states["ai_review"]["failed_count"] == 2


def test_retry_delay_defaults_to_zero_for_historical_snapshot(sessions, tmp_path, monkeypatch):
    """冻结快照缺 retry_delay_seconds 的历史任务不等待，也不被新默认值升级。"""

    clock = _RecordingClock()
    monkeypatch.setattr(ai_review_module, "time", clock)

    with sessions() as session:
        seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        _seed_review_binding(session, session.get(ImportJob, job_id))
        job = session.get(ImportJob, job_id)
        binding = _set_review_parameters(session, job, max_attempts=2)
        # 显式删除该键，模拟 0043 冻结的历史任务。
        inputs = dict(job.stage_inputs)
        review = dict(inputs["ai_review"])
        snapshot = dict(review["binding"])
        parameters = dict(snapshot["request_parameters"])
        parameters.pop("retry_delay_seconds", None)
        snapshot["request_parameters"] = parameters
        review["binding"] = snapshot
        inputs["ai_review"] = review
        job.stage_inputs = inputs
        session.commit()
        assert "retry_delay_seconds" not in snapshot["request_parameters"]

        calls: list[str] = []

        def reviewer(request):
            calls.append(request["candidate_id"])
            raise TimeoutError("injected timeout")

        run_ai_review(session, job_id, reviewer=reviewer)
        session.expire_all()

        assert len(calls) == 2 * 2
        assert clock.waits == [], "历史快照缺 delay 时必须按 0 解释，不等待"
        assert binding["request_parameters"]["max_attempts"] == 2


def test_wait_releases_transaction_and_row_lock(sessions, tmp_path, monkeypatch):
    """等待发生在事务与行锁之外：同一时刻另一个会话能立刻锁住同一任务行。"""

    probe_results: list[str] = []
    with sessions() as session:
        seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        _seed_review_binding(session, session.get(ImportJob, job_id))
        job = session.get(ImportJob, job_id)
        _set_review_parameters(
            session, job, max_attempts=MAX_ATTEMPTS, retry_delay_seconds=RETRY_DELAY
        )

        def probe(seconds):
            # 主会话此刻不得持有打开的事务。
            probe_results.append("in_transaction" if session.in_transaction() else "clean")
            with sessions() as other:
                # NOWAIT：若主会话仍持锁则立刻抛错，而不是阻塞。
                other.execute(
                    text("SELECT id FROM import_jobs WHERE id = :job FOR UPDATE NOWAIT"),
                    {"job": str(job_id)},
                )
                probe_results.append("lock_free")
                other.rollback()

        clock = _RecordingClock(probe=probe)
        monkeypatch.setattr(ai_review_module, "time", clock)
        calls: list[str] = []

        def reviewer(request):
            calls.append(request["candidate_id"])
            if len(calls) == 1:
                raise TimeoutError("injected timeout")
            return _v6_response(request)

        run_ai_review(session, job_id, reviewer=reviewer)

        assert probe_results, "至少应发生一次失败间隔等待"
        assert set(probe_results) == {"clean", "lock_free"}


def test_logical_call_id_and_frozen_model_stay_stable_across_retries(sessions, tmp_path, monkeypatch):
    """重试复用同一 logical_call_id 与同一冻结模型，不换模型、不重置计费身份。"""

    clock = _RecordingClock()
    monkeypatch.setattr(ai_review_module, "time", clock)

    with sessions() as session:
        seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        snapshot = _seed_review_binding(session, session.get(ImportJob, job_id))
        job = session.get(ImportJob, job_id)
        _set_review_parameters(
            session, job, max_attempts=3, retry_delay_seconds=RETRY_DELAY
        )
        seen: list[dict] = []

        def reviewer(request):
            seen.append(request["model"])
            if len(seen) < 3:
                raise TimeoutError("injected timeout")
            return _v6_response(request)

        run_ai_review(session, job_id, reviewer=reviewer)
        session.expire_all()

        assert len({item["binding_id"] for item in seen}) == 1
        assert {item["binding_id"] for item in seen} == {snapshot["binding_id"]}
        target = session.get(QuestionCandidate, candidates[0].id)
        record = target.split_evidence["ai_review"]
        entry = session.get(ImportJob, job_id).stage_states["ai_review"]["questions"][str(target.id)]
        assert record["logical_call_id"] == entry["logical_call_id"]
        assert uuid.UUID(record["logical_call_id"])


# ------------------------------------------------------------- 可重试与不可重试


@pytest.mark.parametrize("code,backoff", [
    ("ai_review_timeout", True), ("ai_review_call_failed", True), ("ai_review_invalid_response", False),
])
def test_technical_failures_are_retried(sessions, tmp_path, monkeypatch, code, backoff):
    """外部传输异常遵循冻结间隔，模型格式错误可立即重试。"""

    clock = _RecordingClock()
    monkeypatch.setattr(ai_review_module, "time", clock)

    with sessions() as session:
        seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        _seed_review_binding(session, session.get(ImportJob, job_id))
        job = session.get(ImportJob, job_id)
        _set_review_parameters(
            session, job, max_attempts=MAX_ATTEMPTS, retry_delay_seconds=RETRY_DELAY
        )
        calls: list[str] = []

        def reviewer(request):
            calls.append(request["candidate_id"])
            return _review_failure(request, code=code)

        run_ai_review(session, job_id, reviewer=reviewer)
        session.expire_all()
        assert len(calls) == 2 * MAX_ATTEMPTS
        _assert_delays(clock.waits, (MAX_ATTEMPTS - 1) * 2 if backoff else 0)
        for row in candidates:
            session.refresh(row)
            record = row.split_evidence["ai_review"]
            assert {issue["code"] for issue in record["issues"]} == {code}
            assert record["model_calls"] == MAX_ATTEMPTS
            assert is_ai_review_retryable(row, session.get(ImportJob, job_id)) is True


def test_semantic_needs_review_is_not_technically_retried(sessions, tmp_path, monkeypatch):
    """模型给出合法的 needs_review 语义疑问时只调用一次，不按技术失败重试。"""

    clock = _RecordingClock()
    monkeypatch.setattr(ai_review_module, "time", clock)

    with sessions() as session:
        seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        _seed_review_binding(session, session.get(ImportJob, job_id))
        job = session.get(ImportJob, job_id)
        _set_review_parameters(
            session, job, max_attempts=MAX_ATTEMPTS, retry_delay_seconds=RETRY_DELAY
        )
        calls: list[str] = []

        def reviewer(request):
            calls.append(request["candidate_id"])
            # 原图疑似有答案、当前候选为空且无法准确转写，合法 unresolved 不触发技术重试。
            evidence = {"image_ids": [request["images"][0]["image_id"]], "observation": "答案区域无法辨清"}
            return _v6_response(
                request, source_content={"answer": "uncertain"}, field_checks={"answer_text": "uncertain"},
                issues=[{"field": "answer_text", "certainty": "uncertain", "code": "answer_uncertain",
                         "message": "原文答案不清晰", "evidence": evidence, "affected_fields": ["answer_text"]}],
                unresolved=[{"field": "answer_text", "code": "source_unreadable",
                             "message": "不能准确转写答案", "evidence": evidence, "affected_fields": ["answer_text"]}],
            )

        run_ai_review(session, job_id, reviewer=reviewer)
        session.expire_all()

        assert len(calls) == 2, "语义疑问不得触发技术重试"
        assert clock.waits == []
        for row in candidates:
            session.refresh(row)
            record = row.split_evidence["ai_review"]
            assert record["status"] == "needs_review"
            assert record["model_calls"] == 1
            assert is_ai_review_retryable(row, session.get(ImportJob, job_id)) is False


@pytest.mark.parametrize(
    "field,value",
    [
        ("bundle_hash", "0" * 64),
        ("inspected_image_ids", ["unknown-image"]),
    ],
)
def test_identity_and_image_coverage_failures_are_not_retried(
    sessions, tmp_path, monkeypatch, field, value
):
    """身份不符与图片覆盖不足是可判定的协议错误，不消耗剩余调用次数。"""

    clock = _RecordingClock()
    monkeypatch.setattr(ai_review_module, "time", clock)

    with sessions() as session:
        seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        _seed_review_binding(session, session.get(ImportJob, job_id))
        job = session.get(ImportJob, job_id)
        _set_review_parameters(
            session, job, max_attempts=MAX_ATTEMPTS, retry_delay_seconds=RETRY_DELAY
        )
        calls: list[str] = []

        def reviewer(request):
            calls.append(request["candidate_id"])
            return {**_v6_response(request), field: value}

        run_ai_review(session, job_id, reviewer=reviewer)
        session.expire_all()

        assert len(calls) == 2, f"{field} 不符不得重试"
        assert clock.waits == []
        for row in candidates:
            session.refresh(row)
            record = row.split_evidence["ai_review"]
            assert record["status"] == "failed"
            assert record["model_calls"] == 1
            assert is_ai_review_retryable(row, session.get(ImportJob, job_id)) is False


def test_configuration_failure_is_not_retried_and_calls_nothing(sessions, tmp_path, monkeypatch):
    """冻结绑定不可用时 0 次真实调用、0 次等待，直接失败关闭。"""

    from app.models import ModelBinding

    clock = _RecordingClock()
    monkeypatch.setattr(ai_review_module, "time", clock)

    with sessions() as session:
        seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        snapshot = _seed_review_binding(session, session.get(ImportJob, job_id))
        job = session.get(ImportJob, job_id)
        _set_review_parameters(
            session, job, max_attempts=MAX_ATTEMPTS, retry_delay_seconds=RETRY_DELAY
        )
        binding = session.get(ModelBinding, uuid.UUID(snapshot["binding_id"]))
        binding.is_enabled = False
        session.commit()
        calls: list[str] = []

        run_ai_review(
            session, job_id,
            reviewer=lambda request: calls.append(request["candidate_id"]),
        )
        session.expire_all()

        assert calls == [] and clock.waits == []
        for row in candidates:
            session.refresh(row)
            assert row.split_evidence["ai_review"]["status"] == "failed"
            assert is_ai_review_retryable(row, session.get(ImportJob, job_id)) is False


def test_retryable_helper_selects_only_unexhausted_technical_failures(sessions, tmp_path, monkeypatch):
    """``is_ai_review_retryable`` 只认技术失败码，且要求冻结记录仍然有效。"""

    clock = _RecordingClock()
    monkeypatch.setattr(ai_review_module, "time", clock)

    with sessions() as session:
        seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        _seed_review_binding(session, session.get(ImportJob, job_id))
        job = session.get(ImportJob, job_id)
        _set_review_parameters(session, job, max_attempts=2, retry_delay_seconds=0)
        run_ai_review(
            session, job_id,
            reviewer=lambda request: _review_failure(request, code="ai_review_call_failed")
            if request["candidate_id"] == str(candidates[0].id)
            else _v6_response(request),
        )
        session.expire_all()
        job = session.get(ImportJob, job_id)
        failed, passed = session.get(QuestionCandidate, candidates[0].id), session.get(QuestionCandidate, candidates[1].id)

        assert is_ai_review_retryable(failed, job) is True
        assert is_ai_review_retryable(passed, job) is False

        # 耗尽预算的失败仍属于可恢复目标（显式重审重新给独立预算）。
        evidence = dict(failed.split_evidence)
        record = dict(evidence["ai_review"])
        record["issues"] = [{"code": "ai_review_budget_exhausted", "message": "用尽"}]
        evidence["ai_review"] = record
        failed.split_evidence = evidence
        session.commit()
        assert is_ai_review_retryable(failed, session.get(ImportJob, job_id)) is True

        # 非技术问题码（来源/素材/配置）不得冒充可恢复的技术失败。
        for code in (
            "ai_review_source_invalid", "ai_review_model_unavailable",
            "ai_review_model_mismatch", "ai_review_structural_gate",
        ):
            evidence = dict(failed.split_evidence)
            record = dict(evidence["ai_review"])
            record["issues"] = [{"code": code, "message": "非技术"}]
            evidence["ai_review"] = record
            failed.split_evidence = evidence
            session.commit()
            assert is_ai_review_retryable(failed, session.get(ImportJob, job_id)) is False, code


# ------------------------------------------------------------------ 严格解析


def test_unescaped_latex_backslash_is_strictly_rejected_without_repair(sessions, tmp_path, monkeypatch):
    """LaTeX 反斜杠未按 JSON 转义即非法：严格失败，不自动补反斜杠。"""

    _printed_answer(monkeypatch, r"\cdot", r"a\cdot b")
    clock = _RecordingClock()
    monkeypatch.setattr(ai_review_module, "time", clock)

    with sessions() as session:
        seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        _seed_review_binding(session, session.get(ImportJob, job_id))
        job = session.get(ImportJob, job_id)
        _set_review_parameters(session, job, max_attempts=2, retry_delay_seconds=RETRY_DELAY)
        seen_feedback = []

        def reviewer(request):
            if request["messages"][-1]["role"] == "user" and isinstance(request["messages"][-1]["content"], str):
                seen_feedback.append(request["messages"][-1]["content"])
            payload = _transcribed(request, r"\cdot", r"a\cdot b")
            text = json.dumps(payload, ensure_ascii=False)
            # 把合法的 "\\cdot" 改写成非法的 "\cdot"，制造严格 JSON 非法转义。
            assert '"\\\\cdot"' in text
            return text.replace('"\\\\cdot"', '"\\cdot"')

        run_ai_review(session, job_id, reviewer=reviewer)
        session.expire_all()
        assert clock.waits == []
        assert len(seen_feedback) == len(candidates)
        for feedback in seen_feedback:
            assert "反斜杠" in feedback and r"\\frac" in feedback
            assert "generated_answer" not in feedback
        for row in candidates:
            session.refresh(row)
            record = row.split_evidence["ai_review"]
            assert record["status"] == "failed"
            assert {issue["code"] for issue in record["issues"]} == {"ai_review_invalid_response"}
            # 严格解析不得修补出内容。
            assert row.answer_text in (None, "")
            assert row.solution_text in (None, "")
            # 非法输出属于可重试技术失败：恰好用满 2 次。
            assert record["model_calls"] == 2


def test_correctly_escaped_latex_backslash_is_accepted_verbatim(sessions, tmp_path, monkeypatch):
    """正确转义的 LaTeX 文本按原意解析并逐字保存。"""

    _printed_answer(monkeypatch, r"$\frac{1}{2}\cdot 6$", r"由 $6\cdot 7$ 得")

    with sessions() as session:
        seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        _seed_review_binding(session, session.get(ImportJob, job_id))
        job = session.get(ImportJob, job_id)
        binding = _set_review_parameters(session, job, max_attempts=5, retry_delay_seconds=0)
        # 两个核心字段一起修正必须有独立二审；只模拟外部回包，保留真实身份绑定与核图门禁。
        secondary = {**binding, "binding_id": str(uuid.uuid4()), "purpose": SECONDARY_REVIEW_PURPOSE,
                     "requested_purpose": SECONDARY_REVIEW_PURPOSE,
                     "request_parameters": {**binding["request_parameters"],
                                            "prompt_version": SECONDARY_REVIEW_PROMPT_VERSION}}
        job.stage_inputs = {**job.stage_inputs, "ai_review": {**job.stage_inputs["ai_review"],
                                                              "secondary_review": secondary}}
        session.commit()

        def reviewer(request):
            return json.dumps(_transcribed(request, r"$\frac{1}{2}\cdot 6$", r"由 $6\cdot 7$ 得"), ensure_ascii=False)

        def verify(request):
            assert request["schema"] == POST_REPAIR_VERIFY_SCHEMA
            assert request["model"]["purpose"] == SECONDARY_REVIEW_PURPOSE
            return {
                "schema_version": POST_REPAIR_VERIFY_SCHEMA, "echo_token": request["echo_token"],
                "inspected_image_ids": [image["image_id"] for image in request["images"]],
                "verified": True, "issues": [],
            }

        run_ai_review(session, job_id, reviewer=reviewer, post_repair_verifier=verify)
        session.expire_all()
        for row in candidates:
            session.refresh(row)
            assert row.answer_text == r"$\frac{1}{2}\cdot 6$", row.split_evidence["ai_review"]["issues"]
            assert row.solution_text == r"由 $6\cdot 7$ 得"
            assert row.split_evidence["ai_review"]["status"] == "passed"
            assert row.split_evidence["ai_review"]["post_repair_verification"]["verified"] is True
            assert row.split_evidence["ai_review"]["model_calls"] == 2


def test_prompt_requires_latex_and_strict_json_self_check():
    """系统提示词同时包含 LaTeX 语法自检与严格 JSON 转义自检，且禁止接收端修复。"""

    assert r"\cdot" in SYSTEM_PROMPT
    assert "LaTeX" in SYSTEM_PROMPT
    # 两个独立自检必须都在。
    assert "数学表达与序列化自检" in SYSTEM_PROMPT
    assert "严格 JSON 转义" in SYSTEM_PROMPT
    # 精简提示词后保留同义约束：不得依赖接收端宽松解析或代为修复 JSON。
    assert "不依赖宽松解析" in SYSTEM_PROMPT
    assert "修复JSON" in SYSTEM_PROMPT
    assert AI_REVIEW_PROMPT_VERSION == "question-ai-review-v1"


# ---------------------------------------------- 失败间隔取消/CAS 与重审断点预算


@pytest.mark.parametrize("change", ["cancel", "attempt_token"])
def test_retry_wait_revalidates_job_before_another_paid_call(sessions, tmp_path, monkeypatch, change):
    """另一真实连接在等待时取消/换 token，第二次模型调用不得发生。"""
    with sessions() as db:
        _, job_id, candidates, _ = _confirmed_candidates(db, tmp_path, monkeypatch)
        _seed_review_binding(db, db.get(ImportJob, job_id))
        _set_review_parameters(db, db.get(ImportJob, job_id), max_attempts=5, retry_delay_seconds=10)
        calls = []

        def change_job(_seconds):
            assert not db.in_transaction()
            with sessions() as other:
                job = other.get(ImportJob, job_id, with_for_update=True)
                if change == "cancel":
                    job.cancel_requested = True
                else:
                    states = deepcopy(job.stage_states)
                    states["ai_review"]["attempt_token"] = str(uuid.uuid4())
                    job.stage_states = states
                other.commit()

        monkeypatch.setattr(ai_review_module, "time", _RecordingClock(probe=change_job))

        def timeout(request):
            calls.append(request["candidate_id"])
            raise TimeoutError("failure before concurrent change")

        with pytest.raises(ImportStageSuperseded):
            ai_review_module.run_ai_review(db, job_id, reviewer=timeout)
        assert len(calls) == 1
        db.expire_all()
        for row in candidates:
            current = db.get(QuestionCandidate, row.id)
            assert not current.answer_text
            assert not current.solution_text
        assert db.get(ImportJob, job_id).stage_states["ai_review"]["questions"][calls[0]]["model_calls"] == 1


def test_retry_wait_preserves_concurrent_human_edit(sessions, tmp_path, monkeypatch):
    """等待中人工改正文升版，旧 claim 不再付费或覆盖新正文；其他题继续。"""
    with sessions() as db:
        _, job_id, candidates, _ = _confirmed_candidates(db, tmp_path, monkeypatch)
        _seed_review_binding(db, db.get(ImportJob, job_id))
        _set_review_parameters(db, db.get(ImportJob, job_id), max_attempts=5, retry_delay_seconds=10)
        target = str(candidates[0].id)
        calls = []

        def edit(_seconds):
            assert not db.in_transaction()
            with sessions() as other:
                row = other.get(QuestionCandidate, uuid.UUID(target), with_for_update=True)
                row.stem_text = "人工修订后的题干，不允许旧审核覆盖"
                other.commit()

        monkeypatch.setattr(ai_review_module, "time", _RecordingClock(probe=edit))

        def reviewer(request):
            calls.append(request["candidate_id"])
            if request["candidate_id"] == target:
                raise TimeoutError("failure before human edit")
            return token_response(_v6_pass(request), request)

        ai_review_module.run_ai_review(db, job_id, reviewer=reviewer)
        db.expire_all()
        row = db.get(QuestionCandidate, uuid.UUID(target))
        assert row.stem_text == "人工修订后的题干，不允许旧审核覆盖"
        assert not row.answer_text and not row.solution_text
        assert calls.count(target) == 1
        assert len(calls) == len(candidates)
        job = db.get(ImportJob, job_id)
        assert job.stage_states["ai_review"]["questions"][target]["status"] == "stale"
        assert all(
            ai_review_module.current_ai_review_passed(candidate, job)
            for candidate in candidates
            if str(candidate.id) != target
        )


class _WorkerInterrupted(BaseException):
    """模拟 run 异常退出，不由单题 Exception 分类吞掉。"""


def test_same_operation_resume_keeps_spent_budget_logical_id_and_deadline(sessions, tmp_path, monkeypatch):
    """失败后的等待中断，重提同 op 不刷新预算，恢复仍共五次而非重新五次。"""
    with sessions() as db:
        job_id, candidates, _ = _build_recoverable(db, tmp_path, monkeypatch)
        operation = uuid.uuid4()
        _, dispatch = asyncio.run(_submit(job_id, operation))
        assert dispatch is True
        db.expire_all()
        target = str(candidates[0].id)
        frozen_inputs = deepcopy(db.get(ImportJob, job_id).stage_inputs)
        db.commit()
        calls = []
        interrupted = {}

        def interrupt(_seconds):
            assert not db.in_transaction()
            with sessions() as other:
                state = other.get(ImportJob, job_id).stage_states["ai_review"]
                interrupted.update(deepcopy(state["questions"][target]))
            raise _WorkerInterrupted()

        monkeypatch.setattr(ai_review_module, "time", _RecordingClock(probe=interrupt))

        def reviewer(request):
            calls.append(request["candidate_id"])
            if request["candidate_id"] == target:
                raise TimeoutError("recoverable transport timeout")
            return token_response(_v6_pass(request), request)

        with pytest.raises(_WorkerInterrupted):
            ai_review_module.run_ai_review(db, job_id, reviewer=reviewer)
        assert calls == [target]
        assert interrupted["model_calls"] == 1
        assert interrupted["retry_not_before"]
        _, replay_dispatch = asyncio.run(_submit(job_id, operation))
        assert replay_dispatch is False
        db.expire_all()
        pending = db.get(ImportJob, job_id).stage_states["ai_review"]
        assert pending["status"] == "pending"
        assert pending["questions"][target]["retry_not_before"] == interrupted["retry_not_before"]
        db.commit()
        resumed_entries = []

        def inspect_resume(_seconds):
            assert not db.in_transaction()
            with sessions() as other:
                entry = other.get(ImportJob, job_id).stage_states["ai_review"]["questions"][target]
                resumed_entries.append(deepcopy(entry))

        clock = _RecordingClock(probe=inspect_resume)
        monkeypatch.setattr(ai_review_module, "time", clock)
        ai_review_module.run_ai_review(db, job_id, reviewer=reviewer)
        db.expire_all()
        first_resume = resumed_entries[0]
        assert first_resume["retry_not_before"] == interrupted["retry_not_before"]
        assert first_resume["logical_call_id"] == interrupted["logical_call_id"]
        assert first_resume["model_calls"] == 1
        assert calls.count(target) == 5
        record = db.get(QuestionCandidate, uuid.UUID(target)).split_evidence["ai_review"]
        assert record["status"] == "failed" and record["model_calls"] == 5
        assert record["logical_call_id"] == interrupted["logical_call_id"]
        assert len(record["_attempts"]) == 5
        assert len(clock.waits) == 4
        assert db.get(ImportJob, job_id).stage_inputs == frozen_inputs


# ---------------------------------------------- 并发重试队列、反馈预算与派发去重（纯单测）


def test_p1_ai_review_retry_queue_caps_prepared_requests_and_rolls_back_before_wait(monkeypatch):
    """P1+P2: 等待重试的已准备请求与在途请求合计不超过并发上限；异常退出时先 rollback 再等线程。"""

    active_prepared = 0
    peak_prepared = 0
    cids = tuple(uuid.uuid4() for _ in range(10))
    run = ai_review_module._Run(
        job_id=uuid.uuid4(), token="tok", owner="own", executor="exe",
        config_fingerprint="cfg", source_fingerprint="src",
        binding={"request_parameters": {"max_attempts": 2, "retry_delay_seconds": 0.05}},
        candidate_ids=cids,
    )

    class DummyDb:
        def __init__(self):
            self.events: list[str] = []

        def rollback(self):
            self.events.append("rollback")

    monkeypatch.setattr(ai_review_module, "_claim_candidate", lambda db, r, cid: SimpleNamespace(candidate_id=cid, blockers=()))
    monkeypatch.setattr(ai_review_module, "_reserve", lambda db, r, claim: (1, uuid.uuid4()))
    monkeypatch.setattr(ai_review_module, "_note_attempt", lambda db, r, claim, attempt, *, retry: None)
    monkeypatch.setattr(ai_review_module, "evaluate_response", lambda raw, req, *, blockers: SimpleNamespace(status="passed"))

    def fake_prepare(db, r, claim, *, injected):
        nonlocal active_prepared, peak_prepared
        active_prepared += 1
        peak_prepared = max(peak_prepared, active_prepared)
        return {"candidate_id": str(claim.candidate_id), "bundle": {"problems": []}, "messages": []}, SimpleNamespace()

    def fake_save(db, r, claim, request, decision, attempts, *, post_repair_verification=None):
        nonlocal active_prepared
        active_prepared -= 1

    monkeypatch.setattr(ai_review_module, "_prepare", fake_prepare)
    monkeypatch.setattr(ai_review_module, "_save", fake_save)

    seen_calls: dict[str, int] = {}

    def flaky_network(r, model, request, logical_id):
        cid = request["candidate_id"]
        seen_calls[cid] = seen_calls.get(cid, 0) + 1
        if seen_calls[cid] == 1:
            raise TimeoutError("fast transient error")
        return {"ok": True}

    monkeypatch.setattr(ai_review_module, "_network_review", flaky_network)
    ai_review_module._run_candidates_concurrently(DummyDb(), run, concurrency=3)
    assert peak_prepared <= 3

    # 验证异常退出时先 rollback 再等待慢线程结束（由 rollback 释放慢线程，确定性同步无时间竞态）。
    slow_started = threading.Event()
    slow_release = threading.Event()

    class SyncDb(DummyDb):
        def rollback(self):
            super().rollback()
            slow_release.set()

    db = SyncDb()
    cids2 = tuple(uuid.uuid4() for _ in range(2))
    run2 = ai_review_module._Run(
        job_id=uuid.uuid4(), token="tok", owner="own", executor="exe",
        config_fingerprint="cfg", source_fingerprint="src",
        binding={"request_parameters": {"max_attempts": 2, "retry_delay_seconds": 0}},
        candidate_ids=cids2,
    )

    def net_slow_and_fast(r, model, request, logical_id):
        if request["candidate_id"] == str(cids2[0]):
            slow_started.set()
            assert slow_release.wait(timeout=2.0)
            db.events.append("slow_done")
            return {"ok": True}
        assert slow_started.wait(timeout=2.0)
        return {"ok": True}

    def note_raises(db_arg, r, claim, attempt, *, retry):
        if claim.candidate_id == cids2[1]:
            raise ImportStageSuperseded("STALE", "cancelled", retryable=False)

    monkeypatch.setattr(ai_review_module, "_network_review", net_slow_and_fast)
    monkeypatch.setattr(ai_review_module, "_note_attempt", note_raises)
    with pytest.raises(ImportStageSuperseded):
        ai_review_module._run_candidates_concurrently(db, run2, concurrency=2)
    assert "rollback" in db.events and "slow_done" in db.events
    assert db.events.index("rollback") < db.events.index("slow_done")


def test_p2_ai_review_retry_feedback_respects_frozen_char_budget():
    """P2-7: 逐题审核重试反馈必须计入冻结的 max_input_chars 预算，剩余空间不足时省略。"""
    tight_request = {
        "messages": [{"role": "system", "content": "sys"}, {"role": "user", "content": "data"}],
        "_prompt_char_count": 995,
        "_max_input_chars": 1000,
    }
    res_tight = ai_review_module._with_retry_feedback(tight_request, "field_checks.stem_text invalid")
    assert len(res_tight["messages"]) == 2

    roomy_request = {
        "messages": [{"role": "system", "content": "sys"}, {"role": "user", "content": "data"}],
        "_prompt_char_count": 900,
        "_max_input_chars": 1000,
    }
    res_roomy = ai_review_module._with_retry_feedback(roomy_request, "x" * 300)
    assert len(res_roomy["messages"]) == 3
    appended = res_roomy["messages"][-1]["content"]
    assert 900 + len(appended) <= 1000


def test_duplicate_mineru_dispatch_raises_superseded_and_does_not_fail_running_job(monkeypatch):
    """重复派发命中 MINERU_IN_PROGRESS 必须作为 ImportStageSuperseded 退出，不得把运行中的任务误杀为 IMPORT_STAGE_UNEXPECTED。"""
    from app.models import ImportJobStage
    from app.services.imports.layout_config import mineru_layout_config
    from app.services.imports.stages.prepare_pdf import ImportStageError
    from app.tasks.import_pipeline import dispatcher

    job_id = uuid.uuid4()
    job = SimpleNamespace(
        id=job_id,
        paper_id=uuid.uuid4(),
        status=ImportJobStatus.running,
        current_stage=ImportJobStage.mineru,
        cancel_requested=False,
        error_code=None,
        error_detail=None,
        trace_id="0" * 32,
        stage_inputs={
            "pipeline_version": "mineru-region-v1",
            "recognition_mode": "rule_assembly",
            "layout_config": mineru_layout_config(),
        },
        stage_states={"mineru": {"status": "running", "attempt_token": "live-token"}},
        stage_outputs={},
    )

    class FakeDb:
        def get(self, model, ident, **kwargs):
            return job if ident == job_id else None

        def commit(self):
            pass

        def rollback(self):
            pass

        def add(self, obj):
            pass

    def raise_in_progress(_db, _job_id, _stage):
        exc = ImportStageSuperseded("MINERU_IN_PROGRESS", "MinerU 阶段仍在处理中", retryable=False)
        assert isinstance(exc, ImportStageError)
        raise exc

    monkeypatch.setattr(dispatcher, "_run_stage", raise_in_progress)
    monkeypatch.setattr(dispatcher, "restore_import_trace", lambda _db, _job: "0" * 32)
    assert dispatcher.run_import_job(FakeDb(), job_id) is False
    assert job.status is ImportJobStatus.running
    assert job.error_code is None
    assert job.stage_states["mineru"]["status"] == "running"
