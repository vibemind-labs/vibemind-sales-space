"""Was auf /freigaben wartet, als JSON fuer die App (GET /freigaben/offen.json).

Rowboat zeigt die Liste auf seiner Seite "Todos"; entschieden wird weiter nur auf
/freigaben. Jeder Eintrag nennt Art, Name oder Titel und Zeit, nie einen
Nachrichtentext. Seine Kennung ist die `id` der Karte, sein Ziel die Seite, auf der
diese Karte aufgeklappt steht (`auf`, s. ui.inbox).

Bedingung, Reihenfolge und Rechte sind die der Seite (ui._entwuerfe_lesen, freigabe_eingang,
`sichtbar` der Abschnitte), gelesen wird aber nur, was in der Liste steht: Rowboat fragt jede
Minute. Eine Quelle liefert ihre neuesten Eintraege und die Zahl aller. Faellt eine Quelle aus, kommen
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
# Je Pult-Quelle insgesamt: deren Zeitlimit gilt je Socket-Operation, eine troepfelnde
# Antwort dauerte sonst laenger als die 15 s, die die App wartet.
GESAMTFRIST_S = 6
TITEL_MAX = 120
_ART_EINGANG = {"debugger_pr": "Debugger-PR", "selbstbild_rueckfrage": "Rückfrage",
                "kursfreigabe": "Kursfreigabe", "post_anweisung": "Mail mit Anweisung",
                "agent_schritt": "Agenten-Schritt"}


def einzeilig(wert) -> str:
    """Einzeilig, kurz und in UTF-8 darstellbar (halbe Surrogate waeren es nicht)."""
    text = " ".join(str(wert or "").split()).encode("utf-8", "replace").decode("utf-8")
    return text[:TITEL_MAX]


def _titel(wert) -> str:
    return einzeilig(wert) or "(ohne Titel)"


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


def _gesamt(zeilen: list[dict]) -> int:
    return int(zeilen[0]["gesamt"]) if zeilen else 0


def _entwuerfe(ui) -> tuple[list[dict], int]:
    namen = dict(ui.FREIGABE_ARTEN)

    def eintrag(z):
        reiter, unter = ort = ui._entwurf_ort(z["channel"], z["recipient"], z["newsletter"])
        art = ("Newsletter" if unter == "newsletter" else
               "Beitrag" if reiter == "marketing" else namen.get(unter, unter))
        return _eintrag(ui, ort, ui._entwurf_kennung(z), art, ui._entwurf_titel(z)[0],
                        z["created_at"], z["status"] == "failed")
    zeilen = ui._entwuerfe_kurz(EINTRAEGE_MAX)
    return [eintrag(z) for z in zeilen], _gesamt(zeilen)


def _mails(ui) -> tuple[list[dict], int]:
    if not ui._mails_sichtbar():
        return [], 0
    stand = ui._mails_vorgeschlagen()
    if not stand["n"]:
        return [], 0
    return [_eintrag(ui, ("nachrichten", "aufraeumen"), "mails", "E-Mail",
                     f'Mails aufräumen ({stand["n"]})', stand["seit"])], 1


def _eingang(ui) -> tuple[list[dict], int]:
    orte = {art: (reiter, unter, name) for art, reiter, unter, name in ui_freigabe_eingang.REITER
            if ui_freigabe_eingang.sichtbar(ui, art)}

    def eintrag(z):
        reiter, unter, name = orte[z["art"]]
        return _eintrag(ui, (reiter, unter), z["kennung"], _ART_EINGANG.get(z["art"], name), z["titel"],
                        z["erstellt_am"])
    try:
        zeilen = fe.offene_kurz(list(orte), EINTRAEGE_MAX)
    except psycopg.errors.UndefinedTable:
        return [], 0        # ein Laden ohne Freigabe-Eingang, wie auf der Seite
    return [eintrag(z) for z in zeilen], _gesamt(zeilen)


async def _marketing(ui) -> tuple[list[dict], int]:
    if not ui_freigabe_newsletter.sichtbar(ui):
        return [], 0
    liste = [_eintrag(ui, ("marketing", "pult"), ui_freigabe_newsletter.kennung(f),
                      ui_freigabe_newsletter.ARTEN.get(f.get("art"), "Marketing"), f.get("titel"),
                      f.get("eingereicht_am"))
             for f in await ui_freigabe_newsletter.offene_lesen(GESAMTFRIST_S)]
    return liste, len(liste)


async def _bewerbungen(ui) -> tuple[list[dict], int]:
    if not ui_freigabe_bewerbung.sichtbar(ui):
        return [], 0
    liste = [_eintrag(ui, ("bewerbungen", None), ui_freigabe_bewerbung.kennung(k), "Bewerbung",
                      f'{k.get("firma") or "?"} – {k.get("rolle") or "?"}', k.get("seit"))
             for k in await ui_freigabe_bewerbung.offene_lesen(GESAMTFRIST_S)]
    return liste, len(liste)


async def _quelle(name: str, lesen, hoechstens: int | None = None) -> tuple[list[dict], int, bool]:
    """Eintraege einer Quelle, ihre Gesamtzahl und ob diese Zahl sicher stimmt: nicht, wenn
    die Quelle gerade nicht lesbar ist oder so viele liefert, wie sie `hoechstens` nennt."""
    try:
        eintraege, gesamt = await lesen()
        return eintraege, gesamt, hoechstens is None or gesamt < hoechstens
    except Exception as f:  # noqa: BLE001 - eine Quelle darf die uebrigen nie mitreissen
        # Nur die Art: Fehlertexte der Datenbank koennen Fremddaten tragen.
        LOG.warning("Freigaben-Liste: %s nicht lesbar (%s)", name, type(f).__name__)
        return [], 0, False


async def _datenbank(ui) -> list[tuple[list[dict], int, bool]]:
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
        # Neueste zuerst, ohne Zeit ans Ende.
        eintraege = sorted((e for liste, *_ in quellen for e in liste),
                           key=lambda e: (e["seit"] or "", e["kennung"]), reverse=True)
        return JSONResponse({"eintraege": eintraege[:EINTRAEGE_MAX],
                             "gesamt": sum(gesamt for _, gesamt, _ in quellen),
                             "unvollstaendig": not all(sicher for *_, sicher in quellen)},
                            headers={"Cache-Control": "no-store"})

    return [Route(PFAD, offen)]
