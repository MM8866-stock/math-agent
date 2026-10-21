"""显式图片语义的版本与确定性校验；不从几何或相邻文字推断归属。"""
from __future__ import annotations

import re

from app.services.imports.layout_text_semantics import LABEL_SCHEMA_VERSION_V6, invalidate_text_binding

LABEL_SCHEMA_VERSION_V5 = "question-block-labels-v5"
GRAPHIC_SEMANTICS_VERSION = "llm-graphic-bindings-v1"
GRAPHIC_FIELDS = {"stem", "option", "solution", "unknown"}
GRAPHIC_KEYS = {"graphic_field", "option_label"}
_OPTION_LABEL = re.compile(r"^[A-H]$")


def graphic_binding_error(row: dict, *, field_key: str = "graphic_field") -> str | None:
    field = row.get(field_key)
    if not isinstance(field, str) or field not in GRAPHIC_FIELDS:
        return "图片所属字段无效"
    if field == "option":
        label = row.get("option_label")
        if not isinstance(label, str) or not _OPTION_LABEL.fullmatch(label):
            return "图片选项必须带单个 A-H 标签"
    elif "option_label" in row:
        return "非选项图片禁止携带选项标签"
    return None


class GraphicSemanticsVersionError(ValueError):
    """有效标签中的图片语义版本不一致，调用边界须拒绝读取。"""


def labels_graphic_semantics_version(labels: dict[str, dict]) -> str | None:
    """v4 不加键；新旧混合、未知版本、无版本语义字段一律拒绝。"""
    versions = {row.get("label_schema_version") for row in labels.values()}
    if versions in ({LABEL_SCHEMA_VERSION_V5}, {LABEL_SCHEMA_VERSION_V6}):
        return GRAPHIC_SEMANTICS_VERSION
    if versions - {None} or any(GRAPHIC_KEYS & row.keys() for row in labels.values()):
        raise GraphicSemanticsVersionError("块标签图片语义版本混合或不受支持")
    return None


def revise_manual_graphic_binding(label: dict, previous: dict, *, graphic: bool = False, role_changed: bool = False) -> None:
    """只在人工改变 owner/role 时清除过期绑定；几何修订保留原映射。"""
    invalidate_text_binding(label, previous, role_changed=role_changed)
    if label.get("label_schema_version") not in {LABEL_SCHEMA_VERSION_V5, LABEL_SCHEMA_VERSION_V6}:
        return
    if not graphic and "graphic_field" not in previous and label.get("role") not in {"figure", "table"}:
        return
    changed = role_changed or any(label.get(key) != previous.get(key) for key in ("owner_type", "owner_key", "role"))
    if not changed and "graphic_field" in previous:
        return
    field = "unknown"
    if label.get("owner_type") == "question":
        if label.get("role") in {"answer", "solution"}:
            field = "solution"
        elif label.get("role") in {"question_start", "question_body"}:
            field = "stem"
    elif label.get("owner_type") == "shared_material" and label.get("role") in {"question_start", "question_body", "material"}:
        field = "stem"
    label["graphic_field"] = field
    label.pop("option_label", None)
