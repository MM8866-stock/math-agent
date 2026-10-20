"""显式图片语义通道握手；不做几何或字段归属推断。"""
from __future__ import annotations

from app.services.imports.layout_graphic_semantics import GRAPHIC_SEMANTICS_VERSION, graphic_binding_error
from app.services.imports.reuse_versions import BLOCK_FIELDS_VERSION

GRAPHIC_ROLE_FIELDS = ("graphic_field", "option_label")


def graphic_channel(bundle: dict, content: dict | None = None) -> bool:
    """仅识别明确封存的新通道，禁止未知/丢失 marker 静默回落历史语义。"""
    from app.services.imports.mineru_reuse_content import ReuseUnavailable

    marker = bundle.get("graphic_semantics_version")
    rows = bundle.get("block_roles") or []
    content_rows = (content or {}).get("blocks") or []
    has_fields = any(any(key in row for key in GRAPHIC_ROLE_FIELDS) for row in [*rows, *content_rows])
    invalid = marker not in {None, GRAPHIC_SEMANTICS_VERSION}
    invalid = invalid or ("graphic_semantics_version" in bundle and marker is None)
    if content is not None:
        invalid = invalid or content.get("graphic_semantics_version") != marker
        invalid = invalid or ("graphic_semantics_version" in content and marker is None)
    invalid = invalid or (has_fields and marker is None)
    if marker == GRAPHIC_SEMANTICS_VERSION:
        invalid = invalid or bundle.get("block_role_version") != BLOCK_FIELDS_VERSION
        if content is not None:
            invalid = invalid or (content.get("version") != BLOCK_FIELDS_VERSION
                                  or not bundle.get("bundle_hash")
                                  or content.get("bundle_hash") != bundle["bundle_hash"])
    if invalid:
        raise ReuseUnavailable("REUSE_VERSION_INVALID", "显式图片归属与确认材料版本不一致", recrop=True)
    return marker == GRAPHIC_SEMANTICS_VERSION


def graphic_binding(row: dict) -> tuple[str, str | None] | None:
    """只读合法白名单；unknown/缺失/不合法的关系均不得成为确定字段。"""
    field, label = row.get("graphic_field"), row.get("option_label")
    if graphic_binding_error(row) is not None or field == "unknown":
        return None
    if row.get("owner_type") == "shared_material" and field != "stem":
        return None
    return field, label
