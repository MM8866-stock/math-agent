# Question Bank Operations Console Frontend Implementation Plan

## 执行状态（2026-07-14）

- 前端 Task 1–9 已完成并按独立边界提交。
- 旧三阶段、草稿审核、文件库和旧组卷网 UI 已删除。
- 最终门禁：完整 ESLint、`34 passed`、Next.js production build、`6 passed` Playwright E2E。
- 真实无 mock 浏览器已验证导入失败态、阶段时间线、操作按钮和控制台/网络状态。

> **For agentic workers:** 本计划继续使用 Superpowers，但剩余任务必须同时遵守 `docs/superpowers/plans/2026-07-14-question-bank-v1-execution-rules.md`。不再为每个 Task 固定创建 fresh implementer、规格 reviewer 和质量 reviewer；按里程碑复用实现上下文并合并审查。Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the old three-stage draft UI with a responsive operations console for imports, papers, questions, review, and administrator settings.

**Architecture:** A shared application shell owns navigation and role visibility. API DTOs are converted into Chinese ViewModels before rendering so components never expose UUIDs, enum codes, database field names, or mixed-language states. Each workspace has explicit default, loading, empty, error, disabled, confirming, submitting, success, conflict, and permission states, with MSW integration tests and Playwright acceptance coverage.

**Tech Stack:** Next.js 16 App Router, React 19, TypeScript 5, Tailwind CSS 4, axios, Vitest, Testing Library, MSW, Playwright.

---

## File Map

- Create `frontend/src/components/AppShell.tsx`, `StatusBadge.tsx`, `ConfirmDialog.tsx`, `EmptyState.tsx`, `ErrorState.tsx`.
- Rewrite `frontend/src/app/layout.tsx`, `frontend/src/app/page.tsx`, and global navigation styles.
- Rewrite `frontend/src/lib/api/types.ts`; create domain API modules `imports.ts`, `papers.ts`, `candidates.ts`, `settings.ts`; rewrite `questions.ts`; remove drafts/tasks/ZJW modules.
- Create `frontend/src/lib/view-models/` for status, errors, imports, papers, questions, candidates, and settings mapping.
- Create App Router pages for `/imports`, `/papers`, `/papers/[paperId]`, `/questions`, `/questions/[questionId]`, `/reviews`, `/settings`, `/settings/models`, and `/forbidden`.
- Create feature folders `frontend/src/features/imports/`, `papers/`, `questions/`, `reviews/`, and `settings/`.
- Replace old MSW handlers and old three-stage/draft E2E tests with the approved console flows.

### Task 1: Build the application shell and role-aware navigation

**Files:**
- Create: `frontend/src/components/AppShell.tsx`
- Create: `frontend/src/lib/auth/types.ts`
- Create: `frontend/src/lib/auth/useCurrentUser.ts`
- Rewrite: `frontend/src/app/layout.tsx`
- Rewrite: `frontend/src/app/page.tsx`
- Create: `frontend/src/app/forbidden/page.tsx`
- Test: `frontend/tests/unit/AppShell.test.tsx`

- [ ] **Step 1: Write failing navigation tests**

```tsx
it('shows five console entries to administrators', () => {
  render(<AppShell user={{ role: 'admin' }}>{children}</AppShell>)
  expect(screen.getByRole('link', { name: '导入中心' })).toBeVisible()
  expect(screen.getByRole('link', { name: '试卷库' })).toBeVisible()
  expect(screen.getByRole('link', { name: '题目库' })).toBeVisible()
  expect(screen.getByRole('link', { name: '审核中心' })).toBeVisible()
  expect(screen.getByRole('link', { name: '系统设置' })).toBeVisible()
})

it('hides settings from regular users', () => {
  render(<AppShell user={{ role: 'user' }}>{children}</AppShell>)
  expect(screen.queryByRole('link', { name: '系统设置' })).not.toBeInTheDocument()
})
```

- [ ] **Step 2: Run tests and verify failure**

Run: `cd frontend && npm test -- tests/unit/AppShell.test.tsx`

Expected: FAIL on missing component.

- [ ] **Step 3: Implement shell and root redirect**

