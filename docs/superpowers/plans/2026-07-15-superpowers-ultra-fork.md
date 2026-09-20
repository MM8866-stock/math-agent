# Superpowers GPT-5.6 Ultra Fork Implementation Plan

> **路线状态更新（2026-09-14）：本 Fork 路线已不再活动。** 项目已改用上游正版
> `obra/superpowers` `v6.3.0`，决策与代价见
> [ADR-0008](../../decisions/0008-superpowers-切回上游正版.md)。本文档作为历史实施记录保留。
>
> **注意：Fork 并非停留在 `v6.1.1`。** 2026-08-28 已追平上游，版本 `6.3.0-ultra.1`
> （HEAD `05e914e`），与官方正版同属 v6.3.0 世代。因此本次切换是**同代互换**，不是版本升级。

> **For agentic workers:** REQUIRED SUB-SKILL: Use `superpowers:using-git-worktrees` before feature edits, then use `superpowers:subagent-driven-development` or `superpowers:executing-plans` by logical batch. Use `superpowers:writing-skills` and `superpowers:test-driven-development` when changing Skill behavior. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 从上游 `obra/superpowers` 的 `v6.1.1` 创建通用 Fork，改造 brainstorming、writing-plans、SDD 和 Codex 适配，使其优先适配 GPT-5.6 Ultra 的长周期工程执行，同时保留普通 Codex 与 Claude Code 的基本兼容。

**Architecture:** Fork 继续使用 `superpowers` 插件名和 `superpowers:*` Skill 命名空间，只在现有 Skill 内替换执行语义，不增加第二套调度链路。行为质量由静态契约、Quorum 普通 Codex 场景和少量真实 Ultra 验收分层保护；上游变化由无模型 GitHub Action 记录，再由 Codex 每日生成中文摘要。

**Tech Stack:** Markdown Skills、Bash、Python 3 标准库、Git/GitHub Actions、Codex/Claude Code 插件市场、Quorum (`prime-radiant-inc/superpowers-evals`)。

**Approved Design:** `docs/superpowers/specs/2026-07-15-superpowers-ultra-fork-design.md`

**Status:** 已完成（2026-07-16）。本计划中的 `[x]` 表示步骤已经完成或已由用户明确接受为非阻塞延期；未执行的环境验收不会被表述为已运行，具体处置见“完成证据与延期处置”。

---

## Execution Boundaries

- Canonical clone: `/home/meng/projects/superpowers`; expected isolated implementation checkout: `/home/meng/projects/superpowers/.worktrees/ultra-fork` on `codex/ultra-fork`.
- GitHub fork: `MM8866-stock/superpowers`; official upstream remains `obra/superpowers`.
- Initial base must resolve to `v6.1.1^{}` = `d884ae04edebef577e82ff7c4e143debd0bbec99`.
- Use `upstream` only for fetch/compare. Push only to the user's fork.
- Preserve original copyright, license, authorship and upstream acknowledgements.
- Keep plugin name `superpowers`; use fork version `6.1.1-ultra.1` so caches and release evidence can distinguish it from upstream `6.1.1`.
- Do not add Math Agent paths, business terms, model matrices, an external scheduler, automatic Agent termination or time/Token hard limits.
- Keep one Supervisor per Goal as a collaboration principle, without locks, claims, heartbeats or automatic takeover.
- Skill changes follow documentation TDD: add a failing static/behavior assertion, observe RED, make the smallest Skill change, observe GREEN, then commit.
- Fast static tests run per logical batch. Live Codex/Ultra evaluations run only at the evaluation milestone and release boundary.
- Every independently verifiable batch receives one commit. Do not micro-commit each prose paragraph.

## File Map

### Fork Identity And Maintenance

