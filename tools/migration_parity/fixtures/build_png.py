"""生成固定像素的 PNG；不读取文件、时间或随机源，同一入参永远得到同一串字节。"""

import struct
import zlib

SIGNATURE = b"\x89PNG\r\n\x1a\n"


def _chunk(kind: bytes, payload: bytes) -> bytes:
    """按 PNG 规范拼一个长度-类型-数据-CRC 的块。"""
    body = kind + payload
    return struct.pack(">I", len(payload)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)


def build_png(width: int, height: int, rgb: tuple[int, int, int]) -> bytes:
    """返回一张纯色 8 位 RGB PNG；尺寸与颜色决定唯一字节序列。"""
    if width < 1 or height < 1 or len(rgb) != 3:
        raise ValueError("invalid png spec")
    if any(not 0 <= value <= 255 for value in rgb):
        raise ValueError("invalid png spec")
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    scanline = b"\x00" + bytes(rgb) * width
    return (
        SIGNATURE
        + _chunk(b"IHDR", header)
        + _chunk(b"IDAT", zlib.compress(scanline * height, 9))
        + _chunk(b"IEND", b"")
    )
