"""Abschnitt "Eingang" auf /freigaben (Plan 2026-11-08, Task 6).

Zeigt, was Dienste im Freigabe-Eingang abgelegt haben (Debugger-PRs, Selbstbild-
Rueckfragen, Kursfreigaben) samt Rowboat-Vermerk, und bietet je Art die Knoepfe.
Kein JavaScript, CSRF-Marke in jedem Formular. Eintraege der Art `entwurf` stehen
schon als Entwurfskarte da; sie bekommen nur den Vermerk (`rowboat_vermerk`) und
den Sprungpunkt fuer den Sales-Link in Rowboat (`/freigaben#<kennung>`).

Stufe 2 (Annehmen in Rowboat fuehrt aus) ist je Art aus und gesperrt; die Route
antwortet immer 409 und aendert nichts. `ui` wird nie importiert, sondern bei
`abschnitt(ui, ...)` / `routen(ui)` hereingereicht.
"""
from __future__ import annotations

import logging
import os
import re
import urllib.parse
from datetime import datetime, timezone

import psycopg
from starlette.responses import RedirectResponse
from starlette.routing import Route

import auftrag_buch
import freigabe_eingang as fe
import post_anweisung
import post_struktur
import server
import ui_freigabe_agenten

LOG = logging.getLogger("sales-ui")

_ROWBOAT_TEXT = {
    "ungesichtet": "noch nicht gesichtet",
    "vorgeschlagen": "noch nicht gesichtet",
    "angenommen": "in Rowboat angenommen",
    "abgelehnt": "in Rowboat abgelehnt",
    "abgehakt": "in Rowboat abgehakt",
}
_ART_NAME = {
    "debugger_pr": "Debugger-PRs",
    "selbstbild_rueckfrage": "Selbstbild-Rückfragen",
    "kursfreigabe": "Kursfreigaben",
    "entwurf": "Entwürfe",
    "marketing_video": "Videos",
    "post_anweisung": "Mails mit Anweisung an eine KI",
    "agent_schritt": "Agenten-Schritte",
}
# Wo die Arten auf /freigaben stehen (Freigaben in Reitern, Betreiber 09.11.2026):
# (art, Reiter, Unter-Reiter oder None, Name). Kurse bekommen einen eigenen Reiter,
# Debugger-PRs und Rueckfragen der Bots stehen unter "Technik".
REITER = (("debugger_pr", "technik", "debugger", "Debugger-PRs"),
          ("selbstbild_rueckfrage", "technik", "rueckfragen", "Rückfragen"),
          ("kursfreigabe", "kurse", None, "Kursfreigaben"),
          ("marketing_video", "marketing", "video", "Videos"),
          ("post_anweisung", "nachrichten", "anweisung", "Mails mit Anweisung an eine KI"),
          ("agent_schritt", "technik", "agenten", "Agenten-Schritte"))
# Arten, die nur der Besitzer der Post sieht und entscheidet (Ein Container = ein Nutzer):
# der Unter-Reiter fehlt fuer alle anderen, die Route weist sie ab. Agenten-Schritte
# (OpenFang-Freigabe) sehen der Besitzer und Admins (ui_freigabe_agenten.darf_entscheiden).
NUR_BESITZER = ("post_anweisung", "agent_schritt")
_ZIEL = {art: (reiter, unter) for art, reiter, unter, _ in REITER}
_LABEL_KNOEPFE = (("antwort:weg", "kann weg"), ("antwort:bleibt", "soll bleiben"),
                  ("antwort:benutzt", "wird benutzt"))
