"""上海初中数学题族字典 v1 契约、对称兼标、教材映射及题干检索边界单测。"""

from __future__ import annotations

import csv
import json

import pytest
from pydantic import ValidationError

from app.services.knowledge_research.assessment_14m import recommend_14m
from app.services.knowledge_research.catalog import (
    DATA,
    JH_DICTIONARY_V1,
    JH_TEXTBOOK_CATALOG,
    JuniorFamilyV1,
    load_jh_families,
    load_jh_textbook_node_ids,
    load_s5b,
)

pytestmark = pytest.mark.unit


@pytest.fixture(scope="module")
def jh_catalog():
    return load_jh_families(version="v1")


def test_jh_catalog_structure_and_hs_regression(jh_catalog):
    by_id, families, reusable = jh_catalog
    assert len(by_id) == 145
    assert len(families) == 145
    assert len(reusable) == 145
    assert len({f["domain_id"] for f in families}) == 15

    valid_nodes = load_jh_textbook_node_ids()
    assert len(valid_nodes) == 160

    co_edges = set()
    for fid, f in by_id.items():
        assert f["status"] == "reusable", fid
        assert f["grade_levels"], fid
        assert f["knowledge_ids"], fid
        assert set(f["knowledge_ids"]) <= valid_nodes, fid
        assert len(f["seven_dimensions"]) == 7 and all(f["seven_dimensions"].values()), fid
        assert all(f["math_contract"].values()), fid
        assert f["handout_evidence"], fid
        assert f["independent_series"], fid
        for link in f["co_assign"]:
            other_id = link["family_id"]
            assert other_id in by_id, (fid, other_id)
            assert link["rule_count"] > 0 and link["annotation_count"] == 0
            reverse = next(
                (x for x in by_id[other_id]["co_assign"] if x["family_id"] == fid),
                None,
            )
            assert reverse is not None, (fid, other_id)
            assert reverse["when"] == link["when"]
            assert reverse["rule_count"] == link["rule_count"]
            assert reverse["annotation_count"] == link["annotation_count"]
            co_edges.add(tuple(sorted((fid, other_id))))

    assert len(co_edges) == 50

    # High school regression guard: untouched dictionaries
    assert len(load_s5b()[0]) == 288
    assert len(load_s5b(version="v3.3")[0]) == 246


def test_jh_csv_and_textbook_alignment(jh_catalog):
    by_id = jh_catalog[0]
    with (DATA / "jh_family_map_v1.csv").open(encoding="utf-8-sig") as f:
        map_rows = list(csv.DictReader(f))
    with (DATA / "jh_family_validation_v1.csv").open(encoding="utf-8-sig") as f:
        val_rows = list(csv.DictReader(f))

    assert len(map_rows) == 145
    assert len(val_rows) == 145
    assert {r["family_id"] for r in map_rows} == set(by_id)
    assert {r["family_id"] for r in val_rows} == set(by_id)

    tb = json.loads(JH_TEXTBOOK_CATALOG.read_text(encoding="utf-8"))
    volumes = tb["volumes"]
    assert len(volumes) == 9
    expected_vols = {
        "g6-1",
        "g6-2",
        "g7-1",
        "g7-2",
        "g8-1",
        "g8-2",
        "g9-1",
        "g9-2",
        "legacy-bridge",
    }
    assert {v["id"] for v in volumes} == expected_vols
    assert len(tb["nodes"]) == 160


def test_jh_schema_rejects_invalid_inputs(tmp_path):
    raw_lines = JH_DICTIONARY_V1.read_text(encoding="utf-8").splitlines()
    first = json.loads(raw_lines[0])

    # 1. Invalid grade level rejected by JuniorFamilyV1
    bad_grade = dict(first, grade_levels=["高一"])
    with pytest.raises(ValidationError):
        JuniorFamilyV1.model_validate(bad_grade, strict=True)

    # 2. Unknown textbook node ID rejected by load_jh_families
    bad_node = dict(first, knowledge_ids=["g9-2:99.99"])
    bad_node_path = tmp_path / "bad_node.jsonl"
    bad_node_path.write_text(
        "\n".join([json.dumps(bad_node, ensure_ascii=False)] + raw_lines[1:]),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="未知教材节点"):
        load_jh_families(bad_node_path, version="v1")

    # 3. Asymmetric co_assign rejected by load_jh_families
    mutated = [json.loads(line) for line in raw_lines]
    target = next(r for r in mutated if r["co_assign"])
    target["co_assign"] = target["co_assign"][:-1]
    asym_path = tmp_path / "asym.jsonl"
    asym_path.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in mutated),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="对称"):
        load_jh_families(asym_path, version="v1")


