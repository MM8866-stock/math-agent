"""P0 数据冻结与离线重放。freeze 是唯一数据库入口，history 在共享 Python 下执行。"""

from __future__ import annotations

import csv
import gzip
import hashlib
import json
import re
from collections import Counter, defaultdict
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve()
ROOT = HERE.parents[4]
REPORTS = ROOT / ".runtime/reports"
OUT = REPORTS / "上海高三知识体系P0_20261218"
TAG = "高考真题"
BASE = """WITH cohort AS (
 SELECT DISTINCT q.id FROM papers p JOIN paper_questions pq ON pq.paper_id=p.id
 JOIN questions q ON q.id=pq.question_id WHERE p.subject='math' AND p.grade='高三' AND p.region LIKE '上海%'
 AND q.subject='math' AND q.quality_status='active' AND q.merged_into_id IS NULL)
"""
QUERIES = {
    "papers": """SELECT p.id,p.paper_title,p.source_title,p.source_external_id,p.source_provider,
 p.exam_year,p.exam_type,p.region,p.version,p.content_hash,p.created_at FROM papers p
 WHERE p.subject='math' AND p.grade='高三' AND p.region LIKE '上海%' ORDER BY p.id""",
    "occurrences": """SELECT pq.id,pq.paper_id,pq.question_id,pq.source_order,pq.question_no,
 pq.candidate_id,pq.linked_by_job_id,c.import_job_id,c.stem_text,c.options_json,c.figures,
 c.formulas,c.answer_text,c.solution_text,c.version FROM papers p JOIN paper_questions pq ON pq.paper_id=p.id
 LEFT JOIN question_candidates c ON c.id=pq.candidate_id WHERE p.subject='math' AND p.grade='高三' AND p.region LIKE '上海%' ORDER BY pq.paper_id,pq.source_order,pq.id""",
    "lineage": """SELECT id,question_number,merged_into_id,quality_status,subject FROM questions
 WHERE subject='math' ORDER BY question_number""",
    "other": """SELECT pq.question_id,p.id paper_id,p.grade,p.region,pq.id occurrence_id
 FROM cohort h JOIN paper_questions pq ON pq.question_id=h.id JOIN papers p ON p.id=pq.paper_id
 WHERE p.subject='math' AND (p.grade IN ('高一','高二') OR (p.grade='高三' AND
 (p.region IS NULL OR p.region NOT LIKE '上海%'))) ORDER BY pq.question_id,pq.id""",
    "questions": """SELECT q.id,q.question_number,q.version,q.subject,q.grade,q.stage,q.question_type,
 q.stem_text,q.options_json,q.answer_text,q.solution_text,q.formulas,q.figures,q.content_fingerprint,
 q.created_by_job_id,q.knowledge_review_status,q.difficulty_review_status,q.knowledge_applicability,
 q.difficulty_applicability,q.current_knowledge_assessment_id,q.current_difficulty_assessment_id,
 jsonb_build_object('answer',q.content_provenance->'answer','solution',q.content_provenance->'solution') content_provenance
 FROM cohort h JOIN questions q ON q.id=h.id ORDER BY q.question_number""",
    "images": """SELECT r.question_id,r.position,r.artifact_id,r.path,r.role,r.option_label,
 a.artifact_type,a.checksum,a.import_job_id,a.metadata->'sha256' sha256,a.metadata->'bundle_hash' bundle_hash,
 a.metadata->'source_part_id' source_part_id,a.metadata->'derived_from' derived_from,
 a.metadata->'width' width,a.metadata->'height' height,
 ARRAY(SELECT key FROM jsonb_object_keys(a.metadata) key WHERE key in
 ('sha256','bundle_hash','source_part_id','derived_from','width','height') ORDER BY key) meta_keys,
 f.mime_type,f.sha256 file_sha,f.size_bytes,f.storage_key FROM cohort h
 JOIN question_figure_references r ON r.question_id=h.id LEFT JOIN processing_artifacts a ON a.id=r.artifact_id
 LEFT JOIN files f ON f.id=a.file_id ORDER BY r.question_id,r.position""",
    "cards": """SELECT pr.question_id,pr.valid,pr.input_hash projection_hash,pr.run_id,r.question_id owner,
 r.status,r.input_hash,r.input_snapshot,r.result,r.config_snapshot->>'original_analysis_input_hash' original_hash
 FROM cohort h JOIN question_processing_results pr ON pr.question_id=h.id
 LEFT JOIN question_processing_runs r ON r.id=pr.run_id ORDER BY pr.question_id""",
    "assessments": """SELECT a.id,a.question_id,a.run_id,a.source,a.question_version,a.input_hash,
 a.knowledge_result,a.difficulty_label,a.evidence->'methods' methods,a.evidence->'unmapped_concepts' gaps,
 a.evidence->'steps' steps,a.computed_result->'difficulty' difficulty,
 r.question_id owner,r.input_hash run_hash,r.input_snapshot,r.course_scope,r.status,
 r.config_snapshot->>'original_analysis_input_hash' original_hash,d.version_key
 FROM question_metadata_assessments a LEFT JOIN question_metadata_runs r ON r.id=a.run_id
 LEFT JOIN difficulty_rubrics d ON d.id=a.rubric_version_id WHERE a.id IN (
 SELECT q.current_knowledge_assessment_id FROM cohort h JOIN questions q ON q.id=h.id
 UNION SELECT q.current_difficulty_assessment_id FROM cohort h JOIN questions q ON q.id=h.id)
 ORDER BY a.id""",
    "books": """SELECT t.question_id,t.id,t.question_version,t.content_fingerprint,t.state,t.catalog_version,
 l.scope_key,l.node_id,l.role FROM cohort h JOIN question_textbook_revisions t ON t.question_id=h.id
 LEFT JOIN question_textbook_links l ON l.revision_id=t.id WHERE t.is_current AND t.textbook_key='sh-hs-math'
 ORDER BY t.question_id,l.scope_key,l.node_id,l.role""",
}
for _name in ("other", "questions", "images", "cards", "assessments", "books"):
    QUERIES[_name] = "".join((BASE, QUERIES[_name]))
TRANSACTION = "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
STAMP = """SELECT current_database() db,current_setting('transaction_read_only') ro,
 current_setting('transaction_isolation') isolation, transaction_timestamp() AT TIME ZONE 'Asia/Shanghai' shanghai,
 pg_current_snapshot()::text snapshot, (SELECT version_num FROM alembic_version) migration"""


def encode(data):
    return json.dumps(
        data, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str
    )


def digest(data):
    return hashlib.sha256(encode(data).encode()).hexdigest()


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def save(path, data):
    """排他创建，已有原件或并发写入先到者均不可覆盖。"""
    with path.open("xb") as f:
        f.write(
            (
                json.dumps(
                    data, ensure_ascii=False, sort_keys=True, indent=2, default=str
                )
                + "\n"
            ).encode()
        )


