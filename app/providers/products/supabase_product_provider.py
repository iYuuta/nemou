"""Port of providers/products/supabase-product-provider.ts.

The bot's product-search entry point. Two paths:

  1. With a search term — embed it as a RETRIEVAL_QUERY vector, then let the
     `search_products` DB function rank stored product vectors by cosine
     similarity. Both an embedding failure AND an RPC failure are SURFACED as
     `AppError("Product search failed", 502, "PRODUCT_SEARCH_FAILED")` — never
     swallowed into `[]`, because an empty array is indistinguishable from
     "genuinely no matches" and would make the bot confidently deny stock during
     a transient outage. The caller turns the error into an ok:false tool result.

  2. No search term — a best-effort recent-listing that DOES swallow errors to
     `[]` (matching the TS `if (error || !data) return []`).

`search_products_by_embedding` and `search_products_by_image` are NEW (not in
the ported TS source, added per updated product direction): the former is the
text-search RPC call extracted so any precomputed vector can drive it; the
latter embeds an incoming customer photo directly and searches with it, same
never-swallow error semantics as the text path.

Port notes: the TS `console.error` calls become `log_error`. supabase-py raises
on a query/RPC error (vs supabase-js `{ data, error }`), so each `if (error)`
becomes an `except`. A `client` is injected in place of the module-level
`platformSupabase` singleton (testability; production wiring passes the real
service-role client). The default status/limit fallbacks (`?? 8`, `?? 5`) and
`p_attributes ?? null` are preserved exactly.
"""

from __future__ import annotations

from typing import Any

from app.domain.entities import Product
from app.errors import AppError
from app.lib.supabase_client import get_supabase
from app.lib.vector import format_vector
from app.logging_config import log_error, logger
from app.repositories.mappers import map_product_row
from app.services.product_embedding_service import ProductEmbeddingService

# Columns the fallback (no-search) listing selects — verbatim from the TS.
_FALLBACK_COLUMNS = (
    "id,client_id,name,category,product_type,search_keywords,"
    "description,price,status,metadata,image_urls"
)


