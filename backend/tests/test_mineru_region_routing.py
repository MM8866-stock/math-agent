"""新版 mineru-region-v1 的版本、阶段和整卷复用决策。"""

from __future__ import annotations

import json
import uuid
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.config import settings
from app.models import ImportJobStage, Paper
from app.services.imports.mineru_snapshot import (
    frozen_mineru_limits,
    mineru_config_snapshot,
    mineru_fingerprint,
    require_mineru_snapshot,
)
from app.services.imports.recognition import (
    PIPELINE_LEGACY,
    PIPELINE_MINERU_REGION,
    PIPELINE_REGION,
    freeze_region_selection,
    pipeline_version,
    stage_after_mineru,
    stage_after_prepare,
    uses_legacy_markdown,
)
from app.services.imports.reprocessing import reprocess_plan
from app.services.imports.stages.embed import candidates_ready
from app.services.imports.stages.mineru import (
    mineru_output_conflict,
    reusable_mineru_batch,
    validate_region_mineru_output,
)
from app.services.imports.stages.mineru import _select_content_list
from app.services.imports.stages.prepare_pdf import ImportStageError
from app.tasks.import_pipeline.dispatcher import dispatch_decision, next_stage
from app.utils.errors import BusinessError
from app.pipeline.mineru_client import MinerUResult


def test_missing_version_stays_legacy_and_unknown_version_is_rejected():
    """确认缺少版本时按旧流水线处理，未知版本被拒绝且不回退。"""
    assert pipeline_version({}) == PIPELINE_LEGACY
    assert pipeline_version({"pipeline_version": PIPELINE_REGION}) == PIPELINE_REGION
    assert uses_legacy_markdown(None) is True
    with pytest.raises(BusinessError, match="未回退到历史流程"):
        pipeline_version({"pipeline_version": "future-pipeline"})


def test_prepare_and_mineru_choose_stages_without_falling_back_to_splitting():
    """确认准备与 MinerU 阶段各自选路，不退回旧拆分流程。"""
    assert stage_after_prepare({}) is ImportJobStage.mineru
    assert stage_after_prepare({"pipeline_version": PIPELINE_REGION}) is ImportJobStage.locating_questions
    assert stage_after_prepare({"pipeline_version": PIPELINE_MINERU_REGION}) is ImportJobStage.mineru
    assert stage_after_mineru({}) is ImportJobStage.splitting
    assert stage_after_mineru({"pipeline_version": PIPELINE_MINERU_REGION}) is ImportJobStage.locating_questions
    with pytest.raises(BusinessError):
        stage_after_mineru({"pipeline_version": "future-pipeline"})


def test_dispatcher_does_not_send_the_new_pipeline_to_splitting():
    """确认调度器不会把新流水线送去旧拆分阶段，并对未知版本判失败。"""
    assert next_stage("mineru") == "splitting"
    assert next_stage("mineru", pipeline=PIPELINE_MINERU_REGION) == "locating_questions"
    assert next_stage("awaiting_region_review", pipeline=PIPELINE_MINERU_REGION) == "extracting_questions"
    assert next_stage("splitting", pipeline=PIPELINE_MINERU_REGION) is None
    assert next_stage("mineru", pipeline="future-pipeline") is None
    assert dispatch_decision("splitting", {"pipeline_version": PIPELINE_MINERU_REGION}, "running") == "fail"
    assert dispatch_decision("splitting", {"pipeline_version": PIPELINE_REGION}, "running") == "fail"
    assert dispatch_decision("mineru", {"pipeline_version": PIPELINE_REGION}, "running") == "fail"
    assert dispatch_decision("locating_questions", {"pipeline_version": PIPELINE_REGION}, "running") == "run"
    assert dispatch_decision("mineru", {"pipeline_version": PIPELINE_MINERU_REGION}, "running") == "run"
    assert dispatch_decision("awaiting_region_review", {"pipeline_version": PIPELINE_MINERU_REGION}, "running") == "pause"
    assert dispatch_decision("preparing_pdf", {"pipeline_version": "future-pipeline"}, "queued") == "fail"
    assert dispatch_decision("cropping_questions", {}, "running") == "fail"


