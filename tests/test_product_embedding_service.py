"""NEW tests for the ported ProductEmbeddingService.embed_query (query path)."""

from __future__ import annotations

from typing import Any

from app.services.product_embedding_service import ProductEmbeddingService


class FakeAIProvider:
    def __init__(self, vector: list[float]) -> None:
        self.vector = vector
        self.calls: list[dict[str, Any]] = []

    def embed_content(self, *, parts, task_type, client_id=None) -> list[float]:
        self.calls.append(
            {"parts": parts, "task_type": task_type, "client_id": client_id}
        )
        return self.vector


def test_embed_query_uses_retrieval_query_task_type():
    ai = FakeAIProvider([0.1, 0.2, 0.3])
    service = ProductEmbeddingService(ai)

    result = service.embed_query("blue shoes", "client-1")

    assert result == [0.1, 0.2, 0.3]
    assert ai.calls == [
        {
            "parts": [{"text": "blue shoes"}],
            "task_type": "RETRIEVAL_QUERY",
            "client_id": "client-1",
        }
    ]


def test_embed_query_default_client_id_none():
    ai = FakeAIProvider([0.0])
    ProductEmbeddingService(ai).embed_query("hat")
    assert ai.calls[0]["client_id"] is None


def test_embed_query_propagates_provider_error():
    class Boom(Exception):
        pass

    class FailingProvider:
        def embed_content(self, **_):
            raise Boom()

    service = ProductEmbeddingService(FailingProvider())
    try:
        service.embed_query("x")
        assert False, "expected the provider error to propagate"
    except Boom:
        pass


# --- embed_image_query (NEW: not in the ported TS source) -------------------


def test_embed_image_query_with_caption_prepends_text_part():
    ai = FakeAIProvider([0.4, 0.5])
    service = ProductEmbeddingService(ai)

    result = service.embed_image_query(
        image_base64="Zm9v", mime_type="image/jpeg", caption="  a blue jacket  ", client_id="client-1"
    )

    assert result == [0.4, 0.5]
    assert ai.calls == [
        {
            "parts": [{"text": "a blue jacket"}, {"imageBase64": "Zm9v", "mimeType": "image/jpeg"}],
            "task_type": "RETRIEVAL_QUERY",
            "client_id": "client-1",
        }
    ]


def test_embed_image_query_without_caption_only_image_part():
    ai = FakeAIProvider([0.1])
    ProductEmbeddingService(ai).embed_image_query(image_base64="Zm9v", mime_type="image/png")
    assert ai.calls[0]["parts"] == [{"imageBase64": "Zm9v", "mimeType": "image/png"}]


def test_embed_image_query_blank_caption_treated_as_absent():
    ai = FakeAIProvider([0.1])
    ProductEmbeddingService(ai).embed_image_query(
        image_base64="Zm9v", mime_type="image/png", caption="   "
    )
    assert ai.calls[0]["parts"] == [{"imageBase64": "Zm9v", "mimeType": "image/png"}]