class SupabaseProductProvider:
    def __init__(
        self,
        embedding_service: ProductEmbeddingService,
        client: Any | None = None,
    ) -> None:
        self._embedding_service = embedding_service
        self._client = client

    @property
    def _db(self) -> Any:
        return self._client if self._client is not None else get_supabase()

    def search_products(
        self,
        *,
        client_id: str,
        query: str | None = None,
        status: str | None = None,
        limit: int | None = None,
        attributes: dict[str, Any] | None = None,
    ) -> list[Product]:
        # TS: `const search = input.query?.trim()` — None/"" both fall through.
        search = (query or "").strip()

        if search:
            # Embed the customer query as RETRIEVAL_QUERY, then rank via the DB
            # function. A failure to embed is surfaced (raises), not swallowed.
            try:
                query_embedding = self._embedding_service.embed_query(search, client_id)
            except Exception as error:  # noqa: BLE001
                log_error("query_embedding_failed", {"client_id": client_id}, error)
                raise AppError("Product search failed", 502, "PRODUCT_SEARCH_FAILED")

            return self.search_products_by_embedding(
                client_id=client_id, embedding=query_embedding, limit=limit, attributes=attributes
            )

        # Fallback: no search term, just list recent available products.
        builder = (
            self._db.table("products").select(_FALLBACK_COLUMNS).eq("client_id", client_id)
        )
        if status:
            builder = builder.eq("status", status)
        if attributes:
            builder = builder.contains("metadata", attributes)
        builder = builder.limit(limit if limit is not None else 5)

        try:
            response = builder.execute()
        except Exception:  # noqa: BLE001 — TS `if (error || !data) return []`
            return []
        data = response.data
        if not data:
            return []
        return [map_product_row(row) for row in data]

    def search_products_by_embedding(
        self,
        *,
        client_id: str,
        embedding: list[float],
        limit: int | None = None,
        attributes: dict[str, Any] | None = None,
    ) -> list[Product]:
        """Ranks stored product vectors against an already-computed query
        embedding — the shared RPC call `search_products`'s text-query branch
        uses internally, extracted so a non-text query (e.g. an image
        embedding) can drive the same vector search. Same never-swallow error
        semantics as `search_products`'s search branch."""
        data = self._rpc_search(
            client_id=client_id, embedding=embedding, limit=limit, attributes=attributes
        )

        # DIVERGENCE from the TS source (deliberate — fixes an inherited bug).
        # `p_attributes` is strict JSONB containment (`metadata @> p_attributes`),
        # so a filter only matches on an exact key AND exact whole-value hit. The
        # model, told only the generic `{"size":"M","color":"blue"}` example in
        # the tool schema, reliably emits singular keys in the CUSTOMER's language
        # ({"color":"noir"}) while catalog metadata uses the dashboard's plural
        # English keys with comma-joined values ({"colors":"Black","sizes":"S, M, L"}).
        # All three mismatch, so a filtered search returned 0 essentially every
        # time it was used — and 0 here is indistinguishable from genuine
        # out-of-stock, which is precisely how this module's own docstring says
        # the bot must never be allowed to deny stock.
        #
        # So the filter is advisory, not authoritative: if it eliminated
        # everything, fall back to the unfiltered vector ranking, which already
        # ranks correctly on its own (the query text carries "noir"/"black"
        # semantically). A filter that matches nothing is treated as a bad
        # guess by the model, never as evidence of absence.
        if not data and attributes:
            logger.info(
                "attribute_filter_matched_nothing_retrying_unfiltered",
                {"client_id": client_id, "attributes": attributes},
            )
            data = self._rpc_search(
                client_id=client_id, embedding=embedding, limit=limit, attributes=None
            )

        if not data:
            return []
        return [map_product_row(row) for row in data]

    def _rpc_search(
        self,
        *,
        client_id: str,
        embedding: list[float],
        limit: int | None,
        attributes: dict[str, Any] | None,
    ) -> Any:
        try:
            response = self._db.rpc(
                "search_products",
                {
                    "p_client_id": client_id,
                    "p_query_embedding": format_vector(embedding),
                    "p_attributes": attributes if attributes is not None else None,
                    "p_match_count": limit if limit is not None else 8,
                },
            ).execute()
        except Exception as error:  # noqa: BLE001
            log_error("search_products_rpc_failed", {"client_id": client_id}, error)
            raise AppError("Product search failed", 502, "PRODUCT_SEARCH_FAILED")
        return response.data

    def search_products_by_image(
        self,
        *,
        client_id: str,
        image_base64: str,
        mime_type: str,
        caption: str | None = None,
        limit: int | None = None,
    ) -> list[Product]:
        """NEW (not in the ported TS source): embeds an incoming customer photo
        (+ optional caption) as a RETRIEVAL_QUERY multimodal vector and vector-
        searches the catalog directly with it — replaces the old caption-then-
        text-search interceptor for image messages."""
        try:
            query_embedding = self._embedding_service.embed_image_query(
                image_base64=image_base64, mime_type=mime_type, caption=caption, client_id=client_id
            )
        except Exception as error:  # noqa: BLE001
            log_error("image_embedding_failed", {"client_id": client_id}, error)
            raise AppError("Product search failed", 502, "PRODUCT_SEARCH_FAILED")

        return self.search_products_by_embedding(
            client_id=client_id, embedding=query_embedding, limit=limit
        )

    def list_categories(self, client_id: str) -> list[str]:
        # NOTE: part of the ProductProvider surface but not called by the bot
        # (no caller in webhook-service / gemini-tools). Ported for provider
        # fidelity. Swallows RPC errors to [] like the TS.
        try:
            response = self._db.rpc(
                "list_product_categories", {"p_client_id": client_id}
            ).execute()
        except Exception as error:  # noqa: BLE001
            log_error("list_product_categories_rpc_failed", {"client_id": client_id}, error)
            return []
        data = response.data
        if not data:
            return []
        return [row["category"] for row in data if row.get("category")]
