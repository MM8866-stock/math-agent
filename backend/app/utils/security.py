"""Security utilities — MIME validation, filename sanitization, JWT helpers."""

import re
from datetime import datetime, timedelta, timezone

import jwt

from app.config import settings
from app.utils.errors import BusinessError, ErrorCode

# Allowed MIME types and extensions
ALLOWED_MIME_TYPES = {
    "application/pdf": ".pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
}

ALLOWED_EXTENSIONS = {".pdf", ".docx", ".png", ".jpg", ".jpeg", ".webp"}

# Magic bytes for common formats
_MAGIC_BYTES = {
    b"%PDF": ".pdf",
    b"\x89PNG": ".png",
    b"\xff\xd8\xff": ".jpg",
    b"RIFF": ".webp",  # WebP starts with RIFF...WEBP
    b"PK\x03\x04": ".docx",  # ZIP-based (docx is a zip)
}


def validate_file_extension(filename: str) -> str:
    """Validate the upload filename extension and return the normalized extension."""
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
    """Validate upload size, extension, and MIME magic bytes from streaming metadata."""
    max_bytes = settings.MAX_FILE_SIZE_MB * 1024 * 1024
    if file_size > max_bytes:
        raise BusinessError(
            ErrorCode.FILE_TOO_LARGE,
            f"File exceeds {settings.MAX_FILE_SIZE_MB}MB limit",
        )

    ext = validate_file_extension(filename)
    detected_ext = None
    for magic, m_ext in _MAGIC_BYTES.items():
        if file_header[:len(magic)] == magic:
            detected_ext = m_ext
            break

    if detected_ext and detected_ext != ext:
        # Allow .jpeg and .jpg interchangeably
        if not ({detected_ext, ext} <= {".jpg", ".jpeg"}):
            raise BusinessError(
                ErrorCode.MIME_MISMATCH,
                f"File extension '{ext}' does not match detected MIME type '{detected_ext}'",
            )

    return ext


def sanitize_filename(name: str) -> str:
    """Clean up a filename: remove path separators, null bytes, etc."""
    # Remove directory components
    name = name.replace("\\", "/").split("/")[-1]
    # Remove null bytes and control characters
    name = re.sub(r"[\x00-\x1f\x7f]", "", name)
    # Limit length
    if len(name) > 255:
        ext = name.rsplit(".", 1)[-1] if "." in name else ""
        name = name[:240] + "." + ext
    return name.strip() or "unnamed"


def validate_file(file_bytes: bytes, filename: str) -> str:
    """Validate file size, extension, and MIME magic bytes.

    Returns:
        The validated extension (e.g., '.pdf').

    Raises:
        BusinessError on validation failure.
    """
    return validate_file_metadata(len(file_bytes), filename, file_bytes)


def create_jwt_token(
    tenant_id: str,
    user_id: str,
    expires_hours: int = 24,
) -> str:
    """Create a JWT token for MVP authentication."""
    payload = {
        "tenant_id": tenant_id,
        "user_id": user_id,
        "exp": datetime.now(timezone.utc) + timedelta(hours=expires_hours),
        "iat": datetime.now(timezone.utc),
    }
    return jwt.encode(payload, settings.JWT_SECRET, algorithm=settings.JWT_ALGORITHM)


def decode_jwt_token(token: str) -> dict:
    """Decode and validate a JWT token.

    Returns:
        Payload dict with tenant_id, user_id.

    Raises:
        BusinessError if token is invalid or expired.
    """
    try:
        return jwt.decode(
            token,
            settings.JWT_SECRET,
            algorithms=[settings.JWT_ALGORITHM],
        )
    except jwt.ExpiredSignatureError:
        raise BusinessError(ErrorCode.INVALID_TOKEN, "Token has expired")
    except jwt.InvalidTokenError as exc:
        raise BusinessError(ErrorCode.INVALID_TOKEN, f"Invalid token: {exc}")
