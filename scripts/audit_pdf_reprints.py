#!/usr/bin/env python3
"""只读核对一个本地 MinerU PDF 导入任务的当前候选，不调模型、不改审核结果。

用法：backend/.venv/bin/python -B scripts/audit_pdf_reprints.py JOB_ID [--json]
或 --paper-id UUID --visual-dir 新私有目录 [--decisions 已逐图填写的decisions.json]
先看 index.html，逐题在 decisions.json 中填写 keep（figure_id 列表）和 pairs
（figure_id、kept_figure_id、reason、visual_evidence）。二次预览后在审核页载入单题 review-*.json。
"""
from __future__ import annotations

import argparse
from collections import Counter
import json
import os
from pathlib import Path
import re
import sys
from uuid import UUID

BACKEND_DIR = Path(__file__).resolve().parents[1] / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from sqlalchemy import select  # noqa: E402
from sqlalchemy.exc import SQLAlchemyError  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.models import CandidateStatus, ImportJob, QuestionCandidate  # noqa: E402
from app.services.imports.ai_review import current_ai_review_passed  # noqa: E402
from app.services.imports.ai_review_config import ai_review_enabled, pdf_consistency  # noqa: E402
from app.services.imports.ai_review_materials import content_snapshot, source_context  # noqa: E402
from app.services.imports.ai_review_reprints import review_hints  # noqa: E402
from app.services.imports.ai_review_transcription_v7 import TRANSCRIPTION_V7_SCHEMA  # noqa: E402
from app.services.imports.jsonb_contracts import parse_ai_review_record  # noqa: E402
from app.services.imports.layout_text_semantics import LABEL_CONTRACT_SOURCE_COMPLETE  # noqa: E402
from app.services.imports.query_contracts import active_candidate_clause  # noqa: E402
from app.services.imports.recognition import PIPELINE_MINERU_REGION  # noqa: E402
from app.services.questions.figure_duplicates import (  # noqa: E402
    effective_figures, verified_figure_identities,
)
from app.services.questions.review_consistency import automatic_content_issues, pdf_issue_text  # noqa: E402
from app.services.questions.source_review import approval_blockers, content_hash_of  # noqa: E402
from app.utils.errors import BusinessError  # noqa: E402


class AuditError(Exception):
    """仅携带可安全展示的错误。"""


_STATUS = {
    CandidateStatus.approved: "已批准", CandidateStatus.review_required: "待人工审核",
    CandidateStatus.duplicate: "重复题", CandidateStatus.rejected: "已拒绝", CandidateStatus.processing: "处理中",
}
_REVIEW = {"passed": "通过", "needs_review": "待复核", "failed": "失败", "stale": "已失效"}


def _reprint_pending(evidence, figures, refs):
    hints = review_hints(evidence)
    if any(h["status"] == "uncertain" for h in hints):
        return True
    ids = verified_figure_identities(refs)
    pairs = {
        (ids[source][0], ids[target][0])
        for f in figures
        if (source := str(f.get("artifact_id"))) in ids
        and isinstance(target := f.get("duplicate_of"), str) and target in ids
    }
    return any(
        (hint.get("figure_id"), hint.get("kept_figure_id")) not in pairs
        for hint in hints if hint.get("kind") == "figure" and hint["status"] == "duplicate"
    )


