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


def test_tabelle_ohne_marken_wie_bisher():
    assert "<tbody><tr><td" in ui._tabelle(["A"], [["x"]])
    assert '<tbody><tr data-wer="meine"><td' in ui._tabelle(["A"], [["x"]], zeilen_attribute=[' data-wer="meine"'])
