# Terminbestätigung als automatischer Entwurf — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ein neu eingetragener Kundentermin legt sofort einen pending-Entwurf mit der Bestätigung an den Kunden an (Mail-Einladung oder WhatsApp); versendet wird erst nach Freigabe.

**Architecture:** `termin_bestaetigen` wird zu einem dünnen Werkzeug über einem Kern `_termin_festhalten(..., kunde_entwurf)`. Ein neuer Helfer `kunde_bestaetigen` wählt den Kanal nach dem Muster von `kunde_benachrichtigen`; der Mail-Weg nutzt `_termin_einladen` mit neuem Schalter `bestaetigung`. Oberfläche und AGENTS.md ziehen nach.

**Tech Stack:** Python 3 (sales-mcp, psycopg), PostgreSQL-Schema `sales_test`, pytest im Container; Kalender-Oberfläche TypeScript + Vite + Vitest (`kalender/`).

**Spec:** `docs/superpowers/specs/2026-12-15-terminbestaetigung-entwurf-design.md`

## Global Constraints

- Es wird nichts versendet. Jeder Kundenentwurf hat `status = 'pending'`.
- Terminnachrichten laufen mit `termin_bezug=True` und `thema="termin"`; es wird **keine** Werbe-Einwilligung gebucht (`consent_status` bleibt, keine Aktivität `werbe_einwilligung`).
- Die Signatur des Agent-Werkzeugs `termin_bestaetigen(lead_id, datum, uhrzeit, dauer_minuten=TERMIN_DAUER_VORGABE, thema="Erstgespraech", ort="", konferenz_raum=False)` bleibt unverändert (`tests/test_termin.py:709` prüft sie).
- Ein scheiternder Kundenentwurf darf den Termin nie verhindern: Termin, ICS, Wiedervorlage und Aktivität `termin` stehen trotzdem.
- Kunden-Texte gesiezt, echte Umlaute, keine Produkt-/Tarifaussage (§34d).
- Arbeitsplatz: Worktree `C:\Users\User\ClaudeWork\wt-sales-terminbestaetigung`, Zweig `cc/sales-terminbestaetigung` ab `origin/feat/stufe-1-fundament` `dd7da00`. WORKBOARD-Claim `cc-sales-terminbestaetigung`. Nicht anfassen: Titelzeile in `ui.py` (Claim `cc-sales-posttitel`).
- Tests laufen nur im Container (server.py braucht mcp 2.0). Vor dem ersten Lauf prüfen, wo sales-claw heute läuft (Stand 24.11.: VM `offload-vm`), dann wie im Plan `2026-11-24-post-assistent-stufe1-gesendet.md` Abschnitt „Arbeitsplatz und Testlauf“: Stand per `git archive HEAD` hinüber, `docker run ... python -m pytest -q -p no:cacheprovider <tests>`, nur ein Lauf gleichzeitig auf `sales_test` (`docker ps` vorher). Vergleichsbasis aus `git archive dd7da00`, nie `git stash`.
- Conventional Commits auf `cc/sales-terminbestaetigung`, mit `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Kein Push, kein Ausrollen ohne Felix' Ja.

## Review Focus

1. **Kontakt mit Mail steht auf der Sperrliste / hat Löschantrag / ist privat** → kein Entwurf, Termin steht, `kunden_entwurf_hinweis` nennt den Grund. Test in Task 2: `test_gesperrter_kontakt_termin_steht_ohne_entwurf`.
2. **Termin über die Oberfläche geändert, nachdem die Bestätigung per Mail entworfen wurde** → `kunde_benachrichtigen` schreibt dieselbe UID mit `folge` 1 fort (keine zweite Buchung beim Kunden). Test in Task 2: `test_aenderung_nach_bestaetigung_schreibt_uid_fort`.
3. **Termin ändern oder verschieben** → kein zusätzlicher Bestätigungsentwurf aus dem Kern. Test in Task 2: `test_aendern_und_verschieben_legen_keine_bestaetigung_an`.
4. **Kein Absender konfiguriert (`EMAIL_ABSENDER` leer)** → Termin steht, Hinweis nennt das, keine verwaiste `.ics` aus der Einladung. Test in Task 2: `test_ohne_absender_termin_steht_mit_hinweis`.
5. **Bot legt nach dem Werkzeug noch einen Entwurf aus `bestaetigungstext` an** → doppelte Nachricht. Abgesichert über AGENTS.md (Task 3); Test in Task 3: `test_agents_termine_kein_zweiter_entwurf`.

---

### Task 1: Bestätigungs-Wortlaut in `_termin_einladen`

**Files:**
- Modify: `sales-mcp/server.py` (`_termin_einladen`, ab Zeile 2194)
- Test: `sales-mcp/tests/test_termin_einladen.py` (anhängen)

**Interfaces:**
- Produces: `_termin_einladen(lead_id, datum, uhrzeit, dauer_minuten=TERMIN_DAUER_VORGABE, thema="Erstgespraech", ort="", eingeladene="", uid="", folge=0, auftrag_betreiber=False, termin_bezug=False, bestaetigung: bool = False) -> str` (JSON). Bei `bestaetigung=True`: Betreff `f"Terminbestätigung: {thema_kurz}"`, keine Nachfass-Wiedervorlage (Schlüssel `wiedervorlage` fehlt in der Antwort), Aktivität `einladung_entworfen` mit zusätzlichem `"bestaetigung": true`. Das Agent-Werkzeug `termin_einladen` bekommt den Parameter **nicht**.

- [ ] **Step 1: Failing tests schreiben**

```python
def test_bestaetigung_wortlaut_und_betreff():
    lead = _lead()  # vorhandener Helfer der Datei mit Mail + Einwilligung
    r = json.loads(server._termin_einladen(lead, _tag(), "14:30", 45, "Beratung",
                                           termin_bezug=True, bestaetigung=True))
    d = server._q("select subject, body, status from drafts where id = %s", (r["draft_id"],))[0]
    assert d["subject"] == "Terminbestätigung: Beratung"
    assert "bestätige" in d["body"] and "schlage" not in d["body"]
    assert d["status"] == "pending"

