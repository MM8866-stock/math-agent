"""来源完整契约的定位与有界纠错流程。无真实模型调用。"""

import asyncio
import json
from types import SimpleNamespace

import pytest

from app.services.imports.layout_config import mineru_layout_config
from app.services.imports.layout_labels_v6 import (
    V6_INSTRUCTION,
    V6_SOURCE_COMPLETE_INSTRUCTION,
    V6_SOURCE_COMPLETE_V1_INSTRUCTION,
)
from app.services.imports.layout_text_semantics import (
    LABEL_CONTRACT_SOURCE_COMPLETE as CONTRACT,
    LABEL_CONTRACT_SOURCE_COMPLETE_V1 as FROZEN_CONTRACT,
    LABEL_SCHEMA_VERSION_V6 as V6,
)
from datetime import datetime, timedelta, timezone

from sqlalchemy.exc import OperationalError

from app.models import ImportJobStage, ImportJobStatus
from app.services.imports.layout_capacity_recovery import RECOVERY_STATE
from app.services.imports.stages import layout
from app.services.imports.stages.prepare_pdf import ImportStageError, ImportStageSuperseded

START_TEXT = "1. 已知函数 f(x)=x+1，求 f(2)。"
BODY_TEXT = "（1）求定义域；（2）求值域。"


def leaves():
    return [
        {
            "id": "p1b0", "page_no": 1, "kind": "text", "text": START_TEXT,
            "rect": [10, 10, 300, 40], "reading_order": 0, "label_input": True,
        },
        {
            "id": "p1b1", "page_no": 1, "kind": "text", "text": BODY_TEXT,
            "rect": [10, 50, 300, 90], "reading_order": 1, "label_input": True,
        },
    ]


def good_payload():
    return {
        "schema_version": V6,
        "questions": [
            {
                "question_key": "q0001",
                "question_no": "1",
                "section_key": "s1",
                "shared_material_keys": [],
                "blocks": {"question_start": ["p1b0"], "question_body": ["p1b1"]},
                "graphic_bindings": [],
                "text_bindings": [
                    {"block_id": "p1b0", "segments": [{"field": "stem", "source_text": START_TEXT}]},
                    {"block_id": "p1b1", "segments": [{"field": "stem", "source_text": BODY_TEXT}]},
                ],
            }
        ],
        "shared_materials": [],
        "excluded": [],
        "unresolved": [],
    }


def null_binding_payload():
    data = good_payload()
    data["questions"][0]["text_bindings"][1]["segments"] = None
    return data


def duplicate_block_payload():
    data = good_payload()
    data["questions"][0]["blocks"]["option"] = ["p1b1"]
    return data


def make_attempt():
    return {
        "job_id": "job",
        "external_calls": 0,
        "route_history": [],
        "stage_inputs": {
            "layout_config": mineru_layout_config(),
            "layout_binding": {"id": "same"},
        },
    }


def install_harness(monkeypatch, request, *, patch_record=True, input_blocks=None):
    """只替换模型、参考图与诊断持久化边界；校验、反馈和预算走真实代码。"""

    monkeypatch.setattr(layout, "load_mineru_layout", lambda *args, **kwargs: {
        "ok": True, "blocks": leaves() if input_blocks is None else input_blocks,
        "diagnostics": [], "pages": [{"page_no": 1}],
        "schema_version": "mineru-page-blocks-v1", "artifact_hash": "hash",
        "source_artifact_id": "artifact", "coordinate_space": "mineru-page-points-3.4.4",
        "coordinate_transform_version": "mineru-display-space-v1", "page_count": 1, "parser": {},
    })
    monkeypatch.setattr(layout, "frozen_binding_images_ok", lambda *args, **kwargs: (True, None))
    monkeypatch.setattr(
        layout, "load_frozen_model",
        lambda db, snapshot, images: SimpleNamespace(images=images, binding=snapshot, max_input_chars=32000),
    )
    monkeypatch.setattr(layout, "_reference_pages", lambda *args, **kwargs: [b"png-1"])
    monkeypatch.setattr(layout, "_request_labels", request)
    records = []

    def record(db, attempt, observation, stats, *, code):
        entry = {
            "code": code,
            "observation": dict(observation),
            "diagnostic": stats.get("label_diagnostic") or {"code": code, "issues": []},
        }
        records.append(entry)
        attempt.setdefault("label_attempt_diagnostics", []).append(entry)

    if patch_record:
        monkeypatch.setattr(layout, "_record_label_diagnostic", record)
    return records


