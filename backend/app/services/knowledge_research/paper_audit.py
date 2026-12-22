"""试卷标签只读核查。在 backend 下运行 python -m app.services.knowledge_research.paper_audit --main 主树路径。"""

import argparse
import csv
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from dotenv import dotenv_values
from sqlalchemy import create_engine, text

from .corpus import REPORTS

MOCKS = ("一模", "二模", "三模")
SCHOOL = ("期中", "期末", "阶段检测", "开学考试")
PRACTICE = ("专题练习", "一轮复习", "二轮复习")
LAYERS = {
    "高考真题": "高考",
    **dict.fromkeys(MOCKS, "模考"),
    **dict.fromkeys(SCHOOL, "阶段性考试"),
    **dict.fromkeys(PRACTICE, "练习类"),
}
PENDING = "待核"
PRACTICE_CUE = r"变式题|查漏补缺|汇编|冲刺|备考|复习|同步|讲义|专题|考点|一课一练|基础练|提升练|单元测试|模拟卷|全真模拟|仿真|预测卷"
EXAM_CUE = r"高考|普通高等学校招生|普通高校招生"
ACADEMIC_YEAR = re.compile(r"((?:19|20)\d{2})[-—–~至/]((?:19|20)\d{2})学?年")
SCHOOL_CUES = {
    "期中": "期中",
    "期末": "期末|期终",
    "开学考试": "开学|返校",
    "阶段检测": "阶段|调研|月考|诊断|质量检[测查]|质量监测|联考",
}


@dataclass(frozen=True)
class Issue:
    kind: str
    field: str
    suggestion: str
    evidence: str
    confidence: str


def year_candidates(title, grade):
    """区间末尾的“2026年”不算独立日期，明示公历年须与学年、届别相容。"""
    years, source = _school_year(title, grade)
    explicit = {
        int(y)
        for y in re.findall(
            r"((?:19|20)\d{2})年(?!级|份)", ACADEMIC_YEAR.sub(" ", title)
        )
    }
    if not explicit or source == "学年区间异常":
        return years, source
    if len(explicit) > 1 or (years and years.isdisjoint(explicit)):
        return set(), source + "与明示公历年冲突" if source else "公历年冲突"
    return explicit, "明示公历年"


def _school_year(title, grade):
    """公历年。上学期可能跨元旦，不用一模模次或发布年份推断。"""
    academic = ACADEMIC_YEAR.search(title)
    cohort = re.search(r"((?:19|20)\d{2})届", title)
    if academic:
        start, end = map(int, academic.groups())
        if end != start + 1:
            return set(), "学年区间异常"
        source = academic[0]
    elif cohort and grade in ("高一", "高二", "高三"):
        end = int(cohort[1]) - {"高一": 2, "高二": 1, "高三": 0}[grade]
        start, source = end - 1, cohort[0]
    else:
        return set(), ""
    month = re.search(r"(?<!\d)(1[0-2]|0?[1-9])月", title)
    if month:
        if int(month[1]) in (7, 8):
            if re.search("上学期|第一学期", title):
                return {start}, source + "暑期衔接上学期"
            if not re.search("下学期|第二学期", title):
                return {start, end}, source + "暑期年界待核"
        return {start if int(month[1]) >= 9 else end}, source + month[0]
    if re.search("下学期|第二学期", title):
        return {end}, source + "下学期"
    if re.search("上学期|第一学期", title) and re.search("期中|开学", title):
        return {start}, source + "上学期开学或期中"
    return {start, end}, source + "未锁定公历年"


