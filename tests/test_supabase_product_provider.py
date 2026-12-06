"""NEW tests for the ported SupabaseProductProvider (search + fallback)."""

from __future__ import annotations

from typing import Any

import pytest

from app.errors import AppError
from app.providers.products.supabase_product_provider import SupabaseProductProvider


class FakeEmbedder:
    def __init__(
        self,
        vector: list[float] | None = None,
        raises: Exception | None = None,
        image_raises: Exception | None = None,
    ) -> None:
        self.vector = vector if vector is not None else [0.1, 0.2]
        self.raises = raises
        self.image_raises = image_raises
        self.calls: list[tuple[str, Any]] = []
        self.image_calls: list[dict[str, Any]] = []

    def embed_query(self, query: str, client_id: str | None = None) -> list[float]:
        self.calls.append((query, client_id))
        if self.raises is not None:
            raise self.raises
        return self.vector

    def embed_image_query(self, *, image_base64, mime_type, caption=None, client_id=None) -> list[float]:
        self.image_calls.append(
            {"image_base64": image_base64, "mime_type": mime_type, "caption": caption, "client_id": client_id}
        )
        if self.image_raises is not None:
            raise self.image_raises
        return self.vector


def _product_row(**overrides):
    base = {
        "id": "p1",
        "client_id": "c1",
        "name": "Blue Shoe",
        "category": "Footwear",
        "product_type": "CLOTHING",
        "search_keywords": None,
        "description": None,
        "price": 20,
        "status": "AVAILABLE",
        "image_urls": [],
        "metadata": {},
    }
    base.update(overrides)
    return base


# --- search path -----------------------------------------------------------


def test_search_embeds_query_and_calls_rpc(db):
    embedder = FakeEmbedder([1, 2, 3])
    db.push([_product_row(id="p1"), _product_row(id="p2")])
    provider = SupabaseProductProvider(embedder, client=db)

    result = provider.search_products(client_id="c1", query="  blue shoe  ")

    # query trimmed before embedding.
    assert embedder.calls == [("blue shoe", "c1")]
    call = db.calls[-1]
    assert call["rpc"] == "search_products"
    assert call["params"] == {
        "p_client_id": "c1",
        "p_query_embedding": "[1,2,3]",
        "p_attributes": None,
        "p_match_count": 8,  # default `?? 8`
    }
    assert [p.id for p in result] == ["p1", "p2"]


def test_search_passes_limit_and_attributes(db):
    # Non-empty result on purpose: an empty one would (correctly) trigger the
    # unfiltered-retry fallback below, and this test is only about pass-through.
    db.push([_product_row()])
    provider = SupabaseProductProvider(FakeEmbedder(), client=db)

    provider.search_products(
        client_id="c1", query="x", limit=3, attributes={"color": "blue"}
    )

    params = db.calls[-1]["params"]
    assert params["p_match_count"] == 3
    assert params["p_attributes"] == {"color": "blue"}


def test_search_embed_failure_raises_502(db):
    provider = SupabaseProductProvider(
        FakeEmbedder(raises=RuntimeError("embed boom")), client=db
    )
    with pytest.raises(AppError) as exc:
        provider.search_products(client_id="c1", query="x")
    assert exc.value.status_code == 502
    assert exc.value.code == "PRODUCT_SEARCH_FAILED"
    # no RPC attempted once embedding failed.
    assert db.calls == []


def test_search_rpc_failure_raises_502(db):
    db.push_error(code="08006")
    provider = SupabaseProductProvider(FakeEmbedder(), client=db)
    with pytest.raises(AppError) as exc:
        provider.search_products(client_id="c1", query="x")
    assert exc.value.status_code == 502
    assert exc.value.code == "PRODUCT_SEARCH_FAILED"


def test_search_empty_rpc_result_returns_empty(db):
    db.push([])
    provider = SupabaseProductProvider(FakeEmbedder(), client=db)
    assert provider.search_products(client_id="c1", query="x") == []


def test_search_null_rpc_result_returns_empty(db):
    db.push(None)
    provider = SupabaseProductProvider(FakeEmbedder(), client=db)
    assert provider.search_products(client_id="c1", query="x") == []


# --- fallback (no search term) ---------------------------------------------


