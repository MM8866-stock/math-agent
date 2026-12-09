"""上传文件和题目内容的稳定哈希工具。"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path


def sha256_file(path: Path) -> str:
    """计算文件 SHA256 哈希。

    参数:
    path: 要读取的文件路径。

    返回:
    文件内容的十六进制 SHA256 哈希。
    """
    # 文件级 hash 用于识别重复上传；分块读取避免大文件一次性进内存。
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def normalize_question_text(value: str | None) -> str:
    """归一化题目文本以便稳定去重。

    参数:
    value: 题干、答案等原始文本。

    返回:
    去空白、统一常见中文标点并小写后的文本。
    """
    # 题干去重需要跨 OCR 空白、全半角标点和大小写保持稳定，不能直接用原始文本。
    text = str(value or "")
    text = re.sub(r"\s+", "", text)
    text = text.replace("（", "(").replace("）", ")")
    text = text.replace("，", ",").replace("。", ".").replace("；", ";").replace("：", ":")
    return text.lower()


def question_stem_hash(stem_text: str | None) -> str:
    """计算题干级去重哈希。

    参数:
    stem_text: 题干文本。

    返回:
    仅基于题干归一化文本的 SHA256 哈希。
    """
    # stem_hash 用来快速发现“题干相同”的疑似重复，答案/解析差异不纳入。
    return hashlib.sha256(normalize_question_text(stem_text).encode("utf-8")).hexdigest()
