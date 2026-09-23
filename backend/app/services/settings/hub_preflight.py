"""模型服务中心迁移与出站预检。

预检只读取本地元数据。可选网络模式只在已验证的 IP 上完成 TLS 握手，既不读取凭据，
也不发送 HTTP、模型发现、聊天或向量请求。
"""

from __future__ import annotations

import asyncio
import ssl
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlsplit

from sqlalchemy import and_, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.provider_targets import (
    ValidatedTarget,
    get_deployment_target,
    normalize_public_url,
    reference_target_id,
    resolve_target,
)
from app.models import (
    ModelBinding,
    ModelBindingReference,
    ModelBindingStatus,
    ModelProvider,
    ModelProviderRevision,
    ModelPurposeControl,
)
from app.models.model_purpose_control import KNOWN_MODEL_PURPOSES
from app.utils.errors import BusinessError

_MIGRATION_ORDER = (
    "0024_candidate_stale_idx",
    "0025_model_purpose_controls",
    "0026_binding_references",
    "0027_publication_and_outbox",
    "0028_diagnostic_budgets",
    "0029_model_call_attempts",
    "0030_diagnostic_reserved_lease",
    "0031_llm_binding_fallbacks",
    "0032_production_split_budget",
    "0033_import_split_windows",
    "0034_model_metrics_indexes",
)
_CONTROLS_MIGRATION_INDEX = _MIGRATION_ORDER.index("0025_model_purpose_controls")
_REFERENCES_MIGRATION_INDEX = _MIGRATION_ORDER.index("0026_binding_references")
_MINIMUM_READY_MIGRATION_INDEX = _MIGRATION_ORDER.index("0034_model_metrics_indexes")
_TLS_TIMEOUT_SECONDS = 5.0


@dataclass(frozen=True)
class TlsHandshakeResult:
    """脱敏的 TLS 连通性结果；不保留端点、证书或底层异常。"""

    status: Literal["succeeded", "failed", "not_applicable"]
    latency_ms: int | None


TargetResolver = Callable[[str], Awaitable[ValidatedTarget]]
TlsChecker = Callable[[ValidatedTarget], Awaitable[TlsHandshakeResult]]


def _migration_index(revision: str | None) -> int:
    if revision is None:
        return -1
    try:
        return _MIGRATION_ORDER.index(revision)
    except ValueError:
        return -1


async def _read_alembic_revisions(db: AsyncSession) -> tuple[str, ...] | None:
    """版本表缺失或损坏时只报告不可用，不继续猜测实际迁移状态。"""

    try:
        values = tuple(
            await db.scalars(text("SELECT version_num FROM alembic_version"))
        )
    except Exception:
        return None
    return values if all(isinstance(value, str) for value in values) else None


def _append_anomaly(
    anomalies: list[dict[str, object]], code: str, count: int = 1
) -> None:
    if count <= 0:
        return
    for item in anomalies:
        if item["code"] == code:
            item["count"] = int(item["count"]) + count
            return
    anomalies.append({"code": code, "count": count})


def _append_blocking_entities(
    anomalies: list[dict[str, object]],
    *,
    code: str,
    field: str,
    entity_ids: list[object],
) -> None:
    """仅输出数据库 UUID，限制样本数量，避免把历史配置带入运维输出。"""

    if not entity_ids:
        return
    safe_ids = sorted(str(entity_id) for entity_id in entity_ids)
    sample_limit = 20
    anomalies.append(
        {
            "code": code,
            "count": len(safe_ids),
            field: safe_ids[:sample_limit],
            "truncated": len(safe_ids) > sample_limit,
        }
    )


def _migration_summary(
    revisions: tuple[str, ...] | None,
) -> tuple[dict[str, object], int]:
    if revisions is None:
        status, observed, index = "unavailable", "unavailable", -1
    elif len(revisions) != 1:
        status, observed, index = "invalid_metadata", "multiple", -1
    else:
        revision = revisions[0]
        index = _migration_index(revision)
        if index < 0:
            observed, status = "unrecognized", "unavailable"
        elif index < _MINIMUM_READY_MIGRATION_INDEX:
            observed, status = revision, "upgrade_required"
        else:
            observed, status = revision, "ready"
    return {
        "status": status,
        "observed_revision": observed,
        "version_row_count": len(revisions) if revisions is not None else 0,
        "minimum_revision": _MIGRATION_ORDER[_MINIMUM_READY_MIGRATION_INDEX],
    }, index


