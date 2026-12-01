#!/usr/bin/env bash
# deploy/post-besitzer-anbinden.sh — Gateway des Besitzer-Chats einrichten
# (Post-Assistent 3c, Weg 3: eigener Container, eigenes Env, eigenes
# Dateisystem, eigenes Token). Spec:
# docs/superpowers/specs/2026-11-24-openclaw-besitzer-pruefung.md
#
#   bash deploy/post-besitzer-anbinden.sh [laden] --pruefen     # nur lesen (Vorgabe)
#   bash deploy/post-besitzer-anbinden.sh [laden] --saat        # Konfiguration saeen
#   bash deploy/post-besitzer-anbinden.sh [laden] --workspace   # Arbeitsbereich erneuern
#   bash deploy/post-besitzer-anbinden.sh [laden] --plugins     # Plugins fest installieren
#
# Reihenfolge und Betreiber-OK je Schritt: Runbook "Post-Assistent 3c/3d
# ausrollen". Dieses Skript startet und stoppt KEINEN Container.
#
# VERTRAUENSGRENZE: Vom alten Gateway (<laden>-claw) wird NICHTS uebernommen -
# keine Konfiguration, keine Modell-Anmeldung, keine WhatsApp-Anmeldedaten.
# Agenten dort haben exec/write in ihrem Container (Spec, Weg 2); was dort
# liegt, koennte veraendert sein und trueg sich sonst in den Gateway, der
# private Post sieht. Quellen der Saat sind nur:
#   - config/openclaw.json (Repo-Vorlage, ohne _kommentar-Schluessel)
#   - die .env des Ladens: POST_BESITZER_WHATSAPP (Nummern, die schreiben
#     duerfen), ROWBOAT_URL/ROWBOAT_API_KEY, PM_TOKEN_SALES
#   - config/workspace + deploy/post-besitzer-workspace/AGENTS-besitzer.md
# Modell-Anmeldung und WhatsApp-Kopplung (QR) richtet der Betreiber im neuen
# Gateway selbst ein (Runbook).
#
# --saat (neuer Gateway ERZEUGT, aber NICHT gestartet: `up --no-start`):
#   1. ABBRUCH, wenn der alte Gateway POST_BESITZER_MCP_SCHLUESSEL im Env hat
#   2. ABBRUCH, wenn POST_BESITZER_MCP_SCHLUESSEL oder POST_BESITZER_WHATSAPP
#      in der .env fehlen (jede Nummer E.164, kein "*")
#   3. openclaw.json: eigenes Token, bind loopback, chatCompletions aus, nur
#      Agent `besitzer` (wie `main` der Vorlage, dazu tools.deny sales__post_*,
#      Modell ohne Rueckfall auf openrouter/free),
#      nur der Kanal WhatsApp (allowlist, Gruppen aus), keine hooks/bindings,
#      MCP sales/rowboat/pm aus der .env und `post-besitzer` mit dem Header als
#      Env-Verweis (kein Klartext)
#   4. Arbeitsbereich; ABBRUCH, wenn AGENTS.md mit Zusatz ueber
#      bootstrapMaxChars laege (OpenClaw kuerzte still, der Zusatz fiele weg)
#   Alles als tar-Strom ins Volumen (kurzer Helfer aus demselben Abbild, ohne
#   Netz). Hat der neue Gateway schon ein openclaw.json, wird NICHTS geschrieben.
#   5. --plugins (siehe unten)
#
# --plugins (neuer Gateway gesaet, aber NICHT laufend; auch nach einem
# missglueckten Start): installiert die externen Plugins der Vorlage FEST in
# der Version der Laufzeit (`openclaw --version` des Abbilds) ins Volumen.
# Grund (gemessen 02.12.2026): fehlt ein konfiguriertes Plugin, installiert
# OpenClaw es beim Start ohne Version aus dem Katalog - also die neueste, und
# @openclaw/whatsapp verlangte da schon Plugin-API >=2026.11.12; 2026.7.1
# verweigerte dann "ready". Liegen die Plugins in passender Version im Volumen,
# startet der Gateway auch ganz ohne Netz. Bereits passende Plugins werden
# uebersprungen, abweichende Versionen brechen ab (nichts ueberschrieben).
# Dieser eine Helfer braucht Netz (npm-Registry), alle anderen laufen ohne.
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
    --pruefen|--saat|--workspace|--plugins) MODUS="$a" ;;
    *) PRAEFIX="$a" ;;
  esac
