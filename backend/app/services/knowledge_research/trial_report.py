"""python -m app.services.knowledge_research.trial_report 仅重算本地试跑，不调用模型。"""

import argparse
from collections import Counter, defaultdict
import csv
from html import escape
from pathlib import Path
import random
from statistics import mean

from .family_trial import (
    DIR,
    GOLD,
    OUT,
    SEED,
    Prompt,
    read_journal,
    pilot,
    read_json,
    write_json,
)
from .gold.build import katex_assets
from .gold.score import disposition, multilabel
from .trial_sample import MANIFEST


def scores(keys, gold, labels, rules, catalog):
    common = [k for k in keys if k in labels]
    # 全部目标都进入召回分母，无回答未交付任何正确标签。分层统计仍单列失败。
    delivered = {k: labels.get(k, {"families": []}) for k in keys}
    return {
        "目标数": len(keys),
        "未决数": len(keys) - len(common),
        "AI全量未决按漏标": multilabel(keys, gold, delivered, "families", catalog),
        "AI": multilabel(common, gold, labels, "families", catalog),
        "规则": multilabel(common, gold, rules, "families", catalog),
        "规则完整分母": multilabel(keys, gold, rules, "families", catalog),
    }


def distribution(group, labels):
    hits = [len(labels[q["id"]]["families"]) for q in group if q["id"] in labels]
    return {
        "总数": len(group),
        "有效": len(hits),
        "失败": len(group) - len(hits),
        "平均族数": mean(hits) if hits else None,
        "零归属数": hits.count(0),
        "零归属比例": hits.count(0) / len(hits) if hits else None,
    }


def summarize(rows):
    reported = [r for r in rows if r["micros"] is not None]
    return dict(
        尝试=len(rows),
        重试=sum(r["attempt"] > 1 for r in rows),
        状态=dict(Counter(r["status"] for r in rows)),
        无用量回执=len(rows) - len(reported),
        输入=sum(r["input"] for r in reported),
        输出=sum(r["output"] for r in reported),
        已报告缓存输入=sum(r["cached"] or 0 for r in reported),
        目录价人民币=sum(r["micros"] for r in reported) / 1e6,
    )


def review(items, labels, prompt, main_path):
    rng = random.Random(SEED)
    groups = defaultdict(list)
    for q in items:
        if q["id"] in labels:
            groups[q["grade"], q["layer"]].append(q)
    picked = [q for group in groups.values() for q in rng.sample(group, 3)]
    picked += rng.sample(
        [q for g in groups.values() for q in g if q not in picked], 30 - len(picked)
    )
    html = [
        '<!doctype html><meta charset="utf-8"><title>归类试跑人工抽查</title>'
        "<style>body{max-width:48rem;margin:auto;line-height:1.7;padding:2rem;overflow-wrap:anywhere}article{border-top:1px solid #aaa;margin:2rem 0;break-inside:avoid}img{max-width:100%}p{white-space:pre-wrap}</style>"
        "<h1>归类试跑人工抽查 · 30 题</h1><p>按层随机抽取，题面与模型意见分列。请核对漏标、误标、章节和课程范围。</p>"
    ]
    for i, q in enumerate(picked, 1):
        label = labels[q["id"]]
        html.append(
            f"<article><h2>{i}. {escape(q['grade'])} · {escape(q['layer'])}</h2>"
            f"<small>{escape(q['id'])}</small><p>{escape(q['stem'])}</p>"
        )
        for opt in q["options"]:
            html.append(f"<div>{escape(opt['label'])}. {escape(opt['text'])}</div>")
        for image in q["images"]:
            if not image["src"].startswith("data:image/"):
                raise ValueError("非本地图片")
            html.append(f'<img alt="题图" src="{escape(image["src"])}">')
        scope = {True: "课程内", False: "课程外", None: "待核"}[label["in_course"]]
        html.append(f"<h3>AI 判断 · {scope}</h3>")
        for m in label["matches"]:
            code = m["family_id"]
            name = prompt.families[code]["canonical_name"]
            html.append(
                f"<p><b>{escape(code + ' ' + name)}</b><br>{escape(m['reason'])}</p>"
            )
        if not label["matches"]:
            html.append("<p>无归属</p>")
        nodes = [code + " " + prompt.nodes[code] for code in label["chapters"]]
        html.append(
            f"<p>{escape(label['note'])}</p><p>涉及章节　{escape('、'.join(nodes) or '未指明')}</p></article>"
        )
    css, js, license_text = katex_assets(main_path)
    html.extend(
        [
            "<!--" + license_text + "--><style>" + css + "</style>",
            "<script>" + js + "</script>",
            r"""<script>renderMathInElement(document.body,{delimiters:[
          ["$$","$$",true],["$","$",false],["\\(","\\)",false],["\\[","\\]",true]
        ].map(([left,right,display])=>({left,right,display})),trust:false,throwOnError:false,strict:"ignore"});</script>""",
        ]
    )
    (DIR / "人工抽查30题.html").write_text("\n".join(html), encoding="utf-8")


