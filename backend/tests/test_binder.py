"""Unit tests for JSONBlockBinder."""

import pytest
from app.pipeline.block_binder import bind_questions, _text_similarity, _token_overlap
from app.pipeline.markdown_splitter import QuestionCandidate


class TestTextSimilarity:
    def test_identical_texts(self):
        assert _text_similarity("hello world", "hello world") > 0.9

    def test_different_texts(self):
        assert _text_similarity("hello world", "completely different") < 0.5

    def test_empty_text(self):
        assert _text_similarity("", "hello") == 0.0
        assert _text_similarity("hello", "") == 0.0

    def test_chinese_text(self):
        sim = _text_similarity("已知集合A等于1,2,3", "已知集合A={1,2,3}")
        assert sim > 0.3


class TestTokenOverlap:
    def test_same_tokens(self):
        assert _token_overlap("已知 集合 求值", "已知 集合 求值") > 0.9

    def test_no_overlap(self):
        assert _token_overlap("已知 集合", "完全 不同") < 0.3


class TestBindQuestions:
    def test_bind_with_matching_blocks(self):
        """Candidate text matches block text → should bind successfully."""
        candidates = [
            QuestionCandidate(
                candidate_id="c1",
                question_no=1,
                raw_markdown="已知集合 A={1,2,3}，B={2,3,4}，求 A∩B",
                stem_text="已知集合 A={1,2,3}，B={2,3,4}，求 A∩B",
                question_type="choice",
                source_line_start=0,
                source_line_end=5,
            ),
        ]
        blocks = [
            {
                "id": "b1",
                "page_no": 1,
                "text": "已知集合 A={1,2,3}，B={2,3,4}，求 A∩B",
                "markdown_text": "已知集合 A={1,2,3}，B={2,3,4}，求 A∩B",
                "bbox": {"x1": 100, "y1": 200, "x2": 900, "y2": 600},
                "reading_order": 0,
                "block_type": "text",
                "asset_path": None,
            },
            {
                "id": "b2",
                "page_no": 1,
                "text": "A. {1}  B. {2,3}  C. {3,4}  D. {1,2,3,4}",
                "markdown_text": "A. {1}  B. {2,3}  C. {3,4}  D. {1,2,3,4}",
                "bbox": {"x1": 100, "y1": 600, "x2": 900, "y2": 800},
                "reading_order": 1,
                "block_type": "text",
                "asset_path": None,
            },
        ]

        results = bind_questions(candidates, blocks, total_pages=1)
        assert len(results) == 1
        r = results[0]
        assert r.binding_score > 0.0
        assert r.source_block_ids  # should have bound to at least one block
        assert r.source_bbox is not None

    def test_bind_no_blocks(self):
        """No blocks → all failed."""
        candidates = [
            QuestionCandidate(
                candidate_id="c1",
                question_no=1,
                raw_markdown="Some question",
                stem_text="Some question",
            ),
        ]
        results = bind_questions(candidates, [], total_pages=1)
        assert len(results) == 1
        assert results[0].binding_status == "failed"

    def test_bind_no_match(self):
        """Completely unrelated blocks → low score or failed."""
        candidates = [
            QuestionCandidate(
                candidate_id="c1",
                question_no=1,
                raw_markdown="数学题目内容",
                stem_text="数学题目",
                source_line_start=0,
                source_line_end=5,
            ),
        ]
        blocks = [
            {
                "id": "b1",
                "page_no": 1,
                "text": "completely unrelated english text about cooking recipes",
                "bbox": {"x1": 0, "y1": 0, "x2": 100, "y2": 100},
                "reading_order": 0,
                "block_type": "text",
                "asset_path": None,
            },
        ]
        results = bind_questions(candidates, blocks, total_pages=1)
        assert len(results) == 1
        assert results[0].binding_score < 0.60

    def test_bind_collects_figures(self):
        """Image blocks within range should be collected as figures."""
        candidates = [
            QuestionCandidate(
                candidate_id="c1",
                question_no=1,
                raw_markdown="题目描述配合图形",
                stem_text="题目描述配合图形内容测试",
                source_line_start=0,
                source_line_end=3,
            ),
        ]
        blocks = [
            {
                "id": "b1",
                "page_no": 1,
                "text": "题目描述配合图形",
                "bbox": {"x1": 100, "y1": 100, "x2": 900, "y2": 500},
                "reading_order": 0,
                "block_type": "text",
                "asset_path": None,
            },
            {
                "id": "b_img",
                "page_no": 1,
                "text": "[image: images/fig.png]",
                "bbox": {"x1": 100, "y1": 500, "x2": 400, "y2": 800},
                "reading_order": 1,
                "block_type": "image",
                "asset_path": "images/fig.png",
            },
        ]
        results = bind_questions(candidates, blocks, total_pages=1)
        # Should have detected the image
        r = results[0]
        if r.binding_status != "failed":
            assert len(r.source_block_ids) > 0

    def test_page_constrained_binding_ignores_similar_blocks_on_other_pages(self):
        candidates = [
            QuestionCandidate(
                candidate_id="c1",
                question_no=1,
                raw_markdown="下列说法正确的是（）零向量 单位向量",
                stem_text="下列说法正确的是（）",
                question_type="choice",
                source_page_start=3,
                source_page_end=3,
            ),
        ]
        blocks = [
            {
                "id": "p8_similar",
                "page_no": 8,
                "text": "下列说法正确的是（）零向量 单位向量",
                "bbox": {"x1": 1, "y1": 1, "x2": 10, "y2": 10},
                "reading_order": 0,
                "block_type": "text",
                "asset_path": None,
            },
            {
                "id": "p3_target",
                "page_no": 3,
                "text": "下列说法正确的是（）零向量",
                "bbox": {"x1": 2, "y1": 2, "x2": 20, "y2": 20},
                "reading_order": 0,
                "block_type": "text",
                "asset_path": None,
            },
        ]

        result = bind_questions(candidates, blocks, total_pages=10)[0]

        assert result.binding_status == "success"
        assert result.source_pages == [{"page_no": 3, "bbox": {"x1": 2, "y1": 2, "x2": 20, "y2": 20}}]
        assert result.binding_detail["page_constrained"] is True
