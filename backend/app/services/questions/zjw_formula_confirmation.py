"""仅供解析改框沿用的组卷网题干公式确认。"""

from __future__ import annotations

from app.services.imports.ai_review_contract import canonical_hash
from app.services.imports.ai_review_figure_safety import formula_transcription_present_in_candidate
from app.utils.errors import BusinessError, ErrorCode

STEM_FORMULA_CONFIRMATION = "_zjw_stem_formula_confirmation"
_SCHEMA = "zjw-stem-formula-confirmation-v1"


def _formula_decisions(evidence: dict) -> dict[str, str]:
    rows = evidence.get("asset_decisions")
    if not isinstance(rows, list):
        return {}
    result = {}
    seen = set()
    for row in rows:
        if not isinstance(row, dict) or not isinstance(figure_id := row.get("figure_id"), str) or figure_id in seen:
            return {}
        seen.add(figure_id)
        if row.get("kind") == "formula":
            transcription = row.get("transcription")
            if not isinstance(transcription, str) or not transcription.strip():
                return {}
            result[figure_id] = transcription.strip()
    return result


def _only_original_content(candidate, evidence: dict) -> dict | None:
    from app.services.imports.ai_review_materials import content_snapshot
    from app.services.questions.solution_figures import solution_crop_refs, solution_crop_refs_match

    snapshot = content_snapshot(candidate)
    snapshot["analysis_text"] = getattr(candidate, "analysis_text", None)
    snapshot["key_point_text"] = getattr(candidate, "key_point_text", None)
    snapshot["notes_text"] = getattr(candidate, "notes_text", None)
    figures = snapshot["figures"] or []
    if not isinstance(figures, list) or any(not isinstance(item, dict) for item in figures):
        return None
    if not solution_crop_refs_match(evidence, figures):
        return None
    excluded = {ref["artifact_id"] for ref in solution_crop_refs(evidence)}
    snapshot["figures"] = [figure for figure in figures if figure.get("artifact_id") not in excluded]
    return snapshot


def _scope_hash(candidate, evidence: dict) -> str | None:
    content = _only_original_content(candidate, evidence)
    if content is None:
        return None
    return canonical_hash({
        "content": content,
        "asset_decisions": evidence.get("asset_decisions"),
        "source_refs": evidence.get("source_refs"),
        "materials": evidence.get("materials"),
    })


def _stem_formula_assets(bundle: dict, decisions: dict[str, str], record: dict) -> list[dict]:
    result = record.get("result")
    confirmed = result.get("confirmed_formula_figure_ids") if isinstance(result, dict) else None
    reviewed_bundle = record.get("_bundle")
    manifest = record.get("_image_manifest")
    if not isinstance(confirmed, list) or not all(isinstance(key, str) for key in confirmed):
        return []
    if not isinstance(reviewed_bundle, dict) or not isinstance(manifest, list):
        return []
    # 保留独立审核实际核过的原始分类与转写，不接受仅在当前证据里后来出现的声明。
    reviewed = {
        row["figure_id"]: row["transcription"]
        for row in reviewed_bundle.get("extract_asset_decisions") or []
        if isinstance(row, dict) and isinstance(row.get("figure_id"), str)
        and row.get("kind") == "formula" and isinstance(row.get("transcription"), str)
    }
    parts = {part["part_id"]: part for part in bundle["parts"] if part.get("role") == "question"}
    images = {}
    for image in manifest:
        if not isinstance(image, dict) or not isinstance(image_id := image.get("image_id"), str) or image_id in images:
            return []
        images[image_id] = image
    reviewed_assets = {
        asset["figure_id"]: asset
        for asset in reviewed_bundle.get("figure_assets") or []
        if isinstance(asset, dict) and isinstance(asset.get("figure_id"), str)
    }
    result = []
    for asset in bundle.get("figure_assets") or []:
        figure_id = asset["figure_id"]
        part_id = asset["source_part_id"]
        part = parts.get(part_id)
        image = images.get(f"figure:{figure_id}", {})
        part_image = images.get(f"part:{part_id}", {})
        reviewed_asset = reviewed_assets.get(figure_id, {})
        if (
            figure_id in confirmed and figure_id in decisions and decisions[figure_id] == reviewed.get(figure_id)
            and asset.get("kind") == reviewed_asset.get("kind") == "content_asset"
            and reviewed_asset.get("source_part_id") == part_id
            and reviewed_asset.get("artifact_id") == asset.get("artifact_id")
            and reviewed_asset.get("sha256") == asset["sha256"] == image.get("sha256")
            and image.get("role") == f"figure:{part_id}"
            and part is not None and part_image.get("role") == "question"
            and part_image.get("sha256") == part["image_sha256"]
        ):
            result.append({
                "figure_id": figure_id, "source_part_id": part_id, "sha256": asset["sha256"],
                "transcription": decisions[figure_id],
            })
    return result


