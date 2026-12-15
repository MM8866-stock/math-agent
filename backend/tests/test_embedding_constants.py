"""Embedding contract consumers share one canonical model specification."""

import subprocess
import sys
import textwrap
from pathlib import Path


BACKEND_ROOT = Path(__file__).resolve().parents[1]


def test_embedding_consumers_follow_the_canonical_constants():
    """通过子进程脚本校验各嵌入消费方使用的常量与规范定义一致。"""
    script = textwrap.dedent(
        """
        import asyncio
        import json
        import uuid

        import httpx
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
        from app.schemas.settings import (
            QuestionEmbeddingDraftCreate,
            QuestionEmbeddingParameters,
        )
        from app.clients.split_constants import MODEL_SERVICE_ROLES
        from app.services.settings.model_bindings import list_model_bindings

        parameters = QuestionEmbeddingParameters(dimension=7)
        assert parameters.dimension == 7
        draft = QuestionEmbeddingDraftCreate(
            provider_id=uuid.UUID(int=0),
            model_name="test/embedding-model",
        )
        assert draft.model_name == "test/embedding-model"

        class _Resolver:
            async def resolve(self, hostname: str, port: int) -> tuple[str, ...]:
                return ("93.184.216.34",)

        def _gateway(handler) -> object:
            from app.services.settings.model_providers import ModelProviderHttpGateway

            return ModelProviderHttpGateway(
                resolver=_Resolver(),
                transport=httpx.MockTransport(handler),
                total_timeout=30.0,
            )

        def _response(request: httpx.Request, dimension: int) -> httpx.Response:
            body = json.loads(request.content)
            vectors = [
                {
                    "object": "embedding",
                    "index": index,
                    "embedding": [1.0] * dimension,
                }
                for index, _ in enumerate(body["input"])
            ]
            return httpx.Response(
                200,
                json={"object": "list", "model": body["model"], "data": vectors},
                request=request,
            )

        sent_models: list[str] = []

        async def _recording(request: httpx.Request) -> httpx.Response:
            sent_models.append(json.loads(request.content)["model"])
            return _response(request, 7)

        custom = EmbeddingClient(
            config=EmbeddingClientConfig(
                api_url="https://example.test/v1",
                api_key="test-key",
                max_input_tokens=100,
                batch_token_budget=100,
                model_name="custom/other-model",
            ),
            gateway=_gateway(_recording),
        )
        asyncio.run(custom.embed(["test input"]))
        assert sent_models == ["custom/other-model"]

        async def _wrong_dimension(request: httpx.Request) -> httpx.Response:
            return _response(request, 8)

        rejecting = EmbeddingClient(
            config=EmbeddingClientConfig(
                api_url="https://example.test/v1",
                api_key="test-key",
                max_input_tokens=100,
                batch_token_budget=100,
                model_name="test/embedding-model",
            ),
            gateway=_gateway(_wrong_dimension),
        )
        try:
            asyncio.run(rejecting.embed(["test input"]))
        except EmbeddingError:
            pass
        else:
            raise AssertionError("vector outside the canonical dimension was accepted")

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

            async def scalars(self, statement):
                self.statement = statement
                return ScalarsResult()

        session = RecordingSession()
        response = asyncio.run(list_model_bindings(session))
        purposes = [item.purpose for item in response]
        assert purposes == list(MODEL_SERVICE_ROLES)
        assert "test_embedding_purpose" in purposes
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
