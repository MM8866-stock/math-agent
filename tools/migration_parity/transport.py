"""有界、同源且不隐式重试的 HTTP 执行与上传组装；只使用标准库。

边界（对应设计第 4.4 节与第 7 节）：
- origin 只允许 http/https + 精确 127.0.0.1 或 [::1] + 显式 1-65535 端口，不做域名解析。
- 路径只允许 /api/v1 及其子路径；解码复核 ..、反斜线与控制字符后重组再核对同源。
- 不使用宿主代理、不跟随 3xx、不重发请求；4xx/5xx 作为 HttpResponse 正常返回。
- 授权头只能由调用方通过 headers 参数传入；本模块不签发令牌、不读取 .env 或密钥。
- 请求体与响应体各有字节上限；每请求一个绝对 monotonic deadline，覆盖建立连接、
  发送、响应头与响应体。失败只抛 ToolError 的稳定代码，不回显 URL、凭据或异常原文。
"""

import http.client
import math
import os
import re
import socket
import ssl
import stat
import urllib.parse
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from threading import Lock, Timer
from time import monotonic
from typing import NoReturn

from tools.migration_parity.format import canonical_bytes
from tools.migration_parity.model import HttpResponse, Limits, ToolError

_SCHEMES = ("http", "https")
_LOOPBACK_HOSTS = ("127.0.0.1", "::1")
_PATH_PREFIX = "/api/v1"
_METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"})
_BODY_KINDS = ("json", "form", "multipart")
_CHUNK = 65536

# 控制头由传输层自己决定；用例与受信调用方都不能覆盖，避免分帧、代理或凭据矛盾。
_CONTROL_HEADERS = frozenset({
    "host", "content-length", "transfer-encoding", "connection", "authorization",
    "proxy-authorization", "expect", "upgrade", "te", "trailer", "accept-encoding",
})
_TRUSTED_FORBIDDEN_HEADERS = _CONTROL_HEADERS - {"authorization"}
_CRITICAL_RESPONSE_HEADERS = frozenset(
    {"content-length", "transfer-encoding", "content-encoding", "connection"}
)

# 固定边界使两侧组装的 multipart 字节可比对，不录制随机边界值。
_BOUNDARY = b"----migration-parity-boundary-1f3b7c9d5a2e4086"
_MULTIPART_TYPE = "multipart/form-data; boundary=" + _BOUNDARY.decode("ascii")

