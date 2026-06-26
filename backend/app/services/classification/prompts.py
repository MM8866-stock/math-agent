"""分类服务的提示词构建函数。"""

import json
import uuid
from typing import Any

from app.models.question_draft import QuestionDraft
from app.models.topic import Topic


def rubric_for_prompt(rubric: dict[str, Any]) -> list[dict[str, Any]]:
    """把难度规则压缩为提示词可读结构。

    参数:
        rubric: 后端加载的完整难度规则。

    返回:
        仅包含维度 key、名称、说明和允许值的列表。
    """

    return [
        {
            "key": dimension["key"],
            "name": dimension["name"],
            "description": dimension["description"],
            "allowed_values": [
                {
                    "value": level["value"],
                    "label": level["label"],
                    "description": level["description"],
                }
                for level in dimension["levels"]
            ],
        }
        for dimension in rubric["dimensions"]
    ]


def build_classification_prompt(
    draft: QuestionDraft,
    topics: list[Topic],
    rubric: dict[str, Any],
) -> str:
    """构造单题知识点和难度特征提取提示词。

    参数:
        draft: 待分类的题目草稿。
        topics: 候选知识点列表。
        rubric: 当前启用的难度规则。

    返回:
        要求大模型输出知识点和难度维度枚举的提示词。
    """

    selected_example = {dimension["key"]: "<allowed_value>" for dimension in rubric["dimensions"]}
    evidence_example = {dimension["key"]: "<一句话题干依据>" for dimension in rubric["dimensions"]}
    topic_names = [topic.name for topic in topics]
    return f"""你是高中数学题目知识点与难度特征提取器。

任务：
1. 从给定知识点列表中选择最相关的 1-3 个知识点，必须使用原列表名称。
2. 从每个难度维度的 allowed_values 中选择一个 value。
3. 不要直接给分，难度分由后端计算。
4. 只输出 JSON，不要 Markdown。
5. 如果“命题”“判断正确个数”等只是题目问法，应按题干实际数学内容选知识点，不要误选逻辑章节。

题目信息：
- 题型：{draft.question_type.value if draft.question_type else "unknown"}
- 题干：{draft.stem_text or ""}
- 选项：{json.dumps(draft.options_json, ensure_ascii=False) if draft.options_json else ""}
- 答案：{draft.answer_text or ""}
- 解析：{draft.solution_text or ""}

可选知识点：
{json.dumps(topic_names, ensure_ascii=False)}

难度规则枚举：
{json.dumps(rubric_for_prompt(rubric), ensure_ascii=False)}

必须输出严格 JSON：
{json.dumps({
    "primary_topic": "<知识点名称>",
    "knowledge_points": [{"name": "<知识点名称>", "role": "primary|secondary", "confidence": 0.0}],
    "selected_levels": selected_example,
    "evidence": evidence_example,
    "classification_confidence": 0.0,
}, ensure_ascii=False)}"""


def build_batch_classification_prompt(
    drafts: list[QuestionDraft],
    topics_by_draft_id: dict[uuid.UUID, list[Topic]],
    rubric: dict[str, Any],
) -> str:
    """构造批量分类提示词。

    参数:
        drafts: 同一批待分类草稿。
        topics_by_draft_id: 每道题召回的候选知识点。
        rubric: 当前启用的难度规则。

    返回:
        要求大模型逐题输出知识点和难度维度的提示词。
    """

    items = []
    for draft in drafts:
        items.append(
            {
                "draft_id": str(draft.id),
                "question_type": draft.question_type.value if draft.question_type else "unknown",
                "stem": draft.stem_text or "",
                "options": draft.options_json or {},
                "answer": draft.answer_text or "",
                "solution": draft.solution_text or "",
                "candidate_topics": [topic.name for topic in topics_by_draft_id[draft.id]],
            }
        )
    selected_example = {dimension["key"]: "<allowed_value>" for dimension in rubric["dimensions"]}
    evidence_example = {dimension["key"]: "<一句话题干依据>" for dimension in rubric["dimensions"]}
    return f"""你是高中数学题目知识点与难度特征提取器。请对多道题分别分类。

任务：
1. 每道题从该题 candidate_topics 中选择最相关的 1-3 个知识点，必须使用原列表名称。
2. 每道题从每个难度维度 allowed_values 中选择一个 value。
3. 不要直接给分，难度分由后端计算。
4. 输出必须包含每个输入 draft_id，不能遗漏、不能新增。
5. 只输出 JSON，不要 Markdown。

题目数组：
{json.dumps(items, ensure_ascii=False)}

难度规则枚举：
{json.dumps(rubric_for_prompt(rubric), ensure_ascii=False)}

必须输出严格 JSON：
{json.dumps({
    "items": [
        {
            "draft_id": "<原 draft_id>",
            "primary_topic": "<知识点名称>",
            "knowledge_points": [{"name": "<知识点名称>", "role": "primary|secondary", "confidence": 0.0}],
            "selected_levels": selected_example,
            "evidence": evidence_example,
            "classification_confidence": 0.0,
        }
    ]
}, ensure_ascii=False)}"""
