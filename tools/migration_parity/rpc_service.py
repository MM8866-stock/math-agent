"""S1-05 parity 私有 Python capabilities 服务引导（仅容器内、仅 parity runtime）。

契约 `contracts/python_capabilities/v1/README.md` 只允许真实入口
（`python -m app.rpc.server` → `app.rpc.server.serve`）绑 127.0.0.1 / ::1 数字回环。
parity Java 环境需要 api 容器按容器名访问该服务，本模块因此**不放宽入口契约**：
真实入口仍在本进程内按回环地址启动，另在同一进程内监听内部网络地址并把字节流原样
中继给它（明文 HTTP/2，不终止、不改写、不重试）。

固定边界（无环境变量开关，避免部署时被放宽）：
- 上游 `127.0.0.1:18004`，由真实入口绑定；启动前仍调用 `validate_bind` 复核。
- 中继 `0.0.0.0:18002`，只允许出现在只挂 internal 网络、不发布宿主端口的容器里。
- 只读：`DATABASE_URL_ASYNC` 必须是该 parity 库的只读角色；不读 .env、不写业务数据、
  不派发 Celery（不注入 Redis 配置）。
"""
import asyncio
import os
import re
import sys

UPSTREAM_HOST, UPSTREAM_PORT = "127.0.0.1", 18004
UPSTREAM = UPSTREAM_HOST + ":" + str(UPSTREAM_PORT)
LOOPBACK_HOSTS = ("127.0.0.1", "::1")
RELAY = ("0.0.0.0", 18002)
DATABASE_HOST = "db"
DATABASE = "questionbank_parity"
READ_ROLE = "parity_java_read"
MIN_JWT_SECRET_BYTES = 32
MAX_PENDING = 64
BUFFER_BYTES = 65536
CONNECT_TIMEOUT_SECONDS = 5.0
AUTHORITY = re.compile(r"postgresql\+asyncpg://([^:@/]+):([^@/]+)@([A-Za-z0-9_.-]+):(\d+)/([A-Za-z0-9_]+)")


def require_credentials(environ=None):
    """监听前 fail closed：回环上游、只读角色、同库同 runtime、真实 JWT 密钥。

    这里不导入 app.*（tools 单测在 -S 下没有 grpc）；真实入口的回环契约由 `serve()`
    在导入 `app.rpc.server` 后调用 `validate_bind` 复核。
    """
    environ = os.environ if environ is None else environ
    if UPSTREAM_HOST not in LOOPBACK_HOSTS or RELAY[1] == UPSTREAM_PORT:
        raise ValueError("RPC_SERVICE_UPSTREAM")
    authority = environ.get("DATABASE_URL_ASYNC", "")
    match = AUTHORITY.fullmatch(authority)
    if (match is None or match.group(1) != READ_ROLE or match.group(3) != DATABASE_HOST
            or match.group(5) != DATABASE or not match.group(2)):
        raise ValueError("RPC_SERVICE_DATABASE")
    secret = environ.get("JWT_SECRET", "")
    if len(secret.strip().encode("utf-8")) < MIN_JWT_SECRET_BYTES:
        raise ValueError("RPC_SERVICE_JWT")
    return True


async def _pump(reader, writer):
    """单向复制；对端 EOF 时半关闭另一侧，让 HTTP/2 的半关闭语义原样通过。"""
    try:
        while True:
            chunk = await reader.read(BUFFER_BYTES)
            if not chunk:
                break
            writer.write(chunk)
            await writer.drain()
    except (OSError, asyncio.IncompleteReadError):
        pass
    finally:
        try:
            writer.write_eof()
        except (OSError, RuntimeError, NotImplementedError):
            pass


async def forward(client_reader, client_writer, upstream_address=(UPSTREAM_HOST, UPSTREAM_PORT)):
    """把客户端字节流原样转发到回环上游；连不上上游就直接关闭客户端连接。"""
    try:
        upstream_reader, upstream_writer = await asyncio.open_connection(*upstream_address)
    except OSError:
        client_writer.close()
        return
    try:
        await asyncio.gather(_pump(client_reader, upstream_writer), _pump(upstream_reader, client_writer))
    finally:
        for writer in (client_writer, upstream_writer):
            try:
                writer.close()
            except OSError:
                pass


async def relay(relay_address=RELAY, upstream_address=(UPSTREAM_HOST, UPSTREAM_PORT)):
    """在对外地址上启动字节透明中继服务器，连接交给 forward 处理。"""
    async def handler(reader, writer):
        await forward(reader, writer, upstream_address)

    return await asyncio.start_server(handler, relay_address[0], relay_address[1], backlog=MAX_PENDING)


async def _await_upstream():
    loop = asyncio.get_running_loop()
    deadline = loop.time() + CONNECT_TIMEOUT_SECONDS
    while True:
        try:
            _, writer = await asyncio.open_connection(UPSTREAM_HOST, UPSTREAM_PORT)
        except OSError:
            if loop.time() >= deadline:
                raise
            await asyncio.sleep(0.05)
            continue
        writer.close()
        return


async def serve():
    """真实入口按回环绑定；确认其已监听后才对外中继，避免早期连接被拒。"""
    from app.rpc.server import serve as serve_entry, validate_bind

    validate_bind(UPSTREAM)

    stop = asyncio.Event()
    running = asyncio.create_task(serve_entry(UPSTREAM, stop_event=stop))
    try:
        await _await_upstream()
        listener = await relay()
        async with listener:
            await stop.wait()
    finally:
        stop.set()
        await running


def main():
    """先做凭证 fail-closed 校验，再启动回环真实入口与对外中继；失败只打印固定代码并返回 2。"""
    try:
        require_credentials()
        asyncio.run(serve())
    except Exception:
        # 不输出原始异常或配置；失败即退出，容器不会进入 healthy。
        print("RPC_SERVICE_REFUSED", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
