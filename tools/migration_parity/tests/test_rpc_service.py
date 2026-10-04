"""parity 只读 RPC 服务引导：凭据围栏与中继透明性；无 daemon、无应用依赖。"""
import asyncio
import unittest

from tools.migration_parity import rpc_service

PASSWORD = 'a' * 64
SECRET = 'b' * 64


def environ(**overrides):
    """构造合法的只读服务环境变量，可按需覆盖。"""
    values = {'DATABASE_URL_ASYNC':
              'postgresql+asyncpg://parity_java_read:' + PASSWORD + '@db:5432/questionbank_parity',
              'JWT_SECRET': SECRET}
    values.update(overrides)
    return values


class CredentialTests(unittest.TestCase):
    """服务启动前的凭据围栏回归。"""
    def test_accepts_read_only_runtime_credentials(self):
        """只读角色、同库同主机的凭据被接受。"""
        self.assertTrue(rpc_service.require_credentials(environ()))

    def test_fixed_addresses_keep_the_entry_on_loopback(self):
        """固定地址：真实入口在回环，且中继端口不同于上游端口。"""
        self.assertEqual(rpc_service.UPSTREAM, '127.0.0.1:18004')
        self.assertIn(rpc_service.UPSTREAM_HOST, rpc_service.LOOPBACK_HOSTS)
        self.assertEqual(rpc_service.RELAY, ('0.0.0.0', 18002))
        self.assertNotEqual(rpc_service.RELAY[1], rpc_service.UPSTREAM_PORT)

    def test_rejects_non_read_only_or_mismatched_credentials(self):
        """非只读角色、异库/异主机、弱密钥等一律拒绝。"""
        cases = {
            'owner role': {'DATABASE_URL_ASYNC': 'postgresql+asyncpg://postgres:' + PASSWORD
                           + '@db:5432/questionbank_parity'},
            'owner database': {'DATABASE_URL_ASYNC': 'postgresql+asyncpg://parity_java_read:' + PASSWORD
                               + '@db:5432/questionbank'},
            'foreign host': {'DATABASE_URL_ASYNC': 'postgresql+asyncpg://parity_java_read:' + PASSWORD
                             + '@host.docker.internal:5432/questionbank_parity'},
            'sync scheme': {'DATABASE_URL_ASYNC': 'postgresql+psycopg2://parity_java_read:' + PASSWORD
                            + '@db:5432/questionbank_parity'},
            'missing password': {'DATABASE_URL_ASYNC': 'postgresql+asyncpg://parity_java_read:@db:5432/questionbank_parity'},
            'missing dsn': {'DATABASE_URL_ASYNC': ''},
            'weak secret': {'JWT_SECRET': 'short'},
            'missing secret': {'JWT_SECRET': ''},
        }
        for name, override in cases.items():
            with self.subTest(name=name), self.assertRaises(ValueError):
                rpc_service.require_credentials(environ(**override))


class RelayTests(unittest.IsolatedAsyncioTestCase):
    """中继的字节透明与连接收尾回归。"""
    async def test_relay_is_byte_transparent_and_propagates_eof(self):
        """中继原样转发字节，并在上游 EOF 时结束读取。"""
        received = []

        async def upstream(reader, writer):
            received.append(await reader.read(rpc_service.BUFFER_BYTES))
            writer.write(b'pong')
            await writer.drain()
            writer.close()

        upstream_server = await asyncio.start_server(upstream, '127.0.0.1', 0)
        listener = await rpc_service.relay(('127.0.0.1', 0),
                                           upstream_server.sockets[0].getsockname()[:2])
        try:
            reader, writer = await asyncio.open_connection(*listener.sockets[0].getsockname()[:2])
            writer.write(b'ping')
            await writer.drain()
            self.assertEqual(await reader.readexactly(4), b'pong')
            self.assertEqual(await reader.read(), b'')
            self.assertEqual(received, [b'ping'])
            writer.close()
        finally:
            listener.close()
            upstream_server.close()
            await listener.wait_closed()
            await upstream_server.wait_closed()

    async def test_relay_closes_the_client_when_the_upstream_is_down(self):
        """上游不可达时直接关闭客户端连接。"""
        listener = await rpc_service.relay(('127.0.0.1', 0), ('127.0.0.1', 1))
        try:
            reader, writer = await asyncio.open_connection(*listener.sockets[0].getsockname()[:2])
            self.assertEqual(await reader.read(), b'')
            writer.close()
        finally:
            listener.close()
            await listener.wait_closed()
