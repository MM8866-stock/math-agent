"""从 S5-C 签署引用的 s3s4_full_evaluate.py 第 232–425 行找回的 14 模块评测。

原文件 SHA-256 为 844fa1c98b0dd83ee0f2843a1681320ba696a75970f3280003908861b052d4e2。
仅提取四个原函数，移除本机路径和批处理入口。用 load_s5b() 返回的三个参数
调用 assess_part_14m(q, part, fact["card"], fact["routes"], *catalog)。
"""

from __future__ import annotations

import re

from . import discovery as d, extraction as e


def recommend_14m(part_shared: str, part_condition: str, q_roots: list[str], families: list[dict]) -> list[str]:
    """Strictly stem-only candidate ranking (ZERO step peeking)."""
    c_cond = e.compact(part_condition)
    c_full = e.compact(part_shared + part_condition)
    scored = []
    for f in families:
        rc = f["_compiled"]
        if rc["excl"] and rc["excl"].search(c_full):
            continue
        if not rc["full"].search(c_full):
            continue
        cond_re = rc["cond"]
        if cond_re is None:
            tier = 1
        elif cond_re.search(c_cond):
            tier = 2  # Direct match on current sub-question condition!
        elif cond_re.search(c_full):
            tier = 1
        else:
            continue
        scored.append((-tier, -rc["priority"], f["family_id"]))
    scored.sort()
    return [fid for _, _, fid in scored]


def rejection_p3_aligned(text: str, action: str) -> dict[str, str]:
    """Deterministic rejection for P3's full 9 control trap concepts (`controls(text, full=True)`) on compact(action)."""
    t = e.compact(text)
    a = e.compact(action)
    out = dict(e.rejection(text, action))
    if (
        "双曲线" in t
        and "椭圆" not in t
        and "焦点" in t
        and re.search(r"右支|左支|双曲线|定差|焦半径|a\^2\+b\^2|c\^2-a\^2|渐近线|2a", a)
    ):
        out["椭圆焦点定和"] = "双曲线仅焦距差的绝对值恒定，须按分支与 c²=a²+b² 处理"
    if (
        "椭圆" in t
        and "双曲线" not in t
        and "焦点" in t
        and re.search(r"椭圆|定和|焦半径|a\^2-b\^2|a\^2-c\^2|b\^2\+c\^2|2a", a)
    ):
        out["双曲线焦点定差"] = "椭圆焦距之和恒定且 a²=b²+c²，不能套双曲线定差"
    if (
        re.search("相切|切线", t)
        and not re.search("两点|两交点|弦", t)
        and re.search(r"重根|判别式|Delta=0|=0|相切|切点|导数|圆心.{0,10}距离|d=r|f'\(|y'=", a)
    ):
        out["直线截弦"] = "相切对应重根 Δ=0、切点导数或圆心距等于半径，不构成两异交点截弦"
    if (
        re.search(r"向量|vec|overrightarrow", t)
        and re.search("垂直|perp", t)
        and not re.search("平行|共线|parallel", t)
        and re.search(r"垂直|perp|数量积|内积|cdot|=0|x_1x_2\+y_1y_2", a)
    ):
        out["共线消参"] = "非零向量垂直等价于数量积为零，不能套共线行列式为零"
    if (
        re.search(r"向量|vec|overrightarrow", t)
        and re.search("共线|平行|parallel", t)
        and not re.search("不共线|不平行|垂直|perp", t)
        and re.search(r"共线|平行|lambda|mu|=k|比例|成比例|行列式|x_1y_2-x_2y_1|=0", a)
    ):
        out["垂直转零积"] = "非零共线向量夹角为 0 或 π，不能套垂直零数量积"
    if (
        "存在" in t
        and not re.search("不存在|是否|所有|恒成立|任意", t)
        and re.search("不等式|实数", t)
        and re.search(r"存在|有解|至少|取|令|设|判别式|Delta|交集|范围|解得|满足|极[大小]值|最[大小]值", a)
    ):
        out["恒成立取极值"] = "存在量词只需在可行域构造单个见证或非空解集，不能按全称恒成立方向取界"
    # P3 full=True additional 3 control traps:
    if (
        re.search("过.{0,12}切线", t)
        and not re.search("在.{0,12}处的切线", t)
        and re.search(r"设切点|切点为|切点坐标|\(x_0,|\(t,|f'\(x_0\)|f'\(t\)|Delta=0|圆心.{0,10}距离|d=r|斜率不存在", a)
    ):
        out["导数单调极值"] = "过给定点的切线未必以该点为切点，须先设切点反解参数或检验竖直切线"
    if (
        "纯虚数" in t
        and re.search(r"不为零|不为0|ne0|neq0|≠0|舍去|排除|且.*\\ne|虚部", a)
    ):
        out["复数共轭模运算"] = "纯虚数在令实部为零的同时必须联立检验虚部不为零，排除退化实根"
    if (
        re.search(r"子集|\\subseteq", t)
        and re.search("实数|参数|[amk]", t)
        and re.search(r"空集|varnothing|emptyset|无解|Delta<0|Delta\\le|>|<|=0|分情况|若|当", a)
    ):
        out["集合充要条件"] = "含参子集包含关系必须先单列空集分支并逐一核验区间端点等号"
    return out