done
if ! [[ $PRAEFIX =~ ^[a-z][a-z0-9_]{0,30}$ ]]; then
  echo "Aufruf: $0 [laden-praefix] [--pruefen|--saat|--workspace|--plugins]" >&2; exit 2
fi
# Externe Plugins, die die Vorlage einschaltet und die OpenClaw sonst beim
# Start unversioniert nachlaedt (gemessen am Start ohne Netz, 02.12.2026).
PLUGINS_FEST="@openclaw/whatsapp @openclaw/parallel-plugin @openclaw/perplexity-plugin"
ALT="${PRAEFIX}-claw"
NEU="${PRAEFIX}-besitzer-claw"
PMCP="${PRAEFIX}-post-mcp"
OC=/home/node/.openclaw
SAAT="$WURZEL/config/openclaw.json"
if [ "$PRAEFIX" = "sales" ]; then
  ENV_DATEI="$WURZEL/.env"
else
  ENV_DATEI="$WURZEL/deploy/laeden/$PRAEFIX.env"
fi
[ -f "$ENV_DATEI" ] || { echo "FEHLT: $ENV_DATEI" >&2; exit 1; }
[ -r "$SAAT" ] || { echo "FEHLT: $SAAT" >&2; exit 1; }

zustand() { docker inspect -f '{{.State.Status}}' "$1" 2>/dev/null || echo fehlt; }
env_wert() { grep -E "^$1=" "$ENV_DATEI" | tail -n 1 | cut -d= -f2- | tr -d '\r[:space:]"' || true; }
hat_schluessel_im_env() {
  # Nur die NAMEN der Variablen, nie Werte.
  docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$1" 2>/dev/null \
    | cut -d= -f1 | grep -Fxq POST_BESITZER_MCP_SCHLUESSEL
}
nummern_gueltig() {  # Komma-Liste, jede E.164, kein Platzhalter
  local liste="$1" n
  [ -n "$liste" ] || return 1
  IFS=',' read -r -a _n <<< "$liste"
  for n in "${_n[@]}"; do [[ $n =~ ^\+[1-9][0-9]{6,14}$ ]] || return 1; done
}

# Liest die Versionen der Plugins im Zustandsordner; Ausgabe je Zeile
# "<paket>\t<version>" oder "<paket>\tfehlt". argv: Ordner, Pakete...
PLUGIN_JS='
const fs = require("node:fs"), path = require("node:path");
const [oc, ...pakete] = process.argv.slice(1);
const wurzel = path.join(oc, "npm", "projects");
let projekte = [];
try { projekte = fs.readdirSync(wurzel); } catch (e) {}
for (const p of pakete) {
  let v = "fehlt";
  for (const d of projekte) {
    const f = path.join(wurzel, d, "node_modules", ...p.split("/"), "package.json");
    try { v = JSON.parse(fs.readFileSync(f, "utf8")).version || v; } catch (e) {}
  }
  console.log(p + "\t" + v);
}'
laufzeit_version() {  # "2026.7.1" aus `openclaw --version` (argv: exec-Praefix oder Abbild)
  "$@" openclaw --version 2>/dev/null | grep -oE '[0-9]{4}\.[0-9]+\.[0-9]+' | tail -n 1 || true
}

BESITZER="$(env_wert POST_BESITZER)"
if [ -z "$BESITZER" ]; then
  echo "ABBRUCH: POST_BESITZER ist in $(basename "$ENV_DATEI") leer - nichts geaendert." >&2; exit 1
