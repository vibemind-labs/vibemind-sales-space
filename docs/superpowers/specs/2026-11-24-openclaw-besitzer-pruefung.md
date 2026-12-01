# Prüfung OpenClaw für den Besitzer-Chat (Plan 3c/3d, Task 1: E1–E3)

Stand: 2026-12-01 · Ergebnis: **E2 negativ, Bau von 3c angehalten.** Entscheidung beim Betreiber.

## Aufbau

- Wegwerf-Container aus `ghcr.io/openclaw/openclaw:2026.7.1-slim` (dieselbe Version wie
  das Live-Gateway `sales-claw`), am Entwickler-PC, `--network none`, eigenes leeres
  State-Volume, kein Kanal, kein Port nach außen, 1 GB Speicherdeckel. Danach Container und
  Volume entfernt. Das Live-Gateway wurde nicht berührt.
- Im Container: das Gateway (Token-Auth, `chatCompletions` an), zwei Agenten `main` (Standard)
  und `besitzer`, ein MCP-Stub `post-besitzer` (streamable-http, zwei Werkzeuge
  `geheim_suchen`, `geheim_lesen`, Header als Env-Verweis `${…}`) und ein Stub-Modell
  (OpenAI-Chat-Schnittstelle), das je Agentenlauf die angebotenen Werkzeugnamen mitschreibt.
  So zeigt jeder Lauf, welche Werkzeuge der Agent wirklich bekommt; es läuft kein echtes Modell.

## E1: Sperre der MCP-Werkzeuge je Agent — **ja, mit Muster und mit exakten Namen**

- `openclaw mcp probe post-besitzer --json` → Werkzeugnamen
  `post-besitzer__geheim_lesen`, `post-besitzer__geheim_suchen`.
- Ohne Sperre: `main` bekommt beide Werkzeuge.
- `agents.list[main].tools.deny = ["post-besitzer__*"]`: `main` bekommt keines, `besitzer`
  beide. Übernahme ohne Neustart („Change will apply without restarting the gateway“).
- `agents.list[main].tools.deny = ["post-besitzer__geheim_lesen", "post-besitzer__geheim_suchen"]`:
  `main` bekommt keines.
- Nebenbefund: Der Header im MCP-Eintrag als Env-Verweis (`"${NAME}"`) wird aufgelöst; der
  Stub sah den Wert, `openclaw mcp doctor` meldet `ok`. Ohne `"transport": "streamable-http"`
  versucht der Client SSE und scheitert.

## E2: Agentenwahl am HTTP-Gateway verbieten — **nein, nicht per Konfiguration**

- `GET /v1/models` listet `openclaw/besitzer` neben `openclaw/main`.
- `POST /v1/chat/completions` mit `model: "openclaw/besitzer"` → 200, der Lauf bekommt
  `post-besitzer__*`.
- Mit `model: "openclaw/main"` und Header `x-openclaw-agent-id: besitzer` → 200, der Lauf
  bekommt `post-besitzer__*` (der Header schlägt das Modell).
- Mit `model: "openclaw/main"` ohne Header → 200, ohne `post-besitzer__*`.
- `openclaw config set gateway.http.endpoints.chatCompletions.allowedAgents '["main"]'` →
  `Unrecognized key: "allowedAgents"`. Das Schema von `chatCompletions` kennt nur `enabled`,
  `maxBodyBytes`, `maxImageParts`, `maxTotalImageBytes`, `images`.
- Quelltext (`dist/http-utils-*.js`, `resolveAgentIdForRequest`): Header
  `x-openclaw-agent-id`/`x-openclaw-agent` vor `model`, sonst Standardagent; geprüft wird nur,
  dass die id in `agents.list` steht. Die Doku (`gateway/openai-http-api.md`) nennt den
  Endpunkt „full operator access“: wer den Gateway-Token hat, ist Betreiber.
- Folge: Jeder Dienst mit dem Gateway-Token (Rowboat, Brain-Dispatch, Debugger) könnte den
  Agenten `besitzer` wählen und damit private Mails lesen. Das ist ein Anti-Ziel der Spec.
  Plan Task 1 Step 6: hier anhalten und den Betreiber fragen.

## E3: Zustellung per Cron — **leere Ausgabe stellt nichts zu; `curl` und `node` sind da**

- `curl` (`/usr/bin/curl`) und `node` (v24) sind im Abbild.
- Zwei Befehls-Jobs mit `--webhook` (kein Kanal im Container), per `openclaw cron run`
  ausgelöst: `--command "true"` (leere Ausgabe) erzeugt keinen Zustellversuch;
  `--command "echo …"` versucht die Zustellung (im Container vom SSRF-Schutz für
  127.0.0.1 abgewiesen, „webhook delivery blocked by SSRF guard“ – das zeigt den Versuch).
- Doku (`automation/cron-jobs.md`): Befehls-Jobs nutzen dieselben Zustellwege wie
  Agentenläufe; geliefert wird stdout, sonst stderr; nur `NO_REPLY` wird ausdrücklich
  unterdrückt. Für eine Abfrage ohne Treffer sollte das Skript deshalb nichts ausgeben
  (oder `NO_REPLY`), nie eine Fehlermeldung auf stderr.
- Mit `--announce --channel whatsapp` konnte ohne Kanal nicht geprüft werden; der Weg über
  den Webhook gilt laut Doku gleich.

## Wege, die bleiben (für die Entscheidung)

1. **Ohne Privat im Chat (Vorschlag):** Der Chat bleibt bei Geschäftspost (3b, Agent `main`).
   3d: Morgenübersicht als Cron-Agentenlauf an `main` mit `post_uebersicht` (nur Business),
   Zustellung in den WhatsApp-Chat des Betreibers. Die Hinweise auf dringende Mails laufen
   schon (Telegram, `post_hinweise.py`, nur Business). Kein neues Risiko, kein neuer Dienst.
2. **Vorschalt-Proxy vor dem HTTP-Gateway:** Rowboat, Brain und Debugger sprechen nur noch mit
   einem kleinen Proxy, der `model` auf `openclaw/main` festlegt und die Header
   `x-openclaw-agent-id`, `x-openclaw-agent`, `x-openclaw-session-key` entfernt. Trägt nur,
   wenn diese Dienste den Gateway-Token nicht mehr kennen und den Gateway-Port nicht direkt
   erreichen (eigener Token für den Proxy, Netztrennung, Token-Wechsel). Mehrere Eingriffe am
   Live-Gateway.
3. **Zweites Gateway nur für den Besitzer:** eigener OpenClaw-Container mit eigenem Token, den
   kein anderer Dienst kennt, mit dem privaten MCP-Zugang. Der WhatsApp-Kanal hängt heute am
   Gateway `sales-claw` (eine Sitzung je Nummer); er müsste umziehen. Größter Umbau.
