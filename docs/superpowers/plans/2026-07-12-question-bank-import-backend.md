# Question Bank Import Backend Implementation Plan

## 执行状态（2026-07-14）

- 后端 Task 1–13 已完成并按独立边界提交。
- 一次性切换已完成，旧草稿、文件、刷新和兼容运行时已删除。
- 最终门禁：`ruff check app/`、`670 passed`、`alembic upgrade head`。
- 真实联调补齐本地 PDF 自动派发和试卷标准 PDF 下载，记录见 `docs/reports/集成测试记录.md`。

> **For agentic workers:** 本计划继续使用 Superpowers，但剩余任务必须同时遵守 `docs/superpowers/plans/2026-07-14-question-bank-v1-execution-rules.md`。不再为每个 Task 固定创建 fresh implementer、规格 reviewer 和质量 reviewer；按里程碑复用实现上下文并合并审查。Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build the one-way backend pipeline from file or Zujuan URLs through immutable PDF, MinerU Markdown, rule splitting, embedding deduplication, quality routing, review, resource APIs, reprocessing, and protected deletion.

**Architecture:** `import_batches` records immutable submissions and discovery progress; each concrete paper gets an `import_job` whose stage task is idempotent and whose artifacts are explicit file relations. Candidate creation, embedding, duplicate resolution, formal-question creation, and `paper_questions` replacement happen through focused services with audit events. Reprocessing creates a new job and switches `papers.current_result_job_id` only after complete success.

**Tech Stack:** FastAPI, SQLAlchemy, Celery, Redis, httpx, MinerU, pgvector, pytest.

---

## File Map

- Create `backend/app/schemas/imports.py`, `papers.py`, `candidates.py`, and rewrite `questions.py`.
- Create `backend/app/services/imports/`: submission, discovery, paper identity, stage state, artifacts, orchestration, cancellation, reprocessing, deletion.
- Reuse and narrow `backend/app/services/zjw/collector.py`, `paper_renderer.py`, `url_rules.py`; delete all refresh/version/draft builders.
- Create `backend/app/services/questions/`: normalization, fingerprinting, embedding client, vector repository, duplicate matcher, quality router, publishing, review, queries, deletion.
- Replace `backend/app/tasks/parse_tasks.py` and `backend/app/tasks/import_pipeline/` with job-stage tasks.
- Create new route modules `backend/app/api/imports.py`, `papers.py`, `reviews.py`; rewrite `questions.py`; delete `drafts.py`, `tasks.py`, `zjw.py`.
- Create targeted tests named in each task and replace obsolete draft/refresh tests after equivalent new-contract coverage exists.

### Task 1: Implement immutable file and local PDF submission

**Files:**
- Create: `backend/app/schemas/imports.py`
- Create: `backend/app/services/imports/files.py`
- Create: `backend/app/services/imports/submission.py`
- Create: `backend/app/api/imports.py`
- Modify: `backend/app/main.py`
- Test: `backend/tests/test_import_file_api.py`

- [ ] **Step 1: Write failing upload and duplicate tests**

```python
@pytest.mark.asyncio
async def test_pdf_upload_creates_batch_paper_job_and_standard_file(client, pdf_bytes):
    response = await client.post("/api/v1/imports/file", files={"file": ("2026徐汇期末.pdf", pdf_bytes, "application/pdf")})
    assert response.status_code == 202
    assert response.json()["paper_title"] == "2026徐汇期末"
    assert response.json()["job_status"] == "queued"

@pytest.mark.asyncio
async def test_same_local_hash_returns_existing_paper_without_pipeline(client, pdf_bytes):
    first = await upload(client, pdf_bytes)
    second = await upload(client, pdf_bytes)
    assert second.status_code == 200
    assert second.json() == {"duplicate": True, "paper_id": first.json()["paper_id"]}
```

- [ ] **Step 2: Run tests and verify failure**

Run: `cd backend && python -m pytest tests/test_import_file_api.py -v`

Expected: FAIL with 404.

- [ ] **Step 3: Implement safe immutable upload**