def test_bad_then_good_resends_full_blocks_with_safe_feedback(monkeypatch):
    calls = []

    async def request(model, sent, pages, *, max_chars, label_schema_version, label_contract_version=None, feedback=None):
        calls.append({
            "ids": [block["id"] for block in sent],
            "texts": [block["text"] for block in sent],
            "pages": pages,
            "images": model.images,
            "max_chars": max_chars,
            "schema": label_schema_version,
            "contract": label_contract_version,
            "feedback": feedback,
        })
        return null_binding_payload() if len(calls) == 1 else good_payload()

    records = install_harness(monkeypatch, request)
    attempt = make_attempt()
    manifest = layout._locate_mineru(None, attempt, b"pdf")

    assert manifest["schema_version"] == "question-regions-v2"
    assert len(calls) == 2
    first, second = calls
    assert first["feedback"] is None
    assert second["feedback"]["code"] == "LABELS_INVALID"
    assert [issue["code"] for issue in second["feedback"]["issues"]] == ["NONEMPTY_SOURCE_NULL"]
    assert second["feedback"]["issues"][0]["examples"] == [
        {"block_id": "p1b1", "path": "$.questions[0].text_bindings[1].segments"}
    ]
    # 同一份完整块、同一参考图、同一模型容量与字符上限；没有新增调用或扩容。
    assert second["ids"] == first["ids"] == ["p1b0", "p1b1"]
    assert second["texts"] == first["texts"] == [START_TEXT, BODY_TEXT]
    assert second["pages"] == first["pages"] == [b"png-1"]
    assert second["images"] is first["images"] is True
    assert second["max_chars"] == first["max_chars"] == 32000
    assert second["contract"] == CONTRACT
    assert attempt["external_calls"] == 2
    assert [item["route"] for item in attempt["route_history"]] == ["mineru_block_labels"] * 2
    assert [record["code"] for record in records] == ["REGION_LABELS_INVALID", "LABELS_ACCEPTED"]
    assert [record["diagnostic"]["code"] for record in records] == ["LABELS_INVALID", "LABELS_ACCEPTED"]
    assert records[0]["diagnostic"]["issues"][0]["code"] == "NONEMPTY_SOURCE_NULL"
    assert records[0]["observation"]["reference_images"] == 1
    assert records[1]["observation"]["reference_images"] == 1
    assert records[0]["observation"]["input_chars"] <= 32000
    assert len(records[0]["observation"]["response_sha256"]) == 64
    # 诊断只留码、计数、ID 与路径，不落原文。
    serialized = json.dumps(records, ensure_ascii=False)
    assert START_TEXT not in serialized and BODY_TEXT not in serialized


def test_shared_structure_is_reemitted_as_excluded_and_never_enters_question_parts(monkeypatch):
    calls = []
    input_blocks = leaves()
    input_blocks[1]["text"] = "知识精讲：概念与公式回顾"
    bad = good_payload()
    question = bad["questions"][0]
    question["shared_material_keys"] = ["m1"]
    heading = question["blocks"].pop("question_body")
    question["text_bindings"].pop()
    bad["shared_materials"] = [{
        "material_key": "m1", "blocks": {"structure": heading}, "graphic_bindings": [],
        "text_bindings": [{"block_id": "p1b1", "field": "stem"}],
    }]
    corrected = good_payload()
    corrected["questions"][0]["blocks"].pop("question_body")
    corrected["questions"][0]["text_bindings"].pop()
    corrected["excluded"] = [{"block_id": "p1b1", "role": "structure", "reason": "章节讲解"}]

    async def request(model, sent, pages, *, max_chars, label_schema_version, label_contract_version=None, feedback=None):
        calls.append(feedback)
        return bad if len(calls) == 1 else corrected

    records = install_harness(monkeypatch, request, input_blocks=input_blocks)
    manifest = layout._locate_mineru(None, make_attempt(), b"pdf")

    assert calls == [None, {"code": "LABELS_INVALID", "issues": [{
        "code": "EXCLUDED_ROLE_IN_OWNER", "count": 1,
        "examples": [{"path": "$.shared_materials[0].blocks.structure", "block_ids": heading}],
    }]}]
    assert [record["code"] for record in records] == ["REGION_LABELS_INVALID", "LABELS_ACCEPTED"]
    assert manifest["shared_materials"] == []
    assert [part["block_ids"] for part in manifest["questions"][0]["parts"]] == [["p1b0"]]


