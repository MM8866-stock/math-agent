"""v5 显式图片语义的隔离库纵切：确认、重建、封存读取与 v4 冻结重放。

只覆盖持久化与封存边界（真实 Session、真实裁剪件、真实 bundle hash），纯协议
字段校验与字段组装由其它文件覆盖。外部 HTTP 全部是本地替身：MinerU 与模型网关
都不出网，字段组装阶段不得出现任何模型调用。

夹具里有一张真实配图块：v5 绑定必须经过 原始标签→有效块角色→草稿→封存→读取
这条链路，而不是只验证 marker 存在。
"""

from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

import pymupdf
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from app.config import settings
from app.models import CandidateStatus, File, ImportJob, ImportJobStatus, ProcessingArtifact, QuestionCandidate
from app.pipeline.mineru_client import MinerUResult
from app.services.imports.layout_config import (
    mineru_layout_config as mineru_layout_config_v6,
    mineru_layout_config_v4,
    mineru_layout_config_v5 as mineru_layout_config,
)
from app.services.imports.layout_text_semantics import LABEL_SCHEMA_VERSION_V6 as V6
from app.services.imports.mineru_reuse_labels import question_block_roles, read_label_context
from app.services.imports.question_source_bundle import (
    build_draft_bundle,
    compute_bundle_hash,
    load_confirmed_bundle,
)
from app.services.imports.recognition import locating_execution_error
from app.services.imports.region_review import confirm_regions, region_detail, save_regions
from app.services.imports.reuse_versions import BLOCK_FIELDS_VERSION, REUSE_POLICY
from app.services.imports.stages.extract import run_extracting_questions
from app.services.imports.stages.layout import run_locating_questions
from app.services.imports.stages.mineru import run_mineru
from app.utils.errors import BusinessError
from tests.conftest import TEST_DB_SYNC_URL
from tests.mineru_region_fixtures import (
    ADMIN,
    FakeMinerUClient,
    RecordingGateway,
    _blocks_from_label_input,
    _chat_body,
    _message_text,
    confirm_kwargs,
    install_gateway,
    manifest_payload,
    seed_region_job,
)
from tests.test_layout_text_bindings import TEXT, wire

MARKER = "llm-graphic-bindings-v1"
V5 = "question-block-labels-v5"
V4 = "question-block-labels-v4"


@pytest.fixture
def sessions(clean_business_tables):
    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    try:
        yield sessionmaker(engine, expire_on_commit=False)
    finally:
        engine.dispose()


def _figure_png(level: int = 120) -> bytes:
    pixmap = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 16, 10), 0)
    pixmap.clear_with(level)
    return pixmap.tobytes("png")


def figure_mineru_result(tmp_path: Path) -> MinerUResult:
    """一页两题 + 一个独立配图块；配图文件真实存在，供 MinerU 阶段校验。"""

    root = tmp_path / "mineru-figure"
    root.mkdir(parents=True)
    markdown = root / "full.md"
    markdown.write_text("# 试卷\n", encoding="utf-8")
    content_list = root / "content_list.json"
    content_list.write_text(
        json.dumps([{"page_idx": 0, "type": "image", "img_path": "images/fig1.png"}], ensure_ascii=False),
        encoding="utf-8",
    )
    (root / "images").mkdir()
    (root / "images" / "fig1.png").write_bytes(_figure_png())
    layout = {
        "_version_name": "3.4.4",
        "_backend": "hybrid",
        "pdf_info": [
            {
                "page_idx": 0,
                "page_size": [595, 842],
                "para_blocks": [
                    {"type": "text", "bbox": [60, 90, 280, 140],
                     "lines": [{"spans": [{"bbox": [60, 90, 280, 140], "content": "1. 已知集合 A", "type": "text"}]}]},
                    {"type": "image", "bbox": [60, 200, 260, 380],
                     "lines": [{"spans": [{"bbox": [60, 200, 260, 380], "image_path": "fig1.png", "type": "image"}]}]},
                    {"type": "text", "bbox": [60, 420, 280, 480],
                     "lines": [{"spans": [{"bbox": [60, 420, 280, 480], "content": "2. 求函数值", "type": "text"}]}]},
                ],
                "discarded_blocks": [],
                "preproc_blocks": [],
            }
        ],
    }
    (root / "layout.json").write_text(json.dumps(layout, ensure_ascii=False), encoding="utf-8")
    model = root / "model.json"
    model.write_text("[]", encoding="utf-8")
    return MinerUResult(
        batch_id="batch-figure-v5",
        request_id="request-figure-v5",
        markdown_path=markdown,
        content_list_path=content_list,
        asset_dir=root,
        raw_json_paths=(layout_json_path(root), model),
    )


