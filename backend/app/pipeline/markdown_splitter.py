"""基于规则的 Markdown 切题器。

处理流程:
1. 清理换行、空白和明显 OCR 噪声。
2. 按行保留行号，便于后续溯源。
3. 通过题号正则和连续性校验识别题目边界。
4. 从题目片段中提取选项、答案和解析。
5. 输出 QuestionCandidate 候选题列表。
"""

import logging
import re
import uuid
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)


@dataclass
class QuestionCandidate:
    """从 Markdown 中切出的单道候选题。

    字段说明:
    candidate_id: 候选题临时编号。
    question_no: 识别到的题号。
    raw_markdown: 题目原始 Markdown 片段。
    stem_text: 展示和入库用题干。
    options_json: 选择题选项。
    answer_text: 答案文本。
    solution_text: 解析文本。
    question_type: 题型，取 choice、fill_blank、subjective、proof 或 unknown。
    source_line_start: 在全文 Markdown 中的起始行。
    source_line_end: 在全文 Markdown 中的结束行。
    source_page_start: 来源起始页。
    source_page_end: 来源结束页。
    """

    candidate_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    question_no: int | None = None
    raw_markdown: str = ""
    stem_text: str = ""
    options_json: dict[str, str] | None = None
    answer_text: str | None = None
    solution_text: str | None = None
    question_type: str = "unknown"  # 题型枚举值。
    source_line_start: int = 0
    source_line_end: int = 0
    source_page_start: int | None = None
    source_page_end: int | None = None


def clean_markdown(text: str) -> str:
    """清理 MinerU Markdown 中的基础噪声。

    参数:
    text: MinerU 输出的原始 Markdown。

    返回:
    统一换行、压缩空行并去掉明显噪声块后的 Markdown。
    """
    # 规则切题前先去掉明显 OCR 噪声和多余空行，降低题号检测误判率。
    # 统一换行格式。
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    # 去掉 OCR 产生的 details 噪声块。
    text = re.sub(
        r"<details>.*?</details>",
        "",
        text,
        flags=re.DOTALL,
    )
    # 连续三个以上空行压缩为两个空行。
    text = re.sub(r"\n{3,}", "\n\n", text)
    # 去掉每行尾部空白。
    text = "\n".join(line.rstrip() for line in text.split("\n"))
    return text.strip()


# 题号检测优先使用“强标记”，减少把选项、答案编号或章节号误切成题目。
_Q_NO_PATTERNS = [
    # 模式 1：行首的 “1.” / “1、” / “1)” / “1．”。
    re.compile(r"^(\d{1,3})[.、)．]\s*"),
    # 模式 2：“1 求...”，仅作为弱标记，后续还会结合上下文校验。
    re.compile(r"^(\d{1,3})\s+(?=\S)"),
    # 模式 3：“第1题” / “第 1 题”。
    re.compile(r"^第\s*(\d{1,3})\s*题[.、\s]?\s*"),
    # 模式 4：“例1” / “例 1” / “例题1”。
    re.compile(r"^(?:例|例题)\s*(\d{1,3})[.、\s]?\s*"),
    # 模式 5：“变式1” / “变式 1” / “变式训练1”。
    re.compile(r"^(?:变式|变式训练)\s*(\d{1,3})[.、\s]?\s*"),
]

# 常见伪题号过滤规则。
_FALSE_POSITIVE_PATTERNS = [
    # 年份：“2024年” / “2023 年”。
    re.compile(r"^(19|20)\d{2}\s*年"),
    # 小节编号：“1.1” / “2.3.1”。
    re.compile(r"^\d{1,2}\.\d{1,2}"),
    # 页码行：只有数字或极短内容。
    re.compile(r"^\d{1,3}\s*$"),
    # 日期形式：“2024.6” / “2023.12”。
    re.compile(r"^(19|20)\d{2}\.\d{1,2}"),
    # 章节或目录编号：“第一章” / “一、”。
    re.compile(r"^[一二三四五六七八九十]+[、.章]"),
]