def test_duplicate_block_then_good_keeps_images_and_explains_duplicate(monkeypatch):
    calls = []

    async def request(model, sent, pages, *, max_chars, label_schema_version, label_contract_version=None, feedback=None):
        calls.append({"pages": pages, "feedback": feedback})
        return duplicate_block_payload() if len(calls) == 1 else good_payload()

    records = install_harness(monkeypatch, request)
    attempt = make_attempt()
    manifest = layout._locate_mineru(None, attempt, b"pdf")

    assert manifest is not None
    assert len(calls) == 2
    issues = calls[1]["feedback"]["issues"]
    assert [issue["code"] for issue in issues] == ["DUPLICATE_BLOCK_ID"]
    assert issues[0]["examples"] == [
        {
            "block_id": "p1b1",
            "paths": [
                "$.questions[0].blocks.question_body[0]",
                "$.questions[0].blocks.option[0]",
            ],
        }
    ]
    # 内容失败不当作图片不可用：两次都带同一参考图。
    assert calls[1]["pages"] == calls[0]["pages"] == [b"png-1"]
    assert [record["code"] for record in records] == ["REGION_LABELS_INVALID", "LABELS_ACCEPTED"]
    assert [record["diagnostic"]["code"] for record in records] == ["LABELS_INVALID", "LABELS_ACCEPTED"]


def test_repeated_bad_stops_at_the_original_three_call_budget(monkeypatch):
    calls = []

    async def request(model, sent, pages, *, max_chars, label_schema_version, label_contract_version=None, feedback=None):
        calls.append(feedback)
        return null_binding_payload()

    records = install_harness(monkeypatch, request)
    attempt = make_attempt()
    with pytest.raises(ImportStageError) as info:
        layout._locate_mineru(None, attempt, b"pdf")

    assert info.value.code == "REGION_LABELS_INVALID"
    assert info.value.retryable is False
    assert "已停止自动重试" in info.value.safe_message
    assert len(calls) == 3
    assert calls[0] is None and calls[1] is not None and calls[2] is not None
    assert attempt["external_calls"] == 3
    assert len(records) == 3
    assert {record["code"] for record in records} == {"REGION_LABELS_INVALID"}
    assert {record["diagnostic"]["code"] for record in records} == {"LABELS_INVALID"}
    assert all("coverage" in record["diagnostic"] for record in records)
    assert records[0]["diagnostic"]["coverage"]["nonempty_source_null_blocks"] == 1
    assert all(record["observation"]["reference_images"] == 1 for record in records)
    assert all(len(record["observation"]["response_sha256"]) == 64 for record in records)