_QUELLE = re.compile(r"^(?P<repo>[^#\s]+)#(?P<nummer>[0-9]{1,9})$")
_HINWEISE = {
    "auftrag": ("hinweis", "Auftrag angelegt – der PC holt ihn ab."),
    "verworfen": ("hinweis", "Eintrag verworfen."),
    "geschlossen": ("warnung", "Dieser Eintrag ist schon abgeschlossen. Es wurde kein Auftrag angelegt."),
    "abgewiesen": ("warnung", "Der Auftrag wurde abgewiesen (falsche Art oder es läuft schon einer). "
                              "Nichts wurde getan."),
    "freigegeben": ("hinweis", "Video freigegeben."),
    "neu_gebaut": ("warnung", "Das Video wird gerade neu gebaut – bitte die neue Fassung freigeben."),
    "buch": ("warnung", "Das Auftragsbuch ist gerade nicht erreichbar. Nichts wurde getan."),
    "quelle": ("warnung", "Die Quelle des Eintrags ist nicht lesbar. Nichts wurde getan."),
    "anweisung_freigegeben": ("hinweis", "Die Mail ist für den Agenten freigegeben."),
    "anweisung_gesperrt": ("hinweis", "Die Mail bleibt für den Agenten gesperrt."),
    "anweisung_veraltet": ("warnung", "Diese Mail wartet nicht mehr auf eine Entscheidung. "
                                      "Nichts wurde geändert."),
    "nicht_besitzer": ("warnung", "Über diese Mail entscheidet nur der Besitzer der Post. "
                                  "Nichts wurde geändert."),
    **ui_freigabe_agenten.HINWEISE,
}

try:
    from zoneinfo import ZoneInfo
    _ZEITZONE = ZoneInfo(os.environ.get("TZ", "Europe/Berlin"))
except Exception:  # noqa: BLE001 - ohne tzdata: UTC, wie ui.ZEITZONE
    _ZEITZONE = timezone.utc


def abgleich_zeile(jetzt: datetime | None = None) -> str:
    """Oben auf /freigaben: Stand des Rowboat-Abgleichs (Herzschlag des Boten, M4).
    Leer, solange nie ein Durchgang verzeichnet ist (z. B. ein Laden ohne Boten)."""
    try:
        h = fe.herzschlag_lesen(jetzt)
    except Exception as e:  # noqa: BLE001 - die Seite darf daran nie scheitern
        LOG.error("Herzschlag nicht lesbar: %s", type(e).__name__)
        return ""
    if h["zustand"] == "unbekannt":
        return ""
    if h["zustand"] == "ok":
        return f'<p class="meta">Rowboat-Abgleich: vor {h["minuten"]} min</p>'
    seit = (h["erfolg"].astimezone(_ZEITZONE).strftime("%d.%m.%Y %H:%M")
            if h["erfolg"] else "nie")
    fehler = f' (Fehler: {h["fehler"]})' if h["fehler"] else ""
    return (f'<div class="warnung">Rowboat-Abgleich steht – letzter Erfolg: {seit}{fehler}. '
            f'Neue Einträge kommen nicht nach Rowboat; hier auf der Seite '
            f'kannst du weiter freigeben.</div>')


def rowboat_text(stand) -> str:
    return _ROWBOAT_TEXT.get(stand, "noch nicht gesichtet")


def rowboat_vermerk(draft_id) -> str:
    """Fuer die Entwurfskarte: Sprungpunkt mit der Kennung (Ziel des Sales-Links in Rowboat)
    und der Rowboat-Stand; "" ohne offenen Eintrag oder solange die Tabelle fehlt."""
    try:
        z = server._q("select kennung, rowboat_stand from freigabe_eintraege "
                      "where draft_id = %s and art = 'entwurf' and status = 'offen' "
                      "order by erstellt_am desc limit 1", (str(draft_id),))
    except psycopg.errors.UndefinedTable:
        return ""
    except psycopg.errors.InvalidTextRepresentation:
        return ""
    if not z:
        return ""
    return (f'<span id="{z[0]["kennung"]}"></span>'
            f'<div class="meta">Rowboat: {rowboat_text(z[0]["rowboat_stand"])}</div>')


def besitzer_ist(ui, name=None) -> bool:
    """Ist der angemeldete (oder genannte) Benutzer der Besitzer der Post dieses Containers?"""
    return post_struktur.mail_verlauf_erlaubt(ui._AKTIVER_BENUTZER.get() if name is None else name)


