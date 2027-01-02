"""Annahme `POST /api/auftraege/video`: Rowboat uebergibt ein Videokonzept an die Video-Werkbank in Marketing.
Dazu `POST /api/auftraege/kurzvideo` fuer Kurzvideo-Konzepte (Reel, Stufe 4) mit dem Rumpf
{thema, zielgruppe, sekunden, kurzvideo, pfad, name, marke?} (Schalter `KURZVIDEO_BESTELLEN`, aus heisst 409) und
`POST /api/auftraege/strich` fuer Strich-Reels mit
{thema, strich, pfad, name, marke?} (Schalter `STRICH_REEL_BESTELLEN`, aus heisst 409), ebenso
`POST /api/auftraege/song` fuer Song-Reels mit {thema, song, pfad, name, marke?} (Schalter `SONG_REEL_BESTELLEN`); ab der
Pruefung ist der Weg derselbe (`_uebergeben`).

Eigener Bearer-Schluessel (Herkunft `rowboat`, s. freigabe_eingang), keine Sitzung, kein CSRF; die
Anmelde-Wache in ui.py laesst genau diese vier Pfade (`PFADE`) durch. Seit dem Selbstlauf (10.12.2026) wird die Uebergabe sofort
ein Auftrag, ohne Klick in Sales: `video_uebergabe.anlegen` legt die Zeile an, `video_uebergabe.bestaetigen`
(von "rowboat") legt im selben Zug den Auftrag an - mit denselben Pruefungen und derselben Tagesgrenze wie das Ja.

Antworten: 200 {status: "angelegt", auftrag: <8 Hex>, marke: <Kurzname>, link?}; Fehler {fehler: "<Satz>"} mit 400
(Pruefung, auch der Marke: video_uebergabe.marke_des_auftrags),
401 (Schluessel), 409 (schon offen, laeuft schon als Auftrag - dann mit link? -, oder vom Auftragsbuch abgelehnt;
die Uebergabe ist dann verworfen), 413 (Rumpf), 429 (5 Uebergaben offen oder Tagesgrenze; an der Tagesgrenze bleibt
die Uebergabe offen und der Auftrag-Bote legt den Auftrag an, sobald die Grenze es zulaesst), 503 (Stoerung; die
Uebergabe bleibt offen und der Auftrag-Bote holt sie nach). Hat der Bote die Uebergabe schon entschieden, gilt
dessen Ergebnis (Auftrag oder sein Satz). `link` ist die Werkbank-Seite des Auftrags in Marketing
(video_uebergabe.werkbank_link, Env MARKETING_ANZEIGE_URL); ohne gueltige Env fehlt er. Weder Schluessel noch Rumpf
gelangen ins Log.
"""
from __future__ import annotations

import json
import logging

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

import kurzvideo_konzept
import song_konzept
import strich_konzept
import ui_freigabe_api
import video_konzept
import video_uebergabe
from konzept_lesen import js_trim

PFAD = "/api/auftraege/video"
PFAD_KURZVIDEO = "/api/auftraege/kurzvideo"
PFAD_STRICH = "/api/auftraege/strich"
PFAD_SONG = "/api/auftraege/song"
PFADE = (PFAD, PFAD_KURZVIDEO, PFAD_STRICH, PFAD_SONG)
HERKUNFT = "rowboat"
MAX_RUMPF = 64 * 1024
LOG = logging.getLogger("sales-ui")
SATZ_UNGUELTIG = "Der Rumpf enthält ungültige Zeichen."
SATZ_PASST_NICHT = "Die Angaben passen nicht zum Konzept."


def _fehler(status: int, satz: str) -> JSONResponse:
    return JSONResponse({"fehler": satz}, status_code=status)


def _mit_link(daten: dict, aid: str, status: int = 200) -> JSONResponse:
    link = video_uebergabe.werkbank_link(aid)
    return JSONResponse({**daten, **({"link": link} if link else {})}, status_code=status)


def _angelegt(aid: str, marke: str) -> JSONResponse:
    return _mit_link({"status": "angelegt", "auftrag": aid[:8], "marke": marke}, aid)


def _abgewiesen(satz: str, aid_laufend: str | None) -> JSONResponse:
    """Ablehnung des Ja: 429 an der Tagesgrenze, sonst 409; der Doppelschutz mit Link auf den laufenden Auftrag."""
    if aid_laufend and satz == video_uebergabe.SATZ_LAEUFT.format(kurz=aid_laufend[:8]):
        return _mit_link({"fehler": satz}, aid_laufend, 409)
    return _fehler(429 if video_uebergabe.ist_tagesgrenze(satz) else 409, satz)


async def _abgelehnt(satz: str, kennung: str) -> JSONResponse:
    aid = None
    if video_uebergabe.ist_laeuft(satz):
        try:
            aid = await run_in_threadpool(video_uebergabe.laeuft_fuer, kennung)
        except Exception as f:                              # noqa: BLE001 - dann nur der Satz, ohne Link
            LOG.error("Laufender Auftrag nicht lesbar: %s", type(f).__name__)
    return _abgewiesen(satz, aid)


