"""回填命令在专用测试库的只读、原子写入和重放契约。"""

from datetime import UTC, datetime
import json
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.models import AuditEvent, Paper
from scripts.backfill_zjw_raw_classification import backfill
from tests.zjw_title_support import SOURCE_URL, _create_zjw_paper_and_item


@pytest.fixture
def snapshot_case(clean_business_tables, sync_session_factory, tmp_path):
    with sync_session_factory() as db:
        paper, _, _ = _create_zjw_paper_and_item(db)
        paper.grade, paper.exam_type = "高一", "一模"
        db.commit()
        paths = [tmp_path / "one.json", tmp_path / "two.json"]
        record = {
            "url": SOURCE_URL, "title": "春季高考仿真模拟卷", "province": "上海市",
            "grade": "高二", "exam_type": "学业考试模拟", "date": "2026/9/8",
        }
        paths[0].write_text(json.dumps({str(paper.id): record}), encoding="utf-8")
        paths[1].write_text(json.dumps({str(uuid4()): {
            "url": "https://zujuan.xkw.com/11p3157790.html", "error": "SourcePaused:",
        }}), encoding="utf-8")
        yield db, paper, paths, tmp_path / "backup.json"


def test_backfill_only_raw_columns_reports_mismatch_and_replays(snapshot_case):
    db, paper, paths, backup = snapshot_case
    before = dict(db.execute(select(Paper.__table__)).mappings().one())
    preview = backfill(db, paths)
    assert preview["dry_run"] and preview["valid"] == preview["pending"] == 1
    assert preview["updated"] == 0 and len(preview["errors"]) == 1
    assert preview["mismatches"] == [{
        "id": str(paper.id), "url": SOURCE_URL,
        "differences": {"grade": {"old": "高一", "new": "高二"}, "exam_type": {"old": "一模", "new": "模拟预测"}},
    }]
    assert db.execute(select(Paper.__table__)).mappings().one() == before
    args = dict(apply=True, expected_count=1, backup=backup)
    assert backfill(db, paths, **args)["updated"] == 1
    db.commit()
    saved = backup.read_bytes()
    assert json.loads(saved) == [json.loads(json.dumps(before, default=str))]
    expected = {
        **before, "source_raw_grade": "高二", "source_raw_exam_type": "学业考试模拟",
        "source_raw_province": "上海市", "source_info_date": "2026/9/8",
        "source_raw_captured_at": datetime.fromtimestamp(paths[0].stat().st_mtime, UTC),
    }
    assert db.execute(select(Paper.__table__)).mappings().one() == expected
    replay = backfill(db, paths, **args)
    assert replay["pending"] == replay["updated"] == 0
    assert replay["skipped_existing"] == [{"id": str(paper.id), "identical": True}]
    db.commit()
    assert backup.read_bytes() == saved
    audit = db.scalars(select(AuditEvent).where(AuditEvent.action == "paper.zjw_raw_backfill")).one()
    assert audit.entity_id == audit.paper_id == paper.id
    assert audit.changes["source_raw_exam_type"] == {"old": None, "new": "学业考试模拟"}
    assert "mtime" in audit.evidence["captured_at_basis"]
    assert db.execute(select(Paper.__table__)).mappings().one() == expected


def test_backfill_preserves_later_capture(snapshot_case):
    db, paper, paths, backup = snapshot_case
    paper.source_raw_exam_type = "期末"
    paper.source_raw_captured_at = datetime.now(UTC)
    db.flush()
    report = backfill(db, paths, apply=True, expected_count=1, backup=backup)
    assert report["skipped_existing"] == [{"id": str(paper.id), "identical": False}]
    assert report["updated"] == 0 and not backup.exists()
    db.refresh(paper)
    assert paper.source_raw_exam_type == "期末"


def test_backfill_aborts_before_write_on_invalid_input_or_backup(snapshot_case):
    db, paper, paths, backup = snapshot_case
    with pytest.raises(ValueError, match="预期"):
        backfill(db, paths, apply=True, expected_count=2, backup=backup)
    with pytest.raises(ValueError, match="重复"):
        backfill(db, [paths[0], paths[0]])
    backup.write_text("existing", encoding="utf-8")
    with pytest.raises(FileExistsError):
        backfill(db, paths, apply=True, expected_count=1, backup=backup)
    assert backup.read_text(encoding="utf-8") == "existing"
    paper.source_provider = "local_upload"
    db.flush()
    with pytest.raises(ValueError, match="身份不匹配"):
        backfill(db, paths, apply=True, expected_count=1, backup=backup)
    db.refresh(paper)
    assert paper.source_raw_captured_at is None
    assert not db.scalars(select(AuditEvent).where(AuditEvent.action == "paper.zjw_raw_backfill")).all()