def frozen_hashes(base):
    expected = {name + ".jsonl.gz" for name in QUERIES} | {
        "high_school_math_v1.json",
        "sh_hs_math_v1.json",
    }
    meta = json.loads((base / "snapshot.json").read_text())
    if set(meta["files"]) != expected or {p.name for p in base.glob("*.jsonl.gz")} != {
        k + ".jsonl.gz" for k in QUERIES
    }:
        raise ValueError("冻结清单不完整或出现额外压缩包")
    hashes = {}
    for name in sorted(expected | {"history.json", "snapshot.json"}):
        path = base / name
        if path.is_symlink() or not path.is_file():
            raise ValueError("冻结输入缺失或为链接 " + name)
        hashes[name] = sha(path)
        if name in expected and meta["files"][name]["sha256"] != hashes[name]:
            raise ValueError("快照摘要变化 " + name)
    return hashes


def seal(base):
    path = base / "seal.json"
    hashes = frozen_hashes(base)
    save(path, {"files": hashes, "sha256": digest(hashes)})
    path.chmod(0o400)


def verify_seal(base):
    path = base / "seal.json"
    if path.is_symlink() or not path.is_file():
        raise ValueError("缺少冻结封存校验单")
    hashes = frozen_hashes(base)
    if json.loads(path.read_text()) != {"files": hashes, "sha256": digest(hashes)}:
        raise ValueError("封存校验失败")
    return hashes


def freeze():
    import psycopg2
    from psycopg2.extras import RealDictCursor
    from app.config import settings

    OUT.mkdir(mode=0o700, parents=True, exist_ok=True)
    dst = OUT / "冻结"
    dst.mkdir(mode=0o700)
    db = psycopg2.connect(
        settings.DATABASE_URL_SYNC.replace("postgresql+psycopg2:", "postgresql:"),
        options="-c default_transaction_read_only=on",
        cursor_factory=RealDictCursor,
    )
    try:
        with db.cursor() as cur:
            cur.execute(TRANSACTION)
            cur.execute(STAMP)
            meta = dict(cur.fetchone())
        if (meta["db"], meta["ro"], meta["isolation"]) != (
            "questionbank",
            "on",
            "repeatable read",
        ):
            raise RuntimeError("数据库或事务不符合只读冻结条件")
        meta.update(
            sql=QUERIES,
            transaction=TRANSACTION,
            stamp_sql=STAMP,
            files={},
            zone="Asia/Shanghai",
        )
        for key, query in QUERIES.items():
            path = dst / (key + ".jsonl.gz")
            n = 0
            with (
                db.cursor(name="p0_" + key) as cur,
                gzip.open(path, "xt", encoding="utf8", compresslevel=2) as f,
            ):
                cur.itersize = 256
                cur.execute(query)
                for row in cur:
                    if key == "images":
                        root = settings.STORAGE_ROOT.resolve()
                        file = (root / (row.pop("storage_key") or "")).resolve()
                        row["actual_sha"] = (
                            sha(file)
                            if file.is_relative_to(root) and file.is_file()
                            else None
                        )
                    f.write(encode(row) + "\n")
                    n += 1
            meta["files"][path.name] = {"rows": n, "sha256": sha(path)}

    finally:
        db.rollback()
        db.close()
    for file in ("metadata/high_school_math_v1.json", "textbooks/sh_hs_math_v1.json"):
        path = dst / Path(file).name
        with path.open("xb") as f:
            f.write((HERE.parents[2] / "data" / file).read_bytes())
        meta["files"][path.name] = {"sha256": sha(path)}
    save(dst / "snapshot.json", meta)


def history():
    """只读工作簿与回执。原文仅用于构建完全相等的键，历史快照只保留键摘要。"""
    import openpyxl

    if (OUT / "冻结/history.json").exists():
        raise FileExistsError("历史证据已冻结")
    sources = {}

    def record(path):
        sources[str(path.relative_to(ROOT))] = sha(path)
        return sources[str(path.relative_to(ROOT))]

    def read(path):
        record(path)
        return json.loads(path.read_text())

    (workbook,) = (REPORTS / "高三待补解析_20261217/outputs").glob("*/*.xlsx")
    record(workbook)
    book = openpyxl.load_workbook(workbook, read_only=True, data_only=True)
    summary = list(book.worksheets[0].values)
    ids = {
        s.title: [r[14] for r in s.iter_rows(min_row=2, values_only=True)]
        for s in book.worksheets[1:]
    }
    if [len(set(v)) for v in ids.values()] != [
        9029,
        217,
        1128,
        3,
        83,
        1301,
        2474,
    ] or len(set().union(*ids.values())) != 14235:
        raise ValueError("历史分表数量或去重不符")
    if not all(t in str(summary) for t in ("05:50:32", "24,012", "11,078", "1,342")):
        raise ValueError("补解析清单时间或分母不符")
    merge = REPORTS / "question-merge-20261217/live"
    groups = defaultdict(dict)
    for f in sorted(merge.glob("*/pairs.json")):
        for item in read(f):
            g = groups[item["final_id"]]
            g[item["old_id"]] = item["old_level"]
            g[item["final_id"]] = item["final_level"]
    conflicts = {k: v for k, v in groups.items() if len(set(v.values()) - {None}) > 1}
    if (len(groups), len(conflicts)) != (7489, 529):
        raise ValueError("归并保护组不符")
    base = REPORTS / "高三待解析题目分表_20261216/批量解题结果"
    originals = defaultdict(list)
    audit = read(base / "D2-final-audit.json")
    count = success = 0
    for file in sorted(base.glob("*D2/manifest.json")):
        m = read(file)
        path = Path(m["source_workbook"])
        if (
            record(path) != m["source_sha256"]
            or sha(file) != audit["phases"][file.parent.name]["manifest_sha256"]
        ):
            raise ValueError("D2 来源变更")
        w = openpyxl.load_workbook(path, read_only=True, data_only=True)
        for row in w.worksheets[-1].iter_rows(min_row=2, values_only=True):
            count += 1
            q = row[19]
            receipt = read(file.parent / "receipts" / (q + ".json"))
            if receipt["status"] != "已入库并回读":
                continue
            success += 1
            if row[12] != "否":
                continue
            originals[row[17], row[18]].append(
                (file.parent, q, row[20], row[9], receipt)
            )
    d2 = {}
    for key, group in originals.items():
        if len(group) < 2:
            continue
        members = []
        for directory, q, p, order, r in group:
            file = directory / "results" / (q + ".json")
            result = read(file)
            b = result["binding"]
            if not (
                sha(file) == r["result_sha256"]
                and b["question_id"] == r["question_id"] == q
                and b["paper_id"] == r["paper_id"] == p
                and int(order) == b["source_order"]
                and not b["figures"]
            ):
                raise ValueError("D2 原件与回读绑定不符")
            dims = result["supplement"]["analysis"]["difficulty"]
            members.append(
                dict(
                    id=q,
                    paper=p,
                    order=order,
                    phase=directory.name,
                    label=r["difficulty"],
                    levels=[
                        dims[k]["level"]
                        for k in ("knowledge", "computation", "thinking")
                    ],
                    sha256=r["result_sha256"],
                )
            )
        d2[digest(key)] = members
    if (count, success, len(d2), sum(map(len, d2.values()))) != (5895, 5704, 290, 616):
        raise ValueError("D2 分母不符")
    for kind in ("plans", "specs"):
        record(
            next(
                (ROOT / "docs/delivery" / kind).glob(
                    "2026-12-17-上海高中数学知识体系与题库持续挖掘*.md"
                )
            )
        )
    save(
        OUT / "冻结/history.json",
        dict(
            sources=sources,
            summary=summary,
            ids=ids,
            merge=conflicts,
            d2=d2,
            historical_groups=len(groups),
            d2_total=count,
            d2_success=success,
        ),
    )


