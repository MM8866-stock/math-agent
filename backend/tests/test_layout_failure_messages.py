"""定位失败保留真实分类：安全中文错误文本、最后真实原因与不泄上游敏感信息。

本轮目标是「失败显示真实分类而非预算耗尽」：
- `_safe_error` 只按 HTTP 状态码 / 已知异常类型分类，原始 URL、凭证与响应正文不得进入状态；
- `_locate_mineru` 用尽调用次数后抛出最后一次真实失败（typed code + 安全文本），而不是统一改写为
  `REGION_LAYOUT_BUDGET`；
- 完全没有任何可保留的失败时，只给中性停止说明，不编造原因。
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest

from app.models import ImportJobStage, ImportJobStatus
from app.services.imports import crop_recovery
from app.services.imports.limits import MAX_LAYOUT_INPUT_CHARS
from app.services.imports.stages import layout as layout_stage
from app.services.imports.stages.layout import _fail, _safe_error
from app.services.imports.stages.prepare_pdf import ImportStageError
from tests.test_region_layout_labels import _label_gateway, _locate_env, v4_sample

_SECRET = "sk-secret-should-not-leak"


class _SyntheticProviderStatusError(httpx.HTTPStatusError):
    """网关合成 HTTP 状态异常的本地替身，保留与真实异常一致的状态码与脱敏字段。"""

    def __init__(
        self,
        status_code: int,
        *,
        method: str,
        retry_after_seconds: float | None,
    ) -> None:
        safe_request = httpx.Request(method, "https://model-provider.invalid/")
        safe_response = httpx.Response(status_code, request=safe_request)
        super().__init__(
            f"Model provider HTTP {status_code}",
            request=safe_request,
            response=safe_response,
        )
        self.retry_after_seconds = retry_after_seconds


def _raw_status_error(status: int) -> httpx.HTTPStatusError:
    """真实 httpx 错误会携带请求 URL、响应正文；安全分类只能读状态码。"""

    request = httpx.Request("POST", f"https://user:{_SECRET}@models.example.invalid/v1/chat?token={_SECRET}")
    response = httpx.Response(status, request=request, text=f"upstream body {_SECRET}")
    return httpx.HTTPStatusError(f"HTTP {status} for {request.url}", request=request, response=response)


class _FailingGateway:
    """按调用顺序抛出异常的标签网关替身，记录真实调用次数。"""

    def __init__(self, *errors: Exception | dict):
        self.calls = 0
        self.errors = list(errors)

    async def chat(self, **kwargs):
        item = self.errors[min(self.calls, len(self.errors) - 1)]
        self.calls += 1
        if isinstance(item, Exception):
            raise item
        return item


def _response(content: str) -> dict:
    return {"choices": [{"finish_reason": "stop", "message": {"content": content}}]}


@pytest.mark.parametrize(
    ("status", "expected"),
    [(503, "HTTP 503"), (429, "HTTP 429"), (401, "HTTP 401"), (403, "HTTP 403"), (408, "HTTP 408"), (418, "HTTP 418")],
)
def test_http_status_is_classified_without_leaking_request_details(status, expected):
    """HTTP 状态失败按状态码给出中文分类，不带 URL、令牌或响应正文。"""

    text = _safe_error(_raw_status_error(status))

    assert expected in text
    for leaked in (_SECRET, "https://", "upstream body"):
        assert leaked not in text
    assert "定位请求未完成" not in text


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (TimeoutError(f"upstream timeout {_SECRET}"), "定位请求超时"),
        (httpx.ReadTimeout(f"read timeout {_SECRET}"), "定位请求超时"),
        (httpx.ConnectError(f"connect failed {_SECRET}"), "连接或网络异常"),
        (ConnectionError(f"network down {_SECRET}"), "连接或网络异常"),
    ],
    ids=["builtin-timeout", "httpx-timeout", "httpx-connect", "builtin-network"],
)
def test_timeout_and_network_failures_are_translated_without_raw_text(error, expected):
    """超时与网络失败给出可操作中文说明，不回显异常原文。"""

    text = _safe_error(error)

    assert expected in text
    assert _SECRET not in text
    assert "https://" not in text


def test_unknown_exception_keeps_only_its_type_and_does_not_invent_a_cause():
    """未知异常只保留类型名，不把原文或 URL 拼进状态，也不编造具体故障。"""

    text = _safe_error(RuntimeError(f"boom https://upstream.invalid?token={_SECRET}"))

    assert text == "RuntimeError: 定位请求未完成"
    assert _SECRET not in text and "https://" not in text


def test_three_503_calls_end_with_the_real_status_not_a_budget(monkeypatch):
    """3 次调用均 503：保持 3 次真实调用，最终报 REGION_LAYOUT_FAILED + 中文 HTTP 503，不是预算。"""

    blocks, _payload = v4_sample()
    gateway = _FailingGateway(_raw_status_error(503))
    layout, attempt = _locate_env(monkeypatch, blocks, gateway, label_attempts=3)
    sleeps: list[float] = []
    monkeypatch.setattr(layout, "_sleep", sleeps.append)

    with pytest.raises(ImportStageError) as caught:
        layout._locate_mineru(None, attempt, b"pdf")

    assert gateway.calls == 3
    assert attempt["external_calls"] == 3
    assert len(sleeps) == 2
    assert 3.0 <= sleeps[0] <= 3.75
    assert 6.0 <= sleeps[1] <= 7.5
    assert sleeps[1] > sleeps[0]
    assert caught.value.code == "REGION_LAYOUT_FAILED"
    assert "HTTP 503" in caught.value.safe_message
    assert "预算" not in caught.value.safe_message
    assert caught.value.retryable is False
    failed = [item["reason"] for item in attempt["route_history"] if item["status"] == "failed"]
    assert len(failed) == 3
    assert all("HTTP 503" in reason for reason in failed)
    assert all(_SECRET not in reason for reason in failed)


@pytest.mark.parametrize(
    ("content", "expected_code", "expected_text"),
    [
        ("not-json " + _SECRET, "REGION_LAYOUT_INVALID", "无法解析"),
        (
            json.dumps(
                {"schema_version": "question-block-labels-v3", "questions": [], "shared_materials": [],
                 "excluded": [], "unresolved": []},
                ensure_ascii=False,
            ),
            "REGION_LABELS_INVALID",
            "标签协议版本不受支持",
        ),
    ],
    ids=["invalid-json", "invalid-labels"],
)
def test_parse_and_label_failures_keep_their_typed_code(monkeypatch, content, expected_code, expected_text):
    """JSON 解析失败与标签无效保留各自 typed code，不改成预算耗尽。"""

    blocks, _payload = v4_sample()
    gateway = _label_gateway(content)
    layout, attempt = _locate_env(monkeypatch, blocks, gateway)

    with pytest.raises(ImportStageError) as caught:
        layout._locate_mineru(None, attempt, b"pdf")

    assert caught.value.code == expected_code
    assert expected_text in caught.value.safe_message
    assert "预算" not in caught.value.safe_message
    assert _SECRET not in caught.value.safe_message
    assert caught.value.retryable is False


def test_last_real_failure_wins_over_an_earlier_transport_error(monkeypatch):
    """先 503 后解析失败：最终分类以最后一次真实原因为准，不混入前面的状态码。"""

    blocks, _payload = v4_sample()
    gateway = _FailingGateway(_raw_status_error(503), _response("not-json " + _SECRET))
    layout, attempt = _locate_env(monkeypatch, blocks, gateway, label_attempts=2)
    sleeps: list[float] = []
    monkeypatch.setattr(layout, "_sleep", sleeps.append)

    with pytest.raises(ImportStageError) as caught:
        layout._locate_mineru(None, attempt, b"pdf")

    assert gateway.calls == 2
    assert len(sleeps) == 1
    assert 3.0 <= sleeps[0] <= 3.75
    assert caught.value.code == "REGION_LAYOUT_INVALID"
    assert "无法解析" in caught.value.safe_message
    assert "HTTP 503" not in caught.value.safe_message
    assert "预算" not in caught.value.safe_message
    assert _SECRET not in caught.value.safe_message


def test_no_call_and_no_saved_error_reports_a_neutral_stop_without_inventing_a_cause(monkeypatch):
    """预算已用尽且没有任何可保留的失败时，只说明自动调用已停止，不编造具体原因。"""

    blocks, _payload = v4_sample()
    gateway = _label_gateway("{}")
    layout, attempt = _locate_env(monkeypatch, blocks, gateway)
    attempt["external_calls"] = 1

    with pytest.raises(ImportStageError) as caught:
        layout._locate_mineru(None, attempt, b"pdf")

    assert gateway.instructions == []
    assert caught.value.code == "REGION_LAYOUT_BUDGET"
    assert caught.value.safe_message == "定位未完成，已停止自动调用；请人工核查后显式重新处理"
    assert "HTTP" not in caught.value.safe_message
    assert caught.value.retryable is False


def test_provider_status_error_keeps_status_and_hides_endpoint():
    """网关合成异常只保留状态码；即便异常文本含端点，也不会进入状态。"""

    error = _SyntheticProviderStatusError(503, method="POST", retry_after_seconds=None)

    text = _safe_error(error)

    assert "HTTP 503" in text
    assert "model-provider.invalid" not in text
    assert "https://" not in text


def test_complete_payload_preserves_every_id_and_text_and_enforces_200000():
    """定位输入保留所有块编号与正文，并强制 200000 字符固定上限。"""
    blocks = [
        {"id": f"page-{i}", "page_no": 1, "rect": [1, 2, 3, 4], "text": "完整公式 x²≤1" * 1000}
        for i in range(10)
    ]
    with pytest.raises(ImportStageError, match="24000"):
        layout_stage._label_blocks_payload(blocks, max_chars=24000)
    payload = json.loads(layout_stage._label_blocks_payload(blocks, max_chars=MAX_LAYOUT_INPUT_CHARS))
    rows = (
        payload["blocks"]
        if "columns" not in payload
        else [dict(zip(payload["columns"], row)) for row in payload["blocks"]]
    )
    assert [(row["id"], row["text"]) for row in rows] == [(b["id"], b["text"]) for b in blocks]
    blocks[0]["text"] = "数学全文" * MAX_LAYOUT_INPUT_CHARS
    with pytest.raises(ImportStageError, match="200000"):
        layout_stage._label_blocks_payload(blocks, max_chars=MAX_LAYOUT_INPUT_CHARS)


def test_retired_capacity_routes_are_absent():
    """已退出的容量克隆路由不得出现在 OpenAPI 路径表中。"""
    from app.main import app

    assert all("layout-capacity" not in path for path in app.openapi()["paths"])


@pytest.mark.parametrize(
    ("exc", "code"),
    [
        (
            httpx.HTTPStatusError("upstream 503", request=Mock(), response=Mock()),
            "REGION_LAYOUT_TRANSPORT_FAILED",
        ),
        (
            ImportStageError("REGION_LABELS_INVALID", "invalid label response"),
            "REGION_LABELS_INVALID",
        ),
    ],
)
def test_locator_failure_remains_failed_without_crop_draft(monkeypatch, exc, code):
    """定位失败保持失败状态且不自动回退到人工框选草稿。"""
    job = SimpleNamespace(
        status=ImportJobStatus.running,
        current_stage=ImportJobStage.locating_questions,
        cancel_requested=False,
        stage_inputs={"crop_recovery_policy": crop_recovery.POLICY},
        stage_outputs={"mineru": {"artifact_id": "existing-artifact"}},
        stage_states={
            "locating_questions": {"attempt_token": "token"},
            "mineru": {"status": "succeeded"},
        },
    )
    db = Mock()
    db.get.return_value = job
    publish = Mock(side_effect=AssertionError("must not publish a manual draft"))
    monkeypatch.setattr(crop_recovery, "publish", publish)

    _fail(db, {"job_id": "job", "token": "token"}, exc)
    # The dispatcher also calls the recovery helper after stage failures.
    assert not crop_recovery.try_automatic(db, job, "locating_questions")
    assert job.status is ImportJobStatus.failed
    assert job.current_stage is ImportJobStage.locating_questions
    assert job.error_code == code
    assert job.stage_states["locating_questions"]["status"] == "failed"
    assert job.stage_states["mineru"]["status"] == "succeeded"
    assert job.stage_outputs == {"mineru": {"artifact_id": "existing-artifact"}}
    publish.assert_not_called()
    db.commit.assert_called_once()
