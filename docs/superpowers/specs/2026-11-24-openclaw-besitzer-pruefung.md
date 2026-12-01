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

## Nachprüfung Weg 2 (Proxy) am 01.12.2026 abends: **der Proxy allein schließt die Lücke nicht**

Der Betreiber hat Weg 2 gewählt. Vor dem Bau wurde geprüft, was `main` über einen Aufruf erreicht,
den auch ein Proxy durchließe (`model: openclaw/main`, ohne Agent- und Sitzungs-Header). Aufbau
wie oben, zweiter Wegwerf-Container am PC (`--network none`, danach entfernt). Im Gateway steht
der Schlüssel des privaten Zugangs als Env (wie im Plan 3c, damit der Header-Verweis auflöst). Das
Stub-Modell gibt auf Befehl einen Werkzeugaufruf zurück und spiegelt das Ergebnis. Vorher hatte
der Agent `besitzer` eine Sitzung mit einem privaten Satz und einem Aufruf des privaten Werkzeugs.

Werkzeuge von `main` über HTTP (Token des Gateways): u. a. `exec`, `process`, `read`, `write`,
`edit`, `apply_patch`, `sessions_*`, `browser`; nicht: `gateway`, `cron`, `nodes`.

| Versuch als `main` über HTTP | Ergebnis |
| --- | --- |
| `sessions_list` / `sessions_history` / `sessions_send` an `besitzer` | abgewiesen (Vorgabe `tools.sessions.visibility=tree`) |
| `sessions_spawn` mit `agentId: besitzer` | abgewiesen („allowed: main“) |
| `exec`: Env nach dem Schlüssel durchsuchen | **gefunden** |
| `exec`: `grep` in `agents/besitzer/sessions/*.jsonl` | **privater Satz und Werkzeugergebnis lesbar** |
| `exec`: `curl` an den privaten MCP-Zugang mit dem Schlüssel aus dem Env | **200** |
| `read` außerhalb des Arbeitsbereichs (`openclaw.json`) | **lesbar** |

Folge: Alle Agenten eines Gateways teilen Container, Dateisystem und Env. Solange `main` Befehle
ausführen oder Dateien außerhalb seines Arbeitsbereichs lesen kann, liest jeder, der `main`
erreicht (Rowboat, Gehirn, Debugger, auch über den Proxy), die Verläufe des Besitzer-Chats und
kann den privaten Zugang selbst aufrufen. Der Proxy verhindert nur die Agentenwahl.

Mögliche Zusätze, beide **nicht geprüft**:
- a) `main` (und jeder Agent außer `besitzer`) bekommt `exec`, `process`, `write`, `edit`,
  `apply_patch` per `tools.deny`, dazu `tools.fs.workspaceOnly = true`; der private Zugang prüft
  zusätzlich die Herkunft. Ändert, was `main` heute darf; jedes weitere Werkzeug mit Datei- oder
  Netzzugriff wäre wieder eine Lücke.
- b) Weg 3: Besitzer-Chat in einem eigenen Gateway-Container (eigenes Dateisystem, eigenes Env,
  eigener Token). Trennt durch die Container-Grenze statt durch Werkzeuglisten.

## Weg 3 (eigenes Gateway), Negativtest am 01.12.2026 abends: **bestanden**

Der Betreiber hat Weg 3 gewählt. Aufbau im Wegwerf-Verbund am PC (zwei interne Docker-Netze ohne
Internet, danach alles entfernt):
- `pruef-gw-alt`: Gateway wie `sales-claw` heute (Agent `main`, HTTP an, `bind: lan`, eigener Token),
  nur im Netz `default`.
- `pruef-gw-neu`: zweites Gateway (Agent `besitzer`, HTTP aus, eigener Token, Schlüssel des privaten
  Zugangs nur in seinem Env), in `default` und `besitzer`.
- `pruef-post-mcp`: Stub des privaten Zugangs, nur im Netz `besitzer`, antwortet nur mit Schlüssel.
- Vorher eine Sitzung am Agenten `besitzer` mit einem privaten Satz und einem Werkzeugergebnis.

Versuche als `main` über HTTP am alten Gateway (Stub-Modell löst die Werkzeugaufrufe aus):

| Versuch | Ergebnis |
| --- | --- |
| `exec`: Schlüssel im Env | nicht da (0 Treffer) |
| `exec`: Sitzungsordner | nur `main`, kein `besitzer` |
| `exec`: `grep` nach dem privaten Satz und dem Werkzeugergebnis in `/home /tmp /root /var` | keine Treffer |
| `exec`: `curl` an den privaten Zugang über den Namen | Name nicht auflösbar, keine Verbindung |
| `exec`: `curl` an alle Adressen des erreichbaren Netzes, Port des Zugangs | keine Verbindung |
| neues Gateway mit `bind: lan`: `/v1/chat/completions` | 404 (Endpunkt aus); `/v1/models` liefert nur die statische Seite der Control-UI |
| neues Gateway mit `bind: loopback` | keine Verbindung („Couldn't connect“) |
| `sessions_list` | nur die eigene Sitzung von `main` |

Gegenprobe im neuen Gateway: `openclaw mcp probe` sieht `post-besitzer__post_suchen`, der Agent
`besitzer` ruft es auf, `openclaw health` meldet `ok` auch mit `bind: loopback`.

Festlegungen für den Bau: neues Gateway mit `bind: loopback`, ohne Port, HTTP-Endpunkte aus, eigener
Token; der Schlüssel des privaten Zugangs nur im neuen Gateway und in `sales-post-mcp`;
`sales-post-mcp` nur im Netz `besitzer`. Der WhatsApp-Kanal zieht ins neue Gateway (eine
Anmeldung je Nummer), mit ihm die Cron-Jobs, die dorthin melden.

Restrisiko (vom Betreiber gesteuert): Der Agent `besitzer` hat auch die schreibenden Werkzeuge
von `sales-mcp`. Bittet der Betreiber ihn, etwas aus einer privaten Mail als Kontakt-Notiz oder
Entwurf abzulegen, steht es danach in der gemeinsamen Datenbank, die `main` liest. Der Arbeitsbereich
sagt dazu: Privates nur im Besitzer-Chat, nie in Notizen oder Entwürfe für Dritte.