Stream bytes with size-before-write enforcement, extension and magic-byte validation, sanitized original filename, SHA-256, and immutable `File`. Accept PDF only. In one transaction create batch, paper, initial job, and standard-PDF artifact; derive `paper_title` by removing only the final `.pdf` suffix. On the local-upload partial unique conflict, delete the just-written unreferenced file and return the existing paper without queueing a job.

- [ ] **Step 4: Run upload tests**

Run: `cd backend && python -m pytest tests/test_import_file_api.py tests/test_security.py -v`

Expected: PASS including traversal, MIME mismatch, and oversized-file cases.

- [ ] **Step 5: Commit**

```bash
git add backend/app/schemas/imports.py backend/app/services/imports backend/app/api/imports.py backend/app/main.py backend/tests/test_import_file_api.py backend/tests/test_security.py
git commit -m "导入：建立不可变 PDF 上传入口"
```

### Task 2: Implement mixed Zujuan URL discovery with automatic pagination

**Files:**
- Modify: `backend/app/services/zjw/url_rules.py`
- Modify: `backend/app/services/zjw/collector.py`
- Create: `backend/app/services/imports/zjw_discovery.py`
- Modify: `backend/app/services/imports/submission.py`
- Modify: `backend/app/api/imports.py`
- Test: `backend/tests/test_zjw_discovery.py`
- Test: `backend/tests/test_import_zjw_api.py`

- [ ] **Step 1: Write failing pagination and pause tests**

```python
def test_discovery_follows_real_next_links_and_deduplicates_across_pages(fake_pages):
    result = discover_all(fake_pages.start_url, fetch=fake_pages.fetch, sleep=lambda _: None, random_wait=lambda: 7)
    assert result.detail_urls == [fake_pages.paper_1, fake_pages.paper_2]
    assert result.scanned_pages == 3

def test_three_empty_pages_pause_discovery(empty_pages):
    result = discover_all(empty_pages.start_url, fetch=empty_pages.fetch, sleep=lambda _: None)
    assert result.status == DiscoveryStatus.paused
    assert result.pause_reason == "consecutive_empty_pages"
```

- [ ] **Step 2: Run tests and verify failure**

Run: `cd backend && python -m pytest tests/test_zjw_discovery.py tests/test_import_zjw_api.py -v`

Expected: FAIL on missing discovery service.

- [ ] **Step 3: Implement serialized discovery**

Classify each submitted line as detail/list/duplicate/invalid. Persist the original lines and options unchanged in `input_payload`. Follow parsed real next links; wait randomly 5–10 seconds between list pages; stop at no-next-link; pause on three empty pages, repeated page fingerprint, captcha, expired login, or access restriction; hard-stop at 1000 pages or 20000 papers. For each detail URL, canonicalize it and atomically create either a new paper+job or a `skipped_duplicate` job pointing at the existing paper.

Use `import_batches.pending` as the durable dispatch intent. API dispatch failures remain HTTP 202 and are recovered by the single `reconcile_discovery_batches` task, triggered by Celery beat and worker startup. Workers atomically claim pending or expired-running batches with a UUID run token and expiring lease; every progress and terminal update must match that token. The shared safe HTTPS client resolves all A/AAAA records on each attempt, rejects any non-public address, pins the validated IP while retaining Host/TLS SNI, disables redirects, and enforces total timeout and response-size limits.

- [ ] **Step 4: Run discovery tests**

Run: `cd backend && python -m pytest tests/test_zjw_discovery.py tests/test_import_zjw_api.py -v`

Expected: PASS with no actual sleep in tests.

- [ ] **Step 5: Commit**

```bash
git add backend/app/services/zjw/url_rules.py backend/app/services/zjw/collector.py backend/app/services/imports backend/app/api/imports.py backend/tests/test_zjw_discovery.py backend/tests/test_import_zjw_api.py
git commit -m "采集：支持组卷网自动翻页与重复跳过"
```

### Task 3: Render standard PDF and persist stage artifacts

