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
