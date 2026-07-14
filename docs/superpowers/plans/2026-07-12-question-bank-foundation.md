# Shared Question Bank Foundation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the tenant-scoped draft-era schema with the shared question-bank foundation, immutable file assets, audit records, review policy, and versioned model configuration.

**Architecture:** Alembic performs a one-way schema cutover from revision `0017` because the old data has already been backed up and cleared. SQLAlchemy models expose shared global assets without `tenant_id`; authentication remains user-based and adds an administrator role claim for privileged operations. Configuration secrets are encrypted at rest, never returned by APIs, and embedding bindings become active only through explicit test and rebuild state transitions.

**Tech Stack:** FastAPI, SQLAlchemy 2, Alembic, PostgreSQL 16, pgvector, Pydantic 2, pytest.

---

## File Map

- Create `backend/alembic/versions/0018_shared_question_bank_foundation.py`: one-way schema cutover, pgvector extension, tables, enums, constraints, and indexes.
- Rewrite `backend/app/models/file.py`, `backend/app/models/import_batch.py`, `backend/app/models/question.py`: retained tables under the new shared model.
- Create focused model files under `backend/app/models/`: `paper.py`, `import_job.py`, `processing_artifact.py`, `question_candidate.py`, `paper_question.py`, `question_embedding.py`, `audit_event.py`, `review_policy.py`, `model_provider.py`, `model_binding.py`, `embedding_rebuild_job.py`.
- Modify `backend/app/models/__init__.py`: register only retained and new active models.
- Modify `backend/app/api/dependencies.py`: keep user identity, remove tenant identity, add role and administrator guard.
- Create `backend/app/services/audit.py`: append-only audit event writer and bounded text diff helper.
- Create `backend/app/services/secrets.py`: encrypt/decrypt provider keys and generate masks.
- Create `backend/app/schemas/settings.py`, `backend/app/services/settings/`, `backend/app/api/settings.py`: review-policy and model-setting APIs.
- Modify `backend/app/main.py`: replace old routers with the first new settings router while preserving health/error middleware.
- Create `backend/tests/test_shared_models.py`, `backend/tests/test_settings_api.py`, `backend/tests/test_audit_service.py`, `backend/tests/test_security_shared_bank.py`.

### Task 1: Add pgvector dependency and migration contract

**Files:**
- Modify: `backend/requirements.txt`
- Modify: `.github/workflows/ci.yml`
- Create: `backend/tests/test_migration_0018_contract.py`
- Create: `backend/alembic/versions/0018_shared_question_bank_foundation.py`

- [ ] **Step 1: Write the failing migration contract test**

```python
def test_0018_declares_one_way_shared_bank_cutover():
    migration = Path("alembic/versions/0018_shared_question_bank_foundation.py").read_text()
    assert 'revision = "0018_shared_bank_foundation"' in migration
    assert 'down_revision = "0017_fix_zjw_render_hash"' in migration
    assert 'CREATE EXTENSION IF NOT EXISTS vector' in migration
    assert 'op.drop_table("processing_tasks")' in migration
    assert 'op.create_table("papers"' in migration
    assert 'tenant_id' not in migration.split('op.create_table("papers"', 1)[1].split(')', 1)[0]
```

- [ ] **Step 2: Run the test and verify failure**

Run: `cd backend && python -m pytest tests/test_migration_0018_contract.py -v`

Expected: FAIL because the migration does not exist. The database contract fixture must connect to the configured PostgreSQL admin database, create a uniquely named temporary database, run Alembic from `0001` to `head`, and drop the temporary database in `finally`. It may skip only when PostgreSQL is completely unreachable; a reachable server without pgvector must fail.

- [ ] **Step 3: Add pgvector and the complete one-way migration**

Add direct dependencies `pgvector>=0.3.6` and `cryptography>=42.0.0` to `backend/requirements.txt`. Change the backend CI PostgreSQL service to `pgvector/pgvector:pg16` so the migration contract runs without extra environment variables. In revision `0018_shared_bank_foundation`, execute `CREATE EXTENSION IF NOT EXISTS vector`, drop foreign keys and all draft/refresh tables, rebuild retained tables without `tenant_id`, and create every table, enum, foreign key, CHECK, partial unique index, full-text index, and HNSW index listed in design sections 5.11–5.13. Use this exact vector declaration and ownership constraint:

```python
sa.Column("embedding", Vector(1024), nullable=False),
sa.CheckConstraint(
    "(question_id IS NOT NULL) <> (candidate_id IS NOT NULL)",
    name="ck_question_embeddings_exactly_one_owner",
),
```

