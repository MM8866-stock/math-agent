"""上传安全校验、文件名清理和令牌辅助函数。"""

import re
from datetime import datetime, timedelta, timezone

import jwt

from app.config import settings
from app.utils.errors import BusinessError, ErrorCode

# 上传入口只接受这些题源格式；后续 MinerU/图片解析链路也按这个白名单分流。
ALLOWED_MIME_TYPES = {
    "application/pdf": ".pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
}

ALLOWED_EXTENSIONS = {".pdf", ".docx", ".png", ".jpg", ".jpeg", ".webp"}

# 只相信浏览器 MIME 不够安全，流式读取文件头后再用 magic bytes 做一次业务格式校验。
_MAGIC_BYTES = {
    b"%PDF": ".pdf",
    b"\x89PNG": ".png",
    b"\xff\xd8\xff": ".jpg",
    b"RIFF": ".webp",  # WebP 文件头以 RIFF 开始
    b"PK\x03\x04": ".docx",  # DOCX 本质是 ZIP 容器
}


def validate_file_extension(filename: str) -> str:
    """校验上传文件扩展名。

    参数:
        filename: 用户上传时携带的原始文件名。

    返回:
        归一化后的小写扩展名，例如 .pdf。

    异常:
        BusinessError: 扩展名不在题源格式白名单内。
    """

    # 后端以扩展名决定解析管线，先归一化成小写点号形式，避免大小写绕过。
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    ext = f".{ext}"
    if ext not in ALLOWED_EXTENSIONS:
        raise BusinessError(
            ErrorCode.UNSUPPORTED_FORMAT,
            f"File type '{ext}' is not supported",
            details={"allowed_types": list(ALLOWED_EXTENSIONS)},
        )
    return ext


def validate_file_metadata(file_size: int, filename: str, file_header: bytes) -> str:
    """校验上传文件大小、扩展名和文件头。

    参数:
        file_size: 上传文件字节数。
        filename: 原始文件名。
        file_header: 流式上传时已读取的文件头字节。

    返回:
        校验通过后的扩展名。

    异常:
        BusinessError: 文件过大、格式不支持或扩展名与文件头不匹配。
    """

    # 上传阶段先拦截超大文件，避免把不可处理的输入写入存储和任务队列。
    max_bytes = settings.MAX_FILE_SIZE_MB * 1024 * 1024
    if file_size > max_bytes:
        raise BusinessError(
            ErrorCode.FILE_TOO_LARGE,
            f"File exceeds {settings.MAX_FILE_SIZE_MB}MB limit",
        )

    ext = validate_file_extension(filename)
    detected_ext = None
    for magic, m_ext in _MAGIC_BYTES.items():
        # 只读已缓存的文件头即可识别常见格式，适配流式上传场景。
        if file_header[:len(magic)] == magic:
            detected_ext = m_ext
            break

    if detected_ext and detected_ext != ext:
        # .jpeg 和 .jpg 属于同一种图片格式，允许互换。
        if not ({detected_ext, ext} <= {".jpg", ".jpeg"}):
            raise BusinessError(
                ErrorCode.MIME_MISMATCH,
                f"File extension '{ext}' does not match detected MIME type '{detected_ext}'",
            )

    return ext


def sanitize_filename(name: str) -> str:
    """清理用于展示的原始文件名。

    参数:
        name: 用户上传时携带的文件名。

    返回:
        去掉路径片段、控制字符并限制长度后的文件名。
    """

    # 原始文件名只用于展示，必须去掉路径片段，防止用户上传带目录的名称污染展示或日志。
    name = name.replace("\\", "/").split("/")[-1]
    # 控制字符和空字节不参与业务展示，也避免写入数据库后造成前端渲染异常。
    name = re.sub(r"[\x00-\x1f\x7f]", "", name)
    # 文件名太长时保留扩展名，方便用户仍能判断题源类型。
    if len(name) > 255:
        ext = name.rsplit(".", 1)[-1] if "." in name else ""
        name = name[:240] + "." + ext
    return name.strip() or "unnamed"


def validate_file(file_bytes: bytes, filename: str) -> str:
    """校验完整文件内容。

    参数:
        file_bytes: 文件完整字节内容。
        filename: 原始文件名。

    返回:
        校验通过后的扩展名。

    异常:
        BusinessError: 文件大小或格式校验失败。
    """
    return validate_file_metadata(len(file_bytes), filename, file_bytes)


def create_jwt_token(
    user_id: str,
    role: str,
    expires_hours: int = 24,
) -> str:
    """创建本地鉴权令牌。

    参数:
        user_id: 当前用户 id。
        role: 当前用户角色。
        expires_hours: 令牌有效小时数。

    返回:
        已签名的令牌字符串。
    """

    payload = {
        "user_id": user_id,
        "role": role,
        "exp": datetime.now(timezone.utc) + timedelta(hours=expires_hours),
    }
    return jwt.encode(payload, settings.JWT_SECRET, algorithm=settings.JWT_ALGORITHM)


def decode_jwt_token(token: str) -> dict:
    """解析并校验鉴权令牌。

    参数:
        token: 前端或调用方传入的令牌。

    返回:
        已通过签名、算法与过期校验的载荷字典。

    异常:
        BusinessError: 令牌过期或无效。
    """
    try:
        return jwt.decode(
            token,
            settings.JWT_SECRET,
            algorithms=[settings.JWT_ALGORITHM],
            options={"require": ["exp"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise BusinessError(ErrorCode.INVALID_TOKEN, "Token has expired") from exc
    except jwt.InvalidTokenError as exc:
        raise BusinessError(ErrorCode.INVALID_TOKEN, f"Invalid token: {exc}") from exc
    except (TypeError, ValueError) as exc:
        raise BusinessError(ErrorCode.INVALID_TOKEN, f"Invalid token: {exc}") from exc
