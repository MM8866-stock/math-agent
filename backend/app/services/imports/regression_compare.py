"""固定回归样本的黄金结果与对比（纯函数，不访问数据库、不调用模型）。

换提示词、换模型、调阈值之前，用同一批固定样本重新导入，再与已确认的黄金结果对比，
用差异清单代替逐卷人工巡检。黄金结果只保存摘要（开头、长度、规范化哈希、结构计数），
不保存题目全文。

判定分三档：
- 回归：题缺失或多出、题型变化、结构计数（选项数、配图数）变化、原来有内容的字段变空。
  这些是确定性的退化，对比命令以非零状态退出。
- 变化：规范化后的字段内容仍不同。模型输出本就有随机性，差异需要人看，只报告不判失败。
- 格式差异：只在公式排版（`\\left`、`\\,`、全半角标点、填空线写法等）上不同，规范化后一致，只计数。
"""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import re
import unicodedata

TEXT_FIELDS = ("stem_text", "answer_text", "solution_text")
HEAD_LENGTH = 30


def _normalize(value: object) -> str:
    return re.sub(r"\s+", "", str(value or ""))


def _digest(value: object) -> str:
    return hashlib.sha256(_normalize(value).encode()).hexdigest()


_LATEX_SPACING = re.compile(r"\\(?:left|right|bigl|bigr|Bigl|Bigr|big|Big|displaystyle|quad|qquad|,|;|:|!| )")
_SYNONYMS = (("\\geq", "\\ge"), ("\\leq", "\\le"), ("\\neq", "\\ne"))
_BLANKS = re.compile(r"\\underline\{[^{}]*\}|_{2,}")


def canonical(value: object) -> str:
    """去掉不影响含义的排版差异：全半角、公式间距与定界符大小、填空线写法、花括号与空白。"""
    text = unicodedata.normalize("NFKC", str(value or "")).replace("。", ".")
    text = _BLANKS.sub("_", text)
    text = _LATEX_SPACING.sub("", text)
    for long, short in _SYNONYMS:
        text = text.replace(long, short)
    return re.sub(r"[\s${}]+", "", text)


def summarize(row: dict) -> dict:
    """把一道题压缩为黄金摘要。row 需含 source_order、question_type 及各文本字段。"""
    options = row.get("options_json") or []
    figures = row.get("figures") or []
    summary = {
        "source_order": int(row["source_order"]),
        "question_type": str(getattr(row.get("question_type"), "value", row.get("question_type"))),
        "options": len(options) if isinstance(options, (list, dict)) else 0,
        "figures": len(figures) if isinstance(figures, (list, dict)) else 0,
        "verified": bool(row.get("verified", True)),
    }
    for name in TEXT_FIELDS:
        text = _normalize(row.get(name))
        summary[name] = {
            "length": len(text), "head": text[:HEAD_LENGTH], "sha256": _digest(text) if text else "",
            "canonical_sha256": _digest(canonical(row.get(name))) if text else "",
        }
    return summary


def capture(rows: list[dict]) -> list[dict]:
    """按题序生成黄金摘要列表。"""
    return [summarize(row) for row in sorted(rows, key=lambda item: int(item["source_order"]))]


@dataclass
class Comparison:
    """一次对比的结果。"""

    expected: int
    actual: int
    identical: int = 0
    format_only: int = 0
    regressions: list[str] = field(default_factory=list)
    changes: list[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        """没有确定性退化即视为通过；内容变化只提示。"""
        return not self.regressions

    def render(self) -> str:
        """生成面向人的对比摘要。"""
        lines = [f"题数 期望 {self.expected} / 实际 {self.actual}；完全一致 {self.identical}；格式差异 {self.format_only}；"
                 f"回归 {len(self.regressions)}；内容变化 {len(self.changes)}"]
        lines += [f"  [回归] {item}" for item in self.regressions]
        lines += [f"  [变化] {item}" for item in self.changes]
        return "\n".join(lines)


def compare(gold: list[dict], rows: list[dict]) -> Comparison:
    """把本次导入结果与黄金摘要逐题对比。"""
    actual = {summary["source_order"]: summary for summary in capture(rows)}
    expected = {item["source_order"]: item for item in gold}
    result = Comparison(expected=len(expected), actual=len(actual))
    for order in sorted(expected.keys() | actual.keys()):
        want, got = expected.get(order), actual.get(order)
        if got is None:
            result.regressions.append(f"第 {order} 题缺失")
            continue
        if want is None:
            result.regressions.append(f"第 {order} 题是黄金结果里没有的多余题")
            continue
        problems, changed, formatted = [], [], False
        if want["question_type"] != got["question_type"]:
            problems.append(f"题型 {want['question_type']} → {got['question_type']}")
        for name in ("options", "figures"):
            if want[name] != got[name]:
                problems.append(f"{name} 数量 {want[name]} → {got[name]}")
        for name in TEXT_FIELDS:
            before, after = want[name], got[name]
            if before["sha256"] and not after["sha256"]:
                problems.append(f"{name} 原有内容现为空")
            elif before["sha256"] != after["sha256"] and want.get("verified", True):
                # 旧黄金文件没有规范化摘要时退回原哈希，不凭空放宽。
                if before.get("canonical_sha256") and before["canonical_sha256"] == after["canonical_sha256"]:
                    formatted = True
                    continue
                changed.append(f"{name} 内容不同（长度 {before['length']} → {after['length']}，开头：{after['head'] or '空'}）")
        result.regressions += [f"第 {order} 题 {item}" for item in problems]
        result.changes += [f"第 {order} 题 {item}" for item in changed]
        if not problems and not changed:
            result.format_only += formatted
            result.identical += not formatted
    return result


def dumps(summaries: list[dict]) -> str:
    """稳定序列化，便于提交与比较。"""
    return json.dumps(summaries, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