def test_bestaetigung_ohne_nachfass_wiedervorlage():
    lead = _lead()
    r = json.loads(server._termin_einladen(lead, _tag(), "14:30", termin_bezug=True, bestaetigung=True))
    assert "wiedervorlage" not in r
    assert not server._q("select 1 from activities where lead_id = %s and type = 'wiedervorlage'", (lead,))
    akt = server._q("select payload from activities where lead_id = %s and type = 'einladung_entworfen'", (lead,))
    assert akt[0]["payload"]["bestaetigung"] is True

def test_agent_werkzeug_kennt_bestaetigung_nicht():
    assert "bestaetigung" not in inspect.signature(server.termin_einladen).parameters
```

(`_lead` steht in der Datei; `_tag` ist hier ein Kürzel für den Datumshelfer, den die Datei schon nutzt. Aktivitätstyp der Wiedervorlage ist `'wiedervorlage'`, `server.py:1701`.)

- [ ] **Step 2: Laufen lassen, FAIL erwartet** — `python -m pytest -q tests/test_termin_einladen.py -k bestaetigung` → `TypeError: unexpected keyword argument 'bestaetigung'`.

- [ ] **Step 3: Implementieren.** Text bei `bestaetigung=True` (Ort- und Mitschrift-Zeile wie bisher):

```
Hallo {name},

hiermit bestätige ich unseren Termin:
{Wochentag}, {TT.MM.JJJJ} um {HH:MM} Uhr ({dauer} Minuten)

{ortzeile}{hinweiszeile}Ihr Kalenderprogramm zeigt diese Mail als Termin – mit „Ja“ steht er auch in Ihrem Kalender. Falls etwas dazwischenkommt, sagen Sie einfach kurz Bescheid.

