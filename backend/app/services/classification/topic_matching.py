"""分类服务的知识点候选召回和标签匹配。"""

import json
import re
import uuid

from app.models.question_draft import QuestionDraft
from app.models.topic import Topic

CANDIDATE_TOPIC_LIMIT = 20
TOPIC_ALIAS_KEYWORDS: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (("零向量", "单位向量", "相等向量", "相反向量", "向量概念", "平面向量概念"), ("向量概念与线性运算",)),
    (("向量加法", "向量减法", "数乘向量", "数乘运算", "线性运算", "运算律", "运算规则"), ("向量概念与线性运算",)),
    (("共线向量", "平行向量", "平面表示", "基本定理"), ("向量共线与平面表示",)),
    (("向量坐标", "坐标运算"), ("向量坐标运算",)),
    (("数量积", "夹角", "垂直"), ("数量积定义与几何意义", "向量夹角与垂直")),
    (("投影", "最值"), ("向量投影与最值",)),
)


def normalize_label_text(value: str) -> str:
    """归一化标签文本，便于知识点别名匹配。

    参数:
        value: 原始标签或知识点名称。

    返回:
        去掉标点和空白后的小写文本。
    """

    return re.sub(r"[\s　:：;；,，、/（）()\[\]【】《》<>]+", "", value).lower()


def split_label_items(value: str) -> list[str]:
    """把标签值拆成多个候选条目。

    参数:
        value: 从原文标签中提取出的文本。

    返回:
        去掉空白和分隔符后的条目列表。
    """

    parts = re.split(r"[;；\n\r]+", value)
    items: list[str] = []
    for part in parts:
        cleaned = part.strip(" ：:,，、\t")
        if cleaned:
            items.append(cleaned)
    return items


def select_candidate_topics(
    draft: QuestionDraft,
    topics: list[Topic],
    *,
    limit: int = CANDIDATE_TOPIC_LIMIT,
) -> list[Topic]:
    """在调用大模型前召回较小的候选知识点集合。

    参数:
        draft: 待分类草稿。
        topics: 学科全部启用知识点。
        limit: 最多返回的候选知识点数量。

    返回:
        优先包含规则命中的知识点，不足时用全量顺序补齐的候选列表。
    """

    # 先用规则召回候选知识点，既能缩短 prompt，也能约束 LLM 只在合法知识点里选择。
    text = "\n".join(
        str(part or "")
        for part in (
            draft.raw_markdown,
            draft.stem_text,
            json.dumps(draft.options_json, ensure_ascii=False) if draft.options_json else "",
            draft.answer_text,
            draft.solution_text,
        )
    ).lower()
    normalized_text = normalize_label_text(text)
    alias_topic_names: list[str] = []
    for aliases, target_names in TOPIC_ALIAS_KEYWORDS:
        if any(normalize_label_text(alias) in normalized_text for alias in aliases):
            alias_topic_names.extend(target_names)

    scored: list[tuple[int, int, Topic]] = []
    for topic in topics:
        score = 0
        name = topic.name.lower()
        chapter = topic.chapter.lower()
        if topic.name in alias_topic_names:
            score += 18
        if name and name in text:
            score += 10
        for token in re.split(r"[、，,/\s（）()]+", name):
            if len(token) >= 2 and token in text:
                score += 3
        if chapter and chapter in text:
            score += 2
        if score > 0:
            scored.append((score, -topic.sort_order, topic))

    if scored:
        scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
        candidates = [item[2] for item in scored[:limit]]
        if len(candidates) < min(limit, len(topics)):
            existing = {topic.id for topic in candidates}
            candidates.extend(
                topic for topic in topics if topic.id not in existing
            )
        return candidates[:limit]
    return topics[:limit]


def match_topics_from_labels(label_value: str | None, topics: list[Topic]) -> list[Topic]:
    """把原文标签匹配到数据库知识点。

    参数:
        label_value: 教师版资料中的知识点或考点标签。
        topics: 学科全部启用知识点。

    返回:
        最多三个命中的知识点，优先精确匹配，其次模糊匹配和别名映射。
    """

    if not label_value:
        return []
    by_id: dict[uuid.UUID, Topic] = {}
    topic_labels = [
        (normalize_label_text(topic.name), normalize_label_text(topic.chapter), topic)
        for topic in topics
    ]
    for item in split_label_items(label_value):
        normalized = normalize_label_text(item)
        if not normalized:
            continue
        exact_matches = [
            topic
            for topic_name, _chapter_name, topic in topic_labels
            if normalized == topic_name
        ]
        fuzzy_matches = [
            topic
            for topic_name, _chapter_name, topic in topic_labels
            if topic_name and (topic_name in normalized or normalized in topic_name)
        ]
        for topic in exact_matches or sorted(fuzzy_matches, key=lambda item: len(item.name), reverse=True):
            by_id.setdefault(topic.id, topic)
            if len(by_id) >= 3:
                break
        if exact_matches or fuzzy_matches:
            continue
        for aliases, target_names in TOPIC_ALIAS_KEYWORDS:
            if any(normalize_label_text(alias) in normalized for alias in aliases):
                for target_name in target_names:
                    topic = next((topic for topic in topics if topic.name == target_name), None)
                    if topic is not None:
                        by_id.setdefault(topic.id, topic)
                break
    return list(by_id.values())
