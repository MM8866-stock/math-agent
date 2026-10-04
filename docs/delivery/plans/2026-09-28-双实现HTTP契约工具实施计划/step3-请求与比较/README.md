# 双实现 HTTP 契约请求与比较实施计划

> **执行说明**：第 3 批；前置为第 1/2 批。保留原 Task 3/4 编号。完成本批即可停止，不连接真实业务环境。

**Goal / 目标：** 实现有界同源 HTTP、上传、独立业务断言及精确响应比较。

**Architecture / 架构：** 复用已有 serve 测试夹具，先以可控响应固定错误边界，再实现 transport/compare；此时用单元测试验收模块，不提前冒充完整 CLI 闭环。

**Tech Stack / 技术栈：** Python 3.11+、http.client、Decimal、unittest、本地 HTTP 测试服务。

**Spec / 设计依据：** [工具设计](../../../specs/2026-09-27-Java迁移HTTP录制对比工具设计.md)；[总览](../README.md)第 4 节；[格式与安全计划](../step2-格式与安全/README.md)。

**日期：** 2026-09-28。**状态：** Task 3/4 已实施，累计 135 项本地标准库测试通过；一次只读评审发现的 5 项传输缺陷已修复并回归。实现起点 `951b374`；未暂存/提交，未连接真实业务环境，详见[实施记录](../../../reports/2026-09-28-双实现HTTP契约请求与比较实施记录.md)。

## Global Constraints / 全局约束

- 继承总览全部约束；标准库、无后端 import、无业务库或供应商调用。
- HTTP 请求/响应默认各 8 MiB，每请求绝对 deadline 10 秒；非幂等请求不隐式重试。
- “缺失与 `null` 不等”“数组顺序敏感”“文本/题干/LaTeX 严格比较”；规则不能绕过业务断言。
- 本批只使用 loopback 测试服务，授权后才提交；不启动 Docker。

## Review Focus / 本批测试

对应[独立测试清单](../step1-测试先行/README.md)：同源与路径限制、秘密不转发、重定向不跟随、慢响应/截断/超限不通过、一次 POST 不重发、空值与类型/数组/文本/精确数字/文件差异可定位。

## Task 3：有界、同源且不隐式重试的 HTTP 执行

**Files**：创建 `tools/migration_parity/transport.py`、`tools/migration_parity/tests/test_http.py`；必要的测试辅助只修改既有 support，不重建 serve。

**Interfaces**：消费 model/format/security 与 tests.support.serve；产出总览定义的 checked_url、send。失败为稳定 ToolError；正常 HTTP 4xx/5xx 仍返回 HttpResponse 供断言。

- [x] **Step 1：先写重定向与路径逃逸测试。**

```python
import tempfile
import unittest
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from tools.migration_parity.transport import send, checked_url
from tools.migration_parity.model import Limits, ToolError
from tools.migration_parity.tests.support import serve

class RedirectHandler(BaseHTTPRequestHandler):
    calls = 0
    def log_message(self, format, *args):
        return None
    def do_GET(self):
        type(self).calls += 1
        self.send_response(302)
        self.send_header("Location", "http://127.0.0.1:1/steal")
        self.end_headers()

class HttpTests(unittest.TestCase):
    def test_redirect_is_not_followed(self):
        RedirectHandler.calls = 0
        with serve(RedirectHandler) as origin, tempfile.TemporaryDirectory() as directory:
            response = send(origin, {"method": "GET", "path": "/api/v1/health",
                "query": {}, "headers": {}, "identity": "none"}, headers={},
                fixture_root=Path(directory), limits=Limits())
        self.assertEqual(response.status, 302)
        self.assertEqual(RedirectHandler.calls, 1)

    def test_origin_escape_rejected(self):
        for path in ["https://evil.example/api/v1/x", "//evil.example/api/v1/x",
                     "/api/v1/../secret", "/api/v1/%2e%2e/secret"]:
            with self.subTest(path=path), self.assertRaises(ToolError):
                checked_url("http://127.0.0.1:18000", path, {})
```

