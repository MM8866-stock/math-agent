"""文件导入服务的共享常量。"""

import uuid

from app.models.file import ParseStatus

UPLOAD_CHUNK_SIZE = 1024 * 1024
UPLOAD_HEADER_BYTES = 16
RETRY_FROM_ALIASES = {
    "splitting": "split",
    "classifying": "classify",
    "parsing": "mineru",
    "normalizing": "mineru",
    "preprocessing": "mineru",
    "mineru": "mineru",
    "split": "split",
    "classify": "classify",
}
DEFAULT_TENANT_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
DEFAULT_USER_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
FINAL_PARSE_STATUSES = {
    ParseStatus.review_pending,
    ParseStatus.published,
    ParseStatus.archived,
}
RETRYABLE_PARSE_STATUSES = {
    ParseStatus.failed,
    ParseStatus.partially_failed,
    ParseStatus.uploaded,
    ParseStatus.normalizing,
    ParseStatus.splitting,
    ParseStatus.classifying,
    ParseStatus.review_pending,
}
