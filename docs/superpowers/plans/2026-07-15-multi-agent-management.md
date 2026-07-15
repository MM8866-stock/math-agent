# Math Agent Lightweight Multi-agent Adaptation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use the installed Ultra-first `superpowers:subagent-driven-development` or `superpowers:executing-plans` by logical batch. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 将 Math Agent 已存在的复杂 Goal 占用协议和固定 Codex 模型配置收敛为项目差异层：小任务直接完成，大型任务按需启用轻量 Goal，Ultra 自主调度但受三 Agent、一层嵌套、单写者、里程碑 Review 和项目质量门禁约束。

**Architecture:** 通用执行方法由已安装的 `MM8866-stock/superpowers` Fork 提供；本仓库只在 `AGENTS.md`、项目操作手册、轻量 Goal 模板和 Codex/Claude Code 薄适配中保存项目差异。静态契约测试防止固定模型、领取/释放状态机、每 Task fresh Agent、每 Task Review 和重复全量测试重新进入活动事实源。

**Tech Stack:** Markdown、TOML、Claude Code Agent frontmatter、Cursor MDC、Python 3.11 `unittest`/`tomllib`、Git。

**Approved Design:** `docs/superpowers/specs/2026-07-14-multi-agent-management-design.md`

**Dependency:** 先完成 `docs/superpowers/plans/2026-07-15-superpowers-ultra-fork.md` Tasks 1-7，并从新 Codex task 验证 `superpowers@superpowers-dev` 已加载。本计划不兼容官方 `v6.1.1` 的旧 SDD 执行语义。

---

## Execution Boundaries

- Target checkout: `/home/meng/projects/math-agent/.worktrees/multi-agent-management`.
- Only collaboration configuration, docs and static contract tests may change.
- Do not modify `backend/`, `frontend/`, database, APIs, business jobs, service scripts or secrets.
- Preserve `.codex/config.toml` approval, sandbox, network and UTF-8 settings; remove only the project-pinned model.
- Do not modify `.claude/settings.json`, dangerous-operation hooks or local untracked hook files.
- Keep `.cursor/` as historical thin compatibility; do not add Cursor dynamic scheduling.
- Use one Supervisor inline for these tightly coupled docs/config changes. A subagent is optional.
- Run only contract tests, TOML parsing, targeted conflict scans and `git diff --check`.
- Create one Chinese local commit after each green logical batch.
- Perform one integrated review after all batches; fixes receive only focused recheck.

## File Map

- `AGENTS.md`: task sizing, Goal opt-in, project concurrency/write boundaries, Review/testing and V1 blockers.
- `docs/engineering/agent-management/README.md`: short Codex-first operating guide.
- `docs/superpowers/runs/README.md`: seven-field Goal ledger and boundary-only updates.
- `.codex/config.toml`: retain safety/concurrency settings, remove `model` and reasoning overrides.
- `.codex/agents/*.toml`: optional reusable responsibility templates with no model pin.
- `CLAUDE.md`, `.claude/agents/*.md`: inherited-model recovery adapter.
- `.cursor/rules/multi-agent.mdc`: historical thin adapter, not a V1 scheduler.
- `scripts/tests/test_agent_management_contract.py`: static project-difference contracts.
- `docs/superpowers/plans/2026-07-14-question-bank-v1-execution-rules.md`: optional Goal mode overlay.
- `docs/superpowers/plans/2026-07-14-question-bank-v1-operational-closure.md`: lightweight execution overlay without business changes.
- `docs/superpowers/plans/README.md`, `docs/superpowers/specs/README.md`: current indexes.

---

### Task 1: Simplify The Project Protocol And Goal Ledger

**Files:**
- Modify: `scripts/tests/test_agent_management_contract.py`
- Modify: `AGENTS.md`
- Modify: `docs/engineering/agent-management/README.md`
- Modify: `docs/superpowers/runs/README.md`

- [ ] **Step 1: Replace old protocol assertions and observe RED**

Keep standard-library tests, but replace lock/state-machine expectations with:

- `test_small_work_is_direct_and_large_work_opts_into_goal_once`
- `test_project_agent_budget_and_single_writer_are_bounded`
- `test_review_testing_and_v1_blockers_are_layered`
- `test_goal_ledger_contains_only_seven_recovery_facts`
- `test_goal_protocol_has_no_claim_release_or_takeover_state_machine`

The required ledger labels are `目标`, `当前里程碑`, `已完成提交与验证`, `活跃 Agent 及职责`, `当前真实问题`, `唯一下一步`, `后续事项`. Reject active protocol references to `unclaimed`, `claimed_from_commit`, `handoff_to`, first-claim commits, release commits, claim commits, automatic takeover or Git as a lock.

