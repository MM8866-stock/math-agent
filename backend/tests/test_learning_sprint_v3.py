# ruff: noqa: F811  # pytest 夹具需导入本模块命名空间，函数参数同名是夹具注入而非重定义
"""三期实盘闭环测试：多图归档与补传合场、上海六题段历次矩阵、两周复测表、题位多日专项讲义。"""

from datetime import date, datetime, timedelta, timezone
import json
from uuid import UUID, uuid4

import pymupdf
import pytest

from app.models.learning import LearningExam, LearningGrading
from app.services.learning_handout import truncate_third_subquestion
from tests.conftest import TestSessionLocal
from tests.test_learning_grading import ITEM
from tests.test_learning_portal import (  # noqa: F401 - 共用夹具
    portal_env, portal_session, student_with_code,
)

pytestmark = [pytest.mark.db, pytest.mark.usefixtures("clean_business_tables", "portal_session")]
TODAY = date.today()


def _jpeg_bytes(color: tuple[int, int, int] = (255, 255, 255)) -> bytes:
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 120, 160), False)
    pix.set_rect(pix.irect, color)
    return pix.tobytes("jpeg")


def _row(num: str, score: float, full: float, status: str, *, kind: str = "fill_blank", cause=None):
    return {
        **ITEM, "key": None, "number": num, "kind": kind,
        "answer": "1", "reference": "2", "reference_source": "model",
        "knowledge_source": "none", "knowledge_ids": [], "knowledge": [],
        "pitfall_ids": [], "pitfalls": [], "source": "model",
        "score": score, "full_score": full, "status": status, "error_cause": cause,
    }


async def test_teacher_multi_photo_archive_append_and_meta_isolation(client):
    path, _ = await student_with_code(client)
    res = await client.post(
        f"{path}/gradings/archive",
        data={
            "kind": "test",
            "work_date": str(TODAY - timedelta(days=10)),
            "title": "杨浦区高三调研",
            "completeness": "complete",
            "date_estimated": "true",
            "page_roles_json": json.dumps(["question", "question"]),
        },
        files=[
            ("files", ("q1.jpg", _jpeg_bytes((255, 255, 255)), "image/jpeg")),
            ("files", ("q2.jpg", _jpeg_bytes((211, 211, 211)), "image/jpeg")),
        ],
    )
    assert res.status_code == 201
    created = res.json()
    assert created["page_count"] == 2
    assert created["page_roles"] == ["question", "question"]
    assert created["date_estimated"] is True
    assert created["completeness"] == "complete"

    # 事后补传答题卡页合场
    appended = await client.post(
        f"{path}/gradings/{created['id']}/pages",
        data={"version": str(created["version"]), "page_roles_json": json.dumps(["answer"])},
        files=[("files", ("a1.jpg", _jpeg_bytes((245, 245, 220)), "image/jpeg"))],
    )
    assert appended.status_code == 200
    merged = appended.json()
    assert merged["page_count"] == 3
    assert merged["page_roles"] == ["question", "question", "answer"]

    # 留存原图可读且共 3 页
    pages = await client.get(f"{path}/gradings/{created['id']}/pages")
    assert pages.status_code == 200 and len(pages.json()) == 3

    # 元数据改为局部参考卷
    meta = await client.patch(f"{path}/gradings/{created['id']}/meta", json={
        "version": merged["version"],
        "completeness": "partial_reference",
        "work_title": "杨浦区调研（局部批注）",
    })
    assert meta.status_code == 200
    assert meta.json()["completeness"] == "partial_reference"
    assert meta.json()["work_title"] == "杨浦区调研（局部批注）"