def sichtbar(ui, art: str) -> bool:
    """Steht der Unter-Reiter dieser Art auf /freigaben? Arten aus NUR_BESITZER nur fuer
    den Besitzer der Post mit einer Rolle, die entscheiden darf."""
    if art not in NUR_BESITZER:
        return True
    if art == ui_freigabe_agenten.ART:
        return ui_freigabe_agenten.darf_entscheiden(ui)
    return ui._AKTIVE_ROLLE.get() not in ("lesen", "kalender") and besitzer_ist(ui)


def _hinweis(ui, request) -> str:
    code = request.query_params.get("eg_hinweis") if request is not None else None
    if code in _HINWEISE:
        klasse, text = _HINWEISE[code]
        return f'<div class="{klasse}">{text}</div>'
    return ""


def _knopf(ui, aktion: str, kennung: str, text: str, klasse: str = "", **extra) -> str:
    felder = "".join(f'<input type="hidden" name="{n}" value="{ui._e(w)}">'
                     for n, w in extra.items())
    return (f'<form class="aktion {klasse}" method="post" action="/aktion/{aktion}">'
            f'<input type="hidden" name="kennung" value="{ui._e(kennung)}">'
            f'<input type="hidden" name="csrf" value="{ui.CSRF_TOKEN}">'
            f'{felder}<button class="{klasse}">{text}</button></form>')


def _entscheid_knopf(ui, kennung: str, entscheid: str, text: str, klasse: str = "") -> str:
    return (f'<form class="aktion {klasse}" method="post" action="/freigaben/post-anweisung">'
            f'<input type="hidden" name="kennung" value="{ui._e(kennung)}">'
            f'<input type="hidden" name="entscheid" value="{ui._e(entscheid)}">'
            f'<input type="hidden" name="csrf" value="{ui.CSRF_TOKEN}">'
            f'<button class="{klasse}">{text}</button></form>')


def _karte(ui, e: dict, auftrag: dict | None, darf: bool) -> str:
    e_ = ui._e
    kennung = e["kennung"]
    art = e["art"]
    herkunft = fe.HERKUNFT_ANZEIGE.get(e["herkunft"], e["herkunft"])
    details = e["details"] if isinstance(e.get("details"), dict) else {}
    teile = [f'<div class="karte" id="{kennung}">',
             f'<div><b>{e_(herkunft)}</b> · {e_(e["titel"])}</div>']
    if art == ui_freigabe_agenten.ART:
        if auftrag and auftrag["status"] == "fehler":
            teile.append(f'<div class="fehler">fehlgeschlagen: {e_(auftrag["fehler"] or "ohne Angabe")}</div>')
        wartet = bool(auftrag and auftrag["status"] in ("offen", "laeuft"))
        teile += ui_freigabe_agenten.karte_teile(ui, kennung, details, wartet)
        teile.append("</div>")
        return "".join(teile)
    if e.get("link"):
        text = ("auf GitHub ansehen" if art == "debugger_pr"
                else "Ansehen und herunterladen" if art == "marketing_video"
                else "Mail ansehen" if art == "post_anweisung" else "Ansehen")
        teile.append(f'<div><a href="{e_(e["link"])}" target="_blank" rel="noopener">{text}</a></div>')
    if art == "debugger_pr" and details.get("tests") not in (None, ""):
        teile.append(f'<div class="meta">Teststand: {e_(str(details["tests"])[:200])}</div>')
    if art == "marketing_video":
        teile.append('<div class="meta">mit KI erstellt</div>')
    if art in fe.NICHT_NACH_ROWBOAT:
        teile.append('<div class="meta">Bleibt hier, geht nicht nach Rowboat.</div>')
    else:
        teile.append(f'<div class="meta">Rowboat: {rowboat_text(e["rowboat_stand"])}</div>')
    if e.get("vermerk"):
        teile.append(f'<div class="meta">{e_(e["vermerk"])}</div>')
    wartet = bool(auftrag and auftrag["status"] in ("offen", "laeuft"))
    if auftrag and auftrag["status"] == "fehler":
        teile.append(f'<div class="fehler">fehlgeschlagen: {e_(auftrag["fehler"] or "ohne Angabe")}</div>')
    if wartet:
        teile.append('<div class="meta">wartet auf PC</div>')
    elif art == "post_anweisung":
        # Nur zwei Entscheidungen, kein "verwerfen": ein verworfener Eintrag kaeme mit der
        # naechsten Runde wieder, solange die Mail unentschieden ist.
        if darf and besitzer_ist(ui):
            teile.append(f'<div class="aktionen">'
                         f'{_entscheid_knopf(ui, kennung, "freigegeben", "Für den Agenten freigeben")}'
                         f'{_entscheid_knopf(ui, kennung, "gesperrt", "Gesperrt lassen", "gefahr")}'
                         f'</div>')
        else:
            teile.append('<div class="meta">Entscheiden kann nur der Besitzer der Post.</div>')
    elif darf:
        knoepfe = []
        if art == "selbstbild_rueckfrage":
            knoepfe += [_knopf(ui, "eingang-label", kennung, text, label=label)
                        for label, text in _LABEL_KNOEPFE]
        elif art == "kursfreigabe":
            knoepfe.append(_knopf(ui, "eingang-kurs", kennung, "Freigabe-Seite schicken"))
        elif art == "marketing_video":
            knoepfe.append(_knopf(ui, "eingang-video-freigeben", kennung, "freigeben"))
        knoepfe.append(_knopf(ui, "eingang-verwerfen", kennung, "verwerfen", "gefahr"))
        teile.append(f'<div class="aktionen">{"".join(knoepfe)}</div>')
    teile.append("</div>")
    return "".join(teile)