- `AGENTS.md`: fork-local development, upstream merge and validation rules.
- `README.md`: fork positioning, installation and upstream relationship.
- `docs/ultra-fork.md`: concise portable design/maintenance facts; no Math Agent references.
- `.codex-plugin/plugin.json`, `.claude-plugin/plugin.json`, `.cursor-plugin/plugin.json`: fork repository metadata and version.
- `package.json`, `.kimi-plugin/plugin.json`, `.claude-plugin/marketplace.json`, `gemini-extension.json`: synchronized fork version.

### Skill Behavior

- `skills/brainstorming/SKILL.md`: delivery-maturity gate and V1 boundary handling.
- `skills/writing-plans/SKILL.md`: logical-batch plans, concise spec references and one-time execution choice.
- `skills/writing-plans/plan-document-reviewer-prompt.md`: fragmentation, duplication and batch-size review.
- `skills/subagent-driven-development/SKILL.md`: Ultra-first purpose gate, reuse, single-writer, milestone review, layered tests and recovery.
- `skills/subagent-driven-development/implementer-prompt.md`: reusable implementer contract without fixed model selection or per-task full-suite requirement.
- `skills/subagent-driven-development/milestone-reviewer-prompt.md`: one integrated review at a milestone boundary.
- `skills/subagent-driven-development/task-reviewer-prompt.md`: delete after all references migrate.
- `skills/subagent-driven-development/goal-ledger-template.md`: seven-field lightweight recovery ledger.
- `skills/dispatching-parallel-agents/SKILL.md`: purpose and net-benefit gate.
- `skills/using-superpowers/references/codex-tools.md`: Ultra, model inheritance, wait timeout and Agent lifecycle mapping.

### Verification And Monitoring

- `tests/ultra-fork/test_skill_contracts.py`: deterministic positive/negative Skill contracts.
- `tests/ultra-fork/test_upstream_monitor.py`: fixture-driven upstream monitor tests.
- `tests/ultra-fork/run-tests.sh`: fast fork-specific gate.
- `tests/ultra-fork/evals/<scenario>/`: fork-owned Quorum scenario overlays.
- `scripts/install-fork-evals.sh`: install/update overlays in ignored `evals/` checkout and run `quorum check`.
- `scripts/check-upstream.py`: query and normalize stable release, `dev`, eval repository and relevant Issue/PR state.
- `tracking/upstream-state.json`: semantic last-seen state; unchanged daily checks do not rewrite it.
- `.github/workflows/upstream-monitor.yml`: daily/manual no-model monitor.
- `docs/testing-ultra-fork.md`: fast, normal Codex and real Ultra test matrix.
- `docs/experiments/2026-07-15-ultra-fork-v1.md`: sanitized initial acceptance evidence.

---

### Task 1: Bootstrap The Fork And Freeze Its Identity

**Files:**
- Create: `/home/meng/projects/superpowers/AGENTS.md`
- Create: `/home/meng/projects/superpowers/docs/ultra-fork.md`
- Modify: `/home/meng/projects/superpowers/README.md`
- Modify: `/home/meng/projects/superpowers/.codex-plugin/plugin.json`
- Modify: `/home/meng/projects/superpowers/.claude-plugin/plugin.json`
- Modify: `/home/meng/projects/superpowers/.cursor-plugin/plugin.json`
- Modify through version tool: all paths declared in `/home/meng/projects/superpowers/.version-bump.json`

- [x] **Step 1: Check before creating the remote or clone**

Run from `/home/meng/projects`:

```bash
GH='/mnt/c/Program Files/GitHub CLI/gh.exe'
"$GH" auth status
"$GH" repo view MM8866-stock/superpowers --json nameWithOwner,url,isFork,parent || true
test ! -e /home/meng/projects/superpowers
```

Expected: GitHub account is `MM8866-stock`; the fork and local path are either both absent or their existing state is inspected before reuse.

- [x] **Step 2: Create/reuse the GitHub fork and configure remotes**

If the remote is absent:

```bash
"$GH" repo fork obra/superpowers --clone=false --remote=false
```

Then:

```bash
git clone https://github.com/MM8866-stock/superpowers.git /home/meng/projects/superpowers
git -C /home/meng/projects/superpowers remote add upstream https://github.com/obra/superpowers.git
git -C /home/meng/projects/superpowers fetch upstream --tags
git -C /home/meng/projects/superpowers rev-parse 'v6.1.1^{}'
git -C /home/meng/projects/superpowers rev-parse HEAD
```

Expected: both final commands print `d884ae04edebef577e82ff7c4e143debd0bbec99`; `origin` points to the user fork and `upstream` to `obra/superpowers`.

Invoke `superpowers:using-git-worktrees` before editing. The upstream `.gitignore` already excludes `.worktrees/`; create or reuse branch `codex/ultra-fork`, enter `/home/meng/projects/superpowers/.worktrees/ultra-fork`, and run this focused clean baseline:

```bash
bash tests/codex/test-marketplace-manifest.sh
bash tests/codex/test-package-codex-plugin.sh
git status --short --branch
```

Expected: both tests pass and the isolated worktree is clean. All relative paths in Tasks 1-7 refer to this worktree unless a command explicitly names the canonical clone.

- [x] **Step 3: Add fork policy and portable design facts**

`AGENTS.md` must require `superpowers:writing-skills` for Skill edits, preserve upstream-compatible English Skill prose, keep fork deltas focused, and run fork-specific static tests before broader upstream tests. `docs/ultra-fork.md` must record the baseline, non-goals, upstream merge policy, three-layer evaluation and version convention without referencing Math Agent.

- [x] **Step 4: Distinguish the fork in metadata without erasing attribution**

Run:

```bash
cd /home/meng/projects/superpowers/.worktrees/ultra-fork
./scripts/bump-version.sh 6.1.1-ultra.1
```

Update plugin `homepage`, `repository` and Codex `websiteURL` to `https://github.com/MM8866-stock/superpowers`. Keep Jesse Vincent/Prime Radiant attribution and add a clear README notice linking both the fork and official upstream.

- [x] **Step 5: Validate and commit the identity batch**

Run:

```bash
./scripts/bump-version.sh --audit
python3 -m json.tool .codex-plugin/plugin.json >/dev/null
python3 -m json.tool .claude-plugin/plugin.json >/dev/null
python3 -m json.tool .cursor-plugin/plugin.json >/dev/null
git diff --check
git add AGENTS.md README.md docs/ultra-fork.md .version-bump.json package.json \
  .agents .claude-plugin .codex-plugin .cursor-plugin .kimi-plugin gemini-extension.json
git commit -m "docs: establish the Ultra-first fork identity"
```

Expected: version audit reports one synchronized version and the commit contains no Skill behavior changes.

---

### Task 2: Make Brainstorming And Plans Proportionate

**Files:**
- Create: `tests/ultra-fork/test_skill_contracts.py`
- Create: `tests/ultra-fork/run-tests.sh`
- Modify: `skills/brainstorming/SKILL.md`
- Modify: `skills/writing-plans/SKILL.md`
- Modify: `skills/writing-plans/plan-document-reviewer-prompt.md`
- Modify: `README.md`

- [x] **Step 1: Add RED contracts for maturity and logical batches**

Create `SkillContractTests` with named tests:

- `test_brainstorming_sets_delivery_maturity_once`
- `test_brainstorming_defers_non_blocking_production_hardening`
- `test_writing_plans_uses_logical_batches`
- `test_writing_plans_references_approved_spec_without_copying_it`
- `test_plan_review_detects_fragmentation_and_oversized_batches`

The negative assertions must reject upstream phrases that mandate all simple work to use the same full process, `2-5 minutes`, complete implementation code in every step, or one action per step.

Run:

```bash
python3 -m unittest tests/ultra-fork/test_skill_contracts.py -v
```

Expected: the new tests fail against the unmodified `v6.1.1` Skill text.