def rows(key):
    with gzip.open(OUT / "冻结" / (key + ".jsonl.gz"), "rt", encoding="utf8") as f:
        for line in f:
            yield json.loads(line)


def table(path, data):
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        if data:
            writer.writerow(list(data[0]))
        for row in data:
            writer.writerow(
                [
                    encode(x) if isinstance(x, (list, dict, tuple)) else x
                    for x in row.values()
                ]
            )


def image_inputs(q, refs):
    from app.services.metadata.snapshot import _serialize_figure_entries

    mirror = q["figures"] or []
    valid = len(mirror) == len(refs)
    figures = []
    for n, f in enumerate(refs):
        valid = valid and (
            n == f["position"]
            and f["role"] in ("stem", "solution")
            and all(
                mirror[n].get(k) == f[k]
                for k in ("role", "artifact_id", "option_label", "path")
            )
            and bool(f["file_sha"])
            and f["actual_sha"] == f["file_sha"] == f["checksum"]
        )
        obj = SimpleNamespace(**f, artifact_metadata={k: f[k] for k in f["meta_keys"]})
        figures.append((obj, obj, f["mime_type"]))
    return _serialize_figure_entries(figures), valid


def card_input(q, figures):
    """按 jobs.snapshot_sync 的 v2 白名单重建，剔除内容摘要仍匹配的 AI 回填。"""
    payload = {
        k: q[k]
        for k in (
            "subject",
            "question_type",
            "stem_text",
            "options_json",
            "answer_text",
            "solution_text",
            "formulas",
        )
    }
    for field in ("answer", "solution"):
        value = payload[field + "_text"] or ""
        source = (q["content_provenance"] or {}).get(field) or {}
        if not value.strip() or (
            source.get("source") == "ai_generated"
            and source.get("content_hash") == hashlib.sha256(value.encode()).hexdigest()
        ):
            payload[field + "_text"] = None
    return dict(
        payload,
        question_id=q["id"],
        schema_version="question-enrichment-v2",
        figures=[
            {
                k: f[k]
                for k in (
                    "position",
                    "artifact_id",
                    "role",
                    "path",
                    "content_checksum",
                    "mime_type",
                )
            }
            for f in figures
        ],
    )


def check_card(q, card, figures):
    current = digest(card_input(q, figures))
    exists = bool(
        card
        and card["valid"]
        and card["owner"] == q["id"]
        and card["status"] == "ready"
        and (card["input_snapshot"] or {}).get("schema_version")
        == "question-enrichment-v2"
    )
    stored = digest(card["input_snapshot"]) if card else None
    verified = bool(
        exists and stored == card["projection_hash"] == card["input_hash"] == current
    )
    return dict(
        ready=exists,
        card_valid=verified,
        card_current=current,
        card_recomputed=stored,
        card_run=card.get("run_id"),
        card_hash=card.get("input_hash"),
        projection_hash=card.get("projection_hash"),
    )


def check_assessment(q, dimension, a, figures, card):
    from app.services.metadata.snapshot import _question_snapshot

    if not a:
        return {
            "state": "无指针" if not q[f"current_{dimension}_assessment_id"] else "断链"
        }
    current = None
    scope = a["course_scope"]
    if scope in ("hs_required", "hs_required_plus_selective"):
        payload = _question_snapshot(
            SimpleNamespace(**q), course_scope=scope, figures=figures
        ).payload
        current = digest(payload)
    stored = digest(a["input_snapshot"]) if a["input_snapshot"] else None
    bound = (
        q[f"current_{dimension}_assessment_id"] == a["id"]
        and a["question_id"] == a["owner"] == q["id"]
        and a["status"] == "succeeded"
        and q[dimension + "_applicability"] == "current"
    )
    valid = bool(
        bound and current and current == stored == a["input_hash"] == a["run_hash"]
    )
    original = "不适用"
    if (
        a["original_hash"]
        and a["original_hash"] == stored == a["input_hash"] == a["run_hash"]
    ):
        original = "一致"
    elif a["original_hash"]:
        before = dict(a["input_snapshot"] or {})
        for field in (card.get("result") or {}).get("applied_fields", []):
            before[field] = card["input_snapshot"][field]
        original = (
            "一致"
            if digest(before) == a["original_hash"] == card.get("original_hash")
            else "待核"
        )
    return dict(
        id=a["id"],
        run=a["run_id"],
        scope=scope,
        rule=a["version_key"],
        source=a["source"],
        delta=q["version"] - a["question_version"],
        assessment_hash=a["input_hash"],
        run_hash=a["run_hash"],
        recomputed=stored,
        current=current,
        original=original,
        original_hash=a["original_hash"],
        state="一致"
        if valid
        else ("无可复算的来源快照" if not a["input_hash"] or not stored else "待核"),
    )


TOPICS = {
    "基本不等式": "hs.inequality.am_gm",
    "平面向量": "hs.vector",
    "圆锥曲线": "hs.conic",
}