Viele Grüße
```

Hinweis in der Antwort bei `bestaetigung=True`: „Die Bestätigung liegt zur Freigabe. Es ging nichts raus.“

- [ ] **Step 4: Tests grün** — `python -m pytest -q tests/test_termin_einladen.py` → alle PASS (auch die bestehenden).

- [ ] **Step 5: Commit** — `feat(termine): Einladung kann als Bestätigung entworfen werden`

---

### Task 2: Kern `_termin_festhalten`, Helfer `kunde_bestaetigen`, Aufrufer umstellen

**Files:**
- Modify: `sales-mcp/server.py` (`termin_bestaetigen` 2008–2181, `termin_verschieben` ~9724, `termin_aendern` ~9760, neben `kunde_benachrichtigen` ~9773)
- Create: `sales-mcp/tests/test_termin_bestaetigung_entwurf.py` (Fixture wie `tests/test_termin_aendern.py:17-28`, Helfer `_lead_mail`/`_lead_whatsapp`/`_lead_ohne_kanal` von dort übernehmen)
- Modify (nur Testaufbau): bestehende Tests, die `server.termin_bestaetigen` als Vorbereitung nutzen und danach Entwürfe zählen

**Interfaces:**
- Consumes: `_termin_einladen(..., termin_bezug=True, bestaetigung=True)` aus Task 1.
- Produces:
  - `kunde_bestaetigen(lead_id: str, termin: dict) -> dict` — `termin` hat die Schlüssel von `antwort["termin"]` (`datum`, `uhrzeit`, `dauer_minuten`, `thema`, `ort`). Liefert `{"draft_id": str, "kanal": "email"|"whatsapp"}`, `{"fehler": str}` oder `{"hinweis": KEIN_KANAL_HINWEIS}`. Kein Agent-Werkzeug, nicht in `WERKZEUGE`.
  - `_termin_festhalten(lead_id, datum, uhrzeit, dauer_minuten=TERMIN_DAUER_VORGABE, thema="Erstgespraech", ort="", konferenz_raum=False, kunde_entwurf: bool = False) -> str` mit `@_gesichert`, enthält den heutigen Rumpf von `termin_bestaetigen`.
  - Antwort-JSON bei `kunde_entwurf=True` zusätzlich: `"kunden_entwurf": {"draft_id": str, "kanal": str}` **oder** `"kunden_entwurf_hinweis": str`.
  - `termin_bestaetigen(...)` (Signatur unverändert) `= _termin_festhalten(..., kunde_entwurf=True)`; `termin_verschieben`/`termin_aendern` rufen `_termin_festhalten(..., kunde_entwurf=False)`.

- [ ] **Step 1: Failing tests schreiben** (`tests/test_termin_bestaetigung_entwurf.py`)

```python
def test_mail_kontakt_bekommt_pending_einladung():
    lead = _lead_mail()
    a = json.loads(server.termin_bestaetigen(lead, _tag(3), "14:30", thema="Beratung"))
    assert a["kunden_entwurf"]["kanal"] == "email"
    d = server._q("select status, subject, media_ref from drafts where lead_id = %s", (lead,))
    assert [z["status"] for z in d] == ["pending"]
    assert d[0]["subject"] == "Terminbestätigung: Beratung" and d[0]["media_ref"].endswith(".ics")

def test_whatsapp_kontakt_bekommt_text():
    lead = _lead_whatsapp()
    a = json.loads(server.termin_bestaetigen(lead, _tag(3), "10:00"))
    assert a["kunden_entwurf"]["kanal"] == "whatsapp"
    body = server._q("select body from drafts where lead_id = %s", (lead,))[0]["body"]
    assert body.startswith("Hallo Wanda,") and "Ihr Termin steht" in body

def test_ohne_kanal_termin_steht_mit_hinweis():
    lead = _lead_ohne_kanal()
    a = json.loads(server.termin_bestaetigen(lead, _tag(3), "10:00"))
    assert a["termin"]["uid"] and a["kunden_entwurf_hinweis"] == server.KEIN_KANAL_HINWEIS
    assert _status(lead) == []