Use Next App Router `layout.tsx` as the persistent shell. Desktop uses a left navigation; small screens use a compact top/drawer navigation. `/` redirects to `/imports`. Direct non-admin access to settings renders the unified `/forbidden` state, not a broken or partially loaded settings page.

- [ ] **Step 4: Run shell tests**

Run: `cd frontend && npm test -- tests/unit/AppShell.test.tsx`

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add frontend/src/components/AppShell.tsx frontend/src/lib/auth frontend/src/app/layout.tsx frontend/src/app/page.tsx frontend/src/app/forbidden/page.tsx frontend/tests/unit/AppShell.test.tsx
git commit -m "前端：建立共享题库控制台导航"
```

### Task 2: Replace API DTOs and add ViewModel mapping

**Files:**
- Rewrite: `frontend/src/lib/api/types.ts`
- Create: `frontend/src/lib/api/imports.ts`
- Create: `frontend/src/lib/api/papers.ts`
- Create: `frontend/src/lib/api/candidates.ts`
- Rewrite: `frontend/src/lib/api/questions.ts`
- Create: `frontend/src/lib/api/settings.ts`
- Rewrite: `frontend/src/lib/api/index.ts`
- Create: `frontend/src/lib/view-models/status.ts`
- Create: `frontend/src/lib/view-models/errors.ts`
- Create: `frontend/src/lib/view-models/imports.ts`
- Create: `frontend/src/lib/view-models/papers.ts`
- Create: `frontend/src/lib/view-models/questions.ts`
- Create: `frontend/src/lib/view-models/candidates.ts`
- Create: `frontend/src/lib/view-models/settings.ts`
- Test: `frontend/tests/unit/view-models.test.ts`
- Rewrite: `frontend/tests/unit/api.test.ts`

- [ ] **Step 1: Write failing mapping tests**

```ts
it.each([
  ['active', '已入库'], ['provisional', '建议复核'], ['review_required', '必须审核'],
  ['duplicate', '已判定重复'], ['cancelled', '已取消'], ['succeeded', '已完成'],
])('maps %s to Chinese UI text', (status, label) => {
  expect(toStatusView(status).label).toBe(label)
})

it('never exposes source_order or uuid as a user label', () => {
  const view = toQuestionView(dto)
  expect(JSON.stringify(view)).not.toContain('source_order')
  expect(view.title).toBe('题目详情')
})
```

- [ ] **Step 2: Run tests and verify failure**

Run: `cd frontend && npm test -- tests/unit/view-models.test.ts tests/unit/api.test.ts`

Expected: FAIL on missing new DTOs/mappers.

- [ ] **Step 3: Implement strict DTO and ViewModel boundaries**

DTOs mirror backend enums and IDs. ViewModels expose Chinese labels, badge tone, readable stage names, user-facing errors, formatted exam source text, and low-priority question-number text. Map `succeeded` to “已完成”; never render `active`, `provisional`, `source_order`, API error codes, or raw UUIDs. Unknown statuses map to “状态未知” plus a neutral badge and remain observable in development logs.

- [ ] **Step 4: Run API/mapping tests**

Run: `cd frontend && npm test -- tests/unit/view-models.test.ts tests/unit/api.test.ts`

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add frontend/src/lib/api frontend/src/lib/view-models frontend/tests/unit/view-models.test.ts frontend/tests/unit/api.test.ts
git commit -m "前端：建立 API 与中文展示映射层"
```

### Task 3: Build import center and task detail

**Files:**
- Create: `frontend/src/app/imports/page.tsx`
- Create: `frontend/src/features/imports/ImportCenter.tsx`
- Create: `frontend/src/features/imports/ImportSummary.tsx`
- Create: `frontend/src/features/imports/ImportFilters.tsx`
- Create: `frontend/src/features/imports/ImportList.tsx`
- Create: `frontend/src/features/imports/JobTimeline.tsx`
- Create: `frontend/src/features/imports/ImportActions.tsx`
- Create: `frontend/src/components/ConfirmDialog.tsx`
- Test: `frontend/tests/integration/import-center.test.tsx`

