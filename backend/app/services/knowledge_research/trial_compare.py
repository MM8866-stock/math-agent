"""在 backend 运行 python -m app.services.knowledge_research.trial_compare。

仅读取两轮直接法的离线产物和原始预标，不重新抽样或调用模型。
"""

from collections import defaultdict
from statistics import mean

from .family_trial import DIR, GOLD, Prompt, read_journal, read_json, write_json
from .gold.consensus import sources, votes
from .gold.score import labels, multilabel, predictions
from .trial_gpt63 import DEST as REPORT, TARGET, frozen, summary
from .trial_report import distribution, scores, predictions as from_rows


def three_way(gold, by_source):
    """核对原始四方投票，再去掉 Codex。每一方对同一题族最多投一票。"""
    others = ("kiro", "antigravity", "claude")
    if set(by_source) != {*others, "codex"} or any(
        rows.keys() != gold.keys() for rows in by_source.values()
    ):
        raise ValueError("四方来源与共识清单不一致")

    def selected(key, names):
        counts = votes([by_source[name][key] for name in names], "families")
        return sorted(code for code, n in counts.items() if n >= 2)

    result = {}
    for key, record in gold.items():
        if selected(key, by_source) != sorted(record["families"]):
            raise ValueError(f"重算四方题族与冻结共识不一致 {key}")
        result[key] = {"families": selected(key, others)}
    return result


def compare_sample(items, gpt, deepseek, catalog):
    """无金标分层只比较共同有效回答，失败与显式零归属分列。"""
    paired = [q for q in items if q["id"] in gpt and q["id"] in deepseek]
    keys = [q["id"] for q in paired]
    comparison = multilabel(keys, deepseek, gpt, "families", catalog)
    per_item = {k: v["jaccard"] for k, v in comparison["逐题"].items()}
    topics = defaultdict(list)
    for key in keys:
        left, right = set(gpt[key]["families"]), set(deepseek[key]["families"])
        groups = defaultdict(set)
        for code in left | right:
            groups[catalog[code]["topic"]].add(code)
        for name, union in groups.items():
            topics[name].append(
                (
                    len(left & right & union) / len(union),
                    len(union - right),
                    len(union - left),
                )
            )
    by_topic = {}
    for name, rows in sorted(topics.items()):
        by_topic[name] = {
            "涉及题数": len(rows),
            "分歧题数": sum(j < 1 for j, _, _ in rows),
            "按题Jaccard": mean(j for j, _, _ in rows),
            "仅GPT标签数": sum(n for _, n, _ in rows),
            "仅DeepSeek标签数": sum(n for _, _, n in rows),
        }
    methods = {"GPT-6.3": gpt, "DeepSeek": deepseek}
    return {
        "说明": (
            "按题Jaccard仅计双方有效回答，双空计1。各自分布按各自有效回答计算。"
            "专题取两方所选题族的并集，按题在专题内单独比较，同一题可涉及多个专题。"
        ),
        "共同有效": len(keys),
        "按题Jaccard": comparison["宏平均（按题）"]["jaccard"],
        "完全相同": sum(j == 1 for j in per_item.values()),
        "完全不相交": sum(j == 0 for j in per_item.values()),
        **{name: distribution(items, data) for name, data in methods.items()},
        "共同有效分布": {
            name: distribution(paired, data) for name, data in methods.items()
        },
        "专题": by_topic,
        "逐题": {q["id"]: per_item.get(q["id"]) for q in items},
    }


def benchmark(gold, gpt, deepseek, rules, catalog):
    result = {}
    for name, data in (("GPT-6.3", gpt), ("DeepSeek", deepseek), ("规则", rules)):
        detail = scores(list(gold), gold, data, rules, catalog)
        full = detail["AI全量未决按漏标"]
        result[name] = {
            "评估数": full["评估数"],
            "未决数": detail["未决数"],
            "微平均": full["微平均"],
            "按题Jaccard": full["宏平均（按题）"]["jaccard"],
        }
    return result


def main():
    prompt = Prompt()
    catalog = prompt.families
    items = frozen(prompt)
    keys = [q["id"] for q in items]
    gold = labels(GOLD, keys[:180], catalog)
    _, by_source = sources()
    reduced = three_way(gold, by_source)
    rules = predictions(GOLD.parent / "predictions.json", gold, catalog)
    if rules.keys() != gold.keys() or any(
        r["families"] is None for r in rules.values()
    ):
        raise ValueError("规则预测不完整")

    def direct(folder):
        data = predictions(folder / "归类结果.json", keys, catalog)
        if any(p["stage"] != "direct" or p["families"] is None for p in data.values()):
            raise ValueError("应仅含直接法有效回答")
        return data

    gpt = direct(REPORT)
    deepseek = direct(DIR)
    rows = read_journal(REPORT / "调用.jsonl")
    expected = {
        r["id"]: r["sha256"]
        for r in read_journal(DIR / "调用.jsonl")
        if r["stage"] == "direct"
    }
    if (
        {r["id"] for r in rows} != set(keys)
        or any(
            r["stage"] != "direct"
            or r["model"] != TARGET
            or r["sha256"] != expected[r["id"]]
            or (r["status"] == "ok" and r["returned_model"] != TARGET)
            for r in rows
        )
        or from_rows(rows, "direct") != gpt
    ):
        raise ValueError("GPT 直接法流水、模型或结果不符")
    usage = summary(rows)
    four = benchmark(gold, gpt, deepseek, rules, catalog)
    previous = read_json(DIR / "汇总.json")["评分"]["全部"]
    for name, field in (("DeepSeek", "AI全量未决按漏标"), ("规则", "规则完整分母")):
        if (
            four[name]["微平均"] != previous[field]["微平均"]
            or four[name]["按题Jaccard"] != previous[field]["宏平均（按题）"]["jaccard"]
        ):
            raise ValueError(f"{name} 未复现上一轮完整分母成绩")

    sample = compare_sample(items[180:], gpt, deepseek, catalog)
    write_json(REPORT / "调用统计.json", usage)
    write_json(REPORT / "逐题Jaccard.json", sample.pop("逐题"))
    write_json(REPORT / "三方共识.json", reduced)
    write_json(
        REPORT / "汇总.json",
        {
            "说明": (
                "180题均按全量评分，未决按漏标。四方共识含同模型 Codex，可能抬高 GPT 成绩。"
                "三方仅保留 Kiro、Antigravity、Claude 至少两方选择的题族。两套均为模型共识。"
            ),
            "调用统计": usage,
            "四方": four,
            "三方": benchmark(reduced, gpt, deepseek, rules, catalog),
            "去Codex后变化题数": sum(
                sorted(gold[k]["families"]) != reduced[k]["families"] for k in gold
            ),
            "三方零归属数": sum(not r["families"] for r in reduced.values()),
            "分层320": sample,
        },
    )


if __name__ == "__main__":
    main()
