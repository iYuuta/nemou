-- Per-client feature flags, admin-managed from the platform dashboard.
-- Stored as a sparse JSONB of overrides; defaults are applied in code
-- (repositories/supabase/mappers.ts normalizeClientFeatures), so '{}' means
-- "all defaults": bot_enabled=true, voice_enabled=true,
-- comment_replies_enabled=true, story_reply_enabled=false (experimental),
-- monthly_message_limit=null (no limit).
ALTER TABLE public.clients
  ADD COLUMN IF NOT EXISTS features jsonb NOT NULL DEFAULT '{}';