def test_length_finish_is_rejected_even_after_feedback_changes_the_prompt(monkeypatch):
    gateway = SimpleNamespace(calls=[], response={
        "choices": [{"message": {"content": json.dumps(good_payload())}, "finish_reason": "length"}],
    })

    async def chat(**kwargs):
        gateway.calls.append(kwargs)
        return gateway.response

    gateway.chat = chat
    monkeypatch.setattr(layout, "get_model_http_gateway", lambda: gateway)
    model = SimpleNamespace(
        api_url="https://example.invalid/v1", api_key="k", model_name="m",
        temperature=0.0, top_p=1.0, max_output_tokens=4096, response_format=None,
        api_path="/chat/completions", timeout_seconds=30, api_style="openai",
        custom_headers=None, max_input_chars=32000,
    )
    feedback = {
        "code": "LABELS_INVALID",
        "issues": [{"code": "NONEMPTY_SOURCE_NULL", "count": 1,
                    "examples": [{"block_id": "p1b1", "path": "$.questions[0].text_bindings[1].segments"}]}],
    }
    with pytest.raises(ImportStageError) as info:
        asyncio.run(layout._request_labels(
            model, leaves(), [b"png-1"], max_chars=32000,
            label_schema_version=V6, label_contract_version=CONTRACT, feedback=feedback,
        ))

    assert info.value.code == "REGION_LAYOUT_OUTPUT_TOO_LARGE"
    assert info.value.retryable is False
    assert len(gateway.calls) == 1
    content = gateway.calls[0]["messages"][1]["content"]
    prompt = content[0]["text"] if isinstance(content, list) else content
    assert "label_correction" in prompt
    assert prompt.count("p1b0") >= 1 and prompt.count("p1b1") >= 1


def test_source_complete_prompt_requires_text_for_nonempty_source():
    assert layout._label_instruction(V6, CONTRACT) == V6_SOURCE_COMPLETE_INSTRUCTION
    assert layout._label_instruction(V6, FROZEN_CONTRACT) == V6_SOURCE_COMPLETE_V1_INSTRUCTION
    assert "【标注】" in V6_SOURCE_COMPLETE_INSTRUCTION and "【标注】" not in V6_SOURCE_COMPLETE_V1_INSTRUCTION
    assert layout._label_instruction(V6, None) == V6_INSTRUCTION
    assert V6_SOURCE_COMPLETE_INSTRUCTION != V6_INSTRUCTION
    assert "来源不可用" in V6_SOURCE_COMPLETE_INSTRUCTION
    assert "field=unknown" in V6_SOURCE_COMPLETE_INSTRUCTION
    assert "只有 binding_text 全为空白" in V6_SOURCE_COMPLETE_INSTRUCTION
    # 新契约提示额外明示稳定 ID 规则，旧提示保持原样。
    assert "1–24" in V6_SOURCE_COMPLETE_INSTRUCTION
    assert "以 ASCII 字母开头" in V6_SOURCE_COMPLETE_INSTRUCTION
    assert "章节未知时 section_key 用 null" in V6_SOURCE_COMPLETE_INSTRUCTION
    assert "以 ASCII 字母开头" not in V6_INSTRUCTION
    with pytest.raises(ImportStageError) as info:
        layout._label_instruction(V6, "source-complete-v9")
    assert info.value.code == "REGION_LAYOUT_VERSION"
    with pytest.raises(ImportStageError):
        layout._label_instruction("question-block-labels-v5", CONTRACT)


def test_note_mislabel_is_corrected_before_labels_are_published(monkeypatch):
    input_blocks = leaves()
    note = "【标注】【知识点】条件概率"
    input_blocks[1]["text"] = note
    calls = []

    async def request(model, sent, pages, *, max_chars, label_schema_version, label_contract_version, feedback):
        calls.append(feedback)
        data = good_payload()
        owner = data["questions"][0]
        owner["blocks"]["answer"] = owner["blocks"].pop("question_body")
        binding = {"block_id": "p1b1", "field": "unknown"}
        if feedback is not None:
            assert feedback["issues"][0]["examples"] == [{
                "block_id": "p1b1", "path": "$.questions[0].text_bindings[1].segments",
                "reason": "notes_heading_requires_notes",
            }]
            binding.update(field="notes", notes_role="solution")
        owner["text_bindings"][1] = binding
        return data

    records = install_harness(monkeypatch, request, input_blocks=input_blocks)
    attempt = make_attempt()
    layout._locate_mineru(None, attempt, b"pdf")

    assert calls[0] is None and len(calls) == 2
    assert attempt["verified_labels"]["p1b1"]["text_segments"] == [
        {"field": "notes", "notes_role": "solution", "source_text": note}
    ]
    assert note not in json.dumps(records[0], ensure_ascii=False)