def s3_controls_and_rejects(text: str, action: str, families: list[dict]) -> tuple[list[str], dict[str, str]]:
    t = e.compact(text)
    a = e.compact(action)
    ctrl = []
    rejs = {}
    for f in families:
        rc = f["_compiled"]
        fid = f["family_id"]
        if rc["ce_stem"] and rc["ce_stem"].search(t):
            ctrl.append(fid)
            if rc["ce_rej"] and rc["ce_rej"].search(a):
                rejs[fid] = rc["ce_reason"] or f["math_contract"]["failure_boundary"]
    return ctrl, rejs


def assess_part_14m(
    q: dict,
    part_dict: dict,
    card_steps: list[dict],
    routes_list: list[dict],
    fam_by_id: dict[str, dict],
    families: list[dict],
    reusable_ids: set[str],
    selected: bool = True,
):
    shared = part_dict["shared"]
    cond = part_dict["condition"]
    pid = part_dict["part_id"]
    text = shared + cond

    recommended = recommend_14m(shared, cond, q.get("roots", []), families) if selected else []
    first = recommended[0] if recommended else None

    own = [x for x in card_steps if x["ref"]["part_id"] == pid]
    if not own and card_steps:
        unassigned = [x for x in card_steps if x["ref"]["part_id"] == "unassigned"]
        if unassigned:
            own = unassigned

    own_action_raw = " ".join(x["action"] + " " + " ".join(x.get("prerequisites") or ()) for x in own)
    p3_rejects = rejection_p3_aligned(text, own_action_raw)
    s3_ctrls, s3_rejs = s3_controls_and_rejects(text, own_action_raw, families)

    has_valid_route = False
    for r in routes_list:
        if r["part_id"] != pid:
            continue
        comp_val = r["complete"]["value"] if isinstance(r["complete"], dict) else r["complete"].value
        if comp_val != "yes":
            continue
        illegal_div = False
        for st in r["steps"]:
            for chk in st.get("checks", ()):
                leg_val = chk["legal"]["value"] if isinstance(chk["legal"], dict) else chk["legal"].value
                r_val = chk["risk"] if isinstance(chk["risk"], str) else chk["risk"].value
                if leg_val == "no" and r_val == "除数非零":
                    illegal_div = True
                    break
        if not illegal_div:
            has_valid_route = True
            break

    supported = {}
    if selected and has_valid_route and q["trace"] and own:
        c_text_and_act = e.compact(text + " " + own_action_raw)
        for fid in recommended:
            if fid in s3_rejs:
                continue
            rc = fam_by_id[fid]["_compiled"]
            matched_step = None
            for st in own:
                c_st = e.compact(st["action"] + "".join(st.get("prerequisites") or ()))
                if rc["step"].search(c_st):
                    matched_step = st
                    break
            if matched_step is not None:
                if rc["prem"] is None or rc["prem"].search(c_text_and_act):
                    supported[fid] = matched_step["ref"]

    ordinary = bool(
        cond.strip()
        and q["trace"]
        and not q["image"]
        and q["review"] != "needs_review"
        and not re.search("缺失|如图|图中|略去", text)
    )

    p3_ctrls = d.controls(text, full=True)
    return {
        "part": pid,
        "regular": ordinary,
        "has_valid_route": has_valid_route,
        "first": first,
        "precision": first in supported if first else False,
        "covered": bool(supported),
        "family": sorted(set(supported) & reusable_ids),
        "supported": supported,
        "controls": p3_ctrls,
        "rejected": p3_rejects,
        "s3_controls": s3_ctrls,
        "s3_rejected": s3_rejs,
    }