**Files:**
- Create: `backend/app/services/imports/artifacts.py`
- Create: `backend/app/services/imports/stages/prepare_pdf.py`
- Create: `backend/app/services/imports/storage_reconciliation.py`
- Create: `backend/app/tasks/storage_tasks.py`
- Modify: `backend/app/services/zjw/paper_renderer.py`
- Modify: `backend/app/tasks/celery_app.py`
- Modify: `scripts/zjw/render-paper.mjs`
- Create: `backend/tests/test_prepare_pdf_stage.py`
- Create: `backend/tests/test_import_storage_reconciliation.py`

- [ ] **Step 1: Write failing stage idempotency test**

```python
def test_prepare_pdf_reuses_same_version_artifact(sync_session, zjw_job, renderer):
    first = prepare_standard_pdf(sync_session, zjw_job.id, renderer=renderer)
    second = prepare_standard_pdf(sync_session, zjw_job.id, renderer=renderer)
    assert second.file_id == first.file_id
    assert renderer.calls == 1
```

- [ ] **Step 2: Run test and verify failure**

Run: `cd backend && python -m pytest tests/test_prepare_pdf_stage.py -v`

Expected: FAIL on missing stage.

- [ ] **Step 3: Implement artifact versioning and PDF stage**

Create artifacts through `get_or_create_artifact(job_id, artifact_type, version)`. Local uploads reuse their standard PDF; Zujuan jobs render collected HTML to a new immutable PDF, calculate hash and page count, update paper immutable source fields only when first created, and emit stage start/success/failure audit events.

安全加固：准备阶段以短事务写入 attempt token、artifact version 和 paper version 后释放行锁；HTTP、HTML 校验和渲染均在事务外执行，发布时重新加锁并仅接受匹配 attempt。HTML 必须在 staging 内通过大小、限制页、登录态和基础试卷结构校验。Python 与 Node 仅通过继承 fd 传输 HTML/PDF，Playwright 禁用 JavaScript 并拦截网络请求；超时或取消清理整个进程组。周期对账仅删除超过宽限期、名称合法且数据库未引用的 final/staging 文件。

- [ ] **Step 4: Run stage tests**

Run: `cd backend && python -m pytest tests/test_prepare_pdf_stage.py -v`

Expected: PASS.

Run: `cd backend && python -m pytest tests/test_zjw_paper_renderer.py tests/test_import_storage_reconciliation.py -v`

Expected: PASS，覆盖恶意 HTML 断网、进程组清理、FD 同 inode 发布和硬崩孤儿引用保护。

- [ ] **Step 5: Commit**

```bash
git add backend/app/services/imports/artifacts.py backend/app/services/imports/stages backend/app/services/zjw/paper_renderer.py backend/tests/test_prepare_pdf_stage.py
git commit -m "管线：统一生成标准 PDF 产物"
```

### Task 4: Convert PDF to MinerU Markdown with quality gate

**Files:**
- Modify: `backend/app/pipeline/mineru_client.py`
- Create: `backend/app/services/imports/stages/mineru.py`
- Create: `backend/app/services/imports/mineru_quality.py`
- Test: `backend/tests/test_import_mineru_stage.py`

- [ ] **Step 1: Write failing quality and credential tests**

```python
def test_incomplete_mineru_output_fails_before_splitting(sync_session, job, fake_client):
    fake_client.result = MinerUResult(markdown_path=None, content_list_path=None)
    with pytest.raises(ImportStageError) as exc:
        run_mineru(sync_session, job.id, client=fake_client)
    assert exc.value.code == "MINERU_OUTPUT_INCOMPLETE"

@pytest.mark.asyncio
async def test_explicit_empty_token_never_falls_back_to_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("MINERU_TOKEN", "real-secret")
    client = MinerUClient(token="")
    with pytest.raises(MinerUError):
        await client.submit_file(tmp_path / "a.pdf")
```

- [ ] **Step 2: Run tests and verify failure**

Run: `cd backend && python -m pytest tests/test_import_mineru_stage.py tests/test_mineru_client.py -v`

Expected: FAIL on new stage behavior.