def features(q, refs, card, assessments, books, occurrences, other):
    from app.services.knowledge_research.evaluation import visible_key

    figures, images_ok = image_inputs(q, refs)
    imgs = tuple(
        (f["option_label"], f["actual_sha"]) for f in refs if f["role"] == "stem"
    )
    key = visible_key(q, imgs) if images_ok else None
    card_state = check_card(q, card, figures)
    ready = card_state["ready"]
    result = (card.get("result") or {}) if ready else {}
    checks = {}
    for name in ("knowledge", "difficulty"):
        a = assessments.get(q[f"current_{name}_assessment_id"])
        checks[name] = check_assessment(q, name, a, figures, card)
    ka = assessments.get(q["current_knowledge_assessment_id"]) or {}
    da = assessments.get(q["current_difficulty_assessment_id"]) or {}
    knowledge = (ka.get("knowledge_result") or {}).get("entries") or []
    ids = sorted({x["stable_id"] for x in knowledge})
    topics = [
        name
        for name, base in TOPICS.items()
        if any(k == base or k.startswith(base + ".") for k in ids)
    ]
    links = [
        (link["role"], link["node_id"], link["scope_key"])
        for link in books
        if link["state"] == "linked"
        and link["catalog_version"] == "sh-hs-math-v1"
        and link["node_id"]
        and link["content_fingerprint"] == q["content_fingerprint"]
    ]
    scopes = {x[2] for x in links}
    primary = {x[1] for x in links if x[0] == "primary"}
    extra = {x[1] for x in links if x[0] != "primary"}
    marks = set(re.findall(r"[（(]([1-9])[)）]", q["stem_text"]))
    part = bool(
        scopes - {"whole"}
        or ("1" in marks and "2" in marks)
        or any(k.get("sub_question") for k in knowledge)
    )
    lower = [x for x in other if x["grade"] in ("高一", "高二")]
    matched = [
        o
        for o in occurrences
        if o["candidate_id"]
        and all(q[k] == o[k] for k in ("stem_text", "options_json", "formulas"))
    ]
    image_match = [
        o
        for o in matched
        if (o["figures"] or []) == (q["figures"] or [])
        and all(f["import_job_id"] == o["import_job_id"] for f in refs)
        and images_ok
    ]
    raw = card_input(q, figures)
    proven = any(
        all(not raw[k] or o[k] == raw[k] for k in ("answer_text", "solution_text"))
        for o in image_match
    )
    trace = (
        "高三输入与图一致"
        if proven
        else "原答解待核"
        if image_match
        else "图源待核"
        if matched
        else "题面待核"
    )
    source = (q["content_provenance"].get("solution") or {}).get("source") or "unknown"
    body = source if (q["solution_text"] or "").strip() else "none"
    question_input_hash = digest(
        [
            "p0-visible-v1",
            q["question_type"],
            q["stem_text"],
            q["options_json"],
            q["formulas"],
            imgs,
        ]
    )
    return dict(
        id=q["id"],
        number=q["question_number"],
        version=q["version"],
        grade=q["grade"],
        stage=q["stage"],
        question_input_hash=question_input_hash,
        identity=digest(key) if key else None,
        images_ok=images_ok,
        image=bool(imgs),
        parts=part,
        part_scopes=sorted(scopes - {"whole"}),
        body=body,
        material="ready" if ready else body,
        **card_state,
        steps=len(result.get("steps") or []),
        entry=bool(result.get("entry")),
        turning=len(result.get("turning_points") or []),
        assessment_steps=len(ka.get("steps") or []),
        knowledge=checks["knowledge"],
        difficulty=checks["difficulty"],
        level=da.get("difficulty_label"),
        k_review=q["knowledge_review_status"],
        d_review=q["difficulty_review_status"],
        k_app=q["knowledge_applicability"],
        d_app=q["difficulty_applicability"],
        linked=bool(links),
        book_delta=q["version"] - books[0]["question_version"] if books else None,
        links=links,
        whole="whole" in scopes,
        primary=sorted(primary),
        support=sorted(extra),
        knowledge_ids=ids,
        methods=sorted({x["stable_id"] for x in ka.get("methods") or []}),
        gaps=sorted({x["name"] for x in ka.get("gaps") or []}),
        topics=topics,
        core=any(
            x.get("role") == "core"
            and any(
                x["stable_id"] == v or x["stable_id"].startswith(v + ".")
                for v in TOPICS.values()
            )
            for x in knowledge
        ),
        lower=sorted({x["grade"] for x in lower}),
        trace=trace,
        eligible_source=proven and images_ok,
        math_checked="未验算",
        context_checked="未核适用性",
        papers=sorted({o["paper_id"] for o in occurrences}),
        other_g12=sorted({x["paper_id"] for x in other if x["grade"] == "高三"}),
    )


# 考试院日程或考后评析只核对考试场次，不证明组卷网转录逐字无误。
DATES = {
    (2018, "秋"): ("06-07", "08000/20180507/10796"),
    (2019, "春"): ("01-05", "02300/20190105/12316"),
    (2021, "春"): ("01-09", "08000/20210109/14855"),
    (2022, "秋"): ("07-07", "08000/20220701/16473"),
    (2023, "春"): ("01-06", "08000/20221230/17117"),
    (2023, "秋"): ("06-07", "02200/20230608/17597"),
    (2024, "秋"): ("06-07", "02200/20240608/18545"),
    (2025, "秋"): ("06-07", "02200/20250608/19462"),
    (2026, "春"): ("01-03", "02300/20251118/19862"),
    (2026, "秋"): ("06-07", "02200/20260601/20300"),
}


def classify(p, orders):
    from app.services.knowledge_research.evaluation import CURRENT_YEARS

    title = re.sub(r"\s+", "", p["paper_title"])
    year = re.search(r"(?:19|20)\d\d", title)
    y = int(year[0]) if year else p["exam_year"]
    conflict = not y or p["exam_year"] not in (None, y)
    season = "冬季统一考试" if y == 1977 else "春" if "春" in title else "秋"
    track = (
        "文"
        if re.search("文科|（文）", title)
        else "理"
        if re.search("理科|（理）", title)
        else "未分或未注明"
    )
    suspect = bool(
        re.search(r"模拟|练习|仿真|预测", "".join([title, p.get("source_title") or ""]))
    )
    version = (
        "仿真模拟或模拟误标"
        if "模拟" in title
        else "春考练习待核"
        if suspect
        else "回忆版"
        if "回忆" in title
        else "网络收集版"
        if "网络收集" in title
        else "精编版"
        if "精编" in title
        else "正式卷题名（原件待核）"
    )
    era = next(
        (
            name
            for lo, hi, name in [
                (CURRENT_YEARS.start, CURRENT_YEARS.stop - 1, "现行上海双新不分文理"),
                (2017, CURRENT_YEARS.start - 1, "改革不分文理（旧教材）"),
                (2000, 2016, "文理分科"),
                (1977, 1999, "早期历史"),
            ]
            if y and lo <= y <= hi
        ),
        "时期外待核",
    )
    exceptional = "新课程卷" in title or "上海" not in title or conflict
    complete = sorted(orders) == list(range(1, 22)) and len(set(orders.values())) == 21
    verified = (
        not (suspect or exceptional)
        and (y, season) in DATES
        and bool(p["source_external_id"])
    )
    date, source = DATES.get((y, season), ("", "")) if verified else ("", "")
    candidate = bool(verified and complete and y in CURRENT_YEARS)
    # 当前冻结库只有标题、来源编号及场次证据，无官方原件逐题核对凭证。
    eligible = (
        candidate
        and p.get("official_text_verified") is True
        and "待核" not in p.get("status", "")
    )
    return dict(
        id=p["id"],
        title=p["paper_title"],
        external=p["source_external_id"],
        stored_year=p["exam_year"],
        year=y,
        season=season if not suspect or "春" in title else "非考试",
        track=track,
        era=era,
        version=version,
        date=f"{y}-{date}"
        if date
        else "不适用"
        if suspect
        else "1977-12-11至12，数学日待核"
        if y == 1977
        else "日待核",
        basis="标题、来源编号、卷内题序" + ("、考试院场次" if verified else ""),
        calendar=f"https://www.shmeea.edu.cn/page/{source}.html"
        if source
        else "https://yptimes.shyp.gov.cn/html/2016-08/23/content_6_2.htm"
        if y == 1977
        else None,
        status="可疑标签"
        if suspect
        else "地区或年份待核"
        if exceptional
        else "官方原卷逐题已核"
        if eligible
        else "场次核对，转录待核"
        if verified
        else "题名登记，日期待核",
        n=len(orders),
        continuity=sorted(orders) == list(range(1, len(orders) + 1)) and bool(orders),
        completeness=("21题连续且独立" if complete else "不满或不符21题")
        if y and 2017 <= y <= 2026
        else "按实收，原卷题量待核",
        suspect=suspect,
        exceptional=exceptional,
        eligible=eligible,
        pre_isolation_candidate=candidate,
        use="排除出真题锚点"
        if suspect or exceptional
        else "现行课程锚点候选"
        if candidate
        else "历史结构参照",
    )


