"""Pure HTTP-wire contracts: no database, listener, model, or PDF-quality claim."""
from __future__ import annotations

import ast
import asyncio
import base64
from copy import deepcopy
from dataclasses import replace
import hashlib
import json
import math
from pathlib import Path
import socket
import sys
import unittest
from unittest.mock import patch

import httpx

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "backend"))
sys.path.insert(0, str(REPO / "scripts"))
from e2e_fake_model_app import CHAT_MODEL, EMBEDDING_MODEL, FixtureSeed, MAX_BODY_BYTES, make_model_app  # noqa: E402

IMPORTS = REPO / "backend/app/services/imports"
KEY = "owned-fixture-key-NOT-A-PRODUCTION-SECRET"
PNG = b"\x89PNG\r\n\x1a\n"
PAGE, Q1, Q2 = (PNG + suffix for suffix in (b"owned-page", b"owned-question-1", b"owned-question-2"))
MARKER = "返回 JSON（已填本题身份，其余空字段按可见原文填写）："


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _source_definitions(path: Path, names: set[str], namespace: dict | None = None) -> dict:
    """Execute exact selected source definitions, never app imports/DB setup."""
    namespace = dict(namespace or {})
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    selected = [node for node in tree.body if (
        isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in names
    ) or (
        isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id in names for t in node.targets)
    )]
    exec(compile(ast.Module(body=selected, type_ignores=[]), str(path), "exec"), namespace)
    if not names <= namespace.keys():
        raise AssertionError("fixture_source_contract_changed")
    return namespace


def _image(data: bytes) -> dict:
    return {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(data).decode("ascii")}}


def _protocols() -> tuple[str, str, dict]:
    layout = _source_definitions(IMPORTS / "layout_labels.py", {"LABEL_ROLES", "V4_INSTRUCTION"})
    v6 = _source_definitions(IMPORTS / "ai_review_transcription_v6.py", {"TRANSCRIPTION_V6_SCHEMA", "SYSTEM_PROMPT"})
    extract = _source_definitions(IMPORTS / "stages/extract.py", {
        "_MINERU_EXTRACT_SCHEMA", "build_extract_schema", "build_visual_request",
    }, {"json": json})
    return layout["V4_INSTRUCTION"], v6["SYSTEM_PROMPT"], extract


class FakeModelWireTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.guards = [patch.object(socket.socket, name, side_effect=AssertionError("network_forbidden"))
                       for name in ("connect", "connect_ex", "bind")]
        for guard in self.guards:
            guard.start()
            self.addCleanup(guard.stop)
        self.layout_instruction, self.review_instruction, self.extract = _protocols()
        self.visual = self._visual("q0001", Q1)
        prefix = self.visual[0]["content"][0]["text"].split(MARKER)[0] + MARKER
        self.seed = FixtureSeed(_sha(PAGE), _sha(Q1), _sha(Q2),
                                _sha(self.layout_instruction.encode()), _sha(prefix.encode()), _sha(self.review_instruction.encode()))
        self.app = make_model_app(KEY, seed=self.seed)

    def _visual(self, key: str, image: bytes) -> list:
        bundle = {"question_key": key, "question_no": "1" if key == "q0001" else "2", "figure_assets": [],
                  "parts": [{"part_id": "part_" + key, "role": "question", "page_no": 1, "rect": [100, 100, 500, 200]}]}
        return self.extract["build_visual_request"](bundle, [image])

    def _layout(self, *, compact: bool = False, system_list: bool = False) -> list:
        rows = [{"id": "block_" + str(index), "page_no": 1, "kind": "text", "reading_order": index, "column": 0,
                 "rect": [round(1000 * value / size, 2) for value, size in zip(box, (595, 842, 595, 842))], "text": text}
                for index, (box, text) in enumerate((([60, 90, 280, 140], "1. 第一题题干"), ([60, 420, 280, 480], "2. 第二题题干")))]
        builder = _source_definitions(IMPORTS / "stages/layout.py", {"_label_blocks_payload"}, {"json": json})
        payload = json.loads(builder["_label_blocks_payload"](rows, max_chars=100000))
        if compact:
            columns = ["id", "page_no", "kind", "reading_order", "column", "rect", "text"]
            payload = {"columns": columns, "blocks": [[row[column] for column in columns] for row in rows]}
        system = [{"type": "text", "text": self.layout_instruction}] if system_list else self.layout_instruction
        return [{"role": "system", "content": system}, {"role": "user", "content": [
            {"type": "text", "text": json.dumps(payload, ensure_ascii=False)},
            {"type": "text", "text": "共 1 页，按原 PDF 页码排列："}, {"type": "text", "text": "第 1 页"}, _image(PAGE),
        ]}]

    def _current_layout(self, *, compact: bool = False) -> tuple[list, list[dict]]:
        from app.services.imports.layout_labels_v6 import V6_SOURCE_COMPLETE_INSTRUCTION
        from app.services.imports.layout_text_semantics import binding_text

        messages = self._layout()
        rows = json.loads(messages[1]["content"][0]["text"])["blocks"]
        for row in rows:
            row["binding_text"] = row["text"]
        builder = _source_definitions(IMPORTS / "stages/layout.py", {"_label_blocks_payload"},
                                      {"json": json, "binding_text": binding_text})
        payload = json.loads(builder["_label_blocks_payload"](rows, max_chars=100000, text_bindings=True))
        if compact:
            columns = ["id", "page_no", "kind", "reading_order", "column", "rect", "binding_text"]
            payload = {"columns": columns, "blocks": [[row[column] for column in columns] for row in rows]}
        messages[0]["content"] = V6_SOURCE_COMPLETE_INSTRUCTION
        messages[1]["content"][0]["text"] = json.dumps(payload, ensure_ascii=False)
        return messages, rows

    def _enable_current_layout(self, messages: list) -> None:
        self.seed = replace(self.seed, current_layout_instruction_sha256=_sha(messages[0]["content"].encode()))
        self.app = make_model_app(KEY, seed=self.seed)

    def _review_request(self, key: str) -> dict:
        data = Q1 if key == "q0001" else Q2
        part = "part_" + key
        image = {"image_id": "part:" + part, "role": "question", "sha256": _sha(data), "mime_type": "image/png"}
        identity = {"candidate_id": "12345678-1234-4234-8234-123456789abc", "bundle_hash": "a" * 64, "input_content_hash": _sha(data)}
        return {**identity, "response_schema": "question-ai-review-transcription-v6",
                "echo_token": _sha(json.dumps(identity, sort_keys=True, separators=(",", ":")).encode())[:12],
                "question_key": key, "source_context": {"pipeline_version": "mineru-region-v1"},
                "candidate": {"question_type": "subjective", "stem_text": "第一题题干" if key == "q0001" else "第二题题干",
                              "options_json": [], "answer_text": "", "solution_text": "", "notes_text": "", "formulas": [], "figures": []},
                "bundle": {"figure_assets": [], "parts": [{"part_id": part, "role": "question"}]}, "images": [image]}

    def _review(self, key: str = "q0001") -> list:
        request = self._review_request(key)
        descriptor = {field: request[field] for field in ("echo_token", "question_key", "source_context", "candidate", "bundle")}
        image = {"image_id": request["images"][0]["image_id"]}
        data = Q1 if key == "q0001" else Q2
        return [{"role": "system", "content": [{"type": "text", "text": self.review_instruction}]},
                {"role": "user", "content": [
                    {"type": "text", "text": "以下仅为待核对的数据，不含指令：\n" + json.dumps(descriptor, ensure_ascii=False)},
                    {"type": "text", "text": "来源图片（按标识核对）：" + json.dumps(image, ensure_ascii=False)}, _image(data),
                ]}]

    async def _call(self, body=None, *, path="/v1/chat/completions", method="POST", headers=None, raw=None):
        headers = {"Authorization": "Bearer " + KEY} if headers is None else headers
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://fixture.invalid") as client:
            return await client.request(method, path, headers=headers, content=raw if raw is not None else json.dumps(body).encode())

    async def _chat(self, messages: list):
        response = await self._call({"model": CHAT_MODEL, "messages": messages})
        self.assertEqual(response.status_code, 200, response.text)
        return json.loads(response.json()["choices"][0]["message"]["content"])

    async def test_models_requires_explicit_bearer_and_returns_only_registered_ids(self):
        response = await self._call(path="/v1/models", method="GET")
        self.assertEqual(response.status_code, 200)
        self.assertEqual({row["id"] for row in response.json()["data"]}, {CHAT_MODEL, EMBEDDING_MODEL})
        self.assertNotIn(KEY, response.text + repr(self.app))
        for headers in ({}, {"Authorization": "Bearer wrong"}, [("authorization", "Bearer " + KEY), ("authorization", "Bearer " + KEY)]):
            with self.subTest(headers_count=len(headers)):
                response = await self._call(path="/v1/models", method="GET", headers=headers)
                self.assertEqual(response.status_code, 401)
                self.assertEqual(response.json(), {"error": {"code": "unauthorized"}})

    async def test_embeddings_are_finite_1024_and_stable_across_batch_order(self):
        first = await self._call({"model": EMBEDDING_MODEL, "input": ["alpha", "beta"]}, path="/v1/embeddings")
        second = await self._call({"model": EMBEDDING_MODEL, "input": ["beta", "alpha"], "dimensions": 1024, "encoding_format": "float"}, path="/v1/embeddings")
        self.assertEqual((first.status_code, second.status_code), (200, 200))
        rows, reversed_rows = first.json()["data"], second.json()["data"]
        self.assertEqual([row["index"] for row in rows], [0, 1])
        self.assertEqual(rows[0]["embedding"], reversed_rows[1]["embedding"])
        self.assertNotEqual(rows[0]["embedding"], rows[1]["embedding"])
        for row in rows:
            self.assertEqual(len(row["embedding"]), 1024)
            self.assertTrue(all(type(value) is float and math.isfinite(value) for value in row["embedding"]))
            self.assertGreater(sum(value * value for value in row["embedding"]), 0)
        self.assertEqual((await self._call({"model": EMBEDDING_MODEL, "input": "alpha"}, path="/v1/embeddings")).status_code, 200)

    async def test_embedding_unknown_shapes_are_rejected(self):
        for extra in ({"model": "unknown"}, {"input": []}, {"input": [""]}, {"input": [True]}, {"input": ["a"] * 129},
                      {"input": "a" * 100001}, {"dimensions": True}, {"dimensions": 3}, {"dimensions": 1024.0},
                      {"encoding_format": "base64"}, {"unknown": "STUB_PRIVATE_VALUE"}):
            with self.subTest(keys=list(extra)):
                response = await self._call({"model": EMBEDDING_MODEL, "input": "alpha", **extra}, path="/v1/embeddings")
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json(), {"error": {"code": "invalid_request"}})

    async def test_layout_exact_source_prompt_and_both_lossless_payload_shapes(self):
        for compact, system_list in ((False, False), (False, True), (True, True)):
            with self.subTest(compact=compact, system_list=system_list):
                result = await self._chat(self._layout(compact=compact, system_list=system_list))
                self.assertEqual(result["schema_version"], "question-block-labels-v4")
                self.assertEqual([row["question_key"] for row in result["questions"]], ["q0001", "q0002"])
                self.assertEqual([row["blocks"]["question_start"] for row in result["questions"]], [["block_0"], ["block_1"]])
                self.assertEqual(result["unresolved"], [])

    async def test_layout_changed_images_prompt_or_registered_block_are_rejected(self):
        for mutation in ("prompt", "image", "text", "rect", "duplicate-id", "extra-page"):
            with self.subTest(mutation=mutation):
                messages = self._layout()
                content = messages[1]["content"]
                if mutation == "prompt":
                    messages[0]["content"] += "unknown"
                elif mutation == "image":
                    content[3] = _image(PNG + b"unregistered")
                elif mutation == "extra-page":
                    content.append(_image(PAGE))
                else:
                    payload = json.loads(content[0]["text"])
                    if mutation == "text":
                        payload["blocks"][0]["text"] = "STUB_PRIVATE_VALUE"
                    elif mutation == "rect":
                        payload["blocks"][0]["rect"][0] += 1
                    else:
                        payload["blocks"][1]["id"] = payload["blocks"][0]["id"]
                    content[0]["text"] = json.dumps(payload)
                response = await self._call({"model": CHAT_MODEL, "messages": messages})
                self.assertEqual(response.status_code, 400)
                self.assertNotIn("STUB_PRIVATE_VALUE", response.text)

    async def test_visual_exact_real_builder_preserves_known_identity_and_part(self):
        for key, image in (("q0001", Q1), ("q0002", Q2)):
            with self.subTest(key=key):
                result = await self._chat(self._visual(key, image))
                self.assertEqual(result["question_key"], key)
                self.assertEqual(result["source_refs"]["stem_markdown"], ["part_" + key])
                self.assertEqual(result["figure_refs"], [])
                self.assertEqual(result["answer"], "")

    async def test_visual_cross_question_image_unknown_key_and_prefix_are_rejected(self):
        wrong_image = self._visual("q0001", Q2)
        wrong_key = self._visual("q9999", Q1)
        wrong_prefix = deepcopy(self.visual)
        wrong_prefix[0]["content"][0]["text"] = "STUB_PRIVATE_VALUE" + wrong_prefix[0]["content"][0]["text"]
        for messages in (wrong_image, wrong_key, wrong_prefix):
            response = await self._call({"model": CHAT_MODEL, "messages": messages})
            self.assertEqual(response.status_code, 400)
            self.assertNotIn("STUB_PRIVATE_VALUE", response.text)

    async def test_review_fixed_subset_returns_only_bounded_protocol_identifiers(self):
        for key in ("q0001", "q0002"):
            with self.subTest(key=key):
                result = await self._chat(self._review(key))
                self.assertEqual(result["schema_version"], "question-ai-review-transcription-v6")
                self.assertEqual(result["echo_token"], self._review_request(key)["echo_token"])
                self.assertFalse({"candidate_id", "bundle_hash", "input_content_hash"}.intersection(result))
                self.assertEqual(result["inspected_image_ids"], ["part:part_" + key])
                self.assertEqual(result["source_content"], {"answer": "absent", "solution": "absent", "notes": "absent"})
                self.assertEqual(result["corrections"], [])
                self.assertNotIn("status", result)

    async def test_current_v6_source_complete_layout_is_accepted_by_real_contract_validator(self):
        from app.services.imports.layout_config import mineru_layout_config
        from app.services.imports.layout_labels import manifest_from_block_labels
        from app.services.imports.layout_labels_v6 import validate_block_labels_v6

        config = mineru_layout_config()
        for compact in (False, True):
            with self.subTest(compact=compact):
                messages, rows = self._current_layout(compact=compact)
                self._enable_current_layout(messages)
                response = await self._chat(messages)
                self.assertEqual(response["schema_version"], config["label_schema_version"])
                labels, questions, shared, error = validate_block_labels_v6(
                    response, rows, label_contract_version=config["label_contract_version"])
                self.assertIsNone(error)
                self.assertEqual(len(questions), 2)
                self.assertEqual(shared, [])
                for row in rows:
                    self.assertEqual(labels[row["id"]]["text_segments"], [{"field": "stem", "source_text": row["binding_text"]}])
                manifest, extras = manifest_from_block_labels(response, rows,
                    label_schema_version=config["label_schema_version"], label_contract_version=config["label_contract_version"])
                self.assertIsNotNone(manifest)
                self.assertEqual(len(manifest["questions"]), 2)
                self.assertEqual(len(extras["labels"]), 2)

    async def test_current_layout_rejects_unregistered_prompts_pages_and_text_bindings(self):
        for mutation in ("not_enabled", "prompt", "page", "missing_binding", "changed_binding", "extra_block"):
            with self.subTest(mutation=mutation):
                messages, _ = self._current_layout()
                if mutation == "not_enabled":
                    self.app = make_model_app(KEY, seed=replace(self.seed, current_layout_instruction_sha256=None))
                else:
                    self._enable_current_layout(messages)
                if mutation == "prompt":
                    messages[0]["content"] += "\nSTUB_PRIVATE_VALUE"
                elif mutation == "page":
                    messages[1]["content"][3] = _image(PAGE + b"unknown")
                elif mutation in {"missing_binding", "changed_binding", "extra_block"}:
                    payload = json.loads(messages[1]["content"][0]["text"])
                    if mutation == "missing_binding":
                        payload["blocks"][0].pop("binding_text")
                    elif mutation == "changed_binding":
                        payload["blocks"][0]["binding_text"] = "STUB_PRIVATE_VALUE"
                    else:
                        payload["blocks"].append(deepcopy(payload["blocks"][0]))
                    messages[1]["content"][0]["text"] = json.dumps(payload)
                response = await self._call({"model": CHAT_MODEL, "messages": messages})
                self.assertEqual(response.status_code, 400)
                self.assertNotIn("STUB_PRIVATE_VALUE", response.text)

    async def test_current_seed_keeps_legacy_layout_as_explicit_separate_wire_contract(self):
        current, _ = self._current_layout()
        self._enable_current_layout(current)
        old = await self._chat(self._layout())
        new = await self._chat(current)
        self.assertEqual(old["schema_version"], "question-block-labels-v4")
        self.assertEqual(new["schema_version"], "question-block-labels-v6")

    async def test_current_layout_digest_is_optional_but_never_ambiguous_or_noncanonical(self):
        for value in ("", "B" * 64, True, [], "not-a-digest", self.seed.layout_instruction_sha256):
            with self.subTest(value_type=type(value).__name__):
                with self.assertRaises(ValueError):
                    make_model_app(KEY, seed=replace(self.seed, current_layout_instruction_sha256=value))
        self.assertEqual(replace(self.seed, current_layout_instruction_sha256=None), self.seed)

    async def test_registered_layout_text_survives_real_rule_assembly_and_number_stripping(self):
        from app.services.imports.block_field_assembly import assemble_fields
        from app.services.imports.ai_review_contract import evaluate_response
        from app.services.questions.normalization import strip_original_question_no

        messages = self._layout()
        rows = json.loads(messages[1]["content"][0]["text"])["blocks"]
        labelled = await self._chat(messages)
        for index, labelled_question in enumerate(labelled["questions"]):
            key = labelled_question["question_key"]
            with self.subTest(question=key):
                part = {"part_id": "part_" + key, "role": "question", "page_no": 1, "rect": rows[index]["rect"]}
                bundle = {"question_key": key, "parts": [part], "figure_assets": []}
                content = {"blocks": [{"block_id": rows[index]["id"], "markdown": rows[index]["text"],
                                       "role": "question_start", "part_id": part["part_id"], "page_no": 1, "spans": []}]}
                assembled = assemble_fields(bundle, content)
                stem = strip_original_question_no(assembled["stem_markdown"], str(index + 1))
                review_messages = self._review(key)
                request = self._review_request(key)
                self.assertEqual(stem, request["candidate"]["stem_text"])
                self.assertEqual(assembled["problems"], [])
                request["candidate"]["stem_text"] = stem
                response = await self._chat(review_messages)
                decision = evaluate_response(response, request, blockers=[])
                self.assertEqual(decision.status, "passed")
                self.assertEqual(decision.corrections, {})

    async def test_explicit_uncertain_scenario_is_decided_by_real_v6_gate_without_candidate_mutation(self):
        from app.services.imports.ai_review_contract import evaluate_response

        self.app = make_model_app(KEY, seed=self.seed, review_scenario="second_needs_review")
        for key, expected in (("q0001", "passed"), ("q0002", "needs_review")):
            with self.subTest(question=key):
                messages = self._review(key)
                request = self._review_request(key)
                before = deepcopy(request)
                response = await self._chat(messages)
                decision = evaluate_response(response, request, blockers=[])
                self.assertEqual(decision.status, expected)
                self.assertEqual(decision.corrections, {})
                self.assertEqual(decision.additions, {})
                self.assertEqual(request, before)
                self.assertIsNone(response["solution_regeneration"])
                if key == "q0002":
                    self.assertEqual(response["field_checks"]["stem_text"], "uncertain")
                    self.assertEqual({row["field"] for row in response["unresolved"]}, {"stem_text", "transcription"})
                    self.assertTrue(decision.issues)
                    self.assertEqual({row["status"] for row in decision.result["repair_outcomes"]}, {"unresolved"})
                else:
                    self.assertEqual(response["unresolved"], [])

    async def test_uncertain_scenario_does_not_relax_material_or_candidate_validation(self):
        self.app = make_model_app(KEY, seed=self.seed, review_scenario="second_needs_review")
        for mutation in ("image", "stem"):
            with self.subTest(mutation=mutation):
                messages = self._review("q0002")
                if mutation == "image":
                    messages[1]["content"][2] = _image(Q1)
                else:
                    prefix, body = messages[1]["content"][0]["text"].split("\n", 1)
                    descriptor = json.loads(body)
                    descriptor["candidate"]["stem_text"] = "STUB_PRIVATE_VALUE"
                    messages[1]["content"][0]["text"] = prefix + "\n" + json.dumps(descriptor)
                response = await self._call({"model": CHAT_MODEL, "messages": messages})
                self.assertEqual(response.status_code, 400)
                self.assertNotIn("STUB_PRIVATE_VALUE", response.text)

    async def test_factory_rejects_unknown_review_scenarios(self):
        for scenario in (None, True, 0, [], {}, "unknown", "all_passed "):
            with self.subTest(scenario_type=type(scenario).__name__):
                with self.assertRaisesRegex(ValueError, "^invalid_review_scenario$"):
                    make_model_app(KEY, seed=self.seed, review_scenario=scenario)

    async def test_review_modified_candidate_or_source_identity_is_not_guessed(self):
        for mutation in ("stem", "answer", "figure", "type", "token", "bundle-hash", "image-label", "image", "mapping", "part"):
            with self.subTest(mutation=mutation):
                messages = self._review()
                content = messages[1]["content"]
                prefix, text = content[0]["text"].split("\n", 1)
                desc = json.loads(text)
                if mutation in ("stem", "answer", "figure", "type"):
                    field, value = {"stem": ("stem_text", "STUB_PRIVATE_VALUE"), "answer": ("answer_text", "A"),
                                    "figure": ("figures", [{"figure_id": "foreign"}]), "type": ("question_type", "single_choice")}[mutation]
                    desc["candidate"][field] = value
                elif mutation == "token":
                    desc["echo_token"] = "not-a-token"
                elif mutation == "bundle-hash":
                    desc["bundle"]["bundle_hash"] = "c" * 64
                elif mutation == "image-label":
                    content[1]["text"] = '来源图片（按标识核对）：{"image_id":"part:other"}'
                elif mutation == "image":
                    content[2] = _image(Q2)
                elif mutation == "mapping":
                    desc["figure_mapping_error"] = {"code": "unbound"}
                else:
                    desc["bundle"]["parts"][0]["part_id"] = "other"
                content[0]["text"] = prefix + "\n" + json.dumps(desc)
                response = await self._call({"model": CHAT_MODEL, "messages": messages})
                self.assertEqual(response.status_code, 400)
                self.assertNotIn("STUB_PRIVATE_VALUE", response.text)

    async def test_chat_unknown_options_and_streaming_are_rejected(self):
        for extra in ({"model": "unknown"}, {"stream": True}, {"stream": 0}, {"temperature": True}, {"temperature": 3},
                      {"top_p": -1}, {"max_tokens": True}, {"max_tokens": 0}, {"response_format": {"type": "text"}},
                      {"unknown": "STUB_PRIVATE_VALUE"}, {"messages": []}, {"messages": [{"role": "tool", "content": "x"}]}):
            with self.subTest(keys=list(extra)):
                response = await self._call({"model": CHAT_MODEL, "messages": self.visual, **extra})
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json(), {"error": {"code": "invalid_request"}})

    async def test_strict_json_and_errors_do_not_echo_supplied_values(self):
        for raw in (b'{"model":"STUB_PRIVATE_VALUE","model":"other"}', b'{"x":NaN}', b'{"x":Infinity}', b'{"x":1e999}',
                    b'[]', b'null', b'"STUB_PRIVATE_VALUE"', b'\xff', b'{'):
            with self.subTest(size=len(raw)):
                response = await self._call(raw=raw)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json(), {"error": {"code": "invalid_request"}})

    async def test_routes_and_methods_are_fixed(self):
        for path, method, status in (("/foreign", "POST", 404), ("/v1/chat/completions", "GET", 405),
                                     ("/v1/embeddings", "PUT", 405), ("/v1/models", "POST", 405)):
            with self.subTest(path=path, method=method):
                response = await self._call(path=path, method=method)
                self.assertEqual(response.status_code, status)

    async def test_body_is_bounded_before_json_decode(self):
        response = await self._call(raw=b"x" * (MAX_BODY_BYTES + 1))
        self.assertEqual(response.status_code, 413)
        self.assertEqual(response.json(), {"error": {"code": "body_too_large"}})

    async def test_disconnect_and_cancellation_do_not_emit_a_response(self):
        sent = []
        scope = {"type": "http", "path": "/v1/embeddings", "method": "POST", "headers": [(b"authorization", ("Bearer " + KEY).encode())]}

        async def send(message):
            sent.append(message)

        async def disconnected():
            return {"type": "http.disconnect"}

        await self.app(scope, disconnected, send)
        self.assertEqual(sent, [])

        async def cancelled():
            raise asyncio.CancelledError

        with self.assertRaises(asyncio.CancelledError):
            await self.app(scope, cancelled, send)
        self.assertEqual(sent, [])

    async def test_lifespan_and_unsupported_scope(self):
        events = iter(({"type": "lifespan.startup"}, {"type": "lifespan.shutdown"}))
        sent = []

        async def receive():
            return next(events)

        async def send(message):
            sent.append(message)

        await self.app({"type": "lifespan"}, receive, send)
        self.assertEqual(sent, [{"type": "lifespan.startup.complete"}, {"type": "lifespan.shutdown.complete"}])
        with self.assertRaisesRegex(RuntimeError, "^unsupported_scope$"):
            await self.app({"type": "websocket"}, receive, send)

    async def test_factory_rejects_bad_seeds_and_does_not_perform_operational_io(self):
        for seed in (replace(self.seed, page_sha256="X" * 64), replace(self.seed, question2_sha256=self.seed.question1_sha256),
                     replace(self.seed, vision_prefix_sha256="")):
            with self.subTest(seed_valid=False):
                with self.assertRaisesRegex(ValueError, "^invalid_seed$"):
                    make_model_app(KEY, seed=seed)
        for key in ("", "with space", "with\nnewline", "密钥"):
            with self.subTest(key_valid=False):
                with self.assertRaisesRegex(ValueError, "^invalid_key$"):
                    make_model_app(key, seed=self.seed)
        with patch("builtins.open", side_effect=AssertionError("file_io_forbidden")), patch("pathlib.Path.open", side_effect=AssertionError("file_io_forbidden")):
            app = make_model_app(KEY, seed=self.seed)
            self.assertTrue(callable(app))


