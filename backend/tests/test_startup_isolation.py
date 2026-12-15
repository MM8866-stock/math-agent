"""公共夹具的来源门禁与模型记账隔离。只模拟一次传输，不发网络请求。"""

from unittest.mock import Mock

from sqlalchemy import select, text

from app.models.model_call_attempt import ModelCallAttempt
from app.services.settings import provider_gateway, usage_accounting
from app.services.zjw import source_gate


def test_source_gate_uses_tmp_path(tmp_path):
    assert source_gate._root() == tmp_path / "zjw_source_gate"


@usage_accounting.record_model_calls
async def _fake_transfer(gateway, context):
    with usage_accounting.observe_model_call(
        context, model="offline-test", api_style="openai", operation="chat",
    ):
        pass
    # 即使记账失败也不会中断业务；先证明确实生成了待写记录，防止空操作误过。
    pending, = usage_accounting._pending.get()
    assert pending.logical_call_id == context.logical_call_id


async def test_unit_accounting_never_persists():
    factory = Mock(side_effect=AssertionError("unexpected database connection"))
    gateway = provider_gateway.ModelProviderHttpGateway(runtime_session_factory=factory)
    assert gateway._call_record_session_factory is factory
    context = usage_accounting.ModelCallContext(purpose="startup_test")
    await _fake_transfer(gateway, context)
    factory.assert_not_called()


async def test_database_accounting_targets_test_slot(clean_business_tables, sync_session_factory):
    gateway = provider_gateway.ModelProviderHttpGateway()
    # 写入前验证默认网关实际选中的工厂，绝不使用宿主数据库。
    assert gateway._call_record_session_factory is sync_session_factory
    with sync_session_factory() as db:
        assert db.scalar(text("SELECT current_database()")) == "questionbank_test"

    context = usage_accounting.ModelCallContext(purpose="startup_test")
    await _fake_transfer(gateway, context)
    with sync_session_factory() as reader:
        assert reader.scalars(
            select(ModelCallAttempt.status).where(ModelCallAttempt.logical_call_id == context.logical_call_id)
        ).all() == ["succeeded"]
