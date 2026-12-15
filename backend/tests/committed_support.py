"""只由已审计的同质真实提交模块显式注册，默认双清不变。"""

import pytest

from tests import conftest


def _clean(slot, request):
    try:
        conftest._truncate_business_tables(slot, exclusive=True)
    except Exception:
        request.session.shouldstop = "真实提交组清理失败，不再继续运行"
        raise


@pytest.fixture(scope="module")
def committed_module_baseline(setup_database, request):
    """每次进入模块都重新建立基线，不能继承其他模块的状态假设。"""
    _clean(setup_database, request)
    return setup_database


@pytest.fixture(name="committed_case")
def committed_case(committed_module_baseline, request):
    """资源由下游夹具创建；最后一个业务会话退出后再独占清理。"""
    try:
        yield
    finally:
        _clean(committed_module_baseline, request)
