"""v6：保留块归题与图片绑定，在定位阶段明确全部文字字段与原文。"""
from __future__ import annotations

from app.services.imports.english_recognition import (
    ENGLISH_SUBJECT,
    ENGLISH_V6_LAYOUT_SUPPLEMENT,
    LAYOUT_EXTRA_QUESTION_KEYS,
    validate_english_layout_owner,
)
from app.services.imports.physics_recognition import (
    PHYSICS_LAYOUT_EXTRA_QUESTION_KEYS,
    PHYSICS_SUBJECT,
    PHYSICS_V6_LAYOUT_SUPPLEMENT,
    validate_physics_layout_owner,
)
from app.services.imports.layout_graphic_semantics import LABEL_SCHEMA_VERSION_V5
from app.services.imports.layout_label_diagnostics import OWNER_ROLE_ERRORS, owner_role_issues
from app.services.imports.layout_labels_v5 import V5_INSTRUCTION, validate_block_labels_v5
from app.services.imports.layout_text_semantics import (
    LABEL_CONTRACT_SOURCE_COMPLETE, LABEL_CONTRACT_SOURCE_COMPLETE_V2, LABEL_SCHEMA_VERSION_V6,
    NOTES_CONTRACTS, binding_text, expand_text_binding,
    label_contract_supported, notes_binding_instruction, segment_ranges, source_prefix_instruction,
)

V6_INSTRUCTION = (
    V5_INSTRUCTION.split("只输出 ", 1)[0]
    .replace("禁止输出 rect、bbox、parts、坐标、路径或题干转写", "禁止输出 rect、bbox、parts、坐标或路径")
    .replace("不得生成选项文字、figure_id 或路径", "不得编造选项文字、figure_id 或路径")
    + "每个 questions/shared_materials 对象还必须带 text_bindings 数组；精确覆盖这个 owner 的全部非图片块，每块一次。"
    "文字输入以 binding_text 为准（保留数学分隔符），不是展示用参考 text；若 binding_text 为空必须返回该块 segments:null 表示未知。"
    "每条含 block_id、segments。segments 按原文顺序逐段照录 source_text，合起来必须覆盖整块全部非空白原文，不改字、不补字、不规范化公式。"
    "片段 field 只能 stem、option、answer、solution、notes、unknown；option 必须有单个 A-H option_label，其他字段禁止此键。"
    "同一块可以有题干末句和多个选项，必须分别分段；不要因为块 role=option 就把问句当选项或漏掉。"
    "source_text 保留原文标签。片段开头是本选项的显式序号（如 A.、（A））时必须逐字提供 source_prefix，即使该块只有序号。"
    "原文 A. A∩B 只标序号 A.；独立标签后面的正文、跨行续写、纯图不另造前缀。答案或解析标题可用 source_prefix 标出。"
    "source_prefix 不是正文，禁止删除题干或选项正文；没有标题就不填。题号保留在 stem 原文。"
    "notes 必须带 notes_role=stem/solution，不能确认就 field=unknown 保留原文，不按邻接/坐标猜。"
    "共享材料文字只能 stem/unknown；图片仍只用 graphic_bindings，不写进文字，不生成资源路径。"
    '只输出 {"schema_version":"question-block-labels-v6","questions":[{"question_key":"q0001","question_no":"1","section_key":null,"shared_material_keys":[],"blocks":{"question_start":["p1b0000"],"option":["p1b0001"]},"graphic_bindings":[],"text_bindings":[{"block_id":"p1b0000","segments":[{"field":"stem","source_text":"1. 已知函数。"}]},{"block_id":"p1b0001","segments":[{"field":"stem","source_text":"其中正确的是（）．"},{"field":"option","option_label":"A","source_text":"A.0个","source_prefix":"A."},{"field":"option","option_label":"B","source_text":"B.1个","source_prefix":"B."}]}]}],"shared_materials":[],"excluded":[],"unresolved":[]}。'
)


