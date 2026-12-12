"""显式刷新未开始条目的配置；不改变历史任务、失败重试或执行状态。"""

import hashlib
import hmac
import json
from copy import deepcopy
from datetime import datetime, timezone

from sqlalchemy import and_, func, or_, select

from app.models import (
    ImportBatch, ImportBatchDiscoveryStatus, ImportBatchExecutionStatus,
    ImportBatchItem, ImportBatchItemStatus, ImportJob, ModelPurposeControl, ReviewPolicy,
)
from app.services.audit import append_audit_event
from app.services.imports.ai_review_config import ZJW_MINERU_PROMPT_VERSION, ZJW_SOLUTION_LOCATOR
from app.services.imports.batches import visible_batch
from app.services.imports.execution_config import CONFIG_KEYS, current_config, execution_summary
from app.services.settings.binding_references import lock_owner_configuration
from app.utils.errors import BusinessError, ErrorCode

REFRESHES_KEY = "pending_execution_configs"


def item_execution_payload(payload, item_id):
    """按明确的清单分配读取快照；没有分配的历史/重试项仍用原批次配置。"""
    registry = payload.get(REFRESHES_KEY) or {}
    revision = registry.get("items", {}).get(str(item_id))
    if revision is None:
        return payload
    selection = registry.get("snapshots", {}).get(revision)
    if not isinstance(selection, dict):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "条目配置刷新记录缺失，未回退到其它配置")
    return {**{key: value for key, value in payload.items() if key not in CONFIG_KEYS}, **deepcopy(selection)}


def _check_state(batch):
    if batch.source != "zjw":
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "ZJW batch not found")
    if (batch.discovery_status != ImportBatchDiscoveryStatus.completed
            or batch.execution_status not in (ImportBatchExecutionStatus.idle, ImportBatchExecutionStatus.paused)):
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "仅清单发现完成且未开始或已暂停的批次可刷新配置")


def _refreshable_failure():
    # 解析定位失败后要在原任务中续用上传回执与预算，不能把它重新分配给当前配置。
    resumable = select(ImportJob.id).where(
        ImportJob.id == ImportBatchItem.job_id,
        or_(
            ImportJob.stage_inputs["extract_prompt_version"].astext == ZJW_MINERU_PROMPT_VERSION,
            ImportJob.stage_inputs["solution_locator"].astext == ZJW_SOLUTION_LOCATOR,
        ),
    ).exists()
    return and_(ImportBatchItem.status == ImportBatchItemStatus.failed, ~resumable)


async def _eligible_items(db, batch, *, include_failed=False):
    # 旧版重试会清空 item.job_id；既有任务历史仍证明该项已经开始过，不能悄悄换配置。
    history = select(ImportJob.id).where(
        ImportJob.batch_id == batch.id, ImportJob.paper_id == ImportBatchItem.paper_id,
    ).exists()
    statuses = [ImportBatchItemStatus.discovered, ImportBatchItemStatus.queued]
    scope = and_(ImportBatchItem.job_id.is_(None), ~history)
    if include_failed:
        statuses.append(ImportBatchItemStatus.failed)
        scope = or_(_refreshable_failure(), scope)
    return list(await db.scalars(select(ImportBatchItem).where(
        ImportBatchItem.batch_id == batch.id,
        ImportBatchItem.status.in_(statuses), scope,
    ).order_by(ImportBatchItem.source_order)))


async def _failed_count(db, batch):
    return int(await db.scalar(
        select(func.count()).select_from(ImportBatchItem).where(
            ImportBatchItem.batch_id == batch.id,
            _refreshable_failure(),
        )
    ) or 0)


def _token(batch, items, selection, include_failed):
    record = {"batch_id": str(batch.id), "version": batch.version,
              "items": [str(item.id) for item in items], "selection": selection,
              "include_failed": bool(include_failed)}
    return hashlib.sha256(json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


def _original_groups(payload: dict, items: list[ImportBatchItem]) -> list[tuple[dict, dict, list[str]]]:
    """按原配置快照对条目分组，避免排队条目与失败条目混用不同原快照时只展示第一条。"""
    grouped: dict[str, tuple[dict, dict, list[str]]] = {}
    for item in items:
        original = item_execution_payload(payload, item.id)
        summary = execution_summary(original)
        canonical_config = {key: original[key] for key in CONFIG_KEYS if key in original}
        key = json.dumps(canonical_config, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
        if key not in grouped:
            grouped[key] = (original, summary, [str(item.id)])
        else:
            grouped[key][2].append(str(item.id))
    return list(grouped.values())


async def _selection(db, groups, *, include_failed: bool):
    if not groups:
        raise BusinessError(
            ErrorCode.VERSION_CONFLICT,
            "没有可刷新的排队或失败条目" if include_failed else "没有尚未开始的排队条目可刷新；失败任务需显式重新处理",
        )
    if len(groups) > 1:
        counts = " / ".join(f"{len(group_ids)} 条" for _, _, group_ids in groups)
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            f"待刷新条目包含 {len(groups)} 套不同原配置（分组条目数：{counts}），不能共用单一原配置预览一次确认；请取消勾选失败条目或对失败任务单独重新处理",
        )
    original = groups[0][0]
    selection = await current_config(db, original, original.get("pipeline_version"))
    # current 不是改变流程、学生/解析版或审核职责的入口。
    for key in ("pipeline_version", "recognition_strategy", "review_mode", "review_policy", "source_edition"):
        if original.get(key) != selection.get(key):
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "刷新会改变原流程或审核方式，请显式创建新批次")
    return selection