def layout_json_path(root: Path) -> Path:
    return root / "layout.json"


class V5FigureGateway(RecordingGateway):
    """v5 回答：图块显式绑定为 q0001 的选项 A；文本块照常归题。"""

    async def chat(self, **kwargs):
        messages = kwargs.get("messages") or []
        instruction = _message_text(messages, "system")
        if V5 not in instruction:
            return await super().chat(**kwargs)
        self.label_calls += 1
        self.label_instructions.append(instruction)
        blocks = _blocks_from_label_input(_message_text(messages, "user"))
        figures = [block["id"] for block in blocks if block.get("kind") in {"figure", "table"}]
        texts = [block["id"] for block in blocks if block.get("kind") not in {"figure", "table"}]
        questions = [
            {
                "question_key": "q0001", "question_no": "1", "section_key": "s1",
                "blocks": {"question_start": [texts[0]], **({"figure": figures} if figures else {})},
                "graphic_bindings": [
                    {"block_id": block_id, "field": "option", "option_label": "A"} for block_id in figures
                ],
            },
            {"question_key": "q0002", "question_no": "2", "section_key": "s1",
             "blocks": {"question_start": [texts[1]]}, "graphic_bindings": []},
        ]
        return _chat_body({
            "schema_version": V5, "questions": questions,
            "shared_materials": [], "excluded": [], "unresolved": [],
        })


def _seed(session, tmp_path, monkeypatch, *, gateway, layout_config):
    """整卷 MinerU → 定位 → 暂停裁剪审核；返回任务。"""

    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    install_gateway(monkeypatch, gateway)
    monkeypatch.setattr(
        "app.services.imports.recognition_execution.get_model_http_gateway", lambda: gateway
    )
    seeded = seed_region_job(session, settings.STORAGE_ROOT)
    job = session.get(ImportJob, seeded["job_id"])
    inputs = dict(job.stage_inputs)
    inputs.pop("extract_binding", None)
    inputs.update(
        layout_config=layout_config,
        recognition_mode="mineru_llm",
        reuse_policy=REUSE_POLICY,
        reuse_extraction_version=BLOCK_FIELDS_VERSION,
        review_mode="manual",
        source_edition="teacher",
    )
    job.stage_inputs = inputs
    session.commit()
    run_mineru(session, job.id, client=FakeMinerUClient(figure_mineru_result(tmp_path)))
    run_locating_questions(session, job.id)
    session.refresh(job)
    return job


def _labels_artifact(session, job) -> dict:
    regions = job.stage_outputs["regions"]
    artifact = session.get(ProcessingArtifact, uuid.UUID(regions["label_artifact_id"]))
    return json.loads((settings.STORAGE_ROOT / _storage_key(session, artifact)).read_bytes())


def _storage_key(session, artifact) -> str:
    return session.get(File, artifact.file_id).storage_key


def _figure_roles(bundle: dict) -> list[dict]:
    return [row for row in bundle["block_roles"] if row["role"] in {"figure", "table"}]