def test_blank_query_uses_fallback_not_embedding(db):
    embedder = FakeEmbedder()
    db.push([_product_row()])
    provider = SupabaseProductProvider(embedder, client=db)

    result = provider.search_products(client_id="c1", query="   ")

    assert embedder.calls == []  # whitespace-only query never embeds
    call = db.calls[-1]
    assert call["table"] == "products"  # table listing, not an rpc
    assert call["rpc"] is None
    assert [p.id for p in result] == ["p1"]


def test_none_query_uses_fallback(db):
    embedder = FakeEmbedder()
    db.push([])
    provider = SupabaseProductProvider(embedder, client=db)

    provider.search_products(client_id="c1", query=None)

    assert embedder.calls == []
    assert db.calls[-1]["table"] == "products"


def test_fallback_default_limit_is_5(db):
    db.push([])
    provider = SupabaseProductProvider(FakeEmbedder(), client=db)
    provider.search_products(client_id="c1")
    ops = db.calls[-1]["ops"]
    limit_ops = [op for op in ops if op[0] == "limit"]
    assert limit_ops[-1][1] == (5,)


def test_fallback_applies_status_and_attributes(db):
    db.push([_product_row()])
    provider = SupabaseProductProvider(FakeEmbedder(), client=db)
    provider.search_products(
        client_id="c1", status="AVAILABLE", attributes={"a": 1}, limit=2
    )
    ops = db.calls[-1]["ops"]
    assert ("eq", ("status", "AVAILABLE")) in ops
    assert ("contains", ("metadata", {"a": 1})) in ops
    assert [op for op in ops if op[0] == "limit"][-1][1] == (2,)


def test_fallback_error_swallowed_to_empty(db):
    db.push_error(code="08006")
    provider = SupabaseProductProvider(FakeEmbedder(), client=db)
    assert provider.search_products(client_id="c1", query="") == []


def test_fallback_empty_returns_empty(db):
    db.push([])
    provider = SupabaseProductProvider(FakeEmbedder(), client=db)
    assert provider.search_products(client_id="c1", query="") == []


# --- search_products_by_embedding / search_products_by_image (NEW) --------


def test_search_by_embedding_calls_rpc_with_given_vector(db):
    db.push([_product_row(id="p1")])
    provider = SupabaseProductProvider(FakeEmbedder(), client=db)

    result = provider.search_products_by_embedding(client_id="c1", embedding=[1, 2, 3], limit=5)

    call = db.calls[-1]
    assert call["rpc"] == "search_products"
    assert call["params"] == {
        "p_client_id": "c1",
        "p_query_embedding": "[1,2,3]",
        "p_attributes": None,
        "p_match_count": 5,
    }
    assert [p.id for p in result] == ["p1"]


def test_search_by_embedding_default_limit_is_8(db):
    db.push([])
    provider = SupabaseProductProvider(FakeEmbedder(), client=db)
    provider.search_products_by_embedding(client_id="c1", embedding=[1])
    assert db.calls[-1]["params"]["p_match_count"] == 8


def test_search_by_embedding_rpc_failure_raises_502(db):
    db.push_error(code="08006")
    provider = SupabaseProductProvider(FakeEmbedder(), client=db)
    with pytest.raises(AppError) as exc:
        provider.search_products_by_embedding(client_id="c1", embedding=[1])
    assert exc.value.status_code == 502
    assert exc.value.code == "PRODUCT_SEARCH_FAILED"


def test_search_by_image_embeds_image_and_caption_then_searches(db):
    embedder = FakeEmbedder([9, 9])
    db.push([_product_row(id="p1")])
    provider = SupabaseProductProvider(embedder, client=db)

    result = provider.search_products_by_image(
        client_id="c1", image_base64="Zm9v", mime_type="image/jpeg", caption="a blue jacket", limit=5
    )

    assert embedder.image_calls == [
        {"image_base64": "Zm9v", "mime_type": "image/jpeg", "caption": "a blue jacket", "client_id": "c1"}
    ]
    assert db.calls[-1]["params"]["p_query_embedding"] == "[9,9]"
    assert db.calls[-1]["params"]["p_match_count"] == 5
    assert [p.id for p in result] == ["p1"]