- [x] **Step 2：运行红灯。** `"$PY" -S -m unittest tools.migration_parity.tests.test_http -v`，已观察缺少 transport 的失败。
- [x] **Step 3：实现 URL、头与输入边界。** origin 仅 http/https + 127.0.0.1 或 ::1 + 明确端口；拒绝 userinfo/path/query/fragment，不解析任意主机。路径仅 /api/v1 下，解码检查 ..、反斜线、控制字符后重组复核同源。用例不能覆盖 Host/Content-Length/Transfer-Encoding/Connection/Authorization，身份头由 security 提供；忽略宿主 HTTP_PROXY，不跟随重定向。重复矛盾的 Content-Length/关键头报错，不静默覆盖。
- [x] **Step 4：实现 JSON/form/有界 multipart。** 用 HTTPConnection/HTTPSConnection 单次连接和发送；不引入 requests/httpx。文件必须属于 fixture_root，拒绝越界/符号链接；实现采用根目录描述符和逐层 no-follow 打开，末级非阻塞打开后检查常规文件，避免检查到打开间的竞态。字段名、filename、MIME 拒绝 CR/LF；按总上限读取、显式 Content-Length，超限发送前失败，最多 8 MiB 的单 body 可在内存组装。
- [x] **Step 5：实现总 deadline 与完整响应检查。** TCP/TLS 消耗同一 monotonic 预算，SSL 初始化后及各阶段刷新剩余时间，握手前绑定 Timer 可 shutdown 的 socket；包括部分建连失败在内的所有路径清理连接。socket 超时不能替代总 deadline；累计字节并检查 Content-Length 完整性，超限、截断、不支持的压缩编码分别报错。下方为原示意，当前完整实现以 transport.py 为准。

```python
from time import monotonic
from tools.migration_parity.model import ToolError

def read_bounded(response, maximum, deadline):
    chunks, size = [], 0
    while True:
        if monotonic() >= deadline:
            raise ToolError("HTTP_DEADLINE")
        chunk = response.read(min(65536, maximum - size + 1))
        if not chunk:
            return b"".join(chunks)
        size += len(chunk)
        if size > maximum:
            raise ToolError("HTTP_RESPONSE_LIMIT")
        chunks.append(chunk)
```

此函数必须配合 Timer/socket 关闭，不能单靠循环检查处理慢头部或慢字节。

- [x] **Step 6：先补限额/无重发测试，再达到绿灯。** 以下加入 test_http，复用其导入：

```python
import time

class BoundedHandler(BaseHTTPRequestHandler):
    calls = 0
    slow = False
    def log_message(self, format, *args):
        return None
    def do_POST(self):
        type(self).calls += 1
        self.send_response(200)
        self.send_header("Content-Length", "100")
        self.end_headers()
        try:
            if type(self).slow:
                for index in range(100):
                    self.wfile.write(b"x")
                    self.wfile.flush()
                    time.sleep(0.02)
            else:
                self.wfile.write(b"x" * 100)
        except OSError:
            return None

class BoundedTests(unittest.TestCase):
    def test_deadline_and_limit(self):
        request = {"method": "POST", "path": "/api/v1/probe", "query": {},
                   "headers": {}, "identity": "none", "body": {"json": {"x": 1}}}
        for slow, limits in [(True, Limits(timeout_s=0.2)),
                             (False, Limits(max_response_bytes=16))]:
            BoundedHandler.calls, BoundedHandler.slow = 0, slow
            with serve(BoundedHandler) as origin, tempfile.TemporaryDirectory() as directory:
                started = time.monotonic()
                with self.assertRaises(ToolError):
                    send(origin, request, headers={}, fixture_root=Path(directory), limits=limits)
                self.assertLess(time.monotonic() - started, 2)
            self.assertEqual(BoundedHandler.calls, 1)
```

