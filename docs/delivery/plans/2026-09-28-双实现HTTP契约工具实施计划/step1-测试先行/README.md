# 双实现 HTTP 契约测试先行计划

> **执行说明**：这是第 1 批，优先实施；完成本批即可停下，不自动接着实现工具。按当前可用的 `executing-plans` 或经用户选定的执行方式推进，不自动提交。

**Goal / 目标：** 先交付可独立运行的测试夹具、固定样本、十个 HTTP 契约用例及标准库 CI，为后续实现提供明确预期。

**Architecture / 架构：** 测试资产先于执行器落地；本批只用标准库检查资产、样本和本地测试服务器，不导入尚未实现的工具模块。后续各批按“增加对应测试 → 红灯 → 实现 → 绿灯”推进。

**Tech Stack / 技术栈：** Python 3.11+、`unittest`、标准库 HTTP 测试服务、JSON、现有 GitHub Actions。

**Spec / 设计依据：** [HTTP 契约工具设计](../../../specs/2026-09-27-Java迁移HTTP录制对比工具设计.md)；共同类型、格式及限额见[实施总览](../README.md)。

**日期：** 2026-09-28。**状态：** 已按用户要求实施 T1–T3，15 项标准库资产测试通过，CI 测试步骤已加入；未执行远端 CI 或真实业务 HTTP，未提交。执行证据见[实施记录](../../../reports/2026-09-28-双实现HTTP契约测试先行实施记录.md)。

## Global Constraints / 全局约束

- 继承实施总览的全部全局约束；“Python 3.11+，只使用标准库；不导入后端业务模块或数据库驱动”。
- 不改造或删除现有 `backend/tests/`，不机械翻译成 Java 测试；只提取首批范围所需的输入、规则和预期。
- 不启动 Docker/业务服务，不访问日常数据库、Redis、storage 或外部供应商，不加载 `.env`。
- “不使用 `AUTH_BYPASS_FOR_TEST`”；用例只声明身份，真实 JWT 在第 2 批实现、第 6 批实测。
- 本批不存在业务响应录制或 approved 基线；JSON 合法、样本确定性通过，不等于 Python/Java 接口通过。
- 不预先提交一整套因实现缺失而无法导入的测试，也不使用 `skip`/`expectedFailure` 掩盖缺失实现。每个测试文件在其所属批次完成红绿闭环。

## Review Focus / 测试优先级与归属

以下是跨批测试的统一清单；测试代码仍随对应实现批次落地，不重复维护另一套断言。

| 优先级 / 首次执行 | 测试文件（均在 `tools/migration_parity/tests/`） | 必须固定的行为 |
|---|---|---|
| P0 / 第 1 批 | `test_support.py`、`test_seed.py`、`test_cases.py` | 夹具互不污染、本地服务可关闭、PDF 确定性、十个用例和样本一致 |
| P0 / 第 2 批 | `test_format.py`、`test_security.py`；增强 `test_cases.py` | 严格 schema、缺失/null、精确数值、JWT 声明/签名、短密钥拒绝、秘密不进入输出 |
| P0 / 第 3 批 | `test_http.py`、`test_compare.py` | 重定向不跟随、POST 不重发、总 deadline、响应上限、类型/数组/LaTeX/二进制差异 |
| P0 / 第 4 批 | `test_workflow.py`、`test_records.py`、`test_cli.py` | 动态 ID 不串对象、必达审核点不跳过、票据绑定与一次消费、候选不覆盖、错误出口脱敏 |
| P0 / 第 5 批 | `test_environment.py`；增强 `test_seed.py`、`test_records.py` | 外来资源在操作前拒绝、参数化 SQL、独立读回、逐用例重置、进行中执行保护 |
| P0 / 第 6 批 | `test_suite.py` | 每目标/用例先恢复、缺报告/缺 Java/SKIP 不当作通过 |
| 隔离实测 / 第 6 批 | `requests/python-smoke.json` + 审阅后的预期 | 真实 JWT 401/403、详情/空值/空列表、PDF、编辑后读取、409 后不发生写入 |

五个重点失败场景按本表验收：秘密泄露（第 2/4 批）、慢响应/重定向/重复 POST（第 3 批）、错误或重用环境票据（第 4 批）、动态 ID/必达检查点（第 4 批）、误操作日常资源（第 5 批）。它们不能因本批资产测试通过而登记为已验证。

## 测试复用范围