def _row(candidate, job):
    evidence = candidate.split_evidence or {}
    if not isinstance(evidence, dict) or not isinstance(evidence.get("problems") or [], list):
        raise AuditError("候选审核记录格式异常，无法核对。")
    raw = evidence.get("ai_review")
    record = parse_ai_review_record(raw)
    verification = record.post_repair_verification if record else None
    secondary = "无记录"
    if verification and verification.triggered:
        secondary = "通过" if verification.verified else "未通过"
    figures = candidate.figures if candidate.figures is not None else []
    refs = evidence.get("figure_refs") or []
    if (not isinstance(figures, list) or not all(isinstance(f, dict) for f in figures)
            or not isinstance(refs, list)):
        raise AuditError("候选配图记录格式异常，无法核对。")
    blockers = approval_blockers(candidate)
    valid = "figure_duplicate_invalid" not in blockers
    counts = Counter(f.get("duplicate_origin") for f in figures if valid and f.get("duplicate_of"))
    if _reprint_pending(evidence, figures, refs):
        blockers.append("reprint_unresolved")
    pending = candidate.status == CandidateStatus.review_required
    for problem in evidence.get("problems") or []:
        code = problem.get("code") if isinstance(problem, dict) else problem
        if isinstance(code, str) and (pending or code == "reprint_unresolved"):
            blockers.append(code)
    reasons = list(dict.fromkeys(pdf_issue_text(code) for code in blockers))
    if pending:
        if evidence.get("requires_human_review"):
            reasons.append("当前版本要求人工确认")
        if record and record.status in ("failed", "needs_review", "stale"):
            reasons.append("AI 审核" + _REVIEW[record.status])
            codes = {issue.code for issue in record.issues}
            if "source_incomplete" in codes:
                reasons.append("原始材料不完整")
            if "ambiguous" in codes:
                reasons.append("原文存在歧义")
            if "ai_review_figure_exclusion_unconfirmed" in codes:
                reasons.append("排重证据未获确认")
        if not reasons:
            reasons.append("待人工审核，未记录具体原因")
    # 仅采用与当前候选及材料绑定的明确声明，不能根据「如图」或图数猜测。
    response = raw.get("_validated_response") if record else None
    auxiliary_required = bool(
        record and record.status in ("passed", "needs_review") and record.response_schema == TRANSCRIPTION_V7_SCHEMA
        and raw.get("candidate_id") == str(candidate.id) and raw.get("job_id") == str(candidate.import_job_id)
        and record.bundle_hash and record.bundle_hash == evidence.get("bundle_hash")
        and record.content_hash == content_hash_of(candidate)
        and isinstance(response, dict) and response.get("solution_figure_required") is True
    )
    issues = automatic_content_issues(content_snapshot(candidate), figure_refs=refs, auxiliary_required=auxiliary_required)
    # 题号、状态、问题说明均限定输出范围，绝不透传模型原话、路径或原图。
    number = candidate.question_no or ""
    return {
        "question_no": number if re.fullmatch(r"[0-9一二三四五六七八九十百]{1,8}", number) else f"题序{candidate.source_order}",
        "status": _STATUS[candidate.status],
        "ai_review": _REVIEW.get(record.status, "未知") if record else "无记录",
        "ai_pass_replayed": current_ai_review_passed(candidate, job) if record and record.status == "passed" else None,
        "post_repair_review": secondary,
        "original_figures": len(figures),
        "effective_figures": len(effective_figures(figures) or []) if valid else None,
        "excluded_ai": counts["ai"], "excluded_manual": counts["manual"],
        "review_reasons": reasons,
        "new_issues": [pdf_issue_text(code) for code in issues],
    }


def summarize(job, candidates):
    """只比较冻结契约和当前内容，不以历史普通复核推断逐对排重已通过。"""
    inputs = job.stage_inputs or {}
    if (not isinstance(inputs, dict) or inputs.get("pipeline_version") != PIPELINE_MINERU_REGION
            or "recognition_review" in inputs
            or inputs.get("source_type") == "pdf_manual"):
        raise AuditError("仅支持 MinerU 区域定位的 PDF 导入任务。")
    layout = inputs.get("layout_config") or {}
    review = inputs.get("ai_review") or {}
    if not isinstance(layout, dict) or not isinstance(review, dict):
        raise AuditError("任务配置快照格式异常，无法核对。")
    try:
        enabled = ai_review_enabled(inputs)
    except BusinessError as exc:
        raise AuditError("审核配置快照不完整，无法确认原任务适用的门禁。") from exc
    rows = [_row(candidate, job) for candidate in candidates]
    if not rows:
        raise AuditError("该任务没有可核对的当前候选题。")
    return {
        "frozen_gates": {
            "reprint_layout": layout.get("label_contract_version") == LABEL_CONTRACT_SOURCE_COMPLETE,
            "content_consistency": enabled and pdf_consistency({"source_context": source_context(job)}),
            "automatic_exclusions": bool(enabled and review.get("response_schema") == TRANSCRIPTION_V7_SCHEMA
                                         and review.get("secondary_review")),
        },
        "questions": rows,
    }


