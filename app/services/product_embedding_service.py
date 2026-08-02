"""Port of services/product-embedding-service.ts — QUERY path only.

SCOPE (per the working agreement): the bot never image-embeds. Only
`embed_query` is ported — it embeds an incoming customer search string as a
`RETRIEVAL_QUERY` text vector for cosine retrieval against stored products.

INTENTIONALLY NOT PORTED: `embedProduct` (the multimodal, text+image
`RETRIEVAL_DOCUMENT` indexing path). It is called only from the dashboard/admin
code (`app/api/products/*`, `scripts/backfill-embeddings.ts`), never from the
bot; product indexing stays in the Next.js dashboard.

Unlike indexing, a query-embedding failure IS surfaced (propagates) — the caller
(SupabaseProductProvider) turns it into a PRODUCT_SEARCH_FAILED error so the bot
asks the customer to retry, rather than silently returning an empty catalog and
denying stock.

`embed_image_query` is a NEW capability (not in the ported TS source, added per
updated product direction): embeds an incoming customer PHOTO (+ optional
caption) as a RETRIEVAL_QUERY multimodal vector, for direct image-to-product
vector search against the same catalog embeddings the dashboard indexes.
"""

from __future__ import annotations

from typing import Any

from app.domain.ports import AIProvider


class ProductEmbeddingService:
    def __init__(self, ai_provider: AIProvider) -> None:
        self._ai_provider = ai_provider

    def embed_query(self, query: str, client_id: str | None = None) -> list[float]:
        return self._ai_provider.embed_content(
            parts=[{"text": query}],
            task_type="RETRIEVAL_QUERY",
            client_id=client_id,
        )

    def embed_image_query(
        self,
        *,
        image_base64: str,
        mime_type: str,
        caption: str | None = None,
        client_id: str | None = None,
    ) -> list[float]:
        parts: list[dict[str, Any]] = []
        if caption and caption.strip():
            parts.append({"text": caption.strip()})
        parts.append({"imageBase64": image_base64, "mimeType": mime_type})
        return self._ai_provider.embed_content(
            parts=parts,
            task_type="RETRIEVAL_QUERY",
            client_id=client_id,
        )
