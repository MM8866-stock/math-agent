"""独立用例副本与仅供工具自测的 HTTP 服务。"""

import unittest
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler
from socket import create_connection
from urllib.parse import urlsplit

from tools.migration_parity.tests.support import case_document, serve


class Handler(BaseHTTPRequestHandler):
    """只回固定 ok 的最小 HTTP 处理器，供工具自测使用。"""
    def log_message(self, format: str, *args: object) -> None:
        """吞掉默认的访问日志输出。"""
        return None

    def do_GET(self) -> None:
        """返回 200 与固定两字节响应体。"""
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")


class SupportTests(unittest.TestCase):
    """独立用例副本与本地 HTTP 服务的回归。"""
    def test_case_documents_are_independent(self) -> None:
        """每次 case_document 都返回互不影响的独立副本。"""
        first, second = case_document(), case_document()
        first["cases"][0]["expect"]["status"] = 500
        first["cases"][0]["request"]["headers"]["Accept"] = "text/plain"
        first["cases"][0]["compare"]["ignore_paths"].append({"path": "$.status"})

        for document in (second, case_document()):
            self.assertEqual(document["schema_version"], 1)
            self.assertEqual(document["contract_revision"], "smoke-v1")
            self.assertEqual(document["fixture_set"], "papers-v1")
            self.assertEqual(document["cases"][0]["expect"]["status"], 200)
            self.assertEqual(
                document["cases"][0]["request"]["headers"]["Accept"],
                "application/json",
            )
            self.assertEqual(document["cases"][0]["compare"]["ignore_paths"], [])

    def test_local_server_answers(self) -> None:
        """本地服务在回环随机端口上应答请求。"""
        with serve(Handler) as origin:
            url = urlsplit(origin)
            self.assertEqual((url.scheme, url.hostname), ("http", "127.0.0.1"))
            self.assertGreater(url.port, 0)
            connection = HTTPConnection(url.hostname, url.port, timeout=2)
            try:
                connection.request("GET", "/api/v1/health")
                with connection.getresponse() as response:
                    self.assertEqual((response.status, response.read()), (200, b"ok"))
            finally:
                connection.close()

    def test_local_server_closes_listener(self) -> None:
        """退出 with 后监听端口立即关闭。"""
        with serve(Handler) as origin:
            url = urlsplit(origin)

        with self.assertRaises(ConnectionRefusedError):
            with create_connection((url.hostname, url.port), timeout=2):
                pass

    def test_local_server_closes_listener_when_body_raises(self) -> None:
        """服务体抛异常时同样关闭监听并向外抛出。"""
        with self.assertRaisesRegex(RuntimeError, "fixture body failed"):
            with serve(Handler) as origin:
                url = urlsplit(origin)
                raise RuntimeError("fixture body failed")

        with self.assertRaises(ConnectionRefusedError):
            with create_connection((url.hostname, url.port), timeout=2):
                pass