def _identity(candidate, evidence: dict, record: dict) -> dict:
    return {
        "schema": _SCHEMA,
        "candidate_id": str(candidate.id),
        "job_id": str(candidate.import_job_id),
        "bundle_hash": evidence.get("bundle_hash"),
        "scope_hash": _scope_hash(candidate, evidence),
        "review_hash": canonical_hash({
            key: record.get(key) for key in (
                "content_hash", "config_fingerprint", "source_fingerprint", "result",
                "_bundle", "_image_manifest", "_validated_response",
            )
        }),
    }


def confirmed_stem_formula_ids(candidate, evidence: dict, *, bundle: dict | None = None, job=None) -> set[str]:
    """审核前校验内容绑定，定稿时再和已核验的原始材料包及送审清单逐张比对。"""
    proof = evidence.get(STEM_FORMULA_CONFIRMATION)
    record = evidence.get("ai_review")
    if not isinstance(proof, dict) or not isinstance(record, dict) or record.get("status") != "stale":
        return set()
    if evidence.get("source_type") != "zjw_question" or not isinstance(rows := proof.get("assets"), list) or not rows:
        return set()
    try:
        identity = _identity(candidate, evidence, record)
        if not identity["scope_hash"] or not identity["bundle_hash"] or any(proof.get(key) != value for key, value in identity.items()):
            return set()
        if (record.get("candidate_id") != identity["candidate_id"] or record.get("job_id") != identity["job_id"]
                or record.get("bundle_hash") != identity["bundle_hash"]):
            return set()
        if job is not None:
            from app.services.imports.ai_review import stem_formula_review_source_matches

            if not stem_formula_review_source_matches(candidate, job, record):
                return set()
        decisions = _formula_decisions(evidence)
        if bundle is not None and (bundle.get("bundle_hash") != identity["bundle_hash"]
                                   or rows != _stem_formula_assets(bundle, decisions, record)):
            return set()
        ids = set()
        candidate_text = _candidate_text(candidate)
        for row in rows:
            figure_id, transcription = row["figure_id"], row["transcription"]
            if (figure_id in ids or not isinstance(transcription, str) or decisions.get(figure_id) != transcription
                    or not formula_transcription_present_in_candidate(transcription, candidate_text)):
                return set()
            ids.add(figure_id)
        return ids
    except (AttributeError, KeyError, TypeError, ValueError):
        return set()


def all_stem_formulas_confirmed(candidate, evidence: dict) -> bool:
    declared = set(_formula_decisions(evidence))
    return bool(declared) and confirmed_stem_formula_ids(candidate, evidence) == declared


def keep_stem_formula_confirmation(db, job, candidate, bundle: dict) -> dict | None:
    """在专用裁图写锁内续用或签发，原始公式图片须通过真实字节校验。"""
    evidence = candidate.split_evidence or {}
    decisions = _formula_decisions(evidence)
    if not decisions:
        return None
    record = evidence.get("ai_review") or {}
    prior = confirmed_stem_formula_ids(candidate, evidence, bundle=bundle, job=job)
    if prior:
        assets = evidence[STEM_FORMULA_CONFIRMATION]["assets"]
    else:
        from app.services.imports.ai_review import current_ai_review_supports_stem_formula

        if not current_ai_review_supports_stem_formula(candidate, job):
            return None
        candidate_text = _candidate_text(candidate)
        assets = [
            asset for asset in _stem_formula_assets(bundle, decisions, record)
            if formula_transcription_present_in_candidate(asset["transcription"], candidate_text)
        ]
    if not assets:
        return None
    identity = _identity(candidate, evidence, record)
    if not identity["scope_hash"]:
        return None
    # 旧解析裁图由内容投影排除。即使旧裁图文件失效，仍可从真实原图重画。
    _verify_original_images(db, job, bundle, assets)
    return {**identity, "assets": assets}


def require_current_stem_formula_confirmation(db, job, candidate, bundle: dict) -> None:
    """人工批准前再读保留公式的原始图片，避免先记录一个无法发布的批准。"""
    evidence = candidate.split_evidence or {}
    if STEM_FORMULA_CONFIRMATION not in evidence:
        return
    if not confirmed_stem_formula_ids(candidate, evidence, bundle=bundle, job=job):
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "题干公式的既有核验已失效，请重新核对")
    _verify_original_images(db, job, bundle, evidence[STEM_FORMULA_CONFIRMATION]["assets"])


def _verify_original_images(db, job, bundle: dict, assets: list[dict]) -> None:
    from app.services.imports.stages.prepare_pdf import ImportStageError
    from app.services.zjw.question_llm import read_zjw_part_bytes

    try:
        for source_part_id in {asset["source_part_id"] for asset in assets}:
            read_zjw_part_bytes(db, job, bundle, source_part_id)
        for asset in assets:
            read_zjw_part_bytes(db, job, bundle, asset["figure_id"], figure=True)
    except (ImportStageError, KeyError, TypeError, ValueError, OSError) as exc:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "题干公式的原始图片无法核验，请重新加载") from exc


def _candidate_text(candidate) -> dict:
    return {
        key: getattr(candidate, key, None)
        for key in ("stem_text", "answer_text", "analysis_text", "solution_text", "key_point_text", "options_json", "formulas")
    }