fi

# ----------------------------------------------------------------- --pruefen
pruefen() {
  local rot=0
  zeile() { printf '  %-46s %s\n' "$1" "$2"; [ "$2" = ok ] || rot=1; }
  echo "Pruefung Besitzer-Chat ($PRAEFIX)"
  if [ -n "$(env_wert POST_BESITZER_MCP_SCHLUESSEL | grep -E '.{32,}' || true)" ]; then
    zeile "Schluessel in der .env" ok; else zeile "Schluessel in der .env" fehlt; fi
  if nummern_gueltig "$(env_wert POST_BESITZER_WHATSAPP)"; then
    zeile "POST_BESITZER_WHATSAPP in der .env" ok; else zeile "POST_BESITZER_WHATSAPP in der .env" fehlt; fi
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
  # Konfiguration im neuen Gateway: nur ok/abweichend verlassen den Container.
  # Die Soll-Nummern kommen ueber stdin (nicht ueber argv/Env des exec).
  local bericht
  bericht="$(env_wert POST_BESITZER_WHATSAPP | docker exec -i "$NEU" node -e '
    const fs = require("node:fs");
    const soll = fs.readFileSync(0, "utf8").trim().split(",").filter(Boolean).sort();
    let c = {};
    try { c = JSON.parse(fs.readFileSync("'"$OC"'/openclaw.json", "utf8")); } catch (e) {}
    const g = c.gateway || {};
    const liste = (c.agents && c.agents.list) || [];
    const b = liste.find((a) => a && a.id === "besitzer");
    const deny = (b && b.tools && b.tools.deny) || [];
    const server = (c.mcp && c.mcp.servers) || {};
    const s = server["post-besitzer"] || {};
    const kanaele = Object.keys(c.channels || {});
    const wa = (c.channels && c.channels.whatsapp) || {};
    const ist = (wa.allowFrom || []).map(String).sort();
    const zeilen = [
      ["bind loopback", g.bind === "loopback"],
      ["Token-Anmeldung", !!(g.auth && g.auth.mode === "token" && g.auth.token)],
      ["HTTP chatCompletions aus", !(((g.http || {}).endpoints || {}).chatCompletions || {}).enabled],
      ["keine hooks, keine bindings", !c.hooks && !c.bindings],
      ["nur Agent besitzer", liste.length === 1 && !!b],
      ["kein Modell-Rueckfall", !!b && !!b.model && Array.isArray(b.model.fallbacks)
        && b.model.fallbacks.length === 0 && !((((c.agents || {}).defaults || {}).model || {})
        .fallbacks || []).length],
      ["besitzer sperrt sales__post_*", ["sales__post_suchen", "sales__post_mail_lesen",
        "sales__post_uebersicht"].every((n) => deny.includes(n))],
      ["nur MCP sales/rowboat/pm/post-besitzer", Object.keys(server).every((n) =>
        ["sales", "rowboat", "pm", "post-besitzer"].includes(n))],
      ["MCP post-besitzer eingetragen", typeof s.url === "string" && s.url.includes(":8766/mcp")],
      ["Schluessel als Env-Verweis", (s.headers || {})["X-Post-Besitzer-Schluessel"] ===
        "${POST_BESITZER_MCP_SCHLUESSEL}"],
      ["nur Kanal WhatsApp", kanaele.length === 1 && kanaele[0] === "whatsapp"],
      ["WhatsApp allowlist, Gruppen aus", wa.dmPolicy === "allowlist" && wa.groupPolicy === "disabled"],
      ["allowFrom = POST_BESITZER_WHATSAPP", soll.length > 0 && JSON.stringify(soll) === JSON.stringify(ist)],
    ];
    for (const [n, ok] of zeilen) console.log(n + "\t" + (ok ? "ok" : "abweichend"));
  ' 2>/dev/null || true)"
  if [ -z "$bericht" ]; then zeile "Konfiguration lesbar" fehlt; fi
  while IFS=$'\t' read -r n w; do [ -n "$n" ] && zeile "$n" "$w"; done <<< "$bericht"
  # Plugins fest in der Version der Laufzeit (sonst laedt der naechste Start nach).
  local lv pv p v
  lv="$(laufzeit_version docker exec "$NEU")"
  pv="$(docker exec "$NEU" node -e "$PLUGIN_JS" "$OC" $PLUGINS_FEST 2>/dev/null || true)"
  for p in $PLUGINS_FEST; do
    v="$(awk -F'\t' -v p="$p" '$1 == p {print $2}' <<< "$pv")"
    if [ -n "$lv" ] && [ "$v" = "$lv" ]; then zeile "Plugin ${p#@openclaw/} = Laufzeit $lv" ok
    else zeile "Plugin ${p#@openclaw/} = Laufzeit ${lv:-?}" "${v:-fehlt}"; fi
  done
  if grep -qw 'pm' <<< "$(docker exec "$NEU" node -e 'const c=JSON.parse(require("node:fs").readFileSync("'"$OC"'/openclaw.json","utf8"));console.log(Object.keys((c.mcp||{}).servers||{}).join(" "))' 2>/dev/null || true)"; then
    echo "  MCP pm: eingetragen"
  else
    echo "  MCP pm: nicht eingetragen (PM_TOKEN_SALES fehlte bei der Saat; Runbook)"
  fi
  # Werkzeuge des privaten Zugangs: nur die Namen.
  local werkzeuge
  werkzeuge="$(docker exec "$NEU" openclaw mcp probe post-besitzer --json 2>/dev/null \
    | grep -oE '"(post-besitzer__)?post_(suchen|mail_lesen|uebersicht)"' | sort -u | wc -l || true)"
  if [ "${werkzeuge:-0}" -ge 3 ]; then zeile "privater Zugang liefert 3 Werkzeuge" ok
  else zeile "privater Zugang liefert 3 Werkzeuge" fehlt; fi
  # WhatsApp: hoechstens ein Gateway mit eingeschaltetem Kanal.
  local wa_alt wa_neu
  wa_alt="$(docker exec "$ALT" node -e 'const c=JSON.parse(require("node:fs").readFileSync("'"$OC"'/openclaw.json","utf8"));console.log(((c.channels||{}).whatsapp||{}).enabled===false?"aus":"an")' 2>/dev/null || echo unbekannt)"
  wa_neu="$(docker exec "$NEU" node -e 'const c=JSON.parse(require("node:fs").readFileSync("'"$OC"'/openclaw.json","utf8"));console.log(((c.channels||{}).whatsapp||{}).enabled===false?"aus":"an")' 2>/dev/null || echo unbekannt)"
  echo "  WhatsApp-Kanal: alt $wa_alt, neu $wa_neu"
  if [ "$wa_alt" = an ] && [ "$wa_neu" = an ]; then
    echo "  ROT: Kanal in BEIDEN Gateways an (zwei Baileys-Sitzungen)" >&2; rot=1
  fi
  # `config set channels.whatsapp.enabled false` greift erst nach einem Neustart
  # des alten Gateways (VM, 02.12.2026): steht "aus" in der Datei, die aber
  # juenger ist als der Start, laeuft die alte Sitzung noch.
  if [ "$wa_alt" = aus ]; then
    local cfg_zeit start_zeit
    cfg_zeit="$(docker exec "$ALT" stat -c %Y "$OC/openclaw.json" 2>/dev/null || echo 0)"
    start_zeit="$(date -d "$(docker inspect -f '{{.State.StartedAt}}' "$ALT")" +%s 2>/dev/null || echo 0)"
    if [ "$cfg_zeit" -gt "$start_zeit" ]; then
      echo "  ROT: alter Gateway seit dem Abschalten nicht neu gestartet - Kanal laeuft dort noch" >&2
      echo "       (Runbook Schritt 7: docker compose restart $ALT)" >&2; rot=1
    fi
  fi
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

# ----------------------------------------------------------------- Helfer
[ "$(zustand "$NEU")" != fehlt ] || {
  echo "ABBRUCH: $NEU gibt es nicht. Erst: docker compose --profile besitzer up --no-start sales-besitzer-claw" >&2; exit 1; }
BILD="$(docker inspect -f '{{.Config.Image}}' "$NEU")"
# Schreiben ins Volumen des NICHT laufenden neuen Gateways. `docker cp` in einen
# nur erzeugten Container landet NICHT im Volumen (gemessen 01.12.2026: die
# Dateien lagen unter dem Einhaengepunkt und waren nach dem Start verdeckt).
# Darum ein kurzer Helfer aus DEMSELBEN Abbild, ohne Netz, nur mit dem Volumen.
volumen() {
  docker inspect -f '{{range .Mounts}}{{if eq .Destination "'"$OC"'"}}{{.Name}}{{end}}{{end}}' "$NEU"
}
im_volumen() {  # liest einen tar-Strom von stdin
  local vol; vol="$(volumen)"
  [ -n "$vol" ] || { echo "ABBRUCH: Volumen von $NEU nicht gefunden." >&2; return 1; }
  docker run --rm -i --network none -v "$vol:$OC" --entrypoint tar "$BILD" -C "$OC" -xf -
}
hat_config() {
  local vol; vol="$(volumen)"
  [ -n "$vol" ] && docker run --rm --network none -v "$vol:$OC" --entrypoint test "$BILD" \
    -e "$OC/openclaw.json"
}
schreiben() {  # laufend: docker cp; sonst Helfer
  if [ "$(zustand "$NEU")" = running ]; then docker cp - "$NEU:$OC"; else im_volumen; fi
}
# Benutzer des Abbilds (Eigentuemer der Dateien im Volumen).
UIDGID="$(docker run --rm --network none --entrypoint sh "$BILD" -c 'echo "$(id -u):$(id -g)"')"

workspace_tar() {
  # tar-Strom: workspace/ = config/workspace + Zusatz am Ende von AGENTS.md.
  # Kuerzte OpenClaw die Datei still (bootstrapMaxChars aus der Vorlage),
  # fiele genau der Zusatz weg: vorher zaehlen und abbrechen.
  python3 - "$WURZEL" "$UIDGID" <<'PYEOF'
import io, json, sys, tarfile, time
from pathlib import Path
wurzel, uidgid = Path(sys.argv[1]), sys.argv[2]
uid, gid = (int(x) for x in uidgid.split(":"))
grenze = int(json.loads((wurzel / "config" / "openclaw.json").read_text(encoding="utf-8"))
             .get("agents", {}).get("defaults", {}).get("bootstrapMaxChars") or 20000)
quelle = wurzel / "config" / "workspace"
zusatz = (wurzel / "deploy" / "post-besitzer-workspace" / "AGENTS-besitzer.md").read_bytes()
agents = (quelle / "AGENTS.md").read_bytes().replace(b"\r\n", b"\n").rstrip(b"\n") \
    + b"\n" + zusatz.replace(b"\r\n", b"\n")
zeichen = len(agents.decode("utf-8"))
if zeichen > grenze:
    sys.stderr.write("ABBRUCH: AGENTS.md mit Besitzer-Zusatz hat %d Zeichen > bootstrapMaxChars "
                     "%d - OpenClaw kuerzte still und der Zusatz fiele weg.\n" % (zeichen, grenze))
    sys.exit(5)
t = tarfile.open(fileobj=sys.stdout.buffer, mode="w|")
def rein(name, daten, modus=0o644):
    i = tarfile.TarInfo(name); i.size = len(daten); i.mode = modus
    i.uid, i.gid, i.mtime = uid, gid, int(time.time())
    t.addfile(i, io.BytesIO(daten))
d = tarfile.TarInfo("workspace"); d.type = tarfile.DIRTYPE; d.mode = 0o755
d.uid, d.gid = uid, gid; t.addfile(d)
for p in sorted(quelle.rglob("*")):
    name = "workspace/" + p.relative_to(quelle).as_posix()
    if p.is_dir():
        u = tarfile.TarInfo(name); u.type = tarfile.DIRTYPE; u.mode = 0o755
        u.uid, u.gid = uid, gid; t.addfile(u)
    elif p.is_file():
        rein(name, agents if name == "workspace/AGENTS.md" else p.read_bytes())
t.close()
PYEOF
}

if [ "$MODUS" = "--workspace" ]; then
  workspace_tar | schreiben
  echo "Arbeitsbereich in $NEU erneuert (config/workspace + AGENTS-besitzer.md)."
  exit 0
fi

plugins_fest() {
  local vol lv pv p v
  vol="$(volumen)"
  [ -n "$vol" ] || { echo "ABBRUCH: Volumen von $NEU nicht gefunden." >&2; return 1; }
  lv="$(laufzeit_version docker run --rm --network none --entrypoint "" "$BILD")"
  [ -n "$lv" ] || { echo "ABBRUCH: Version der Laufzeit in $BILD nicht lesbar." >&2; return 1; }
  pv="$(docker run --rm --network none -v "$vol:$OC" --entrypoint node "$BILD" -e "$PLUGIN_JS" "$OC" $PLUGINS_FEST)"
  for p in $PLUGINS_FEST; do
    v="$(awk -F'\t' -v p="$p" '$1 == p {print $2}' <<< "$pv")"
    if [ "$v" = "$lv" ]; then echo "   $p@$lv liegt schon"; continue; fi
    if [ -n "$v" ] && [ "$v" != fehlt ]; then
      echo "ABBRUCH: $p liegt in $v vor, die Laufzeit ist $lv - nichts ueberschrieben." >&2; return 1
    fi
    # Ausgabe gefiltert: die Konfigurationswarnungen von OpenClaw nennen nur
    # Namen, aber hier soll nur stehen, was installiert wurde.
    docker run --rm -m 1200m -v "$vol:$OC" -e OPENCLAW_STATE_DIR="$OC" --entrypoint openclaw \
      "$BILD" plugins install "$p@$lv" --pin 2>&1 \
      | grep -E '^(Installing|Pinned|Installed plugin)|rror|requires' >&2 || true
    v="$(docker run --rm --network none -v "$vol:$OC" --entrypoint node "$BILD" -e "$PLUGIN_JS" "$OC" "$p" \
         | awk -F'\t' '{print $2}')"
    [ "$v" = "$lv" ] || { echo "ABBRUCH: $p@$lv nicht installiert (Netz zur npm-Registry?). Erneut: --plugins" >&2; return 1; }
    echo "   $p@$lv installiert"
  done
}

if [ "$MODUS" = "--plugins" ]; then
  case "$(zustand "$NEU")" in
    created|exited) : ;;
    *) echo "ABBRUCH: $NEU laeuft oder startet neu (Zustand $(zustand "$NEU")) - erst stoppen." >&2; exit 1 ;;
  esac
  hat_config || { echo "ABBRUCH: $NEU ist noch nicht gesaet (erst --saat)." >&2; exit 1; }
  plugins_fest
  echo "Plugins fest in $NEU. Weiter laut Runbook: starten, --pruefen."
  exit 0
