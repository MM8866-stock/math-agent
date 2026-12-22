"""识别模型可写入 problems 的问题代码闭合清单，提示词与入库校验共用。

审核人看到的中文说明统一维护在 ai_review_text._STRUCTURAL_PROBLEMS。
"""
from __future__ import annotations

# 代码 -> 提示词里给模型的使用条件。
MODEL_PROBLEM_CODES: dict[str, str] = {
    "stem_unreadable": "题干有印刷缺字方框 □、字迹残损或模糊，无法逐字确认",
    "options_unreadable": "选项有缺字、残损或模糊，无法逐字确认",
    "answer_unreadable": "答案或解析原图有缺字、残损或模糊，无法逐字确认",
    "answer_source_unusable": "答案原图空白、无法打开或不属于本题，无法转写",
    "missing_answer": "材料中应有答案，但看不到本题答案内容",
    "missing_solution": "材料中应有解析，但看不到本题解析内容",
    "figure_binding_unresolved": "无法确定纯图片选项或配图与题目内容的对应关系",
    "content_cut_off": "原图裁切不全，题目内容疑似被截断",
    "notes_uncertain": "备注看不清或归属不确定",
    "listening_audio_missing": "英语听力题缺少必需音频材料",
    "shared_material_missing": "题目依赖的共享语篇、词库、背景或前问条件未出现在本题图片中",
    "required_diagram_or_table_missing": "题文引用的电路图、受力图、实验装置图或数据表格缺失或无法辨识",
    "cross_source_ownership_unresolved": "跨栏、跨页或跨来源片段的归属无法由卷面证据唯一证明",
}
GENERAL_PROBLEM_CODES = (
    "stem_unreadable", "options_unreadable", "answer_unreadable", "answer_source_unusable",
    "missing_answer", "missing_solution", "figure_binding_unresolved", "content_cut_off",
)
# 模型给出清单外代码时显式保留疑点，仍阻断自动通过，交审核人核对。
UNCLASSIFIED_PROBLEM = "unclassified_problem"


def problems_prompt(*extra: str) -> str:
    """列出本次可用代码；extra 为学科或备注等场景专用代码。"""
    codes = [*GENERAL_PROBLEM_CODES, *(code for code in extra if code not in GENERAL_PROBLEM_CODES)]
    items = "；".join(f"{code}（{MODEL_PROBLEM_CODES[code]}）" for code in codes)
    return (
        "problems 只能填写以下问题代码，可多选、不重复，确无问题填 []；"
        "不得自创代码，不写字段名、题号或说明文字：" + items + "。"
    )


def closed_problem_codes(value: list) -> list[str]:
    """清单外或非字符串的条目归为 unclassified_problem，不丢弃模型声明的疑点。"""
    problems: list[str] = []
    for item in value:
        code = item if isinstance(item, str) and item in MODEL_PROBLEM_CODES else UNCLASSIFIED_PROBLEM
        if code not in problems:
            problems.append(code)
    return problems
