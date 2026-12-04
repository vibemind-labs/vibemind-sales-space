"""Agenten-Schritte auf /freigaben (Technik > Agenten-Schritte), OpenFang-Freigabe 04.12.2026.

Ein Agent in OpenFang will ein Werkzeug ausfuehren oder einen Plan starten. Der
Abholer am PC legt dafuer einen Eintrag der Art `agent_schritt` an. Zustimmen oder
Ablehnen darf nur ein Mensch: der Besitzer des Containers oder ein Admin (Rolle
`freigeben` im Sales-Schema), angemeldet, mit CSRF-Marke. Erst dann wird die
Entscheidung unterschrieben (openfang_freigabe) und als Auftrag fuer den Abholer
abgelegt; OpenFang prueft die Unterschrift. Kein JavaScript.

`ui` wird nie importiert, sondern hereingereicht.
"""
from __future__ import annotations

import logging
import urllib.parse
from datetime import datetime, timezone

from starlette.responses import RedirectResponse
from starlette.routing import Route

import freigabe_eingang as fe
import openfang_freigabe as of
import server

LOG = logging.getLogger("sales-ui")

ART = "agent_schritt"
AUFTRAG_ART = "openfang_entscheidung"
_ENTSCHEIDE = {"zustimmen": "Zustimmen", "ablehnen": "Ablehnen"}
HINWEISE = {
    "agent_zustimmen": ("hinweis", "Zugestimmt – der PC gibt die Entscheidung an OpenFang weiter."),
    "agent_ablehnen": ("hinweis", "Abgelehnt – der PC gibt die Entscheidung an OpenFang weiter."),
    "agent_veraltet": ("warnung", "Dieser Schritt wartet nicht mehr. Nichts wurde geändert."),
    "agent_nicht_berechtigt": ("warnung", "Über Agenten-Schritte entscheiden nur der Besitzer "
                                          "oder ein Admin. Nichts wurde geändert."),
    "agent_ohne_schluessel": ("warnung", "Die Unterschrift ist hier nicht eingerichtet. "
                                         "Nichts wurde geändert."),
    "agent_unvollstaendig": ("warnung", "Dem Eintrag fehlen Angaben, an die die Entscheidung "
                                        "gebunden wird. Nichts wurde geändert."),
    "agent_laeuft": ("warnung", "Für diesen Schritt ist schon eine Entscheidung unterwegs."),
}

try:
    from zoneinfo import ZoneInfo
    import os
    _ZEITZONE = ZoneInfo(os.environ.get("TZ", "Europe/Berlin"))
except Exception:  # noqa: BLE001 - ohne tzdata: UTC
    _ZEITZONE = timezone.utc


def darf_entscheiden(ui) -> bool:
    """Besitzer des Containers oder Admin; nie die Rollen lesen/kalender (Entscheidung F5)."""
    rolle = ui._AKTIVE_ROLLE.get()
    if rolle in ("", "lesen", "kalender"):
        return False
    besitzer = ui._AKTIVER_BENUTZER.get()
    import post_struktur
    if post_struktur.mail_verlauf_erlaubt(besitzer):
        return True
    return rolle == "freigeben" and server.SCHEMA in ("sales", "sales_test")


