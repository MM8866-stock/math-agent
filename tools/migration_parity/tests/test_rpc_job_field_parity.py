"""RPC 投影字段集合的漂移守卫：proto `ImportJobView` 与 `queries._serialize` 必须逐键一致。

只读文本、只用标准库，因此在 CI 的 `python -S` 单测里即可运行。它把
`backend/app/rpc/codec.py::job_to_wire` 的严格投影（多一个键即 `RPC_JOB_FIELDS`）
提前到提交前：新增/删除 Python 字段却忘了同步 `.proto`（或反之）时，
本文件失败并给出两侧差异与修复命令。
"""
import ast
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
PROTO = ROOT / "contracts/python_capabilities/v1/python_capabilities.proto"
SERIALIZE = ROOT / "backend/app/services/imports/queries.py"
MESSAGE = "ImportJobView"
FUNCTION = "_serialize"
FIX = ("同步 contracts/python_capabilities/v1/python_capabilities.proto 的 ImportJobView，"
       "再运行 ./scripts/generate-rpc.sh --write")

_FIELD = re.compile(r"^(?:(optional|repeated) )?([\w.]+) (\w+) = (\d+);$")


def proto_fields(text, message=MESSAGE):
    """`message` 的 (name, label, type, number) 列表；空消息或无法解析即失败。"""
    body = re.search(rf"^message {message} \{{$(.*?)^\}}$", text, re.S | re.M)
    if body is None:
        raise AssertionError(f"PROTO_MESSAGE_MISSING: {message}")
    fields = []
    for raw in body.group(1).splitlines():
        line = raw.split("//")[0].strip()
        if not line:
            continue
        match = _FIELD.fullmatch(line)
        if match is None:
            raise AssertionError(f"PROTO_FIELD_UNPARSED: {message}: {line!r}")
        label, kind, name, number = match.groups()
        fields.append((name, label or "", kind, int(number)))
    if not fields:
        raise AssertionError(f"PROTO_MESSAGE_EMPTY: {message}")
    return fields


def _local_dict_keys(func, var_name):
    """收集函数内赋给局部 dict 变量 `var_name` 的字面量键（用于 `{**extra, ...}` 投影）。"""
    found = []
    for stmt in ast.walk(func):
        if isinstance(stmt, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == var_name for t in stmt.targets
        ):
            candidates = (
                [stmt.value.body, stmt.value.orelse]
                if isinstance(stmt.value, ast.IfExp)
                else [stmt.value]
            )
            for item in candidates:
                if isinstance(item, ast.Dict):
                    for key in item.keys:
                        if not isinstance(key, ast.Constant) or type(key.value) is not str:
                            raise AssertionError(
                                f"SERIALIZE_KEY_UNPARSED: {func.name} 中 {var_name} 的键必须是字符串字面量"
                            )
                        found.append(key.value)
        elif isinstance(stmt, ast.Assign):
            for target in stmt.targets:
                if (
                    isinstance(target, ast.Subscript)
                    and isinstance(target.value, ast.Name)
                    and target.value.id == var_name
                ):
                    if not isinstance(target.slice, ast.Constant) or type(target.slice.value) is not str:
                        raise AssertionError(
                            f"SERIALIZE_KEY_UNPARSED: {func.name} 中 {var_name}[...] 的键必须是字符串字面量"
                        )
                    found.append(target.slice.value)
    return found


def serialize_keys(text, function=FUNCTION):
    """`function` 顶层 `return {...}` 字面量的键序列；结构变化即失败。"""
    tree = ast.parse(text)
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef) or node.name != function:
            continue
        returns = [item for item in node.body if isinstance(item, ast.Return)]
        if len(returns) != 1 or not isinstance(returns[0].value, ast.Dict):
            raise AssertionError(f"SERIALIZE_SHAPE_UNEXPECTED: {function} 顶层必须只有一个 dict 字面量 return")
        keys = []
        for key, value in zip(returns[0].value.keys, returns[0].value.values):
            if key is None and isinstance(value, ast.Name):
                unpacked = _local_dict_keys(node, value.id)
                if not unpacked:
                    raise AssertionError(f"SERIALIZE_KEY_UNPARSED: {function} 的 **{value.id} 未解析出任何字面量键")
                keys.extend(unpacked)
                continue
            if not isinstance(key, ast.Constant) or type(key.value) is not str:
                raise AssertionError(f"SERIALIZE_KEY_UNPARSED: {function} 的键必须是字符串字面量")
            keys.append(key.value)
        return keys
    raise AssertionError(f"SERIALIZE_FUNCTION_MISSING: {function}")


