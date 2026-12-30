"""Kommende Termine mit dem Stand des Bots, als JSON fuer die App (GET /termine/kommende.json).

Rowboat zeigt sie auf seiner Seite "Meetings"; gehandelt wird nur in der Akte und auf der
Steuerseite. Dabei sind heute und die naechsten drei Tage, solange ein Termin weder abgesagt
noch zu Ende ist, und immer jeder, bei dem der Bot im Raum ist, wartet oder noch entfernt wird.

Ein Fehler der Datenbank ergibt 5xx, nie eine leere Liste. `ui` wird hereingereicht, nie
importiert."""
from __future__ import annotations

import logging
import threading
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
# Fuer alle Sperrpruefungen zusammen: die App wartet 15 s auf die Antwort.
GESAMTFRIST_S = 6
FADEN = "termine-sperrpruefung"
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
    "laeuft": bis der Bot sie bestaetigt, nimmt er auf. Ist die Aufnahme beendet oder kein
    Bot gewollt, der Bot aber noch nicht gestoppt (`bot_geht`), heisst es "pruefen".

    "kommt" ist etwas grosszuegiger als der Taktgeber (termin_takt._bot): der verlangt auch
    einen Link und leere Vexa-Kennungen. Hier bewusst nicht geprueft: Kennungen eines alten
    Bots raeumt er noch weg, danach kann der Bot kommen. Kommt er nicht, steht zwei Minuten
    nach Beginn "pruefen" da."""
    status = zeile["status"]
    if status in IN_AUFNAHME:
        return _STAND_ZUSTAND.get(zustand(zeile, jetzt), _STAND_STATUS[status])
    if zeile["bot_geht"]:
        return "pruefen"
    if status != "geplant":
        return _STAND_STATUS[status]
    if zeile["kein_bot"] or gesperrt:
        return "ohne-bot"
    return "pruefen" if jetzt - zeile["beginn"] > BOT_FRIST else "kommt"


def _zeilen(jetzt: datetime) -> list[dict]:
    zone = kalender_sicht._zone()
    grenze = datetime.combine(jetzt.astimezone(zone).date() + timedelta(days=TAGE), time(), zone)
    bot_da = f"(a.status = any(%s) or {termin_akte.BOT_GEHT})"
    # Mit Bot zuerst, damit die Obergrenze nie einen davon abschneidet.
    zeilen = server._q(
        f"select a.uid, a.titel, a.thema, a.beginn, a.ende, a.kein_bot, {ZUSTAND_SPALTEN}, "
        f"{termin_akte.BOT_GEHT} as bot_geht, count(*) over () as gesamt from termin_akten a "
        f"where {bot_da} or (a.abgesagt_am is null and a.ende > %s and a.beginn < %s) "
        f"order by {bot_da} desc, a.beginn, a.uid limit %s",
        (list(IN_AUFNAHME), jetzt, grenze, list(IN_AUFNAHME), EINTRAEGE_MAX))
    return sorted(zeilen, key=lambda z: (z["beginn"], z["uid"]))


def _gesperrte(uids: list[str]) -> dict[str, bool]:
    """Die Antworten der Sperrpruefung, soweit sie binnen `GESAMTFRIST_S` kamen; eine
    gescheiterte trifft nur ihren Termin. In einem eigenen Thread, denn schon die erste
    Frage kann laenger auf eine freie Verbindung warten, und abbrechen laesst sie sich
    nicht: er bringt nur sie zu Ende. Ohne freie Verbindung wird nicht weitergefragt."""
    if not uids:
        return {}
    antworten: dict[str, bool | str] = {}       # str = warum es keine gibt
    schluss = threading.Event()

    def fragen():
        for uid in uids:
            if schluss.is_set():
                return
            antworten[uid] = "Gesamtfrist"      # gilt, falls die Antwort zu spaet kommt
            try:
                antworten[uid] = termin_akte.hat_gesperrte(uid)
            except Exception as f:  # noqa: BLE001 - ein Termin darf die uebrigen nie mitreissen
                antworten[uid] = type(f).__name__
                if isinstance(f, PoolTimeout):
                    return

    faden = threading.Thread(target=fragen, name=FADEN, daemon=True)
    faden.start()
    faden.join(GESAMTFRIST_S)
    schluss.set()
    stand = dict(antworten)
    fehler = [a for a in stand.values() if isinstance(a, str)]
    ungefragt = len(uids) - len(stand)
    if fehler or ungefragt:
        LOG.warning("Termine-Liste: Sperrpruefung %d-mal gescheitert (%s), %d-mal nicht mehr gefragt",
                    len(fehler), ", ".join(sorted(set(fehler))) or "-", ungefragt)
    return {uid: a for uid, a in stand.items() if not isinstance(a, str)}


def _staende(zeilen: list[dict], jetzt: datetime) -> list[str]:
    """Ohne Antwort der Sperrpruefung steht ein Termin auf "pruefen"."""
    fraglich = [z["uid"] for z in zeilen if z["status"] == "geplant" and not z["kein_bot"] and not z["bot_geht"]]
    gesperrt = _gesperrte(fraglich)
    return ["pruefen" if z["uid"] in fraglich and z["uid"] not in gesperrt
            else stand_aus(z, jetzt, gesperrt.get(z["uid"], False)) for z in zeilen]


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
