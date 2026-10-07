"""有界同源 HTTP 执行与上传组装的公开接口测试；只使用标准库与回环服务。

所有 HTTP 服务都由本测试进程在回环地址上临时创建；不访问外网、不读取 .env、
不使用真实业务令牌。授权头只用测试字面量，并断言它不会离开同源请求。
"""

import errno
import os
import socket
import socketserver
import tempfile
import threading
import time
import unittest
from dataclasses import fields
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from unittest.mock import patch

from tools.migration_parity import transport
from tools.migration_parity.model import Limits, ToolError
from tools.migration_parity.tests.support import serve
from tools.migration_parity.transport import checked_url, send

ORIGIN = "http://127.0.0.1:18000"
TOKEN = "Bearer synthetic-loopback-token"


def request(method="GET", path="/api/v1/health", query=None, headers=None, **extra):
    """按格式版本 1 的字段名组装请求；body 只在调用方显式给出时存在。"""
    value = {
        "method": method,
        "path": path,
        "query": {} if query is None else query,
        "headers": {} if headers is None else headers,
        "identity": "none",
    }
    value.update(extra)
    return value


def upload(path, **overrides):
    """组装单文件 multipart 上传请求。"""
    entry = {
        "field": "file",
        "path": path,
        "filename": "sample.pdf",
        "content_type": "application/pdf",
    }
    entry.update(overrides)
    return request(
        method="POST",
        path="/api/v1/imports/file",
        body={"multipart": {"fields": {}, "files": [entry]}},
    )


def _failure(call, *args, **kwargs):
    """执行一次调用并要求抛出 ToolError；返回该异常以便断言稳定代码。"""
    try:
        call(*args, **kwargs)
    except ToolError as error:
        return error
    raise AssertionError("预期 ToolError，实际成功返回")


class _Handler(BaseHTTPRequestHandler):
    """静默日志的测试处理器基类。

    处理器只在客户端中止时吞掉 OSError；其他异常仍然暴露，避免把测试缺陷
    伪装成通过。默认 protocol_version 为 HTTP/1.0，因此每次响应后服务端都会
    关闭连接，无 Content-Length 的响应也能以 EOF 结束。
    """

    def log_message(self, format, *args):
        """静默 HTTP 处理器的默认日志。"""
        return None


class _IPv6Server(ThreadingHTTPServer):
    """IPv6 回环临时服务；不查反向 DNS，也不使用 getfqdn 触发解析。"""

    address_family = socket.AF_INET6

    def server_bind(self):
        """把 IPv6 回环测试服务器绑定到 ::1。"""
        socketserver.TCPServer.server_bind(self)
        self.server_name = "::1"
        self.server_port = self.server_address[1]


class SimpleHandler(_Handler):
    """记录请求并按类属性作答，用于状态码、请求行、头与 body 断言。"""

    calls = 0
    status = 200
    body = b'{"status":"ok"}'
    content_type = "application/json"
    last = {}

    @classmethod
    def reset(cls):
        """清空记录的请求。"""
        cls.calls = 0
        cls.status = 200
        cls.body = b'{"status":"ok"}'
        cls.content_type = "application/json"
        cls.last = {}

    def _read_body(self):
        length = self.headers.get("Content-Length")
        if not length:
            return b""
        try:
            return self.rfile.read(int(length))
        except (OSError, ValueError):
            return b""

    def _handle(self):
        type(self).calls += 1
        type(self).last = {
            "path": self.path,
            "requestline": self.requestline,
            "pairs": [(name.lower(), value) for name, value in self.headers.items()],
            "body": self._read_body(),
        }
        payload = type(self).body
        try:
            self.send_response(type(self).status)
            self.send_header("Content-Type", type(self).content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        except OSError:
            return None

    do_GET = _handle
    do_HEAD = _handle
    do_POST = _handle
    do_PUT = _handle
    do_PATCH = _handle
    do_DELETE = _handle
    do_OPTIONS = _handle


class EchoHandler(_Handler):
    """把请求体原样回显到响应体，并回报收到的关键请求头。"""

    calls = 0
    last = {}

    def do_POST(self):
        """回显收到的请求体。"""
        type(self).calls += 1
        length = self.headers.get("Content-Length", "")
        try:
            body = self.rfile.read(int(length)) if length else b""
        except (OSError, ValueError):
            return None
        type(self).last = {
            "path": self.path,
            "content_type": self.headers.get("Content-Type", ""),
            "content_length": length,
            "body": body,
        }
        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("X-Echo-Content-Type", self.headers.get("Content-Type", ""))
            self.send_header("X-Echo-Content-Length", length)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except OSError:
            return None


class RedirectHandler(_Handler):
    """只回 302；Location 指向同源之外的地址。"""

    calls = 0
    location = "http://127.0.0.1:1/steal"
    credentials = []

    def do_GET(self):
        """返回 302 重定向。"""
        type(self).calls += 1
        type(self).credentials.append(self.headers.get_all("Authorization"))
        try:
            self.send_response(302)
            self.send_header("Location", type(self).location)
            self.send_header("Content-Length", "0")
            self.end_headers()
        except OSError:
            return None


class StealHandler(_Handler):
    """用来证明没有第二个请求被转发过来的接收端。"""

    calls = 0
    seen = []

    def do_GET(self):
        """返回被重定向到的响应，用于验证不跟随跳转。"""
        type(self).calls += 1
        type(self).seen.append(self.path)
        try:
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"no")
        except OSError:
            return None


class BoundedHandler(_Handler):
    """响应声明 100 字节；slow 时每 20 毫秒只发 1 字节。"""

    calls = 0
    slow = False

    def do_POST(self):
        """读取有限长度的请求体后应答。"""
        type(self).calls += 1
        try:
            self.send_response(200)
            self.send_header("Content-Length", "100")
            self.end_headers()
            if type(self).slow:
                for _ in range(100):
                    self.wfile.write(b"x")
                    self.wfile.flush()
                    time.sleep(0.02)
            else:
                self.wfile.write(b"x" * 100)
        except OSError:
            return None


