#!/usr/bin/env bash
# deploy/post-besitzer-anbinden.sh — Gateway des Besitzer-Chats einrichten
# (Post-Assistent 3c, Weg 3: eigener Container, eigenes Env, eigenes
# Dateisystem, eigenes Token). Spec:
# docs/superpowers/specs/2026-11-24-openclaw-besitzer-pruefung.md
#
#   bash deploy/post-besitzer-anbinden.sh [laden] --pruefen     # nur lesen (Vorgabe)
#   bash deploy/post-besitzer-anbinden.sh [laden] --saat        # Konfiguration saeen
#   bash deploy/post-besitzer-anbinden.sh [laden] --whatsapp    # WhatsApp-Anmeldung umziehen
#   bash deploy/post-besitzer-anbinden.sh [laden] --workspace   # Arbeitsbereich erneuern
#
# Reihenfolge und Betreiber-OK je Schritt: Runbook "Post-Assistent 3c/3d
# ausrollen". Dieses Skript startet und stoppt KEINEN Container.
#
# --saat (neuer Gateway ERZEUGT, aber NICHT gestartet: `up --no-start`):
#   1. POST_BESITZER_MCP_SCHLUESSEL in der .env erzeugen, falls er fehlt
#      (openssl, ohne Ausgabe)
#   2. ABBRUCH, wenn der alte Gateway (<laden>-claw) den Schluessel im Env hat
#   3. ABBRUCH, wenn WhatsApp im alten Gateway nicht auf allowlist/Gruppen aus
#      steht: im neuen Gateway erreicht jede erlaubte Nummer private Post
#   4. openclaw.json aus der LAUFENDEN Konfiguration des alten Gateways bauen:
#      eigenes Token, bind loopback, HTTP-Endpunkte aus, nur Agent `besitzer`
#      (Modell/Werkzeuge wie `main`, dazu tools.deny sales__post_*), MCP-Server
#      `post-besitzer` mit Header als Env-Verweis (kein Klartext)
#   5. Modell-Anmeldung von `main` (auth-profiles.json) und Arbeitsbereich
#      (config/workspace + deploy/post-besitzer-workspace/AGENTS-besitzer.md)
#   Alles geht als tar-Strom ins Volumen (kurzer Helfer aus demselben Abbild,
#   ohne Netz); nichts davon landet auf der Platte des Hosts oder in einer Ausgabe. Hat der neue Gateway schon
#   ein openclaw.json, wird NICHTS ueberschrieben.
#
# --whatsapp (alter Kanal AUS, neuer Gateway gestoppt): die Anmeldedaten
#   credentials/whatsapp als tar-Strom vom alten in den neuen Container. Die
#   alten bleiben liegen (Rueckweg), der alte Kanal bleibt aus.
#
# Nie in einer Ausgabe: Schluessel, Token, Nummern, Mailinhalte.
set +x
set -euo pipefail
export LC_ALL=C

WURZEL="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$WURZEL"
PRAEFIX="sales"; MODUS="--pruefen"
for a in "$@"; do
  case "$a" in
    --pruefen|--saat|--whatsapp|--workspace) MODUS="$a" ;;
    *) PRAEFIX="$a" ;;
  esac
done
if ! [[ $PRAEFIX =~ ^[a-z][a-z0-9_]{0,30}$ ]]; then
  echo "Aufruf: $0 [laden-praefix] [--pruefen|--saat|--whatsapp|--workspace]" >&2; exit 2
fi
ALT="${PRAEFIX}-claw"
NEU="${PRAEFIX}-besitzer-claw"
PMCP="${PRAEFIX}-post-mcp"
OC=/home/node/.openclaw
if [ "$PRAEFIX" = "sales" ]; then
  ENV_DATEI="$WURZEL/.env"
else
  ENV_DATEI="$WURZEL/deploy/laeden/$PRAEFIX.env"
fi
[ -f "$ENV_DATEI" ] || { echo "FEHLT: $ENV_DATEI" >&2; exit 1; }

