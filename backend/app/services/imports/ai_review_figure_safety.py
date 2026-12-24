"""审核配图引用的确定性身份映射；不推断字段、标签或版面语义。"""
from __future__ import annotations

from collections.abc import Iterable
from copy import deepcopy
import re

from app.services.questions.option_figures import OPTION_LABELS
from app.services.zjw.question_figures import INLINE_FIGURE_RE
from app.services.zjw.solution_figure_detection import ZJW_SOLUTION_CROP

VERIFIED_FORMULA_IMAGES = "_verified_formula_images"


def extract_formula_decisions(bundle: dict) -> dict[str, dict]:
    """返回主识别显式声明为 formula 且附带非空转写的 content_asset 决策映射。"""
    decisions = bundle.get("extract_asset_decisions")
    if not isinstance(decisions, list):
        return {}
    result: dict[str, dict] = {}
    for item in decisions:
        if not isinstance(item, dict) or item.get("kind") != "formula":
            continue
        figure_id = item.get("figure_id")
        transcription = item.get("transcription")
        if (
            isinstance(figure_id, str)
            and figure_id
            and isinstance(transcription, str)
            and transcription.strip()
        ):
            result[figure_id] = item
    return result


_MATH_WRAPPERS = (("$$", "$$"), ("\\[", "\\]"), ("\\(", "\\)"), ("$", "$"))


def _compact_math_text(value: str) -> str:
    """折叠全部空白并去掉成对外层数学定界符；只做确定性字符串规范化。"""
    text = "".join(value.split())
    while text:
        for left, right in _MATH_WRAPPERS:
            if len(text) > len(left) + len(right) and text.startswith(left) and text.endswith(right):
                text = "".join(text[len(left):len(text) - len(right)].split())
                break
        else:
            return text
    return text


def _string_leaves(value: object) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [leaf for item in value.values() for leaf in _string_leaves(item)]
    if isinstance(value, (list, tuple)):
        return [leaf for item in value for leaf in _string_leaves(item)]
    return []


def _candidate_text_fragments(candidate: dict) -> list[str]:
    if not isinstance(candidate, dict):
        return []
    fragments = [
        candidate.get(key) for key in ("stem_text", "answer_text", "solution_text")
        if isinstance(candidate.get(key), str)
    ]
    options = candidate.get("options_json")
    items = options.get("options") if isinstance(options, dict) else options
    if isinstance(items, list):
        fragments.extend(
            item["text"] for item in items
            if isinstance(item, dict) and isinstance(item.get("text"), str)
        )
    fragments.extend(_string_leaves(candidate.get("formulas")))
    return fragments


def formula_transcription_present_in_candidate(transcription: str, candidate: dict) -> bool:
    """确定性核对公式转写是否真实落在最终候选正文中；不按关键词或相似度推断。"""
    if not isinstance(transcription, str):
        return False
    needle = _compact_math_text(transcription)
    if not needle:
        return False
    haystack = "\x00".join(_compact_math_text(fragment) for fragment in _candidate_text_fragments(candidate))
    return needle in haystack


def _matches_unique_image(assets: list, images: list[dict], asset: dict) -> bool:
    figure_id, part_id, sha = asset.get("figure_id"), asset.get("source_part_id"), asset.get("sha256")
    if (not all(isinstance(value, str) and value for value in (figure_id, part_id, sha))
            or not re.fullmatch(r"[0-9a-f]{64}", sha)):
        return False
    matching_assets = [item for item in assets if isinstance(item, dict) and item.get("figure_id") == figure_id]
    matching_images = [item for item in images if item.get("image_id") == f"figure:{figure_id}"]
    return (
        len(matching_assets) == 1
        and len(matching_images) == 1
        and matching_images[0].get("role") == f"figure:{part_id}"
        and matching_images[0].get("sha256") == sha
    )