class RpcJobFieldParityTests(unittest.TestCase):
    """RPC 投影字段漂移守卫：proto 字段与 queries._serialize 的键集合必须一致。"""
    def test_serialize_keys_equal_proto_import_job_view_fields(self):
        """serialize 产出的键集合必须与 proto 声明逐键一致且不重复。"""
        declared = [name for name, _, _, _ in proto_fields(PROTO.read_text(encoding="utf-8"))]
        produced = serialize_keys(SERIALIZE.read_text(encoding="utf-8"))
        message = (f"RPC_JOB_FIELDS drift: {FUNCTION} 多出 "
                   f"{sorted(set(produced) - set(declared))}，proto 多出 "
                   f"{sorted(set(declared) - set(produced))}；{FIX}")
        if set(produced) != set(declared) or len(produced) != len(declared):
            self.fail(message)
        if len(set(produced)) != len(produced):
            self.fail("SERIALIZE_KEY_DUPLICATE: 投影键重复")

    def test_proto_field_numbers_are_unique_and_positive(self):
        """proto 字段编号必须唯一且为正数。"""
        fields = proto_fields(PROTO.read_text(encoding="utf-8"))
        numbers = [number for _, _, _, number in fields]
        self.assertEqual(len(set(numbers)), len(numbers), f"PROTO_FIELD_NUMBER_DUPLICATE: {numbers}")
        self.assertTrue(all(number > 0 for number in numbers), numbers)

    def test_scalar_booleans_keep_explicit_presence(self):
        # false 必须能上线（presence），不能退回隐式默认值语义。
        """布尔标量必须声明 optional，以保留显式 presence 语义。"""
        implicit = [name for name, label, kind, _ in proto_fields(PROTO.read_text(encoding="utf-8"))
                    if kind == "bool" and label != "optional"]
        if implicit:
            self.fail(f"PROTO_BOOL_WITHOUT_PRESENCE: {implicit}；{FIX}")


class RpcBatchFieldParityTests(unittest.TestCase):
    """组卷网批次的同一道漂移守卫：proto `ZjwBatchView` 与 `batches.batch_view` 必须逐键一致。

    HTTP 与 RPC 共用这一份投影，任一侧改了字段而另一侧没跟上，前端轮询到的进度
    与 RPC 客户端看到的进度就会不一致，且两边都不会报错。
    """

    BATCHES = ROOT / "backend/app/services/imports/batches.py"
    VIEW = "ZjwBatchView"
    PROJECT = "batch_view"
    BATCH_FIX = ("同步 contracts/python_capabilities/v1/python_capabilities.proto 的 ZjwBatchView，"
                 "再运行 ./scripts/generate-rpc.sh --write")

    def test_projection_keys_equal_proto_zjw_batch_view_fields(self):
        """batch_view 产出的键集合必须与 proto 声明逐键一致且不重复。"""
        declared = [name for name, _, _, _ in proto_fields(PROTO.read_text(encoding="utf-8"), self.VIEW)]
        produced = serialize_keys(self.BATCHES.read_text(encoding="utf-8"), self.PROJECT)
        if set(produced) != set(declared) or len(produced) != len(declared):
            self.fail(f"RPC_BATCH_FIELDS drift: {self.PROJECT} 多出 "
                      f"{sorted(set(produced) - set(declared))}，proto 多出 "
                      f"{sorted(set(declared) - set(produced))}；{self.BATCH_FIX}")
        if len(set(produced)) != len(produced):
            self.fail("BATCH_PROJECTION_KEY_DUPLICATE: 投影键重复")

    def test_batch_field_numbers_are_unique_and_positive(self):
        """proto 字段编号必须唯一且为正数。"""
        fields = proto_fields(PROTO.read_text(encoding="utf-8"), self.VIEW)
        numbers = [number for _, _, _, number in fields]
        self.assertEqual(len(set(numbers)), len(numbers), f"PROTO_FIELD_NUMBER_DUPLICATE: {numbers}")
        self.assertTrue(all(number > 0 for number in numbers), numbers)


