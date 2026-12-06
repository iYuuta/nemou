DROP TABLE IF EXISTS public.processed_webhook_ids CASCADE;
DROP TABLE IF EXISTS public.notifications CASCADE;
DROP TABLE IF EXISTS public.leads CASCADE;
DROP TABLE IF EXISTS public.messages CASCADE;
DROP TABLE IF EXISTS public.conversations CASCADE;
DROP TABLE IF EXISTS public.products CASCADE;
DROP TABLE IF EXISTS public.client_lead_fields CASCADE;
DROP TABLE IF EXISTS public.client_channels CASCADE;
DROP TABLE IF EXISTS public.agents CASCADE;
DROP TABLE IF EXISTS public.users CASCADE;
DROP TABLE IF EXISTS public.clients CASCADE;

DROP TYPE IF EXISTS client_status CASCADE;
DROP TYPE IF EXISTS conversation_state CASCADE;
DROP TYPE IF EXISTS channel_type CASCADE;
DROP TYPE IF EXISTS message_direction CASCADE;
DROP TYPE IF EXISTS notification_type CASCADE;
DROP TYPE IF EXISTS product_status CASCADE;
DROP TYPE IF EXISTS business_type CASCADE;
DROP TYPE IF EXISTS lead_status CASCADE;

DROP FUNCTION IF EXISTS get_client_id CASCADE;
DROP FUNCTION IF EXISTS search_products CASCADE;
DROP FUNCTION IF EXISTS list_product_categories CASCADE;