- [ ] **Step 3: Implement MinerU stage**

Submit only the standard PDF artifact; persist Markdown and raw JSON as immutable files and artifacts; record external request ID without credentials. Validate non-empty Markdown, page coverage, content-list readability, formula/image references, and no silent truncation. Retry transient HTTP failures only; persistent or quality failures keep the job at `mineru` and prevent candidate creation.

- [ ] **Step 4: Run MinerU tests**

Run: `cd backend && python -m pytest tests/test_import_mineru_stage.py tests/test_mineru_client.py -v`

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/app/pipeline/mineru_client.py backend/app/services/imports/stages/mineru.py backend/app/services/imports/mineru_quality.py backend/tests/test_import_mineru_stage.py backend/tests/test_mineru_client.py
git commit -m "管线：增加 MinerU 产物质量门禁"
```

### Task 5: Rule-split Markdown into stable candidates

**Files:**
- Create: `backend/app/services/questions/normalization.py`
- Create: `backend/app/services/questions/fingerprint.py`
- Create: `backend/app/services/imports/stages/split.py`
- Adapt: `backend/app/services/zjw/paper_rule_splitter.py`
- Test: `backend/tests/test_candidate_split_stage.py`

- [ ] **Step 1: Write failing candidate contract tests**

```python
def test_split_assigns_continuous_source_order_and_preserves_raw_numbers(sync_session, job, markdown):
    candidates = run_split(sync_session, job.id, markdown=markdown)
    assert [item.source_order for item in candidates] == [1, 2, 3]
    assert [item.question_no for item in candidates] == ["1", "1", None]

def test_fingerprint_excludes_answer_solution_and_source():
    assert fingerprint(question(answer="A", paper="甲")) == fingerprint(question(answer="B", paper="乙"))
```

- [ ] **Step 2: Run tests and verify failure**

Run: `cd backend && python -m pytest tests/test_candidate_split_stage.py -v`

Expected: FAIL on missing services.

- [ ] **Step 3: Implement deterministic split persistence**

Normalize type, stem, option ordering, and LaTeX formulas; exclude answer, solution, source, difficulty, and topics from fingerprints. Persist every candidate with continuous one-based `source_order`, raw nullable `question_no`, Markdown offsets, block IDs, page evidence, content, and separate MinerU/split/question quality metrics. Mark hard-gate reasons for overlap, gap, truncation, broken options, references, or incomplete MinerU evidence.

- [ ] **Step 4: Run split tests**

Run: `cd backend && python -m pytest tests/test_candidate_split_stage.py tests/test_zjw_split_strategy.py -v`

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/app/services/questions backend/app/services/imports/stages/split.py backend/app/services/zjw/paper_rule_splitter.py backend/tests/test_candidate_split_stage.py backend/tests/test_zjw_split_strategy.py
git commit -m "切题：生成稳定候选题与质量证据"
```

### Task 6: Generate embeddings and search Top-20

**Files:**
- Create: `backend/app/clients/embedding.py`
- Create: `backend/app/services/questions/embedding_text.py`
- Create: `backend/app/services/questions/embeddings.py`
- Create: `backend/app/services/imports/stages/embed.py`
- Test: `backend/tests/test_embedding_client.py`
- Test: `backend/tests/test_embedding_repository.py`

- [ ] **Step 1: Write failing API and vector tests**

```python
@pytest.mark.asyncio
async def test_siliconflow_request_uses_fixed_shape(httpx_mock):
    vector = await client.embed(["选择题\n题干\nA. ..."])
    request = httpx_mock.get_request()
    payload = json.loads(request.content)
    assert payload["model"] == "Qwen/Qwen3-Embedding-8B"
    assert payload["dimensions"] == 1024
    assert payload["encoding_format"] == "float"
    assert len(vector[0]) == 1024

def test_top_twenty_uses_active_binding_only(sync_session, candidate_embedding):
    matches = find_similar_questions(sync_session, candidate_embedding, limit=20)
    assert len(matches) <= 20
    assert {item.embedding_version for item in matches} == {ACTIVE_VERSION}
```