def _current_candidates(db, job_id):
    # 延迟到任务类型和冻结契约核验后再读候选，历史被替代行不参与统计。
    yield from db.scalars(select(QuestionCandidate).where(
        QuestionCandidate.import_job_id == job_id, active_candidate_clause(),
    ).order_by(QuestionCandidate.source_order))


def _private_write(path, payload):
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as stream:
        stream.write(payload)


def _write_json(path, data):
    _private_write(path, (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode())


def _visual_preview(db, job, candidates, target, decisions):
    """在新建的私有目录中输出经核验的题内原图、裁片和逐对核对单，不调用任何外部服务。"""
    from html import escape
    from app.models import Paper, PaperQuestion
    from app.services.imports.limits import MAX_ASSET_BYTES
    from app.services.imports.query_contracts import active_import_job_clause
    from app.services.questions.source_review import reviewable_job_clause
    from app.services.imports.question_source_bundle import read_bundle_materials
    from app.services.imports.question_source_bundle_io import SourceMaterialReadContext, read_verified_artifact
    from app.services.questions.reprint_repair import (
        ReprintRepair, repair_blocked, repair_scope, reviewed_figures, verified_assets,
    )

    if not isinstance(decisions, dict):
        raise AuditError("核对单格式不正确。")
    target.mkdir(mode=0o700, exist_ok=False)
    page = [
        '<!doctype html><meta charset="utf-8">',
        '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; img-src \'self\'; style-src \'unsafe-inline\'">',
        '<title>原卷配图核对</title><style>body{font:16px/1.6 system-ui;margin:3vw}figure{display:inline-grid;'
        'margin:8px;padding:12px;border:1px solid #999}img{max-width:min(90vw,420px);max-height:460px}'
        'details img{display:block;max-height:none;max-width:90vw}figcaption{max-width:420px}</style>',
        "<h1>原卷配图核对（只读）</h1><p>逐图比对标号、坐标轴、辅助线、虚实线和正文引用。"
        "待确认不等于排除。修改配图会撤销旧批准，恢复图也不会恢复旧批准。</p>",
    ]
    manifest, templates, exported = {}, {}, []
    formal = db.get(Paper, job.paper_id).current_result_job_id == job.id
    busy = db.scalar(select(ImportJob.id).where(ImportJob.paper_id == job.paper_id, active_import_job_clause()))
    visible = db.scalar(select(ImportJob.id).join(Paper, Paper.id == ImportJob.paper_id)
                        .where(ImportJob.id == job.id, reviewable_job_clause()))
    linked = set(db.scalars(select(PaperQuestion.candidate_id).where(PaperQuestion.paper_id == job.paper_id)))
    for candidate in candidates:
        if not candidate.figures:
            continue
        key = str(candidate.id)
        scope = repair_scope(job, candidate)
        item = decisions.get(key, {"scope": scope, "pairs": [], "keep": []})
        if (not isinstance(item, dict) or set(item) != {"scope", "pairs", "keep"} or item["scope"] != scope
                or not isinstance(item["pairs"], list) or not isinstance(item["keep"], list)
                or not all(isinstance(k, str) for k in item["keep"])):
            raise AuditError("核对单版本、来源或审核状态已变化，请重新生成。")
        templates[key] = item
        context = SourceMaterialReadContext(cache_enabled=False)
        bundle = verified_assets(db, job, candidate, context=context)
        _, crops = read_bundle_materials(db, job, bundle, context=context)
        ids = verified_figure_identities(bundle["figure_assets"])
        current = {ids[f["artifact_id"]][0]: f for f in candidate.figures}
        blocked = formal or busy or not visible or candidate.id in linked or repair_blocked(candidate)
        projected = candidate.figures
        if item["pairs"]:
            request = ReprintRepair.model_validate({**scope, "pairs": item["pairs"], "confirmed": True})
            projected = reviewed_figures(candidate, request.pairs)
        excluded = {ids[f["artifact_id"]][0]: ids[f["duplicate_of"]][0] for f in projected if f.get("duplicate_of")}
        keep = set(item["keep"])
        if (not keep <= current.keys() or keep & excluded.keys() or len(keep) != len(item["keep"])
                or item["pairs"] and not {pair.kept_figure_id for pair in request.pairs} <= keep):
            raise AuditError("保留清单与原图或排重关系冲突。")
        pending = sorted(current.keys() - keep - excluded.keys())
        manifest[key] = {"keep": sorted(keep), "excluded": excluded, "needs_confirmation": pending,
                         "blocked": bool(blocked)}
        number = escape(str(candidate.question_no or candidate.source_order))
        page.append(f"<h2>第 {number} 题 · {_STATUS[candidate.status]}</h2>")
        if blocked:
            page.append("<p>当前题已有正式关联、仍在处理中或不可修改，请走原审核流程。</p>")
        page.append("<details><summary>原卷裁片和识别内容</summary>")
        for idx, png in enumerate(crops):
            fn = f"{key}-part-{idx}.png"
            _private_write(target / fn, png)
            page.append(f'<img loading="lazy" alt="原卷裁片 {idx + 1}" src="{fn}">')
        for value in (candidate.stem_text, candidate.options_json, candidate.answer_text, candidate.solution_text):
            if value:
                page.append("<p>" + escape(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)) + "</p>")
        page.append("</details>")
        for idx, asset in enumerate(bundle["figure_assets"]):
            fid, kind = asset["figure_id"], asset["asset_kind"]
            _, file, data = read_verified_artifact(
                db, job, asset["artifact_id"], context=context, expected_types={kind}, expected_file_types={kind},
                expected_sha=asset["sha256"], max_bytes=MAX_ASSET_BYTES,
            )
            ext = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}.get(file.mime_type)
            if not ext:
                raise AuditError("图片类型不适合本机核对，请在审核页查看。")
            name = f"{key}-figure-{idx}.{ext}"
            _private_write(target / name, data)
            decision = "拟保留" if fid in keep else "待人工确认"
            if fid in excluded:
                decision = ("已排除" if current[fid].get("duplicate_of") else "拟排除") + " → " + excluded[fid]
            role = {"stem": "题干", "solution": "解析"}.get(current[fid].get("role"), "未分类")
            page.append(f'<figure><img loading="lazy" src="{name}" alt="配图"><figcaption>'
                        f'{escape(fid)} · {role}<br>{escape(decision)}</figcaption></figure>')
        for pair in item["pairs"]:
            page.append("<p>" + escape(f'{pair["figure_id"]} → {pair["kept_figure_id"]}：'
                                       f'{pair["reason"]} {pair["visual_evidence"]}') + "</p>")
        if item["pairs"] and not blocked and not pending:
            exported.append((f"review-{candidate.source_order:03}-{key}.json",
                             {**scope, "pairs": item["pairs"], "confirmed": False}))
    if not decisions.keys() <= templates.keys():
        raise AuditError("核对单含本卷当前候选以外的题目。")
    _private_write(target / "index.html", "".join(page).encode())
    _write_json(target / "decisions.json", templates)
    _write_json(target / "manifest.json", manifest)
    for name, data in exported:
        _write_json(target / name, data)
    return {"questions": len(templates), "review_forms": len(exported),
            "unresolved": sum(len(m["needs_confirmation"]) for m in manifest.values())}