CREATE EXTENSION IF NOT EXISTS pg_trgm;
-- pgvector powers product-catalog retrieval: each product row stores one
-- native multimodal embedding and search ranks by cosine distance.
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TYPE client_status AS ENUM ('ENABLED', 'DISABLED');
CREATE TYPE conversation_state AS ENUM (
  'NEW',
  'ACTIVE',
  'RESOLVED',
  'HANDOFF',
  'BROWSING',
  'QUALIFYING',
  'COLLECTING_INFORMATION',
  'READY_FOR_HANDOFF',
  'HANDED_OFF',
  'CLOSED'
);
CREATE TYPE channel_type AS ENUM ('INSTAGRAM', 'MESSENGER');
CREATE TYPE message_direction AS ENUM ('INBOUND', 'OUTBOUND');
-- 'DASHBOARD' is the audit row every owner notification writes; 'TELEGRAM' is
-- the outbound channel. 'EMAIL' and 'PUSHOVER' are RETIRED — kept only so
-- historical rows stay valid (Postgres can't drop an enum value); no code
-- writes them anymore.
CREATE TYPE notification_type AS ENUM ('EMAIL', 'DASHBOARD', 'PUSHOVER', 'TELEGRAM');
CREATE TYPE product_status AS ENUM ('AVAILABLE', 'RESERVED', 'SOLD', 'OUT_OF_STOCK');
CREATE TYPE lead_status AS ENUM ('NEW', 'CONTACTED', 'CONFIRMED', 'PAID', 'LOST');
CREATE TYPE business_type AS ENUM (
  'CAR_RENTAL', 'CAR_SALES', 'AUTO_REPAIR', 'CLOTHING', 'ECOMMERCE',
  'RETAIL', 'RESTAURANT', 'CAFE', 'BAKERY', 'HOTEL', 'TRAVEL_AGENCY',
  'REAL_ESTATE', 'DENTAL_CLINIC', 'MEDICAL_CLINIC', 'PHARMACY', 'SALON',
  'SPA', 'FITNESS_GYM', 'LAW_FIRM', 'ACCOUNTING', 'INSURANCE', 'SCHOOL',
  'TRAINING_CENTER', 'HOME_SERVICES', 'APPOINTMENT_BASED', 'OTHER'
);

CREATE TABLE public.clients (
  id uuid NOT NULL DEFAULT gen_random_uuid(),
  business_name text NOT NULL,
  business_type business_type NOT NULL DEFAULT 'OTHER',
  config jsonb NOT NULL DEFAULT '{}',
  -- Sparse per-client feature-flag overrides; defaults live in code
  -- (normalizeClientFeatures). Keys: bot_enabled, voice_enabled,
  -- comment_replies_enabled, story_reply_enabled, monthly_message_limit.
  features jsonb NOT NULL DEFAULT '{}',
  status client_status NOT NULL DEFAULT 'ENABLED',
  -- Per-client integration routing. `*_type` names the provider the bot
  -- resolves at runtime; `*_config` holds only that provider's routing params
  -- (notifier_config: {"chat_id": "..."}; lead_sink_config:
  -- {"spreadsheet_id": "...", "sheet_name": "Leads"}). Shared secrets (bot
  -- token, service-account key) stay in app-level env, never in these rows.
  -- Text, not an enum, so a new provider needs no DDL.
  notifier_type text,
  notifier_config jsonb NOT NULL DEFAULT '{}',
  -- lead_sink_* is inert today: leads go to the `leads` table only. The
  -- GoogleSheetsLeadSink implementation exists but no code path calls it yet.
  lead_sink_type text,
  lead_sink_config jsonb NOT NULL DEFAULT '{}',
  system_prompt text DEFAULT '',
  human_handoff_method text NOT NULL,
  owner_email text NOT NULL,
  owner_phone text NOT NULL,
  owner_id uuid NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT clients_pkey PRIMARY KEY (id),
  CONSTRAINT clients_owner_id_fkey FOREIGN KEY (owner_id) REFERENCES auth.users(id)
);

CREATE TABLE public.users (
  id uuid NOT NULL DEFAULT gen_random_uuid(),
  client_id uuid NOT NULL,
  email text NOT NULL,
  phone text,
  role text NOT NULL CHECK (role = ANY (ARRAY['OWNER', 'STAFF'])),
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT users_pkey PRIMARY KEY (id),
  CONSTRAINT users_client_id_fkey FOREIGN KEY (client_id) REFERENCES public.clients(id)
);

CREATE TABLE public.agents (
  id uuid NOT NULL DEFAULT gen_random_uuid(),
  client_id uuid NOT NULL,
  name text NOT NULL,
  model text NOT NULL,
  temperature numeric NOT NULL DEFAULT 0.2,
  max_tokens integer NOT NULL DEFAULT 500,
  enabled boolean NOT NULL DEFAULT true,
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT agents_pkey PRIMARY KEY (id),
  CONSTRAINT agents_client_id_fkey FOREIGN KEY (client_id) REFERENCES public.clients(id)
);

CREATE TABLE public.client_channels (
  id uuid NOT NULL DEFAULT gen_random_uuid(),
  client_id uuid NOT NULL,
  channel_type text NOT NULL CHECK (channel_type = ANY (ARRAY['INSTAGRAM', 'MESSENGER'])),
  external_id text NOT NULL,
  page_id text,
  access_token text NOT NULL,
  token_expires_at timestamptz,
  status text NOT NULL DEFAULT 'ACTIVE' CHECK (status = ANY (ARRAY['ACTIVE', 'DISCONNECTED'])),
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT client_channels_pkey PRIMARY KEY (id),
  CONSTRAINT client_channels_client_id_fkey FOREIGN KEY (client_id) REFERENCES public.clients(id),
  CONSTRAINT client_channels_external_unique UNIQUE (channel_type, external_id)
);

CREATE TABLE public.client_lead_fields (
  id uuid NOT NULL DEFAULT gen_random_uuid(),
  client_id uuid NOT NULL,
  field_key text NOT NULL,
  label text NOT NULL,
  field_type text NOT NULL DEFAULT 'text'
    CHECK (field_type = ANY (ARRAY['text', 'number', 'boolean', 'date'])),
  is_required boolean NOT NULL DEFAULT true,
  sort_order integer NOT NULL DEFAULT 0,
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT client_lead_fields_pkey PRIMARY KEY (id),
  CONSTRAINT client_lead_fields_client_id_fkey
    FOREIGN KEY (client_id) REFERENCES public.clients(id) ON DELETE CASCADE,
  CONSTRAINT client_lead_fields_client_field_key_unique UNIQUE (client_id, field_key)
);

CREATE TABLE public.products (
  id uuid NOT NULL DEFAULT gen_random_uuid(),
  client_id uuid NOT NULL,
  name text NOT NULL,
  description text,
  price numeric,
  category text,
  product_type business_type NOT NULL DEFAULT 'OTHER',
  -- Legacy multilingual keyword blob. No longer LLM-generated or used for
  -- search (retrieval is the embedding below); kept as an owner-editable
  -- informational field.
  search_keywords text,
  -- Native multimodal RETRIEVAL_DOCUMENT vector (text metadata + primary image
  -- aggregated into one embedding). Dimension must match
  -- GEMINI_EMBEDDING_DIMENSIONS (default 3072). Nullable: a row whose embedding
  -- failed at write time is stored anyway and re-embedded on a later edit.
  embedding vector(3072),
  status product_status NOT NULL DEFAULT 'AVAILABLE',
  image_urls text[] NOT NULL DEFAULT '{}',
  metadata jsonb NOT NULL DEFAULT '{}',
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT products_pkey PRIMARY KEY (id),
  CONSTRAINT products_client_id_fkey FOREIGN KEY (client_id) REFERENCES public.clients(id)
);

CREATE TABLE public.conversations (
  id uuid NOT NULL DEFAULT gen_random_uuid(),
  client_id uuid NOT NULL,
  client_channel_id uuid NOT NULL,
  channel channel_type NOT NULL,
  external_user_id text NOT NULL,
  state conversation_state NOT NULL DEFAULT 'NEW',
  metadata jsonb NOT NULL DEFAULT '{}',
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT conversations_pkey PRIMARY KEY (id),
  CONSTRAINT conversations_client_id_fkey FOREIGN KEY (client_id) REFERENCES public.clients(id),
  CONSTRAINT conversations_client_channel_id_fkey
    FOREIGN KEY (client_channel_id) REFERENCES public.client_channels(id),
  CONSTRAINT conversations_channel_user_unique UNIQUE (client_channel_id, external_user_id)
);

CREATE TABLE public.messages (
  id uuid NOT NULL DEFAULT gen_random_uuid(),
  conversation_id uuid NOT NULL,
  client_id uuid NOT NULL,
  channel channel_type NOT NULL,
  direction message_direction NOT NULL,
  external_message_id text,
  text text NOT NULL,
  metadata jsonb NOT NULL DEFAULT '{}',
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT messages_pkey PRIMARY KEY (id),
  CONSTRAINT messages_conversation_id_fkey
    FOREIGN KEY (conversation_id) REFERENCES public.conversations(id),
  CONSTRAINT messages_client_id_fkey FOREIGN KEY (client_id) REFERENCES public.clients(id)
);

CREATE TABLE public.leads (
  id uuid NOT NULL DEFAULT gen_random_uuid(),
  client_id uuid NOT NULL,
  conversation_id uuid NOT NULL,
  lead_type text NOT NULL DEFAULT 'LEAD'
    CHECK (lead_type = ANY (ARRAY['LEAD', 'BOOKING'])),
  lead_data jsonb NOT NULL DEFAULT '{}',
  status lead_status NOT NULL DEFAULT 'NEW',
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT leads_pkey PRIMARY KEY (id),
  CONSTRAINT leads_client_id_fkey FOREIGN KEY (client_id) REFERENCES public.clients(id),
  CONSTRAINT leads_conversation_id_fkey FOREIGN KEY (conversation_id) REFERENCES public.conversations(id)
);

CREATE TABLE public.notifications (
  id uuid NOT NULL DEFAULT gen_random_uuid(),
  client_id uuid NOT NULL,
  lead_id uuid,
  type notification_type NOT NULL,
  subject text NOT NULL,
  body text NOT NULL,
  delivered_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT notifications_pkey PRIMARY KEY (id),
  CONSTRAINT notifications_client_id_fkey FOREIGN KEY (client_id) REFERENCES public.clients(id),
  CONSTRAINT notifications_lead_id_fkey FOREIGN KEY (lead_id) REFERENCES public.leads(id)
);

CREATE TABLE public.processed_webhook_ids (
  id uuid NOT NULL DEFAULT gen_random_uuid(),
  message_id text NOT NULL,
  channel_type text NOT NULL,
  channel_identifier text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT processed_webhook_ids_pkey PRIMARY KEY (id),
  CONSTRAINT processed_webhook_ids_message_id_unique UNIQUE (channel_type, channel_identifier, message_id)
);

CREATE TABLE public.rate_limit_buckets (
  key text NOT NULL,
  count integer NOT NULL DEFAULT 0,
  reset_at timestamptz NOT NULL,
  CONSTRAINT rate_limit_buckets_pkey PRIMARY KEY (key)
);
ALTER TABLE public.rate_limit_buckets ENABLE ROW LEVEL SECURITY;

-- Atomic fixed-window rate limiter backed by a shared table, so limits hold
-- across serverless instances/cold starts. Returns true if the call is
-- within the limit (and counts it), false if the caller is over the limit.
CREATE OR REPLACE FUNCTION rate_limit_hit(p_key text, p_window_ms bigint, p_max integer)
RETURNS boolean
LANGUAGE plpgsql
AS $$
DECLARE
  v_count integer;
BEGIN
  INSERT INTO public.rate_limit_buckets AS b (key, count, reset_at)
  VALUES (p_key, 1, now() + (p_window_ms || ' milliseconds')::interval)
  ON CONFLICT (key) DO UPDATE
    SET count = CASE WHEN b.reset_at <= now() THEN 1 ELSE b.count + 1 END,
        reset_at = CASE
          WHEN b.reset_at <= now() THEN now() + (p_window_ms || ' milliseconds')::interval
          ELSE b.reset_at
        END
  RETURNING count INTO v_count;

  RETURN v_count <= p_max;
END;
$$;

CREATE INDEX idx_clients_owner_id ON public.clients(owner_id);
CREATE INDEX idx_client_channels_external ON public.client_channels(channel_type, external_id);
CREATE INDEX idx_client_lead_fields_client_id ON public.client_lead_fields(client_id);
CREATE INDEX idx_products_client_id ON public.products(client_id);
CREATE INDEX idx_products_status ON public.products(client_id, status);
CREATE INDEX idx_products_product_type ON public.products(client_id, product_type);
CREATE INDEX idx_products_metadata_gin ON public.products USING GIN (metadata jsonb_path_ops);
CREATE INDEX idx_conversations_client_id ON public.conversations(client_id);
CREATE INDEX idx_conversations_external_user ON public.conversations(external_user_id);
CREATE INDEX idx_messages_conversation_id ON public.messages(conversation_id);
CREATE INDEX idx_leads_client_id ON public.leads(client_id);
CREATE INDEX idx_leads_lead_type ON public.leads(client_id, lead_type);
CREATE INDEX idx_leads_status ON public.leads(client_id, status);
CREATE INDEX idx_notifications_client_id ON public.notifications(client_id);

CREATE OR REPLACE FUNCTION get_client_id()
RETURNS uuid
LANGUAGE sql
SECURITY DEFINER
STABLE
AS $$
  SELECT id FROM public.clients WHERE owner_id = auth.uid() LIMIT 1;
$$;

-- Atomic shallow-merge of conversation metadata (see migration
-- 20260720_merge_conversation_metadata.sql). Avoids the lost-update race of
-- an app-side read-merge-write between two concurrent messages.
CREATE OR REPLACE FUNCTION merge_conversation_metadata(p_id uuid, p_patch jsonb)
RETURNS void
LANGUAGE sql
AS $$
  UPDATE public.conversations
  SET metadata = coalesce(metadata, '{}'::jsonb) || p_patch,
      updated_at = now()
  WHERE id = p_id;
$$;

-- Semantic product retrieval. The caller embeds the customer's query as a
-- RETRIEVAL_QUERY vector and passes it here; ranking is strictly by cosine
-- similarity (pgvector's `<=>` cosine-distance operator, ordered ascending so
-- the smallest angular distance / highest similarity comes first). This
-- replaced the trigram/keyword tokenized matcher — retrieval is now on the
-- native multimodal embeddings, not on generated keyword text.
--
-- Note: a 3072-dim vector exceeds pgvector's 2000-dim ivfflat/hnsw index cap,
-- so this is an exact (sequential) cosine scan. That is fine here because the
-- scan is always constrained to a single client's catalog (idx_products_client_id),
-- which is small. Lower GEMINI_EMBEDDING_DIMENSIONS to <= 2000 and add an
-- hnsw/ivfflat index if a single client's catalog ever grows large enough to
-- need it.
CREATE OR REPLACE FUNCTION search_products(
  p_client_id uuid,
  p_query_embedding vector(3072),
  p_attributes jsonb DEFAULT NULL,
  p_match_count integer DEFAULT 8
)
RETURNS SETOF products AS $$
  SELECT p.*
  FROM products p
  WHERE p.client_id = p_client_id
    AND p.status = 'AVAILABLE'::product_status
    AND p.embedding IS NOT NULL
    AND (p_attributes IS NULL OR p.metadata @> p_attributes)
  ORDER BY p.embedding <=> p_query_embedding
  LIMIT p_match_count;
$$ LANGUAGE sql STABLE;

CREATE OR REPLACE FUNCTION list_product_categories(p_client_id uuid)
RETURNS TABLE(category text) AS $$
  SELECT DISTINCT category
  FROM products
  WHERE client_id = p_client_id
    AND status = 'AVAILABLE'
    AND category IS NOT NULL;
$$ LANGUAGE sql STABLE;

-- These tables are only ever accessed by the app through the Supabase
-- service-role key (which bypasses RLS), never by the anon/authenticated
-- client-side key. Enabling RLS with no policies is a pure defense-in-depth
-- backstop: if a future code path ever queries them with the anon/
-- authenticated key, it gets zero rows by default instead of an open table.
ALTER TABLE public.clients ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.users ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.agents ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.client_channels ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.processed_webhook_ids ENABLE ROW LEVEL SECURITY;

ALTER TABLE public.products ENABLE ROW LEVEL SECURITY;
CREATE POLICY "owners_select_products" ON public.products
  FOR SELECT USING (client_id = get_client_id());
CREATE POLICY "owners_insert_products" ON public.products
  FOR INSERT WITH CHECK (client_id = get_client_id());
CREATE POLICY "owners_update_products" ON public.products
  FOR UPDATE USING (client_id = get_client_id());
CREATE POLICY "owners_delete_products" ON public.products
  FOR DELETE USING (client_id = get_client_id());

ALTER TABLE public.client_lead_fields ENABLE ROW LEVEL SECURITY;
CREATE POLICY "owners_select_client_lead_fields" ON public.client_lead_fields
  FOR SELECT USING (client_id = get_client_id());
CREATE POLICY "owners_insert_client_lead_fields" ON public.client_lead_fields
  FOR INSERT WITH CHECK (client_id = get_client_id());
CREATE POLICY "owners_update_client_lead_fields" ON public.client_lead_fields
  FOR UPDATE USING (client_id = get_client_id());
CREATE POLICY "owners_delete_client_lead_fields" ON public.client_lead_fields
  FOR DELETE USING (client_id = get_client_id());

ALTER TABLE public.conversations ENABLE ROW LEVEL SECURITY;
CREATE POLICY "owners_select_conversations" ON public.conversations
  FOR SELECT USING (client_id = get_client_id());

ALTER TABLE public.messages ENABLE ROW LEVEL SECURITY;
CREATE POLICY "owners_select_messages" ON public.messages
  FOR SELECT USING (client_id = get_client_id());

ALTER TABLE public.leads ENABLE ROW LEVEL SECURITY;
CREATE POLICY "owners_select_leads" ON public.leads
  FOR SELECT USING (client_id = get_client_id());
CREATE POLICY "owners_update_leads" ON public.leads
  FOR UPDATE USING (client_id = get_client_id());

ALTER TABLE public.notifications ENABLE ROW LEVEL SECURITY;
CREATE POLICY "owners_select_notifications" ON public.notifications
  FOR SELECT USING (client_id = get_client_id());

GRANT ALL ON ALL TABLES IN SCHEMA public TO service_role;
GRANT ALL ON ALL SEQUENCES IN SCHEMA public TO service_role;
GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA public TO service_role;
