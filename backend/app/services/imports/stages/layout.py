"""定位题目、计算裁剪几何并暂停等待人工确认。文本路径只接受块标签。"""

from __future__ import annotations

import asyncio
import base64
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import json
import os
import re
import uuid

from sqlalchemy.orm import Session

from app.models import AuditEvent, File, ImportJob, ImportJobStage, ImportJobStatus, ProcessingArtifact
from app.services.imports.artifacts import get_or_create_artifact, store_binary_asset
from app.services.imports.layout_blocks import (
    edge_block_ids as _edge_block_ids,
    extract_blocks,
    is_footer,
    is_text,
    reading_order,
)
from app.services.imports.layout_config import CROP_PROFILE, mineru_layout_config, new_layout_config
from app.services.imports.layout_geometry import (
    LABEL_ROLES,
    content_diagnostics,
    finite_rect,
    manifest_from_labels as _manifest_from_labels,
)
from app.services.imports.layout_labels import V3_INSTRUCTION, manifest_from_block_labels, validate_block_labels
from app.services.imports.mineru_layout_adapter import MineruLayoutError, label_leaves, load_mineru_layout
from app.services.imports.question_crops import CropError, QuestionCropper, render_page_preview
from app.services.imports.question_regions import RegionManifestError, SCHEMA_VERSION, parse_region_manifest
from app.services.imports.recognition import (
    PIPELINE_MINERU_REGION,
    PIPELINE_REGION,
    frozen_binding_images_ok,
    load_frozen_model,
)
from app.services.imports.stages.prepare_pdf import ImportStageError, ImportStageSuperseded, _open_file_record
from app.services.settings.model_providers import get_model_http_gateway
from app.utils.errors import BusinessError

ATTEMPT_LEASE_SECONDS = 600
_LAYOUT_ATTEMPTS = 3
_MAX_ASSET_BYTES = 8 * 1024 * 1024
_MAX_LABEL_ATTEMPTS = 5
_MAX_BLOCKS = 400
_MAX_BLOCK_CHARS = 120
_MAX_TEXT_PAYLOAD_CHARS = 20000
_MAX_PAGE_ELEMENTS = 120
_MAX_REFERENCE_BYTES = 24 * 1024 * 1024
_PART_ROLES = {"question", "continuation", "answer", "solution", "figure"}
_QUESTION_ANCHOR = re.compile(r"^\s*(\d{1,3})\s*[.．、)）]")
_ANSWER_HEADER = re.compile(r"参考答案|答案与解析|答案详解|^\s*答案\s*$")


def run_locating_questions(db: Session, job_id: uuid.UUID, *, locator=None) -> None:
    attempt = _claim(db, job_id)
    if attempt is None:
        return
    try:
        version = (attempt["stage_inputs"] or {}).get("pipeline_version")
        expected = mineru_layout_config() if version == PIPELINE_MINERU_REGION else new_layout_config()
        if attempt["stage_inputs"].get("layout_config") != expected:
            raise ImportStageError("REGION_LAYOUT_VERSION", "当前 worker 不支持任务冻结的定位参数", retryable=False)
        pdf_bytes, source_sha = _read_standard_pdf(db, attempt)
        located = (
            _locate_mineru(db, attempt, pdf_bytes)
            if version == PIPELINE_MINERU_REGION
            else _locate(db, attempt, pdf_bytes, locator)
        )
        manifest = parse_region_manifest(located, page_count=_page_count(pdf_bytes))
        if not manifest["questions"]:
            raise ImportStageError("REGION_LAYOUT_EMPTY", "未定位到题目，不能发布空清单", retryable=False)
        evidence = attempt.get("layout_stats", {}).get("block_evidence", [])
        attempt["diagnostics"] = [*((attempt.get("layout_diagnostics") or [])), *content_diagnostics(manifest, evidence)]
        _publish(db, attempt, pdf_bytes, source_sha, manifest)
    except ImportStageSuperseded:
        raise
    except Exception as exc:
        _fail(db, attempt, exc)


def _claim(db: Session, job_id: uuid.UUID):
    job = db.get(ImportJob, job_id, with_for_update=True, populate_existing=True)
    version = (job.stage_inputs or {}).get("pipeline_version") if job is not None else None
    if job is None or version not in {PIPELINE_REGION, PIPELINE_MINERU_REGION}:
        db.commit()
        return None
    if job.cancel_requested:
        job.status = ImportJobStatus.cancelled
        job.finished_at = datetime.now(timezone.utc)
        db.commit()
        return None
    if job.current_stage != ImportJobStage.locating_questions or ((job.stage_outputs or {}).get("regions") or {}).get("confirmed_revision"):
        db.commit()
        raise ImportStageSuperseded("REGION_STAGE_SUPERSEDED", "题目定位已不再适用", retryable=False)
    now = datetime.now(timezone.utc)
    previous = (job.stage_states or {}).get("locating_questions") or {}
    if _live_label_lease(previous, now):
        db.commit()
        return None
    # 每次尝试单独享有 label_attempts 预算：分批定位一次本身就占多次调用，
    # 继续沿用任务级累计会让重试永远凑不满一次完整定位。总花费由尝试次数上限约束。
    attempts = previous.get("label_attempts", 0)
    if not isinstance(attempts, int) or isinstance(attempts, bool) or attempts < 0:
        db.rollback()
        raise ImportStageError("REGION_LAYOUT_BUDGET", "定位尝试记录无效，请显式重新处理", retryable=False)
    if version == PIPELINE_MINERU_REGION and attempts >= _MAX_LABEL_ATTEMPTS:
        db.rollback()
        raise ImportStageError("REGION_LAYOUT_BUDGET", "定位已达尝试次数上限，请显式重新处理", retryable=False)
    calls = 0
    token = str(uuid.uuid4())
    inputs = dict(job.stage_inputs or {})
    # 尚无布局版本的历史任务，在首次新定位前冻结；已确认的旧清单不会经过这里。
    if version == PIPELINE_MINERU_REGION:
        inputs.setdefault("layout_config", mineru_layout_config())
    else:
        inputs.setdefault("layout_config", new_layout_config())
    job.stage_inputs = inputs
    states = dict(job.stage_states or {})
    states["locating_questions"] = {
        "status": "running", "attempt_token": token,
        "attempt_expires_at": (now + timedelta(seconds=ATTEMPT_LEASE_SECONDS)).isoformat(),
        "started_at": now.isoformat(), "external_calls": calls,
        **({"label_attempts": attempts + 1} if version == PIPELINE_MINERU_REGION else {}),
    }
    job.stage_states = states
    job.status = ImportJobStatus.running
    db.commit()
    return {"job_id": job_id, "token": token, "stage_inputs": inputs, "route_history": [], "external_calls": calls}


def _live_label_lease(state: dict, now: datetime) -> bool:
    token, deadline = state.get("attempt_token"), state.get("attempt_expires_at")
    if state.get("status") != "running" or not isinstance(token, str) or not token or not isinstance(deadline, str):
        return False
    try:
        expires = datetime.fromisoformat(deadline)
    except ValueError:
        return False
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    return expires > now


