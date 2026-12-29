"""大 PDF 分页滑窗版面定位：连续页切窗、只读前序索引、单窗严格校验与确定性整卷合并。

核心原则：
1. 待标注块严格按页切分为互不重叠的连续窗口（不拆单页），彻底消除重复标注合并歧义；
2. 跨页续题、跨页共享材料与卷尾集中参考答案/解析区归属，通过只读 `prior_context`
   显式交给上游 LLM 做语义判断，下游仅做确定性结构/原文/唯一性校验与合并；
3. 每个窗口独立校验、独立重试与局部纠错，避免长卷单次请求中断导致前功尽弃；
4. 所有窗口合并后仍须通过原生整卷 `manifest_from_block_labels` 权威校验，产物 100% 同构。
"""

from __future__ import annotations

import json
import math
import re
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from app.services.imports.english_recognition import (
    ENGLISH_SUBJECT,
    ENGLISH_WINDOWED_V6_LAYOUT_SUPPLEMENT,
    LAYOUT_EXTRA_QUESTION_KEYS,
    validate_english_layout_owner,
)
from app.services.imports.physics_recognition import (
    PHYSICS_LAYOUT_EXTRA_QUESTION_KEYS,
    PHYSICS_SUBJECT,
    PHYSICS_WINDOWED_V6_LAYOUT_SUPPLEMENT,
    validate_physics_layout_owner,
)
from app.services.imports.layout_graphic_semantics import graphic_binding_error
from app.services.imports.layout_label_diagnostics import (
    OWNER_ROLE_ERRORS, label_result_diagnostics, owner_role_issues,
)
from app.services.imports.layout_labels import LABEL_ROLES, _forbidden_key
from app.services.imports.layout_labels_v6 import V6_SOURCE_COMPLETE_V1_INSTRUCTION
from app.services.imports.layout_text_semantics import (
    LABEL_CONTRACT_SOURCE_COMPLETE,
    LABEL_CONTRACT_SOURCE_COMPLETE_V1,
    NOTES_CONTRACTS,
    LABEL_SCHEMA_VERSION_V6,
    binding_text,
    expand_text_binding,
    segment_ranges,
)

_KEY_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,23}$")
_V6_ROOT_KEYS = frozenset({"schema_version", "questions", "shared_materials", "excluded", "unresolved"})
_V6_QUESTION_KEYS = frozenset(
    {"question_key", "question_no", "section_key", "shared_material_keys", "blocks", "graphic_bindings", "text_bindings"}
)
_V6_MATERIAL_KEYS = frozenset({"material_key", "blocks", "graphic_bindings", "text_bindings"})
_V6_ENTRY_KEYS = frozenset({"block_id", "role", "reason"})
_RESERVED_CONTEXT_CHARS = 12_000

WINDOWED_V6_SOURCE_COMPLETE_INSTRUCTION = (
    V6_SOURCE_COMPLETE_V1_INSTRUCTION
    + "【分页窗口模式补充规则】本次输入仅包含整份试卷中连续若干页的待标注块（blocks），"
    "若输入含 prior_context（包含 prior_questions、prior_shared_materials、previous_window_tail），"
    "它们仅是前序已标注页面的只读索引，供判断跨页续题、共享材料引用以及卷尾集中答案/解析归属："
    "1) 本次输出必须且只能覆盖本次输入 blocks 中的全部 block_id，每个恰好一次；严禁把 prior_context 里的任何旧 block_id 写进输出。"
    "2) 若本窗某些块属于 prior_questions 中已确立的题目（例如跨页续接的小问/选项/解析，或卷尾集中答案区对应前序题目的答案与解析），"
    "必须直接复用该题在 prior_questions 中的 question_key（可沿用原 question_no 与 section_key），且禁止再标注 question_start（该题已在前序页面确立题面起点）。"
    "3) 本窗新出现的题目必须使用未在 prior_questions 中出现过的新 question_key，且恰好包含 1 个 question_start。"
    "4) 若本窗新题引用了前序页面的共享材料，可直接把其 material_key 写入 shared_material_keys（无需在本窗 shared_materials 中重复声明空材料）；"
    "若本窗出现该作答材料的跨页续接块，则复用 material_key 并仅列出本窗新增块；章节或教学讲解的跨页续接仍归 excluded/structure。"
    "5) 若本窗全部是封面/说明/目录、教学讲解或纯共享材料，允许 questions 为空数组 []。"
)


@dataclass(frozen=True)
class LayoutWindow:
    """连续页组成的单个版面定位窗口。"""

    index: int  # 0-based
    total: int
    page_numbers: tuple[int, ...]
    blocks: tuple[dict, ...]
    estimated_chars: int


def _encode_blocks_payload(blocks: list[dict]) -> str:
    columns = ["id", "page_no", "kind", "reading_order", "column", "rect", "binding_text"]
    rows = [
        {
            "id": block["id"],
            "page_no": block["page_no"],
            "kind": block.get("kind") or "text",
            "reading_order": block.get("reading_order", 0),
            "column": block.get("column", 0),
            "rect": [round(float(value), 2) for value in block["rect"]],
            "binding_text": binding_text(block),
        }
        for block in blocks
    ]
    return json.dumps(
        {"columns": columns, "blocks": [[row[col] for col in columns] for row in rows]},
        ensure_ascii=False,
        separators=(",", ":"),
    )


def _group_blocks_by_page(leaves: list[dict]) -> list[tuple[int, list[dict], int]]:
    pages_map: dict[int, list[dict]] = {}
    for block in leaves:
        pages_map.setdefault(int(block["page_no"]), []).append(block)
    grouped: list[tuple[int, list[dict], int]] = []
    for page_no in sorted(pages_map):
        page_blocks = pages_map[page_no]
        est_chars = len(_encode_blocks_payload(page_blocks))
        grouped.append((page_no, page_blocks, est_chars))
    return grouped