Create `questions.question_number` as `sa.BigInteger(), sa.Identity(), nullable=False, unique=True`; create partial uniqueness for paper source identities and one-running-job-per-paper; use the deletion matrix from design section 5.12 verbatim. Make `downgrade()` raise `NotImplementedError("Shared question-bank cutover is irreversible")`.

- [ ] **Step 4: Run migration validation**

Run: `cd backend && python -m pytest tests/test_migration_0018_contract.py -v && alembic upgrade head`

Expected: the test creates and drops its own isolated database, performs a full `0001 → head` migration, and passes without skips; the separate Alembic gate also succeeds against the CI `questionbank` database.

- [ ] **Step 5: Commit**

```bash
git add backend/requirements.txt backend/alembic/versions/0018_shared_question_bank_foundation.py backend/tests/test_migration_0018_contract.py .github/workflows/ci.yml docs/superpowers/plans/2026-07-12-question-bank-foundation.md
git commit -m "数据库：切换共享题库基础结构"
```

### Task 2: Replace retained models and register new entities

**Files:**
- Rewrite: `backend/app/models/file.py`
- Rewrite: `backend/app/models/import_batch.py`
- Rewrite: `backend/app/models/question.py`
- Create: `backend/app/models/paper.py`
- Create: `backend/app/models/import_job.py`
- Create: `backend/app/models/processing_artifact.py`
- Create: `backend/app/models/question_candidate.py`
- Create: `backend/app/models/paper_question.py`
- Create: `backend/app/models/question_embedding.py`
- Create: `backend/app/models/audit_event.py`
- Create: `backend/app/models/review_policy.py`
- Create: `backend/app/models/model_provider.py`
- Create: `backend/app/models/model_binding.py`
- Create: `backend/app/models/embedding_rebuild_job.py`
- Rewrite: `backend/app/models/__init__.py`
- Modify: `backend/alembic/env.py`
- Rewrite: `backend/app/main.py`
- Test: `backend/tests/test_shared_models.py`
- Create: `backend/tests/test_runtime_integration.py`

> **提前切换说明：** Task 2 重写活动模型注册后，Alembic 环境和应用入口若继续显式导入旧 draft/processing/ZJW 模型与路由，会使正常迁移和 `import app.main` 立即失败。因此本任务同步把 Alembic metadata 注册切到活动 `app.models`，并临时只保留应用基础、全局错误处理、中间件和健康检查；新 API 仍由后续任务实现，旧文件留待 Task 7/后端 Task 13 物理删除。

- [ ] **Step 1: Write failing ORM constraint tests**

```python
@pytest.mark.asyncio
async def test_question_numbers_are_table_local_identity(db_session):
    first = Question(subject="math", question_type=QuestionType.choice, stem_text="A", quality_status=QuestionQuality.active)
    second = Question(subject="math", question_type=QuestionType.choice, stem_text="B", quality_status=QuestionQuality.active)
    db_session.add_all([first, second])
    await db_session.flush()
    assert second.question_number == first.question_number + 1

@pytest.mark.asyncio
async def test_candidate_source_order_is_unique_per_job(db_session, import_job):
    db_session.add_all([
        QuestionCandidate(import_job_id=import_job.id, source_order=1, stem_text="A", status=CandidateStatus.processing),
        QuestionCandidate(import_job_id=import_job.id, source_order=1, stem_text="B", status=CandidateStatus.processing),
    ])
    with pytest.raises(IntegrityError):
        await db_session.flush()
```

- [ ] **Step 2: Run tests and verify failure**

Run: `cd backend && python -m pytest tests/test_shared_models.py -v`

Expected: FAIL on missing models/enums.

- [ ] **Step 3: Implement exact ORM models**

Define enums exactly as design section 5.13. Keep content structures as JSONB and source-location evidence as JSONB. Use `Mapped[uuid.UUID]`, timezone-aware timestamps, explicit `ondelete`, and these stable status names:

```python
class QuestionQuality(str, enum.Enum):
    active = "active"
    provisional = "provisional"

class CandidateStatus(str, enum.Enum):
    processing = "processing"
    review_required = "review_required"
    duplicate = "duplicate"
    approved = "approved"
    rejected = "rejected"
    superseded = "superseded"
```

