-- Per-client integration routing for owner notifications and (later) external
-- lead destinations, replacing the retired Pushover integration.
--
-- `*_type` names the provider the bot resolves at runtime; `*_config` holds
-- ONLY that provider's routing params. Shared secrets (the Telegram bot
-- token, the Google service-account key) stay in app-level env and are never
-- stored per client.
--
-- Onboarding a client or switching its provider is a row update, no deploy:
--   UPDATE public.clients
--      SET notifier_type = 'TELEGRAM',
--          notifier_config = '{"chat_id": "-1001234567890"}'
--    WHERE id = '...';
--
-- Kept as text rather than an enum so adding WHATSAPP/SHOPIFY later needs no
-- DDL — the bot's factories validate the value and fall back to a no-op
-- provider (logging) on an unrecognized one.
ALTER TABLE public.clients
  ADD COLUMN IF NOT EXISTS notifier_type text,
  ADD COLUMN IF NOT EXISTS notifier_config jsonb NOT NULL DEFAULT '{}',
  ADD COLUMN IF NOT EXISTS lead_sink_type text,
  ADD COLUMN IF NOT EXISTS lead_sink_config jsonb NOT NULL DEFAULT '{}';

-- NOTE: lead_sink_type is inert today. Leads are still written to the `leads`
-- table only; GoogleSheetsLeadSink exists and is callable but no code path
-- invokes it yet. Setting this column alone does not start mirroring leads.

-- Telegram replaces Pushover as the outbound owner-notification channel.
-- 'EMAIL' and 'PUSHOVER' deliberately REMAIN in the enum: Postgres cannot
-- drop an enum value, and removing them would mean rewriting historical
-- notifications rows. No code writes either label anymore.
-- (PG12+ allows ADD VALUE inside a transaction as long as the new value
-- isn't used in the same transaction — it isn't here.)
ALTER TYPE notification_type ADD VALUE IF NOT EXISTS 'TELEGRAM';

-- Drop the per-client Pushover credentials the retired provider read out of
-- clients.config. Nothing reads these keys now.
UPDATE public.clients
   SET config = config - 'pushover_user_key' - 'pushover_app_token'
 WHERE config ?| ARRAY['pushover_user_key', 'pushover_app_token'];
