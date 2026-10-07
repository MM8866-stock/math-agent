"""契约工具公共值类型；业务内容输出前必须经过 security。"""

import re
from dataclasses import dataclass


class ToolError(Exception):
    """只携带代码，不把请求、文件路径或配置内容加入异常消息。"""

    def __init__(self, code: str):
        self.code = (
            code
            if isinstance(code, str) and re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", code)
            else "INVALID_TOOL_ERROR"
        )
        super().__init__(self.code)


@dataclass(frozen=True, repr=False)
class HttpResponse:
    """一次 HTTP 响应的状态码、头部与原始字节体。"""
    status: int
    headers: dict[str, str]
    body: bytes


@dataclass(frozen=True, repr=False)
class Issue:
    """一条差异或错误：稳定的代码、字段路径以及期望值/实际值。"""
    code: str
    path: str
    expected: object = None
    actual: object = None


@dataclass(frozen=True)
class Limits:
    """请求超时与请求/响应体字节数的默认上限。"""
    timeout_s: float = 10.0
    max_request_bytes: int = 8388608
    max_response_bytes: int = 8388608
