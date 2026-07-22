#!/usr/bin/env bash
# Smoke-test a running stack (used by CI and runnable locally against a live API).
# Exercises the deploy-critical paths: migrations applied, API serving, admin gate,
# and a key minted via the API working cross-process against Postgres.
set -euo pipefail

BASE="${BASE:-http://localhost:8000}"
ADMIN="${ADMIN_TOKEN:-ci-admin-token}"

say() { printf '  \033[36m%s\033[0m\n' "$1"; }

say "health"
curl -fsS "$BASE/health" | grep -q '"status":"ok"'

say "auth required (401 without key)"
[ "$(curl -s -o /dev/null -w '%{http_code}' "$BASE/v1/usage")" = "401" ]

say "mint a key via the admin API"
KEY=$(curl -fsS -X POST "$BASE/v1/admin/keys" \
  -H "X-Admin-Token: $ADMIN" -H 'content-type: application/json' \
  -d '{"email":"ci@example.com","plan":"pro"}' \
  | python3 -c 'import sys,json; print(json.load(sys.stdin)["key"])')
[ -n "$KEY" ]

say "key works cross-process (Postgres-backed)"
curl -fsS "$BASE/v1/usage" -H "X-API-Key: $KEY" | grep -q '"plan":"pro"'

say "catalog served from the registry"
curl -fsS "$BASE/v1/catalog" -H "X-API-Key: $KEY" | grep -q '"roe"'

say "rank reaches ClickHouse (empty -> 200)"
curl -fsS "$BASE/v1/rank?metric=roe" -H "X-API-Key: $KEY" | grep -q '"results"'

say "admin job-status reaches Postgres"
curl -fsS "$BASE/v1/admin/jobs" -H "X-Admin-Token: $ADMIN" | grep -q '"jobs"'

printf '\033[32mSMOKE OK\033[0m\n'
