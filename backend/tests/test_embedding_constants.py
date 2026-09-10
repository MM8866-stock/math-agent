"""Embedding contract consumers share one canonical model specification."""

import subprocess
import sys
import textwrap
from pathlib import Path


BACKEND_ROOT = Path(__file__).resolve().parents[1]


def test_embedding_consumers_follow_the_canonical_constants():
    script = textwrap.dedent(
        """
        import asyncio
        import uuid

        from sqlalchemy.dialects import postgresql

        from app.clients import embedding_constants

        embedding_constants.EMBEDDING_MODEL = "test/embedding-model"
        embedding_constants.EMBEDDING_DIMENSION = 7
        embedding_constants.QUESTION_EMBEDDING_PURPOSE = "test_embedding_purpose"

        from app.clients.embedding import (
            EmbeddingClient,
            EmbeddingClientConfig,
            EmbeddingError,
        )
        from app.models.question_embedding import QuestionEmbedding
        from app.models.model_purpose_control import ModelPurposeMode
        from app.schemas.settings import (
            QuestionEmbeddingDraftCreate,
            QuestionEmbeddingParameters,
        )
        from app.services.settings.model_bindings import list_model_bindings

        parameters = QuestionEmbeddingParameters(dimension=7)
        assert parameters.dimension == 7
        draft = QuestionEmbeddingDraftCreate(
            provider_id=uuid.UUID(int=0),
            model_name="test/embedding-model",
        )
        assert draft.model_name == "test/embedding-model"

        client = EmbeddingClient(
            config=EmbeddingClientConfig(
                api_url="https://example.test/v1",
                api_key="test-key",
                max_input_tokens=100,
                batch_token_budget=100,
                model_name="wrong-model",
            ),
            gateway=None,
        )
        try:
            asyncio.run(client.embed(["test input"]))
        except EmbeddingError as error:
            assert str(error) == "embedding model must be test/embedding-model"
        else:
            raise AssertionError("invalid embedding model was accepted")

        table = QuestionEmbedding.__table__
        assert table.c.embedding.type.dim == 7
        constraint = next(
            item
            for item in table.constraints
            if item.name == "ck_question_embeddings_dimension_7"
        )
        assert str(constraint.sqltext) == "embedding_dimension = 7"

        class ScalarsResult:
            def all(self):
                return []

        class RecordingSession:
            statement = None
            purpose_control = type(
                "PurposeControl",
                (),
                {"mode": ModelPurposeMode.legacy.value, "generation": 0},
            )()

            async def get(self, model, identity, **kwargs):
                assert identity == "test_embedding_purpose"
                assert kwargs == {"populate_existing": True}
                return self.purpose_control

            async def scalars(self, statement):
                self.statement = statement
                return ScalarsResult()

        session = RecordingSession()
        response = asyncio.run(list_model_bindings(session))
        assert response[0].purpose == "test_embedding_purpose"
        query = str(
            session.statement.compile(
                dialect=postgresql.dialect(),
                compile_kwargs={"literal_binds": True},
            )
        )
        assert "test_embedding_purpose" in query
        """
    )

    completed = subprocess.run(
        [sys.executable, "-c", script],
        cwd=BACKEND_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