Run:

```bash
python -m unittest scripts/tests/test_agent_management_contract.py -v
```

Expected: revised tests fail against the current complex ledger/manual.

- [ ] **Step 2: Replace the root protocol with project differences only**

`AGENTS.md` must state:

- ordinary search, docs/config, low-risk single-file work and cheap-to-verify changes are completed directly;
- large work asks once whether to enable Goal + SDD, then continues without repeated confirmation;
- daily one-to-two and maximum three active child Agents, Supervisor excluded, depth one;
- runtime/Ultra chooses model and effort within the user's current ceiling; project files set no model;
- related implementation context is reused when healthy and rebuilt only at a natural boundary;
- shared checkout is single-writer; parallel writers require isolated worktrees, stable contract and non-overlapping ownership;
- one wait timeout or long runtime is not failure evidence;
- at most one integrated Review per milestone and layered tests;
- one Goal has one Supervisor as a collaboration principle, with no lock/claim/release protocol;
- V1 blockers remain exactly those approved in the design.

- [ ] **Step 3: Rewrite the manual and ledger as concise recovery facts**

The manual keeps task-size choice, optional roles, dispatch/reuse, write boundaries, wait/recovery, Review/testing, ledger and tool boundaries. Remove mandatory task tables, runtime IDs, claim status, release handoff and fixed Agent recovery attempts. The ledger becomes one short Markdown template with the seven labels and updates only at milestone completion, user pause, context compaction, task/tool handoff, completion or cancellation.

- [ ] **Step 4: Verify and commit**

```bash
python -m unittest scripts/tests/test_agent_management_contract.py -v
git diff --check
git add AGENTS.md docs/engineering/agent-management/README.md docs/superpowers/runs/README.md scripts/tests/test_agent_management_contract.py
git commit -m "协作：简化 Goal 与多 Agent 公共协议"
```

Expected: protocol/ledger tests pass and no business file changes.

---

### Task 2: Make Codex Inherit The User Runtime

**Files:**
- Modify: `scripts/tests/test_agent_management_contract.py`
- Modify: `.codex/config.toml`
- Modify: `.codex/agents/backend_implementer.toml`
- Modify: `.codex/agents/frontend_implementer.toml`
- Modify: `.codex/agents/repo_explorer.toml`
- Modify: `.codex/agents/milestone_reviewer.toml`

- [ ] **Step 1: Add RED configuration assertions**

Require no root `model` or `model_reasoning_effort`, `max_threads == 3`, `max_depth == 1`, and no model/reasoning override in any role. Implementers remain `workspace-write`; explorer/reviewer remain `read-only`; every role forbids child-Agent creation and is described as an optional reusable responsibility template.

Run the Codex-specific test and confirm it fails because `.codex/config.toml` still pins `gpt-5-codex`.

- [ ] **Step 2: Remove only the model pin and align role wording**

Delete `model = "gpt-5-codex"`; do not add a replacement. Keep approval, sandbox, network, temporary-directory and UTF-8 settings unchanged. Implementer prompts receive one logical batch and focused/module verification. Reviewer uses current V1 blockers and existing fresh evidence without demanding future production hardening.

- [ ] **Step 3: Parse, test and commit**

```bash
python - <<'PY'
import tomllib
from pathlib import Path
for path in [Path('.codex/config.toml'), *sorted(Path('.codex/agents').glob('*.toml'))]:
    tomllib.loads(path.read_text(encoding='utf-8'))
print('TOML: PASS')
PY
python -m unittest scripts.tests.test_agent_management_contract.AgentManagementContractTests.test_codex_inherits_user_model_and_bounds_agents -v
git diff --check
git add .codex/config.toml .codex/agents scripts/tests/test_agent_management_contract.py
git commit -m "协作：让 Codex 继承用户模型配置"
```

Expected: TOML parses and the Codex contract passes.

---

### Task 3: Thin Cross-tool Adapters And Active Plan Overlays

**Files:**
- Modify: `scripts/tests/test_agent_management_contract.py`
- Modify: `CLAUDE.md`
- Modify: `.claude/agents/*.md`
- Modify: `.cursor/rules/multi-agent.mdc`
- Modify: `docs/superpowers/plans/2026-07-14-question-bank-v1-execution-rules.md`
- Modify: `docs/superpowers/plans/2026-07-14-question-bank-v1-operational-closure.md`
- Modify: `docs/superpowers/plans/README.md`
- Modify: `docs/superpowers/specs/README.md`