def plan_layout_windows(
    leaves: list[dict],
    *,
    enabled: bool = True,
    trigger_pages: int = 10,
    trigger_blocks: int = 160,
    max_pages: int = 8,
    max_blocks: int = 140,
    max_chars: int = 200_000,
    dual_binding_window_limit: int | None = None,
) -> list[LayoutWindow] | None:
    """判断并规划大 PDF 的连续页定位窗口；不满足大文档条件或切分后不足 2 窗时返回 None。"""
    if not enabled or not leaves:
        return None
    grouped = _group_blocks_by_page(leaves)
    total_pages = len(grouped)
    total_blocks = len(leaves)
    if total_pages < 2:
        return None
    if total_pages < trigger_pages and total_blocks < trigger_blocks:
        return None

    # v3 每个实质块至少输出两次身份（粗角色 + 图文绑定），按绑定数而非仅按源块数规划。
    # 不拆单页、不扩大整体调用上限；若无法为每个细窗保留纠错预算，仍按原计划执行。
    if dual_binding_window_limit and total_blocks > max_blocks // 2:
        finer = plan_layout_windows(
            leaves, enabled=enabled, trigger_pages=trigger_pages, trigger_blocks=trigger_blocks,
            max_pages=max_pages, max_blocks=max(1, max_blocks // 2), max_chars=max_chars,
        )
        if finer and len(finer) <= dual_binding_window_limit:
            return finer
    per_window_char_budget = max(24_000, max_chars - _RESERVED_CONTEXT_CHARS)

    # 先按严格硬上限做贪心打包，得到可行最小窗口数。
    raw_groups: list[list[tuple[int, list[dict], int]]] = []
    cur: list[tuple[int, list[dict], int]] = []
    cur_blocks = 0
    cur_chars = 0
    for item in grouped:
        _pno, pblocks, pchars = item
        if cur and (
            len(cur) >= max_pages
            or cur_blocks + len(pblocks) > max_blocks
            or cur_chars + pchars > per_window_char_budget
        ):
            raw_groups.append(cur)
            cur = []
            cur_blocks = 0
            cur_chars = 0
        cur.append(item)
        cur_blocks += len(pblocks)
        cur_chars += pchars
    if cur:
        raw_groups.append(cur)

    if len(raw_groups) < 2:
        return None

    # 在相同窗口数下尽量均衡每窗页数与块数，避免尾部出现 1 页碎片窗。
    window_count = len(raw_groups)
    balanced: list[list[tuple[int, list[dict], int]]] = []
    idx = 0
    remaining_pages = total_pages
    remaining_blocks = total_blocks
    for w in range(window_count):
        windows_left = window_count - w
        if windows_left == 1:
            balanced.append(grouped[idx:])
            break
        target_pages = max(1, math.ceil(remaining_pages / windows_left))
        target_blocks = max(1, math.ceil(remaining_blocks / windows_left))
        chunk: list[tuple[int, list[dict], int]] = []
        chunk_blocks = 0
        chunk_chars = 0
        # 至少给后续每个窗口保留 1 页。
        max_end = total_pages - (windows_left - 1)
        while idx < max_end:
            item = grouped[idx]
            _pno, pblocks, pchars = item
            if chunk and (
                len(chunk) >= max_pages
                or chunk_blocks + len(pblocks) > max_blocks
                or chunk_chars + pchars > per_window_char_budget
            ):
                break
            if chunk and (len(chunk) >= target_pages or chunk_blocks >= target_blocks):
                break
            chunk.append(item)
            chunk_blocks += len(pblocks)
            chunk_chars += pchars
            idx += 1
        if not chunk and idx < max_end:
            chunk.append(grouped[idx])
            chunk_blocks += len(grouped[idx][1])
            idx += 1
        balanced.append(chunk)
        remaining_pages -= len(chunk)
        remaining_blocks -= chunk_blocks

    # 二次保护：若均衡后最后一窗超过硬上限，回退到严格满足上限的 raw_groups。
    last = balanced[-1]
    if (
        not last
        or len(last) > max_pages
        or sum(len(x[1]) for x in last) > max_blocks
        or sum(x[2] for x in last) > per_window_char_budget
    ):
        final_groups = raw_groups
    else:
        final_groups = balanced

    total = len(final_groups)
    windows: list[LayoutWindow] = []
    for w_idx, grp in enumerate(final_groups):
        pnos = tuple(item[0] for item in grp)
        wblocks = tuple(b for item in grp for b in item[1])
        est = sum(item[2] for item in grp)
        windows.append(
            LayoutWindow(
                index=w_idx,
                total=total,
                page_numbers=pnos,
                blocks=wblocks,
                estimated_chars=est,
            )
        )
    return windows


def _truncate_preview(text: str, limit: int) -> str:
    compact = " ".join(text.split())
    if len(compact) <= limit:
        return compact
    return compact[: max(1, limit - 1)] + "…"


def build_prior_context(
    accumulated_payload: dict | None,
    accumulated_blocks: list[dict],
    *,
    last_window_blocks: list[dict],
    preview_chars: int = 80,
    max_tail_blocks: int = 4,
) -> dict | None:
    """从前序已验收窗口构建精简只读上下文，供后续窗口做跨页续题与卷尾答案归属。"""
    if accumulated_payload is None:
        return None
    by_id = {b["id"]: b for b in accumulated_blocks}
    block_owner: dict[str, tuple[str, str | None, str]] = {}

    prior_questions: list[dict[str, Any]] = []
    for q in accumulated_payload.get("questions") or []:
        qkey = q["question_key"]
        groups = q.get("blocks") or {}
        q_block_ids: list[str] = []
        for role, ids in groups.items():
            for bid in ids:
                q_block_ids.append(bid)
                block_owner[bid] = ("question", qkey, role)
        pages = sorted({int(by_id[bid]["page_no"]) for bid in q_block_ids if bid in by_id})
        start_ids = groups.get("question_start") or q_block_ids[:1]
        stem_preview = ""
        for bid in start_ids:
            if bid in by_id:
                txt = binding_text(by_id[bid]).strip()
                if txt:
                    stem_preview = _truncate_preview(txt, preview_chars)
                    break
        prior_questions.append(
            {
                "question_key": qkey,
                "question_no": q.get("question_no"),
                "section_key": q.get("section_key"),
                "pages": [pages[0], pages[-1]] if pages else [],
                "has_answer": bool(groups.get("answer")),
                "has_solution": bool(groups.get("solution")),
                "stem_preview": stem_preview,
                **(
                    {"english_question_kind": q["english_question_kind"]}
                    if isinstance(q.get("english_question_kind"), str)
                    else {}
                ),
                **(
                    {"physics_question_kind": q["physics_question_kind"]}
                    if isinstance(q.get("physics_question_kind"), str)
                    else {}
                ),
            }
        )

    prior_materials: list[dict[str, Any]] = []
    for m in accumulated_payload.get("shared_materials") or []:
        mkey = m["material_key"]
        groups = m.get("blocks") or {}
        m_block_ids: list[str] = []
        for role, ids in groups.items():
            for bid in ids:
                m_block_ids.append(bid)
                block_owner[bid] = ("shared_material", mkey, role)
        preview = ""
        for bid in m_block_ids:
            if bid in by_id:
                txt = binding_text(by_id[bid]).strip()
                if txt:
                    preview = _truncate_preview(txt, preview_chars)
                    break
        prior_materials.append({"material_key": mkey, "preview": preview})

    for coll, otype in (("excluded", "excluded"), ("unresolved", "unresolved")):
        for entry in accumulated_payload.get(coll) or []:
            bid = entry.get("block_id")
            if isinstance(bid, str):
                block_owner[bid] = (otype, None, str(entry.get("role") or "unknown"))

    tail: list[dict[str, Any]] = []
    if max_tail_blocks > 0:
        for b in last_window_blocks[-max_tail_blocks:]:
            bid = b["id"]
            otype, okey, role = block_owner.get(bid, ("unknown", None, "unknown"))
            tail.append(
                {
                    "block_id": bid,
                    "page_no": int(b["page_no"]),
                    "owner_type": otype,
                    "owner_key": okey,
                    "role": role,
                    "text_preview": _truncate_preview(binding_text(b), preview_chars),
                }
            )

    return {
        "prior_questions": prior_questions,
        "prior_shared_materials": prior_materials,
        "previous_window_tail": tail,
    }


def build_window_request_text(
    window: LayoutWindow,
    *,
    max_chars: int,
    prior_context: dict | None = None,
    feedback: dict | None = None,
    label_contract_version: str | None = None,
) -> str:
    """编码单个窗口的完整待标注块输入 + 可选只读前序索引 + 可选纠错反馈；绝不截断本窗块。"""
    columns = ["id", "page_no", "kind", "reading_order", "column", "rect", "binding_text"]
    rows = [
        {
            "id": block["id"],
            "page_no": block["page_no"],
            "kind": block.get("kind") or "text",
            "reading_order": block.get("reading_order", 0),
            "column": block.get("column", 0),
            "rect": [round(float(value), 2) for value in block["rect"]],
            "binding_text": binding_text(block),
        }
        for block in window.blocks
    ]
    window_meta = {
        "index": window.index + 1,
        "total": window.total,
        "page_numbers": list(window.page_numbers),
    }
    # MinerU 将图表本体、图题和脚注拆成独立子块。仅提示输入类型，不替模型决定归题或字段。
    binding_kinds = None
    if label_contract_version == LABEL_CONTRACT_SOURCE_COMPLETE:
        captions = [
            b["id"] for b in window.blocks if b.get("kind") == "text" and b.get("source_type") in (
                "chart_caption", "chart_footnote", "table_caption", "table_footnote", "image_caption", "image_footnote",
            )
        ]
        if captions:
            binding_kinds = {
                "caption_and_footnote_text": captions,
                "graphics": [b["id"] for b in window.blocks if b.get("kind") in {"figure", "table"}],
                "rule": (
                    "图表标题和脚注是独立文字块。归题时按内容放入文字角色并只写 text_bindings，"
                    "不得列入 blocks.figure/table 或 graphic_bindings。图表本体只写图形绑定。"
                    "同一 ID 不可同时写两类绑定。各块的归属须逐一判断，排除或未解决的块不绑定。"
                ),
            }

    context_variants: list[dict | None] = [prior_context]
    if prior_context is not None:
        # 预算紧张时可压缩预览长度，绝不丢弃已有 question_key/material_key 索引，也绝不截断本窗 blocks。
        compact_ctx = {
            "prior_questions": [
                {
                    "question_key": q["question_key"],
                    "question_no": q.get("question_no"),
                    "section_key": q.get("section_key"),
                    "stem_preview": _truncate_preview(str(q.get("stem_preview") or ""), 28),
                    **(
                        {"english_question_kind": q["english_question_kind"]}
                        if isinstance(q.get("english_question_kind"), str)
                        else {}
                    ),
                    **(
                        {"physics_question_kind": q["physics_question_kind"]}
                        if isinstance(q.get("physics_question_kind"), str)
                        else {}
                    ),
                }
                for q in prior_context.get("prior_questions") or []
            ],
            "prior_shared_materials": [
                {"material_key": m["material_key"]}
                for m in prior_context.get("prior_shared_materials") or []
            ],
            "previous_window_tail": [
                {
                    "block_id": t["block_id"],
                    "owner_key": t.get("owner_key"),
                    "role": t.get("role"),
                }
                for t in (prior_context.get("previous_window_tail") or [])[-2:]
            ],
        }
        minimal_ctx = {
            "prior_questions": [
                {
                    "question_key": q["question_key"],
                    "question_no": q.get("question_no"),
                    **(
                        {"english_question_kind": q["english_question_kind"]}
                        if isinstance(q.get("english_question_kind"), str)
                        else {}
                    ),
                    **(
                        {"physics_question_kind": q["physics_question_kind"]}
                        if isinstance(q.get("physics_question_kind"), str)
                        else {}
                    ),
                }
                for q in prior_context.get("prior_questions") or []
            ],
            "prior_shared_materials": [
                {"material_key": m["material_key"]}
                for m in prior_context.get("prior_shared_materials") or []
            ],
        }
        context_variants.extend([compact_ctx, minimal_ctx])

    feedback_variants: list[dict | None] = [None]
    if feedback is not None:
        reduced = {
            "code": feedback["code"],
            "issues": [
                {
                    "code": issue["code"],
                    **({"count": issue["count"]} if type(issue.get("count")) is int and issue["count"] >= 0 else {}),
                }
                for issue in feedback.get("issues", [])
            ],
        }
        feedback_variants = [feedback, reduced, {"code": feedback["code"]}]

    compact_rows = [[row[col] for col in columns] for row in rows]
    for fb in feedback_variants:
        for ctx in context_variants:
            for block_repr in ({"blocks": rows}, {"columns": columns, "blocks": compact_rows}):
                envelope: dict[str, Any] = {"window": window_meta, **block_repr}
                if ctx is not None:
                    envelope["prior_context"] = ctx
                if fb is not None:
                    envelope["label_correction"] = {"action": "correct_and_reemit_window", **fb}
                if binding_kinds:
                    enriched = json.dumps({**envelope, "binding_kinds": binding_kinds}, ensure_ascii=False, separators=(",", ":"))
                    if len(enriched) <= max_chars:
                        return enriched
                encoded = json.dumps(envelope, ensure_ascii=False, separators=(",", ":"))
                if len(encoded) <= max_chars:
                    return encoded

    from app.services.imports.stages.prepare_pdf import ImportStageError

    raise ImportStageError(
        "REGION_LAYOUT_TOO_LARGE",
        f"第 {window.index + 1}/{window.total} 窗口输入超过本任务定位上限 {max_chars} 字符，未截断原文",
        retryable=False,
    )


def validate_window_payload_v6(
    payload: object,
    window_blocks: list[dict],
    *,
    prior_question_keys: set[str],
    prior_context: dict | None = None,
    prior_material_keys: set[str],
    is_final_window: bool = False,
    label_contract_version: str | None = LABEL_CONTRACT_SOURCE_COMPLETE_V1,
    subject: str | None = None,
) -> tuple[bool, str | None, dict]:
    """严格校验单个分页窗口的 V6 source_complete 响应。

    与整卷校验的唯一差异：
    - 续接 `prior_question_keys` 中的题目时，必须恰好 0 个 `question_start`；
    - 本窗新建题目必须恰好 1 个 `question_start`；
    - 允许单窗 `questions == []`（例如封面/说明/纯共享材料页），整卷非空由合并后的权威终验把关；
    - 允许本窗新建共享材料暂未在本窗被引用（由后续窗引用，最终整卷权威终验把关悬空材料）。
    """

    require_notes_headings = label_contract_version in NOTES_CONTRACTS

    def fail(message: str, *, code: str = "WINDOW_LABELS_INVALID", extra_issues: list[dict] | None = None):
        diag = label_result_diagnostics(payload, window_blocks, valid=False, require_notes_headings=require_notes_headings)
        if extra_issues:
            diag["issues"] = [*diag["issues"], *extra_issues]
        elif not diag["issues"]:
            diag["issues"] = [{"code": code}]
        diag["valid"] = False
        if code != "WINDOW_LABELS_INVALID":
            diag["code"] = code
        return False, message, diag

    if label_contract_version not in (LABEL_CONTRACT_SOURCE_COMPLETE_V1, *NOTES_CONTRACTS):
        return fail("分页窗口不支持任务冻结的定位契约")
    if not isinstance(payload, dict) or payload.get("schema_version") != LABEL_SCHEMA_VERSION_V6:
        return fail("标签协议版本不受支持")
    if set(payload) != _V6_ROOT_KEYS:
        return fail("分组标签只能包含题目、共享材料、排除与未解决清单")
    if _forbidden_key(payload):
        return fail("标签包含坐标、路径或其他禁止字段")
    if role_issues := owner_role_issues(payload, window_blocks):
        code = role_issues[0]["code"]
        return fail(f"{code}：{OWNER_ROLE_ERRORS[code]}", code=code, extra_issues=role_issues)

    expected_blocks = {b["id"]: b for b in window_blocks if b.get("label_input", True)}
    expected_ids = set(expected_blocks)

    raw_questions = payload.get("questions")
    raw_materials = payload.get("shared_materials")
    raw_excluded = payload.get("excluded")
    raw_unresolved = payload.get("unresolved")
    if not isinstance(raw_questions, list) or not isinstance(raw_materials, list):
        return fail("题目或共享材料清单无效")
    if not isinstance(raw_excluded, list) or not isinstance(raw_unresolved, list):
        return fail("排除或未解决清单无效")

    if label_contract_version == LABEL_CONTRACT_SOURCE_COMPLETE and prior_question_keys:
        # 不在首个错误处丢失其余续题起点冲突，否则一次局部修补会耗尽整个窗口的调用预算。
        starts = []
        prior = {q["question_key"]: q for q in (prior_context or {}).get("prior_questions", [])}
        for index, question in enumerate(raw_questions):
            if not isinstance(question, dict) or not isinstance(question.get("question_key"), str):
                continue
            previous = prior.get(question["question_key"])
            if previous and any(
                question.get(key) and previous.get(key) and question[key] != previous[key]
                for key in ("question_no", "section_key", "english_question_kind", "physics_question_kind")
            ):
                return fail("续题编号或章节与前窗冲突，须重新定位", code="PRIOR_QUESTION_IDENTITY_CONFLICT")
            groups = question.get("blocks")
            if question["question_key"] not in prior_question_keys or not isinstance(groups, dict):
                continue
            ids = groups.get("question_start")
            if isinstance(ids, list):
                starts.extend({"block_id": bid, "path": f"$.questions[{index}].blocks.question_start"}
                              for bid in ids if isinstance(bid, str) and bid in expected_ids)
        if starts:
            code = "DUPLICATE_PRIOR_QUESTION_START"
            return fail("续接已定位题目时不得再声明起点", code=code,
                        extra_issues=[{"code": code, "count": len(starts), "examples": starts[:12]}])

    window_material_keys: set[str] = set()
    for m_idx, mat in enumerate(raw_materials):
        if not isinstance(mat, dict) or set(mat) != _V6_MATERIAL_KEYS:
            return fail(f"共享材料[{m_idx}]包含非法字段或缺少必需字段")
        mkey = mat.get("material_key")
        if not isinstance(mkey, str) or not _KEY_RE.fullmatch(mkey) or mkey in window_material_keys:
            return fail("共享材料标识无效或在本窗重复")
        window_material_keys.add(mkey)

    known_material_keys = prior_material_keys | window_material_keys
    seen_block_ids: dict[str, str] = {}
    issues: list[dict] = []

    def claim_block(bid: object, path: str) -> tuple[bool, list[dict] | None]:
        if not isinstance(bid, str) or not bid:
            return False, [{"code": "INVALID_BLOCK_ID"}]
        if bid not in expected_ids:
            # 不把模型自造的未知 ID 放进持久化诊断，只记安全错误码。
            return False, [{"code": "UNKNOWN_OR_OUT_OF_WINDOW_BLOCK_ID"}]
        if bid in seen_block_ids:
            return False, None
        seen_block_ids[bid] = path
        return True, None

    def validate_owner_bindings(
        *,
        owner_type: str,
        owner_path: str,
        owner_blocks: dict[str, list[str]],
        graphic_bindings: object,
        text_bindings: object,
    ) -> str | None:
        if not isinstance(graphic_bindings, list) or not isinstance(text_bindings, list):
            return "每个题目与共享材料必须显式提供图片绑定与文字绑定清单"
        graphic_ids: set[str] = set()
        text_ids: set[str] = set()
        for role, ids in owner_blocks.items():
            for bid in ids:
                if bid not in expected_blocks:
                    continue
                if expected_blocks[bid].get("kind") in {"figure", "table"} or role in {"figure", "table"}:
                    graphic_ids.add(bid)
                else:
                    text_ids.add(bid)

        def binding_issue(code: str, ids: list, message: str) -> str:
            trusted = [bid for bid in ids if isinstance(bid, str) and bid in expected_ids]
            issues.append({"code": code, "path": owner_path, "count": len(ids), "block_ids": trusted[:8]})
            return message

        seen_g: set[str] = set()
        for gb in graphic_bindings:
            if not isinstance(gb, dict) or set(gb) - {"block_id", "field", "option_label"}:
                return "图片绑定包含非法字段"
            bid = gb.get("block_id")
            if not isinstance(bid, str) or bid not in graphic_ids:
                return binding_issue("GRAPHIC_BINDING_WRONG_OWNER_OR_KIND", [bid], "图片绑定未知、越题或指向非图片块")
            if bid in seen_g:
                return binding_issue("GRAPHIC_BINDING_DUPLICATE", [bid], "同一图片被重复绑定")
            err = graphic_binding_error(gb, field_key="field")
            if err:
                return binding_issue("GRAPHIC_BINDING_FIELD_INVALID", [bid], err)
            if owner_type == "shared_material" and gb["field"] not in {"stem", "unknown"}:
                return "共享材料图片只能属于题干或未知字段"
            seen_g.add(bid)
        if seen_g != graphic_ids:
            return binding_issue("GRAPHIC_BINDING_MISSING", sorted(graphic_ids - seen_g), "图片绑定未精确覆盖所属图片块")

        if label_contract_version == LABEL_CONTRACT_SOURCE_COMPLETE:
            conflicts = seen_g.intersection(
                tb["block_id"] for tb in text_bindings if isinstance(tb, dict) and isinstance(tb.get("block_id"), str)
            )
            if conflicts:
                return binding_issue("TEXT_AND_GRAPHIC_BINDING_CONFLICT", sorted(conflicts), "同块同时存在文字和图片绑定")

        seen_t: set[str] = set()
        for tb in text_bindings:
            if not isinstance(tb, dict) or not isinstance(tb.get("block_id"), str):
                return "文字绑定包含非法字段"
            bid = tb["block_id"]
            if bid not in text_ids:
                return binding_issue("TEXT_BINDING_WRONG_OWNER_OR_KIND", [bid], "文字绑定未知、越题或指向图片块")
            if bid in seen_t:
                return binding_issue("TEXT_BINDING_DUPLICATE", [bid], "同一文字块被重复绑定")
            raw_text = binding_text(expected_blocks[bid])
            ok, segments, expand_err = expand_text_binding(raw_text, tb)
            if not ok:
                return expand_err
            if segments is None:
                if raw_text.strip():
                    return "非空文字来源必须提供非空片段，语义不明请用 unknown 保留原文"
            else:
                if not raw_text.strip():
                    return "无可用文字来源必须显式返回 segments:null"
                try:
                    segment_ranges(
                        raw_text, segments, require_notes_headings=require_notes_headings and owner_type == "question",
                    )
                except ValueError as exc:
                    return str(exc)
                if owner_type == "shared_material" and any(s["field"] not in {"stem", "unknown"} for s in segments):
                    return "共享材料文字只能属于题干或未知字段"
            seen_t.add(bid)
        if text_ids != seen_t:
            return "文字绑定未精确覆盖所属文字块"
        return None

    question_keys = _V6_QUESTION_KEYS
    if label_contract_version == LABEL_CONTRACT_SOURCE_COMPLETE:
        question_keys = question_keys | {
            "reprint_block_ids",
            *LAYOUT_EXTRA_QUESTION_KEYS,
            *PHYSICS_LAYOUT_EXTRA_QUESTION_KEYS,
        }
    seen_window_qkeys: set[str] = set()
    for q_idx, q in enumerate(raw_questions):
        q_path = f"$.questions[{q_idx}]"
        if not isinstance(q, dict) or set(q) - question_keys or "blocks" not in q:
            return fail(f"题目[{q_idx}]包含非法字段或缺少块分组", code="QUESTION_FIELDS_INVALID")
        qkey = q.get("question_key")
        if not isinstance(qkey, str) or not _KEY_RE.fullmatch(qkey) or qkey in seen_window_qkeys:
            return fail("题目标识无效或在本窗重复", code="QUESTION_KEY_INVALID_OR_DUPLICATE")
        seen_window_qkeys.add(qkey)
        qno = q.get("question_no")
        if qno is not None and (not isinstance(qno, str) or not qno.strip() or len(qno) > 32):
            return fail("卷面题号无效", code="QUESTION_NUMBER_INVALID")
        sec = q.get("section_key")
        if sec is not None and (not isinstance(sec, str) or not _KEY_RE.fullmatch(sec)):
            return fail("章节标识无效", code="SECTION_KEY_INVALID")
        sm_keys = q.get("shared_material_keys", [])
        if (
            not isinstance(sm_keys, list)
            or any(not isinstance(k, str) or not _KEY_RE.fullmatch(k) for k in sm_keys)
            or len(set(sm_keys)) != len(sm_keys)
        ):
            return fail("共享材料引用无效或重复")
        if any(k not in known_material_keys for k in sm_keys):
            return fail("题目引用了不存在的共享材料标识")

        groups = q.get("blocks")
        if not isinstance(groups, dict):
            return fail("题目 blocks 必须是角色到块编号数组的映射")
        total_q_blocks = 0
        start_count = 0
        for role, ids in groups.items():
            if not isinstance(role, str) or role not in LABEL_ROLES or not isinstance(ids, list):
                code = "QUESTION_BLOCK_ROLE_INVALID"
                trusted = [bid for bid in ids if isinstance(bid, str) and bid in expected_ids] if isinstance(ids, list) else []
                return fail(
                    "题目块角色或编号数组无效", code=code,
                    extra_issues=[{"code": code, "path": f"{q_path}.blocks", "block_ids": trusted[:8]}],
                )
            # 模型有时会按角色模板带回空的 structure/page_furniture 键。
            # 空键没有归属语义，可以安全忽略。只有实际携带 block_id 时才属于违规归属。
            if role == "material" or (role in {"page_furniture", "structure"} and ids):
                return fail("题目块不能标成页眉或共享材料")
            for bid in ids:
                ok_claim, claim_issues = claim_block(bid, f"{q_path}.blocks.{role}")
                if not ok_claim:
                    return fail("块编号缺失、越窗或重复", extra_issues=claim_issues)
                total_q_blocks += 1
                if role == "question_start":
                    start_count += 1
        suspects = q.get("reprint_block_ids", [])
        allowed = {bid for role, ids in groups.items() if role != "question_start" for bid in ids}
        if (not isinstance(suspects, list) or any(not isinstance(bid, str) or bid not in allowed for bid in suspects)
                or len(suspects) != len(set(suspects))):
            return fail("复印标记必须是本窗同题唯一的非起点块", code="REPRINT_IDS_MUST_BE_UNIQUE_NONSTART_OWN_BLOCKS")
        if total_q_blocks == 0:
            return fail(f"题目 {qkey} 在当前窗口没有任何块，请勿输出空题目")
        if qkey in prior_question_keys:
            if start_count != 0:
                return fail(
                    f"题目 {qkey} 已在前序页面确立题面起点，本窗续接块不得再标注 question_start",
                    code="DUPLICATE_PRIOR_QUESTION_START",
                )
        else:
            if start_count != 1:
                # 所有分组已通过 claim_block。缺起点时仅提供该题的受信块，续题归属仍由模型判断。
                code = "NEW_QUESTION_REQUIRES_ONE_START"
                examples = groups.get("question_start") or [bid for ids in groups.values() for bid in ids]
                return fail(
                    f"本窗新建题目[{q_idx}]必须且只能有一个 question_start", code=code,
                    extra_issues=[{
                        "code": code, "path": f"{q_path}.blocks.question_start",
                        "count": start_count, "block_ids": examples[:8],
                    }],
                )

        binding_err = validate_owner_bindings(
            owner_type="question",
            owner_path=q_path,
            owner_blocks=groups,
            graphic_bindings=q.get("graphic_bindings"),
            text_bindings=q.get("text_bindings"),
        )
        if binding_err:
            return fail(binding_err, code="OWNER_BINDINGS_INCOMPLETE_OR_INVALID", extra_issues=issues)
        _ekind, _eprobs, english_err = validate_english_layout_owner(
            q,
            require_kind=(subject == ENGLISH_SUBJECT),
            is_continuation_window=(qkey in prior_question_keys),
            check_complete_choice_options=False,
        )
        if english_err:
            return fail(
                english_err,
                code="ENGLISH_LAYOUT_CONTRACT_INVALID",
                extra_issues=[{"code": "ENGLISH_LAYOUT_CONTRACT_INVALID", "count": 1}],
            )
        _pkind, _pprobs, physics_err = validate_physics_layout_owner(
            q,
            require_kind=(subject == PHYSICS_SUBJECT),
            is_continuation_window=(qkey in prior_question_keys),
            check_complete_choice_options=False,
        )
        if physics_err:
            return fail(
                physics_err,
                code="PHYSICS_LAYOUT_CONTRACT_INVALID",
                extra_issues=[{"code": "PHYSICS_LAYOUT_CONTRACT_INVALID", "count": 1}],
            )

    for m_idx, mat in enumerate(raw_materials):
        m_path = f"$.shared_materials[{m_idx}]"
        mkey = mat["material_key"]
        groups = mat.get("blocks")
        if not isinstance(groups, dict):
            return fail("共享材料 blocks 必须是角色到块编号数组的映射")
        total_m_blocks = 0
        for role, ids in groups.items():
            if not isinstance(role, str) or role not in LABEL_ROLES or not isinstance(ids, list):
                return fail("共享材料角色或编号数组无效")
            if role == "question_start":
                return fail("共享材料不能包含 question_start")
            for bid in ids:
                ok_claim, claim_issues = claim_block(bid, f"{m_path}.blocks.{role}")
                if not ok_claim:
                    return fail("共享材料块编号缺失、越窗或重复", extra_issues=claim_issues)
                total_m_blocks += 1
        if total_m_blocks == 0:
            return fail(f"共享材料 {mkey} 在当前窗口没有对应内容块")
        binding_err = validate_owner_bindings(
            owner_type="shared_material",
            owner_path=m_path,
            owner_blocks=groups,
            graphic_bindings=mat.get("graphic_bindings"),
            text_bindings=mat.get("text_bindings"),
        )
        if binding_err:
            return fail(binding_err, code="OWNER_BINDINGS_INCOMPLETE_OR_INVALID", extra_issues=issues)

    for coll_name, require_reason in (("excluded", True), ("unresolved", False)):
        raw_list = payload.get(coll_name) or []
        for idx, entry in enumerate(raw_list):
            if not isinstance(entry, dict) or set(entry) - _V6_ENTRY_KEYS:
                return fail(f"{coll_name}[{idx}]包含非法字段", code="EXCLUDED_OR_UNRESOLVED_FIELDS_INVALID")
            role = entry.get("role")
            reason = entry.get("reason")
            if not isinstance(role, str) or role not in LABEL_ROLES:
                return fail(f"{coll_name}[{idx}]角色无效", code="EXCLUDED_OR_UNRESOLVED_ROLE_INVALID")
            if require_reason and (not isinstance(reason, str) or not reason.strip() or len(reason) > 80):
                return fail("排除块必须提供有效 reason", code="EXCLUDED_REASON_REQUIRED")
            if reason is not None and (not isinstance(reason, str) or not reason.strip() or len(reason) > 80):
                return fail("归属理由无效")
            ok_claim, claim_issues = claim_block(entry.get("block_id"), f"$.{coll_name}[{idx}]")
            if not ok_claim:
                return fail("排除或未解决块编号缺失、越窗或重复", extra_issues=claim_issues)

    missing_ids = sorted(expected_ids - set(seen_block_ids))
    if missing_ids:
        return fail(
            f"当前窗口遗漏 {len(missing_ids)} 个输入块未标注",
            code="MISSING_WINDOW_BLOCKS",
            extra_issues=[{"code": "MISSING_WINDOW_BLOCKS", "count": len(missing_ids), "block_ids": missing_ids[:8]}],
        )

    if is_final_window and not prior_question_keys and not seen_window_qkeys:
        return fail("整份文档未定位到任何题目")

    ok_diag = label_result_diagnostics(payload, window_blocks, valid=True)
    ok_diag["code"] = "WINDOW_LABELS_ACCEPTED"
    ok_diag["valid"] = True
    return True, None, ok_diag


def merge_window_payloads_v6(payloads: list[dict]) -> dict:
    """将全部已验收的单窗 V6 payload 按顺序确定性合并为标准整卷 V6 payload。"""
    questions_by_key: dict[str, dict] = {}
    question_order: list[str] = []
    materials_by_key: dict[str, dict] = {}
    material_order: list[str] = []
    excluded: list[dict] = []
    unresolved: list[dict] = []

    for window_payload in payloads:
        for raw_q in window_payload.get("questions") or []:
            qkey = raw_q["question_key"]
            if qkey not in questions_by_key:
                question_order.append(qkey)
                questions_by_key[qkey] = {
                    "question_key": qkey,
                    "question_no": raw_q.get("question_no"),
                    "section_key": raw_q.get("section_key"),
                    "shared_material_keys": list(raw_q.get("shared_material_keys") or []),
                    "blocks": {role: list(ids) for role, ids in (raw_q.get("blocks") or {}).items()},
                    "graphic_bindings": deepcopy(raw_q.get("graphic_bindings") or []),
                    "text_bindings": deepcopy(raw_q.get("text_bindings") or []),
                    **(
                        {"english_question_kind": raw_q["english_question_kind"]}
                        if isinstance(raw_q.get("english_question_kind"), str)
                        else {}
                    ),
                    **(
                        {"english_problems": list(dict.fromkeys(raw_q["english_problems"]))}
                        if raw_q.get("english_problems")
                        else {}
                    ),
                    **(
                        {"physics_question_kind": raw_q["physics_question_kind"]}
                        if isinstance(raw_q.get("physics_question_kind"), str)
                        else {}
                    ),
                    **(
                        {"physics_problems": list(dict.fromkeys(raw_q["physics_problems"]))}
                        if raw_q.get("physics_problems")
                        else {}
                    ),
                }
            else:
                target = questions_by_key[qkey]
                if not target.get("question_no") and raw_q.get("question_no"):
                    target["question_no"] = raw_q["question_no"]
                if not target.get("section_key") and raw_q.get("section_key"):
                    target["section_key"] = raw_q["section_key"]
                if not target.get("english_question_kind") and isinstance(raw_q.get("english_question_kind"), str):
                    target["english_question_kind"] = raw_q["english_question_kind"]
                for prob in raw_q.get("english_problems") or []:
                    target.setdefault("english_problems", [])
                    if prob not in target["english_problems"]:
                        target["english_problems"].append(prob)
                if not target.get("physics_question_kind") and isinstance(raw_q.get("physics_question_kind"), str):
                    target["physics_question_kind"] = raw_q["physics_question_kind"]
                for prob in raw_q.get("physics_problems") or []:
                    target.setdefault("physics_problems", [])
                    if prob not in target["physics_problems"]:
                        target["physics_problems"].append(prob)
                for mkey in raw_q.get("shared_material_keys") or []:
                    if mkey not in target["shared_material_keys"]:
                        target["shared_material_keys"].append(mkey)
                for role, ids in (raw_q.get("blocks") or {}).items():
                    target["blocks"].setdefault(role, []).extend(ids)
                target["graphic_bindings"].extend(deepcopy(raw_q.get("graphic_bindings") or []))
                target["text_bindings"].extend(deepcopy(raw_q.get("text_bindings") or []))

            if raw_q.get("reprint_block_ids"):
                questions_by_key[qkey].setdefault("reprint_block_ids", []).extend(raw_q["reprint_block_ids"])

        for raw_m in window_payload.get("shared_materials") or []:
            mkey = raw_m["material_key"]
            if mkey not in materials_by_key:
                material_order.append(mkey)
                materials_by_key[mkey] = {
                    "material_key": mkey,
                    "blocks": {role: list(ids) for role, ids in (raw_m.get("blocks") or {}).items()},
                    "graphic_bindings": deepcopy(raw_m.get("graphic_bindings") or []),
                    "text_bindings": deepcopy(raw_m.get("text_bindings") or []),
                }
            else:
                target = materials_by_key[mkey]
                for role, ids in (raw_m.get("blocks") or {}).items():
                    target["blocks"].setdefault(role, []).extend(ids)
                target["graphic_bindings"].extend(deepcopy(raw_m.get("graphic_bindings") or []))
                target["text_bindings"].extend(deepcopy(raw_m.get("text_bindings") or []))

        excluded.extend(deepcopy(window_payload.get("excluded") or []))
        unresolved.extend(deepcopy(window_payload.get("unresolved") or []))

    return {
        "schema_version": LABEL_SCHEMA_VERSION_V6,
        "questions": [questions_by_key[k] for k in question_order],
        "shared_materials": [materials_by_key[k] for k in material_order],
        "excluded": excluded,
        "unresolved": unresolved,
    }


def restore_graphic_groups(payload, blocks, observation):
    """仅补原图且唯一细绑定已声明的冗余粗索引；任何其他显式归属都优先保留待校验。"""
    if not isinstance(payload, dict) or not all(isinstance(payload.get(k), list) for k in _V6_ROOT_KEYS - {"schema_version"}):
        return
    images = {b["id"]: b["kind"] for b in blocks if b.get("kind") in ("figure", "table")}
    claimed = {r.get("block_id") for k in ("excluded", "unresolved") for r in payload[k]
               if isinstance(r, dict) and isinstance(r.get("block_id"), str)}
    owners = {}
    for owner in payload["questions"] + payload["shared_materials"]:
        if not isinstance(owner, dict) or not isinstance(owner.get("blocks"), dict):
            return
        for ids in owner["blocks"].values():
            if not isinstance(ids, list) or not all(isinstance(bid, str) for bid in ids):
                return
            claimed.update(ids)
        for kind in ("graphic_bindings", "text_bindings"):
            if not isinstance(owner.get(kind), list):
                return
            for binding in owner[kind]:
                if not isinstance(binding, dict) or not isinstance(binding.get("block_id"), str):
                    return
                bid = binding["block_id"]
                if kind == "text_bindings" or bid in owners:
                    claimed.add(bid)
                elif bid in images and binding.get("field") in ("stem", "option", "answer", "solution"):
                    owners[bid] = owner
    restored = []
    for bid, owner in owners.items():
        if bid not in claimed:
            owner["blocks"].setdefault(images[bid], []).append(bid)
            restored.append(bid)
    if restored:
        observation["graphic_group_repairs"] = {"count": len(restored), "block_ids": restored[:12]}


def english_windowed_v6_instruction(base_instruction: str) -> str:
    """在标准分页滑窗 V6 提示词末尾追加上海高中英语专用题组与跨窗规则。"""
    return base_instruction + ENGLISH_WINDOWED_V6_LAYOUT_SUPPLEMENT


def physics_windowed_v6_instruction(base_instruction: str) -> str:
    """在标准分页滑窗 V6 提示词末尾追加上海高中物理专用综合大题组与跨窗规则。"""
    return base_instruction + PHYSICS_WINDOWED_V6_LAYOUT_SUPPLEMENT


def nominate_continued_material(payload, prior_keys):
    """已验收的同题续窗同时声明题面与解答，补提名而非判重；新增片段仍由逐条核对保留。"""
    added = []
    for q in payload["questions"]:
        if q["question_key"] not in prior_keys:
            continue
        fields = {
            b["block_id"]: {s["field"] for s in (b.get("segments", [b]) or [])}
            for b in q["text_bindings"] + q["graphic_bindings"]
        }
        if not any(kinds & {"answer", "solution"} for kinds in fields.values()):
            continue
        body = set(q["blocks"].get("question_body", [])) | set(q["blocks"].get("option", []))
        if not any(fields[bid] & {"stem", "option"} for bid in body):
            continue
        graphics = {b["block_id"] for b in q["graphic_bindings"]}
        eligible = body | graphics | set(q["blocks"].get("subquestion", []))
        for bid, kinds in fields.items():
            if bid in eligible and kinds & {"stem", "option"} and bid not in q.get("reprint_block_ids", []):
                q.setdefault("reprint_block_ids", []).append(bid)
                added.append(bid)
    return added