def _route_result(attempt: dict, route: str, status: str, reason: str | None = None) -> None:
    item = {"route": route, "status": status}
    if reason:
        item["reason"] = reason
        previous = attempt.get("fallback_reason")
        attempt["fallback_reason"] = f"{previous}；{reason}" if previous and reason not in previous else (previous or reason)
    attempt.setdefault("route_history", []).append(item)
    if status == "succeeded":
        attempt["route"] = route


def _safe_error(exc: Exception) -> str:
    if isinstance(exc, ImportStageError):
        return exc.safe_message[:300]
    if isinstance(exc, BusinessError):
        return str(exc.message)[:300]
    if isinstance(exc, (CropError, RegionManifestError)):
        return str(exc)[:300]
    # 不把端点返回的 URL、凭证或请求正文拼进状态。
    return f"{type(exc).__name__}: 定位请求未完成"


def _attempt_budget(attempt: dict) -> int:
    raw = ((attempt.get("stage_inputs") or {}).get("layout_config") or {}).get("budgets") or {}
    value = raw.get("label_attempts", _LAYOUT_ATTEMPTS) if isinstance(raw, dict) else _LAYOUT_ATTEMPTS
    if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= _LAYOUT_ATTEMPTS:
        return _LAYOUT_ATTEMPTS
    return value


def _call(attempt: dict, factory, *, db: Session | None = None):
    if db is not None:
        _reserve_label_call(db, attempt)
    else:
        if attempt.get("external_calls", 0) >= _attempt_budget(attempt):
            raise ImportStageError("REGION_LAYOUT_BUDGET", "定位调用预算已用完", retryable=True)
        attempt["external_calls"] = attempt.get("external_calls", 0) + 1
    result = _run_async(factory())
    if db is not None:
        _current_label_attempt(db, attempt)
        db.commit()
    return result


def _current_label_attempt(db: Session, attempt: dict):
    job = db.get(ImportJob, attempt["job_id"], with_for_update=True, populate_existing=True)
    state = ((job.stage_states or {}).get("locating_questions") or {}) if job else {}
    if (
        job is None
        or job.cancel_requested
        or job.status is not ImportJobStatus.running
        or job.current_stage != ImportJobStage.locating_questions
        or state.get("status") != "running"
        or state.get("attempt_token") != attempt["token"]
        or job.stage_inputs != attempt["stage_inputs"]
        or ((job.stage_outputs or {}).get("regions") or {}).get("confirmed_revision")
    ):
        db.rollback()
        raise ImportStageSuperseded("REGION_STAGE_SUPERSEDED", "题目定位已不再适用", retryable=False)
    return job, state


def _reserve_label_call(db: Session, attempt: dict) -> None:
    job, state = _current_label_attempt(db, attempt)
    used = state.get("external_calls", 0)
    if not isinstance(used, int) or isinstance(used, bool) or used < 0 or used >= _attempt_budget(attempt):
        db.rollback()
        raise ImportStageError("REGION_LAYOUT_BUDGET", "定位调用预算已用完，请显式重新处理", retryable=False)
    attempt["external_calls"] = used + 1
    states = dict(job.stage_states or {})
    states["locating_questions"] = {
        **state,
        "external_calls": used + 1,
        "attempt_expires_at": (datetime.now(timezone.utc) + timedelta(seconds=ATTEMPT_LEASE_SECONDS)).isoformat(),
    }
    job.stage_states = states
    db.commit()


def _locate(db: Session, attempt: dict, pdf_bytes: bytes, locator) -> dict:
    if locator is not None:
        _route_result(attempt, "injected_locator", "succeeded")
        return locator(pdf_bytes)
    page_states: list[dict] = []
    blocks = _page_text_blocks(pdf_bytes, page_states=page_states)
    attempt["page_states"] = page_states
    layers = {page["text_layer"] for page in page_states} - {"blank"}
    if not layers:
        raise ImportStageError("REGION_LAYOUT_EMPTY", "PDF 没有可定位内容", retryable=False)
    if layers == {"has_text", "no_text"}:
        raise ImportStageError("REGION_LAYOUT_MIXED_TEXT_LAYERS", "PDF 混合了文字页和扫描页，暂不支持自动合并定位；未忽略任何页面", retryable=False)
    snapshot = attempt["stage_inputs"].get("layout_binding")
    images_ok, images_reason = frozen_binding_images_ok(db, snapshot)
    if layers == {"no_text"}:
        return _locate_without_text_layer(db, attempt, pdf_bytes, snapshot, images_ok, images_reason)
    # 输入预算检查放在所有回退之前，不能把过大的半份输入当成可用标签。
    _blocks_payload(blocks)
    manifest = _locate_by_labels(db, attempt, blocks, pdf_bytes, snapshot, images_ok, images_reason)
    if manifest is not None:
        return manifest
    anchors = _rule_anchors(blocks)
    if len(anchors) >= 3:
        stats: dict = {}
        manifest = _manifest_from_anchors(anchors, blocks, stats)
        attempt["layout_stats"] = stats
        attempt["route_note"] = _label_note(stats)
        _route_result(attempt, "text_anchor_rules", "succeeded")
        return manifest
    route = "text_llm_blocks"
    try:
        model = load_frozen_model(db, snapshot, images=False)
        payload = _call(attempt, lambda: _request_text_layout(model, blocks))
        stats = {}
        manifest = _manifest_from_blocks(payload, blocks, stats)
        attempt["layout_stats"] = stats
        attempt["route_note"] = _label_note(stats)
        _route_result(attempt, route, "succeeded")
        return manifest
    except Exception as exc:
        _route_result(attempt, route, "failed", _safe_error(exc))
        raise


def _reference_pages(pdf_bytes: bytes, *, max_bytes: int = _MAX_REFERENCE_BYTES) -> list[bytes]:
    pages: list[bytes] = []
    total = 0
    for page_no in range(1, _page_count(pdf_bytes) + 1):
        page = render_page_preview(pdf_bytes, page_no)
        total += len(page)
        if total > max_bytes:
            raise CropError("整页参考图片总大小超出上限")
        pages.append(page)
    return pages


def _locate_without_text_layer(db, attempt, pdf_bytes, snapshot, images_ok, images_reason) -> dict:
    if not images_ok:
        reason = images_reason or "冻结的模型不能接收图片"
        _route_result(attempt, "vision_llm", "unavailable", reason)
        raise ImportStageError("REGION_LAYOUT_NO_TEXT", f"PDF 没有文本层；{reason}", retryable=False)
    try:
        model = load_frozen_model(db, snapshot, images=True)
        pages = _reference_pages(pdf_bytes)
        for _ in range(_LAYOUT_ATTEMPTS):
            try:
                raw = _call(attempt, lambda: _request_layout(model, pages))
                normalized = _normalize_vision_manifest(raw)
                if normalized is None:
                    raise ImportStageError("REGION_LAYOUT_INVALID", "视觉模型没有返回有效区域清单")
                _route_result(attempt, "vision_llm", "succeeded")
                return normalized
            except ImportStageError as exc:
                _route_result(attempt, "vision_llm", "failed", _safe_error(exc))
                if not exc.retryable or attempt["external_calls"] >= _LAYOUT_ATTEMPTS:
                    raise
    except Exception as exc:
        if not attempt.get("route_history") or attempt["route_history"][-1]["status"] != "failed":
            _route_result(attempt, "vision_llm", "failed", _safe_error(exc))
        raise
    raise ImportStageError("REGION_LAYOUT_INVALID", "视觉模型没有返回有效区域清单")