async def test_shanghai_six_band_matrix_and_review_plan(client):
    path, _ = await student_with_code(client)
    student_id = UUID(path.rsplit("/", 1)[-1])

    async with TestSessionLocal() as db:
        e1 = LearningExam(student_id=student_id, name="综合练习一", exam_date=TODAY - timedelta(days=30),
                          category="模考", scores=[{"subject": "数学", "score": 65.0, "full_score": 150.0}])
        e2 = LearningExam(student_id=student_id, name="杨浦调研", exam_date=TODAY - timedelta(days=5),
                          category="模考", scores=[{"subject": "数学", "score": 82.5, "full_score": 150.0}])
        e3 = LearningExam(student_id=student_id, name="期中局部参考", exam_date=TODAY - timedelta(days=15),
                          category="期中", scores=[{"subject": "数学", "score": 50.0, "full_score": 150.0}])
        db.add_all([e1, e2, e3])
        await db.flush()
        db.add_all([
            LearningGrading(
                student_id=student_id, exam_id=e1.id, request_id=uuid4(), request_hash="a" * 64,
                status="confirmed", completeness="complete", page_count=4,
                started_at=datetime.now(timezone.utc),
                items=[
                    _row("1", 13, 34, "partial", cause="calculation"),
                    _row("9", 5, 20, "partial", cause="method"),
                    _row("13", 9, 18, "partial", kind="choice", cause="reading"),
                    _row("17", 35, 42, "partial", kind="subjective", cause="incomplete"),
                    _row("20", 2, 18, "partial", kind="subjective", cause="method"),
                    _row("21", 1, 18, "partial", kind="subjective", cause="concept"),
                ],
            ),
            LearningGrading(
                student_id=student_id, exam_id=e2.id, request_id=uuid4(), request_hash="b" * 64,
                status="confirmed", completeness="complete", date_estimated=True, page_count=7,
                started_at=datetime.now(timezone.utc),
                items=[
                    _row("1", 34, 34, "correct"),
                    _row("9", 0, 20, "incorrect", cause="method"),
                    _row("13", 13, 18, "partial", kind="choice", cause="reading"),
                    _row("17", 26, 42, "partial", kind="subjective", cause="incomplete"),
                    _row("20", 6, 18, "partial", kind="subjective", cause="method"),
                    _row("21", 3.5, 18, "partial", kind="subjective", cause="concept"),
                ],
            ),
            LearningGrading(
                student_id=student_id, exam_id=e3.id, request_id=uuid4(), request_hash="c" * 64,
                status="confirmed", completeness="partial_reference", page_count=2,
                started_at=datetime.now(timezone.utc),
                items=[_row("1", 50, 150, "partial", cause="calculation")],
            ),
        ])
        await db.commit()

    # 两周复测计划持久化
    saved_plan = await client.patch(f"{path}/review-plan", json={
        "items": [{"period": "第 1–4 天", "tasks": "填空 9、10 换数重做", "target": "4 题对 3 题"}],
    })
    assert saved_plan.status_code == 200 and len(saved_plan.json()) == 1

    data = (await client.get(f"{path}/sprint-insights", params={"range": "all"})).json()
    matrix = data["exam_matrix"]
    assert len(matrix["complete_exams"]) == 2
    assert len(matrix["reference_exams"]) == 1
    assert matrix["delta_summary"]["total_delta"] == pytest.approx(17.5)
    assert matrix["delta_summary"]["objective_delta"] == pytest.approx(20.0)
    assert matrix["delta_summary"]["subjective_delta"] == pytest.approx(-2.5)
    band_map = {b["band"]: b for b in matrix["band_matrix"]}
    assert band_map["fill_1_8"]["highlight"] == "progress"
    assert band_map["fill_9_12"]["highlight"] == "cliff"
    assert band_map["fill_9_12"]["aggregate_rate"] == pytest.approx(12.5)
    assert data["review_plan"] == [{"period": "第 1–4 天", "tasks": "填空 9、10 换数重做", "target": "4 题对 3 题"}]


def test_truncate_third_subquestion():
    stem_3 = "已知函数 f(x)。\n(1) 求定义域；\n(2) 求单调区间；\n(3) 证明不等式恒成立。"
    cut, did = truncate_third_subquestion(stem_3)
    assert did is True and "(2) 求单调区间" in cut and "(3)" not in cut and "仅训练前两问" in cut

    stem_1 = "已知 (3) 是一个编号，求 x。"
    same, did2 = truncate_third_subquestion(stem_1)
    assert did2 is False and same == stem_1


async def test_handout_plan_empty_pool_reports_shortfall(client):
    path, _ = await student_with_code(client)
    res = await client.post(f"{path}/handout-plan", json={
        "title": "两周专项提分讲义",
        "days": 7,
        "target_bands": ["fill_9_12", "subj_20_early"],
        "truncate_final_subquestion": True,
        "exclude_done": True,
        "region_filter": "上海",
    })
    assert res.status_code == 200
    body = res.json()
    assert body["title"] == "两周专项提分讲义"
    assert len(body["shortfall_notes"]) >= 1