def type_issue(grade, kind, titles):
    def flag(name, reason, suggestion=PENDING, confidence="中"):
        return Issue(name, "exam_type", suggestion, reason, confidence)

    title = " / ".join(titles)
    # 校内的期中调研、开学月考可能同时带有泛化的“阶段检测”线索。
    # 按各自标题提取具体卷类，避免先命中的卷名遮住来源标题的反证。
    schools = {
        next((k for k, pattern in SCHOOL_CUES.items() if re.search(pattern, t)), None)
        for t in titles
    } - {None}
    if len(schools) > 1:
        return flag(
            "阶段卷类冲突",
            "卷名与来源标题分别指向" + "、".join(sorted(schools)),
            PENDING,
            "低",
        )
    school = next(iter(schools), None)
    practice = re.search(PRACTICE_CUE, title)
    rounds = {k for k in MOCKS if re.search(k + "|第" + k[0] + "次模拟", title)}
    if not kind:
        return flag(
            "卷类缺失",
            "库标为空，需核原卷",
            "专题练习" if practice or "练习" in title else school or PENDING,
            "低",
        )
    if kind == "高考真题":
        if re.search("练习|模拟|仿真|预测", title) or practice:
            return flag(
                "高考真题混入练习或模拟", "题名标明模拟或训练性质", "专题练习", "高"
            )
        if (
            grade in ("高一", "高二")
            or not re.search(EXAM_CUE, title)
            or school
            or rounds
        ):
            return flag("真题属性待核", "年级或题名不支持高考真题")
    if kind in MOCKS:
        if grade in ("高一", "高二"):
            return flag(
                "高一高二误标模考",
                "非毕业年级，校内调研序号不代表模次",
                school or PENDING,
                "中" if "模拟" in title else "高",
            )
        if re.search("查漏补缺|汇编|冲刺|专题|备考|复习", title):
            return flag("模考混入练习", "题名为备考材料或题目汇编", "专题练习", "高")
        if rounds != {kind}:
            return flag(
                "模次冲突" if rounds else "模次待核",
                "题名模次与库标不一致或未明确模次",
                next(iter(rounds)) if len(rounds) == 1 else PENDING,
            )
    if kind in SCHOOL:
        if practice:
            return flag("阶段考试疑似练习", "题名含" + practice[0], "专题练习", "中")
        if rounds or (school and school != kind and school != "阶段检测"):
            return flag(
                "阶段卷类冲突",
                "题名明确其他考试类型",
                school if not rounds else PENDING,
            )
    if (
        kind in PRACTICE
        and not practice
        and "练习" not in title
        and (rounds or re.search("高考真题|期[中末]考试", title))
    ):
        return flag("练习疑似考试", "题名包含正式考试，须核是否整卷")
    if kind == "模拟预测":
        return flag("模拟预测待分流", "不能据模拟、时间推断模次")
    if kind == "学业水平考试":
        return flag(
            "学业水平考试单列",
            "核对合格考、校内检测或考前模拟",
            "专题练习" if practice else school or PENDING,
        )
    if kind not in LAYERS:
        return flag("其他卷类待核", "未映射的卷类")
    return None


def audit(paper):
    grade, kind, year = (paper[k] for k in ("grade", "exam_type", "exam_year"))
    titles = list(
        dict.fromkeys(
            re.sub(r"\s+", "", t)
            for t in (paper["paper_title"], paper["source_title"])
            if t
        )
    )
    title = " / ".join(titles)
    grades = set(re.findall("高[一二三]", title))
    issues = []
    if not grade or (grades and grades != {grade}):
        issues.append(
            Issue(
                "年级缺失" if not grade else "年级冲突",
                "grade",
                next(iter(grades)) if len(grades) == 1 else PENDING,
                "标题年级：" + ("、".join(sorted(grades)) or "未明示"),
                "高" if len(grades) == 1 else "低",
            )
        )
    indicated_grade = next(iter(grades)) if len(grades) == 1 else grade
    if issue := type_issue(indicated_grade, kind, titles):
        issues.append(issue)
    bounds = [year_candidates(t, indicated_grade) for t in titles]
    valid = [ys for ys, _ in bounds if ys]
    allowed = set.intersection(*valid) if valid else set()
    reason = "、".join(label for _, label in bounds if label)
    if any(label and not ys for ys, label in bounds) or (valid and not allowed):
        issues.append(Issue("年份证据冲突", "exam_year", PENDING, reason, "低"))
    elif not year or (allowed and year not in allowed):
        issues.append(
            Issue(
                "年份缺失" if not year else "年份错位",
                "exam_year",
                str(next(iter(allowed))) if len(allowed) == 1 else PENDING,
                reason or "无可核年份",
                "高" if len(allowed) == 1 else "低",
            )
        )
    return issues