def load_facts():
    papers = {p["id"]: p for p in rows("papers")}
    lineage = {q["id"]: q for q in rows("lineage")}
    assessments = {a["id"]: a for a in rows("assessments")}
    cards = {c["question_id"]: c for c in rows("cards")}

    def indexed(key):
        values = defaultdict(list)
        for x in rows(key):
            values[x["question_id"]].append(x)
        return values

    refs, books, occ, other = map(indexed, ("images", "books", "occurrences", "other"))
    facts = {}
    texts = {}
    for q in rows("questions"):
        i = q["id"]
        facts[i] = features(
            q, refs[i], cards.get(i, {}), assessments, books[i], occ[i], other[i]
        )
        texts[i] = q["stem_text"]
    return facts, papers, lineage, texts


def dist(items):
    return dict(Counter("空缺" if v is None else str(v) for v in items))


def organize(facts, papers, lineage, hist, texts, dst):
    from app.services.knowledge_research import evaluation as ev

    root = ev.roots(lineage)
    cohort = set(facts)
    protection, audit = ev.historical(hist, lineage, root, cohort)
    table(dst / "历史保护组.csv", audit)
    orders = defaultdict(dict)
    occurrences = []
    for o in rows("occurrences"):
        p, q = o["paper_id"], o["question_id"]
        if q in facts:
            if o["source_order"] in orders[p]:
                raise ValueError("卷内题序重复")
            orders[p][o["source_order"]] = q
        occurrences.append(
            {
                key: o[key]
                for key in (
                    "id",
                    "paper_id",
                    "source_order",
                    "question_no",
                    "question_id",
                    "candidate_id",
                    "linked_by_job_id",
                )
            }
        )
    records = [
        classify(p, orders[i]) for i, p in papers.items() if p["exam_type"] == TAG
    ]
    records.sort(key=lambda r: (r["year"] or 0, r["title"], r["id"]))
    versions = defaultdict(list)
    for r in records:
        if not r["suspect"] and not r["exceptional"]:
            versions[r["year"], r["season"], r["track"]].append(r)
    edges = []
    unpaired = set()
    unmatched_by_paper = defaultdict(set)
    for same in versions.values():
        if len(same) < 2:
            continue
        first = same[0]
        for r in same[1:]:
            a, b = orders[first["id"]], orders[r["id"]]
            matches, missing = ev.edition_matches(a, b, facts)
            unpaired.update(missing)
            for version in (first, r):
                unmatched_by_paper[version["id"]].update(
                    missing.intersection(orders[version["id"]].values())
                )
            r["version"] = "同年重复收录卷"
            r["basis"] += (
                f"，与 {first['external']} 跨序核对，共 {len(matches)} 对，异序 {sum(i != j for i, j, _, _ in matches)} 对"
            )
            for i, j, q, other in matches:
                basis = "同一主记录" if q == other else "规范化题面一致"
                edges.append(
                    (q, other, f"{basis}/{first['external']}/{i}/{r['external']}/{j}")
                )
            if missing:
                for version in (first, r):
                    version.update(eligible=False, status="同场版本未配对题待核")
    numbers = {x["number"]: q for q, x in facts.items()}
    if 22976 in numbers and 22727 in numbers:
        edges.append((numbers[22976], numbers[22727], "设计2.2变量互换等价"))
    group = ev.strong_groups(facts, edges)
    weak = ev.near_pairs(texts, group)
    table(
        dst / "同场对应及已证等价.csv", [dict(a=a, b=b, basis=c) for a, b, c in edges]
    )
    table(dst / "近重复待核.csv", [dict(a=a, b=b, dice=c) for a, b, c in weak])
    reasons = defaultdict(set)
    protect = defaultdict(set)
    for q in unpaired:
        reasons[group[q]].add("重收卷未配对")
    for q, g in group.items():
        protect[g].update(protection.get(q, ()))
        if not facts[q]["identity"]:
            reasons[g].add("题面或图不完整")
        if not facts[q]["eligible_source"]:
            reasons[g].add("跨年级来源待核" if facts[q]["lower"] else "高三原件待核")
    for a, b, _ in weak:
        reasons[group[a]].add("近重复")
        reasons[group[b]].add("近重复")
    protected = {g for g, v in protect.items() if v}
    tagged = set()
    suspicious = set()
    for r in records:
        p = r["id"]
        qs = set(orders[p].values())
        tagged.update(qs)
        if r["suspect"]:
            suspicious.update(qs)
        if r["suspect"] or r["exceptional"]:
            for q in qs:
                reasons[group[q]].add("可疑标签或身份")
        hits = sorted(facts[q]["number"] for q in qs if group[q] in protected)
        r.update(
            unique=len(qs),
            edition_unmatched=len(unmatched_by_paper[p]),
            edition_unmatched_numbers=sorted(
                facts[q]["number"] for q in unmatched_by_paper[p]
            ),
            dev=len(hits),
            dev_numbers=hits,
            dev_sources=sorted({s for q in qs for s in protect[group[q]]}),
            material=dist(facts[q]["material"] for q in qs),
            cross=sum(len(facts[q]["papers"]) > 1 for q in qs),
            cross_other=sum(
                any(papers[j]["exam_type"] != TAG for j in facts[q]["papers"])
                for q in qs
            ),
        )
    blocked = {
        r["id"]
        for r in records
        if any(group[q] in reasons for q in orders[r["id"]].values())
    }
    selected = ev.select_year(records, blocked)
    complete_years = [
        y
        for y in ev.CURRENT_YEARS
        if {
            r["season"]
            for r in records
            if r["year"] == y and r["pre_isolation_candidate"]
        }
        == {"春", "秋"}
    ]
    reserve = selected or min(
        complete_years,
        key=lambda y: (
            sum(
                r["dev"]
                for r in records
                if r["year"] == y and r["pre_isolation_candidate"]
            ),
            -y,
        ),
        default=None,
    )
    held = {
        r["id"]
        for r in records
        if reserve
        and r["year"] == reserve
        and (r["eligible"] if selected else r["pre_isolation_candidate"])
    }
    direct = {q for p in held for q in orders[p].values()}
    held_groups = {group[q] for q in direct}
    if not selected:
        for g in held_groups:
            reasons[g].add("整年候选预隔离")
    # 对整年卷逐题扫描全库。宽松骨架只触发隔离，不能证明数学等价。
    wide = ev.skeleton_pairs(texts, direct)
    for _, other, _ in wide:
        if group[other] not in held_groups:
            reasons[group[other]].add("整年宽松骨架待核")
    assignment, overlaps, strata = ev.partition(
        facts,
        papers,
        group,
        weak,
        protected,
        held_groups if selected else set(),
        set(reasons),
    )
    if any(
        assignment[q] not in ("高疑待核", "开发回归", "整年封存") for _, q, _ in wide
    ):
        raise ValueError("整年宽松骨架候选泄漏")
    for r in records:
        r["year_blockers"] = sorted(
            {
                reason
                for q in orders[r["id"]].values()
                for reason in reasons.get(group[q], ())
                if reason != "整年候选预隔离"
            }
        )
        r["annual_clean"] = r["eligible"] and not r["dev"] and not r["year_blockers"]
        r["pre_isolated"] = not selected and r["id"] in held
        if r["id"] in held:
            r["use"] = "整年真题封存测试" if selected else "预隔离，整年未获准"
        r["sets"] = dist(assignment[q] for q in orders[r["id"]].values())
    copies = []
    for o in occurrences:
        q = o["question_id"]
        o.update(cluster=group.get(q), dataset=assignment.get(q))
        if group.get(q) in held_groups and o["paper_id"] not in held:
            copies.append(o)
    if any(o["dataset"] in ("发现", "验证", "常规封存") for o in copies) or any(
        assignment[q] in ("发现", "验证", "常规封存") for q in suspicious | direct
    ):
        raise ValueError("封存或可疑卷泄漏")
    for q, f in facts.items():
        g = group[q]
        f.update(
            cluster=g,
            dataset=assignment[q],
            protection=sorted(protect[g]),
            isolation=sorted(reasons.get(g, ())),
        )
    table(dst / "真题逐卷身份.csv", records)
    table(dst / "题次与分组.csv", occurrences)
    table(dst / "整年候选跨卷副本.csv", copies)
    table(dst / "题目与来源核验.csv", list(facts.values()))
    table(
        dst / "同源分组与切分.csv",
        [
            {
                k: f[k]
                for k in (
                    "id",
                    "number",
                    "cluster",
                    "dataset",
                    "identity",
                    "protection",
                    "isolation",
                    "papers",
                )
            }
            for f in facts.values()
        ],
    )
    table(dst / "分层配额.csv", strata)
    table(
        dst / "归并链.csv",
        [
            dict(
                id=i,
                number=lineage[i]["question_number"],
                parent=lineage[i]["merged_into_id"],
                root=q,
                cluster=group.get(q),
                dataset=assignment.get(q),
            )
            for i, q in sorted(root.items())
            if q in cohort
        ],
    )
    cross = sorted(
        q
        for q in tagged
        if any(papers[p]["exam_type"] != TAG for p in facts[q]["papers"])
    )
    table(
        dst / "真题跨标签复现.csv",
        [
            dict(
                id=q,
                number=facts[q]["number"],
                cluster=group[q],
                dataset=assignment[q],
                tagged=[p for p in facts[q]["papers"] if papers[p]["exam_type"] == TAG],
                others=[p for p in facts[q]["papers"] if papers[p]["exam_type"] != TAG],
            )
            for q in cross
        ],
    )
    table(
        dst / "跨年级溯源.csv",
        [
            dict(
                **o,
                number=facts[o["question_id"]]["number"],
                trace=facts[o["question_id"]]["trace"],
                dataset=assignment[o["question_id"]],
            )
            for o in rows("other")
            if o["grade"] != "高三"
        ],
    )
    table(
        dst / "历史题单对账.csv",
        [
            dict(
                sheet=k,
                id=i,
                root=root.get(i),
                current=facts.get(root.get(i), {}).get("material"),
            )
            for k, v in hist["ids"].items()
            for i in v
        ],
    )
    raw = Counter(o["paper_id"] for o in occurrences)
    table(
        dst / "来源卷.csv",
        [
            dict(
                **p,
                raw=raw[i],
                qualified=len(orders[i]),
                unique=len(set(orders[i].values())),
            )
            for i, p in papers.items()
        ],
    )
    by_type = defaultdict(list)
    for i, p in papers.items():
        if orders[i]:
            for k in ("exam_year", "exam_type"):
                by_type[k, str(p[k] or "空缺")].append(i)
    breakdown = [
        dict(
            field=k,
            value=v,
            papers=len(ps),
            occurrences=sum(len(orders[i]) for i in ps),
            questions=len({q for i in ps for q in orders[i].values()}),
        )
        for (k, v), ps in sorted(by_type.items())
    ]
    table(dst / "年份与考试类型.csv", breakdown)
    summary = {}
    summary["01来源"] = dict(
        all=len(papers),
        with_questions=sum(bool(orders[i]) for i in papers),
        empty=len(papers) - len(raw),
        ineligible=sum(bool(raw[i]) and not orders[i] for i in papers),
        raw=len(occurrences),
        qualified=sum(map(len, orders.values())),
    )
    summary["02归并"] = dict(
        masters=len(facts),
        aliases=sum(q != i and q in cohort for i, q in root.items()),
        with_alias=len({q for i, q in root.items() if q != i and q in cohort}),
        non_g12=sum(f["grade"] != "高三" for f in facts.values()),
        missing_stage=sum(not f["stage"] for f in facts.values()),
    )
    summary["03年份卷类"] = breakdown
    summary["04真题"] = dict(
        papers=len(records),
        occurrences=sum(r["n"] for r in records),
        unique=len(tagged),
        material=dist(facts[q]["material"] for q in tagged),
        suspect=len(suspicious),
        suspect_papers=sum(r["suspect"] for r in records),
        suspect_material=dist(facts[q]["material"] for q in suspicious),
        cross=len(cross),
        versions=dist(r["version"] for r in records),
        era=dist(r["era"] for r in records),
        uses=dist(r["use"] for r in records),
        complete_years=complete_years,
        eligible=sum(r["eligible"] for r in records),
        selected=selected,
        reserve=reserve,
        direct=len(direct),
        skeleton_scan=dict(
            anchors=len(direct),
            comparisons=len(direct) * len(texts),
            metric="max(2*LCS/(m+n))",
            channels=["规范化去命令及环境", "原串去命令"],
            threshold=0.70,
            matches=[
                dict(
                    anchor=facts[q]["number"],
                    target=facts[other]["number"],
                    score=score,
                    same_cluster=group[q] == group[other],
                    dataset=assignment[other],
                )
                for q, other, score in wide
            ],
        ),
        held_groups=len(held_groups),
        held_all=sum(g in held_groups for g in group.values()),
        extra_occurrences=len(copies),
        extra_masters=len({o["question_id"] for o in copies}),
        reserve_sets=dist(assignment[q] for q in direct),
        copy_sets=dist(o["dataset"] for o in copies),
    )
    d2 = [x for x in audit if x["source"] == "d2"]
    coverage = {}
    for name in ev.SETS:
        qs = [q for q in facts if assignment[q] == name]
        ps = [o["paper_id"] for o in occurrences if o["dataset"] == name]
        coverage[name] = dict(
            groups=len({group[q] for q in qs}),
            questions=len(qs),
            papers=len(set(ps)),
            occurrences=len(ps),
            types=dist(papers[p]["exam_type"] for p in ps),
            years=dist(papers[p]["exam_year"] for p in ps),
            material=dist(facts[q]["material"] for q in qs),
            images=sum(facts[q]["image"] for q in qs),
            parts=sum(facts[q]["parts"] for q in qs),
            topics=sum(bool(facts[q]["topics"]) for q in qs),
            tagged=len(tagged.intersection(qs)),
            families="P0未标定",
        )
    table(dst / "集合覆盖.csv", [dict(dataset=k, **v) for k, v in coverage.items()])
    if (
        sum(v["occurrences"] for v in coverage.values())
        != summary["01来源"]["qualified"]
    ):
        raise ValueError("集合题次合计与冻结题次不符")
    summary["10隔离"] = dict(
        seed=ev.SEED,
        clusters=len(set(group.values())),
        weak=len(weak),
        strong_pairs=len(edges),
        edition_unmatched=len(unpaired),
        identity_excess=sum(
            v - 1
            for v in Counter(
                x["identity"] for x in facts.values() if x["identity"]
            ).values()
        ),
        strata=len(strata),
        sets=coverage,
        leaks=overlaps,
        reasons=dist(s for v in reasons.values() for s in v),
        protected=dist(s for v in protect.values() for s in v),
        historical=hist["historical_groups"],
        merge=len(hist["merge"]),
        d2=len(d2),
        members=sum(len(x["members"]) for x in d2),
        dims=sum(x["dimension_diff"] for x in d2),
        labels=sum(x["label_diff"] for x in d2),
        by_dimension=[
            sum(len({r["levels"][i] for r in x["detail"]}) > 1 for x in d2)
            for i in range(3)
        ],
        in_scope=dist(x["source"] for x in audit if x["inside"]),
        history_split=dist(x["source"] for x in audit if len(x["roots"]) > 1),
    )
    identity_sets = defaultdict(set)
    for f in facts.values():
        if f["identity"]:
            identity_sets[f["identity"]].add(f["dataset"])
    if any(len(v) > 1 for v in identity_sets.values()) or any(
        assignment[a] != assignment[b] for a, b, _ in edges
    ):
        raise ValueError("题面键或已核对应题跨集合")
    for label in ("merge", "d2", "设计案例"):
        for entry in audit:
            if entry["source"] == label and any(
                assignment[q] != "开发回归" for q in entry["roots"] if q in cohort
            ):
                raise ValueError("历史保护组漏锁")
    return summary