def test_embedding_reads_the_new_pipeline_from_extraction_not_splitting():
    """确认嵌入阶段按抽取阶段的产物判断候选是否就绪，而不看旧拆分阶段。"""
    ready = SimpleNamespace(
        stage_inputs={"pipeline_version": PIPELINE_MINERU_REGION},
        stage_states={"extracting_questions": {"status": "succeeded"}},
    )
    split_only = SimpleNamespace(
        stage_inputs={"pipeline_version": PIPELINE_MINERU_REGION},
        stage_states={"splitting": {"status": "succeeded"}},
    )
    assert candidates_ready(ready) is True
    assert candidates_ready(split_only) is False


def test_mineru_snapshot_has_no_secret_and_fingerprint_tracks_source_and_config(monkeypatch):
    """确认 MinerU 配置快照不含密钥，指纹随来源与配置变化，配置漂移时拒绝复用。"""
    monkeypatch.setattr(settings, "MINERU_TOKEN", "secret-mineru-token")
    snapshot = mineru_config_snapshot()
    encoded = json.dumps(snapshot)
    assert settings.MINERU_TOKEN not in encoded
    assert "token" not in encoded.lower()
    assert snapshot["parser_version"] is None
    assert snapshot["artifact_schema_version"] == "mineru-layout-3.4.4-v1"
    assert require_mineru_snapshot(snapshot) == snapshot
    first = mineru_fingerprint("a" * 64, snapshot)
    assert mineru_fingerprint("b" * 64, snapshot) != first
    changed = {**snapshot, "request_parameters": {"is_ocr": False, "model_version": "vlm"}}
    with pytest.raises(BusinessError, match="未自动切换服务"):
        require_mineru_snapshot(changed)


def test_same_batch_is_reused_only_when_source_and_fingerprint_match():
    """确认只有来源与指纹都一致时才复用同一批次，否则判冲突。"""
    state = {
        "batch_id": "batch-1",
        "standard_pdf_checksum": "a" * 64,
        "mineru_fingerprint": "fp",
        "status": "failed",
    }
    assert reusable_mineru_batch(state, fingerprint="fp", checksum="a" * 64) == "batch-1"
    assert reusable_mineru_batch(state, fingerprint="other", checksum="a" * 64) is None
    assert reusable_mineru_batch(state, fingerprint=None, checksum="a" * 64) is None
    legacy = {"batch_id": "batch-1", "standard_pdf_checksum": "a" * 64, "status": "failed"}
    assert reusable_mineru_batch(legacy, fingerprint=None, checksum="a" * 64) == "batch-1"
    assert mineru_output_conflict(
        {**state, "status": "succeeded"}, fingerprint="other", checksum="a" * 64
    ) is True
    assert mineru_output_conflict(
        {"status": "failed", "mineru_fingerprint": "old"}, fingerprint="new", checksum="a" * 64
    ) is False