def sample_layer(paper, issues):
    if issues:
        return PENDING
    kind, grade = paper["exam_type"], paper["grade"]
    title = (paper["paper_title"] or "") + " " + (paper["source_title"] or "")
    if grade not in ("高一", "高二", "高三") or (
        kind != "高考真题" and grade not in title
    ):
        return PENDING
    if kind in SCHOOL and not re.search(SCHOOL_CUES[kind], title):
        return PENDING
    if kind in PRACTICE and not re.search(
        PRACTICE_CUE + "|练习|训练|讲解|刷题|每日一题", title
    ):
        return PENDING
    return LAYERS.get(kind, PENDING)


def write_csv(path, header, rows, *, encoding="utf-8-sig"):
    with path.open("w", encoding=encoding, newline="") as f:
        writer = csv.writer(f)
        writer.writerow(header)
        writer.writerows(rows)


def export(main):
    engine = create_engine(
        dotenv_values(main / "backend/.env")["DATABASE_URL_SYNC"],
        connect_args={"options": "-c default_transaction_read_only=on"},
    )
    with engine.connect() as db:
        db.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        if db.exec_driver_sql("SHOW transaction_read_only").scalar_one() != "on":
            raise RuntimeError("需只读事务")
        snapshot = db.execute(
            text("SELECT now() AT TIME ZONE 'Asia/Shanghai'")
        ).scalar_one()
        papers = (
            db.execute(
                text("""SELECT id::text, paper_title, source_title, grade, exam_type, exam_year, version
            FROM papers WHERE subject='math' ORDER BY id""")
            )
            .mappings()
            .all()
        )
    out = REPORTS / f"标签修正_{snapshot:%Y%m%d}"
    out.mkdir(exist_ok=True, parents=True)
    all_rows, corrections, sampling = [], [], []
    counts, before, after = Counter(), Counter(), Counter()
    for p in papers:
        base = [p["id"], p["paper_title"], p["source_title"], p["version"]]
        issues = audit(p)
        layer = sample_layer(p, issues)
        grade = p["grade"] or "缺失"
        before[grade, LAYERS.get(p["exam_type"], PENDING)] += 1
        after[grade, layer] += 1
        all_rows.append(
            [
                *base,
                grade,
                p["exam_type"],
                p["exam_year"],
                layer,
                "、".join(i.kind for i in issues),
                snapshot,
            ]
        )
        if layer != PENDING:
            sampling.append([p["id"], grade, layer])
        for issue in issues:
            counts[issue.kind] += 1
            corrections.append(
                [
                    *base,
                    issue.kind,
                    issue.field,
                    p[issue.field],
                    issue.suggestion,
                    issue.evidence,
                    issue.confidence,
                    "",
                ]
            )
    header = ["试卷ID", "卷名", "来源标题", "版本"]
    write_csv(
        out / "逐卷核查.csv",
        [*header, "年级", "卷类", "年份", "抽样层级", "问题类型", "快照时间（上海）"],
        all_rows,
    )
    write_csv(
        out / "修正清单.csv",
        [*header, "问题类型", "字段", "当前值", "建议值", "依据", "置信度", "复核人"],
        corrections,
    )
    write_csv(
        out / "问题汇总.csv",
        ["问题类型", "卷数"],
        [
            ["数学卷总数", len(papers)],
            ["去重待核卷数", len({r[0] for r in corrections})],
            ["问题项数", len(corrections)],
            *counts.most_common(),
        ],
    )
    write_csv(
        out / "分母变化.csv",
        ["年级", "层级", "库标卷数", "隔离后卷数", "差额"],
        [
            (
                g,
                layer,
                before[g, layer],
                after[g, layer],
                after[g, layer] - before[g, layer],
            )
            for g, layer in sorted(before.keys() | after.keys())
        ],
    )
    write_csv(
        out / "可抽样.csv",
        ["paper_id", "grade", "layer"],
        sampling,
        encoding="utf-8",
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--main", type=Path, required=True)
    export(parser.parse_args().main)
