-- Wipes conversation state so you can start fresh conversations for testing.
-- Deletes messages, leads, notifications, conversations, and the webhook
-- dedupe cache. Leaves clients, users, agents, client_channels,
-- client_lead_fields, and products untouched -- that's tenant/catalog
-- configuration, not conversation state.
--
-- Usage:
--   psql "$DATABASE_URL" -f scripts/reset_conversations.sql
-- or paste into the Supabase SQL editor.
--
-- To scope this to a single client instead of wiping every client's
-- conversations, pass -v client_id='...' to psql and swap in the WHERE
-- clauses commented out below each DELETE.

BEGIN;

DELETE FROM public.notifications;
-- DELETE FROM public.notifications WHERE client_id = :'client_id';

DELETE FROM public.leads;
-- DELETE FROM public.leads WHERE client_id = :'client_id';

DELETE FROM public.messages;
-- DELETE FROM public.messages WHERE client_id = :'client_id';

DELETE FROM public.conversations;
-- DELETE FROM public.conversations WHERE client_id = :'client_id';

-- Dedupe cache keyed by inbound webhook message id -- not client-scoped.
-- Clearing it lets replayed/duplicate test webhooks be reprocessed instead
-- of being silently dropped as already-seen.
DELETE FROM public.processed_webhook_ids;

-- Uncomment if repeated testing has tripped the rate limiter (not
-- client-scoped either -- keyed by whatever string the caller passed to
-- rate_limit_hit, e.g. external_user_id).
-- DELETE FROM public.rate_limit_buckets;

COMMIT;