zustand() { docker inspect -f '{{.State.Status}}' "$1" 2>/dev/null || echo fehlt; }
hat_schluessel_im_env() {
  # Nur die NAMEN der Variablen, nie Werte.
  docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$1" 2>/dev/null \
    | cut -d= -f1 | grep -Fxq POST_BESITZER_MCP_SCHLUESSEL
}

BESITZER="$(grep -E '^POST_BESITZER=' "$ENV_DATEI" | tail -n 1 | cut -d= -f2- | tr -d '\r[:space:]"' || true)"
if [ -z "$BESITZER" ]; then
  echo "ABBRUCH: POST_BESITZER ist in $(basename "$ENV_DATEI") leer - nichts geaendert." >&2; exit 1
fi

# ----------------------------------------------------------------- --pruefen
pruefen() {
  local rot=0
  zeile() { printf '  %-44s %s\n' "$1" "$2"; [ "$2" = ok ] || rot=1; }
  echo "Pruefung Besitzer-Chat ($PRAEFIX)"
  if grep -Eq '^POST_BESITZER_MCP_SCHLUESSEL=.{32,}' "$ENV_DATEI"; then
    zeile "Schluessel in der .env" ok; else zeile "Schluessel in der .env" fehlt; fi
  if [ "$(zustand "$ALT")" = fehlt ]; then zeile "alter Gateway $ALT" fehlt
  elif hat_schluessel_im_env "$ALT"; then zeile "alter Gateway ohne Schluessel" abweichend
  else zeile "alter Gateway ohne Schluessel" ok; fi
  if [ "$(zustand "$PMCP")" = running ]; then zeile "$PMCP laeuft" ok; else zeile "$PMCP laeuft" fehlt; fi
  if [ "$(zustand "$ALT")" = running ]; then
    if docker exec "$ALT" getent hosts "$PMCP" >/dev/null 2>&1; then
      zeile "alter Gateway erreicht $PMCP nicht" abweichend
    else zeile "alter Gateway erreicht $PMCP nicht" ok; fi
  fi
  if [ "$(zustand "$NEU")" = fehlt ]; then zeile "neuer Gateway $NEU" fehlt; echo; return 1; fi
  if [ -z "$(docker inspect -f '{{range $p, $b := .HostConfig.PortBindings}}{{$p}}{{end}}' "$NEU")" ]; then
    zeile "neuer Gateway ohne Port nach aussen" ok; else zeile "neuer Gateway ohne Port nach aussen" abweichend; fi
  if [ "$(zustand "$NEU")" != running ]; then zeile "neuer Gateway laeuft" fehlt; echo; return 1; fi
  # Konfiguration im neuen Gateway: nur ja/nein-Werte verlassen den Container.
  docker exec "$NEU" node -e '
    const fs = require("node:fs");
    let c = {};
    try { c = JSON.parse(fs.readFileSync("'"$OC"'/openclaw.json", "utf8")); } catch (e) {}
    const g = c.gateway || {};
    const liste = (c.agents && c.agents.list) || [];
    const b = liste.find((a) => a && a.id === "besitzer");
    const deny = (b && b.tools && b.tools.deny) || [];
    const s = (c.mcp && c.mcp.servers && c.mcp.servers["post-besitzer"]) || {};
    const kopf = (s.headers || {})["X-Post-Besitzer-Schluessel"];
    const wa = (c.channels && c.channels.whatsapp) || {};
    const zeilen = [
      ["bind loopback", g.bind === "loopback"],
      ["Token-Anmeldung", !!(g.auth && g.auth.mode === "token" && g.auth.token)],
      ["HTTP chatCompletions aus", !(((g.http || {}).endpoints || {}).chatCompletions || {}).enabled],
      ["nur Agent besitzer", liste.length === 1 && !!b],
      ["besitzer sperrt sales__post_*", ["sales__post_suchen", "sales__post_mail_lesen",
        "sales__post_uebersicht"].every((n) => deny.includes(n))],
      ["MCP post-besitzer eingetragen", typeof s.url === "string" && s.url.includes(":8766/mcp")],
      ["Schluessel als Env-Verweis", kopf === "${POST_BESITZER_MCP_SCHLUESSEL}"],
      ["WhatsApp allowlist, Gruppen aus", wa.dmPolicy === "allowlist" && wa.groupPolicy === "disabled"],
    ];
    for (const [n, ok] of zeilen) console.log(n + "\t" + (ok ? "ok" : "abweichend"));
  ' 2>/dev/null | while IFS=$'\t' read -r n w; do printf '  %-44s %s\n' "$n" "$w"; done
  if docker exec "$NEU" node -e '
    const c = JSON.parse(require("node:fs").readFileSync("'"$OC"'/openclaw.json", "utf8"));
    const wa = (c.channels && c.channels.whatsapp) || {};
    const b = ((c.agents && c.agents.list) || []).find((a) => a && a.id === "besitzer");
    const deny = (b && b.tools && b.tools.deny) || [];
    const ok = c.gateway && c.gateway.bind === "loopback" && wa.dmPolicy === "allowlist"
      && wa.groupPolicy === "disabled" && deny.includes("sales__post_suchen");
    process.exit(ok ? 0 : 1);' >/dev/null 2>&1; then :; else rot=1; fi
  # Werkzeuge des privaten Zugangs: nur die Namen.
  local werkzeuge
  werkzeuge="$(docker exec "$NEU" openclaw mcp probe post-besitzer --json 2>/dev/null \
    | grep -oE '"(post-besitzer__)?post_(suchen|mail_lesen|uebersicht)"' | sort -u | wc -l || true)"
  if [ "${werkzeuge:-0}" -ge 3 ]; then zeile "privater Zugang liefert 3 Werkzeuge" ok
  else zeile "privater Zugang liefert 3 Werkzeuge" fehlt; fi
  # WhatsApp: genau ein Gateway mit eingeschaltetem Kanal.
  local wa_alt wa_neu
  wa_alt="$(docker exec "$ALT" node -e 'const c=JSON.parse(require("node:fs").readFileSync("'"$OC"'/openclaw.json","utf8"));console.log(((c.channels||{}).whatsapp||{}).enabled===false?"aus":"an")' 2>/dev/null || echo unbekannt)"
  wa_neu="$(docker exec "$NEU" node -e 'const c=JSON.parse(require("node:fs").readFileSync("'"$OC"'/openclaw.json","utf8"));console.log(((c.channels||{}).whatsapp||{}).enabled===false?"aus":"an")' 2>/dev/null || echo unbekannt)"
  echo "  WhatsApp-Kanal: alt $wa_alt, neu $wa_neu"
  [ "$wa_alt" = an ] && [ "$wa_neu" = an ] && { echo "  ROT: Kanal in BEIDEN Gateways an (zwei Baileys-Sitzungen)" >&2; rot=1; }
  # Cron: nur Namen und Agent.
  echo "  Cron im neuen Gateway:"
  docker exec "$NEU" openclaw cron list --json 2>/dev/null | python3 -c '
import json, sys
try: jobs = json.load(sys.stdin).get("jobs", [])
except Exception: jobs = []
for j in jobs:
    print("    %-34s %s" % (j.get("name") or "?", j.get("agentId") or "?"))
' || true
  echo
  return $rot
}