- [ ] **Step 2: Run tests and verify failure**

Run: `cd backend && python -m pytest tests/test_embedding_client.py tests/test_embedding_repository.py -v`

Expected: FAIL on missing client/repository.

- [ ] **Step 3: Implement embedding client and repository**

Resolve a binding snapshot at job start. Build text only from type, normalized stem, ordered options, and formulas. Reject overlong input before HTTP; batch at most 64 and configured token budget; timeout at 60 seconds; retry transient failures up to three attempts; validate every returned vector length. Save candidate vectors without HNSW lookup ownership ambiguity and query formal vectors with cosine distance, active `embedding_version`, and `LIMIT 20`.

- [ ] **Step 4: Run embedding tests**

Run: `cd backend && python -m pytest tests/test_embedding_client.py tests/test_embedding_repository.py -v`

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/app/clients/embedding.py backend/app/services/questions backend/app/services/imports/stages/embed.py backend/tests/test_embedding_client.py backend/tests/test_embedding_repository.py
git commit -m "向量：接入硅基流动题目 Embedding"
```

### Task 7: Deduplicate and route candidate quality

**Files:**
- Create: `backend/app/services/questions/duplicate_matcher.py`
- Create: `backend/app/services/questions/quality_router.py`
- Create: `backend/app/services/questions/publishing.py`
- Create: `backend/app/services/imports/stages/route.py`
- Test: `backend/tests/test_duplicate_matcher.py`
- Test: `backend/tests/test_quality_router.py`

- [ ] **Step 1: Write failing threshold and conflict tests**

```python
@pytest.mark.parametrize((score, expected), [(0.9199, "new"), (0.92, "similar"), (0.9799, "similar")])
def test_similarity_bands(score, expected):
    assert classify_similarity(score) == expected

def test_high_score_with_answer_conflict_never_auto_merges():
    result = decide_duplicate(candidate(answer="A"), [match(score=.999, answer="B", structural=True)])
    assert result.kind == "must_review"

def test_multiple_exact_targets_never_choose_arbitrarily():
    result = decide_duplicate(candidate(), [match(score=.999, structural=True), match(score=.998, structural=True)])
    assert result.kind == "must_review"
```

- [ ] **Step 2: Run tests and verify failure**

Run: `cd backend && python -m pytest tests/test_duplicate_matcher.py tests/test_quality_router.py -v`

Expected: FAIL on missing matcher/router.

- [ ] **Step 3: Implement structural duplicate decisions and three routes**

Scores below `.92` are new; `.92 <= score < .98` are evidence only; `>= .98` requires exactly one target plus equal type, normalized stem, ordered options, and formulas. Conflicting known answers or multiple targets force review. Duplicate candidates remain complete, point to the formal question, and create `paper_questions`. New candidates with hard gates remain `review_required`; otherwise apply the versioned review policy to create `active` or `provisional` formal questions, copy the embedding, and create the paper relation.

- [ ] **Step 4: Run decision tests**

Run: `cd backend && python -m pytest tests/test_duplicate_matcher.py tests/test_quality_router.py -v`

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/app/services/questions backend/app/services/imports/stages/route.py backend/tests/test_duplicate_matcher.py backend/tests/test_quality_router.py
git commit -m "去重：按结构校验完成质量分流"
```

### Task 8: Replace Celery pipeline with job-stage orchestration

**Files:**
- Rewrite: `backend/app/tasks/parse_tasks.py`
- Rewrite: `backend/app/tasks/celery_app.py`
- Rewrite: `backend/app/tasks/import_pipeline/dispatcher.py`
- Rewrite: `backend/app/tasks/import_pipeline/task_state.py`
- Delete: `backend/app/tasks/import_pipeline/classify_stage.py`
- Delete: `backend/app/tasks/import_pipeline/draft_correction.py`
- Delete: `backend/app/tasks/import_pipeline/compatibility.py`
- Test: `backend/tests/test_import_job_pipeline.py`

- [ ] **Step 1: Write failing lifecycle tests**

