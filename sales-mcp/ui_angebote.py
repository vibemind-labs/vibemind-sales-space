"""Reiter „Angebote“ am Kontakt: die Angebote aus der Abrechnung (Pipeline Teil D, 07.12.2026).

Gelesen wird ueber HTTP (`abrechnung_client`), nie aus den Tabellen der Abrechnung. Alles, was
von dort kommt, ist Fremdtext und geht nur ueber `_e` in die Seite. Kein JavaScript.

Die Knoepfe „Vertrag unterschrieben“ und „Kontakt auf gewonnen setzen“ sind Formulare auf die
Wege der Aufgabe 11; sie stehen nur fuer Rollen da, die schreiben duerfen. Nur dieses Modul ruft
`abrechnung_client` (tests/test_abrechnung_kein_werkzeug.py); `ui.py` fragt ueber
`eingerichtet()` hier.

„Vertrag unterschrieben“ in zwei Schritten (Aufgabe 11, Entscheidungen 12 und 13):

    POST /kontakte/angebote/vertrag              Schritt 1: vorausgefuellte Rechnungsdaten zeigen,
                                                 NICHTS schreiben (weder hier noch dort)
    POST /kontakte/angebote/vertrag-bestaetigen  Schritt 2: Angebote neu lesen, Stand pruefen,
                                                 Vertrag in der Abrechnung eintragen, danach `won`
    POST /kontakte/angebote/gewonnen             `won` und die Aktivitaet `vertrag_unterschrieben`
                                                 nachholen, wenn das Angebot einen Vertrag hat;
                                                 angeboten, solange die Aktivitaet zu dieser
                                                 `vertrag_id` fehlt, auch bei `won` (N1)

„Angebot per Mail“ (Pipeline Teil E, Aufgabe 5):

    POST /kontakte/angebot-mail                  Angebote neu lesen, nur bei `gesendet` das Blatt
                                                 holen, als PDF drucken lassen und einen Mail-
                                                 Entwurf mit dem PDF zur Freigabe anlegen
                                                 (`angebot_versand.entwurf_anlegen`); danach 303
                                                 zurueck zum Reiter mit festem Hinweis

Jeder Weg prueft in dieser Reihenfolge: CSRF und lead_id (`_kontakt_vorspann`, vor der ersten
Datenbankzeile), echte Anmeldung, gleiche Herkunft, Schreibrolle. Erst dann wird die Abrechnung
gelesen. `won` ist eine eigene Transaktion in Sales (`gewonnen_buchen`): scheitert sie, bleibt der
Vertrag gueltig, und die Ergebnisseite bietet das Nachholen an. Sales schreibt dabei nur `leads`
und `activities`.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import date, datetime
from typing import Literal

import psycopg
from starlette.concurrency import run_in_threadpool
from starlette.responses import HTMLResponse, RedirectResponse
from starlette.routing import Route

import abrechnung_client
import angebot_versand
import kurs_pdf
import medien
import server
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

LOG = logging.getLogger("sales-ui")

# Aufgabe 11: die Wege und ihre festen Texte.
WEG_VERTRAG = "/kontakte/angebote/vertrag"
WEG_BESTAETIGEN = "/kontakte/angebote/vertrag-bestaetigen"
WEG_GEWONNEN = "/kontakte/angebote/gewonnen"
# Die Kennung eines Angebots aus dem Formular. Verglichen wird sie nur mit der Liste der
# Abrechnung, nie in SQL verwendet.
ANGEBOT_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,99}")
RECHNUNGSFELDER = ("rechnungsname", "anschrift", "mail", "steuernummer")
# Mehr nimmt Schritt 2 je Feld nicht an; die Abrechnung prueft die Werte selbst.
FELD_MAX = 500
STAND_FELDER = ("id", "nummer", "stand", "summe_cent", "unterschreibbar", "vorschlag")

NUR_MIT_ANMELDUNG = "Nur mit Anmeldung."
NICHTS_EINGETRAGEN = "Nichts eingetragen."
NICHT_GEFUNDEN = "Angebot nicht gefunden."
NICHT_UNTERSCHREIBBAR = ("Dieses Angebot lässt sich nicht unterschreiben: es ist nicht angenommen "
                         "oder hat schon einen Vertrag. Nichts eingetragen.")
GEAENDERT = "Das Angebot hat sich seit dem Ansehen geändert. Nichts eingetragen."
KEIN_VERTRAG = "Zu diesem Angebot gibt es keinen Vertrag."
UNKLAR = ("Die Abrechnung hat nicht geantwortet. Ob der Vertrag eingetragen ist, ist unklar: "
          "Reiter Angebote neu laden.")
UNKLAR_ANTWORT = ("Die Abrechnung hat unerwartet geantwortet. Ob der Vertrag eingetragen ist, ist "
                  "unklar: Reiter Angebote neu laden.")
ERST_BESTAETIGEN = "Erst mit ‚Bestätigen‘ wird der Vertrag eingetragen."
KUNDE_FEST_TEXT = "Rechnungsdaten aus dem vorhandenen Kunden"
GEWONNEN_GESETZT = "Der Kontakt steht jetzt auf gewonnen."
GEWONNEN_SCHON = "Der Kontakt stand schon auf gewonnen."
GEWONNEN_GESCHEITERT = "Der Kontakt konnte nicht auf gewonnen gesetzt werden."
# Korrekturwelle nach der Endpruefung (N1, T11-M1).
SCHON_VERTRAG = "Dieses Angebot hat schon einen Vertrag."
SCHON_VERTRAG_NICHTS_NEU = "Dieser Klick hat nichts neu eingetragen."
VERTRAG_AM_KONTAKT = "Der Vertrag steht jetzt am Kontakt."
# Der Knopf zum Nachholen: Steht der Kontakt noch nicht auf won, setzt er ihn darauf (und bucht
# die Aktivitaet). Steht er schon auf won, bucht er nur noch die Aktivitaet
# `vertrag_unterschrieben` - „auf gewonnen setzen“ waere dann falsch.
KNOPF_GEWONNEN = "Kontakt auf gewonnen setzen"
KNOPF_NACHTRAGEN = "Vertrag am Kontakt nachtragen"
# Pipeline Teil E, Aufgabe 5: „Angebot per Mail“.
WEG_ANGEBOT_MAIL = "/kontakte/angebot-mail"
KNOPF_ANGEBOT_MAIL = "Angebot per Mail"
KEINE_MAILADRESSE = "Dieser Kontakt hat keine Mailadresse. Bitte zuerst eintragen."
NICHT_GESENDET = "Das Angebot steht nicht mehr auf „gesendet“."
NICHTS_ENTSTANDEN = "Es ist nichts entstanden."
DRUCK_NICHT_ERREICHBAR = f"Die Abrechnung ist gerade nicht erreichbar. {NICHTS_ENTSTANDEN}"
PDF_GESCHEITERT = f"Das PDF ließ sich nicht erzeugen. {NICHTS_ENTSTANDEN}"
PDF_ZU_GROSS = (f"Das PDF ist größer als {medien.ANGEBOT_PDF_MAX // 1048576} MB und geht so nicht "
                f"per Mail. {NICHTS_ENTSTANDEN}")
ENTWURF_GESCHEITERT = f"Der Entwurf ließ sich nicht anlegen. {NICHTS_ENTSTANDEN}"
ENTWURF_UNKLAR = ("Der Entwurf ließ sich nicht anlegen, und das Zurücknehmen ist nicht ganz "
                  "gelungen. Bitte in den Freigaben und unter Medien nachsehen.")
# Der Hinweis nach dem Klick. Die Adresse traegt nur den Schluessel, nie den Text (Muster
# `gespeichert` in ui.kontakt_detail).
MAIL_HINWEIS = {"angebot_mail": "Entwurf liegt in der Freigabe.",
                "angebot_mail_offen": "Zu diesem Angebot wartet schon ein Entwurf."}
WEITERGABE_ERGEBNIS = {
    "erledigt": "Weitergabe an Aufträge: erledigt",
    "offen": "Weitergabe an Aufträge: offen, die Abrechnung holt sie nach",
    "abgelehnt": "Weitergabe an Aufträge: abgelehnt – bitte von Hand klären",
    "nicht_noetig": "Weitergabe an Aufträge: nicht nötig, das Angebot gehört zu keinem Projekt",
}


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


def mailbar(a: dict) -> bool:
    """Ob es zu diesem Angebot den Knopf „Angebot per Mail“ gibt: nur bei `gesendet` (Entscheidung
    2), und nicht, wenn die Abrechnung es als abgelaufen zeigt."""
    return a.get("stand") == "gesendet" and (a.get("anzeige_stand") or "gesendet") == "gesendet"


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


def _vertrag_id(vertrag) -> str | None:
    v = vertrag.get("id") if isinstance(vertrag, dict) else None
    return v if isinstance(v, str) and v else None


def vertraege_gebucht(vertrag_ids) -> set[str]:
    """Die Vertraege, zu denen Sales die Aktivitaet `vertrag_unterschrieben` schon hat.
    Dieselbe Pruefung wie in `gewonnen_buchen` (je `vertrag_id`, nicht je Kontakt)."""
    ids = sorted({v for v in vertrag_ids if isinstance(v, str) and v})
    if not ids:
        return set()
    zeilen = server._q("select distinct payload->>'vertrag_id' as vertrag_id from activities "
                       "where type = 'vertrag_unterschrieben' and payload->>'vertrag_id' = any(%s)",
                       (ids,))
    return {z["vertrag_id"] for z in zeilen}


def _nachhol_knopf(lead: dict, angebot_id: str) -> str:
    """Der Knopf auf `/kontakte/angebote/gewonnen`; der Text haengt am Status des Kontakts."""
    text = KNOPF_NACHTRAGEN if lead.get("status") == "won" else KNOPF_GEWONNEN
    return _knopf(WEG_GEWONNEN, str(lead["id"]), angebot_id, text)


def _zeile(a: dict, lead: dict, schreiben: bool, gebucht: set[str]) -> list[str]:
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
        # N1: Das Nachholen steht da, solange Sales zu diesem Vertrag keine Aktivitaet hat -
        # auch wenn der Kontakt schon auf won steht (Ausgang unklar, won gescheitert).
        vertrag_id = _vertrag_id(vertrag)
        if vertrag_id is not None and vertrag_id not in gebucht:
            aktionen.append(_nachhol_knopf(lead, angebot_id))
        if mailbar(a):
            aktionen.append(_knopf(WEG_ANGEBOT_MAIL, lead_id, angebot_id, KNOPF_ANGEBOT_MAIL))
    return [e(a.get("nummer")), e(stand_text), e(_euro(a.get("summe_cent"))),
            e(f"gültig bis {bis}" if bis else ""), _vertrag_text(vertrag),
            e(a.get("projekt_ref") or ""), "".join(aktionen)]


async def bereich(lead: dict, request) -> str:
    """Der Inhalt des Reiters. Ein Fehler der Abrechnung wird zum Hinweis, die Seite bleibt 200."""
    ui = _ui()
    teile = ['<h2 id="angebote">Angebote aus der Abrechnung</h2>']
    hinweis = MAIL_HINWEIS.get(str(request.query_params.get("gespeichert") or ""))
    if hinweis:
        teile.append(f'<div class="hinweis">{ui._e(hinweis)}</div>')
    try:
        angebote = await run_in_threadpool(abrechnung_client.angebote, str(lead["id"]))
    except abrechnung_client.AbrechnungFehler as f:
        teile.append(f'<div class="hinweis">{ui._e(FEHLER_TEXT.get(f.art, FEHLER_TEXT["unbekannt"]))}</div>')
        return "".join(teile)
    if not angebote:
        teile.append(f'<p class="meta">{ui._e(LEER_TEXT)}</p>')
        return "".join(teile)
    schreiben = _darf_schreiben()
    gebucht = vertraege_gebucht(_vertrag_id(a.get("vertrag")) for a in angebote) if schreiben else set()
    spalten = ["Nummer", "Stand", "Summe", "Gültig", "Vertrag", "Projekt"]
    zeilen = [_zeile(a, lead, schreiben, gebucht) for a in angebote]
    if schreiben:
        spalten.append("Aktion")
    else:
        zeilen = [z[:-1] for z in zeilen]
    teile.append(ui._tabelle(spalten, zeilen))
    return "".join(teile)


# --- Aufgabe 11: Vertrag unterschrieben, danach gewonnen ------------------------------------

def stand_von(angebot: dict) -> str:
    """Der Lese-Stand eines Angebots (Muster `_entwurf_stand`): Schritt 2 traegt nur ein, wenn er
    gleich dem ist, den der Mensch in Schritt 1 gesehen hat."""
    werte = [angebot.get(k) for k in STAND_FELDER]
    vorschlag = angebot.get("vorschlag")
    if isinstance(vorschlag, dict) and vorschlag.get("kunde_steht_fest") is not True:
        # T7-M1: Solange der Kunde nicht feststeht, ist die Steuernummer nur ein Vorschlag, live
        # aus pm-claw gelesen; gesendet wird das Formularfeld. Schwankt pm zwischen Schritt 1
        # und 2, gaebe es sonst eine unnoetige 409. Name, Anschrift und kunde_steht_fest bleiben.
        werte[STAND_FELDER.index("vorschlag")] = {k: v for k, v in vorschlag.items()
                                                  if k != "steuernummer"}
    text = json.dumps(werte, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]


def gewonnen_buchen(lead_id: str, angebot_id: str, nummer: str, vertrag_id: str,
                    weitergabe: str) -> Literal["gesetzt", "schon"]:
    """Setzt den Kontakt nach dem Vertrag auf `won`, in EINER Transaktion von Sales.

    Die Zeile des Kontakts wird gesperrt (`for update`), damit zwei Klicks nicht zwei
    Stufenwechsel buchen. Die Aktivitaet `vertrag_unterschrieben` kommt hoechstens einmal je
    `vertrag_id`, auch wenn das Nachholen mehrmals laeuft. actor ist `server._akteur()`, im POST
    eines angemeldeten Menschen also `human`. LookupError, wenn es den Kontakt nicht gibt."""
    akteur = server._akteur()
    ergebnis: Literal["gesetzt", "schon"] = "schon"
    with server.pool.connection() as conn:
        with conn.transaction():
            zeilen = conn.execute("select status from leads where id = %s for update",
                                  (lead_id,)).fetchall()
            if not zeilen:
                raise LookupError("Kontakt nicht gefunden")
            alt = zeilen[0]["status"]
            if alt != "won":
                conn.execute("update leads set status = 'won', updated_at = now() where id = %s",
                             (lead_id,))
                conn.execute(
                    "insert into activities (lead_id, type, payload, actor) values "
                    "(%s, 'stufenwechsel', %s, %s)",
                    (lead_id, server._json({"von": server._stufe_lesen(alt), "nach": "gewonnen",
                                            "begruendung": f"Vertrag unterschrieben (Angebot {nummer})"}),
                     akteur))
                ergebnis = "gesetzt"
            schon_da = conn.execute(
                "select 1 from activities where type = 'vertrag_unterschrieben' "
                "and payload->>'vertrag_id' = %s limit 1", (vertrag_id,)).fetchall()
            if not schon_da:
                conn.execute(
                    "insert into activities (lead_id, type, payload, actor) values "
                    "(%s, 'vertrag_unterschrieben', %s, %s)",
                    (lead_id, server._json({"angebot_id": angebot_id, "angebot_nummer": nummer,
                                            "vertrag_id": vertrag_id, "weitergabe": weitergabe}),
                     akteur))
    return ergebnis


def _darf_aendern(request) -> bool:
    """Die vierte Wache: keine Leserolle. Die AnmeldeWache weist `lesen` und `kalender` schon ab;
    der Weg prueft es trotzdem selbst."""
    return str(request.scope.get("benutzer_rolle") or "") not in NUR_LESEN


def _zurueck(lead_id: str) -> str:
    ui = _ui()
    return (f'<p><a class="knopf" href="{ui._e(ui._kontakt_ziel(lead_id, "angebote"))}">'
            f'Zurück zum Reiter Angebote</a></p>')


def _fehler(status: int, titel: str, text: str, lead_id: str | None = None) -> HTMLResponse:
    """Fehlerseite; der Text wird escaped (er kann von der Abrechnung kommen). Mit `lead_id`
    steht statt des Inbox-Links der Weg zurueck zum Reiter da."""
    ui = _ui()
    if lead_id is None:
        return ui._fehlerseite(status, titel, ui._e(text))
    return ui._seite(titel, f'<p class="fehler">{ui._e(text)}</p>{_zurueck(lead_id)}', status=status)


async def _kopf(request):
    """Die Wachen aller drei Wege in fester Reihenfolge -> (form, lead, angebot_id, None) oder
    (None, None, None, Fehlerseite). Die erste Datenbankzeile kommt erst nach allen Wachen."""
    ui = _ui()
    form, lead_id, abgelehnt = await ui._kontakt_vorspann(request)
    if abgelehnt is not None:
        return None, None, None, abgelehnt
    if not ui_wachen.anmeldung_aktiv(request):
        return None, None, None, _fehler(403, "Nicht angemeldet",
                                         f"{NUR_MIT_ANMELDUNG} {NICHTS_EINGETRAGEN}")
    if not ui_wachen.gleiche_herkunft(request):
        return None, None, None, _fehler(403, "Abgewiesen", "Die Anfrage kommt nicht von dieser "
                                         f"Seite. {NICHTS_EINGETRAGEN}")
    if not _darf_aendern(request):
        return None, None, None, _fehler(403, "Nicht erlaubt", "Diese Anmeldung darf hier nichts "
                                         f"ändern. {NICHTS_EINGETRAGEN}")
    angebot_id = str(form.get("angebot_id") or "").strip()
    zeilen = server._q("select id, name, email, status from leads where id = %s", (lead_id,))
    if not zeilen:
        return None, None, None, _fehler(404, "Unbekannter Kontakt",
                                         f"Kein Kontakt mit lead_id {lead_id}.")
    return form, zeilen[0], angebot_id, None


async def _angebot_lesen(lead: dict, angebot_id: str):
    """Liest die Angebote des Kontakts neu -> (angebot, None); (None, None), wenn es das Angebot
    beim Kontakt nicht gibt; (None, Fehlerseite), wenn die Abrechnung nicht antwortet."""
    try:
        angebote = await run_in_threadpool(abrechnung_client.angebote, str(lead["id"]))
    except abrechnung_client.AbrechnungFehler as f:
        if f.art == "abgelehnt":
            status = f.status if f.status in (404, 409, 422) else 409
        else:
            status = 502 if f.art == "unbekannt" else 503
        text = FEHLER_TEXT.get(f.art, FEHLER_TEXT["unbekannt"])
        return None, _fehler(status, "Abrechnung", f"{text} {NICHTS_EINGETRAGEN}", str(lead["id"]))
    if not ANGEBOT_ID.fullmatch(angebot_id):
        return None, None
    for a in angebote:
        if str(a.get("id") or "") == angebot_id:
            return a, None
    return None, None


def _zeilen(text) -> str:
    """Fremdtext mit Zeilenumbruechen: erst escaped, dann <br>."""
    return _ui()._e(text).replace("\n", "<br>")


def _versteckt(name: str, wert) -> str:
    return f'<input type="hidden" name="{name}" value="{_ui()._e(wert)}">'


def _vorschlag(a: dict) -> dict:
    v = a.get("vorschlag")
    return v if isinstance(v, dict) else {}


def _bestaetigungsseite(lead: dict, a: dict) -> HTMLResponse:
    """Schritt 1: vorausgefuellt zeigen, nichts schreiben."""
    ui = _ui()
    e = ui._e
    lead_id = str(lead["id"])
    vorschlag = _vorschlag(a)
    projekt = a.get("projekt_ref")
    teile = [f'<p>Angebot <b>{e(a.get("nummer"))}</b> über <b>{e(_euro(a.get("summe_cent")))}</b> '
             f'für <b>{e(lead.get("name"))}</b>' + (f', Projekt {e(projekt)}' if projekt else "")
             + '.</p>',
             f'<form method="post" action="{WEG_BESTAETIGEN}" class="anlege-form">',
             _versteckt("csrf", ui.CSRF_TOKEN), _versteckt("lead_id", lead_id),
             _versteckt("angebot_id", a.get("id")), _versteckt("stand", stand_von(a))]
    if vorschlag.get("kunde_steht_fest") is True:
        daten = [_zeilen(vorschlag.get("rechnungsname")), _zeilen(vorschlag.get("anschrift"))]
        if vorschlag.get("steuernummer"):
            daten.append(f'Steuernummer: {e(vorschlag.get("steuernummer"))}')
        teile.append(f'<div class="hinweis"><p>{e(KUNDE_FEST_TEXT)}:</p>'
                     f'<p>{"<br>".join(d for d in daten if d)}</p></div>')
    else:
        teile += [
            '<label><span>Rechnungsname</span><input name="rechnungsname" '
            f'value="{e(vorschlag.get("rechnungsname"))}" maxlength="{FELD_MAX}" required></label>',
            # Die Anschrift darf Zeilen haben. Der Umbruch direkt nach <textarea> schluckt der
            # HTML-Parser; so bleibt eine fuehrende Leerzeile des Werts erhalten.
            f'<label><span>Anschrift</span><textarea name="anschrift" rows="4" maxlength="{FELD_MAX}">'
            f'\n{e(vorschlag.get("anschrift"))}</textarea></label>',
            f'<label><span>Mail für Rechnungen</span><input name="mail" value="{e(lead.get("email"))}" '
            f'maxlength="{FELD_MAX}"></label>',
            '<label><span>Steuernummer</span><input name="steuernummer" '
            f'value="{e(vorschlag.get("steuernummer"))}" maxlength="{FELD_MAX}"></label>',
        ]
    teile += [f'<p class="hinweis">{e(ERST_BESTAETIGEN)} Danach steht der Kontakt auf gewonnen.</p>',
              '<button type="submit">Bestätigen</button></form>',
              f'<p class="abbrechen"><a href="{e(ui._kontakt_ziel(lead_id, "angebote"))}">'
              'Abbrechen</a></p>']
    return ui._seite("Vertrag unterschrieben?", "".join(teile))


def _ergebnisseite(titel: str, lead: dict, angebot_id: str, ergebnis: str | None,
                   weitergabe: str | None = None, nachgeholt: bool = False) -> HTMLResponse:
    """Der Ausgang als Seite (200), keine Weiterleitung: er soll sichtbar bleiben. `ergebnis`
    None heisst: `won` ist gescheitert, das Nachholen steht als Knopf da. `nachgeholt`: die Seite
    des Nachholens, sie sagt zusaetzlich, dass der Vertrag jetzt am Kontakt steht."""
    ui = _ui()
    e = ui._e
    lead_id = str(lead["id"])
    if ergebnis == "gesetzt":
        teile = [f'<p>{e(GEWONNEN_GESETZT)}</p>']
    elif ergebnis == "schon":
        teile = [f'<p>{e(GEWONNEN_SCHON)}</p>']
    else:
        teile = [f'<div class="warnung"><p>{e(GEWONNEN_GESCHEITERT)} Der Vertrag bleibt '
                 'eingetragen.</p>' + _nachhol_knopf(lead, angebot_id) + '</div>']
    if nachgeholt and ergebnis is not None:
        teile.append(f'<p>{e(VERTRAG_AM_KONTAKT)}</p>')
    if weitergabe is not None:
        text = WEITERGABE_ERGEBNIS.get(weitergabe, "Weitergabe an Aufträge: unbekannt")
        klasse = "warnung" if weitergabe == "abgelehnt" else "meta"
        teile.append(f'<p class="{klasse}">{e(text)}</p>')
    teile.append(_zurueck(lead_id))
    return ui._seite(titel, "".join(teile))


def _weitergabe(*quellen) -> str:
    """Der erste bekannte Weitergabe-Stand aus den Quellen, sonst 'unbekannt'."""
    for w in quellen:
        if isinstance(w, str) and w in WEITERGABE_ERGEBNIS:
            return w
    return "unbekannt"


def _schon_vertrag(lead: dict, angebot_id: str, a: dict) -> HTMLResponse:
    """Schritt 2 fuer ein Angebot, das schon einen Vertrag hat (T11-M1): 409, aber nicht
    „Nichts eingetragen“, denn eingetragen ist der Vertrag ja. Fehlt in Sales die Aktivitaet
    zum Vertrag, steht das Nachholen als Knopf da (dieselbe Regel wie im Reiter, N1)."""
    ui = _ui()
    e = ui._e
    vertrag_id = _vertrag_id(a.get("vertrag"))
    teile = [f'<p class="fehler">{e(SCHON_VERTRAG)} {e(SCHON_VERTRAG_NICHTS_NEU)}</p>']
    if vertrag_id not in vertraege_gebucht([vertrag_id]):
        teile.append(_nachhol_knopf(lead, angebot_id))
    teile.append(_zurueck(str(lead["id"])))
    return ui._seite("Schon eingetragen", "".join(teile), status=409)


async def vertrag_pruefen(request):
    """Schritt 1: die Rechnungsdaten vorausgefuellt zeigen. Schreibt nichts."""
    form, lead, angebot_id, abgelehnt = await _kopf(request)
    if abgelehnt is not None:
        return abgelehnt
    a, abgelehnt = await _angebot_lesen(lead, angebot_id)
    if abgelehnt is not None:
        return abgelehnt
    if a is None:
        return _fehler(404, "Nicht gefunden", NICHT_GEFUNDEN, str(lead["id"]))
    if a.get("unterschreibbar") is not True:
        return _fehler(409, "Nicht möglich", NICHT_UNTERSCHREIBBAR, str(lead["id"]))
    return _bestaetigungsseite(lead, a)


async def vertrag_bestaetigen(request):
    """Schritt 2: neu lesen, Stand pruefen, eintragen, danach `won` in eigener Transaktion."""
    form, lead, angebot_id, abgelehnt = await _kopf(request)
    if abgelehnt is not None:
        return abgelehnt
    lead_id = str(lead["id"])
    a, abgelehnt = await _angebot_lesen(lead, angebot_id)
    if abgelehnt is not None:
        return abgelehnt
    if a is None:
        return _fehler(404, "Nicht gefunden", NICHT_GEFUNDEN, lead_id)
    if _vertrag_id(a.get("vertrag")) is not None:
        # T11-M1: meist der zweite Klick eines Doppelklicks - der erste hat eingetragen.
        return _schon_vertrag(lead, angebot_id, a)
    if a.get("unterschreibbar") is not True or str(form.get("stand") or "") != stand_von(a):
        return _fehler(409, "Geändert", GEAENDERT, lead_id)
    rechnungsdaten = None
    if _vorschlag(a).get("kunde_steht_fest") is not True:
        rechnungsdaten = {k: str(form.get(k) or "").strip() for k in RECHNUNGSFELDER}
        if any(len(v) > FELD_MAX for v in rechnungsdaten.values()):
            return _fehler(422, "Nicht möglich",
                           f"Jedes Feld höchstens {FELD_MAX} Zeichen. {NICHTS_EINGETRAGEN}", lead_id)
    # Getrimmt; die Laenge prueft die Abrechnung selbst (fail-closed, 422 mit Text).
    wer = str(request.scope["benutzer_name"]).strip()
    try:
        antwort = await run_in_threadpool(abrechnung_client.vertrag_unterschreiben,
                                          angebot_id, lead_id, wer, rechnungsdaten)
    except abrechnung_client.AbrechnungFehler as f:
        if f.art == "abgelehnt":
            grund = f.grund or FEHLER_TEXT["abgelehnt"]
            return _fehler(f.status or 409, "Nicht eingetragen", f"{grund} {NICHTS_EINGETRAGEN}",
                           lead_id)
        if f.art == "nicht_verbunden":
            return _fehler(503, "Nicht eingetragen",
                           f"{FEHLER_TEXT['nicht_verbunden']} {NICHTS_EINGETRAGEN}", lead_id)
        LOG.error("Vertrag: Ausgang unklar (%s, %s)", f.art, f.status)
        if f.art == "nicht_erreichbar":
            return _fehler(503, "Ausgang unklar", UNKLAR, lead_id)
        return _fehler(502, "Ausgang unklar", UNKLAR_ANTWORT, lead_id)
    vertrag = antwort.get("vertrag") if isinstance(antwort.get("vertrag"), dict) else {}
    vertrag_id = vertrag.get("id")
    if not isinstance(vertrag_id, str) or not vertrag_id:
        LOG.error("Vertrag: Antwort ohne Kennung des Vertrags")
        return _fehler(502, "Ausgang unklar", UNKLAR_ANTWORT, lead_id)
    nummer = antwort.get("nummer")
    if not isinstance(nummer, str) or not nummer:
        nummer = str(a.get("nummer") or "")
    weitergabe = _weitergabe(antwort.get("weitergabe"), vertrag.get("weitergabe"))
    try:
        ergebnis = gewonnen_buchen(lead_id, angebot_id, nummer, vertrag_id, weitergabe)
    except (psycopg.Error, LookupError) as f:
        # Der Vertrag gilt, nur `won` fehlt. Kein Text der Datenbank in Log oder Seite.
        LOG.error("Vertrag eingetragen, gewonnen nicht gebucht (%s)", type(f).__name__)
        ergebnis = None
    return _ergebnisseite("Vertrag eingetragen", lead, angebot_id, ergebnis, weitergabe)


async def gewonnen_nachholen(request):
    """Setzt `won`, wenn das Angebot einen Vertrag hat (der Weg nach einem gescheiterten `won`).
    Ein Datenbankfehler wird hier zur Seite von `_gesichert_seite`."""
    form, lead, angebot_id, abgelehnt = await _kopf(request)
    if abgelehnt is not None:
        return abgelehnt
    lead_id = str(lead["id"])
    a, abgelehnt = await _angebot_lesen(lead, angebot_id)
    if abgelehnt is not None:
        return abgelehnt
    vertrag = a.get("vertrag") if a is not None and isinstance(a.get("vertrag"), dict) else {}
    vertrag_id = vertrag.get("id")
    if not isinstance(vertrag_id, str) or not vertrag_id:
        return _fehler(409, "Nicht möglich", KEIN_VERTRAG, lead_id)
    ergebnis = gewonnen_buchen(lead_id, angebot_id, str(a.get("nummer") or ""), vertrag_id,
                               _weitergabe(vertrag.get("weitergabe")))
    return _ergebnisseite("Vertrag am Kontakt", lead, angebot_id, ergebnis, nachgeholt=True)


# --- Pipeline Teil E, Aufgabe 5: Angebot per Mail -------------------------------------------

def _gueltig_bis(text) -> date | None:
    try:
        return date.fromisoformat(str(text or "")[:10])
    except ValueError:
        return None


async def angebot_mail(request):
    """Legt den Mail-Entwurf mit dem Angebots-PDF an. Jeder Fehler ergibt eine Seite, und es
    entsteht nichts: keine Datei, kein Entwurf, keine Zeile in angebot_mails."""
    form, lead, angebot_id, abgelehnt = await _kopf(request)
    if abgelehnt is not None:
        return abgelehnt
    lead_id = str(lead["id"])
    if not str(lead.get("email") or "").strip():
        return _fehler(409, "Keine Mailadresse", KEINE_MAILADRESSE, lead_id)
    a, abgelehnt = await _angebot_lesen(lead, angebot_id)
    if abgelehnt is not None:
        return abgelehnt
    if a is None:
        return _fehler(404, "Nicht gefunden", NICHT_GEFUNDEN, lead_id)
    if not mailbar(a):
        return _fehler(409, "Nicht möglich", NICHT_GESENDET, lead_id)
    nummer = str(a.get("nummer") or "")
    try:
        blatt = await run_in_threadpool(abrechnung_client.druck_holen, angebot_id, lead_id)
    except abrechnung_client.AbrechnungFehler as f:
        LOG.warning("Angebot per Mail: Druck nicht geholt (%s, %s)", f.art, f.status)
        return _fehler(502, "Abrechnung", DRUCK_NICHT_ERREICHBAR, lead_id)
    try:
        pdf = await run_in_threadpool(kurs_pdf.pdf_aus_html, blatt)
    except kurs_pdf.PdfFehler:
        return _fehler(502, "Kein PDF", PDF_GESCHEITERT, lead_id)
    if len(pdf) > medien.ANGEBOT_PDF_MAX:
        return _fehler(413, "PDF zu groß", PDF_ZU_GROSS, lead_id)
    try:
        ergebnis = await run_in_threadpool(angebot_versand.entwurf_anlegen, lead_id, angebot_id,
                                           nummer, _gueltig_bis(a.get("gueltig_bis")), pdf)
    except angebot_versand.AnlegenFehler as f:
        return _fehler(500, "Kein Entwurf", ENTWURF_GESCHEITERT if f.aufgeraeumt else ENTWURF_UNKLAR,
                       lead_id)
    except Exception as f:
        # Vor dem Ablegen gescheitert (Datenbank, ungueltiges PDF): es ist nichts entstanden.
        LOG.error("Angebot per Mail: nicht angelegt (%s)", type(f).__name__)
        return _fehler(500, "Kein Entwurf", ENTWURF_GESCHEITERT, lead_id)
    if "fehler" in ergebnis:
        return _fehler(409, "Kein Entwurf", f"{ergebnis['fehler']} {NICHTS_ENTSTANDEN}", lead_id)
    schluessel = "angebot_mail_offen" if "offen" in ergebnis else "angebot_mail"
    return RedirectResponse(_ui()._kontakt_ziel(lead_id, "angebote", "angebote", gespeichert=schluessel),
                            status_code=303)


def routen(ui) -> list:
    """Die Formular-Wege der Aufgabe 11 und „Angebot per Mail“ (Teil E). Bindet das laufende
    ui-Modul (auch fuer die Wachen)."""
    global _UI
    _UI = ui
    ui_wachen.binden(ui)
    return [Route(WEG_VERTRAG, ui._gesichert_seite(vertrag_pruefen), methods=["POST"]),
            Route(WEG_BESTAETIGEN, ui._gesichert_seite(vertrag_bestaetigen), methods=["POST"]),
            Route(WEG_GEWONNEN, ui._gesichert_seite(gewonnen_nachholen), methods=["POST"]),
            Route(WEG_ANGEBOT_MAIL, ui._gesichert_seite(angebot_mail), methods=["POST"])]
