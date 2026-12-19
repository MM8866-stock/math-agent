"""全库活跃数学正式题候选聚类、确定性筛选与冲突预分流。"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from hashlib import sha256
import json
import re
from types import SimpleNamespace
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import settings
from app.services.composer_snapshots.storage import read_storage_bytes, validate_image
from app.services.paper_composer.eligibility import explicit_high_school_math
from app.services.question_processing.jobs import SCHEMA_VERSION
from app.services.questions.merge_identity import (
    _ARGUMENTS,
    _DROP_MATH_TOKENS,
    _SYMBOLS,
    _TEX,
    _UNDERLINE_BLANK,
    extended_compatibility_issue,
    formal_identity,
)
from app.services.questions.option_figures import require_option_figure_binding
from app.utils.errors import BusinessError

ADJUDICATION_PROMPT_VERSION = "question-dedup-v1"

ACTIVE_MATH_ROWS_SQL = r"""
select q.id, q.question_number, q.version, q.content_fingerprint, q.subject, q.question_type,
       q.stage, q.grade, q.quality_status,
       q.stem_text, q.options_json, q.figures, q.difficulty_label, q.answer_text,
       q.solution_text, q.analysis_text, q.key_point_text, q.notes_text, q.formulas,
       q.content_provenance,
       q.current_knowledge_assessment_id, q.current_difficulty_assessment_id,
       case when q.difficulty_applicability='current' then a.difficulty_label end as level,
       (q.knowledge_review_status in ('confirmed','skipped') or q.difficulty_review_status in ('confirmed','skipped')
        or t.source='manual') is true as manual,
       (jsonb_path_exists(q.content_provenance, '$.* ? (@.source == "human")')
        or q.updated_by is not null) is true as edited,
       (q.content_provenance->'answer'->>'source'='human'
        or q.content_provenance->'solution'->>'source'='human') is true as human_content,
       (r.valid and pr.status='ready' and pr.input_snapshot->>'schema_version'=:schema) is true as ready,
       (q.difficulty_applicability='current' and a.difficulty_label is not null) is true as difficulty,
       (q.knowledge_applicability='current' and q.current_knowledge_assessment_id is not null) is true as knowledge,
       (q.difficulty_applicability='current' and q.knowledge_applicability='current') is true as assessed,
       (t.state='linked') is true as linked,
       coalesce(q.answer_text ~ '\S', false) as has_answer,
       coalesce(q.solution_text ~ '\S', false) as has_solution,
       coalesce(q.analysis_text ~ '\S', false) as has_analysis,
       coalesce(q.key_point_text ~ '\S', false) as has_key_point,
       coalesce(q.notes_text ~ '\S', false) as has_notes,
       (q.content_provenance->'solution'->>'source'='original') is true as original_solution,
       (q.content_provenance->'answer'->>'source'='original') is true as original,
       q.xmin::text as stamp, q.created_by_job_id
from questions q
left join question_processing_results r on r.question_id=q.id
left join question_processing_runs pr on pr.id=r.run_id and pr.question_id=q.id
left join question_metadata_assessments a on a.id=q.current_difficulty_assessment_id and a.question_id=q.id
left join question_textbook_revisions t on t.question_id=q.id and t.is_current
where q.merged_into_id is null and q.quality_status='active' and q.subject in ('math','数学')
"""

BUSY_IDS_SQL = """
with pending_candidates as materialized (
    select c.duplicate_of_question_id, c.split_evidence->>'published_question_id' published_id
    from question_candidates c join import_jobs i on i.id=c.import_job_id where i.status!='succeeded'
)
select question_id from question_processing_runs where status in ('queued','running','awaiting_decision')
union select question_id from question_metadata_runs where status in ('queued','running')
union select question_id from textbook_jobs where state in ('queued','running')
union select question_id from zjw_solution_backfill_runs where status='running'
union select pq.question_id from zjw_solution_backfill_runs b join paper_questions pq on pq.candidate_id=b.candidate_id where b.status='running'
union select pq.question_id from paper_questions pq join import_jobs i on i.id=pq.linked_by_job_id where i.status!='succeeded'
union select q.id from questions q join import_jobs i on i.id=q.created_by_job_id where i.status!='succeeded'
union select duplicate_of_question_id from pending_candidates where duplicate_of_question_id is not null
union select q.id from question_candidates c join questions q on q.id::text=c.duplicate_evidence->>'published_question_id'
where c.status='approved' and c.duplicate_evidence ? 'published_question_id'
union select q.id from pending_candidates c join questions q on q.id::text=c.published_id
union select a.question_id from audit_events a join import_jobs i on i.id=a.import_job_id
where i.status!='succeeded' and a.action='question.published' and a.question_id is not null
"""

IMAGES_SQL = """
select r.question_id, r.position, r.role, r.option_label, r.artifact_id, r.path,
       f.sha256, f.storage_key, a.checksum, a.import_job_id, f.mime_type, f.size_bytes
