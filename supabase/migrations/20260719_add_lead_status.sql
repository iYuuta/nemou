-- Leads previously had no lifecycle state: a row was created at handoff and
-- never updated. The dashboard leads page now lets the owner move a lead
-- through a pipeline (contacted -> confirmed -> paid, or lost), which requires
-- a mutable status plus an updated_at to measure time-in-status / time-to-close
-- and to compute conversion rate (paid / total).
CREATE TYPE lead_status AS ENUM ('NEW', 'CONTACTED', 'CONFIRMED', 'PAID', 'LOST');

ALTER TABLE public.leads
  ADD COLUMN IF NOT EXISTS status lead_status NOT NULL DEFAULT 'NEW',
  ADD COLUMN IF NOT EXISTS updated_at timestamptz NOT NULL DEFAULT now();

-- Dashboard filters/aggregations group leads by status per client.
CREATE INDEX IF NOT EXISTS idx_leads_status ON public.leads(client_id, status);

-- Defense-in-depth only (the app writes leads via the service-role key, which
-- bypasses RLS): mirror the existing owners_select_leads policy so that if a
-- future code path ever updates leads with the anon/authenticated key, it can
-- only touch its own tenant's rows. Leads are never created by owners directly
-- (only by the webhook pipeline), so no INSERT policy is added.
DROP POLICY IF EXISTS "owners_update_leads" ON public.leads;
CREATE POLICY "owners_update_leads" ON public.leads
  FOR UPDATE USING (client_id = get_client_id());
