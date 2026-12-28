"""Was auf /freigaben wartet, als JSON fuer die App (GET /freigaben/offen.json).

Rowboat zeigt die Liste auf seiner Seite "Todos"; entschieden wird weiter nur auf
/freigaben. Jeder Eintrag nennt Art, Name oder Titel und Zeit, nie einen
Nachrichtentext. Seine Kennung ist die `id` der Karte, sein Ziel die Seite, auf der
diese Karte aufgeklappt steht (`auf`, s. ui.inbox).

Gelesen wird mit den Abfragen und Rechten der Seite. Faellt eine Quelle aus, kommen
die uebrigen Eintraege mit `unvollstaendig: true`: eine leere Liste darf nie heissen,
dass nicht nachgesehen wurde. Dasselbe gilt, wenn eine Quelle ihre Obergrenze erreicht. `ui` wird hereingereicht, nie importiert."""
from __future__ import annotations

import asyncio
import hashlib
import logging
from datetime import timezone
from functools import partial

import psycopg
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse
from starlette.routing import Route

import freigabe_eingang as fe
import ui_freigabe_bewerbung
import ui_freigabe_eingang
import ui_freigabe_newsletter

LOG = logging.getLogger("sales-ui")

PFAD = "/freigaben/offen.json"
EINTRAEGE_MAX = 50
TITEL_MAX = 120
_ART_EINGANG = {"debugger_pr": "Debugger-PR", "selbstbild_rueckfrage": "Rückfrage",
                "kursfreigabe": "Kursfreigabe", "post_anweisung": "Mail mit Anweisung",
                "agent_schritt": "Agenten-Schritt"}


def _titel(wert) -> str:
    """Einzeilig, kurz und in UTF-8 darstellbar (halbe Surrogate waeren es nicht)."""
    text = " ".join(str(wert or "").split()).encode("utf-8", "replace").decode("utf-8")
    return text[:TITEL_MAX] or "(ohne Titel)"


def _seit(wert) -> str | None:
    """Zeitpunkt (aus der Datenbank oder als ISO-Text) in UTC, sonst None."""
    zeit = fe._zeitpunkt(wert)
    try:
        return zeit.astimezone(timezone.utc).isoformat() if zeit else None
    except OverflowError:
        return None


def _eintrag(ui, ort: tuple, kennung: str, art: str, titel, seit, gescheitert: bool = False) -> dict:
    """`ort` ist (Reiter, Unter-Reiter). Passt die Kennung aus alten Daten nicht auf die
    Regel, zaehlt der Eintrag trotzdem: mit Ersatz-Kennung und dem Reiter als Ziel."""
    titel, seit = _titel(titel), _seit(seit)
    if ui.KENNUNG_KARTE.fullmatch(kennung):
        ziel = f"{ui._freigaben_url(*ort, auf=kennung)}#{kennung}"
    else:
        ziel = ui._freigaben_url(*ort)
        roh = kennung or f"{titel}|{seit}"
        kennung = "x-" + hashlib.sha256(f"{ort}|{roh}".encode("utf-8", "replace")).hexdigest()[:32]
    return {"kennung": kennung, "art": art, "titel": titel, "seit": seit,
            "gescheitert": gescheitert, "ziel": ziel}


def _entwuerfe(ui) -> list[dict]:
    namen = dict(ui.FREIGABE_ARTEN)

    def eintrag(z, gescheitert):
        reiter, unter = ort = ui._entwurf_ort(z["channel"], z["recipient"], z["newsletter"])
        art = ("Newsletter" if unter == "newsletter" else
               "Beitrag" if reiter == "marketing" else namen.get(unter, unter))
        return _eintrag(ui, ort, ui._entwurf_kennung(z), art, ui._entwurf_titel(z)[0],
                        z["created_at"], gescheitert)
    return ([eintrag(z, False) for z in ui._entwuerfe_offen()]
            + [eintrag(z, True) for z in ui._entwuerfe_gescheitert()])


