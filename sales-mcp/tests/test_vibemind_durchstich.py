"""Durchstich: Sales fragt einen Zugangsdienst über echtes HTTP und wendet die Antwort an der Oberfläche an.

Der Dienst läuft auf 127.0.0.1 und antwortet aus dem veränderbaren `Dienst` von test_vibemind_anmeldung. Echt sind
`http_holen`, `organisationen_holen`, `Anmeldung` in Stufe `scharf` und die Wachen; nur die Uhr der Anmeldung ist
gefälscht. Welche Felder der wirkliche Dienst liefert, hält test_vertrag_sales.py in vibemind-os fest.

Der letzte Test gibt einen echten Entwurf frei. Er läuft nur gegen die Wegwerf-Postgres, mit demselben Schalter wie
test_vibemind_benutzer.py.
"""
import http.server
import os
import threading
import urllib.parse

os.environ["SALES_DB_SCHEMA"] = "sales_test"

import pytest  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

import server  # noqa: E402
import ui  # noqa: E402
import vibemind_anmeldung as va  # noqa: E402
from test_vibemind_anmeldung import MARKE, START, Dienst, Konto, Uhr, kopf  # noqa: E402
from test_vibemind_benutzer import KONTO, SCHALTER, _zeile  # noqa: E402
from test_vibemind_seiten import TABELLEN  # noqa: E402
from test_vibemind_wache import HOST, _hinweis, _probe  # noqa: E402
from vibemind_benutzer import rolle_fuer  # noqa: E402

APP = {"host": HOST, "authorization": kopf(KONTO), "x-vibemind-organisation": MARKE}


@pytest.fixture
def zugang(monkeypatch):
    """Startet den Dienst und stellt Sales auf ihn ein. Liefert (Konto eines Admins, Uhr, angekommene Wege)."""
    konto, uhr, wege = Konto(KONTO, admin=True), Uhr(), []
    dienst = Dienst(konto)

    class Griff(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            weg = urllib.parse.urlsplit(self.path)
            wege.append(weg.path)
            wert = (self.headers.get("Authorization") or "").removeprefix("Bearer ")
            if weg.path == "/v1/zugang":
                marke = urllib.parse.parse_qs(weg.query)["organization"][0]
                status, koerper = dienst.holen("", marke, wert)
            else:
                status, koerper = dienst.rollen_holen("", wert)
            self.send_response(status)
            self.send_header("Content-Length", str(len(koerper)))
            self.end_headers()
            self.wfile.write(koerper)

        def log_message(self, *_args):
            pass

    monkeypatch.setattr(ui, "UI_SESSION_SECRET", "test-geheimnis-nur-fuer-die-suite")
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Griff) as httpd:
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        monkeypatch.setattr(ui, "VIBEMIND_ANMELDUNG", va.Anmeldung({
            "VIBEMIND_ZUGANG_URL": f"http://127.0.0.1:{httpd.server_port}", "VIBEMIND_ZUGANG_ORGANISATION": MARKE,
            "VIBEMIND_ZUGANG_STUFE_SALES": "scharf"}, uhr=uhr))
        yield konto, uhr, wege
        httpd.shutdown()


# --- Ohne Datenbank: hinter den Wachen steht die Probe-App aus test_vibemind_wache ---------------

@pytest.fixture
def anfrage(zugang, monkeypatch):
    def nie(*_a, **_kw):
        raise AssertionError("Datenbankzugriff im Test")
    monkeypatch.setattr(server, "_q", nie)
    monkeypatch.setattr(server.pool, "connection", nie)
    monkeypatch.setattr(ui, "benutzer_fuer", lambda person: {"name": "erika", "rolle": rolle_fuer(person, "lesen")})
    client = TestClient(ui.HostWache(ui.AnmeldeWache(_probe)))
    return lambda methode, pfad: client.request(methode, pfad, headers=APP, follow_redirects=False)


