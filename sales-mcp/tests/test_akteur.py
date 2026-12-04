"""Wer handelt: activities.actor bei Aktionen aus der Oberflaeche.

Aufnahme 04.12.2026: der angemeldete Betreiber aenderte in /freigaben den Text
eines Entwurfs, im Protokoll stand entwurf_bearbeitet mit actor='agent'. Die
Oberflaeche ruft dieselben Werkzeuge auf wie der Agent; die schrieben ohne
actor, und die Datenbank setzte ihre Vorgabe 'agent' ein. Jetzt bucht jede
POST-Aktion eines ANGEMELDETEN Menschen 'human' (ui._gesichert_seite setzt
server._AKTEUR). Ohne Anmeldung (kein UI_SESSION_SECRET) bleibt es 'agent',
derselbe Werkzeugaufruf ueber MCP ebenso.
"""
import inspect
import json
import os

import pytest

os.environ["SALES_DB_SCHEMA"] = "sales_test"
import server  # noqa: E402
import ui  # noqa: E402

from starlette.testclient import TestClient  # noqa: E402

CLIENT = TestClient(ui.app)
HOST_OK = "127.0.0.1:8791"


@pytest.fixture(scope="session", autouse=True)
def schema_wache():
    assert server.SCHEMA == "sales_test"


@pytest.fixture(autouse=True)
def leer():
    with server.pool.connection() as conn:
        conn.execute("truncate sales_test.activities, sales_test.drafts, "
                     "sales_test.leads cascade")
    yield


@pytest.fixture
def mensch(monkeypatch):
    """Ein angemeldeter Mensch (Rolle freigeben) - Muster aus
    test_freigabe_eingang_ui.py."""
    monkeypatch.setattr(ui, "UI_SESSION_SECRET", "test-geheimnis-nur-fuer-die-suite")
    ui.ANMELDE_BREMSE.update({"fehler": 0, "gesperrt_bis": 0.0})
    with server.pool.connection() as conn:
        conn.execute("truncate sales_test.benutzer cascade")
    server._q("insert into benutzer (name, rolle, passwort_hash, aktiv) values (%s,%s,%s,true)",
              ("mira", "freigeben", ui._passwort_hashen("korrekt-pferd-9")))
    c = TestClient(ui.app, headers={"host": HOST_OK})
    r = c.post("/login", data={"name": "mira", "passwort": "korrekt-pferd-9",
                               "csrf": ui.CSRF_TOKEN}, follow_redirects=False)
    assert r.status_code == 303
    yield c
    ui.ANMELDE_BREMSE.update({"fehler": 0, "gesperrt_bis": 0.0})


def _post(pfad, daten, client=CLIENT):
    return client.post(pfad, data={**daten, "csrf": ui.CSRF_TOKEN},
                       headers={"host": HOST_OK}, follow_redirects=False)


def _lead(name="Erika Beispiel", phone="+4915100000041"):
    return str(server._q(
        "insert into leads (name, phone, source) values (%s, %s, 'whatsapp') "
        "returning id", (name, phone))[0]["id"])


def _entwurf(lead, text="Alter Text"):
    return str(server._q(
        "insert into drafts (lead_id, channel, recipient, body, status) "
        "values (%s, 'whatsapp', '+4915100000041', %s, 'pending') returning id",
        (lead, text))[0]["id"])


def _akteure(typ):
    return [z["actor"] for z in server._q(
        "select actor from activities where type = %s order by created_at", (typ,))]


# --- Oberflaeche: 'human' -------------------------------------------------------


def test_text_aendern_in_der_oberflaeche_ist_ein_mensch(mensch):
    d = _entwurf(_lead())
    r = _post("/aktion/bearbeiten", {"draft_id": d, "text": "Neuer Text"}, mensch)
    assert r.status_code == 303
    assert _akteure("entwurf_bearbeitet") == ["human"]


def test_stufe_in_der_oberflaeche_ist_ein_mensch(mensch):
    lead = _lead()
    r = _post("/kontakte/stufe", {"lead_id": lead, "stufe": "kontaktiert",
                                  "begruendung": ""}, mensch)
    assert r.status_code == 303
    assert _akteure("stufenwechsel") == ["human"]


def test_stammdaten_in_der_oberflaeche_sind_ein_mensch(mensch):
    lead = _lead()
    r = _post("/kontakte/bearbeiten", {"lead_id": lead, "name": "Erika Neu"}, mensch)
    assert r.status_code == 303
    # Detailzeile des Werkzeugs und Herkunftszeile der Oberflaeche (weg='ui').
    assert _akteure("korrektur") == ["human", "human"]