在拟建 `tools/migration_parity/tests/README.md` 中记录首批能力、源测试/源码、可复用断言、需替换依赖和后续验证批次。只盘点本次范围，不以全量历史测试清理作为开工前置条件。

| 来源 | 复用方式 |
|---|---|
| `backend/tests/conftest.py` 的 `client` | 当前使用 ASGITransport、数据库会话及身份覆盖；不能仅改 base_url。新契约用例通过真实 HTTP + 隔离已提交样本 + JWT 执行 |
| `backend/tests/test_paper_api.py` 及试卷 API/服务源码 | 筛选详情、空值、编辑、冲突等输入和业务断言；不搬运 Python 会话对象或 monkeypatch |
| `backend/tests/test_review_text.py` 等直接函数测试 | 保留 Python 原测试；输入和文本/LaTeX 规则可在相应业务阶段复用，不宣称已经验证 Java |
| PDF/识别/导入专属测试 | 继续验证 Python；Java/gRPC 接入测试属于后续 R 阶段，不扩大本批十用例范围 |

## Task T1：测试包、独立夹具与复用清单

**Files**：创建 `tools/__init__.py`、`tools/migration_parity/__init__.py`、`tools/migration_parity/tests/__init__.py`、`tools/migration_parity/tests/support.py`、`tools/migration_parity/tests/test_support.py`、`tools/migration_parity/tests/README.md`、`tools/migration_parity/README.md`。

**Interfaces**：无工具实现前置；产出 `BASE_CASE`、`case_document() -> dict`、`serve(handler)` 上下文管理器。复用清单不是另一份可编辑预期源，具体请求以 `requests/` 为准。

- [x] **Step 1：写夹具隔离与本地服务测试。** 创建空包文件，将以下内容写入 `test_support.py`；此时不创建 format/model 的空壳。

```python
import unittest
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler
from urllib.parse import urlsplit
from tools.migration_parity.tests.support import case_document, serve

class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        return None
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

class SupportTests(unittest.TestCase):
    def test_case_documents_are_independent(self):
        first, second = case_document(), case_document()
        first["cases"][0]["expect"]["status"] = 500
        self.assertEqual(second["cases"][0]["expect"]["status"], 200)

    def test_local_server_answers(self):
        with serve(Handler) as origin:
            url = urlsplit(origin)
            connection = HTTPConnection(url.hostname, url.port, timeout=2)
            try:
                connection.request("GET", "/api/v1/health")
                response = connection.getresponse()
                self.assertEqual((response.status, response.read()), (200, b"ok"))
            finally:
                connection.close()
```

- [x] **Step 2：运行红灯。** `"$PY" -S -m unittest tools.migration_parity.tests.test_support -v`；应因缺少 support 失败，而非第三方依赖或业务服务不可用。
- [x] **Step 3：实现纯标准库 support。** 本地服务只属于工具测试，不能被登记为 Python/Java 业务实现。

```python
import copy
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from threading import Thread

BASE_CASE = {
    "case_id": "A-health-001", "capability_ids": ["health"], "unit": "A",
    "coverage_class": "dual", "description": "健康检查",
    "isolation": "fresh_fixture", "limitations": [],
    "request": {"method": "GET", "path": "/api/v1/health", "query": {},
                "headers": {"Accept": "application/json"}, "identity": "none"},
    "expect": {"status": 200, "json_paths": {"$.status": "ok"}},
    "compare": {"mode": "json", "header_names": ["content-type"],
                "ignore_paths": [], "allow_extra_paths": []},
}

def case_document():
    return {"schema_version": 1, "contract_revision": "smoke-v1",
            "fixture_set": "papers-v1", "cases": [copy.deepcopy(BASE_CASE)]}

@contextmanager
def serve(handler):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
```

- [x] **Step 4：运行绿灯并登记复用边界。** 重跑 test_support；README 写清当前只有测试资产，不存在 record/compare 能力。tests/README 按上表登记首批来源、Python 内部依赖以及真实 HTTP 的替换要求。
- [x] **Step 5：形成可停止的交付点。** 只在授权后提交以上七个文件，提交主题为 `test(契约工具): 建立独立夹具与测试复用清单`；不提交未通过的中间态。本轮交付点已形成，未获提交授权，未提交。

## Task T2：确定性 PDF 与人工数据

**Files**：创建 `tools/migration_parity/fixtures/__init__.py`、`tools/migration_parity/fixtures/build_pdf.py`、`tools/migration_parity/fixtures/papers.json`、`tools/migration_parity/tests/test_seed.py`。