- [ ] **Step 1: Write failing state/action tests**

```tsx
it('keeps old detail visible while refreshing', async () => {
  render(<ImportCenter />)
  expect(await screen.findByText('2026年徐汇期末')).toBeVisible()
  await userEvent.click(screen.getByRole('button', { name: '刷新' }))
  expect(screen.getByText('2026年徐汇期末')).toBeVisible()
  expect(screen.getByRole('button', { name: '刷新中' })).toBeDisabled()
})

it('confirms cancellation and maps it to the import cancel API', async () => {
  render(<ImportCenter />)
  await userEvent.click(await screen.findByRole('button', { name: '取消任务' }))
  expect(screen.getByText('取消后将停止当前及后续处理，已生成的排错信息会保留。')).toBeVisible()
  await userEvent.click(screen.getByRole('button', { name: '确认取消' }))
  expect(cancelImportMock).toHaveBeenCalledWith('import-1')
})
```

- [ ] **Step 2: Run tests and verify failure**

Run: `cd frontend && npm test -- tests/integration/import-center.test.tsx`

Expected: FAIL on missing page.

- [ ] **Step 3: Implement import center contract**

Render summary cards, status/source/search filters, job list, and selected detail timeline for standard PDF, MinerU, rule split, embedding, deduplication, and routing. Cover empty, initial skeleton, refresh overlay, failure detail, cancellation, retry, administrator reparse/resplit, historical-result deletion, and import deletion. Every destructive or reprocessing action uses approved confirmation text and exposes disabled/submitting/success/error states.

- [ ] **Step 4: Run import-center tests**

Run: `cd frontend && npm test -- tests/integration/import-center.test.tsx`

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add frontend/src/app/imports frontend/src/features/imports frontend/src/components/ConfirmDialog.tsx frontend/tests/integration/import-center.test.tsx
git commit -m "前端：完成导入中心与任务详情"
```

### Task 4: Add new-import modal for URL batches and PDF files

**Files:**
- Create: `frontend/src/features/imports/NewImportDialog.tsx`
- Create: `frontend/src/features/imports/ZjwUrlForm.tsx`
- Create: `frontend/src/features/imports/PdfUploadForm.tsx`
- Create: `frontend/src/features/imports/classifyUrls.ts`
- Modify: `frontend/src/features/imports/ImportCenter.tsx`
- Test: `frontend/tests/unit/NewImportDialog.test.tsx`
- Test: `frontend/tests/integration/new-import-flow.test.tsx`

- [ ] **Step 1: Write failing input-state tests**

```tsx
it('classifies mixed lines and enables automatic pagination by default', async () => {
  render(<NewImportDialog open />)
  await userEvent.type(screen.getByLabelText('组卷网链接'), `${detailUrl}\n${listUrl}\n${detailUrl}\n错误文本`)
  expect(screen.getByText('详情页 1')).toBeVisible()
  expect(screen.getByText('列表页 1')).toBeVisible()
  expect(screen.getByText('重复 1')).toBeVisible()
  expect(screen.getByText('无效 1')).toBeVisible()
  expect(screen.getByRole('checkbox', { name: '自动翻页' })).toBeChecked()
})

it('disables close and submit while uploading', async () => {
  render(<NewImportDialog open />)
  await choosePdf('试卷.pdf')
  await userEvent.click(screen.getByRole('button', { name: '开始导入' }))
  expect(screen.getByRole('button', { name: '提交中' })).toBeDisabled()
  expect(screen.getByRole('button', { name: '关闭' })).toBeDisabled()
})
```

- [ ] **Step 2: Run tests and verify failure**

Run: `cd frontend && npm test -- tests/unit/NewImportDialog.test.tsx tests/integration/new-import-flow.test.tsx`

Expected: FAIL on missing dialog.

- [ ] **Step 3: Implement both import modes**

The dialog defaults subject to mathematics and remembers the last selection. URL mode accepts mixed one-per-line input, shows classifications, defaults to all-page automatic pagination, and warns that discovery may take a long time but can be cancelled. PDF mode shows name/size/type, rejects non-PDF locally, and displays an existing-paper link on duplicate response. Failed submissions retain all inputs and inline actionable errors.

- [ ] **Step 4: Run new-import tests**

Run: `cd frontend && npm test -- tests/unit/NewImportDialog.test.tsx tests/integration/new-import-flow.test.tsx`

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add frontend/src/features/imports frontend/tests/unit/NewImportDialog.test.tsx frontend/tests/integration/new-import-flow.test.tsx
git commit -m "前端：增加批量链接与 PDF 导入弹窗"
```

