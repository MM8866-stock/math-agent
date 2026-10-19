"""正式双路识别的有界执行与持久化边界。

网络执行器只接收独立值，不得捕获 Session。所有写入在当前 attempt 下逐题
合并，复核领取先提交；远端结果丢失时宁可转人工，也不再发起第二次。
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from contextvars import copy_context
from dataclasses import dataclass
from datetime import datetime, timezone
import time
import uuid

from sqlalchemy.orm import Session

from app.models import ImportJob, ImportJobStage
from app.services.imports.recognition_compare import (
    ComparisonInvalid, compare_exact, validate_comparison, validate_recheck,
)

NAMESPACE = "recognition_review"
SCHEMA = "recognition-review-v1"


class ReviewSuperseded(RuntimeError):
    """任务、材料或执行令牌已经改变。"""


@dataclass(frozen=True)
class ReviewIdentity:
    job_id: uuid.UUID
    attempt_token: str
    question_key: str
    revision: str
    source_digest: str


def review_required(inputs: object) -> bool:
    return isinstance(inputs, dict) and isinstance(inputs.get(NAMESPACE), dict) and inputs[NAMESPACE].get("schema") == SCHEMA


def _side(call, value) -> dict:
    started = time.monotonic()
    try:
        result = call(deepcopy(value))
        return {"status": "succeeded", "result": result, "seconds": time.monotonic() - started, "error": None}
    except Exception:
        # 不把 provider 异常（可能包含请求头／凭证／URL）写进用户证据。
        return {"status": "failed", "result": None, "seconds": time.monotonic() - started, "error": "recognition_failed"}


def independent_sides(*, a_call, a_input, b_call, b_input, saved=None) -> dict:
    """同题两路同时提交；成功证据复用，单路异常不取消另一路。"""
    results = deepcopy(saved or {})
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="recognition-review") as pool:
        futures = {}
        for name, call, value in (("a", a_call, a_input), ("b", b_call, b_input)):
            if (results.get(name) or {}).get("status") != "succeeded":
                # 每次提交独立快照，不能让并发的 a/b 共用同一个 Context。
                futures[name] = pool.submit(copy_context().run, _side, call, value)
        for name, future in futures.items():
            results[name] = future.result()
    return results


def comparison_result(a: dict, b: dict, compare_call) -> dict:
    if a.get("status") != "succeeded" or b.get("status") != "succeeded":
        return {"status": "incomplete", "conflicts": [], "error": "recognition_incomplete"}
    baseline = compare_exact(a.get("result"), b.get("result"))
    if baseline["status"] != "conflicted":
        return baseline
    try:
        raw = compare_call({"a": deepcopy(a["result"]), "b": deepcopy(b["result"])})
        return validate_comparison(raw, a["result"], b["result"])
    except Exception:
        return {"status": "incomplete", "conflicts": baseline["conflicts"], "error": "comparison_failed"}


def _locked(db: Session, identity: ReviewIdentity):
    job = db.get(ImportJob, identity.job_id, with_for_update=True, populate_existing=True)
    state = ((job.stage_states or {}).get("extracting_questions") or {}) if job else {}
    if (job is None or job.cancel_requested or job.current_stage != ImportJobStage.extracting_questions
            or state.get("attempt_token") != identity.attempt_token or not review_required(job.stage_inputs)):
        db.rollback()
        raise ReviewSuperseded("recognition attempt is no longer current")
    outputs = deepcopy(job.stage_outputs or {})
    review = outputs.setdefault(NAMESPACE, {"schema": SCHEMA, "questions": {}})
    entry = review["questions"].get(identity.question_key)
    if entry is not None and (entry.get("revision") != identity.revision or entry.get("source_digest") != identity.source_digest):
        db.rollback()
        raise ReviewSuperseded("frozen question identity changed")
    if entry and entry.get('material'):
        from app.services.imports.recognition_execution import current_material
        try:
            current_material(db, job, identity.question_key)
        except (KeyError, TypeError, ValueError):
            db.rollback()
            raise ReviewSuperseded('authoritative recognition source changed') from None
    return job, outputs, review, deepcopy(entry or {})


def save_evidence(db: Session, identity: ReviewIdentity, *, evidence: dict) -> dict:
    """只写识别证据；不更新候选或人工编辑。禁止覆盖领取账本。"""
    if set(evidence) - {"a", "b", "comparison", "images", "source_order", "question_no"}:
        raise ValueError("unsupported recognition evidence field")
    job, outputs, review, entry = _locked(db, identity)
    for field, value in evidence.items():
        prior = entry.get(field)
        immutable = (
            field in {"images", "source_order", "question_no"}
            or (field in {"a", "b"} and isinstance(prior, dict) and prior.get("status") == "succeeded")
            or (field == "comparison" and (entry.get("recheck") or {}).get("call_count", 0) != 0)
        )
        if immutable and prior is not None and prior != value:
            db.rollback()
            raise ReviewSuperseded("committed recognition evidence cannot be replaced")
    entry.update(deepcopy(evidence))
    entry.update({"question_key": identity.question_key, "revision": identity.revision,
                  "source_digest": identity.source_digest})
    review["questions"][identity.question_key] = entry
    job.stage_outputs = outputs
    db.commit()
    return deepcopy(entry)


def claim_recheck(db: Session, identity: ReviewIdentity) -> str | None:
    """数据库行锁内领取并提交后才能发送；恢复不清零调用次数。"""
    job, outputs, review, entry = _locked(db, identity)
    comparison = entry.get("comparison") or {}
    previous = entry.get("recheck") or {}
    if comparison.get("status") != "conflicted" or not comparison.get("conflicts") or previous.get("call_count", 0) != 0:
        db.commit()
        return None
    token = str(uuid.uuid4())
    entry["recheck"] = {"status": "claimed", "claim_token": token, "call_count": 1,
                        "attempt_token": identity.attempt_token,
                        "attempt_owner": ((job.stage_states or {}).get("extracting_questions") or {}).get("attempt_owner"),
                        "claimed_at": datetime.now(timezone.utc).isoformat()}
    review["questions"][identity.question_key] = entry
    job.stage_outputs = outputs
    db.commit()
    return token


def finish_recheck(db: Session, identity: ReviewIdentity, token: str, result: dict) -> dict:
    job, outputs, review, entry = _locked(db, identity)
    prior = entry.get("recheck") or {}
    if prior.get("claim_token") != token or prior.get("status") != "claimed":
        db.rollback()
        raise ReviewSuperseded("recheck claim is no longer current")
    if result.get("status") not in {"succeeded", "uncertain", "failed", "outcome_unknown"}:
        db.rollback()
        raise ValueError("invalid recheck outcome")
    entry["recheck"] = {**deepcopy(result), **prior, "status": result["status"],
                        "finished_at": datetime.now(timezone.utc).isoformat()}
    review["questions"][identity.question_key] = entry
    job.stage_outputs = outputs
    db.commit()
    return deepcopy(entry["recheck"])


def run_recheck_once(db: Session, identity: ReviewIdentity, *, invoke, request: dict, student: bool, store_raw=None) -> dict | None:
    """invoke 必须是禁重试／禁 fallback 的单次网关；数据库提交失败不调用。"""
    token = claim_recheck(db, identity)
    if token is None:
        return None
    raw_ref = None
    started = time.monotonic()
    try:
        raw = invoke(deepcopy(request))
        if store_raw is not None:
            raw_ref = store_raw(raw)
        result = validate_recheck(raw, request["comparison"], student=student)
    except ComparisonInvalid:
        result = {"status": "failed", "error": "invalid_recheck_response"}
    except Exception:
        result = {"status": "outcome_unknown", "error": "recheck_outcome_unknown"}
    result['seconds'] = time.monotonic() - started
    if raw_ref is not None:
        result['evidence'] = raw_ref
    return finish_recheck(db, identity, token, result)


def recover_claim(db: Session, identity: ReviewIdentity) -> dict | None:
    """新 attempt 接管时，旧 attempt 的在途复核只转人工，不再发送。"""
    job, outputs, review, entry = _locked(db, identity)
    prior = entry.get("recheck") or {}
    if prior.get("status") == "claimed" and prior.get("attempt_token") != identity.attempt_token:
        entry["recheck"] = {**prior, "status": "outcome_unknown", "error": "worker_interrupted"}
        review["questions"][identity.question_key] = entry
        job.stage_outputs = outputs
    db.commit()
    return deepcopy(entry.get("recheck"))
