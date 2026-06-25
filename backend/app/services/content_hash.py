"""Stable hashes for uploaded files and question content."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any


def sha256_file(path: Path) -> str:
    # 文件级 hash 用于识别重复上传；分块读取避免大文件一次性进内存。
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def normalize_question_text(value: str | None) -> str:
    # 题干去重需要跨 OCR 空白、全半角标点和大小写保持稳定，不能直接用原始文本。
    text = str(value or "")
    text = re.sub(r"\s+", "", text)
    text = text.replace("（", "(").replace("）", ")")
    text = text.replace("，", ",").replace("。", ".").replace("；", ";").replace("：", ":")
    return text.lower()


def question_stem_hash(stem_text: str | None) -> str:
    # stem_hash 用来快速发现“题干相同”的疑似重复，答案/解析差异不纳入。
    return hashlib.sha256(normalize_question_text(stem_text).encode("utf-8")).hexdigest()


def question_content_hash(
    *,
    stem_text: str | None,
    options_json: dict[str, Any] | None,
    answer_text: str | None,
    question_type: str | None,
) -> str:
    # content_hash 比 stem_hash 更严格，发布和复核时用它判断完整题目是否重复。
    payload = {
        "stem": normalize_question_text(stem_text),
        "options": options_json or {},
        "answer": normalize_question_text(answer_text),
        "question_type": question_type or "",
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()