### Task 5: Build paper library and detail

**Files:**
- Create: `frontend/src/app/papers/page.tsx`
- Create: `frontend/src/app/papers/[paperId]/page.tsx`
- Create: `frontend/src/features/papers/PaperLibrary.tsx`
- Create: `frontend/src/features/papers/PaperDetail.tsx`
- Create: `frontend/src/features/papers/PaperMetadataForm.tsx`
- Create: `frontend/src/features/papers/ProcessingHistory.tsx`
- Test: `frontend/tests/integration/paper-library.test.tsx`

- [ ] **Step 1: Write failing display and conflict tests**

```tsx
it('uses editable paper title and hides source filename from the list card', async () => {
  render(<PaperLibrary />)
  expect(await screen.findByText('2026年徐汇期末')).toBeVisible()
  expect(screen.queryByText('source-file.pdf')).not.toBeInTheDocument()
})

it('shows only available source-label fields', async () => {
  render(<PaperDetail paperId="paper-1" />)
  expect(await screen.findByText('2026年 · 徐汇 · 期末')).toBeVisible()
  expect(screen.queryByText('来源未知')).not.toBeInTheDocument()
})
```

- [ ] **Step 2: Run tests and verify failure**

Run: `cd frontend && npm test -- tests/integration/paper-library.test.tsx`

Expected: FAIL on missing pages.

- [ ] **Step 3: Implement paper list/detail contracts**

List searches title/source title/filename and filters source, subject, grade, year, region, and exam type. Detail tabs are “题目 / 来源信息 / 处理记录”. Title and structured metadata save with version; conflict keeps local input and offers refresh. Source label omits absent parts and renders nothing when year, region, and exam type are all absent. History hides delete for the current result and implements delete/default/confirm/deleting/success/failure states.

- [ ] **Step 4: Run paper tests**

Run: `cd frontend && npm test -- tests/integration/paper-library.test.tsx`

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add frontend/src/app/papers frontend/src/features/papers frontend/tests/integration/paper-library.test.tsx
git commit -m "前端：完成试卷库与处理记录"
```

### Task 6: Rebuild question library and detail

**Files:**
- Rewrite: `frontend/src/app/questions/page.tsx`
- Create: `frontend/src/app/questions/[questionId]/page.tsx`
- Create: `frontend/src/features/questions/QuestionLibrary.tsx`
- Create: `frontend/src/features/questions/QuestionDetail.tsx`
- Create: `frontend/src/features/questions/QuestionEditor.tsx`
- Create: `frontend/src/features/questions/SimilarQuestions.tsx`
- Test: `frontend/tests/integration/question-library.test.tsx`

- [ ] **Step 1: Write failing number/status/source tests**

```tsx
it('does not use the business number as the card title', async () => {
  render(<QuestionLibrary />)
  expect(await screen.findByText('已知集合 A…')).toBeVisible()
  expect(screen.queryByRole('heading', { name: '#10231' })).not.toBeInTheDocument()
})

it('uses a generic detail title and exposes number as copyable metadata', async () => {
  render(<QuestionDetail questionId="q-1" />)
  expect(await screen.findByRole('heading', { name: '题目详情' })).toBeVisible()
  expect(screen.getByText('题目编号 10231')).toBeVisible()
  expect(screen.getByRole('button', { name: '复制题目编号' })).toBeVisible()
})
```

- [ ] **Step 2: Run tests and verify failure**

Run: `cd frontend && npm test -- tests/integration/question-library.test.tsx`

Expected: FAIL on old question browser behavior.

- [ ] **Step 3: Implement question list/detail contracts**

Default list includes active and provisional questions. Cards prioritize type, stem, mapped status, and paper count; number is searchable but visually secondary. Detail collapses answer and solution by default, lists all papers and raw question numbers, supports editing with version, Top-K similar search with structural differences, and administrator deletion. A referenced-delete response displays the backend block reason without offering client-side repair.

- [ ] **Step 4: Run question tests**

Run: `cd frontend && npm test -- tests/integration/question-library.test.tsx`

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add frontend/src/app/questions frontend/src/features/questions frontend/tests/integration/question-library.test.tsx
git commit -m "前端：重构共享题目库与详情"
```

