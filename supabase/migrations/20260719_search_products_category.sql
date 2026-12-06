-- search_products ignored the `category` column entirely — it only matched
-- name / description / search_keywords. So a category query relied on
-- name-trigram similarity, which is brittle: for the plural "hoodies", the
-- name ILIKE fails (no name contains "hoodies") and similarity('Hoodie
-- oversize noir', 'hoodies') falls below the 0.3 threshold because the longer
-- the name, the more non-matching trigrams dilute the score — so 2 of 3
-- hoodies came back while the third only surfaced on its exact name. Matching
-- (and ranking on) `category` fixes this: similarity('Hoodie','hoodies') ≈
-- 0.67, well over threshold, and every product in a category shares it, so a
-- category query returns the whole category regardless of individual name
-- length or singular/plural.
CREATE OR REPLACE FUNCTION search_products(p_client_id uuid, p_term text, p_attributes jsonb DEFAULT NULL)
RETURNS SETOF products AS $$
  SELECT *
  FROM products
  WHERE client_id = p_client_id
    AND status = 'AVAILABLE'::product_status
    AND (
      name ILIKE '%' || p_term || '%'
      OR description ILIKE '%' || p_term || '%'
      OR search_keywords ILIKE '%' || p_term || '%'
      OR category ILIKE '%' || p_term || '%'
      OR similarity(name, p_term) > 0.3
      OR similarity(coalesce(search_keywords, ''), p_term) > 0.3
      OR similarity(coalesce(category, ''), p_term) > 0.3
    )
    AND (p_attributes IS NULL OR metadata @> p_attributes)
  ORDER BY GREATEST(
    similarity(name, p_term),
    similarity(coalesce(search_keywords, ''), p_term),
    similarity(coalesce(category, ''), p_term)
  ) DESC
  LIMIT 8;
$$ LANGUAGE sql STABLE;
