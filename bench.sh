#!/usr/bin/env bash
# Mesures du POC : temps de démarrage et densité.
# Usage : MICROVM_API_KEY=... ./bench.sh [nombre_de_vm]   (défaut 20, monter progressivement jusqu'à 100 puis 200)
# Utiliser une clé admin (sans quota par client) ou un client dont le quota couvre N VM.
set -euo pipefail
N="${1:-20}"
URL="${MICROVM_URL:-http://127.0.0.1:8080}"
AUTH="Authorization: Bearer ${MICROVM_API_KEY:?MICROVM_API_KEY manquante}"

echo "RAM libre avant : $(free -m | awk '/Mem:/{print $7}') Mo"
IDS=()
for i in $(seq 1 "$N"); do
  R="$(curl -fsS -X POST -H "$AUTH" -H 'Content-Type: application/json' -d '{"mem_mib":1024}' "$URL/vms")"
  ID="$(echo "$R" | jq -r .id)"; IDS+=("$ID")
  echo "VM $i/$N  id=$ID  démarrage=$(echo "$R" | jq -r .boot_ms) ms"
done
echo "RAM libre avec $N VM : $(free -m | awk '/Mem:/{print $7}') Mo"

echo "Test d'exécution :"
curl -fsS -X POST -H "$AUTH" -H 'Content-Type: application/json' \
  -d '{"cmd":"python3 -c \"print(sum(range(10**6)))\""}' "$URL/vms/${IDS[0]}/exec" | jq .

echo "Test pause / reprise :"
T0=$(date +%s%3N); curl -fsS -X POST -H "$AUTH" "$URL/vms/${IDS[0]}/pause" >/dev/null
curl -fsS -X POST -H "$AUTH" "$URL/vms/${IDS[0]}/resume" >/dev/null; T1=$(date +%s%3N)
echo "pause + reprise : $((T1-T0)) ms"

echo "Test hibernation (snapshot disque) / réveil :"
curl -fsS -X POST -H "$AUTH" "$URL/vms/${IDS[0]}/hibernate" >/dev/null
echo "RAM libre après hibernation d'une VM : $(free -m | awk '/Mem:/{print $7}') Mo"
curl -fsS -X POST -H "$AUTH" "$URL/vms/${IDS[0]}/resume" | jq '{state, restore_ms}'

read -r -p "Détruire les $N VM ? [o/N] " OK
if [ "$OK" = "o" ]; then
  for ID in "${IDS[@]}"; do curl -fsS -X DELETE -H "$AUTH" "$URL/vms/$ID" >/dev/null; done
  curl -fsS -H "$AUTH" "$URL/usage" | jq .
fi