### Task 7: Build the responsive review workbench

**Files:**
- Rewrite: `frontend/src/app/review/page.tsx` to redirect to `/reviews`
- Create: `frontend/src/app/reviews/page.tsx`
- Create: `frontend/src/features/reviews/ReviewWorkbench.tsx`
- Create: `frontend/src/features/reviews/ReviewQueue.tsx`
- Create: `frontend/src/features/reviews/SourceViewer.tsx`
- Create: `frontend/src/features/reviews/CandidateEditor.tsx`
- Create: `frontend/src/features/reviews/DuplicateDialog.tsx`
- Test: `frontend/tests/integration/review-workbench.test.tsx`

- [ ] **Step 1: Write failing interaction tests**

```tsx
it('renders three columns and keeps answer and solution collapsed', async () => {
  render(<ReviewWorkbench />)
  expect(await screen.findByLabelText('审核队列')).toBeVisible()
  expect(screen.getByLabelText('来源对照')).toBeVisible()
  expect(screen.getByLabelText('候选题编辑')).toBeVisible()
  expect(screen.queryByText('解析正文')).not.toBeInTheDocument()
})

it('prompts before leaving a dirty candidate', async () => {
  render(<ReviewWorkbench />)
  await userEvent.type(await screen.findByLabelText('题干'), '修改')
  await userEvent.click(screen.getByRole('button', { name: '下一题' }))
  expect(screen.getByText('当前修改尚未保存')).toBeVisible()
  expect(screen.getByRole('button', { name: '保存并继续' })).toBeVisible()
  expect(screen.getByRole('button', { name: '放弃修改' })).toBeVisible()
})
```

- [ ] **Step 2: Run tests and verify failure**

Run: `cd frontend && npm test -- tests/integration/review-workbench.test.tsx`

Expected: FAIL on missing workbench.

- [ ] **Step 3: Implement approved review workflow**

Desktop uses queue/source/editor columns; small screens use one-question tabs. Queue separates “必须审核” and optional “建议复核”. Source toggles PDF/Markdown, highlights evidence, supports full screen, and on source failure preserves edits plus retry/task-detail actions. Editor implements save, approve, link duplicate with side-by-side confirmation, reject with required reason, and next-item dirty-state choice. Concurrency conflict disables submission, refreshes the current candidate, and moves only after the user acknowledges it.

- [ ] **Step 4: Run review tests**

Run: `cd frontend && npm test -- tests/integration/review-workbench.test.tsx`

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add frontend/src/app/review frontend/src/app/reviews frontend/src/features/reviews frontend/tests/integration/review-workbench.test.tsx
git commit -m "前端：完成三栏审核工作台"
```

### Task 8: Build administrator review and model settings

**Files:**
- Create: `frontend/src/app/settings/page.tsx`
- Create: `frontend/src/app/settings/models/page.tsx`
- Create: `frontend/src/features/settings/ReviewPolicySettings.tsx`
- Create: `frontend/src/features/settings/ModelServiceSettings.tsx`
- Create: `frontend/src/features/settings/ProviderTab.tsx`
- Create: `frontend/src/features/settings/EmbeddingTab.tsx`
- Create: `frontend/src/features/settings/ModelAuditTab.tsx`
- Test: `frontend/tests/integration/settings.test.tsx`

- [ ] **Step 1: Write failing secret/rebuild/permission tests**

```tsx
it('never renders the saved provider key', async () => {
  render(<ModelServiceSettings />)
  expect(await screen.findByText('密钥已配置 · ****1234')).toBeVisible()
  expect(screen.queryByDisplayValue('sk-secret-value')).not.toBeInTheDocument()
})