def _laeuft_ab(details: dict) -> datetime | None:
    try:
        t = datetime.fromisoformat(str(details.get("laeuft_ab")).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def abgelaufen(details: dict, jetzt: datetime | None = None) -> bool:
    """Ohne Ablaufzeit gilt ein Schritt als offen; OpenFang lehnt Veraltetes ohnehin ab."""
    t = _laeuft_ab(details)
    return t is not None and t <= (jetzt or datetime.now(timezone.utc))


def _ablauf(details: dict) -> str:
    t = _laeuft_ab(details)
    if t is None:
        return ""
    if abgelaufen(details):
        return '<div class="meta">abgelaufen – OpenFang hat den Schritt nicht ausgeführt</div>'
    return f'<div class="meta">wartet bis {t.astimezone(_ZEITZONE).strftime("%H:%M")} Uhr, danach gilt Ablehnen</div>'


def karte_teile(ui, kennung: str, details: dict, wartet: bool) -> list[str]:
    """Inhalt und Knoepfe einer Agenten-Karte (unter Titel und Herkunft)."""
    e_ = ui._e
    teile = []
    agent = details.get("agent_name") or details.get("agent_id") or "?"
    if details.get("weg") == "plan":
        kosten = details.get("max_plan_cost_microusd")
        dollar = f"{kosten / 1_000_000:.2f} $" if isinstance(kosten, int) else "?"
        teile.append(f'<div>Plan <b>{e_(str(details.get("plan_id") or "?"))}</b> '
                     f'(Fassung {e_(str(details.get("plan_revision") or "?"))}) von '
                     f'<b>{e_(str(agent))}</b>, höchstens {e_(dollar)}</div>')
    else:
        teile.append(f'<div><b>{e_(str(agent))}</b> will <code>'
                     f'{e_(str(details.get("tool_name") or "?"))}</code> ausführen</div>')
        if details.get("zusammenfassung"):
            teile.append(f'<pre class="meta">{e_(str(details["zusammenfassung"])[:600])}</pre>')
    teile.append(_ablauf(details))
    teile.append('<div class="meta">Bleibt hier, geht nicht nach Rowboat.</div>')
    if wartet:
        teile.append('<div class="meta">Entscheidung unterwegs – wartet auf PC</div>')
    elif abgelaufen(details):
        pass  # kein Knopf; der Abholer schliesst den Eintrag, sobald OpenFang ihn nicht mehr fuehrt
    elif darf_entscheiden(ui):
        knoepfe = "".join(
            f'<form class="aktion {"gefahr" if wert == "ablehnen" else ""}" method="post" '
            f'action="/freigaben/agent-schritt">'
            f'<input type="hidden" name="kennung" value="{e_(kennung)}">'
            f'<input type="hidden" name="entscheid" value="{wert}">'
            f'<input type="hidden" name="csrf" value="{ui.CSRF_TOKEN}">'
            f'<button class="{"gefahr" if wert == "ablehnen" else ""}">{text}</button></form>'
            for wert, text in _ENTSCHEIDE.items())
        teile.append(f'<div class="aktionen">{knoepfe}</div>')
    else:
        teile.append('<div class="meta">Entscheiden können nur der Besitzer oder ein Admin.</div>')
    return teile


def routen(ui) -> list:
    def ziel(code: str) -> RedirectResponse:
        abfrage = {"tab": "technik", "art": "agenten", "eg_hinweis": code}
        return RedirectResponse(f"/freigaben?{urllib.parse.urlencode(abfrage)}#eingang",
                                status_code=303)

    @ui._gesichert_seite
    async def entscheiden(request):
        form = await request.form()
        if not ui._csrf_ok(form):
            return ui._fehlerseite(403, "Abgewiesen", "Fehlende oder falsche CSRF-Marke.")
        entscheid = str(form.get("entscheid") or "")
        if entscheid not in _ENTSCHEIDE:
            return ui._fehlerseite(422, "Abgewiesen", "Unbekannte Entscheidung. Nichts wurde getan.")
        if not darf_entscheiden(ui):
            return ziel("agent_nicht_berechtigt")
        kennung = str(form.get("kennung") or "")
        z = (server._q("select kennung, art, status, details from freigabe_eintraege "
                       "where kennung = %s", (kennung,)) if fe._KENNUNG_RE.match(kennung) else [])
        if not z or z[0]["status"] != "offen" or z[0]["art"] != ART:
            return ziel("agent_veraltet")
        details = z[0]["details"] if isinstance(z[0]["details"], dict) else {}
        if abgelaufen(details):
            return ziel("agent_veraltet")
        von = ui._ui_akteur(request)
        try:
            nutzlast = of.entscheiden(details, entscheid, von, kennung)
        except of.NichtEingerichtet as fehler:
            LOG.error("openfang-freigabe nicht eingerichtet: %s", fehler)
            return ziel("agent_ohne_schluessel")
        except of.BindungFehlt:
            return ziel("agent_unvollstaendig")
        try:
            fe.auftrag_anlegen(kennung, AUFTRAG_ART, nutzlast, von)
        except fe.EingabeFehler:
            return ziel("agent_laeuft")
        return ziel(f"agent_{entscheid}")

    return [Route("/freigaben/agent-schritt", entscheiden, methods=["POST"])]