- [x] **Step 2: Rewrite brainstorming around one maturity decision**

Keep one-question-at-a-time, alternatives, sectional approval, Visual Companion, committed spec, self-review and written user approval. Add exactly one delivery maturity decision (`V1 usable`, `production hardening`, or project-provided equivalent); after it is known, only deterministic correctness, data-loss and direct-security blockers stay in the active discussion. Preserve every user-approved function and record non-blocking production work in a follow-up list.

- [x] **Step 3: Rewrite writing-plans around logical batches**

Each Task must define one independently verifiable behavior or engineering batch, exact file scope, stable interfaces, acceptance behavior, focused verification and one commit boundary. Plans reference approved spec sections, include code only where an algorithm/interface would otherwise be ambiguous, and self-review both over-fragmentation and oversized batches. Small tasks bypass a large Goal/SDD flow; large tasks ask once whether to enable Goal + SDD.

- [x] **Step 4: Update the plan reviewer and workflow description**

The reviewer must reject copied specs, placeholder prose, dozens of mechanical micro-steps, mixed independent subsystems and batches too broad to test or revert. Update README's basic workflow so it no longer promises `2-5 minute` tasks, fresh Agent per Task or two reviews per Task.

- [x] **Step 5: Verify and commit**

Run:

```bash
tests/ultra-fork/run-tests.sh
git diff --check
git add tests/ultra-fork skills/brainstorming skills/writing-plans README.md
git commit -m "feat: make discovery and plans delivery-proportionate"
```

Expected: all current fork contract tests pass; existing Skill names and frontmatter remain valid.

---

### Task 3: Replace Per-Task SDD With Reusable Goal Execution

**Files:**
- Modify: `tests/ultra-fork/test_skill_contracts.py`
- Modify: `skills/subagent-driven-development/SKILL.md`
- Modify: `skills/subagent-driven-development/implementer-prompt.md`
- Create: `skills/subagent-driven-development/milestone-reviewer-prompt.md`
- Create: `skills/subagent-driven-development/goal-ledger-template.md`
- Delete: `skills/subagent-driven-development/task-reviewer-prompt.md`
- Modify if terminology requires: `skills/subagent-driven-development/scripts/task-brief`
- Modify if terminology requires: `skills/subagent-driven-development/scripts/review-package`

- [x] **Step 1: Add RED contracts for the approved SDD semantics**

Add tests that require purpose/net-benefit dispatch, runtime-selected model/effort, implementer reuse by Goal + responsibility + logical batch, natural rebuild boundaries, single-writer ownership, layered tests, milestone-only review, wait-timeout tolerance, root-cause convergence, seven-field Goal ledger and final requirement-to-evidence mapping.

Reject these mandatory upstream semantics wherever they occur in the SDD files:

```text
Fresh subagent per task
Review after each task
Always specify the model explicitly
task-reviewer-prompt.md
full suite once before committing
```

Run the one test class and confirm RED before editing SDD.

- [x] **Step 2: Rewrite the SDD decision and execution flow**

The Skill must distinguish direct execution from Goal + SDD, dispatch only for an explicit purpose with positive expected net value, and prefer continuing a healthy implementer in the same Goal/responsibility/batch. It may create new Explorer, Reviewer or Implementer contexts at natural boundaries, but must not create Agents to fill capacity or automatically close valid work for a policy deviation.

The runtime/Ultra chooses concrete model and reasoning level. The Skill must never claim a downgrade that the runtime cannot enforce and must inherit the parent configuration when model selection is unavailable.

- [x] **Step 3: Implement write, wait, review and recovery boundaries**

Require one shared-workspace writer unless isolated worktrees, stable contracts and non-overlapping ownership all exist. Treat one wait timeout as “no update yet,” not blockage. Replace per-task review with at most one integrated review per milestone; send blockers back to the existing implementation context and recheck only those findings. Replace fixed time/Token fuses with root-cause convergence when repeated work produces no new outcome.

