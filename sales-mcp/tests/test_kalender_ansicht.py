"""Kalenderseite ohne Datenbank: Name der Person, markierte Liste, Fassung ohne Rahmen."""
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone

os.environ["SALES_DB_SCHEMA"] = "sales_test"
os.environ.setdefault("SALES_DB_URL", "postgresql://x:y@127.0.0.1:1/x")

import pytest  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

import kalender  # noqa: E402
import kalender_sicht  # noqa: E402
import server  # noqa: E402
import ui  # noqa: E402
import ui_kalender  # noqa: E402

HOST = {"host": "127.0.0.1:8791"}
MORGEN = datetime.now(timezone.utc) + timedelta(days=1)


def _termin(nr, besitzer=None, **mehr):
    t = {"beginn": MORGEN + timedelta(minutes=nr), "ende": MORGEN + timedelta(minutes=nr + 30),
         "titel": f"Termin {nr:03d}", "ort": "", "uid": f"u{nr}",
         "quelle": server.EIGENE_QUELLE if besitzer is None else "Verbunden", **mehr}
    return t if besitzer is None else {**t, "besitzer": besitzer}


@pytest.fixture(autouse=True)
def seite_ohne_datenbank(monkeypatch):
    def nie(*_a, **_kw):
        raise AssertionError("Datenbankzugriff im Test")
    monkeypatch.setattr(server, "_q", nie)
    monkeypatch.setattr(server.pool, "connection", nie)
    monkeypatch.setattr(server, "kalendertermine_lesen", lambda *a, **k: ([], []))
    monkeypatch.setattr(server, "kalenderquellen_lesen", lambda nur_aktive=True: [])
    monkeypatch.setattr(kalender_sicht, "kundenzeilen", lambda limit=200: ([], {}))
    monkeypatch.setattr(ui, "_offene_wiedervorlagen", lambda lead_id=None: [])
    monkeypatch.setattr(ui, "_seitenleiste", lambda abmelden: '<nav class="seite">Menü</nav>')
    monkeypatch.setattr(ui, "_laden_stil", lambda: "")
    monkeypatch.setenv("POST_BESITZER", "anna")
    _belegt(monkeypatch)


def _belegt(monkeypatch, *eintraege):
    monkeypatch.setattr(server, "belegungen",
                        lambda tage_voraus=60, betrachter=None: (list(eintraege), []))


@pytest.fixture
def als(monkeypatch):
    """Meldet mit der eigenen Anmeldung an; liefert die Kopfzeilen."""
    def tun(name, rolle="freigeben"):
        monkeypatch.setattr(ui, "UI_SESSION_SECRET", "test-geheimnis-nur-fuer-die-suite")
        monkeypatch.setattr(ui, "_benutzer_lesen",
                            lambda n: {"name": n, "rolle": rolle} if n == name else None)
        return {"cookie": f"{ui.SITZUNG_COOKIE}=" + ui._sitzung_bauen(name, time.time() + 3600)}
    return tun


def _get(pfad="/kalender", koepfe=None):
    return TestClient(ui.app).get(pfad, headers={**HOST, **(koepfe or {})}, follow_redirects=False)


def _start(antwort):
    return json.loads(re.search(r'id="kalender-start">(.*?)</script>', antwort.text, re.S).group(1))


def _zeilen(antwort):
    """[(wer, verborgen, Titel)] der markierten Zeilen."""
    return [(wer, bool(weiter), titel) for wer, weiter, titel in re.findall(
        r'<tr data-wer="(meine|kollege)"( data-weiter hidden)?>.*?(Termin \d+)', antwort.text, re.S)]


def test_startdaten_nennen_die_person(als, monkeypatch):
    assert _start(_get())["ich"] == "anna"                       # offen: der Laden-Besitzer
    assert _start(_get(koepfe=als("ben", "lesen")))["ich"] == "ben"
    monkeypatch.setattr(ui, "UI_SESSION_SECRET", "")
    monkeypatch.delenv("POST_BESITZER")
    assert _start(_get())["ich"] == ""


def test_liste_markiert_kalender_der_kollegen(als, monkeypatch):
    _belegt(monkeypatch, _termin(1), _termin(2, "anna"), _termin(3, "ben"))
    koepfe = als("ben")
    antwort = _get(koepfe=koepfe)
    assert _zeilen(antwort) == [("meine", False, "Termin 001"), ("kollege", False, "Termin 002"),
                                ("meine", False, "Termin 003")]
    assert '<h2 id="kalender-liste-titel" data-alle="3" data-meine="2">Kalender (3)</h2>' in antwort.text
    assert '<p class="meta" id="kalender-liste-leer" hidden>Keine Einträge im Zeitfenster.</p>' in antwort.text
    assert "anna" not in antwort.text                            # die Marke nennt keinen Namen


def test_freie_termine_tragen_ihren_besitzer(monkeypatch):
    frei = {**_termin(4, "ben"), "frei": True, "bereich": "business", "maskiert": False}
    monkeypatch.setattr(server, "kalendertermine_lesen", lambda *a, **k: ([frei], []))
    assert _zeilen(_get()) == [("kollege", False, "Termin 004")]