class SlowHeaderHandler(_Handler):
    """状态行与部分响应头之后就停住，制造慢头部。"""

    calls = 0

    def do_POST(self):
        """缓慢发送响应头，用于超时测试。"""
        type(self).calls += 1
        try:
            self.wfile.write(b"HTTP/1.1 200 OK\r\nContent-Length: 4\r\n")
            self.wfile.flush()
            time.sleep(2)
            self.wfile.write(b"Date: Thu, 01 Jan 1970 00:00:00 GMT\r\n\r\nbody")
            self.wfile.flush()
        except OSError:
            return None


class TruncatedHandler(_Handler):
    """声明 100 字节但只发 50 字节就关闭连接。"""

    calls = 0

    def do_POST(self):
        """返回长度与声明不符的响应体。"""
        type(self).calls += 1
        try:
            self.send_response(200)
            self.send_header("Content-Length", "100")
            self.end_headers()
            self.wfile.write(b"x" * 50)
            self.wfile.flush()
        except OSError:
            return None


class ChunkedHandler(_Handler):
    """以 chunked 方式持续发送超过响应上限的字节。"""

    calls = 0

    def do_GET(self):
        """以 chunked 编码返回响应。"""
        type(self).calls += 1
        try:
            self.send_response(200)
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            for _ in range(20):
                self.wfile.write(b"10\r\n" + b"y" * 16 + b"\r\n")
                self.wfile.flush()
            self.wfile.write(b"0\r\n\r\n")
        except OSError:
            return None


class ConflictHandler(_Handler):
    """按 mode 制造重复/矛盾/不支持的响应帧。"""

    calls = 0
    mode = ""

    def do_GET(self):
        """返回内容长度冲突的响应。"""
        type(self).calls += 1
        mode = type(self).mode
        try:
            self.send_response(200)
            if mode == "duplicate-same":
                self.send_header("Content-Length", "5")
                self.send_header("Content-Length", "5")
            elif mode == "duplicate-different":
                self.send_header("Content-Length", "5")
                self.send_header("Content-Length", "6")
            elif mode == "transfer-and-length":
                self.send_header("Transfer-Encoding", "chunked")
                self.send_header("Content-Length", "5")
            elif mode == "transfer-unsupported":
                self.send_header("Transfer-Encoding", "gzip")
            elif mode == "content-encoding":
                self.send_header("Content-Encoding", "gzip")
                self.send_header("Content-Length", "5")
            elif mode == "bad-length":
                self.send_header("Content-Length", "five")
            self.end_headers()
            if mode in ("duplicate-same", "duplicate-different", "content-encoding"):
                self.wfile.write(b"abcde")
        except OSError:
            return None

    do_POST = do_GET


class NoBodyHandler(_Handler):
    """HEAD 与 204 都声明 Content-Length 却不发响应体。"""

    calls = 0

    def do_HEAD(self):
        """HEAD 请求只返回头部。"""
        type(self).calls += 1
        try:
            self.send_response(200)
            self.send_header("Content-Length", "10")
            self.end_headers()
        except OSError:
            return None

    def do_GET(self):
        """GET 返回空响应体。"""
        type(self).calls += 1
        try:
            self.send_response(204)
            self.send_header("Content-Length", "5")
            self.end_headers()
        except OSError:
            return None


class ClosingHandler(_Handler):
    """HTTP/1.1 且声明 Connection: close，使客户端连接对象的 sock 变为 None。"""

    protocol_version = "HTTP/1.1"
    calls = 0
    closed = threading.Event()

    def do_GET(self):
        """返回响应后立即关闭连接。"""
        type(self).calls += 1
        try:
            self.send_response(200)
            self.send_header("Connection", "close")
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")
            self.wfile.flush()
            if self.rfile.read(1) == b"":
                type(self).closed.set()
        except OSError:
            type(self).closed.set()


class KeepAliveHandler(_Handler):
    """HTTP/1.1 保持连接，响应后等待客户端关闭以证明传输层主动收尾。"""

    protocol_version = "HTTP/1.1"
    calls = 0
    closed = threading.Event()

    def do_GET(self):
        """保持连接并连续应答两次。"""
        type(self).calls += 1
        try:
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")
            self.wfile.flush()
            if self.rfile.read(1) == b"":
                type(self).closed.set()
        except OSError:
            type(self).closed.set()


class SlowBodyClosedHandler(_Handler):
    """Connection: close 的慢响应；记录客户端是否真的中止了连接。"""

    protocol_version = "HTTP/1.1"
    calls = 0
    aborted = threading.Event()

    def do_POST(self):
        """先发响应头再关闭连接，模拟中途断开。"""
        type(self).calls += 1
        try:
            self.send_response(200)
            self.send_header("Connection", "close")
            self.send_header("Content-Length", "100")
            self.end_headers()
            for _ in range(200):
                self.wfile.write(b"x")
                self.wfile.flush()
                time.sleep(0.005)
        except OSError:
            type(self).aborted.set()
            return None
        try:
            if self.rfile.read(1) == b"":
                type(self).aborted.set()
        except OSError:
            type(self).aborted.set()


