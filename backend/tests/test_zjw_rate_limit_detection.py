"""组卷网解析风控图即时熔断、批准门禁、补解析配置边界与原题零改动防线的纯单测。"""

from __future__ import annotations

import hashlib
from types import SimpleNamespace
from urllib.parse import parse_qs

import fitz
import httpx
import pytest
from pydantic import ValidationError

from app.schemas.settings import ZjwSolutionBackfillConfigPatch
from app.services.imports.ai_review import _guard_backfill_decision
from app.services.imports.ai_review_contract import Decision
from app.services.imports.recognition import PIPELINE_ZJW_QUESTION
from app.services.questions.source_review import approval_blockers
from app.services.zjw import question_llm as pipeline
from app.services.zjw import restrictions, source_gate
from app.services.zjw.question_fetch import QuestionFetcher, ZjwQuestionFetchError
from app.services.zjw.question_ready import ReadySourceWindow

URL = "https://zujuan.xkw.com/11p123.html"
DETAIL = "https://zujuan.xkw.com/11q456.html"
DETAIL_2 = "https://zujuan.xkw.com/11q789.html"


@pytest.fixture(autouse=True)
def _isolate_zjw_source_gate(monkeypatch, tmp_path):
    """确保 --noconftest 运行时同样隔离 zjw source_gate，不污染工作树存储目录。"""
    monkeypatch.setattr(source_gate, "_root", lambda: tmp_path / "zjw_source_gate")


def _png(width: int = 40, height: int = 40, *, rect_fill: tuple[float, float, float] | None = None) -> bytes:
    """生成最小合法 PNG 字节，可选着色以区分不同图片摘要。"""
    doc = fitz.open()
    page = doc.new_page(width=width, height=height)
    if rect_fill is not None:
        page.draw_rect(fitz.Rect(0, 0, width, height), color=rect_fill, fill=rect_fill)
    data = page.get_pixmap().tobytes("png")
    doc.close()
    return data


class _FakeResolver:
    """DNS 解析器替身：完全避免外网查询。"""

    async def resolve(self, host, port=443):
        del host, port
        return ["93.184.216.34"]


def test_known_rate_limit_digests_and_helper(monkeypatch):
    """已知风控摘要包含两条已实测哈希，命中时准确拦截，普通图片放行。"""
    assert restrictions.KNOWN_RATE_LIMIT_ANSWER_IMAGE_SHA256 == frozenset({
        "c9f5c329f2c255dc61aeb210d2a98ce5ba829fff8a3309290e6fedd0808b085a",
        "7a6fb9656eb41f0c7f29addefe103cd2e01136a9c33c477c193a85e48c1dde29",
    })
    assert restrictions.is_rate_limited_answer_image(b"") is False
    assert restrictions.is_rate_limited_answer_image("not-bytes") is False  # type: ignore[arg-type]

    bogus_png = _png(60, 20, rect_fill=(1.0, 0.0, 0.0))
    normal_png = _png(40, 40, rect_fill=(0.0, 0.0, 1.0))
    monkeypatch.setattr(
        restrictions,
        "KNOWN_RATE_LIMIT_ANSWER_IMAGE_SHA256",
        frozenset({hashlib.sha256(bogus_png).hexdigest()}),
    )

    assert restrictions.is_rate_limited_answer_image(bogus_png) is True
    assert restrictions.is_rate_limited_answer_image(normal_png) is False


@pytest.mark.parametrize("prefetch", [False, True])
def test_question_fetcher_aborts_on_rate_limit_image_and_skips_cache(monkeypatch, prefetch):
    """单题抓取与预取遇到风控拦截图时均立即以 rate_limited 失败，且不写入答案缓存。"""
    bogus_png = _png(120, 24, rect_fill=(0.9, 0.1, 0.1))
    monkeypatch.setattr(
        restrictions,
        "KNOWN_RATE_LIMIT_ANSWER_IMAGE_SHA256",
        frozenset({hashlib.sha256(bogus_png).hexdigest()}),
    )

    answer_requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("check_ques_parse"):
            parsed = parse_qs(request.content.decode())
            qid = parsed["quesId"][0]
            return httpx.Response(200, json={"key": f"key-{qid}"})
        if request.url.path == "/zujuan-api/base":
            return httpx.Response(
                200,
                text='window.answerAndParse="https://imzujuan.xkw.com/answer";',
                headers={"content-type": "text/javascript"},
            )
        answer_requests.append(request.url.path)
        return httpx.Response(200, content=bogus_png, headers={"content-type": "image/png"})

    fetcher = QuestionFetcher(transport=httpx.MockTransport(handler), resolver=_FakeResolver())
    fetcher.page_cookie = "challenge=ok"
    cookie = "user_token=fake-token; bankId=11"

    # 两条路径都从独立的未暂停环境开始，首次命中风控后所有后续请求都应被拦下。
    with pytest.raises(ZjwQuestionFetchError) as exc_info:
        if prefetch:
            fetcher.prefetch_answers([DETAIL, DETAIL_2], cookie)
        else:
            fetcher.fetch_answer(DETAIL, "", cookie)
    assert exc_info.value.code == "rate_limited"
    assert exc_info.value.request_kind == "image"
    assert exc_info.value.http_status == 200
    assert DETAIL not in fetcher._answer_cache
    assert source_gate.paused() is True

    # source_gate 熔断后，后续预取必须直接以 source_restricted 拦截且不再发起网络请求。
    answer_requests.clear()
    with pytest.raises(ZjwQuestionFetchError) as gated_exc:
        fetcher.prefetch_answers([DETAIL, DETAIL_2], cookie)
    assert gated_exc.value.code == "source_restricted"
    assert answer_requests == []

    # 人工恢复来源闸门后，预取遇到风控图同样立即以 rate_limited 失败且不写缓存。
    assert source_gate.resume() is True
    assert source_gate.paused() is False
    answer_requests.clear()
    with pytest.raises(ZjwQuestionFetchError) as prefetch_exc:
        fetcher.prefetch_answers([DETAIL, DETAIL_2], cookie)
    assert prefetch_exc.value.code == "rate_limited"
    assert source_gate.paused() is True
    assert DETAIL not in fetcher._answer_cache
    assert DETAIL_2 not in fetcher._answer_cache


