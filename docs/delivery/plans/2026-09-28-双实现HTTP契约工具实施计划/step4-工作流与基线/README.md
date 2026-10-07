# 双实现 HTTP 契约工作流与基线实施计划

> **执行说明**：第 4 批；前置为第 1–3 批。保留原 Task 5/6 编号。本批用本地测试服务闭环，不要求同时建成真实验收环境。

**Goal / 目标：** 交付工作流、动态引用、轮询、环境票据验证、候选/基线存储与单用例 CLI。

**Architecture / 架构：** 工作流消费 HTTP 回调与比较器；CLI 先校验/消费环境票据，再执行并安全输出。本批的虚构票据只验证工具，真实准备证据由第 5 批产生。

**Tech Stack / 技术栈：** Python 3.11+、标准库文件操作、unittest、可控时钟与 HTTP 测试服务。

**Spec / 设计依据：** [工具设计](../../../specs/2026-09-27-Java迁移HTTP录制对比工具设计.md)；[总览](../README.md)第 4 节；[请求与比较计划](../step3-请求与比较/README.md)。

**日期：** 2026-09-28。**状态：** Task 5/6 已实现并完成本地工具验收，185 项标准库测试、Ruff 与交付检查通过；单次评审的 4 项缺陷已修复并回归。源码起点 `ec061d0`；本轮未暂存或提交，真实环境未验收，详见[实施记录](../../../reports/2026-09-28-双实现HTTP契约工作流与基线实施记录.md)。

## Global Constraints / 全局约束

- 继承总览全部约束；纯标准库，不访问日常服务、数据库或供应商。
- “核心一次执行一个独立用例或工作流，由 `--case-id` 指定”；变量不跨 case 继承。
- “不提供自动接受差异的 `--update-baseline`”；record 不覆盖 approved，compare 不写基线。
- 无真实环境时只登记工具自测；不将虚构票据、本地 mock 或临时审批标记当作业务验收证据。

## Review Focus / 本批测试

对应[测试清单](../step1-测试先行/README.md)：错对象/重复捕获拒绝；必达暂停点不得漏过；票据不符或重复消费在请求前失败；秘密不进入 CLI 出口；缺失执行/环境错误不能返回成功。

## Task 5：显式工作流、动态引用和可重复轮询

**Files**：创建 `tools/migration_parity/workflow.py`、`tests/test_workflow.py`；修改 `tests/support.py` 增加纯内存 clock/响应辅助。未写全路径的文件均位于 `tools/migration_parity/`。

**Interfaces**：消费格式展开、比较器及 send_request；产出 resolve_request、execute_case。每 case 重建变量表；最终响应进 responses，轮询观测进 observations。

- [x] **Step 1：先写类型保持与错误对象引用测试。**

```python
import copy
import unittest
from tools.migration_parity.workflow import resolve_request, execute_case
from tools.migration_parity.model import HttpResponse
from tools.migration_parity.format import canonical_bytes
from tools.migration_parity.tests.support import BASE_CASE

class WorkflowTests(unittest.TestCase):
    def test_capture_preserves_identity(self):
        request = {"method": "PATCH", "path": "/api/v1/papers/${paper}",
            "query": {}, "headers": {}, "identity": "admin",
            "body": {"json": {"version": {"$var": "revision"}}}}
        resolved = resolve_request(request, {"paper": "a/b", "revision": 2})
        self.assertTrue(resolved["path"].endswith("a%2Fb"))
        self.assertIs(type(resolved["body"]["json"]["version"]), int)
        case = copy.deepcopy(BASE_CASE)
        for key in ("request", "expect", "compare"):
            case.pop(key)
        case["steps"] = [
            {"step_id": "create", "request": BASE_CASE["request"],
             "expect": {"status": 200}, "compare": BASE_CASE["compare"],
             "capture": {"job": {"path": "$.id", "type": "uuid"}}},
            {"step_id": "read", "request": BASE_CASE["request"],
             "expect": {"status": 200, "assertions": [
                 {"path": "$.id", "op": "eq_var", "value": "job"}]},
             "compare": BASE_CASE["compare"]},
        ]
        ids = iter(["00000000-0000-0000-0000-000000000001",
                    "00000000-0000-0000-0000-000000000002"])
        def respond(request):
            return HttpResponse(200, {"content-type": "application/json"},
                                canonical_bytes({"id": next(ids)}))
        result = execute_case(case, respond, monotonic=lambda: 0, sleep=lambda seconds: None)
        self.assertTrue(result["issues"])
```

