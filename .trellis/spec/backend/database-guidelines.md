# Database Guidelines

> Database patterns and conventions for this project.

---

## Overview

<!--
Document your project's database conventions here.

Questions to answer:
- What ORM/query library do you use?
- How are migrations managed?
- What are the naming conventions for tables/columns?
- How do you handle transactions?
-->

(To be filled by the team)

---

## Query Patterns

<!-- How should queries be written? Batch operations? -->

### Scenario: Publish-time source link backfill

#### 1. Scope / Trigger

- Trigger: Publishing a `QuestionDraft` into a `Question` when the draft may be owned by a source-specific trace table such as `zjw_question_draft_links`.
- Scope: Any source integration that stores draft-to-source evidence outside `question_drafts`.

#### 2. Signatures

- Service boundary: `publish_draft_to_question(db, draft_id, body)`, `publish_draft_to_existing_question(db, draft_id, body)`, and `batch_publish_drafts(db, body)`.
- Source trace row: `zjw_question_draft_links.draft_id -> question_drafts.id`.
- Published target: `zjw_question_draft_links.question_id -> questions.id`, `status='published'`.

#### 3. Contracts

- Publishing must not only create a `questions` row and `question_lineage`; it must also backfill every active source trace row for the published `draft_id`.
- Updating an existing `questions` row from a draft has the same backfill contract. It must set the refreshed draft's source trace row to `published` and point it at the existing `question_id`.
- The backfill belongs in the publishing service, not in a ZJW API route. Publishing can be triggered by generic review endpoints, so route-local backfills are incomplete.
- Backfill must preserve historical source rows. Do not enforce one global `(tenant_id, question_id)` unique row for source trace tables; a refresh/update flow can legitimately retain multiple source versions for one formal question.
- Existing `published` source trace rows for the same `question_id` must remain published. Do not supersede or delete old links just because a newer refresh draft updates the formal question.
- When the source table has current pointers, such as `zjw_source_questions.current_question_id`, update the pointer for the newly published source question without rewriting old source question rows.

#### 4. Validation & Error Matrix

- Draft has no source trace row -> publish succeeds normally; no source backfill is required.
- Draft has active source trace row -> publish succeeds and sets `question_id` plus `status='published'`.
- Refresh draft updates an existing formal question -> update succeeds, the formal question version increments, the refreshed link becomes `published`, and all previously published links for the same question remain queryable.
- Batch publish -> each successful draft performs the same backfill inside its per-draft transaction boundary.
- Duplicate publish or validation failure -> no source link is changed.

#### 5. Good/Base/Bad Cases

- Good: a ZJW draft is published, `zjw_question_draft_links.question_id` equals the response `question_id`, and the link status becomes `published`.
- Good: a refreshed ZJW draft updates an existing formal question via `publish-to-question`; both the original published link and the refreshed published link point to the same `question_id`.
- Base: a normal PDF draft has no ZJW link and publishes without touching ZJW tables.
- Bad: a generic publish endpoint creates `questions` but leaves the source link active with `question_id=null`; formal question trace is then lost from the source drawer/history view.
- Bad: a refresh update overwrites or supersedes the old published link, leaving the formal question with only the newest source version.

#### 6. Tests Required

- Single publish test: create a source trace link for a draft, publish that draft, assert `question_id` and `status`.
- Batch publish test: create a source trace link for a batch-published draft, assert the same fields.
- Refresh update test: publish a ZJW draft, then update the same formal question from a refreshed ZJW draft and assert both historical links still point to the formal question.
- Existing non-ZJW publish tests must continue to pass.

#### 7. Wrong vs Correct

Wrong:

```python
question = build_question_from_draft(draft, body, source_file)
db.add(question)
await db.flush()
await link_metadata_suggestions(db, draft_id=draft.id, question_id=question.id)
```

Correct:

```python
question = build_question_from_draft(draft, body, source_file)
db.add(question)
await db.flush()
await link_metadata_suggestions(db, draft_id=draft.id, question_id=question.id)
await link_zjw_source_to_question(db, draft_id=draft.id, question_id=question.id)
```

---

### Scenario: Formal-question source history lookup

#### 1. Scope / Trigger

- Trigger: A formal `Question` detail view needs to show source-specific history, especially after a refresh draft updates an existing question.
- Scope: Source integrations that store historical links in bridge tables such as `zjw_question_draft_links`.

#### 2. Query Contract

- Public boundary: `GET /api/v1/questions/{question_id}/zjw-source-history`.
- The query starts from the formal `questions.id`, validates that the question is not deleted, then selects link rows where `zjw_question_draft_links.question_id == questions.id` and `tenant_id` matches.
- Join through `zjw_source_questions`, `zjw_source_papers`, and `zjw_split_runs` to expose the source version, source order, paper URL/title, split run, render, file, and processing task.

#### 3. Contracts