**Interfaces**：产出 `build_pdf() -> bytes` 与 `papers-v1` 定义；第 5 批消费这些资产执行入库与独立读回。本批没有 seed 数据库动作。

- [x] **Step 1：写确定性测试。**

```python
import hashlib
import unittest
from tools.migration_parity.fixtures.build_pdf import build_pdf

class SeedTests(unittest.TestCase):
    def test_pdf_is_deterministic_and_indexed(self):
        first, second = build_pdf(), build_pdf()
        self.assertEqual(first, second)
        self.assertTrue(first.startswith(b"%PDF-1.4\n"))
        self.assertTrue(first.endswith(b"%%EOF\n"))
        offset = int(first.split(b"startxref\n")[1].splitlines()[0])
        self.assertEqual(first[offset:offset + 4], b"xref")
        self.assertEqual(len(hashlib.sha256(first).hexdigest()), 64)
```

- [x] **Step 2：运行红灯。** `"$PY" -S -m unittest tools.migration_parity.tests.test_seed -v`，预期缺少 PDF 生成器。
- [x] **Step 3：实现固定 PDF。** 不加入时间、随机 ID 或本机字体路径；这只是已有文件下载样本，不表示跑过导入。

```python
def build_pdf():
    stream = b"BT /F1 12 Tf 20 100 Td (Parity sample: 1+1=2) Tj ET\n"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"endstream",
    ]
    output = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for index, body in enumerate(objects, 1):
        offsets.append(len(output))
        output.extend(f"{index} 0 obj\n".encode() + body + b"\nendobj\n")
    xref = len(output)
    output.extend(f"xref\n0 {len(offsets)}\n".encode())
    output.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        output.extend(f"{offset:010d} 00000 n \n".encode())
    output.extend(f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return bytes(output)
```

`fixtures/papers.json` 完整内容：

```json
{
  "fixture_set": "papers-v1",
  "created_at": "2026-01-01T00:00:00+00:00",
  "file": {"id": "10000000-0000-0000-0000-000000000001", "storage_key": "parity/fixed.pdf", "filename": "parity-fixed.pdf"},
  "papers": [
    {"id": "20000000-0000-0000-0000-000000000001", "paper_title": "契约样本甲", "with_pdf": true},
    {"id": "20000000-0000-0000-0000-000000000002", "paper_title": "契约样本乙", "with_pdf": false}
  ]
}
```

- [x] **Step 4：绿灯与交付。** 重跑 test_seed；将生成字节临时写到 scratch，复核 xref 对象偏移，不向真实 storage 写文件。授权后仅提交本任务四个文件，主题为 `test(契约工具): 固定人工试卷与确定性PDF样本`。本轮未提交。

## Task T3：提前固定十个用例、范围与 CI

**Files**：创建 `tools/migration_parity/requests/python-smoke.json`、`tools/migration_parity/requests/scopes.json`、`tools/migration_parity/tests/test_cases.py`；修改 `tools/migration_parity/README.md`、`.github/workflows/ci.yml`。

**Interfaces**：产出 `python-smoke-v1`，仅 targets=[python]，claims_full_dual=false。此处是原 Task 9 的用例准备；严格 schema 测试在第 2 批接入，真实执行在第 6 批完成。

- [x] **Step 1：写不依赖执行器的资产检查。** 本批用标准库 JSON 读取；不提前 import format，也不把这项检查当作完整 schema 校验。

```python
import hashlib
import json
import unittest
from pathlib import Path
from tools.migration_parity.fixtures.build_pdf import build_pdf

class CaseCatalogTests(unittest.TestCase):
    def test_initial_scope_is_explicit(self):
        root = Path("tools/migration_parity")
        document = json.loads((root / "requests/python-smoke.json").read_bytes())
        cases = document["cases"]
        self.assertEqual(len(cases), 10)
        self.assertEqual(len({c["case_id"] for c in cases}), 10)
        self.assertTrue(all(c["coverage_class"] == "dual" for c in cases))
        self.assertTrue(all(c["isolation"] == "fresh_fixture" for c in cases))
        scope = json.loads((root / "requests/scopes.json").read_bytes())["python-smoke-v1"]
        self.assertEqual(scope["targets"], ["python"])
        self.assertFalse(scope["claims_full_dual"])
        self.assertEqual(scope["case_ids"], [c["case_id"] for c in cases])
        self.assertEqual(set(scope["required_capabilities"]),
                         {cap for c in cases for cap in c["capability_ids"]})
        by_id = {c["case_id"]: c for c in cases}
        pdf = by_id["A-paper-pdf-001"]["expect"]
        self.assertEqual(pdf["bytes_sha256"], hashlib.sha256(build_pdf()).hexdigest())
        self.assertEqual(pdf["bytes_length"], len(build_pdf()))
        steps = by_id["B-paper-edit-001"]["steps"]
        self.assertEqual([s["step_id"] for s in steps],
                         ["before", "patch", "read", "conflict", "unchanged"])
        self.assertEqual(steps[3]["expect"]["status"], 409)
        self.assertEqual(steps[4]["expect"]["json_paths"]["$.version"], 2)
```

