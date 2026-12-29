"""上海初中数学题族字典在正式库初三真题/模考卷上的只读实证审计工具。

运行方式（在 backend/ 目录下）：
    .venv/bin/python -m app.services.knowledge_research.jh_audit
    .venv/bin/python -m app.services.knowledge_research.jh_audit --write-csv
"""

from __future__ import annotations

import argparse
import collections
import csv
import json
import re
import sys
from pathlib import Path

from sqlalchemy import text

from app.database import SyncSessionLocal
from .assessment_14m import recommend_14m
from .catalog import DATA, JH_DICTIONARY_V1, load_jh_families
from .extraction import split_parts

VALIDATION_CSV = DATA / "jh_family_validation_v1.csv"


def load_grade9_questions() -> list[dict]:
    """只读查询上海初三有效未归并数学题（含全部卷次与题位）。"""
    sql = text(
        """
        SELECT
            q.id::text AS question_id,
            q.question_number,
            q.stem_text,
            (q.figures IS NOT NULL AND q.figures::text NOT IN ('[]', 'null', '')) AS has_figures,
            (q.solution_text IS NOT NULL AND length(trim(q.solution_text)) > 0) AS has_solution,
            array_agg(DISTINCT p.exam_type) AS exam_types,
            array_agg(DISTINCT p.exam_year::text) AS exam_years,
            array_agg(DISTINCT pq.question_no) AS question_nos,
            array_agg(DISTINCT p.paper_title) AS paper_titles
        FROM papers p
        JOIN paper_questions pq ON pq.paper_id = p.id
        JOIN questions q ON q.id = pq.question_id
        WHERE p.subject = 'math'
          AND p.grade = '初三'
          AND q.quality_status = 'active'
          AND q.merged_into_id IS NULL
        GROUP BY q.id, q.question_number, q.stem_text, q.figures, q.solution_text
        ORDER BY q.question_number
        """
    )
    with SyncSessionLocal() as session:
        session.execute(text("SET TRANSACTION READ ONLY"))
        rows = session.execute(sql).mappings().all()
    return [dict(r) for r in rows]


def position_bucket(qno: str) -> str:
    if not qno or not qno.isdigit():
        return "其他"
    n = int(qno)
    if 1 <= n <= 6:
        return "Q1-Q6选择"
    if 7 <= n <= 17:
        return "Q7-Q17填空"
    if n == 18:
        return "Q18填空压轴"
    if 19 <= n <= 21:
        return "Q19-Q21基础解答"
    if n == 22:
        return "Q22情境实践"
    if n == 23:
        return "Q23几何证明"
    if n == 24:
        return "Q24二次函数"
    if n == 25:
        return "Q25几何压轴"
    return "其他"


