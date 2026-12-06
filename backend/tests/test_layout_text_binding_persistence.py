"""隔离测试库：v6 定位原文 → 人工确认 → 封存 → 原始 span 复用 → 候选。"""

import json

from sqlalchemy import select

from app.models import CandidateStatus, ImportJobStatus, QuestionCandidate
from app.services.imports.layout_config import mineru_layout_config
from app.services.imports.layout_text_semantics import LABEL_SCHEMA_VERSION_V6 as V6
from app.services.imports.mineru_reuse_labels import read_label_context
from app.services.imports.question_source_bundle import (
    compute_bundle_hash,
    load_confirmed_bundle,
)
from app.services.imports.region_review import (
    confirm_regions,
    region_detail,
    save_regions,
)
from app.services.imports.stages.extract import run_extracting_questions
from tests.mineru_region_fixtures import (
    ADMIN,
    RecordingGateway,
    _blocks_from_label_input,
    _chat_body,
    _message_text,
    confirm_kwargs,
    manifest_payload,
)
from tests import test_upstream_graphic_persistence as upstream
from tests.test_upstream_graphic_persistence import sessions as _sessions_fixture
from tests.test_layout_text_bindings import TEXT, wire


sessions = _sessions_fixture


class V6Gateway(RecordingGateway):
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
    original = upstream.figure_mineru_result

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

    monkeypatch.setattr(upstream, "figure_mineru_result", result)
    gateway = V6Gateway()
    with sessions() as session:
        job = upstream._seed(
            session,
            tmp_path,
            monkeypatch,
            gateway=gateway,
            layout_config=mineru_layout_config(),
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