def panorama(facts, dst):
    values = list(facts.values())
    ready = [f for f in values if f["ready"]]
    joint = [
        f
        for f in ready
        if f["k_app"] == "current" and f["linked"] and f["knowledge"].get("id")
    ]
    summary = {}
    summary["05解析"] = dict(
        material=dist(f["material"] for f in values),
        body=dist(f["body"] for f in values),
        hashes=dist(f["card_valid"] for f in ready),
        coverage=sum(f["material"] != "none" for f in values) / len(values),
        projections=sum(bool(f["card_run"]) for f in values),
    )
    metrics = dict(
        joint=len(joint),
        joint_review=dist(f["k_review"] for f in joint),
        joint_scope=dist(f["knowledge"]["scope"] for f in joint),
        joint_rule=dist(f["knowledge"]["rule"] for f in joint),
        joint_steps_differ=sum(f["steps"] != f["assessment_steps"] for f in joint),
    )
    for k in ("knowledge", "difficulty"):
        assessed = [f[k] for f in values if "id" in f[k]]
        metrics[k] = dict(
            review={
                **dict.fromkeys(["suggested", "needs_review", "confirmed"], 0),
                **dist(f[k[0] + "_review"] for f in values),
            },
            applicability=dist(f[k[0] + "_app"] for f in values),
            state=dist(f[k]["state"] for f in values),
            scopes=dist(a["scope"] for a in assessed),
            delta=dist(a["delta"] for a in assessed),
            original=dist(a["original"] for a in assessed),
            rules=dist(a["rule"] for a in assessed),
        )
    metrics["levels"] = dist(f["level"] for f in values)
    summary["06评估"] = metrics
    nodes = json.loads((OUT / "冻结/sh_hs_math_v1.json").read_text())["nodes"]
    catalog = json.loads((OUT / "冻结/high_school_math_v1.json").read_text())["entries"]
    parent = {n["id"]: n["parent_id"] for n in nodes}
    counts = defaultdict(Counter)
    tags = Counter()
    gaps = Counter()
    for f in values:
        tags.update(set(f["knowledge_ids"] + f["methods"]))
        gaps.update(f["gaps"])
        hits = set()
        for role, node, scope in f["links"]:
            while node:
                hits.add((role, node))
                hits.add(("all", node))
                node = parent[node]
        for role, node in hits:
            counts[node][role] += 1
    table(
        dst / "教材目录频次.csv",
        [
            dict(
                id=n["id"],
                type=n["type"],
                title=n["title"],
                **{
                    k: counts[n["id"]][k]
                    for k in ("all", "primary", "supporting", "prerequisite")
                },
            )
            for n in nodes
        ],
    )
    table(
        dst / "知识与方法频次.csv",
        [
            dict(
                id=e["stable_id"],
                name=e["name"],
                category=e["category"],
                questions=tags[e["stable_id"]],
            )
            for e in catalog
            if e["category"] in ("knowledge", "method")
        ],
    )
    table(
        dst / "目录缺口.csv",
        [
            dict(name=n, questions=c)
            for n, c in sorted(gaps.items(), key=lambda it: (-it[1], it[0]))
        ]
        or [dict(name="无非空记录", questions=0)],
    )
    linked = [f for f in values if f["linked"]]
    summary["07教材"] = dict(
        linked=len(linked),
        whole=sum(f["whole"] for f in linked),
        only_parts=sum(not f["whole"] for f in linked),
        book_delta=dist(f["book_delta"] for f in linked),
        multi_primary=sum(len(f["primary"]) > 1 for f in linked),
        auxiliary=sum(bool(f["support"]) for f in linked),
        supporting=sum(any(x[0] == "supporting" for x in f["links"]) for f in linked),
        prerequisite=sum(
            any(x[0] == "prerequisite" for x in f["links"]) for f in linked
        ),
        directory=dist(n["type"] for n in nodes),
        covered=dist(n["type"] for n in nodes if counts[n["id"]]["all"]),
        catalog=dist(e["category"] for e in catalog),
        used=dist(e["category"] for e in catalog if tags[e["stable_id"]]),
        gaps=len(gaps),
        top_gaps=sorted(gaps.items(), key=lambda it: (-it[1], it[0]))[:20],
    )
    summary["08图与分问"] = dict(
        images=sum(f["image"] for f in values),
        image_errors=sum(not f["images_ok"] for f in values),
        parts=sum(f["parts"] for f in values),
        part_counts=dist(len(f["part_scopes"]) for f in values),
        steps=sum(f["steps"] for f in ready),
        turning=dist(f["turning"] for f in ready),
        entry=dist(f["entry"] for f in ready),
        image_parts=dist((f["image"], f["parts"]) for f in values),
    )
    topic = [f for f in joint if f["topics"]]
    shared = [f for f in values if f["lower"]]

    def hit(nodes):
        return any(
            n == "required-1:2.3" or n.startswith(("required-2:8.", "selective-1:2."))
            for n in nodes
        )

    summary["09复现"] = dict(
        sh_multi=sum(len(f["papers"]) > 1 for f in values),
        all_g12_multi=sum(len(f["papers"]) + len(f["other_g12"]) > 1 for f in values),
        repeated=dist(len(f["papers"]) for f in values),
        shared=len(shared),
        shared_ready=sum(f["ready"] for f in shared),
        shared_trace=dist(f["trace"] for f in shared),
        shared_card_trace=dist(f["trace"] for f in shared if f["ready"]),
        grades=dist(tuple(f["lower"]) for f in shared),
        topics=dist(t for f in topic for t in f["topics"]),
        union=len(topic),
        core=sum(f["core"] for f in topic),
        needs_review=sum(f["k_review"] == "needs_review" for f in topic),
        multi=sum(len(f["papers"]) > 1 for f in topic),
        topic_multi=dist(t for f in topic if len(f["papers"]) > 1 for t in f["topics"]),
        no_primary=sum(not hit(f["primary"]) for f in topic),
        only_support=sum(
            not hit(f["primary"])
            and hit([n for role, n, _ in f["links"] if role == "supporting"])
            for f in topic
        ),
        supporting_or_prerequisite=sum(
            not hit(f["primary"]) and hit(f["support"]) for f in topic
        ),
        all_g12_topic_multi=sum(
            len(f["papers"]) + len(f["other_g12"]) > 1 for f in topic
        ),
        all_current_topics=sum(
            bool(f["topics"]) and f["k_app"] == "current" for f in values
        ),
    )
    return summary


