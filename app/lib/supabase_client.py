"""Port of lib/supabase.ts — the service-role Supabase client.

The TS module exports a single `platformSupabase` created with the service-role
key (which bypasses RLS). We build the equivalent lazily and cache it, so that
importing this module never requires the `supabase` package to be installed
(the tests inject a fake client instead) and never constructs a client until
something actually needs the DB.

The service-role key is deliberate and load-bearing: the whole pipeline assumes
RLS is bypassed (see schema.sql — writes go through service_role, owner SELECT
policies key off get_client_id()). Do not swap this for the anon key.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Any

from app.config import get_settings


@lru_cache
def get_supabase() -> Any:
    # Imported lazily so the package is only needed at runtime, not import time.
    from supabase import ClientOptions, create_client

    settings = get_settings()
    return create_client(
        settings.supabase_url,
        settings.supabase_service_role_key,
        options=ClientOptions(auto_refresh_token=False, persist_session=False),
    )