```python
def test_pipeline_runs_stages_in_order_and_switches_current_result(sync_session, job, fake_stages):
    dispatch_import_job.run(str(job.id))
    assert fake_stages.calls == ["preparing_pdf", "mineru", "splitting", "embedding", "deduplicating", "routing"]
    assert job.paper.current_result_job_id == job.id

def test_failed_reprocess_keeps_previous_current_result(sync_session, paper, failed_job, previous_job):
    dispatch_import_job.run(str(failed_job.id))
    assert paper.current_result_job_id == previous_job.id
```

- [ ] **Step 2: Run tests and verify failure**

Run: `cd backend && python -m pytest tests/test_import_job_pipeline.py -v`

Expected: FAIL because tasks still use files/processing tasks.

- [ ] **Step 3: Implement idempotent stage dispatcher**

Each Celery entry takes only `job_id`, locks the row, checks cancellation, runs the current stage, persists stage JSON and progress, then queues the next stage after commit. Retrying starts at the failed stage and reuses valid artifacts. Success atomically replaces the paper's current `paper_questions` set and `current_result_job_id`; failure/cancellation never changes the previous successful result.

- [ ] **Step 4: Run pipeline tests**

Run: `cd backend && python -m pytest tests/test_import_job_pipeline.py -v`

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add -A backend/app/tasks backend/tests/test_import_job_pipeline.py
git commit -m "任务：切换按试卷任务驱动的导入管线"
```

### Task 9: Add import control and reprocessing APIs

**Files:**
- Create: `backend/app/services/imports/queries.py`
- Create: `backend/app/services/imports/control.py`
- Create: `backend/app/services/imports/reprocessing.py`
- Modify: `backend/app/api/imports.py`
- Test: `backend/tests/test_import_control_api.py`

- [ ] **Step 1: Write failing API tests**

```python
@pytest.mark.asyncio
async def test_cancel_own_running_job(client, running_import):
    response = await client.post(f"/api/v1/imports/{running_import.id}/cancel")
    assert response.status_code == 202
    assert response.json()["status"] == "cancelled"

@pytest.mark.asyncio
async def test_resplit_requires_admin_and_valid_markdown(user_client, completed_job):
    response = await user_client.post(f"/api/v1/imports/{completed_job.id}/reprocess", json={"mode": "resplit"})
    assert response.status_code == 403
```

- [ ] **Step 2: Run tests and verify failure**

Run: `cd backend && python -m pytest tests/test_import_control_api.py -v`

Expected: FAIL with missing routes.

- [ ] **Step 3: Implement list/detail/cancel/retry/reprocess**

Implement the design API map: `GET /imports`, `GET /imports/{id}`, `POST /imports/{id}/cancel`, `POST /imports/{id}/retry`, and `POST /imports/{id}/reprocess`. Normal users may cancel only their own running work. Administrator `reparse` starts at MinerU from standard PDF; `resplit` requires a selected valid Markdown artifact. Both create a child job with `reprocess_of_job_id`.

- [ ] **Step 4: Run control tests**

Run: `cd backend && python -m pytest tests/test_import_control_api.py -v`

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/app/services/imports backend/app/api/imports.py backend/tests/test_import_control_api.py
git commit -m "导入：增加取消重试与固定重新处理"
```

### Task 10: Add review, paper, and question APIs

**Files:**
- Create: `backend/app/schemas/candidates.py`
- Create: `backend/app/schemas/papers.py`
- Rewrite: `backend/app/schemas/question.py`
- Create: `backend/app/services/questions/review.py`
- Create: `backend/app/services/questions/queries.py`
- Create: `backend/app/services/papers/queries.py`
- Create: `backend/app/services/papers/editing.py`
- Create: `backend/app/api/reviews.py`
- Create: `backend/app/api/papers.py`
- Rewrite: `backend/app/api/questions.py`
- Modify: `backend/app/main.py`
- Test: `backend/tests/test_review_api.py`
- Test: `backend/tests/test_paper_api.py`
- Test: `backend/tests/test_question_api.py`