def collect(job_id: UUID | None = None, *, paper_id=None, visual_dir=None, decisions=None):
    from app.database import sync_engine

    if ((job_id is None) == (paper_id is None) or not isinstance(job_id or paper_id, UUID)):
        raise AuditError("必须指定单个导入任务或试卷 UUID。")
    url = sync_engine.url
    if (url.get_backend_name() != "postgresql" or url.host not in ("localhost", "127.0.0.1", "::1")
            or {"host", "hostaddr", "service"}.intersection(url.query)
            or os.getenv("PGHOSTADDR") or os.getenv("PGSERVICE")):
        raise AuditError("只允许本机 PostgreSQL，未连接数据库。")
    with sync_engine.connect() as conn:
        conn.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        if conn.exec_driver_sql("SHOW transaction_read_only").scalar_one() != "on":
            raise AuditError("未能确认事务只读，已停止。")
        with Session(conn, autoflush=False, join_transaction_mode="rollback_only") as db:
            if paper_id is not None:
                from app.models import Paper
                from app.services.questions.source_review import reviewable_job_clause
                choices = list(db.scalars(select(ImportJob.id).join(Paper, Paper.id == ImportJob.paper_id).where(
                    Paper.id == paper_id, reviewable_job_clause(),
                    ImportJob.stage_inputs["pipeline_version"].astext == PIPELINE_MINERU_REGION,
                ).limit(2)))
                if len(choices) != 1:
                    raise AuditError("该试卷没有唯一可审核任务，请直接指定导入任务 UUID。")
                job_id = choices[0]
            job = db.scalar(select(ImportJob).where(
                ImportJob.id == job_id, ImportJob.stage_inputs["pipeline_version"].astext == PIPELINE_MINERU_REGION,
            ))
            if job is None:
                raise AuditError("找不到该 PDF 导入任务。")
            candidates = list(_current_candidates(db, job_id))
            report = summarize(job, candidates)
            if visual_dir is not None:
                report["visual"] = _visual_preview(db, job, candidates, visual_dir, decisions if decisions is not None else {})
            return report