# 选项识别：“A.” / “A、” / “A)” / “A ”。
_OPTION_PATTERN = re.compile(r"^([A-F])[.、)．\s]\s*(.*)", re.DOTALL)

_STRUCTURED_Q_NO_PATTERN = re.compile(
    r"^(?:第\s*\d{1,3}\s*题|例题?\s*\d{1,3}|变式(?:训练)?\s*\d{1,3})"
)
_NUMBERED_Q_NO_PATTERN = re.compile(r"^\d{1,3}[.、)．]")
_STANDALONE_ANSWER_HEADING = re.compile(r"^(?:参考答案|答案)[:：]?$")
_BOUNDARY_CUE_PATTERN = re.compile(
    r"(求|计算|证明|已知|若|设|如图|下列|选择|填空|解答|判断|化简|方程|函数|向量|概率|面积|周长|题|问题|值|的是|为\s*\(|为（)"
)

# 答案区标记。
_ANSWER_MARKERS = [
    "【答案】",
    "答案：",
    "答案:",
    "答案】",
    "参考答案：",
    "参考答案:",
    "【参考答案】",
    "故答案为",
    "答案是",
    "答案选",
]

# 解析区标记。
_SOLUTION_MARKERS = [
    "解析：",
    "解析:",
    "解：",
    "详解：",
    "解答：",
    "证明：",
    "【解析】",
    "【解答】",
    "【分析】",
]

_QUESTION_CUE_PATTERN = re.compile(
    r"(已知|求证|证明|求|计算|判断|选择|若|则|如图|下列|其中|"
    r"值为|坐标|取值范围|正确|错误|的是|是\(|是（|填空|设\s*[$A-Za-z\\])"
)

_SECTION_HEADING_PATTERN = re.compile(
    r"^#+\s*(?:"
    r"[一二三四五六七八九十]+[、.．]|"
    r"\d+\s*[.．、]\s*|"
    r"\(\d+\)|"
    r"学习目标|知识总结|经典例题|巩固练习|变式训练|课堂练习|课后练习"
    r")"
)


def _is_false_positive(line: str, num: int) -> bool:
    """判断题号候选行是否是伪题号。

    参数:
    line: 命中题号正则的原始行。
    num: 正则提取出的数字。

    返回:
    True 表示该行更像年份、页码或章节号，不应作为题目边界。
    """
    # 题号正则会命中年份、章节号、页码等，这里先做第一层业务过滤。
    stripped = line.strip()
    for pat in _FALSE_POSITIVE_PATTERNS:
        if pat.match(stripped):
            return True
    # 过大的数字通常不是题号。
    if num > 500:
        return True
    return False


def _looks_like_global_answer_heading(line: str) -> bool:
    """判断一行是否像整份文档的答案区标题。

    参数:
    line: 待判断行。

    返回:
    True 表示后续更可能是整卷答案，不再继续切题。
    """
    stripped = line.strip()
    if _STANDALONE_ANSWER_HEADING.match(stripped):
        return True
    if stripped.startswith(("答案：", "答案:", "参考答案：", "参考答案:")):
        return len(re.findall(r"\d{1,3}\s*[.、)]", stripped)) >= 2
    return False


def _looks_like_option_continuation(line: str) -> bool:
    """判断一行是否像上一选项的续写。

    参数:
    line: 待判断行。

    返回:
    True 表示可以并入上一选项文本。
    """
    stripped = line.strip()
    if not stripped:
        return False
    if stripped.startswith(tuple(_ANSWER_MARKERS + _SOLUTION_MARKERS)):
        return False
    if _OPTION_PATTERN.match(stripped):
        return False
    if _detect_question_number(stripped) is not None:
        return False
    if stripped.startswith(("（", "(", "注：", "注:", "说明：", "说明:")):
        return len(stripped) <= 40
    return (
        len(stripped) <= 80
        and not stripped.endswith(("。", "？", "！"))
        and not re.match(r"^[A-Z]\.", stripped)
    )