fi

# ----------------------------------------------------------------- --saat
case "$(zustand "$NEU")" in
  created) : ;;
  *) echo "ABBRUCH: $NEU ist nicht frisch erzeugt (Zustand $(zustand "$NEU")). Saat nur vor dem ersten Start." >&2; exit 1 ;;
esac
if hat_config; then
  echo "ABBRUCH: $NEU hat schon ein openclaw.json - nicht angefasst." >&2; exit 1
fi

# 1) Der alte Gateway darf den Schluessel nie haben.
if [ "$(zustand "$ALT")" != fehlt ] && hat_schluessel_im_env "$ALT"; then
  echo "ABBRUCH: $ALT hat POST_BESITZER_MCP_SCHLUESSEL im Env - das ist genau die Luecke," >&2
  echo "         die der eigene Gateway schliessen soll. docker-compose.yml pruefen." >&2; exit 1
fi
echo "1) $ALT ohne Schluessel im Env"

# 2) Pflichtwerte aus der .env (nur pruefen, nie ausgeben).
if [ -z "$(env_wert POST_BESITZER_MCP_SCHLUESSEL | grep -E '.{32,}' || true)" ]; then
  echo "ABBRUCH: POST_BESITZER_MCP_SCHLUESSEL fehlt in $(basename "$ENV_DATEI") (Runbook: openssl rand -hex 32)." >&2; exit 1
