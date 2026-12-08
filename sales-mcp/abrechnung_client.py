"""Lesender und meldender Client fuer die Abrechnung (Pipeline Teil D, 07.12.2026).

Sales spricht die Abrechnung nur ueber HTTP an, nie ueber ihre Tabellen. Zwei Wege:

    GET  /v1/sales/kontakte/{kontakt_ref}/angebote   -> {"angebote": [...]}
    POST /v1/sales/angebote/{angebot_id}/vertrag     -> {"vertrag": {...}, "nummer", "kunde", "weitergabe"}
    GET  /v1/sales/angebote/{angebot_id}/druck?kontakt_ref=<lead_id>  -> das Angebotsblatt als HTML
                                                     (Pipeline Teil E, „Angebot per Mail“)

Die Adresse steht in ABRECHNUNG_URL: https://... (der Weg ueber das Tailnet, Entscheidung 10)
oder http://127.0.0.1:<port> (nur am selben Rechner). Der Programm-Schluessel steht in einer
Datei, deren Pfad ABRECHNUNG_SCHLUESSEL_DATEI nennt (Entscheidung 11); sie wird bei jedem
Aufruf neu gelesen. Der Schluessel geht als `Authorization: Bearer` mit. Der Client folgt keiner
Umleitung: die Abrechnung leitet nie um, jede 30x ist `unbekannt`, und das andere Ziel bekommt
keine Anfrage. Der Schluessel steht in keiner Meldung, in keiner Ausnahmekette und in keinem Log.

Nur `ui_angebote` ruft diesen Client (tests/test_abrechnung_kein_werkzeug.py). Kein Werkzeug
des Agenten erreicht ihn: einen Vertrag traegt nur ein Mensch ein.
"""
from __future__ import annotations

import http.client
import json
import os
import urllib.error
import urllib.parse
import urllib.request

ZEITLIMIT_S = 8
VERTRAG_ZEITLIMIT_S = 20

URL_VARIABLE = "ABRECHNUNG_URL"
SCHLUESSEL_VARIABLE = "ABRECHNUNG_SCHLUESSEL_DATEI"
# Mehr liest der Client aus der Schluesseldatei nicht: ein Programm-Schluessel ist kurz.
SCHLUESSEL_MAX = 4096
# Mehr nimmt der Client als Druckblatt nicht an: ein Angebotsblatt ist ein paar Dutzend KB gross.
DRUCK_MAX = 4 * 1024 * 1024

_ARTEN = ("nicht_verbunden", "nicht_erreichbar", "abgelehnt", "unbekannt")


class AbrechnungFehler(Exception):
    """Ein Aufruf der Abrechnung ist gescheitert.

    art:    nicht_verbunden  - nicht eingerichtet, 401 oder 403
            nicht_erreichbar - Netz, Zeitlimit, Abbruch im Protokoll oder 503
            abgelehnt        - 404, 409 oder 422; `grund` ist der `fehler`-Text der Abrechnung
            unbekannt        - alles andere (200 ohne JSON, fremde Statuscodes, ungueltige Anfrage)
    status: der HTTP-Status, sonst None
    grund:  der `fehler`-Text der Abrechnung, sonst leer"""

    def __init__(self, art: str, status: int | None = None, grund: str = ""):
        if art not in _ARTEN:
            art = "unbekannt"
        super().__init__(f"{art} ({status})" if status is not None else art)
        self.art, self.status, self.grund = art, status, grund


def _url() -> str | None:
    """Die Basisadresse ohne abschliessenden Schraegstrich, oder None, wenn sie nicht zulaessig ist."""
    roh = (os.environ.get(URL_VARIABLE) or "").strip()
    if not roh:
        return None
    try:
        teile = urllib.parse.urlsplit(roh)
        host, port = teile.hostname, teile.port
    except ValueError:
        return None
    if teile.username is not None or teile.query or teile.fragment or teile.path not in ("", "/"):
        return None
    if teile.scheme == "https" and host:
        return roh.rstrip("/")
    if teile.scheme == "http" and host == "127.0.0.1" and port is not None \
            and teile.netloc == f"127.0.0.1:{port}":
        return roh.rstrip("/")
    return None


def _schluessel() -> str | None:
    """Der Schluessel aus der Datei, getrimmt; None, wenn es keine Datei gibt oder der Wert leer
    ist oder etwas anderes als sichtbares ASCII enthaelt. Der Wert steht in keiner Meldung."""
    pfad = (os.environ.get(SCHLUESSEL_VARIABLE) or "").strip()
    if not pfad:
        return None
    try:
        with open(pfad, "rb") as datei:
            roh = datei.read(SCHLUESSEL_MAX + 1)
    except OSError:
        return None
    if len(roh) > SCHLUESSEL_MAX:
        return None
    wert = roh.strip()
    if not wert or any(b < 0x21 or b > 0x7E for b in wert):
        return None
    return wert.decode("ascii")


def eingerichtet() -> bool:
    """Wahr, wenn Adresse und Schluessel brauchbar sind. Ein Ja heisst nicht, dass die
    Abrechnung erreichbar ist oder den Schluessel annimmt."""
    return _url() is not None and _schluessel() is not None