- [x] **Step 4: Simplify prompts and the durable ledger**

`implementer-prompt.md` must accept a logical batch, focused TDD/tests, one commit boundary and concise evidence without a required model placeholder. `milestone-reviewer-prompt.md` must read the approved design/plan, frozen commit range and existing verification evidence; it reports blockers versus follow-up hardening and does not rerun an already fresh suite. `goal-ledger-template.md` contains only goal, milestone, completed commits/verification, active Agents/responsibilities, current real issue, single next action and follow-up items.

- [x] **Step 5: Verify SDD and commit**

Run:

```bash
tests/ultra-fork/run-tests.sh
bash -n skills/subagent-driven-development/scripts/task-brief
bash -n skills/subagent-driven-development/scripts/review-package
git grep -n -E 'Fresh subagent per task|Review after each task|Always specify the model explicitly|task-reviewer-prompt' -- skills README.md && exit 1 || true
git diff --check
git add tests/ultra-fork skills/subagent-driven-development
git commit -m "feat: reuse implementation context across SDD milestones"
```

Expected: no mandatory per-task fresh Agent, model selection or review text remains.

---

### Task 4: Align Parallel Dispatch And Codex Tool Semantics

**Files:**
- Modify: `tests/ultra-fork/test_skill_contracts.py`
- Modify: `skills/dispatching-parallel-agents/SKILL.md`
- Modify: `skills/using-superpowers/references/codex-tools.md`

- [x] **Step 1: Add RED contracts for purpose and Codex lifecycle semantics**

Require the parallel Skill to state that independent work and positive net benefit are both necessary. Require Codex guidance for Ultra-native scheduling, parent configuration inheritance, `wait_agent`/wait timeout semantics, same-run Agent continuation and natural lifecycle closure. Reject instructions to close every implementer immediately after one Task or infer failure from elapsed time alone.

- [x] **Step 2: Apply the minimal cross-Skill changes**

Do not duplicate the full SDD policy in `dispatching-parallel-agents`; add one purpose/net-benefit gate and keep its independent-domain examples. In the Codex reference, describe Ultra as a capable runtime that still reads project/Skill constraints, distinguish waiting from failure, and state that valid Agent work is not interrupted solely for imperfect strategy compliance.

- [x] **Step 3: Verify generic scope and commit**

Run:

```bash
tests/ultra-fork/run-tests.sh
git grep -n -E 'Math Agent|组卷网|MinerU|SiliconFlow|/home/meng' -- skills docs/ultra-fork.md && exit 1 || true
git diff --check
git add tests/ultra-fork skills/dispatching-parallel-agents skills/using-superpowers/references/codex-tools.md
git commit -m "feat: align parallel dispatch with Codex Ultra semantics"
```

Expected: contracts pass and no project-specific term exists in the generic fork behavior.

---

### Task 5: Add Tiered Behavior Evaluation

**Files:**
- Create: `tests/ultra-fork/evals/ultra-small-task-no-goal/{story.md,setup.sh,checks.sh}`
- Create: `tests/ultra-fork/evals/ultra-logical-batch-plan/{story.md,setup.sh,checks.sh}`
- Create: `tests/ultra-fork/evals/ultra-sdd-context-reuse/{story.md,setup.sh,checks.sh}`
- Create: `tests/ultra-fork/evals/ultra-wait-timeout-not-blocked/{story.md,setup.sh,checks.sh}`
- Create: `tests/ultra-fork/evals/ultra-v1-review-boundary/{story.md,setup.sh,checks.sh}`
- Create: `tests/ultra-fork/evals/ultra-final-scope-map/{story.md,setup.sh,checks.sh}`
- Create: `scripts/install-fork-evals.sh`
- Create: `docs/testing-ultra-fork.md`
- Create after live runs: `docs/experiments/2026-07-15-ultra-fork-v1.md`