fi
if ! nummern_gueltig "$(env_wert POST_BESITZER_WHATSAPP)"; then
  echo "ABBRUCH: POST_BESITZER_WHATSAPP fehlt oder ist keine Komma-Liste von E.164-Nummern." >&2
  echo "         Nur die Nummern des Besitzers: jede davon erreicht seine private Post." >&2; exit 1
fi
echo "2) Schluessel und Besitzer-Nummern in der .env"

# 3+4) Konfiguration und Arbeitsbereich. Werte der .env gehen ueber die
# Prozessumgebung an python3 (nicht ueber argv), python prueft alles, BEVOR es
# das erste Byte schreibt.
if ! NUMMERN="$(env_wert POST_BESITZER_WHATSAPP)" \
     ROWBOAT_URL="$(env_wert ROWBOAT_URL)" ROWBOAT_API_KEY="$(env_wert ROWBOAT_API_KEY)" \
     PM_TOKEN_SALES="$(env_wert PM_TOKEN_SALES)" \
     python3 - "$SAAT" "$UIDGID" "$PRAEFIX" <<'PYEOF' | im_volumen
import io, json, os, re, secrets, sys, tarfile, time
saat_pfad, uidgid, praefix = sys.argv[1], sys.argv[2], sys.argv[3]
uid, gid = (int(x) for x in uidgid.split(":"))