def _configuration_summary(reference: str) -> tuple[str, str, str | None]:
    """只作本地语法/登记检查，返回值绝不包含原始 URL。"""

    try:
        target_id = reference_target_id(reference)
        if target_id is not None:
            get_deployment_target(target_id)
            return "allowed", "registered_target", target_id
        normalize_public_url(reference)
    except (BusinessError, ValueError, TypeError):
        return "rejected", "invalid", None
    return "allowed", "public_https", None


async def check_tls_handshake(target: ValidatedTarget) -> TlsHandshakeResult:
    """对验证后的 IP 做 SNI/CA 校验握手，绝不发送任何 HTTP 字节。"""

    if urlsplit(target.api_url).scheme.lower() != "https":
        return TlsHandshakeResult(status="not_applicable", latency_ms=None)

    started = time.monotonic()
    deadline = started + _TLS_TIMEOUT_SECONDS
    ssl_context = ssl.create_default_context()
    for address in target.addresses:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            _reader, writer = await asyncio.wait_for(
                asyncio.open_connection(
                    host=address,
                    port=target.port,
                    ssl=ssl_context,
                    server_hostname=target.hostname,
                ),
                timeout=remaining,
            )
        except (asyncio.TimeoutError, OSError, ssl.SSLError):
            continue
        try:
            writer.close()
            wait_closed = getattr(writer, "wait_closed", None)
            if callable(wait_closed):
                remaining = deadline - time.monotonic()
                if remaining > 0:
                    await asyncio.wait_for(wait_closed(), timeout=remaining)
        except (asyncio.TimeoutError, OSError, ssl.SSLError):
            pass
        return TlsHandshakeResult(
            status="succeeded",
            latency_ms=max(0, round((time.monotonic() - started) * 1000)),
        )
    return TlsHandshakeResult(
        status="failed",
        latency_ms=max(0, round((time.monotonic() - started) * 1000)),
    )


async def _target_summaries(
    db: AsyncSession,
    *,
    include_revisions: bool,
    check_network: bool,
    target_resolver: TargetResolver | None,
    tls_checker: TlsChecker | None,
    anomalies: list[dict[str, object]],
) -> list[dict[str, object]]:
    references: dict[str, dict[str, int]] = {}

    provider_rows = await db.execute(
        select(ModelProvider.api_base_url).order_by(ModelProvider.api_base_url)
    )
    for (reference,) in provider_rows:
        references.setdefault(
            reference, {"provider_configurations": 0, "revision_configurations": 0}
        )["provider_configurations"] += 1

    if include_revisions:
        revision_rows = await db.execute(
            select(ModelProviderRevision.api_base_url).order_by(
                ModelProviderRevision.api_base_url
            )
        )
        for (reference,) in revision_rows:
            references.setdefault(
                reference, {"provider_configurations": 0, "revision_configurations": 0}
            )["revision_configurations"] += 1

    resolver = target_resolver or resolve_target
    checker = tls_checker or check_tls_handshake
    summaries: list[dict[str, object]] = []
    for reference in sorted(references):
        configuration, kind, target_id = _configuration_summary(reference)
        summary: dict[str, object] = {
            "configuration": configuration,
            "kind": kind,
            "target_id": target_id,
            **references[reference],
            "resolution": "not_checked",
            "tls": "not_checked",
            "latency_ms": None,
        }
        if configuration != "allowed":
            _append_anomaly(anomalies, "TARGET_CONFIGURATION_REJECTED")
        elif check_network:
            try:
                target = await resolver(reference)
            except Exception:
                summary["resolution"] = "failed"
                summary["tls"] = "not_attempted"
                _append_anomaly(anomalies, "TARGET_RESOLUTION_FAILED")
            else:
                summary["resolution"] = "resolved"
                try:
                    tls_result = await checker(target)
                except Exception:
                    tls_result = TlsHandshakeResult(status="failed", latency_ms=None)
                summary["tls"] = tls_result.status
                summary["latency_ms"] = tls_result.latency_ms
                if tls_result.status == "failed":
                    _append_anomaly(anomalies, "TARGET_TLS_FAILED")
        summaries.append(summary)
    return summaries