def _locate_by_labels(db, attempt, blocks, pdf_bytes, snapshot, images_ok, images_reason) -> dict | None:
    pages: list[bytes] = []
    if images_ok:
        try:
            pages = _reference_pages(pdf_bytes)
        except Exception as exc:
            _route_result(attempt, "vision_labels", "unavailable", f"参考图不可用：{_safe_error(exc)}")
    else:
        _route_result(attempt, "vision_labels", "unavailable", images_reason or "冻结的模型不能接收图片")
    # 图片请求失败后至少尝试一次同绑定的纯文本标签；为文本分组兜底留一次预算。
    for _ in range(2):
        route = "vision_labels" if pages else "text_labels"
        try:
            model = load_frozen_model(db, snapshot, images=bool(pages))
            payload = _call(attempt, lambda: _request_block_labels(model, blocks, pages))
            stats: dict = {}
            manifest = _manifest_from_labels(payload, blocks, stats)
            if manifest is None:
                raise ImportStageError("REGION_LABELS_INVALID", stats.get("invalid_reason") or "标签结果无法用于切题")
            attempt["layout_stats"] = stats
            attempt["route_note"] = _label_note(stats)
            _route_result(attempt, route, "succeeded")
            return manifest
        except Exception as exc:
            _route_result(attempt, route, "failed", _safe_error(exc))
            if isinstance(exc, BusinessError) or (isinstance(exc, ImportStageError) and not exc.retryable):
                raise
            pages = []
    return None


_LABEL_INSTRUCTION = (
    "你是试卷与讲义的分块标注器。输入 blocks 按阅读顺序排列，每块有 id、页码、kind、文字和已有坐标。"
    "无文字的图片、矢量图形、答题线也是内容块，不能漏标。图片只辅助判断归属，绝不输出坐标或矩形。"
    "每个输入 id 恰好输出一条标签，block_id 照抄 id；question 为阅读顺序里的题目组号（正整数），"
    "不属于任何题写 null；role 必须为以下之一：" + "、".join(LABEL_ROLES) + "。"
    "每道题恰好一个 question_start；只在起点可额外给 question_no，照抄卷面题号原文。"
    "数字加点、例N、【例N】、第N题、Example N 都可能是题目起点。"
    "教学目标、重点、难点、学习目标下面的编号条目，以及章节标题、说明行应标 structure；"
    "页眉页脚页码和打印信息标 page_furniture，这两类的 question 必须为 null。"
    "小问(1)(2)和选项属于原题，跨页续题仍用原 question，续页不要重复 question_start；"
    "答案和解析标 answer；图形标 figure；表格标 table；不知道归属的块标 unknown，不能省略。"
    "卷面题号可以跳号、各章节重复，question 按题目组递增而不是照抄题号。"
    '只输出 {"blocks":[{"block_id":"p1b2","question":1,"role":"question_start","question_no":"1"}]}。'
    "不要题目正文、解释、坐标或其他字段。"
)

_LAYOUT_INSTRUCTION = (
    "输入是没有文本层的扫描试卷整页图。按实际题号和内容边界定位，禁止等距网格。"
    "每题含题干、选项、公式、配图、答题线及必要留白，不包含相邻题和页眉页脚。"
    "跨页、续栏使用有序的多个 parts，续段 role 为 continuation；题面与独立答案可分片段。"
    "rect 为按页面宽高归一化到0..1000的[左,上,右,下]，页码从1开始。"
    '只输出 {"schema_version":"question-regions-v1","questions":[{"question_key":"q0001",'
    '"source_order":1,"question_no":"1","confidence":0.9,"parts":[{"page_no":1,'
    '"rect":[70,160,930,250],"role":"question"}]}]}，不得解释或复述题面。'
)


async def _chat(model, instruction: str, content) -> dict:
    payload = await get_model_http_gateway().chat(
        api_url=model.api_url, api_key=model.api_key, model=model.model_name,
        messages=[{"role": "system", "content": instruction}, {"role": "user", "content": content}],
        temperature=model.temperature, top_p=model.top_p, max_output_tokens=model.max_output_tokens,
        response_format=model.response_format, api_path=model.api_path, timeout_seconds=model.timeout_seconds,
        api_style=model.api_style, custom_headers=model.custom_headers,
    )
    return _json_content(payload)


def _layout_content(pages: list[bytes], *, page_numbers: list[int] | None = None) -> list[dict]:
    numbers = page_numbers if page_numbers is not None else list(range(1, len(pages) + 1))
    content: list[dict] = [{"type": "text", "text": f"共 {len(pages)} 页，按原 PDF 页码排列："}]
    for page_no, image in zip(numbers, pages, strict=True):
        content.extend([
            {"type": "text", "text": f"第 {page_no} 页"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(image).decode("ascii")}},
        ])
    return content


async def _request_layout(model, pages: list[bytes]) -> dict:
    return await _chat(model, _LAYOUT_INSTRUCTION, _layout_content(pages))


async def _request_block_labels(model, blocks: list[dict], pages: list[bytes]) -> dict:
    text = _blocks_payload(blocks, max_chars=min(_MAX_TEXT_PAYLOAD_CHARS, getattr(model, "max_input_chars", _MAX_TEXT_PAYLOAD_CHARS)))
    content = [{"type": "text", "text": text}, *_layout_content(pages)] if pages else text
    return await _chat(model, _LABEL_INSTRUCTION, content)


async def _request_text_layout(model, blocks: list[dict]) -> dict:
    instruction = (
        "按题目对输入的全部内容块分组，每个 id 必须恰好出现在一道题的 block_ids 或 excluded_block_ids。"
        "题干、选项、公式、图片、矢量图、答题线和解答不得漏掉；跨页同题仍放在同一组。"
        "页眉页脚、结构标题等非题内容放入 excluded_block_ids，不确定的内容不得静默排除。"
        "只允许返回块引用，严禁返回 parts、rect、bbox 或任意坐标。"
        '只输出 {"questions":[{"question_no":"1","block_ids":["p1b1","p1e1"]}],"excluded_block_ids":[]}。'
    )
    return await _chat(model, instruction, _blocks_payload(blocks, max_chars=min(_MAX_TEXT_PAYLOAD_CHARS, getattr(model, "max_input_chars", _MAX_TEXT_PAYLOAD_CHARS))))


def _page_text_blocks(pdf_bytes: bytes, *, page_states: list[dict] | None = None) -> list[dict]:
    return extract_blocks(pdf_bytes, max_blocks=_MAX_BLOCKS, max_page_elements=_MAX_PAGE_ELEMENTS, page_states=page_states)


