#!/usr/bin/env bash
# Smoke test for the deployed legalbot container (or a local run).
#
# Usage:
#   scripts/smoke_test.sh http://<AlbDnsName>          # deployed
#   scripts/smoke_test.sh http://localhost:8000        # local docker run
#   scripts/smoke_test.sh                              # reads AlbDnsName from the LegalbotService stack
#
# Checks: health, the chat page, real answers with sources, refusals (off-topic,
# unknown contract) and input validation. Exit code 0 = all checks passed, 1 = something failed,
# so CI can use it later. Answers to clause questions are printed for you to read.

set -u
BASE="${1:-}"
if [ -z "$BASE" ]; then
  DNS=$(aws cloudformation describe-stacks --stack-name LegalbotService --region ap-southeast-2 \
        --query "Stacks[0].Outputs[?OutputKey=='AlbDnsName'].OutputValue" --output text 2>/dev/null)
  [ -z "$DNS" ] || [ "$DNS" = "None" ] && { echo "LegalbotService is not deployed; pass a URL"; exit 2; }
  BASE="http://$DNS"
fi
BASE="${BASE%/}"
C="ENERGOUSCORP_03_16_2017-EX-10.24-STRATEGIC ALLIANCE AGREEMENT"
NOT_FOUND="Not found in the retrieved excerpts."
OFF_TOPIC="I can only answer questions about the loaded contracts."
PASS=0; FAIL=0

ok()   { PASS=$((PASS+1)); echo "  PASS  $1"; }
bad()  { FAIL=$((FAIL+1)); echo "  FAIL  $1"; [ -n "${2:-}" ] && echo "        $2"; }

# request METHOD PATH [JSON] -> sets CODE and BODY
request() {
  local out
  if [ -n "${3:-}" ]; then
    out=$(curl -sS -m 90 -X "$1" "$BASE$2" -H "Content-Type: application/json" -d "$3" -w $'\n%{http_code}' 2>&1)
  else
    out=$(curl -sS -m 15 -X "$1" "$BASE$2" -w $'\n%{http_code}' 2>&1)
  fi
  CODE="${out##*$'\n'}"; BODY="${out%$'\n'*}"
}

payload() { python3 -c 'import json,sys; print(json.dumps({"question": sys.argv[1], "contract": sys.argv[2]}))' "$1" "$2"; }
field()   { printf '%s' "$BODY" | python3 -c 'import json,sys
try: d=json.load(sys.stdin)
except Exception: print(""); sys.exit()
v=d.get(sys.argv[1], "")
print(len(v) if isinstance(v, list) else v)' "$1"; }

echo "Testing $BASE"

echo "[infrastructure]"
request GET /health
if [ "$CODE" = "200" ] && [ "$(field status)" = "ok" ]; then ok "GET /health"
else bad "GET /health -> $CODE" "${BODY:0:200}  (timeout = firewall/IP; 503 = containers unhealthy)"; fi

request GET /
if [ "$CODE" = "200" ] && printf '%s' "$BODY" | grep -q "Legal contract assistant"; then ok "GET / serves the chat page"
else bad "GET / -> $CODE"; fi

echo "[answers]"
request POST /chat "$(payload "What is the governing law?" "$C")"
ANS=$(field answer)
if [ "$CODE" = "200" ] && [ -n "$ANS" ] && [ "$(field sources)" -gt 0 ] && [ -n "$(field disclaimer)" ] \
   && ! printf '%s' "$ANS" | grep -qF "$NOT_FOUND"; then ok "governing law: answered with sources"
else bad "governing law -> $CODE" "${ANS:-$BODY}"; fi
echo "        A: ${ANS:0:300}"

echo "[refusals]"
request POST /chat "$(payload "What is the capital of France?" "$C")"
if [ "$CODE" = "200" ] && field answer | grep -qF "$OFF_TOPIC"; then ok "off-topic question is refused"
else bad "off-topic -> $CODE" "$(field answer)"; fi

request POST /chat "$(payload "What is the governing law?" "DOES_NOT_EXIST")"
if [ "$CODE" = "200" ] && field answer | grep -qF "$NOT_FOUND"; then ok "unknown contract -> not found"
else bad "unknown contract -> $CODE" "$(field answer)"; fi

echo "[validation]"
request POST /chat '{}'
[ "$CODE" = "422" ] && ok "missing question -> 422" || bad "missing question -> $CODE (expected 422)"
request POST /chat "$(payload "$(printf 'x%.0s' $(seq 1 1001))" "")"
[ "$CODE" = "422" ] && ok "question over 1000 chars -> 422" || bad "long question -> $CODE (expected 422)"

echo "[clause questions: read these answers yourself]"
for q in "Does this agreement allow termination for convenience? Under what notice?" \
         "Does this agreement include a most favored nation clause?" \
         "Is there a liquidated damages provision?" \
         "Does this agreement include source code escrow?"; do
  request POST /chat "$(payload "$q" "$C")"
  echo "  Q: $q"
  echo "     A ($CODE): $(field answer | head -c 300)"
done

echo
echo "Result: $PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
