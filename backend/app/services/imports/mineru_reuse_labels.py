"""把同源定位标签与最终确认片段绑定；不把合框后的 question 当细角色。"""
from __future__ import annotations

from app.services.imports.layout_text_semantics import LABEL_SCHEMA_VERSION_V6

import json
from app.services.imports.layout_geometry import finite_rect

from app.services.imports.layout_evidence import recompute_effective_regions
from app.services.imports.layout_labels import LABEL_ROLES, OWNER_TYPES, LABEL_SCHEMA_VERSION_V4, manifest_from_block_labels
from app.services.imports.layout_graphic_semantics import (
    GRAPHIC_KEYS, LABEL_SCHEMA_VERSION_V5, GraphicSemanticsVersionError, graphic_binding_error,
    labels_graphic_semantics_version, revise_manual_graphic_binding,
)
from app.services.imports.question_source_bundle_io import read_verified_artifact, source_byte_limit
from app.services.imports.reuse_versions import BLOCK_FIELDS_VERSION
from app.utils.errors import BusinessError, ErrorCode

_LABEL_FIELDS = ("block_id", "owner_type", "owner_key", "role", "reason")
_SEMANTIC_LABEL_FIELDS = ("label_schema_version", "graphic_field", "option_label", "text_segments", "reprint_review")
_ROLE_FIELDS = {"part_id", "block_id", "owner_type", "owner_key", "role", "selection_rect", "role_locked"} | GRAPHIC_KEYS | {"text_segments", "label_schema_version", "reprint_review"}
_MANUAL = {"manual_override", "manual_region"}


def _invalid(message="有效块角色与确认材料不一致"):
    return BusinessError(ErrorCode.VERSION_CONFLICT, message)


def read_label_context(db, job, regions):
    """核验任务、字节摘要、原件、定位版面与确认修订，不相信裸 UUID 或内存副本。"""
    def read(pointer, kind, *, revision=None):
        artifact, _, raw = read_verified_artifact(
            db, job, regions.get(pointer), expected_types={kind}, expected_file_types={kind},
            max_bytes=source_byte_limit(), mime_types={"application/json"},
        )
        metadata = artifact.artifact_metadata or {}
        if not regions.get("source_sha256") or metadata.get("source_sha256") != regions["source_sha256"]:
            raise _invalid("标签或清单与原件版本不一致")
        if revision is not None and metadata.get("revision") != revision:
            raise _invalid("标签或清单与裁剪修订不一致")
        try:
            payload = json.loads(raw)
        except ValueError as exc:
            raise _invalid("标签或清单无法读取") from exc
        if not isinstance(payload, dict):
            raise _invalid()
        return payload

    labels_payload = read("label_artifact_id", "question_block_labels", revision=1)
    evidence = read("evidence_artifact_id", "layout_evidence", revision=1)
    for payload in (labels_payload, evidence):
        if (
            payload.get("artifact_hash") != regions.get("artifact_hash")
            or not payload.get("artifact_hash")
            or payload.get("source_artifact_id") != regions.get("source_artifact_id")
        ):
            raise _invalid("块标签与当前整卷版面不一致")
    config = job.stage_inputs.get("layout_config") or {}
    schema = config.get("label_schema_version")
    contract = config.get("label_contract_version")
    if labels_payload.get("label_contract_version") != contract:
        raise _invalid("块标签契约与冻结定位配置不一致")
    if labels_payload.get("schema_version") != schema or schema not in {LABEL_SCHEMA_VERSION_V4, LABEL_SCHEMA_VERSION_V5, LABEL_SCHEMA_VERSION_V6}:
        raise _invalid("块标签版本与冻结定位协议不一致")
    raw, labels = labels_payload.get("payload"), labels_payload.get("labels")
    if not isinstance(raw, dict) or not isinstance(labels, dict):
        raise _invalid("块标签证据缺失")
    blocks = evidence.get("blocks")
    if not blocks:
        # 当前产物以 block_evidence 存储定位输入；与审核页使用同一几何投影。
        from app.services.imports.region_review_v2 import _block_from_evidence
        rows = evidence.get("block_evidence")
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise _invalid("定位输入块证据缺失")
        blocks = [_block_from_evidence(item) for item in rows]
    if not isinstance(blocks, list) or not blocks:
        raise _invalid("定位输入块证据无效")
    seen = set()
    for block in blocks:
        if (
            not isinstance(block, dict) or not isinstance(block.get("id"), str)
            or block["id"] in seen or finite_rect(block.get("rect")) is None
            or type(block.get("page_no")) is not int
            or not 1 <= block["page_no"] <= regions["page_count"]
        ):
            raise _invalid("定位输入块证据无效")
        seen.add(block["id"])
    original, extras = manifest_from_block_labels(
        raw, blocks, label_schema_version=schema, label_contract_version=contract,
        # 已保存的标签仍须通过原契约和逐块比对。新交付的排除角色限制不否定历史产物。
        replay_verified_artifact=True,
    )
    if original is None:
        raise _invalid("整卷块标签校验失败")
    expected = extras["labels"]
    if any("reprint_review" in row for row in expected.values()):
        # 原定位载荷只允许提名。用已验摘要的同一份标签重演核对，不在读取/重解析时另调模型。
        from app.services.imports.reprint_review import apply_decisions
        try:
            decisions = [d for row in labels.values() if isinstance(row, dict) for d in row.get("reprint_review", [])]
            apply_decisions(expected, raw["questions"], {"decisions": decisions})
        except (TypeError, ValueError) as exc:
            raise _invalid("复印核对与已验证归属不一致") from exc
    if set(labels) != set(expected) or any(
        not isinstance(row, dict)
        or any(row.get(k) != expected[key].get(k) for k in _LABEL_FIELDS)
        or any((k in row) != (k in expected[key]) or row.get(k) != expected[key].get(k) for k in _SEMANTIC_LABEL_FIELDS)
        for key, row in labels.items()
    ):
        raise _invalid("标签原文与已验证归属不一致")
    manifest = read("manifest_artifact_id", "question_region_manifest", revision=regions.get("revision"))
    if manifest.get("schema_version") != "question-regions-v2":
        raise _invalid("确认清单版本不受支持")
    recomputed = recompute_effective_regions(
        manifest, blocks, labels, page_count=regions["page_count"], previous_manifest=manifest,
    )
    return {"manifest": manifest, "labels": recomputed["labels"], "original_labels": labels, "blocks": blocks}