class UrlTests(unittest.TestCase):
    """origin 与路径边界：发送之前就必须失败。"""

    def test_origin_escape_rejected(self):
        """越出 origin 的 URL 被拒绝。"""
        for path in ["https://evil.example/api/v1/x", "//evil.example/api/v1/x",
                     "/api/v1/../secret", "/api/v1/%2e%2e/secret"]:
            with self.subTest(path=path), self.assertRaises(ToolError) as caught:
                checked_url("http://127.0.0.1:18000", path, {})
            self.assertEqual(caught.exception.code, "INVALID_REQUEST_PATH")

    def test_origin_boundaries(self):
        """origin 边界（端口、路径）被严格界定。"""
        for origin in ["https://evil.example", "http://evil.example:8000",
                       "http://localhost:8000", "http://127.0.0.1",
                       "http://127.0.0.1:0", "http://127.0.0.1:65536",
                       "http://127.0.0.1:8000/", "http://127.0.0.1:8000/api/v1",
                       "http://user:pass@127.0.0.1:8000", "http://127.0.0.1:8000?x=1",
                       "http://127.0.0.1:8000#f", "ftp://127.0.0.1:8000",
                       "127.0.0.1:8000", "http://[::2]:8000",
                       "http://0.0.0.0:8000", "http://169.254.169.254:80"]:
            with self.subTest(origin=origin), self.assertRaises(ToolError) as caught:
                checked_url(origin, "/api/v1/health", {})
            self.assertEqual(caught.exception.code, "INVALID_ORIGIN")

    def test_loopback_origins_and_encoded_segments_are_kept(self):
        """回环 origin 与编码片段被保留。"""
        self.assertEqual(checked_url(ORIGIN, "/api/v1/health", {}),
                         "http://127.0.0.1:18000/api/v1/health")
        self.assertEqual(checked_url("http://[::1]:18000", "/api/v1/health", {}),
                         "http://[::1]:18000/api/v1/health")
        self.assertEqual(checked_url(ORIGIN, "/api/v1/papers/a%20b/%E4%B8%AD", {}),
                         "http://127.0.0.1:18000/api/v1/papers/a%20b/%E4%B8%AD")
        self.assertEqual(checked_url(ORIGIN, "/api/v1/", {}),
                         "http://127.0.0.1:18000/api/v1/")

    def test_path_boundaries(self):
        """路径边界与非法字符被拒绝。"""
        for path in ["", "/api", "/api/v1x", "/api/v1x/a", "api/v1/x", "/API/v1/x",
                     "/api/v1/x?y=1", "/api/v1/x#f", "/api/v1/.", "/api/v1/..",
                     "/api/v1/%2E%2E", "/api/v1/a%2Fb", "/api/v1/%5c",
                     "/api/v1/a\\b", "/api/v1/%00", "/api/v1/a\nb", "/api/v1/%zz",
                     "http://127.0.0.1:18000/api/v1/x"]:
            with self.subTest(path=path), self.assertRaises(ToolError) as caught:
                checked_url(ORIGIN, path, {})
            self.assertEqual(caught.exception.code, "INVALID_REQUEST_PATH")

    def test_query_is_urlencoded(self):
        """查询参数被正确 URL 编码。"""
        self.assertEqual(checked_url(ORIGIN, "/api/v1/papers", {"page": 2, "q": "a b"}),
                         "http://127.0.0.1:18000/api/v1/papers?page=2&q=a+b")
        self.assertEqual(checked_url(ORIGIN, "/api/v1/papers", {"tag": ["x", "y"]}),
                         "http://127.0.0.1:18000/api/v1/papers?tag=x&tag=y")
        self.assertEqual(checked_url(ORIGIN, "/api/v1/papers",
                                     {"n": Decimal("1.50"), "flag": True, "empty": None}),
                         "http://127.0.0.1:18000/api/v1/papers?n=1.5&flag=true&empty=null")

    def test_query_rejects_unknown_values(self):
        """查询中的未知取值被拒绝。"""
        for query in [{"a": {"$var": "id"}}, {"a": {}}, {"a": []}, {"a": ["x", {}]},
                      {"": "x"}, {1: "x"}]:
            with self.subTest(query=query), self.assertRaises(ToolError) as caught:
                checked_url(ORIGIN, "/api/v1/health", query)
            self.assertIn(caught.exception.code, {"INVALID_QUERY", "UNRESOLVED_VARIABLE"})


class InputBoundaryTests(unittest.TestCase):
    """请求与限额校验：拒绝时一个请求也不能发出。"""

    def test_request_rejections_happen_before_sending(self):
        """非法请求在发送之前就被拒绝。"""
        cases = [
            ("escape_path", request(path="/api/v1/../secret"), {}),
            ("absolute_path", request(path="https://evil.example/api/v1/x"), {}),
            ("unknown_method", request(method="TRACE"), {}),
            ("host_header", request(headers={"Host": "evil.example"}), {}),
            ("content_length", request(headers={"Content-Length": "10"}), {}),
            ("transfer_encoding", request(headers={"Transfer-Encoding": "chunked"}), {}),
            ("connection", request(headers={"Connection": "keep-alive"}), {}),
            ("case_authorization", request(headers={"Authorization": TOKEN}), {}),
            ("accept_encoding", request(headers={"Accept-Encoding": "gzip"}), {}),
            ("trusted_accept_encoding", request(), {"Accept-Encoding": "gzip"}),
            ("header_crlf", request(headers={"X-Test": "a\r\nX-Injected: 1"}), {}),
            ("header_duplicate", request(headers={"Accept": "a", "accept": "b"}), {}),
            ("unknown_body", request(method="POST", body={"raw": "x"}), {}),
            ("unresolved_json",
             request(method="POST", body={"json": {"id": {"$var": "paper_id"}}}), {}),
            ("unresolved_query", request(query={"id": {"$var": "paper_id"}}), {}),
            ("trusted_duplicate", request(headers={"Accept": "a"}), {"accept": "b"}),
            ("trusted_host", request(), {"Host": "evil.example"}),
            ("trusted_content_length", request(), {"Content-Length": "10"}),
            ("trusted_transfer_encoding", request(), {"Transfer-Encoding": "chunked"}),
            ("trusted_connection", request(), {"Connection": "close"}),
            ("trusted_crlf", request(), {"Authorization": "Bearer a\r\nX: 1"}),
            ("trusted_not_string", request(), {"Accept": 1}),
            ("body_content_type",
             request(method="POST", body={"json": {"x": 1}}, headers={"Content-Type": "text/plain"}),
             {}),
            ("trusted_content_type",
             request(method="POST", body={"json": {"x": 1}}),
             {"Content-Type": "application/json"}),
            ("empty_array_query", request(query={"tag": []}), {}),
            ("body_two_kinds",
             request(method="POST", body={"json": {"x": 1}, "form": {"x": "1"}}), {}),
        ]
        SimpleHandler.reset()
        with serve(SimpleHandler) as origin, tempfile.TemporaryDirectory() as directory:
            for label, value, trusted in cases:
                with self.subTest(case=label), self.assertRaises(ToolError):
                    send(origin, value, headers=trusted, fixture_root=Path(directory),
                         limits=Limits())
        self.assertEqual(SimpleHandler.calls, 0)

    def test_invalid_limits(self):
        """非法的限额配置被拒绝。"""
        for limits in [Limits(timeout_s=0), Limits(timeout_s=-1),
                       Limits(timeout_s=float("nan")), Limits(timeout_s=float("inf")),
                       Limits(timeout_s=True), Limits(timeout_s=Decimal("1")),
                       Limits(max_request_bytes=0), Limits(max_response_bytes=-1),
                       Limits(max_response_bytes=True), Limits(max_request_bytes=1.5), None]:
            with self.subTest(limits=limits), self.assertRaises(ToolError) as caught:
                send(ORIGIN, request(), headers={}, fixture_root=Path("/nonexistent"),
                     limits=limits)
            self.assertEqual(caught.exception.code, "INVALID_LIMITS")

    def test_error_message_only_carries_the_code(self):
        """错误消息只携带稳定代码。"""
        with self.assertRaises(ToolError) as caught:
            send(ORIGIN, request(path="/api/v1/%2e%2e/secret"), headers={},
                 fixture_root=Path("/nonexistent"), limits=Limits())
        self.assertEqual(str(caught.exception), "INVALID_REQUEST_PATH")
        self.assertIsNone(caught.exception.__cause__)