def format_report(report):
    gates = report["frozen_gates"]
    lines = [
        "只读核对当前候选。未读原图，未标记不代表没有重印；历史复核不等于已逐对确认。",
        f"原任务：重印定位{'适用' if gates['reprint_layout'] else '未覆盖'}，"
        f"独立二审自动排重{'适用' if gates['automatic_exclusions'] else '未覆盖'}，"
        f"图文一致性门禁{'适用' if gates['content_consistency'] else '未覆盖'}。",
        "题号 | 原图/有效 | 已排重 AI/人工 | 候选状态 | AI 审核 | 修后复核 | 复核原因 | 新检查发现",
    ]
    if "visual" in report:
        visual = report["visual"]
        lines[0] = (f"原卷强读核对：{visual['questions']} 题有图，{visual['unresolved']} 张待确认，"
                    f"生成 {visual['review_forms']} 份单题核对单。下表为写入前状态，拟议结果见本机 index.html。")
    for row in report["questions"]:
        effective = row["effective_figures"]
        failed = "（无法重放）" if row["ai_pass_replayed"] is False else ""
        lines.append(
            f"{row['question_no']} | {row['original_figures']}/{effective if effective is not None else '?'}"
            f" | {row['excluded_ai']}/{row['excluded_manual']} | {row['status']} | {row['ai_review']}{failed}"
            f" | {row['post_repair_review']} | {'；'.join(row['review_reasons']) or '-'}"
            f" | {'；'.join(row['new_issues']) or '-'}"
        )
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    selector = parser.add_mutually_exclusive_group(required=True)
    selector.add_argument("job_id", type=UUID, nargs="?", metavar="JOB_ID", help="单个导入任务 UUID")
    selector.add_argument("--paper-id", type=UUID, help="单份试卷 UUID，有多个可审核任务时须明确任务")
    parser.add_argument("--visual-dir", type=Path, help="导出原图和本地预览，必须是尚不存在的私有目录")
    parser.add_argument("--decisions", type=Path, help="回读人工核对清单，仅生成可导入审核页的单题核对单")
    parser.add_argument("--json", action="store_true", help="按 JSON 输出同一份脱敏报告")
    args = parser.parse_args(argv)
    try:
        if args.decisions and not args.visual_dir:
            parser.error("--decisions 仅可与 --visual-dir 一同使用")
        decisions = json.loads(args.decisions.read_text(encoding="utf-8")) if args.decisions else None
        report = collect(args.job_id, paper_id=args.paper_id, visual_dir=args.visual_dir, decisions=decisions)
    except AuditError as exc:
        parser.error(str(exc))
    except (ValueError, TypeError, KeyError, OSError, BusinessError):
        parser.error("原卷、配图或核对单校验失败，或输出目录已存在/不可写；已停止，未改数据库。")
    except SQLAlchemyError:
        parser.error("无法读取本地数据库，请检查连接、权限和数据库版本。")
    sys.stdout.write((json.dumps(report, ensure_ascii=False, indent=2) if args.json else format_report(report)) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
