"""专用 JWT 与不可绕过安全输出的公开接口测试；只使用标准库。"""

import base64
import copy
import hashlib
import hmac
import json
import stat
import tempfile
import unittest
from dataclasses import asdict
from decimal import Decimal
from pathlib import Path
from urllib.parse import quote, quote_plus, unquote_plus

from tools.migration_parity.format import canonical_bytes
from tools.migration_parity.model import Issue, ToolError
from tools.migration_parity.security import issue_token, safe_projection, safe_write_json

MASK = "***"
SECRET = "synthetic-secret-do-not-print"
BINARY_SECRET = "synthetic-binary-secret-do-not-print"
KEY_SECRET = "synthetic-redaction-marker-42"
HS256_SECRET = b"x" * 32
ADMIN_ID = "00000000-0000-0000-0000-000000000001"
USER_ID = "00000000-0000-0000-0000-000000000002"


def b64url(value: bytes) -> str:
    """测试侧独立编码，不使用被测模块的私有实现。"""
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def decode_segment(segment: str) -> bytes:
    """把 urlsafe base64 片段补齐后解码为字节。"""
    return base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4))


def independent_signature(header: str, payload: str, secret: bytes) -> bytes:
    """独立 HMAC-SHA256 计算，避免同源函数互证。"""
    signing_input = f"{header}.{payload}".encode("ascii")
    return hmac.new(secret, signing_input, hashlib.sha256).digest()


def split_token(token: str) -> tuple[str, str, bytes]:
    """把 JWT 拆成头部、载荷与签名字节。"""
    header, payload, signature = token.split(".")
    return header, payload, decode_segment(signature)


def claims_of(segment: str) -> dict:
    """解码 JWT 载荷片段为字典。"""
    return json.loads(decode_segment(segment))


def assert_issues_safe(test: unittest.TestCase, issues: list, secret: str) -> None:
    """Issue 本身也不能把原文键、路径或值带进输出。"""
    for issue in issues:
        test.assertNotIn(secret, issue.path)
        test.assertNotIn(secret, str(issue.expected))
        test.assertNotIn(secret, str(issue.actual))


class TokenTests(unittest.TestCase):
    """专用 JWT 签发的回归。"""
    def test_admin_and_user_claims_match_independent_signature(self) -> None:
        """admin/user 声明与独立实现的签名一致。"""
        for identity, role, user_id in (
            ("admin", "admin", ADMIN_ID),
            ("user", "user", USER_ID),
        ):
            with self.subTest(identity=identity):
                token = issue_token(identity, HS256_SECRET, now=1000)
                header, payload, signature = split_token(token)
                self.assertEqual(claims_of(header), {"alg": "HS256", "typ": "JWT"})
                self.assertEqual(claims_of(payload), {"exp": 1300, "role": role, "user_id": user_id})
                genuine = independent_signature(header, payload, HS256_SECRET)
                self.assertTrue(hmac.compare_digest(signature, genuine))
                self.assertFalse(hmac.compare_digest(signature, independent_signature(header, payload, b"y" * 32)))

    def test_none_identity_and_secret_guard(self) -> None:
        """none 身份不签发 token，弱密钥被拒。"""
        self.assertIsNone(issue_token("none", HS256_SECRET, now=1000))
        for secret in (b"", b"short", b"x" * 31):
            with self.subTest(length=len(secret)), self.assertRaises(ToolError) as caught:
                issue_token("admin", secret, now=1000)
            self.assertEqual(caught.exception.code, "JWT_SECRET_TOO_SHORT")
        with self.assertRaises(ToolError) as caught:
            issue_token("admin", "x" * 32, now=1000)
        self.assertEqual(caught.exception.code, "INVALID_JWT_SECRET")
        with self.assertRaises(ToolError) as caught:
            issue_token("admin", HS256_SECRET, now=True)
        self.assertEqual(caught.exception.code, "INVALID_JWT_TIME")

    def test_unknown_identity_is_rejected(self) -> None:
        """未登记身份一律拒绝。"""
        for identity in ("root", "Admin", " admin", "", "user-2"):
            with self.subTest(identity=identity), self.assertRaises(ToolError) as caught:
                issue_token(identity, HS256_SECRET, now=1000)
            self.assertEqual(caught.exception.code, "UNKNOWN_IDENTITY")

    def test_expired_and_invalid_negative_tokens(self) -> None:
        """过期与非法 token 被拒绝。"""
        expired = issue_token("expired", HS256_SECRET, now=1000)
        header, payload, signature = split_token(expired)
        self.assertEqual(claims_of(payload), {"exp": 999, "role": "admin", "user_id": ADMIN_ID})
        self.assertTrue(hmac.compare_digest(signature, independent_signature(header, payload, HS256_SECRET)))

        invalid = issue_token("invalid", HS256_SECRET, now=1000)
        header, payload, segment = invalid.split(".")
        tampered = decode_segment(segment)
        self.assertEqual(claims_of(payload), {"exp": 1300, "role": "admin", "user_id": ADMIN_ID})
        genuine = independent_signature(header, payload, HS256_SECRET)
        # 篡改必须落在原始签名字节最后一位，而不是 base64 填充位。
        self.assertEqual(len(segment), len(b64url(genuine)))
        self.assertEqual(len(tampered), len(genuine))
        self.assertEqual(tampered[:-1], genuine[:-1])
        self.assertNotEqual(tampered[-1], genuine[-1])
        self.assertFalse(hmac.compare_digest(tampered, genuine))


