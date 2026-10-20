"""v5 分组主体沿用冻结 v4；图片字段与选项标签只能来自显式 graphic_bindings。"""
from __future__ import annotations

from app.services.imports.layout_graphic_semantics import LABEL_SCHEMA_VERSION_V5, graphic_binding_error
from app.services.imports.layout_labels import LABEL_SCHEMA_VERSION_V4, V4_INSTRUCTION, validate_block_labels_v4

V5_INSTRUCTION = (
    V4_INSTRUCTION.split("只输出 ", 1)[0]
    + "每个 questions 和 shared_materials 对象还必须带 graphic_bindings 数组（没有图也必须是 []）。"
    "列表精确覆盖这个 owner 的所有输入 kind=figure/table 或分组 role=figure/table 的块，每块只出现一次。"
    "每条只能含 block_id、field 和可选 option_label；field 只能 stem、option、solution、unknown。"
    "这是图片所属的语义字段，不是块类型：role=figure/table 是正常数据，不代表属于题干。"
    "题干图用 stem，答案/解析图用 solution，选项图用 option 并给单个原文 A-H 大写标签。"
    "同一选项可有多张不同图；非 option 禁止 option_label。共享材料只能 stem 或 unknown。"
    "判断不明必须明确 unknown，不能按邻接、阅读顺序或坐标强猜。不得生成选项文字、figure_id 或路径。"
    "excluded/unresolved 的图不另列绑定，也不会自动归题。"
    '只输出 {"schema_version":"question-block-labels-v5","questions":[{"question_key":"q0001","question_no":"1","section_key":"s1","shared_material_keys":[],"blocks":{"question_start":["p1b0000"],"figure":["p1b0001","p1b0002"]},"graphic_bindings":[{"block_id":"p1b0001","field":"option","option_label":"A"},{"block_id":"p1b0002","field":"solution"}]}],"shared_materials":[],"excluded":[],"unresolved":[]}。'
)


def validate_block_labels_v5(payload: object, blocks: list[dict]):
    """返回与 v4 相同四元组，但每条标签带 v5 版本、图标签带显式语义。"""
    def invalid(message):
        return None, None, None, message

    if not isinstance(payload, dict) or payload.get("schema_version") != LABEL_SCHEMA_VERSION_V5:
        return invalid("标签协议版本不受支持")
    legacy = {**payload, "schema_version": LABEL_SCHEMA_VERSION_V4}
    owners = []
    for collection, owner_type, key_name in (
        ("questions", "question", "question_key"),
        ("shared_materials", "shared_material", "material_key"),
    ):
        raw = payload.get(collection)
        if not isinstance(raw, list):
            return invalid("题目或共享材料清单无效")
        stripped = []
        for owner in raw:
            if not isinstance(owner, dict) or not isinstance(owner.get("graphic_bindings"), list):
                return invalid("每个题目与共享材料必须显式提供图片绑定清单")
            owners.append((owner_type, owner.get(key_name), owner["graphic_bindings"]))
            stripped.append({key: value for key, value in owner.items() if key != "graphic_bindings"})
        legacy[collection] = stripped
    try:
        labels, questions, shared, error = validate_block_labels_v4(legacy, blocks)
    except (TypeError, ValueError):
        return invalid("分组标签字段类型无效")
    if labels is None:
        return invalid(error)
    by_id = {block["id"]: block for block in blocks if block.get("label_input", True)}
    graphics = {
        key for key, label in labels.items()
        if by_id[key].get("kind") in {"figure", "table"} or label["role"] in {"figure", "table"}
    }
    for owner_type, owner_key, bindings in owners:
        expected = {
            key for key in graphics
            if labels[key]["owner_type"] == owner_type and labels[key]["owner_key"] == owner_key
        }
        seen = set()
        for binding in bindings:
            if not isinstance(binding, dict) or set(binding) - {"block_id", "field", "option_label"}:
                return invalid("图片绑定包含非法字段")
            key = binding.get("block_id")
            if not isinstance(key, str) or key not in expected or key in seen:
                return invalid("图片绑定未知、重复、越题或指向非图片块")
            error = graphic_binding_error(binding, field_key="field")
            if error:
                return invalid(error)
            if owner_type == "shared_material" and binding["field"] not in {"stem", "unknown"}:
                return invalid("共享材料图片只能属于题干或未知字段")
            seen.add(key)
            labels[key]["graphic_field"] = binding["field"]
            if "option_label" in binding:
                labels[key]["option_label"] = binding["option_label"]
        if seen != expected:
            return invalid("图片绑定未精确覆盖所属图片块")
    for key, label in labels.items():
        label["label_schema_version"] = LABEL_SCHEMA_VERSION_V5
        if key in graphics and label["owner_type"] in {"excluded", "unresolved"}:
            label["graphic_field"] = "unknown"
    return labels, questions, shared, None
