"""只根据一条路线的必要动作计分；整题对选中路线的共享前驱求并集。"""

from __future__ import annotations
from dataclasses import dataclass
import re

from app.services.metadata.matrix import matrix_label
from . import schemas as s
from .extraction import compact, domain_names

LABELS = ("简单", "中等", "较难", "极难")
WEIGHT = {
    "消元": 2,
    "参数消去": 2,
    "配方": 2,
    "因式分解": 2,
    "求导": 2,
    "构造辅助函数": 2,
    "通分": 2,
    "弦长代换": 2,
    "错位相减": 2,
    "裂项相消": 2,
    "建系求法向量": 2,
    "二项式通项": 2,
}
BREAKTHROUGHS = {"定积配凑", "构造辅助函数", "反证", "对称反射", "提取定点", "参变分离"}


@dataclass(frozen=True)
class Burden:
    atoms: frozenset[tuple[str, str]]
    domains: frozenset[str]
    thinking: int
    params: int
    branches: int
    width: int

    @property
    def cost(self):
        return sum(WEIGHT.get(op, 1) for _, op in self.atoms)


def measure(route, *, hinted=False):
    steps = [x for x in route.steps if not hinted or x.ref.part_id == route.part_id]
    atoms = set()
    for step in steps:
        if step.provenance in ("given", "copied", "restatement") or re.match(
            "誊写|抄写|复述题设", step.action
        ):
            continue
        key = compact(step.action)
        ops = step.operations
        if not ops and re.search(r"=|\\le|\\ge|[<>]", key):
            ops = ("等式推算",)
        atoms.update((key, op) for op in ops)
    names = {op for _, op in atoms}
    domains = set(route.domains)
    for step in steps:
        if step.ref.part_id != route.part_id:
            domains.update(domain_names(step.action))
    t = (
        2
        if len(steps) > 2
        or names & {"换元", "判别式检查", "韦达取积", "配方", "分支讨论", "反向验证"}
        else int(bool(steps))
    )
    if (
        names & BREAKTHROUGHS
        or "定和凑积" in route.transforms
        or "向量恒成立投影" in route.transforms
        or "参变分离恒成立" in route.transforms
    ):
        t = 3
    if (
        len(names & BREAKTHROUGHS) >= 2
        and len(route.chain) >= 4
        or "构造辅助函数" in names
        and "反证" in names
    ):
        t = 4
    # 同一正项定积模板的执行负担与分行和记号无关。强制保留可达性步骤。
    if (
        "定积求和" in route.transforms
        and not names & {"换元", "定积配凑", "分支讨论", "求导"}
        and "定和凑积" not in route.transforms
        and domains <= {"不等式", "方程"}
        and len(steps) <= 3
        and any(
            re.search("等号|取等|可达|达到|下界能达到|可取", x.action) for x in steps
        )
    ):
        if (
            route.answer
            and re.search(r"(?:xy|ab)=1", compact("".join(x.action for x in steps)))
            or "基本不等式" in names
        ):
            atoms = {
                (steps[0].ref.question_id + "/" + route.part_id, op)
                for op in ("正性与定积", "基本不等式", "回代取等")
            }
            domains = {"不等式"}
            t = 1
    return Burden(
        frozenset(atoms),
        frozenset(domains),
        t,
        route.parameters or 0,
        route.branches or 1,
        route.expression_size,
    )


def combine(items):
    return Burden(
        frozenset().union(*(x.atoms for x in items)),
        frozenset().union(*(x.domains for x in items)),
        max(x.thinking for x in items),
        max(x.params for x in items),
        max(x.branches for x in items),
        max(x.width for x in items),
    )


def grade(b):
    n = len(b.domains)
    k = (
        4
        if n >= 4
        else 3
        if n >= 2 and not b.domains <= {"圆锥曲线", "解析几何", "方程"}
        else 2
        if n >= 2
        else 1
        if n or b.atoms
        else 0
    )
    heavy = (
        b.params >= 2
        or b.width >= 50
        or b.branches >= 3
        or any(op in {"消元", "参数消去", "韦达取积"} for _, op in b.atoms)
    )
    c = (
        4
        if b.cost >= 18 and heavy or b.cost >= 26
        else 3
        if b.cost >= 10 or heavy and b.cost >= 7
        else 2
        if b.cost >= 3
        else int(b.cost > 0)
    )
    levels = [f"L{x}" for x in (k, c, b.thinking)]
    return s.Grade(
        knowledge=levels[0],
        computation=levels[1],
        thinking=levels[2],
        label=matrix_label(*levels),
    )


def rank(choice):
    g = choice.grade
    return (
        not choice.ordinary,
        LABELS.index(g.label),
        g.thinking,
        g.computation,
        g.knowledge,
        choice.cost,
    )


def evaluate(fact):
    parts = []
    burdens = []
    for p in fact.parts:
        choices = []
        lookup = {}
        for route in fact.routes:
            if (
                route.part_id != p.part_id
                or route.complete.value != "yes"
                or route.answer_verified.value == "no"
            ):
                continue
            if any(
                c.legal.value == "no" and c.risk == s.Risk.DIVIDE
                for x in route.steps
                for c in x.checks
            ):
                continue
            b = measure(route)
            lookup[route.route_id] = (route, b)
            choices.append(
                s.Choice(
                    route_id=route.route_id,
                    grade=grade(b),
                    ordinary=route.ordinary,
                    cost=b.cost,
                    domains=tuple(sorted(b.domains)),
                )
            )
        choices.sort(key=lambda x: (rank(x), x.route_id))
        first = choices[0] if choices else None
        hinted = None
        independent = "不可独立评价" if p.independent.value == "no" else "待核"
        if first:
            route, b = lookup[first.route_id]
            burdens.append(b)
            if p.independent.value == "yes":
                independent = first.grade
            hinted = (
                grade(measure(route, hinted=True))
                if p.prior_hint.value == "yes"
                else first.grade
            )
        parts.append(
            s.PartEvaluation(
                part_id=p.part_id,
                choices=tuple(choices),
                selected=first.route_id if first else None,
                ties=tuple(x.route_id for x in choices if rank(x) == rank(first)),
                independent=independent,
                hinted=hinted,
            )
        )
    merged = combine(burdens) if burdens else None
    complete = len(burdens) == len(parts)
    return s.Scenario(
        question_id=fact.question_id,
        parts=tuple(parts),
        total=grade(merged) if complete else None,
        raw_cost=sum(x.cost for x in burdens),
        distinct_cost=merged.cost if merged else 0,
        domains=tuple(sorted(merged.domains)) if merged else (),
        reason="通法优先，按档位、思维、运算、知识、成本和路线编号稳定择优"
        if complete
        else "至少一问缺完整合法路线",
    )