def _mails(ui) -> list[dict]:
    if not ui._mails_sichtbar():
        return []
    stand = ui._mails_vorgeschlagen()
    if not stand["n"]:
        return []
    return [_eintrag(ui, ("nachrichten", "aufraeumen"), "mails", "E-Mail",
                     f'Mails aufräumen ({stand["n"]})', stand["seit"])]


def _eingang(ui) -> list[dict]:
    try:
        offene = fe.offene()
    except psycopg.errors.UndefinedTable:
        return []           # ein Laden ohne Freigabe-Eingang, wie auf der Seite
    return [_eintrag(ui, (reiter, unter), e["kennung"], _ART_EINGANG.get(art, name), e["titel"], e["erstellt_am"])
            for art, reiter, unter, name in ui_freigabe_eingang.REITER
            if ui_freigabe_eingang.sichtbar(ui, art)
            for e in offene if e["art"] == art]


async def _marketing(ui) -> list[dict]:
    if not ui_freigabe_newsletter.sichtbar(ui):
        return []
    return [_eintrag(ui, ("marketing", "pult"), ui_freigabe_newsletter.kennung(f),
                     ui_freigabe_newsletter.ARTEN.get(f.get("art"), "Marketing"), f.get("titel"),
                     f.get("eingereicht_am"))
            for f in await ui_freigabe_newsletter.offene_lesen()]


async def _bewerbungen(ui) -> list[dict]:
    if not ui_freigabe_bewerbung.sichtbar(ui):
        return []
    return [_eintrag(ui, ("bewerbungen", None), ui_freigabe_bewerbung.kennung(k), "Bewerbung",
                     f'{k.get("firma") or "?"} – {k.get("rolle") or "?"}', k.get("seit"))
            for k in await ui_freigabe_bewerbung.offene_lesen()]


async def _quelle(name: str, lesen, hoechstens: int | None = None) -> tuple[list[dict], bool]:
    """Die Eintraege einer Quelle und ob es sicher alle sind: nicht, wenn sie gerade nicht
    lesbar ist oder so viele liefert, wie dort `hoechstens` gelesen werden."""
    try:
        eintraege = await lesen()
        return eintraege, hoechstens is None or len(eintraege) < hoechstens
    except Exception as f:  # noqa: BLE001 - eine Quelle darf die uebrigen nie mitreissen
        # Nur die Art: Fehlertexte der Datenbank koennen Fremddaten tragen.
        LOG.warning("Freigaben-Liste: %s nicht lesbar (%s)", name, type(f).__name__)
        return [], False


async def _datenbank(ui) -> list[tuple[list[dict], bool]]:
    """Nacheinander: der Vorrat hat nur vier Verbindungen fuer alle Seiten."""
    return [await _quelle(fn.__name__.strip("_"), partial(run_in_threadpool, fn, ui))
            for fn in (_entwuerfe, _mails, _eingang)]


def routen(ui) -> list:
    @ui._gesichert_seite
    async def offen(request):
        datenbank, *pulte = await asyncio.gather(
            _datenbank(ui), _quelle("marketing", partial(_marketing, ui), ui_freigabe_newsletter.OFFEN_MAX),
            _quelle("bewerbungen", partial(_bewerbungen, ui)))
        quellen = [*datenbank, *pulte]
        # Aelteste zuerst, ohne Zeit ans Ende.
        eintraege = sorted((e for liste, _ in quellen for e in liste),
                           key=lambda e: (e["seit"] is None, e["seit"] or "", e["kennung"]))
        return JSONResponse({"eintraege": eintraege[:EINTRAEGE_MAX], "gesamt": len(eintraege),
                             "unvollstaendig": not all(alle for _, alle in quellen)},
                            headers={"Cache-Control": "no-store"})

    return [Route(PFAD, offen)]
