-- Retire the last 'pushover' reference in live data.
--
-- `human_handoff_method` is NOT redundant with `notifier_type` and is
-- deliberately NOT dropped here:
--   * `notifier_type` is a machine routing key. The bot reads it at runtime
--     (`get_notifier`) to pick the outbound channel for owner alerts.
--   * `human_handoff_method` is free-form descriptive text (the dashboard
--     validates it as z.string().min(2).max(80) and exposes it in ClientForm)
--     describing how THIS business wants a human handoff done. No bot code
--     branches on it — the Python port maps it onto the Client entity and
--     never reads it again. Dropping the column would break the dashboard's
--     client CRUD, which is the source of truth for it.
--
-- So the fix is a value migration, not a schema change: the retired 'pushover'
-- label becomes 'telegram', matching the channel that actually delivers now.
-- Case-insensitive and idempotent — re-running is a no-op.
UPDATE public.clients
   SET human_handoff_method = 'telegram'
 WHERE lower(trim(human_handoff_method)) = 'pushover';

-- NOTE: the `notification_type` enum still carries 'EMAIL' and 'PUSHOVER'.
-- Postgres cannot drop an enum value, and historical `notifications` rows
-- reference them. No code writes either label anymore; see
-- 20260725_add_client_notifier_and_lead_sink.sql.
