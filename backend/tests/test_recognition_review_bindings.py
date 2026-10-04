"""新增用途继承和任务快照的离线测试。"""
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.clients.split_constants import (
    CHAT_PURPOSES, RECOGNITION_REVIEW_PURPOSES, VISION_PURPOSE, TEXT_PURPOSE,
)
from app.services.imports import recognition
from app.services.settings.model_bindings import _chat_version_lock
from app.utils.errors import BusinessError


@pytest.mark.asyncio
async def test_dynamic_inheritance_tracks_current_vision_without_mutating_snapshot(monkeypatch):
    active = SimpleNamespace(parameters={}, provider_id="provider", model_name="vision-1",
                             id="binding-1", config_version=1, purpose=VISION_PURPOSE)
    db = SimpleNamespace(scalar=AsyncMock(return_value=None),
                         get=AsyncMock(return_value=SimpleNamespace(is_enabled=True, id="provider", version=1)))
    async def current(_db, purpose):
        return active if purpose == VISION_PURPOSE else None
    monkeypatch.setattr(recognition, "_active_binding", current)
    monkeypatch.setattr(recognition, "binding_images_ok", AsyncMock(return_value=True))
    snapshots = []
    for purpose in RECOGNITION_REVIEW_PURPOSES:
        snapshot, reason = await recognition._resolve_binding(db, purpose, images=True)
        assert reason is None
        assert snapshot["shared_from"] == VISION_PURPOSE
        assert snapshot["requested_purpose"] == purpose
        snapshots.append(snapshot)
    frozen = deepcopy(snapshots)
    active.model_name = "vision-2"
    new, _ = await recognition._resolve_binding(db, RECOGNITION_REVIEW_PURPOSES[0], images=True)
    assert new["model_name"] == "vision-2"
    assert snapshots == frozen
    assert all(item["model_name"] == "vision-1" for item in snapshots)


@pytest.mark.asyncio
async def test_explicit_disabled_binding_does_not_fall_back(monkeypatch):
    db = SimpleNamespace(scalar=AsyncMock(return_value=SimpleNamespace(is_enabled=False)))
    fallback = AsyncMock()
    monkeypatch.setattr(recognition, "_active_binding", fallback)
    snapshot, reason = await recognition._resolve_binding(db, RECOGNITION_REVIEW_PURPOSES[0], images=True)
    assert snapshot is None and reason
    fallback.assert_not_called()


@pytest.mark.asyncio
async def test_freeze_all_effective_bindings_and_require_images(monkeypatch):
    calls = []
    async def freeze(db, purpose, *, images):
        calls.append((purpose, images))
        return {"model_name": purpose, "supports_images": True}
    monkeypatch.setattr(recognition, "_freeze_binding", freeze)
    monkeypatch.setattr(recognition, "mineru_config_snapshot", lambda: {"version": "test"})
    result = await recognition.freeze_recognition_review(None)
    assert result["schema"] == "recognition-review-v1"
    assert set(result["bindings"]) == {*RECOGNITION_REVIEW_PURPOSES, TEXT_PURPOSE}
    assert [images for _, images in calls] == [True, False, True, False]
    async def invalid(*args, **kwargs):
        return {"supports_images": False}
    monkeypatch.setattr(recognition, "_freeze_binding", invalid)
    with pytest.raises(BusinessError):
        await recognition.freeze_recognition_review(None)


def test_new_purposes_have_unique_locks_and_chat_contract():
    locks = [_chat_version_lock(purpose) for purpose in CHAT_PURPOSES]
    assert len(set(locks)) == len(locks)
    assert set(RECOGNITION_REVIEW_PURPOSES) <= set(CHAT_PURPOSES)