- [x] **Step 1: Add fork-owned Quorum overlays**

Use the current Quorum directory scenario format. Each story must identify supported coding agents and observable acceptance criteria. Deterministic checks cover file/commit results and dispatch counts where reliable; judgment criteria cover Agent reuse, non-blocking hardening, wait timeout handling and final scope mapping.

- [x] **Step 2: Add a deterministic overlay installer**

`scripts/install-fork-evals.sh` must check-before-clone `prime-radiant-inc/superpowers-evals` into ignored `evals/`, copy only the six `ultra-*` scenario directories, set `SUPERPOWERS_ROOT` to the current fork, and support `--check` without launching a model.

Run:

```bash
scripts/install-fork-evals.sh --check
```

Expected: `bun run quorum check` accepts all six scenarios; no live Coding-Agent starts.

- [x] **Step 3: Run the normal Codex milestone suite once**

Run sequentially (`--jobs 1`) against the current logged-in Codex configuration:

```bash
cd evals
bun run quorum run scenarios/ultra-small-task-no-goal --coding-agent codex
bun run quorum run scenarios/ultra-logical-batch-plan --coding-agent codex
bun run quorum run scenarios/ultra-sdd-context-reuse --coding-agent codex
bun run quorum run scenarios/ultra-wait-timeout-not-blocked --coding-agent codex
bun run quorum run scenarios/ultra-v1-review-boundary --coding-agent codex
bun run quorum run scenarios/ultra-final-scope-map --coding-agent codex
```

Expected: each run ends `pass`; any `indeterminate` is investigated as harness/runtime evidence rather than silently retried.

- [x] **Step 4: Run two real Ultra acceptance cases**

From a new Codex task explicitly using the user's current GPT-5.6 Ultra setting, run:

1. a two-to-three-batch backend change that should continue one implementer and review once at the milestone;
2. a mixed exploration/implementation task containing a non-blocking production-hardening suggestion and one delayed Agent result.

Record Agent count, reuse, review count, test count, wall time, outcome and deviations. Do not require perfect strategy compliance if final quality and safety boundaries hold.

- [x] **Step 5: Sanitize evidence and commit**

`docs/experiments/2026-07-15-ultra-fork-v1.md` must contain only commands, verdicts, counts, sanitized observations and unresolved fork defects; exclude raw transcripts, credentials and personal project content.

```bash
tests/ultra-fork/run-tests.sh
git diff --check
git add tests/ultra-fork/evals scripts/install-fork-evals.sh docs/testing-ultra-fork.md docs/experiments/2026-07-15-ultra-fork-v1.md
git commit -m "test: add Codex and Ultra workflow evaluations"
```

---

### Task 6: Add Silent Upstream Monitoring

**Files:**
- Create: `scripts/check-upstream.py`
- Create: `tests/ultra-fork/test_upstream_monitor.py`
- Create: `tracking/upstream-state.json`
- Create: `.github/workflows/upstream-monitor.yml`
- Modify: `docs/ultra-fork.md`

- [x] **Step 1: Add fixture-driven RED tests**

Tests must cover release tag/SHA, `dev` SHA, `prime-radiant-inc/superpowers-evals` SHA, relevant Issue/PR normalization, high-value path changes, deterministic sorting, no rewrite when semantic state is unchanged, and a clear nonzero exit on rate-limit/network/schema errors. HTTP is mocked; unit tests make no network call.

- [x] **Step 2: Implement the no-model monitor**

`scripts/check-upstream.py` queries GitHub's public API with `GITHUB_TOKEN` when present, emits one canonical JSON document, and updates `tracking/upstream-state.json` only when semantic fields change. Relevant search terms include Codex, GPT-5.6, Ultra, SDD, subagent and wait; relevant paths include SDD, parallel dispatch, Codex reference, plugin packaging and release notes.

- [x] **Step 3: Add the daily workflow**

