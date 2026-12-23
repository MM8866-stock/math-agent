"""组卷网真实标题回写（Paper 与 ImportBatchItem）单元测试。"""

from datetime import UTC, datetime

from sqlalchemy.orm import Session
import pytest

from app.services.imports.stages.prepare_pdf import ImportStageError
from app.services.imports.submission import apply_zjw_source_title
from app.services.zjw.question_llm import _sync_paper_title_from_html
from tests.rollback_support import rollback_db as _rollback_db, title_db_baseline  # noqa: F401
from tests.zjw_title_support import SOURCE_URL, _create_zjw_paper_and_item


@pytest.fixture
def db(rollback_db):
    """共享一条受外层事务保护的真实 PostgreSQL 连接。"""
    return rollback_db


def test_apply_zjw_source_title_updates_placeholder_paper_and_batch_item(db: Session):
    """占位标题会被真实来源标题替换，并同步到关联批次项。"""
    paper, item, _ = _create_zjw_paper_and_item(db)

    changed = apply_zjw_source_title(db, paper, "热点08 平面向量-1")
    assert changed is True
    db.commit()
    db.refresh(paper)
    db.refresh(item)
    assert paper.paper_title == "热点08 平面向量-1"
    assert paper.source_title == "热点08 平面向量-1"
    assert item.paper_title == "热点08 平面向量-1"


def test_apply_zjw_source_title_preserves_manual_title_and_ignores_badges(db: Session):
    """人工标题不可被来源标题或徽章噪声词覆盖。"""
    paper, item, _ = _create_zjw_paper_and_item(
        db,
        paper_title="自定义标题",
        source_title="旧来源标题",
        item_title="自定义标题",
    )

    changed = apply_zjw_source_title(db, paper, "一模")
    assert changed is False
    assert paper.paper_title == "自定义标题"
    assert paper.source_title == "旧来源标题"

    changed = apply_zjw_source_title(db, paper, "模拟预测")
    assert changed is False
    changed = apply_zjw_source_title(db, paper, "组卷网试卷 3628730")
    assert changed is False

    changed = apply_zjw_source_title(db, paper, "新来源标题")
    assert changed is True
    db.commit()
    db.refresh(paper)
    db.refresh(item)
    assert paper.paper_title == "自定义标题"
    assert paper.source_title == "新来源标题"
    assert item.paper_title == "自定义标题"


def test_apply_zjw_source_title_syncs_stale_batch_item_when_paper_already_named(db: Session):
    """Paper 已是真实标题但 ImportBatchItem 仍是占位名时应同步补齐。"""
    paper, item, _ = _create_zjw_paper_and_item(
        db,
        paper_title="热点08 平面向量-1",
        source_title="热点08 平面向量-1",
        item_title="组卷网试卷 3628730",
    )

    changed = apply_zjw_source_title(db, paper, "热点08 平面向量-1")
    assert changed is True
    db.commit()
    db.refresh(item)
    assert item.paper_title == "热点08 平面向量-1"


@pytest.mark.parametrize(
    "html",
    [
        "<html><body><h1>热点08 平面向量-1</h1></body></html>",
        "<html><head><title>热点08 平面向量-1 - 组卷网</title></head><body></body></html>",
    ],
)
def test_sync_paper_title_from_html_writes_real_title(db: Session, html: str):
    """逐题识别读取到详情页 HTML 后应回写 Paper 与 ImportBatchItem 真实标题。"""
    paper, item, job = _create_zjw_paper_and_item(db)

    _sync_paper_title_from_html(db, job.id, SOURCE_URL, html)
    db.refresh(paper)
    db.refresh(item)
    assert paper.paper_title == "热点08 平面向量-1"
    assert paper.source_title == "热点08 平面向量-1"
    assert item.paper_title == "热点08 平面向量-1"


def test_sync_paper_title_from_html_skips_non_detail_url(db: Session):
    """非详情页 URL 安全跳过，不抛出异常也不篡改原标题。"""
    paper, item, job = _create_zjw_paper_and_item(db)

    _sync_paper_title_from_html(
        db,
        job.id,
        "https://zujuan.xkw.com/search",
        "<html><body><h1>列表页</h1></body></html>",
    )
    db.refresh(paper)
    db.refresh(item)
    assert paper.paper_title == "组卷网试卷 3628730"
    assert paper.source_title is None
    assert item.paper_title == "组卷网试卷 3628730"


