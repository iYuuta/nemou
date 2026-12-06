"""Real-Postgres verification of the schema behaviors the ported repos rely on.

These are the "real behavior" tests for webhook idempotency: they prove the
`processed_webhook_ids` UNIQUE constraint actually raises SQLSTATE **23505** (the
exact code SupabaseWebhookIdempotencyRepository.claim_message_id keys on), plus
the atomic metadata-merge RPC and the rate limiter.

Skipped unless `NEMOU_TEST_DATABASE_URL` points at a Postgres that already has
`supabase/schema.sql` applied (use `scripts/setup_test_db.sh`). New tests — the
source project had none.
"""

from __future__ import annotations

import os
import uuid

import pytest

psycopg = pytest.importorskip("psycopg")

DB_URL = os.environ.get("NEMOU_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not DB_URL, reason="set NEMOU_TEST_DATABASE_URL (see scripts/setup_test_db.sh)"
)


@pytest.fixture
def conn():
    c = psycopg.connect(DB_URL, autocommit=True)
    try:
        yield c
    finally:
        c.close()


@pytest.fixture
def client_ctx(conn):
    """Insert a client + channel + conversation, yield their ids, then clean up."""
    ids = {k: str(uuid.uuid4()) for k in ("user", "client", "channel", "conversation")}
    with conn.cursor() as cur:
        cur.execute("INSERT INTO auth.users (id) VALUES (%s)", (ids["user"],))
        cur.execute(
            "INSERT INTO public.clients (id, business_name, human_handoff_method,"
            " owner_email, owner_phone, owner_id) VALUES (%s,%s,%s,%s,%s,%s)",
            (ids["client"], "Biz", "email", "o@x.com", "0600", ids["user"]),
        )
        cur.execute(
            "INSERT INTO public.client_channels (id, client_id, channel_type, external_id,"
            " access_token) VALUES (%s,%s,'INSTAGRAM',%s,'tok')",
            (ids["channel"], ids["client"], f"PAGE_{ids['channel'][:8]}"),
        )
        cur.execute(
            "INSERT INTO public.conversations (id, client_id, client_channel_id, channel,"
            " external_user_id, metadata) VALUES (%s,%s,%s,'INSTAGRAM','CUST',"
            " '{\"leadData\":{\"name\":\"Sam\"},\"resetAt\":\"t0\"}')",
            (ids["conversation"], ids["client"], ids["channel"]),
        )
    yield ids
    with conn.cursor() as cur:
        cur.execute("DELETE FROM public.conversations WHERE id=%s", (ids["conversation"],))
        cur.execute("DELETE FROM public.client_channels WHERE id=%s", (ids["channel"],))
        cur.execute("DELETE FROM public.clients WHERE id=%s", (ids["client"],))
        cur.execute("DELETE FROM auth.users WHERE id=%s", (ids["user"],))


def test_duplicate_webhook_id_raises_sqlstate_23505(conn):
    mid = f"mid_{uuid.uuid4()}"
    row = ("INSERT INTO public.processed_webhook_ids (message_id, channel_type,"
           " channel_identifier) VALUES (%s,'INSTAGRAM','PAGE_1')")
    try:
        with conn.cursor() as cur:
            cur.execute(row, (mid,))
        with pytest.raises(psycopg.errors.UniqueViolation) as exc:
            with conn.cursor() as cur:
                cur.execute(row, (mid,))
        # The EXACT code the repo's claim_message_id branches on.
        assert exc.value.sqlstate == "23505"
    finally:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM public.processed_webhook_ids WHERE message_id=%s", (mid,))


def test_composite_key_allows_different_identifier(conn):
    mid = f"mid_{uuid.uuid4()}"
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO public.processed_webhook_ids (message_id, channel_type,"
                " channel_identifier) VALUES (%s,'INSTAGRAM','PAGE_1'),"
                " (%s,'INSTAGRAM','PAGE_2')",
                (mid, mid),
            )
            cur.execute(
                "SELECT count(*) FROM public.processed_webhook_ids WHERE message_id=%s", (mid,)
            )
            assert cur.fetchone()[0] == 2
    finally:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM public.processed_webhook_ids WHERE message_id=%s", (mid,))


def test_merge_conversation_metadata_top_level_merge(conn, client_ctx):
    with conn.cursor() as cur:
        cur.execute(
            "SELECT public.merge_conversation_metadata(%s, %s)",
            (client_ctx["conversation"], '{"leadData":{"phone":"0600"}}'),
        )
        cur.execute(
            "SELECT metadata FROM public.conversations WHERE id=%s",
            (client_ctx["conversation"],),
        )
        metadata = cur.fetchone()[0]
    # Top-level key merge: leadData REPLACED (not deep-merged), resetAt kept.
    assert metadata == {"resetAt": "t0", "leadData": {"phone": "0600"}}


def test_rate_limit_hit_true_then_false(conn):
    key = f"k_{uuid.uuid4()}"
    with conn.cursor() as cur:
        results = []
        for _ in range(3):
            cur.execute("SELECT public.rate_limit_hit(%s, 60000, 2)", (key,))
            results.append(cur.fetchone()[0])
    assert results == [True, True, False]