def _strip_question_number(line: str) -> str:
    """移除行首题号前缀。

    参数:
    line: 可能带题号的行。

    返回:
    去掉题号后的剩余文本。
    """
    stripped = line.strip()
    for pat in _Q_NO_PATTERNS:
        m = pat.match(stripped)
        if m:
            return stripped[m.end() :].strip()
    return stripped


def _has_following_option_sequence(next_lines: list[str]) -> bool:
    """判断后续行是否出现连续选项序列。

    参数:
    next_lines: 当前题号候选行之后的若干行。

    返回:
    True 表示后续至少有 A、B 连续选项，可增强题目边界可信度。
    """
    expected_options = ["A", "B", "C", "D", "E", "F"]
    matched_count = 0

    for line in next_lines:
        stripped = line.strip()
        if not stripped:
            continue
        if any(
            stripped.startswith(marker) for marker in _ANSWER_MARKERS + _SOLUTION_MARKERS
        ):
            break
        if _detect_question_number(stripped) is not None:
            break

        option_match = _OPTION_PATTERN.match(stripped)
        if not option_match:
            continue

        option_key = option_match.group(1)
        if option_key != expected_options[matched_count]:
            break

        matched_count += 1
        if matched_count >= 2:
            return True

    return False


def _line_starts_with_marker(line: str, markers: list[str]) -> bool:
    """判断一行是否以任一指定标记开头。

    参数:
    line: 待判断行。
    markers: 答案或解析等标记列表。

    返回:
    True 表示行首命中标记。
    """
    stripped = line.strip()
    return any(stripped.startswith(marker) for marker in markers)


def _inside_answer_or_solution_block(lines: list[str], line_idx: int) -> bool:
    """判断带编号行是否落在答案或解析块内部。

    参数:
    lines: 全文行列表。
    line_idx: 当前行下标。

    返回:
    True 表示该编号更可能属于答案/解析，不应作为新题。
    """
    # 答案/解析里经常出现“1. x=2”这类编号，不能当作新题边界。
    for prev_line in reversed(lines[max(0, line_idx - 8) : line_idx]):
        stripped = prev_line.strip()
        if not stripped:
            continue
        if _line_starts_with_marker(stripped, _SOLUTION_MARKERS + _ANSWER_MARKERS):
            return True
        if _STRUCTURED_Q_NO_PATTERN.match(stripped):
            return False
        if _looks_like_global_answer_heading(stripped):
            return True
        if _detect_question_number(stripped) is not None and _BOUNDARY_CUE_PATTERN.search(
            _strip_question_number(stripped)
        ):
            return False
    return False


def _looks_like_question_boundary(line: str, next_lines: list[str]) -> bool:
    """判断题号候选是否像真实题目边界。

    参数:
    line: 当前题号候选行。
    next_lines: 当前行之后的若干行。

    返回:
    True 表示有强题号标记、题目语义词或连续选项支撑。
    """
    # 题号只是候选信号，必须结合题目语义词或后续 A/B 选项序列确认。
    stripped = line.strip()
    if not stripped:
        return False
    if _OPTION_PATTERN.match(stripped):
        return False
    if _line_starts_with_marker(stripped, _ANSWER_MARKERS + _SOLUTION_MARKERS):
        return False
    if _STRUCTURED_Q_NO_PATTERN.match(stripped):
        return True

    rest = _strip_question_number(stripped)
    if len(rest) < 2:
        return False
    if _BOUNDARY_CUE_PATTERN.search(rest):
        return True
    # 数字题号（含 1. / 1、 / 1 求...）优先要求当前行呈现题目语义。
    # 对以公式、留空等弱题干开头的选择题，允许通过后续 A/B 选项序列确认边界。
    # 仍不再仅凭 `$` / `=` 认定为边界，避免把解析中的 "1. x=2"、答案表编号误切成新题。
    if _NUMBERED_Q_NO_PATTERN.match(stripped):
        return _has_following_option_sequence(next_lines)
    return False