async def _control_summaries(
    db: AsyncSession,
    anomalies: list[dict[str, object]],
) -> tuple[list[dict[str, object]], dict[str, str]]:
    rows = await db.execute(
        select(
            ModelPurposeControl.purpose,
            ModelPurposeControl.mode,
            ModelPurposeControl.generation,
            ModelPurposeControl.active_binding_id,
            ModelBinding.purpose.label("binding_purpose"),
            ModelBinding.status.label("binding_status"),
        ).outerjoin(
            ModelBinding, ModelPurposeControl.active_binding_id == ModelBinding.id
        )
    )
    by_purpose = {row.purpose: row for row in rows}
    active_rows = await db.execute(
        select(ModelBinding.purpose, func.count(ModelBinding.id))
        .where(ModelBinding.status == ModelBindingStatus.active)
        .group_by(ModelBinding.purpose)
    )
    active_counts = {purpose: int(count) for purpose, count in active_rows}
    for purpose in by_purpose:
        if purpose not in KNOWN_MODEL_PURPOSES:
            _append_anomaly(anomalies, "UNKNOWN_PURPOSE_CONTROL")

    summaries: list[dict[str, object]] = []
    modes: dict[str, str] = {}
    for purpose in KNOWN_MODEL_PURPOSES:
        row = by_purpose.get(purpose)
        if row is None:
            _append_anomaly(anomalies, "CONTROL_ROW_MISSING")
            summaries.append({"purpose": purpose, "state": "missing"})
            continue
        mode = str(row.mode)
        modes[purpose] = mode
        pointer_state = "none"
        if row.active_binding_id is not None:
            pointer_state = (
                "active"
                if row.binding_status == ModelBindingStatus.active
                else "invalid"
            )
        summaries.append(
            {
                "purpose": purpose,
                "state": "present",
                "mode": mode,
                "generation": int(row.generation),
                "active_binding": pointer_state,
                "active_binding_count": active_counts.get(purpose, 0),
            }
        )
        active_count = active_counts.get(purpose, 0)
        if mode == "managed" and row.active_binding_id is None:
            _append_anomaly(anomalies, "MANAGED_CONTROL_POINTER_MISSING")
        if row.active_binding_id is not None and (
            row.binding_purpose != purpose
            or row.binding_status != ModelBindingStatus.active
        ):
            _append_anomaly(anomalies, "CONTROL_POINTER_INVALID")
        if mode == "legacy" and active_count != 0:
            _append_anomaly(anomalies, "LEGACY_CONTROL_HAS_ACTIVE_BINDING")
        if mode == "managed" and active_count != 1:
            _append_anomaly(anomalies, "MANAGED_CONTROL_ACTIVE_COUNT_INVALID")
        if mode == "disabled" and active_count > 1:
            _append_anomaly(anomalies, "DISABLED_CONTROL_ACTIVE_COUNT_INVALID")
    return summaries, modes