if [ "$MODUS" = "--pruefen" ]; then
  if pruefen; then echo "Alles ok."; exit 0; else echo "Nicht alles ok (siehe oben)." >&2; exit 3; fi
fi

# ----------------------------------------------------------------- Arbeitsbereich
workspace_tar() {
  # tar-Strom: workspace/ = config/workspace + Zusatz an AGENTS.md. Eigentuemer
  # wie der Benutzer, unter dem der alte Gateway laeuft (id -u/-g im Container).
  local uidgid; uidgid="$(docker exec "$ALT" sh -c 'echo "$(id -u):$(id -g)"')"
  python3 - "$WURZEL" "$uidgid" <<'PYEOF'
import io, sys, tarfile, time
from pathlib import Path
wurzel, uidgid = Path(sys.argv[1]), sys.argv[2]
uid, gid = (int(x) for x in uidgid.split(":"))
quelle = wurzel / "config" / "workspace"
zusatz = (wurzel / "deploy" / "post-besitzer-workspace" / "AGENTS-besitzer.md").read_bytes()
t = tarfile.open(fileobj=sys.stdout.buffer, mode="w|")
def rein(name, daten, modus=0o644):
    i = tarfile.TarInfo(name); i.size = len(daten); i.mode = modus
    i.uid, i.gid, i.mtime = uid, gid, int(time.time())
    t.addfile(i, io.BytesIO(daten))
d = tarfile.TarInfo("workspace"); d.type = tarfile.DIRTYPE; d.mode = 0o755
d.uid, d.gid = uid, gid; t.addfile(d)
for p in sorted(quelle.rglob("*")):
    if p.is_dir():
        u = tarfile.TarInfo("workspace/" + p.relative_to(quelle).as_posix())
        u.type = tarfile.DIRTYPE; u.mode = 0o755; u.uid, u.gid = uid, gid; t.addfile(u)
    elif p.is_file():
        daten = p.read_bytes()
        if p.relative_to(quelle).as_posix() == "AGENTS.md":
            daten = daten.rstrip(b"\n") + b"\n" + zusatz
        rein("workspace/" + p.relative_to(quelle).as_posix(), daten)
t.close()
PYEOF
}