@pytest.mark.parametrize(
    ("code", "shared", "part", "hit"),
    [
        # Grades 6–9 basics
        ("JNUM-F01", "", "已知两个正整数的最大公因数是6，最小公倍数是36，求这两个数", True),
        ("JNUM-F03", "", "在数轴上表示 $-3$ 的点到原点的距离与 $-5$ 的相反数的和是", True),
        ("JNUM-F05", "", "将 $0.0000025$ 用科学记数法表示为", True),
        ("JNUM-F06", "", "下列实数中，无理数是（　　）", True),
        ("JNUM-F07", "", r"计算：$|2-\sqrt{5}| + (\frac{1}{2})^{-2} - 2026^0$", True),
        ("JALG-F02", "", "下列选项中，与 $2a^2bc$ 是同类项的是（　　）", True),
        ("JALG-F04", "", "计算 $(a+b)(b-a)=$ ______．", True),
        ("JALG-F05", "", r"在实数范围内分解因式：$x^2-5=$", True),
        # Negative traps for JALG-F04 and JALG-F03
        ("JALG-F04", "", r"计算：$\sqrt{8} - \tan 45^\circ + 2^{-1}$", False),
        ("JALG-F04", "", r"化简：$\overrightarrow{AB} + \overrightarrow{BC}$", False),
        ("JALG-F03", "", "下列计算中，正确的是（　　）", False),
        ("JALG-F03", "", "下列运算正确的是（　　）", False),
        # Shanghai-specific topics
        ("JEQN-F09", "", r"解方程：$\frac{x}{x-2}-\frac{2}{x}=1$", True),
        ("JEQN-F10", "", r"解方程：$\sqrt{13x-1}=5$", True),
        ("JEQN-F11", "", r"解方程组：$\left\{\begin{aligned}x-y&=2,\\x^2-2xy-3y^2&=0.\end{aligned}\right.$", True),
        ("JEQN-F11", "", "解一元二次方程：$x^2-4x+3=0$", False),
        ("JEQN-F10", "", "解方程：$x^2-5x+6=0$", False),
        ("JQUAD-F02", "", r"如图，在 $\parallelogram ABCD$ 中，对角线交于点 $O$，求 $MN$ 的长", True),
        ("JQUAD-F06", "", "如图，在等腰梯形 $ABCD$ 中，$AD\\parallel BC$，$AB=CD=5$", True),
        ("JQUAD-F07", "", "在 $\\triangle ABC$ 中，点 $G$ 是重心，$D$ 是 $BC$ 中点，求 $AG:GD$", True),
        ("JQUAD-F09", "", r"计算：$\overrightarrow{AB}+\overrightarrow{BC}$ 的模长是", True),
        ("JQUAD-F10", "", r"如图，在正六边形 $ABCDEF$ 中，设 $\overrightarrow{AF}=\vec{a}$，$\overrightarrow{AB}=\vec{b}$，用 $\vec{a}$、$\vec{b}$ 表示 $\overrightarrow{CD}$", True),
        ("JQUAD-F09", "", r"如图，设 $\overrightarrow{AB}=\vec{a}$，$\overrightarrow{AD}=\vec{b}$，用 $\vec{a}$、$\vec{b}$ 表示 $\overrightarrow{AC}$", False),
        ("JTRIG-F01", "", r"在 $\mathrm{Rt}\triangle ABC$ 中，$\angle C=90^\circ$，求 $\cot A$ 的值", True),
        ("JTRIG-F02", "", r"计算：$\sin 30^\circ + \cos 60^\circ - \cot 45^\circ$", True),
        ("JCIR-F03", "", r"在 $\odot O$ 中，弦 $AB$ 的长为 8，点 $C$ 是弧 $AB$ 的中点，求半径", True),
        ("JCIR-F06", "", r"已知 $\odot B$ 与 $\odot E$ 有公共点，求 $\odot E$ 半径 $r$ 的取值范围", True),
        ("JGEO-F08", "", "按下列步骤作图：以点 $B$ 为圆心，小于 $BC$ 的长为半径作弧分别交 $BC$、$AB$ 于点 $D$、$E$", True),
        # Classic geometric models
        ("JTRI-F03", "", "共顶点双等边三角形构成手拉手全等模型，求证线段相等", True),
        ("JTRI-F05", "", r"将线段 $AE$ 绕点 $E$ 顺时针旋转 $90^\circ$ 至 $EF$，过点 $F$ 作 $FG\perp BC$ 交 $BC$ 延长线于点 $G$", True),
        ("JTRI-F04", "", r"在正方形 $ABCD$ 中，绕顶点旋转的 $45^\circ$ 半角模型，求证 $EF=BE+DF$", True),
        ("JSIM-F01", "", "下列各组图形中不一定是相似图形的是（　　）", True),
        ("JSIM-F02", "", r"如图，$l_1\parallel l_2\parallel BC$，那么下列比例式一定正确的是（　　）", True),
        ("JSIM-F03", "", r"已知 $AB=AC$，$DE=DF$，增添一个条件，$\triangle ABC$ 与 $\triangle DEF$ 仍不一定相似", True),
        ("JSIM-F06", "", r"如图，已知 $AD\parallel BC$，$\angle BAC=\angle ADC$，$AD=2$，$BC=5$，求 $AC$", True),
        ("JSIM-F10", "", r"求证：$\frac{AB}{CD}=\frac{AE}{CF}$", True),
        # Quadratic functions & Zhongkao signature slots (Q22–Q25)
        ("JQFN-F01", "", "下列函数中，二次函数是（　　）", True),
        ("JQFN-F02", "", "已知二次函数 $y=(a-1)x^2+3x-1$ 的图象有最高点，求 $a$ 的取值范围", True),
        (
            "JQFN-F04",
            r"在平面直角坐标系 $xOy$ 中，已知抛物线 $f(x)=x^2+(b+1)x+b$（$b<0$），其图像与 $x$ 轴交于点 $P$、$Q$。",
            "若将 $f(x)$ 的图像向上平移 2 个单位，得到新抛物线 $g(x)$ 经过点 $(1,-3)$，求解析式",
            True,
        ),
        ("JQFN-F14", "", "如果当 $x=x_0$ 时 $y=-x_0$，称 $(x_0,-x_0)$ 为“返点”。二次函数 $y=x^2-5x+4$ 的“返点”是", True),
        ("JFN-F07", "", "居民自来水水费分三档计费，每户每年应缴水费 $y$ 与用水量 $x$ 的函数图象如图", True),
        ("JMOT-F03", "", "如图，将矩形纸片沿直线 $DE$ 翻折，点 $A$ 落在边 $BC$ 上的点 $F$ 处", True),
        ("JMOD-F01", "", "根据以下素材完成任务一：判断该坡道设计是否符合规定", True),
        ("JQUAD-F08", "在平行四边形 $ABCD$ 中，点 $E$、$F$ 在对角线上，", "求证：四边形 $BEDF$ 是菱形", True),
        ("JMOD-F05", "点 $P$ 在射线 $BC$ 上运动，设 $BP=x$，$\\triangle ABP$ 面积为 $y$，", "求 $y$ 关于 $x$ 的函数解析式，并写出定义域", True),
        ("JMOD-F07", "如图，点 $P$ 是边 $BC$ 上的动点，当点 $P$ 在线段上运动时，", "若 $\\triangle ADP$ 是等腰三角形，求 $BP$ 的长", True),
        ("JMOD-F08", "如图，点 $E$ 在射线 $CD$ 上运动，当 $CE=x$ 时，", "若 $\\triangle ABE$ 与 $\\triangle ADE$ 相似，求 $x$ 的值", True),
        ("JSTAT-F01", "", "根据测试成绩绘制出两幅不完整的统计图表，补全统计表", True),
    ],
)
def test_jh_stem_only_boundaries(jh_catalog, code, shared, part, hit):
    families = jh_catalog[1]
    assert (code in recommend_14m(shared, part, [], families)) is hit