# 原提示保留给历史冻结任务；新契约改变的是定位交付要求，不改变 V6 线结构。
V6_SOURCE_COMPLETE_V1_INSTRUCTION = V6_INSTRUCTION.replace(
    "共享材料必须同时给出材料对象和题目引用。",
    "shared_material 仅限多道题共同依赖才能作答的题干情景、阅读材料或公共图表，必须同时提供材料对象与真实依赖它的题目引用。"
    "章节标题、知识精讲、概念或公式定义讲解、知识点睛、教师指导或备课备注、例题/变式/练习小节标题等非作答前提内容（含配套教学表图）"
    "一律放进 excluded，role=structure，附简短 reason；只属于某一题的正文、答案、解析和题内备注仍按该题的实际字段归属。"
    "questions 和 shared_materials 的 blocks 禁止 structure、page_furniture。收到 EXCLUDED_ROLE_IN_OWNER 时，"
    "把该块及其图文绑定从原归属移出，在 excluded 中注明角色与原因；若材料已空，移除该材料及其引用。"
    "共享材料的 blocks 只允许 material、figure、table。收到 SHARED_MATERIAL_ROLE_INVALID 时，重新核对作答依赖，"
    "真正的共享作答材料正常使用这三个角色；共享内容的文字或图片字段不确定时在对应绑定中用 unknown，归属不明用 unresolved。",
).replace(
    "若 binding_text 为空必须返回该块 segments:null 表示未知。",
    "只有 binding_text 全为空白或为空（来源不可用）才必须返回该块 segments:null；"
    "binding_text 含非空白原文时禁止 null 或空数组，必须提交精确覆盖原文的非空绑定。",
).replace(
    "每条含 block_id、segments。",
    "一次完整定位必须同时交付全部块的唯一归属、全部图片绑定及全部有来源文字的字段/原文绑定，不能只做归题。"
    "blocks 是粗角色分组，每个输入 id 在所有粗分组中仅出现一次；"
    "同块含题干与选项时只放 question_start 或 question_body 一处（禁止同时放进 option），同块含答案和解析也不能同时列在 answer/solution；"
    "blocks 的键只能用标准角色，不得写 notes（备注块归入 answer/solution/question_body，再在 text_bindings 标 field=notes）。"
    "块内不同语义必须在该块唯一 text_bindings 条目的 segments 中分为多个 field，不要重复粗分组来表达多字段。"
    "整块仅属单一字段时优先简写为 {\"block_id\":\"p1b0000\",\"field\":\"stem\"}（notes 须带 notes_role，纯单选项须带 option_label，有显式选项序号须带 source_prefix），"
    "无需重复抄写整块原文；仅当同一块混有多个字段时才使用 segments 逐段照录 source_text（且不要同时写 field 和 segments）。"
    "注意：text_bindings 中的 field 只允许 stem|option|answer|solution|notes|unknown 这 6 个值；blocks 里的 question_start、question_body、subquestion（含 (1)/(2) 小问）在 text_bindings 中统一用 field=stem，禁止把 subquestion/question_body/question_start 写成 field。"
    "文字字段无法确定时用 field=unknown（整块简写或 segments 均可）精确保留全部原文，不得用 null 跳过，也不得强猜语义。"
    "question_key、material_key 以及非 null 的 section_key 均为稳定 ID：总长 1–24 个字符，"
    "以 ASCII 字母开头，仅含 ASCII 字母、数字、下划线或连字符；章节未知时 section_key 用 null，不得把章节标题当作 ID。"
    "每条含 block_id 与 field 简写或 segments。",
)


