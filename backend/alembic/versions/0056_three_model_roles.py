"""收口三角色、当前思考设置，保留调用明细和原单价，移除旧汇总和模型配置审计。"""

import hashlib
import json

from alembic import op
import sqlalchemy as sa

revision = "0056_three_model_roles"
down_revision = "0055_binding_probe_token"
branch_labels = None
depends_on = None

_RETIRED = (
    "question_layout", "question_extract_text", "question_split",
    "metadata_analyze", "metadata_review", "question_enrichment", "question_retrieval_embedding",
    "question_recognize_independent", "question_recognition_compare", "question_recognition_recheck",
)


def upgrade() -> None:
    db = op.get_bind()
    db.execute(sa.text("LOCK TABLE model_bindings, process_policies IN SHARE ROW EXCLUSIVE MODE"))
    pending = db.scalar(sa.text("""
        SELECT EXISTS (SELECT FROM import_jobs WHERE status IN ('queued', 'running', 'awaiting_region_review'))
        OR EXISTS (SELECT FROM embedding_rebuild_jobs WHERE status IN ('queued','running','ready_to_switch'))
        OR EXISTS (SELECT FROM question_processing_runs WHERE status IN ('queued','running'))
        OR EXISTS (SELECT FROM question_metadata_runs WHERE status IN ('queued','running'))
        OR EXISTS (SELECT FROM question_candidates WHERE split_evidence->'regeneration'->>'status' IN ('queued','running'))
        OR EXISTS (SELECT FROM model_bindings WHERE status = 'testing')
        OR EXISTS (SELECT FROM import_batches WHERE execution_status = 'running')
    """))
    if pending:
        raise RuntimeError("请先排空导入、重建、分析、重新生成及模型测试任务，再切换模型角色")

    # 暂停批次可逐条刷新配置。按条目的实际快照识别仍待执行的旧任务。
    legacy_batch = db.scalar(sa.text("""
        SELECT b.id FROM import_batches b JOIN import_batch_items i ON i.batch_id = b.id
        CROSS JOIN LATERAL (SELECT COALESCE(
            b.input_payload->'pending_execution_configs'->'snapshots'->(
                b.input_payload->'pending_execution_configs'->'items'->>i.id::text
            ), b.input_payload) AS payload) item
        WHERE b.execution_status = 'paused' AND i.status = 'queued'
          AND (item.payload ? 'recognition_review'
               OR item.payload->>'recognition_evaluation' = 'true'
               OR item.payload->'layout_binding'->>'purpose' = ANY(:retired)
               OR item.payload->'extract_binding'->>'purpose' = ANY(:retired)
               OR item.payload->'split_binding'->>'purpose' = ANY(:retired))
        LIMIT 1
    """), {"retired": list(_RETIRED)})
    if legacy_batch:
        raise RuntimeError(f"批次 {legacy_batch} 有未执行的旧模型配置，请先处置该批次")

    in_use = db.scalar(sa.text("""
        SELECT EXISTS (
            SELECT FROM model_bindings b JOIN question_embeddings e USING (embedding_version)
            WHERE b.purpose = ANY(:retired)
        )
    """), {"retired": list(_RETIRED)})
    if in_use:
        raise RuntimeError("旧空间仍有有效向量，请先核对并显式重建索引")
    spaces = db.scalars(sa.text("""
        SELECT DISTINCT embedding_space FROM question_processing_results WHERE valid AND embedding IS NOT NULL
    """)).all()
    if spaces:
        target = db.execute(sa.text("""
            SELECT b.id::text AS binding_id, b.embedding_version AS binding_space,
                   r.api_base_url AS endpoint, COALESCE(NULLIF(r.api_style, ''), 'chat_completions') AS protocol
            FROM model_bindings b JOIN model_providers p ON p.id=b.provider_id
            JOIN model_provider_revisions r ON r.provider_id=p.id AND r.provider_version=p.version
            WHERE b.purpose='question_embedding' AND b.status='active' AND b.is_enabled AND p.is_enabled
              AND r.revoked_at IS NULL
        """)).mappings().one_or_none()
        # 旧的 retrieval-v1:binding:<id> 也有相同前缀。只接受当前角色实际对应的派生空间。
        if target is None:
            raise RuntimeError("当前向量模型不可用，无法验证派生索引")
        encoded = json.dumps(dict(target), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        expected = "retrieval-v1:" + hashlib.sha256(encoded.encode()).hexdigest()
        if spaces != [expected]:
            raise RuntimeError("旧空间仍有有效向量，请先核对并显式重建索引")

    db.execute(sa.text("""
        DELETE FROM model_binding_fallbacks f USING model_bindings b
        WHERE f.binding_id = b.id AND b.purpose = ANY(:retired)
    """), {"retired": list(_RETIRED)})
    # 其余外键为 RESTRICT，遇到未处置的任务引用则整个升级回滚。
    db.execute(sa.text("DELETE FROM model_bindings WHERE purpose = ANY(:retired)"), {"retired": list(_RETIRED)})

    db.execute(sa.text("DELETE FROM process_policies WHERE purpose = ANY(:retired) OR (purpose IN ('question_review','question_extract_vision') AND NOT is_current)"),
               {"retired": list(_RETIRED)})
    db.execute(sa.text("""
        UPDATE process_policies SET parameters = CASE purpose
            WHEN 'question_review' THEN jsonb_build_object(
                'pdf_thinking_level', parameters->'pdf_thinking_level',
                'zjw_thinking_level', parameters->'zjw_thinking_level')
            WHEN 'question_extract_vision' THEN jsonb_build_object(
                'thinking_level', COALESCE(parameters->'thinking_level', '"inherit"'::jsonb))
            END
        WHERE purpose IN ('question_review','question_extract_vision')
    """))
    op.drop_index("uq_process_policies_current", table_name="process_policies")
    op.drop_constraint("uq_process_policies_purpose_version", "process_policies", type_="unique")
    op.create_unique_constraint("uq_process_policies_purpose", "process_policies", ["purpose"])
    op.drop_column("process_policies", "retired_at")
    op.drop_column("process_policies", "is_current")

    # audit_events 与业务共表，只在本事务停用其追加保护，按模型实体类型精确删除。
    db.execute(sa.text("ALTER TABLE audit_events DISABLE TRIGGER trg_audit_events_append_only"))
    db.execute(sa.text("""
        DELETE FROM audit_events WHERE entity_type IN (
            'model_provider', 'model_binding', 'model_purpose_control', 'process_policy',
            'embedding_rebuild', 'embedding_rebuild_job')
    """))
    db.execute(sa.text("ALTER TABLE audit_events ENABLE TRIGGER trg_audit_events_append_only"))
    # 调用事实独立于三个配置入口，历史用途仅作为记录值。
    op.drop_table("model_call_outcomes")
    op.drop_table("model_metric_daily")
    op.execute("DROP FUNCTION model_metrics_guard_maintenance()")
    # 原单价由 0059 转存；不可变的旧修订保留原始内容。


def downgrade() -> None:
    raise NotImplementedError("已删除的模型配置与计费数据不可恢复")
