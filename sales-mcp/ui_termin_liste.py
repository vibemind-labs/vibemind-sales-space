"""Kommende Termine mit dem Stand des Bots, als JSON fuer die App (GET /termine/kommende.json).

Rowboat zeigt sie auf seiner Seite "Meetings"; gehandelt wird nur in der Akte und auf der
Steuerseite. Dabei sind heute und die naechsten drei Tage, solange ein Termin weder abgesagt
noch zu Ende ist, und immer jeder, bei dem der Bot gerade im Raum ist oder wartet.

Ein Fehler der Datenbank ergibt 5xx, nie eine leere Liste. `ui` wird hereingereicht, nie
importiert."""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, time, timedelta, timezone

from psycopg_pool import PoolTimeout
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse
from starlette.routing import Route

import kalender_sicht
import server
import termin_akte
from ui_freigabe_offen import einzeilig
from ui_termin_live import ZUSTAND_SPALTEN, _iso, _pfad, zustand

LOG = logging.getLogger("sales-ui")

PFAD = "/termine/kommende.json"
EINTRAEGE_MAX = 50
TAGE = 4                                # heute und die naechsten drei
IN_AUFNAHME = termin_akte.WUNSCH_STATUS
# So lange nach dem Beginn darf der Bot noch fehlen, danach stimmt etwas nicht.
BOT_FRIST = timedelta(minutes=2)
# Nie aendern: daran erkennt die App einen Termin wieder.
NAMENSRAUM = uuid.UUID("baa3f9d2-192f-4edc-a90c-9a42467b3959")
_STAND_ZUSTAND = {"pausiert": "pausiert", "notbremse": "beendet", "nicht_bestaetigt": "pruefen",
                  "weiter_nicht_bestaetigt": "pruefen", "notbremse_nicht_bestaetigt": "pruefen"}
_STAND_STATUS = {"laeuft": "laeuft", "wartet_auf_einlass": "wartet", "fertig": "beendet",
                 "fehlgeschlagen": "pruefen", "ohne_aufnahme": "ohne-aufnahme",
                 "kein_link": "kein-link"}


def kennung(uid: str) -> str:
    """Stabil je Termin; die uid laesst sich daraus nicht ablesen."""
    return str(uuid.uuid5(NAMENSRAUM, uid))


def stand_aus(zeile: dict, jetzt: datetime, gesperrt: bool) -> str:
    """Ein Wort fuer Rowboat. Eine noch nicht bestaetigte Pause heisst weiter
    "laeuft": bis der Bot sie bestaetigt, nimmt er auf."""
    status = zeile["status"]
    if status in IN_AUFNAHME:
        return _STAND_ZUSTAND.get(zustand(zeile, jetzt), _STAND_STATUS[status])
    if status != "geplant":
        return _STAND_STATUS[status]
    if zeile["kein_bot"] or gesperrt:
        return "ohne-bot"
    return "pruefen" if jetzt - zeile["beginn"] > BOT_FRIST else "kommt"


def _zeilen(jetzt: datetime) -> list[dict]:
    zone = kalender_sicht._zone()
    grenze = datetime.combine(jetzt.astimezone(zone).date() + timedelta(days=TAGE), time(), zone)
    return server._q(
        f"select a.uid, a.titel, a.thema, a.beginn, a.ende, a.kein_bot, {ZUSTAND_SPALTEN}, "
        "count(*) over () as gesamt from termin_akten a "
        "where a.status = any(%s) or (a.abgesagt_am is null and a.ende > %s and a.beginn < %s) "
        "order by a.beginn, a.uid limit %s",
        (list(IN_AUFNAHME), jetzt, grenze, EINTRAEGE_MAX))


def _staende(zeilen: list[dict], jetzt: datetime) -> list[str]:
    """Scheitert die Sperrpruefung eines Termins, steht er auf "pruefen"; die uebrigen
    bleiben. Ohne freie Verbindung wird nicht weitergefragt: jede Frage wartete von neuem."""
    staende, fehler, ohne_verbindung = [], [], False
    for z in zeilen:
        gesperrt = False
        if z["status"] == "geplant" and not z["kein_bot"]:
            try:
                gesperrt = None if ohne_verbindung else termin_akte.hat_gesperrte(z["uid"])
            except Exception as f:  # noqa: BLE001 - ein Termin darf die uebrigen nie mitreissen
                gesperrt, ohne_verbindung = None, isinstance(f, PoolTimeout)
                fehler.append(type(f).__name__)
        staende.append("pruefen" if gesperrt is None else stand_aus(z, jetzt, gesperrt))
    if fehler:
        LOG.warning("Termine-Liste: Sperrpruefung %d-mal gescheitert (%s)",
                    len(fehler), ", ".join(sorted(set(fehler))))
    return staende


def liste(jetzt: datetime) -> dict:
    zeilen = _zeilen(jetzt)
    gesamt = zeilen[0]["gesamt"] if zeilen else 0
    eintraege = [
        {"kennung": kennung(z["uid"]),
         "titel": einzeilig(z["titel"]) or einzeilig(z["thema"]) or "Kundentermin",
         "beginn": _iso(z["beginn"]), "ende": _iso(z["ende"]), "stand": stand,
         "ziel": _pfad(z["uid"]) + ("/live" if z["status"] in IN_AUFNAHME else "")}
        for z, stand in zip(zeilen, _staende(zeilen, jetzt))]
    return {"eintraege": eintraege, "gesamt": gesamt, "unvollstaendig": gesamt > len(eintraege)}


def routen(ui) -> list:
    @ui._gesichert_seite
    async def kommende(request):
        daten = await run_in_threadpool(liste, datetime.now(timezone.utc))
        return JSONResponse(daten, headers={"Cache-Control": "no-store"})

    return [Route(PFAD, kommende)]
