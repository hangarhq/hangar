#!/usr/bin/env bash
# POC measurements: boot time and density.
# Usage: MICROVM_API_KEY=... ./bench.sh [vm_count]   (default 20; ramp up gradually to 100, then 200)
# Use an admin key (no per-customer quota) or a customer whose quota covers N VMs.
set -euo pipefail
N="${1:-20}"
URL="${MICROVM_URL:-http://127.0.0.1:8080}"
AUTH="Authorization: Bearer ${MICROVM_API_KEY:?MICROVM_API_KEY is missing}"

echo "Free RAM before: $(free -m | awk '/Mem:/{print $7}') MB"
IDS=()
for i in $(seq 1 "$N"); do
  R="$(curl -fsS -X POST -H "$AUTH" -H 'Content-Type: application/json' -d '{"mem_mib":1024}' "$URL/vms")"
  ID="$(echo "$R" | jq -r .id)"; IDS+=("$ID")
  echo "VM $i/$N  id=$ID  boot=$(echo "$R" | jq -r .boot_ms) ms"
done
echo "Free RAM with $N VMs: $(free -m | awk '/Mem:/{print $7}') MB"

echo "Exec test:"
curl -fsS -X POST -H "$AUTH" -H 'Content-Type: application/json' \
  -d '{"cmd":"python3 -c \"print(sum(range(10**6)))\""}' "$URL/vms/${IDS[0]}/exec" | jq .

echo "Pause / resume test:"
T0=$(date +%s%3N); curl -fsS -X POST -H "$AUTH" "$URL/vms/${IDS[0]}/pause" >/dev/null
curl -fsS -X POST -H "$AUTH" "$URL/vms/${IDS[0]}/resume" >/dev/null; T1=$(date +%s%3N)
echo "pause + resume: $((T1-T0)) ms"

echo "Hibernate (disk snapshot) / wake test:"
curl -fsS -X POST -H "$AUTH" "$URL/vms/${IDS[0]}/hibernate" >/dev/null
echo "Free RAM after hibernating one VM: $(free -m | awk '/Mem:/{print $7}') MB"
curl -fsS -X POST -H "$AUTH" "$URL/vms/${IDS[0]}/resume" | jq '{state, restore_ms}'

read -r -p "Destroy the $N VMs? [y/N] " OK
if [ "$OK" = "y" ]; then
  for ID in "${IDS[@]}"; do curl -fsS -X DELETE -H "$AUTH" "$URL/vms/$ID" >/dev/null; done
  curl -fsS -H "$AUTH" "$URL/usage" | jq .
fi
