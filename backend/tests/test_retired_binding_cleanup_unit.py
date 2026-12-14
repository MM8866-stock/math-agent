"""不依赖外部数据库连接的旧版模型配置清理逻辑单元测试。"""
from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.api import settings as settings_api
from app.api.dependencies import Identity, UserRole
from app.clients.split_constants import VISION_PURPOSE
from app.models.model_binding import ModelBindingStatus
from app.services.settings import model_bindings
from app.utils.errors import BusinessError, ErrorCode

ADMIN = Identity(user_id=uuid.uuid4(), role=UserRole.admin)


@pytest.mark.asyncio
async def test_delete_retired_model_bindings_deletes_unused_and_skips_in_use(monkeypatch):
    """未占用的已停用旧版应直接删除，仍在运行任务或控制指针中的版本保留并说明原因。"""
    free_retired = SimpleNamespace(
        id=uuid.uuid4(),
        purpose=VISION_PURPOSE,
        config_version=7,
        status=ModelBindingStatus.retired,
        embedding_version=f"none:{VISION_PURPOSE}:1",
    )
    busy_retired = SimpleNamespace(
        id=uuid.uuid4(),
        purpose=VISION_PURPOSE,
        config_version=8,
        status=ModelBindingStatus.retired,
        embedding_version=f"none:{VISION_PURPOSE}:2",
    )

    scalars_result = SimpleNamespace(all=lambda: [busy_retired, free_retired])
    db = AsyncMock()
    db.execute = AsyncMock()
    db.scalars = AsyncMock(return_value=scalars_result)
    db.commit = AsyncMock()

    async def fake_validate(_db, binding, *, cleanup_history):
        assert cleanup_history is True
        if binding is busy_retired:
            raise BusinessError(ErrorCode.RESOURCE_IN_USE, "Model binding is still referenced by an import job")
        return []

    deleted_ids: list[uuid.UUID] = []

    async def fake_delete_row(_db, binding, *, cleanup_history, rebuilds):
        assert cleanup_history is True
        assert rebuilds == []
        deleted_ids.append(binding.id)

    monkeypatch.setattr(model_bindings, "_validate_binding_deletable", fake_validate)
    monkeypatch.setattr(model_bindings, "_delete_binding_row", fake_delete_row)

    response = await model_bindings.delete_retired_model_bindings(db, purpose=VISION_PURPOSE, actor=ADMIN)

    assert response.purpose == VISION_PURPOSE
    assert response.deleted_count == 1
    assert response.skipped_count == 1
    assert deleted_ids == [free_retired.id]
    assert len(response.skipped) == 1
    assert response.skipped[0].binding_id == busy_retired.id
    assert response.skipped[0].config_version == 8
    assert "referenced" in response.skipped[0].reason
    db.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_delete_retired_model_bindings_rejects_unsupported_purpose():
    """未知用途必须返回 404 资源不存在，不执行任何查询。"""
    db = AsyncMock()
    with pytest.raises(BusinessError) as exc_info:
        await model_bindings.delete_retired_model_bindings(db, purpose="unknown_role", actor=ADMIN)
    assert exc_info.value.code == ErrorCode.RESOURCE_NOT_FOUND


@pytest.mark.asyncio
async def test_delete_retired_route_delegates_to_service(monkeypatch):
    """API 路由直接把用途和管理员身份透传给批量删除服务。"""
    expected = model_bindings.RetiredBindingsDeleteResponse(
        purpose=VISION_PURPOSE, deleted_count=3, skipped_count=0, skipped=[]
    )
    called: list[tuple[str, uuid.UUID]] = []

    async def fake_service(db, *, purpose: str, actor: Identity):
        called.append((purpose, actor.user_id))
        return expected

    monkeypatch.setattr(settings_api, "delete_retired_model_bindings", fake_service)
    result = await settings_api.delete_retired_model_bindings_route(
        purpose=VISION_PURPOSE, db=AsyncMock(), actor=ADMIN
    )
    assert result == expected
    assert called == [(VISION_PURPOSE, ADMIN.user_id)]
