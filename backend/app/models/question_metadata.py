"""题目元数据分析的持久化结构（目录版本、run、评估、决策与调用预约）。

本模块只定义结构：版本化目录、分析任务、不可变评估、人工决策和出站调用
预约，以及正式题上承载当前结果的指针与状态字段。发起分析、租约领取、预算
结算、失效与人工应用等服务逻辑属于后续批次，不在本模块内。

字段、约束与索引名必须与 ``backend/alembic/versions/0038_question_metadata.py``
严格一致：``alembic check`` 不允许出现结构差异。
"""

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.utils.tracing import get_trace_id

# 取值必须与 app/services/metadata/catalog.py 的种子校验保持一致；状态集合与
# 设计文档第 7 节（执行状态、审核状态、适用性）一一对应。
TAXONOMY_VERSION_STATUSES = ("draft", "published")
TAXONOMY_CATEGORIES = ("knowledge", "method", "pitfall")
TAXONOMY_COURSE_SCOPES = ("hs_required", "hs_required_plus_selective")
TAXONOMY_ENTRY_COURSE_SCOPES = (*TAXONOMY_COURSE_SCOPES, "tool_prerequisite")
RUN_STATUSES = ("queued", "running", "succeeded", "failed", "cancelled")
REVIEW_STATUSES = ("suggested", "needs_review", "confirmed", "skipped")
APPLICABILITY_VALUES = ("current", "stale")
ASSESSMENT_SOURCES = ("model", "manual", "legacy")
CALIBRATION_STATUSES = ("uncalibrated", "calibrated")
DECISION_DIMENSIONS = ("knowledge", "difficulty")
DECISION_ACTIONS = ("confirm", "replace", "skip")
RESERVATION_KINDS = ("analyze", "repair", "review")
RESERVATION_STATUSES = ("reserved", "released", "consumed", "unknown")


def in_values_clause(column: str, values: tuple[str, ...]) -> str:
    """生成 ``column IN ('a', 'b')`` 形式的检查约束片段。"""

    rendered = ", ".join(f"'{value}'" for value in values)
    return f"{column} IN ({rendered})"


