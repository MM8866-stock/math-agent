"""逐题图片身份、来源语义及完整性校验；不以尺寸猜测图片用途。"""
from __future__ import annotations

import re
from urllib.parse import urlsplit

import fitz

from app.services.imports.stages.prepare_pdf import ImportStageError

FIGURE_CONTRACT = "zjw-assets-v1"
INLINE_FIGURE_RE = re.compile(r"!\[([^\]]*)\]\(<?([^)<>\s]+)>?\)")


def source_image_kind(url: str) -> str:
    """仅信任组卷网明确的公式资源命名空间；编辑器上传图仍需视觉判别。"""
    parsed = urlsplit(url)
    if parsed.hostname == "staticzujuan.xkw.com" and parsed.path.startswith("/quesimg/Upload/formula/"):
        return "formula_asset"
    return "content_asset"


def validate_asset_decisions(bundle: dict, raw: dict, *, require_all_assets: bool = False) -> list[dict]:
    """每张非公式来源图必须有去向；不能靠 figure_refs=[] 静默漏图。"""
    if not require_all_assets and bundle.get("figure_contract") != FIGURE_CONTRACT:
        return []  # 历史材料只读兼容，不套用新输出契约。

    def invalid(message: str) -> None:
        raise ImportStageError("QUESTION_EXTRACT_INVALID", message, retryable=True)

    assets = {item["figure_id"]: item for item in bundle.get("figure_assets") or []}
    expected = {key for key, item in assets.items() if item.get("kind") != "formula_asset"}
    decisions = raw.get("asset_decisions", [])
    if not isinstance(decisions, list):
        invalid("asset_decisions 必须逐张说明非公式来源图片用途")
    by_id = {}
    for item in decisions:
        if not isinstance(item, dict) or item.get("figure_id") not in expected:
            invalid("asset_decisions 包含未知、跨题或公式来源图片 ID")
        key = item["figure_id"]
        if key in by_id:
            invalid("asset_decisions 不得重复同一图片")
        by_id[key] = item
    if set(by_id) != expected:
        invalid("asset_decisions 遗漏来源图片：" + ", ".join(sorted(expected - set(by_id))))
    refs = raw.get("figure_refs")
    if not isinstance(refs, list):
        invalid("figure_refs 必须是数组")
    referenced = []
    for ref in refs:
        if not isinstance(ref, dict) or ref.get("figure_id") not in assets:
            invalid("figure_refs 包含未知或跨题图片 ID")
        key = ref["figure_id"]
        if assets[key].get("kind") == "formula_asset":
            invalid("公式来源图片必须转写为正文公式，不能充当配图：" + key)
        if key in referenced:
            invalid("figure_refs 不得重复同一图片")
        if ref.get("source_part_id") != assets[key]["source_part_id"] or ref.get("role") != "stem":
            invalid("配图来源或用途不匹配：" + key)
        referenced.append(key)
    expected_refs = set()
    uncertain: list[str] = []
    # 先完整校验全部条目，再统一报不确定；避免首张 uncertain 短路掉后续非法结构，
    # 让上游一次看到真正的协议错误而不是被门禁掩盖。
    for key, item in by_id.items():
        kind = item.get("kind")
        if kind == "uncertain":
            uncertain.append(key)
        elif kind == "figure":
            expected_refs.add(key)
        elif kind == "formula":
            # 组卷网编辑器上传图可能承载行内数学公式；允许主识别声明 formula 并给出非空转写，
            # 但必须从 figure_refs 中省略，并由上游打上未确认门禁，等待独立 AI 审核看原图双重确认后才能豁免。
            transcription = item.get("transcription")
            if not isinstance(transcription, str) or not transcription.strip():
                invalid("asset_decisions 判为 formula 时必须提供非空 transcription 转写文本：" + key)
        else:
            invalid("asset_decisions.kind 只能为 figure、formula 或 uncertain：" + key)
    if uncertain:
        keys = "、".join(uncertain)
        raise ImportStageError(
            "ZJW_FIGURE_UNCERTAIN",
            f"来源图片 {keys} 用途不确定；请对照原图检查后确认，不自动发布",
            retryable=False,
        )
    referenced_set = set(referenced)
    if referenced_set != expected_refs:
        missing = sorted(expected_refs - referenced_set)
        extra = sorted(referenced_set - expected_refs)
        if missing:
            invalid("figure_refs 必须完整引用所有判为 figure 的非公式来源图片：" + ", ".join(missing))
        invalid("asset_decisions 已判为 formula 的图片不得放入 figure_refs：" + ", ".join(extra))
    return decisions


def _opaque_vision_asset(data: bytes) -> bytes:
    """以整题的白底渲染透明单图，避免模型端把黑色笔画和透明背景同时读成黑色。"""
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return data
    pixmap = fitz.Pixmap(data)
    if not pixmap.alpha:
        return data
    with fitz.open() as document:
        page = document.new_page(width=pixmap.width, height=pixmap.height)
        page.insert_image(page.rect, stream=data)
        return page.get_pixmap().tobytes("png")


def vision_content(prepared: dict, prompt: str) -> list[dict]:
    """标签与对应单图相邻发送，绝不要求模型从整题图猜测资源数组序号。"""
    import base64

    content = [{"type": "text", "text": prompt}]
    def image(label, data):
        content.append({"type": "text", "text": label})
        content.append({"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(data).decode("ascii")}})
    for part, data in zip(prepared["bundle"]["parts"], prepared["images"], strict=True):
        image(f"part_id: {part['part_id']} role: {part['role']}", data)
    for asset in prepared["assets"]:
        if asset["kind"] != "formula_asset":
            image(
                f"figure_id: {asset['figure_id']} source_part_id: {asset['source_part_id']}（此标签只对应紧随其后的一张原始图片）",
                _opaque_vision_asset(asset["image"]),
            )
    return content


def validate_inline_figure_refs(stem_markdown: object, figure_refs: object) -> None:
    """题干内联图片只能指向本题已登记的题干图 figure_id，且每张图至多内联一次。

    题组小题的纯图片选项靠这一显式声明绑定位置；未内联的图片照常进入题图网格，不做推断。
    """
    if not isinstance(stem_markdown, str):
        return
    stem_ids = {
        ref["figure_id"] for ref in figure_refs or []
        if isinstance(ref, dict) and isinstance(ref.get("figure_id"), str) and ref.get("role") == "stem"
    }
    seen: set[str] = set()
    for match in INLINE_FIGURE_RE.finditer(stem_markdown):
        target = match[2]
        if target not in stem_ids:
            raise ImportStageError(
                "QUESTION_EXTRACT_INVALID",
                f"stem_markdown 内联图片 {target} 不是本题 figure_refs 中 role=stem 的 figure_id；"
                "只能写 ![](<figure_id>)，不能写路径、URL 或其他标识",
                retryable=True,
            )
        if target in seen:
            raise ImportStageError(
                "QUESTION_EXTRACT_INVALID", f"stem_markdown 重复内联同一图片 {target}；每张图至多内联一次", retryable=True,
            )
        seen.add(target)


def bind_inline_figure_paths(stem: str, paths: dict[str, str]) -> str:
    """把题干内联图片的 figure_id 精确替换为候选图片受控路径；未登记的引用保持原样，由审核页如实提示。"""
    return INLINE_FIGURE_RE.sub(
        lambda match: f"![{match[1]}]({paths[match[2]]})" if match[2] in paths else match[0], stem)
