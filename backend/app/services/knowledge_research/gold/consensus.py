"""对同一小问的四份已校验、已统一口径的独立预标投票。"""

from collections import Counter

from .sample import GRADES


def consensus(records):
    """返回可导入的预填记录和不足三票的维度。待核值仅供页面展示。"""
    if len(records) != 4 or len({r["id"] for r in records}) != 1:
        raise ValueError("每个小问须有四份预标")
    first = Counter(r["first"] for r in records)
    mentions = Counter(f for r in records for f in set(r["families"]))
    # 首选票数相同时依次看提及人数、编号，避免按标注者输入顺序破同票。
    families = sorted(
        (f for f, count in mentions.items() if count >= 2),
        key=lambda f: (-first[f], -mentions[f], f),
    )
    types = Counter(tuple(sorted(r["types"])) for r in records)
    selected = min(types, key=lambda t: (-types[t], t))
    grades = sorted((r["grade"] for r in records), key=GRADES.index)
    issues = [r for r in records if r["issue"]]
    counts = {
        "首选题族": max(first.values()),
        "细分题型": types[selected],
        "难度": grades.count(grades[1]),
        "题目问题": max(len(issues), 4 - len(issues)),
    }
    pending = [name for name, count in counts.items() if count < 3]
    need = first[""] >= 3
    if len(issues) >= 3:
        kinds = Counter(r["issue"] for r in issues)
        issue = next((k for k, n in kinds.items() if n >= 3), "其他问题")
    else:
        issue = ""

    def notes(key):
        return "；".join(dict.fromkeys(r[key] for r in records if r[key]))

    return {
        "id": records[0]["id"],
        "families": families,
        "first": families[0] if families else "",
        "types": list(selected),
        "other": notes("other") if "other" in selected else "",
        "need": need,
        "newNote": notes("newNote") if need else "",
        "grade": grades[1],
        "issue": issue,
        "issueNote": notes("issueNote") if issue else "",
        "uncertain": bool(pending),
    }, pending
