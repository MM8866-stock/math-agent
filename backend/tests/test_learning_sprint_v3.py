# ruff: noqa: F811  # pytest 夹具需导入本模块命名空间，函数参数同名是夹具注入而非重定义
"""三期实盘闭环测试：多图归档与补传合场、上海六题段历次矩阵、两周复测表、题位多日专项讲义。"""

from datetime import date, datetime, timedelta, timezone
import json
from uuid import UUID, uuid4

import pymupdf
import pytest

from app.models import Paper, PaperQuestion, Question
from app.models.learning import LearningExam, LearningGrading
from app.models.question import QuestionQuality, QuestionType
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
    assert all("status" in row and "published" in row for row in data["archive_index"])

    # 未传 range 时后端默认口径与前端一致（90d）
    default_data = (await client.get(f"{path}/sprint-insights")).json()
    assert default_data["range"] == "90d"
    assert len(default_data["exam_matrix"]["complete_exams"]) == 2

    # 切到 30d 时，30 天前的 e1 不再混入 exam_matrix 与 delta_summary
    data_30d = (await client.get(f"{path}/sprint-insights", params={"range": "30d"})).json()
    assert len(data_30d["exam_matrix"]["complete_exams"]) == 1
    assert data_30d["exam_matrix"]["delta_summary"] is None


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


async def test_handout_plan_picks_shanghai_subjective_fill_and_prioritizes_solutions(client):
    path, _ = await student_with_code(client)

    async with TestSessionLocal() as db:
        std_paper = Paper(
            paper_title="上海市普陀区2026届高三一模数学试卷",
            source_provider="test_seed",
            region="上海普陀区",
            grade="高三",
            exam_year=2026,
        )
        drill_paper = Paper(
            paper_title="上海版·重难专题解答专练",
            source_provider="test_seed",
            region="上海",
            grade="高三",
            exam_year=2027,
        )
        explicit_fill_paper = Paper(
            paper_title="上海市静安区2025届高三模拟数学试卷",
            source_provider="test_seed",
            region="上海静安区",
            grade="高三",
            exam_year=2025,
        )
        db.add_all([std_paper, drill_paper, explicit_fill_paper])
        await db.flush()

        q_std_choice13 = Question(
            question_type=QuestionType.choice,
            stem_text="上海标准卷选择题第13题（结构标识）",
            content_fingerprint="fp-std-13",
            subject="math",
            quality_status=QuestionQuality.active,
        )
        q_std_9_nosol = Question(
            question_type=QuestionType.subjective,
            stem_text="标准卷填空第9题（无答案解析）：求值______。",
            content_fingerprint="fp-std-9",
            subject="math",
            quality_status=QuestionQuality.active,
        )
        q_std_10_sol = Question(
            question_type=QuestionType.subjective,
            stem_text="标准卷填空第10题（带答案解析）：求值______。",
            answer_text="$3$",
            solution_text="第1步：直接求解得 3。",
            content_fingerprint="fp-std-10",
            subject="math",
            quality_status=QuestionQuality.active,
        )
        q_std_20 = Question(
            question_type=QuestionType.subjective,
            stem_text="已知双曲线方程。\n(1) 求离心率；\n(2) 求直线斜率；\n(3) 证明定值。",
            answer_text="见解析",
            solution_text="第1步：由题意求解。",
            content_fingerprint="fp-std-20",
            subject="math",
            quality_status=QuestionQuality.active,
        )
        q_drill_9 = Question(
            question_type=QuestionType.subjective,
            stem_text="纯解答专题第9题（无13-16选择题）：\n(1) 求椭圆方程；\n(2) 求面积最值。",
            answer_text="见解析",
            solution_text="第1步：解答题。",
            content_fingerprint="fp-drill-9",
            subject="math",
            quality_status=QuestionQuality.active,
        )
        q_explicit_11 = Question(
            question_type=QuestionType.fill_blank,
            stem_text="显式填空第11题（带答案解析）：______。",
            answer_text="$5$",
            solution_text="第1步：计算得 5。",
            content_fingerprint="fp-exp-11",
            subject="math",
            quality_status=QuestionQuality.active,
        )
        db.add_all([q_std_choice13, q_std_9_nosol, q_std_10_sol, q_std_20, q_drill_9, q_explicit_11])
        await db.flush()

        db.add_all([
            PaperQuestion(paper_id=std_paper.id, question_id=q_std_choice13.id, source_order=13, question_no="13"),
            PaperQuestion(paper_id=std_paper.id, question_id=q_std_9_nosol.id, source_order=9, question_no="9"),
            PaperQuestion(paper_id=std_paper.id, question_id=q_std_10_sol.id, source_order=10, question_no="10"),
            PaperQuestion(paper_id=std_paper.id, question_id=q_std_20.id, source_order=20, question_no="20"),
            PaperQuestion(paper_id=drill_paper.id, question_id=q_drill_9.id, source_order=9, question_no="9"),
            PaperQuestion(paper_id=explicit_fill_paper.id, question_id=q_explicit_11.id, source_order=11, question_no="11"),
        ])
        await db.commit()

    res = await client.post(f"{path}/handout-plan", json={
        "title": "上海填空与压轴前问专项",
        "days": 7,
        "target_bands": ["fill_9_12", "subj_20_early"],
        "truncate_final_subquestion": True,
        "exclude_done": True,
        "region_filter": "上海",
    })
    assert res.status_code == 200
    body = res.json()
    all_items = [item for day in body["schedule"] for item in day["items"]]
    fill_items = [item for item in all_items if item["band"] == "fill_9_12"]
    subj20_items = [item for item in all_items if item["band"] == "subj_20_early"]

    fill_ids = {item["question_id"] for item in fill_items}
    assert fill_ids == {str(q_std_10_sol.id), str(q_explicit_11.id), str(q_std_9_nosol.id)}
    assert str(q_drill_9.id) not in fill_ids
    # 有答案解析的题排在无答案解析的题之前
    fill_order = [item["question_id"] for item in fill_items]
    assert fill_order.index(str(q_std_10_sol.id)) < fill_order.index(str(q_std_9_nosol.id))
    assert fill_order.index(str(q_explicit_11.id)) < fill_order.index(str(q_std_9_nosol.id))

    assert len(subj20_items) == 1
    assert subj20_items[0]["question_id"] == str(q_std_20.id)
    assert subj20_items[0]["truncated_third_part"] is True
    assert "(3)" not in subj20_items[0]["stem_student"]