def test_v5_figure_binding_survives_confirm_seal_read_and_revision(
    sessions, tmp_path, monkeypatch
):
    """v5 图绑定: 原始标签 → 有效块角色 → 草稿/封存 hash → 读取 → 修订重建都保留。"""

    with sessions() as session:
        job = _seed(
            session, tmp_path, monkeypatch,
            gateway=V5FigureGateway(), layout_config=mineru_layout_config(),
        )
        assert job.status is ImportJobStatus.awaiting_region_review, job.error_detail
        assert locating_execution_error(job.stage_inputs) is None
        regions = job.stage_outputs["regions"]
        assert regions["layout_config"]["label_schema_version"] == V5
        raw = _labels_artifact(session, job)
        assert raw["schema_version"] == V5
        figure_block = next(
            key for key, row in raw["labels"].items() if row["role"] == "figure"
        )
        assert raw["labels"][figure_block]["graphic_field"] == "option"
        assert raw["labels"][figure_block]["option_label"] == "A"
        assert {
            block["block_id"]
            for owner in raw["payload"]["questions"]
            for block in owner["graphic_bindings"]
            if block["block_id"] == figure_block
        } == {figure_block}

        detail = region_detail(session, job.id, ADMIN)
        assert detail["hard_errors"] == [], detail["hard_errors"]
        draft = regions["draft_bundles"]["q0001"]
        assert draft["graphic_semantics_version"] == MARKER
        rows = _figure_roles(draft)
        assert [(row["block_id"], row["graphic_field"], row["option_label"]) for row in rows] == [
            (figure_block, "option", "A")
        ]
        assert compute_bundle_hash(draft) == draft["bundle_hash"]

        # 先做一次无几何改动的保存：revision 前进，marker/绑定角色在草稿里不丢。
        saved = save_regions(session, job.id, detail["revision"], manifest_payload(detail), ADMIN)
        assert saved["revision"] == detail["revision"] + 1
        session.refresh(job)
        rebuilt = job.stage_outputs["regions"]["draft_bundles"]["q0001"]
        assert rebuilt["region_revision"] == saved["revision"]
        assert rebuilt["graphic_semantics_version"] == MARKER
        assert _figure_roles(rebuilt) == rows
        assert compute_bundle_hash(rebuilt) == rebuilt["bundle_hash"]

        confirm_regions(session, job.id, saved["revision"], [], ADMIN, **confirm_kwargs(saved))
        session.refresh(job)
        bundle = load_confirmed_bundle(session, job, "q0001")
        assert bundle["graphic_semantics_version"] == MARKER
        assert bundle["block_role_version"] == BLOCK_FIELDS_VERSION
        assert compute_bundle_hash(bundle) == bundle["bundle_hash"]
        assert _figure_roles(bundle) == rows
        # verified 标签回读仍带 v5 版本与绑定。
        context = read_label_context(session, job, job.stage_outputs["regions"])
        assert {row["label_schema_version"] for row in context["labels"].values()} == {V5}

        # marker 与绑定字段都进入摘要：改标签或去掉 marker 都会改变/拒绝摘要。
        relabelled = json.loads(json.dumps(bundle))
        _figure_roles(relabelled)[0]["option_label"] = "B"
        assert compute_bundle_hash(relabelled) != bundle["bundle_hash"]
        stripped = json.loads(json.dumps(bundle))
        stripped.pop("graphic_semantics_version")
        with pytest.raises(BusinessError):
            compute_bundle_hash(stripped)



def test_frozen_v4_confirmation_keeps_the_original_hash_projection(sessions, tmp_path, monkeypatch):
    """冻结 v4 任务：执行、确认与封存读取都不新增 marker/字段，旧摘要投影不变。"""

    with sessions() as session:
        job = _seed(
            session, tmp_path, monkeypatch,
            gateway=RecordingGateway(), layout_config=mineru_layout_config_v4(),
        )
        assert job.status is ImportJobStatus.awaiting_region_review, job.error_detail
        regions = job.stage_outputs["regions"]
        assert regions["layout_config"]["label_schema_version"] == V4
        raw = _labels_artifact(session, job)
        assert raw["schema_version"] == V4
        assert set(raw["payload"]) == {
            "schema_version", "questions", "shared_materials", "excluded", "unresolved"
        }
        assert all("graphic_bindings" not in owner for owner in raw["payload"]["questions"])
        # 旧 verified 标签不加任何新键（不是补 None）。
        assert all("label_schema_version" not in row for row in raw["labels"].values())
        assert all(
            "graphic_field" not in row and "option_label" not in row
            for row in raw["labels"].values()
        )

        detail = region_detail(session, job.id, ADMIN)
        draft = regions["draft_bundles"]["q0001"]
        assert "graphic_semantics_version" not in draft
        assert all("graphic_field" not in row and "option_label" not in row for row in draft["block_roles"])
        assert compute_bundle_hash(draft) == draft["bundle_hash"]
        confirm_regions(session, job.id, detail["revision"], [], ADMIN, **confirm_kwargs(detail))
        session.refresh(job)
        sealed = load_confirmed_bundle(session, job, "q0001")
        assert "graphic_semantics_version" not in sealed
        assert sealed["block_roles"] == draft["block_roles"]
        assert compute_bundle_hash(sealed) == sealed["bundle_hash"] == draft["bundle_hash"]

        # 旧材料不能事后挂上新语义：无字段时也不补 marker，旧 hash 投影保持不变。
        assert compute_bundle_hash({**draft, "bundle_hash": draft["bundle_hash"]}) == draft["bundle_hash"]