from question_figure_references r
left join processing_artifacts a on a.id=r.artifact_id
left join files f on f.id=a.file_id
"""

ALIASES_SQL = """
select id, merged_into_id, version, subject, question_type, stem_text, options_json,
       figures, created_by_job_id, answer_text, formulas
from questions where merged_into_id = any(:ids) order by id
"""

_PUNCT_MAP = str.maketrans("。．，、；：！？（）【】“”‘’\u3000", "..,,;:!?()[]\"\"'' ")
_MATH_DELIM_RE = re.compile(r"(?<!\\)\$|\\[()[\]]")
_BLANK_RE = re.compile(r"\\underline\s*\{(?:\s|\\(?:q?quad(?![a-zA-Z])|[,;:! ]|hspace\*?\s*\{[^{}]*\}))+\}|(?<![\\_])_{3,}|\((?:\s|\\(?:q?quad(?![a-zA-Z])|[,;:! ]|hspace\*?\s*\{[^{}]*\}))*\)")
_DIGIT_GAP_RE = re.compile(r"(?<=\d)(?:\s|\\[,;:! ]|\\q?quad)+(?=\d)")


@dataclass(frozen=True)
class CandidateCluster:
    cluster_key: str
    group_input_hash: str
    kind: str  # deterministic_auto_merge | needs_adjudication | multi_human_conflict | busy | skipped_incomplete | unsafe
    rows: list[dict]
    aliases: list[dict]
    conflict_type: str | None = None
    reason: str | None = None


def images_for(row: dict, refs: list) -> tuple[tuple[str | None, str], ...] | None:
    mirror = row["figures"] if row["figures"] is not None else []
    if not isinstance(mirror, list) or len(mirror) != len(refs) or not all(isinstance(item, dict) for item in mirror):
        return None
    try:
        require_option_figure_binding(row["options_json"], mirror)
    except BusinessError:
        return None
    result = []
    for pos, (item, ref) in enumerate(zip(mirror, refs, strict=True)):
        if (
            pos != ref.position
            or item.get("role") != ref.role
            or ref.role not in ("stem", "solution")
            or item.get("option_label") != ref.option_label
            or item.get("artifact_id") != str(ref.artifact_id)
            or item.get("path") != ref.path
            or not ref.sha256
            or ref.sha256 != ref.checksum
            or not ref.import_job_id
            or ref.import_job_id != row["created_by_job_id"]
        ):
            return None
        if ref.role == "stem":
            result.append((ref.option_label, ref.sha256))
    return tuple(result)


def verify_files(refs: list) -> bool:
    for ref in refs:
        try:
            raw = read_storage_bytes(storage_root=settings.STORAGE_ROOT, storage_key=ref.storage_key)
            validate_image(
                raw=raw,
                expected_sha256=ref.sha256,
                expected_size=ref.size_bytes,
                mime_type=ref.mime_type,
            )
        except BusinessError:
            return False
    return True


def _candidate_layout_text(text_val: str) -> str:
    """仅用于高召回候选聚类，不直接作为合并凭证。保证是 formal_identity 的严格超集，并保护换行与数字间距。"""
    s = (text_val or "").strip().replace("\r\n", "\n").replace(r"\\", "\u2064")
    s = _DIGIT_GAP_RE.sub("\u2062", s)
    s = _UNDERLINE_BLANK.sub("□", s)
    s = _MATH_DELIM_RE.sub("", s.translate(_PUNCT_MAP))
    s = _BLANK_RE.sub("□", s)
    raw_tokens = [
        _SYMBOLS.get(tok, tok)
        for tok in _TEX.findall(s)
        if tok not in _DROP_MATH_TOKENS
    ]
    tokens: list[str] = []
    i = 0
    while i < len(raw_tokens):
        tok = raw_tokens[i]
        tokens.append(tok)
        i += 1
        for _ in range(_ARGUMENTS.get(tok, 0)):
            if i >= len(raw_tokens):
                break
            if (
                raw_tokens[i] == "{"
                and i + 2 < len(raw_tokens)
                and raw_tokens[i + 2] == "}"
                and re.fullmatch(r"[a-zA-Z0-9]", raw_tokens[i + 1])
            ):
                tokens.append(raw_tokens[i + 1])
                i += 3
            elif re.fullmatch(r"[a-zA-Z0-9]", raw_tokens[i]):
                tokens.append(raw_tokens[i])
                i += 1
            else:
                break
    out = "".join(tokens).replace("\u2064", r"\\").removesuffix(".")
    return out


def _candidate_options_layout(options_json, question_type: str, images: tuple) -> tuple | None:
    options = options_json
    if isinstance(options, dict):
        if set(options) != {"options"} or not isinstance(options["options"], list):
            return None
        options = options["options"]
    if options is None:
        options = []
    if not isinstance(options, list) or (question_type == "choice" and len(options) < 2):
        return None
    bound = {label for label, _ in images if label is not None}
    legacy = all(isinstance(item, str) for item in options)
    if legacy and bound:
        return None
    entries = []
    seen = set()
    for index, item in enumerate(options):
        if legacy:
            label, body = chr(65 + index), item
        elif isinstance(item, dict) and set(item) == {"label", "text"}:
            label, body = item["label"], item["text"]
        else:
            return None
        if not isinstance(label, str) or not re.fullmatch("[A-H]", label) or label in seen:
            return None
        if not isinstance(body, str) or (not body.strip() and label not in bound):
            return None
        seen.add(label)
        entries.append((label, _candidate_layout_text(body)))
    if not bound.issubset(seen):
        return None
    return tuple(entries)


def _has_stem_material(stem: str, images: tuple) -> bool:
    compact = re.sub(r"\s+", "", stem or "")
    if not compact:
        return False
    has_main = any(label is None for label, _ in images)
    if not has_main and re.search(r"如图|下图|图示|上图|见图", compact):
        return False
    if not has_main and "|" not in compact and re.search(r"如表|下表|表格如下", compact):
        return False
    return True


def candidate_cluster_key(row: dict, images: tuple) -> str | None:
    qtype = getattr(row["question_type"], "value", row["question_type"])
    if not qtype or qtype == "unknown":
        return None
    stem = row.get("stem_text") or ""
    if not _has_stem_material(stem, images):
        return None
    opts = _candidate_options_layout(row.get("options_json"), qtype, images)
    if opts is None:
        return None
    payload = [row["subject"], qtype, _candidate_layout_text(stem), opts, images]
    return sha256(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


def compute_group_input_hash(rows: list[dict], aliases: list[dict]) -> str:
    """对成员完整语义内容计算稳定摘要，作为裁决缓存与冲突单去重键。"""
    items = []
    for r in sorted(rows, key=lambda x: str(x["id"])):
        items.append(
            {
                "id": str(r["id"]),
                "question_type": getattr(r["question_type"], "value", r["question_type"]),
                "stem_text": r["stem_text"],
                "options_json": r["options_json"],
                "answer_text": r["answer_text"],
                "formulas": r["formulas"],
                "images": r.get("stem_images", ()),
            }
        )
    alias_items = [
        {
            "id": str(a["id"]),
            "merged_into_id": str(a["merged_into_id"]),
            "stem_text": a["stem_text"],
            "answer_text": a["answer_text"],
            "formulas": a["formulas"],
        }
        for a in sorted(aliases, key=lambda x: str(x["id"]))
    ]
    raw = json.dumps(
        {"v": ADJUDICATION_PROMPT_VERSION, "rows": items, "aliases": alias_items},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return sha256(raw.encode("utf-8")).hexdigest()


def discover_clusters(
    db: Session,
    *,
    allow_incomplete_answer_merge: bool = True,
    target_question_ids: set[UUID] | None = None,
) -> tuple[int, list[CandidateCluster]]:
    """扫描活跃数学正式题，返回 (扫描题数, 候选聚类列表)。"""
    sql = ACTIVE_MATH_ROWS_SQL
    params: dict = {"schema": SCHEMA_VERSION}
    if target_question_ids is not None:
        sql += " and q.id = any(:target_ids)"
        params["target_ids"] = list(target_question_ids)

    rows = {r["id"]: dict(r) for r in db.execute(text(sql), params).mappings()}
    scanned = len(rows)
    if not rows:
        return 0, []

    refs_by_q: dict[UUID, list] = defaultdict(list)
    if target_question_ids is not None:
        img_rows = db.execute(
            text(IMAGES_SQL + " where r.question_id = any(:ids) order by r.question_id, r.position"),
            {"ids": list(rows.keys())},
        )
    else:
        img_rows = db.execute(text(IMAGES_SQL + " order by r.question_id, r.position"))
    for ref in img_rows:
        refs_by_q[ref.question_id].append(ref)

    by_cluster: dict[str, list[dict]] = defaultdict(list)
    for qid, row in rows.items():
        q_refs = refs_by_q.get(qid, [])
        imgs = images_for(row, q_refs)
        if imgs is None:
            continue
        row["stem_images"] = imgs
        row["image_refs"] = q_refs
        row["solution_images"] = any(ref.role == "solution" for ref in q_refs)
        row["composer_eligible"] = explicit_high_school_math(SimpleNamespace(**row))
        ckey = candidate_cluster_key(row, imgs)
        if ckey is not None:
            by_cluster[ckey].append(row)

    multi = {k: grp for k, grp in by_cluster.items() if len(grp) > 1}
    if not multi:
        return scanned, []

    multi_ids = [r["id"] for grp in multi.values() for r in grp]
    aliases_by_q: dict[UUID, list[dict]] = defaultdict(list)
    alias_ids: set[UUID] = set()
    for alias in db.execute(text(ALIASES_SQL), {"ids": multi_ids}).mappings():
        ad = dict(alias)
        aliases_by_q[ad["merged_into_id"]].append(ad)
        alias_ids.add(ad["id"])

    if alias_ids and target_question_ids is not None:
        for ref in db.execute(
            text(IMAGES_SQL + " where r.question_id = any(:ids) order by r.question_id, r.position"),
            {"ids": list(alias_ids)},
        ):
            refs_by_q[ref.question_id].append(ref)

    busy = set(db.scalars(text(BUSY_IDS_SQL)))
    clusters: list[CandidateCluster] = []

    for ckey, grp in sorted(multi.items(), key=lambda kv: min(r["question_number"] for r in kv[1])):
        grp_sorted = sorted(grp, key=lambda r: r["question_number"])
        history = [a for r in grp_sorted for a in aliases_by_q.get(r["id"], ())]
        all_members = [*grp_sorted, *history]
        input_hash = compute_group_input_hash(grp_sorted, history)

        if any(m["id"] in busy for m in all_members):
            clusters.append(CandidateCluster(ckey, input_hash, "busy", grp_sorted, history, reason="存在在途任务"))
            continue
        if any(a["subject"] != grp_sorted[0]["subject"] for a in history) or any(
            a["question_type"] != grp_sorted[0]["question_type"] for a in history
        ):
            clusters.append(
                CandidateCluster(ckey, input_hash, "unsafe", grp_sorted, history, reason="历史别名学科或题型不一致")
            )
            continue

        # 核验磁盘图片文件与历史别名题图签名一致
        img_sigs = set()
        files_ok = True
        formal_keys = set()
        for m in all_members:
            m_refs = refs_by_q.get(m["id"], [])
            sig = m.get("stem_images") if "stem_images" in m else images_for(m, m_refs)
            if sig is None or not verify_files(m_refs):
                files_ok = False
                break
            img_sigs.add(sig)
            formal_keys.add(formal_identity(m, sig))
        if not files_ok or len(img_sigs) != 1:
            clusters.append(
                CandidateCluster(ckey, input_hash, "unsafe", grp_sorted, history, reason="题图文件校验或同组绑定未通过")
            )
            continue

        # 检查多人工内容冲突：若 >=2 条主记录有人工答案/解析或人工元确认且答案不兼容，直接转人工冲突单
        human_rows = [r for r in grp_sorted if r["human_content"] or r["manual"]]
        if len(human_rows) > 1:
            human_issue = extended_compatibility_issue(
                human_rows,
                question_type=grp_sorted[0]["question_type"],
                options_json=grp_sorted[0]["options_json"],
            )
            if human_issue == "answer_conflict":
                clusters.append(
                    CandidateCluster(
                        ckey,
                        input_hash,
                        "multi_human_conflict",
                        grp_sorted,
                        history,
                        conflict_type="multi_human_conflict",
                        reason="多条主记录含人工修订且答案存在分歧，需人工选择保留版本",
                    )
                )
                continue

        compat = extended_compatibility_issue(
            all_members,
            question_type=grp_sorted[0]["question_type"],
            options_json=grp_sorted[0]["options_json"],
        )
        all_formal_same = len(formal_keys) == 1 and None not in formal_keys

        if all_formal_same and compat is None:
            if not allow_incomplete_answer_merge and not all(r["has_answer"] for r in grp_sorted):
                clusters.append(
                    CandidateCluster(
                        ckey, input_hash, "skipped_incomplete", grp_sorted, history, reason="已关闭缺答案同题自动归并"
                    )
                )
                continue
            clusters.append(CandidateCluster(ckey, input_hash, "deterministic_auto_merge", grp_sorted, history))
        else:
            if compat == "answer_conflict":
                ctype = "answer_conflict"
                reason = "题面候选高度一致，但非空答案写法不同或存在冲突，待语义等价裁决"
            elif compat == "formula_conflict":
                ctype = "formula_conflict"
                reason = "组内存在未完整命中题干数学段的独立公式差异，待语义核查"
            else:
                ctype = "stem_ambiguous"
                reason = "题面存在数学定界符或排版边界差异，待语义等价核查"
            clusters.append(
                CandidateCluster(
                    ckey,
                    input_hash,
                    "needs_adjudication",
                    grp_sorted,
                    history,
                    conflict_type=ctype,
                    reason=reason,
                )
            )

    return scanned, clusters