- [x] **Step 2：写轮询漏采与必达测试。** 加入同一测试文件：

```python
class PollTests(unittest.TestCase):
    def run_states(self, states, required):
        ticks = [0.0]
        def sleep(seconds):
            ticks[0] += seconds
        pending = iter(states)
        last = [states[-1]]
        def respond(request):
            last[0] = next(pending, last[0])
            return HttpResponse(200, {"content-type": "application/json"},
                                canonical_bytes({"status": last[0]}))
        case = copy.deepcopy(BASE_CASE)
        for key in ("request", "expect", "compare"):
            case.pop(key)
        case["steps"] = [{"step_id": "poll", "request": BASE_CASE["request"],
            "expect": {"status": 200, "json_paths": {"$.status": "done"}},
            "compare": BASE_CASE["compare"],
            "poll": {"state_paths": ["$.status"],
                "order": [["queued"], ["running"], ["review"], ["done"]],
                "required": required, "until": {"$.status": "done"},
                "interval_ms": 10, "timeout_ms": 50}}]
        return execute_case(case, respond, monotonic=lambda: ticks[0], sleep=sleep)

    def test_poll_required_checkpoint(self):
        self.assertEqual(self.run_states(["queued", "done"], [])["issues"], [])
        self.assertTrue(self.run_states(["queued", "done"], [["review"]])["issues"])
        self.assertEqual(self.run_states(["review", "done"], [["review"]])["issues"], [])
        self.assertTrue(self.run_states(["running", "queued", "done"], [])["issues"])
        self.assertTrue(self.run_states(["queued"], [])["issues"])
```

- [x] **Step 3：运行红灯。** `"$PY" -S -m unittest tools.migration_parity.tests.test_workflow -v`，已观察缺少执行器。
- [x] **Step 4：实现替换与捕获。** JSON 仅替换精确 `$var` 对象，不全局替换其他字符串；path 逐标量 URL 编码（编码后仍受 transport 安全校验，编码斜线不放行）；query/form 用明确标量类型。capture 唯一命中并验证类型，不能第二次赋同变量。先断言、捕获并验证 alias，再生成快照；逻辑别名为 `{"logical_id":变量名}`，只在声明路径使用，实际 UUID 合法性先验证。

```python
from urllib.parse import quote
from tools.migration_parity.model import ToolError

def variable_value(name, variables):
    if name not in variables:
        raise ToolError("VARIABLE_UNDEFINED")
    return variables[name]

def path_variable(name, variables):
    value = variable_value(name, variables)
    if isinstance(value, (dict, list)) or value is None:
        raise ToolError("PATH_VARIABLE_TYPE")
    return quote(str(value), safe="")
```

- [x] **Step 5：实现轮询状态机。** 每次先检查 HTTP 状态与状态路径；未知状态/倒退产生业务差异。仅达到 until 的最终响应执行完整 expect/compare/capture；终态缺 required 仍失败。超时为 POLL_TIMEOUT、退出 1；连接/读取错误仍退出 2。将 remaining 预算传给 HTTP closure，内部 request 键 `_remaining_s` 不允许从用例 schema 输入。
- [x] **Step 6：运行绿灯与写读链。** 两个测试类通过；内存响应器先接受 PATCH `{version:2}` 再 GET，验证值已改变；错误 revision、重复捕获均失败。required 暂停点后的确认是显式下一步 HTTP，不由工具自动确认。
- [ ] **Step 7：按授权提交。** 本次授权仅实现与验证，不暂存、不提交；以下命令未执行。

```bash
git add tools/migration_parity/workflow.py tools/migration_parity/tests/test_workflow.py tools/migration_parity/tests/support.py
git commit -m "feat(契约工具): 支持显式工作流与异步检查点"
```

## Task 6：环境票据、候选基线与完整 CLI 闭环

**Files**：创建 `tools/migration_parity/evidence.py`、`records.py`、`tests/test_records.py`、`tests/test_cli.py`、`recordings/approved/README.md`；修改 cli/support/README。