class ProjectionTests(unittest.TestCase):
    """安全投影：密钥在值、键与容器中都被掩码。"""
    def test_registered_secret_is_masked_in_values_and_keys(self) -> None:
        """已登记密钥在值与键中都被掩码。"""
        value = {
            "error": "upstream said " + SECRET,
            KEY_SECRET: "value-under-secret-key",
            "nested": [{"text": "diff " + SECRET}],
            "url": "http://127.0.0.1:8000/api/v1/papers?token=" + SECRET + "&page=2",
        }
        snapshot = copy.deepcopy(value)
        projected, issues = safe_projection(value, {SECRET, KEY_SECRET})
        self.assertEqual(value, snapshot)
        self.assertTrue(any(issue.code == "SECRET_EXPOSURE" for issue in issues))
        self.assertNotIn(SECRET, canonical_bytes(projected).decode("utf-8"))
        self.assertEqual(projected["error"], "upstream said " + MASK)
        self.assertEqual(projected[MASK], "value-under-secret-key")
        self.assertEqual(projected["nested"][0]["text"], "diff " + MASK)
        self.assertIn("token=" + MASK, projected["url"])
        self.assertIn("page=2", projected["url"])
        assert_issues_safe(self, issues, SECRET)
        assert_issues_safe(self, issues, KEY_SECRET)

    def test_sensitive_keys_keep_blank_and_mask_shapes(self) -> None:
        """敏感键保留空白与掩码的形状。"""
        value = {
            "Authorization": "Bearer synthetic-bearer-value",
            "api-key": "",
            "API_KEY": None,
            "password": MASK,
            "client_secret": "  ",
            "max_tokens": 512,
            "total_tokens": 1024,
            "note": "max_tokens counts tokens",
        }
        projected, issues = safe_projection(value, set())
        self.assertEqual(
            sorted(issue.path for issue in issues),
            ["$.Authorization", "$.client_secret"],
        )
        self.assertTrue(all(issue.code == "SECRET_EXPOSURE" for issue in issues))
        self.assertEqual(projected["Authorization"], MASK)
        self.assertEqual(projected["api-key"], "")
        self.assertIsNone(projected["API_KEY"])
        self.assertEqual(projected["password"], MASK)
        self.assertEqual(projected["client_secret"], MASK)
        self.assertEqual(projected["max_tokens"], 512)
        self.assertEqual(projected["total_tokens"], 1024)
        self.assertEqual(projected["note"], "max_tokens counts tokens")
        self.assertNotIn("synthetic-bearer-value", canonical_bytes(projected).decode("utf-8"))

    def test_url_query_sensitive_keys_without_registration(self) -> None:
        """未登记的 URL 查询敏感键也会被掩码。"""
        url = (
            "http://127.0.0.1:8000/api/v1/papers?"
            "api_key=unregistered-api-value&access_token=unregistered-token-value"
            "&page=1&max_tokens=100"
        )
        projected, issues = safe_projection({"url": url, "metric": "max_tokens=100"}, set())
        self.assertEqual([(issue.code, issue.path) for issue in issues], [("SECRET_EXPOSURE", "$.url")])
        self.assertNotIn("unregistered-api-value", projected["url"])
        self.assertNotIn("unregistered-token-value", projected["url"])
        self.assertIn("api_key=" + MASK, projected["url"])
        self.assertIn("access_token=" + MASK, projected["url"])
        self.assertIn("page=1", projected["url"])
        self.assertIn("max_tokens=100", projected["url"])
        self.assertEqual(projected["metric"], "max_tokens=100")
        projected, issues = safe_projection(
            {"url": "http://127.0.0.1:8000/imports#access_token=unregistered-fragment-value"},
            set(),
        )
        self.assertEqual([(issue.code, issue.path) for issue in issues], [("SECRET_EXPOSURE", "$.url")])
        self.assertNotIn("unregistered-fragment-value", projected["url"])

    def test_sensitive_containers_and_blank_query_values_keep_shape(self) -> None:
        """敏感容器与空查询值保持原形状。"""
        url = "http://127.0.0.1:8000/api/v1/papers?token=&api_key=" + MASK + "&page=2"
        projected, issues = safe_projection(
            {"token": {"value": SECRET, "nested": [1, 2]}, "credentials": [], "url": url},
            {SECRET},
        )
        self.assertEqual(projected["token"], MASK)
        self.assertEqual(projected["credentials"], [])
        self.assertEqual([(issue.code, issue.path) for issue in issues], [("SECRET_EXPOSURE", "$.token")])
        self.assertEqual(projected["url"], url)
        self.assertNotIn(SECRET, canonical_bytes(projected).decode("utf-8"))

    def test_bytes_issue_exception_and_path_are_scanned(self) -> None:
        """bytes、Issue、异常与路径都会被扫描。"""
        blob = BINARY_SECRET.encode("utf-8") + b"\x00\xff tail"
        clean = b"\x00\x01"
        projected, issues = safe_projection(
            {
                "blob": blob,
                "clean": clean,
                "issue": Issue("DIFF", "$.value", expected="expected-value", actual=BINARY_SECRET),
                "error": ValueError("upstream rejected " + BINARY_SECRET),
                "target": Path("/tmp") / BINARY_SECRET,
            },
            {BINARY_SECRET},
        )
        self.assertEqual(
            projected["blob"],
            {"bytes_length": len(blob), "bytes_sha256": hashlib.sha256(blob).hexdigest()},
        )
        self.assertEqual(
            projected["clean"],
            {"bytes_length": len(clean), "bytes_sha256": hashlib.sha256(clean).hexdigest()},
        )
        self.assertIs(type(projected["issue"]), dict)
        self.assertEqual(projected["issue"]["code"], "DIFF")
        self.assertEqual(projected["issue"]["path"], "$.value")
        self.assertEqual(projected["issue"]["expected"], "expected-value")
        self.assertEqual(projected["issue"]["actual"], MASK)
        self.assertIs(type(projected["error"]), str)
        self.assertIn("upstream rejected", projected["error"])
        self.assertNotIn(BINARY_SECRET, projected["target"])
        self.assertTrue(any(issue.code == "SECRET_EXPOSURE" for issue in issues))
        self.assertNotIn(BINARY_SECRET, canonical_bytes(projected).decode("utf-8"))
        assert_issues_safe(self, issues, BINARY_SECRET)

    def test_projection_keeps_business_values_and_does_not_modify_input(self) -> None:
        """投影保留业务值，且不修改入参。"""
        value = {
            "decimal": Decimal("0.10000000000000000001"),
            "integer": 7,
            "null": None,
            "flag": False,
            "empty": "",
            "text": "  原样  ",
            "stars": MASK,
            "items": [1, "two"],
        }
        snapshot = copy.deepcopy(value)
        projected, issues = safe_projection(value, set())
        self.assertEqual(issues, [])
        self.assertEqual(projected, value)
        self.assertEqual(canonical_bytes(projected), canonical_bytes(value))
        self.assertEqual(value, snapshot)
        self.assertIs(type(projected), dict)

    def test_cycle_depth_and_unsupported_values_fail_safely(self) -> None:
        """循环引用、超深与不支持的类型安全失败。"""
        accepted = 0
        for _ in range(64):
            accepted = [accepted]
        self.assertEqual(safe_projection(accepted, set())[1], [])

        deep = 0
        for _ in range(65):
            deep = [deep]
        with self.assertRaises(ToolError) as caught:
            safe_projection(deep, set())
        self.assertEqual(caught.exception.code, "JSON_DEPTH_LIMIT")

        cyclic = []
        cyclic.append(cyclic)
        with self.assertRaises(ToolError) as caught:
            safe_projection(cyclic, set())
        self.assertEqual(caught.exception.code, "PROJECTION_CYCLE")

        with self.assertRaises(ToolError) as caught:
            safe_projection({1: "int-key"}, set())
        self.assertEqual(caught.exception.code, "INVALID_JSON_KEY")

        class Leaky:
            def __repr__(self) -> str:
                return "Leaky(" + SECRET + ")"

        for value in ({1, 2}, object(), Leaky()):
            with self.subTest(kind=type(value).__name__), self.assertRaises(ToolError) as caught:
                safe_projection({"value": value}, set())
            self.assertEqual(caught.exception.code, "UNSUPPORTED_PROJECTION_VALUE")
            self.assertNotIn(SECRET, str(caught.exception))
        for value in (float("nan"), float("inf"), Decimal("NaN")):
            with self.subTest(value=value), self.assertRaises(ToolError) as caught:
                safe_projection({"value": value}, set())
            self.assertEqual(caught.exception.code, "NONFINITE_JSON_NUMBER")