def test_v5_sealed_contract_rejects_unknown_marker_and_missing_bindings(
    sessions, tmp_path, monkeypatch
):
    """封存 fail-closed：未知 marker、图角色缺 graphic_field 都拒绝，不降级旧语义。"""

    with sessions() as session:
        job = _seed(
            session, tmp_path, monkeypatch,
            gateway=V5FigureGateway(), layout_config=mineru_layout_config(),
        )
        detail = region_detail(session, job.id, ADMIN)
        confirm_regions(session, job.id, detail["revision"], [], ADMIN, **confirm_kwargs(detail))
        session.refresh(job)
        bundle = load_confirmed_bundle(session, job, "q0001")
        assert _figure_roles(bundle), "v5 封存必须带图绑定"

        for marker in ("llm-graphic-bindings-v2", None):
            with pytest.raises(BusinessError):
                compute_bundle_hash({**bundle, "graphic_semantics_version": marker})

        missing = {
            **bundle,
            "block_roles": [
                {key: value for key, value in row.items() if key != "graphic_field"}
                if row["role"] in {"figure", "table"} else row
                for row in bundle["block_roles"]
            ],
        }
        with pytest.raises(BusinessError):
            compute_bundle_hash(missing)

        # 封存角色与 verified 上下文一致：篡改其一都不能通过重建。
        context = read_label_context(session, job, job.stage_outputs["regions"])
        question = next(
            row for row in context["manifest"]["questions"] if row["question_key"] == "q0001"
        )
        expected = question_block_roles(question, bundle["parts"], context["labels"], context["manifest"])
        assert bundle["block_roles"] == expected
        with pytest.raises(BusinessError):
            build_draft_bundle(**_draft_kwargs({**bundle, "graphic_semantics_version": None}, bundle))


def _draft_kwargs(bundle: dict, original: dict) -> dict:
    keys = (
        "question_key", "question_no", "region_revision", "source_sha256", "mineru_artifact_hash",
        "parts", "crop_pdf_artifact_id", "crop_pdf_sha256", "crop_profile", "crop_dpi", "source_order",
        "render_parameters", "shared_material_refs", "figure_assets", "problems", "answer_state",
        "solution_state", "block_roles",
    )
    return {
        **{key: original[key] for key in keys if key in original},
        "graphic_semantics_version": bundle.get("graphic_semantics_version"),
    }


