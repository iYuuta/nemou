-- Multi-word queries matched the whole phrase as one unit, so a natural query
-- like "light wash denim jeans" never found a product named "Jean ..." in
-- category "Jean":
--   * category ILIKE '%light wash denim jeans%'  -> asks if the SHORT category
--     value contains the LONG phrase (backwards) -> no match.
--   * similarity('Jean', 'light wash denim jeans') -> the long phrase has ~19
--     trigrams and 'jean' shares only 2-3, so the score is far under 0.3. The
--     longer the customer's phrase, the worse this gets.
-- Fix: also match PER TOKEN. The term is split into words (>= 3 chars, so
-- stop-words like "of"/"a" are dropped), and a product matches if any single
-- token hits its name/category/keywords by substring OR trigram similarity.
-- similarity('Jean','jeans') ~= 0.57 (> 0.4), so "jeans" now finds the "Jean"
-- category regardless of how many other descriptive words surround it. Whole-
-- phrase matches are kept first and still drive ranking (best signal), with a
-- per-token similarity folded into the ORDER BY as a tie-breaker.
CREATE OR REPLACE FUNCTION search_products(p_client_id uuid, p_term text, p_attributes jsonb DEFAULT NULL)
RETURNS SETOF products AS $$
  WITH tokens AS (
    SELECT DISTINCT tok
    FROM unnest(
      string_to_array(lower(regexp_replace(p_term, '[^a-z0-9]+', ' ', 'gi')), ' ')
    ) AS tok
    WHERE length(tok) >= 3
  )
  SELECT p.*
  FROM products p
  WHERE p.client_id = p_client_id
    AND p.status = 'AVAILABLE'::product_status
    AND (
      -- Whole-phrase matches: the strongest signal, kept as-is.
      p.name ILIKE '%' || p_term || '%'
      OR p.description ILIKE '%' || p_term || '%'
      OR p.search_keywords ILIKE '%' || p_term || '%'
      OR p.category ILIKE '%' || p_term || '%'
      OR similarity(p.name, p_term) > 0.3
      OR similarity(coalesce(p.search_keywords, ''), p_term) > 0.3
      OR similarity(coalesce(p.category, ''), p_term) > 0.3
      -- Per-token matches: rescues a short name/category value from a long
      -- descriptive phrase.
      OR EXISTS (
        SELECT 1 FROM tokens t
        WHERE p.name ILIKE '%' || t.tok || '%'
          OR p.category ILIKE '%' || t.tok || '%'
          OR p.search_keywords ILIKE '%' || t.tok || '%'
          OR p.description ILIKE '%' || t.tok || '%'
          OR similarity(p.name, t.tok) > 0.4
          OR similarity(coalesce(p.category, ''), t.tok) > 0.4
          OR similarity(coalesce(p.search_keywords, ''), t.tok) > 0.4
      )
    )
    AND (p_attributes IS NULL OR p.metadata @> p_attributes)
  ORDER BY GREATEST(
    similarity(p.name, p_term),
    similarity(coalesce(p.search_keywords, ''), p_term),
    similarity(coalesce(p.category, ''), p_term),
    coalesce(
      (SELECT max(GREATEST(
        similarity(p.name, t.tok),
        similarity(coalesce(p.category, ''), t.tok),
        similarity(coalesce(p.search_keywords, ''), t.tok)
      )) FROM tokens t),
      0
    )
  ) DESC
  LIMIT 8;
$$ LANGUAGE sql STABLE;