def run_audit(dictionary_path: Path | None = None) -> dict:
    by_id, families, _ = load_jh_families(dictionary_path or JH_DICTIONARY_V1, version="v1")
    questions = load_grade9_questions()

    total_qs = len(questions)
    hit_qs = 0
    zero_qs: list[dict] = []
    part_total = 0
    part_hit = 0
    part_hits_sum = 0

    by_bucket: dict[str, list[int]] = collections.defaultdict(lambda: [0, 0])
    by_pos: dict[str, list[int]] = collections.defaultdict(lambda: [0, 0])
    by_fig: dict[str, list[int]] = collections.defaultdict(lambda: [0, 0])
    by_exam: dict[str, list[int]] = collections.defaultdict(lambda: [0, 0])

    fam_q_sets: dict[str, set[str]] = collections.defaultdict(set)
    fam_part_cnt: dict[str, int] = collections.Counter()
    fam_exam_q: dict[str, dict[str, set[str]]] = collections.defaultdict(
        lambda: collections.defaultdict(set)
    )
    fam_pos_q: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    fam_samples: dict[str, list[str]] = collections.defaultdict(list)
    pair_counts: collections.Counter = collections.Counter()

    for q in questions:
        stem = q["stem_text"] or ""
        qnum = f"#{q['question_number']}"
        fig_key = "含图题" if q["has_figures"] else "纯文字题"
        q_exam_types = [e for e in (q["exam_types"] or []) if e]
        q_nos = [str(x) for x in (q["question_nos"] or []) if x]
        primary_no = sorted(q_nos, key=lambda x: int(x) if x.isdigit() else 999)[0] if q_nos else ""
        bucket = position_bucket(primary_no)

        parts = split_parts(stem)
        q_matched_fams: set[str] = set()
        for p in parts:
            part_total += 1
            cands = recommend_14m(p.shared, p.condition, [], families)
            if cands:
                part_hit += 1
                part_hits_sum += len(cands)
                for fid in cands:
                    fam_part_cnt[fid] += 1
                    q_matched_fams.add(fid)
                if len(cands) >= 2:
                    uniq = sorted(set(cands))
                    for i in range(len(uniq)):
                        for j in range(i + 1, len(uniq)):
                            pair_counts[(uniq[i], uniq[j])] += 1

        by_bucket[bucket][1] += 1
        by_fig[fig_key][1] += 1
        if primary_no:
            by_pos[primary_no][1] += 1
        for et in q_exam_types:
            by_exam[et][1] += 1

        if q_matched_fams:
            hit_qs += 1
            by_bucket[bucket][0] += 1
            by_fig[fig_key][0] += 1
            if primary_no:
                by_pos[primary_no][0] += 1
            for et in q_exam_types:
                by_exam[et][0] += 1
            for fid in sorted(q_matched_fams):
                fam_q_sets[fid].add(q["question_id"])
                for et in q_exam_types:
                    fam_exam_q[fid][et].add(q["question_id"])
                if bucket:
                    fam_pos_q[fid][bucket] += 1
                if len(fam_samples[fid]) < 8 and qnum not in fam_samples[fid]:
                    fam_samples[fid].append(qnum)
        else:
            zero_qs.append(
                {
                    "qnum": qnum,
                    "no": primary_no,
                    "bucket": bucket,
                    "exam": ",".join(q_exam_types),
                    "year": ",".join(sorted(str(y) for y in (q["exam_years"] or []) if y)),
                    "has_fig": q["has_figures"],
                    "stem": re.sub(r"\s+", " ", stem)[:150],
                }
            )

    fam_rows = []
    for f in families:
        fid = f["family_id"]
        q_cnt = len(fam_q_sets[fid])
        top_pos = "；".join(f"{k}:{v}" for k, v in fam_pos_q[fid].most_common(3))
        fam_rows.append(
            {
                "family_id": fid,
                "domain_name": f["domain_name"],
                "topic": f["topic"],
                "canonical_name": f["canonical_name"],
                "grade_levels": ",".join(f["grade_levels"]),
                "hit_questions": q_cnt,
                "hit_parts": fam_part_cnt[fid],
                "zhongkao": len(fam_exam_q[fid].get("中考真题", set())),
                "yimo": len(fam_exam_q[fid].get("一模", set())),
                "ermo": len(fam_exam_q[fid].get("二模", set())),
                "sanmo": len(fam_exam_q[fid].get("三模", set())),
                "top_positions": top_pos,
                "sample_qnums": ",".join(fam_samples[fid]),
            }
        )

    return {
        "total_questions": total_qs,
        "hit_questions": hit_qs,
        "zero_questions": len(zero_qs),
        "question_coverage": hit_qs / total_qs if total_qs else 0.0,
        "total_parts": part_total,
        "hit_parts": part_hit,
        "part_coverage": part_hit / part_total if part_total else 0.0,
        "avg_hits_per_hit_part": part_hits_sum / part_hit if part_hit else 0.0,
        "families_total": len(families),
        "families_hit": sum(1 for r in fam_rows if r["hit_questions"] > 0),
        "by_bucket": {k: {"hit": v[0], "total": v[1], "rate": v[0] / v[1]} for k, v in sorted(by_bucket.items())},
        "by_pos": {k: {"hit": v[0], "total": v[1], "rate": v[0] / v[1]} for k, v in sorted(by_pos.items(), key=lambda x: int(x[0]) if x[0].isdigit() else 999)},
        "by_fig": {k: {"hit": v[0], "total": v[1], "rate": v[0] / v[1]} for k, v in sorted(by_fig.items())},
        "by_exam": {k: {"hit": v[0], "total": v[1], "rate": v[0] / v[1]} for k, v in sorted(by_exam.items())},
        "family_rows": fam_rows,
        "top_pairs": [{"a": a, "b": b, "count": c} for (a, b), c in pair_counts.most_common(60)],
        "zero_samples": zero_qs,
        "fam_samples": dict(fam_samples),
        "pair_counts": {f"{a}|{b}": c for (a, b), c in pair_counts.items()},
    }


def write_validation_csv(report: dict, path: Path = VALIDATION_CSV) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(
            f,
            fieldnames=[
                "family_id",
                "domain_name",
                "topic",
                "canonical_name",
                "grade_levels",
                "hit_questions",
                "hit_parts",
                "zhongkao",
                "yimo",
                "ermo",
                "sanmo",
                "top_positions",
                "sample_qnums",
            ],
        )
        w.writeheader()
        for row in report["family_rows"]:
            w.writerow(row)


def main() -> None:
    parser = argparse.ArgumentParser(description="上海初中数学题族字典只读实证")
    parser.add_argument("--write-csv", action="store_true", help="写出 jh_family_validation_v1.csv")
    parser.add_argument("--dump-json", type=Path, help="导出完整统计 JSON 到指定路径")
    args = parser.parse_args()

    report = run_audit()
    lines = [
        f"题目覆盖: {report['hit_questions']}/{report['total_questions']} "
        f"({report['question_coverage']:.2%}) | "
        f"小问覆盖: {report['hit_parts']}/{report['total_parts']} "
        f"({report['part_coverage']:.2%}) | "
        f"命中族均值: {report['avg_hits_per_hit_part']:.2f} | "
        f"活跃题族: {report['families_hit']}/{report['families_total']}",
        "",
        "--- 按题位段 ---",
        *[
            f"  {k:16s}: {v['hit']:4d}/{v['total']:4d} ({v['rate']:.2%})"
            for k, v in report["by_bucket"].items()
        ],
        "",
        "--- 按含图/纯文字 ---",
        *[
            f"  {k:10s}: {v['hit']:4d}/{v['total']:4d} ({v['rate']:.2%})"
            for k, v in report["by_fig"].items()
        ],
        "",
        "--- 按卷类 ---",
        *[
            f"  {k:10s}: {v['hit']:4d}/{v['total']:4d} ({v['rate']:.2%})"
            for k, v in report["by_exam"].items()
        ],
    ]

    if args.write_csv:
        write_validation_csv(report)
        lines.extend(["", f"Wrote {VALIDATION_CSV}"])
    if args.dump_json:
        args.dump_json.parent.mkdir(parents=True, exist_ok=True)
        args.dump_json.write_text(
            json.dumps(report, ensure_ascii=False, indent=1),
            encoding="utf-8",
        )
        lines.append(f"Wrote {args.dump_json}")
    sys.stdout.write("\n".join(lines) + "\n")


if __name__ == "__main__":
    main()