_INVALID_PATH = re.compile(r"[\s\x00-\x1f\x7f\\?#]")
_BAD_ESCAPE = re.compile(r"%(?![0-9A-Fa-f]{2})")
_UNSAFE_DECODED_SEGMENT = re.compile(r"[/\\\x00-\x1f\x7f]")
_BAD_FIXTURE_SEGMENT = re.compile(r"[\x00-\x1f\x7f]")
_TOKEN = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+\Z")
_BAD_HEADER_VALUE = re.compile(r"[\x00-\x1f\x7f]")
_BAD_PART_TEXT = re.compile(r'[\x00-\x1f\x7f"\\]')
_MEDIA_TYPE = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+/[!#$%&'*+.^_`|~0-9A-Za-z-]+\Z")
_CONTENT_TYPES = {
    "json": "application/json",
    "form": "application/x-www-form-urlencoded",
    "multipart": _MULTIPART_TYPE,
}


@dataclass(frozen=True)
class _Plan:
    """本机校验与组装后的请求；产生它时还没有任何网络动作。"""

    scheme: str
    host: str
    port: int
    method: str
    target: str
    headers: dict[str, str]
    body: bytes | None
    timeout_s: float
    max_response_bytes: int


class _Deadline:
    """绝对预算的到达信号；到时 shutdown 真正建立的 socket。

    服务器声明 Connection: close 之后连接对象的 sock 会变成 None，因此这里保存
    connect 之后拿到的真实 socket；该 socket 即使已被 Python 层 close 标记（fd 仍被
    响应缓冲占用），shutdown 依然能中止阻塞中的读写。
    """

    __slots__ = ("_fired", "_lock", "_socket")

    def __init__(self) -> None:
        self._fired = False
        self._lock = Lock()
        self._socket: socket.socket | None = None

    @property
    def fired(self) -> bool:
        """返回截止时间是否已触发。"""
        return self._fired

    def bind(self, connected: socket.socket | None) -> None:
        """登记已连接的 socket；若此前已超时则立刻 shutdown 它。"""
        if connected is None:
            return
        with self._lock:
            self._socket = connected
            expired = self._fired
        if expired:
            _shutdown(connected)

    def release(self) -> None:
        """撤销 socket 引用，避免 Timer 在关闭之后 shutdown 到复用的 fd。"""
        with self._lock:
            self._socket = None

    def fire(self) -> None:
        """标记超时并关闭当前登记的 socket。"""
        with self._lock:
            self._fired = True
            connected = self._socket
            if connected is not None:
                _shutdown(connected)


def _shutdown(connected: socket.socket) -> None:
    try:
        connected.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


def _close(target: object | None) -> None:
    if target is None:
        return
    try:
        target.close()
    except OSError:
        pass


def checked_url(origin: str, path: str, query: dict) -> str:
    """校验 origin 与路径并返回同源绝对 URL；非法输入在发送前失败。"""
    scheme, host, port = _check_origin(origin)
    return _compose_url(scheme, host, port, path, query)


def send(
    origin: str,
    request: dict,
    *,
    headers: dict[str, str],
    fixture_root: Path,
    limits: Limits,
) -> HttpResponse:
    """执行一次有界的同源 HTTP 请求。

    请求体在上限内可内存组装，文件只从 fixture_root 内的常规文件读取；任何失败都只抛
    ToolError 的稳定代码，且不会重发请求。
    """
    checked = _check_limits(limits)
    try:
        plan = _plan(origin, request, headers, fixture_root, checked)
    except ToolError:
        raise
    except (ValueError, TypeError, OverflowError, RecursionError):
        raise ToolError("INVALID_REQUEST") from None
    guard = _Deadline()
    deadline = monotonic() + plan.timeout_s
    timer = Timer(plan.timeout_s, guard.fire)
    timer.daemon = True
    connection = None
    connected = None
    response = None
    try:
        timer.start()
        connection = _connect(plan, deadline, guard)
        connected = connection.sock
        guard.bind(connected)
        if connected is not None:
            connected.settimeout(_remaining(deadline, guard))
        connection.request(plan.method, plan.target, body=plan.body,
                           headers=dict(plan.headers))
        response = connection.getresponse()
        status = response.status
        response_headers, declared = _response_headers(response.headers)
        payload = b""
        if _expects_body(plan.method, status):
            payload = _read_body(response, declared, plan.max_response_bytes, deadline, guard)
        return HttpResponse(status, response_headers, payload)
    except ToolError:
        raise
    except Exception as error:
        _fail(guard, deadline, error)
    finally:
        timer.cancel()
        guard.release()
        _close(response)
        _close(connection)
        _close(connected)


def _fail(guard: _Deadline, deadline: float, error: Exception) -> NoReturn:
    """把网络与协议异常映射为稳定代码，绝不把原文放进异常。"""
    if guard.fired or monotonic() >= deadline or isinstance(error, TimeoutError):
        raise ToolError("HTTP_DEADLINE") from None
    if isinstance(error, http.client.IncompleteRead):
        raise ToolError("HTTP_TRUNCATED") from None
    if isinstance(error, http.client.RemoteDisconnected):
        raise ToolError("HTTP_CONNECTION_FAILED") from None
    if isinstance(error, http.client.HTTPException):
        raise ToolError("HTTP_PROTOCOL_ERROR") from None
    if isinstance(error, OSError):
        raise ToolError("HTTP_CONNECTION_FAILED") from None
    raise ToolError("HTTP_PROTOCOL_ERROR") from None


def _remaining(deadline: float, guard: _Deadline) -> float:
    """返回剩余预算；预算耗尽或 Timer 已触发时立刻失败。"""
    if guard.fired or monotonic() >= deadline:
        raise ToolError("HTTP_DEADLINE")
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise ToolError("HTTP_DEADLINE")
    return remaining


def _connect(plan: _Plan, deadline: float, guard: _Deadline) -> http.client.HTTPConnection:
    """TCP/TLS 分阶段消耗同一预算，握手前就将实际 socket 交给 Timer。"""
    _remaining(deadline, guard)
    connection = None
    try:
        context = ssl.create_default_context() if plan.scheme == "https" else None
        remaining = _remaining(deadline, guard)
        if context is None:
            connection = http.client.HTTPConnection(plan.host, plan.port, timeout=remaining)
        else:
            connection = http.client.HTTPSConnection(plan.host, plan.port, timeout=remaining, context=context)
        # 显式只建立 TCP；HTTPSConnection.connect 会在可绑定 socket 之前自动握手。
        http.client.HTTPConnection.connect(connection)
        guard.bind(connection.sock)
        connection.sock.settimeout(_remaining(deadline, guard))
        if context is not None:
            connection.sock = context.wrap_socket(connection.sock, server_hostname=plan.host,
                                                  do_handshake_on_connect=False)
            guard.bind(connection.sock)
            connection.sock.settimeout(_remaining(deadline, guard))
            connection.sock.do_handshake()
        _remaining(deadline, guard)
    except ToolError:
        guard.release()
        _close(connection)
        raise
    except Exception as error:
        guard.release()
        _close(connection)
        _fail(guard, deadline, error)
    return connection


def _response_headers(message: object) -> tuple[dict[str, str], int | None]:
    """合并响应头并校验分帧；重复关键头、TE+CL 与未知编码明确失败。"""
    order: list[tuple[str, str]] = []
    index: dict[str, int] = {}
    for name, value in message.raw_items():
        key = name.strip().lower()
        if key in index:
            if key in _CRITICAL_RESPONSE_HEADERS:
                raise ToolError("HTTP_HEADER_CONFLICT")
            position = index[key]
            order[position] = (order[position][0], order[position][1] + ", " + value)
            continue
        index[key] = len(order)
        order.append((name.strip(), value))
    headers = dict(order)
    lengths = [value.strip() for name, value in order if name.lower() == "content-length"]
    transfer = [value.strip() for name, value in order if name.lower() == "transfer-encoding"]
    encodings = [value.strip() for name, value in order if name.lower() == "content-encoding"]
    declared: int | None = None
    if lengths:
        if re.fullmatch(r"[0-9]+", lengths[0]) is None:
            raise ToolError("HTTP_PROTOCOL_ERROR")
        declared = int(lengths[0])
    if transfer:
        if transfer[0].lower() != "chunked":
            raise ToolError("HTTP_UNSUPPORTED_ENCODING")
        if declared is not None:
            raise ToolError("HTTP_HEADER_CONFLICT")
        declared = None
    for encoding in encodings:
        codings = [coding.strip().lower() for coding in encoding.split(",")]
        if any(coding not in ("", "identity") for coding in codings):
            raise ToolError("HTTP_UNSUPPORTED_ENCODING")
    return headers, declared


def _expects_body(method: str, status: int) -> bool:
    """HEAD、1xx、204 与 304 遵守 HTTP 无体语义。"""
    return not (method == "HEAD" or status in (204, 304) or 100 <= status < 200)


def _read_body(response: object, declared: int | None, maximum: int, deadline: float,
               guard: _Deadline) -> bytes:
    """累计读取有界响应体；逐块复核绝对预算并检查声明长度完整性。"""
    if declared is not None and declared > maximum:
        raise ToolError("HTTP_RESPONSE_LIMIT")
    chunks: list[bytes] = []
    size = 0
    while True:
        _remaining(deadline, guard)
        chunk = response.read1(min(_CHUNK, maximum - size + 1))
        if not chunk:
            # Timer 关闭连接也会让读取返回空；先复核预算，避免把耗尽误报成截断。
            _remaining(deadline, guard)
            break
        size += len(chunk)
        if size > maximum:
            raise ToolError("HTTP_RESPONSE_LIMIT")
        chunks.append(chunk)
    if declared is not None and size < declared:
        raise ToolError("HTTP_TRUNCATED")
    return b"".join(chunks)


def _check_limits(limits: object) -> Limits:
    """拒绝 bool、非有限、非正或类型不对的限额配置。"""
    if not isinstance(limits, Limits):
        raise ToolError("INVALID_LIMITS")
    timeout = limits.timeout_s
    try:
        finite = math.isfinite(timeout)
    except (TypeError, OverflowError):
        raise ToolError("INVALID_LIMITS") from None
    if (type(timeout) is bool or not isinstance(timeout, (int, float))
            or not finite or timeout <= 0):
        raise ToolError("INVALID_LIMITS")
    for name in ("max_request_bytes", "max_response_bytes"):
        value = getattr(limits, name)
        if type(value) is not int or value <= 0:
            raise ToolError("INVALID_LIMITS")
    return limits


def _check_origin(origin: object) -> tuple[str, str, int]:
    """origin 必须是无 userinfo/path/query/fragment 的回环绝对地址。"""
    if type(origin) is not str:
        raise ToolError("INVALID_ORIGIN")
    try:
        parsed = urllib.parse.urlsplit(origin)
        port = parsed.port
    except ValueError:
        raise ToolError("INVALID_ORIGIN") from None
    host = parsed.hostname
    if (parsed.scheme not in _SCHEMES or parsed.username or parsed.password
            or parsed.path or parsed.query or parsed.fragment
            or host not in _LOOPBACK_HOSTS or port is None or not 1 <= port <= 65535):
        raise ToolError("INVALID_ORIGIN")
    bracketed = f"[{host}]" if ":" in host else host
    if origin.lower() != f"{parsed.scheme}://{bracketed}:{port}":
        raise ToolError("INVALID_ORIGIN")
    return parsed.scheme, host, port


def _check_path(path: object) -> str:
    """只接受 /api/v1 及其子路径；解码后复核逃逸字符，原样保留编码段。"""
    if (type(path) is not str or not path.startswith(_PATH_PREFIX)
            or (len(path) > len(_PATH_PREFIX) and path[len(_PATH_PREFIX)] != "/")):
        raise ToolError("INVALID_REQUEST_PATH")
    if _INVALID_PATH.search(path) or _BAD_ESCAPE.search(path):
        raise ToolError("INVALID_REQUEST_PATH")
    for segment in path.split("/"):
        try:
            decoded = urllib.parse.unquote(segment, errors="strict")
        except UnicodeError:
            raise ToolError("INVALID_REQUEST_PATH") from None
        if decoded in (".", "..") or _UNSAFE_DECODED_SEGMENT.search(decoded):
            raise ToolError("INVALID_REQUEST_PATH")
    return path


def _compose_url(scheme: str, host: str, port: int, path: object, query: object) -> str:
    """重组 URL 并再次核对同源，确保没有任何一处逃逸。"""
    checked = _check_path(path)
    encoded = _encode_query(query)
    bracketed = f"[{host}]" if ":" in host else host
    url = f"{scheme}://{bracketed}:{port}{checked}"
    if encoded:
        url += f"?{encoded}"
    try:
        again = urllib.parse.urlsplit(url)
        identity = (again.scheme, again.hostname, again.port)
    except ValueError:
        raise ToolError("INVALID_REQUEST_PATH") from None
    if (identity != (scheme, host, port) or again.fragment or again.path != checked
            or not again.path.startswith(_PATH_PREFIX)):
        raise ToolError("INVALID_REQUEST_PATH")
    return url


def _scalar_text(value: object, code: str) -> str:
    """标量按声明类型编码：字符串原样，数字/布尔/空值用规范 JSON 文本。"""
    if type(value) is str:
        return value
    if value is None or type(value) in (bool, int, float, Decimal):
        try:
            token = canonical_bytes(value)
        except ToolError:
            raise ToolError(code) from None
        if not token.isascii() or b'"' in token:
            raise ToolError(code)
        return token.decode("ascii")
    raise ToolError(code)


def _encode_query(query: object) -> str:
    """按声明顺序用 urlencode 编码查询参数；未知或未解析取值明确失败。"""
    if type(query) is not dict:
        raise ToolError("INVALID_QUERY")
    pairs: list[tuple[str, str]] = []
    for name, value in query.items():
        if type(name) is not str or not name:
            raise ToolError("INVALID_QUERY")
        values = value if type(value) is list else [value]
        if not values:
            raise ToolError("INVALID_QUERY")
        for item in values:
            if type(item) is dict and "$var" in item:
                raise ToolError("UNRESOLVED_VARIABLE")
            pairs.append((name, _scalar_text(item, "INVALID_QUERY")))
    return urllib.parse.urlencode(pairs)


def _check_header_map(headers: object, code: str) -> dict[str, tuple[str, str]]:
    """校验头名/头值并合并大小写重复；返回小写名到原始名与值的映射。"""
    if type(headers) is not dict:
        raise ToolError(code)
    result: dict[str, tuple[str, str]] = {}
    for name, value in headers.items():
        if (type(name) is not str or _TOKEN.fullmatch(name) is None
                or type(value) is not str or _BAD_HEADER_VALUE.search(value)
                or value.strip() != value or not _encodable(value)):
            raise ToolError(code)
        key = name.lower()
        if key in result:
            raise ToolError("DUPLICATE_HEADER")
        result[key] = (name, value)
    return result


def _encodable(value: str) -> bool:
    try:
        value.encode("latin-1")
    except UnicodeEncodeError:
        return False
    return True


def _plan(origin: object, request: object, trusted: object, fixture_root: Path,
          limits: Limits) -> _Plan:
    """完成所有校验与组装；拒绝时一个字节都不会发到网络。"""
    if type(request) is not dict:
        raise ToolError("INVALID_REQUEST")
    scheme, host, port = _check_origin(origin)
    method = request.get("method")
    if type(method) is not str or method not in _METHODS:
        raise ToolError("INVALID_REQUEST_METHOD")
    url = _compose_url(scheme, host, port, request.get("path"), request.get("query", {}))
    parsed = urllib.parse.urlsplit(url)
    target = parsed.path + (f"?{parsed.query}" if parsed.query else "")
    case_headers = _check_header_map(request.get("headers", {}), "INVALID_HEADER")
    for name in case_headers:
        if name in _CONTROL_HEADERS:
            raise ToolError("CONTROL_HEADER")
    trusted_headers = _check_header_map(trusted, "INVALID_TRUSTED_HEADERS")
    for name in trusted_headers:
        if name in _TRUSTED_FORBIDDEN_HEADERS:
            raise ToolError("CONTROL_HEADER")
        if name in case_headers:
            raise ToolError("DUPLICATE_HEADER")
    merged: dict[str, str] = {}
    for _, (original, value) in case_headers.items():
        merged[original] = value
    for _, (original, value) in trusted_headers.items():
        merged[original] = value
    body = _build_body(request.get("body"), fixture_root, limits)
    if body is None:
        payload = None
    else:
        payload, content_type = body
        if "content-type" in case_headers or "content-type" in trusted_headers:
            raise ToolError("CONTROL_HEADER")
        merged["Content-Length"] = str(len(payload))
        merged["Content-Type"] = content_type
    return _Plan(scheme, host, port, method, target, merged, payload,
                 float(limits.timeout_s), limits.max_response_bytes)


def _build_body(body: object, fixture_root: Path, limits: Limits) -> tuple[bytes, str] | None:
    """组装 JSON/form/multipart 请求体；未知形态与未解析变量明确失败。"""
    if body is None:
        return None
    if type(body) is not dict or len(body) != 1:
        raise ToolError("INVALID_BODY")
    kind, value = next(iter(body.items()))
    if kind not in _BODY_KINDS:
        raise ToolError("INVALID_BODY")
    if kind == "json":
        payload = canonical_bytes(value)
        _reject_variables(value)
    elif kind == "form":
        payload = _encode_form(value)
    else:
        payload = _encode_multipart(value, fixture_root, limits.max_request_bytes)
    if len(payload) > limits.max_request_bytes:
        raise ToolError("HTTP_REQUEST_LIMIT")
    return payload, _CONTENT_TYPES[kind]


def _reject_variables(value: object) -> None:
    """JSON 里的 {"$var": ...} 必须在发送前由工作流解析完成。"""
    if type(value) is dict:
        if "$var" in value:
            raise ToolError("UNRESOLVED_VARIABLE")
        for item in value.values():
            _reject_variables(item)
    elif type(value) is list:
        for item in value:
            _reject_variables(item)


def _encode_form(value: object) -> bytes:
    """urlencoded form：字符串原样，数组重复键，其他标量用规范 JSON 文本。"""
    if type(value) is not dict:
        raise ToolError("INVALID_BODY")
    pairs: list[tuple[str, str]] = []
    for name, field in value.items():
        if type(name) is not str or not name:
            raise ToolError("INVALID_BODY")
        fields = field if type(field) is list else [field]
        if not fields:
            raise ToolError("INVALID_BODY")
        for item in fields:
            if type(item) is dict and "$var" in item:
                raise ToolError("UNRESOLVED_VARIABLE")
            pairs.append((name, _scalar_text(item, "INVALID_BODY")))
    return urllib.parse.urlencode(pairs).encode("utf-8")


def _encode_multipart(value: object, fixture_root: Path, maximum: int) -> bytes:
    """在总预算内组装 multipart；文件必须是有界常规文件且在 fixture_root 内。"""
    if type(value) is not dict or set(value) != {"fields", "files"}:
        raise ToolError("INVALID_BODY")
    fields, files = value["fields"], value["files"]
    if type(fields) is not dict or type(files) is not list or not files:
        raise ToolError("INVALID_BODY")
    output = bytearray()

    def add(chunk: bytes) -> None:
        if len(output) + len(chunk) > maximum:
            raise ToolError("HTTP_REQUEST_LIMIT")
        output.extend(chunk)

    def add_content(content: bytes) -> None:
        """内容里出现固定边界会破坏分帧，必须在组装前拒绝。"""
        if _BOUNDARY in content:
            raise ToolError("MULTIPART_BOUNDARY_CONFLICT")
        add(content)

    def add_part(name: bytes, filename: bytes | None, content_type: bytes | None,
                 content: bytes) -> None:
        add(b"--" + _BOUNDARY + b"\r\n")
        disposition = b'Content-Disposition: form-data; name="' + name + b'"'
        if filename is not None:
            disposition += b'; filename="' + filename + b'"'
        add(disposition + b"\r\n")
        if content_type is not None:
            add(b"Content-Type: " + content_type + b"\r\n")
        add(b"\r\n")
        add_content(content)
        add(b"\r\n")

    for name, field in fields.items():
        encoded_name = _part_text(name, "INVALID_BODY")
        encoded_values = [field] if type(field) is not list else field
        if not encoded_values:
            raise ToolError("INVALID_BODY")
        for item in encoded_values:
            if type(item) is dict and "$var" in item:
                raise ToolError("UNRESOLVED_VARIABLE")
            text = _scalar_text(item, "INVALID_BODY")
            add_part(encoded_name, None, None, text.encode("utf-8"))
    for entry in files:
        if type(entry) is not dict or set(entry) != {"field", "path", "filename", "content_type"}:
            raise ToolError("INVALID_BODY")
        field_name = _part_text(entry["field"], "INVALID_BODY")
        filename = _part_text(entry["filename"], "INVALID_BODY")
        content_type = entry["content_type"]
        if type(content_type) is not str or _MEDIA_TYPE.fullmatch(content_type) is None:
            raise ToolError("INVALID_BODY")
        content = _read_fixture(fixture_root, entry["path"], maximum - len(output))
        add_part(field_name, filename, content_type.encode("ascii"), content)
    add(b"--" + _BOUNDARY + b"--\r\n")
    return bytes(output)


def _part_text(value: object, code: str) -> bytes:
    """multipart 字段名与文件名：禁止 CR/LF、控制字符、引号与反斜线。"""
    if type(value) is not str or not value or _BAD_PART_TEXT.search(value):
        raise ToolError(code)
    return value.encode("utf-8")


def _read_fixture(root: object, relative: object, budget: int) -> bytes:
    """以目录描述符为锚逐层打开；不重新解析已经验证的祖先路径。"""
    if type(relative) is not str or not relative or relative.startswith("/") or "\\" in relative:
        raise ToolError("INVALID_FIXTURE_PATH")
    segments = relative.split("/")
    if any(not segment or segment in (".", "..") or _BAD_FIXTURE_SEGMENT.search(segment)
           for segment in segments):
        raise ToolError("INVALID_FIXTURE_PATH")
    if budget <= 0:
        raise ToolError("HTTP_REQUEST_LIMIT")
    if not all(hasattr(os, name) for name in ("O_DIRECTORY", "O_NOFOLLOW", "O_NONBLOCK")):
        raise ToolError("FIXTURE_PLATFORM_UNSUPPORTED")
    directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    descriptors = []
    try:
        try:
            parent = os.open(Path(root), directory_flags)
        except (OSError, TypeError, ValueError):
            raise ToolError("INVALID_FIXTURE_ROOT") from None
        descriptors.append(parent)
        for segment in segments[:-1]:
            try:
                parent = os.open(segment, directory_flags, dir_fd=parent)
            except OSError:
                raise ToolError("INVALID_FIXTURE_PATH") from None
            descriptors.append(parent)
        try:
            # O_NONBLOCK 使被换入的 FIFO 不会卡在 open；随后的 fstat 拒绝它。
            descriptor = os.open(segments[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                                 dir_fd=parent)
        except OSError:
            raise ToolError("FIXTURE_SYMLINK") from None
        descriptors.append(descriptor)
        opened = os.fstat(descriptor)
        if not stat.S_ISREG(opened.st_mode):
            raise ToolError("INVALID_FIXTURE_FILE")
        if opened.st_size > budget:
            raise ToolError("HTTP_REQUEST_LIMIT")
        chunks: list[bytes] = []
        size = 0
        while True:
            chunk = os.read(descriptor, min(_CHUNK, budget - size + 1))
            if not chunk:
                break
            size += len(chunk)
            if size > budget:
                raise ToolError("HTTP_REQUEST_LIMIT")
            chunks.append(chunk)
        return b"".join(chunks)
    except OSError:
        raise ToolError("FIXTURE_READ_FAILED") from None
    finally:
        for descriptor in reversed(descriptors):
            os.close(descriptor)