- [ ] **Step 1: Add RED cross-tool and active-fact assertions**

Claude must use `model: inherit`, recover from approved design/plan/Git/ledger, and contain no first claim/release/claim commit or dynamic model router. Cursor must remain `alwaysApply`, reference `AGENTS.md`, explicitly be historical thin compatibility, and promise no V1 dynamic scheduling. Both active question-bank plans must keep their approved business scope while using optional Goal mode, runtime model choice, context reuse, milestone Review and final-only full gates.

- [ ] **Step 2: Simplify Claude and Cursor**

`CLAUDE.md` tells a new session to read the approved design, relevant logical batch, lightweight ledger, `git status` and recent commits. If Codex Agent instances cannot be reused, rebuild only the active responsibility context and do not rerun completed batches. Keep inherited role models/tools. Cursor only points to common project facts and single-writer boundaries; remove claim/release and long-lived-Agent emulation requirements.

- [ ] **Step 3: Adjust only the business plans' execution overlays**

Do not rewrite data models, APIs, collector, MinerU, Embedding, UI or acceptance steps. Change only top-level execution rules that conflict with the lightweight design. Update plans/specs README files so they no longer claim there are no executable plans and list both approved Multi-agent/Fork designs and plans.

- [ ] **Step 4: Run contracts, conflict scan and commit**

```bash
python -m unittest scripts/tests/test_agent_management_contract.py -v
if git grep -n -E '首次领取提交|释放提交|领取提交|claimed_from_commit|handoff_to|model = "gpt-5-codex"|每个 Task.*fresh|每 Task.*Review' -- \
  AGENTS.md CLAUDE.md .codex .claude .cursor \
  docs/engineering/agent-management docs/superpowers/runs \
  docs/superpowers/plans/2026-07-14-question-bank-v1-execution-rules.md \
  docs/superpowers/plans/2026-07-14-question-bank-v1-operational-closure.md; then
  echo '发现活动事实源中的旧协作规则' >&2
  exit 1
fi
git diff --check
git add CLAUDE.md .claude .cursor scripts/tests/test_agent_management_contract.py \
  docs/superpowers/plans docs/superpowers/specs/README.md
git commit -m "文档：收敛跨工具适配与活动计划规则"
```

Expected: all contracts pass and the conflict scan has no match.

---

### Task 4: Perform One Integrated Review And Final Verification

**Files:**
- Modify only if review finds an approved-scope blocker

- [ ] **Step 1: Freeze current evidence**

```bash
python -m unittest scripts/tests/test_agent_management_contract.py -v
python - <<'PY'
import tomllib
from pathlib import Path
for path in [Path('.codex/config.toml'), *sorted(Path('.codex/agents').glob('*.toml'))]:
    tomllib.loads(path.read_text(encoding='utf-8'))
print('TOML: PASS')
PY
git diff --check
git status --short --branch
```

Expected: all contracts pass, TOML parses, no whitespace errors, and only intended branch changes exist.

- [ ] **Step 2: Run one milestone review**

Review the complete branch range once against both approved designs. Check small/direct versus large/Goal behavior, three-child/depth-one/single-writer limits, no project model pin, lightweight seven-field ledger, context reuse/natural rebuild/wait semantics, milestone Review/layered testing/V1 blockers, and absence of business/security-hook changes. Return `当前阻塞 / 后续加固 / 无问题`; blockers go back to the same implementation context and receive only focused recheck.

- [ ] **Step 3: Build final requirement evidence**

Record `批准要求 -> 提交 -> 验证证据 -> 后续事项`. Do not claim the generic Fork complete based only on this project adaptation; its separate plan and fresh-session plugin proof remain authoritative.

---

## Final Verification

```bash
cd /home/meng/projects/math-agent/.worktrees/multi-agent-management
python -m unittest scripts/tests/test_agent_management_contract.py -v
python - <<'PY'
import tomllib
from pathlib import Path
for path in [Path('.codex/config.toml'), *sorted(Path('.codex/agents').glob('*.toml'))]:
    tomllib.loads(path.read_text(encoding='utf-8'))
print('TOML: PASS')
PY
git diff --check
git status --short --branch
```

Expected: contracts pass, TOML parses, worktree is clean after commits, and no backend/frontend/database/API file changed.

## Recommended Execution

Use the current Supervisor inline. These edits are tightly coupled, low-risk and cheap to verify; multiple implementation Agents would cost more context than they save. Use `milestone_reviewer` only once after Task 3.