def test_bucht_keine_einwilligung():
    lead = <Lead mit E-Mail, consent_status 'unknown'>  # wie tests/test_ui_kalender.py:367
    json.loads(server.termin_bestaetigen(lead, _tag(3), "11:00"))
    assert _status(lead) == ["pending"]
    assert consent_status(lead) == "unknown" and keine Aktivität 'werbe_einwilligung'

def test_gesperrter_kontakt_termin_steht_ohne_entwurf():      # Review Focus 1
    lead = _lead_mail(); <Kontakt privat setzen, Muster aus den Privat-Tests>
    a = json.loads(server.termin_bestaetigen(lead, _tag(3), "11:00"))
    assert a["termin"]["uid"] and a["kunden_entwurf_hinweis"] and _status(lead) == []
    assert server._termin_zeile(lead, a["termin"]["uid"]) is not None

def test_aenderung_nach_bestaetigung_schreibt_uid_fort():     # Review Focus 2
    lead = _lead_mail(); t = json.loads(server.termin_bestaetigen(lead, _tag(3), "14:30"))["termin"]
    uid_kunde = <payload.uid der Aktivität einladung_entworfen>
    r = server.kunde_benachrichtigen(lead, t, {**t, "uhrzeit": "16:00"})
    neu = <jüngste einladung_entworfen>
    assert neu["uid"] == uid_kunde and neu["folge"] == 1

def test_aendern_und_verschieben_legen_keine_bestaetigung_an():  # Review Focus 3
    lead = _lead_mail(); t = json.loads(server.termin_bestaetigen(lead, _tag(3), "14:30"))["termin"]
    server.termin_aendern(lead, t["uid"], uhrzeit="15:00")
    t2 = <neuer termin aus der Antwort>; server.termin_verschieben(lead, t2_uid, _tag(4), "09:00")
    assert _status(lead) == ["pending"]          # nur die erste Bestätigung

def test_ohne_absender_termin_steht_mit_hinweis(monkeypatch):  # Review Focus 4
    monkeypatch.setattr(mail_dispatch, "EMAIL_ABSENDER", "")
    lead = _lead_mail(); a = json.loads(server.termin_bestaetigen(lead, _tag(3), "14:30"))
    assert a["termin"]["uid"] and "Absender" in a["kunden_entwurf_hinweis"]
    assert not any(n.startswith("einladung-") for n in os.listdir(medien.ERZEUGT_VERZEICHNIS))

def test_kunde_bestaetigen_ist_kein_werkzeug():
    assert server.kunde_bestaetigen not in server.WERKZEUGE
