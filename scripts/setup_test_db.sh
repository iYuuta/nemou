#!/usr/bin/env bash
# Stand up a local Postgres+pgvector for the integration tests, apply the
# prelude (Supabase stubs) + schema.sql, and print the URL to export.
#
#   ./scripts/setup_test_db.sh
#   export NEMOU_TEST_DATABASE_URL='postgresql://postgres:postgres@127.0.0.1:55432/postgres'
#   pytest tests/integration -v
#
# Tear down with:  docker rm -f nemou_pg
set -euo pipefail

NAME=nemou_pg
PORT=55432
ROOT="$(cd "$(dirname "$0")/.." && pwd)"

docker rm -f "$NAME" >/dev/null 2>&1 || true
docker run -d --name "$NAME" -e POSTGRES_PASSWORD=postgres -p "${PORT}:5432" \
  pgvector/pgvector:pg16 >/dev/null

echo "waiting for postgres..."
for _ in $(seq 1 30); do
  if docker exec "$NAME" pg_isready -U postgres >/dev/null 2>&1; then break; fi
  sleep 1
done

docker exec -i "$NAME" psql -U postgres -q -d postgres < "$ROOT/tests/integration/_prelude.sql"
docker exec -i "$NAME" psql -U postgres -v ON_ERROR_STOP=1 -q -d postgres < "$ROOT/supabase/schema.sql"

echo "ready. export:"
echo "  export NEMOU_TEST_DATABASE_URL='postgresql://postgres:postgres@127.0.0.1:${PORT}/postgres'"