- [x] **Step 2：运行红灯。** `"$PY" -S -m unittest tools.migration_parity.tests.test_cases -v`，应因用例文件缺失失败。
- [x] **Step 3：生成用例数据。** 以下构造代码仅在实施 scratch 中运行；用 `json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))` 得到 JSON，再用文件写入工具保存。长期事实源只有 JSON，不保留第二套生成脚本。

```python
import copy
import hashlib
from tools.migration_parity.fixtures.build_pdf import build_pdf

P1 = "20000000-0000-0000-0000-000000000001"
P2 = "20000000-0000-0000-0000-000000000002"

def make_smoke_suite():
    comparison = {"mode": "json", "header_names": ["content-type"],
                  "ignore_paths": [], "allow_extra_paths": []}
    def request(method, path, identity="admin", body=None):
        result = {"method": method, "path": path, "query": {},
                  "headers": {"Accept": "application/json"}, "identity": identity}
        if body is not None:
            result["body"] = {"json": body}
        return result
    def case(case_id, capability, req, expect):
        return {"case_id": case_id, "capability_ids": [capability], "unit": case_id[0],
                "coverage_class": "dual", "description": capability,
                "isolation": "fresh_fixture", "limitations": [],
                "request": req, "expect": expect, "compare": copy.deepcopy(comparison)}
    cases = [
        case("A-health-001", "health", request("GET", "/api/v1/health", "none"),
             {"status": 200, "json_paths": {"$.status": "ok"}}),
        case("A-auth-missing-001", "auth", request("GET", "/api/v1/papers", "none"),
             {"status": 401, "json_paths": {"$.error.code": "INVALID_TOKEN"}}),
        case("A-auth-expired-001", "auth", request("GET", "/api/v1/papers", "expired"),
             {"status": 401, "json_paths": {"$.error.code": "INVALID_TOKEN", "$.error.message": "Token has expired"}}),
        case("B-admin-denied-001", "auth", request("POST", "/api/v1/papers/batch-delete", "user", {"paper_ids": [P1]}),
             {"status": 403, "json_paths": {"$.error.code": "PERMISSION_DENIED"}}),
        case("A-paper-detail-001", "paper-detail", request("GET", f"/api/v1/papers/{P1}"),
             {"status": 200, "json_paths": {"$.id": P1, "$.paper_title": "契约样本甲", "$.version": 1,
              "$.grade": None, "$.question_count": 0, "$.current_result_job_id": None}}),
        case("A-paper-null-001", "paper-detail", request("GET", f"/api/v1/papers/{P2}"),
             {"status": 200, "json_paths": {"$.source_info.standard_file_id": None, "$.source_info.content_hash": None}}),
        case("A-paper-list-empty-001", "paper-list", request("GET", "/api/v1/papers"),
             {"status": 200, "json_paths": {"$.items": [], "$.total": 0, "$.page": 1, "$.page_size": 20}}),
        case("A-paper-not-found-001", "paper-detail", request("GET", "/api/v1/papers/20000000-0000-0000-0000-000000000099"),
             {"status": 404, "json_paths": {"$.error.code": "RESOURCE_NOT_FOUND", "$.error.message": "Paper not found"},
              "assertions": [{"path": "$.error.details", "op": "absent"}]}),
    ]
    pdf = case("A-paper-pdf-001", "paper-file", request("GET", f"/api/v1/papers/{P1}/standard-pdf"),
               {"status": 200, "headers": {"content-type": "application/pdf"},
                "bytes_sha256": hashlib.sha256(build_pdf()).hexdigest(), "bytes_length": len(build_pdf())})
    pdf["compare"]["mode"] = "bytes"
    pdf["compare"]["header_names"] = ["content-type", "content-disposition"]
    cases.append(pdf)
    changing = copy.deepcopy(comparison)
    changing["ignore_paths"] = [{"path": "$.updated_at", "reason": "由数据库产生的本次更新时间",
        "approval": "papers-v1动态时间规则：随基线一同审阅"}]
    edited_expect = {"status": 200, "json_paths": {"$.id": P1, "$.version": 2, "$.paper_title": "契约样本甲-改"},
                     "assertions": [{"path": "$.updated_at", "op": "iso8601"}]}
    edit = {"case_id": "B-paper-edit-001", "capability_ids": ["paper-edit"], "unit": "B",
            "coverage_class": "dual", "description": "编辑后读取及陈旧版本拒绝",
            "isolation": "fresh_fixture", "limitations": [], "steps": [
        {"step_id": "before", "request": request("GET", f"/api/v1/papers/{P1}"),
         "expect": {"status": 200, "json_paths": {"$.version": 1}}, "compare": copy.deepcopy(comparison),
         "capture": {"initial_version": {"path": "$.version", "type": "integer"}}},
        {"step_id": "patch", "request": request("PATCH", f"/api/v1/papers/{P1}", body={"version": {"$var": "initial_version"}, "paper_title": "契约样本甲-改"}),
         "expect": copy.deepcopy(edited_expect), "compare": copy.deepcopy(changing)},
        {"step_id": "read", "request": request("GET", f"/api/v1/papers/{P1}"),
         "expect": copy.deepcopy(edited_expect), "compare": copy.deepcopy(changing)},
        {"step_id": "conflict", "request": request("PATCH", f"/api/v1/papers/{P1}", body={"version": {"$var": "initial_version"}, "paper_title": "不应写入"}),
         "expect": {"status": 409, "json_paths": {"$.error.code": "VERSION_CONFLICT", "$.error.message": "Paper version conflict"}},
         "compare": copy.deepcopy(comparison)},
        {"step_id": "unchanged", "request": request("GET", f"/api/v1/papers/{P1}"),
         "expect": copy.deepcopy(edited_expect), "compare": copy.deepcopy(changing)},
    ]}
    cases.append(edit)
    return {"schema_version": 1, "contract_revision": "smoke-v1", "fixture_set": "papers-v1",
            "dependency_profile": "none-v1", "cases": cases}

suite = make_smoke_suite()
scopes = {"python-smoke-v1": {
    "scope_id": "python-smoke-v1", "targets": ["python"], "suite": "python-smoke.json",
    "case_ids": [case["case_id"] for case in suite["cases"]],
    "required_capabilities": ["health", "auth", "paper-detail", "paper-list", "paper-file", "paper-edit"],
    "claims_full_dual": False,
}}
```

