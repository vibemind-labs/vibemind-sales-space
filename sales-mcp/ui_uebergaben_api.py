"""Uebergaben aus Rowboat fuer den Marketing-Reiter (Betreiber-Entscheid K13, 26.11.2026).

Die Liste der offenen Uebergaben und das verbindliche Ja/Nein stehen auch im Marketing-Reiter (PC). Die Regeln
bleiben hier, in EINER Wahrheit: Ja geht durch `video_uebergabe.bestaetigen` (Anspruch, gemeinsamer Pruefer,
Firma, Auftragsbuch mit Tagesgrenze, alles in einer Transaktion), Nein durch `video_uebergabe.verwerfen`. Der
Werkbank-Abschnitt in Sales bleibt als Handy-Weg bestehen.

Zugang: eigener Bearer-Schluessel der Herkunft `marketing-uebergabe` (freigabe_eingang, nur der Hash liegt in der
DB), keine Sitzung, kein CSRF; die Anmelde-Wache in ui.py laesst genau diese Pfade durch. Der Schluessel liegt nur
bei der Marketing-API, die ihn nie an den Browser gibt; den Reiter schuetzt dessen eigener Zugang. Der Rowboat-
Schluessel (Herkunft `rowboat`) kann hier nichts, auch nicht lesen.

  GET  /api/uebergaben        -> 200 {mandant, uebergaben: [...]}; 503 {fehler} wenn nicht eingerichtet/lesbar
  POST /api/uebergaben/ja     {id} -> 200 {ergebnis: "ok", auftrag, id} | 409 {ergebnis, fehler}
  POST /api/uebergaben/nein   {id} -> 200 {ergebnis: "verworfen"} | 409 {ergebnis, fehler}

Texte des Konzepts gehen mit sichtbar gemachten Steuerzeichen hinaus (wie auf der Werkbank-Seite); ins Log
gelangen weder Schluessel noch Inhalt, nur der Typname eines Fehlers.
"""
from __future__ import annotations

import json
import logging
import os

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

import ui_freigabe_api
import video_uebergabe
from ui_werkbank import UEBERGABE_DOPPELT, UEBERGABE_HINWEIS, sichtbar_machen

PFAD = "/api/uebergaben"
PFADE = (PFAD, PFAD + "/ja", PFAD + "/nein")
HERKUNFT = "marketing-uebergabe"
AKTEUR = "marketing-reiter"
MAX_RUMPF = 4 * 1024
LOG = logging.getLogger("sales-ui")


def _fehler(status: int, satz: str, **mehr) -> JSONResponse:
    return JSONResponse({"fehler": satz, **mehr}, status_code=status)


def _liste(wert) -> list:
    return wert if isinstance(wert, list) else []


def _s(wert) -> str:
    return sichtbar_machen(wert if isinstance(wert, (str, int, float)) and not isinstance(wert, bool) else "")


def karte(z: dict, doppelt: bool) -> dict:
    """Eine offene Uebergabe so, wie der Betreiber sie sieht: alles, was an das Videomodell geht."""
    k = z.get("konzept") if isinstance(z.get("konzept"), dict) else {}
    stufen = []
    for s in _liste(k.get("stufen")):
        if not isinstance(s, dict):
            continue
        stufen.append({"name": _s(s.get("name")),
                       "szenen": [{"kurz": _s(sz.get("kurz")), "bildart": _s(sz.get("bildart")),
                                   "notiz": _s(sz.get("notiz"))}
                                  for sz in _liste(s.get("szenen")) if isinstance(sz, dict)]})
    erstellt = z.get("erstellt_am")
    frueher = z.get("frueher_auftrag")
    return {"id": str(z.get("id")), "vorgang": str(z.get("id"))[:8],
            "erstellt_am": erstellt.isoformat() if hasattr(erstellt, "isoformat") else None,
            "alter_s": z.get("alter_s") if isinstance(z.get("alter_s"), int) else 0,
            "thema": _s(k.get("thema")), "minuten": k.get("minuten") if isinstance(k.get("minuten"), (int, float))
            and not isinstance(k.get("minuten"), bool) else None,
            "zielgruppe": _s(k.get("zielgruppe")), "hook": _s(k.get("hook")),
            "kernaussage": _s(k.get("kernaussage")), "abschluss": _s(k.get("abschluss")),
            "firma": _s(k.get("firma")), "name": _s(k.get("name")), "pfad": _s(k.get("pfad")),
            "konzept_auftrag": _s(str(k.get("auftrag") or ""))[:8],
            "stufen": stufen, "fehler": _s(z.get("fehler")),
            "frueher_auftrag": str(frueher)[:8] if frueher else "",
            "doppelt": doppelt, "doppelt_satz": UEBERGABE_DOPPELT if doppelt else ""}