```

- [ ] **Step 2: FAIL erwartet** — `python -m pytest -q tests/test_termin_bestaetigung_entwurf.py` → `KeyError: 'kunden_entwurf'` bzw. `AttributeError: kunde_bestaetigen`.

- [ ] **Step 3: Implementieren.**
  - `kunde_bestaetigen`: Mail vorhanden → `_termin_einladen(lead_id, datum, uhrzeit, dauer, thema, ort, termin_bezug=True, bestaetigung=True)`; sonst WhatsApp freigegeben (`_whatsapp_freigegeben`) → `_entwurf_erstellen(lead_id, "whatsapp", f"Hallo {vorname}, " + _bestaetigungstext(beginn, dauer, thema, ort), termin_bezug=True, thema="termin")`; sonst `{"hinweis": KEIN_KANAL_HINWEIS}`. Kein Rückfall von Mail auf WhatsApp.
  - In `_termin_festhalten` nach dem Insert der Aktivität `termin`: bei `kunde_entwurf` `kunde_bestaetigen` aufrufen, in `try/except psycopg.Error` (→ Hinweis „Datenbank nicht erreichbar“). Ergebnis auf `kunden_entwurf` bzw. `kunden_entwurf_hinweis` abbilden (`fehler` und `hinweis` beide nach `kunden_entwurf_hinweis`, mit Präfix „Keine Bestätigung angelegt: “ bei `fehler`).
  - Der bisherige ICS-Hinweis („haenge sie mit entwurf_erstellen … an“) entfällt, wenn `kunden_entwurf` gesetzt ist; dann: „Die Bestätigung an den Kunden liegt als Entwurf zur Freigabe ({kanal}).“
  - Docstring von `termin_bestaetigen` anpassen: Bestätigung entsteht als pending-Entwurf, nichts wird versendet.

- [ ] **Step 4: Neue Tests grün** — gleicher Befehl → PASS.

- [ ] **Step 5: Bestehende Termintests laufen lassen** — `python -m pytest -q tests/test_termin.py tests/test_termin_aendern.py tests/test_termin_einladen.py tests/test_termin_akte.py tests/test_termin_takt.py tests/test_thema_entitaeten.py tests/test_ui_todo.py tests/test_terminkarte_werkzeuge.py tests/test_postfach.py tests/test_historie.py tests/test_werkzeuge.py tests/test_recherche.py`. Wo ein Test nur wegen des neuen Entwurfs rot wird (Entwurfszählung nach `termin_bestaetigen` als Vorbereitung, z. B. `test_termin_aendern.py::_termin`, `test_termin.py:451`), den **Aufbau** auf `server._termin_festhalten(..., kunde_entwurf=False)` umstellen — nie die Prüfung abschwächen. FAILED-Liste gegen die Basis `dd7da00` vergleichen; Ziel: keine neue Rotmeldung.

- [ ] **Step 6: Commit** — `feat(termine): neuer Kundentermin legt die Bestätigung als Entwurf an`

---

### Task 3: AGENTS.md und Architektur-Doku

**Files:**
- Modify: `config/workspace/AGENTS.md` (Abschnitt „## Termine“, ~Zeile 85–110)
- Modify: `docs/02_ARCHITECTURE.md` (Abschnitt „Termine: `termin_bestaetigen`, ICS …“, ~Zeile 1030–1043)
- Test: `sales-mcp/tests/test_agents_regeln.py` (anhängen; Muster der Datei: `TEXT` = Inhalt von AGENTS.md)

- [ ] **Step 1: Failing test**

```python
def test_agents_termine_kein_zweiter_entwurf():
    abschnitt = TEXT.split("## Termine", 1)[1].split("\n## ", 1)[0]
    assert "kunden_entwurf" in abschnitt
    assert "kein zweiter Entwurf" in abschnitt
    assert "kopiert der Betreiber sie von Hand" not in abschnitt