def reprint_instruction(contract: str | None) -> str:
    if contract != LABEL_CONTRACT_SOURCE_COMPLETE:
        return ""
    return (
        source_prefix_instruction()
        + "同一窗口内先出题再附答案卷时，原题和重印必须合并在同一个 questions 对象里，不能重复列题。"
        "仅首次题面用 question_start（仅一个 id），再印的带题号题面用 question_body，原题在前窗时本窗完全不写 question_start。"
        "合并示例：同题首次块 a、再印块 b、独立解析块 c，粗分组为"
        '{"question_start":["a"],"question_body":["b"],"solution":["c"]}，reprint_block_ids 为 ["b"]。'
        "同一块若既含复印题面又有答案或解析，只列在 question_body 这一个粗分组，严禁再列入 answer 或 solution；逐段用 segments 表示多重语义。"
        "知识点、点睛、分析、标注等标题不能单独决定归属，须结合上下文完整保留题内内容及跨块续文。"
        "题面条件用 stem，实质分析和解析步骤用 solution，题内教学附注及其续文用 notes 并标 notes_role，不能仅凭标题排除为结构。"
        "可选标题前缀只能逐字引用所列白名单，其他小标题一律保留原文、不填 source_prefix。"
        "补充字段：questions 每题可给 reprint_block_ids 数组，逐一列出本次输入中疑似在答案解析区复印的题干、选项、公式及原配图块 id。"
        "只标复印处，首次原题及 question_start 不标；即使原题在前窗、只能看到 prior_context，也要标出本窗疑似块并复用同题 question_key。"
        "标记不替代 blocks、text_bindings、graphic_bindings；禁止丢弃原文、放入 excluded 或新建一道题。仍按真实语义标 stem/option 等，"
        "同块含复印与新增内容时用 segments 分开。辅助线、坐标或标注有新增的图片保留为 solution，原题缺少的条件保留；"
        "复印块与原题一样逐段绑定：同块含题干和选项必须分为 stem 和各 option（含 option_label 和原文前缀），"
        "不得把选项并入 stem。跨块小问按原文分段。"
        "无法确定时保留且标记疑似，稍后将与原题对照。无疑似可省略或用 []。"
        "输出前逐题查 prior_questions：已有 key 的复印题面即使另页带题号也只写"
        ' "blocks":{"question_body":["b"]},"reprint_block_ids":["b"]，另列确有的其他块，省略 question_start。'
    )


V6_SOURCE_COMPLETE_V2_INSTRUCTION = V6_SOURCE_COMPLETE_V1_INSTRUCTION + notes_binding_instruction(LABEL_CONTRACT_SOURCE_COMPLETE_V2)
V6_SOURCE_COMPLETE_INSTRUCTION = V6_SOURCE_COMPLETE_V2_INSTRUCTION + reprint_instruction(LABEL_CONTRACT_SOURCE_COMPLETE)


def english_v6_instruction(base_instruction: str) -> str:
    """在标准 V6 定位提示词末尾追加上海高中英语专用题组与选项作用域规则。"""
    return base_instruction + ENGLISH_V6_LAYOUT_SUPPLEMENT


def physics_v6_instruction(base_instruction: str) -> str:
    """在标准 V6 定位提示词末尾追加上海高中物理专用综合大题组与选项作用域规则。"""
    return base_instruction + PHYSICS_V6_LAYOUT_SUPPLEMENT