def request_text_base(blocks, **kwargs):
    return layout._label_blocks_payload(blocks, max_chars=10**6, text_bindings=True, **kwargs)


def prefix_length(value):
    encoded = json.dumps(
        {"action": "correct_and_reemit_full_document", **value},
        ensure_ascii=False, separators=(",", ":"),
    )
    return len('{"label_correction":' + encoded + ',')


def test_feedback_shares_the_same_character_limit_without_truncating_blocks():
    blocks = leaves()
    base = request_text_base(blocks)
    feedback = {
        "code": "LABELS_INVALID",
        "issues": [
            {"code": "DUPLICATE_BLOCK_ID", "count": 1,
             "examples": [{"block_id": "p1b1", "paths": ["$.questions[0].blocks.option[0]"]}]},
        ],
    }
    text = layout._label_request_text(blocks, max_chars=32000, text_bindings=True, feedback=feedback)
    data = json.loads(text)
    assert data["label_correction"] == {"action": "correct_and_reemit_full_document", **feedback}
    assert [block["id"] for block in data["blocks"]] == ["p1b0", "p1b1"]
    assert [block["binding_text"] for block in data["blocks"]] == [START_TEXT, BODY_TEXT]
    assert len(text) <= 32000
    # 无反馈时与整卷输入逐字节相同。
    assert layout._label_request_text(blocks, max_chars=len(base), text_bindings=True) == base


def test_tight_budget_shrinks_feedback_but_keeps_every_block_and_text():
    blocks = leaves()
    base = request_text_base(blocks)
    feedback = {
        "code": "LABELS_INVALID",
        "issues": [
            {"code": "DUPLICATE_BLOCK_ID", "count": 8,
             "examples": [{"block_id": "p1b1", "paths": [f"$.questions[0].blocks.option[{i}]" for i in range(2)]}]},
            {"code": "TEXT_BINDING_MISSING", "count": 8, "block_ids": ["p1b0", "p1b1"]},
        ],
    }
    minimal_prefix = prefix_length({"code": feedback["code"]})
    max_chars = len(base) - 1 + minimal_prefix + 2
    text = layout._label_request_text(blocks, max_chars=max_chars, text_bindings=True, feedback=feedback)
    data = json.loads(text)
    assert len(text) <= max_chars
    assert data["label_correction"]["code"] == "LABELS_INVALID"
    for issue in data["label_correction"].get("issues", []):
        assert set(issue) <= {"code", "count"}
        if "count" in issue:
            assert isinstance(issue["count"], int) and not isinstance(issue["count"], bool)
    assert [block["id"] for block in data["blocks"]] == ["p1b0", "p1b1"]
    assert [block["binding_text"] for block in data["blocks"]] == [START_TEXT, BODY_TEXT]
    assert "examples" not in text and "block_ids" not in text


def test_feedback_that_cannot_fit_is_rejected_instead_of_expanding_the_budget():
    blocks = leaves()
    base = request_text_base(blocks)
    feedback = {
        "code": "LABELS_INVALID",
        "issues": [{"code": "NONEMPTY_SOURCE_NULL", "count": 1,
                    "examples": [{"block_id": "p1b1", "path": "$.questions[0].text_bindings[1].segments"}]}],
    }
    with pytest.raises(ImportStageError) as info:
        layout._label_request_text(blocks, max_chars=len(base), text_bindings=True, feedback=feedback)
    assert info.value.code == "REGION_LAYOUT_TOO_LARGE"
    assert "未增加预算或截断原文" in info.value.safe_message
    # 原块清单本身仍可完整放入，说明拒绝只因反馈超出同一上限。
    assert layout._label_request_text(blocks, max_chars=len(base), text_bindings=True) == base


class FakeDb:
    def __init__(self):
        self.commits = 0

    def commit(self):
        self.commits += 1


