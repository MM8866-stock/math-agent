"""独立连接读回，证明真实提交及锁释放；不使用回滚试点的夹具。"""
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import ImportBatchItem, Paper
from app.services.zjw.question_llm import _sync_paper_title_from_html
from tests.zjw_title_support import SOURCE_URL, _create_zjw_paper_and_item


def test_title_visible_after_real_commit(clean_business_tables, sync_session_factory):
    title = "热点08 平面向量-1"
    with sync_session_factory() as writer:
        paper, item, job = _create_zjw_paper_and_item(writer)
        paper_id, item_id = paper.id, item.id
        _sync_paper_title_from_html(writer, job.id, SOURCE_URL, f"<html><body><h1>{title}</h1></body></html>")
        with Session(writer.get_bind()) as reader:
            assert reader.scalar(select(Paper.paper_title).where(Paper.id == paper_id).with_for_update(nowait=True)) == title
            assert reader.scalar(select(ImportBatchItem.paper_title).where(
                ImportBatchItem.id == item_id,
            ).with_for_update(nowait=True)) == title
