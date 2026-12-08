"""Reiter „Angebote“ am Kontakt: die Angebote aus der Abrechnung (Pipeline Teil D, 07.12.2026).

Gelesen wird ueber HTTP (`abrechnung_client`), nie aus den Tabellen der Abrechnung. Alles, was
von dort kommt, ist Fremdtext und geht nur ueber `_e` in die Seite. Kein JavaScript.

Die Knoepfe „Vertrag unterschrieben“ und „Kontakt auf gewonnen setzen“ sind Formulare auf die
Wege der Aufgabe 11 (`/kontakte/angebote/vertrag`, `/kontakte/angebote/gewonnen`); sie stehen
nur fuer Rollen da, die schreiben duerfen. Nur dieses Modul ruft `abrechnung_client`
(tests/test_abrechnung_kein_werkzeug.py); `ui.py` fragt ueber `eingerichtet()` hier.
"""
from __future__ import annotations

from datetime import date, datetime

from starlette.concurrency import run_in_threadpool

import abrechnung_client
import ui_wachen

_UI = None

STAND_TEXT = {"entwurf": "Entwurf", "gesendet": "Gesendet", "angenommen": "Angenommen",
              "abgelehnt": "Abgelehnt", "verworfen": "Verworfen", "abgelaufen": "Abgelaufen",
              "zurueckgezogen": "Zurückgezogen"}
WEITERGABE_TEXT = {"erledigt": "An Aufträge weitergegeben",
                   "offen": "Weitergabe an Aufträge offen",
                   "abgelehnt": "Weitergabe abgelehnt – bitte von Hand klären",
                   "nicht_noetig": ""}
FEHLER_TEXT = {"nicht_verbunden": "Die Abrechnung ist nicht verbunden.",
               "nicht_erreichbar": "Die Abrechnung ist gerade nicht erreichbar.",
               "abgelehnt": "Die Abrechnung hat die Anfrage abgelehnt.",
               "unbekannt": "Die Abrechnung hat unerwartet geantwortet."}
LEER_TEXT = "Zu diesem Kontakt gibt es in der Abrechnung noch kein Angebot."
NUR_LESEN = ("lesen", "kalender")


def _ui():
    if _UI is None:
        raise RuntimeError("ui_angebote ist nicht gebunden: routen(ui) lief noch nicht")
    return _UI


def eingerichtet() -> bool:
    """Ob der Reiter erscheint: Adresse und Schluessel der Abrechnung sind brauchbar."""
    return abrechnung_client.eingerichtet()


def _euro(cent) -> str:
    """123456 -> '1.234,56 €'; alles, was keine ganze Zahl ist, wird leer."""
    if not isinstance(cent, int) or isinstance(cent, bool):
        return ""
    euro, rest = divmod(abs(cent), 100)
    vorzeichen = "-" if cent < 0 else ""
    return f"{vorzeichen}{euro:,}".replace(",", ".") + f",{rest:02d} €"


def _datum(text) -> str:
    """'2026-12-31' oder ein ISO-Zeitpunkt -> '31.12.2026'; Unlesbares wird leer."""
    t = str(text or "")
    try:
        if len(t) == 10:
            d = date.fromisoformat(t)
        else:
            d = datetime.fromisoformat(t.replace("Z", "+00:00"))
            zone = getattr(_ui(), "ZEITZONE", None)
            if zone is not None and d.tzinfo is not None:
                d = d.astimezone(zone)
            d = d.date()
    except (ValueError, OverflowError):
        # OverflowError: astimezone an den Raendern des Kalenders (Jahr 1, Jahr 9999).
        return ""
    return d.strftime("%d.%m.%Y")


def _darf_schreiben() -> bool:
    return _ui()._AKTIVE_ROLLE.get() not in NUR_LESEN


def _knopf(aktion: str, lead_id: str, angebot_id: str, text: str) -> str:
    ui = _ui()
    e = ui._e
    return (f'<form method="post" action="{e(aktion)}" class="zeile">'
            f'<input type="hidden" name="csrf" value="{e(ui.CSRF_TOKEN)}">'
            f'<input type="hidden" name="lead_id" value="{e(lead_id)}">'
            f'<input type="hidden" name="angebot_id" value="{e(angebot_id)}">'
            f'<button type="submit">{e(text)}</button></form>')


def _vertrag_text(vertrag) -> str:
    e = _ui()._e
    if not isinstance(vertrag, dict):
        return ""
    seit = _datum(vertrag.get("unterschrieben_am"))
    teile = [e(f"Vertrag seit {seit}" if seit else "Vertrag unterschrieben")]
    weitergabe = vertrag.get("weitergabe")
    text = WEITERGABE_TEXT.get(weitergabe, "") if isinstance(weitergabe, str) else ""
    if text:
        klasse = "warnung" if weitergabe == "abgelehnt" else "meta"
        teile.append(f'<br><span class="{klasse}">{e(text)}</span>')
    return "".join(teile)


def _zeile(a: dict, lead: dict, schreiben: bool) -> list[str]:
    ui = _ui()
    e = ui._e
    lead_id = str(lead["id"])
    angebot_id = str(a.get("id") or "")
    stand = a.get("anzeige_stand") or a.get("stand") or ""
    stand_text = STAND_TEXT.get(stand, stand) if isinstance(stand, str) else ""
    bis = _datum(a.get("gueltig_bis"))
    vertrag = a.get("vertrag")
    aktionen = []
    if schreiben and angebot_id:
        if a.get("unterschreibbar") is True:
            aktionen.append(_knopf("/kontakte/angebote/vertrag", lead_id, angebot_id,
                                   "Vertrag unterschrieben"))
        if isinstance(vertrag, dict) and lead.get("status") != "won":
            aktionen.append(_knopf("/kontakte/angebote/gewonnen", lead_id, angebot_id,
                                   "Kontakt auf gewonnen setzen"))
    return [e(a.get("nummer")), e(stand_text), e(_euro(a.get("summe_cent"))),
            e(f"gültig bis {bis}" if bis else ""), _vertrag_text(vertrag),
            e(a.get("projekt_ref") or ""), "".join(aktionen)]


async def bereich(lead: dict, request) -> str:
    """Der Inhalt des Reiters. Ein Fehler der Abrechnung wird zum Hinweis, die Seite bleibt 200."""
    ui = _ui()
    teile = ['<h2 id="angebote">Angebote aus der Abrechnung</h2>']
    try:
        angebote = await run_in_threadpool(abrechnung_client.angebote, str(lead["id"]))
    except abrechnung_client.AbrechnungFehler as f:
        teile.append(f'<div class="hinweis">{ui._e(FEHLER_TEXT.get(f.art, FEHLER_TEXT["unbekannt"]))}</div>')
        return "".join(teile)
    if not angebote:
        teile.append(f'<p class="meta">{ui._e(LEER_TEXT)}</p>')
        return "".join(teile)
    schreiben = _darf_schreiben()
    spalten = ["Nummer", "Stand", "Summe", "Gültig", "Vertrag", "Projekt"]
    zeilen = [_zeile(a, lead, schreiben) for a in angebote]
    if schreiben:
        spalten.append("Aktion")
    else:
        zeilen = [z[:-1] for z in zeilen]
    teile.append(ui._tabelle(spalten, zeilen))
    return "".join(teile)


def routen(ui) -> list:
    """Die Wege des Reiters. Die Formular-Wege der Aufgabe 11 kommen hier dazu."""
    global _UI
    _UI = ui
    ui_wachen.binden(ui)
    return []