# Schreiben ins Volumen des NICHT laufenden neuen Gateways. `docker cp` in einen
# nur erzeugten Container landet NICHT im Volumen (gemessen 01.12.2026: die
# Dateien lagen unter dem Einhaengepunkt und waren nach dem Start verdeckt).
# Darum ein kurzer Helfer aus DEMSELBEN Abbild, ohne Netz, nur mit dem Volumen.
volumen() {
  docker inspect -f '{{range .Mounts}}{{if eq .Destination "'"$OC"'"}}{{.Name}}{{end}}{{end}}' "$NEU"
}
im_volumen() {  # liest einen tar-Strom von stdin
  local vol img
  vol="$(volumen)"; img="$(docker inspect -f '{{.Config.Image}}' "$NEU")"
  [ -n "$vol" ] || { echo "ABBRUCH: Volumen von $NEU nicht gefunden." >&2; return 1; }
  docker run --rm -i --network none -v "$vol:$OC" --entrypoint tar "$img" -C "$OC" -xf -
}
hat_config() {
  local vol img
  vol="$(volumen)"; img="$(docker inspect -f '{{.Config.Image}}' "$NEU")"
  [ -n "$vol" ] && docker run --rm --network none -v "$vol:$OC" --entrypoint test "$img"     -e "$OC/openclaw.json"
}
schreiben() {  # laufend: docker cp; sonst Helfer
  if [ "$(zustand "$NEU")" = running ]; then docker cp - "$NEU:$OC"; else im_volumen; fi
}

if [ "$MODUS" = "--workspace" ]; then
  [ "$(zustand "$NEU")" != fehlt ] || { echo "ABBRUCH: $NEU gibt es nicht." >&2; exit 1; }
  workspace_tar | schreiben
  echo "Arbeitsbereich in $NEU erneuert (config/workspace + AGENTS-besitzer.md)."
  exit 0
fi

# ----------------------------------------------------------------- --whatsapp
if [ "$MODUS" = "--whatsapp" ]; then
  [ "$(zustand "$ALT")" = running ] || { echo "ABBRUCH: $ALT laeuft nicht." >&2; exit 1; }
  case "$(zustand "$NEU")" in
    created|exited) : ;;
    *) echo "ABBRUCH: $NEU muss erzeugt und gestoppt sein (erst anhalten, Runbook)." >&2; exit 1 ;;
  esac
  if ! docker exec "$ALT" node -e 'const c=JSON.parse(require("node:fs").readFileSync("'"$OC"'/openclaw.json","utf8"));process.exit(((c.channels||{}).whatsapp||{}).enabled===false?0:1)'; then
    echo "ABBRUCH: im alten Gateway ist WhatsApp noch an. Erst ausschalten (Runbook), sonst" >&2
    echo "         laufen zwei Baileys-Sitzungen auf denselben Anmeldedaten." >&2; exit 1
  fi
  docker exec "$ALT" test -d "$OC/credentials/whatsapp" \
    || { echo "ABBRUCH: $OC/credentials/whatsapp fehlt im alten Gateway - Pfad pruefen." >&2; exit 1; }
  docker exec "$ALT" tar -C "$OC" -cf - credentials/whatsapp | im_volumen
  echo "WhatsApp-Anmeldung nach $NEU kopiert (alt bleibt liegen, Kanal dort aus)."
  echo "Jetzt: docker start $NEU, dann --pruefen."
  exit 0
