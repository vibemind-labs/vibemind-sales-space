#!/usr/bin/env bash
# deploy/bau-gedeckelt.sh — das Abbild sales-claw-sales-mcp:local auf der VM
# bauen, ohne sie in Speichernot zu bringen (01.12.2026).
#
# Ein ungedeckelter BuildKit-Bau hat die VM am 10.11. in Swap-Not gebracht.
# Darum: klassischer Builder mit festem Speicherdeckel, vorher messen und
# waehrend des Baus alle 5 s nachsehen. Faellt MemAvailable unter 2,5 GB oder
# SwapFree unter 1 GB, wird der Bau abgebrochen; das alte Abbild bleibt.
#
# Ersetzt in den Runbooks `$C build sales-mcp` (ein Bau genuegt, sales-ui,
# sales-post und sales-dispatch nutzen dasselbe Abbild).
set -uo pipefail

WURZEL="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$WURZEL"
ABBILD="${ABBILD:-sales-claw-sales-mcp:local}"
MEM_MIN_KB="${MEM_MIN_KB:-2621440}"     # 2,5 GB
SWAP_MIN_KB="${SWAP_MIN_KB:-1048576}"   # 1 GB
DECKEL="${DECKEL:-4g}"

wert() { awk -v k="$1:" '$1 == k { print $2 }' /proc/meminfo; }

knapp() {
  local mem swap
  mem="$(wert MemAvailable)"; swap="$(wert SwapFree)"
  echo "MemAvailable $((mem / 1024)) MB, SwapFree $((swap / 1024)) MB"
  [ "$mem" -lt "$MEM_MIN_KB" ] || [ "$swap" -lt "$SWAP_MIN_KB" ]
}

if knapp; then
  echo "ABBRUCH vor dem Bau: zu wenig Speicher frei." >&2
  exit 2
fi

DOCKER_BUILDKIT=0 docker build --memory="$DECKEL" --memory-swap="$DECKEL" \
  -t "$ABBILD" sales-mcp &
BAU=$!

while kill -0 "$BAU" 2>/dev/null; do
  sleep 5
  if knapp >/dev/null; then
    knapp >&2
    echo "ABBRUCH waehrend des Baus: Speicher knapp, Bau wird beendet." >&2
    kill "$BAU" 2>/dev/null
    wait "$BAU" 2>/dev/null
    exit 3
  fi
done
wait "$BAU"
STATUS=$?
echo "Nach dem Bau: $(knapp)"
[ "$STATUS" -eq 0 ] && echo "Bau fertig: $ABBILD" || echo "Bau gescheitert (Exit $STATUS)." >&2
exit "$STATUS"