def predictions(rows, stage):
    return {
        r["id"]: dict(
            result,
            matches=result["families"],
            families=[v["family_id"] for v in result["families"]],
            stage=stage,
        )
        for r in rows
        if r["stage"] == stage and r["status"] == "ok"
        for result in [r["result"]]
    }


def main(main_path):
    prompt = Prompt()
    items = read_json(DIR / "sample.json")
    if [q["id"].split("/")[0] for q in items] != read_json(MANIFEST):
        raise ValueError("样本与冻结清单不符")
    sample = items[180:]
    first = {q["id"] for q in pilot(items)}
    rows = read_journal(DIR / "调用.jsonl")
    if {r["id"] for r in rows if r["stage"] == "direct"} != {q["id"] for q in items}:
        raise ValueError("完整试跑未结束")
    direct = predictions(rows, "direct")
    narrow = predictions(rows, "narrow")
    # 两段法只作对照，预先指定的直接法用于全样本主指标。
    labels = direct
    write_json(DIR / "归类结果.json", labels)
    gold = {r["id"]: r for r in read_json(GOLD)}
    rules = read_json(OUT / "单调性_v2/predictions.json")
    groups = defaultdict(list)
    for q in sample:
        for key in ("全样本", q["grade"], q["layer"], q["grade"] + "/" + q["layer"]):
            groups[key].append(q)
    strata = {key: distribution(group, labels) for key, group in groups.items()}
    write_json(DIR / "分层.json", strata)
    valid = [k for k, r in gold.items() if disposition(r) == "有效"]
    stats = {}
    for group, keys in [
        ("全部", list(gold)),
        ("有效", valid),
        ("未参与预试", [k for k in gold if k not in first]),
    ]:
        detail = scores(keys, gold, labels, rules, prompt.families)
        write_json(DIR / f"评分_{group}.json", detail)
        stats[group] = {
            key: val
            if not isinstance(val, dict)
            else {k: v for k, v in val.items() if not k.startswith("逐")}
            for key, val in detail.items()
        }
    comparison = {}
    both = first & direct.keys() & narrow.keys()
    for title, method, stages in [
        ("直接", direct, {"direct"}),
        ("两段", narrow, {"route", "narrow"}),
    ]:
        scored = multilabel(sorted(both & gold.keys()), gold, method, "families", [])
        comparison[title] = summarize(
            [r for r in rows if r["id"] in first and r["stage"] in stages]
        ) | {
            "完成": len(first & method.keys()),
            "同题评分数": scored["评估数"],
            "微平均": scored["微平均"],
            "按题Jaccard": scored["宏平均（按题）"]["jaccard"],
        }
    comparison["同题数"] = len(both)
    comparison["集合相同"] = sum(
        set(direct[k]["families"]) == set(narrow[k]["families"]) for k in both
    )
    write_json(DIR / "首批对照.json", comparison)
    cost = summarize(rows)
    extra = summarize([r for r in rows if r["id"] not in first])
    ids = {q["id"] for q in sample}
    mixed = summarize([r for r in rows if r["id"] in ids and r["stage"] == "direct"])
    # 排除预试的 10 题，按同一思考档的 310 题外推，避免定向单调性金标影响。
    regular = summarize([r for r in rows if r["id"] in ids - first])
    rule_topics = read_json(DIR / "抽样汇总.json")["逐题规则专题"]
    empty = [q for q in sample if not rule_topics[q["id"].split("/")[0]]]
    actual_topics = Counter(
        t
        for q in sample
        if q["id"] in labels
        for t in sorted(
            {prompt.families[f]["topic"] for f in labels[q["id"]]["families"]}
        )
    )
    report = dict(
        费用=cost,
        首批对照=comparison,
        扩批480=extra,
        分层320=mixed,
        扩批口径12万题人民币=extra["目录价人民币"] * 250,
        分层口径12万题人民币=mixed["目录价人民币"] * 375,
        同档分层310=regular,
        同档分层12万题人民币=regular["目录价人民币"] * 120000 / len(ids - first),
        规则零候选的AI归属=distribution(empty, labels),
        AI命中专题题数=dict(actual_topics),
        未命中专题=sorted(prompt.topics - actual_topics.keys()),
        未决=sorted({q["id"] for q in items} - labels.keys()),
        评分=stats,
        分层=strata,
    )
    write_json(DIR / "汇总.json", report)
    with (DIR / "调用明细.csv").open("w", encoding="utf-8-sig", newline="") as out:
        writer = csv.DictWriter(
            out,
            fieldnames="id stage attempt at model thinking status http input cached output catalog input_cny output_cny micros".split(),
            extrasaction="ignore",
        )
        writer.writeheader()
        for r in rows:
            writer.writerow({"thinking": "max", **r})
    review(sample, labels, prompt, main_path)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--main", required=True, type=Path)
    main(parser.parse_args().main)