def test_diagnostic_record_keeps_counts_and_hashes_inside_the_attempt_fence(monkeypatch):
    db = FakeDb()
    job = SimpleNamespace(stage_states={})
    monkeypatch.setattr(layout, "_current_label_attempt", lambda db, attempt: (job, {}))
    attempt = make_attempt()
    attempt["external_calls"] = 2
    attempt["mineru_layout"] = {"artifact_hash": "hash"}
    attempt["stage_inputs"]["layout_config"] = mineru_layout_config()
    layout._record_label_diagnostic(
        db, attempt, {"input_chars": 100, "response_sha256": "a" * 64}, {}, code="REGION_LABELS_INVALID",
    )
    record = attempt["label_attempt_diagnostics"][0]
    assert record["call"] == 2
    assert record["code"] == "REGION_LABELS_INVALID"
    assert record["label_schema_version"] == V6
    assert record["label_contract_version"] == CONTRACT
    assert record["artifact_hash"] == "hash"
    assert record["diagnostic"] == {"code": "REGION_LABELS_INVALID", "issues": []}
    assert db.commits == 1
    assert job.stage_states["locating_questions"]["label_attempt_diagnostics"] == [record]


def test_stale_attempt_cannot_persist_a_diagnostic(monkeypatch):
    db = FakeDb()

    def superseded(db, attempt):
        raise ImportStageSuperseded("REGION_STAGE_SUPERSEDED", "题目定位已不再适用", retryable=False)

    monkeypatch.setattr(layout, "_current_label_attempt", superseded)
    attempt = make_attempt()
    with pytest.raises(ImportStageSuperseded):
        layout._record_label_diagnostic(db, attempt, {}, {}, code="LABELS_INVALID")
    assert db.commits == 0
    assert "label_attempt_diagnostics" not in attempt


class DiagnosticDb:
    """诊断持久化边界替身：可按调用次序注入查询/提交失败，并记录 rollback。"""

    def __init__(self, job, *, fail_get_at=(), fail_commit_at=(), fail_rollback=None):
        self.job = job
        self.fail_get_at = set(fail_get_at)
        self.fail_commit_at = set(fail_commit_at)
        self.fail_rollback = fail_rollback
        self.get_calls = 0
        self.commit_calls = 0
        self.rollback_calls = 0

    def get(self, *args, **kwargs):
        self.get_calls += 1
        if self.get_calls in self.fail_get_at:
            raise _db_error()
        return self.job

    def commit(self):
        self.commit_calls += 1
        if self.commit_calls in self.fail_commit_at:
            raise _db_error()

    def rollback(self):
        self.rollback_calls += 1
        if self.fail_rollback is not None:
            raise self.fail_rollback() if callable(self.fail_rollback) else self.fail_rollback


def _db_error():
    return OperationalError(
        "SELECT api_key, text FROM model_bindings WHERE note='sk-live-secret'",
        {"source": START_TEXT},
        Exception("driver exploded"),
    )


def diagnostic_job(attempt, *, recovery=None):
    expires = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    states = {"locating_questions": {
        "status": "running", "attempt_token": "token", "external_calls": 0,
        "attempt_expires_at": expires,
    }}
    if recovery is not None:
        states[RECOVERY_STATE] = recovery
    return SimpleNamespace(
        stage_states=states, stage_outputs={}, stage_inputs=attempt["stage_inputs"],
        cancel_requested=False, status=ImportJobStatus.running,
        current_stage=ImportJobStage.locating_questions,
    )


def attempt_with_token():
    attempt = make_attempt()
    attempt["token"] = "token"
    return attempt