def _confirmed_formula_asset_ids(
    bundle: dict,
    images: list[dict],
    source_context: dict | None,
    *,
    confirmed_content_formula_ids: Iterable[str] = (),
) -> set[str]:
    """仅豁免组卷网中唯一对应的公式资源，或经主识别与独立 AI 审核双重看图确认的纯公式正文图。"""
    if not isinstance(source_context, dict) or source_context.get("pipeline_version") != "zjw-question-llm-v1":
        return set()
    assets = bundle.get("figure_assets") or []
    if not isinstance(assets, list):
        return set()
    verified = bundle.get(VERIFIED_FORMULA_IMAGES, [])
    if not isinstance(verified, list):
        return set()
    # 历史 manifest 含公式小图。新记录独立保存已核验但未发送的小图身份，
    # 只在对应的整段原图确实已送审时用于 formula_asset 判定。
    formula_images = images
    if verified and bundle.get("source_type") == "zjw_question":
        image_ids = {image.get("image_id") for image in images}
        formula_images = [*images, *(image for image in verified
                                     if f"part:{image['role'].removeprefix('figure:')}" in image_ids)]
    confirmed = set()
    for asset in assets:
        if (isinstance(asset, dict) and asset.get("kind") == "formula_asset"
                and _matches_unique_image(assets, formula_images, asset)):
            confirmed.add(asset["figure_id"])
    requested_ids = {fid for fid in confirmed_content_formula_ids if isinstance(fid, str) and fid}
    if requested_ids:
        extract_declared = extract_formula_decisions(bundle)
        for asset in assets:
            if (
                isinstance(asset, dict)
                and asset.get("kind") == "content_asset"
                and asset.get("figure_id") in requested_ids
                and asset.get("figure_id") in extract_declared
                and _matches_unique_image(assets, images, asset)
            ):
                confirmed.add(asset["figure_id"])
    return confirmed


def required_figure_materials(
    bundle: dict,
    images: list[dict],
    source_context: dict | None,
    *,
    confirmed_content_formula_ids: Iterable[str] = (),
) -> tuple[list, list]:
    """返回需作为配图处理的资产及未获公式豁免的 figure 图片。"""
    formula_ids = _confirmed_formula_asset_ids(
        bundle, images, source_context, confirmed_content_formula_ids=confirmed_content_formula_ids,
    )
    assets = bundle.get("figure_assets") or []
    required = [asset for asset in assets if not isinstance(asset, dict) or asset.get("figure_id") not in formula_ids]
    formula_image_ids = {f"figure:{figure_id}" for figure_id in formula_ids}
    figure_images = [image for image in images if isinstance(image.get("role"), str)
                     and image["role"].startswith("figure:") and image.get("image_id") not in formula_image_ids]
    return required, figure_images


def complete_figure_assets(
    bindings: list[tuple[dict, dict]],
    bundle: dict,
    images: list[dict],
    source_context: dict | None,
    *,
    confirmed_content_formula_ids: Iterable[str] = (),
) -> bool:
    """排除确证公式后，所有配图资产及其送审角色均须有唯一绑定。"""
    assets, figure_images = required_figure_materials(
        bundle, images, source_context, confirmed_content_formula_ids=confirmed_content_formula_ids,
    )
    ids = [asset.get("figure_id") if isinstance(asset, dict) else None for asset in assets]
    if any(not isinstance(figure_id, str) or not figure_id for figure_id in ids) or len(ids) != len(set(ids)):
        return False
    if {asset["figure_id"] for _, asset in bindings} != set(ids):
        return False
    image_ids = [image.get("image_id") for image in figure_images]
    return len(image_ids) == len(set(image_ids)) and set(image_ids) == {f"figure:{figure_id}" for figure_id in ids}


class FigureBindingError(ValueError):
    """只包含可公开的固定原因，不携带路径或资产凭证。"""

    def __init__(self, code: str, message: str):
        self.code = code
        self.message = message
        super().__init__(message)


def bound_figures(candidate: dict, bundle: dict, images: list[dict]) -> list[tuple[dict, dict]]:
    """仅以现有引用 artifact_id 与本题 bundle 资产一一绑定，并核对送审摘要。"""
    refs = candidate.get("figures")
    assets = bundle.get("figure_assets")
    refs = [] if refs is None else refs
    assets = [] if assets is None else assets
    if not isinstance(refs, list) or not isinstance(assets, list):
        raise FigureBindingError("figure_mapping_incomplete", "当前配图引用结构无法完整绑定，不能自动改变归属")
    manifest = {image.get("image_id"): image for image in images}
    bound, seen = [], set()
    for ref in refs:
        if not isinstance(ref, dict) or not isinstance(ref.get("artifact_id"), str) or not ref["artifact_id"]:
            raise FigureBindingError("figure_mapping_incomplete", "当前配图缺少可核验的既有资产身份，不能自动改变归属")
        matches = [asset for asset in assets if isinstance(asset, dict)
                   and asset.get("artifact_id") == ref["artifact_id"]]
        if len(matches) != 1:
            raise FigureBindingError("figure_mapping_incomplete", "当前配图不能唯一绑定本题封存材料，不能自动改变归属")
        asset = matches[0]
        figure_id = asset.get("figure_id")
        if (not isinstance(figure_id, str) or not figure_id or figure_id in seen
                or sum(isinstance(item, dict) and item.get("figure_id") == figure_id for item in assets) != 1
                or (ref.get("figure_id") is not None and ref["figure_id"] != figure_id)
                or (ref.get("sha256") is not None and ref["sha256"] != asset.get("sha256"))):
            raise FigureBindingError("figure_mapping_incomplete", "当前配图身份存在重复或冲突，不能自动改变归属")
        image = manifest.get(f"figure:{figure_id}") or {}
        if (not isinstance(asset.get("sha256"), str) or not asset["sha256"]
                or image.get("sha256") != asset["sha256"]
                or image.get("role") != f"figure:{asset.get('source_part_id')}"):
            raise FigureBindingError("asset_unavailable", "当前配图的真实材料未完整送审或摘要不符，不能自动改变归属")
        seen.add(figure_id)
        bound.append((ref, asset))
    return bound


