"""Fixed, synthetic import materials for the isolated E2E bootstrap.

Importing this module does not load application configuration or access storage.
Call the builder after the bootstrap has installed its isolated settings and made
``backend`` and ``scripts`` importable. This fixture is not an OCR-quality or real-data sample.
"""
from __future__ import annotations

import ast
from dataclasses import dataclass
import hashlib
import io
import json
from pathlib import Path
import zipfile

from e2e_fake_model_app import FIXTURE_PAGE_SIZE, FIXTURE_TEXT_BLOCKS, FixtureSeed


@dataclass(frozen=True)
class ImportFixture:
    """Immutable bytes and model identities for one fixed two-question PDF."""

    pdf_bytes: bytes
    archive_bytes: bytes
    model_seed: FixtureSeed
    crop_profile: str
    crop_dpi: int
    page_png: bytes
    question_pngs: tuple[bytes, bytes]
    question_parts_json: bytes
    layout_config_json: bytes


def _json_bytes(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _sha(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def visual_request_builder():
    """Execute only the actual extract definitions, not its worker/DB imports.

    Parsing the repository source avoids importing the extract stage, whose
    top-level imports pull in worker, database and application configuration.
    Fail closed if the expected definitions disappear or the marker changes.
    """
    source_path = Path(__file__).resolve().parent.parent / "backend/app/services/imports/stages/extract.py"
    source = ast.parse(source_path.read_text(encoding="utf-8"), filename=str(source_path))
    selected = []
    found = set()
    for node in source.body:
        if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == "_MINERU_EXTRACT_SCHEMA" for target in node.targets):
            selected.append(node)
            found.add("_MINERU_EXTRACT_SCHEMA")
        elif isinstance(node, ast.FunctionDef) and node.name in {"build_extract_schema", "build_visual_request"}:
            selected.append(node)
            found.add(node.name)
    if found != {"_MINERU_EXTRACT_SCHEMA", "build_extract_schema", "build_visual_request"} or len(selected) != 3:
        raise RuntimeError("fixture extract definitions changed")
    module = ast.Module(body=selected, type_ignores=[])
    from app.services.imports.english_recognition import is_english_bundle
    from app.services.imports.physics_recognition import is_physics_bundle
    from app.services.imports.recognition_problems import problems_prompt
    from app.services.subjects import ENGLISH_SUBJECT, PHYSICS_SUBJECT

    namespace = {
        "json": json,
        "ENGLISH_SUBJECT": ENGLISH_SUBJECT,
        "PHYSICS_SUBJECT": PHYSICS_SUBJECT,
        "is_english_bundle": is_english_bundle,
        "is_physics_bundle": is_physics_bundle,
        "problems_prompt": problems_prompt,
    }
    exec(compile(module, str(source_path), "exec"), namespace)
    return namespace["build_visual_request"]


def _visual_prefix() -> str:
    messages = visual_request_builder()({"question_key": "q0001", "question_no": "1", "parts": []}, [])
    text = messages[0]["content"][0]["text"]
    marker = "返回 JSON（已填本题身份，其余空字段按可见原文填写）："
    if text.count(marker) != 1:
        raise RuntimeError("fixture visual request marker changed")
    return text.split(marker, 1)[0] + marker


def build_import_fixture() -> ImportFixture:
    """Build the fixed PDF, MinerU archive, and exact production-rendered PNGs.

    The caller must first install owned, sealed application settings: lazy
    production imports can load app.config. The real adapter and current V6 manifest
    builder determine geometry; review recomputation of unchanged regions
    supplies final crop parts. The production preview's uncached renderer is
    intentional: its public wrapper can read/write the host's preview cache.
    No crop PDF is retained.
    """
    import pymupdf
    from app.services.imports.ai_review_transcription_v7 import SYSTEM_PROMPT
    from app.services.imports.layout_config import CROP_PROFILE, mineru_layout_config
    from app.services.imports.layout_evidence import recompute_effective_regions
    from app.services.imports.layout_labels import V4_INSTRUCTION, manifest_from_block_labels
    from app.services.imports.layout_labels_v6 import V6_SOURCE_COMPLETE_INSTRUCTION
    from app.services.imports.layout_text_semantics import (
        LABEL_CONTRACT_SOURCE_COMPLETE, LABEL_SCHEMA_VERSION_V6, binding_text,
    )
    from app.services.imports.limits import CROP_DPI
    from app.services.imports.mineru_layout_adapter import adapt_mineru_layout, label_leaves
    from app.services.imports.question_crops import QuestionCropper, _render_page_preview

    with pymupdf.open() as document:
        page = document.new_page(width=FIXTURE_PAGE_SIZE[0], height=FIXTURE_PAGE_SIZE[1])
        for box, text in FIXTURE_TEXT_BLOCKS:
            page.insert_text((box[0] + 12, box[1] + 30), text, fontname="china-s", fontsize=12)
        pdf_bytes = document.tobytes(garbage=4, deflate=True, no_new_id=True)

    blocks = []
    for box, text in FIXTURE_TEXT_BLOCKS:
        bbox = list(box)
        span = {"bbox": bbox, "content": text, "type": "text"}
        blocks.append({"type": "text", "bbox": bbox, "lines": [{"spans": [span]}]})
    layout = {
        "_version_name": "3.4.4", "_backend": "hybrid",
        "pdf_info": [{"page_idx": 0, "page_size": list(FIXTURE_PAGE_SIZE),
                      "para_blocks": blocks, "discarded_blocks": [], "preproc_blocks": blocks}],
    }
    # The client derives total_pages from this list's length.
    content_list = [{"page_idx": 0, "type": "text", "text": "\n".join(text for _, text in FIXTURE_TEXT_BLOCKS)}]
    files = (
        ("full.md", ("\n\n".join(text for _, text in FIXTURE_TEXT_BLOCKS) + "\n").encode("utf-8")),
        ("content_list.json", _json_bytes(content_list)),
        ("model.json", _json_bytes([])),
        ("layout.json", _json_bytes(layout)),
    )
    archive_buffer = io.BytesIO()
    with zipfile.ZipFile(archive_buffer, "w", compression=zipfile.ZIP_STORED) as archive:
        for name, content in files:
            entry = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            entry.create_system = 3
            entry.external_attr = 0o100644 << 16
            entry.compress_type = zipfile.ZIP_STORED
            archive.writestr(entry, content)

    adapted = adapt_mineru_layout(layout, pdf_bytes)
    if not adapted.get("ok"):
        raise RuntimeError(f"fixture layout adaptation failed: {adapted.get('error_code')}")
    leaves = label_leaves(adapted)
    if len(leaves) != 2:
        raise RuntimeError("fixture layout must contain exactly two label leaves")
    layout_config = mineru_layout_config()
    if (layout_config.get("label_schema_version") != LABEL_SCHEMA_VERSION_V6
            or layout_config.get("label_contract_version") != LABEL_CONTRACT_SOURCE_COMPLETE):
        raise RuntimeError("fixture current layout contract changed")
    if any(binding_text(block) != text for block, (_, text) in zip(leaves, FIXTURE_TEXT_BLOCKS, strict=True)):
        raise RuntimeError("fixture layout binding text changed")
    labels = {"schema_version": LABEL_SCHEMA_VERSION_V6, "questions": [
        {"question_key": f"q000{n}", "question_no": str(n), "section_key": "s1",
         "shared_material_keys": [], "blocks": {"question_start": [block["id"]]},
         "graphic_bindings": [], "text_bindings": [
             {"block_id": block["id"], "segments": [{"field": "stem", "source_text": binding_text(block)}]}
         ]}
        for n, block in enumerate(leaves, 1)
    ], "shared_materials": [], "excluded": [], "unresolved": []}
    manifest, extras = manifest_from_block_labels(
        labels, leaves, label_schema_version=LABEL_SCHEMA_VERSION_V6,
        label_contract_version=LABEL_CONTRACT_SOURCE_COMPLETE,
    )
    if manifest is None:
        raise RuntimeError(f"fixture V6 labels rejected: {extras.get('invalid_reason')}")
    reviewed = recompute_effective_regions(manifest, leaves, extras["labels"], page_count=1)
    questions = reviewed["manifest"]["questions"]
    if reviewed["hard_errors"] or len(questions) != 2 or any(not q.get("valid") or len(q["parts"]) != 1 for q in questions):
        raise RuntimeError("fixture reviewed geometry is not two valid single-part questions")
    parts = [q["parts"] for q in questions]
    page_png = _render_page_preview(pdf_bytes, 1)
    with QuestionCropper(pdf_bytes, profile=CROP_PROFILE, dpi=CROP_DPI) as cropper:
        pngs = tuple(cropper.crop(question_parts)[1][0] for question_parts in parts)
    if len(pngs) != 2 or pngs[0] == pngs[1]:
        raise RuntimeError("fixture question images must be distinct")
    seed = FixtureSeed(
        page_sha256=_sha(page_png), question1_sha256=_sha(pngs[0]), question2_sha256=_sha(pngs[1]),
        layout_instruction_sha256=_sha(V4_INSTRUCTION.encode("utf-8")),
        vision_prefix_sha256=_sha(_visual_prefix().encode("utf-8")),
        review_instruction_sha256=_sha(SYSTEM_PROMPT.encode("utf-8")),
        current_layout_instruction_sha256=_sha(V6_SOURCE_COMPLETE_INSTRUCTION.encode("utf-8")),
    )
    return ImportFixture(pdf_bytes=pdf_bytes, archive_bytes=archive_buffer.getvalue(), model_seed=seed,
                         crop_profile=CROP_PROFILE, crop_dpi=CROP_DPI, page_png=page_png,
                         question_pngs=(pngs[0], pngs[1]), question_parts_json=_json_bytes(parts),
                         layout_config_json=_json_bytes(layout_config))