def _validate_boundaries(
    boundaries: list[tuple[int, int]],
    lines: list[str],
) -> list[tuple[int, int]]:
    """用内容和题号连续性过滤噪声边界。

    参数:
    boundaries: 初步识别的边界列表，元素为行下标和题号。
    lines: 全文行列表。

    返回:
    通过业务校验的题目边界列表。
    """
    # 连续题号互相增强可信度；孤立、过密或落在答案区的边界会被过滤掉。
    if len(boundaries) <= 1:
        return boundaries

    validated: list[tuple[int, int]] = []
    for i, (line_idx, qno) in enumerate(boundaries):
        prev_qno = boundaries[i - 1][1] if i > 0 else None
        next_qno = boundaries[i + 1][1] if i + 1 < len(boundaries) else None
        prev_line = boundaries[i - 1][0] if i > 0 else None
        next_line = boundaries[i + 1][0] if i + 1 < len(boundaries) else None

        sequential_neighbor = (
            (prev_qno is not None and 0 < qno - prev_qno <= 3)
            or (next_qno is not None and 0 < next_qno - qno <= 3)
            or (prev_qno is not None and qno == 1 and prev_qno > qno)
            or (next_qno is not None and qno == 1 and next_qno > qno)
        )
        enough_body = (
            (next_line - line_idx >= 1)
            if next_line is not None
            else (len(lines) - line_idx >= 1)
        )
        not_too_dense = (
            prev_line is None or line_idx - prev_line > 1 or sequential_neighbor
        )
        looks_like_boundary = _looks_like_question_boundary(
            lines[line_idx], lines[line_idx + 1 : line_idx + 4]
        )
        if (
            enough_body
            and not_too_dense
            and not (
                not _STRUCTURED_Q_NO_PATTERN.match(lines[line_idx])
                and _inside_answer_or_solution_block(lines, line_idx)
                and not looks_like_boundary
            )
            and (looks_like_boundary or sequential_neighbor)
        ):
            validated.append((line_idx, qno))

    return validated


def _detect_question_number(line: str) -> int | None:
    """尝试从行首提取题号。

    参数:
    line: 待识别行。

    返回:
    题号数字；不是题号时返回 None。
    """
    stripped = line.strip()
    if not stripped:
        return None

    for pat in _Q_NO_PATTERNS:
        m = pat.match(stripped)
        if m:
            num = int(m.group(1))
            if not _is_false_positive(stripped, num):
                return num
    return None


def _extract_options(lines: list[str]) -> tuple[dict[str, str] | None, list[str]]:
    """从题目行中提取选择题选项。

    参数:
    lines: 单题片段行列表。

    返回:
    选项字典，以及移除选项后的剩余行。
    """
    # 选择题至少识别到两个选项才算 options；否则把这些文本留在题干里，交给人工复核。
    options: dict[str, str] = {}
    remaining: list[str] = []
    current_key: str | None = None

    for line in lines:
        m = _OPTION_PATTERN.match(line.strip())
        if m:
            key = m.group(1)
            value = m.group(2).strip()
            if key in ("A", "B", "C", "D", "E", "F"):
                options[key] = value
                current_key = key
                continue
        elif (
            current_key
            and line.strip()
            and _looks_like_option_continuation(line)
        ):
            # 当前行看起来是上一选项的续写，合并到上一选项。
            options[current_key] += " " + line.strip()
            continue

        current_key = None
        remaining.append(line)

    return (options if len(options) >= 2 else None), remaining