fi

# ----------------------------------------------------------------- --saat
[ "$(zustand "$ALT")" = running ] || { echo "ABBRUCH: $ALT laeuft nicht." >&2; exit 1; }
case "$(zustand "$NEU")" in
  created) : ;;
  fehlt) echo "ABBRUCH: $NEU gibt es nicht. Erst: docker compose --profile besitzer up --no-start sales-besitzer-claw" >&2; exit 1 ;;
  *) echo "ABBRUCH: $NEU ist nicht frisch erzeugt (Zustand $(zustand "$NEU")). Saat nur vor dem ersten Start." >&2; exit 1 ;;
esac
# Ein openclaw.json im neuen Volumen wird nie ueberschrieben.
if hat_config; then
  echo "ABBRUCH: $NEU hat schon ein openclaw.json - nicht angefasst." >&2; exit 1
fi

# 1) Schluessel (nur wenn er fehlt; Wert erscheint nirgends).
if ! grep -Eq '^POST_BESITZER_MCP_SCHLUESSEL=.{32,}' "$ENV_DATEI"; then
  ( umask 077; printf '\nPOST_BESITZER_MCP_SCHLUESSEL=%s\n' "$(openssl rand -hex 32)" >> "$ENV_DATEI" )
  echo "1) POST_BESITZER_MCP_SCHLUESSEL erzeugt (in $(basename "$ENV_DATEI"))."
  echo "   $NEU und $PMCP muessen danach NEU ERZEUGT werden, damit sie ihn bekommen."
else
  echo "1) POST_BESITZER_MCP_SCHLUESSEL vorhanden"
fi

# 2) Der alte Gateway darf den Schluessel nie haben.
if hat_schluessel_im_env "$ALT"; then
  echo "ABBRUCH: $ALT hat POST_BESITZER_MCP_SCHLUESSEL im Env - das ist genau die Luecke," >&2
  echo "         die der eigene Gateway schliessen soll. docker-compose.yml pruefen." >&2; exit 1
fi
echo "2) $ALT ohne Schluessel im Env"

# 3-5) Konfiguration, Anmeldung, Arbeitsbereich als ein tar-Strom.
UIDGID="$(docker exec "$ALT" sh -c 'echo "$(id -u):$(id -g)"')"
ALT_CFG="$(docker exec "$ALT" cat "$OC/openclaw.json")"
ALT_AUTH="$(docker exec "$ALT" sh -c "cat '$OC/agents/main/agent/auth-profiles.json' 2>/dev/null || true")"
# Direkt als Strom ins Volumen: python prueft alles, BEVOR es das erste Byte schreibt.
if ! ALT_CFG="$ALT_CFG" ALT_AUTH="$ALT_AUTH" python3 - "$UIDGID" "$PMCP" <<'PYEOF' | im_volumen
import io, json, os, secrets, sys, tarfile, time
uid, gid = (int(x) for x in sys.argv[1].split(":"))
pmcp = sys.argv[2]
alt = json.loads(os.environ["ALT_CFG"])
wa = (alt.get("channels") or {}).get("whatsapp") or {}
# 3) Fail closed: jede Nummer, die schreiben darf, erreicht private Post.
if wa.get("dmPolicy") != "allowlist" or wa.get("groupPolicy") != "disabled" \
        or not wa.get("allowFrom"):
    sys.stderr.write("ABBRUCH: WhatsApp im alten Gateway nicht allowlist/Gruppen aus/"
                     "mit Erlaubnisliste - im Besitzer-Chat waere private Post offen.\n")
    sys.exit(4)