def test_admin_oeffnet_aendert_und_wird_gesperrt(zugang, anfrage):
    konto, uhr, wege = zugang
    seite = anfrage("GET", "/freigaben")
    assert (seite.status_code, seite.json()["name"], seite.json()["rolle"]) == (200, "erika", "freigeben")
    assert wege == ["/v1/zugang", "/v1/organisationen"]
    assert anfrage("POST", "/aktion/freigeben").json()["rolle"] == "freigeben"
    assert wege == ["/v1/zugang", "/v1/organisationen"] * 2      # die Änderung hat selbst gefragt

    konto.gesperrt = True
    _hinweis(anfrage("POST", "/aktion/freigeben"), 403, "Zugang gesperrt")
    uhr.jetzt = START + va.LESEN_MERKEN_S
    _hinweis(anfrage("GET", "/freigaben"), 403, "Zugang gesperrt")


def test_ansehen_endet_auch_ohne_eine_aenderung(zugang, anfrage):
    konto, uhr, wege = zugang
    assert anfrage("GET", "/freigaben").status_code == 200
    konto.gesperrt = True
    uhr.jetzt = START + va.LESEN_MERKEN_S - 0.1
    assert anfrage("GET", "/freigaben").status_code == 200
    assert len(wege) == 2                                        # aus dem Gedächtnis, ohne neue Frage
    uhr.jetzt = START + va.LESEN_MERKEN_S
    _hinweis(anfrage("GET", "/freigaben"), 403, "Zugang gesperrt")


# --- Mit Datenbank: die ganze Oberfläche und echte Entwürfe --------------------------------------

@pytest.fixture
def db():
    if os.environ.get(SCHALTER) != "1":
        pytest.skip(f"braucht die Wegwerf-Postgres ({SCHALTER}=1 setzen nur die CI und scripts/testdb-wegwerf.ps1)")
    assert server.SCHEMA == "sales_test"
    with server.pool.connection() as conn:
        conn.execute(f"truncate {TABELLEN} cascade")
    yield
    with server.pool.connection() as conn:
        conn.execute(f"truncate {TABELLEN} cascade")


def test_admin_gibt_echten_entwurf_frei_und_wird_gesperrt(db, zugang):
    konto, uhr, _ = zugang
    _zeile("erika", "lesen", konto=KONTO)
    lead = server._q("insert into leads (name, phone, source) values ('Max Testperson', '+491701234567', 'whatsapp') "
                     "returning id")[0]["id"]
    erster, zweiter = [str(server._q(
        "insert into drafts (lead_id, channel, recipient, body, status) "
        "values (%s, 'whatsapp', '+491701234567', %s, 'pending') returning id", (lead, text))[0]["id"])
        for text in ("Hallo eins!", "Hallo zwei!")]
    client = TestClient(ui.app)

    def ansehen():
        return client.get("/freigaben", headers=APP, follow_redirects=False)

    def freigeben(entwurf, text):
        antwort = client.post("/aktion/freigeben", headers=APP, follow_redirects=False, data={
            "draft_id": entwurf, "csrf": ui.CSRF_TOKEN, "stand": ui._text_stand(text)})
        zeile = server._q("select status, approved_by from drafts where id = %s", (entwurf,))[0]
        return antwort, (zeile["status"], zeile["approved_by"])

    seite = ansehen()
    assert seite.status_code == 200 and "Hallo eins!" in seite.text and "Hallo zwei!" in seite.text
    antwort, stand = freigeben(erster, "Hallo eins!")
    assert (antwort.status_code, stand) == (303, ("approved", "erika"))

    konto.gesperrt = True
    antwort, stand = freigeben(zweiter, "Hallo zwei!")
    _hinweis(antwort, 403, "Zugang gesperrt")
    assert stand == ("pending", None)
    uhr.jetzt = START + va.LESEN_MERKEN_S
    _hinweis(ansehen(), 403, "Zugang gesperrt")