def test_search_by_image_embed_failure_raises_502_and_skips_rpc(db):
    embedder = FakeEmbedder(image_raises=RuntimeError("embed boom"))
    provider = SupabaseProductProvider(embedder, client=db)

    with pytest.raises(AppError) as exc:
        provider.search_products_by_image(client_id="c1", image_base64="Zm9v", mime_type="image/jpeg")

    assert exc.value.status_code == 502
    assert exc.value.code == "PRODUCT_SEARCH_FAILED"
    assert db.calls == []


def test_search_by_image_rpc_failure_raises_502(db):
    db.push_error(code="08006")
    provider = SupabaseProductProvider(FakeEmbedder(), client=db)
    with pytest.raises(AppError) as exc:
        provider.search_products_by_image(client_id="c1", image_base64="Zm9v", mime_type="image/jpeg")
    assert exc.value.status_code == 502
    assert exc.value.code == "PRODUCT_SEARCH_FAILED"


# --- list_categories -------------------------------------------------------


def test_list_categories_filters_falsy(db):
    db.push([{"category": "A"}, {"category": None}, {"category": "B"}, {"category": ""}])
    provider = SupabaseProductProvider(FakeEmbedder(), client=db)
    assert provider.list_categories("c1") == ["A", "B"]


def test_list_categories_rpc_error_returns_empty(db):
    db.push_error(code="08006")
    provider = SupabaseProductProvider(FakeEmbedder(), client=db)
    assert provider.list_categories("c1") == []


def test_list_categories_empty_returns_empty(db):
    db.push(None)
    provider = SupabaseProductProvider(FakeEmbedder(), client=db)
    assert provider.list_categories("c1") == []


# --- attribute-filter fallback (DIVERGENCE from the TS source) --------------
# `p_attributes` is strict JSONB containment, and the model — given only the
# generic `{"size":"M","color":"blue"}` example in the tool schema — emits
# singular keys in the customer's language while catalog metadata uses plural
# English keys with comma-joined values. A filtered search that matches nothing
# must never be reported as "no such product".


def test_attribute_filter_matching_nothing_falls_back_to_unfiltered(db):
    db.push([]).push([_product_row(name="Hoodie oversize noir")])
    provider = SupabaseProductProvider(FakeEmbedder(), client=db)

    result = provider.search_products(
        client_id="c1", query="hoodie", attributes={"color": "noir"}
    )

    assert [p.name for p in result] == ["Hoodie oversize noir"]
    rpc_calls = [c for c in db.calls if c.get("rpc") == "search_products"]
    assert len(rpc_calls) == 2
    assert rpc_calls[0]["params"]["p_attributes"] == {"color": "noir"}
    # Retry drops the filter but keeps the same vector and match count.
    assert rpc_calls[1]["params"]["p_attributes"] is None
    assert rpc_calls[1]["params"]["p_query_embedding"] == rpc_calls[0]["params"]["p_query_embedding"]
    assert rpc_calls[1]["params"]["p_match_count"] == rpc_calls[0]["params"]["p_match_count"]


def test_attribute_filter_that_matches_is_left_alone(db):
    """A filter that genuinely narrows must still narrow — the fallback is only
    for filters that eliminate everything, not a blanket disable."""
    db.push([_product_row(name="Hoodie oversize noir")])
    provider = SupabaseProductProvider(FakeEmbedder(), client=db)

    result = provider.search_products(
        client_id="c1", query="hoodie", attributes={"colors": "Black"}
    )

    assert [p.name for p in result] == ["Hoodie oversize noir"]
    assert len([c for c in db.calls if c.get("rpc") == "search_products"]) == 1


def test_empty_result_without_attributes_does_not_retry(db):
    """Genuine no-match (no filter to blame) stays a single call — otherwise
    every empty search would cost a redundant round trip."""
    db.push([])
    provider = SupabaseProductProvider(FakeEmbedder(), client=db)

    assert provider.search_products(client_id="c1", query="hoodie") == []
    assert len([c for c in db.calls if c.get("rpc") == "search_products"]) == 1


def test_fallback_retry_rpc_failure_still_raises_502(db):
    db.push([]).push_error(code="500")
    provider = SupabaseProductProvider(FakeEmbedder(), client=db)

    with pytest.raises(AppError) as exc:
        provider.search_products(client_id="c1", query="hoodie", attributes={"color": "noir"})
    assert exc.value.code == "PRODUCT_SEARCH_FAILED"