class PreflightReviewTests(unittest.TestCase):
    """发送前预检的评审回归。"""
    def test_invalid_values_return_stable_errors_without_sending(self):
        """非法取值返回稳定错误且不发送。"""
        recursive = []
        recursive.append(recursive)
        cases = [
            (request(query={"q": "\ud800"}), Limits(), "INVALID_REQUEST"),
            (request(method="POST", body={"form": {"q": "\ud800"}}), Limits(), "INVALID_REQUEST"),
            (upload("x", filename="\ud800"), Limits(), "INVALID_REQUEST"),
            (request(), Limits(timeout_s=10 ** 400), "INVALID_LIMITS"),
            (request(method="POST", body={"json": recursive}), Limits(), "JSON_DEPTH_LIMIT"),
        ]
        SimpleHandler.reset()
        with tempfile.TemporaryDirectory() as directory, serve(SimpleHandler) as origin:
            for index, (value, limits, code) in enumerate(cases):
                with self.subTest(index=index):
                    with self.assertRaises(ToolError) as caught:
                        send(origin, value, headers={}, fixture_root=Path(directory), limits=limits)
                    self.assertEqual(str(caught.exception), code)
                    self.assertIsNone(caught.exception.__cause__)
        self.assertEqual(SimpleHandler.calls, 0)

    def test_fixture_read_failure_is_safe_and_closes_descriptors(self):
        """夹具读取失败时安全，并关闭文件描述符。"""
        SimpleHandler.reset()
        descriptors = []
        real_open = os.open

        def track_open(*args, **kwargs):
            descriptor = real_open(*args, **kwargs)
            descriptors.append(descriptor)
            return descriptor

        with tempfile.TemporaryDirectory() as directory, serve(SimpleHandler) as origin:
            root = Path(directory)
            (root / "file.bin").write_bytes(b"inside")
            with (patch.object(transport.os, "open", side_effect=track_open),
                  patch.object(transport.os, "read", side_effect=OSError(errno.EIO, "synthetic-read-error"))):
                with self.assertRaises(ToolError) as caught:
                    send(origin, upload("file.bin"), headers={}, fixture_root=root, limits=Limits())
            self.assertEqual(str(caught.exception), "FIXTURE_READ_FAILED")
            self.assertIsNone(caught.exception.__cause__)
            self.assertTrue(descriptors)
            for descriptor in descriptors:
                with self.assertRaises(OSError):
                    os.fstat(descriptor)
        self.assertEqual(SimpleHandler.calls, 0)


class ConnectionReviewTests(unittest.TestCase):
    """连接预算与套接字回收的评审回归。"""
    def test_https_does_not_connect_after_context_exhausts_budget(self):
        """预算耗尽后 HTTPS 不再发起连接。"""
        context = transport.ssl.create_default_context()

        def delayed_context():
            time.sleep(0.15)
            return context

        with socket.socket() as listener, tempfile.TemporaryDirectory() as directory:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            listener.settimeout(0.05)
            origin = f"https://127.0.0.1:{listener.getsockname()[1]}"
            with patch.object(transport.ssl, "create_default_context", side_effect=delayed_context):
                with self.assertRaises(ToolError) as caught:
                    send(origin, request(), headers={}, fixture_root=Path(directory), limits=Limits(timeout_s=0.05))
            self.assertEqual(caught.exception.code, "HTTP_DEADLINE")
            connected = False
            try:
                peer, _ = listener.accept()
            except TimeoutError:
                pass
            else:
                connected = True
                peer.close()
            self.assertFalse(connected, "预算耗尽后不得再建立 TCP 连接")

    def test_partial_connect_failure_closes_owned_socket(self):
        """部分连接失败时关闭已持有的套接字。"""
        sockets = []
        real_setsockopt = socket.socket.setsockopt

        def fail_after_tcp(sock, level, option, value):
            if (level, option) == (socket.IPPROTO_TCP, socket.TCP_NODELAY):
                sockets.append(sock)
                raise OSError(errno.EIO, "synthetic-socket-option-error")
            return real_setsockopt(sock, level, option, value)

        with serve(SimpleHandler) as origin, tempfile.TemporaryDirectory() as directory:
            try:
                with patch.object(socket.socket, "setsockopt", new=fail_after_tcp):
                    with self.assertRaises(ToolError) as caught:
                        send(origin, request(), headers={}, fixture_root=Path(directory), limits=Limits())
                self.assertEqual(str(caught.exception), "HTTP_CONNECTION_FAILED")
                self.assertEqual(len(sockets), 1)
                self.assertEqual(sockets[0].fileno(), -1)
            finally:
                for sock in sockets:
                    sock.close()


