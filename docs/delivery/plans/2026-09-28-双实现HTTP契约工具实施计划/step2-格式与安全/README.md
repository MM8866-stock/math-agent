# 双实现 HTTP 契约格式与安全实施计划

> **执行说明**：第 2 批；仅在第 1 批验收后实施。本批完成后可以停止，不要求同时实现 HTTP 或业务验收。保留原 Task 1/2 编号以便追溯。

**Goal / 目标：** 交付严格用例格式、公共类型、可用的 help 入口、专用 JWT 与安全输出。

**Architecture / 架构：** 消费已落地的测试夹具和用例，先增加格式/安全失败测试，再实现纯标准库模块；正式子命令未连通时必须明确失败。

**Tech Stack / 技术栈：** Python 3.11+、unittest、Decimal、JSON Schema 的有限子集、HS256。

**Spec / 设计依据：** [HTTP 契约工具设计](../../../specs/2026-09-27-Java迁移HTTP录制对比工具设计.md)；必读[实施总览](../README.md)第 4 节公共接口/格式/限额；前置[测试先行计划](../step1-测试先行/README.md)。

**日期：** 2026-09-28。**状态：** Task 1/2 已实施，累计 67 项本地标准库测试通过；一次只读评审发现的 4 项缺陷已修复并回归，未提交、未做真实 HTTP 验收。实现起点为 `8d6bd69`；详见[实施记录](../../../reports/2026-09-28-双实现HTTP契约格式与安全实施记录.md)。

## Global Constraints / 全局约束

- 继承总览全部约束；“Python 3.11+，只使用标准库；不导入后端业务模块或数据库驱动”。
- “不使用 `AUTH_BYPASS_FOR_TEST`”；HS256 密钥不少于 32 字节，不读取日常 `.env`。
- 不创建重复测试夹具、PDF 或用例；这些已归第 1 批。测试先红后绿，授权后才提交。
- 不访问业务 API、数据库、Docker 或真实供应商；本批 JWT 单测不等于真实服务鉴权验收。

## Review Focus / 本批测试

对应[独立测试清单](../step1-测试先行/README.md)：未知字段/重复键/非法数字拒绝；bool 不当作状态整数；十个现有用例经过完整 schema；短密钥失败；秘密在异常、diff 和文件出口均不泄露。

## Task 1：严格格式、包入口和公共类型

**Files**：创建 `tools/migration_parity/model.py`、`format.py`、`case.schema.json`、`parity.py`、`cli.py`、`tests/test_format.py`、`tests/test_cli.py`（仅壳层测试）；修改 `tests/test_cases.py`、`README.md`。未写全路径的文件均位于 `tools/migration_parity/`，包文件和 support 已由第 1 批创建。

**Interfaces**：消费 `tests.support.case_document` 和既有 requests；产出总览第 4.1 节 model/format 接口及能返回 help 的 CLI 壳。后续只填充子命令，不改名。

- [x] **Step 1：先写格式测试。** `tests/test_format.py`：

```python
import json
import unittest
from decimal import Decimal
from tools.migration_parity.format import loads_strict, canonical_bytes, load_suite
from tools.migration_parity.model import ToolError
from tools.migration_parity.tests.support import case_document

class FormatTests(unittest.TestCase):
    def test_precise_json_and_duplicate_keys(self):
        value = loads_strict(b'{"n":0.10000000000000000001}')
        self.assertEqual(value["n"], Decimal("0.10000000000000000001"))
        self.assertEqual(loads_strict(canonical_bytes(value)), value)
        for raw in [b'{"n":1,"n":2}', b'{"n":NaN}', b'{"n":1e999999}', b'\xff']:
            with self.subTest(raw=raw), self.assertRaises(ToolError):
                loads_strict(raw)

    def test_unknown_field_and_bool_status_rejected(self):
        document = case_document()
        self.assertEqual(load_suite(json.dumps(document).encode())["schema_version"], 1)
        document["cases"][0]["expect"]["status"] = True
        with self.assertRaises(ToolError):
            load_suite(json.dumps(document).encode())
        document = case_document()
        document["silently_ignore_me"] = True
        with self.assertRaises(ToolError):
            load_suite(json.dumps(document).encode())
```