`File` contains only immutable asset metadata. `Paper` owns source identity and structured exam metadata. `QuestionCandidate` references only `import_job_id`. `PaperQuestion` contains `paper_id`, `question_id`, optional `candidate_id`, `source_order`, `question_no`, and source evidence. `QuestionEmbedding` uses `Vector(1024)`. Remove every import/export of old draft, processing-task, and ZJW models from `models/__init__.py`.

All PostgreSQL enums use dialect `ENUM(..., create_type=False)` because Alembic owns enum type lifecycle. Editable asset entities configure SQLAlchemy optimistic locking and `updated_at` updates; `ReviewPolicy.version` remains an immutable business configuration version supplied explicitly by future services and is never mapper-incremented. The two paper-to-job foreign keys use named `use_alter` constraints so metadata DDL has no unresolved cycle. Alembic imports only `app.models`, while `app.main` registers no legacy business routers during the one-way cutover.

- [ ] **Step 4: Run model tests**

Run: `cd backend && python -m pytest tests/test_shared_models.py -v`

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/app/models backend/tests/test_shared_models.py
git commit -m "模型：建立共享试卷与题目资产"
```

### Task 3: Change identity to user plus role

**Files:**
- Modify: `backend/app/api/dependencies.py`
- Modify: `backend/app/utils/security.py`
- Test: `backend/tests/test_api_auth.py`
- Create: `backend/tests/test_security_shared_bank.py`

- [ ] **Step 1: Write failing role tests**

```python
def test_identity_has_no_tenant_and_parses_role(monkeypatch):
    monkeypatch.setattr("app.api.dependencies.decode_jwt_token", lambda _: {"user_id": str(USER_ID), "role": "admin"})
    identity = asyncio.run(get_current_identity(_request("Bearer token")))
    assert identity.user_id == USER_ID
    assert identity.role == UserRole.admin
    assert not hasattr(identity, "tenant_id")

def test_require_admin_rejects_regular_user():
    with pytest.raises(BusinessError) as exc:
        require_admin(Identity(user_id=USER_ID, role=UserRole.user))
    assert exc.value.code == ErrorCode.PERMISSION_DENIED
```

- [ ] **Step 2: Run tests and verify failure**

Run: `cd backend && python -m pytest tests/test_api_auth.py tests/test_security_shared_bank.py -v`

Expected: FAIL because identity still requires `tenant_id` and has no role.

- [ ] **Step 3: Implement shared identity and administrator guard**

```python
class UserRole(str, enum.Enum):
    admin = "admin"
    user = "user"

@dataclass(frozen=True)
class Identity:
    user_id: uuid.UUID
    role: UserRole

def require_admin(identity: Identity = Depends(get_current_identity)) -> Identity:
    if identity.role is not UserRole.admin:
        raise BusinessError(ErrorCode.PERMISSION_DENIED, "Administrator permission required")
    return identity
```

Test bypass returns a deterministic admin identity. JWT decoding requires `user_id` and defaults missing legacy `role` to `user`; it never reads `tenant_id` for authorization.

- [ ] **Step 4: Run auth tests**

Run: `cd backend && python -m pytest tests/test_api_auth.py tests/test_security_shared_bank.py -v`

Expected: PASS, including anonymous 401 and normal-user 403 cases.

- [ ] **Step 5: Commit**

```bash
git add backend/app/api/dependencies.py backend/app/utils/security.py backend/tests/test_api_auth.py backend/tests/test_security_shared_bank.py
git commit -m "权限：切换共享题库用户角色模型"
```

### Task 4: Add append-only audit service

**Files:**
- Create: `backend/app/services/audit.py`
- Test: `backend/tests/test_audit_service.py`

- [ ] **Step 1: Write failing bounded-diff tests**

```python
def test_build_changes_keeps_only_changed_fields_and_hashes_long_text():
    changes = build_changes({"title": "旧", "stem": "a" * 5000}, {"title": "新", "stem": "b" * 5000})
    assert changes["title"] == {"old": "旧", "new": "新"}
    assert len(changes["stem"]["old"]["preview"]) <= 1000
    assert changes["stem"]["old"]["sha256"]

@pytest.mark.asyncio
async def test_append_audit_event_never_updates_existing_rows(db_session):
    event = await append_audit_event(db_session, entity_type="paper", entity_id=uuid.uuid4(), action="paper.updated", actor=ADMIN, changes={})
    assert event.id is not None