```

- [ ] **Step 2: FAIL erwartet** — `python -m pytest -q tests/test_agents_regeln.py -k zweiter`.

- [ ] **Step 3: Text ändern.** AGENTS.md: der Punkt `bestaetigungstext` wird ersetzt durch `kunden_entwurf` — „Die Bestätigung an den Kontakt liegt schon als Entwurf zur Freigabe (Mail-Einladung oder WhatsApp). Sag das. Leg **kein zweiter Entwurf** mit dem `bestaetigungstext` an.“ Plus: bei `kunden_entwurf_hinweis` den Hinweis wörtlich weitergeben. Der Punkt `pfad` verliert den Handkopier-Satz. Die Zeile 291 („Kommt `kein_termin` zurück …“) und 298 (Terminkarte) bleiben. 02_ARCHITECTURE.md: Absatz „Es lädt niemanden ein … versendet nichts“ aktualisieren: es entsteht ein pending-Entwurf mit `termin_bezug`, das Gate bleibt; die Erinnerung am Vortag bleibt beim Betreiber.

- [ ] **Step 4: PASS** — `python -m pytest -q tests/test_agents_regeln.py`.

- [ ] **Step 5: Commit** — `docs(termine): Bot nennt den Bestätigungsentwurf statt ihn anzubieten`

---

### Task 4: Oberfläche — Häkchen „Bestätigung“, Vorgabe an

**Files:**
- Modify: `sales-mcp/ui_kalender.py:360-398`
- Modify: `kalender/src/fenster.ts:319-347` (+ `kalender/src/fenster.test.ts`)
- Regenerate: `sales-mcp/static/kalender/*` per `npm run build` in `kalender/`
- Test: `sales-mcp/tests/test_ui_kalender.py:344-389`

**Interfaces:**
- Consumes: `_termin_festhalten(..., kunde_entwurf=...)` und Antwortschlüssel `kunden_entwurf` / `kunden_entwurf_hinweis` aus Task 2.

- [ ] **Step 1: Tests anpassen/schreiben** (`test_ui_kalender.py`)

```python
def test_post_kundentermin_legt_bestaetigung_an():          # ersetzt ..._mit_einladung_legt_pending_entwurf_an
    lead = _lead_mail()
    d = _senden("POST", "/kalender/termine", {"art": "kunde", "lead_id": lead, "thema": "Beratung",
        "beginn": _um(3, 14, 30).isoformat(), "dauer_minuten": 45, "ort": "Buero"}).json()
    assert d["entwurf"]["kanal"] == "email"
    assert [z["status"] for z in _entwuerfe(lead)] == ["pending"]
    assert server._q("select subject from drafts where lead_id = %s", (lead,))[0]["subject"].startswith("Terminbestätigung")

def test_post_kundentermin_einladung_false_legt_keinen_entwurf_an():   # ersetzt ..._ohne_einladung_...
    ... "einladung": False ...
    assert "entwurf" not in antwort.json() and _entwuerfe(lead) == []

def test_post_kundentermin_ohne_kanal_meldet_hinweis():
    lead = <Lead ohne Mail, ohne WhatsApp-Freigabe>
    d = <POST ohne einladung>.json()
    assert server.KEIN_KANAL_HINWEIS in " ".join(d.get("hinweise", []) + [d.get("hinweis", "")])
```

`test_post_kundentermin_mit_einladung_bucht_keine_einwilligung` bleibt (prüft jetzt den Bestätigungsweg).

- [ ] **Step 2: FAIL erwartet** — `python -m pytest -q tests/test_ui_kalender.py -k kundentermin`.

- [ ] **Step 3: Implementieren.** `einladung = body.get("einladung", True)`; statt `server.termin_bestaetigen` + separatem `_termin_einladen` ein Aufruf `server._termin_festhalten(lead_id, datum, uhrzeit, dauer, thema.strip(), ort, kunde_entwurf=einladung)`; `daten["entwurf"]` aus `b["kunden_entwurf"]`, `b["kunden_entwurf_hinweis"]` in `hinweise`. Die Hinweis-Form (`_mit_hinweisen`) bleibt. `fenster.ts`: Häkchen `checked: true`, Beschriftung „ Bestätigung an den Kunden als Entwurf anlegen“; `fenster.test.ts` auf Vorgabe `true` und neue Beschriftung prüfen.

- [ ] **Step 4: Grün** — `python -m pytest -q tests/test_ui_kalender.py` und in `kalender/`: `npm test` → PASS; dann `npm run build` und prüfen, dass `sales-mcp/static/kalender/kalender.js` die neue Beschriftung enthält.

- [ ] **Step 5: Commit** — `feat(kalender): Bestätigung an den Kunden standardmäßig als Entwurf`

---

### Task 5: Gesamtlauf

- [ ] **Step 1:** Volle Suite im Container (~75 min, im Hintergrund), FAILED-Liste gegen Basis `dd7da00` per `comm` über die Test-Kennungen. Erwartet: keine neue Rotmeldung.
- [ ] **Step 2:** Ergebnis Felix zeigen (Entwurfstext Mail + WhatsApp als Bild oder Zitat). Zusammenführen nach `feat/stufe-1-fundament`, Push und Ausrollen (`deploy/update.sh` auf dem Zielrechner, dann `rowboat-anbinden.sh` + `smoke.sh`) **nur nach eigenem Ja**.