在已有 `tests/test_cases.py` 增加完整格式测试，不删除第 1 批资产断言：

```python
from tools.migration_parity.format import load_suite

class CatalogSchemaTests(unittest.TestCase):
    def test_smoke_suite_passes_strict_schema(self):
        document = load_suite(Path("tools/migration_parity/requests/python-smoke.json").read_bytes())
        self.assertEqual(len(document["cases"]), 10)
```

- [x] **Step 2：运行红灯。** `"$PY" -S -m unittest tools.migration_parity.tests.test_format tools.migration_parity.tests.test_cases -v`；已观察缺少 model/format 及 load_suite 的失败，不是第三方依赖缺失。
- [x] **Step 3：实现 model 与严格 JSON 编解码。** dataclass 字段照总览第 4.1 节；ToolError 只保留稳定 code，不将请求/配置拼入 message。解析入口先后检查大小、数字和深度限额：

```python
import json
from decimal import Decimal
from tools.migration_parity.model import ToolError

def unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ToolError("DUPLICATE_JSON_KEY")
        result[key] = value
    return result

def reject_constant(value):
    raise ToolError("NONFINITE_JSON_NUMBER")

def parse_decimal(token):
    if len(token) > 128:
        raise ToolError("JSON_NUMBER_LIMIT")
    value = Decimal(token)
    if abs(value.as_tuple().exponent) > 64:
        raise ToolError("JSON_NUMBER_LIMIT")
    return value
```

loads_strict 使用 object_pairs_hook=unique_pairs、parse_float=parse_decimal、parse_constant=reject_constant，整数也检查 128 字符限制。canonical_bytes 递归排序对象键；字符串用 json.dumps(ensure_ascii=False)；Decimal 不经过 float，以有限十进制文本输出，bool 先于数字判断。编码同样检查深度/数字限额，不把数字串冒充数字。

- [x] **Step 4：实现 schema 与短格式展开。** 总览第 4.2 节是逐字段定义。运行时只实现 `type/properties/required/additionalProperties/items/enum/const/oneOf/minItems/minLength/pattern/minimum/maximum/$ref`，其他关键字报工具配置错误。schema 文件由 `"$PY" -S -m tools.migration_parity.format --emit-schema` 输出，测试对比输出和文件字节；load_suite 另查 case/变量/step ID 重复及跨字段互斥。

```python
def object_schema(properties, required):
    return {"type": "object", "properties": properties,
            "required": list(required), "additionalProperties": False}
```

所有控制对象闭合，业务 body 单独允许任意合法 JSON。`$schema/$defs/title/description` 只作固定元数据或本地引用，不通过远程 `$ref` 联网；不是通用 JSON Schema 平台。

- [x] **Step 5：接入口并运行绿灯。** parity.py 仅修正直接执行时的包搜索路径并调用 cli.main；help 不读环境、不访问 HTTP/Docker。argparse 定义 record/compare/selfcheck，未知参数返回 2，未连通子命令返回明确工具错误。

```python
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tools.migration_parity.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
```

运行本任务测试和 `"$PY" -S tools/migration_parity/parity.py --help`，预期通过、help 退出 0。README 只登记已完成能力。

- [ ] **Step 6：按授权提交独立交付物。**

```bash
git add tools/migration_parity/model.py tools/migration_parity/format.py tools/migration_parity/case.schema.json tools/migration_parity/parity.py tools/migration_parity/cli.py tools/migration_parity/README.md tools/migration_parity/tests/test_format.py tools/migration_parity/tests/test_cases.py
git commit -m "feat(契约工具): 建立严格用例格式与标准库入口"
```

## Task 2：专用 JWT 与不可绕过的安全输出

**Files**：创建 `tools/migration_parity/security.py`、`tests/test_security.py`；按实际需要修改 model/support 中的安全辅助定义。

**Interfaces**：消费 canonical_bytes 和 Issue/ToolError；产出 issue_token、safe_projection、safe_write_json。所有落盘和 CLI 输出必须经此模块。

- [x] **Step 1：先写声明、短密钥和安全出口测试。**