class SafeWriteTests(unittest.TestCase):
    """安全写出的回归。"""
    def test_secret_never_reaches_output_and_exclusive_refuses_existing(self) -> None:
        """密钥永不落盘，exclusive 时拒绝覆盖。"""
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "result.json"
            issues = safe_write_json(
                output,
                {"api_key": SECRET, "error": "upstream said " + SECRET},
                {SECRET},
                exclusive=True,
            )
            self.assertTrue(any(issue.code == "SECRET_EXPOSURE" for issue in issues))
            text = output.read_text(encoding="utf-8")
            self.assertNotIn(SECRET, text)
            self.assertEqual(stat.S_IMODE(output.stat().st_mode), 0o600)
            self.assertEqual(sorted(entry.name for entry in Path(directory).iterdir()), ["result.json"])

            with self.assertRaises(ToolError) as caught:
                safe_write_json(output, {"ok": True}, set(), exclusive=True)
            self.assertEqual(caught.exception.code, "OUTPUT_EXISTS")
            self.assertEqual(output.read_text(encoding="utf-8"), text)
            self.assertEqual(sorted(entry.name for entry in Path(directory).iterdir()), ["result.json"])

    def test_non_exclusive_replaces_regular_file_and_refuses_symlink(self) -> None:
        """非 exclusive 可替换常规文件，但拒绝符号链接。"""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / "result.json"
            safe_write_json(output, {"value": "first"}, set(), exclusive=False)
            self.assertEqual(output.read_bytes(), canonical_bytes({"value": "first"}))
            safe_write_json(output, {"value": "second"}, set(), exclusive=False)
            self.assertEqual(output.read_bytes(), canonical_bytes({"value": "second"}))
            self.assertEqual(stat.S_IMODE(output.stat().st_mode), 0o600)

            real = root / "real.json"
            real.write_bytes(b'{"untouched":true}')
            link = root / "link.json"
            link.symlink_to(real)
            with self.assertRaises(ToolError) as caught:
                safe_write_json(link, {"ok": True}, set(), exclusive=False)
            self.assertEqual(caught.exception.code, "OUTPUT_SYMLINK_REFUSED")
            with self.assertRaises(ToolError) as caught:
                safe_write_json(link, {"ok": True}, set(), exclusive=True)
            self.assertEqual(caught.exception.code, "OUTPUT_EXISTS")
            self.assertTrue(link.is_symlink())
            self.assertEqual(real.read_bytes(), b'{"untouched":true}')
            self.assertEqual(
                sorted(entry.name for entry in root.iterdir()),
                ["link.json", "real.json", "result.json"],
            )

    def test_failures_are_stable_and_never_leftovers(self) -> None:
        """失败返回稳定错误码，且不留下临时文件。"""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            missing = root / "missing" / "result.json"
            with self.assertRaises(ToolError) as caught:
                safe_write_json(missing, {"ok": True}, set(), exclusive=False)
            self.assertEqual(caught.exception.code, "OUTPUT_WRITE_FAILED")
            self.assertEqual(str(caught.exception), "OUTPUT_WRITE_FAILED")
            self.assertNotIn("missing", str(caught.exception))
            self.assertEqual(sorted(entry.name for entry in root.iterdir()), [])

            target = root / "directory-target"
            target.mkdir()
            with self.assertRaises(ToolError) as caught:
                safe_write_json(target, {"ok": True}, set(), exclusive=False)
            self.assertEqual(caught.exception.code, "OUTPUT_WRITE_FAILED")

            bad = root / "bad.json"
            with self.assertRaises(ToolError) as caught:
                safe_write_json(bad, {"value": float("nan")}, set(), exclusive=False)
            self.assertEqual(caught.exception.code, "NONFINITE_JSON_NUMBER")
            self.assertFalse(bad.exists())
            self.assertEqual(
                sorted(entry.name for entry in root.iterdir()),
                ["directory-target"],
            )

    def test_records_with_many_secret_positions_never_reach_disk(self) -> None:
        """密钥位置很多的记录也绝不落盘。"""
        value = {
            "authorization": "Bearer " + SECRET,
            "issues": [Issue("DIFF", "$.api_key", expected="x", actual=SECRET)],
            "exception": RuntimeError("failed with " + SECRET),
            "response": {"body": SECRET.encode() + b"\xff", "url": "http://host/p?token=" + SECRET},
            "nested": {"deep": [{"text": SECRET}]},
            "business": {"max_tokens": 256, "title": "契约样本甲"},
        }
        original_error = value["exception"]
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "record.json"
            issues = safe_write_json(output, value, {SECRET}, exclusive=True)
            raw = output.read_bytes()
            self.assertNotIn(SECRET.encode("utf-8"), raw)
            self.assertIs(value["exception"], original_error)
            self.assertTrue(any(issue.code == "SECRET_EXPOSURE" for issue in issues))
            self.assertEqual(stat.S_IMODE(output.stat().st_mode), 0o600)
            self.assertEqual(sorted(entry.name for entry in Path(directory).iterdir()), ["record.json"])
            document = json.loads(raw)
            self.assertEqual(document["business"], {"max_tokens": 256, "title": "契约样本甲"})
            self.assertEqual(document["nested"]["deep"][0]["text"], MASK)
            self.assertEqual(document["response"]["url"], "http://host/p?token=" + MASK)
            self.assertIn("bytes_length", document["response"]["body"])
            self.assertIn("failed with", document["exception"])
            self.assertNotIn(SECRET, document["exception"])
        self.assertEqual(str(value["exception"]), "failed with " + SECRET)
        self.assertEqual(value["authorization"], "Bearer " + SECRET)
        self.assertEqual(value["response"]["body"], SECRET.encode() + b"\xff")
        self.assertEqual(value["nested"], {"deep": [{"text": SECRET}]})
        self.assertEqual(value["business"], {"max_tokens": 256, "title": "契约样本甲"})
        self.assertEqual(value["issues"], [Issue("DIFF", "$.api_key", expected="x", actual=SECRET)])