def test_autonomie_in_der_oberflaeche_ist_ein_mensch(mensch):
    lead = _lead()
    r = _post("/kontakte/autonomie", {"lead_id": lead, "stufe": "halbauto"}, mensch)
    assert r.status_code == 303
    assert _akteure("autonomie") == ["human"]


def test_wiedervorlage_erledigen_in_der_oberflaeche_ist_ein_mensch(mensch):
    lead = _lead()
    server.wiedervorlage_setzen(lead, "2030-01-15", "nachfassen")
    wv = str(server._q("select id from activities where type = 'wiedervorlage'")[0]["id"])
    r = _post("/wiedervorlagen/erledigt", {"lead_id": lead, "aktivitaets_id": wv}, mensch)
    assert r.status_code == 303
    assert _akteure("wiedervorlage_erledigt") == ["human"]


def test_nach_der_anfrage_gilt_wieder_der_agent(mensch):
    """Die Markierung gilt nur fuer die Dauer der Anfrage."""
    d = _entwurf(_lead())
    _post("/aktion/bearbeiten", {"draft_id": d, "text": "Neuer Text"}, mensch)
    assert server._akteur() == "agent"


# --- Ohne Anmeldung: bleibt 'agent' ---------------------------------------------


def test_ohne_anmeldung_bleibt_es_der_agent():
    """Ohne UI_SESSION_SECRET (Uebergangszustand, lokale Tests) weiss
    niemand, wer handelt: kein 'human' ohne gueltige Anmeldung."""
    assert ui.UI_SESSION_SECRET == ""
    lead = _lead()
    d = _entwurf(lead)
    assert _post("/aktion/bearbeiten", {"draft_id": d, "text": "Neuer Text"}).status_code == 303
    assert _post("/kontakte/stufe", {"lead_id": lead, "stufe": "kontaktiert",
                                     "begruendung": ""}).status_code == 303
    assert _akteure("entwurf_bearbeitet") == ["agent"]
    assert _akteure("stufenwechsel") == ["agent"]


def test_mit_secret_ohne_anmeldung_wird_nichts_gebucht(monkeypatch):
    monkeypatch.setattr(ui, "UI_SESSION_SECRET", "test-geheimnis-nur-fuer-die-suite")
    d = _entwurf(_lead())
    assert _post("/aktion/bearbeiten", {"draft_id": d, "text": "Neuer Text"}).status_code == 403
    assert _akteure("entwurf_bearbeitet") == []


# --- Werkzeug (Agent): bleibt 'agent' --------------------------------------------


def test_dieselben_werkzeuge_ueber_mcp_bleiben_der_agent():
    lead = _lead()
    d = _entwurf(lead)
    assert "fehler" not in json.loads(server.entwurf_bearbeiten(d, "Neuer Text"))
    assert "fehler" not in json.loads(
        server.kontakt_stufe_setzen(lead, "kontaktiert", "Kunde hat geantwortet"))
    assert "fehler" not in json.loads(server.kontakt_aktualisieren(lead, "name", "Erika Neu"))
    assert "fehler" not in json.loads(server.kontakt_autonomie_setzen(lead, "halbauto"))
    server.wiedervorlage_setzen(lead, "2030-01-15", "nachfassen")
    wv = str(server._q("select id from activities where type = 'wiedervorlage'")[0]["id"])
    assert "fehler" not in json.loads(server.wiedervorlage_erledigt(lead, wv))
    for typ in ("entwurf_bearbeitet", "stufenwechsel", "korrektur", "autonomie",
                "wiedervorlage", "wiedervorlage_erledigt"):
        assert _akteure(typ) == ["agent"], typ


def test_als_mensch_bucht_human_und_setzt_zurueck():
    lead = _lead()
    with server.als_mensch():
        server.kontakt_stufe_setzen(lead, "kontaktiert", "von Hand")
    server.kontakt_stufe_setzen(lead, "qualifiziert", "vom Agenten")
    assert _akteure("stufenwechsel") == ["human", "agent"]


def test_der_agent_kann_sich_nicht_als_mensch_buchen():
    """Kein Werkzeug hat einen Parameter fuer den Akteur, und die Schalter
    sind keine Werkzeuge."""
    for werkzeug in server.WERKZEUGE:
        namen = set(inspect.signature(werkzeug).parameters)
        assert not namen & {"actor", "akteur", "mensch"}, werkzeug.__name__
    assert server.als_mensch not in server.WERKZEUGE
    assert server._akteur not in server.WERKZEUGE