def test_kollegen_verdraengen_die_eigenen_nicht(monkeypatch):
    _belegt(monkeypatch, *[_termin(n, "ben") for n in range(100)], *[_termin(n) for n in range(100, 205)])
    antwort = _get()
    zeilen = _zeilen(antwort)
    assert [z[2] for z in zeilen if not z[1]] == [f"Termin {n:03d}" for n in range(100)]
    assert [z[2] for z in zeilen if z[1]] == [f"Termin {n:03d}" for n in range(100, 200)]
    assert 'data-alle="205" data-meine="105">Kalender (205)</h2>' in antwort.text


def test_eigene_vorne_und_hinten_ergeben_hundert(monkeypatch):
    _belegt(monkeypatch, *[_termin(n) for n in range(40)], *[_termin(n, "ben") for n in range(40, 100)],
            *[_termin(n) for n in range(100, 175)])
    zeilen = _zeilen(_get())
    assert len([z for z in zeilen if not z[1]]) == 100
    assert [z[2] for z in zeilen if z[1]] == [f"Termin {n:03d}" for n in range(100, 160)]


@pytest.mark.parametrize("quellen, text", [([], "Kein Kalender verbunden"),
                                           ([{"id": 1}], "Keine Einträge im Zeitfenster.")])
def test_leere_liste_traegt_ihre_zahlen(monkeypatch, quellen, text):
    monkeypatch.setattr(kalender, "konfiguration", lambda: ("", "", ""))
    monkeypatch.setattr(server, "kalenderquellen_lesen", lambda nur_aktive=True: quellen)
    antwort = _get()
    assert '<h2 id="kalender-liste-titel" data-alle="0" data-meine="0">Kalender (0)</h2>' in antwort.text
    assert f'<p class="meta">{text}' in antwort.text


def test_tabelle_ohne_marken_wie_bisher():
    assert "<tbody><tr><td" in ui._tabelle(["A"], [["x"]])
    assert '<tbody><tr data-wer="meine"><td' in ui._tabelle(["A"], [["x"]], zeilen_attribute=[' data-wer="meine"'])


OHNE = "/kalender?rahmen=ohne"


def test_ohne_rahmen_nur_das_kalenderblatt(monkeypatch):
    def nie():
        raise AssertionError("Listen gebaut, die niemand sieht")
    monkeypatch.setattr(ui, "kalender_abschnitte", nie)
    antwort = _get(OHNE + "&datum=2099-09-04&ansicht=monat")
    assert antwort.status_code == 200
    assert "x-vibemind-grund" not in antwort.headers             # der Grund steht nur an Ablehnungen
    assert '<body class="ohne-rahmen">' in antwort.text and '<div id="kalender"></div>' in antwort.text
    for weg in ("<nav", "<h1", "<h2", "<form", 'class="tabelle"'):
        assert weg not in antwort.text, weg
    start = _start(antwort)
    assert (start["datum"], start["ansicht"], start["ich"]) == ("2099-09-04", "monat", "anna")


def test_ohne_rahmen_gleiche_rechte_und_koepfe(als):
    koepfe = als("ben", "kalender")
    voll, ohne = _get(koepfe=koepfe), _get(OHNE, koepfe)
    assert _start(voll) == _start(ohne)
    assert _start(ohne)["darf_schreiben"] is False
    for kopf in ("content-security-policy", "x-frame-options", "cache-control", "referrer-policy"):
        assert voll.headers[kopf] == ohne.headers[kopf], kopf
    assert ohne.headers["x-frame-options"] == "DENY"
    assert ohne.headers["content-security-policy"] == ui_kalender.csp_kalender(ui)
    assert _get("/kontakte?rahmen=ohne", koepfe).status_code == 403


@pytest.mark.parametrize("abfrage", ["", "?rahmen=", "?rahmen=mit", "?rahmen=OHNE", "?rahmen=ohne&rahmen=mit"])
def test_sonst_die_normale_seite(abfrage):
    antwort = _get("/kalender" + abfrage)
    assert antwort.text == _get("/kalender").text
    assert "</head><body><div" in antwort.text and '<nav class="seite">' in antwort.text
    assert "<h1>Kalender</h1>" in antwort.text and "Kommende Termine" in antwort.text


def test_nicht_angemeldet_nennt_den_grund_nur_ohne_rahmen(als):
    als("ben")                                                   # Anmeldung scharf, Anfrage ohne Cookie
    ohne, voll = _get(OHNE), _get("/kalender")
    for antwort in (ohne, voll):
        assert (antwort.status_code, antwort.headers["location"]) == (303, "/login")
    assert ohne.headers["x-vibemind-grund"] == "nicht-angemeldet"
    assert "x-vibemind-grund" not in voll.headers
    assert "x-vibemind-grund" not in _get("/kontakte?rahmen=ohne").headers