async def _kennung(request: Request):
    """-> (id, None) oder (None, Fehlerantwort). Rumpf {id} mit hoechstens MAX_RUMPF Byte."""
    puffer = bytearray()
    async for stueck in request.stream():
        puffer += stueck
        if len(puffer) > MAX_RUMPF:
            return None, _fehler(413, "Der Rumpf ist zu groß.")
    try:
        daten = json.loads(bytes(puffer).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None, _fehler(400, "Der Rumpf ist kein gültiges JSON.")
    kennung = daten.get("id") if isinstance(daten, dict) else None
    if not video_uebergabe._gueltig(kennung):
        return None, _fehler(404, video_uebergabe.SATZ_FEHLT, ergebnis="fehlt")
    return kennung, None


def _ausfall(f: Exception, satz: str) -> JSONResponse:
    LOG.error("Uebergabe fuer Marketing: %s", type(f).__name__)
    if isinstance(f, video_uebergabe.NICHT_EINGERICHTET):
        return _fehler(503, video_uebergabe.SATZ_NICHT_EINGERICHTET)
    return _fehler(503, satz)


def routen(ui) -> list[Route]:
    async def berechtigt(request: Request) -> bool:
        return await run_in_threadpool(ui_freigabe_api._herkunft, request) == HERKUNFT

    async def liste(request: Request):
        if not await berechtigt(request):
            return _fehler(401, "Nicht berechtigt.")
        try:
            offene = await run_in_threadpool(video_uebergabe.offene)
        except Exception as f:                                    # noqa: BLE001 - nur der Typname
            return _ausfall(f, video_uebergabe.SATZ_NICHT_LESBAR)
        pfade = [str((z.get("konzept") or {}).get("pfad") or "") if isinstance(z.get("konzept"), dict) else ""
                 for z in offene]
        return JSONResponse({"mandant": os.environ.get("MARKETING_MANDANT", "").strip(),
                             "hinweis": UEBERGABE_HINWEIS,
                             "uebergaben": [karte(z, bool(p) and pfade.count(p) > 1) for z, p in zip(offene, pfade)]})

    async def ja(request: Request):
        if not await berechtigt(request):
            return _fehler(401, "Nicht berechtigt.")
        kennung, fehler = await _kennung(request)
        if fehler:
            return fehler
        try:
            art, wert = await run_in_threadpool(video_uebergabe.bestaetigen, kennung, AKTEUR)
        except Exception as f:                                    # noqa: BLE001 - Ausgang unklar, kein "nichts angelegt"
            return _ausfall(f, video_uebergabe.SATZ_UNKLAR)
        if art == "ok" and isinstance(wert, dict):
            return JSONResponse({"ergebnis": "ok", "auftrag": wert.get("auftrag"), "id": wert.get("id")})
        return _fehler(409, str(wert), ergebnis=art)

    async def nein(request: Request):
        if not await berechtigt(request):
            return _fehler(401, "Nicht berechtigt.")
        kennung, fehler = await _kennung(request)
        if fehler:
            return fehler
        try:
            if await run_in_threadpool(video_uebergabe.verwerfen, kennung, AKTEUR):
                return JSONResponse({"ergebnis": "verworfen"})
            art, satz = await run_in_threadpool(video_uebergabe.warum_nicht, kennung)
        except Exception as f:                                    # noqa: BLE001
            return _ausfall(f, video_uebergabe.SATZ_UNKLAR)
        return _fehler(409, satz, ergebnis=art)

    return [Route(PFAD, liste, methods=["GET"]), Route(PFAD + "/ja", ja, methods=["POST"]),
            Route(PFAD + "/nein", nein, methods=["POST"])]