def test_diagnostic_query_failure_keeps_primary_length_error_and_rolls_back(monkeypatch):
    calls = []

    async def request(model, sent, pages, *, max_chars, label_schema_version, label_contract_version=None, feedback=None):
        calls.append(feedback)
        raise ImportStageError(
            "REGION_LAYOUT_OUTPUT_TOO_LARGE",
            "完整块标签超出定位模型输出预算；请按完整题目或章节拆成多个文件重新上传，未接受截断结果",
            retryable=False,
        )

    install_harness(monkeypatch, request, patch_record=False)
    attempt = attempt_with_token()
    db = DiagnosticDb(diagnostic_job(attempt), fail_get_at={2})
    with pytest.raises(ImportStageError) as info:
        layout._locate_mineru(db, attempt, b"pdf")

    # 诊断持久化失败是本轮有意的阻断分类；主错误文案必须保留在因果信息里。
    assert info.value.code == "REGION_LABEL_DIAGNOSTIC_FAILED"
    assert "完整块标签超出定位模型输出预算" in info.value.safe_message
    assert "定位诊断未能保存" in info.value.safe_message
    assert info.value.retryable is False
    assert len(calls) == 1
    assert db.rollback_calls >= 1
    assert not isinstance(info.value, OperationalError)
    surfaced = f"{info.value} {info.value.safe_message}"
    for leaked in ("SELECT", "api_key", "sk-live-secret", "driver exploded", START_TEXT):
        assert leaked not in surfaced
    assert "SELECT" not in json.dumps(attempt.get("label_attempt_diagnostics", []), ensure_ascii=False)


def test_diagnostic_commit_failure_never_masks_the_last_budget_protocol_error(monkeypatch):
    calls = []

    async def request(model, sent, pages, *, max_chars, label_schema_version, label_contract_version=None, feedback=None):
        calls.append(feedback)
        raise ImportStageError("REGION_LABELS_INVALID", "标签结果无法用于切题")

    install_harness(monkeypatch, request, patch_record=False)
    attempt = attempt_with_token()
    db = DiagnosticDb(diagnostic_job(attempt), fail_commit_at={2, 4, 6})
    with pytest.raises(ImportStageError) as info:
        layout._locate_mineru(db, attempt, b"pdf")

    assert info.value.code == "REGION_LABEL_DIAGNOSTIC_FAILED"
    assert "标签结果无法用于切题" in info.value.safe_message
    assert "定位诊断未能保存" in info.value.safe_message
    assert info.value.retryable is False
    assert 1 <= len(calls) <= 3
    assert db.commit_calls <= 6
    assert db.rollback_calls >= 1
    assert not isinstance(info.value, OperationalError)
    assert "SELECT" not in info.value.safe_message


def test_diagnostic_failure_keeps_single_recovery_call_and_its_error(monkeypatch):
    calls = []

    async def request(model, sent, pages, *, max_chars, label_schema_version, label_contract_version=None, feedback=None):
        calls.append(feedback)
        raise ImportStageError("REGION_LABELS_INVALID", "标签结果无法用于切题")

    install_harness(monkeypatch, request, patch_record=False)
    attempt = attempt_with_token()
    attempt[RECOVERY_STATE] = {"operation_id": "op"}
    recovery = {
        "operation_id": "op", "used_calls": 0, "max_calls": 1,
        "source_sha256": None, "source_artifact_id": "artifact",
        "artifact_hash": "hash", "artifact_sha256": None,
    }
    db = DiagnosticDb(diagnostic_job(attempt, recovery=recovery), fail_commit_at={2})
    with pytest.raises(ImportStageError) as info:
        layout._locate_mineru(db, attempt, b"pdf")

    assert info.value.code == "REGION_LABEL_DIAGNOSTIC_FAILED"
    assert "标签结果无法用于切题" in info.value.safe_message
    assert "定位诊断未能保存" in info.value.safe_message
    assert info.value.retryable is False
    assert len(calls) == 1
    assert attempt["external_calls"] == 1
    assert db.rollback_calls >= 1


