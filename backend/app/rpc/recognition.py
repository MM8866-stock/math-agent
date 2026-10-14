"""逐题识别选项的 RPC 投影；可用性判定唯一事实源仍是 services.imports.recognition。

只读入口：不写库、不派发任务。字段与 HTTP 的 `/imports/recognition-options` 一一对应，
因此这里只做形状转换，不重新判断任何可用性 —— 两端口径分叉会让界面显示的可用路径
与实际能否提交不一致。
"""

from python_capabilities.v1 import python_capabilities_pb2 as pb

from app.services.imports.recognition import describe_recognition_options


def _nullable(message, name, value):
    """把 Python 的 None 映射成 wrapper 的 null_value，其余按字符串写入。"""

    if value is None:
        getattr(message, name).null_value = 0
    else:
        getattr(message, name).value = str(value)


def _binding(target, view):
    """把 {available, reason, model_name, shared} 写进 RecognitionBinding。"""

    target.available = bool(view["available"])
    target.shared = bool(view["shared"])
    _nullable(target, "reason", view["reason"])
    _nullable(target, "model_name", view["model_name"])


def recognition_options_to_wire(view):
    """把 `describe_recognition_options` 的字典投影成 protobuf。"""

    options = pb.RecognitionOptions()
    options.pdf_upload_limits.CopyFrom(pb.PdfUploadLimits(**view["pdf_upload_limits"]))
    _binding(options.layout, view["layout"])
    for item in view["modes"]:
        mode = options.modes.add()
        mode.value = item["value"]
        mode.label = item["label"]
        mode.available = bool(item["available"])
        mode.shared = bool(item["shared"])
        _nullable(mode, "reason", item["reason"])
        _nullable(mode, "model_name", item["model_name"])
    _nullable(options, "default_mode", view["default_mode"])

    zjw = view["zjw_question"]
    options.zjw_question.pipeline_version = zjw["pipeline_version"]
    options.zjw_question.recognition_mode = zjw["recognition_mode"]
    options.zjw_question.available = bool(zjw["available"])
    options.zjw_question.cookie_available = bool(zjw["cookie_available"])
    _nullable(options.zjw_question, "reason", zjw["reason"])
    _nullable(options.zjw_question, "model_name", zjw["model_name"])
    options.zjw_question.recognition_strategy = zjw.get("recognition_strategy") or ""
    options.zjw_question.review_policy = zjw.get("review_policy") or ""
    options.zjw_question.review_mode = zjw.get("review_mode") or ""
    _nullable(options.zjw_question, "review_model_name", zjw.get("review_model_name"))

    region = view["mineru_region"]
    options.mineru_region.pipeline_version = region["pipeline_version"]
    options.mineru_region.recognition_mode = region["recognition_mode"]
    options.mineru_region.review_policy = region["review_policy"]
    options.mineru_region.enabled = bool(region["enabled"])
    options.mineru_region.configured = bool(region["configured"])
    options.mineru_region.available = bool(region["available"])
    _nullable(options.mineru_region, "reason", region["reason"])
    options.mineru_region.recognition_strategy = region.get("recognition_strategy") or ""
    options.mineru_region.review_mode = region.get("review_mode") or ""
    _nullable(options.mineru_region, "model_name", region.get("model_name"))
    _nullable(options.mineru_region, "review_model_name", region.get("review_model_name"))

    evaluation = view["recognition_evaluation"]
    options.recognition_evaluation.enabled = bool(evaluation["enabled"])
    options.recognition_evaluation.available = bool(evaluation["available"])
    _nullable(options.recognition_evaluation, "reason", evaluation["reason"])
    _nullable(options.recognition_evaluation, "a_model_name", evaluation["a_model_name"])
    _nullable(options.recognition_evaluation, "b_model_name", evaluation["b_model_name"])
    return options


async def get_recognition_options(db, *, identity, request):
    """按当前身份（Cookie 可用性依赖用户）返回识别选项。"""

    return recognition_options_to_wire(
        await describe_recognition_options(db, user_id=identity.user_id)
    )