- [ ] **Step 1: Write failing review and source-query tests**

```python
@pytest.mark.asyncio
async def test_approve_required_candidate_creates_question_and_relation(client, candidate):
    response = await client.post(f"/api/v1/question-candidates/{candidate.id}/approve", json={"version": 1})
    assert response.status_code == 200
    assert response.json()["quality_status"] == "active"

@pytest.mark.asyncio
async def test_question_sources_come_through_paper_relations(client, shared_question):
    response = await client.get(f"/api/v1/questions/{shared_question.id}/papers")
    assert {item["exam_year"] for item in response.json()["items"]} == {2025, 2026}
```

- [ ] **Step 2: Run tests and verify failure**

Run: `cd backend && python -m pytest tests/test_review_api.py tests/test_paper_api.py tests/test_question_api.py -v`

Expected: FAIL on missing routes.

- [ ] **Step 3: Implement the complete resource contracts**

Implement design sections 15–17 exactly: review queue/context/edit/approve/link-duplicate/reject; paper list/detail/edit/questions/history/audit; question list/detail/edit/papers/duplicate-candidates/similar/audit. Optimistic writes require `version`. Search question numbers as secondary identifiers and source filters through `paper_questions -> papers`. Choice options are mandatory; answers and solutions are nullable. Responses return technical enums but never preformatted mixed-language labels.

- [ ] **Step 4: Run API tests**

Run: `cd backend && python -m pytest tests/test_review_api.py tests/test_paper_api.py tests/test_question_api.py -v`

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/app/schemas backend/app/services/questions backend/app/services/papers backend/app/api/reviews.py backend/app/api/papers.py backend/app/api/questions.py backend/app/main.py backend/tests/test_review_api.py backend/tests/test_paper_api.py backend/tests/test_question_api.py
git commit -m "接口：完成审核试卷与题目资源 API"
```

### Task 11: Add protected result/import/question deletion

**Files:**
- Create: `backend/app/services/imports/deletion.py`
- Create: `backend/app/services/questions/deletion.py`
- Modify: `backend/app/api/imports.py`
- Modify: `backend/app/api/papers.py`
- Modify: `backend/app/api/questions.py`
- Test: `backend/tests/test_deletion_services.py`
- Test: `backend/tests/test_deletion_api.py`

- [ ] **Step 1: Write failing reference-protection tests**

```python
def test_delete_paper_removes_only_now_unreferenced_questions(sync_session, two_papers_shared_question):
    summary = delete_import(sync_session, two_papers_shared_question.first_batch_id, actor=ADMIN)
    assert summary.deleted_papers == 1
    assert summary.deleted_questions == 0
    assert summary.retained_questions == 1

def test_current_result_cannot_be_deleted(sync_session, paper):
    with pytest.raises(BusinessError) as exc:
        delete_job_result(sync_session, paper.current_result_job_id, actor=ADMIN)
    assert exc.value.code == ErrorCode.RESULT_IS_CURRENT
```

- [ ] **Step 2: Run tests and verify failure**

Run: `cd backend && python -m pytest tests/test_deletion_services.py tests/test_deletion_api.py -v`

Expected: FAIL on missing deletion services.

- [ ] **Step 3: Implement transactional reference checks and deferred file cleanup**

Lock affected jobs/papers/questions. Remove paper relations first, then delete only questions with zero remaining relations. A skipped-duplicate job never owns the reused paper. Historical result deletion marks the minimal job `result_deleted`, removes private artifacts/candidates/vectors, retains shared files/questions, writes an audit summary, commits, then schedules safe physical cleanup for unreferenced files. Expose administrator-only deletion endpoints from design sections 10, 13, 16, and 17.

- [ ] **Step 4: Run deletion tests**

Run: `cd backend && python -m pytest tests/test_deletion_services.py tests/test_deletion_api.py -v`

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/app/services/imports/deletion.py backend/app/services/questions/deletion.py backend/app/api/imports.py backend/app/api/papers.py backend/app/api/questions.py backend/tests/test_deletion_services.py backend/tests/test_deletion_api.py
git commit -m "删除：保护共享题并清理历史结果"
```

