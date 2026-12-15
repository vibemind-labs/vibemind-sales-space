# Terminbestätigung als automatischer Entwurf — Design (kurz)

Stand 15.12.2026. Auftraggeber: Felix („Entwurf automatisch“, „Ja, Bauplan“).
Auslöser: eine Nutzerin fragte, ob Personen eine automatische Terminbestätigung bekommen können.

## Absicht

Wird ein Termin mit einem Kunden fest vereinbart und eingetragen, liegt **sofort ein Entwurf
mit der Bestätigung an den Kunden** in den Freigaben. Der Berater klickt nur noch „Freigeben“.
Raus geht nichts ohne Freigabe — die Schleuse bleibt der einzige Weg zum Kunden.

## Heute

- `termin_bestaetigen` (server.py) hält den Termin fest (ICS, CalDAV, Wiedervorlage am Vortag)
  und liefert `bestaetigungstext` — nur als Vorschlag. AGENTS.md: Bot bietet den Entwurf an.
- `kunde_benachrichtigen` legt bei **Änderung/Absage** schon automatisch einen Entwurf an:
  Mail → Kalendereinladung (`_termin_einladen`, `termin_bezug=True`), sonst WhatsApp wenn
  freigegeben, sonst Hinweis `KEIN_KANAL_HINWEIS`.
- Oberfläche `/kalender` (ui_kalender.py) hat ein Häkchen „Einladung als Entwurf anlegen“
  (Vorgabe aus). Es ruft `_termin_einladen` mit dem Wortlaut „ich schlage folgenden Termin vor“.

## Ziele

- Neuer Kundentermin (Chat-Werkzeug `termin_bestaetigen` und Oberfläche) → genau ein
  pending-Entwurf an den Kunden, Kanal wie `kunde_benachrichtigen`.
- Wortlaut ist eine **Bestätigung**, kein Vorschlag.
- Spätere Änderung über die Oberfläche schreibt dieselbe Kalenderbuchung beim Kunden fort.

## Nicht-Ziele

- Kein Versand ohne Freigabe. Keine Erinnerung an den Kunden am Vortag (später, eigenes Ja).
- `termin_verschieben` (Agent) bleibt wie heute: kein Entwurf.
- Keine Änderung an UWG-Tor, Sperrliste, Löschantrag, privat, WhatsApp-Freigabe.

## Anti-Ziele

- Zwei Nachrichten an den Kunden zum selben Termin (Bot legt zusätzlich einen an; Ändern legt
  zusätzlich einen an).
- Ein Termin, der nicht entsteht, weil der Entwurf scheitert.

## Entscheidungen

- **Felix:** Entwurf automatisch, Freigabe bleibt (statt Versand ohne Klick).
- **Felix (im Entwurf abgesegnet):** die Bestätigung ist eine Terminnachricht, keine Werbung —
  `termin_bezug=True` wie bei `kunde_benachrichtigen`. Das gilt auch, wenn der Chat-Bot den
  Termin einträgt. Begründung: der Text ist fest vom System gebaut, der Agent schreibt ihn nicht.
- **Meine Calls:**
  - Kanalreihenfolge wie `kunde_benachrichtigen`: Mail vor WhatsApp, kein Rückfall auf
    WhatsApp, wenn der Mail-Entwurf scheitert (Grund steht im Hinweis).
  - Mail = echte Kalendereinladung über `_termin_einladen` mit neuem Schalter `bestaetigung`:
    Betreff „Terminbestätigung: …“, Bestätigungs-Wortlaut, **keine** Nachfass-Wiedervorlage.
    Grund: Der Versand macht aus jeder `.ics` einen `METHOD:REQUEST`-Teil; die schlichte
    Datei aus `termin_bestaetigen` hat weder METHOD noch ORGANIZER. Und `kunde_benachrichtigen`
    findet die Einladung später über `einladung_entworfen` und schreibt UID/SEQUENCE fort.
  - Das Häkchen in der Oberfläche wird „Bestätigung an den Kunden als Entwurf anlegen“,
    Vorgabe **an**. Fehlt `einladung` in der Anfrage, gilt `true`.
  - Kern-Aufteilung: `_termin_festhalten(..., kunde_entwurf: bool)`; das Werkzeug
    `termin_bestaetigen` behält seine Signatur (Agent-Schema unverändert) und ruft den Kern
    mit `True`; `termin_verschieben`/`termin_aendern` mit `False`.

## Für den Bauenden offen

Wortlaut-Feinschliff innerhalb der Vorgaben im Plan, Testnamen, Reihenfolge der Edits.