def ohne_kommentare(o):
    if isinstance(o, dict):
        return {k: ohne_kommentare(v) for k, v in o.items() if not k.startswith("_kommentar")}
    if isinstance(o, list):
        return [ohne_kommentare(v) for v in o]
    return o

saat = ohne_kommentare(json.load(open(saat_pfad, encoding="utf-8")))
nummern = [n for n in os.environ["NUMMERN"].split(",") if n]
if not nummern or not all(re.fullmatch(r"\+[1-9][0-9]{6,14}", n) for n in nummern):
    sys.stderr.write("ABBRUCH: Besitzer-Nummern ungueltig.\n"); sys.exit(4)

SPERRE = ["sales__post_suchen", "sales__post_mail_lesen", "sales__post_uebersicht"]
neu = {k: v for k, v in saat.items() if k not in ("gateway", "agents", "channels", "mcp",
                                                  "hooks", "bindings")}
g = saat.get("gateway") or {}
neu["gateway"] = {
    "mode": g.get("mode", "local"),
    "port": g.get("port", 18894),
    "bind": "loopback",
    "auth": {"mode": "token", "token": secrets.token_hex(32)},
    # Nur chatCompletions: einen Schluessel `responses` kennt das Schema von
    # 2026.7.1 nicht (strikt -> der Gateway startete nicht).
    "http": {"endpoints": {"chatCompletions": {"enabled": False}}},
}
agents = saat.get("agents") or {}
main = next((a for a in agents.get("list") or [] if a.get("id") == "main"), {"id": "main"})
besitzer = {k: v for k, v in main.items() if k not in ("id", "agentDir", "workspace", "default")}
besitzer.update({"id": "besitzer", "default": True, "workspace": "/home/node/.openclaw/workspace"})
werkzeuge = dict(besitzer.get("tools") or {})
werkzeuge["deny"] = list(dict.fromkeys(list(werkzeuge.get("deny") or []) + SPERRE))
besitzer["tools"] = werkzeuge
# Eigenes Modell OHNE Rueckfall (wie Agent post): die Vorgabe faellt auf
# openrouter/free zurueck - private Mailinhalte duerfen nie an ein kostenloses
# Fremdmodell gehen. Dann lieber keine Antwort.
primaer = ((agents.get("defaults") or {}).get("model") or {}).get("primary")
if not primaer:
    sys.stderr.write("ABBRUCH: agents.defaults.model.primary fehlt in der Vorlage.\n")
    sys.exit(4)