def question_block_roles(question, parts, labels, manifest):
    """按最终有序片段保存本题有效角色（不含别题、模型配置或人工理由）。

    人工片段的粗角色覆盖不同语义组；同为题面时仍保留 option/subquestion 等细角色。
    一个原块可被人工分框，此时角色与范围绑定到片段而非全局改写源块身份。
    """
    if len(parts) != len(question.get("parts") or []):
        raise _invalid()
    try:
        labels_graphic_semantics_version(labels)  # 禁止混合或无版本的新语义静默落回旧流程。
    except GraphicSemanticsVersionError as exc:
        raise _invalid(str(exc)) from exc
    overrides = {row["block_id"]: row for row in manifest.get("block_overrides") or []}
    materials = {m["material_key"]: m for m in manifest.get("shared_materials") or []}
    rows = []
    for source_part, part in zip(question["parts"], parts, strict=True):
        manual = source_part.get("source") in _MANUAL
        material_key = source_part.get("material_key")
        canonical = (materials.get(material_key) or {}).get("parts") or []
        if part["role"] == "shared":
            manual = manual or any(p.get("source") in _MANUAL and p.get("part_id") == source_part.get("shared_part_id") for p in canonical)
        for key in part.get("block_ids") or []:
            label = labels.get(key)
            if not isinstance(label, dict):
                raise _invalid("确认片段缺少有效块标签")
            role, owner_type, owner_key = label.get("role"), label.get("owner_type"), label.get("owner_key")
            coarse = part["role"]
            override = overrides.get(key) or {}
            manual_role = (
                label.get("label_schema_version") in {LABEL_SCHEMA_VERSION_V5, LABEL_SCHEMA_VERSION_V6}
                and source_part.get("manual_role") == source_part.get("role")
                and source_part.get("manual_role") is not None
                and "role" not in override
            )
            if (manual or manual_role) and not override.get("suppressed"):
                if not ({"owner_type", "owner_key"} & override.keys()):
                    owner_type = "shared_material" if coarse == "shared" else "question"
                    owner_key = material_key if coarse == "shared" else question["question_key"]
                # A later fine-role edit must not be undone merely because this
                # fragment already has a geometry-only manual mark.
                if "role" not in override:
                    if manual_role:
                        role = {"question": "question_body", "continuation": "question_body", "shared": "material"}.get(coarse, coarse)
                    elif coarse in {"answer", "solution"}:
                        role = coarse
                    elif coarse == "shared" and role not in {"material", "figure", "table"}:
                        role = "material"
                    elif coarse in {"question", "continuation"} and role not in {
                        "question_start", "question_body", "option", "subquestion", "figure", "table",
                    }:
                        role = "question_body"
            semantic_label = {**label, "owner_type": owner_type, "owner_key": owner_key, "role": role}
            revise_manual_graphic_binding(semantic_label, label, role_changed=manual_role)
            row = {"part_id": part["part_id"], "block_id": key, "owner_type": owner_type,
                   "owner_key": owner_key, "role": role}
            row.update({key: semantic_label[key] for key in GRAPHIC_KEYS | {"text_segments", "label_schema_version"} if key in semantic_label and (key != "label_schema_version" or semantic_label[key] == LABEL_SCHEMA_VERSION_V6)})
            if "role" in override or (
                label.get("label_schema_version") in {LABEL_SCHEMA_VERSION_V5, LABEL_SCHEMA_VERSION_V6}
                and (manual or manual_role or {"owner_type", "owner_key"} & override.keys())
            ):
                row["role_locked"] = True
            if isinstance(override.get("rect"), list):
                row["selection_rect"] = list(override["rect"])
            if "reprint_review" in label and owner_type == "question" and role != "question_start":
                from app.services.imports.reprint_review import pending_decisions
                # 框、角色或归属有过人工覆盖，原先的成对结论不能再当作排除授权。
                revised = row.get("role_locked") or "selection_rect" in row or label.get("assignment_source") == "manual_revision"
                row["reprint_review"] = pending_decisions(row) if revised else label["reprint_review"]
            rows.append(row)
    return validate_block_roles(rows, parts)