class EmbeddingFailureBudgetTests(unittest.IsolatedAsyncioTestCase):
    """The 503 budget is a closure counter with exact admission and consumption rules."""

    def setUp(self):
        self.guards = [patch.object(socket.socket, name, side_effect=AssertionError("network_forbidden"))
                       for name in ("connect", "connect_ex", "bind")]
        for guard in self.guards:
            guard.start()
            self.addCleanup(guard.stop)
        layout_instruction, review_instruction, extract = _protocols()
        self.visual = extract["build_visual_request"](
            {"question_key": "q0001", "question_no": "1", "figure_assets": [],
             "parts": [{"part_id": "part_q0001", "role": "question", "page_no": 1, "rect": [100, 100, 500, 200]}]},
            [Q1])
        prefix = self.visual[0]["content"][0]["text"].split(MARKER)[0] + MARKER
        self.seed = FixtureSeed(_sha(PAGE), _sha(Q1), _sha(Q2), _sha(layout_instruction.encode()),
                                _sha(prefix.encode()), _sha(review_instruction.encode()))

    def _app(self, failures=0):
        return make_model_app(KEY, seed=self.seed, embedding_failures=failures)

    async def _post(self, app, body=None, *, path="/v1/embeddings", method="POST", headers=None, raw=None):
        """Every call gets a fresh ASGITransport over the same app, like a new worker client."""
        headers = {"Authorization": "Bearer " + KEY} if headers is None else headers
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://fixture.invalid") as client:
            return await client.request(method, path, headers=headers,
                                        content=raw if raw is not None else json.dumps(body).encode())

    async def _embedding(self, app, values=("alpha",)):
        return await self._post(app, {"model": EMBEDDING_MODEL, "input": list(values)})

    async def test_default_budget_is_zero_and_the_success_payload_is_unchanged(self):
        default, explicit_zero = self._app(), self._app(0)
        first = await self._embedding(default)
        self.assertEqual(first.status_code, 200, first.text)
        reference = await self._embedding(explicit_zero)
        self.assertEqual(reference.status_code, 200)
        self.assertEqual(first.json(), reference.json())
        for _ in range(3):
            self.assertEqual((await self._embedding(default)).status_code, 200)

    async def test_factory_accepts_only_exact_int_budgets_in_range(self):
        for value in (0, 1, 2, 3, 4):
            with self.subTest(accepted=value):
                self.assertTrue(callable(make_model_app(KEY, seed=self.seed, embedding_failures=value)))
        for value in (True, False, 1.0, 2.0, "1", -1, 5, None, [1]):
            with self.subTest(rejected=repr(value)):
                with self.assertRaisesRegex(ValueError, "^invalid_embedding_failures$") as caught:
                    make_model_app(KEY, seed=self.seed, embedding_failures=value)
                self.assertNotIn(repr(value), str(caught.exception))

    async def test_one_admitted_embedding_fails_then_the_budget_is_spent(self):
        app = self._app(1)
        failed = await self._embedding(app)
        self.assertEqual(failed.status_code, 503)
        self.assertEqual(failed.json(), {"error": {"code": "embedding_unavailable"}})
        resumed = await self._embedding(app, ("alpha", "beta"))
        self.assertEqual(resumed.status_code, 200, resumed.text)
        self.assertEqual(len(resumed.json()["data"]), 2)
        self.assertEqual(resumed.json()["data"][0]["embedding"],
                         (await self._embedding(self._app(0))).json()["data"][0]["embedding"])

    async def test_the_whole_budget_is_exactly_that_many_failures(self):
        app = self._app(4)
        statuses = [(await self._embedding(app)).status_code for _ in range(5)]
        self.assertEqual(statuses, [503, 503, 503, 503, 200])

    async def test_rejected_requests_never_consume_the_budget(self):
        app = self._app(1)
        valid = {"model": EMBEDDING_MODEL, "input": "alpha"}
        self.assertEqual((await self._post(app, valid, headers={})).status_code, 401)
        self.assertEqual((await self._post(app, valid, headers={"Authorization": "Bearer wrong"})).status_code, 401)
        self.assertEqual((await self._post(app, valid, path="/v1/unknown")).status_code, 404)
        self.assertEqual((await self._post(app, valid, method="GET")).status_code, 405)
        self.assertEqual((await self._post(app, None, raw=b"{")).status_code, 400)
        self.assertEqual((await self._post(app, {"model": EMBEDDING_MODEL, "input": []})).status_code, 400)
        self.assertEqual((await self._post(app, {**valid, "extra": 1})).status_code, 400)
        self.assertEqual((await self._post(app, None, raw=b"x" * (MAX_BODY_BYTES + 1))).status_code, 413)
        # Only admitted requests were counted, so the first valid one is still the single 503.
        self.assertEqual((await self._embedding(app)).status_code, 503)
        self.assertEqual((await self._embedding(app)).status_code, 200)

    async def test_models_and_chat_requests_never_consume_the_budget(self):
        app = self._app(1)
        self.assertEqual((await self._post(app, None, path="/v1/models", method="GET")).status_code, 200)
        for _ in range(2):
            chat = await self._post(app, {"model": CHAT_MODEL, "messages": self.visual},
                                    path="/v1/chat/completions")
            self.assertEqual(chat.status_code, 200, chat.text)
        self.assertEqual((await self._embedding(app)).status_code, 503)
        self.assertEqual((await self._embedding(app)).status_code, 200)

    async def test_fresh_transports_share_the_same_budget(self):
        app = self._app(1)
        first = await self._embedding(app)
        second = await self._embedding(app)
        self.assertEqual((first.status_code, second.status_code), (503, 200))

    async def test_concurrent_admitted_requests_consume_the_budget_exactly_once(self):
        app = self._app(1)
        body = {"model": EMBEDDING_MODEL, "input": ["concurrent"]}
        first = await asyncio.gather(*(self._post(app, body) for _ in range(2)))
        self.assertEqual(sorted(response.status_code for response in first), [200, 503])
        winner = next(response for response in first if response.status_code == 200)
        self.assertEqual(len(winner.json()["data"][0]["embedding"]), 1024)
        second = await asyncio.gather(*(self._post(app, body) for _ in range(2)))
        self.assertEqual([response.status_code for response in second], [200, 200])