async def _legacy_migration_scan(
    db: AsyncSession,
    anomalies: list[dict[str, object]],
) -> tuple[list[dict[str, object]], dict[str, str]]:
    """在 0024 上预扫描 0025 的严格 revision/control 回填条件。"""

    provider_rows = await db.execute(select(ModelProvider.id, ModelProvider.is_enabled))
    providers = {row.id: row for row in provider_rows}
    matching_revision = and_(
        ModelProviderRevision.provider_version == ModelProvider.version,
        ModelProviderRevision.provider_type == ModelProvider.provider_type,
        ModelProviderRevision.api_base_url == ModelProvider.api_base_url,
        ModelProviderRevision.api_key_mask == ModelProvider.api_key_mask,
        ModelProviderRevision.api_key_ciphertext == ModelProvider.api_key_ciphertext,
    )
    revision_evidence_rows = await db.execute(
        select(
            ModelBinding.id.label("binding_id"),
            ModelBinding.created_at.label("binding_created_at"),
            ModelProvider.id.label("provider_id"),
            func.count(ModelProviderRevision.id).label("candidate_count"),
            func.count(ModelProviderRevision.id)
            .filter(matching_revision)
            .label("matching_count"),
            func.min(ModelProviderRevision.created_at)
            .filter(matching_revision)
            .label("matching_created_at"),
        )
        .select_from(ModelBinding)
        .outerjoin(ModelProvider, ModelBinding.provider_id == ModelProvider.id)
        .outerjoin(
            ModelProviderRevision,
            ModelProviderRevision.provider_id == ModelBinding.provider_id,
        )
        .group_by(ModelBinding.id, ModelProvider.id)
    )
    binding_rows = list(
        await db.execute(
            select(
                ModelBinding.id,
                ModelBinding.purpose,
                ModelBinding.provider_id,
                ModelBinding.status,
                ModelBinding.embedding_namespace_state,
                ModelBinding.is_enabled,
                ModelBinding.created_at,
            )
        )
    )

    unproven_binding_ids: list[object] = []
    for evidence in revision_evidence_rows:
        if (
            evidence.provider_id is None
            or evidence.candidate_count != 1
            or evidence.matching_count != 1
            or evidence.matching_created_at is None
            or evidence.matching_created_at > evidence.binding_created_at
        ):
            unproven_binding_ids.append(evidence.binding_id)
    _append_blocking_entities(
        anomalies,
        code="MIGRATION_REVISION_UNPROVEN",
        field="binding_ids",
        entity_ids=unproven_binding_ids,
    )

    bindings_by_purpose: dict[str, list[object]] = {}
    for binding in binding_rows:
        bindings_by_purpose.setdefault(binding.purpose, []).append(binding)
    summaries: list[dict[str, object]] = []
    modes: dict[str, str] = {}
    ambiguous_purposes: list[object] = []
    for purpose in KNOWN_MODEL_PURPOSES:
        rows = bindings_by_purpose.get(purpose, [])
        active = [row for row in rows if row.status == ModelBindingStatus.active]
        quarantined_active = [
            row for row in active if row.embedding_namespace_state == "quarantined"
        ]
        if quarantined_active or len(active) > 1 or (rows and not active):
            ambiguous_purposes.append(purpose)
            summaries.append({"purpose": purpose, "state": "ambiguous"})
            continue
        if not rows:
            modes[purpose] = "legacy"
            summaries.append(
                {"purpose": purpose, "state": "migration_candidate", "mode": "legacy"}
            )
            continue
        active_binding = active[0]
        provider = providers.get(active_binding.provider_id)
        mode = (
            "disabled"
            if (
                provider is None
                or not provider.is_enabled
                or not active_binding.is_enabled
            )
            else "managed"
        )
        modes[purpose] = mode
        summaries.append(
            {"purpose": purpose, "state": "migration_candidate", "mode": mode}
        )
    _append_blocking_entities(
        anomalies,
        code="MIGRATION_CONTROL_AMBIGUOUS",
        field="purposes",
        entity_ids=ambiguous_purposes,
    )
    return summaries, modes


async def _revision_and_reference_anomalies(
    db: AsyncSession,
    *,
    include_references: bool,
    anomalies: list[dict[str, object]],
) -> dict[str, int]:
    binding_rows = await db.execute(
        select(
            ModelBinding.provider_id,
            ModelBinding.provider_revision_id,
            ModelBinding.status.label("binding_status"),
            ModelBinding.migration_evidence,
            ModelProviderRevision.id.label("revision_id"),
            ModelProviderRevision.provider_id.label("revision_provider_id"),
            ModelProviderRevision.revoked_at,
        ).outerjoin(
            ModelProviderRevision,
            ModelBinding.provider_revision_id == ModelProviderRevision.id,
        )
    )
    revision_mismatch = 0
    active_revoked = 0
    evidence_mismatch = 0
    for row in binding_rows:
        if row.revision_id is None or row.revision_provider_id != row.provider_id:
            revision_mismatch += 1
        if (
            row.binding_status == ModelBindingStatus.active
            and row.revoked_at is not None
        ):
            active_revoked += 1
        evidence = row.migration_evidence
        if evidence is not None and not (
            isinstance(evidence, dict)
            and evidence.get("kind") == "single_complete_revision"
            and evidence.get("revision_id") == str(row.provider_revision_id)
        ):
            evidence_mismatch += 1
    _append_anomaly(anomalies, "BINDING_REVISION_MISMATCH", revision_mismatch)
    _append_anomaly(anomalies, "ACTIVE_BINDING_REVOKED_REVISION", active_revoked)
    _append_anomaly(anomalies, "MIGRATION_EVIDENCE_MISMATCH", evidence_mismatch)

    provider_rows = await db.execute(
        select(
            ModelProvider.id, ModelProviderRevision.id.label("revision_id")
        ).outerjoin(
            ModelProviderRevision,
            (ModelProviderRevision.provider_id == ModelProvider.id)
            & (ModelProviderRevision.provider_version == ModelProvider.version)
            & ModelProviderRevision.revoked_at.is_(None),
        )
    )
    current_revision_missing = sum(row.revision_id is None for row in provider_rows)
    _append_anomaly(
        anomalies, "PROVIDER_CURRENT_REVISION_MISSING", current_revision_missing
    )

    reference_mismatch = 0
    if include_references:
        reference_rows = await db.execute(
            select(
                ModelBindingReference.provider_revision_id,
                ModelBinding.provider_revision_id.label("binding_revision_id"),
                ModelBinding.id.label("binding_id"),
            ).outerjoin(
                ModelBinding, ModelBindingReference.binding_id == ModelBinding.id
            )
        )
        reference_mismatch = sum(
            row.binding_id is None
            or row.provider_revision_id != row.binding_revision_id
            for row in reference_rows
        )
        _append_anomaly(anomalies, "REFERENCE_REVISION_MISMATCH", reference_mismatch)
    return {
        "active_revoked": active_revoked,
        "reference_mismatch": reference_mismatch,
    }


