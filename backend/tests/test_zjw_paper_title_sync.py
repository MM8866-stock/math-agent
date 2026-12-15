"""组卷网真实标题回写（Paper 与 ImportBatchItem）单元测试。"""

from sqlalchemy.orm import Session
import pytest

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