```

- [ ] **Step 2: Run tests and verify failure**

Run: `cd backend && python -m pytest tests/test_audit_service.py -v`

Expected: FAIL on missing service.

- [ ] **Step 3: Implement the audit writer**

Expose `build_changes(...)` and `append_audit_event(...)`. Truncate only long text values, retain SHA-256, never accept file bytes, embeddings, or API keys, and store optional job/candidate/question/paper IDs as context JSON rather than foreign keys. Do not create update/delete helpers for `AuditEvent`.

- [ ] **Step 4: Run audit tests**

Run: `cd backend && python -m pytest tests/test_audit_service.py -v`

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/app/services/audit.py backend/tests/test_audit_service.py
git commit -m "审计：增加追加式业务事件记录"
```

### Task 5: Add review policy settings API

**Files:**
- Create: `backend/app/schemas/settings.py`
- Create: `backend/app/services/settings/review_policy.py`
- Create: `backend/app/services/settings/__init__.py`
- Create: `backend/app/api/settings.py`
- Modify: `backend/app/main.py`
- Test: `backend/tests/test_settings_api.py`

- [ ] **Step 1: Write failing policy API tests**

```python
@pytest.mark.asyncio
async def test_admin_creates_new_review_policy_version(admin_client):
    response = await admin_client.put("/api/v1/settings/review-policy", json={
        "version": 1,
        "auto_approve_enabled": True,
        "auto_approve_min_confidence": 0.97,
        "provisional_min_confidence": 0.85,
        "random_sample_rate": 0.02,
        "similar_candidate_threshold": 0.92,
        "auto_duplicate_threshold": 0.98,
    })
    assert response.status_code == 200
    assert response.json()["version"] == 2

@pytest.mark.asyncio
async def test_regular_user_cannot_read_review_policy(user_client):
    assert (await user_client.get("/api/v1/settings/review-policy")).status_code == 403
```

- [ ] **Step 2: Run tests and verify failure**

Run: `cd backend && python -m pytest tests/test_settings_api.py -k review_policy -v`

Expected: FAIL with 404.

- [ ] **Step 3: Implement versioned global policy**

Validate `auto_approve_min_confidence > provisional_min_confidence` and `auto_duplicate_threshold > similar_candidate_threshold`. Saving creates a new immutable row and retires the former current row in one transaction; restoring defaults calls the same version-creation path. Register `settings.router` in `main.py`.

- [ ] **Step 4: Run policy tests**

Run: `cd backend && python -m pytest tests/test_settings_api.py -k review_policy -v`

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/app/schemas/settings.py backend/app/services/settings backend/app/api/settings.py backend/app/main.py backend/tests/test_settings_api.py
git commit -m "设置：增加全局审核策略版本"
```

### Task 6: Add secure provider and binding configuration

**Files:**
- Modify: `backend/app/config.py`
- Create: `backend/app/services/secrets.py`
- Create: `backend/app/services/settings/model_providers.py`
- Create: `backend/app/services/settings/model_bindings.py`
- Modify: `backend/app/schemas/settings.py`
- Modify: `backend/app/api/settings.py`
- Test: `backend/tests/test_settings_api.py`
- Modify: `backend/tests/test_security.py`

- [ ] **Step 1: Write failing secret and model API tests**

```python
def test_provider_response_never_contains_api_key(provider_response):
    serialized = provider_response.model_dump_json()
    assert "api_key" not in serialized
    assert provider_response.key_mask == "****1234"

@pytest.mark.asyncio
async def test_embedding_draft_requires_1024_float(admin_client, provider_id):
    response = await admin_client.post("/api/v1/settings/model-bindings/question-embedding/drafts", json={
        "provider_id": str(provider_id), "model_name": "Qwen/Qwen3-Embedding-8B",
        "parameters": {"dimension": 768, "encoding_format": "float"},
    })
    assert response.status_code == 422