**Interfaces**：消费原 Task 1–5 的接口；产出 claim_environment、save_candidate、load_baseline、compare_bundle、cli.main。第 5 批补充实际准备与执行期互斥；本批不称真实环境就绪。

票据字段固定为：schema_version=1、environment_id、prepare_id、case_id、target、origin、prepared_at、expires_at、contract_revision、fixture_set、dependency_profile、schema_heads、case_sha256、fixture_sha256、evidence_sha256、evidence_file、build(kind/revision/image_id)、roles(api/worker/beat)、auth_bypass=false。SHA256 为 64 位小写十六进制；真实 schema_heads 必须从库读回。

- [x] **Step 1：先写绑定、漂移和一次消费测试。**

```python
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from tools.migration_parity.evidence import claim_environment
from tools.migration_parity.model import ToolError

def environment_ticket(directory):
    evidence = directory / "readback.json"
    evidence.write_text('{"fixture":"synthetic-only"}')
    expected = {"contract_revision": "smoke-v1", "fixture_set": "papers-v1",
        "dependency_profile": "none-v1", "schema_heads": ["unit-head"],
        "case_sha256": "a" * 64, "fixture_sha256": "b" * 64}
    ticket = {"schema_version": 1, "environment_id": "unit-env", "prepare_id": "unit-run",
        "case_id": "A-health-001", "target": "python", "origin": "http://127.0.0.1:18000",
        "prepared_at": 1000, "expires_at": 1300, **expected,
        "evidence_sha256": hashlib.sha256(evidence.read_bytes()).hexdigest(),
        "evidence_file": "readback.json", "build": {"kind": "python-api", "revision": "unit", "image_id": "unit"},
        "roles": {"api": "python", "worker": None, "beat": None}, "auth_bypass": False}
    path = directory / "environment.json"
    path.write_text(json.dumps(ticket))
    (directory / "current-prepare.json").write_text(json.dumps({"prepare_id": "unit-run"}))
    return path, expected

class EvidenceTests(unittest.TestCase):
    def test_environment_is_bound_and_single_use(self):
        with tempfile.TemporaryDirectory() as raw:
            path, expected = environment_ticket(Path(raw))
            for bad_target, bad_case in [("java", "A-health-001"), ("python", "other")]:
                with self.assertRaises(ToolError):
                    claim_environment(path, target=bad_target, case_id=bad_case, expected=expected, now=1001)
            altered = dict(expected, fixture_sha256="c" * 64)
            with self.assertRaises(ToolError):
                claim_environment(path, target="python", case_id="A-health-001", expected=altered, now=1001)
            claim_environment(path, target="python", case_id="A-health-001", expected=expected, now=1001)
            with self.assertRaises(ToolError):
                claim_environment(path, target="python", case_id="A-health-001", expected=expected, now=1001)

class SupersededTicketTests(unittest.TestCase):
    def test_old_ticket_is_rejected_after_prepare_changes(self):
        with tempfile.TemporaryDirectory() as raw:
            directory = Path(raw)
            path, expected = environment_ticket(directory)
            (directory / "current-prepare.json").write_text('{"prepare_id":"new-run"}')
            with self.assertRaises(ToolError):
                claim_environment(path, target="python", case_id="A-health-001", expected=expected, now=1001)
            self.assertFalse(Path(str(path) + ".used").exists())
```

- [x] **Step 2：写 CLI 全局错误出口测试。** `tests/test_cli.py`：

```python
import contextlib
import io
import unittest
from unittest.mock import patch
from tools.migration_parity.cli import main

class CliTests(unittest.TestCase):
    def test_cli_error_is_sanitized(self):
        sentinel = "synthetic-secret-in-exception"
        stdout, stderr = io.StringIO(), io.StringIO()
        args = ["record", "--target", "python", "--case-id", "A-health-001",
                "--cases", "/missing/cases.json", "--environment", "/missing/env.json",
                "--out", "/missing/candidate"]
        with patch("tools.migration_parity.cli.Path.read_bytes", side_effect=OSError(sentinel)), \
             contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = main(args)
        self.assertEqual(code, 2)
        self.assertNotIn(sentinel, stdout.getvalue() + stderr.getvalue())
```