def _extract_answer_solution(
    lines: list[str],
) -> tuple[str | None, str | None, list[str]]:
    """从题目行中提取答案和解析。

    参数:
    lines: 单题片段行列表。

    返回:
    答案文本、解析文本，以及剩余题干行。
    """
    # 只按明确的“答案/解析/解答”标记拆分，避免凭内容猜测答案导致原文失真。
    answer_text: str | None = None
    solution_text: str | None = None
    stem_lines: list[str] = []

    answer_lines: list[str] = []
    solution_lines: list[str] = []

    mode = "stem"  # 解析状态：题干 → 答案 → 解析。

    for line in lines:
        stripped = line.strip()

        # 命中答案标记后，后续内容先归入答案区。
        if mode in ("stem",) and any(stripped.startswith(m) for m in _ANSWER_MARKERS):
            mode = "answer"
            # 去掉标记本身，只保留标记后的正文。
            for marker in _ANSWER_MARKERS:
                if stripped.startswith(marker):
                    rest = stripped[len(marker) :].strip()
                    if rest:
                        answer_lines.append(rest)
                    break
            continue

        # 命中解析标记后，后续内容归入解析区。
        if mode in ("stem", "answer") and any(
            stripped.startswith(m) for m in _SOLUTION_MARKERS
        ):
            mode = "solution"
            for marker in _SOLUTION_MARKERS:
                if stripped.startswith(marker):
                    rest = stripped[len(marker) :].strip()
                    if rest:
                        solution_lines.append(rest)
                    break
            continue

        if mode == "stem":
            stem_lines.append(line)
        elif mode == "answer":
            answer_lines.append(line)
        elif mode == "solution":
            solution_lines.append(line)

    if answer_lines:
        answer_text = "\n".join(answer_lines).strip() or None
    if solution_lines:
        solution_text = "\n".join(solution_lines).strip() or None

    return answer_text, solution_text, stem_lines


def _normalize_display_text(text: str | None) -> str | None:
    """把应直接展示的 Markdown 转义还原成普通题目文本。

    参数:
    text: 题干、选项、答案或解析文本。

    返回:
    还原填空线等转义后的文本。
    """
    if text is None:
        return None
    # MinerU 会把填空线转义成 \_\_\_\_；审核时应看到 ____。
    return text.replace(r"\_", "_")


def _normalize_options(options: dict[str, str] | None) -> dict[str, str] | None:
    """规范化选择题选项展示文本。

    参数:
    options: 原始选项字典。

    返回:
    还原转义后的选项字典；无选项时返回 None。
    """
    if options is None:
        return None
    return {key: _normalize_display_text(value) or "" for key, value in options.items()}


def _infer_question_type(
    options: dict[str, str] | None,
    stem: str,
) -> str:
    """根据选项和题干推断题型。

    参数:
    options: 已识别的选择题选项。
    stem: 题干文本。

    返回:
    choice、proof、fill_blank、subjective 或 unknown。
    """
    # 题型推断采用保守规则：有选项优先选择题，其次证明/填空，否则作为解答题草稿。
    if options:
        return "choice"
    # 出现“证明”关键词时优先作为证明题。
    if "证明" in stem:
        return "proof"
    # 填空线和填空提示词优先作为填空题。
    if "___" in stem or "填空" in stem or "（  ）" in stem or "(  )" in stem:
        return "fill_blank"
    # 有题干但无法进一步判断时，按解答题草稿处理。
    if stem.strip():
        return "subjective"
    return "unknown"


def _is_section_heading(line: str) -> bool:
    """判断一行是否是非题目教学小节标题。

    参数:
    line: 待判断 Markdown 行。

    返回:
    True 表示行首是学习目标、知识总结等小节标题。
    """
    stripped = line.strip()
    if not stripped.startswith("#"):
        return False
    return bool(_SECTION_HEADING_PATTERN.match(stripped))


def _find_section_cutoff(lines: list[str]) -> int:
    """查找候选题片段吞入下一教学小节的位置。

    参数:
    lines: 单题候选片段行列表。

    返回:
    应保留的截止行下标。
    """
    for idx, line in enumerate(lines[1:], start=1):
        if _is_section_heading(line):
            return idx
    return len(lines)