def replay(dst):
    base = OUT / "冻结"
    verify_seal(base)
    hist = json.loads((base / "history.json").read_text())
    dst.mkdir(mode=0o700)
    facts, papers, lineage, texts = load_facts()
    stats = organize(facts, papers, lineage, hist, texts, dst)
    stats.update(panorama(facts, dst))
    save(dst / "十类全景.json", stats)
    table(
        dst / "发现集题单.csv",
        [
            dict(
                id=f["id"],
                question_input_hash=f["question_input_hash"],
                card_reference=f["card_valid"] and f["eligible_source"],
                knowledge_reference=f["knowledge"]["state"] == "一致"
                and f["knowledge"].get("original") != "待核",
                difficulty_reference=f["difficulty"]["state"] == "一致"
                and f["difficulty"].get("original") != "待核",
            )
            for f in facts.values()
            if f["dataset"] == "发现"
        ],
    )
    actual = stats["05解析"]["material"]
    measures = ["有题卷", "题次", "主记录", "就绪卡", "仅正文", "无解析"]
    old = [1342, 29527, 24012, 11078, 2474, 10460]
    start = [1894, 41609, 33869, 20499, 2485, 10885]
    live = [
        stats["01来源"]["with_questions"],
        stats["01来源"]["qualified"],
        len(facts),
        actual.get("ready", 0),
        len(facts) - actual.get("ready", 0) - actual.get("none", 0),
        actual.get("none", 0),
    ]
    if any(t[2] != sum(t[3:]) for t in (old, start, live)):
        raise ValueError("互斥分母不闭合")
    table(
        dst / "双基线.csv",
        [
            dict(
                metric=k, history=a, start=b, frozen=c, vs_history=c - a, vs_start=c - b
            )
            for k, a, b, c in zip(measures, old, start, live, strict=True)
        ],
    )
    return {p.name: sha(p) for p in sorted(dst.iterdir())}


