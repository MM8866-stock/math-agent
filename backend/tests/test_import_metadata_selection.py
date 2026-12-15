"""只验证选择开关与课程范围，不能依赖提交、上传或模型初始化。"""

import pytest

from app.services.imports.metadata_analysis import (
    NAMESPACE, SCHEMA, disabled_selection, selected_course_scope,
)
from app.utils.errors import BusinessError, ErrorCode


SCOPE = "hs_required"
OTHER_SCOPE = "hs_required_plus_selective"


def test_disabled_selection_shape_is_explicit_off():
    """默认关闭必须是可序列化的显式结构，而不是缺键。"""
    assert disabled_selection() == {
        "schema": SCHEMA,
        "enabled": False,
        "course_scope": None,
        "model_config": {},
    }


@pytest.mark.parametrize(
    "inputs",
    [
        {},
        {NAMESPACE: None},
        {NAMESPACE: disabled_selection()},
        {"metadata_analysis": {"schema": SCHEMA, "enabled": False, "course_scope": SCOPE, "model_config": {}}},
    ],
)
def test_selected_course_scope_returns_none_for_off_or_missing(inputs):
    """历史任务（无字段）与显式关闭都视为未选择，不补开、不猜测。"""
    assert selected_course_scope(inputs) is None


@pytest.mark.parametrize(
    "value",
    [
        {"schema": "other-schema", "enabled": True, "course_scope": SCOPE, "model_config": {}},
        {"schema": SCHEMA, "enabled": "yes", "course_scope": SCOPE, "model_config": {}},
        {"schema": SCHEMA, "enabled": 1, "course_scope": SCOPE, "model_config": {}},
        {"schema": SCHEMA, "enabled": True, "course_scope": "初中", "model_config": {}},
        {"schema": SCHEMA, "enabled": True, "course_scope": "", "model_config": {}},
        {"schema": SCHEMA, "enabled": True, "course_scope": f" {SCOPE} ", "model_config": {}},
        "not-a-dict",
    ],
)
def test_selected_course_scope_rejects_invalid_snapshot(value):
    """损坏快照与非受控课程范围必须明确拒绝，不能静默当作未选择。"""
    with pytest.raises(BusinessError) as caught:
        selected_course_scope({NAMESPACE: value})
    assert caught.value.code is ErrorCode.VALIDATION_ERROR


def test_selected_course_scope_accepts_controlled_values():
    """两个受控值原样读出。"""
    for scope in (SCOPE, OTHER_SCOPE):
        value = {"schema": SCHEMA, "enabled": True, "course_scope": scope, "model_config": {}}
        assert selected_course_scope({NAMESPACE: value}) == scope