def _keine_konstante(name: str):
    raise ValueError(f"{name} ist kein JSON")          # NaN, Infinity, -Infinity


def _hat_nul(wert) -> bool:
    """Steht in irgendeinem Text (auch in einem Schluessel) U+0000? jsonb kann es nicht speichern; ohne diese
    Pruefung waere das ein unbehandelter 500 beim Speichern. Iterativ, damit die Tiefe keine Rolle spielt."""
    offen = [wert]
    while offen:
        w = offen.pop()
        if isinstance(w, str):
            if "\x00" in w:
                return True
        elif isinstance(w, dict):
            offen.extend(w.keys())
            offen.extend(w.values())
        elif isinstance(w, list):
            offen.extend(w)
    return False


async def _rumpf(request: Request):
    """-> (dict | None, Fehlerantwort | None); liest hoechstens MAX_RUMPF Byte."""
    zu_gross = _fehler(413, "Der Rumpf ist größer als 64 KiB.")
    laenge = request.headers.get("content-length", "")
    if laenge.isdigit() and int(laenge) > MAX_RUMPF:
        return None, zu_gross
    puffer = bytearray()
    async for stueck in request.stream():
        puffer += stueck
        if len(puffer) > MAX_RUMPF:
            return None, zu_gross
    try:
        daten = json.loads(bytes(puffer).decode("utf-8"), parse_constant=_keine_konstante)
    except (ValueError, UnicodeDecodeError, RecursionError):      # RecursionError: sehr tief verschachtelt
        return None, _fehler(400, "Der Rumpf ist kein gültiges JSON.")
    if not isinstance(daten, dict):
        return None, _fehler(400, "Der Rumpf muss ein JSON-Objekt sein.")
    try:
        json.dumps(daten, ensure_ascii=False).encode("utf-8")      # einzelne Surrogate lassen sich nicht kodieren
    except UnicodeEncodeError:
        return None, _fehler(400, SATZ_UNGUELTIG)
    except RecursionError:                                         # zu tief verschachtelt, keine Zeichenfrage
        return None, _fehler(400, "Der Rumpf ist zu tief verschachtelt.")
    if _hat_nul(daten):
        return None, _fehler(400, SATZ_UNGUELTIG)
    return daten, None


async def _uebergeben(konzept: dict, marke: str) -> JSONResponse:
    """Ein geprueftes, bereinigtes Konzept speichern und sofort zum Auftrag machen."""
    # Doppelschutz: Inhalt und Marke des Auftrags, nicht der Weg, auf dem die Marke ankam
    schluessel = video_uebergabe.schluessel(konzept, marke)
    try:
        anlage = await run_in_threadpool(video_uebergabe.anlegen, konzept, *schluessel)
    except video_uebergabe.NICHT_EINGERICHTET as f:      # Tabelle oder Recht fehlt: Ausfall, keine Ablehnung
        LOG.error("Uebergabe nicht eingerichtet: %s", type(f).__name__)
        return _fehler(503, video_uebergabe.SATZ_NICHT_EINGERICHTET)
    if anlage.laeuft:                                     # Doppelschutz: dasselbe Konzept laeuft noch
        return _mit_link({"fehler": anlage.satz}, anlage.laeuft, 409)
    if anlage.satz:
        return _fehler(409 if anlage.satz == video_uebergabe.SATZ_DOPPELT else 429, anlage.satz)
    try:
        art, wert = await run_in_threadpool(video_uebergabe.bestaetigen, anlage.kennung, HERKUNFT,
                                            ablehnung_verwirft=True)
    except Exception as f:                              # noqa: BLE001 - Stoerung: die Uebergabe bleibt offen
        LOG.error("Uebergabe nicht bestaetigt: %s", type(f).__name__)
        if isinstance(f, video_uebergabe.NICHT_EINGERICHTET):
            return _fehler(503, video_uebergabe.SATZ_NICHT_EINGERICHTET)
        return _fehler(503, video_uebergabe.SATZ_UNKLAR)
    if art == "ok":
        return _angelegt(wert["id"], marke)
    if art == "abgelehnt":
        return await _abgelehnt(wert, anlage.kennung)
    # Dazwischen hat der Auftrag-Bote die Uebergabe nachgeholt: dann gilt sein Ergebnis (Auftrag oder Satz).
    try:
        z = await run_in_threadpool(video_uebergabe.zustand, anlage.kennung)
    except Exception as f:                              # noqa: BLE001 - nicht lesbar: der Satz von bestaetigen
        LOG.error("Uebergabe nicht lesbar: %s", type(f).__name__)
        z = None
    if z and z.get("status") == "bestaetigt" and z.get("auftrag_id"):
        return _angelegt(str(z["auftrag_id"]), marke)      # dieselbe Marke: der Bote prueft dasselbe Konzept
    if z and z.get("fehler"):
        return await _abgelehnt(z["fehler"], anlage.kennung)
    return _fehler(409, wert)