async def preview_batch_config_refresh(db, *, batch_id, identity, include_failed=False):
    batch = await visible_batch(db, batch_id, identity=identity)
    _check_state(batch)
    items = await _eligible_items(db, batch, include_failed=include_failed)
    groups = _original_groups(batch.input_payload or {}, items)
    original_summary = (
        deepcopy(groups[0][1])
        if groups
        else execution_summary(batch.input_payload or {})
    )
    if len(groups) > 1:
        counts = " / ".join(f"{len(group_ids)} 条" for _, _, group_ids in groups)
        original_summary["warnings"] = [
            *original_summary.get("warnings", []),
            f"所选条目包含 {len(groups)} 套不同原配置（分组条目数：{counts}），当前仅展示了首组摘要，不能合并一次确认。",
        ]
    result = {"version": batch.version, "eligible_count": len(items),
              "include_failed": bool(include_failed), "failed_count": await _failed_count(db, batch),
              "original": original_summary, "current": None,
              "current_error": None, "confirmation_token": None}
    try:
        selection = await _selection(db, groups, include_failed=include_failed)
        result.update(current=execution_summary(selection),
                      confirmation_token=_token(batch, items, selection, include_failed))
    except BusinessError as exc:
        result["current_error"] = exc.message
    return result


async def refresh_batch_execution_config(db, *, batch_id, identity, version, confirmation_token,
                                         include_failed=False):
    await visible_batch(db, batch_id, identity=identity)
    # 与设置写入及 advance 一致：purpose -> binding -> owner，不能先锁 batch 再取配置锁。
    purposes = list(await db.scalars(select(ModelPurposeControl.purpose).order_by(ModelPurposeControl.purpose)))
    await db.run_sync(lambda session: lock_owner_configuration(
        session, owner_type="import_batch", owner_id=batch_id, extra_purposes=purposes,
    ))
    await db.scalars(select(ReviewPolicy).where(ReviewPolicy.is_current.is_(True)).with_for_update())
    batch = await db.scalar(select(ImportBatch).where(ImportBatch.id == batch_id)
                            .with_for_update().execution_options(populate_existing=True))
    if batch is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Import batch not found")
    _check_state(batch)
    if batch.version != version:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "批次已变化，请重新读取预览并确认")
    items = await _eligible_items(db, batch, include_failed=include_failed)
    groups = _original_groups(batch.input_payload or {}, items)
    selection = await _selection(db, groups, include_failed=include_failed)
    if not hmac.compare_digest(confirmation_token, _token(batch, items, selection, include_failed)):
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "当前配置或待处理清单已变化，请重新读取预览并确认")
    payload = deepcopy(batch.input_payload or {})
    registry = payload.setdefault(REFRESHES_KEY, {"snapshots": {}, "items": {}})
    revision = str(batch.version + 1)
    registry["snapshots"][revision] = {key: deepcopy(selection[key]) for key in CONFIG_KEYS if key in selection}
    registry["items"].update({str(item.id): revision for item in items})
    batch.input_payload = payload
    failed_items = [str(item.id) for item in items if item.status == ImportBatchItemStatus.failed]
    await append_audit_event(
        db, entity_type="import_batch", entity_id=batch.id, actor=identity,
        action="import.batch_execution_config_refreshed",
        evidence={"old_config": groups[0][1], "new_config": execution_summary(selection),
                  "old_config_groups": [
                      {"count": len(group_ids), "item_ids": group_ids, "config": summary}
                      for _, summary, group_ids in groups
                  ],
                  "eligible_count": len(items), "include_failed": bool(include_failed),
                  "failed_item_ids": failed_items,
                  "refreshed_at": datetime.now(timezone.utc).isoformat()},
    )
    await db.commit()
    await db.refresh(batch)
    return batch