class MetadataTaxonomyVersion(Base):
    """一份不可变的目录版本（首版为高中数学考点目录）。

    字段说明:
        version_key: 种子版本 key，全局唯一，是分析与评估引用的稳定标识。
        status/published_at: draft 可继续修订；published 表示正文已冻结。
        course_scopes: 该版本覆盖的课程范围，取值与种子校验一致。
        source_manifest: 来源标题、版本、获取日期与覆盖说明。
        content_hash: 目录正文规范化摘要，用于校验评估引用的是同一份内容。
    """

    __tablename__ = "metadata_taxonomy_versions"
    __table_args__ = (
        UniqueConstraint(
            "version_key", name="uq_metadata_taxonomy_versions_version_key"
        ),
        CheckConstraint(
            in_values_clause("status", TAXONOMY_VERSION_STATUSES),
            name="ck_metadata_taxonomy_versions_status",
        ),
        CheckConstraint(
            "(status <> 'published') OR (published_at IS NOT NULL)",
            name="ck_metadata_taxonomy_versions_published_at",
        ),
        Index(
            "idx_metadata_taxonomy_versions_subject_status", "subject", "status"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    version_key: Mapped[str] = mapped_column(String(64), nullable=False)
    subject: Mapped[str] = mapped_column(String(64), nullable=False, default="math")
    title: Mapped[str] = mapped_column(String(256), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="draft", server_default=text("'draft'")
    )
    course_scopes: Mapped[list] = mapped_column(JSONB, nullable=False)
    source_manifest: Mapped[dict] = mapped_column(JSONB, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class MetadataTaxonomyEntry(Base):
    """目录版本内的一个考点／方法／易错点条目。

    字段说明:
        stable_id: 稳定业务 ID，仅在所属版本内唯一，改名不换 ID。
        parent_stable_id: 同版本父节点；由复合外键保证父节点存在于同一版本。
        category: knowledge／method／pitfall，三类互不混用。
        course_scope: hs_required、hs_required_plus_selective 或工具性前置
            tool_prerequisite。
    """

    __tablename__ = "metadata_taxonomy_entries"
    __table_args__ = (
        UniqueConstraint(
            "taxonomy_version_id",
            "stable_id",
            name="uq_metadata_taxonomy_entries_version_stable_id",
        ),
        ForeignKeyConstraint(
            ["taxonomy_version_id", "parent_stable_id"],
            [
                "metadata_taxonomy_entries.taxonomy_version_id",
                "metadata_taxonomy_entries.stable_id",
            ],
            name="fk_metadata_taxonomy_entries_parent_same_version",
        ),
        CheckConstraint(
            in_values_clause("category", TAXONOMY_CATEGORIES),
            name="ck_metadata_taxonomy_entries_category",
        ),
        CheckConstraint(
            in_values_clause("course_scope", TAXONOMY_ENTRY_COURSE_SCOPES),
            name="ck_metadata_taxonomy_entries_course_scope",
        ),
        CheckConstraint(
            "parent_stable_id IS NULL OR parent_stable_id <> stable_id",
            name="ck_metadata_taxonomy_entries_parent_not_self",
        ),
        Index(
            "idx_metadata_taxonomy_entries_parent",
            "taxonomy_version_id",
            "parent_stable_id",
        ),
        Index(
            "idx_metadata_taxonomy_entries_category",
            "taxonomy_version_id",
            "category",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    taxonomy_version_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("metadata_taxonomy_versions.id", ondelete="CASCADE"),
        nullable=False,
    )
    stable_id: Mapped[str] = mapped_column(String(128), nullable=False)
    name: Mapped[str] = mapped_column(String(256), nullable=False)
    category: Mapped[str] = mapped_column(String(16), nullable=False)
    parent_stable_id: Mapped[str | None] = mapped_column(String(128))
    course_scope: Mapped[str] = mapped_column(String(32), nullable=False)
    aliases: Mapped[list] = mapped_column(JSONB, nullable=False)
    source_refs: Mapped[list] = mapped_column(JSONB, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class QuestionMetadataRun(Base):
    """一次题目元数据分析请求（持久待办 + 执行状态 + 租约与代次）。

    字段说明:
        question_version: 发起请求时的题目版本，用于回写前比较内容版本。
        input_snapshot/input_hash: 规范化输入快照及其摘要；摘要不含元数据
            指针与审核版本。
        config_snapshot: 目录版本、评分规则版本、提示词与模型配置快照。
        idempotency_key: 请求幂等键，全局唯一；同键不同内容由服务层报冲突。
        generation: 执行代次，旧 worker 的迟到返回不得终结新代次。
        deadline_at: 总执行截止时间，从首次领取开始计时，恢复不重置。
        first_claimed_at: 首次领取时间；排队时间单独由 enqueued_at 记录。
        stop_reason: 预算或时限停止原因（例如 budget_exhausted、deadline）。
    """

    __tablename__ = "question_metadata_runs"
    __table_args__ = (
        UniqueConstraint(
            "idempotency_key", name="uq_question_metadata_runs_idempotency_key"
        ),
        CheckConstraint(
            in_values_clause("status", RUN_STATUSES),
            name="ck_question_metadata_runs_status",
        ),
        CheckConstraint(
            in_values_clause("course_scope", TAXONOMY_COURSE_SCOPES),
            name="ck_question_metadata_runs_course_scope",
        ),
        CheckConstraint("generation >= 0", name="ck_question_metadata_runs_generation"),
        Index("idx_question_metadata_runs_question", "question_id", "created_at"),
        Index(
            "idx_question_metadata_runs_status", "status", "lease_expires_at"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    question_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("questions.id", ondelete="CASCADE"),
        nullable=False,
    )
    trace_id: Mapped[str | None] = mapped_column(
        String(32), nullable=True, default=get_trace_id
    )
    question_version: Mapped[int] = mapped_column(Integer, nullable=False)
    course_scope: Mapped[str] = mapped_column(String(32), nullable=False)
    input_snapshot: Mapped[dict] = mapped_column(JSONB, nullable=False)
    input_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    config_snapshot: Mapped[dict] = mapped_column(JSONB, nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="queued", server_default=text("'queued'")
    )
    generation: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    requested_by: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    lease_owner: Mapped[str | None] = mapped_column(String(128))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deadline_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    enqueued_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    first_claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_code: Mapped[str | None] = mapped_column(String(64))
    error_message: Mapped[str | None] = mapped_column(Text)
    stop_reason: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class QuestionMetadataAssessment(Base):
    """不可变的元数据分析结果或人工修订结果。

    模型分析结果必须挂在一次 run 上；人工修订与迁移期 legacy 记录允许没有
    run。修订通过 parent_assessment_id 形成链，旧记录不被覆盖。

    字段说明:
        source: model／manual／legacy；legacy 表示迁移前的旧自由字段，
            未经目录映射与规则核验，calibration_status 保持为空。
        question_version/input_hash: 产出该结果时的题目版本与输入摘要，供
            失效与并发应用比较。
        knowledge_result: 标准 ID、类别、角色、小问范围与证据的固定结构。
        difficulty_result: 八维等级或 uncertain、证据与不确定项；模型不提供
            最终总分。
        difficulty_total_score/final_score/label: 后端计算结果（Decimal
            汇总、ROUND_HALF_UP 整数投影、已校准规则下的展示标签）。未校准
            或存在 uncertain 时 label 为空。
        computed_result: 计分过程、舍入方式与汇总状态等结构化补充。
        evidence: 输入片段、附图区域与步骤引用等证据集合。
        issues: 稳定问题类型、严重度、涉及字段与建议动作。
        review_result: 定向复核的范围、接受或修正项与遗留冲突。
        model_snapshot: 本次分析使用的模型与服务商版本信息。
        taxonomy_version_id/rubric_version_id: 目录与评分规则版本引用。
        legacy_reference_id: 迁移前指向的评估 UUID（当时无法验证），只作历史
            保留，不代表已有评估。
    """

    __tablename__ = "question_metadata_assessments"
    __table_args__ = (
        CheckConstraint(
            in_values_clause("source", ASSESSMENT_SOURCES),
            name="ck_question_metadata_assessments_source",
        ),
        CheckConstraint(
            "source <> 'model' OR run_id IS NOT NULL",
            name="ck_question_metadata_assessments_model_run",
        ),
        CheckConstraint(
            "source <> 'legacy' OR run_id IS NULL",
            name="ck_question_metadata_assessments_legacy_run",
        ),
        CheckConstraint(
            "calibration_status IS NULL OR "
            + in_values_clause("calibration_status", CALIBRATION_STATUSES),
            name="ck_question_metadata_assessments_calibration_status",
        ),
        Index(
            "idx_question_metadata_assessments_question",
            "question_id",
            "created_at",
        ),
        Index("idx_question_metadata_assessments_run", "run_id"),
        Index("idx_question_metadata_assessments_parent", "parent_assessment_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    question_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("questions.id", ondelete="CASCADE"),
        nullable=False,
    )
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("question_metadata_runs.id", ondelete="CASCADE"),
    )
    parent_assessment_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey(
            "question_metadata_assessments.id",
            ondelete="SET NULL",
            name="fk_question_metadata_assessments_parent",
        ),
    )
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    question_version: Mapped[int | None] = mapped_column(Integer)
    input_hash: Mapped[str | None] = mapped_column(String(64))
    knowledge_result: Mapped[dict | None] = mapped_column(JSONB)
    difficulty_result: Mapped[dict | None] = mapped_column(JSONB)
    difficulty_total_score: Mapped[Decimal | None] = mapped_column(Numeric(8, 4))
    difficulty_final_score: Mapped[int | None] = mapped_column(Integer)
    difficulty_label: Mapped[str | None] = mapped_column(String(64))
    computed_result: Mapped[dict | None] = mapped_column(JSONB)
    evidence: Mapped[dict | None] = mapped_column(JSONB)
    issues: Mapped[list | None] = mapped_column(JSONB)
    review_result: Mapped[dict | None] = mapped_column(JSONB)
    model_snapshot: Mapped[dict | None] = mapped_column(JSONB)
    taxonomy_version_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("metadata_taxonomy_versions.id", ondelete="RESTRICT"),
    )
    taxonomy_content_hash: Mapped[str | None] = mapped_column(String(64))
    rubric_version_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("difficulty_rubrics.id", ondelete="RESTRICT"),
    )
    rubric_content_hash: Mapped[str | None] = mapped_column(String(64))
    calibration_status: Mapped[str | None] = mapped_column(String(24))
    legacy_reference_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    created_by: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class QuestionMetadataDecision(Base):
    """知识／难度各自的人工确认、替换或跳过决策（审计留痕）。

    字段说明:
        dimension/action: knowledge 或 difficulty；confirm、replace 或 skip。
        assessment_id: 本决策引用或产生的评估；skip 允许为空。
        question_version: 决策时的题目版本，用于并发比较与递增依据。
        reason: 替换必须给出理由；确认与跳过可选。
        修正后的内容本身写在 source=manual 的新评估里，本表只记录决策事实。
    """

    __tablename__ = "question_metadata_decisions"
    __table_args__ = (
        CheckConstraint(
            in_values_clause("dimension", DECISION_DIMENSIONS),
            name="ck_question_metadata_decisions_dimension",
        ),
        CheckConstraint(
            in_values_clause("action", DECISION_ACTIONS),
            name="ck_question_metadata_decisions_action",
        ),
        CheckConstraint(
            "action <> 'replace' OR (reason IS NOT NULL AND btrim(reason) <> '')",
            name="ck_question_metadata_decisions_replace_reason",
        ),
        Index(
            "idx_question_metadata_decisions_question",
            "question_id",
            "dimension",
            "created_at",
        ),
        Index("idx_question_metadata_decisions_assessment", "assessment_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    question_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("questions.id", ondelete="CASCADE"),
        nullable=False,
    )
    dimension: Mapped[str] = mapped_column(String(16), nullable=False)
    action: Mapped[str] = mapped_column(String(16), nullable=False)
    assessment_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("question_metadata_assessments.id", ondelete="SET NULL"),
    )
    operator_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    reason: Mapped[str | None] = mapped_column(Text)
    question_version: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class MetadataCallReservation(Base):
    """一次出站模型调用的持久预约，防止重投重复消耗调用预算。

    字段说明:
        call_no: 同一 run 内全任务唯一的调用序号，从 1 开始。
        kind: analyze（首轮分析）、repair（结构修复）或 review（语义复核）。
        generation: 预约时的执行代次，迟到 worker 的结算只在同代次生效。
        status: 只有确认未出站才可 released；已出站或结果不明按 consumed／
            unknown 保守占用预算。租约到期不追回已发生用量。
    """

    __tablename__ = "metadata_call_reservations"
    __table_args__ = (
        UniqueConstraint(
            "run_id", "call_no", name="uq_metadata_call_reservations_run_call_no"
        ),
        CheckConstraint(
            in_values_clause("kind", RESERVATION_KINDS),
            name="ck_metadata_call_reservations_kind",
        ),
        CheckConstraint(
            in_values_clause("status", RESERVATION_STATUSES),
            name="ck_metadata_call_reservations_status",
        ),
        CheckConstraint("call_no >= 1", name="ck_metadata_call_reservations_call_no"),
        CheckConstraint(
            "generation >= 0", name="ck_metadata_call_reservations_generation"
        ),
        Index("idx_metadata_call_reservations_run", "run_id", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    run_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("question_metadata_runs.id", ondelete="CASCADE"),
        nullable=False,
    )
    call_no: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    generation: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="reserved", server_default=text("'reserved'")
    )
    reserved_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    settled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
