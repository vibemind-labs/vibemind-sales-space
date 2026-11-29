#!/usr/bin/env bash
# Test: Netzsperren in der Betriebs-Wache (smoke.sh Abschnitt 26, wache.sh).
# Gefaelschtes sudo/docker/curl im PATH; es laeuft kein echter Pruefbefehl,
# kein Docker und kein Bot. Nur die Zeile "netzsperren" zaehlt in smoke.sh;
# fuer wache.sh steht eine Attrappe von smoke.sh in einem Schattenbaum.
set -euo pipefail
WURZEL="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
fehler() { echo "FEHLER: $*"; exit 1; }

mkdir -p "$T/bin"
# docker: kein Container da (leere Zeile + rc=1 wie das echte docker).
printf '#!/usr/bin/env bash\n[ "${1:-}" = inspect ] && echo\nexit 1\n' > "$T/bin/docker"
printf '#!/usr/bin/env bash\necho 000\nexit 7\n' > "$T/bin/curl"
# sudo: muss mit -n und dem Pruefbefehl gerufen werden; Antwort aus SP_RC/SP_AUS.
cat > "$T/bin/sudo" <<'EOF2'
#!/usr/bin/env bash
echo "$*" >> "$SP_SPUR"
[ "${1:-}" = -n ] || { echo "sudo ohne -n" >&2; exit 99; }
[ "${2:-}" = /pruef/sperren-pruefen ] || { echo "falscher Befehl" >&2; exit 98; }
[ -n "${SP_AUS:-}" ] && printf '%s\n' "$SP_AUS"
echo "sudo: Rauschen auf stderr" >&2
exit "${SP_RC:-0}"
EOF2
chmod +x "$T/bin/"*

lauf() {  # $1 = Exit des Pruefbefehls, $2 = seine Ausgabe, $3 = Argument fuer smoke.sh
  : > "$T/spur"
  PATH="$T/bin:$PATH" SP_SPUR="$T/spur" SP_RC="$1" SP_AUS="$2" SPERREN_PRUEFEN=/pruef/sperren-pruefen \
    bash "$WURZEL/deploy/smoke.sh" ${3:+"$3"} 2>&1 | grep '^netzsperren ' || true
}

# --- smoke.sh ---------------------------------------------------------------
z="$(lauf 0 "sperren-pruefen: GRUEN")"
echo "$z" | grep -q '^netzsperren  *ok$' || fehler "Exit 0 muss ok sein: $z"
grep -q '^-n /pruef/sperren-pruefen$' "$T/spur" || fehler "sudo nicht mit -n gerufen"

z="$(lauf 1 "$(printf 'Vorspann\nsperren-pruefen: ROT - FEHLT: sperre-a sperre-b')")"
echo "$z" | grep -q '^netzsperren  *ROT: sperren-pruefen: ROT - FEHLT: sperre-a sperre-b$' \
  || fehler "Exit 1 muss die Befundzeile tragen: $z"

z="$(lauf 1 "")"
echo "$z" | grep -q 'ROT: Pruefung nicht moeglich (sudo -n verweigert' \
  || fehler "Exit 1 ohne Zeile ist 'nicht moeglich', nicht 'fehlt': $z"
echo "$z" | grep -q 'FEHLT' && fehler "Exit 1 ohne Zeile darf keine fehlende Sperre behaupten"

z="$(lauf 2 "sperren-pruefen: Pruefung nicht moeglich")"
echo "$z" | grep -q 'ROT: Pruefung nicht moeglich (Exit 2): sperren-pruefen: Pruefung nicht moeglich$' \
  || fehler "Exit 2 muss ROT sein: $z"

# Anfuehrungszeichen und Backslashes kommen nicht in den Befund.
z="$(lauf 1 'sperren-pruefen: ROT - FEHLT: "x\y"')"
echo "$z" | grep -q 'FEHLT: xy$' || fehler "Zeile nicht bereinigt: $z"

# --nur-basis (Abnahmetor von update.sh): uebersprungen, sudo nie gerufen.
z="$(lauf 1 "sperren-pruefen: ROT - FEHLT: sperre-a" --nur-basis)"
echo "$z" | grep -q '^netzsperren  *uebersprungen (--nur-basis' || fehler "--nur-basis muss ueberspringen: $z"
[ -s "$T/spur" ] && fehler "--nur-basis darf sudo nicht rufen"

# --- wache.sh ---------------------------------------------------------------
S="$T/baum"; mkdir -p "$S/deploy"
cp "$WURZEL/deploy/wache.sh" "$S/deploy/wache.sh"
cat > "$S/deploy/smoke.sh" <<'EOF2'
#!/usr/bin/env bash
[ -n "${SMOKE_AUS:-}" ] && printf '%s\n' "$SMOKE_AUS"
exit "${SMOKE_RC:-0}"
EOF2
wache() { SMOKE_RC="$1" SMOKE_AUS="$2" bash "$S/deploy/wache.sh" >/dev/null; }

wache 0 "netzsperren                      ok"
[ -z "$(ls "$S/auftraege" 2>/dev/null)" ] || fehler "gruen muss still bleiben"

viele=""
for i in 1 2 3 4 5 6 7 8 9; do viele+="pruefung $i                       ROT: kaputt $i"$'\n'; done
viele+="netzsperren                      ROT: sperren-pruefen: ROT - FEHLT: sperre-a"
wache 10 "$viele"
befund="$(cat "$S"/auftraege/ergebnis-wache-*.json)"
echo "$befund" | grep -q '"typ":"wache"' || fehler "kein Befund vom Typ wache"
echo "$befund" | grep -q '"rote_pruefungen":"netzsperren  *ROT: sperren-pruefen: ROT - FEHLT: sperre-a;' \
  || fehler "Netzsperren muessen vorne im Befund stehen: $befund"
py="$(command -v python3 || command -v python)"
"$py" -c 'import json,sys; json.loads(sys.argv[1])' "$befund" || fehler "Befund ist kein gueltiges JSON"

# Innerhalb von zwei Stunden kein zweiter Befund.
wache 1 "netzsperren                      ROT: sperren-pruefen: ROT - FEHLT: sperre-b"
[ "$(ls "$S"/auftraege/ergebnis-wache-*.json | wc -l)" -eq 1 ] || fehler "Ruhe von 2 h nicht gehalten"
echo "OK"