def figure_mapping(candidate: dict, bundle: dict, images: list[dict]) -> list[dict]:
    """供模型与公开审计读取的安全身份/归属，不暴露存储引用。"""
    return [{"figure_id": asset["figure_id"],
             "role": ref.get("role") if ref.get("role") in ("stem", "solution") else None,
             "option_label": ref.get("option_label") if isinstance(ref.get("option_label"), str)
             and ref["option_label"] in OPTION_LABELS else None}
            for ref, asset in bound_figures(candidate, bundle, images)]


def valid_figure_value(value: object) -> bool:
    if not isinstance(value, list) or len(value) > 200:
        return False
    seen = set()
    for row in value:
        if (not isinstance(row, dict) or set(row) != {"figure_id", "role", "option_label"}
                or not isinstance(row["figure_id"], str) or not row["figure_id"] or len(row["figure_id"]) > 160
                or row["figure_id"] in seen or row["role"] not in ("stem", "solution")
                or (row["option_label"] is not None and (not isinstance(row["option_label"], str)
                                                        or row["option_label"] not in OPTION_LABELS))
                or (row["role"] == "solution" and row["option_label"] is not None)):
            return False
        seen.add(row["figure_id"])
    return True


def corrected_figures(value: list[dict], candidate: dict, bundle: dict, images: list[dict]) -> list[dict]:
    """全量安全映射换回原引用深拷贝；仅 role/option_label 可以改变。"""
    bound = bound_figures(candidate, bundle, images)
    rows = {row["figure_id"]: row for row in value}
    if set(rows) != {asset["figure_id"] for _, asset in bound}:
        raise FigureBindingError("figure_mapping_incomplete", "配图修正未精确覆盖全部现有引用，不能增删或更换资产")
    result = []
    for ref, asset in bound:
        row = rows[asset["figure_id"]]
        if asset.get("kind") == ZJW_SOLUTION_CROP and row["role"] != "solution":
            raise FigureBindingError("figure_mapping_incomplete", "解析原图派生配图仅能归属解析，疑似错框须人工核对")
        updated = deepcopy(ref)
        updated["role"] = row["role"]
        # 缺省与显式 null 的含义一致；不制造仅新增 null 的虚假修复。
        if row["option_label"] is not None or "option_label" in updated:
            updated["option_label"] = row["option_label"]
        result.append(updated)
    return result


_FIGURE_TOKEN = "figure:"


def project_inline_figures(text: str, bindings: list[tuple[dict, dict]]) -> str:
    """送审前把正文内联的候选受控路径换成 figure:<figure_id>，让审核模型按送审图标识核对原位配图。"""
    ids = {ref.get("path"): asset["figure_id"] for ref, asset in bindings if isinstance(ref.get("path"), str)}
    return INLINE_FIGURE_RE.sub(
        lambda m: f"![{m[1]}]({_FIGURE_TOKEN}{ids[m[2]]})" if m[2] in ids else m[0], text)


def inline_figure_targets(text: object) -> list[str]:
    return [m[2] for m in INLINE_FIGURE_RE.finditer(text)] if isinstance(text, str) else []


def restore_inline_figures(text: str, bindings: list[tuple[dict, dict]]) -> str:
    """把审核修正中的 figure:<figure_id> 换回本题受控路径；未知标识不猜测，直接拒绝。"""
    paths = {asset["figure_id"]: ref["path"] for ref, asset in bindings if isinstance(ref.get("path"), str)}

    def replace(match: re.Match) -> str:
        target = match[2]
        if not target.startswith(_FIGURE_TOKEN):
            return match[0]
        figure_id = target.removeprefix(_FIGURE_TOKEN)
        if figure_id not in paths:
            raise FigureBindingError("figure_mapping_incomplete", f"正文内联配图 {figure_id} 不是本题送审配图")
        return f"![{match[1]}]({paths[figure_id]})"

    return INLINE_FIGURE_RE.sub(replace, text)
