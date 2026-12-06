"""Port of repositories/supabase/product-repository.ts — bot-facing slice.

Only the two read methods the bot actually calls are ported:

  - list_available_names  (webhook-service builds the product-name catalog)
  - list_available_by_ids (webhook-service loads the products a tool matched,
    preserving the caller's id order and dropping unknown/unavailable ids)

The source repository also defines `list_recent_available` (never called by the
bot) and full CRUD (`create`/`list`/`find_by_id`/`update`/`delete`, used by the
dashboard product API) — those are out of bot-logic scope and NOT ported.

Port notes: supabase-js `{ data, error }` -> supabase-py raise-on-error (via
`run_query`); the TS `if (error || !data) throw` becomes run_query (error) plus
an explicit None check (empty result is NOT an error — `![]` is false in JS). A
`client` is injected in place of the module-level `platformSupabase`.
"""

from __future__ import annotations

from typing import Any

from app.domain.entities import Product
from app.errors import AppError
from app.lib.supabase_client import get_supabase
from app.repositories._supabase_util import run_query
from app.repositories.mappers import map_product_row


class SupabaseProductRepository:
    def __init__(self, client: Any | None = None) -> None:
        self._client = client

    @property
    def _db(self) -> Any:
        return self._client if self._client is not None else get_supabase()

    def list_available_names(self, client_id: str) -> list[dict[str, str]]:
        resp = run_query(
            self._db.table("products")
            .select("id, name")
            .eq("client_id", client_id)
            .eq("status", "AVAILABLE")
            .order("updated_at", desc=True),
            message="Failed to list product names",
            code="PRODUCT_LIST_FAILED",
        )
        if resp.data is None:
            raise AppError("Failed to list product names", 500, "PRODUCT_LIST_FAILED")
        return [{"id": str(row["id"]), "name": str(row["name"])} for row in resp.data]

    def list_available_by_ids(self, client_id: str, ids: list[str]) -> list[Product]:
        if len(ids) == 0:
            return []
        resp = run_query(
            self._db.table("products")
            .select("*")
            .eq("client_id", client_id)
            .eq("status", "AVAILABLE")
            .in_("id", ids),
            message="Failed to list matched products",
            code="PRODUCT_LIST_FAILED",
        )
        if resp.data is None:
            raise AppError("Failed to list matched products", 500, "PRODUCT_LIST_FAILED")
        # Return in the caller's `ids` order (not DB order), dropping any id that
        # wasn't found/available. `ordered` maps id -> mapped Product.
        ordered = {str(row["id"]): map_product_row(row) for row in resp.data}
        return [ordered[id_] for id_ in ids if id_ in ordered]