def _is_non_question_candidate(candidate: QuestionCandidate) -> bool:
    """判断候选题是否其实是教学目标或讲义提纲。

    参数:
    candidate: 待过滤候选题。

    返回:
    True 表示不应作为题目草稿入库。
    """
    # 讲义里“学习目标/知识总结”常被题号规则扫到，这里做最后一道非题过滤。
    stem = re.sub(r"\s+", "", candidate.stem_text or "")
    raw = re.sub(r"\s+", "", candidate.raw_markdown or "")
    text = stem or raw
    if not text:
        return True

    learning_prefixes = (
        "理解", "掌握", "了解", "认识", "会用", "能够", "熟悉",
    )
    if len(text) <= 80 and text.startswith(learning_prefixes):
        return True

    if text.startswith(("学习目标", "知识总结")):
        return True

    if _QUESTION_CUE_PATTERN.search(text):
        return False

    return False


def split_markdown(markdown_text: str) -> list[QuestionCandidate]:
    """把完整 Markdown 文档切成候选题列表。

    参数:
    markdown_text: MinerU 产出的 full.md 全文。

    返回:
    规则切题得到的候选题列表。
    """
    # 规则切题主要用于测试和 LLM prompt 参考；生产结果仍以 LLM 页切题为主。
    cleaned = clean_markdown(markdown_text)
    lines = cleaned.split("\n")

    # 第 0 步：查找整份文档的答案区边界。
    # 只有独立“答案/参考答案”标题会结束题目区；行内“答案：/解析：”仍属于当前题。
    doc_answer_line = len(lines)
    for idx, line in enumerate(lines):
        if _looks_like_global_answer_heading(line):
            doc_answer_line = idx
            break

    # 第 1 步：只在题目区内识别题目边界。
    question_area = lines[:doc_answer_line]
    boundaries: list[tuple[int, int]] = []  # 元素为行下标和题号。

    for idx, line in enumerate(question_area):
        qno = _detect_question_number(line)
        if qno is not None and _looks_like_question_boundary(
            line, question_area[idx + 1 : idx + 4]
        ):
            boundaries.append((idx, qno))

    if not boundaries:
        logger.warning("No question boundaries detected in markdown")
        return []

    # 第 2 步：用连续性校验过滤孤立或过密的误检边界。
    validated = _validate_boundaries(boundaries, lines)

    if not validated:
        logger.warning("All question boundaries filtered out by continuity check")
        return []

    # 第 3 步：按边界逐题提取字段。
    candidates: list[QuestionCandidate] = []

    for i, (start_idx, qno) in enumerate(validated):
        # 每个候选题的边界由当前题号到下一个题号；文档级答案区不参与切题。
        end_idx = validated[i + 1][0] if i + 1 < len(validated) else doc_answer_line
        question_lines = lines[start_idx:end_idx]

        # 第一行去掉题号前缀，题干展示不再重复显示编号。
        question_lines[0] = _strip_question_number(question_lines[0])

        # 去掉题目片段尾部空行。
        while question_lines and not question_lines[-1].strip():
            question_lines.pop()

        if not question_lines:
            continue

        cutoff = _find_section_cutoff(question_lines)
        question_lines = question_lines[:cutoff]

        while question_lines and not question_lines[-1].strip():
            question_lines.pop()

        if not question_lines:
            continue

        raw_md = _normalize_display_text("\n".join(question_lines)) or ""

        # 从题目片段中提取选项、答案、解析和题干。
        options, remaining = _extract_options(question_lines)
        answer_text, solution_text, stem_lines = _extract_answer_solution(remaining)

        options = _normalize_options(options)
        answer_text = _normalize_display_text(answer_text)
        solution_text = _normalize_display_text(solution_text)

        stem_text = (_normalize_display_text("\n".join(stem_lines)) or "").strip()
        if not stem_text:
            stem_text = raw_md  # 题干拆分失败时回退到原始片段。

        q_type = _infer_question_type(options, stem_text)

        candidate = QuestionCandidate(
            question_no=qno,
            raw_markdown=raw_md,
            stem_text=stem_text,
            options_json=options,
            answer_text=answer_text,
            solution_text=solution_text,
            question_type=q_type,
            source_line_start=start_idx,
            source_line_end=start_idx + len(question_lines) - 1,
        )
        if _is_non_question_candidate(candidate):
            continue
        candidates.append(candidate)

    logger.info("Split markdown into %d question candidates", len(candidates))
    return candidates