另测 401 正常返回、Content-Length 截断失败、JSON/form/multipart 原样回显、越界文件在 calls=0 时失败。重跑 test_http，预期全部通过。

- [ ] **Step 7：按授权提交。**

```bash
git add tools/migration_parity/transport.py tools/migration_parity/tests/test_http.py
git commit -m "feat(契约工具): 实现有界同源HTTP与上传执行"
```

## Task 4：业务断言、精确比较与逐字段例外

**Files**：创建 `tools/migration_parity/compare.py`、`tools/migration_parity/tests/test_compare.py`；必要时修改 format/case.schema.json 的比较规则校验，不放宽控制字段。

**Interfaces**：消费 HttpResponse/Issue/严格 JSON；产出 select_path、check_expect、snapshot、compare_snapshot。快照为 `{"status":int,"headers":dict,"body":{"kind":mode,"value":object}}`；bytes 的 value 为 `{sha256,length}`。

- [x] **Step 1：写差异和忽略边界测试。**

```python
import copy
import unittest
from decimal import Decimal
from tools.migration_parity.compare import compare_snapshot, select_path
from tools.migration_parity.model import ToolError

def json_snapshot(value):
    return {"status": 200, "headers": {"content-type": "application/json"},
            "body": {"kind": "json", "value": value}}

RULES = {"mode": "json", "header_names": ["content-type"],
         "ignore_paths": [], "allow_extra_paths": []}

def changed_response():
    return json_snapshot({"error": {"code": "B"}})

class CompareTests(unittest.TestCase):
    def test_semantic_differences(self):
        pairs = [({}, {"x": None}), ({"x": True}, {"x": 1}),
                 ({"x": 1}, {"x": "1"}), ([1, 2], [2, 1]),
                 ({"stem": "a\n b"}, {"stem": "a b"}),
                 ({"cost": Decimal("0.10000000000000000001")},
                  {"cost": Decimal("0.10000000000000000002")})]
        for expected, actual in pairs:
            with self.subTest(expected=expected):
                self.assertTrue(compare_snapshot(json_snapshot(expected),
                    json_snapshot(actual), RULES, "java"))

    def test_ignore_keeps_presence_and_type(self):
        rules = copy.deepcopy(RULES)
        rules["ignore_paths"] = [{"path": "$.updated_at", "reason": "运行时刻",
                                  "approval": "synthetic-unit-rule"}]
        expected = json_snapshot({"updated_at": "2026-01-01T00:00:00Z"})
        good = json_snapshot({"updated_at": "2026-01-02T00:00:00Z"})
        self.assertEqual(compare_snapshot(expected, good, rules, "java"), [])
        for actual in [{}, {"updated_at": None}, {"updated_at": 7}]:
            self.assertTrue(compare_snapshot(expected, json_snapshot(actual), rules, "java"))
        with self.assertRaises(ToolError):
            select_path({}, "$..secret")
```

- [x] **Step 2：运行红灯。** `"$PY" -S -m unittest tools.migration_parity.tests.test_compare -v`，已观察缺少比较器的失败。
- [x] **Step 3：实现路径与独立断言。** tokenizer 仅 `$`、.field、[整数]、[*]；返回实际路径和值，缺失返回空列表，拒绝负索引/递归下降/过滤。check_expect 检查 status、显式 headers、bytes_sha256/bytes_length，再执行 JSON 断言；无 JSON 断言时不把 PDF 解为 JSON。eq_var 比较本次变量，缺变量是工具错误；exists/absent 查匹配数，其他断言无命中即失败；UUID/ISO8601 实际解析。
- [x] **Step 4：实现类型严格的递归比较。** 错误码至少 FIELD_MISSING/FIELD_EXTRA/TYPE_MISMATCH/VALUE_MISMATCH/ARRAY_LENGTH/ASSERTION_FAILED；缺失用唯一哨兵，输出投影为 `{"missing":true}`，不混同 null。

```python
from decimal import Decimal

def kind(value):
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, Decimal)):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    raise TypeError("unsupported JSON value type")
```