class V6Gateway(RecordingGateway):
    """v6 定位网关替身：返回包含文本段与图片绑定的结构化标签。"""

    async def chat(self, **kwargs):
        messages = kwargs["messages"]
        assert V6 in _message_text(messages, "system")
        self.label_calls += 1
        blocks = _blocks_from_label_input(_message_text(messages, "user"))
        starts = [b for b in blocks if b["binding_text"].startswith(("1.", "2."))]
        mixed = next(b for b in blocks if b["binding_text"] == TEXT)
        figures = [b for b in blocks if b["kind"] == "figure"]
        questions = []
        for index, start in enumerate(starts, 1):
            owner = {
                "question_key": f"q{index:04}",
                "question_no": str(index),
                "section_key": "s1",
                "shared_material_keys": [],
                "blocks": {"question_start": [start["id"]]},
                "graphic_bindings": [],
                "text_bindings": [
                    {
                        "block_id": start["id"],
                        "segments": [
                            {"field": "stem", "source_text": start["binding_text"]}
                        ],
                    }
                ],
            }
            if index == 1:
                owner["blocks"].update(
                    option=[mixed["id"]], figure=[b["id"] for b in figures]
                )
                owner["graphic_bindings"] = [
                    {"block_id": b["id"], "field": "option", "option_label": "A"}
                    for b in figures
                ]
                owner["text_bindings"].append(
                    {
                        "block_id": mixed["id"],
                        "segments": wire()[1]["questions"][0]["text_bindings"][1][
                            "segments"
                        ],
                    }
                )
            questions.append(owner)
        return _chat_body(
            {
                "schema_version": V6,
                "questions": questions,
                "shared_materials": [],
                "excluded": [],
                "unresolved": [],
            }
        )


def test_confirm_save_seal_and_extract_keep_text_and_graphics(
    sessions, tmp_path, monkeypatch
):
    """隔离测试库：v6 定位原文 → 人工确认 → 封存 → 原始 span 复用 → 候选。"""
    original = figure_mineru_result

    def result(path):
        data = original(path)
        layout_path = path / "mineru-figure" / "layout.json"
        layout = json.loads(layout_path.read_text())
        layout["pdf_info"][0]["para_blocks"].insert(
            1,
            {
                "type": "text",
                "bbox": [60, 150, 500, 190],
                "lines": [
                    {
                        "spans": [
                            {
                                "bbox": [60, 150, 500, 190],
                                "content": TEXT,
                                "type": "text",
                            }
                        ]
                    }
                ],
            },
        )
        layout_path.write_text(json.dumps(layout, ensure_ascii=False))
        return data

    monkeypatch.setattr(sys.modules[__name__], "figure_mineru_result", result)
    gateway = V6Gateway()
    with sessions() as session:
        job = _seed(
            session,
            tmp_path,
            monkeypatch,
            gateway=gateway,
            layout_config=mineru_layout_config_v6(),
        )
        assert job.status == ImportJobStatus.awaiting_region_review, job.error_detail
        detail = region_detail(session, job.id, ADMIN)
        assert not detail["hard_errors"]
        saved = save_regions(
            session, job.id, detail["revision"], manifest_payload(detail), ADMIN
        )
        confirm_regions(
            session, job.id, saved["revision"], [], ADMIN, **confirm_kwargs(saved)
        )
        session.refresh(job)
        bundle = load_confirmed_bundle(session, job, "q0001")
        assert compute_bundle_hash(bundle) == bundle["bundle_hash"]
        assert any(
            r.get("text_segments") and len(r["text_segments"]) == 5
            for r in bundle["block_roles"]
        )
        context = read_label_context(session, job, job.stage_outputs["regions"])
        assert {r["label_schema_version"] for r in context["labels"].values()} == {V6}
        run_extracting_questions(session, job.id)
        candidates = list(
            session.scalars(
                select(QuestionCandidate)
                .where(
                    QuestionCandidate.import_job_id == job.id,
                    QuestionCandidate.status != CandidateStatus.superseded,
                )
                .order_by(QuestionCandidate.source_order)
            )
        )
        assert len(candidates) == 2
        candidate = candidates[0]
        assert candidate.stem_text.endswith("其中正确的命题个数是（）．")
        options = candidate.options_json
        if isinstance(options, dict):
            options = options["options"]
        assert options == [{"label": x, "text": f"{i}个"} for i, x in enumerate("ABCD")]
        assert (
            candidate.split_evidence["assembly"]["text_semantics_version"]
            == "llm-text-bindings-v1"
        )
        assert candidate.split_evidence["assembly"]["model_calls"] == 0
        assert any(f.get("option_label") == "A" for f in candidate.figures)
        assert not {
            "option_labels_incomplete",
            "option_prefix_unresolved",
            "text_binding_unresolved",
        } & set(candidate.split_evidence["problems"])
        assert gateway.label_calls == 1
