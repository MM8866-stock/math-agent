# ADR-0006: 开发主线收敛到 Trellis，废弃本地自定义多 Agent 设计

**日期**: 2026-07-09
**状态**: 已替代（被 [ADR-0007](0007-迁移到-superpowers-开发主线.md) 替代，2026-07-11）
**决策者**: danfan + Claude Code

## 背景

项目此前维护了两套并行的多 Agent 协作体系：

1. **自定义多 Agent 模块**（ADR-0005）——`AGENTS.md`「多 Agent 协作规范」+ `.claude/agents/` 与 `.codex/agents/` 下的 explorer / implementer / test-runner / code-reviewer / security-reviewer 五个角色，靠 tools 白名单（Claude）与 sandbox_mode（Codex）物理隔离写权限。
2. **Trellis 框架**——`.trellis/` + `trellis-research` / `trellis-implement` / `trellis-check` 等 agent、skill、workflow，带任务状态机、spec 注入、workspace journal。

两套在职责上高度重叠，并且在三处直接冲突：

- **质量检查**：自定义 `code-reviewer` 只读只给意见；Trellis `trellis-check` 有写权限、自己动手修。
- **裁决 / 流程**：自定义靠 Supervisor 人工裁决；Trellis 靠 `task.py start`/`archive` 状态机 + Phase 门禁。
- **提交节奏**：自定义要求「每个小任务立即 commit」；Trellis Phase 3.4 批量成组 commit + 一次性确认。

逐项核对后，自定义五角色里 explorer / implementer / code-reviewer 被 Trellis 三个执行 agent 一一覆盖且更强（research 强制落盘、implement 有 JSONL 上下文注入与递归守卫）；test-runner 的测试执行能力是 Trellis check 的空白；security-reviewer 是 Trellis 完全没有的角色。

## 决策

**以 Trellis 为唯一开发主线，废弃全部本地自定义多 Agent 设计（含 security-reviewer）。** 冲突时改自定义侧适配 Trellis，绝不改动 Trellis 本身（`.trellis/` 与 `AGENTS.md` 的 TRELLIS:START/END 托管块）。

- 删除 `.claude/agents/` 与 `.codex/agents/` 下的自定义角色定义。
- `AGENTS.md`「多 Agent 协作规范」与 `CLAUDE.md` 调度指南收敛为「开发走 Trellis Phase」，不再维护独立角色表。
- security-reviewer 的能力不留独立 agent，改为**安全审查要点沉淀进 `.trellis/spec/backend/security-guidelines.md`**，由 `trellis-check` 在质量检查阶段照单核对。这是「改自定义侧适配 Trellis」原则的落地——spec 目录本就是项目自有内容，不属于 Trellis 托管块，`trellis update` 不会覆盖。

## 备选方案

### 方案 A：两套共存，写顶层仲裁规则
- **优点**：都不删，改动最小。
- **缺点**：长期维护两套文件，指令冲突时主会话行为不确定；认知负担不消除。

### 方案 B：收敛到自定义那套，Trellis 降级为纯文档
- **优点**：物理隔离权限模型简单可靠。
- **缺点**：放弃 Trellis 的任务状态机、spec 注入、持续迭代能力；与「Trellis 为主线」的既定方向相悖。

### 方案 C：收敛到 Trellis 主线，安全能力沉淀进 spec（选中）
- **优点**：单一事实源，消除全部冲突；跟随 Trellis 上游迭代；安全审查以 Trellis 原生方式（spec + check）保留。
- **缺点**：Trellis 无独立安全审查角色，安全检查从「专职 agent」降为「check 阶段照 spec 核对」，强度依赖 check 是否认真执行 spec。

## 决策依据

- **避免维护两套**：同一批职责维护两套配置是纯冗余，且冲突时行为不确定。
- **Trellis 更强且持续迭代**：research 落盘、implement 上下文注入、状态机裁决都优于自定义实现；`trellis update` 会持续演进。
- **不碰上游**：任何对 `.trellis/` 或 TRELLIS 托管块的改动都会被 `trellis update` 的 block-level managed replacement 覆盖，所以适配只能落在自定义侧。
- **安全不留空窗**：security-reviewer 是唯一独有价值，用 spec + check 承接，避免直接删除造成安全盲区。

## 影响

- **积极影响**：单一开发主线，冲突消除；安全审查要点固化进 spec，不再依赖是否记得调度专职 agent。
- **消极影响**：安全审查强度从「专职只读 agent + 结构化交回格式」降为「check 阶段照 spec 核对」，需要在 `trellis-check` 执行时确保真正走了 security-guidelines。
- **风险**：若 `trellis-check` 忽略 security-guidelines，敏感改动（认证 / 上传 / SQL / 越权 / 密钥）可能漏审。缓解：在 backend spec index 中登记 security-guidelines 为 In use，并在涉及敏感面的任务 PRD / implement 计划中显式点名安全检查。

## 实施计划

1. ✅ 新建 `.trellis/spec/backend/security-guidelines.md`，迁入 security-reviewer 的攻击面清单（上传 / JWT / 多租户越权 / SQL 注入 / 敏感信息泄露），并挂进 backend spec index。
2. ⬜ 删除 `.claude/agents/` 与 `.codex/agents/` 下的自定义角色定义文件。
3. ⬜ 改写 `AGENTS.md`「多 Agent 协作规范」（TRELLIS 块之外）与 `CLAUDE.md` 调度指南，收敛为 Trellis 主线。
4. ⬜ 将 ADR-0005 状态改为「已替代」，并在 `架构决策记录.md` 索引中标注。
5. ✅ 记忆知识层（`.claude/memory/`）同步为「自定义多 agent 已废弃」。

## 后续评估

- 运行一段时间后回看：涉及敏感面的任务，`trellis-check` 是否真的按 security-guidelines 核对；若漏审频繁，考虑在 Trellis spec 层加强制门禁或在 PRD 模板中固化安全检查项。
- ADR-0005 保留为历史记录，不删除，仅标注已替代。