```python
import base64
import json
import tempfile
import unittest
from pathlib import Path
from tools.migration_parity.model import ToolError
from tools.migration_parity.security import issue_token, safe_write_json

class SecurityTests(unittest.TestCase):
    def test_jwt_claims_and_short_secret(self):
        token = issue_token("admin", b"x" * 32, now=1000)
        payload = token.split(".")[1]
        data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        self.assertEqual(data["role"], "admin")
        self.assertEqual(data["user_id"], "00000000-0000-0000-0000-000000000001")
        self.assertEqual(data["exp"], 1300)
        self.assertIsNone(issue_token("none", b"x" * 32, now=1000))
        with self.assertRaises(ToolError):
            issue_token("admin", b"short", now=1000)

    def test_secret_never_reaches_output(self):
        secret = "synthetic-secret-do-not-print"
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "result.json"
            issues = safe_write_json(output, {"api_key": secret,
                "error": "upstream said " + secret}, {secret}, exclusive=True)
            self.assertTrue(any(i.code == "SECRET_EXPOSURE" for i in issues))
            self.assertNotIn(secret, output.read_text())
            with self.assertRaises(ToolError):
                safe_write_json(output, {"ok": True}, set(), exclusive=True)
```

- [x] **Step 2：运行红灯。** `"$PY" -S -m unittest tools.migration_parity.tests.test_security -v`，已观察缺少 security 的失败。
- [x] **Step 3：实现签发与负例身份。** none 无 Authorization；admin/user UUID 分别为 `00000000-0000-0000-0000-000000000001`、`00000000-0000-0000-0000-000000000002`，有效期 300 秒；expired 使用 admin 且 exp=now-1；invalid 使用合法 admin 载荷但篡改签名最后一个字节。仅支持 HS256，未知身份拒绝。

```python
import base64
import hashlib
import hmac

def b64url(value):
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")

def sign_hs256(header_bytes, payload_bytes, secret):
    signing_input = (b64url(header_bytes) + "." + b64url(payload_bytes)).encode("ascii")
    signature = hmac.new(secret, signing_input, hashlib.sha256).digest()
    return signing_input.decode("ascii") + "." + b64url(signature)
```

以独立 HMAC 计算核对签名，不导入 PyJWT 让同源函数互证；真实 FastAPI 验证安排在第 6 批。

- [x] **Step 4：实现安全投影与原子写入。** 先把 dataclass 转为普通对象，再递归遮罩登记的秘密值及含秘密的字符串。Authorization/token/api_key/secret/password 等敏感键出现非空非掩码值时产生 SECRET_EXPOSURE 并遮罩；null/空串/纯星号按用例断言。路径、异常、text、diff 也扫描；二进制/未知编码只输出长度和哈希，已知秘密字节命中仍失败。用同目录 0600 临时文件原子发布；exclusive 使用 os.link 等不覆盖方式，拒绝符号链接目标；泄露响应不能成为可批准基线。
- [x] **Step 5：运行绿灯及泄露回归。** 增加列表、嵌套 dict、URL query、Issue.actual 位置的秘密；safe_projection 后无原文且泄露记录仍失败。重跑 test_security，再运行本批累计测试。
- [ ] **Step 6：按授权提交。**

```bash
git add tools/migration_parity/security.py tools/migration_parity/tests/test_security.py
# 若确实改动 model/support，只逐个加入本任务相关文件。
git commit -m "feat(契约工具): 增加专用JWT与统一安全输出"
```

两个 Step 6 均未执行：用户本轮授权实现，未授权暂存或提交。

## 本批验收与停止点

```bash
PY="$("$HOME/.local/bin/penv" --path)"
export TMPDIR="$PI_SCRATCH_DIR"
"$PY" -S -m unittest discover -s tools/migration_parity/tests -t . -v
"$PY" -S tools/migration_parity/parity.py --help
```

已有资产、格式与安全测试均已本地执行；CI 配置会自动发现新增测试，但远端 CI 尚未运行。此时只交付格式/help/安全模块，未完成 HTTP 执行、环境核验或业务验收；下一批见[请求与比较计划](../step3-请求与比较/README.md)。最终证据见[实施记录](../../../reports/2026-09-28-双实现HTTP契约格式与安全实施记录.md)。