- [x] **Step 3：运行红灯。** `"$PY" -S -m unittest tools.migration_parity.tests.test_records tools.migration_parity.tests.test_cli -v`，已观察 evidence/records 缺失或 CLI 未连通，不请求日常 API。
- [x] **Step 4：先校验再消费票据。** evidence 必须在同目录，拒绝逃逸/symlink；核对哈希、case/target、有效期、角色、auth_bypass=false、expected 指纹与 current-prepare.json。旧 prepare_id 即使未过期也拒绝。以 `os.open(str(path)+".used", O_CREAT|O_EXCL|O_WRONLY, 0o600)` 原子消费；崩溃/网络失败不删除 used，必须重新准备。不能仅按 --target 改写 build/roles。
- [x] **Step 5：实现存储。** bundle 为 `<case_id>.json`，含 format_version=1、case_id、source_target、state(candidate/approved)、approval、fingerprints、responses、applied_rules、limitations。candidate.approval=null，approved 必须有非空 reference 与合法带时区 reviewed_at。record 只写新的候选目录，拒绝 approved 及其 symlink、不覆盖同名候选；compare 仅加载 approved；selfcheck 可用 candidate，但 target/case/指纹必须一致。规则变化改变 case 指纹。
- [x] **Step 6：接通单用例 CLI。** 参数/用例校验 → 基线读取 → 指纹核对 → 消费票据 → 从显式 PARITY_JWT_SECRET 读取测试密钥 → 工作流 → 安全报告 → 退出码。record 的 expected 来源为本次用例及实际环境 evidence 中 schema_heads/fixture_sha256；compare/selfcheck 还匹配 bundle。缺密钥不回退 .env，none 无需签发。已知错误映射稳定 code，未知错误仅 INTERNAL_TOOL_ERROR；覆盖 argparse.error，避免回显含秘密参数。断言/敏感输出失败只能写失败报告，不能生成可批准候选。

```python
def exit_code(statuses):
    allowed = {"PASS", "PASS_WITH_EXCEPTION", "DIFF", "ERROR", "SKIP", "INCONCLUSIVE"}
    if not statuses or any(s not in allowed for s in statuses):
        return 2
    if any(s in {"ERROR", "SKIP", "INCONCLUSIVE"} for s in statuses):
        return 2
    if any(s == "DIFF" for s in statuses):
        return 1
    return 0
```

仅 PASS/PASS_WITH_EXCEPTION 可退出 0；首期不实现 --allow-version-drift，未知开关退出 2；不因两边同样请求失败而自动通过。

- [x] **Step 7：以本地 serve 做闭环正反例。** 健康响应录制 candidate → 新票据 selfcheck → 测试中显式构造临时 approved → compare。响应改为 status=wrong 必须退出 1；样本指纹改变退出 2 且 handler calls=0；敏感字段不进入报告、运行失败；已有候选不覆盖。测试不生成正式 approved。
- [ ] **Step 8：累计自测后按授权提交。** 累计自测已通过；本次不暂存、不提交，以下 git 命令未执行。

```bash
"$PY" -S -m unittest discover -s tools/migration_parity/tests -t . -v
git add tools/migration_parity/evidence.py tools/migration_parity/records.py tools/migration_parity/cli.py tools/migration_parity/tests/test_records.py tools/migration_parity/tests/test_cli.py tools/migration_parity/tests/support.py tools/migration_parity/recordings/approved/README.md tools/migration_parity/README.md
git commit -m "feat(契约工具): 打通环境票据与候选基线验收"
```

## 本批验收与停止点

```bash
PY="$("$HOME/.local/bin/penv" --path)"
export TMPDIR="$PI_SCRATCH_DIR"
"$PY" -S -m unittest tools.migration_parity.tests.test_workflow tools.migration_parity.tests.test_records tools.migration_parity.tests.test_cli -v
"$PY" -S -m unittest discover -s tools/migration_parity/tests -t . -v
```

单用例 CLI 的工具级正反例已通过，无正式基线或业务数据写入；最终交付检查与单次评审结果见实施记录。下一批[隔离环境](../step5-隔离环境/README.md)未开始，不自动执行。