class RpcBatchItemFieldParityTests(unittest.TestCase):
    """批次清单项的漂移守卫：proto `ZjwBatchItemView` 与 `batches.item_view` 必须逐键一致。

    清单项由 HTTP 与 RPC 共用 `item_view`；多一个或少一个键，前端轮询与 RPC 客户端看到的
    项就会不一致，而两侧都不会报错。
    """

    BATCHES = ROOT / "backend/app/services/imports/batches.py"
    VIEW = "ZjwBatchItemView"
    PROJECT = "item_view"
    ITEM_FIX = ("同步 contracts/python_capabilities/v1/python_capabilities.proto 的 "
                "ZjwBatchItemView，再运行 ./scripts/generate-rpc.sh --write")

    def test_projection_keys_equal_proto_zjw_batch_item_view_fields(self):
        """item_view 产出的键集合必须与 proto 声明逐键一致且不重复。"""
        declared = [name for name, _, _, _ in proto_fields(PROTO.read_text(encoding="utf-8"), self.VIEW)]
        produced = serialize_keys(self.BATCHES.read_text(encoding="utf-8"), self.PROJECT)
        if set(produced) != set(declared) or len(produced) != len(declared):
            self.fail(f"RPC_BATCH_ITEM_FIELDS drift: {self.PROJECT} 多出 "
                      f"{sorted(set(produced) - set(declared))}，proto 多出 "
                      f"{sorted(set(declared) - set(produced))}；{self.ITEM_FIX}")
        if len(set(produced)) != len(produced):
            self.fail("BATCH_ITEM_PROJECTION_KEY_DUPLICATE: 投影键重复")

    def test_item_field_numbers_are_unique_and_positive(self):
        """proto 字段编号必须唯一且为正数。"""
        fields = proto_fields(PROTO.read_text(encoding="utf-8"), self.VIEW)
        numbers = [number for _, _, _, number in fields]
        self.assertEqual(len(set(numbers)), len(numbers), f"PROTO_FIELD_NUMBER_DUPLICATE: {numbers}")
        self.assertTrue(all(number > 0 for number in numbers), numbers)


class RpcBatchSummaryFieldParityTests(unittest.TestCase):
    """批次列表摘要的漂移守卫：proto `ZjwBatchSummaryView` 与 `list_batches` 摘要必须逐键一致。

    摘要在 `list_batches` 里以 `items.append({...})` 构造；多一个或少一个键，列表卡片就会
    少内容，且不会被任何一侧发现。
    """

    BATCHES = ROOT / "backend/app/services/imports/batches.py"
    VIEW = "ZjwBatchSummaryView"
    PROJECT = "list_batches"
    SUMMARY_FIX = ("同步 contracts/python_capabilities/v1/python_capabilities.proto 的 "
                   "ZjwBatchSummaryView，再运行 ./scripts/generate-rpc.sh --write")

    def test_summary_keys_equal_proto_zjw_batch_summary_view_fields(self):
        """list_batches 摘要的键集合必须与 proto 声明逐键一致且不重复。"""
        declared = [name for name, _, _, _ in proto_fields(PROTO.read_text(encoding="utf-8"), self.VIEW)]
        produced = appended_dict_keys(self.BATCHES.read_text(encoding="utf-8"), self.PROJECT)
        if set(produced) != set(declared) or len(produced) != len(declared):
            self.fail(f"RPC_BATCH_SUMMARY_FIELDS drift: {self.PROJECT} 多出 "
                      f"{sorted(set(produced) - set(declared))}，proto 多出 "
                      f"{sorted(set(declared) - set(produced))}；{self.SUMMARY_FIX}")
        if len(set(produced)) != len(produced):
            self.fail("BATCH_SUMMARY_KEY_DUPLICATE: 摘要键重复")

    def test_summary_field_numbers_are_unique_and_positive(self):
        """proto 字段编号必须唯一且为正数。"""
        fields = proto_fields(PROTO.read_text(encoding="utf-8"), self.VIEW)
        numbers = [number for _, _, _, number in fields]
        self.assertEqual(len(set(numbers)), len(numbers), f"PROTO_FIELD_NUMBER_DUPLICATE: {numbers}")
        self.assertTrue(all(number > 0 for number in numbers), numbers)


def appended_dict_keys(text, function):
    """`function` 里第一处 `X.append({...})` 的键序列；用于列表摘要这类非 return 投影。

    接受同步与 `async def`：`list_batches` 是异步函数（`ast.AsyncFunctionDef`）。
    """
    tree = ast.parse(text)
    for node in ast.walk(tree):
        if (not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                or node.name != function):
            continue
        for child in ast.walk(node):
            if (isinstance(child, ast.Call) and isinstance(child.func, ast.Attribute)
                    and child.func.attr == "append" and child.args
                    and isinstance(child.args[0], ast.Dict)):
                keys = []
                for key in child.args[0].keys:
                    if not isinstance(key, ast.Constant) or type(key.value) is not str:
                        raise AssertionError(f"APPEND_KEY_UNPARSED: {function} 的键必须是字符串字面量")
                    keys.append(key.value)
                return keys
        raise AssertionError(f"APPEND_DICT_MISSING: {function} 里没有 X.append({{...}})")
    raise AssertionError(f"APPEND_FUNCTION_MISSING: {function}")


if __name__ == "__main__":  # pragma: no cover - 便于单文件运行
    unittest.main()
