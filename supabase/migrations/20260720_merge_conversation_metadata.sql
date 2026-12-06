-- Atomic shallow-merge of conversation metadata, replacing the app-side
-- read-merge-write in updateMetadata (which could lose one of two concurrent
-- messages' writes for the same customer). `||` on jsonb is a top-level-key
-- merge, matching the previous JS spread semantics — just done in one
-- statement under the row lock so concurrent turns can't clobber each other.
CREATE OR REPLACE FUNCTION merge_conversation_metadata(p_id uuid, p_patch jsonb)
RETURNS void
LANGUAGE sql
AS $$
  UPDATE public.conversations
  SET metadata = coalesce(metadata, '{}'::jsonb) || p_patch,
      updated_at = now()
  WHERE id = p_id;
$$;
