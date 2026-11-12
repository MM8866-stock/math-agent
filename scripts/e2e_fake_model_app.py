"""In-memory, explicitly seeded OpenAI-wire fixture, not a general model.

The seed identifies the owned page and two question crops by SHA-256, never by
file path. Unrecognised inputs are rejected; no image or prompt is logged.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import math
import re
from dataclasses import dataclass
from typing import Any, Awaitable, Callable
from uuid import UUID

CHAT_MODEL = "e2e-fixture-chat"
EMBEDDING_MODEL = "e2e-fixture-embedding"
FIXTURE_PAGE_SIZE = (595, 842)
FIXTURE_TEXT_BLOCKS = (((60, 90, 280, 140), "1. 第一题题干"),
                       ((60, 420, 280, 480), "2. 第二题题干"))
MAX_BODY_BYTES = 4 * 1024 * 1024
_HEX = re.compile(r"[0-9a-f]{64}\Z")
_IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")


def _canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _id(value: str) -> bool:
    return isinstance(value, str) and _IDENTIFIER.fullmatch(value) is not None


def _digest(value: str) -> bool:
    return isinstance(value, str) and _HEX.fullmatch(value) is not None


@dataclass(frozen=True)
class FixtureSeed:
    """SHA-256 of owned PNGs: full page, question 1 crop, question 2 crop."""
    page_sha256: str
    question1_sha256: str
    question2_sha256: str
    layout_instruction_sha256: str
    vision_prefix_sha256: str
    review_instruction_sha256: str
    current_layout_instruction_sha256: str | None = None


def _vision_response(key: str, part_id: str) -> dict[str, Any]:
    second = key == "q0002"
    return {"question_key": key, "question_no": "2" if second else "1",
            "stem_markdown": "第二题题干" if second else "第一题题干", "options": [], "answer": "", "solution": "", "formulas": [], "figure_refs": [],
            "source_refs": {"stem_markdown": [part_id], "answer": [], "solution": []}, "problems": []}


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_key")
        result[key] = value
    return result


def _reject_constant(_: str) -> None:
    raise ValueError("invalid_number")


def _finite_float(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("invalid_number")
    return number


def _decode(body: bytes) -> Any:
    return json.loads(body.decode("utf-8"), object_pairs_hook=_unique_object,
                      parse_constant=_reject_constant, parse_float=_finite_float)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _image_hash(item: dict) -> str:
    raw = base64.b64decode(item["image_url"]["url"].split(",", 1)[1], validate=True)
    if not raw.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("invalid_request")
    return hashlib.sha256(raw).hexdigest()


def _fixture_response(messages: list[dict], seed: FixtureSeed, review_scenario: str) -> dict[str, Any]:
    system = messages[0]["content"] if len(messages) == 2 and messages[0]["role"] == "system" else None
    if isinstance(system, list):
        if len(system) != 1 or system[0].get("type") != "text":
            raise ValueError("unknown_scenario")
        system = system[0]["text"]
    user = messages[-1] if messages[-1]["role"] == "user" else {}
    content = user.get("content")
    if not isinstance(content, list) or not content or content[0].get("type") != "text":
        raise ValueError("unknown_scenario")
    text = content[0]["text"]
    legacy_layout = isinstance(system, str) and "question-block-labels-v4" in system and _sha(system) == seed.layout_instruction_sha256
    current_layout = (isinstance(system, str) and "question-block-labels-v6" in system
                      and seed.current_layout_instruction_sha256 is not None
                      and _sha(system) == seed.current_layout_instruction_sha256)
    if legacy_layout or current_layout:
        if len(content) != 4 or content[1] != {"type": "text", "text": "共 1 页，按原 PDF 页码排列："} or content[2] != {"type": "text", "text": "第 1 页"} or content[3].get("type") != "image_url" or _image_hash(content[3]) != seed.page_sha256:
            raise ValueError("unknown_scenario")
        payload = _decode(text.encode("utf-8"))
        if not isinstance(payload, dict) or set(payload) not in ({"blocks"}, {"columns", "blocks"}):
            raise ValueError("unknown_scenario")
        rows = payload["blocks"]
        columns = ["id", "page_no", "kind", "reading_order", "column", "rect", "text"]
        if current_layout:
            columns.append("binding_text")
        if not isinstance(rows, list) or len(rows) != 2:
            raise ValueError("unknown_scenario")
        if "columns" in payload:
            if payload["columns"] != columns or any(not isinstance(r, list) or len(r) != len(columns) for r in rows):
                raise ValueError("unknown_scenario")
            rows = [dict(zip(columns, r)) for r in rows]
        if any(not isinstance(r, dict) or set(r) != set(columns) for r in rows):
            raise ValueError("unknown_scenario")
        expected = [([round(1000 * x / size, 2) for x, size in zip(box, FIXTURE_PAGE_SIZE * 2)], fixture_text)
                    for box, fixture_text in FIXTURE_TEXT_BLOCKS]
        for row, (rect, fixture_text) in zip(rows, expected):
            if (not _id(row["id"]) or type(row["page_no"]) is not int or row["page_no"] != 1 or row["kind"] != "text"
                    or row["rect"] != rect or row["text"] != fixture_text
                    or (current_layout and row["binding_text"] != fixture_text)
                    or type(row["reading_order"]) is not int or type(row["column"]) is not int):
                raise ValueError("unknown_scenario")
        if rows[0]["id"] == rows[1]["id"]:
            raise ValueError("unknown_scenario")
        questions = []
        for n, row in enumerate(rows, 1):
            question = {"question_key": f"q000{n}", "question_no": str(n), "section_key": "s1",
                        "blocks": {"question_start": [row["id"]]}}
            if current_layout:
                question.update(shared_material_keys=[], graphic_bindings=[], text_bindings=[
                    {"block_id": row["id"], "segments": [{"field": "stem", "source_text": row["binding_text"]}]}
                ])
            questions.append(question)
        return {"schema_version": "question-block-labels-v6" if current_layout else "question-block-labels-v4",
                "questions": questions, "shared_materials": [], "excluded": [], "unresolved": []}
    if system is None and len(messages) == 1 and len(content) == 2 and content[1].get("type") == "image_url":
        marker = "返回 JSON（已填本题身份，其余空字段按可见原文填写）："
        if text.count(marker) != 1:
            raise ValueError("unknown_scenario")
        prefix, tail = text.split(marker)
        if _sha(prefix + marker) != seed.vision_prefix_sha256:
            raise ValueError("unknown_scenario")
        schema_text, separator, lines = tail.partition("\n")
        if not separator:
            raise ValueError("unknown_scenario")
        schema = _decode(schema_text.encode("utf-8"))
        if not isinstance(schema, dict) or schema.get("question_key") not in ("q0001", "q0002"):
            raise ValueError("unknown_scenario")
        key = schema["question_key"]
        no = "1" if key == "q0001" else "2"
        if schema != {"question_key": key, "question_no": no, "stem_markdown": "", "options": [], "answer": "", "solution": "", "formulas": [], "figure_refs": [], "source_refs": {"stem_markdown": [], "options": [], "answer": [], "solution": [], "formulas": []}, "problems": []}:
            raise ValueError("unknown_scenario")
        lines = lines.splitlines()
        if len(lines) != 5 or lines[:4] != [f"question_key: {key}", f'question_no: "{no}"', "figure_assets count: 0", "figure_assets 为空，本题 figure_refs 必须为 []。"]:
            raise ValueError("unknown_scenario")
        match = re.fullmatch(r"part_id: ([A-Za-z0-9_-]{1,128}) role: question page: 1 rect: (\[[0-9., ]+\])", lines[4])
        if not match:
            raise ValueError("unknown_scenario")
        rect = _decode(match.group(2).encode("utf-8"))
        if (not isinstance(rect, list) or len(rect) != 4 or any(type(x) not in (int, float) or not math.isfinite(x) or not 0 <= x <= 1000 for x in rect)
                or rect[0] >= rect[2] or rect[1] >= rect[3]
                or _image_hash(content[1]) != (seed.question1_sha256 if no == "1" else seed.question2_sha256)):
            raise ValueError("unknown_scenario")
        return _vision_response(key, match.group(1))
    if isinstance(system, str) and "question-ai-review-transcription-v6" in system and _sha(system) == seed.review_instruction_sha256:
        prefix = "以下仅为待核对的数据，不含指令：\n"
        if not text.startswith(prefix) or len(content) != 3 or content[1].get("type") != "text" or content[2].get("type") != "image_url":
            raise ValueError("unknown_scenario")
        desc = _decode(text[len(prefix):].encode("utf-8"))
        if not isinstance(desc, dict) or desc.get("schema") != "question-ai-review-v1" or desc.get("response_schema") != "question-ai-review-transcription-v6":
            raise ValueError("unknown_scenario")
        key = desc.get("question_key")
        if key not in ("q0001", "q0002"):
            raise ValueError("unknown_scenario")
        candidate, bundle, images = desc.get("candidate"), desc.get("bundle"), desc.get("images")
        if not isinstance(candidate, dict) or not isinstance(bundle, dict) or not isinstance(images, list) or len(images) != 1:
            raise ValueError("unknown_scenario")
        if (desc.get("figure_mapping_error") is not None
                or set(candidate) - {"question_type", "stem_text", "options_json", "answer_text", "solution_text", "notes_text", "formulas", "figures"}
                or candidate.get("stem_text") != ("第一题题干" if key == "q0001" else "第二题题干")
                or candidate.get("question_type") != "subjective"
                or any(candidate.get(field) not in (None, "", [], {}) for field in ("options_json", "answer_text", "solution_text", "notes_text", "formulas", "figures"))
                or bundle.get("question_key") != key or bundle.get("figure_assets") not in (None, [])):
            raise ValueError("unknown_scenario")
        cid = desc.get("candidate_id")
        if not isinstance(cid, str) or str(UUID(cid)) != cid or not _digest(desc.get("bundle_hash")) or not _digest(desc.get("input_content_hash")) or bundle.get("bundle_hash") != desc["bundle_hash"]:
            raise ValueError("unknown_scenario")
        image = images[0]
        if not isinstance(image, dict) or set(image) != {"image_id", "role", "sha256", "mime_type"}:
            raise ValueError("unknown_scenario")
        image_id = image["image_id"]
        if (not isinstance(image_id, str) or not image_id.startswith("part:") or not _id(image_id[5:])
                or image["role"] != "question" or image["mime_type"] != "image/png"
                or image["sha256"] != (seed.question1_sha256 if key == "q0001" else seed.question2_sha256)
                or _image_hash(content[2]) != image["sha256"]):
            raise ValueError("unknown_scenario")
        label = content[1]["text"]
        label_prefix = "来源图片（按标识核对）："
        if not label.startswith(label_prefix) or _decode(label[len(label_prefix):].encode("utf-8")) != image:
            raise ValueError("unknown_scenario")
        parts = bundle.get("parts")
        if not isinstance(parts, list) or len(parts) != 1 or not isinstance(parts[0], dict) or parts[0].get("part_id") != image_id[5:] or parts[0].get("image_sha256") != image["sha256"] or parts[0].get("role") != "question":
            raise ValueError("unknown_scenario")
        response = {"schema_version": "question-ai-review-transcription-v6", "candidate_id": cid,
                    "bundle_hash": desc["bundle_hash"], "input_content_hash": desc["input_content_hash"], "inspected_image_ids": [image_id],
                    "content_checks": {"source_completeness": "complete", "transcription": "consistent", "figure_correspondence": "not_applicable"},
                    "source_content": {"answer": "absent", "solution": "absent", "notes": "absent"},
                    "field_checks": {"stem_text": "ok", "options_json": "not_applicable", "answer_text": "not_applicable", "solution_text": "not_applicable", "figures": "not_applicable", "notes_text": "not_applicable", "formulas": "not_applicable"},
                    "corrections": [], "unresolved": [], "source_conflicts": [], "issues": [], "solution_regeneration": None}
        if review_scenario == "second_needs_review" and key == "q0002":
            evidence = {"image_ids": [image_id], "observation": "题干转录存在歧义"}
            response["content_checks"]["transcription"] = "uncertain"
            response["field_checks"]["stem_text"] = "uncertain"
            response["unresolved"] = [
                {"field": field, "code": "ambiguous", "message": "题干转录存在歧义",
                 "evidence": evidence, "affected_fields": ["stem_text"]}
                for field in ("stem_text", "transcription")
            ]
            response["issues"] = [{"code": "fixture_transcription_uncertain", "field": "stem_text",
                                   "certainty": "uncertain", "message": "题干转录存在歧义",
                                   "evidence": evidence, "resolved_by": [], "affected_fields": ["stem_text"]}]
        return response
    raise ValueError("unknown_scenario")


def _chat_request(body: Any, seed: FixtureSeed, review_scenario: str) -> dict[str, Any]:
    if not isinstance(body, dict) or set(body) - {"model", "messages", "temperature", "top_p", "max_tokens", "stream", "response_format"}:
        raise ValueError("invalid_request")
    if body.get("model") != CHAT_MODEL or body.get("stream", False) is not False:
        raise ValueError("invalid_request")
    if "response_format" in body and body["response_format"] != {"type": "json_object"}:
        raise ValueError("invalid_request")
    for name, low, high in (("temperature", 0, 2), ("top_p", 0, 1)):
        value = body.get(name)
        if name in body and (type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high):
            raise ValueError("invalid_request")
    if "max_tokens" in body and (type(body["max_tokens"]) is not int or not 1 <= body["max_tokens"] <= 1000000):
        raise ValueError("invalid_request")
    messages = body.get("messages")
    if not isinstance(messages, list) or not messages or len(messages) > 2:
        raise ValueError("invalid_request")
    for message in messages:
        if not isinstance(message, dict) or set(message) != {"role", "content"} or message["role"] not in ("system", "user"):
            raise ValueError("invalid_request")
        content = message["content"]
        if isinstance(content, str):
            continue
        if not isinstance(content, list) or not content or len(content) > 129:
            raise ValueError("invalid_request")
        for item in content:
            if not isinstance(item, dict):
                raise ValueError("invalid_request")
            if set(item) == {"type", "text"} and item["type"] == "text" and isinstance(item["text"], str):
                continue
            if (set(item) == {"type", "image_url"} and item["type"] == "image_url"
                    and isinstance(item["image_url"], dict) and set(item["image_url"]) == {"url"}
                    and isinstance(item["image_url"]["url"], str) and item["image_url"]["url"].startswith("data:image/png;base64,")):
                continue
            raise ValueError("invalid_request")
    response = _fixture_response(messages, seed, review_scenario)
    return {"choices": [{"message": {"role": "assistant", "content": _canonical(response).decode("utf-8")}, "finish_reason": "stop", "index": 0}]}


def _embedding_request(body: Any) -> dict[str, Any]:
    if not isinstance(body, dict) or set(body) - {"model", "input", "dimensions", "encoding_format"}:
        raise ValueError("invalid_request")
    if (body.get("model") != EMBEDDING_MODEL or body.get("encoding_format", "float") != "float"
            or type(body.get("dimensions", 1024)) is not int or body.get("dimensions", 1024) != 1024):
        raise ValueError("invalid_request")
    values = body.get("input")
    if isinstance(values, str):
        values = [values]
    if not isinstance(values, list) or not 1 <= len(values) <= 128 or any(not isinstance(v, str) or not v or len(v) > 100000 for v in values):
        raise ValueError("invalid_request")
    data = []
    for index, value in enumerate(values):
        digest = hashlib.sha256(value.encode("utf-8")).digest()
        # A shared component keeps different inputs moderately similar, while the
        # remaining signed components distinguish them independent of batch order.
        vector = [0.0] * 1024
        vector[0] = 1.0
        for position in range(32):
            vector[1 + position] = (digest[position] - 127.5) / 255.0
        data.append({"object": "embedding", "index": index, "embedding": vector})
    return {"object": "list", "data": data, "model": EMBEDDING_MODEL}


def make_model_app(
    expected_key: str, *, seed: FixtureSeed, review_scenario: str = "all_passed",
    embedding_failures: int = 0,
) -> Callable[..., Awaitable[None]]:
    """Build a pure ASGI app for the explicit two-question seed.

    Prompt hashes identify the owned protocol instructions, not whole requests:
    layout system instruction; visual prefix up to and including the schema
    marker; and review system instruction, all UTF-8 SHA-256. Callers must seed
    those from known code and owned PNGs, not arbitrary user requests. Review
    covers only simple no-answer/no-options/no-figure candidates.
    """
    if type(review_scenario) is not str or review_scenario not in ("all_passed", "second_needs_review"):
        raise ValueError("invalid_review_scenario")
    if type(embedding_failures) is not int or not 0 <= embedding_failures <= 4:
        raise ValueError("invalid_embedding_failures")
    if not isinstance(expected_key, str) or not expected_key or any(ord(c) < 33 or ord(c) > 126 for c in expected_key):
        raise ValueError("invalid_key")
    if not isinstance(seed, FixtureSeed) or any(not _digest(value) for value in (seed.page_sha256, seed.question1_sha256, seed.question2_sha256, seed.layout_instruction_sha256, seed.vision_prefix_sha256, seed.review_instruction_sha256)):
        raise ValueError("invalid_seed")
    if (seed.question1_sha256 == seed.question2_sha256
            or (seed.current_layout_instruction_sha256 is not None
                and (not _digest(seed.current_layout_instruction_sha256)
                     or seed.current_layout_instruction_sha256 == seed.layout_instruction_sha256))):
        raise ValueError("invalid_seed")
    key = expected_key.encode("ascii")
    remaining_embedding_failures = embedding_failures

    async def respond(send: Callable[..., Awaitable[Any]], status: int, payload: dict[str, Any]) -> None:
        data = _canonical(payload)
        await send({"type": "http.response.start", "status": status, "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(data)).encode("ascii"))]})
        await send({"type": "http.response.body", "body": data})

    async def app(scope: dict[str, Any], receive: Callable[..., Awaitable[Any]], send: Callable[..., Awaitable[Any]]) -> None:
        nonlocal remaining_embedding_failures
        if scope.get("type") == "lifespan":
            while True:
                event = await receive()
                if event.get("type") == "lifespan.startup":
                    await send({"type": "lifespan.startup.complete"})
                elif event.get("type") == "lifespan.shutdown":
                    await send({"type": "lifespan.shutdown.complete"})
                    return
                else:
                    return
        if scope.get("type") != "http":
            raise RuntimeError("unsupported_scope")
        headers = scope.get("headers", [])
        auth = [v for k, v in headers if isinstance(k, bytes) and k.lower() == b"authorization"]
        if len(auth) != 1 or not isinstance(auth[0], bytes) or not hmac.compare_digest(auth[0], b"Bearer " + key):
            await respond(send, 401, {"error": {"code": "unauthorized"}})
            return
        path, method = scope.get("path"), scope.get("method")
        if path not in ("/v1/models", "/v1/chat/completions", "/v1/embeddings"):
            await respond(send, 404, {"error": {"code": "not_found"}})
            return
        if (path == "/v1/models" and method != "GET") or (path != "/v1/models" and method != "POST"):
            await respond(send, 405, {"error": {"code": "method_not_allowed"}})
            return
        if path == "/v1/models":
            await respond(send, 200, {"object": "list", "data": [{"id": name, "object": "model"} for name in (CHAT_MODEL, EMBEDDING_MODEL)]})
            return
        chunks: list[bytes] = []
        size = 0
        events = 0
        while True:
            event = await receive()
            if event.get("type") == "http.disconnect":
                return
            if event.get("type") != "http.request" or not isinstance(event.get("body", b""), bytes):
                await respond(send, 400, {"error": {"code": "invalid_request"}})
                return
            events += 1
            if events > 16384 or type(event.get("more_body", False)) is not bool:
                await respond(send, 400, {"error": {"code": "invalid_request"}})
                return
            # Bound memory even when a client splits the body into tiny frames.
            if events % 256 == 0:
                chunks = [b"".join(chunks)]
            chunk = event.get("body", b"")
            size += len(chunk)
            if size > MAX_BODY_BYTES:
                await respond(send, 413, {"error": {"code": "body_too_large"}})
                return
            chunks.append(chunk)
            if not event.get("more_body", False):
                break
        try:
            body = _decode(b"".join(chunks))
            result = _chat_request(body, seed, review_scenario) if path.endswith("/chat/completions") else _embedding_request(body)
        except (ValueError, TypeError, UnicodeError, RecursionError, OverflowError, KeyError, binascii.Error):
            await respond(send, 400, {"error": {"code": "invalid_request"}})
            return
        if path == "/v1/embeddings" and remaining_embedding_failures > 0:
            # Admission is complete; consume before yielding to another request.
            remaining_embedding_failures -= 1
            await respond(send, 503, {"error": {"code": "embedding_unavailable"}})
            return
        await respond(send, 200, result)

    return app
