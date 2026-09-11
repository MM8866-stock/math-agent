"""仅供 Playwright 联合测试使用的回环 OpenAI-compatible 假服务。

该进程不读取环境凭据、不访问网络，也不代理任何请求。它必须由 E2E
global setup 显式以子进程启动，且只接受 ``127.0.0.1`` 监听地址。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import signal
import sys
import threading
import re
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


DEFAULT_MODEL = "e2e-embedding-1024"
EMBEDDING_DIMENSION = 1024
FAILURE_HEADER = "X-E2E-Fake-Provider-Fail"
COMPATIBILITY_FAILURE_HEADER = "X-Math-Agent-E2E-Fail"


def _source_document(units):
    """Deterministic fixture classifier, not a model or an external proxy."""
    result = {
        "schema_version": "production-split-v1",
        "questions": [],
        "shared_contexts": [],
        "excluded_ranges": [],
        "unmatched_answer_ranges": [],
    }
    previous = None
    section = None
    for unit in units:
        text = unit["raw_text"]
        if not text.strip():
            continue
        source_range = {
            "start_unit_id": unit["unit_id"],
            "start_offset": 0,
            "end_unit_id": unit["unit_id"],
            "end_offset": len(text),
        }
        number = re.match(r"\s*(\d+)[.、]", text)
        answer = re.match(r"\s*Ans(\d+):", text)
        if number:
            previous = {
                "id": f"q{len(result['questions']) + 1}",
                "question_no": number.group(1),
                "stem_range": source_range,
                "answer_range": None,
                "solution_range": None,
                "shared_context_ids": [],
                "complete": True,
            }
            result["questions"].append(previous)
            section = "stem"
        elif answer:
            result["unmatched_answer_ranges"].append(
                {"range": source_range, "question_no": answer.group(1)}
            )
            section = "answer"
        elif previous and section == "stem":
            previous["stem_range"].update(
                end_unit_id=unit["unit_id"], end_offset=len(text)
            )
        else:
            result["excluded_ranges"].append(
                {"range": source_range, "reason": "unclassified"}
            )
    if units and not result["questions"] and not result["unmatched_answer_ranges"]:
        result["questions"] = [
            {
                "id": "q1",
                "question_no": None,
                "stem_range": {
                    "start_unit_id": units[0]["unit_id"],
                    "start_offset": 0,
                    "end_unit_id": units[-1]["unit_id"],
                    "end_offset": len(units[-1]["raw_text"]),
                },
                "answer_range": None,
                "solution_range": None,
                "shared_context_ids": [],
                "complete": True,
            }
        ]
        result["excluded_ranges"] = []
    return result


def _embedding_for(text: str) -> list[float]:
    """Derive a stable, non-zero 1024-dimensional vector without external state."""

    seed = text.encode("utf-8") or b"<empty>"
    values: list[float] = []
    counter = 0
    while len(values) < EMBEDDING_DIMENSION:
        digest = hashlib.sha256(seed + counter.to_bytes(4, "big")).digest()
        for byte in digest:
            # Keep every component strictly positive so tests can assert the
            # response is useful without depending on a particular model.
            values.append((byte + 1) / 256.0)
            if len(values) == EMBEDDING_DIMENSION:
                return values
        counter += 1
    return values


class FakeProviderServer(ThreadingHTTPServer):
    """Server state deliberately limited to failure controls for E2E coverage."""

    allow_reuse_address = True

    def __init__(
        self,
        address: tuple[str, int],
        *,
        fail_requests: bool,
        fail_embeddings: bool,
        fail_model: str | None,
        fail_after: int | None,
    ):
        super().__init__(address, FakeProviderHandler)
        self.fail_requests = fail_requests
        self.fail_embeddings = fail_embeddings
        self.fail_model = fail_model
        self.fail_after = fail_after
        self._model_request_count = 0
        self._model_request_lock = threading.Lock()

    def fail_after_request_limit(self) -> bool:
        """Count only upstream model operations; health probes never consume this budget."""

        with self._model_request_lock:
            self._model_request_count += 1
            return (
                self.fail_after is not None
                and self._model_request_count > self.fail_after
            )


class FakeProviderHandler(BaseHTTPRequestHandler):
    server: FakeProviderServer
    protocol_version = "HTTP/1.1"

    def log_message(self, _format: str, *_args: object) -> None:
        """Never write request URLs, headers, or bodies to E2E logs."""

    def _write_json(self, status: HTTPStatus, payload: dict[str, Any]) -> None:
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode(
            "utf-8"
        )
        self.send_response(status.value)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(encoded)

    def _failure_requested(
        self, model: str | None = None, *, embedding: bool = False
    ) -> bool:
        return (
            self.server.fail_requests
            or (embedding and self.server.fail_embeddings)
            or self.headers.get(FAILURE_HEADER, "").strip() == "1"
            or self.headers.get(COMPATIBILITY_FAILURE_HEADER, "").strip() == "1"
            or (self.server.fail_model is not None and model == self.server.fail_model)
        )

    def _upstream_failure(self) -> None:
        self._write_json(
            HTTPStatus.BAD_GATEWAY, {"error": {"message": "E2E fake upstream failure"}}
        )

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
        if self._failure_requested():
            self._upstream_failure()
            return
        if self.path == "/health":
            self._write_json(HTTPStatus.OK, {"status": "ok"})
            return
        if self.path == "/v1/models":
            if self.server.fail_after_request_limit():
                self._upstream_failure()
                return
            self._write_json(
                HTTPStatus.OK,
                {
                    "object": "list",
                    "data": [
                        {"id": DEFAULT_MODEL, "object": "model", "owned_by": "e2e"}
                    ],
                },
            )
            return
        self._write_json(HTTPStatus.NOT_FOUND, {"error": {"message": "not found"}})

    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
        if self.path == "/v1/chat/completions":
            self._chat()
            return
        if self.path != "/v1/embeddings":
            self._write_json(HTTPStatus.NOT_FOUND, {"error": {"message": "not found"}})
            return
        try:
            content_length = int(self.headers.get("Content-Length", "0"))
            if content_length < 1 or content_length > 1_048_576:
                raise ValueError
            payload = json.loads(self.rfile.read(content_length))
            model = payload["model"]
            inputs = payload["input"]
            if not isinstance(model, str) or not isinstance(inputs, (str, list)):
                raise ValueError
            texts = [inputs] if isinstance(inputs, str) else inputs
            if not texts or not all(isinstance(item, str) for item in texts):
                raise ValueError
        except (
            KeyError,
            TypeError,
            UnicodeDecodeError,
            ValueError,
            json.JSONDecodeError,
        ):
            self._write_json(
                HTTPStatus.BAD_REQUEST,
                {"error": {"message": "invalid embedding request"}},
            )
            return

        failure_after_limit = self.server.fail_after_request_limit()
        if self._failure_requested(model, embedding=True) or failure_after_limit:
            self._upstream_failure()
            return
        self._write_json(
            HTTPStatus.OK,
            {
                "object": "list",
                "data": [
                    {
                        "object": "embedding",
                        "embedding": _embedding_for(text),
                        "index": index,
                    }
                    for index, text in enumerate(texts)
                ],
                "model": model,
                "usage": {
                    "prompt_tokens": sum(len(text) for text in texts),
                    "total_tokens": sum(len(text) for text in texts),
                },
            },
        )

    def _chat(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 1_048_576:
                raise ValueError
            payload = json.loads(self.rfile.read(length))
            model, messages = payload["model"], payload["messages"]
            if not isinstance(model, str) or not isinstance(messages, list):
                raise ValueError
            user_text = next(
                message["content"]
                for message in reversed(messages)
                if message.get("role") == "user"
            )
            try:
                data = json.loads(user_text)
            except ValueError:
                data = {}
            units = data.get("units") if isinstance(data, dict) else None
            if units is not None and (
                not isinstance(units, list)
                or not all(
                    isinstance(unit, dict)
                    and isinstance(unit.get("unit_id"), str)
                    and isinstance(unit.get("raw_text"), str)
                    for unit in units
                )
            ):
                raise ValueError
        except (ValueError, TypeError, KeyError, StopIteration):
            self._write_json(
                HTTPStatus.BAD_REQUEST, {"error": {"message": "invalid chat request"}}
            )
            return
        has_source = units is not None
        failure = (
            {
                "e2e-split-401": HTTPStatus.UNAUTHORIZED,
                "e2e-split-429": HTTPStatus.TOO_MANY_REQUESTS,
                "e2e-split-fallback-trigger": HTTPStatus.BAD_GATEWAY,
            }.get(model)
            if has_source
            else None
        )
        if failure:
            self._write_json(
                failure, {"error": {"message": "fixture-private-error-canary"}}
            )
            return
        if model == "e2e-split-slow" and has_source:
            time.sleep(2)
        document = _source_document(
            units or [{"unit_id": "u000001", "raw_text": "1. probe"}]
        )
        if model == "e2e-split-invalid" and has_source:
            document["unexpected_body"] = "never trusted"
        content = json.dumps(document, ensure_ascii=False, separators=(",", ":"))
        usage = {"prompt_tokens": 40, "completion_tokens": 60, "total_tokens": 100}
        if model == "e2e-split-budget" and has_source:
            incoming = len(
                json.dumps(messages, ensure_ascii=False, separators=(",", ":")).encode()
            )
            outgoing = max(0, int(payload.get("max_tokens", 4096)) - 1)
            usage = {
                "prompt_tokens": incoming,
                "completion_tokens": outgoing,
                "total_tokens": incoming + outgoing,
            }
        self._write_json(
            HTTPStatus.OK,
            {
                "model": model,
                "choices": [
                    {
                        "message": {"role": "assistant", "content": content},
                        "finish_reason": "length"
                        if model == "e2e-split-truncated" and has_source
                        else "stop",
                    }
                ],
                "usage": usage,
            },
        )

    def do_PUT(self) -> None:  # noqa: N802
        self._method_not_allowed()

    def do_DELETE(self) -> None:  # noqa: N802
        self._method_not_allowed()

    def do_PATCH(self) -> None:  # noqa: N802
        self._method_not_allowed()

    def _method_not_allowed(self) -> None:
        self.send_response(HTTPStatus.METHOD_NOT_ALLOWED.value)
        self.send_header("Allow", "GET, POST")
        self.send_header("Content-Length", "0")
        self.end_headers()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Loopback-only fake provider for model hub E2E tests"
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument(
        "--port",
        type=int,
        required=True,
        help="0 asks the OS for an unused loopback port",
    )
    parser.add_argument(
        "--fail-requests", action="store_true", help="respond 502 to every request"
    )
    parser.add_argument(
        "--fail-embeddings",
        action="store_true",
        help="respond 502 to embedding requests",
    )
    parser.add_argument(
        "--fail-model", help="respond 502 only for this embedding model"
    )
    parser.add_argument(
        "--fail-after",
        type=int,
        help="allow this many /v1/models and /v1/embeddings requests, then respond 502",
    )
    args = parser.parse_args(argv)
    if args.host != "127.0.0.1":
        parser.error("fake provider may only listen on 127.0.0.1")
    if not 0 <= args.port <= 65535:
        parser.error("--port must be between 0 and 65535")
    if args.fail_after is not None and args.fail_after < 0:
        parser.error("--fail-after must be nonnegative")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    server = FakeProviderServer(
        (args.host, args.port),
        fail_requests=args.fail_requests,
        fail_embeddings=args.fail_embeddings,
        fail_model=args.fail_model,
        fail_after=args.fail_after,
    )

    def _shutdown(_signum: int, _frame: object) -> None:
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)
    print(f"FAKE_PROVIDER_READY port={server.server_port}", flush=True)
    try:
        server.serve_forever(poll_interval=0.1)
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
