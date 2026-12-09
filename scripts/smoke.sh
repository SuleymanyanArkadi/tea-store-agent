#!/usr/bin/env bash
# Checks the API end to end. Usage: scripts/smoke.sh [base_url]
# Reads API_KEY from .env (never printed). Start the server first:
#   uv run uvicorn app.main:app
set -u
BASE="${1:-http://127.0.0.1:8000}"
KEY=$(grep -E '^API_KEY=' .env | head -1 | cut -d= -f2- | tr -d "\"'")

check() {  # check "<description>" "<expected code>" curl-args...
  local name="$1" want="$2"; shift 2
  local got
  got=$(curl -s -o /dev/null -w '%{http_code}' "$@")
  if [ "$got" = "$want" ]; then echo "PASS  $name ($got)"; else echo "FAIL  $name: expected $want, got $got"; fi
}

check "health is open"                    200 "$BASE/health"
check "order without key is refused"      401 "$BASE/orders/T-1002?customer_id=tg-100"
check "order with a wrong key is refused" 401 -H "X-API-Key: wrong" "$BASE/orders/T-1002?customer_id=tg-100"
check "known order"                       200 -H "X-API-Key: $KEY" "$BASE/orders/T-1002?customer_id=tg-100"
check "unknown order"                     404 -H "X-API-Key: $KEY" "$BASE/orders/T-9999?customer_id=tg-100"
check "someone else's order looks unknown" 404 -H "X-API-Key: $KEY" "$BASE/orders/T-1002?customer_id=tg-200"
check "chat without key is refused"       401 -X POST -H "Content-Type: application/json" \
  -d '{"conversation_id":"s1","customer_id":"tg-100","message":"hi"}' "$BASE/chat"
check "empty message is rejected"         422 -X POST -H "X-API-Key: $KEY" -H "Content-Type: application/json" \
  -d '{"conversation_id":"s1","customer_id":"tg-100","message":""}' "$BASE/chat"
check "chat works"                        200 -X POST -H "X-API-Key: $KEY" -H "Content-Type: application/json" \
  -d '{"conversation_id":"s1","customer_id":"tg-100","message":"Where is T-1002?"}' "$BASE/chat"
