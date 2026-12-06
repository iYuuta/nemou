-- The AI persona is now composed at runtime from business_name/business_type
-- via lib/prompt-builder.ts + lib/business-templates.ts, replacing the manual
-- system_prompt textarea. The column is kept (nullable, defaulted) rather than
-- dropped, so no data is destroyed and any historical value is still visible
-- if ever needed, but application code no longer reads or writes it.
ALTER TABLE public.clients ALTER COLUMN system_prompt DROP NOT NULL;
ALTER TABLE public.clients ALTER COLUMN system_prompt SET DEFAULT '';

-- create_client_with_channels created a client + an INSTAGRAM client_channels
-- row atomically from manually-pasted values. Instagram connection is now
-- OAuth-only (app/api/auth/instagram), so this function has no remaining caller.
DROP FUNCTION IF EXISTS create_client_with_channels CASCADE;
