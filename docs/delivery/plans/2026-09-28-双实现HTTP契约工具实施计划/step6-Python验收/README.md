# 双实现 HTTP 契约 Python 验收实施计划

> **执行说明**：第 6 批；套件单测依赖第 1–5 批实现，真实验收还要求隔离环境检查通过并获得运行授权。保留原 Task 10 编号；原 Task 9 的用例创建和原 Task 10 的 CI 配置已前移，不重复建设。

**Goal / 目标：** 串联逐用例恢复、录制/比较与范围报告，完成十个真实 Python 契约用例的重复验证和人工基线审阅。

**Architecture / 架构：** suite 调用环境准备器与单用例 CLI；每个 target/case 使用独立 prepare ID。固定用例来自第 1 批，格式在第 2 批校验；本批不把 Python 单侧通过写成双后端通过。

**Tech Stack / 技术栈：** Python 3.11+ 标准库、unittest、已有隔离 Compose、已接入的 GitHub Actions 自测步骤。

**Spec / 设计依据：** [工具设计](../../../specs/2026-09-27-Java迁移HTTP录制对比工具设计.md)；[实施总览](../README.md)第 4 节；前置[隔离环境计划](../step5-隔离环境/README.md)；[测试与用例清单](../step1-测试先行/README.md)。

**日期：** 2026-09-28。**状态（2026-09-29 更新）：** 套件编排与真实 Python record/selfcheck、人工基线审批、approved compare 已完成；compare 为 9 PASS＋1 PASS_WITH_EXCEPTION，隔离资源已销毁且无残留。228 项本地测试、Ruff 与 Shell 语法检查通过；Step 9 文档已更新，未提交。详见[实施记录](../../../reports/2026-09-29-阶段0清单与契约套件编排实施记录.md)；不代表整个阶段 0 或双后端验收完成。

## Global Constraints / 全局约束

- 继承总览全部约束；不调用供应商、不使用日常数据库/Redis/storage、不读取日常 .env。
- 核心与套件自测仍用标准库 `-S`；真实接口使用 JWT，不开启 AUTH_BYPASS_FOR_TEST。
- 每个独立用例先恢复；record/selfcheck/compare 各轮也重新准备，不能重复使用票据。
- 候选及报告只写 scratch，approved 仅在用户审阅后新增；没有自动 promote/update-baseline。

## Review Focus / 本批测试

每个 pair 先 prepare、后 run；缺报告/额外目标/重复报告/SKIP 不能通过；失败也要报告；安全输出与真实 build/指纹/角色信息完整。十个真实用例之外的 Java、C/R 异步、模式切换保持“未验证”。

## Task 10：套件编排、真实 Python 验收与交付

**Files**：创建 `tools/migration_parity/suite.py`、`tools/migration_parity/run_suite.sh`、`tools/migration_parity/tests/test_suite.py`；修改 `tools/migration_parity/README.md`。CI 只检查第 1 批加入的现有步骤，不再新增第二个同类步骤；approved 文件在真实审批之后另行新增。

**Interfaces**：消费 prepare_case 和 cli.main；产出总览定义的 run_scope/summarize/main。prepare 回调 `(target: str, case_id: str) -> Path`；run 回调 `(target: str, case_id: str, ticket: Path) -> dict`。实际报告必须含 case_id/target/status/capability_ids、指纹、构建/准备标识、断言/差异与执行证据。

- [x] **Step 1：先写逐用例恢复、缺失目标与 SKIP 测试。**

```python
import unittest
from pathlib import Path
from tools.migration_parity.suite import run_scope, summarize

class SuiteTests(unittest.TestCase):
    def test_prepare_before_every_case_and_target(self):
        events = []
        scope = {"scope_id": "unit", "targets": ["python", "java"],
                 "case_ids": ["one", "two"], "required_capabilities": ["unit"],
                 "claims_full_dual": False}
        def prepare(target, case_id):
            events.append(("prepare", target, case_id))
            return Path("/synthetic/ticket.json")
        def run(target, case_id, ticket):
            events.append(("run", target, case_id))
            return {"case_id": case_id, "target": target, "status": "PASS",
                    "capability_ids": ["unit"]}
        summary, code = run_scope(scope, prepare=prepare, run=run)
        self.assertEqual(code, 0)
        expected = []
        for target in ["python", "java"]:
            for case_id in ["one", "two"]:
                expected.extend([("prepare", target, case_id), ("run", target, case_id)])
        self.assertEqual(events, expected)
        self.assertFalse(summary["claims_full_dual"])

    def test_missing_java_and_skip_are_not_success(self):
        scope = {"scope_id": "unit", "targets": ["python", "java"],
                 "case_ids": ["one"], "required_capabilities": ["unit"], "claims_full_dual": False}
        report = {"case_id": "one", "target": "python", "status": "PASS", "capability_ids": ["unit"]}
        self.assertEqual(summarize(scope, [report])[1], 2)
        skipped = dict(report, target="java", status="SKIP")
        self.assertEqual(summarize(scope, [report, skipped])[1], 2)
```

上述 mock 只验证汇总/调度算法，不产生业务验收报告。实际 run 先验证核心报告格式，缺构建/指纹/角色时为 ERROR。

- [x] **Step 2：运行红灯。** `"$PY" -S -m unittest tools.migration_parity.tests.test_suite -v`，预期缺少套件编排。
- [x] **Step 3：实现 scope 汇总。** expected pairs 为 targets×case_ids；重复、额外或缺失 pair 退出 2；每个 target 覆盖 required_capabilities。输出 scope/目标/计数/missing/limitations/claims_full_dual；不能从部分 HTTP PASS 推导完整双实现。退出码 2>1>0。