def test_detail_sync_replaces_classification_and_keeps_manual_title(db):
    paper, item, job = _create_zjw_paper_and_item(
        db, paper_title="自定标题", item_title="自定标题", source_title="旧来源标题",
    )
    paper.grade, paper.exam_type = "高三", "高考真题"
    db.commit()
    html = """
    <h1>高三春季高考仿真模拟卷</h1>
    <div class="info-list"><span class="item">上海市</span><span class="item">高二</span>
    <span class="item">学业考试模拟</span><span class="item">2026/01/15</span></div>
    """
    _sync_paper_title_from_html(db, job.id, SOURCE_URL, html)
    db.refresh(paper)
    assert (paper.paper_title, item.paper_title) == ("自定标题", "自定标题")
    assert (paper.grade, paper.exam_type) == ("高二", "模拟预测")
    assert (paper.source_raw_grade, paper.source_raw_exam_type) == ("高二", "学业考试模拟")
    assert (paper.source_raw_province, paper.source_info_date) == ("上海市", "2026/01/15")
    first_capture = paper.source_raw_captured_at
    assert first_capture.utcoffset() is not None
    _sync_paper_title_from_html(db, job.id, SOURCE_URL, html)
    db.refresh(paper)
    assert paper.source_raw_captured_at > first_capture
    second_capture = paper.source_raw_captured_at
    _sync_paper_title_from_html(db, job.id, SOURCE_URL, "<h1>高三期中考试</h1>")
    db.refresh(paper)
    assert (paper.grade, paper.exam_type) == ("高二", "模拟预测")
    assert paper.source_raw_captured_at == second_capture
    assert paper.source_raw_exam_type == "学业考试模拟"
    _sync_paper_title_from_html(db, job.id, SOURCE_URL, """
    <div class="info-list"><span class="item"></span><span class="item">高一</span>
    <span class="item">学业考试</span></div>
    """)
    db.refresh(paper)
    assert (paper.grade, paper.exam_type) == ("高一", "学业水平考试")
    assert (paper.source_raw_grade, paper.source_raw_exam_type) == ("高一", "学业考试")
    assert paper.source_raw_province is paper.source_info_date is None
    assert paper.source_raw_captured_at > second_capture


def test_unmapped_type_stays_raw_while_canonical_uses_title(db):
    paper, _, _ = _create_zjw_paper_and_item(db)
    paper.exam_type = "一模"
    assert apply_zjw_source_title(db, paper, "高一期末", raw_exam_type="新增高考真题分类")
    assert paper.source_raw_exam_type == "新增高考真题分类"
    assert paper.exam_type == "期末"


def test_batch_grade_checks_source_before_title(db):
    paper, _, job = _create_zjw_paper_and_item(db)
    paper.created_by_job_id = job.id
    job.stage_inputs = {**job.stage_inputs, "grade": "高一"}
    assert apply_zjw_source_title(db, paper, "高三模拟预测", raw_grade="高一")
    assert paper.grade == "高一"
    with pytest.raises(ImportStageError) as exc:
        apply_zjw_source_title(db, paper, "高一模拟预测", raw_grade="高二")
    assert exc.value.code == "ZJW_SOURCE_GRADE_CONFLICT"
    assert paper.source_raw_grade == "高一"
    with pytest.raises(ImportStageError) as ambiguous:
        apply_zjw_source_title(db, paper, "高二期中", raw_grade="高一、高二")
    assert ambiguous.value.code == "ZJW_SOURCE_GRADE_CONFLICT"


def test_cached_detail_preserves_newer_snapshot_and_checks_identity(db):
    paper, _, job = _create_zjw_paper_and_item(db)
    first, second = datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 2, 1, tzinfo=UTC)
    html = """<link rel="canonical" href="/11p3628730.html"><h1>新标题</h1>
    <div class="info-list"><span class="item">上海</span><span class="item">高一</span>
    <span class="item">期中</span></div>"""
    _sync_paper_title_from_html(db, job.id, SOURCE_URL + "?grade=2", html, captured_at=second)
    _sync_paper_title_from_html(
        db, job.id, SOURCE_URL, html.replace("新标题", "旧标题").replace("期中", "期末"), captured_at=first,
    )
    db.refresh(paper)
    assert paper.source_raw_captured_at == second
    assert paper.source_raw_exam_type == paper.exam_type == "期中"
    assert paper.source_title == "新标题"
    with pytest.raises(ImportStageError) as exc:
        _sync_paper_title_from_html(db, job.id, SOURCE_URL, html.replace("3628730", "3628731"))
    assert exc.value.code == "ZJW_SOURCE_IDENTITY_CONFLICT"


@pytest.mark.parametrize("field,limit", [
    ("raw_grade", 64), ("raw_exam_type", 128), ("province", 128), ("info_date", 32),
])
def test_oversized_raw_fields_are_rejected_before_mutation(db, field, limit):
    paper, _, _ = _create_zjw_paper_and_item(db)
    with pytest.raises(ImportStageError) as exc:
        apply_zjw_source_title(db, paper, "高三一模", **{field: "甲" * (limit + 1)})
    assert exc.value.code == "ZJW_SOURCE_INFO_INVALID"
    assert paper.source_raw_captured_at is None
    assert paper.source_title is None