def test_region_layout_validation_ignores_bad_formula_text(tmp_path):
    """确认区域版质量校验忽略公式文本错误，只统计页、内容块与图片。"""
    root = tmp_path / "out"
    (root / "images").mkdir(parents=True)
    (root / "images" / "p1.png").write_bytes(b"png")
    (root / "full.md").write_text("公式 $x+1", encoding="utf-8")
    (root / "content_list_v2.json").write_text("[]", encoding="utf-8")
    (root / "content_list.json").write_text('[{"page_idx": 0}]', encoding="utf-8")
    (root / "layout.json").write_text(
        json.dumps(
            {
                "_version_name": "3.4.4",
                "_backend": "vlm",
                "pdf_info": [
                    {
                        "page_idx": 0,
                        "page_size": [10, 20],
                        "para_blocks": [{"image_path": "images/p1.png"}],
                        "discarded_blocks": [],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    result = MinerUResult(
        batch_id="batch",
        markdown_path=root / "content_list_v2.json",
        content_list_path=root / "content_list_v2.json",
        asset_dir=root,
    )
    summary = validate_region_mineru_output(result, pdf_page_count=1)
    assert summary["text_quality_gate"] == "not_applied"
    assert summary["content_list_file"] == "content_list.json"
    assert summary["image_count"] == 1
    assert summary["parser_backend"] == "vlm"
    assert _select_content_list(root).name == "content_list.json"


def test_region_layout_accepts_bare_image_name_that_lives_in_images_directory(tmp_path):
    """MinerU 3.4.4 的 layout.json 只给裸图片文件名，文件实际解在 images/ 下。

    同一批产物的 content_list 给的是 "images/<name>"；只按相对解包根目录解析时，
    layout.json 的引用全部落空，真实任务会在 mineru 阶段直接失败
    （实测：MINERU_OUTPUT_INCOMPLETE「MinerU 图片资产不存在或不是普通文件」）。
    """

    root = tmp_path / "out"
    (root / "images").mkdir(parents=True)
    (root / "images" / "p1.png").write_bytes(b"png")
    (root / "full.md").write_text("题干", encoding="utf-8")
    (root / "content_list.json").write_text('[{"page_idx": 0}]', encoding="utf-8")
    (root / "layout.json").write_text(
        json.dumps(
            {
                "_version_name": "3.4.4",
                "_backend": "hybrid",
                "pdf_info": [
                    {
                        "page_idx": 0,
                        "page_size": [10, 20],
                        "para_blocks": [{"image_path": "p1.png"}],
                        "discarded_blocks": [],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    result = MinerUResult(
        batch_id="batch",
        markdown_path=root / "full.md",
        content_list_path=root / "content_list.json",
        asset_dir=root,
    )

    summary = validate_region_mineru_output(result, pdf_page_count=1)

    assert summary["image_count"] == 1


def test_region_layout_rejects_bare_image_name_missing_from_every_asset_dir(tmp_path):
    """裸文件名在所有资产目录里都找不到时仍然显式失败，不静默丢图。"""

    root = tmp_path / "out"
    (root / "images").mkdir(parents=True)
    (root / "full.md").write_text("题干", encoding="utf-8")
    (root / "content_list.json").write_text('[{"page_idx": 0}]', encoding="utf-8")
    (root / "layout.json").write_text(
        json.dumps(
            {
                "_version_name": "3.4.4",
                "_backend": "hybrid",
                "pdf_info": [
                    {
                        "page_idx": 0,
                        "page_size": [10, 20],
                        "para_blocks": [{"image_path": "missing.png"}],
                        "discarded_blocks": [],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    result = MinerUResult(
        batch_id="batch",
        markdown_path=root / "full.md",
        content_list_path=root / "content_list.json",
        asset_dir=root,
    )

    with pytest.raises(ImportStageError) as raised:
        validate_region_mineru_output(result, pdf_page_count=1)

    assert raised.value.code == "MINERU_OUTPUT_INCOMPLETE"

def _bare_image_result(root, copies: dict[str, bytes]) -> MinerUResult:
    """构造 layout.json 只引用裸文件名 p1.png、同名文件分布在给定目录下的产物。"""

    root.mkdir(parents=True)
    for directory, content in copies.items():
        (root / directory).mkdir(exist_ok=True)
        (root / directory / "p1.png").write_bytes(content)
    (root / "full.md").write_text("题干", encoding="utf-8")
    (root / "content_list.json").write_text('[{"page_idx": 0}]', encoding="utf-8")
    (root / "layout.json").write_text(
        json.dumps(
            {
                "_version_name": "3.4.4",
                "_backend": "hybrid",
                "pdf_info": [
                    {
                        "page_idx": 0,
                        "page_size": [10, 20],
                        "para_blocks": [{"image_path": "p1.png"}],
                        "discarded_blocks": [],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return MinerUResult(
        batch_id="batch",
        markdown_path=root / "full.md",
        content_list_path=root / "content_list.json",
        asset_dir=root,
    )


def test_region_layout_rejects_bare_image_name_with_conflicting_copies(tmp_path):
    """同名裸引用在 images/ 与 pages/ 下内容不同，无法唯一对应，须报歧义而不是取第一个。"""

    result = _bare_image_result(tmp_path / "out", {"images": b"png-a", "pages": b"png-b"})

    with pytest.raises(ImportStageError) as raised:
        validate_region_mineru_output(result, pdf_page_count=1)

    assert raised.value.code == "MINERU_OUTPUT_AMBIGUOUS"


def test_region_layout_accepts_bare_image_name_with_identical_copies(tmp_path):
    """多个目录下是同一份内容时对应关系唯一，不算歧义。"""

    result = _bare_image_result(tmp_path / "out", {"images": b"png", "pages": b"png"})

    summary = validate_region_mineru_output(result, pdf_page_count=1)

    assert summary["image_count"] == 1


def test_mineru_region_pipeline_is_disabled_by_default():
    """字段默认值必须是关闭；只看代码默认，不读本机 .env。"""

    assert type(settings).model_fields["MINERU_REGION_ENABLED"].default is False



def test_region_layout_rejects_incomplete_structure_without_guessing(tmp_path):
    """确认结构不完整的区域产物按契约不支持失败，不做猜测补全。"""
    root = tmp_path / "out"
    root.mkdir()
    (root / "full.md").write_text("x", encoding="utf-8")
    (root / "content_list.json").write_text("[]", encoding="utf-8")
    (root / "layout.json").write_text(
        json.dumps(
            {
                "_version_name": "9.9.9",
                "_backend": "vlm",
                "pdf_info": [],
            }
        ),
        encoding="utf-8",
    )
    result = MinerUResult(batch_id="batch", asset_dir=root, markdown_path=root / "full.md", content_list_path=root / "content_list.json")
    with pytest.raises(ImportStageError) as raised:
        validate_region_mineru_output(result, pdf_page_count=1)
    assert raised.value.code == "MINERU_CONTRACT_UNSUPPORTED"


def test_reprocess_preserves_explicit_pipeline_and_rejects_markdown_resplit():
    """确认重跑保留显式指定的流水线，并拒绝按 Markdown 重拆的请求。"""
    parent = {
        "pipeline_version": PIPELINE_MINERU_REGION,
        "recognition_mode": "vision_llm",
        "review_policy": "two-human-gates-v1",
    }
    kept = reprocess_plan(parent, None, "reparse")
    assert kept["pipeline_version"] == PIPELINE_MINERU_REGION
    assert kept == {"pipeline_version": PIPELINE_MINERU_REGION}
    legacy = reprocess_plan({}, None, "resplit")
    assert legacy["pipeline_version"] == PIPELINE_LEGACY
    with pytest.raises(BusinessError, match="不支持 Markdown"):
        reprocess_plan({"pipeline_version": PIPELINE_REGION}, None, "resplit")
    with pytest.raises(BusinessError, match="重新解析"):
        reprocess_plan(parent, None, "resplit")
    explicit = reprocess_plan(parent, PIPELINE_MINERU_REGION, "reparse")
    assert explicit["pipeline_version"] == PIPELINE_MINERU_REGION
    assert explicit == kept  # Explicitly repeating the pipeline never selects current config.
    assert parent["pipeline_version"] == PIPELINE_MINERU_REGION
    upgraded = reprocess_plan({}, PIPELINE_MINERU_REGION, "reparse")
    assert upgraded == {"pipeline_version": PIPELINE_MINERU_REGION}
    with pytest.raises(BusinessError):
        reprocess_plan({}, "future-pipeline", "reparse")


@pytest.mark.asyncio
async def test_new_pipeline_entry_is_closed_unless_explicitly_enabled(monkeypatch):
    # 显式关闭：本机 .env 可能为验证真实链路而打开入口，用例不该依赖环境取值。
    """确认新流水线入口在开关关闭前不可用，旧流水线仍可用。"""
    monkeypatch.setattr(settings, "MINERU_REGION_ENABLED", False)
    with pytest.raises(BusinessError, match="尚未开放"):
        await freeze_region_selection(object(), None, version=PIPELINE_MINERU_REGION)
    from app.services.imports.recognition import _freeze_region_selection
    # This unit test isolates pipeline gating; complete database freezing is covered separately.
    legacy = await _freeze_region_selection(object(), None, version=PIPELINE_LEGACY)
    assert legacy == {"pipeline_version": PIPELINE_LEGACY}


def test_require_mineru_snapshot_keeps_historical_budgets(monkeypatch):
    """确认历史任务的 MinerU 预算不被在线设置覆盖，缺失预算时拒绝改写。"""
    snapshot = mineru_config_snapshot()
    historical = {**snapshot, "max_submits": 2, "max_polls": 4}
    monkeypatch.setattr(settings, "MINERU_MAX_SUBMITS", 9)
    monkeypatch.setattr(settings, "MINERU_MAX_POLLS", 9)
    kept = require_mineru_snapshot(historical)
    assert kept is historical
    assert kept["max_submits"] == 2
    assert kept["max_polls"] == 4
    assert frozen_mineru_limits(historical) == (2, 4)
    missing = dict(snapshot)
    missing.pop("max_polls")
    with pytest.raises(BusinessError, match="未改写历史预算"):
        require_mineru_snapshot(missing)


def test_select_content_list_rejects_same_priority_duplicates(tmp_path):
    """确认同优先级存在多个 content_list 时报歧义，嵌套目录中的唯一文件仍可选中。"""
    root = tmp_path / "out"
    (root / "a").mkdir(parents=True)
    (root / "b").mkdir()
    (root / "a" / "content_list.json").write_text("[1]", encoding="utf-8")
    (root / "b" / "content_list.json").write_text("[2]", encoding="utf-8")
    with pytest.raises(ImportStageError) as raised:
        _select_content_list(root)
    assert raised.value.code == "MINERU_OUTPUT_AMBIGUOUS"
    single = tmp_path / "single"
    (single / "nested").mkdir(parents=True)
    chosen = single / "nested" / "content_list_v2.json"
    chosen.write_text("[]", encoding="utf-8")
    assert _select_content_list(single) == chosen


def test_question_review_completion_sets_progress_and_keeps_reviewed_state():
    """确认题目审核完成时写入进度并保留已审核状态，不改动当前结果指针。"""
    from app.tasks.import_pipeline.dispatcher import _record_question_review

    class Guard:
        def __init__(self):
            self.added = []

        def add(self, item):
            self.added.append(item)

        def get(self, *_args, **_kwargs):
            raise AssertionError("must not load paper")

        def scalar(self, statement):
            assert statement.column_descriptions[0]["entity"] is Paper
            return None

        def execute(self, *_args, **_kwargs):
            raise AssertionError("must not change paper questions")

    db = Guard()
    job = SimpleNamespace(
        id=uuid.uuid4(),
        paper_id=uuid.uuid4(),
        stage_states={},
        stage_outputs={},
        status=None,
        finished_at=None,
        progress=Decimal("0.8000"),
        error_code="OLD",
        error_detail={"message": "old"},
        current_result_job_id="untouched",
    )
    _record_question_review(db, job)
    assert job.progress == 1
    assert job.stage_outputs["question_review"]["status"] == "pending"
    assert job.current_result_job_id == "untouched"
    assert db.added
    job.stage_outputs = {
        "question_review": {"status": "finalized", "published_count": 2}
    }
    job.stage_states = {"question_review": {"status": "finalized", "summary": "kept"}}
    job.progress = Decimal("0.8000")
    db.added.clear()
    _record_question_review(db, job)
    assert job.progress == 1
    assert job.stage_outputs["question_review"] == {
        "status": "finalized",
        "published_count": 2,
    }
    assert job.stage_states["question_review"]["summary"] == "kept"
    assert db.added == []
    assert job.current_result_job_id == "untouched"
