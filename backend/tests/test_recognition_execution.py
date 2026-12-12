"""冻结的业务动作必须使用其角色，退役的快照不得再执行。"""
import pytest

from app.clients.split_constants import LAYOUT_PURPOSE, REVIEW_PURPOSE, VISION_PURPOSE
from app.services.imports.recognition import frozen_model_role, retired_recognition_error
from app.utils.errors import BusinessError


def test_layout_and_review_use_their_own_roles():
    snapshot = {"purpose": VISION_PURPOSE, "requested_purpose": LAYOUT_PURPOSE,
                "process_policy_version": 2, "provider_version": 5, "request_parameters": {}}
    assert frozen_model_role(snapshot, LAYOUT_PURPOSE) == VISION_PURPOSE
    with pytest.raises(BusinessError):
        frozen_model_role(snapshot, REVIEW_PURPOSE)


@pytest.mark.parametrize("inputs", [
    {"recognition_review": {}}, {"recognition_evaluation": True},
    {"layout_binding": {"purpose": LAYOUT_PURPOSE}},
])
def test_retired_pipeline_cannot_resume(inputs):
    assert retired_recognition_error(inputs)
