"""稳定题目内容指纹。"""

from __future__ import annotations

import hashlib
import json
from typing import Mapping

from app.services.questions.normalization import normalize_question


def question_fingerprint(content: Mapping[str, object]) -> str:
    """对规范化题目内容计算 SHA-256 指纹，用于稳定识别同一道题。"""
    normalized = normalize_question(content)
    payload = {
        "question_type": normalized.question_type.value,
        "stem": normalized.stem,
        "options": list(normalized.options),
        "formulas": list(normalized.formulas),
    }
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()
