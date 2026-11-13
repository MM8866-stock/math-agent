"""难度参考批次测试输入 factory。

``source_payload`` 是 Task 1 的纯函数哨兵输入，只提供固定的内存 payload，
用于验证盲审白名单投影不泄漏嵌套私有字段、不丢合法数学内容。

Task 2 追加的 ``plain_source_payload`` / ``seed_frozen_reference`` /
``seed_frozen_reference_with_png`` 是仅供隔离 DB 测试使用的 seed 支架：它们
真实写入四表与 ComposerSnapshot，PNG 版本还会写真实资源行、关联和磁盘字节。
它们不是产品批次创建入口，也不用于 Task 3 的创建验收。
"""

from __future__ import annotations

import hashlib
import json
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.models import (
        ComposerResource,
        DifficultyReferenceEntry,
        DifficultyReferenceSet,
    )


def source_payload() -> dict[str, Any]:
    """返回带来源/模型/难度哨兵的完整来源快照样例。"""

    return {
        "question_number": "来源第19题",
        "question_type": "choice",
        "subject": "math",
        "stage": "high_school",
        "grade": "grade_12",
        "stem_text": None,
        "answer_text": "A",
        "solution_text": "由图可知。",
        "notes_text": None,
        "options_json": {
            "options": [{"label": "A", "text": "", "difficulty_score": 99}]
        },
        "formulas": {"inline": ["x^2"], "model": {"score": "LEAK_MODEL"}},
        "figures": [
            {
                "artifact_id": "00000000-0000-0000-0000-0000000000f0",
                "path": "/secret/LEAK_STEM.png",
                "role": "stem",
                "option_label": None,
            },
            {
                "artifact_id": "00000000-0000-0000-0000-0000000000f1",
                "path": "/secret/LEAK_PATH.png",
                "role": "stem",
                "option_label": "A",
            },
        ],
        "content_provenance": {"provider": "LEAK_PROVIDER"},
        "metadata": {"difficulty_score": 99, "model_snapshot": "LEAK_MODEL"},
        "sources": [
            {"paper_title": "LEAK_TITLE", "source_url": "https://invalid/LEAK_URL"}
        ],
        "matching_basis": {"difficulty_label": "hard"},
    }


def _canonical_json(value: Any) -> str:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str
    )


def _sha256_hex(value: Any) -> str:
    return hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def plain_source_payload() -> dict[str, Any]:
    """metadata-only 来源样例：去掉伪造图片，其余字段保留哨兵值。"""

    payload = source_payload()
    payload.update(
        stem_text="已知 x=1，求 x+1。",
        options_json={"options": [{"label": "A", "text": "2"}]},
        figures=[],
    )
    return payload


def _require_metadata_only(payload: dict[str, Any]) -> None:
    figures = payload.get("figures")
    if figures != []:
        raise ValueError(
            "seed_frozen_reference 只接受 figures == [] 的 metadata-only payload；"
            "带图场景请使用 seed_frozen_reference_with_png 以建立真实资源关联"
        )


async def _seed_frozen_reference(
    db: AsyncSession,
    *,
    owner_id: uuid.UUID,
    payload: dict[str, Any],
    resource: ComposerResource | None = None,
) -> tuple[DifficultyReferenceSet, DifficultyReferenceEntry]:
    from app.models import (
        ComposerSnapshot,
        ComposerSnapshotFigure,
        DifficultyReferenceEntry,
        DifficultyReferenceLabel,
        DifficultyReferenceRequest,
        DifficultyReferenceSet,
    )

    _require_metadata_only(payload)
    content_hash = _sha256_hex(payload)
    source_question_id = uuid.uuid4()
    snapshot = ComposerSnapshot(
        source_question_id=source_question_id,
        source_version=1,
        schema_version=1,
        source_hash=content_hash,
        payload=payload,
    )
    db.add(snapshot)
    await db.flush()

    reference = DifficultyReferenceSet(
        owner_id=owner_id,
        course_scope="hs_required",
        purpose="development",
        sampling_version="reference-v1",
        seed=_sha256_hex({"purpose": "development", "content_hash": content_hash}),
        content_hash=content_hash,
        requested_count=20,
        available_count=20,
        actual_count=1,
        shortfall_count=19,
        private_coverage={"grade": "medium", "source": "reference"},
        public_coverage=[{"grade": "medium", "count": 1}],
    )
    db.add(reference)
    await db.flush()

    entry = DifficultyReferenceEntry(
        set_id=reference.id,
        position=1,
        snapshot_id=snapshot.id,
        source_question_id=source_question_id,
        content_fingerprint=content_hash,
        label_version=1,
    )
    db.add(entry)
    await db.flush()

    if resource is not None:
        db.add(
            ComposerSnapshotFigure(
                snapshot_id=snapshot.id,
                position=0,
                resource_id=resource.id,
                role="stem",
                option_label=None,
            )
        )

    request = DifficultyReferenceRequest(
        owner_id=owner_id,
        request_key=uuid.uuid4(),
        input_hash=content_hash,
        seed=_sha256_hex({"kind": "request", "content_hash": content_hash}),
        result_status="complete",
        set_id=reference.id,
        result_json={"set_id": str(reference.id), "status": "complete"},
    )
    db.add(request)

    label = DifficultyReferenceLabel(
        set_id=reference.id,
        request_key=uuid.uuid4(),
        entry_id=entry.id,
        actor_id=owner_id,
        version=1,
        phase="blind",
        grade="medium",
        reason="",
        contaminated=False,
        content_error=False,
        solution_conflict=False,
        exclusion_reasons=[],
        disposition="usable_development",
        input_hash=_sha256_hex({"kind": "label", "entry_id": str(entry.id)}),
        result_json={},
    )
    db.add(label)
    await db.flush()
    return reference, entry


async def seed_frozen_reference(
    db: AsyncSession, *, owner_id: uuid.UUID, payload: dict[str, Any]
) -> tuple[DifficultyReferenceSet, DifficultyReferenceEntry]:
    """写入一个 metadata-only 参考批次（无图片资源），返回 set 与 entry。"""

    return await _seed_frozen_reference(db, owner_id=owner_id, payload=payload)


async def seed_frozen_reference_with_png(
    db: AsyncSession,
    *,
    owner_id: uuid.UUID,
    payload: dict[str, Any],
    storage_root: Path,
) -> tuple[DifficultyReferenceSet, DifficultyReferenceEntry, ComposerResource]:
    """写入参考批次并附带真实 PNG 资源行、快照图片关联和磁盘字节。"""

    from app.models import ComposerResource
    from tests.paper_composer_support import real_png

    _require_metadata_only(payload)
    raw = real_png(width=2, height=2, color=(0, 128, 255))
    resource_id = uuid.uuid4()
    storage_key = f"composer/{resource_id.hex}.png"
    path = Path(storage_root) / storage_key
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    resource = ComposerResource(
        id=resource_id,
        storage_key=storage_key,
        sha256=hashlib.sha256(raw).hexdigest(),
        mime_type="image/png",
        size_bytes=len(raw),
    )
    db.add(resource)
    await db.flush()
    reference, entry = await _seed_frozen_reference(
        db, owner_id=owner_id, payload=payload, resource=resource
    )
    return reference, entry, resource