it('keeps old embedding configuration active while rebuild fails', async () => {
  render(<ModelServiceSettings />)
  expect(await screen.findByText('已生效')).toBeVisible()
  expect(screen.getByText('重建失败')).toBeVisible()
  expect(screen.getByText('当前检索仍使用原配置')).toBeVisible()
})
```

- [ ] **Step 2: Run tests and verify failure**

Run: `cd frontend && npm test -- tests/integration/settings.test.tsx`

Expected: FAIL on missing settings UI.

- [ ] **Step 3: Implement all approved settings states and actions**

Review policy validates threshold ordering and version conflicts. Model page uses “模型用途 / 服务商连接 / 变更记录” tabs. Provider actions cover add, test, edit, explicit key replacement confirmation, disable impact, and delete eligibility. Embedding actions cover draft edit, test, activate, rebuild progress, cancel, retry failures, automatic switch, and old-vector cleanup. Show only “题目向量” this release. Every action has default, loading, disabled, confirmation, success, failure, and permission behavior from design section 9.

- [ ] **Step 4: Run settings tests**

Run: `cd frontend && npm test -- tests/integration/settings.test.tsx`

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add frontend/src/app/settings frontend/src/features/settings frontend/tests/integration/settings.test.tsx
git commit -m "前端：完成审核策略与模型服务设置"
```

### Task 9: Remove old UI chain and complete E2E acceptance

**Files:**
- Delete: `frontend/src/app/files/page.tsx`
- Delete: `frontend/src/app/import/mineru/page.tsx`
- Delete: `frontend/src/app/import/split/page.tsx`
- Delete: `frontend/src/app/import/classify/page.tsx`
- Delete: `frontend/src/components/DraftCard.tsx`
- Delete: `frontend/src/components/ImportStagePage.tsx`
- Delete: `frontend/src/components/StageFileCard.tsx`
- Delete: `frontend/src/features/import-stage/`
- Delete: `frontend/src/lib/api/drafts.ts`
- Delete: `frontend/src/lib/api/tasks.ts`
- Delete: `frontend/src/lib/api/zjw.ts`
- Rewrite: `frontend/tests/e2e/import-stages.spec.ts`
- Rewrite: `frontend/tests/e2e/question-bank.spec.ts`
- Create: `frontend/tests/e2e/shared-question-bank.spec.ts`

- [ ] **Step 1: Write E2E scenarios for the approved mainline**

```ts
test('Zujuan batch reaches routed questions and preserves duplicate paper links', async ({ page }) => {
  await page.goto('/imports')
  await page.getByRole('button', { name: '新建导入' }).click()
  await page.getByLabel('组卷网链接').fill(listUrl)
  await page.getByRole('button', { name: '开始导入' }).click()
  await expect(page.getByText('已完成')).toBeVisible()
  await page.getByRole('link', { name: '试卷库' }).click()
  await expect(page.getByText('已判定重复')).toBeVisible()
})
```

- [ ] **Step 2: Run E2E and verify failure before cleanup**

Run: `cd frontend && npm run test:e2e -- tests/e2e/shared-question-bank.spec.ts`

Expected: FAIL until new pages and MSW/backend fixtures are wired.

- [ ] **Step 3: Remove obsolete pages and complete acceptance fixtures**

Delete the old three-stage/draft/source-drawer UI and its tests after new equivalents pass. Cover automatic pagination, duplicate skip, automatic/provisional/review-required routing, duplicate paper relation, administrator resplit, historical-result deletion, embedding rebuild switch, and normal-user settings denial. Follow `docs/guides/前后端联调测试指南.md` and verify delivered records/content rather than only status transitions.

- [ ] **Step 4: Run frontend gates and integrated acceptance**

Run: `cd frontend && npm run lint && npm test && npm run build && npm run test:e2e -- tests/e2e/shared-question-bank.spec.ts`

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add -A frontend
git commit -m "前端：移除旧链路并完成共享题库验收"
```
