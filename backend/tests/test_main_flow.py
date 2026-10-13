"""当前主流程：成功试卷入库、批量删除、删导入留试卷、切题模型门槛、答案提取。"""

import uuid

import pytest

from app.models import (
    ImportBatch,
    ImportJob,
    ImportJobStatus,
    ImportJobType,
    ModelBinding,
    ModelBindingStatus,
    ModelProvider,
    ModelProviderRevision,
    Paper,
)
from app.services.imports.execution_config import freeze_execution_config
from app.services.imports.recognition import PIPELINE_LEGACY
from app.services.questions.normalization import extract_answer_solution
from app.utils.errors import BusinessError, ErrorCode
from tests.conftest import USER_ID


async def _paper(db_session, *, title, succeeded):
    batch = ImportBatch(created_by=USER_ID, source="local_upload", input_payload={})
    paper = Paper(
        paper_title=title,
        source_provider="local_upload",
        subject="math",
    )
    db_session.add_all([batch, paper])
    await db_session.flush()
    if not succeeded:
        return paper
    job = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.initial_import,
        status=ImportJobStatus.succeeded,
        stage_inputs={},
        stage_states={},
        stage_outputs={},
    )
    db_session.add(job)
    await db_session.flush()
    paper.created_by_job_id = job.id
    paper.current_result_job_id = job.id
    await db_session.flush()
    return paper


@pytest.mark.asyncio
async def test_paper_library_lists_only_successful_imports(client, db_session):
    """校验试卷库只列出导入成功的试卷。"""
    ready = await _paper(db_session, title=f"已成功-{uuid.uuid4().hex[:8]}", succeeded=True)
    pending = await _paper(db_session, title=f"未完成-{uuid.uuid4().hex[:8]}", succeeded=False)

    response = await client.get("/api/v1/papers", params={"page_size": 100})

    assert response.status_code == 200
    ids = {item["id"] for item in response.json()["items"]}
    assert str(ready.id) in ids
    assert str(pending.id) not in ids


@pytest.mark.asyncio
async def test_batch_delete_removes_selected_papers_and_reports_missing(client, db_session):
    """校验批量删除试卷并逐条报告不存在的 ID。"""
    first = await _paper(db_session, title=f"批量甲-{uuid.uuid4().hex[:8]}", succeeded=True)
    second = await _paper(db_session, title=f"批量乙-{uuid.uuid4().hex[:8]}", succeeded=True)
    missing = uuid.uuid4()

    response = await client.post(
        "/api/v1/papers/batch-delete",
        json={"paper_ids": [str(first.id), str(second.id), str(missing), str(first.id)]},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["deleted_count"] == 2
    assert body["failed_count"] == 1
    assert await db_session.get(Paper, first.id) is None
    assert await db_session.get(Paper, second.id) is None
    failed = next(item for item in body["results"] if item["status"] == "failed")
    assert failed["paper_id"] == str(missing)
    assert failed["code"] == ErrorCode.RESOURCE_NOT_FOUND.value


@pytest.mark.asyncio
async def test_new_import_requires_enabled_split_model(
    clean_business_tables, db_session, active_embedding_binding
):
    """校验新建导入要求切题模型已启用，否则报 RECOGNITION_MODEL_UNAVAILABLE。

    门禁自 e0ef9259 起由 ``freeze_execution_config`` 承担：legacy 流水线会走
    ``_freeze_binding(db, "question_split")``，各入口原先单独调用的
    ``require_active_split_model`` 已被它取代并删除，因此本用例改为锁定真实
    生产路径，而不是直接调用那个已经不存在的函数。

    ``clean_business_tables`` 必须写在签名最前：``active_embedding_binding``
    依赖它，若写在后面，它的 teardown TRUNCATE 会与 ``db_session`` 持有的行锁
    互相等待。
    """
    selection = {"pipeline_version": PIPELINE_LEGACY}

    with pytest.raises(BusinessError) as missing:
        await freeze_execution_config(db_session, selection)
    assert missing.value.code is ErrorCode.RECOGNITION_MODEL_UNAVAILABLE

    provider = ModelProvider(
        display_name=f"split-{uuid.uuid4().hex[:8]}",
        provider_type="openai",
        api_base_url="https://example.test/v1",
        api_key_ciphertext=b"ciphertext",
        api_key_mask="***",
        is_enabled=True,
        version=1,
        created_by=USER_ID,
        updated_by=USER_ID,
    )
    db_session.add(provider)
    await db_session.flush()
    revision = ModelProviderRevision(
        provider_id=provider.id,
        provider_version=1,
        provider_type=provider.provider_type,
        api_base_url=provider.api_base_url,
        api_key_ciphertext=provider.api_key_ciphertext,
        api_key_mask=provider.api_key_mask,
        created_by=USER_ID,
    )
    db_session.add(revision)
    await db_session.flush()
    binding = ModelBinding(
        purpose="question_split",
        provider_id=provider.id,
        provider_revision_id=revision.id,
        model_name="split-model",
        parameters={},
        config_version=1,
        status=ModelBindingStatus.active,
        is_enabled=False,
        created_by=USER_ID,
        updated_by=USER_ID,
    )
    db_session.add(binding)
    await db_session.flush()

    with pytest.raises(BusinessError) as disabled:
        await freeze_execution_config(db_session, selection)
    assert disabled.value.code is ErrorCode.RECOGNITION_MODEL_UNAVAILABLE

    binding.is_enabled = True
    await db_session.flush()
    frozen = await freeze_execution_config(db_session, selection)
    assert frozen["split_binding"]["model_name"] == "split-model"
    assert frozen["execution_config_schema"] == "execution-config-v1"


def test_split_text_keeps_labeled_answer_and_solution():
    """校验带标签的答案与解析被正确提取，无标签时为 None。"""
    answer, solution = extract_answer_solution(
        "1. 求解 2x+3=7。\n【答案】x=2\n【解析】移项后得到 2x=4。"
    )
    assert answer == "x=2"
    assert solution == "移项后得到 2x=4。"

    unlabeled_answer, unlabeled_solution = extract_answer_solution("只有题干，没有标签。")
    assert unlabeled_answer is None
    assert unlabeled_solution is None
