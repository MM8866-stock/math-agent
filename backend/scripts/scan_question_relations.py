"""只读生成同题、改写与变式候选。研究关系永不作为 merge_questions 的写入清单。"""

import argparse
from collections import defaultdict
import csv
from hashlib import sha256
import json
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import text  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.database import sync_engine  # noqa: E402
from scripts.merge_questions import IMAGES, images_for, verify_files  # noqa: E402

QUESTIONS = """
SELECT id, question_number, subject, question_type, stem_text, options_json, figures,
       formulas, created_by_job_id, version
FROM questions WHERE merged_into_id IS NULL AND quality_status='active'
AND subject IN ('math','数学') ORDER BY question_number
"""
OCCURRENCES = """
SELECT pq.question_id, p.id, p.grade, p.region
FROM paper_questions pq JOIN papers p ON p.id=pq.paper_id
JOIN questions q ON q.id=pq.question_id
WHERE q.merged_into_id IS NULL AND q.quality_status='active' AND q.subject IN ('math','数学')
"""
_TOKEN = re.compile(r"\\[a-zA-Z]+|[a-zA-Z]+|[0-9]+(?:\.[0-9]+)?")


def digest(value):
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return sha256(raw.encode()).hexdigest()


def template(stem, *, numeric):
    """重复的变量/数值必须按相同次序一一对应。仅作候选，绝不推断数学等价。"""
    tokens = {}
    parts = []
    start = 0
    for match in _TOKEN.finditer(stem):
        word = match[0]
        if (word[0].isdigit() if numeric else len(word) == 1 and word in "abcdfghklmnpqrstuvwxyz"):
            parts.append(stem[start:match.start()])
            parts.append(tokens.setdefault(word, len(tokens)))
            start = match.end()
    if not tokens:
        return None
    return (*parts, stem[start:])


def write_csv(path, columns, rows):
    with path.open("x", newline="", encoding="utf-8-sig") as stream:
        writer = csv.writer(stream)
        writer.writerow(columns)
        writer.writerows(rows)


def read_snapshot(database):
    url = sync_engine.url
    if url.host not in {"localhost", "127.0.0.1", "::1"} or database != url.database:
        raise ValueError("仅扫描本机配置库")
    with Session(sync_engine) as db, db.begin():
        db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        name, ro, stamp = db.execute(text(
            "SELECT current_database(), current_setting('transaction_read_only'), now()"
        )).one()
        if name != database or ro != "on":
            raise RuntimeError("数据库或只读标志错误")
        refs = defaultdict(list)
        for ref in db.execute(text(IMAGES + " order by r.question_id,r.position")):
            refs[ref.question_id].append(ref)
        sources = defaultdict(list)
        for q, paper, grade, region in db.execute(text(OCCURRENCES)):
            sources[q].append((paper, grade or "未标注", region or "未标注"))
        rows = db.execute(text(QUESTIONS)).mappings().all()
    return stamp, rows, refs, sources


def family_index(path, records, dst):
    """只连接研究题族中输入摘要仍匹配的正例。反例、过期记录单列。"""
    output = set()
    for family in json.loads(path.read_text(encoding="utf-8")):
        for field in ("evidence", "counterexamples"):
            for evidence in family[field]:
                q = evidence["question_id"]
                item = records.get(q)
                current = bool(item and item[2] == evidence["question_input_hash"])
                output.add((family["key"], family["status"], field, q, item[0] if item else "", current))
    write_csv(dst / "题族证据.csv", ("题族", "研究状态", "证据类型", "题目ID", "题号", "原题面仍匹配"), sorted(output))
    return dict(total=len(output), current_positive=sum(r[2] == "evidence" and r[-1] for r in output))


def scan(database, dst, families=None, *, research=False):
    if research:
        # 研究组件独立交付，冻结算法只用于离线召回，不导入线上判等路径。
        from app.services.knowledge_research.evaluation import near_pairs, visible_key
    else:
        from app.services.questions.merge_identity import formal_identity as visible_key
    stamp, rows, refs, sources = read_snapshot(database)
    dst.mkdir(mode=0o700, parents=True, exist_ok=False)
    groups = defaultdict(list)
    variants = {"变量改写": defaultdict(list), "数值变式": defaultdict(list)}
    records, texts, cluster = {}, {}, {}
    facets = defaultdict(lambda: defaultdict(set))
    papers = set()
    incomplete = 0
    for row in rows:
        uid = row["id"]
        q = str(uid)
        images = images_for(row, refs[uid])
        ok = images is not None and verify_files(refs[uid])
        key = visible_key(row, images) if ok else None
        fingerprint = digest(["p0-visible-v1", row["question_type"], row["stem_text"],
                              row["options_json"], row["formulas"], images]) if ok else None
        records[q] = (row["question_number"], row["version"], fingerprint)
        texts[q] = row["stem_text"] or ""
        cluster[q] = digest(key) if key else q
        if key:
            groups[cluster[q]].append(q)
            # 完整题面中只有题干允许模板变化，选项及题图始终参与比较。
            for name, mapping in variants.items():
                stem = key[2] if research else texts[q]
                shape = template(stem, numeric=name == "数值变式")
                if shape:
                    mapping[digest((key[:2], shape, key[3:]))].append(q)
        else:
            incomplete += 1
        facets["题型"][row["question_type"]].add(q)
        for paper, grade, region in sources[uid]:
            papers.add(paper)
            facets["来源年级"][grade].add(q)
            facets["来源地区"][region].add(q)
    del rows, refs
    repeated = {k: v for k, v in groups.items() if len(v) > 1}
    members = {q for group in repeated.values() for q in group}
    stats = dict(database=database, snapshot=stamp.isoformat(), research=research,
                 papers=len(papers), occurrences=sum(map(len, sources.values())), active=len(records),
                 incomplete=incomplete, groups=len(repeated), members=len(members), excess=len(members)-len(repeated))
    write_csv(dst / "同题候选.csv", ("组键", "题目ID", "题号", "版本", "题面摘要"),
              ((k, q, *records[q]) for k, ids in repeated.items() for q in ids))
    write_csv(dst / "覆盖统计.csv", ("维度", "值", "主记录", "命中全库同题组的主记录", "范围内可疑多余记录"),
              ((facet, name, len(ids), len(ids & members), len(ids)-len({cluster[q] for q in ids}))
               for facet, labels in facets.items() for name, ids in sorted(labels.items())))
    for name, mapping in variants.items():
        hits = {k: v for k, v in mapping.items() if len({cluster[q] for q in v}) > 1}
        stats[name] = len(hits)
        write_csv(dst / (name + "候选.csv"), ("候选组", "题面组", "题目ID", "题号"),
                  ((k, cluster[q], q, records[q][0]) for k, ids in hits.items() for q in ids))
    if families:
        stats["families"] = family_index(families, records, dst)
    if research:
        edges = near_pairs(texts, cluster)
        stats["near_pairs"] = len(edges)
        write_csv(dst / "近重复待核.csv", ("左ID", "左题号", "右ID", "右题号", "最高匹配分"),
                  ((a, records[a][0], b, records[b][0], score) for a, b, score in edges))
    data = json.dumps(stats, ensure_ascii=False, indent=2)
    (dst / "summary.json").write_text(data + "\n", encoding="utf-8")
    sys.stdout.write(data + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True)
    parser.add_argument("--report-dir", type=Path, required=True)
    parser.add_argument("--families", type=Path, help="可选的离线题族证据 JSON")
    parser.add_argument("--research", action="store_true", help="使用本地 P0 题面键与近重复召回")
    args = parser.parse_args()
    scan(args.database, args.report_dir, args.families, research=args.research)