```python
def expected_pairs(scope):
    return {(target, case_id) for target in scope["targets"] for case_id in scope["case_ids"]}

def report_pairs(reports):
    pairs = [(report["target"], report["case_id"]) for report in reports]
    return set(pairs), len(pairs) != len(set(pairs))
```

- [x] **Step 4：实现逐 case 入口。** run_suite.sh 复用 prepare wrapper 的解释器/repo 定位，exec tools.migration_parity.suite，设置可执行权限。支持 record/selfcheck/compare，参数 --runtime DIR --scope NAME --out DIR；selfcheck/compare 增加 --baseline DIR。读取固定 requests/scopes.json，不执行任意 shell 字符串。先检查 scope/全部目标可用性，再按 targets→cases：prepare → 从 runtime.env 白名单键传专用 JWT 给核心 → CLI → 收集安全报告。每次 prepare ID 独立，失败也必须返回该 pair 的 ERROR/DIFF。

record 的 --out 为新建 out/runs/<target>/<case_id>；编排器安全且不覆盖地收集 bundle 到 out/candidates/<case_id>.json，多目标再加 target 子目录。报告进 out/reports，汇总为 out/summary.json；整个 out 必须新建，不注入 runtime.env 其他字段。

- [x] **Step 5：运行完整自测和 CI 配置检查。**

```bash
PY="$("$HOME/.local/bin/penv" --path)"
export TMPDIR="$PI_SCRATCH_DIR"
"$PY" -S -m unittest discover -s tools/migration_parity/tests -t . -v
bash -n tools/migration_parity/prepare_environment.sh tools/migration_parity/run_suite.sh
```

第 1 批加入的标准库测试步骤应自动覆盖新增测试；不添加供应商凭据或 Docker 冒烟工作流，保留现有门禁。没有实际运行远程 CI 时只记录本地测试与 CI 配置检查。

- [ ] **Step 6：授权后录制并同侧重复。** 先检查第 5 批环境验收记录；若此前 runtime 已销毁，用新 scratch 目录初始化。下列命令只用于实施阶段：

```bash
export PARITY_PYTHON="$("$HOME/.local/bin/penv" --path)"
RUNTIME="$PI_SCRATCH_DIR/parity-runtime"
tools/migration_parity/run_suite.sh --help
tools/migration_parity/prepare_environment.sh init --runtime "$RUNTIME"
tools/migration_parity/prepare_environment.sh build --runtime "$RUNTIME"
tools/migration_parity/run_suite.sh record --runtime "$RUNTIME" --scope python-smoke-v1 --out "$PI_SCRATCH_DIR/parity-record"
tools/migration_parity/run_suite.sh selfcheck --runtime "$RUNTIME" --scope python-smoke-v1 --baseline "$PI_SCRATCH_DIR/parity-record/candidates" --out "$PI_SCRATCH_DIR/parity-selfcheck"
```

runtime 已正确初始化时先 status，不重复 init。旧输出目录存在就换新的 scratch 子目录，不覆盖原证据。每个 case 自动先恢复再执行；检查真实 401/403、写后 GET、409 后保持原值和 PDF 哈希；Java 不纳入本次 scope 的 PASS 数。

- [x] **Step 7：人工批准基线。** 用户明确批准十个候选及动态时间规则，随后授权发布；正式基线含真实审批引用与记录时间，响应／指纹／规则均与候选一致。
- [x] **Step 8：批准后重新准备并比较，最后检查/销毁专属资源。** 10 用例 compare 退出码 0，project 容器／网络／卷均无残留、18000 释放。

```bash
tools/migration_parity/run_suite.sh compare --runtime "$RUNTIME" --scope python-smoke-v1 --baseline tools/migration_parity/recordings/approved --out "$PI_SCRATCH_DIR/parity-compare"
tools/migration_parity/prepare_environment.sh status --runtime "$RUNTIME"
tools/migration_parity/prepare_environment.sh destroy --runtime "$RUNTIME"
```

十个 Python case 均符合断言和批准基线；工具级故意响应改动能定位差异，指纹不符请求前拒绝；真实恢复前后 fixture 一致、prepare ID 不同。只写“Python 冒烟范围已验证”，不写“双后端验收通过”。审批需要跨会话时可先销毁专属资源，保留 scratch 候选/证据；下一次重建并重新准备，不沿用过期票据。

- [ ] **Step 9：整理交付说明并按授权提交。** README 含 scope/命令/模块图、标签/端口/卷、重置/崩溃恢复、凭据来源、审批停点、退出码、自测和未覆盖项；实际结果另写报告，原始日志留 scratch。

```bash
git add tools/migration_parity/suite.py tools/migration_parity/run_suite.sh tools/migration_parity/tests/test_suite.py tools/migration_parity/README.md
git commit -m "feat(契约工具): 串联套件与真实Python验收"
```

批准基线另作逻辑提交，逐个 add 实际批准文件，不夹带 runtime.env、原始报告或无关改动。

## 本批完成条件

1. 套件正反例及此前全部标准库测试通过；记录实际命令和结果。
2. 十个真实 Python 用例完成 record/selfcheck；审批后 compare 通过。未审批时只算实现/候选录制完成，不算基线验收完成。
3. 隔离环境可重复恢复；资源清理不触及日常服务。
4. 报告区分资产自测、工具机制、真实 Python、未执行 Java；不包含全量 C/R 或模式切换的完成声明。

当前仅编写计划，工具代码、CI 改动、上述实测及提交均未执行。