### Task 12: Implement embedding rebuild and atomic binding switch

**Files:**
- Create: `backend/app/services/settings/embedding_rebuilds.py`
- Create: `backend/app/tasks/embedding_rebuild_tasks.py`
- Modify: `backend/app/tasks/celery_app.py`
- Modify: `backend/app/api/settings.py`
- Test: `backend/tests/test_embedding_rebuild.py`

- [ ] **Step 1: Write failing atomic-switch tests**

```python
def test_failed_rebuild_keeps_old_binding_active(sync_session, active_binding, draft_binding, one_failure):
    run_rebuild(sync_session, draft_binding.id, embed=one_failure)
    assert active_binding.status == BindingStatus.active
    assert draft_binding.status == BindingStatus.failed

def test_successful_rebuild_switches_all_vectors_atomically(sync_session, active_binding, draft_binding, embed_ok):
    run_rebuild(sync_session, draft_binding.id, embed=embed_ok)
    assert draft_binding.status == BindingStatus.active
    assert count_vectors(sync_session, draft_binding.version_key) == count_questions(sync_session)
```

- [ ] **Step 2: Run tests and verify failure**

Run: `cd backend && python -m pytest tests/test_embedding_rebuild.py -v`

Expected: FAIL on missing rebuild service.

- [ ] **Step 3: Implement rebuild lifecycle**

Provider/binding tests perform a one-item call and verify 1024 dimensions. Activation with no questions switches immediately; otherwise create a rebuild job. Generate new-version vectors without changing the active binding; cancellation removes only unactivated vectors; retry processes failed question IDs; after complete success, lock bindings, retire the old active binding, activate the new binding, and commit atomically. Add routes for status, cancel, retry failures, and old-vector cleanup.

- [ ] **Step 4: Run rebuild tests**

Run: `cd backend && python -m pytest tests/test_embedding_rebuild.py tests/test_settings_api.py -v`

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/app/services/settings/embedding_rebuilds.py backend/app/tasks/embedding_rebuild_tasks.py backend/app/tasks/celery_app.py backend/app/api/settings.py backend/tests/test_embedding_rebuild.py backend/tests/test_settings_api.py
git commit -m "向量：支持全量重建与原子切换"
```

### Task 13: Delete obsolete routes/services/tests and run backend gates

**Files:**
- Delete: `backend/app/api/drafts.py`
- Delete: `backend/app/api/tasks.py`
- Delete: `backend/app/api/zjw.py`
- Delete: draft publishing/classification services and ZJW refresh/version services no longer imported by new routes
- Delete or rewrite: old tests whose only contract is draft publishing, three-stage pages, refresh, source-version history, or old processing tasks
- Modify: `backend/app/main.py`
- Modify: `backend/app/tasks/celery_app.py`

- [ ] **Step 1: Add a legacy-surface absence test**

```python
@pytest.mark.asyncio
async def test_legacy_routes_are_removed(client):
    for path in ["/api/v1/question-drafts", "/api/v1/tasks/00000000-0000-0000-0000-000000000000", "/api/v1/zjw/imports/urls"]:
        assert (await client.get(path)).status_code == 404
```

- [ ] **Step 2: Run test and verify failure**

Run: `cd backend && python -m pytest tests/test_api_integration.py::test_legacy_routes_are_removed -v`

Expected: FAIL while old routers remain registered.

- [ ] **Step 3: Remove the old import chain completely**

Delete routes, services, task imports, schemas, and tests only after equivalent new behavior has targeted coverage. Verify with `rg 'QuestionDraft|ProcessingTask|ZjwSource|refresh|tenant_id' backend/app` and keep only historical migration text or unrelated LLM role strings; there must be no active runtime import of the old chain.

- [ ] **Step 4: Run backend quality gates**

Run: `cd backend && alembic upgrade head && ruff check app/ && python -m pytest tests/`

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add -A backend
git commit -m "清理：彻底移除旧导入与刷新链路"
```