- Do not infer a formal question's source history from `questions.source_file_id` or `questions.source_draft_id` alone. Those fields identify the current formal-question material, not the full source history.
- The history response must include all published historical links for the `question_id`, including old source versions that were published before a refresh update.
- The "current source" marker should be explicit. Prefer `questions.source_draft_id == link.draft_id`; only use source-question current pointers as a fallback when no source draft exists.
- The endpoint should return a light history summary by default. Heavy artifacts such as raw HTML, preview PNG bytes, and split reports remain behind their dedicated source/asset endpoints.

#### 4. Tests Required

- Publish a ZJW draft, then update the same formal question from a refreshed ZJW draft.
- Assert the history endpoint returns both source versions in stable order and marks the refreshed link as current.
- Assert render, split run, file, and task identifiers are present so the frontend can offer trace navigation without guessing from `file_id`.

#### 5. Wrong vs Correct

Wrong:

```python
links = await db.execute(
    select(ZjwQuestionDraftLink).where(ZjwQuestionDraftLink.draft_id == question.source_draft_id)
)
```

Correct:

```python
links = await db.execute(
    select(ZjwQuestionDraftLink).where(
        ZjwQuestionDraftLink.tenant_id == question.tenant_id,
        ZjwQuestionDraftLink.question_id == question.id,
    )
)
```

---

### Scenario: MinerU external-call budget evidence

#### 1. Scope / Trigger

- Trigger: Computing an import batch's MinerU cost counters from `processing_tasks.stages`, especially for ZJW once-per-paper imports.
- Scope: Any query or API response that reports `planned_calls`, `actual_calls`, or `reused_calls` for paid external parsing services.

#### 2. Signatures

- Stage mutation boundary: `mark_mineru_external_call_started(stages, batch_id=...) -> stages`.
- Stage read boundary: `has_mineru_external_call_started(stages) -> bool`.
- Budget query boundary: `compute_batch_mineru_call_budget(db, tenant_id=..., import_batch_id=...)`.
- Persistent evidence: `processing_tasks.stages["mineru"].external_call_started == true` and `processing_tasks.stages["mineru"].mineru_batch_id == <external batch id>`.

#### 3. Contracts

- `actual_calls` means an external MinerU submit has actually started for this batch, not merely that the local task entered the MinerU stage.
- The MinerU stage must write the external-call marker only after `submit_file()` returns a batch id. Pre-submit validation failures, missing token errors, path resolution failures, and local cancellation before submit must not set the marker.
- Budget queries must count `actual_calls` from the marker or batch id, not from `status in {"running", "failed", "succeeded"}` alone.
- A retry task counts as an actual call only when its own MinerU stage has the marker. A failed retry without a marker is a local/pre-submit failure.
- Cross-batch reuse of an old successful `File` / `ProcessingTask` / MinerU result contributes to `reused_calls`, not the current batch's `actual_calls`.

#### 4. Validation & Error Matrix

- `MINERU_TOKEN` missing before submit -> task may fail, but `actual_calls=0`.
- `submit_file()` returns `batch_id`, then polling fails -> `actual_calls=1` for that paper.
- Retry from MinerU fails before submit -> `actual_calls=0`.
- Retry from MinerU gets a new `batch_id` then fails -> `actual_calls=1`.
- Current render reuses an older successful MinerU task from another batch -> current batch `reused_calls += 1`, `actual_calls` unchanged.

#### 5. Good/Base/Bad Cases

- Good: ZJW batch with three rendered papers and missing token returns `planned_calls=3`, `actual_calls=0`, `reused_calls=0`.
- Good: one paper reaches MinerU polling with `mineru_batch_id`, then polling fails; the batch reports `actual_calls=1`.
- Base: a normal non-ZJW file import may still display stage status from `stages`, but cost reporting must use explicit external-call evidence.
- Bad: counting a failed MinerU stage with `error="MinerU token is not configured"` as `actual_calls=1`.
- Bad: counting an old reused successful task as a new paid call for a refresh batch.

#### 6. Tests Required

- Unit test for `mark_mineru_external_call_started()` / `has_mineru_external_call_started()` via the MinerU stage or budget query.
- Budget test where a failed MinerU stage without marker keeps `actual_calls=0`.
- Budget test where a failed retry task with `mineru_batch_id` increments `actual_calls`.
- API/batch-detail regression confirming token-missing failures return terminal `failed` with `running_count=0` and `actual_calls=0`.
- Real E2E report should record whether failing MinerU tasks have `mineru_batch_id`.

#### 7. Wrong vs Correct

Wrong:

```python
status = task.stages["mineru"]["status"]
if status in {"running", "failed", "succeeded"}:
    actual_calls += 1
```

Correct:

```python
if has_mineru_external_call_started(task.stages):
    actual_calls += 1
```

## Migrations

<!-- How to create and run migrations -->

(To be filled by the team)

---

## Naming Conventions

<!-- Table names, column names, index names -->

(To be filled by the team)

---

## Common Mistakes

<!-- Database-related mistakes your team has made -->

- Do not leave source-specific draft link rows in an `active` state after a draft is published. The source evidence row is part of the formal-question trace contract.