def _blocks_payload(blocks: list[dict], *, max_chars: int | None = None) -> str:
    limit_chars = _MAX_TEXT_PAYLOAD_CHARS if max_chars is None else max_chars
    # 先用易读对象；超限时用列名 + 数据行无损压缩，绝不靠截断题面腾空间。
    columns = ["id", "page_no", "rect", "kind", "text"]
    rows = [{
        "id": b["id"], "page_no": b["page_no"], "rect": b["rect"],
        "kind": b.get("kind", "text" if is_text(b) else "image"),
        "text": str(b.get("text") or ""),
    } for b in blocks]
    representations = (
        {"blocks": rows},
        {"columns": columns, "blocks": [[row[column] for column in columns] for row in rows]},
    )
    for payload in representations:
        text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        if len(text) <= limit_chars:
            return text
    raise ImportStageError("REGION_LAYOUT_TOO_LARGE", "完整块清单超出定位模型输入上限，未截断任何块或文本", retryable=False)


def _manifest_from_blocks(payload: object, blocks: list[dict], stats: dict | None = None) -> dict:
    def invalid(message):
        return ImportStageError("REGION_LABELS_INVALID", message, retryable=True)
    if not isinstance(payload, dict) or set(payload) - {"schema_version", "questions", "excluded_block_ids"}:
        raise invalid("文本分组只能返回块引用，不能返回矩形")
    questions = payload.get("questions")
    excluded = payload.get("excluded_block_ids", [])
    if not isinstance(questions, list) or not questions or not isinstance(excluded, list):
        raise invalid("文本分组缺少题目或排除清单")
    by_id = {b["id"]: b for b in reading_order(blocks)}
    seen: set[str] = set()
    rows: list[dict] = []
    for order, question in enumerate(questions, 1):
        if not isinstance(question, dict) or set(question) - {"question_key", "source_order", "question_no", "confidence", "block_ids"}:
            raise invalid("文本分组包含非法字段（禁止 parts/rect）")
        ids = question.get("block_ids")
        if not isinstance(ids, list) or not ids:
            raise invalid("题目缺少块引用")
        if any(not isinstance(x, str) or x not in by_id or x in seen for x in ids) or len(set(ids)) != len(ids):
            raise invalid("文本分组含未知或重复块编号")
        selected = sorted((by_id[x] for x in ids), key=lambda b: b["reading_order"])
        start = next((b["id"] for b in selected if is_text(b)), None)
        if start is None:
            raise invalid("文本分组缺少文字起点")
        for block in selected:
            row = {"block_id": block["id"], "question": order, "role": "question_start" if block["id"] == start else ("question_body" if is_text(block) else "figure")}
            if block["id"] == start:
                row["question_no"] = question.get("question_no")
            rows.append(row)
            seen.add(block["id"])
    for block_id in excluded:
        if not isinstance(block_id, str) or block_id not in by_id or block_id in seen:
            raise invalid("排除清单含未知或重复块编号")
        seen.add(block_id)
        rows.append({"block_id": block_id, "question": None, "role": "structure"})
    result = _manifest_from_labels({"blocks": rows}, blocks, stats)
    if result is None:
        raise invalid("文本分组没有完整覆盖输入块或题目起点无效")
    for question in result["questions"]:
        question["confidence"] = min(question["confidence"], 0.7)
    return result


def _rule_anchors(blocks: list[dict]) -> list[dict]:
    anchors: list[dict] = []
    edges = _edge_block_ids(blocks)
    for block in reading_order(blocks):
        if not is_text(block) or block["id"] in edges or is_footer(block):
            continue
        if _ANSWER_HEADER.search(block["text"]):
            break
        match = _QUESTION_ANCHOR.match(block["text"])
        if match:
            anchors.append({"id": block["id"], "question_no": match.group(1), "page_no": block["page_no"], "top": block["rect"][1]})
    return anchors


def _manifest_from_anchors(anchors: list[dict], blocks: list[dict], stats: dict | None = None) -> dict:
    ordered = reading_order(blocks)
    by_start = {anchor["id"]: (index, anchor) for index, anchor in enumerate(anchors, 1)}
    edges = _edge_block_ids(blocks)
    rows: list[dict] = []
    number = None
    in_answers = False
    for block in ordered:
        if is_text(block) and _ANSWER_HEADER.search(block["text"]):
            in_answers = True
        skip = block["id"] in edges or is_footer(block) or in_answers
        if block["id"] in by_start and not skip:
            number, anchor = by_start[block["id"]]
            rows.append({"block_id": block["id"], "question": number, "role": "question_start", "question_no": anchor["question_no"]})
        elif skip or number is None:
            rows.append({"block_id": block["id"], "question": None, "role": "structure" if not is_footer(block) else "page_furniture"})
        else:
            rows.append({"block_id": block["id"], "question": number, "role": "question_body" if is_text(block) else "figure"})
    result = _manifest_from_labels({"blocks": rows}, ordered, stats)
    if result is None:
        raise ImportStageError("REGION_LABELS_INVALID", "题号规则无法生成完整分组", retryable=False)
    for question in result["questions"]:
        question["confidence"] = 0.6
    if stats:
        for item in stats.get("block_evidence", []):
            item["assignment_source"] = "anchor_rule"
    return result


def _label_note(stats: dict) -> str | None:
    notes: list[str] = []
    for key, label in (
        ("questions_without_label", "题没认出卷面题号，已按顺序编号"),
        ("rule_assigned_elements", "个图形通过唯一空间关系归属"),
        ("unassigned_blocks", "个内容块尚未归属，请核对原页"),
    ):
        if stats.get(key):
            notes.append(f"{stats[key]} {label}")
    return "；".join(notes) or None


def _normalize_vision_manifest(payload: object) -> dict | None:
    if not isinstance(payload, dict) or payload.get("schema_version") != SCHEMA_VERSION:
        return None
    raw = payload.get("questions")
    if not isinstance(raw, list) or not raw:
        return None
    questions: list[dict] = []
    for order, item in enumerate(raw, 1):
        if not isinstance(item, dict) or not isinstance(item.get("parts"), list) or not item["parts"]:
            return None
        parts = []
        for part in item["parts"]:
            if not isinstance(part, dict):
                return None
            page_no = part.get("page_no")
            rect = finite_rect(part.get("rect"))
            role = part.get("role", "question")
            if not isinstance(page_no, int) or isinstance(page_no, bool) or page_no < 1 or rect is None or role not in _PART_ROLES:
                return None
            parts.append({"page_no": page_no, "rect": rect, "role": role})
        question = {key: value for key, value in item.items() if key not in {"parts", "block_ids"}}
        question.setdefault("question_key", f"q{order:04d}")
        question.setdefault("source_order", order)
        question["parts"] = parts
        questions.append(question)
    return {"schema_version": SCHEMA_VERSION, "questions": questions}


def _route_state(attempt: dict) -> dict:
    return {
        "route": attempt.get("route"), "route_history": attempt.get("route_history", []),
        "external_calls": attempt.get("external_calls", 0),
        **({"fallback": attempt["fallback_reason"]} if attempt.get("fallback_reason") else {}),
        **({"route_note": attempt["route_note"]} if attempt.get("route_note") else {}),
    }


