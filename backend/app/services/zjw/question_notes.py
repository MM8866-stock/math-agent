"""只对已冻结新版契约的组卷网解析版校验原文备注，不从正文猜归属。"""

from app.services.imports.ai_review_config import validate_zjw_performance_policies
from app.services.imports.stages.prepare_pdf import ImportStageError

NOTES_PROMPT = (
    "notes_text 只转写本题原图中独立的备注、讲评或标注，保留原文标题、公式与顺序，"
    "不把题干条件、解答步骤移作备注，不把备注重复放进 solution，不新增审题意见。"
    "notes_source_refs 单列为不重复的实际来源 part_id 数组，不改写 source_refs 的五个字段。"
    "确无备注时 notes_text 为空字符串、notes_source_refs 为 []；"
    "看不清或归属不确定时不要猜写，把 notes_uncertain 写入 problems。"
)


def uses_notes(inputs: dict | None) -> bool:
    if not inputs or "zjw_notes_policy" not in inputs:
        return False
    validate_zjw_performance_policies(inputs)
    return True


def notes_source_refs(bundle: dict, raw: object) -> list[str]:
    """保留本题的明确来源，不接受丢失引用、跨题指针或自动补全。"""
    if (not isinstance(raw, dict) or raw.get("question_key") != bundle["question_key"]
            or str(raw.get("question_no") or "") != str(bundle.get("question_no") or "")):
        raise ImportStageError("QUESTION_EXTRACT_INVALID", "备注转写题次不一致，未采用本次结果", retryable=False)
    value, refs = raw.get("notes_text"), raw.get("notes_source_refs")
    known = {part["part_id"] for part in bundle["parts"]}
    if isinstance(refs, list) and any(isinstance(ref, str) and ref not in known for ref in refs):
        raise ImportStageError("QUESTION_EXTRACT_INVALID", "备注引用了本题以外的来源，未采用本次结果", retryable=False)
    # 旧通用清洗会丢弃未知格式的疑点，不能把不合规的“无法确定”当作确无备注。
    from app.services.imports.stages.extract import _strict_problems

    problems = raw.get("problems", [])
    if not isinstance(problems, list) or _strict_problems(problems) != problems:
        raise ImportStageError("QUESTION_EXTRACT_INVALID", "problems 须是有效且不重复的问题代码，备注不确定用 notes_uncertain", retryable=True)
    if (not isinstance(value, str) or (value and not value.strip())
            or any(ord(ch) < 32 and ch not in "\n\t\r" for ch in value)):
        raise ImportStageError("QUESTION_EXTRACT_INVALID", "notes_text 必须是原文字符串或空串，不含异常控制符", retryable=True)
    if (not isinstance(refs, list) or bool(refs) != bool(value)
            or any(not isinstance(ref, str) for ref in refs) or len(refs) != len(set(refs))):
        raise ImportStageError("QUESTION_EXTRACT_INVALID", "notes_source_refs 须与备注原文同时非空或同时为空，来源不能重复", retryable=True)
    if value:
        from app.services.questions.visual_reparse import validate_math_structure

        try:
            value.encode("utf-8")
            validate_math_structure(value)
        except (UnicodeError, ImportStageError) as exc:
            raise ImportStageError("QUESTION_EXTRACT_INVALID", "notes_text 编码或公式结构无效，请按原图转写", retryable=True) from exc
    return list(refs)
