-- Migrate product-catalog retrieval from trigram/keyword matching to native
-- multimodal embeddings.
--
-- Before: products stored an LLM-generated multilingual `search_keywords` blob
-- and search_products(uuid, text, jsonb) matched the raw customer term against
-- name/category/keywords via ILIKE + trigram similarity (whole-phrase + per
-- token). This missed paraphrases, cross-language intent, and anything the
-- keyword generator didn't happen to emit.
--
-- After: each product carries one RETRIEVAL_DOCUMENT embedding (text metadata +
-- primary image aggregated into a single vector via gemini-embedding-2), the
-- customer query is embedded as a RETRIEVAL_QUERY vector, and ranking is
-- strictly cosine similarity. `search_keywords` is retained as an
-- informational column but no longer drives search.

CREATE EXTENSION IF NOT EXISTS vector;

-- Dimension must match GEMINI_EMBEDDING_DIMENSIONS (default 3072). If you embed
-- at a lower output_dimensionality (e.g. 768/1536), change vector(3072) here
-- and in the function signature below to match.
ALTER TABLE public.products
  ADD COLUMN IF NOT EXISTS embedding vector(3072);

-- Keyword trigram index is dead now that search no longer touches
-- search_keywords.
DROP INDEX IF EXISTS idx_products_search_keywords_trgm;

-- The signature changes (p_term text -> p_query_embedding vector), so a plain
-- CREATE OR REPLACE would create a second overload rather than replace. Drop
-- the old function (both the tokenized and any earlier variant) explicitly.
DROP FUNCTION IF EXISTS search_products(uuid, text, jsonb);

-- Cosine-similarity retrieval. `<=>` is pgvector's cosine distance; ordering
-- ascending puts the smallest angle (highest similarity) first. Always scoped
-- to one client's (small) catalog, so the exact scan is cheap even though a
-- 3072-dim vector is above pgvector's 2000-dim ivfflat/hnsw index cap.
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