def routen(ui) -> list[Route]:
    async def eingang(request: Request):
        """Was fuer alle Eingaenge gilt: Schluessel, Rumpf, Laden mit Auftragsbuch -> (daten | None, Antwort | None)."""
        herkunft = await run_in_threadpool(ui_freigabe_api._herkunft, request)
        if herkunft != HERKUNFT:
            return None, _fehler(401, "Nicht berechtigt.")
        daten, fehler = await _rumpf(request)
        if fehler:
            return None, fehler
        server = ui.server
        if server.SCHEMA not in server._AUFTRAG_SCHEMAS:
            return None, _fehler(400, video_uebergabe.SATZ_KEIN_AUFTRAGSBUCH)
        return daten, None

    async def video(request: Request):
        daten, fehler = await eingang(request)
        if fehler:
            return fehler
        thema, beschreibung = daten.get("thema"), daten.get("beschreibung")
        zielgruppe, konzept = daten.get("zielgruppe"), daten.get("konzept")
        if (not isinstance(thema, str) or not all(w is None or isinstance(w, str)
                                                  for w in (beschreibung, zielgruppe))):
            return _fehler(400, "Thema, Beschreibung und Zielgruppe müssen Text sein.")
        satz = video_konzept.pruefen(konzept)                 # alle Regeln des Konzepts: der gemeinsame Pruefer
        if satz:
            return _fehler(400, satz)
        # Die Angaben oben muessen genau die des Konzepts sein, das der Betreiber gleich sieht (JS-Trimmung wie
        # im gemeinsamen Pruefer; 4.0 ist dieselbe Zahl wie 4).
        minuten = daten.get("minuten")
        if (js_trim(thema) != js_trim(konzept["thema"])
                or isinstance(minuten, bool) or not isinstance(minuten, (int, float))
                or minuten != konzept["minuten"]
                or js_trim(zielgruppe or "") != js_trim(konzept["zielgruppe"])
                or (beschreibung or "") != video_konzept.beschreibung_aus(konzept)):
            return _fehler(400, SATZ_PASST_NICHT)
        marke, satz = video_uebergabe.marke_des_auftrags(konzept)
        if satz:
            return _fehler(400, satz)
        konzept = video_konzept.bereinigen(konzept)           # nur bekannte Felder werden gespeichert
        return await _uebergeben(konzept, marke)

    async def kurzvideo(request: Request):
        daten, fehler = await eingang(request)
        if fehler:
            return fehler
        if not kurzvideo_konzept.an():
            return _fehler(409, kurzvideo_konzept.SATZ_AUS)
        thema, zielgruppe, konzept = daten.get("thema"), daten.get("zielgruppe"), daten.get("kurzvideo")
        if not isinstance(thema, str) or not (zielgruppe is None or isinstance(zielgruppe, str)):
            return _fehler(400, "Thema und Zielgruppe müssen Text sein.")
        pfad, name = daten.get("pfad"), daten.get("name")
        satz = kurzvideo_konzept.pruefen(konzept, pfad, name)  # unbekannte Felder sind dort ein Fehler, auch `marke`
        if satz:
            return _fehler(400, satz)
        sekunden = daten.get("sekunden")
        if (isinstance(sekunden, bool) or not isinstance(sekunden, (int, float))
                or {"thema": js_trim(thema), "zielgruppe": js_trim(zielgruppe or ""), "sekunden": sekunden}
                != kurzvideo_konzept.angaben(konzept)):
            return _fehler(400, SATZ_PASST_NICHT)
        umschlag = kurzvideo_konzept.umschlag(konzept, pfad, name, daten.get("marke"))
        marke, satz = video_uebergabe.marke_des_auftrags(umschlag)
        if satz:
            return _fehler(400, satz)
        return await _uebergeben(umschlag, marke)

    def eigene_form(form):
        """Der Eingang einer Form des Kurzvideos mit eigenem Schalter und Pruefer (strich_konzept, song_konzept)."""
        async def annehmen(request: Request):
            daten, fehler = await eingang(request)
            if fehler:
                return fehler
            if not form.an():
                return _fehler(409, form.SATZ_AUS)
            auftrag, pfad, name = daten.get(form.FORM), daten.get("pfad"), daten.get("name")
            satz = form.pruefen(auftrag, pfad, name)           # unbekannte Felder sind dort ein Fehler, auch Stimmen
            if satz:
                return _fehler(400, satz)
            thema = daten.get("thema")
            if not isinstance(thema, str) or js_trim(thema) != form.thema(auftrag):
                return _fehler(400, SATZ_PASST_NICHT)
            umschlag = form.umschlag(auftrag, pfad, name, daten.get("marke"))
            marke, satz = video_uebergabe.marke_des_auftrags(umschlag)
            if satz:
                return _fehler(400, satz)
            return await _uebergeben(umschlag, marke)
        return annehmen

    return [Route(PFAD, video, methods=["POST"]), Route(PFAD_KURZVIDEO, kurzvideo, methods=["POST"]),
            Route(PFAD_STRICH, eigene_form(strich_konzept), methods=["POST"]),
            Route(PFAD_SONG, eigene_form(song_konzept), methods=["POST"])]