def _publish(db: Session, attempt: dict, pdf_bytes: bytes, source_sha: str, manifest: dict) -> None:
    job = db.get(ImportJob, attempt["job_id"], with_for_update=True, populate_existing=True)
    state = ((job.stage_states or {}).get("locating_questions") or {}) if job else {}
    if job is None or state.get("attempt_token") != attempt["token"] or job.cancel_requested or job.current_stage != ImportJobStage.locating_questions:
        db.commit()
        raise ImportStageSuperseded("REGION_STAGE_SUPERSEDED", "题目定位已不再适用", retryable=False)
    config = attempt["stage_inputs"]["layout_config"]
    crops = {}
    with QuestionCropper(pdf_bytes, profile=config["crop_profile"], dpi=config["crop_dpi"]) as cropper:
        for question in manifest["questions"]:
            if not question["valid"]:
                continue
            pdf, previews = cropper.crop(question["parts"])
            crops[question["question_key"]] = _store_question(db, job, question, pdf, previews, source_sha, 1, crop_profile=config["crop_profile"], dpi=config["crop_dpi"])
    manifest_artifact = _store_json(db, job, manifest, 1, source_sha)
    now = datetime.now(timezone.utc)
    states = dict(job.stage_states or {})
    states["locating_questions"] = {**state, **_route_state(attempt), "status": "succeeded", "progress": 1, "finished_at": now.isoformat()}
    states["cropping_questions"] = {"status": "succeeded", "progress": 1, "finished_at": now.isoformat()}
    stats = attempt.get("layout_stats", {})
    outputs = dict(job.stage_outputs or {})
    outputs["regions"] = {
        "revision": 1, "confirmed_revision": None, "source_sha256": source_sha,
        "manifest_artifact_id": str(manifest_artifact.id), "crops": crops, "original_manifest": manifest,
        "route": attempt.get("route"), "route_reason": attempt.get("fallback_reason"), "route_note": attempt.get("route_note"),
        "route_history": attempt.get("route_history", []), "layout_config": config,
        "crop_profile": config["crop_profile"], "page_count": _page_count(pdf_bytes),
        "page_states": attempt.get("page_states", []),
        "block_evidence": stats.get("block_evidence", []),
        "layout_stats": {key: value for key, value in stats.items() if key != "block_evidence"},
        "diagnostics": attempt.get("diagnostics", []),
    }
    _attach_mineru_evidence(db, job, attempt, manifest, source_sha, outputs["regions"])
    job.stage_states = states
    job.stage_outputs = outputs
    # 第一次审核就要能直接确认：发布成功后立刻按刚裁好的逐题 PDF/PNG 补齐材料草稿。
    # region_review_v2 反向引用本模块的裁剪工具，只能在调用点导入以避免循环导入。
    from app.services.imports.region_review_v2 import auto_confirm_regions, bootstrap_drafts

    bootstrap_drafts(db, job, pdf_bytes)
    job.status = ImportJobStatus.awaiting_region_review
    job.current_stage = ImportJobStage.awaiting_region_review
    job.progress = max(job.progress, Decimal("0.4000"))
    db.add(AuditEvent(entity_type="import_job", entity_id=job.id, action="import.region_review_ready", actor_role="system", import_job_id=job.id, paper_id=job.paper_id, evidence={"revision": 1, "question_count": len(manifest["questions"]), "crop_profile": config["crop_profile"]}))
    auto_confirm_regions(db, job)
    db.commit()


def _store_question(db, job, question, pdf: bytes, previews: list[bytes], source_sha: str, revision: int, *, crop_profile: str = CROP_PROFILE, dpi: int = 170) -> dict:
    tag = _crop_tag(question, crop_profile=crop_profile, source_sha=source_sha, dpi=dpi)
    pdf_artifact = _persist(db, job, pdf, ".pdf", "application/pdf", f"{question['question_key']}.pdf", "question_crop_pdf", f"crop-pdf-{question['question_key']}-r{revision}-{tag}", question, source_sha, revision, crop_profile=crop_profile, dpi=dpi)
    preview_ids = []
    for index, preview in enumerate(previews):
        artifact = _persist(db, job, preview, ".png", "image/png", f"{question['question_key']}-{index}.png", "question_crop_preview", f"crop-img-{question['question_key']}-{index}-r{revision}-{tag}", question, source_sha, revision, crop_profile=crop_profile, dpi=dpi)
        preview_ids.append(str(artifact.id))
    return {"pdf_artifact_id": str(pdf_artifact.id), "preview_artifact_ids": preview_ids, "checksum": hashlib.sha256(pdf).hexdigest(), "crop_profile": crop_profile}


def _crop_tag(question: dict, *, crop_profile: str = CROP_PROFILE, source_sha: str = "", dpi: int = 170) -> str:
    content = json.dumps({"parts": question.get("parts") or [], "profile": crop_profile, "source_sha256": source_sha, "dpi": dpi}, ensure_ascii=False, sort_keys=True)
    return f"{crop_profile}-{hashlib.sha256(content.encode()).hexdigest()[:12]}"


def _store_json(db, job, manifest, revision: int, source_sha: str):
    content = json.dumps(manifest, ensure_ascii=False, sort_keys=True).encode()
    tag = hashlib.sha256(content).hexdigest()[:8]
    return _persist(db, job, content, ".json", "application/json", "regions.json", "question_region_manifest", f"regions-r{revision}-{tag}", {}, source_sha, revision)


def _persist(db, job, content: bytes, suffix: str, mime: str, filename: str, artifact_type: str, version: str, question: dict, source_sha: str, revision: int, *, crop_profile: str | None = None, dpi: int = 170):
    stored = store_binary_asset(content, suffix=suffix, filename=filename, mime_type=mime, max_bytes=_MAX_ASSET_BYTES)
    file_rec = File(storage_key=stored.storage_key, original_filename=stored.original_filename, mime_type=mime, size_bytes=stored.size_bytes, sha256=stored.sha256, file_type=artifact_type)
    db.add(file_rec)
    db.flush()
    return get_or_create_artifact(
        db, job.id, artifact_type, version, file_id=file_rec.id, stage=ImportJobStage.cropping_questions, checksum=stored.sha256,
        artifact_metadata={"question_key": question.get("question_key"), "revision": revision, "source_sha256": source_sha, "recognition_mode": (job.stage_inputs or {}).get("recognition_mode"), "parts": question.get("parts") or [], "crop_profile": crop_profile, "dpi": dpi},
    )


def _read_standard_pdf(db: Session, attempt: dict) -> tuple[bytes, str]:
    job = db.get(ImportJob, attempt["job_id"])
    outputs = (job.stage_outputs or {}).get("preparing_pdf") if job else None
    if not isinstance(outputs, dict):
        raise ImportStageError("STANDARD_PDF_MISSING", "标准 PDF 不存在", retryable=False)
    artifact = db.get(ProcessingArtifact, uuid.UUID(outputs["artifact_id"]))
    file_rec = db.get(File, artifact.file_id) if artifact else None
    if file_rec is None or artifact.checksum != file_rec.sha256:
        raise ImportStageError("STANDARD_PDF_MISSING", "标准 PDF 校验失败", retryable=False)
    file_fd = _open_file_record(file_rec)
    try:
        chunks = []
        while chunk := os.read(file_fd, 1024 * 1024):
            chunks.append(chunk)
    finally:
        os.close(file_fd)
    content = b"".join(chunks)
    if hashlib.sha256(content).hexdigest() != file_rec.sha256:
        raise ImportStageError("STANDARD_PDF_CHANGED", "标准 PDF 已变化", retryable=False)
    return content, file_rec.sha256