def fingerprints():
    base = OUT / "冻结"
    return {n: sha(base / n) for n in ("snapshot.json", "history.json")}


def run_twice(destination=None):
    """由两个独立解释器读取同一封存输入。目标可指定未使用过的重放目录。"""
    import os
    import subprocess
    import sys
    from datetime import datetime
    from zoneinfo import ZoneInfo

    destination = destination or OUT
    destination.mkdir(mode=0o700, parents=True, exist_ok=True)
    evidence = []
    inputs = fingerprints()
    base = OUT / "冻结"
    verify_seal(base)
    seal_hash = sha(base / "seal.json")
    child = """import os,sys,json
from pathlib import Path
from app.services.knowledge_research import corpus
corpus.OUT=Path(sys.argv[1])
hashes=corpus.replay(Path(sys.argv[2]))
print(json.dumps(dict(pid=os.getpid(),seed=os.environ["PYTHONHASHSEED"],outputs=hashes)))
"""
    for n in (1, 2):
        start = datetime.now(ZoneInfo("Asia/Shanghai"))
        output = destination / f"重放{n}"
        proc = subprocess.run(
            [
                sys.executable,
                "-B",
                "-c",
                child,
                str(OUT.resolve()),
                str(output.resolve()),
            ],
            env={**os.environ, "PYTHONHASHSEED": str(n)},
            cwd=HERE.parents[3],
            check=True,
            stdout=subprocess.PIPE,
            text=True,
        )
        run = json.loads(proc.stdout)
        if (
            run["seed"] != str(n)
            or fingerprints() != inputs
            or sha(base / "seal.json") != seal_hash
        ):
            raise ValueError("子进程种子或封存输入变化")
        if run["outputs"] != {p.name: sha(p) for p in output.iterdir()}:
            raise ValueError("重放文件摘要变化")
        evidence.append(
            dict(
                start=start.isoformat(),
                end=datetime.now(start.tzinfo).isoformat(),
                **run,
                sha256=digest(run["outputs"]),
            )
        )
    if (
        evidence[0]["pid"] == evidence[1]["pid"]
        or evidence[0]["outputs"] != evidence[1]["outputs"]
    ):
        raise ValueError("两次重放不一致")
    save(
        destination / "重放一致性.json",
        dict(
            inputs=inputs,
            input_sha256=digest(inputs),
            seal_sha256=seal_hash,
            runs=evidence,
            code={p.name: sha(p) for p in sorted(HERE.parent.glob("*.py"))},
            identical=True,
        ),
    )


if __name__ == "__main__":
    import argparse
    import os

    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["freeze", "history", "seal", "replay"])
    action = parser.parse_args().action
    {
        "freeze": freeze,
        "history": history,
        "seal": lambda: seal(OUT / "冻结"),
        "replay": run_twice,
    }[action]()
