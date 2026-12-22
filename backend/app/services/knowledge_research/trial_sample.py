"""在 backend 用 python -m app.services.knowledge_research.trial_sample --main 主树路径。
首次抽样加 --freeze，之后按冻结清单复用，不根据并行导入变更样本。
"""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path
import random
from uuid import UUID

from dotenv import dotenv_values
from sqlalchemy import create_engine, text

from .assessment_14m import recommend_14m
from .catalog import DATA, load_s5b
from .corpus import REPORTS, ROOT
from .extraction import split_parts
from .gold.build import data_url
from .gold.expansion import V2
from .gold.sample import rows

SEED = 20261223
MANIFEST = DATA / "family_trial_500.json"
OUT = REPORTS / f"归类试跑_{SEED}"
PAPERS = REPORTS / f"标签修正_{SEED}" / "可抽样.csv"
GOLD = ROOT / ".runtime/gold/单调性_v2"
EXCLUDED = ROOT / ".runtime/gold/高一高二章节/ids.json"


def exclusions(path):
    if not path.exists():
        return set()
    values = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(values, list):
        raise ValueError("排除清单应为题目 UUID 数组")
    return {str(UUID(x)) for x in values}


def gold_rows():
    task_ids = {
        x["id"]
        for x in json.loads((GOLD / "共识预标_180题_多归属.page.json").read_text())
    }
    result = {}
    for item in rows(V2):
        uid = item["题目ID"]
        layer = {
            "春考": "高考",
            "秋考": "高考",
            "校考": "阶段性考试",
            "专题": "练习类",
            "一模": "模考",
            "二模": "模考",
            "三模": "模考",
        }[item["卷类"]]
        result[uid] = dict(
            id=uid + "/" + item["小问"],
            grade="高三",
            layer=layer,
            paper_id=item["卷ID"],
        )
    if len(result) != 180 or task_ids != {r["id"] for r in result.values()}:
        raise ValueError("四方共识与冻结清单不一致")
    return result


def topics(stem, catalog):
    return {
        catalog[fid]["topic"]
        for part in split_parts(stem)
        for fid in recommend_14m(part.shared, part.condition, [], catalog.values())
    }


def sample(pools, stems, catalog):
    """层内题目等概率抽取。缺专题时按随机顺序在同层等量替换，保留零候选。"""
    rng = random.Random(SEED)
    used = set()
    selected = {}
    reserves = []
    for group in sorted(pools, key=lambda k: (len(pools[k]), k)):
        pool = sorted(pools[group].keys() - used)
        rng.shuffle(pool)
        if len(pool) < 40:
            raise ValueError(f"{group} 不足 40 题")
        for uid in pool[:40]:
            selected[uid] = group
            used.add(uid)
        reserves.extend((uid, group) for uid in pool[40:])
    hits = {uid: topics(stems[uid], catalog) for uid in selected}
    counts = Counter(t for ts in hits.values() for t in ts)
    missing = {f["topic"] for f in catalog.values()} - counts.keys()
    rng.shuffle(reserves)
    replacements = []
    for uid, group in reserves:
        if not missing:
            break
        if uid in used:
            continue
        rare = {k: v for k, v in catalog.items() if v["topic"] in missing}
        if not topics(stems[uid], rare):
            continue
        victim = next(
            (
                q
                for q, g in selected.items()
                if group == g and hits[q] and all(counts[t] > 1 for t in hits[q])
            ),
            None,
        )
        if victim is None:
            continue
        counts.subtract(hits.pop(victim))
        del selected[victim]
        selected[uid] = group
        used.add(uid)
        hits[uid] = topics(stems[uid], catalog)
        counts.update(hits[uid])
        replacements.append(
            dict(换入=uid, 换出=victim, 专题=sorted(hits[uid] & missing))
        )
        missing -= hits[uid]
    return selected, replacements