错误用例保留真实 request_id/details 形状，不补缺失字段；动态时间规则仍须随真实基线审阅，不能因本批生成用例而视为已批准。

- [x] **Step 4：运行绿灯并提前接入 CI。** 重跑 test_cases，再运行本批全部测试。现有 `.github/workflows/ci.yml` 在 setup-python 后、安装后端依赖前增加以下步骤，不删除预检/Ruff/Alembic/前端门禁；该命令不依赖 CI 的数据库服务。

```yaml
- name: Test HTTP contract harness (stdlib only)
  run: python -S -m unittest discover -s tools/migration_parity/tests -t . -v
```

- [x] **Step 5：交付并停止。** README 列出十个用例和“资产检查通过、真实 HTTP 未执行、Java 未实现”的证据边界。授权后只提交本任务五个文件，主题为 `test(契约工具): 前置首批契约用例与标准库CI`。本轮未提交；下一批由用户确认后再开始。

## 本批验收与交接

```bash
PY="$("$HOME/.local/bin/penv" --path)"
export TMPDIR="$PI_SCRATCH_DIR"
"$PY" -S -m unittest tools.migration_parity.tests.test_support tools.migration_parity.tests.test_seed tools.migration_parity.tests.test_cases -v
"$PY" -S -m unittest discover -s tools/migration_parity/tests -t . -v
```

- 所有已落地测试通过，且没有靠 skip/空实现伪造成功；没有业务服务、数据库驱动或供应商依赖。
- PDF 字节、样本标识及十个用例稳定；覆盖清单明确，不宣称完整双实现。
- 第 2 批只需消费本批资产并接入严格 schema；第 5 批才向隔离库写样本，第 6 批才产生真实候选和验收证据。
- 本批已实施并完成本地资产检查；具体命令、红绿证据和未执行项见[实施记录](../../../reports/2026-09-28-双实现HTTP契约测试先行实施记录.md)。真实 HTTP、远端 CI 与后续批次不计为已验证。