def _stufe2(stufe2: dict) -> str:
    zeilen = "".join(
        f'<li><label class="haken"><input type="checkbox" disabled'
        f'{" checked" if stufe2.get(a) else ""}> Annehmen in Rowboat führt aus '
        f'({name})</label> <span class="meta">gesperrt, bis nur ein Klick des Betreibers zählt</span></li>'
        for a, name in _ART_NAME.items() if a in fe.STUFE2_ARTEN)
    return f'<h3>Stufe 2</h3><ul class="stufe2">{zeilen}</ul>'


def zaehlen() -> dict[str, int] | None:
    """Offene Eintraege je Art (ohne `entwurf`, die stehen als Entwurfskarte da);
    None solange die Tabellen fehlen - dann gibt es die Reiter Kurse und Technik nicht."""
    try:
        eintraege = fe.offene()
    except psycopg.errors.UndefinedTable:
        return None
    zahlen = {art: 0 for art, *_ in REITER}
    for e in eintraege:
        if e["art"] in zahlen:
            zahlen[e["art"]] += 1
    return zahlen


async def abschnitt(ui, request=None, arten: tuple[str, ...] | None = None,
                    titel: str = "Eingang", stufe2: bool = True) -> str:
    """HTML des Abschnitts "Eingang"; "" solange die Tabellen fehlen.

    `arten` grenzt auf die Arten eines Reiters ein (Kurse, Debugger-PRs, Rueckfragen),
    `titel` ist dann dessen Name; der Kasten "Stufe 2" steht nur unter Technik."""
    try:
        eintraege = [e for e in fe.offene() if e["art"] != "entwurf"
                     and (arten is None or e["art"] in arten)]
        auftraege = fe.letzte_auftraege()
        stand2 = fe.stufe2_lesen() if stufe2 else {}
    except psycopg.errors.UndefinedTable:
        return ""
    darf = ui._AKTIVE_ROLLE.get() not in ("lesen", "kalender")
    n = len(eintraege)
    karten = "".join(_karte(ui, e, auftraege.get(str(e["id"])), darf) for e in eintraege)
    leer = '' if n else '<p class="meta">Hier wartet nichts auf dich.</p>'
    return (f'<section class="block" id="eingang"><h2>{ui._e(titel)} '
            f'<span class="zaehler{" offen" if n else ""}">{n}</span></h2>'
            f'{_hinweis(ui, request)}{leer}{karten}{_stufe2(stand2) if stufe2 else ""}</section>')