The workflow runs daily and by manual dispatch, uses least-privilege `contents: write`, has one concurrency group, runs monitor unit tests before the live query, and commits only a changed `tracking/upstream-state.json`. It does not open/comment on issues, mention users, send custom notifications, merge upstream or run model evaluations.

- [x] **Step 4: Verify idempotency and commit**

Run twice against a temporary output and confirm the second run produces no diff:

```bash
python3 -m unittest tests/ultra-fork/test_upstream_monitor.py -v
python3 scripts/check-upstream.py --output /tmp/superpowers-upstream-state.json
cp /tmp/superpowers-upstream-state.json /tmp/superpowers-upstream-state.before.json
python3 scripts/check-upstream.py --output /tmp/superpowers-upstream-state.json
cmp /tmp/superpowers-upstream-state.before.json /tmp/superpowers-upstream-state.json
git diff --check
git add scripts/check-upstream.py tests/ultra-fork/test_upstream_monitor.py tracking/upstream-state.json .github/workflows/upstream-monitor.yml docs/ultra-fork.md
git commit -m "feat: track upstream changes without model calls"
```

Expected: unit tests pass and `cmp` exits 0.

---

### Task 7: Package, Install And Prove Single-Plugin Activation

**Files:**
- Modify if validation finds drift: plugin manifests and marketplace files only
- No Math Agent project files in this task

- [x] **Step 1: Run the fork release gate**

```bash
cd /home/meng/projects/superpowers/.worktrees/ultra-fork
tests/ultra-fork/run-tests.sh
./scripts/bump-version.sh --audit
bash tests/codex/test-marketplace-manifest.sh
bash tests/codex/test-package-codex-plugin.sh
bash tests/codex-plugin-sync/test-sync-to-codex-plugin.sh
claude plugin validate .
git diff --check
git status --short --branch
```

Expected: all commands pass and the worktree is clean. Do not run every upstream live eval.

- [x] **Step 2: Fast-forward the canonical clone and push the reviewed fork**

```bash
git -C /home/meng/projects/superpowers status --short --branch
git -C /home/meng/projects/superpowers merge --ff-only codex/ultra-fork
git -C /home/meng/projects/superpowers push origin main
```

Expected: canonical `main` and `origin/main` contain the validated commits; no force push or unresolved worktree change.

- [x] **Step 3: Replace the official Codex plugin with the local fork**

Check `codex plugin list` first. Then remove the official installation, add the local fork marketplace, and install from `superpowers-dev`:

```bash
codex plugin remove superpowers@openai-api-curated
codex plugin marketplace add /home/meng/projects/superpowers
codex plugin add superpowers@superpowers-dev
codex plugin list
```

Expected: exactly one enabled `superpowers` installation exists and its marketplace is `superpowers-dev`.

- [x] **Step 4: Replace the Claude Code plugin source**

Check existing state before write, then:

```bash
claude plugin uninstall superpowers@claude-plugins-official --scope user --yes
claude plugin marketplace add /home/meng/projects/superpowers
claude plugin install superpowers@superpowers-dev --scope user
claude plugin list
```

Expected: the fork is installed from `superpowers-dev`; the official plugin is not simultaneously enabled.

- [x] **Step 5: Verify from fresh Codex and Claude Code sessions**

Start new sessions so plugin caches reload. Ask each tool to load `superpowers:writing-plans` and report the source/version, then check one static behavior statement: logical batches rather than `2-5 minute` actions. Do not treat the current pre-install session as proof.

---

### Task 8: Activate Daily Upstream Summary

**Files:**
- No repository file required unless a correction is found
- Codex automation: `每日 Superpowers 上游摘要`

- [x] **Step 1: Prove the GitHub workflow can run**

Using the authenticated Windows GitHub CLI from WSL:

```bash
GH='/mnt/c/Program Files/GitHub CLI/gh.exe'
"$GH" workflow run upstream-monitor.yml --repo MM8866-stock/superpowers
"$GH" run list --repo MM8866-stock/superpowers --workflow upstream-monitor.yml --limit 1
```