class SecurityReviewRegressionTests(unittest.TestCase):
    """安全评审回归：URL 键扫描与有界解码。"""
    def test_url_keys_scan_query_and_fragment_before_building_issue_paths(self) -> None:
        """构造 Issue 路径之前先扫描查询与片段中的 URL 键。"""
        secret = "synthetic-key-query-value"
        for marker in ("?", "#"):
            for child in (None, 1):
                key = "/api/v1/resource" + marker + "token=" + secret
                with self.subTest(marker=marker, child=child):
                    projected, issues = safe_projection({key: child}, set())
                    self.assertTrue(issues)
                    self.assertNotIn(secret, canonical_bytes(projected).decode())
                    self.assertNotIn(secret, canonical_bytes([asdict(issue) for issue in issues]).decode())
                    with tempfile.TemporaryDirectory() as directory:
                        output = Path(directory) / "keys.json"
                        self.assertTrue(safe_write_json(output, {key: child}, set(), exclusive=True))
                        self.assertNotIn(secret, output.read_text())

    def test_registered_url_encoded_secrets_cannot_be_recovered_from_outputs(self) -> None:
        """URL 编码的已登记密钥无法从输出中还原。"""
        secret = "synthetic/probe+value-42"
        encoded = quote(secret, safe="")
        samples = [
            ("/api/v1/resource/" + encoded, secret),
            ("/api/v1/resource?echo=" + encoded, secret),
            ("/api/v1/resource#echo=" + encoded, secret),
            ("/api/v1/resource?echo=" + quote_plus("synthetic value"), "synthetic value"),
            ("/api/v1/resource/" + quote(encoded, safe=""), secret),
            ("/api/v1/resource/" + quote("合成/秘密", safe=""), "合成/秘密"),
        ]
        for index, (url, registered) in enumerate(samples):
            with self.subTest(index=index):
                value = {"url": url, "issue": Issue("DIFF", url, actual=url),
                         "error": ValueError(url), "key": {url: None}}
                projected, issues = safe_projection(value, {registered})
                self.assertTrue(issues)
                text = canonical_bytes([projected, [asdict(issue) for issue in issues]]).decode()
                for _ in range(3):
                    text = unquote_plus(text)
                    self.assertNotIn(registered, text)
                with tempfile.TemporaryDirectory() as directory:
                    output = Path(directory) / "encoded.json"
                    self.assertTrue(safe_write_json(output, value, {registered}, exclusive=True))
                    text = output.read_text()
                    for _ in range(3):
                        text = unquote_plus(text)
                        self.assertNotIn(registered, text)
        plain = {"url": "/api/v1/resource?echo=normal%20value", "text": "保留 + %20"}
        self.assertEqual(safe_projection(plain, {secret}), (plain, []))

    def test_url_decoding_is_bounded_and_literal_plus_is_preserved(self) -> None:
        """URL 解码有界，且字面加号被保留。"""
        registered = "synthetic value"
        for url in ("/api/v1/synthetic+value", "/api/v1/resource?echo=synthetic%2Bvalue"):
            self.assertEqual(safe_projection(url, {registered}), (url, []))
        encoded = "synthetic/value"
        for _ in range(4):
            encoded = quote(encoded, safe="")
        with self.assertRaisesRegex(ToolError, "^URL_ENCODING_LIMIT$"):
            safe_projection("/api/v1/resource/" + encoded, {"synthetic/value"})


if __name__ == "__main__":
    unittest.main()
