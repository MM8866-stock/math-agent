"""从 v7 wire 契约投影提供方可执行的形状；语义及长度等约束仍由原解析器执行。"""

from app.services.imports.ai_review_display import REPAIR_RULES
from app.services.imports.ai_review_transcription_v7 import TranscriptionV7Response
from app.services.questions.option_figures import OPTION_LABELS


def _object(**properties):
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


def _array(items):
    return {"type": "array", "items": items}


def _strict_subset(node):
    # 使用两种 OpenAI 协议共有的结构子集。Pydantic 的可选列表以必填 [] 表示。
    if isinstance(node, list):
        return [_strict_subset(value) for value in node]
    if not isinstance(node, dict):
        return node
    result = {key: _strict_subset(value) for key, value in node.items() if key not in {
        "title", "minLength", "maxLength", "minItems", "maxItems", "pattern", "default",
    }}
    if "const" in result:
        result["enum"] = [result.pop("const")]
    if "properties" in result:
        result["required"] = list(result["properties"])
    return result


def transcription_v7_native_schema(*, allow_exclusions: bool = True, check_solution_figure: bool = True,
                                   presentation: bool = False) -> dict:
    schema = TranscriptionV7Response.model_json_schema()
    defs = schema["$defs"]
    if not presentation:
        del schema["properties"]["figure_anchors"], schema["properties"]["teaching_sections"]
        del defs["FigureAnchor"], defs["TeachingSection"]
    if not check_solution_figure:
        del schema["properties"]["solution_figure_required"]
    if not allow_exclusions:
        del schema["properties"]["figure_exclusions"], defs["FigureExclusion"]
    # Repair.value 是 JsonValue，实际可修复形状由冻结评估器逐字段校验。
    # 将无限制的 JsonValue 换为封闭对象，复用其余观察、material、证据与身份结构。
    repair = defs.pop("Repair")
    del defs["JsonValue"]
    text = {"type": "string"}
    null = {"type": "null"}
    labels = {"type": "string", "enum": sorted(OPTION_LABELS)}
    options = _array({"anyOf": [
        text, _object(label=labels, text=text), _object(key=labels, text=text),
    ]})
    strings = _array(text)
    figures = _array(_object(
        figure_id=text, role={"type": "string", "enum": ["stem", "solution"]},
        option_label={"anyOf": [labels, null]},
    ))
    values = {
        "stem_text": text,
        **dict.fromkeys(("answer_text", "analysis_text", "solution_text", "key_point_text", "notes_text"), {"anyOf": [text, null]}),
        "options_json": {"anyOf": [options, _object(options=options), null]},
        "formulas": {"anyOf": [strings, _object(items=strings), null]},
        "figures": figures,
    }
    for field, observation in defs["Observations"]["properties"].items():
        # 新生成的修正要求两个编码，枚举组合再由服务端逐项核验。
        allowed = {kind: actions for kind, (fields, actions) in REPAIR_RULES.items() if field in fields}
        properties = {
            **repair["properties"], "value": values[field],
            "issue_type": {"type": "string", "enum": list(allowed)},
            "action": {"type": "string", "enum": sorted({a for actions in allowed.values() for a in actions})},
        }
        observation["anyOf"] = [
            {**repair, "properties": properties}
            if branch == {"$ref": "#/$defs/Repair"} else branch
            for branch in observation["anyOf"]
            if branch != {"type": "null"}
        ]
    return _strict_subset(schema)