def _page_count(pdf_bytes: bytes) -> int:
    import pymupdf
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as document:
        return document.page_count


def _json_content(payload: object) -> dict:
    choices = payload.get("choices") if isinstance(payload, dict) else None
    first = choices[0] if isinstance(choices, list) and choices else None
    message = first.get("message") if isinstance(first, dict) else None
    content = message.get("content") if isinstance(message, dict) else None
    parsed = content if isinstance(content, dict) else (_loads_object(content) if isinstance(content, str) else None)
    if parsed is None:
        raise ImportStageError("REGION_LAYOUT_INVALID", "题目定位结果无法解析", retryable=True)
    return parsed


def _loads_object(content: str) -> dict | None:
    text = content.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else ""
        if text.rstrip().endswith("```"):
            text = text.rstrip()[:-3]
    candidates = [text.strip()]
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        candidates.append(text[start:end + 1])
    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed
    return None


def _fail(db: Session, attempt: dict, exc: Exception) -> None:
    db.rollback()
    job = db.get(ImportJob, attempt["job_id"], with_for_update=True, populate_existing=True)
    state = ((job.stage_states or {}).get("locating_questions") or {}) if job else {}
    if job is None or state.get("attempt_token") != attempt["token"] or job.current_stage != ImportJobStage.locating_questions or job.cancel_requested:
        db.commit()
        return
    code = getattr(exc, "code", None) or "REGION_LAYOUT_FAILED"
    code = str(getattr(code, "value", code))[:64]
    message = _safe_error(exc)
    retryable = exc.retryable if isinstance(exc, ImportStageError) else not isinstance(exc, (BusinessError, CropError, RegionManifestError))
    error = {"code": code, "message": message, "retryable": retryable}
    states = dict(job.stage_states or {})
    failed = {**state, **_route_state(attempt), "status": "failed", "error": error, "finished_at": datetime.now(timezone.utc).isoformat()}
    if attempt.get("diagnostics"):
        failed["diagnostics"] = attempt["diagnostics"]
    states["locating_questions"] = failed
    job.stage_states = states
    job.status = ImportJobStatus.failed
    job.error_code = code
    job.error_detail = {"message": message, "retryable": retryable}
    job.finished_at = datetime.now(timezone.utc)
    db.commit()


def _locate_mineru(db: Session, attempt: dict, pdf_bytes: bytes) -> dict:
    """新版只读已验证 MinerU 块和 v3 标签，不回退原生 PDF 块或视觉矩形。"""

    config = attempt["stage_inputs"]["layout_config"]
    budgets = config.get("budgets") or {}
    try:
        adapted = load_mineru_layout(
            db,
            attempt["job_id"],
            pdf_bytes,
            max_pages=int(budgets.get("max_pages", 40)),
            max_blocks=int(budgets.get("max_blocks", 400)),
        )
    except MineruLayoutError as exc:
        raise ImportStageError(exc.code, str(exc), retryable=False) from exc
    attempt["mineru_layout"] = {
        key: adapted.get(key)
        for key in (
            "schema_version", "artifact_hash", "artifact_sha256", "source_artifact_id",
            "coordinate_space", "coordinate_transform_version", "pages", "page_count", "parser",
        )
    }
    attempt["layout_diagnostics"] = list(adapted.get("diagnostics") or [])
    if not adapted.get("ok"):
        attempt["diagnostics"] = attempt["layout_diagnostics"]
        raise ImportStageError(
            adapted.get("error_code") or "MINERU_LAYOUT_INVALID",
            adapted.get("error_message") or "MinerU 版面不可用",
            retryable=False,
        )
    leaves = label_leaves(adapted)
    if not leaves:
        attempt["diagnostics"] = attempt["layout_diagnostics"]
        raise ImportStageError("REGION_LAYOUT_EMPTY", "MinerU 没有可归题的内容块", retryable=False)
    snapshot = attempt["stage_inputs"].get("layout_binding")
    model_limit = load_frozen_model(db, snapshot, images=False).max_input_chars
    max_chars = min(int(budgets.get("max_input_chars", 24000)), model_limit)
    batches = _v3_label_batches(leaves, max_chars=max_chars)
    if len(batches) > _attempt_budget(attempt) - attempt.get("external_calls", 0):
        raise ImportStageError("REGION_LAYOUT_TOO_LARGE", "完整块清单需要超过定位调用预算的分批请求，未截断任何块或文本", retryable=False)
    images_ok, images_reason = frozen_binding_images_ok(db, snapshot)
    pages: list[bytes] = []
    if images_ok:
        try:
            pages = _reference_pages(pdf_bytes, max_bytes=int(budgets.get("max_reference_bytes", _MAX_REFERENCE_BYTES)))
        except Exception as exc:
            _route_result(attempt, "mineru_block_labels", "unavailable", f"参考图不可用：{_safe_error(exc)}")
    else:
        _route_result(attempt, "mineru_block_labels", "unavailable", images_reason or "冻结的模型不能接收图片")
    if len(batches) > 1:
        return _locate_mineru_batches(db, attempt, leaves, batches, pages, snapshot, adapted, max_chars)
    last_error: Exception | None = None
    while attempt.get("external_calls", 0) < _attempt_budget(attempt):
        use_images = bool(pages)
        route = "mineru_block_labels" if use_images else "mineru_text_labels"
        before = attempt.get("external_calls", 0)
        try:
            model = load_frozen_model(db, snapshot, images=use_images)
            payload = _call(
                attempt,
                lambda: _request_v3_labels(model, leaves, pages if use_images else [], max_chars=max_chars),
                db=db,
            )
            stats: dict = {}
            manifest, extras = manifest_from_block_labels(payload, leaves, stats)
            if manifest is None:
                raise ImportStageError("REGION_LABELS_INVALID", stats.get("invalid_reason") or "标签结果无法用于切题")
            attempt["raw_labels"] = payload
            attempt["verified_labels"] = extras.get("labels")
            attempt["part_evidence"] = extras.get("part_evidence", [])
            attempt["layout_stats"] = {**stats, **extras.get("stats", {})}
            attempt["layout_diagnostics"] = [*(adapted.get("diagnostics") or []), *(extras.get("diagnostics") or [])]
            attempt["route_note"] = _label_note(attempt["layout_stats"])
            _route_result(attempt, route, "succeeded")
            return manifest
        except ImportStageSuperseded:
            raise
        except Exception as exc:
            last_error = exc
            _route_result(attempt, route, "failed", _safe_error(exc))
            if use_images:
                pages = []
                continue
            if (
                attempt.get("external_calls", 0) == before
                or isinstance(exc, BusinessError)
                or (isinstance(exc, ImportStageError) and not exc.retryable)
            ):
                raise
    raise ImportStageError(
        "REGION_LAYOUT_BUDGET", "定位调用预算已用完，请显式重新处理", retryable=False
    ) from last_error