class FixtureRaceTests(unittest.TestCase):
    """确定性替换真实文件系统对象，不伪造读取内容或 stat 结果。"""

    def test_root_symlink_is_rejected_before_send(self):
        """夹具根为符号链接时在发送前拒绝。"""
        SimpleHandler.reset()
        with tempfile.TemporaryDirectory() as directory, serve(SimpleHandler) as origin:
            base = Path(directory)
            (base / "actual").mkdir()
            (base / "actual/file.bin").write_bytes(b"inside")
            (base / "linked").symlink_to(base / "actual", target_is_directory=True)
            with self.assertRaises(ToolError):
                send(origin, upload("file.bin"), headers={}, fixture_root=base / "linked", limits=Limits())
        self.assertEqual(SimpleHandler.calls, 0)

    def test_directory_replaced_before_open_cannot_escape(self):
        """目录在打开前被替换也无法逃逸。"""
        SimpleHandler.reset()
        with tempfile.TemporaryDirectory() as directory, serve(SimpleHandler) as origin:
            root, outside = Path(directory) / "fixtures", Path(directory) / "outside"
            (root / "nested").mkdir(parents=True)
            outside.mkdir()
            (root / "nested/file.bin").write_bytes(b"inside")
            (outside / "file.bin").write_bytes(b"outside")
            real_open = os.open
            replaced = False

            def replace_before_open(path, flags, *args, **kwargs):
                nonlocal replaced
                if not replaced and Path(path).name in ("nested", "file.bin"):
                    replaced = True
                    (root / "nested").rename(root / "moved")
                    (root / "nested").symlink_to(outside, target_is_directory=True)
                return real_open(path, flags, *args, **kwargs)

            with patch.object(transport.os, "open", side_effect=replace_before_open):
                with self.assertRaises(ToolError):
                    send(origin, upload("nested/file.bin"), headers={}, fixture_root=root, limits=Limits())
            self.assertTrue(replaced)
        self.assertEqual(SimpleHandler.calls, 0)

    def test_fifo_replacement_cannot_block_open(self):
        """夹具被换成 FIFO 时不会阻塞打开。"""
        SimpleHandler.reset()
        with tempfile.TemporaryDirectory() as directory, serve(SimpleHandler) as origin:
            root = Path(directory)
            victim = root / "file.bin"
            victim.write_bytes(b"inside")
            entered = threading.Event()
            result = []
            real_open = os.open

            def replace_before_open(path, flags, *args, **kwargs):
                if Path(path).name == "file.bin":
                    victim.unlink()
                    os.mkfifo(victim)
                    entered.set()
                return real_open(path, flags, *args, **kwargs)

            def call():
                try:
                    send(origin, upload("file.bin"), headers={}, fixture_root=root, limits=Limits(timeout_s=0.05))
                except Exception as error:
                    result.append(type(error).__name__ + ":" + getattr(error, "code", "UNEXPECTED"))

            with patch.object(transport.os, "open", side_effect=replace_before_open):
                worker = threading.Thread(target=call, daemon=True)
                worker.start()
                try:
                    self.assertTrue(entered.wait(1))
                    worker.join(0.3)
                    blocked = worker.is_alive()
                finally:
                    if worker.is_alive():
                        writer = real_open(victim, os.O_RDWR | os.O_NONBLOCK)
                        os.close(writer)
                    worker.join(1)
                    self.assertFalse(worker.is_alive())
            self.assertFalse(blocked, "FIFO 打开不能等待写端")
            self.assertEqual(result, ["ToolError:INVALID_FIXTURE_FILE"])
        self.assertEqual(SimpleHandler.calls, 0)


class FixtureTests(unittest.TestCase):
    """上传文件必须是有界的常规文件且留在 fixture_root 内。"""

    def test_fixture_rejections_happen_before_sending(self):
        """夹具非法时在发送之前拒绝。"""
        SimpleHandler.reset()
        with tempfile.TemporaryDirectory() as outer, serve(SimpleHandler) as origin:
            root = Path(outer) / "fixtures"
            (root / "papers").mkdir(parents=True)
            (root / "papers" / "sample.pdf").write_bytes(b"%PDF-1.4 synthetic\n")
            outside = Path(outer) / "outside.pdf"
            outside.write_bytes(b"outside")
            (root / "link.pdf").symlink_to(outside)
            (root / "papers" / "dirlink").symlink_to(Path(outer), target_is_directory=True)
            cases = [
                ("escape", upload("../outside.pdf")),
                ("absolute", upload(str(outside))),
                ("symlink_file", upload("link.pdf")),
                ("symlink_directory", upload("papers/dirlink/outside.pdf")),
                ("missing", upload("papers/missing.pdf")),
                ("control", upload("papers/sa\x00mple.pdf")),
                ("backslash", upload("papers\\sample.pdf")),
                ("empty", upload("")),
                ("directory", upload("papers")),
                ("crlf_filename", upload("papers/sample.pdf", filename="a\r\nX: 1")),
                ("crlf_mime", upload("papers/sample.pdf", content_type="application/pdf\r\nX: 1")),
                ("crlf_field", upload("papers/sample.pdf", field="f\r\nX: 1")),
                ("bad_mime", upload("papers/sample.pdf", content_type="application")),
            ]
            for label, value in cases:
                with self.subTest(case=label), self.assertRaises(ToolError):
                    send(origin, value, headers={}, fixture_root=root, limits=Limits())
        self.assertEqual(SimpleHandler.calls, 0)

    def test_fifo_is_rejected_without_blocking(self):
        """FIFO 夹具被拒绝且不阻塞。"""
        if not hasattr(os, "mkfifo"):
            self.skipTest("平台不支持 mkfifo")
        SimpleHandler.reset()
        with tempfile.TemporaryDirectory() as outer, serve(SimpleHandler) as origin:
            root = Path(outer) / "fixtures"
            root.mkdir()
            os.mkfifo(root / "pipe.bin")
            started = time.monotonic()
            with self.assertRaises(ToolError) as caught:
                send(origin, upload("pipe.bin"), headers={}, fixture_root=root,
                     limits=Limits())
            self.assertEqual(caught.exception.code, "INVALID_FIXTURE_FILE")
            self.assertLess(time.monotonic() - started, 1)
        self.assertEqual(SimpleHandler.calls, 0)

    def test_oversized_upload_fails_before_sending(self):
        """超大上传在发送之前失败。"""
        SimpleHandler.reset()
        with tempfile.TemporaryDirectory() as outer, serve(SimpleHandler) as origin:
            root = Path(outer) / "fixtures"
            root.mkdir()
            (root / "big.bin").write_bytes(b"x" * 64)
            with self.assertRaises(ToolError) as caught:
                send(origin, upload("big.bin"), headers={}, fixture_root=root,
                     limits=Limits(max_request_bytes=32))
            self.assertEqual(caught.exception.code, "HTTP_REQUEST_LIMIT")
        self.assertEqual(SimpleHandler.calls, 0)

