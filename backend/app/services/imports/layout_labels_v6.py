"""v6：保留块归题与图片绑定，在定位阶段明确全部文字字段与原文。"""
from __future__ import annotations

from app.services.imports.layout_graphic_semantics import LABEL_SCHEMA_VERSION_V5
from app.services.imports.layout_labels_v5 import V5_INSTRUCTION, validate_block_labels_v5
from app.services.imports.layout_text_semantics import LABEL_SCHEMA_VERSION_V6, binding_text, segment_ranges

V6_INSTRUCTION = (
    V5_INSTRUCTION.split("只输出 ", 1)[0]
    .replace("禁止输出 rect、bbox、parts、坐标、路径或题干转写", "禁止输出 rect、bbox、parts、坐标或路径")
    .replace("不得生成选项文字、figure_id 或路径", "不得编造选项文字、figure_id 或路径")
    + "每个 questions/shared_materials 对象还必须带 text_bindings 数组；精确覆盖这个 owner 的全部非图片块，每块一次。"
    "文字输入以 binding_text 为准（保留数学分隔符），不是展示用参考 text；若 binding_text 为空必须返回该块 segments:null 表示未知。"
    "每条含 block_id、segments。segments 按原文顺序逐段照录 source_text，合起来必须覆盖整块全部非空白原文，不改字、不补字、不规范化公式。"
    "片段 field 只能 stem、option、answer、solution、notes、unknown；option 必须有单个 A-H option_label，其他字段禁止此键。"
    "同一块可以有题干末句和多个选项，必须分别分段；不要因为块 role=option 就把问句当选项或漏掉。"
    "source_text 必须包含原文标签；可选 source_prefix 原样给出需要去掉的开头选项标签（如 A.、（A））或【答案】/【解析】/【解答】标题。"
    "source_prefix 不是正文，禁止删除题干或选项正文；没有标题就不填。题号保留在 stem 原文。"
    "notes 必须带 notes_role=stem/solution，不能确认就 field=unknown 保留原文，不按邻接/坐标猜。"
    "共享材料文字只能 stem/unknown；图片仍只用 graphic_bindings，不写进文字，不生成资源路径。"
    '只输出 {"schema_version":"question-block-labels-v6","questions":[{"question_key":"q0001","question_no":"1","section_key":null,"shared_material_keys":[],"blocks":{"question_start":["p1b0000"],"option":["p1b0001"]},"graphic_bindings":[],"text_bindings":[{"block_id":"p1b0000","segments":[{"field":"stem","source_text":"1. 已知函数。"}]},{"block_id":"p1b0001","segments":[{"field":"stem","source_text":"其中正确的是（）．"},{"field":"option","option_label":"A","source_text":"A.0个","source_prefix":"A."},{"field":"option","option_label":"B","source_text":"B.1个","source_prefix":"B."}]}]}],"shared_materials":[],"excluded":[],"unresolved":[]}。'
)


def validate_block_labels_v6(payload: object, blocks: list[dict]):
    def invalid(message):
        return None, None, None, message

    if not isinstance(payload, dict) or payload.get("schema_version") != LABEL_SCHEMA_VERSION_V6:
        return invalid("标签协议版本不受支持")
    legacy = {**payload, "schema_version": LABEL_SCHEMA_VERSION_V5}
    owners = []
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
            stripped.append({k: v for k, v in owner.items() if k != "text_bindings"})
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
            if not isinstance(binding, dict) or set(binding) != {"block_id", "segments"}:
                return invalid("文字绑定包含非法字段")
            key = binding["block_id"]
            if not isinstance(key, str) or key not in expected or key in seen:
                return invalid("文字绑定未知、重复、越题或指向图片块")
            text, segments = binding_text(by_id[key]), binding["segments"]
            if segments is None:
                # 显式未知不走旧正则；人工或后续原图审核处理。
                pass
            else:
                try:
                    segment_ranges(text, segments)
                except ValueError as exc:
                    return invalid(str(exc))
                if owner_type == "shared_material" and any(s["field"] not in {"stem", "unknown"} for s in segments):
                    return invalid("共享材料文字只能属于题干或未知字段")
            seen.add(key)
            labels[key]["text_segments"] = segments
        if seen != expected:
            return invalid("文字绑定未精确覆盖所属文字块")
    for label in labels.values():
        label["label_schema_version"] = LABEL_SCHEMA_VERSION_V6
    return labels, questions, shared, None
