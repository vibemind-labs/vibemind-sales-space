"""Wachen fuer verbindliche Aktionen der Oberflaeche: echte Anmeldung und gleiche Herkunft.

Bis zum 07.12.2026 lagen sie in `ui_werkbank.routen` (Ja/Nein zu Uebergaben aus Rowboat). Seit
Pipeline Teil D (Entscheidung 13) braucht auch der Reiter „Angebote“ sie; damit es nur EINE
Fassung gibt, stehen sie hier, wortgleich umgezogen. Seit dem Selbstlauf der Werkbank (10.12.2026)
gibt es `ui_werkbank` nicht mehr; `ui_angebote` ist der einzige Nutzer.

Die Funktionen lesen ihre Einstellungen (UI_SESSION_SECRET, UI_BASIS_URL, ERLAUBTE_HOSTS, PORT)
aus dem laufenden ui-Modul. Das bekommen sie ueber `binden(ui)` aus `routen(ui)` der Module, die
sie nutzen: ein `import ui` hier holte im Betrieb (`python ui.py`, dort heisst das Modul
`__main__`) eine zweite Kopie mit eigenen Werten.
"""
from __future__ import annotations

import urllib.parse

_UI = None


def binden(ui_modul) -> None:
    """Merkt sich das laufende ui-Modul (aus `routen(ui)` aufgerufen). Der letzte Aufruf gewinnt;
    alle Aufrufer (heute nur `ui_angebote.routen`) uebergeben dasselbe ui-Modul."""
    global _UI
    _UI = ui_modul


def _ui():
    if _UI is None:
        raise RuntimeError("ui_wachen ist nicht gebunden: routen(ui) lief noch nicht")
    return _UI


def anmeldung_aktiv(request) -> bool:
    """Bestaetigen verlangt eine ECHTE Anmeldung: ein gesetztes Sitzungsgeheimnis UND eine angemeldete Sitzung.
    Ohne Geheimnis laeuft die Oberflaeche ohne Login; dann waere jeder, der sie erreicht, "der Betreiber"."""
    ui = _ui()
    return bool(ui.UI_SESSION_SECRET) and bool(request.scope.get("benutzer_name"))


def gleiche_herkunft(request) -> bool:
    """Die Anfrage stammt von dieser Seite: `Sec-Fetch-Site` (wenn gesendet) muss same-origin sein, `Origin`
    (wenn gesendet) muss GENAU eine Herkunft dieser Oberflaeche sein: Schema + Host + Port, siehe
    `eigene_herkuenfte` (mit gesetzter UI_BASIS_URL zaehlt nur sie, auch hinter `tailscale serve` mit https). Ein
    anderes Schema oder ein anderer Port ist fremd. `Origin: null` sagt nichts (die Seite sendet `Referrer-Policy:
    no-referrer`, dann schickt der Browser bei einem gleichen-Ursprungs-Formular `null`): es gilt nur zusammen mit
    `Sec-Fetch-Site: same-origin`; ohne diesen Kopf ist es von einem fremden Sandbox-Formular nicht zu unterscheiden
    und wird abgewiesen. Fehlen beide Koepfe, gilt die Anfrage wie bei den uebrigen Aktionen der Seite (Nicht-Browser;
    Anmeldung und CSRF-Marke gelten weiter)."""
    kopf = request.headers
    site = kopf.get("sec-fetch-site")
    if site is not None and site != "same-origin":
        return False
    origin = kopf.get("origin")
    if origin == "null":
        return site == "same-origin"
    if origin is not None:
        if _herkunft(origin) not in eigene_herkuenfte(request):
            return False
    return True


def _herkunft(url: str):
    """(Schema, Host, Port) einer Origin oder URL, Schema und Host kleingeschrieben; None, wenn unbrauchbar."""
    try:
        teile = urllib.parse.urlsplit(url)
        host, port = teile.hostname, teile.port
    except ValueError:
        return None
    if teile.scheme not in ("http", "https") or not host or teile.path not in ("", "/") or teile.query \
            or teile.fragment or teile.username is not None:
        return None
    return teile.scheme, host.lower(), port or (443 if teile.scheme == "https" else 80)


def eigene_herkuenfte(request) -> set:
    """Die Herkuenfte (Schema, Host, Port), die ein Ja/Nein von dieser Seite haben darf.
    UI_BASIS_URL gesetzt (weicht vom Vorgabewert http://127.0.0.1:<Port> ab): NUR deren Herkunft, dazu die Hosts aus
    ERLAUBTE_HOSTS mit dem Schema der Basisadresse. Nicht gesetzt: die Herkunft der Anfrage selbst (Schema, mit dem
    sie ankommt, + Host-Kopf), dazu die Hosts aus ERLAUBTE_HOSTS mit https. Loopback-Namen zaehlen nur ueber die
    Herkunft der Anfrage bzw. der Basisadresse, nie als https-Herkunft (die Oberflaeche dient sie nur per http)."""
    ui = _ui()
    basis = getattr(ui, "UI_BASIS_URL", "") or ""
    gesetzt = bool(basis) and basis.rstrip("/") != f"http://127.0.0.1:{getattr(ui, 'PORT', 8791)}"
    eigene = set()
    if gesetzt:
        h = _herkunft(basis)
        schema = h[0] if h else "https"
        if h:
            eigene.add(h)
    else:
        schema = "https"
        h = _herkunft(f"{request.url.scheme}://{request.headers.get('host', '')}")
        if h:
            eigene.add(h)
    for eintrag in getattr(ui, "ERLAUBTE_HOSTS", ()):
        h = _herkunft(f"{schema}://{eintrag}")
        if h and h[1] not in ("127.0.0.1", "localhost"):
            eigene.add(h)
    return eigene