SPERRE = ["sales__post_suchen", "sales__post_mail_lesen", "sales__post_uebersicht"]
neu = {k: v for k, v in alt.items() if k not in ("gateway", "agents", "bindings")}
g_alt = alt.get("gateway") or {}
neu["gateway"] = {
    "mode": g_alt.get("mode", "local"),
    "port": g_alt.get("port", 18894),
    "bind": "loopback",
    "auth": {"mode": "token", "token": secrets.token_hex(32)},
    # Nur chatCompletions: einen Schluessel `responses` kennt das Schema von
    # 2026.7.1 nicht (strikt -> der Gateway startete nicht).
    "http": {"endpoints": {"chatCompletions": {"enabled": False}}},
}
agents_alt = alt.get("agents") or {}
main = next((a for a in agents_alt.get("list") or [] if a.get("id") == "main"), {"id": "main"})
besitzer = {k: v for k, v in main.items() if k not in ("id", "agentDir", "workspace", "default")}
besitzer.update({"id": "besitzer", "default": True, "workspace": "/home/node/.openclaw/workspace"})
werkzeuge = dict(besitzer.get("tools") or {})
werkzeuge["deny"] = list(dict.fromkeys(list(werkzeuge.get("deny") or []) + SPERRE))
besitzer["tools"] = werkzeuge
neu["agents"] = {k: v for k, v in agents_alt.items() if k != "list"}
neu["agents"]["list"] = [besitzer]
mcp = dict(neu.get("mcp") or {})
server = dict(mcp.get("servers") or {})
server["post-besitzer"] = {
    "url": "http://%s:8766/mcp" % pmcp,
    "transport": "streamable-http",
    "connectionTimeoutMs": 30000,
    "requestTimeoutMs": 60000,
    "headers": {"X-Post-Besitzer-Schluessel": "${POST_BESITZER_MCP_SCHLUESSEL}"},
}
mcp["servers"] = server
neu["mcp"] = mcp
auth = os.environ.get("ALT_AUTH", "").strip()
if auth:
    json.loads(auth)  # kaputt -> Abbruch vor dem ersten Byte
t = tarfile.open(fileobj=sys.stdout.buffer, mode="w|")
def ordner(name):
    i = tarfile.TarInfo(name); i.type = tarfile.DIRTYPE; i.mode = 0o700
    i.uid, i.gid = uid, gid; t.addfile(i)
def rein(name, daten, modus=0o600):
    i = tarfile.TarInfo(name); i.size = len(daten); i.mode = modus
    i.uid, i.gid, i.mtime = uid, gid, int(time.time())
    t.addfile(i, io.BytesIO(daten))
rein("openclaw.json", (json.dumps(neu, ensure_ascii=False, indent=2) + "\n").encode())
if auth:
    for o in ("agents", "agents/besitzer", "agents/besitzer/agent"):
        ordner(o)
    rein("agents/besitzer/agent/auth-profiles.json", (auth + "\n").encode())
t.close()
PYEOF
then
  echo "ABBRUCH: Saat nicht gebaut - nichts geschrieben." >&2; exit 1
fi
unset ALT_CFG ALT_AUTH
echo "3) openclaw.json gesaet (eigenes Token, loopback, HTTP aus, Agent besitzer, MCP post-besitzer)"
[ -n "$(docker exec "$ALT" sh -c "ls '$OC/agents/main/agent/auth-profiles.json' 2>/dev/null" || true)" ] \
  && echo "4) Modell-Anmeldung von main uebernommen" || echo "4) keine auth-profiles.json bei main - Anmeldung pruefen (Runbook)"
workspace_tar | im_volumen
echo "5) Arbeitsbereich gesaet (config/workspace + AGENTS-besitzer.md)"
echo "Fertig. Weiter laut Runbook (WhatsApp umziehen, starten, --pruefen)."
