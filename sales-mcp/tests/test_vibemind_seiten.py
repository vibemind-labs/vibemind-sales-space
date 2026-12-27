"""Echte Seiten und echte Entwürfe mit der Anmeldung aus der VibeMind-App.

Läuft nur gegen die Wegwerf-Postgres, mit demselben Schalter wie test_vibemind_benutzer.py. Ohne Datenbank prüft
test_vibemind_wache.py die Wache selbst.
"""
import os

os.environ["SALES_DB_SCHEMA"] = "sales_test"

import pytest  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

import server  # noqa: E402
import ui  # noqa: E402
from test_vibemind_anmeldung import MARKE, Dienst, Konto, bauen, kopf  # noqa: E402
from test_vibemind_benutzer import KONTO, SCHALTER, _zeile  # noqa: E402

TABELLEN = "sales_test.activities, sales_test.drafts, sales_test.personas, sales_test.leads, sales_test.benutzer"


@pytest.fixture(autouse=True)
def leer(monkeypatch):
    if os.environ.get(SCHALTER) != "1":
        pytest.skip(f"braucht die Wegwerf-Postgres ({SCHALTER}=1 setzen nur die CI und scripts/testdb-wegwerf.ps1)")
    assert server.SCHEMA == "sales_test"
    monkeypatch.setattr(ui, "UI_SESSION_SECRET", "test-geheimnis-nur-fuer-die-suite")
    with server.pool.connection() as conn:
        conn.execute(f"truncate {TABELLEN} cascade")
    yield
    with server.pool.connection() as conn:
        conn.execute(f"truncate {TABELLEN} cascade")


@pytest.fixture
def entwurf():
    lead = server._q("insert into leads (name, phone, source) values ('Max Testperson', '+491701234567', 'whatsapp') "
                     "returning id")[0]["id"]
    return str(server._q("insert into drafts (lead_id, channel, recipient, body, status) "
                         "values (%s, 'whatsapp', '+491701234567', 'Hallo!', 'pending') returning id",
                         (lead,))[0]["id"])


def _anfrage(monkeypatch, methode, pfad, daten=None, **rechte):
    monkeypatch.setattr(ui, "VIBEMIND_ANMELDUNG", bauen(Dienst(Konto(KONTO, **rechte))))
    return TestClient(ui.app).request(methode, pfad, data=daten, follow_redirects=False, headers={
        "host": "127.0.0.1:8791", "authorization": kopf(KONTO), "x-vibemind-organisation": MARKE})


def _freigeben(monkeypatch, entwurf, **rechte):
    return _anfrage(monkeypatch, "POST", "/aktion/freigeben", {
        "draft_id": entwurf, "csrf": ui.CSRF_TOKEN, "stand": ui._text_stand("Hallo!")}, **rechte)


def _stand(entwurf):
    zeile = server._q("select status, approved_by from drafts where id = %s", (entwurf,))[0]
    return zeile["status"], zeile["approved_by"]


def test_admin_gibt_frei_mit_seinem_namen(monkeypatch, entwurf):
    _zeile("erika", "lesen", konto=KONTO)
    assert _freigeben(monkeypatch, entwurf, admin=True).status_code == 303
    assert _stand(entwurf) == ("approved", "erika")


def test_mitglied_sieht_und_aendert_nicht(monkeypatch, entwurf):
    _zeile("ludwig", "lesen", konto=KONTO)
    seite = _anfrage(monkeypatch, "GET", "/freigaben")
    assert seite.status_code == 200 and "Hallo!" in seite.text and 'action="/logout"' not in seite.text
    assert _freigeben(monkeypatch, entwurf).status_code == 403
    assert _stand(entwurf) == ("pending", None)
