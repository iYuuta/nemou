ALTER TABLE public.client_channels
ADD COLUMN IF NOT EXISTS token_expires_at timestamptz;