键排序输出 diff、数组按原索引；精确数值 1 与 1.0 等价，字符串 "1" 不等价。状态与选定头参与比较；text 严格 UTF-8，bytes 比 SHA256/长度；status_only 仍执行错误码断言，不替代成功响应检查。

- [x] **Step 5：实现不能绕过断言的规则。** ignore 只跳过同类型值，extra 仅对声明 side/新增路径有效；冲突规则报错。时间仅批准路径归一 UTC，不截断；超过微秒精度拒绝归一。容差使用有限非负 Decimal，localcontext precision=512；记录规则路径命中数（不是实际豁免次数），两侧均零命中失败，snapshot 不删除字段。alias 在第 4 批验证捕获关系后替换，当前非空 alias 明确拒绝。
- [x] **Step 6：补充规则、错误与文件正反例。** 将下列方法加入 CompareTests：

```python
def test_rule_and_error_negatives(self):
    rules = copy.deepcopy(RULES)
    rules["allow_extra_paths"] = [{"path": "$.extra", "side": "java",
        "reason": "单测例外", "approval": "synthetic-unit-rule", "exit_condition": "测试结束"}]
    self.assertEqual(compare_snapshot(json_snapshot({}), json_snapshot({"extra": 1}), rules, "java"), [])
    self.assertTrue(compare_snapshot(json_snapshot({}), json_snapshot({"extra": 1}), rules, "python"))
    changed = changed_response()
    expected = json_snapshot({"error": {"code": "A"}})
    changed["status"] = 403
    issues = compare_snapshot(expected, changed, RULES, "java")
    self.assertTrue(any(i.path == "$.status" for i in issues))
    self.assertTrue(any("error.code" in i.path for i in issues))
```

同一测试文件增加：

```python
import hashlib
from tools.migration_parity.compare import snapshot, check_expect
from tools.migration_parity.model import HttpResponse

class FileCompareTests(unittest.TestCase):
    def test_bytes_text_and_mime_are_checked(self):
        for mode, content_type, first, second in [
            ("bytes", "application/pdf", b"ab", b"ac"),
            ("text", "text/plain", b"a\n b", b"a b"),
        ]:
            rules = dict(RULES, mode=mode)
            left = snapshot(HttpResponse(200, {"content-type": content_type}, first), rules)
            right = snapshot(HttpResponse(200, {"content-type": content_type}, second), rules)
            self.assertTrue(compare_snapshot(left, right, rules, "python"))
        response = HttpResponse(200, {"content-type": "text/plain"}, b"ab")
        expect = {"status": 200, "headers": {"content-type": "application/pdf"},
                  "bytes_sha256": hashlib.sha256(b"ab").hexdigest(), "bytes_length": 2}
        self.assertTrue(check_expect(response, expect, {}))
```

已重跑 test_compare 和累计 unittest；最终 135 项通过，含评审缺陷回归。

- [ ] **Step 7：按授权提交。**

```bash
git add tools/migration_parity/compare.py tools/migration_parity/tests/test_compare.py
# 若修改规则定义，逐个加入 format.py 与 case.schema.json。
git commit -m "feat(契约工具): 增加精确断言与可审阅差异规则"
```

## 本批验收与停止点

```bash
PY="$("$HOME/.local/bin/penv" --path)"
export TMPDIR="$PI_SCRATCH_DIR"
"$PY" -S -m unittest tools.migration_parity.tests.test_http tools.migration_parity.tests.test_compare -v
"$PY" -S -m unittest discover -s tools/migration_parity/tests -t . -v
```

本批请求边界、四种比较模式与独立断言的正反例已通过本地检查，未连接真实业务环境。两个 Step 7 未执行：用户未授权暂存/提交。下一批为[工作流与基线](../step4-工作流与基线/README.md)，本轮在此停止；完整证据与未验证边界见[实施记录](../../../reports/2026-09-28-双实现HTTP契约请求与比较实施记录.md)。