def test_successful_labels_with_diagnostic_write_failure_fail_closed_without_publish(monkeypatch):
    calls = []

    async def request(model, sent, pages, *, max_chars, label_schema_version, label_contract_version=None, feedback=None):
        calls.append(feedback)
        return good_payload()

    install_harness(monkeypatch, request, patch_record=False)
    attempt = attempt_with_token()
    attempt["stage_inputs"]["pipeline_version"] = "mineru-region-v1"
    # commit #1 预占、#2 请求后围栏提交、#3 成功诊断写入。
    db = DiagnosticDb(diagnostic_job(attempt), fail_commit_at={3})
    published, failed = [], []
    monkeypatch.setattr(layout, "_claim", lambda db, job_id: attempt)
    monkeypatch.setattr(layout, "_read_standard_pdf", lambda db, attempt: (b"%PDF", "sha"))
    monkeypatch.setattr(layout, "_page_count", lambda pdf_bytes: 1)
    monkeypatch.setattr(layout, "_publish", lambda db, attempt, pdf, sha, manifest: published.append(manifest))
    monkeypatch.setattr(layout, "_fail", lambda db, attempt, exc: failed.append(exc))

    layout.run_locating_questions(db, "job")

    assert published == []
    assert len(failed) == 1
    assert isinstance(failed[0], ImportStageError) and failed[0].retryable is False
    assert not isinstance(failed[0], OperationalError)
    assert "SELECT" not in failed[0].safe_message
    assert len(calls) == 1
    # 成功结果遇诊断写失败：不写半份成功状态，也不在同一失败 Session 上二次记录。
    assert db.commit_calls == 3
    assert db.rollback_calls >= 1
    assert "raw_labels" not in attempt


def test_superseded_fence_still_propagates_from_the_diagnostic_boundary(monkeypatch):
    async def request(model, sent, pages, *, max_chars, label_schema_version, label_contract_version=None, feedback=None):
        return good_payload()

    install_harness(monkeypatch, request, patch_record=False)

    def superseded(db, attempt):
        raise ImportStageSuperseded("REGION_STAGE_SUPERSEDED", "题目定位已不再适用", retryable=False)

    monkeypatch.setattr(layout, "_current_label_attempt", superseded)
    attempt = attempt_with_token()
    db = DiagnosticDb(diagnostic_job(attempt))
    with pytest.raises(ImportStageSuperseded) as info:
        layout._locate_mineru(db, attempt, b"pdf")
    assert info.value.code == "REGION_STAGE_SUPERSEDED"
    assert db.commit_calls == 0


def test_rollback_failure_still_fails_closed_without_leaking_db_details(monkeypatch):
    calls = []

    async def request(model, sent, pages, *, max_chars, label_schema_version, label_contract_version=None, feedback=None):
        calls.append(feedback)
        raise ImportStageError("REGION_LABELS_INVALID", "标签结果无法用于切题")

    install_harness(monkeypatch, request, patch_record=False)
    attempt = attempt_with_token()
    db = DiagnosticDb(diagnostic_job(attempt), fail_commit_at={2}, fail_rollback=_db_error)
    with pytest.raises(ImportStageError) as info:
        layout._locate_mineru(db, attempt, b"pdf")

    assert info.value.code == "REGION_LABEL_DIAGNOSTIC_FAILED"
    assert "标签结果无法用于切题" in info.value.safe_message
    assert "定位诊断未能保存" in info.value.safe_message
    assert info.value.retryable is False
    assert not isinstance(info.value, OperationalError)
    for leak in ("SELECT", "api_key", "sk-live-secret", "driver exploded", START_TEXT):
        assert leak not in info.value.safe_message
    assert len(calls) == 1
    assert db.commit_calls == 2
    assert db.rollback_calls == 1


def test_superseded_from_rollback_still_propagates_unchanged(monkeypatch):
    async def request(model, sent, pages, *, max_chars, label_schema_version, label_contract_version=None, feedback=None):
        raise ImportStageError("REGION_LABELS_INVALID", "标签结果无法用于切题")

    install_harness(monkeypatch, request, patch_record=False)
    attempt = attempt_with_token()
    db = DiagnosticDb(
        diagnostic_job(attempt), fail_commit_at={2},
        fail_rollback=lambda: ImportStageSuperseded("REGION_STAGE_SUPERSEDED", "题目定位已不再适用", retryable=False),
    )
    with pytest.raises(ImportStageSuperseded) as info:
        layout._locate_mineru(db, attempt, b"pdf")

    assert info.value.code == "REGION_STAGE_SUPERSEDED"
    assert db.commit_calls == 2
    assert db.rollback_calls == 1