def test_ready_source_window_and_ready_failure_preserve_rate_limited(monkeypatch):
    """并发就绪窗口在任一答案图触发风控时立刻记录 first_restriction 并映射为不可重试的 ZJW_RATE_LIMITED。"""
    bogus_png = _png(100, 20, rect_fill=(0.5, 0.5, 0.0))
    stem_png = _png(40, 40)
    monkeypatch.setattr(
        restrictions,
        "KNOWN_RATE_LIMIT_ANSWER_IMAGE_SHA256",
        frozenset({hashlib.sha256(bogus_png).hexdigest()}),
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("check_ques_parse"):
            return httpx.Response(200, json={"key": "fake-key"})
        if request.url.path == "/zujuan-api/base":
            return httpx.Response(
                200,
                text='window.answerAndParse="https://imzujuan.xkw.com/answer";',
                headers={"content-type": "text/javascript"},
            )
        if request.url.host == "imzujuan.xkw.com":
            return httpx.Response(200, content=bogus_png, headers={"content-type": "image/png"})
        return httpx.Response(200, content=stem_png, headers={"content-type": "image/png"})

    fetcher = QuestionFetcher(transport=httpx.MockTransport(handler), resolver=_FakeResolver())
    fetcher.page_cookie = "challenge=ok"
    window = ReadySourceWindow(
        fetcher,
        "user_token=fake-token; bankId=11",
        [({"question_key": "q0001", "source_order": 1, "detail_url": DETAIL}, [])],
    )
    try:
        with pytest.raises(ZjwQuestionFetchError) as exc_info:
            for _ in range(5):
                window.poll(1)
        assert exc_info.value.code == "rate_limited"
        assert window.first_restriction is not None
        assert window.first_restriction.code == "rate_limited"
        assert window.restricted.is_set() is True

        mapped = pipeline._ready_failure(exc_info.value)
        assert mapped.code == "ZJW_RATE_LIMITED"
        assert mapped.retryable is False
    finally:
        window.close()


def test_approval_blockers_block_rate_limited_or_empty_annotated_but_allow_student():
    """带解析组卷网题目若命中风控图摘要或解析全空必须禁放行；学生版原题不误拦。"""
    annotated_rate_limited = SimpleNamespace(
        stem_text="已知 $x>0$，求最小值。",
        options_json=None,
        question_type="subjective",
        answer_text="",
        analysis_text="",
        solution_text="",
        key_point_text="",
        figures=[],
        split_evidence={
            "pipeline_version": PIPELINE_ZJW_QUESTION,
            "answer_state": "selected",
            "problems": [],
            "materials": {
                "image_sha256": [
                    "11" * 32,
                    "c9f5c329f2c255dc61aeb210d2a98ce5ba829fff8a3309290e6fedd0808b085a",
                ],
                "solution_image_sha256": "c9f5c329f2c255dc61aeb210d2a98ce5ba829fff8a3309290e6fedd0808b085a",
            },
        },
    )
    blockers = approval_blockers(annotated_rate_limited)
    assert "zjw_answer_rate_limited" in blockers
    assert "missing_annotated_solution" in blockers

    annotated_empty = SimpleNamespace(
        stem_text="已知 $x>0$，求最小值。",
        options_json=None,
        question_type="subjective",
        answer_text="   ",
        analysis_text=None,
        solution_text=None,
        key_point_text="",
        figures=[{"role": "stem", "artifact_id": "art-stem"}],
        split_evidence={
            "pipeline_version": PIPELINE_ZJW_QUESTION,
            "answer_state": "selected",
            "problems": [],
            "materials": {"image_sha256": ["ab" * 32]},
        },
    )
    assert approval_blockers(annotated_empty) == ["missing_annotated_solution"]

    annotated_with_solution_figure = SimpleNamespace(
        stem_text="已知图像如下。",
        options_json=None,
        question_type="subjective",
        answer_text="",
        analysis_text="",
        solution_text="",
        key_point_text="",
        figures=[{"role": "solution", "artifact_id": "art-sol"}],
        split_evidence={
            "pipeline_version": PIPELINE_ZJW_QUESTION,
            "answer_state": "selected",
            "problems": [],
            "materials": {"image_sha256": ["ab" * 32]},
        },
    )
    assert approval_blockers(annotated_with_solution_figure) == []

    student_candidate = SimpleNamespace(
        stem_text="已知 $x>0$，求最小值。",
        options_json=None,
        question_type="subjective",
        answer_text=None,
        analysis_text=None,
        solution_text=None,
        key_point_text=None,
        figures=[{"role": "stem", "artifact_id": "art-stem"}],
        split_evidence={
            "pipeline_version": PIPELINE_ZJW_QUESTION,
            "answer_state": "not_selected",
            "problems": [],
            "materials": {"image_sha256": ["ab" * 32]},
        },
    )
    assert approval_blockers(student_candidate) == []


def test_backfill_config_patch_validation():
    """慢补配置校验严格限制 daily_limit 最高 1000 题，且至少提供一个待改字段。"""
    ok_full = ZjwSolutionBackfillConfigPatch(
        enabled=True,
        daily_limit=1000,
        min_interval_seconds=25,
        max_interval_seconds=45,
        cooldown_hours=24,
    )
    assert ok_full.daily_limit == 1000
    assert ZjwSolutionBackfillConfigPatch(daily_limit=1).daily_limit == 1
    assert ZjwSolutionBackfillConfigPatch(enabled=False).enabled is False

    with pytest.raises(ValidationError):
        ZjwSolutionBackfillConfigPatch(daily_limit=0)
    with pytest.raises(ValidationError):
        ZjwSolutionBackfillConfigPatch(daily_limit=1001)
    with pytest.raises(ValidationError):
        ZjwSolutionBackfillConfigPatch(min_interval_seconds=60, max_interval_seconds=30)
    with pytest.raises(ValidationError):
        ZjwSolutionBackfillConfigPatch()


def test_guard_backfill_decision_blocks_stem_and_stem_figure_mutations():
    """补解析审核严禁改写原题干、选项、题型和非解析配图；仅允许补正解析内容与解析图。"""
    stem_fig = {"role": "stem", "artifact_id": "art-stem-1", "url": "/uploads/stem-1.png"}
    sol_fig_old = {"role": "solution", "artifact_id": "art-sol-0", "url": "/uploads/sol-0.png"}
    sol_fig_new = {"role": "solution", "artifact_id": "art-sol-1", "url": "/uploads/sol-1.png"}
    cand = SimpleNamespace(figures=[stem_fig, sol_fig_old])

    stem_mutation = Decision(
        status="passed",
        checks={},
        issues=[],
        additions={},
        corrections={"stem_text": "被模型擅自修改的题干", "answer_text": "A"},
    )
    guarded_stem = _guard_backfill_decision(cand, stem_mutation)
    assert guarded_stem.status == "needs_review"
    assert "stem_text" not in guarded_stem.corrections
    assert guarded_stem.corrections["answer_text"] == "A"
    assert any(item.get("code") == "backfill_stem_mutation_blocked" for item in guarded_stem.issues)

    fig_mutation = Decision(
        status="passed",
        checks={},
        issues=[],
        additions={},
        corrections={
            "figures": [{"role": "stem", "artifact_id": "art-stem-mutated", "url": "/uploads/x.png"}, sol_fig_new],
            "solution_text": "完整解析",
        },
    )
    guarded_fig = _guard_backfill_decision(cand, fig_mutation)
    assert guarded_fig.status == "needs_review"
    assert "figures" not in guarded_fig.corrections
    assert guarded_fig.corrections["solution_text"] == "完整解析"
    assert any(item.get("code") == "backfill_stem_mutation_blocked" for item in guarded_fig.issues)

    allowed_solution_edit = Decision(
        status="passed",
        checks={},
        issues=[],
        additions={},
        corrections={
            "answer_text": "$\\frac{1}{2}$",
            "analysis_text": "分析思路",
            "solution_text": "详细解答",
            "key_point_text": "核心点睛",
            "figures": [stem_fig, sol_fig_new],
        },
    )
    passed = _guard_backfill_decision(cand, allowed_solution_edit)
    assert passed.status == "passed"
    assert passed.corrections["solution_text"] == "详细解答"
    assert passed.issues == []
