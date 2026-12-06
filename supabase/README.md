# Supabase schema (synced copy)

⚠️ **This is a synced copy, not the authority.** The Postgres schema is shared
with the `chat-bot-platform` (Next.js dashboard) project, which is the source of
truth for DDL and migrations. These files were copied verbatim from
`chat-bot-platform/supabase/` so this service is self-contained and can stand up
a local/test database on its own.

**`schema.sql`** is the authoritative consolidated schema (final state). The
`migrations/` folder is the historical evolution — note that some migrations are
superseded by later ones (e.g. the trigram/tokenized `search_products` variants
were replaced by the multimodal-embedding version); `schema.sql` already
reflects the final state.

## Keeping in sync

When the dashboard repo changes the schema, re-copy both `schema.sql` and any
new migration here. Do **not** edit these files independently — divergence
between the two copies against the same live Postgres is a bug waiting to
happen. To re-sync:

```bash
cp ../chat-bot-platform/supabase/schema.sql supabase/schema.sql
cp ../chat-bot-platform/supabase/migrations/*.sql supabase/migrations/
```

## Extensions required

`schema.sql` needs `pg_trgm` and `vector` (pgvector). For local/test Postgres
use an image that bundles pgvector, e.g. `pgvector/pgvector:pg16`.