```

- [ ] **Step 2: Run tests and verify failure**

Run: `cd backend && python -m pytest tests/test_settings_api.py tests/test_security.py -k 'provider or embedding or secret' -v`

Expected: FAIL on missing endpoints/services.

- [ ] **Step 3: Implement provider and immutable binding versions**

Add required `MODEL_SECRET_ENCRYPTION_KEY` without a weak default. `secrets.py` uses `cryptography.fernet.Fernet` to encrypt/decrypt values and masks only the last four characters. Provider create/patch accepts `api_key`; responses expose only `has_api_key` and `key_mask`. Empty replacement keeps the old key; explicit replacement runs through a separate request flag. Binding drafts support only purpose `question_embedding` in this release and validate model, `dimension=1024`, `encoding_format="float"`, timeout, retry, batch-size, concurrency, and vector-text version. All settings routes use `require_admin` and write audit events.

Task 6A 安全加固约束：

- Provider URL 仅允许 HTTPS 公网目标；每次连接前重新解析全部 A/AAAA，任一地址非公网即拒绝。
- 实际 TCP 连接固定到本次校验通过的 IP，HTTP Host 与 TLS SNI 保留原域名；禁止 redirect，避免 DNS 重绑定绕过。
- DNS 解析、目标验证与外部 streaming 响应共享同一个整次请求 deadline；响应限制为 1 MiB，并同时设置 connect/read/write/pool timeout。
- 外部 HTTP 前结束数据库读事务；响应后短事务 `FOR UPDATE` 并复核 provider version，冲突返回 409。
- PATCH/test/disable/delete 必须携带 version；密钥支持 current key 加密、previous keys 解密，并在下一次写入时重加密。
- 审计、业务错误与外部响应处理不得记录 Authorization、API Key 或 Fernet key。

- [ ] **Step 4: Run settings and security tests**

Run: `cd backend && python -m pytest tests/test_settings_api.py tests/test_security.py -v`

Expected: PASS; logs and JSON never contain the test secret.

- [ ] **Step 5: Commit**

```bash
git add backend/app/config.py backend/app/services/secrets.py backend/app/services/settings backend/app/schemas/settings.py backend/app/api/settings.py backend/tests/test_settings_api.py backend/tests/test_security.py
git commit -m "设置：增加安全模型服务配置"
```

### Task 7: Remove obsolete model-era code from discovery and lint surface

**Files:**
- Delete: `backend/app/models/question_draft.py`
- Delete: `backend/app/models/processing_task.py`
- Delete: `backend/app/models/zjw_import_url_input.py`
- Delete: `backend/app/models/zjw_paper_render.py`
- Delete: `backend/app/models/zjw_question_draft_link.py`
- Delete: `backend/app/models/zjw_source_paper.py`
- Delete: `backend/app/models/zjw_source_question.py`
- Delete: `backend/app/models/zjw_split_run.py`
- Delete: `backend/app/models/parsed_page.py`
- Delete: `backend/app/models/ocr_block.py`
- Delete: `backend/app/models/question_metadata_suggestion.py`
- Delete: `backend/app/models/question_ingestion_issue.py`
- Delete: `backend/app/models/question_lineage.py`
- Delete: `backend/app/models/llm_call_log.py`
- Delete: `backend/app/models/topic.py`
- Delete: `backend/tests/test_zjw_models.py`
- Modify: `backend/app/tasks/celery_app.py`
- Modify: `backend/tests/conftest.py`
- Modify: `backend/tests/test_runtime_integration.py`
- Modify: `backend/tests/test_shared_models.py`
- Modify: `docs/superpowers/plans/2026-07-12-question-bank-foundation.md`

- [ ] **Step 1: Add an active-model import smoke test**

```python
def test_active_models_import_without_legacy_tables():
    assert "question_drafts" not in Base.metadata.tables
    assert "processing_tasks" not in Base.metadata.tables
    assert "zjw_source_papers" not in Base.metadata.tables
    assert "papers" in Base.metadata.tables
    assert "question_candidates" in Base.metadata.tables
```

- [ ] **Step 2: Run smoke test and verify failure**

Run: `cd backend && python -m pytest tests/test_shared_models.py::test_active_models_import_without_legacy_tables -v`

Expected: FAIL while legacy models are still registered.

- [ ] **Step 3: Delete legacy model files and rebuild fixtures**

Remove legacy model imports and obsolete `seed_file` / `seed_drafts` helpers from `conftest.py`; retain the Alembic-initialized test database, shared session/client fixtures, and `Identity(user_id=USER_ID, role=UserRole.admin)`. Delete `test_zjw_models.py`, which only verifies removed models; leave other legacy backend tests for backend Task 13.

Disable the active Celery entry points for the removed processing model: keep `parse_tasks.py` for Task 8 to rewrite, but remove it from `celery_app.conf.include` and remove the `worker_ready` recovery hook that imports `task_recovery_service`. Task 7 does not register replacement tasks.

- [ ] **Step 4: Run foundation gate**

Run: `cd backend && ruff check app/ && python -m pytest tests/test_migration_0018_contract.py tests/test_shared_models.py tests/test_api_auth.py tests/test_audit_service.py tests/test_settings_api.py tests/test_security.py`

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add -A backend/app/models backend/tests/conftest.py backend/tests/test_shared_models.py
git commit -m "清理：移除旧草稿与刷新模型"
```