def draw(db, gold, excluded, freeze):
    papers = {r["paper_id"]: (r["grade"], r["layer"]) for r in rows(PAPERS)}
    canonical = {
        r.uid: r.target
        for r in db.execute(
            text("""
            SELECT id::text uid, coalesce(merged_into_id,id)::text target
            FROM questions WHERE id=ANY(CAST(:ids AS uuid[]))
        """),
            {"ids": sorted(gold.keys() | excluded)},
        )
    }
    if len({canonical[uid] for uid in gold}) != 180:
        raise ValueError("金标归并目标有重叠")
    blocked = set(canonical.values()) | gold.keys() | excluded
    pools = defaultdict(dict)
    stems = {}
    for uid, pid, stem in db.execute(
        text("""
        SELECT q.id::text,pq.paper_id::text,q.stem_text
        FROM questions q JOIN paper_questions pq ON q.id=pq.question_id
        WHERE pq.paper_id=ANY(CAST(:papers AS uuid[])) AND q.subject='math'
          AND q.quality_status='active' AND q.merged_into_id IS NULL
        ORDER BY q.id,pq.paper_id
    """),
        {"papers": sorted(papers)},
    ):
        if uid not in blocked:
            pools[papers[pid]].setdefault(uid, pid)
            stems[uid] = stem
    catalog, _, _ = load_s5b(version="v3.2")
    prior = OUT / "sample.json"
    if not freeze:
        frozen = json.loads(MANIFEST.read_text())
        if frozen[:180] != list(gold) or len(set(frozen)) != 500 or len(frozen) != 500:
            raise ValueError("冻结清单不一致")
    if not freeze and prior.exists():
        # 一道题可能有多个卷源，不能用当前最小层倒推原抽样层。
        selected = {}
        for uid, record in zip(
            frozen[180:], json.loads(prior.read_text())[180:], strict=True
        ):
            group = (record["grade"], record["layer"])
            if (
                record["id"] != uid + "/whole"
                or pools[group].get(uid) != record["paper_id"]
            ):
                raise ValueError(f"冻结题目或来源卷已变更 {uid}")
            selected[uid] = group
        replacements = None
    else:
        selected, replacements = sample(pools, stems, catalog)
        if not freeze and list(selected) != frozen[180:]:
            raise ValueError("题池已变化，须恢复原 sample.json 核对跨层来源")
    strata = Counter(selected.values())
    if len(strata) != 8 or set(strata.values()) != {40}:
        raise ValueError("分层清单与预定的 8 层各 40 题不符")
    hits = {q: sorted(topics(stems[q], catalog)) for q in selected}
    counts = Counter(t for ts in hits.values() for t in ts)
    summary = dict(
        随机种子=SEED,
        金标保留已归并原题数=sum(uid != canonical[uid] for uid in gold),
        排除清单数量=len(excluded),
        排除清单与冻结金标交集=sorted(gold.keys() & excluded),
        各层题数={"/".join(k): n for k, n in strata.items()},
        各层可抽题数={"/".join(k): len(v) for k, v in pools.items()},
        规则候选专题题数=dict(sorted(counts.items())),
        未覆盖专题=sorted({f["topic"] for f in catalog.values()} - counts.keys()),
        同层补位=replacements,
        规则零候选题数=sum(not ts for ts in hits.values()),
        逐题规则专题=hits,
    )
    return gold | {
        q: dict(id=q + "/whole", grade=g, layer=layer, paper_id=pools[g, layer][q])
        for q, (g, layer) in selected.items()
    }, summary


def materialize(db, selected, storage):
    args = {"ids": list(selected)}
    refs = {
        (r.uid, r.artifact): r
        for r in db.execute(
            text("""
        SELECT ref.question_id::text uid,ref.artifact_id::text artifact,
               f.storage_key,f.mime_type,f.sha256
        FROM question_figure_references ref
        JOIN processing_artifacts a ON ref.artifact_id=a.id JOIN files f ON f.id=a.file_id
        WHERE ref.question_id=ANY(CAST(:ids AS uuid[])) AND ref.role='stem'
    """),
            args,
        )
    }
    for uid, version, stem, raw, figures in db.execute(
        text("""
        SELECT id::text,version,stem_text,options_json,figures FROM questions
        WHERE id=ANY(CAST(:ids AS uuid[])) AND subject='math'
    """),
        args,
    ):
        if isinstance(raw, dict):
            raw = raw["options"]
        options = [
            dict(label=chr(i + 65), text=v)
            if isinstance(v, str)
            else dict(label=v["label"], text=v["text"])
            for i, v in enumerate(raw or [])
        ]
        images = []
        for ref in figures or []:
            if ref["role"] != "stem":
                continue
            f = refs[uid, ref["artifact_id"]]
            path = (storage / f.storage_key).resolve()
            if not path.is_relative_to(storage) or f.mime_type not in {
                "image/png",
                "image/jpeg",
                "image/webp",
                "image/gif",
            }:
                raise ValueError("无效题图")
            content = path.read_bytes()
            if sha256(content).hexdigest() != f.sha256:
                raise ValueError("题图摘要不一致")
            images.append(
                dict(
                    role="stem",
                    option=ref.get("option_label"),
                    src=data_url(content, f.mime_type),
                )
            )
        selected[uid].update(stem=stem, options=options, images=images, version=version)
    if not all(r.get("stem") for r in selected.values()):
        raise ValueError("抽样题面缺失")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--main", type=Path, required=True)
    parser.add_argument("--freeze", action="store_true")
    args = parser.parse_args()
    if args.freeze and MANIFEST.exists():
        raise FileExistsError("样本已冻结")
    engine = create_engine(
        dotenv_values(args.main / "backend/.env")["DATABASE_URL_SYNC"],
        connect_args={"options": "-c default_transaction_read_only=on"},
    )
    with engine.connect() as db:
        db.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        if db.exec_driver_sql("SHOW transaction_read_only").scalar_one() != "on":
            raise RuntimeError("需只读事务")
        selected, summary = draw(db, gold_rows(), exclusions(EXCLUDED), args.freeze)
        materialize(db, selected, (args.main / "backend/storage").resolve())
        summary["快照时间"] = (
            db.exec_driver_sql("SELECT now()").scalar_one().isoformat()
        )
    summary["含题图题数"] = sum(bool(x["images"]) for x in selected.values())
    OUT.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(list(selected.values()), ensure_ascii=False)
    target = OUT / "sample.json"
    if target.exists():
        if target.read_text() != payload:
            raise ValueError("已冻结题面发生变化，停止覆盖")
    else:
        target.write_text(payload, encoding="utf-8")
    if args.freeze or not (OUT / "抽样汇总.json").exists():
        (OUT / "抽样汇总.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    if args.freeze:
        MANIFEST.write_text(
            json.dumps(list(selected), indent=2) + "\n", encoding="utf-8"
        )


if __name__ == "__main__":
    main()