def routen(ui) -> list:
    def ziel(code: str, art: str | None = None) -> RedirectResponse:
        # Zurueck in den Reiter, aus dem der Knopf kam (Kurse bzw. Technik).
        reiter, unter = _ZIEL.get(art, ("technik", None))
        abfrage = {"tab": reiter, **({"art": unter} if unter else {}), "eg_hinweis": code}
        return RedirectResponse(
            f"/freigaben?{urllib.parse.urlencode(abfrage)}#eingang", status_code=303)

    async def formular(request):
        form = await request.form()
        if not ui._csrf_ok(form):
            return None, ui._fehlerseite(403, "Abgewiesen", "Fehlende oder falsche CSRF-Marke.")
        return form, None

    def offener(kennung):
        z = server._q("select kennung, art, status, quelle_ref, details from freigabe_eintraege "
                      "where kennung = %s", (kennung,)) if fe._KENNUNG_RE.match(kennung) else []
        return z[0] if z and z[0]["status"] == "offen" else None

    def anlegen(request, kennung, art, nutzlast, eintrag_art):
        try:
            fe.auftrag_anlegen(kennung, art, nutzlast, ui._ui_akteur(request))
        except fe.EingabeFehler:
            return ziel("abgewiesen", eintrag_art)
        return ziel("auftrag", eintrag_art)

    @ui._gesichert_seite
    async def label(request):
        form, fehler = await formular(request)
        if fehler is not None:
            return fehler
        kennung, wahl = str(form.get("kennung") or ""), str(form.get("label") or "")
        if wahl not in fe._LABELS:
            return ui._fehlerseite(422, "Abgewiesen", "Unbekanntes Label. Nichts wurde getan.")
        e = offener(kennung)
        if e is None:
            return ziel("geschlossen", "selbstbild_rueckfrage")
        treffer = _QUELLE.match(str(e["quelle_ref"]))
        if e["art"] != "selbstbild_rueckfrage" or not treffer:
            return ziel("quelle" if e["art"] == "selbstbild_rueckfrage" else "abgewiesen", e["art"])
        return anlegen(request, kennung, "selbstbild_label",
                       {"repo": treffer["repo"], "nummer": int(treffer["nummer"]), "label": wahl},
                       e["art"])

    @ui._gesichert_seite
    async def kurs(request):
        form, fehler = await formular(request)
        if fehler is not None:
            return fehler
        kennung = str(form.get("kennung") or "")
        e = offener(kennung)
        if e is None:
            return ziel("geschlossen", "kursfreigabe")
        details = e["details"] if isinstance(e["details"], dict) else {}
        kurs_id = details.get("course_id")
        if e["art"] != "kursfreigabe" or not isinstance(kurs_id, str) or not kurs_id:
            return ziel("quelle" if e["art"] == "kursfreigabe" else "abgewiesen", e["art"])
        return anlegen(request, kennung, "kurs_freigabe_zeigen", {"course_id": kurs_id}, e["art"])

    @ui._gesichert_seite
    async def video_freigeben(request):
        form, fehler = await formular(request)
        if fehler is not None:
            return fehler
        e = offener(str(form.get("kennung") or ""))
        if e is None:
            return ziel("geschlossen", "marketing_video")
        if e["art"] != "marketing_video":    # nur Videos; alles andere hat seinen eigenen Weg
            return ziel("abgewiesen", e["art"])
        # I6: nur freigeben, wenn der Auftrag auf die Freigabe wartet UND der Eintrag die aktuelle Fassung zeigt;
        # sonst wird das Video gerade neu gebaut, und nichts aendert sich
        details = e["details"] if isinstance(e["details"], dict) else {}
        try:
            laden = os.environ.get("LADEN_PRAEFIX", "").strip() or "sales"
            zeilen = auftrag_buch.eigene(server._q, laden, ["wartet_freigabe"])
        except Exception as fehler_:  # noqa: BLE001 - nur der Typname ins Log
            LOG.error("Auftragsbuch nicht lesbar: %s", type(fehler_).__name__)
            return ziel("buch", "marketing_video")
        auftrag = next((z for z in zeilen if isinstance(z, dict) and str(z.get("id")) == str(e["quelle_ref"])
                        and z.get("art") == "video" and z.get("stand") == "wartet_freigabe"), None)
        ergebnis = auftrag.get("ergebnis") if auftrag and isinstance(auftrag.get("ergebnis"), dict) else {}
        fassung = ergebnis.get("fassung")
        if auftrag is None or fassung is None or details.get("fassung") != fassung:
            return ziel("neu_gebaut", "marketing_video")
        ok = fe.schliessen_kennung(e["kennung"], "erledigt", ui._ui_akteur(request))
        return ziel("freigegeben" if ok else "geschlossen", "marketing_video")

    @ui._gesichert_seite
    async def verwerfen(request):
        form, fehler = await formular(request)
        if fehler is not None:
            return fehler
        kennung = str(form.get("kennung") or "")
        e = offener(kennung)
        if e is not None and e["art"] == "entwurf":  # Entwuerfe nur ueber ihre Entwurfskarte
            return ziel("abgewiesen")
        if e is not None and e["art"] in ("post_anweisung", ui_freigabe_agenten.ART):
            # nur freigeben/gesperrt lassen bzw. zustimmen/ablehnen
            return ziel("abgewiesen", e["art"])
        ok = fe.schliessen_kennung(kennung, "verworfen", ui._ui_akteur(request))
        return ziel("verworfen" if ok else "geschlossen", e["art"] if e else None)

    @ui._gesichert_seite
    async def anweisung(request):
        """Post-Assistent 3a: der Besitzer gibt eine markierte Mail fuer den Agenten frei
        oder laesst sie gesperrt. Jeder andere aendert nichts."""
        form, fehler = await formular(request)
        if fehler is not None:
            return fehler
        entscheid = str(form.get("entscheid") or "")
        if entscheid not in post_anweisung.ENTSCHEIDE:
            return ui._fehlerseite(422, "Abgewiesen", "Unbekannte Entscheidung. Nichts wurde getan.")
        e = offener(str(form.get("kennung") or ""))
        if e is None:
            return ziel("anweisung_veraltet", "post_anweisung")
        if e["art"] != "post_anweisung":
            return ziel("abgewiesen", e["art"])
        von = ui._ui_akteur(request)
        if not besitzer_ist(ui, von):
            return ziel("nicht_besitzer", "post_anweisung")
        ok = post_anweisung.entscheiden(str(e["quelle_ref"]), entscheid, von)
        return ziel(f"anweisung_{entscheid}" if ok else "anweisung_veraltet", "post_anweisung")

    @ui._gesichert_seite
    async def stufe2(request):
        _, fehler = await formular(request)
        if fehler is not None:
            return fehler
        return ui._fehlerseite(409, "Gesperrt", "Stufe 2 ist gesperrt, bis nur ein Klick des "
                                                "Betreibers zählt. Nichts wurde geändert.")

    return [Route("/aktion/eingang-label", label, methods=["POST"]),
            Route("/aktion/eingang-kurs", kurs, methods=["POST"]),
            Route("/aktion/eingang-video-freigeben", video_freigeben, methods=["POST"]),
            Route("/aktion/eingang-verwerfen", verwerfen, methods=["POST"]),
            Route("/aktion/eingang-stufe2", stufe2, methods=["POST"]),
            Route("/freigaben/post-anweisung", anweisung, methods=["POST"]),
            *ui_freigabe_agenten.routen(ui)]
