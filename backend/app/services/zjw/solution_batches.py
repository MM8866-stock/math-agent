"""新解析版按卷提交、恢复和归档 MinerU 配图定位。"""

from __future__ import annotations

from collections.abc import Sequence
from contextlib import closing
from dataclasses import asdict, dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.orm import Session

from app.models import ImportJob, ImportJobStage, ImportJobStatus
from app.pipeline.mineru_client import MinerUClient, MinerUError
from app.services.imports.ai_review_config import ZJW_PERFORMANCE_POLICIES
from app.services.imports.limits import MAX_PDF_PAGES
from app.services.imports.mineru_snapshot import canonical_hash
from app.services.imports.recognition import ZJW_SOLUTION_LOCATOR, require_zjw_solution_locator
from app.services.imports.stages.layout import _run_async
from app.services.imports.stages.prepare_pdf import ImportStageError, ImportStageSuperseded
from app.services.zjw.question_llm import _locked, _set_substage, read_zjw_part_bytes, zjw_bundle_hash
from app.services.zjw.solution_figure_detection import SOLUTION_FIGURE_FIELD
from app.services.zjw.solution_mineru import SolutionDetection, SolutionPage, iter_batches, parse_batch, write_batch
from app.utils.errors import BusinessError, ErrorCode


class SolutionBatch(BaseModel):
    """reserved 是已占预算但尚无回执的状态，进程退出后也不得自动重传。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal["zjw-solution-batch-v1"]
    pages: list[SolutionPage] = Field(min_length=1, max_length=MAX_PDF_PAGES)
    status: Literal["reserved", "confirmed_unsubmitted", "submitted", "succeeded"]
    submit_attempt_count: int = Field(strict=True, ge=1)
    poll_count: int = Field(strict=True, ge=0)
    batch_id: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9_-]{1,128}$")
    detections: dict[str, SolutionDetection] = Field(default_factory=dict)

    @model_validator(mode="after")
    def check_state(self) -> Self:
        no_receipt = self.status in {"reserved", "confirmed_unsubmitted"}
        if (self.batch_id is None) != no_receipt:
            raise ValueError("回执与批次状态不匹配")
        if no_receipt and self.poll_count:
            raise ValueError("未提交的批次不能轮询")
        if self.status == "succeeded":
            if not self.poll_count or self.detections.keys() != {page.question_key for page in self.pages}:
                raise ValueError("批次定位结果未覆盖原页表")
        elif self.detections:
            raise ValueError("未完成的批次不能包含定位结果")
        return self

    def advance(self, **changes) -> Self:
        return self.model_validate({**self.model_dump(), **changes})


def _fingerprint(pages: Sequence[SolutionPage], snapshot: dict) -> str:
    return canonical_hash({
        "solution_locator": ZJW_SOLUTION_LOCATOR, "mineru_config": snapshot,
        "pages": [asdict(page) for page in pages],
    })


def _store(job: ImportJob, fingerprint: str, record: SolutionBatch) -> None:
    outputs = job.stage_outputs
    store = outputs["zjw_questions"]
    batches = {**store.get("solution_batches", {}), fingerprint: record.model_dump(mode="json")}
    job.stage_outputs = {**outputs, "zjw_questions": {**store, "solution_batches": batches}}


def confirm_not_submitted(job: ImportJob, *, fingerprint: str, expected_attempt: int) -> None:
    """人工核实未受理后，仅解除指定预占的重传拦截。调用方持锁、审计并提交。"""
    inputs = job.stage_inputs or {}
    if (
        job.status != ImportJobStatus.failed or job.current_stage != ImportJobStage.extracting_questions
        or job.cancel_requested or not require_zjw_solution_locator(inputs, require_token=False)
    ):
        raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, "仅可核对失败的组卷网解析版定位任务")
    try:
        raw = job.stage_outputs["zjw_questions"]["solution_batches"][fingerprint]
        record = SolutionBatch.model_validate(raw)
    except (KeyError, TypeError, ValueError) as exc:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "未找到对应的有效批次记录") from exc
    snapshot = inputs["mineru_config"]
    if (
        record.status != "reserved" or type(expected_attempt) is not int
        or record.submit_attempt_count != expected_attempt or fingerprint != _fingerprint(record.pages, snapshot)
    ):
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "当前批次状态或预占序号已变化，未允许重传")
    if record.submit_attempt_count >= snapshot["max_submits"]:
        raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, "原批次上传次数已用尽，未允许重传")
    _store(job, fingerprint, record.advance(status="confirmed_unsubmitted"))


def _unknown_submit(job_id: UUID, fingerprint: str, attempt: int, limit: int) -> ImportStageError:
    action = (
        f"核实未受理后运行 backend/scripts/confirm_zjw_solution_not_submitted.py {job_id} "
        f"--fingerprint {fingerprint} --attempt {attempt} --confirm-not-submitted，再重试原任务。"
        if attempt < limit else f"批次 {fingerprint} 第 {attempt} 次预占已用尽上传预算，请人工核对。"
    )
    return ImportStageError(
        "ZJW_MINERU_SUBMIT_UNKNOWN",
        f"MinerU 上传回执缺失，已停止自动重传。请先到 MinerU 后台核对。{action}",
        retryable=False,
    )


@dataclass(frozen=True)
class _Attempt:
    db: Session
    job_id: UUID
    token: str
    inputs: dict

    def lock(self) -> ImportJob:
        job = _locked(self.db, self.job_id, self.token)
        if job.stage_inputs != self.inputs:
            raise ImportStageSuperseded("EXTRACT_SUPERSEDED", "解析定位输入快照已变化", retryable=False)
        _set_substage(self.db, job, self.token, "recognizing")
        return job

    def heartbeat(self) -> bool:
        # _locked 对取消、租约失效或被接管直接中止当前协程，锁不跨越网络等待。
        self.lock()
        self.db.commit()
        return False

    def save(self, job: ImportJob, fingerprint: str, record: SolutionBatch) -> None:
        _store(job, fingerprint, record)
        self.db.commit()

    def run_batch(self, pages: tuple[SolutionPage, ...], path: Path | None) -> dict[str, SolutionDetection]:
        job = self.lock()
        snapshot = self.inputs["mineru_config"]
        fingerprint = _fingerprint(pages, snapshot)
        stored = job.stage_outputs["zjw_questions"].get("solution_batches", {})
        if not isinstance(stored, dict):
            raise ValueError("批次记录格式无效")
        record = None
        keys = {page.question_key for page in pages}
        for key, raw in stored.items():
            previous = SolutionBatch.model_validate(raw)
            if key == fingerprint:
                if (previous.pages != list(pages) or previous.submit_attempt_count > snapshot["max_submits"]
                        or previous.poll_count > snapshot["max_polls"]):
                    raise ValueError("历史批次页表或预算不匹配")
                record = previous
            elif any(page.question_key in keys for page in previous.pages):
                raise ImportStageError(
                    "ZJW_MINERU_BATCH_CHANGED", "已上传批次与当前页表或配置不一致，未重复提交", retryable=False,
                )
        if record is not None:
            if record.status == "reserved":
                raise _unknown_submit(self.job_id, fingerprint, record.submit_attempt_count, snapshot["max_submits"])
            if record.status == "succeeded":
                self.db.commit()
                return record.detections

        # 请求由冻结的模型参数和已验证的当前服务构成。上传预占对应一次真实调用。
        require_zjw_solution_locator(self.inputs)
        client = MinerUClient(model_version=snapshot["request_parameters"]["model_version"], request_attempts=1)
        if record is None or record.status == "confirmed_unsubmitted":
            if path is None:
                raise ImportStageError("ZJW_MINERU_BATCH_CHANGED", "已提交批次记录发生变化，未重新上传", retryable=False)
            used = record.submit_attempt_count if record else 0
            if used >= snapshot["max_submits"]:
                raise ImportStageError("ZJW_MINERU_SUBMIT_BUDGET", "MinerU 上传次数已用尽，未重新上传", retryable=False)
            record = SolutionBatch(
                schema_version="zjw-solution-batch-v1", pages=list(pages), status="reserved",
                submit_attempt_count=used + 1, poll_count=0,
            )
            self.save(job, fingerprint, record)
            try:
                batch_id = _run_async(client.submit_file(path, cancel_requested=self.heartbeat))
                record = record.advance(status="submitted", batch_id=batch_id)
            except ImportStageSuperseded:
                raise
            except Exception:
                # 上传过程可能已产生费用，不能根据网络异常推断远端没有受理。
                raise _unknown_submit(self.job_id, fingerprint, used + 1, snapshot["max_submits"]) from None
            self.save(self.lock(), fingerprint, record)
            job = self.lock()

        if record.poll_count >= snapshot["max_polls"]:
            raise ImportStageError("ZJW_MINERU_POLL_BUDGET", "MinerU 轮询次数已用尽，未重新上传", retryable=False)
        record = record.advance(poll_count=record.poll_count + 1)
        self.save(job, fingerprint, record)
        assert record.batch_id is not None
        with TemporaryDirectory(prefix="zjw-mineru-") as directory:
            try:
                result = _run_async(client.poll_result(
                    record.batch_id, Path(directory) / "result", cancel_requested=self.heartbeat,
                ))
            except ImportStageSuperseded:
                raise
            except Exception as exc:
                can_retry = record.poll_count < snapshot["max_polls"]
                if isinstance(exc, MinerUError) and exc.code == "MINERU_REMOTE_FAILED":
                    can_retry = False
                raise ImportStageError(
                    "ZJW_MINERU_POLL_FAILED", "MinerU 配图定位未完成，已保留转写与上传回执",
                    retryable=can_retry,
                ) from None
            if result.batch_id != record.batch_id:
                raise ValueError("响应批次与已保存的回执不一致")
            detections = parse_batch(pages, result)
        self.save(self.lock(), fingerprint, record.advance(status="succeeded", detections=detections))
        return detections


def overlap_enabled(inputs: dict) -> bool:
    field = "zjw_locator_overlap_policy"
    return inputs.get(field) == ZJW_PERFORMANCE_POLICIES[field][0]


def _solution_page(bundle: dict, key: str, order: int) -> SolutionPage:
    answers = [part for part in bundle["parts"] if part["part_id"] == "answer"]
    if (
        bundle["question_key"] != key or bundle.get("source_type") != "zjw_question"
        or zjw_bundle_hash(bundle) != bundle["bundle_hash"]
        or len(answers) != 1 or answers[0]["role"] != "answer_solution"
    ):
        raise ImportStageError("QUESTION_BUNDLE_INVALID", "解析原图与转写题包不匹配", retryable=False)
    return SolutionPage(key, order, bundle["bundle_hash"], answers[0]["image_sha256"])


def check_locator_receipts(job: ImportJob, snapshot: dict) -> list[SolutionBatch]:
    """末批恢复可能仍有未写完的转写；未知受理先拦截，避免再次派发付费请求。"""
    previous = []
    try:
        stored = (job.stage_outputs or {}).get("zjw_questions", {}).get("solution_batches", {})
        if not isinstance(stored, dict):
            raise ValueError("批次记录格式无效")
        for key, raw in stored.items():
            record = SolutionBatch.model_validate(raw)
            if (key != _fingerprint(record.pages, snapshot) or record.submit_attempt_count > snapshot["max_submits"]
                    or record.poll_count > snapshot["max_polls"]):
                raise ValueError("批次页表或预算无效")
            if record.status == "reserved":
                raise _unknown_submit(job.id, key, record.submit_attempt_count, snapshot["max_submits"])
            previous.append(record)
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise ImportStageError("ZJW_MINERU_BATCH_CHANGED", "历史定位页表或预算不符，未重新上传", retryable=False) from exc
    return sorted(previous, key=lambda record: record.pages[0].source_order)


def _resume_batches(job, pages, read_png, snapshot):
    """先校验完整历史前缀。有回执不重打包；确证未提交才按原页表打包。"""
    ordered = sorted(pages, key=lambda page: page.source_order)
    previous = check_locator_receipts(job, snapshot)
    offset = 0
    for i, record in enumerate(previous):
        end = offset + len(record.pages)
        if ordered[offset:end] != record.pages or (i + 1 < len(previous) and record.status != "succeeded"):
            raise ImportStageError("ZJW_MINERU_BATCH_CHANGED", "历史定位页表或预算不符，未重新上传", retryable=False)
        offset = end
    for record in previous:
        batch = tuple(record.pages)
        if record.status == "confirmed_unsubmitted":
            with TemporaryDirectory(prefix="zjw-retry-") as directory:
                path = Path(directory) / "solutions.pdf"
                write_batch(batch, read_png, path)
                yield batch, path
        else:
            for page in batch:
                read_png(page)
            yield batch, None
    yield from iter_batches(ordered[offset:], read_png)


def _prepare_pages(
    attempt: _Attempt, results: list[dict],
) -> tuple[ImportJob, list[SolutionPage], dict[str, dict]]:
    job = attempt.lock()
    store = job.stage_outputs["zjw_questions"]
    questions = dict(store["questions"])
    pages = []
    bundles = {}
    repaired = False
    for result in results:
        key = result["question_key"]
        entry = questions[key]
        bundle = entry["bundle"]
        page = _solution_page(bundle, key, result["source_order"])
        if (page.bundle_hash != result["bundle_hash"]
                or entry["result"]["input_fingerprint"] != result["input_fingerprint"]):
            raise ImportStageError("QUESTION_BUNDLE_INVALID", "解析原图与转写题包不匹配", retryable=False)
        pages.append(page)
        bundles[key] = bundle
        materials = dict(result["materials"])
        size = materials.get("source_image_bytes")
        if type(size) is not int or size <= 0:
            materials["source_image_bytes"] = sum(
                len(read_zjw_part_bytes(attempt.db, job, bundle, part["part_id"])) for part in bundle["parts"]
            ) + sum(
                len(read_zjw_part_bytes(attempt.db, job, bundle, asset["figure_id"], figure=True))
                for asset in bundle["figure_assets"]
            )
            questions[key] = {**entry, "result": {**entry["result"], "materials": materials}}
            repaired = True
        result["materials"] = {**materials, "solution_image_sha256": page.image_sha256}
    if repaired:
        job.stage_outputs = {**job.stage_outputs, "zjw_questions": {**store, "questions": questions}}
    attempt.db.commit()
    return job, pages, bundles


def attach_solution_detections(
    db: Session, job_id: UUID, token: str, results: list[dict], frozen_inputs: dict,
) -> list[dict]:
    """保留逐题转写缓存，全部批次归档后才把配图声明交给候选发布。"""
    try:
        if not require_zjw_solution_locator(frozen_inputs):
            return results
        attempt = _Attempt(db, job_id, token, frozen_inputs)
        attached = [dict(result) for result in results]
        job, pages, bundles = _prepare_pages(attempt, attached)

        def read_png(page: SolutionPage) -> bytes:
            return read_zjw_part_bytes(db, job, bundles[page.question_key], "answer")

        detections: dict[str, SolutionDetection] = {}
        batches = (
            _resume_batches(job, pages, read_png, frozen_inputs["mineru_config"])
            if overlap_enabled(frozen_inputs) else iter_batches(pages, read_png)
        )
        with closing(batches):
            for batch, path in batches:
                detections.update(attempt.run_batch(batch, path))
        for result in attached:
            result[SOLUTION_FIGURE_FIELD] = detections[result["question_key"]].model_dump(mode="json")
        return attached
    except BusinessError as exc:
        raise ImportStageError("ZJW_MINERU_CONFIG_INVALID", "解析配图定位配置与冻结快照不一致", retryable=False) from exc
    except (KeyError, TypeError, ValueError, OSError) as exc:
        raise ImportStageError(
            "ZJW_MINERU_INVALID", "解析定位原图、批次或返回结果无效，已保留转写，未采用未经核对的图框",
            retryable=False,
        ) from exc
