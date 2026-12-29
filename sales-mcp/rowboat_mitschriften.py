"""Fertige Mitschriften fuer Rowboat bereitstellen (Tabelle rowboat_mitschriften, db/rowboat-mitschriften.sql).

Letzter Schritt des Taktgebers. Rowboat liest nur diese Tabelle; Transkript, Zitate, Bilder und
Stimmung kommen nie hinein. Eine Zeile entsteht erst, wenn Auswertung und Art feststehen und die
Sperrpruefung durchlief. Sie verschwindet nur bei einer festgestellten Sperre, bei leerer Auswertung,
beim Loeschantrag des Lernenden (`ausnehmen`) oder mit der Mitschrift (Kaskade): eine laufende
Neu-Auswertung oder eine Stoerung loescht nichts.

Logs: nur gekuerzte uid und Fehlerart, nie Titel, Art oder Inhalt.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
from datetime import datetime, timedelta, timezone

import auswertung as aw
import kurs_mitschrift
import mitschrift_bericht
import mitschrift_einordnung
import server
import termin_akte

LOG = logging.getLogger("rowboat_mitschriften")

SCHALTER = "ROWBOAT_MITSCHRIFTEN"
SCHEMAS = ("sales", "sales_test")       # nur der Basis-Laden, nie ein weiterer
ALLE = timedelta(minutes=2)
_letzter: datetime | None = None


def inhalt_aus(auswertung: dict) -> dict:
    """Die Felder fuer Rowboat, als Positivliste: Neues in der Auswertung geht nie von selbst mit."""
    a = auswertung

    def mit_datum(feld: str) -> list[dict]:
        return aw._eintraege(a.get(feld), 0, mit_datum=True, mit_beleg=False)

    return {
        "kurzfassung": aw._str(a.get("kurzfassung")),
        "entscheidungen": [e["text"] for e in aw._eintraege(a.get("entscheidungen"), 0, False, False)],
        "zusagen_eigene": mit_datum("zusagen_felix"),
        "zusagen_andere": mit_datum("zusagen_kunde"),
        "naechste_schritte": mit_datum("naechste_schritte"),
        "offene_fragen": aw._strings(a.get("offene_fragen")),
        "themen": [{"thema": v["thema"], "inhalt": v["inhalt"]} for v in aw._verlauf(a.get("verlauf"), 0)],
        "ideen": aw._strings(a.get("ideen")),
        "beteiligte": aw._strings(a.get("beteiligte")),
    }


def ausnehmen(conn, ids: list) -> None:
    """Loeschantrag des Lernenden, in dessen Transaktion: diese Mitschriften stehen Rowboat nie wieder
    bereit, ihre Zeilen gehen sofort. Gilt unabhaengig vom Schalter. Ein Fehler geht nach oben und rollt
    alles zurueck, der Antrag ist dann zu wiederholen; ohne Vermerk kaeme die Mitschrift still wieder."""
    if not ids:
        return
    # Nur Laeden ganz ohne die Tabellen haben nichts zu tun; fehlt bloss eine, soll es auffallen.
    if not conn.execute("select coalesce(to_regclass('rowboat_mitschriften'), "
                        "to_regclass('rowboat_mitschriften_aus')) as t").fetchone()["t"]:
        return
    conn.execute("insert into rowboat_mitschriften_aus (mitschrift_id) select unnest(%s::uuid[]) "
                 "on conflict do nothing", (ids,))
    conn.execute("delete from rowboat_mitschriften where mitschrift_id = any(%s::uuid[])", (ids,))


def _gesperrt(z: dict) -> bool:
    return bool(termin_akte.hat_gesperrte(z["uid"])
                or (z["kurs_lead_id"] and kurs_mitschrift.lernender_gesperrt(str(z["kurs_lead_id"]))))


def _freigegeben(z: dict) -> bool:
    if z["auswertung_status"] != "fertig" or not isinstance(z["auswertung_json"], dict) or not z["rubrik"]:
        return False
    # Solange die KI "Unsortiert" noch einmal versucht (termin_takt._ablage_einordnen), steht die Art nicht fest.
    return (z["rubrik"] != mitschrift_bericht.UNSORTIERT or z["rubrik_manuell"]
            or z["einordnung_versuche"] >= mitschrift_einordnung.MAX_VERSUCHE)


def _schreiben(z: dict) -> int:
    titel = z["titel"] or z["thema"] or "Termin"
    inhalt = json.dumps(inhalt_aus(z["auswertung_json"]), sort_keys=True)
    handbuch = bool(z["handbuch_pfad"]) and kurs_mitschrift.ist_kurs(z["rubrik"])
    stand = hashlib.sha256(json.dumps(
        [titel, z["beginn"].astimezone(timezone.utc).isoformat(), z["rubrik"], inhalt, handbuch]
    ).encode()).hexdigest()
    if stand == z["stand"]:
        return 0
    # Aus der Mitschrift statt nur mit Werten: inzwischen geloescht, neu in Auswertung, vermerkt oder mit
    # anderem Lernenden -> nichts. `for share` wartet auf einen laufenden Loeschantrag, der ihn gerade loest.
    return len(server._q(
        "insert into rowboat_mitschriften (mitschrift_id, titel, beginn, art, inhalt, handbuch, stand) "
        "select id, %s, %s, %s, %s::jsonb, %s, %s from termin_mitschriften "
        "where id = %s and auswertung_status = 'fertig' and kurs_lead_id is not distinct from %s::uuid "
        "and not exists (select 1 from rowboat_mitschriften_aus x where x.mitschrift_id = termin_mitschriften.id) "
        "for share "
        "on conflict (mitschrift_id) do update set titel = excluded.titel, beginn = excluded.beginn, "
        "art = excluded.art, inhalt = excluded.inhalt, handbuch = excluded.handbuch, "
        "stand = excluded.stand, aktualisiert_am = now() returning mitschrift_id",
        (titel, z["beginn"], z["rubrik"], inhalt, handbuch, stand, z["id"], z["kurs_lead_id"])))


def _eine(z: dict) -> int:
    if z["ausgenommen"] or z["auswertung_status"] == "leer" or _gesperrt(z):
        return len(server._q("delete from rowboat_mitschriften where mitschrift_id = %s "
                             "returning mitschrift_id", (z["id"],)))
    return _schreiben(z) if _freigegeben(z) else 0


def abgleichen(jetzt: datetime) -> int:
    """Zahl der angelegten, geaenderten und entfernten Zeilen."""
    global _letzter
    if os.environ.get(SCHALTER, "").strip() != "an" or server.SCHEMA not in SCHEMAS:
        return 0
    if _letzter is not None and timedelta(0) <= jetzt - _letzter < ALLE:
        return 0
    _letzter = jetzt
    getan = 0
    # Jede vorhandene Zeile kommt mit, gleich in welchem Stand: eine Sperre gilt auch waehrend
    # einer Neu-Auswertung.
    for z in server._q(
            "select m.id, m.uid, m.auswertung_status, m.auswertung_json, m.rubrik, m.rubrik_manuell, "
            "m.einordnung_versuche, m.kurs_lead_id, a.titel, a.thema, a.beginn, "
            "h.pfad as handbuch_pfad, r.stand, x.mitschrift_id is not null as ausgenommen "
            "from termin_mitschriften m join termin_akten a on a.uid = m.uid "
            "left join kurs_handbuch h on h.lead_id = m.kurs_lead_id "
            "left join rowboat_mitschriften r on r.mitschrift_id = m.id "
            "left join rowboat_mitschriften_aus x on x.mitschrift_id = m.id "
            "where r.mitschrift_id is not null or m.auswertung_status = 'fertig' "
            "order by a.beginn, m.id"):
        try:
            getan += _eine(z)
        except Exception as e:  # noqa: BLE001 - Zeile bleibt, wie sie ist; die anderen laufen weiter
            LOG.warning("Rowboat-Mitschrift uid=%s nicht abgeglichen (%s)",
                        mitschrift_bericht.uid8(z["uid"]), type(e).__name__)
    return getan