def validate_block_roles(rows, parts):
    """材料摘要的可选扩展；老材料没有该键时不改变其哈希。"""
    if not isinstance(rows, list):
        raise _invalid()
    expected = {(p["part_id"], key) for p in parts for key in p.get("block_ids") or []}
    seen, result = set(), []
    for row in rows:
        if not isinstance(row, dict) or set(row) - _ROLE_FIELDS or any(not isinstance(row.get(k), str) for k in ("part_id", "block_id")):
            raise _invalid()
        identity = (row["part_id"], row["block_id"])
        if identity not in expected or identity in seen:
            raise _invalid()
        seen.add(identity)
        if row.get("role") not in LABEL_ROLES or row.get("owner_type") not in OWNER_TYPES:
            raise _invalid()
        if row["owner_type"] in {"question", "shared_material"}:
            if not isinstance(row.get("owner_key"), str) or not row["owner_key"]:
                raise _invalid()
        elif row.get("owner_key") is not None:
            raise _invalid()
        if "role_locked" in row and row["role_locked"] is not True:
            raise _invalid()
        if "selection_rect" in row:
            if finite_rect(row["selection_rect"]) is None:
                raise _invalid()
        if GRAPHIC_KEYS & row.keys():
            if graphic_binding_error(row):
                raise _invalid("有效块图片绑定无效")
            if row["owner_type"] == "shared_material" and row["graphic_field"] not in {"stem", "unknown"}:
                raise _invalid("共享材料图片绑定无效")
            if row["owner_type"] in {"excluded", "unresolved"} and row["graphic_field"] != "unknown":
                raise _invalid("未归属图片必须保留未知语义")
        if "label_schema_version" in row or "text_segments" in row:
            from app.services.imports.layout_text_semantics import segment_ranges
            if row.get("label_schema_version") != LABEL_SCHEMA_VERSION_V6:
                raise _invalid("文字绑定缺少受支持的协议版本")
            if "graphic_field" not in row and row["owner_type"] in {"question", "shared_material"}:
                if "text_segments" not in row:
                    raise _invalid("文字块缺少显式字段绑定")
                segments = row["text_segments"]
                if segments is not None:
                    try:
                        segment_ranges("".join(s.get("source_text", "") for s in segments), segments)
                    except (TypeError, AttributeError, ValueError) as exc:
                        raise _invalid("文字绑定结构无效") from exc
                    if row["owner_type"] == "shared_material" and any(s["field"] not in {"stem", "unknown"} for s in segments):
                        raise _invalid("共享材料文字绑定无效")
        if "reprint_review" in row:
            from app.services.imports.reprint_review import validate_sealed_rows
            if (row.get("label_schema_version") != LABEL_SCHEMA_VERSION_V6 or row["owner_type"] != "question"
                    or row["role"] == "question_start"):
                raise _invalid("复印核对的来源角色不合法")
            try:
                validate_sealed_rows(row)
            except ValueError as exc:
                raise _invalid("复印核对与来源块不一致") from exc
        result.append(dict(row))
    if seen != expected:
        raise _invalid()
    versions = {row.get("label_schema_version") for row in result}
    if LABEL_SCHEMA_VERSION_V6 in versions and versions != {LABEL_SCHEMA_VERSION_V6}:
        raise _invalid("文字绑定协议版本混合")
    rank = {p["part_id"]: index for index, p in enumerate(parts)}
    result.sort(key=lambda row: (rank[row["part_id"]], row["block_id"]))
    return result


def require_bundle_roles(bundle, context):
    from app.services.imports.question_source_bundle import _rect
    question = next((q for q in context["manifest"]["questions"] if q["question_key"] == bundle["question_key"]), None)
    if question is None:
        raise _invalid()
    # Geometry and order must be exactly those sealed by confirmation.
    source_parts, parts = question.get("parts") or [], bundle["parts"]
    if len(source_parts) != len(parts) or any(
        (s["page_no"], _rect(s["rect"]), sorted(set(s.get("block_ids") or [])), "shared" if s["role"] == "material" else s["role"])
        != (p["page_no"], p["rect"], p.get("block_ids") or [], p["role"])
        for s, p in zip(source_parts, parts)
    ):
        raise _invalid()
    expected = question_block_roles(question, parts, context["labels"], context["manifest"])
    try:
        semantics = labels_graphic_semantics_version(context["labels"])
    except GraphicSemanticsVersionError as exc:
        raise _invalid(str(exc)) from exc
    if (
        bundle.get("block_role_version") != BLOCK_FIELDS_VERSION or bundle.get("block_roles") != expected
        or ("graphic_semantics_version" in bundle) != (semantics is not None)
        or bundle.get("graphic_semantics_version") != semantics
    ):
        raise _invalid("确认后的有效块角色已变化，请重新确认裁剪")
    return expected
