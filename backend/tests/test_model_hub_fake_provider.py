"""The E2E upstream speaks real bounded HTTP and never proxies external data."""

import json
import threading

import httpx
import pytest

from tests.model_hub_fake_provider import FakeProviderServer


@pytest.fixture
def upstream():
    server = FakeProviderServer(
        ("127.0.0.1", 0),
        fail_requests=False,
        fail_embeddings=False,
        fail_model=None,
        fail_after=None,
    )
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v1"
    finally:
        server.shutdown()
        worker.join(timeout=2)
        server.server_close()


def messages(*, production=True):
    user = {
        "units": [
            {
                "unit_id": "u000001",
                "absolute_start": 0,
                "raw_text": "1. Calculate $x^2$.\n",
            }
        ]
    }
    if production:
        user["core_range"] = [0, 20]
    return [
        {"role": "system", "content": "source boundaries"},
        {"role": "user", "content": json.dumps(user)},
    ]


def test_chat_fake_returns_only_verifiable_source_boundaries(upstream):
    response = httpx.post(
        f"{upstream}/chat/completions",
        json={"model": "e2e-split-ok", "messages": messages()},
        trust_env=False,
    )
    assert response.status_code == 200
    payload = response.json()
    content = json.loads(payload["choices"][0]["message"]["content"])
    assert content["questions"][0]["stem_range"] == {
        "start_unit_id": "u000001",
        "start_offset": 0,
        "end_unit_id": "u000001",
        "end_offset": 20,
    }
    assert payload["usage"]["total_tokens"] > 0
    assert "stem_text" not in str(content)


@pytest.mark.parametrize(
    "model,status",
    [
        ("e2e-split-401", 401),
        ("e2e-split-429", 429),
        ("e2e-split-fallback-trigger", 502),
    ],
)
def test_chat_failure_modes_do_not_require_mutating_a_production_api(
    upstream, model, status
):
    response = httpx.post(
        f"{upstream}/chat/completions",
        json={"model": model, "messages": messages()},
        trust_env=False,
    )
    assert response.status_code == status
    # Capability probes are accepted; the deterministic failure is in business
    # execution, so a ready binding can exercise revocation/fallback behavior.
    probe = httpx.post(
        f"{upstream}/chat/completions",
        json={"model": model, "messages": [{"role": "user", "content": "probe"}]},
        trust_env=False,
    )
    assert probe.status_code == 200


def test_chat_truncation_is_a_distinct_completion_outcome(upstream):
    response = httpx.post(
        f"{upstream}/chat/completions",
        json={"model": "e2e-split-truncated", "messages": messages()},
        trust_env=False,
    )
    assert response.status_code == 200
    assert response.json()["choices"][0]["finish_reason"] == "length"


def test_budget_fixture_consumes_its_bounded_input_and_output_allocation(upstream):
    body = messages()
    response = httpx.post(
        f"{upstream}/chat/completions",
        json={"model": "e2e-split-budget", "messages": body, "max_tokens": 4096},
        trust_env=False,
    )
    usage = response.json()["usage"]
    assert usage["prompt_tokens"] == len(
        json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()
    )
    assert usage["completion_tokens"] == 4095
    assert usage["total_tokens"] == usage["prompt_tokens"] + 4095
