import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.models import (
    ImportBatch,
    ImportBatchItem,
    ImportBatchItemStatus,
    ImportJob,
    Paper,
)
from app.services.imports.submission import persist_zjw_discovered_papers
from app.services.imports.zjw_discovery import DiscoveredPaper
from tests.conftest import TestSessionLocal, USER_ID


@pytest.mark.asyncio
async def test_manifest_persists_order_duplicate_and_no_jobs(clean_business_tables):
    papers = [
        DiscoveredPaper(
            source_url=f"https://zujuan.xkw.com/gzsx/shijuan/{n}p1.html",
            canonical_url=f"https://zujuan.xkw.com/gzsx/shijuan/{n}p1.html",
            source_external_id=str(n),
            source_title=f"Paper {n}",
            discovered_from_url=None,
        )
        for n in (880001, 880002)
    ]
    async with TestSessionLocal() as db:
        first = ImportBatch(created_by=USER_ID, source="zjw", input_payload={})
        db.add(first)
        await db.flush()
        summary = await persist_zjw_discovered_papers(
            db,
            batch_id=first.id,
            papers=papers,
            normalized_subject="math",
            identity=None,
        )
        assert len(summary.created_item_ids) == 2
        again = await persist_zjw_discovered_papers(
            db,
            batch_id=first.id,
            papers=papers,
            normalized_subject="math",
            identity=None,
        )
        assert again.already_recorded_count == 2
        second = ImportBatch(created_by=USER_ID, source="zjw", input_payload={})
        db.add(second)
        await db.flush()
        duplicate = await persist_zjw_discovered_papers(
            db,
            batch_id=second.id,
            papers=papers,
            normalized_subject="math",
            identity=None,
        )
        assert duplicate.skipped_count == 2
        items = list(
            await db.scalars(
                select(ImportBatchItem)
                .where(ImportBatchItem.batch_id == first.id)
                .order_by(ImportBatchItem.source_order)
            )
        )
        assert [item.source_order for item in items] == [1, 2]
        assert all(
            item.job_id is None and item.status == ImportBatchItemStatus.discovered
            for item in items
        )
        assert await db.scalar(select(func.count(ImportJob.id))) == 0
        assert all(
            paper.created_by_job_id is None for paper in await db.scalars(select(Paper))
        )
        assert set(
            await db.scalars(
                select(ImportBatchItem.status).where(
                    ImportBatchItem.batch_id == second.id
                )
            )
        ) == {ImportBatchItemStatus.duplicate}
        with pytest.raises(IntegrityError):
            async with db.begin_nested():
                db.add(
                    ImportBatchItem(
                        batch_id=first.id,
                        source_order=1,
                        source_url="duplicate-order",
                        status=ImportBatchItemStatus.restricted,
                    )
                )
                await db.flush()
        db.add(
            ImportBatchItem(
                batch_id=first.id,
                source_order=3,
                source_url="restricted",
                status=ImportBatchItemStatus.restricted,
                error_code="access_restricted",
            )
        )
        await db.commit()
        assert await db.scalar(select(func.count(ImportJob.id))) == 0
