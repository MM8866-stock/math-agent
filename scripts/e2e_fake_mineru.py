"""In-memory, narrowly scoped HTTP fixture for the MinerU client."""

import hashlib
import json
import math
import re

import httpx


BASE_URL = "https://mineru.fixture.invalid"
_UPLOAD_URL = "https://upload.fixture.invalid/source.pdf"
_ARCHIVE_URL = "https://archive.fixture.invalid/result.zip"
_SUBMIT_URL = BASE_URL + "/api/v4/file-urls/batch"
_POLL_URL = BASE_URL + "/api/v4/extract-results/batch/e2e-fixture-batch"
_URLS = frozenset((_SUBMIT_URL, _UPLOAD_URL, _POLL_URL, _ARCHIVE_URL))
_HOSTS = frozenset(("mineru.fixture.invalid", "upload.fixture.invalid", "archive.fixture.invalid"))
_ERROR = "fixture_request_rejected"
_MAX_BODY = 8 * 1024 * 1024


def _reject():
    raise ValueError(_ERROR) from None


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            _reject()
        result[key] = value
    return result


def _finite_float(value):
    number = float(value)
    if not math.isfinite(number):
        _reject()
    return number


def _invalid_constant(_value):
    _reject()


class FixtureMinerU:
    """Four-step fixture with explicit PDF or numeric FD basename contract.

    The FD mode validates only the request basename; it does not access an FD.
    Actual FD safety remains the responsibility of verified_fd_path.
    """

    BASE_URL = BASE_URL

    def __init__(self, expected_key: str, *, pdf_sha256: str, archive: bytes,
                 model_version: str, filename_mode: str = "pdf_basename"):
        if not isinstance(expected_key, str) or not expected_key or any(
            not 32 <= ord(char) <= 126 for char in expected_key
        ):
            _reject()
        if not isinstance(pdf_sha256, str) or re.fullmatch(r"[0-9a-f]{64}", pdf_sha256) is None:
            _reject()
        if type(archive) is not bytes or not 0 < len(archive) <= _MAX_BODY:
            _reject()
        if not isinstance(model_version, str) or not 1 <= len(model_version) <= 128 or any(
            not 33 <= ord(char) <= 126 for char in model_version
        ):
            _reject()
        if type(filename_mode) is not str or filename_mode not in ("pdf_basename", "fd_basename"):
            _reject()
        self._filename_mode = filename_mode
        self._expected_key = expected_key
        self._pdf_sha256 = pdf_sha256
        self._archive = archive
        self._model_version = model_version
        self._stage = 0

    async def resolve(self, hostname: str, port: int) -> tuple[str, ...]:
        if type(hostname) is not str or hostname not in _HOSTS or type(port) is not int or port != 443:
            _reject()
        return ("1.1.1.1",)

    def transport_factory(self, target) -> httpx.MockTransport:
        try:
            valid = (
                type(target.url) is str
                and target.url in _URLS
                and target.hostname in _HOSTS
                and target.hostname == httpx.URL(target.url).host
                and type(target.port) is int
                and target.port == 443
                and target.addresses == ("1.1.1.1",)
            )
        except (AttributeError, TypeError, ValueError):
            _reject()
        if not valid:
            _reject()
        target_url = target.url

        async def handle(request: httpx.Request) -> httpx.Response:
            if str(request.url) != target_url:
                _reject()
            if any(request.headers.get_list(name) for name in (
                "proxy-authorization", "cookie", "x-api-key", "api-key", "x-auth-token"
            )):
                _reject()
            auth = request.headers.get_list("authorization")
            if target_url in (_SUBMIT_URL, _POLL_URL):
                if auth != ["Bearer " + self._expected_key]:
                    _reject()
            elif auth:
                _reject()
            body = request.content
            limit = 65536 if target_url == _SUBMIT_URL else _MAX_BODY
            if len(body) > limit:
                _reject()
            lengths = request.headers.get_list("content-length")
            if lengths and (len(lengths) != 1 or re.fullmatch(r"0|[1-9][0-9]*", lengths[0]) is None
                            or lengths[0] != str(len(body))):
                _reject()

            if target_url == _SUBMIT_URL and request.method == "POST" and self._stage == 0:
                try:
                    value = json.loads(body.decode("utf-8"), object_pairs_hook=_pairs,
                                       parse_float=_finite_float, parse_constant=_invalid_constant)
                except (UnicodeError, ValueError, RecursionError):
                    _reject()
                if not isinstance(value, dict) or set(value) != {"files", "model_version"}:
                    _reject()
                files = value["files"]
                if (value["model_version"] != self._model_version or not isinstance(files, list)
                        or len(files) != 1 or not isinstance(files[0], dict)
                        or set(files[0]) != {"name", "is_ocr"} or files[0]["is_ocr"] is not True):
                    _reject()
                name = files[0]["name"]
                if self._filename_mode == "pdf_basename":
                    if (not isinstance(name, str) or re.fullmatch(r"[\x20-\x7e]+\.pdf", name) is None
                            or "/" in name or "\\" in name or name in (".pdf", "..pdf")):
                        _reject()
                elif (type(name) is not str or len(name) > 10
                      or re.fullmatch(r"0|[1-9][0-9]*", name) is None
                      or int(name) > 2**31 - 1):
                    _reject()
                self._stage = 1
                return httpx.Response(200, json={"code": 0, "data": {
                    "batch_id": "e2e-fixture-batch", "file_urls": [_UPLOAD_URL]}})
            if target_url == _UPLOAD_URL and request.method == "PUT" and self._stage == 1:
                if hashlib.sha256(body).hexdigest() != self._pdf_sha256:
                    _reject()
                self._stage = 2
                return httpx.Response(200)
            if target_url == _POLL_URL and request.method == "GET" and self._stage == 2 and not body:
                self._stage = 3
                return httpx.Response(200, json={"code": 0, "data": {"extract_result": [
                    {"state": "done", "full_zip_url": _ARCHIVE_URL}]}})
            if target_url == _ARCHIVE_URL and request.method == "GET" and self._stage == 3 and not body:
                self._stage = 4
                return httpx.Response(200, content=self._archive, headers={"Content-Type": "application/zip"})
            _reject()

        return httpx.MockTransport(handle)