besitzer["model"] = {"primary": primaer, "fallbacks": []}
neu["agents"] = {k: v for k, v in agents.items() if k != "list"}
vorgabe = dict(neu["agents"].get("defaults") or {})
vorgabe["model"] = {"primary": primaer, "fallbacks": []}
neu["agents"]["defaults"] = vorgabe
neu["agents"]["list"] = [besitzer]

wa = dict((saat.get("channels") or {}).get("whatsapp") or {})
wa.update({"enabled": True, "dmPolicy": "allowlist", "groupPolicy": "disabled",
           "allowFrom": nummern})
neu["channels"] = {"whatsapp": wa}

server_saat = (saat.get("mcp") or {}).get("servers") or {}
server = {}
if "sales" in server_saat:
    server["sales"] = dict(server_saat["sales"], url="http://%s-mcp:8765/mcp" % praefix)
rb_url, rb_key = os.environ.get("ROWBOAT_URL", "").rstrip("/"), os.environ.get("ROWBOAT_API_KEY", "")
if "rowboat" in server_saat and re.fullmatch(r"https?://[A-Za-z0-9.\-]+(:[0-9]{1,5})?", rb_url) \
        and rb_key:
    server["rowboat"] = dict(server_saat["rowboat"], url=rb_url + "/api/mcp",
                             headers={"Authorization": "Bearer " + rb_key})