def validate_block_labels_v6(
    payload: object, blocks: list[dict], *, label_contract_version: str | None = None,
    replay_verified_artifact: bool = False, subject: str | None = None,
):
    def invalid(message):
        return None, None, None, message

    if not label_contract_supported(LABEL_SCHEMA_VERSION_V6, label_contract_version):
        return invalid("任务冻结的定位契约不受支持")
    source_complete = label_contract_version is not None
    if not isinstance(payload, dict) or payload.get("schema_version") != LABEL_SCHEMA_VERSION_V6:
        return invalid("标签协议版本不受支持")
    if source_complete and not replay_verified_artifact and (issues := owner_role_issues(payload, blocks)):
        code = issues[0]["code"]
        return invalid(f"{code}：{OWNER_ROLE_ERRORS[code]}")
    legacy = {**payload, "schema_version": LABEL_SCHEMA_VERSION_V5}
    owners = []
    suspects = []
    require_english_kind = subject == ENGLISH_SUBJECT and not replay_verified_artifact
    require_physics_kind = subject == PHYSICS_SUBJECT and not replay_verified_artifact
    for collection, owner_type, key_name in (
        ("questions", "question", "question_key"), ("shared_materials", "shared_material", "material_key"),
    ):
        raw = payload.get(collection)
        if not isinstance(raw, list):
            return invalid("题目或共享材料清单无效")
        stripped = []
        for owner in raw:
            if not isinstance(owner, dict) or not isinstance(owner.get("text_bindings"), list):
                return invalid("每个题目与共享材料必须显式提供文字绑定清单")
            owners.append((owner_type, owner.get(key_name), owner["text_bindings"]))
            if "reprint_block_ids" in owner:
                if owner_type != "question" or label_contract_version != LABEL_CONTRACT_SOURCE_COMPLETE:
                    return invalid("该定位契约或归属不支持复印标记")
                suspects.append((owner.get(key_name), owner["reprint_block_ids"]))
            has_english_extra = any(k in owner for k in LAYOUT_EXTRA_QUESTION_KEYS)
            has_physics_extra = any(k in owner for k in PHYSICS_LAYOUT_EXTRA_QUESTION_KEYS)
            if (has_english_extra or has_physics_extra) and owner_type != "question":
                return invalid("共享材料不支持学科题目扩展字段")
            if has_english_extra and has_physics_extra:
                return invalid("同一题目不能同时声明英语与物理题型扩展字段")
            if owner_type == "question" and (require_english_kind or has_english_extra):
                if has_english_extra and not replay_verified_artifact and label_contract_version != LABEL_CONTRACT_SOURCE_COMPLETE:
                    return invalid("该定位契约不支持英语题目扩展字段")
                if subject == PHYSICS_SUBJECT:
                    return invalid("物理试卷不能包含英语题目扩展字段")
                _ekind, _eprobs, english_err = validate_english_layout_owner(
                    owner,
                    require_kind=require_english_kind,
                    check_complete_choice_options=not replay_verified_artifact,
                )
                if english_err:
                    return invalid(english_err)
            if owner_type == "question" and (require_physics_kind or has_physics_extra):
                if has_physics_extra and not replay_verified_artifact and label_contract_version != LABEL_CONTRACT_SOURCE_COMPLETE:
                    return invalid("该定位契约不支持物理题目扩展字段")
                if subject == ENGLISH_SUBJECT:
                    return invalid("英语试卷不能包含物理题目扩展字段")
                _pkind, _pprobs, physics_err = validate_physics_layout_owner(
                    owner,
                    require_kind=require_physics_kind,
                    check_complete_choice_options=not replay_verified_artifact,
                )
                if physics_err:
                    return invalid(physics_err)
            strip_keys = {"text_bindings", "reprint_block_ids"}
            if owner_type == "question":
                strip_keys |= LAYOUT_EXTRA_QUESTION_KEYS | PHYSICS_LAYOUT_EXTRA_QUESTION_KEYS
            stripped.append({k: v for k, v in owner.items() if k not in strip_keys})
        legacy[collection] = stripped
    labels, questions, shared, error = validate_block_labels_v5(legacy, blocks)
    if labels is None:
        return invalid(error)
    by_id = {b["id"]: b for b in blocks if b.get("label_input", True)}
    for owner_type, owner_key, bindings in owners:
        expected = {key for key, label in labels.items() if label["owner_type"] == owner_type
                    and label["owner_key"] == owner_key and "graphic_field" not in label}
        seen = set()
        for binding in bindings:
            if not isinstance(binding, dict) or not isinstance(binding.get("block_id"), str):
                return invalid("文字绑定包含非法字段")
            key = binding["block_id"]
            if key not in expected or key in seen:
                return invalid("文字绑定未知、重复、越题或指向图片块")
            text = binding_text(by_id[key])
            ok, segments, expand_error = expand_text_binding(text, binding)
            if not ok:
                return invalid(expand_error)
            if segments is None:
                # 仅新任务的模型初次交付收紧；历史读取和人工改归属失效仍可保留 null。
                if source_complete and text.strip():
                    return invalid("非空文字来源必须提供非空片段，语义不明请用 unknown 保留原文")
            else:
                if source_complete and not text.strip():
                    return invalid("无可用文字来源必须显式返回 segments:null")
                try:
                    segment_ranges(
                        text, segments,
                        require_notes_headings=owner_type == "question"
                        and label_contract_version in NOTES_CONTRACTS,
                    )
                except ValueError as exc:
                    return invalid(str(exc))
                if owner_type == "shared_material" and any(s["field"] not in {"stem", "unknown"} for s in segments):
                    return invalid("共享材料文字只能属于题干或未知字段")
            seen.add(key)
            labels[key]["text_segments"] = segments
        if seen != expected:
            return invalid("文字绑定未精确覆盖所属文字块")
    if suspects:
        from app.services.imports.reprint_review import mark_suspects
        for owner_key, ids in suspects:
            if not mark_suspects(labels, owner_key, ids):
                return invalid("复印标记必须是同题唯一的非起点块")
    for label in labels.values():
        label["label_schema_version"] = LABEL_SCHEMA_VERSION_V6
    return labels, questions, shared, None
