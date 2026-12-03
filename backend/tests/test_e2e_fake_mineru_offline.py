"""Real MinerUClient/HTTPS validation with only HTTP and DNS fixture seams."""
from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
import socket
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

import httpx

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts"))
sys.path.insert(0, str(REPO / "backend"))
from e2e_fake_mineru import BASE_URL, FixtureMinerU  # noqa: E402
from app.pipeline.mineru_client import MinerUClient, MinerUError  # noqa: E402

KEY = "owned-mineru-fixture-key"
PDF = b"%PDF-1.4\nowned-fixture-only\n%%EOF\n"
SUBMIT = BASE_URL + "/api/v4/file-urls/batch"
UPLOAD = "https://upload.fixture.invalid/source.pdf"
POLL = BASE_URL + "/api/v4/extract-results/batch/e2e-fixture-batch"
ARCHIVE = "https://archive.fixture.invalid/result.zip"
ERROR = "fixture_request_rejected"


def _archive() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_STORED) as output:
        for name, content in (("full.md", "# owned fixture\n"), ("content_list.json", "[]"),
                              ("model.json", "[]"), ("layout.json", '{"pdf_info":[]}')):
            output.writestr(name, content)
    return buffer.getvalue()


def _fixture(**extra) -> FixtureMinerU:
    return FixtureMinerU(**{"expected_key": KEY, "pdf_sha256": hashlib.sha256(PDF).hexdigest(),
                           "archive": _archive(), "model_version": "pipeline", **extra})


def _target(url: str, **extra):
    return SimpleNamespace(**{"url": url, "hostname": httpx.URL(url).host, "port": 443,
                              "addresses": ("1.1.1.1",), **extra})


class FakeMinerUWireTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        guards = [patch.object(socket.socket, name, side_effect=AssertionError("network_forbidden"))
                  for name in ("connect", "connect_ex", "bind")]
        guards += [patch.object(socket, "getaddrinfo", side_effect=AssertionError("dns_forbidden"))]
        for guard in guards:
            guard.start()
            self.addCleanup(guard.stop)
        self.directory = tempfile.TemporaryDirectory(prefix="math-agent-mineru-wire-")
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.pdf = self.root / "owned.pdf"
        self.pdf.write_bytes(PDF)

    def _client(self, fixture: FixtureMinerU, **extra) -> MinerUClient:
        return MinerUClient(**{"base_url": BASE_URL, "token": KEY, "model_version": "pipeline",
                               "poll_interval": 0.001, "poll_timeout": 1, "retry_backoff_seconds": 0,
                               "request_attempts": 1, "resolver": fixture,
                               "transport_factory": fixture.transport_factory, **extra})

    async def _request(self, fixture, method, url, *, body=b"", headers=None):
        if headers is None:
            headers = {"Authorization": "Bearer " + KEY} if url in (SUBMIT, POLL) else {}
        async with httpx.AsyncClient(transport=fixture.transport_factory(_target(url)), trust_env=False) as client:
            return await client.request(method, url, content=body, headers=headers)

    async def _submit(self, fixture):
        response = await self._request(fixture, "POST", SUBMIT, body=json.dumps({
            "files": [{"name": "owned.pdf", "is_ocr": True}], "model_version": "pipeline",
        }).encode())
        self.assertEqual(response.status_code, 200)

    async def test_real_client_runs_all_four_http_calls_and_real_safe_zip_extraction(self):
        fixture = _fixture()
        seen = []

        def transport(target):
            seen.append((target.url, target.addresses))
            return fixture.transport_factory(target)

        client = self._client(fixture, transport_factory=transport)
        batch = await client.submit_file(self.pdf)
        self.assertEqual(batch, "e2e-fixture-batch")
        result = await client.poll_result(batch, self.root / "extracted")
        self.assertEqual([url for url, _ in seen], [SUBMIT, UPLOAD, POLL, ARCHIVE])
        self.assertTrue(all(addresses == ("1.1.1.1",) for _, addresses in seen))
        self.assertEqual(result.batch_id, batch)
        self.assertEqual(result.markdown_path.read_text(encoding="utf-8"), "# owned fixture\n")
        self.assertEqual(result.content_list_v2, [])
        self.assertEqual((result.asset_dir / "layout.json").read_text(), '{"pdf_info":[]}')
        self.assertNotIn(KEY, repr(fixture) + str(fixture))

    async def test_real_client_accepts_production_verified_fd_path_and_fd_content_stream(self):
        from app.utils.file_descriptors import iter_fd_chunks, verified_fd_path

        fixture = _fixture(filename_mode="fd_basename")
        client = self._client(fixture)
        with self.pdf.open("rb") as source, verified_fd_path(source.fileno()) as descriptor_path:
            self.assertEqual(descriptor_path.name, str(source.fileno()))

            async def content():
                for chunk in iter_fd_chunks(source.fileno()):
                    yield chunk

            batch = await client.submit_file(descriptor_path, content_factory=content)
            result = await client.poll_result(batch, self.root / "fd-extracted")
        self.assertEqual(batch, "e2e-fixture-batch")
        self.assertEqual(result.markdown_path.read_text(encoding="utf-8"), "# owned fixture\n")

    async def test_real_client_keeps_private_address_and_http_scheme_rejection_before_transport(self):
        fixture = _fixture()

        class PrivateResolver:
            async def resolve(self, hostname, port):
                return ("127.0.0.1",)

        def forbidden(_):
            raise AssertionError("unsafe_target_reached_transport")

        for extra in ({"resolver": PrivateResolver()}, {"base_url": "http://mineru.fixture.invalid"}):
            with self.subTest(override=list(extra)):
                with self.assertRaises(MinerUError) as raised:
                    await self._client(fixture, transport_factory=forbidden, **extra).submit_file(self.pdf)
                self.assertEqual(raised.exception.code, "MINERU_URL_UNSAFE")

    async def test_real_client_wrong_pdf_is_rejected_without_creating_result_directory(self):
        fixture = _fixture(pdf_sha256=hashlib.sha256(b"different").hexdigest())
        with self.assertRaisesRegex(ValueError, "^" + ERROR + "$"):
            await self._client(fixture).submit_file(self.pdf)
        self.assertFalse((self.root / "extracted").exists())

    async def test_fd_filename_mode_is_only_a_bounded_canonical_basename_contract(self):
        for name in ("0", "1", "2147483647"):
            with self.subTest(valid_name=name):
                response = await self._request(_fixture(filename_mode="fd_basename"), "POST", SUBMIT,
                    body=json.dumps({"files": [{"name": name, "is_ocr": True}], "model_version": "pipeline"}).encode())
                self.assertEqual(response.status_code, 200)
        for name in ("", "00", "01", "-1", "+1", "2147483648", "12345678901", "1.0", " 1", "1 ",
                     "owned.pdf", "/dev/fd/1", "/proc/self/fd/1", "１", "١", 1, True, None):
            with self.subTest(invalid_name_type=type(name).__name__):
                fixture = _fixture(filename_mode="fd_basename")
                with self.assertRaisesRegex(ValueError, "^" + ERROR + "$"):
                    await self._request(fixture, "POST", SUBMIT, body=json.dumps({
                        "files": [{"name": name, "is_ocr": True}], "model_version": "pipeline"}).encode())
                response = await self._request(fixture, "POST", SUBMIT, body=json.dumps({
                    "files": [{"name": "1", "is_ocr": True}], "model_version": "pipeline"}).encode())
                self.assertEqual(response.status_code, 200)

    async def test_pdf_mode_remains_separate_and_invalid_mode_values_fail_closed(self):
        class DerivedString(str):
            pass

        for mode in (None, True, 1, "", "fd", "PDF", [], {}, DerivedString("fd_basename")):
            with self.subTest(mode_type=type(mode).__name__):
                with self.assertRaisesRegex(ValueError, "^" + ERROR + "$"):
                    _fixture(filename_mode=mode)
        for name in ("0", "12", "2147483647"):
            with self.subTest(numeric_pdf_name=name):
                with self.assertRaisesRegex(ValueError, "^" + ERROR + "$"):
                    await self._request(_fixture(), "POST", SUBMIT, body=json.dumps({
                        "files": [{"name": name, "is_ocr": True}], "model_version": "pipeline"}).encode())
        for fixture in (_fixture(), _fixture(filename_mode="pdf_basename")):
            await self._submit(fixture)

    async def test_resolver_only_returns_global_address_for_fixed_hosts_and_port(self):
        fixture = _fixture()
        for host in ("mineru.fixture.invalid", "upload.fixture.invalid", "archive.fixture.invalid"):
            self.assertEqual(await fixture.resolve(host, 443), ("1.1.1.1",))
        for hostname, port in (("foreign.invalid", 443), ("localhost", 443), ("127.0.0.1", 443),
                               ("mineru.fixture.invalid", 80), ("mineru.fixture.invalid", True)):
            with self.subTest(hostname=hostname, port=port):
                with self.assertRaisesRegex(ValueError, "^" + ERROR + "$"):
                    await fixture.resolve(hostname, port)

    async def test_transport_factory_rejects_unapproved_target_components(self):
        fixture = _fixture()
        for target in (_target(SUBMIT + "?x=1"), _target(SUBMIT + "#x"), _target(SUBMIT, hostname="foreign.invalid"),
                       _target(SUBMIT, port=443.0), _target(SUBMIT, addresses=("127.0.0.1",)),
                       _target(SUBMIT, addresses=("1.1.1.1", "8.8.8.8")), SimpleNamespace()):
            with self.subTest(target_type=type(target).__name__):
                with self.assertRaisesRegex(ValueError, "^" + ERROR + "$"):
                    fixture.transport_factory(target)

    async def test_duplicate_or_extra_credentials_are_never_forwarded(self):
        valid_body = json.dumps({"files": [{"name": "owned.pdf", "is_ocr": True}], "model_version": "pipeline"}).encode()
        cases = [{}, {"Authorization": "Bearer STUB_PRIVATE_VALUE"},
                 [("Authorization", "Bearer " + KEY), ("Authorization", "Bearer " + KEY)],
                 {"Authorization": "Bearer " + KEY, "Proxy-Authorization": "STUB_PRIVATE_VALUE"},
                 {"Authorization": "Bearer " + KEY, "Cookie": "STUB_PRIVATE_VALUE"},
                 {"Authorization": "Bearer " + KEY, "X-API-Key": "STUB_PRIVATE_VALUE"}]
        for headers in cases:
            with self.subTest(headers_count=len(headers)):
                with self.assertRaisesRegex(ValueError, "^" + ERROR + "$"):
                    await self._request(_fixture(), "POST", SUBMIT, body=valid_body, headers=headers)
        fixture = _fixture()
        await self._submit(fixture)
        with self.assertRaisesRegex(ValueError, "^" + ERROR + "$"):
            await self._request(fixture, "PUT", UPLOAD, body=PDF, headers={"Authorization": "Bearer " + KEY})

    async def test_submit_json_unknown_fields_types_duplicate_keys_and_nonfinite_values_rejected(self):
        baseline = {"files": [{"name": "owned.pdf", "is_ocr": True}], "model_version": "pipeline"}
        invalid = [b'{"files":[],"files":[],"model_version":"pipeline"}', b'{"files":NaN}', b'{"files":1e999}', b'\xff', b'[]']
        for extra in ({"model_version": "wrong"}, {"files": []}, {"files": [{"name": "owned.pdf", "is_ocr": 1}]},
                      {"files": [{"name": "../escape.pdf", "is_ocr": True}]},
                      {"files": [{"name": "a\\b.pdf", "is_ocr": True}]},
                      {"files": [{"name": "owned.pdf", "is_ocr": True, "extra": 1}]},
                      {"unknown": "STUB_PRIVATE_VALUE"}):
            invalid.append(json.dumps({**baseline, **extra}).encode())
        for body in invalid:
            with self.subTest(size=len(body)):
                with self.assertRaisesRegex(ValueError, "^" + ERROR + "$"):
                    await self._request(_fixture(), "POST", SUBMIT, body=body)

    async def test_exact_request_target_cannot_change_after_transport_construction(self):
        transport = _fixture().transport_factory(_target(SUBMIT))
        async with httpx.AsyncClient(transport=transport, trust_env=False) as client:
            with self.assertRaisesRegex(ValueError, "^" + ERROR + "$"):
                await client.post(SUBMIT + "?STUB_PRIVATE_VALUE=1")

    async def test_methods_and_order_are_narrow_and_each_transport_shares_state(self):
        for method, url, body in (("GET", SUBMIT, b""), ("PUT", UPLOAD, PDF), ("GET", POLL, b""), ("GET", ARCHIVE, b"")):
            with self.subTest(method=method, url=url):
                with self.assertRaisesRegex(ValueError, "^" + ERROR + "$"):
                    await self._request(_fixture(), method, url, body=body)
        archive = _archive()
        fixture = _fixture(archive=archive)
        await self._submit(fixture)
        await self._request(fixture, "PUT", UPLOAD, body=PDF)
        await self._request(fixture, "GET", POLL)
        response = await self._request(fixture, "GET", ARCHIVE)
        self.assertEqual(response.content, archive)
        with self.assertRaisesRegex(ValueError, "^" + ERROR + "$"):
            await self._request(fixture, "GET", ARCHIVE)

    async def test_body_and_content_length_are_checked_after_mock_transport_read(self):
        valid = json.dumps({"files": [{"name": "owned.pdf", "is_ocr": True}], "model_version": "pipeline"}).encode()
        for body, length in ((b"x" * 65537, None), (valid, "00"), (valid, "-1"), (valid, str(len(valid) + 1))):
            with self.subTest(size=len(body), declared=length):
                headers = {"Authorization": "Bearer " + KEY}
                if length is not None:
                    headers["Content-Length"] = length
                with self.assertRaisesRegex(ValueError, "^" + ERROR + "$"):
                    await self._request(_fixture(), "POST", SUBMIT, body=body, headers=headers)
        fixture = _fixture()
        await self._submit(fixture)
        with self.assertRaisesRegex(ValueError, "^" + ERROR + "$"):
            await self._request(fixture, "PUT", UPLOAD, body=b"x" * (8 * 1024 * 1024 + 1))

    async def test_constructor_validates_explicit_memory_seed_without_operational_io(self):
        for extra in ({"expected_key": ""}, {"expected_key": "x\n"}, {"expected_key": "密钥"}, {"pdf_sha256": "G" * 64},
                      {"archive": b""}, {"archive": bytearray(b"zip")}, {"archive": b"x" * (8 * 1024 * 1024 + 1)},
                      {"model_version": ""}, {"model_version": "bad value"}, {"model_version": "x" * 129}):
            with self.subTest(fields=list(extra)):
                with self.assertRaisesRegex(ValueError, "^" + ERROR + "$"):
                    _fixture(**extra)
        archive = _archive()
        with patch("builtins.open", side_effect=AssertionError("file_io_forbidden")), patch("pathlib.Path.open", side_effect=AssertionError("file_io_forbidden")):
            fixture = FixtureMinerU(KEY, pdf_sha256=hashlib.sha256(PDF).hexdigest(), archive=archive, model_version="pipeline")
            self.assertNotIn(KEY, repr(fixture))