def _v3_label_batches(blocks: list[dict], *, max_chars: int) -> list[list[dict]]:
    """按整页装箱；跨批重用上一批末页以保留跨页题目的归属锚点。"""
    _by_page: dict[int, list[dict]] = {}
    for block in blocks:
        _by_page.setdefault(block["page_no"], []).append(block)
    pages = list(_by_page.values())
    try:
        _v3_blocks_payload(blocks, max_chars=max_chars)
        return [blocks]
    except ImportStageError as exc:
        if exc.code != "REGION_LAYOUT_TOO_LARGE":
            raise
    batches: list[list[dict]] = []
    index = 0
    while index < len(pages):
        batch = list(pages[index - 1]) if index else []
        first_new = index
        while index < len(pages):
            candidate = [*batch, *pages[index]]
            try:
                _v3_blocks_payload(candidate, max_chars=max_chars)
            except ImportStageError as exc:
                if exc.code != "REGION_LAYOUT_TOO_LARGE":
                    raise
                break
            batch = candidate
            index += 1
        if index == first_new:
            raise ImportStageError("REGION_LAYOUT_TOO_LARGE", "单页块清单或跨页锚点超出定位模型输入上限，未截断任何块或文本", retryable=False)
        batches.append(batch)
    return batches


def _merge_v3_batch(payload: dict, blocks: list[dict], combined: dict, seen: dict[str, dict]) -> list[dict]:
    """并入一批标签：重叠页归属以先到的批次为准，只用它把两批的题目身份接起来。

    模型在缺少前一页上下文时会把续题重新判成新题起点，因此重叠页不一致是正常输入，
    不能据此判整卷失败；冲突只记录诊断，题起点在合并结束后统一收敛。
    """
    labels, questions, materials, error = validate_block_labels(payload, blocks, partial=True)
    if labels is None:
        raise ImportStageError("REGION_LABELS_INVALID", error or "分批标签无效")
    notes: list[dict] = []
    rank = {("question", row["question_key"]): index for index, row in enumerate(combined["questions"])}
    rank.update({("shared_material", row["material_key"]): index for index, row in enumerate(combined["shared_materials"])})
    votes: dict[tuple[str, str], dict[str, int]] = {}
    for block in blocks:
        block_id = block["id"]
        if block_id not in seen:
            continue
        current, previous = labels[block_id], seen[block_id]
        if (current["owner_type"], current["owner_key"], current["role"]) != (
            previous["owner_type"], previous["owner_key"], previous["role"]
        ):
            # 重叠页分歧是分批定位的正常现象（模型缺前文时会把续题判成新题起点），
            # 这里已按先到批次收敛并整卷校验，只记信息级诊断，不因此把自动审核转人工。
            notes.append({
                "code": "batch_overlap_mismatch", "severity": "info",
                "block_id": block_id, "page_no": block["page_no"],
            })
        if current["owner_type"] != previous["owner_type"] or current["owner_type"] not in ("question", "shared_material"):
            continue
        bucket = votes.setdefault((current["owner_type"], current["owner_key"]), {})
        bucket[previous["owner_key"]] = bucket.get(previous["owner_key"], 0) + 1
    key_maps: dict[str, dict[str, str]] = {"question": {}, "shared_material": {}}
    for (owner_type, source), bucket in votes.items():
        key_maps[owner_type][source] = min(
            bucket.items(), key=lambda item: (-item[1], rank.get((owner_type, item[0]), len(rank)))
        )[0]
    counts = {"question": len(combined["questions"]), "shared_material": len(combined["shared_materials"])}
    assigned: dict[tuple[str, str], str] = {}

    def target_key(owner_type: str, source: str) -> str:
        """重叠页已确认的归属优先；其余按首次出现顺序分配整卷 key。"""
        if source in key_maps.get(owner_type, {}):
            return key_maps[owner_type][source]
        known = assigned.get((owner_type, source))
        if known is None:
            counts[owner_type] += 1
            prefix = "q" if owner_type == "question" else "m"
            known = f"{prefix}{counts[owner_type]:04d}"
            assigned[(owner_type, source)] = known
        return known

    for block in blocks:
        block_id = block["id"]
        if block_id in seen:
            continue
        row = labels[block_id]
        owner_type = row["owner_type"]
        translated = {
            "block_id": block_id, "owner_type": owner_type, "role": row["role"],
            "owner_key": target_key(owner_type, row["owner_key"]) if owner_type in key_maps else None,
        }
        if row["reason"] is not None:
            translated["reason"] = row["reason"]
        combined["blocks"].append(translated)
        seen[block_id] = translated
    by_key = {
        "question": {row["question_key"]: row for row in combined["questions"]},
        "shared_material": {row["material_key"]: row for row in combined["shared_materials"]},
    }
    owned = {
        "question": {row["owner_key"] for row in combined["blocks"] if row["owner_type"] == "question"},
        "shared_material": {row["owner_key"] for row in combined["blocks"] if row["owner_type"] == "shared_material"},
    }
    for row in questions:
        key = target_key("question", row["question_key"])
        refs = list(dict.fromkeys(target_key("shared_material", item) for item in row["shared_material_keys"]))
        existing = by_key["question"].get(key)
        if existing is None:
            if key not in owned["question"]:
                continue  # 题面全在重叠页：已由先到批次记录，此处只做身份拼接
            existing = {
                "question_key": key, "question_no": row["question_no"],
                "section_key": row["section_key"], "shared_material_keys": refs,
            }
            combined["questions"].append(existing)
            by_key["question"][key] = existing
            continue
        existing["question_no"] = existing["question_no"] or row["question_no"]
        existing["section_key"] = existing["section_key"] or row["section_key"]
        existing["shared_material_keys"] = list(dict.fromkeys([*existing["shared_material_keys"], *refs]))
    for row in materials:
        key = target_key("shared_material", row["material_key"])
        if key in by_key["shared_material"] or key not in owned["shared_material"]:
            continue
        by_key["shared_material"][key] = {"material_key": key}
        combined["shared_materials"].append(by_key["shared_material"][key])
    return notes


def _converge_batch_labels(combined: dict, leaves: list[dict]) -> list[dict]:
    """合并后收敛：每道现存题恰好一个起点，空题、空材料和悬空引用一律清掉。"""
    order = {block["id"]: block.get("reading_order", 0) for block in leaves}
    owned: dict[str, list[dict]] = {}
    for row in combined["blocks"]:
        if row["owner_type"] == "question":
            owned.setdefault(row["owner_key"], []).append(row)
    kept: list[dict] = []
    for question in combined["questions"]:
        rows = owned.get(question["question_key"])
        if not rows:
            continue
        rows.sort(key=lambda row: (order.get(row["block_id"], 0), row["block_id"]))
        starts = [row for row in rows if row["role"] == "question_start"]
        for row in starts[1:]:
            row["role"] = "question_body"
        if not starts:
            rows[0]["role"] = "question_start"
        kept.append(question)
    kept.sort(key=lambda question: order.get(owned[question["question_key"]][0]["block_id"], 0))
    material_blocks = {row["owner_key"] for row in combined["blocks"] if row["owner_type"] == "shared_material"}
    notes: list[dict] = []
    referenced: set[str] = set()
    for question in kept:
        dropped = [key for key in question["shared_material_keys"] if key not in material_blocks]
        notes.extend({"code": "batch_material_dropped", "severity": "warning", "block_id": key, "page_no": None} for key in dropped)
        question["shared_material_keys"] = [key for key in question["shared_material_keys"] if key in material_blocks]
        referenced.update(question["shared_material_keys"])
    for row in combined["blocks"]:
        if row["owner_type"] == "shared_material" and row["owner_key"] not in referenced:
            # 没有任何题目引用的材料不能留在清单里，块退回未解决而不是被丢弃。
            row.update(owner_type="unresolved", owner_key=None, role="unknown")
    combined["questions"] = kept
    combined["shared_materials"] = [
        row for row in combined["shared_materials"] if row["material_key"] in referenced and row["material_key"] in material_blocks
    ]
    return notes