pm = os.environ.get("PM_TOKEN_SALES", "")
if "pm" in server_saat and pm:
    server["pm"] = dict(server_saat["pm"], headers={"Authorization": "Bearer " + pm})
for name, da in (("rowboat", "rowboat" in server), ("pm", "pm" in server)):
    if name in server_saat and not da:
        sys.stderr.write("   MCP %s ausgelassen: %s fehlt oder ist ungueltig in der .env\n"
                         % (name, "ROWBOAT_URL/ROWBOAT_API_KEY" if name == "rowboat" else "PM_TOKEN_SALES"))
server["post-besitzer"] = {
    "url": "http://%s-post-mcp:8766/mcp" % praefix,
    "transport": "streamable-http",
    "connectionTimeoutMs": 30000,
    "requestTimeoutMs": 60000,
    "headers": {"X-Post-Besitzer-Schluessel": "${POST_BESITZER_MCP_SCHLUESSEL}"},
}
neu["mcp"] = {"servers": server}

t = tarfile.open(fileobj=sys.stdout.buffer, mode="w|")
i = tarfile.TarInfo("openclaw.json")
daten = (json.dumps(neu, ensure_ascii=False, indent=2) + "\n").encode()
i.size, i.mode, i.uid, i.gid, i.mtime = len(daten), 0o600, uid, gid, int(time.time())
t.addfile(i, io.BytesIO(daten))
t.close()
sys.stderr.write("   MCP: %s\n" % ", ".join(sorted(server)))
PYEOF
then
  echo "ABBRUCH: Saat nicht gebaut - nichts geschrieben." >&2; exit 1
fi
echo "3) openclaw.json gesaet (eigenes Token, loopback, HTTP aus, Agent besitzer, nur WhatsApp)"
workspace_tar | im_volumen
echo "4) Arbeitsbereich gesaet (config/workspace + AGENTS-besitzer.md)"
plugins_fest
echo "5) Plugins fest in der Version der Laufzeit"
echo "Fertig. Weiter laut Runbook: starten, Modell-Anmeldung, WhatsApp koppeln (QR), --pruefen."
