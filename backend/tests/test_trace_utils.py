"""trace 基础工具契约：验证、生成、上下文嵌套与实体赋值。

这些用例不连数据库、不使用 Celery：`app.utils.tracing` 的设计前提就是不依赖它们。
"""

import re
import uuid

import pytest

from app.utils.tracing import (
    ensure_entity_trace,
    get_stage,
    get_task_id,
    get_trace_id,
    new_trace_id,
    normalize_trace_id,
    trace_context,
)

TRACE_A = "a" * 32
TRACE_B = "b" * 32
TRACE_C = "c" * 32
HEX32 = re.compile(r"[0-9a-f]{32}\Z")


@pytest.fixture(autouse=True)
def empty_trace_context():
    """每个用例都从「没有 trace」开始，避免上下文泄漏进断言。"""
    assert get_trace_id() is None
    yield
    assert get_trace_id() is None


def test_normalize_accepts_any_case_and_returns_lowercase():
    """32 位十六进制大小写混写都合法，统一归一化成小写。"""
    value = "0123456789ABCDEF0123456789abcdef"
    assert len(value) == 32
    assert normalize_trace_id(value) == value.lower()


@pytest.mark.parametrize(
    "value",
    [
        None,
        "",
        "a" * 31,
        "a" * 33,
        "g" * 32,
        "0" * 32,  # 全零不是有效 trace
        "a" * 30 + "-a",
        " " + "a" * 31,
        uuid.UUID(int=0),
        12345,
        b"a" * 32,
    ],
)
def test_normalize_rejects_invalid_values(value):
    """非 32 位 hex、全零与非字符串一律拒绝。"""
    assert normalize_trace_id(value) is None


def test_new_trace_id_is_lowercase_hex_and_not_all_zero():
    """新 trace 必须是可用的 32 位小写 hex，且多次生成不重复。"""
    values = {new_trace_id() for _ in range(50)}
    assert len(values) == 50
    for value in values:
        assert HEX32.match(value)
        assert value != "0" * 32
        assert normalize_trace_id(value) == value


def test_trace_context_generates_and_restores():
    """无参进入生成新 trace，退出后还原为「没有 trace」。"""
    assert get_trace_id() is None
    with trace_context() as generated:
        assert HEX32.match(generated)
        assert get_trace_id() == generated
    assert get_trace_id() is None


def test_trace_context_inherits_current_when_omitted():
    """显式给的 trace 优先；不传时沿用外层上下文而不是重建。"""
    with trace_context(TRACE_A):
        with trace_context() as inherited:
            assert inherited == TRACE_A
        with trace_context(TRACE_B) as overridden:
            assert overridden == TRACE_B
        assert get_trace_id() == TRACE_A
    assert get_trace_id() is None


def test_trace_context_rebuilds_invalid_explicit_value():
    """入口显式传入非法 trace 时重建，不能把非法值带进上下文。"""
    with trace_context("  not-a-trace  ") as generated:
        assert HEX32.match(generated)
        assert get_trace_id() == generated


def test_trace_context_restores_task_and_stage_independently():
    """task/stage 与 trace 各自入栈出栈，内层不传时继承外层。"""
    with trace_context(TRACE_A, task_id="task-1", stage="stage-1"):
        assert (get_task_id(), get_stage()) == ("task-1", "stage-1")
        with trace_context(TRACE_B):
            assert (get_trace_id(), get_task_id(), get_stage()) == (
                TRACE_B,
                "task-1",
                "stage-1",
            )
        with trace_context(TRACE_C, task_id="task-2", stage="stage-2"):
            assert (get_task_id(), get_stage()) == ("task-2", "stage-2")
        assert (get_trace_id(), get_task_id(), get_stage()) == (
            TRACE_A,
            "task-1",
            "stage-1",
        )
    assert (get_trace_id(), get_task_id(), get_stage()) == (None, None, None)


def test_trace_context_restores_after_exception():
    """异常路径也必须还原上下文，否则后续请求会继承失败请求的 trace。"""
    with pytest.raises(RuntimeError):
        with trace_context(TRACE_A, task_id="t", stage="s"):
            raise RuntimeError("boom")
    assert (get_trace_id(), get_task_id(), get_stage()) == (None, None, None)


def test_sibling_contexts_do_not_leak_into_each_other():
    """顺序进入的两个作用域互不影响。"""
    with trace_context(TRACE_A, stage="first"):
        assert get_stage() == "first"
    with trace_context(TRACE_B, stage="second"):
        assert (get_trace_id(), get_stage()) == (TRACE_B, "second")
    assert (get_trace_id(), get_stage()) == (None, None)


class _Entity:
    def __init__(self, trace_id=None):
        self.trace_id = trace_id
        self.id = uuid.UUID("12345678-1234-5678-1234-567812345678")


def test_ensure_entity_trace_prefers_existing_value():
    """实体已有合法值最优先，即使传入继承值和上下文也不覆盖。"""
    entity = _Entity(TRACE_A)
    with trace_context(TRACE_C):
        assert ensure_entity_trace(entity, inherited_trace_id=TRACE_B) == TRACE_A
    assert entity.trace_id == TRACE_A


def test_ensure_entity_trace_uses_inherited_then_context_then_new():
    """顺序为：显式继承 > 当前上下文 > 新建。"""
    entity = _Entity()
    with trace_context(TRACE_C):
        assert ensure_entity_trace(entity, inherited_trace_id=TRACE_B) == TRACE_B
    assert entity.trace_id == TRACE_B

    entity = _Entity()
    with trace_context(TRACE_C):
        assert ensure_entity_trace(entity) == TRACE_C
    assert entity.trace_id == TRACE_C

    entity = _Entity()
    selected = ensure_entity_trace(entity)
    assert HEX32.match(selected)
    assert entity.trace_id == selected


def test_ensure_entity_trace_replaces_invalid_stored_value():
    """旧行里的非法值（空串、全零）要按缺失处理并补合法值。"""
    for invalid in ("", "0" * 32, "not-a-trace", None):
        entity = _Entity(invalid)
        with trace_context(TRACE_C):
            assert ensure_entity_trace(entity) == TRACE_C
        assert entity.trace_id == TRACE_C


def test_ensure_entity_trace_supports_custom_attribute():
    """候选题的向量追溯列名为 embedding_trace_id。"""
    entity = _Entity()
    with trace_context(TRACE_A):
        assert (
            ensure_entity_trace(entity, attribute="embedding_trace_id") == TRACE_A
        )
    assert entity.embedding_trace_id == TRACE_A
