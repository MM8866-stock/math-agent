"""已派发末批转写时提前按卷定位；只重叠网络等待，不共享数据库会话。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager
from contextvars import copy_context
from copy import deepcopy

from sqlalchemy import Engine
from sqlalchemy.orm import Session

from app.services.imports.limits import MAX_PDF_PAGES
from app.services.imports.recognition import PIPELINE_ZJW_QUESTION, require_zjw_solution_locator
from app.services.imports.stages.prepare_pdf import ImportStageError
from app.services.zjw.question_llm import _cached, _input_fingerprint, _seal_part, read_zjw_part_bytes
from app.services.zjw.solution_batches import _Attempt, _fingerprint, _solution_page, overlap_enabled
from app.services.zjw.solution_mineru import iter_batches
from app.utils.errors import BusinessError


def _seal_last_wave(attempt, questions, completed, pending):
    job = attempt.lock()
    store = (job.stage_outputs or {}).get("zjw_questions", {})
    if store.get("solution_batches"):
        # 已经预占过的任务由汇合点严格依据原始页表恢复。
        attempt.db.rollback()
        return None
    progress = job.stage_states["extracting_questions"]["questions"]
    active = {task.question["source_order"]: task for task in pending}
    if len(active) != len(pending) or active.keys() & completed.keys() or len(active) + len(completed) != len(questions):
        raise ValueError("题序无效")
    bundles = {}
    pages = []
    for question in questions:
        key = question["question_key"]
        order = question["source_order"]
        if order in completed:
            saved = _cached(job, question)
            if (not saved or saved["input_fingerprint"] != completed[order]["input_fingerprint"]
                    or saved["question_key"] != key or saved["source_order"] != order):
                raise ValueError("已有转写身份不匹配")
            bundle = store["questions"][key]["bundle"]
        else:
            task = active[order]
            prepared = task.prepared
            bundle = deepcopy(prepared["bundle"])
            if (task.question["question_key"] != key or prepared["content_hash"] != question["content_hash"]
                    or task.fingerprint != _input_fingerprint(bundle, question["content_hash"], attempt.inputs)
                    or progress[key]["input_fingerprint"] != task.fingerprint):
                raise ValueError("在途转写身份不匹配")
        page = _solution_page(bundle, key, order)
        if order in active:
            for part, content in zip(bundle["parts"], active[order].prepared["images"], strict=True):
                if part["part_id"] == "answer":
                    _seal_part(attempt.db, job, bundle, part, content)
        bundles[key] = bundle
        pages.append(page)
    if not store:
        initial = {"schema": PIPELINE_ZJW_QUESTION, "questions": {}}
        job.stage_outputs = {**(job.stage_outputs or {}), "zjw_questions": initial}
    attempt.db.commit()
    return job, pages, bundles


def _run_remote(engine, job_id, token, inputs, pages, path):
    # 只在工作线程中创建会话。原图已由主线程核验并封存，不把 ORM 对象传过来。
    with Session(engine, expire_on_commit=False) as db:
        _Attempt(db, job_id, token, inputs).run_batch(pages, path)
    return _fingerprint(pages, inputs["mineru_config"])


@contextmanager
def overlap_last_wave(db, job_id, token, inputs, questions):
    """普通单批可重叠；拆批、历史记录或连接绑定的会话保留串行路径。"""
    if not overlap_enabled(inputs) or len(questions) > MAX_PDF_PAGES:
        yield None
        return
    engine = db.get_bind()
    if not isinstance(engine, Engine) or not require_zjw_solution_locator(inputs):
        yield None
        return

    attempt = _Attempt(db, job_id, token, inputs)
    future = None
    started = False
    with ExitStack() as stack:
        def ready(completed, pending):
            nonlocal future, started
            if started or not pending:
                return
            started = True
            try:
                prepared = _seal_last_wave(attempt, questions, completed, pending)
                if not prepared:
                    return
                job, pages, bundles = prepared

                def read(page):
                    return read_zjw_part_bytes(db, job, bundles[page.question_key], "answer")

                # PDF 生成仍在主线程，避免 PyMuPDF 跨线程。清理顺序：等定位结束，再删临时 PDF。
                batches = stack.enter_context(closing(iter_batches(pages, read)))
                batch, path = next(batches)
                db.rollback()
                if len(batch) != len(questions):
                    return
                pool = stack.enter_context(ThreadPoolExecutor(max_workers=1, thread_name_prefix="zjw-locator"))
                future = pool.submit(copy_context().run, _run_remote, engine, job_id, token, deepcopy(inputs), batch, path)
            except (KeyError, TypeError, ValueError, OSError) as exc:
                raise ImportStageError("ZJW_MINERU_INVALID", "解析原图或定位页表无法核验", retryable=False) from exc

        try:
            yield ready
        except BaseException:
            # 已派发定位不会重试；等正在执行的受理回执持久化后才允许 _fail / 下一次领取。
            db.rollback()
            if future is not None:
                future.cancel()
            raise
        if future is not None:
            db.rollback()
            try:
                key = future.result()
                # 汇合前不信任线程返回的图框。下一步从数据库按完整题包重新核对，不能回退为新上传。
                record = attempt.lock().stage_outputs["zjw_questions"]["solution_batches"][key]
                if record["status"] != "succeeded":
                    raise ValueError("未完成定位")
                db.commit()
            except BusinessError as exc:
                raise ImportStageError("ZJW_MINERU_CONFIG_INVALID", "定位配置与冻结快照不符", retryable=False) from exc
            except (KeyError, TypeError, ValueError, OSError) as exc:
                raise ImportStageError("ZJW_MINERU_INVALID", "解析定位结果或回执无法核验", retryable=False) from exc