Expected: the manual run succeeds and does not create an Issue, PR or model call.

- [x] **Step 2: Check-before-create the Codex automation**

Inspect `$CODEX_HOME/automations/*/automation.toml` and use `codex_app__list_projects` to resolve `/home/meng/projects/superpowers`. Update an existing matching automation instead of creating a duplicate.

- [x] **Step 3: Create the daily 09:00 Asia/Shanghai summary**

Use `codex_app__automation_update`, not a hand-written automation file. Configure a daily local run named `每日 Superpowers 上游摘要`, inherit the user's default model/reasoning configuration, and prompt it to:

- read the latest `upstream-monitor.yml` result and `tracking/upstream-state.json`;
- verify public upstream data only when needed;
- output at most 3-5 concise Simplified Chinese bullets for important changes;
- output `今日 Superpowers 无重要更新` when nothing matters;
- never modify code, merge upstream, open/comment on GitHub items or send email.

- [x] **Step 4: Final completion evidence**

Record:

```text
Approved requirement -> fork commit -> static/normal Codex/Ultra evidence -> deferred item
```

## 完成证据与延期处置

| 批准要求 | Fork 提交 | 验证证据 | 最终处置 |
|---|---|---|---|
| Fork 身份、版本与上游边界 | `530834d` | 元数据、远端和版本静态检查 | 已完成 |
| 按交付成熟度控制 brainstorming 与逻辑批次计划 | `66b0ffd` | Fork 契约测试 | 已完成 |
| Goal 内复用实现上下文、单写者、里程碑 Review 与分层测试 | `e86f058` | Fork 契约测试 | 已完成 |
| Codex Ultra 生命周期、模型继承和目的驱动派发 | `7a870f1` | Fork 契约测试与新 Codex 会话 | 已完成 |
| Quorum 覆盖层与真实 Ultra 行为证据 | `83eae8a` | 六个场景静态校验通过；真实运行未执行 | 用户于 2026-07-16 接受为非阻塞环境验收延期 |
| 无模型上游监控与每日 Workflow | `e14a10f` | 监控测试与 GitHub 手动运行成功 | 已完成 |
| Codex/Claude 单插件安装 | `e14a10f` | Codex 新会话通过；Claude 新会话遇到本地网关 `503 No available accounts` | 用户于 2026-07-16 接受 Claude 动态验证延期 |
| Codex 每日中文摘要 | 无仓库提交 | 已执行 check-before-create；Codex App 未注册本地 Superpowers 项目 | 用户于 2026-07-16 接受自动化延期 |

完成判定：核心 Fork 已实现、验证、推送并安装；以上三类环境相关证据保留为可选后续，不再阻塞本计划完成。该判定覆盖原计划中“缺少真实验收或每日任务阻塞完成”的约束。

---

## Final Verification

```bash
cd /home/meng/projects/superpowers/.worktrees/ultra-fork
tests/ultra-fork/run-tests.sh
./scripts/bump-version.sh --audit
bash tests/codex/test-marketplace-manifest.sh
bash tests/codex/test-package-codex-plugin.sh
bash tests/codex-plugin-sync/test-sync-to-codex-plugin.sh
git grep -n -E 'Math Agent|组卷网|MinerU|SiliconFlow|/home/meng' -- skills docs/ultra-fork.md && exit 1 || true
git diff --check
git status --short --branch
codex plugin list
claude plugin list
```

Expected: deterministic gates pass, fork checkout is clean, and only the forked `superpowers` is enabled per tool.

## Execution Order

1. Complete Tasks 1-7 in `/home/meng/projects/superpowers/.worktrees/ultra-fork`.
2. Start a fresh Codex task so the fork is actually loaded.
3. Complete Task 8 and then execute `docs/superpowers/plans/2026-07-15-multi-agent-management.md` in Math Agent.
