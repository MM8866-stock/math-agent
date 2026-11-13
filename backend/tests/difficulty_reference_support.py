"""难度参考批次 Task 1 的纯函数哨兵输入 factory。

只提供固定的内存 payload，用于验证盲审白名单投影不泄漏嵌套私有字段、
不丢合法数学内容；不连接数据库、不读写真实图片、不是真实资源 seed。
"""

from __future__ import annotations

from typing import Any


def source_payload() -> dict[str, Any]:
    """返回带来源/模型/难度哨兵的完整来源快照样例。"""

    return {
        "question_number": "来源第19题",
        "question_type": "choice",
        "subject": "math",
        "stage": "high_school",
        "grade": "grade_12",
        "stem_text": None,
        "answer_text": "A",
        "solution_text": "由图可知。",
        "notes_text": None,
        "options_json": {
            "options": [{"label": "A", "text": "", "difficulty_score": 99}]
        },
        "formulas": {"inline": ["x^2"], "model": {"score": "LEAK_MODEL"}},
        "figures": [
            {
                "artifact_id": "00000000-0000-0000-0000-0000000000f0",
                "path": "/secret/LEAK_STEM.png",
                "role": "stem",
                "option_label": None,
            },
            {
                "artifact_id": "00000000-0000-0000-0000-0000000000f1",
                "path": "/secret/LEAK_PATH.png",
                "role": "stem",
                "option_label": "A",
            },
        ],
        "content_provenance": {"provider": "LEAK_PROVIDER"},
        "metadata": {"difficulty_score": 99, "model_snapshot": "LEAK_MODEL"},
        "sources": [
            {"paper_title": "LEAK_TITLE", "source_url": "https://invalid/LEAK_URL"}
        ],
        "matching_basis": {"difficulty_label": "hard"},
    }