def _locate_mineru_batches(db, attempt, leaves, batches, pages, snapshot, adapted, max_chars):
    combined = {"schema_version": "question-block-labels-v3", "questions": [], "shared_materials": [], "blocks": []}
    seen: dict[str, dict] = {}
    notes: list[dict] = []
    for batch_index, batch in enumerate(batches):
        page_numbers = {block["page_no"] for block in batch}
        batch_pages = [page for number, page in enumerate(pages, 1) if number in page_numbers]
        while True:
            use_images = bool(batch_pages)
            route = "mineru_block_labels" if use_images else "mineru_text_labels"
            before = attempt.get("external_calls", 0)
            try:
                model = load_frozen_model(db, snapshot, images=use_images)
                payload = _call(attempt, lambda: _request_v3_labels(model, batch, batch_pages, max_chars=max_chars), db=db)
                notes.extend(_merge_v3_batch(payload, batch, combined, seen))
                break
            except ImportStageSuperseded:
                raise
            except Exception as exc:
                _route_result(attempt, route, "failed", _safe_error(exc))
                remaining_batches = len(batches) - batch_index - 1
                if (attempt.get("external_calls", 0) == before or isinstance(exc, BusinessError)
                    or (isinstance(exc, ImportStageError) and not exc.retryable)
                    or _attempt_budget(attempt) - attempt.get("external_calls", 0) <= remaining_batches):
                    raise
                if use_images:
                    batch_pages = []
    notes.extend(_converge_batch_labels(combined, leaves))
    stats: dict = {}
    manifest, extras = manifest_from_block_labels(combined, leaves, stats)
    if manifest is None:
        raise ImportStageError("REGION_LABELS_INVALID", stats.get("invalid_reason") or "分批标签合并无效", retryable=False)
    attempt["raw_labels"] = combined
    attempt["verified_labels"] = extras.get("labels")
    attempt["part_evidence"] = extras.get("part_evidence", [])
    attempt["layout_stats"] = {**stats, **extras.get("stats", {})}
    attempt["layout_diagnostics"] = [*(adapted.get("diagnostics") or []), *notes, *(extras.get("diagnostics") or [])]
    attempt["route_note"] = _label_note(attempt["layout_stats"])
    _route_result(attempt, "mineru_block_labels" if pages else "mineru_text_labels", "succeeded")
    return manifest

def _v3_blocks_payload(blocks: list[dict], *, max_chars: int) -> str:
    columns = ["id", "page_no", "kind", "reading_order", "column", "rect", "text"]
    rows = [{
        "id": block["id"],
        "page_no": block["page_no"],
        "kind": block.get("kind") or "text",
        "reading_order": block.get("reading_order", 0),
        "column": block.get("column", 0),
        "rect": [round(float(value), 2) for value in block["rect"]],
        "text": str(block.get("text") or ""),
    } for block in blocks]
    representations = (
        {"blocks": rows},
        {"columns": columns, "blocks": [[row[column] for column in columns] for row in rows]},
    )
    for payload in representations:
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        if len(encoded) <= max_chars:
            return encoded
    raise ImportStageError("REGION_LAYOUT_TOO_LARGE", "完整块清单超出定位模型输入上限，未截断任何块或文本", retryable=False)


async def _request_v3_labels(model, blocks: list[dict], pages: list[bytes], *, max_chars: int) -> dict:
    text = _v3_blocks_payload(blocks, max_chars=min(max_chars, model.max_input_chars))
    block_pages = sorted({block["page_no"] for block in blocks})
    page_numbers = block_pages if len(block_pages) == len(pages) else list(range(1, len(pages) + 1))
    content = [{"type": "text", "text": text}, *_layout_content(pages, page_numbers=page_numbers)] if pages else text
    return await _chat(model, V3_INSTRUCTION, content)


def _attach_mineru_evidence(db, job, attempt: dict, manifest: dict, source_sha: str, regions: dict) -> None:
    layout = attempt.get("mineru_layout")
    if not layout:
        return
    labels = _store_payload(
        db, job,
        {"schema_version": "question-block-labels-v3", "payload": attempt.get("raw_labels"), "labels": attempt.get("verified_labels")},
        source_sha, artifact_type="question_block_labels", filename="block-labels.json", prefix="block-labels",
    )
    evidence = _store_payload(
        db, job,
        {
            "schema_version": "layout-evidence-v1",
            "artifact_hash": layout.get("artifact_hash"),
            "source_artifact_id": layout.get("source_artifact_id"),
            "coordinate_space": layout.get("coordinate_space"),
            "coordinate_transform_version": layout.get("coordinate_transform_version"),
            "pages": layout.get("pages") or [],
            "block_evidence": (attempt.get("layout_stats") or {}).get("block_evidence") or [],
            "part_evidence": attempt.get("part_evidence") or [],
            "diagnostics": attempt.get("diagnostics") or [],
        },
        source_sha, artifact_type="layout_evidence", filename="layout-evidence.json", prefix="layout-evidence",
    )
    regions.update({
        "block_schema_version": layout.get("schema_version"),
        "artifact_hash": layout.get("artifact_hash"),
        "source_artifact_id": layout.get("source_artifact_id"),
        "coordinate_space": layout.get("coordinate_space"),
        "pages": layout.get("pages") or [],
        "label_artifact_id": str(labels.id),
        "evidence_artifact_id": str(evidence.id),
        "part_evidence": attempt.get("part_evidence") or [],
        "shared_materials": manifest.get("shared_materials") or [],
        "block_overrides": manifest.get("block_overrides") or [],
        "manual_regions": manifest.get("manual_regions") or [],
    })


def _store_payload(db, job, payload: dict, source_sha: str, *, artifact_type: str, filename: str, prefix: str):
    content = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()
    tag = hashlib.sha256(content).hexdigest()[:8]
    return _persist(
        db, job, content, ".json", "application/json", filename, artifact_type, f"{prefix}-{tag}",
        {}, source_sha, 1,
    )


def _run_async(awaitable):
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(awaitable)
    awaitable.close()
    raise ImportStageError("ASYNC_CONTEXT_UNSUPPORTED", "定位阶段不能在事件循环中调用", retryable=False)