def _rollback_summary(
    *,
    modes: dict[str, str],
    revision_state: dict[str, int],
) -> dict[str, object]:
    reasons = ["LEGACY_APPLICATION_COMPATIBILITY_UNVERIFIED"]
    if any(mode == "managed" for mode in modes.values()):
        reasons.append("MANAGED_CONTROL_PRESENT")
    if any(mode == "disabled" for mode in modes.values()):
        reasons.append("DISABLED_CONTROL_PRESENT")
    if revision_state["active_revoked"]:
        reasons.append("REVOKED_REVISION_IN_USE")
    if revision_state["reference_mismatch"]:
        reasons.append("REFERENCE_INTEGRITY_REQUIRES_REPAIR")
    return {
        "legacy_application_rollback": "blocked",
        "destructive_schema_downgrade": "not_supported",
        "reasons": reasons,
    }


async def run_model_hub_preflight(
    db: AsyncSession,
    *,
    check_network: bool = False,
    target_resolver: TargetResolver | None = None,
    tls_checker: TlsChecker | None = None,
) -> dict[str, object]:
    """生成可由宿主机或容器执行的只读、脱敏预检报告。"""

    revisions = await _read_alembic_revisions(db)
    migration, migration_index = _migration_summary(revisions)
    anomalies: list[dict[str, object]] = []
    if migration["status"] != "ready":
        _append_anomaly(
            anomalies,
            "MIGRATION_UPGRADE_REQUIRED"
            if migration["status"] == "upgrade_required"
            else "MIGRATION_METADATA_INVALID",
        )

    if migration_index < 0:
        return {
            "status": "attention_required",
            "read_only": True,
            "network_check": "dns_and_tls_only" if check_network else "not_requested",
            "model_capability_tested": False,
            "migration": migration,
            "controls": [],
            "controls_status": "unavailable",
            "anomalies": anomalies,
            "targets": [],
            "rollback": _rollback_summary(
                modes={}, revision_state={"active_revoked": 0, "reference_mismatch": 0}
            ),
        }

    include_controls = migration_index >= _CONTROLS_MIGRATION_INDEX
    include_references = migration_index >= _REFERENCES_MIGRATION_INDEX
    targets = await _target_summaries(
        db,
        include_revisions=True,
        check_network=check_network,
        target_resolver=target_resolver,
        tls_checker=tls_checker,
        anomalies=anomalies,
    )
    if include_controls:
        controls, modes = await _control_summaries(db, anomalies)
        revision_state = await _revision_and_reference_anomalies(
            db,
            include_references=include_references,
            anomalies=anomalies,
        )
        controls_status = "available"
    else:
        controls, modes = await _legacy_migration_scan(db, anomalies)
        revision_state = {"active_revoked": 0, "reference_mismatch": 0}
        controls_status = "pre_migration_scan"

    return {
        "status": "ready" if not anomalies else "attention_required",
        "read_only": True,
        "network_check": "dns_and_tls_only" if check_network else "not_requested",
        "model_capability_tested": False,
        "migration": migration,
        "controls": controls,
        "controls_status": controls_status,
        "anomalies": anomalies,
        "targets": targets,
        "rollback": _rollback_summary(modes=modes, revision_state=revision_state),
    }