class _KeineUmleitung(urllib.request.HTTPRedirectHandler):
    """Folgt keiner Umleitung (Review Aufgabe 10, M1). Ohne neue Anfrage wird die 30x zur
    HTTPError und damit `unbekannt`: eine fremde Antwort wird nie als Angebotsliste gezeigt, und
    ein POST wird nie still zum GET."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OEFFNER = urllib.request.build_opener(_KeineUmleitung)


def _anfrage(methode: str, pfad: str, daten: dict | None, zeitlimit: float, html: bool = False):
    url, schluessel = _url(), _schluessel()
    if url is None or schluessel is None:
        raise AbrechnungFehler("nicht_verbunden")
    koerper = json.dumps(daten).encode("utf-8") if daten is not None else None
    try:
        req = urllib.request.Request(f"{url}{pfad}", data=koerper, method=methode)
        if koerper is not None:
            req.add_header("Content-Type", "application/json")
        req.add_header("Accept", "text/html" if html else "application/json")
        # Zweite Sicherung zu _KeineUmleitung: "unredirected" Koepfe gaebe urllib bei einer 30x
        # nie an ein neues Ziel weiter (wie pult_http).
        req.add_unredirected_header("Authorization", f"Bearer {schluessel}")
    except ValueError:
        # Was urllib ablehnt, traegt den Wert im Text; geworfen wird erst nach dem Block, damit
        # weder __cause__ noch __context__ ihn mitschleppen.
        req = None
    if req is None:
        raise AbrechnungFehler("unbekannt")
    return _senden(req, zeitlimit, html)


def _senden(req: urllib.request.Request, zeitlimit: float, html: bool = False):
    """Schickt die Anfrage. Jeder Fehler wird erst NACH dem except-Block geworfen: so haengt
    an der AbrechnungFehler keine Ausnahme mit Anfrage, Kopf oder Antwort.

    `html`: die Antwort ist ein Blatt (text/html, hoechstens DRUCK_MAX Bytes) und kommt als Text
    zurueck; alles andere ist `unbekannt`."""
    fehler: AbrechnungFehler | None = None
    try:
        with _OEFFNER.open(req, timeout=zeitlimit) as r:
            if html:
                inhalt = r.read(DRUCK_MAX + 1)
                art = r.headers.get_content_type()
                zeichensatz = r.headers.get_content_charset() or "utf-8"
            else:
                inhalt = r.read()
        if html:
            if len(inhalt) > DRUCK_MAX or art != "text/html":
                fehler = AbrechnungFehler("unbekannt", 200)
            else:
                try:
                    return inhalt.decode(zeichensatz)
                except (LookupError, ValueError):
                    fehler = AbrechnungFehler("unbekannt", 200)
            raise fehler
        try:
            return json.loads(inhalt)
        except ValueError:
            # 200, aber kein JSON (etwa eine Anmeldeseite eines Proxys).
            fehler = AbrechnungFehler("unbekannt", 200)
    except AbrechnungFehler:
        pass                            # schon gesetzt (html, oben); ohne fremde Kette
    except urllib.error.HTTPError as e:
        fehler = _http_fehler(e)
    except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException):
        fehler = AbrechnungFehler("nicht_erreichbar")
    except ValueError:
        # http.client lehnt Adresse oder Kopf erst beim Senden ab; der Text traegt den Wert.
        fehler = AbrechnungFehler("unbekannt")
    raise fehler


def _http_fehler(e: urllib.error.HTTPError) -> AbrechnungFehler:
    code = int(e.code)
    try:
        koerper = json.loads(e.read() or b"{}")
    except (ValueError, OSError, http.client.HTTPException):
        koerper = {}
    finally:
        # Review M2: die gelesene Antwort schliessen, sonst bleibt die Verbindung offen.
        if getattr(e, "fp", None) is not None:
            e.close()
    grund = koerper.get("fehler", "") if isinstance(koerper, dict) else ""
    if not isinstance(grund, str):
        grund = ""
    if code in (401, 403):
        return AbrechnungFehler("nicht_verbunden", code, grund)
    if code in (404, 409, 422):
        return AbrechnungFehler("abgelehnt", code, grund)
    if code == 503:
        return AbrechnungFehler("nicht_erreichbar", code, grund)
    return AbrechnungFehler("unbekannt", code, grund)


def _teil(wert: str) -> str:
    """Ein Pfadglied: alles ausser unreservierten Zeichen wird kodiert, auch "/"."""
    return urllib.parse.quote(str(wert), safe="")


def angebote(lead_id: str) -> list[dict]:
    """Die Angebote mit Nummer zu einem Kontakt, neuestes zuerst (Form: Aufgabe 7)."""
    d = _anfrage("GET", f"/v1/sales/kontakte/{_teil(lead_id)}/angebote", None, ZEITLIMIT_S)
    liste = d.get("angebote") if isinstance(d, dict) else None
    if not isinstance(liste, list):
        raise AbrechnungFehler("unbekannt", 200)
    return [a for a in liste if isinstance(a, dict)]


def druck_holen(angebot_id: str, kontakt_ref: str) -> str:
    """Das Angebotsblatt als HTML (Pipeline Teil E). Die Abrechnung prueft, dass das Angebot zum
    Kontakt gehoert und eine Nummer hat; Fehlerbild wie `angebote`."""
    abfrage = urllib.parse.urlencode({"kontakt_ref": str(kontakt_ref)})
    return _anfrage("GET", f"/v1/sales/angebote/{_teil(angebot_id)}/druck?{abfrage}", None,
                    ZEITLIMIT_S, html=True)


def vertrag_unterschreiben(angebot_id: str, lead_id: str, wer: str,
                           rechnungsdaten: dict[str, str] | None) -> dict:
    """Traegt den unterschriebenen Vertrag ein. Ohne `rechnungsdaten` (der Kunde steht schon fest)
    gehen nur `kontakt_ref` und `wer` mit."""
    rumpf: dict = dict(rechnungsdaten or {})
    rumpf["kontakt_ref"] = lead_id
    rumpf["wer"] = wer
    d = _anfrage("POST", f"/v1/sales/angebote/{_teil(angebot_id)}/vertrag", rumpf, VERTRAG_ZEITLIMIT_S)
    if not isinstance(d, dict):
        raise AbrechnungFehler("unbekannt", 200)
    return d