class HttpExecutionTests(unittest.TestCase):
    """真实回环服务上的请求/响应行为。"""

    def setUp(self):
        """准备回环服务与执行环境。"""
        SimpleHandler.reset()
        EchoHandler.calls = 0
        EchoHandler.last = {}
        ClosingHandler.calls = 0
        ClosingHandler.closed = threading.Event()
        KeepAliveHandler.calls = 0
        KeepAliveHandler.closed = threading.Event()

    def test_redirect_is_not_followed(self):
        """不跟随重定向。"""
        RedirectHandler.calls = 0
        RedirectHandler.credentials = []
        with serve(RedirectHandler) as origin, tempfile.TemporaryDirectory() as directory:
            response = send(origin, request(), headers={}, fixture_root=Path(directory),
                            limits=Limits())
        self.assertEqual(response.status, 302)
        self.assertEqual(RedirectHandler.calls, 1)

    def test_redirect_does_not_forward_credentials(self):
        """重定向时不转发凭据。"""
        RedirectHandler.calls = 0
        RedirectHandler.credentials = []
        StealHandler.calls = 0
        StealHandler.seen = []
        with serve(StealHandler) as steal, serve(RedirectHandler) as origin, \
                tempfile.TemporaryDirectory() as directory:
            RedirectHandler.location = f"{steal}/steal"
            response = send(origin, request(), headers={"Authorization": TOKEN},
                            fixture_root=Path(directory), limits=Limits())
            self.assertEqual(response.status, 302)
            self.assertEqual(StealHandler.calls, 0)
        self.assertEqual(StealHandler.seen, [])
        self.assertEqual(RedirectHandler.credentials, [[TOKEN]])
        self.assertEqual(response.body, b"")
        self.assertEqual([name for name in response.headers if "auth" in name.lower()], [])
        self.assertEqual([field.name for field in fields(response)],
                         ["status", "headers", "body"])

    def test_query_becomes_origin_form_request_target(self):
        """查询参数转为 origin-form 请求目标。"""
        with serve(SimpleHandler) as origin, tempfile.TemporaryDirectory() as directory:
            response = send(origin, request(path="/api/v1/papers",
                                            query={"page": 2, "q": "a b"}),
                            headers={}, fixture_root=Path(directory), limits=Limits())
        self.assertEqual(response.status, 200)
        self.assertEqual(SimpleHandler.last["requestline"],
                         "GET /api/v1/papers?page=2&q=a+b HTTP/1.1")
        self.assertEqual(SimpleHandler.last["path"], "/api/v1/papers?page=2&q=a+b")

    def test_missing_body_semantics(self):
        """缺失请求体的语义按方法区分。"""
        with serve(SimpleHandler) as origin, tempfile.TemporaryDirectory() as directory:
            get = send(origin, request(), headers={}, fixture_root=Path(directory),
                       limits=Limits())
            get_headers = dict(SimpleHandler.last["pairs"])
            post = send(origin, request(method="POST"), headers={},
                        fixture_root=Path(directory), limits=Limits())
            post_headers = dict(SimpleHandler.last["pairs"])
        self.assertEqual(get.status, 200)
        self.assertNotIn("content-length", get_headers)
        self.assertNotIn("transfer-encoding", get_headers)
        self.assertEqual(get_headers["host"], origin.split("://", 1)[1])
        self.assertEqual(post.status, 200)
        self.assertEqual(post_headers["content-length"], "0")
        self.assertNotIn("transfer-encoding", post_headers)

    def test_head_and_204_have_no_body(self):
        """HEAD 与 204 响应没有响应体。"""
        NoBodyHandler.calls = 0
        with serve(NoBodyHandler) as origin, tempfile.TemporaryDirectory() as directory:
            started = time.monotonic()
            head = send(origin, request(method="HEAD"), headers={},
                        fixture_root=Path(directory), limits=Limits(timeout_s=2.0))
            head_elapsed = time.monotonic() - started
            empty = send(origin, request(path="/api/v1/empty"), headers={},
                         fixture_root=Path(directory), limits=Limits(timeout_s=2.0))
        self.assertEqual((head.status, head.body), (200, b""))
        self.assertEqual((empty.status, empty.body), (204, b""))
        self.assertLess(head_elapsed, 1)
        self.assertEqual(NoBodyHandler.calls, 2)

    def test_status_401_is_returned_normally(self):
        """401 状态按普通响应返回。"""
        SimpleHandler.status = 401
        SimpleHandler.body = b'{"detail":"unauthorized"}'
        with serve(SimpleHandler) as origin, tempfile.TemporaryDirectory() as directory:
            response = send(origin, request(), headers={"Authorization": TOKEN},
                            fixture_root=Path(directory), limits=Limits())
            pairs = SimpleHandler.last["pairs"]
        self.assertEqual(response.status, 401)
        self.assertEqual(response.body, b'{"detail":"unauthorized"}')
        self.assertEqual([value for name, value in pairs if name == "authorization"], [TOKEN])
        self.assertEqual(SimpleHandler.calls, 1)
        self.assertEqual(
            {name.lower(): value for name, value in response.headers.items()}["content-type"],
            "application/json")

    def test_json_and_form_bodies_are_sent_verbatim(self):
        """JSON 与表单体原样发送。"""
        with serve(EchoHandler) as origin, tempfile.TemporaryDirectory() as directory:
            expected_json = b'{"a":1.5,"arr":[1,"2"],"b":true,"n":null,"s":"\xe4\xb8\xad\xe6\x96\x87"}'
            json_response = send(
                origin,
                request(method="POST", path="/api/v1/papers",
                        body={"json": {"b": True, "a": Decimal("1.50"), "s": "中文",
                                       "n": None, "arr": [1, "2"]}}),
                headers={}, fixture_root=Path(directory), limits=Limits())
            json_seen = dict(EchoHandler.last)
            expected_form = b"a=1&b=x+y&c=1&c=2&d=true&e=null"
            form_response = send(
                origin,
                request(method="POST", path="/api/v1/papers",
                        body={"form": {"a": 1, "b": "x y", "c": ["1", "2"], "d": True,
                                       "e": None}}),
                headers={}, fixture_root=Path(directory), limits=Limits())
            form_seen = dict(EchoHandler.last)
        self.assertEqual(json_seen["body"], expected_json)
        self.assertEqual(json_seen["content_type"], "application/json")
        self.assertEqual(json_seen["content_length"], str(len(expected_json)))
        self.assertEqual(json_response.body, expected_json)
        self.assertEqual(dict((name, value) for name, value in json_response.headers.items())
                         ["X-Echo-Content-Length"], str(len(expected_json)))
        self.assertEqual(form_seen["body"], expected_form)
        self.assertEqual(form_seen["content_type"], "application/x-www-form-urlencoded")
        self.assertEqual(form_seen["content_length"], str(len(expected_form)))
        self.assertEqual(form_response.body, expected_form)

    def test_multipart_body_is_deterministic_and_complete(self):
        """multipart 请求体确定且完整。"""
        file_bytes = b"%PDF-1.4 synthetic fixture\n"
        with serve(EchoHandler) as origin, tempfile.TemporaryDirectory() as outer:
            root = Path(outer) / "fixtures"
            (root / "papers").mkdir(parents=True)
            (root / "papers" / "sample.pdf").write_bytes(file_bytes)
            value = request(
                method="POST", path="/api/v1/imports/file",
                body={"multipart": {
                    "fields": {"title": "synthetic", "tag": ["a", "b"]},
                    "files": [{"field": "file", "path": "papers/sample.pdf",
                               "filename": "sample.pdf", "content_type": "application/pdf"}]}})
            first = send(origin, value, headers={}, fixture_root=root, limits=Limits())
            first_seen = dict(EchoHandler.last)
            second = send(origin, value, headers={}, fixture_root=root, limits=Limits())
            second_seen = dict(EchoHandler.last)
        self.assertEqual(first.body, second.body)
        self.assertEqual(first_seen["body"], second_seen["body"])
        content_type = first_seen["content_type"]
        self.assertTrue(content_type.startswith("multipart/form-data; boundary="), content_type)
        boundary = content_type.split("boundary=", 1)[1].encode("ascii")
        self.assertNotIn(b" ", boundary)
        body = first_seen["body"]
        self.assertEqual(first_seen["content_length"], str(len(body)))
        self.assertEqual(first.body, body)
        parts = _split_multipart(body, boundary)
        self.assertEqual(
            parts,
            [
                ({"Content-Disposition": 'form-data; name="title"'}, b"synthetic"),
                ({"Content-Disposition": 'form-data; name="tag"'}, b"a"),
                ({"Content-Disposition": 'form-data; name="tag"'}, b"b"),
                ({"Content-Disposition":
                  'form-data; name="file"; filename="sample.pdf"',
                  "Content-Type": "application/pdf"}, file_bytes),
            ])

    def test_trusted_headers_are_forwarded_once(self):
        """可信头部只转发一次。"""
        with serve(SimpleHandler) as origin, tempfile.TemporaryDirectory() as directory:
            send(origin, request(headers={"Accept": "application/json",
                                          "Content-Type": "application/json"}),
                 headers={"Authorization": TOKEN, "X-Trace": "synthetic"},
                 fixture_root=Path(directory), limits=Limits())
            pairs = list(SimpleHandler.last["pairs"])
        self.assertEqual([value for name, value in pairs if name == "authorization"], [TOKEN])
        self.assertEqual([value for name, value in pairs if name == "accept"],
                         ["application/json"])
        self.assertEqual([value for name, value in pairs if name == "x-trace"], ["synthetic"])
        # 无请求体时用例可以声明 Content-Type；有请求体时由传输层决定。
        self.assertEqual([value for name, value in pairs if name == "content-type"],
                         ["application/json"])

    def test_deadline_and_limit(self):
        """截止时间与响应大小限制生效。"""
        for slow, limits in [(True, Limits(timeout_s=0.2)),
                             (False, Limits(max_response_bytes=16))]:
            BoundedHandler.calls, BoundedHandler.slow = 0, slow
            with serve(BoundedHandler) as origin, tempfile.TemporaryDirectory() as directory:
                started = time.monotonic()
                with self.assertRaises(ToolError) as caught:
                    send(origin, request(method="POST", path="/api/v1/probe",
                                         body={"json": {"x": 1}}),
                         headers={}, fixture_root=Path(directory), limits=limits)
                self.assertLess(time.monotonic() - started, 2)
            self.assertEqual(BoundedHandler.calls, 1)
            self.assertEqual(caught.exception.code,
                             "HTTP_DEADLINE" if slow else "HTTP_RESPONSE_LIMIT")

    def test_slow_header_consumes_the_same_deadline(self):
        """缓慢的响应头消耗同一份截止时间。"""
        SlowHeaderHandler.calls = 0
        with serve(SlowHeaderHandler) as origin, tempfile.TemporaryDirectory() as directory:
            started = time.monotonic()
            with self.assertRaises(ToolError) as caught:
                send(origin, request(method="POST", path="/api/v1/probe"), headers={},
                     fixture_root=Path(directory), limits=Limits(timeout_s=0.3))
            elapsed = time.monotonic() - started
        self.assertEqual(caught.exception.code, "HTTP_DEADLINE")
        self.assertLess(elapsed, 2)
        self.assertEqual(SlowHeaderHandler.calls, 1)

    def test_response_limits_conflicts_and_truncation(self):
        """响应大小限制、内容冲突与截断。"""
        cases = [
            (ConflictHandler, "duplicate-same", "HTTP_HEADER_CONFLICT"),
            (ConflictHandler, "duplicate-different", "HTTP_HEADER_CONFLICT"),
            (ConflictHandler, "transfer-and-length", "HTTP_HEADER_CONFLICT"),
            (ConflictHandler, "transfer-unsupported", "HTTP_UNSUPPORTED_ENCODING"),
            (ConflictHandler, "content-encoding", "HTTP_UNSUPPORTED_ENCODING"),
            (ConflictHandler, "bad-length", "HTTP_PROTOCOL_ERROR"),
            (TruncatedHandler, "", "HTTP_TRUNCATED"),
        ]
        for handler, mode, code in cases:
            with self.subTest(mode=mode):
                handler.calls = 0
                handler.mode = mode
                with serve(handler) as origin, tempfile.TemporaryDirectory() as directory:
                    error = _failure(send, origin, request(method="POST", path="/api/v1/probe"),
                                     headers={}, fixture_root=Path(directory),
                                     limits=Limits(timeout_s=2.0))
                self.assertEqual(error.code, code)
                self.assertEqual(handler.calls, 1)
                self.assertIsNone(error.__cause__)

    def test_chunked_response_over_limit_is_rejected(self):
        """超限的 chunked 响应被拒绝。"""
        ChunkedHandler.calls = 0
        with serve(ChunkedHandler) as origin, tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(ToolError) as caught:
                send(origin, request(), headers={}, fixture_root=Path(directory),
                     limits=Limits(max_response_bytes=32, timeout_s=2.0))
        self.assertEqual(caught.exception.code, "HTTP_RESPONSE_LIMIT")
        self.assertEqual(ChunkedHandler.calls, 1)

    def test_connection_closed_by_server_still_returns_the_body(self):
        """服务端关闭连接时，仍返回已收到的响应体。"""
        with serve(ClosingHandler) as origin, tempfile.TemporaryDirectory() as directory:
            response = send(origin, request(), headers={}, fixture_root=Path(directory),
                            limits=Limits())
            closed = ClosingHandler.closed.wait(2)
        self.assertEqual((response.status, response.body), (200, b"ok"))
        self.assertTrue(closed, "客户端没有关闭连接")
        self.assertEqual(ClosingHandler.calls, 1)

    def test_client_closes_the_connection_after_a_successful_send(self):
        """成功发送后客户端关闭连接。"""
        with serve(KeepAliveHandler) as origin, tempfile.TemporaryDirectory() as directory:
            response = send(origin, request(), headers={}, fixture_root=Path(directory),
                            limits=Limits())
            closed = KeepAliveHandler.closed.wait(2)
        self.assertEqual(response.status, 200)
        self.assertTrue(closed, "连接未在成功路径关闭")

    def test_client_aborts_the_connection_on_deadline(self):
        """超时时客户端中止连接。"""
        SlowBodyClosedHandler.calls = 0
        SlowBodyClosedHandler.aborted = threading.Event()
        with serve(SlowBodyClosedHandler) as origin, tempfile.TemporaryDirectory() as directory:
            started = time.monotonic()
            with self.assertRaises(ToolError) as caught:
                send(origin, request(method="POST", path="/api/v1/probe",
                                     body={"json": {"x": 1}}),
                     headers={}, fixture_root=Path(directory), limits=Limits(timeout_s=0.3))
            elapsed = time.monotonic() - started
            aborted = SlowBodyClosedHandler.aborted.wait(3)
        self.assertEqual(caught.exception.code, "HTTP_DEADLINE")
        self.assertLess(elapsed, 2)
        self.assertTrue(aborted, "失败的连接没有真正关闭")
        self.assertEqual(SlowBodyClosedHandler.calls, 1)

    def test_connection_failure_is_a_stable_code(self):
        """连接失败返回稳定错误码。"""
        probe = socket.socket()
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
        probe.close()
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(ToolError) as caught:
                send(f"http://127.0.0.1:{port}", request(), headers={},
                     fixture_root=Path(directory), limits=Limits(timeout_s=2.0))
        self.assertEqual(caught.exception.code, "HTTP_CONNECTION_FAILED")
        self.assertEqual(str(caught.exception), "HTTP_CONNECTION_FAILED")
        self.assertNotIn(str(port), str(caught.exception))

    def test_ipv6_loopback_origin_is_usable(self):
        """IPv6 回环 origin 可用。"""
        SimpleHandler.reset()
        try:
            server = _IPv6Server(("::1", 0), SimpleHandler)
        except OSError:
            self.skipTest("IPv6 回环不可用")
        thread = threading.Thread(target=server.serve_forever,
                                  kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        origin = f"http://[::1]:{server.server_port}"
        try:
            with tempfile.TemporaryDirectory() as directory:
                response = send(origin, request(), headers={}, fixture_root=Path(directory),
                                limits=Limits())
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)
        self.assertEqual(response.status, 200)
        self.assertEqual(SimpleHandler.last["pairs"][0][0], "host")
        self.assertEqual(SimpleHandler.calls, 1)


def _split_multipart(body, boundary):
    """独立解析 multipart body；只用于断言传输层组装的原始字节。"""
    delimiter = b"--" + boundary
    chunks = body.split(delimiter)
    if chunks[0] != b"" or chunks[-1] != b"--\r\n":
        raise AssertionError(f"multipart framing mismatch: {chunks[0]!r} / {chunks[-1]!r}")
    parts = []
    for chunk in chunks[1:-1]:
        if not chunk.startswith(b"\r\n") or not chunk.endswith(b"\r\n"):
            raise AssertionError(f"multipart part framing mismatch: {chunk[:20]!r}")
        head, separator, content = chunk[2:-2].partition(b"\r\n\r\n")
        if not separator:
            raise AssertionError("multipart part without header separator")
        headers = {}
        for line in head.split(b"\r\n"):
            name, _, value = line.partition(b": ")
            headers[name.decode("ascii")] = value.decode("utf-8")
        parts.append((headers, content))
    return parts


if __name__ == "__main__":
    unittest.main()
