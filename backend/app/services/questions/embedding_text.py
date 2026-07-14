"""用于题目向量化的确定性文本。"""

from __future__ import annotations

import hashlib
from typing import Mapping

from app.services.questions.normalization import normalize_question


def build_embedding_text(content: Mapping[str, object]) -> str:
    normalized = normalize_question(content)
    lines = [
        f"type: {normalized.question_type.value}",
        f"stem: {normalized.stem}",
    ]
    lines.extend(f"option: {option}" for option in normalized.options)
    lines.extend(f"formula: {formula}" for formula in normalized.formulas)
    return "\n".join(lines)


def embedding_content_hash(content: Mapping[str, object]) -> str:
    return hashlib.sha256(build_embedding_text(content).encode("utf-8")).hexdigest()
