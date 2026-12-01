"""Hinweise auf dringende Business-Mails (01.12.2026, Teil von 3d, ohne Besitzer-Chat).

Der Betreiber will von wichtigen Business-Mails sofort erfahren, von privaten nie.
Die Einordnung (3a) setzt `bereich` und `dringlichkeit`; hier wird nur gelesen und
vermerkt, was schon gemeldet ist. Eine Mail wird nie versendet oder weitergeleitet:
`deploy/post-hinweise.sh` stellt den Text dem Betreiber per Telegram zu.

Regeln (Plan 3c+3d, angepasst auf Business):
- nur eingehend, offen, nicht geloescht, `bereich = 'business'`, `dringlichkeit = 'sofort'`,
  Besitzer dieses Containers, eingegangen in den letzten 24 Stunden, noch nicht gemeldet
- je Mail nur Absender und Betreff, nie Text; eine Mail mit Anweisung an eine KI, die
  noch nicht freigegeben ist, bekommt den Zusatz "bitte in den Freigaben pruefen"
- hoechstens HINWEISE_MAX_TAG Nachrichten am Tag, keine zwischen 20 und 7 Uhr (Berlin),
  hoechstens MAILS_JE_NACHRICHT Mails je Nachricht
- erst vermerken, dann zustellen: schlaegt die Zustellung fehl, kommt die Mail nicht
  noch einmal (lieber ein Hinweis zu wenig als einer doppelt)

Aufruf: `python -m post_hinweise` druckt den Text oder nichts.
"""
from __future__ import annotations

import sys
import uuid
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

import post_struktur

BERLIN = ZoneInfo("Europe/Berlin")
HINWEISE_MAX_TAG = 3
MAILS_JE_NACHRICHT = 5
RUHE_AB = time(20, 0)
RUHE_BIS = time(7, 0)
ALTER_MAX = timedelta(hours=24)
_BETREFF_MAX = 120


def _in_ruhezeit(ortszeit: datetime) -> bool:
    t = ortszeit.timetz().replace(tzinfo=None)
    return t >= RUHE_AB or t < RUHE_BIS


def _zeile(m: dict) -> str:
    absender = " ".join(str(m.get("von") or "unbekannt").split())[:_BETREFF_MAX]
    betreff = " ".join(str(m.get("betreff") or "(ohne Betreff)").split())[:_BETREFF_MAX]
    seit = m["datum"].astimezone(BERLIN).strftime("%H:%M") if m.get("datum") else "?"
    zusatz = (" – bitte in den Freigaben prüfen"
              if m.get("enthaelt_anweisung") and m.get("anweisung_entscheid") != "freigegeben"
              else "")
    return f"Dringend: {absender} – {betreff} (seit {seit}){zusatz}"


def faellige(jetzt: datetime | None = None, besitzer: str | None = None) -> str:
    """Text der naechsten Hinweis-Nachricht oder "" (nichts faellig, Ruhezeit,
    Tagesgrenze erreicht oder kein Besitzer gesetzt). Vermerkt die gemeldeten Mails."""
    import server
    jetzt = jetzt or datetime.now(BERLIN)
    if jetzt.tzinfo is None:
        raise ValueError("jetzt braucht eine Zeitzone")
    besitzer = post_struktur.container_besitzer() if besitzer is None else besitzer
    if not besitzer:
        return ""
    ortszeit = jetzt.astimezone(BERLIN)
    if _in_ruhezeit(ortszeit):
        return ""
    tagesanfang = datetime.combine(ortszeit.date(), time(0, 0), tzinfo=BERLIN)
    with server.pool.connection() as conn:
        with conn.transaction():
            # Eine Abfrage nach der anderen: die Tagesgrenze zaehlt Nachrichten,
            # zwei gleichzeitige Laeufe duerften sonst beide die letzte nehmen.
            conn.execute("select pg_advisory_xact_lock(hashtext('post_hinweise'))")
            schon = conn.execute(
                "select count(distinct nachricht) as n from post_hinweise "
                "where gemeldet_am >= %s", (tagesanfang,)).fetchone()["n"]
            if schon >= HINWEISE_MAX_TAG:
                return ""
            mails = conn.execute(
                "select m.id, m.von, m.betreff, m.datum, m.enthaelt_anweisung, "
                "m.anweisung_entscheid from post_mails m "
                "where m.richtung = 'eingang' and m.status <> 'geloescht' "
                "and m.erledigt_am is null and m.bereich = 'business' "
                "and m.dringlichkeit = 'sofort' and m.besitzer = %s "
                "and coalesce(m.datum, m.gesehen_am) >= %s "
                "and not exists (select 1 from post_hinweise h where h.mail_id = m.id) "
                "order by coalesce(m.datum, m.gesehen_am) asc, m.id "
                "limit %s for update of m skip locked",
                (besitzer, jetzt - ALTER_MAX, MAILS_JE_NACHRICHT)).fetchall()
            if not mails:
                return ""
            nachricht = uuid.uuid4()
            for m in mails:
                conn.execute(
                    "insert into post_hinweise (mail_id, gemeldet_am, nachricht) "
                    "values (%s, %s, %s) on conflict (mail_id) do nothing",
                    (m["id"], jetzt, nachricht))
    return "\n".join(_zeile(m) for m in mails)


if __name__ == "__main__":
    text = faellige()
    if text:
        sys.stdout.write(text + "\n")
