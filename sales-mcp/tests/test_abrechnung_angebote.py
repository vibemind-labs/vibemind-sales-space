"""Reiter „Angebote“ am Kontakt, gelesen aus der Abrechnung (Pipeline Teil D, Aufgabe 10).

Der Client wird gegen eine Attrappe geprueft: ein ThreadingHTTPServer auf 127.0.0.1:0, der jede
Anfrage aufzeichnet. Die Oberflaeche wird mit ersetztem `abrechnung_client.angebote` geprueft.
Alle Werte sind erfunden.
"""
import http.server
import inspect
import itertools
import json
import os
import re
import socket
import threading

import pytest

os.environ["SALES_DB_SCHEMA"] = "sales_test"
import abrechnung_client  # noqa: E402
import server  # noqa: E402
import ui  # noqa: E402
import ui_angebote  # noqa: E402
import ui_wachen  # noqa: E402

from starlette.testclient import TestClient  # noqa: E402

HOST_OK = "127.0.0.1:8791"
SCHLUESSEL = "probe-schluessel-7Hq2xZ"
LEAD = "11111111-2222-3333-4444-555555555555"
AID = "a-0001"


@pytest.fixture(scope="session", autouse=True)
def schema_wache():
    assert server.SCHEMA == "sales_test"


# --- Attrappe der Abrechnung -----------------------------------------------------------------

class _Attrappe:
    def __init__(self):
        self.anfragen: list[dict] = []
        # (Status, Rumpf als Bytes, zusaetzliche Koepfe)
        self.antwort: tuple[int, bytes, dict] = (200, b'{"angebote": []}', {})
        attrappe = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def _bedienen(self):
                laenge = int(self.headers.get("Content-Length") or 0)
                rumpf = self.rfile.read(laenge) if laenge else b""
                attrappe.anfragen.append({"methode": self.command, "pfad": self.path,
                                          "koepfe": dict(self.headers.items()), "rumpf": rumpf})
                status, inhalt, koepfe = attrappe.antwort
                self.send_response(status)
                for name, wert in koepfe.items():
                    self.send_header(name, wert)
                self.send_header("Content-Length", str(len(inhalt)))
                self.end_headers()
                self.wfile.write(inhalt)

            do_GET = do_POST = _bedienen

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.faden = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.faden.start()

    def stoppen(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def attrappe():
    a = _Attrappe()
    yield a
    a.stoppen()


@pytest.fixture
def schluessel_datei(tmp_path, monkeypatch):
    pfad = tmp_path / "abrechnung-schluessel"
    pfad.write_text(SCHLUESSEL + "\n", encoding="ascii")
    monkeypatch.setenv("ABRECHNUNG_SCHLUESSEL_DATEI", str(pfad))
    return pfad


@pytest.fixture
def verbunden(attrappe, schluessel_datei, monkeypatch):
    monkeypatch.setenv("ABRECHNUNG_URL", attrappe.url)
    return attrappe


def _freier_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# --- Client --------------------------------------------------------------------------------

def test_client_nicht_eingerichtet(tmp_path, monkeypatch):
    monkeypatch.delenv("ABRECHNUNG_URL", raising=False)
    monkeypatch.delenv("ABRECHNUNG_SCHLUESSEL_DATEI", raising=False)
    assert abrechnung_client.eingerichtet() is False

    datei = tmp_path / "s"
    datei.write_text(SCHLUESSEL, encoding="ascii")
    monkeypatch.setenv("ABRECHNUNG_SCHLUESSEL_DATEI", str(datei))
    assert abrechnung_client.eingerichtet() is False            # keine URL

    monkeypatch.setenv("ABRECHNUNG_URL", "https://abrechnung.example.org:8176")
    assert abrechnung_client.eingerichtet() is True              # Gegenprobe

    monkeypatch.setenv("ABRECHNUNG_SCHLUESSEL_DATEI", str(tmp_path / "fehlt"))
    assert abrechnung_client.eingerichtet() is False            # keine Datei

    leer = tmp_path / "leer"
    leer.write_text("  \n", encoding="ascii")
    monkeypatch.setenv("ABRECHNUNG_SCHLUESSEL_DATEI", str(leer))
    assert abrechnung_client.eingerichtet() is False            # leere Datei

    unsichtbar = tmp_path / "unsichtbar"
    unsichtbar.write_bytes(b"abc def")
    monkeypatch.setenv("ABRECHNUNG_SCHLUESSEL_DATEI", str(unsichtbar))
    assert abrechnung_client.eingerichtet() is False            # Leerzeichen mitten im Wert

    monkeypatch.setenv("ABRECHNUNG_SCHLUESSEL_DATEI", str(datei))
    for url in ("http://example.org", "http://127.0.0.1", "http://localhost:8176",
                "ftp://127.0.0.1:8176", "https://", "https://a.example.org/pfad"):
        monkeypatch.setenv("ABRECHNUNG_URL", url)
        assert abrechnung_client.eingerichtet() is False, url
    monkeypatch.setenv("ABRECHNUNG_URL", "http://127.0.0.1:8176")
    assert abrechnung_client.eingerichtet() is True

    monkeypatch.setenv("ABRECHNUNG_URL", "http://example.org")
    with pytest.raises(abrechnung_client.AbrechnungFehler) as f:
        abrechnung_client.angebote(LEAD)
    assert f.value.art == "nicht_verbunden"
    with pytest.raises(abrechnung_client.AbrechnungFehler) as f:
        abrechnung_client.vertrag_unterschreiben(AID, LEAD, "mira", None)
    assert f.value.art == "nicht_verbunden"


def test_client_konstanten():
    assert abrechnung_client.ZEITLIMIT_S == 8
    assert abrechnung_client.VERTRAG_ZEITLIMIT_S == 20


def test_client_gegen_attrappe(verbunden):
    verbunden.antwort = (200, json.dumps({"angebote": [{"id": AID, "nummer": "AN-2026-0001"}]}).encode(), {})
    assert abrechnung_client.angebote(LEAD) == [{"id": AID, "nummer": "AN-2026-0001"}]
    (a,) = verbunden.anfragen
    assert (a["methode"], a["pfad"]) == ("GET", f"/v1/sales/kontakte/{LEAD}/angebote")
    assert a["koepfe"]["Authorization"] == f"Bearer {SCHLUESSEL}"

    verbunden.anfragen.clear()
    verbunden.antwort = (200, json.dumps({"vertrag": {"id": "v-1"}, "weitergabe": "erledigt"}).encode(), {})
    daten = {"rechnungsname": "Probe GmbH", "anschrift": "", "mail": "", "steuernummer": ""}
    antwort = abrechnung_client.vertrag_unterschreiben(AID, LEAD, "mira", daten)
    assert antwort["weitergabe"] == "erledigt"
    (a,) = verbunden.anfragen
    assert (a["methode"], a["pfad"]) == ("POST", f"/v1/sales/angebote/{AID}/vertrag")
    assert a["koepfe"]["Content-Type"] == "application/json"
    assert a["koepfe"]["Authorization"] == f"Bearer {SCHLUESSEL}"
    assert json.loads(a["rumpf"]) == {**daten, "kontakt_ref": LEAD, "wer": "mira"}

    verbunden.anfragen.clear()
    abrechnung_client.vertrag_unterschreiben(AID, LEAD, "mira", None)
    (a,) = verbunden.anfragen
    assert json.loads(a["rumpf"]) == {"kontakt_ref": LEAD, "wer": "mira"}


def test_client_pfadglieder_kodiert(verbunden):
    abrechnung_client.angebote("a/../b?c")
    assert verbunden.anfragen[0]["pfad"] == "/v1/sales/kontakte/a%2F..%2Fb%3Fc/angebote"


def _fehler_von(aufruf) -> abrechnung_client.AbrechnungFehler:
    with pytest.raises(abrechnung_client.AbrechnungFehler) as f:
        aufruf()
    fehler = f.value
    for text in (str(fehler), repr(fehler), repr(fehler.__cause__), repr(fehler.__context__), fehler.grund):
        assert SCHLUESSEL not in text
    return fehler


def test_client_fehlerbilder(verbunden, monkeypatch):
    holen = lambda: abrechnung_client.angebote(LEAD)  # noqa: E731

    verbunden.antwort = (401, b'{"fehler": "Nicht angemeldet."}', {})
    f = _fehler_von(holen)
    assert (f.art, f.status) == ("nicht_verbunden", 401)

    verbunden.antwort = (403, b'{"fehler": "Nicht erlaubt."}', {})
    assert _fehler_von(holen).art == "nicht_verbunden"

    grund = "Für den Vertrag fehlt der Rechnungsname."
    verbunden.antwort = (422, json.dumps({"fehler": grund}).encode(), {})
    f = _fehler_von(lambda: abrechnung_client.vertrag_unterschreiben(AID, LEAD, "mira", None))
    assert (f.art, f.status, f.grund) == ("abgelehnt", 422, grund)

    for status in (404, 409):
        verbunden.antwort = (status, b'{"fehler": "x"}', {})
        assert _fehler_von(holen).art == "abgelehnt"

    verbunden.antwort = (503, b'{"fehler": "weg"}', {})
    f = _fehler_von(holen)
    assert (f.art, f.status) == ("nicht_erreichbar", 503)

    verbunden.antwort = (500, b"kaputt", {})
    f = _fehler_von(holen)
    assert (f.art, f.status, f.grund) == ("unbekannt", 500, "")

    verbunden.antwort = (200, b"<html>Anmeldung</html>", {})
    assert _fehler_von(holen).art == "unbekannt"

    verbunden.antwort = (200, b'{"angebote": "keine Liste"}', {})
    assert _fehler_von(holen).art == "unbekannt"

    monkeypatch.setenv("ABRECHNUNG_URL", f"http://127.0.0.1:{_freier_port()}")
    f = _fehler_von(holen)
    assert (f.art, f.status) == ("nicht_erreichbar", None)


def test_client_zeitlimit(verbunden, monkeypatch):
    monkeypatch.setattr(abrechnung_client, "ZEITLIMIT_S", 0.3)
    halt = threading.Event()

    class Langsam(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            halt.wait(5)

        def log_message(self, *args):
            pass

    langsam = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Langsam)
    threading.Thread(target=langsam.serve_forever, daemon=True).start()
    try:
        monkeypatch.setenv("ABRECHNUNG_URL", f"http://127.0.0.1:{langsam.server_address[1]}")
        assert _fehler_von(lambda: abrechnung_client.angebote(LEAD)).art == "nicht_erreichbar"
    finally:
        halt.set()
        langsam.shutdown()
        langsam.server_close()


def test_client_folgt_keiner_umleitung(verbunden):
    """Die Abrechnung leitet nie um (Review Aufgabe 10, M1). Jede 30x ist `unbekannt`, und das
    zweite Ziel bekommt gar keine Anfrage: weder den Schluessel noch einen still zum GET
    gewordenen POST."""
    zweite = _Attrappe()
    try:
        for status in (301, 302, 303, 307, 308):
            verbunden.anfragen.clear()
            verbunden.antwort = (status, b"", {"Location": f"{zweite.url}/woanders"})
            f = _fehler_von(lambda: abrechnung_client.angebote(LEAD))
            assert (f.art, f.status) == ("unbekannt", status)
            assert verbunden.anfragen[0]["koepfe"]["Authorization"] == f"Bearer {SCHLUESSEL}"
            f = _fehler_von(lambda: abrechnung_client.vertrag_unterschreiben(AID, LEAD, "mira", None))
            assert (f.art, f.status) == ("unbekannt", status)
        assert zweite.anfragen == []
    finally:
        zweite.stoppen()


def test_client_schliesst_die_fehlerantwort(verbunden, monkeypatch):
    """Review M2: die gelesene Fehlerantwort wird geschlossen."""
    gesehen = []
    original = abrechnung_client._http_fehler

    def beobachten(e):
        gesehen.append(e)
        return original(e)
    monkeypatch.setattr(abrechnung_client, "_http_fehler", beobachten)
    verbunden.antwort = (404, b'{"fehler": "x"}', {})
    _fehler_von(lambda: abrechnung_client.angebote(LEAD))
    (e,) = gesehen
    assert e.fp is None or e.fp.closed


# --- Oberflaeche ---------------------------------------------------------------------------

@pytest.fixture
def leer():
    with server.pool.connection() as conn:
        conn.execute("truncate sales_test.activities, sales_test.drafts, "
                     "sales_test.termin_akten, sales_test.leads cascade")
    yield


def _anmelden(monkeypatch, rolle="freigeben"):
    """Ein angemeldeter Mensch - Muster aus test_akteur.py::mensch."""
    monkeypatch.setattr(ui, "UI_SESSION_SECRET", "test-geheimnis-nur-fuer-die-suite")
    ui.ANMELDE_BREMSE.update({"fehler": 0, "gesperrt_bis": 0.0})
    with server.pool.connection() as conn:
        conn.execute("truncate sales_test.benutzer cascade")
    server._q("insert into benutzer (name, rolle, passwort_hash, aktiv) values (%s,%s,%s,true)",
              ("mira", rolle, ui._passwort_hashen("korrekt-pferd-9")))
    c = TestClient(ui.app, headers={"host": HOST_OK})
    r = c.post("/login", data={"name": "mira", "passwort": "korrekt-pferd-9",
                               "csrf": ui.CSRF_TOKEN}, follow_redirects=False)
    assert r.status_code == 303
    return c


@pytest.fixture
def mensch(monkeypatch, leer):
    c = _anmelden(monkeypatch)
    yield c
    ui.ANMELDE_BREMSE.update({"fehler": 0, "gesperrt_bis": 0.0})


@pytest.fixture
def eingerichtet(monkeypatch):
    monkeypatch.setattr(abrechnung_client, "eingerichtet", lambda: True)


_NUMMERN = itertools.count(770)


def _lead(name="Probe Kontakt", status=None):
    telefon = f"+4915100000{next(_NUMMERN)}"
    lid = str(server._q("insert into leads (name, phone, source) values (%s, %s, 'whatsapp') "
                        "returning id", (name, telefon))[0]["id"])
    if status:
        server._q("update leads set status = %s where id = %s returning id", (status, lid))
    return lid


def _angebot(**k) -> dict:
    a = {"id": "a-1", "nummer": "AN-2026-0001", "stand": "gesendet", "anzeige_stand": "gesendet",
         "summe_cent": 123456, "gueltig_bis": "2026-12-31", "gesendet_am": "2026-12-01T09:00:00+00:00",
         "projekt_ref": "probe-projekt", "vertrag": None, "unterschreibbar": False, "vorschlag": None}
    a.update(k)
    return a


VORSCHLAG = {"kunde_steht_fest": False, "rechnungsname": "Probe GmbH", "anschrift": "Probeweg 1",
             "steuernummer": ""}


def _drei() -> list[dict]:
    return [
        _angebot(),
        _angebot(id="a-2", nummer="AN-2026-0002", stand="angenommen", anzeige_stand="angenommen",
                 summe_cent=50000, unterschreibbar=True, vorschlag=VORSCHLAG),
        _angebot(id="a-3", nummer="AN-2026-0003", stand="angenommen", anzeige_stand="angenommen",
                 summe_cent=70000, projekt_ref=None,
                 vertrag={"id": "v-3", "unterschrieben_am": "2026-12-05T10:30:00+00:00",
                          "weitergabe": "offen"}),
    ]


def _liefern(monkeypatch, angebote=None, fehler=None):
    gefragt = []

    def ersatz(lead_id):
        gefragt.append(lead_id)
        if fehler is not None:
            raise fehler
        return angebote or []
    monkeypatch.setattr(abrechnung_client, "angebote", ersatz)
    return gefragt


def _seite(client, lead, reiter="angebote"):
    r = client.get(f"/kontakte/{lead}?reiter={reiter}")
    assert r.status_code == 200
    return r.text


def test_reiter_angebote_nur_wenn_eingerichtet(mensch, monkeypatch):
    monkeypatch.delenv("ABRECHNUNG_URL", raising=False)
    monkeypatch.delenv("ABRECHNUNG_SCHLUESSEL_DATEI", raising=False)
    gefragt = _liefern(monkeypatch, _drei())
    lead = _lead()
    assert "reiter=angebote" not in _seite(mensch, lead, "ueberblick")
    # Ein gebastelter Link auf den Reiter zeigt den Ueberblick und fragt die Abrechnung nicht.
    assert "AN-2026-0001" not in _seite(mensch, lead)
    assert gefragt == []

    monkeypatch.setattr(abrechnung_client, "eingerichtet", lambda: True)
    h = _seite(mensch, lead, "ueberblick")
    assert f'href="/kontakte/{lead}?reiter=angebote"' in h
    assert gefragt == []                     # andere Reiter fragen die Abrechnung nicht
    assert ("angebote", "Angebote") in ui.KONTAKT_REITER
    namen = [k for k, _ in ui.KONTAKT_REITER]
    assert namen.index("angebote") == namen.index("vertraege") + 1


def _formulare(h: str, aktion: str) -> list[str]:
    return re.findall(rf'<form[^>]*action="{re.escape(aktion)}"[^>]*>.*?</form>', h, re.S)


def test_reiter_angebote_zeigt_liste(mensch, eingerichtet, monkeypatch):
    lead = _lead()
    gefragt = _liefern(monkeypatch, _drei())
    h = _seite(mensch, lead)
    assert gefragt == [lead]
    for nummer in ("AN-2026-0001", "AN-2026-0002", "AN-2026-0003"):
        assert nummer in h
    assert "1.234,56 €" in h
    assert "gültig bis 31.12.2026" in h
    assert "Gesendet" in h and "Angenommen" in h
    assert h.count(">Vertrag unterschrieben</button>") == 1
    (form,) = _formulare(h, "/kontakte/angebote/vertrag")
    assert 'method="post"' in form
    assert f'<input type="hidden" name="csrf" value="{ui.CSRF_TOKEN}">' in form
    assert f'<input type="hidden" name="lead_id" value="{lead}">' in form
    assert '<input type="hidden" name="angebot_id" value="a-2">' in form
    assert "Vertrag seit 05.12.2026" in h
    assert "Weitergabe an Aufträge offen" in h
    assert "probe-projekt" in h
    assert "<script" not in h.lower()

    _liefern(monkeypatch, _drei() + [_angebot(
        id="a-4", nummer="AN-2026-0004", stand="angenommen", anzeige_stand="angenommen",
        vertrag={"id": "v-4", "unterschrieben_am": "2026-12-06T08:00:00+00:00", "weitergabe": "abgelehnt"})])
    h = _seite(mensch, lead)
    assert "Weitergabe abgelehnt – bitte von Hand klären" in h


def test_reiter_angebote_gewonnen_knopf(mensch, eingerichtet, monkeypatch):
    _liefern(monkeypatch, _drei())
    lead = _lead()
    h = _seite(mensch, lead)
    (form,) = _formulare(h, "/kontakte/angebote/gewonnen")
    assert ">Kontakt auf gewonnen setzen</button>" in form
    assert f'<input type="hidden" name="csrf" value="{ui.CSRF_TOKEN}">' in form
    assert f'<input type="hidden" name="lead_id" value="{lead}">' in form
    assert '<input type="hidden" name="angebot_id" value="a-3">' in form

    # N1: steht der Kontakt schon auf won, fehlt aber die Aktivitaet zum Vertrag, gibt es den
    # Knopf weiter, mit eigenem Text.
    gewonnen = _lead(name="Schon Gewonnen", status="won")
    h = _seite(mensch, gewonnen)
    assert "Kontakt auf gewonnen setzen" not in h
    (form,) = _formulare(h, "/kontakte/angebote/gewonnen")
    assert ">Vertrag am Kontakt nachtragen</button>" in form
    assert '<input type="hidden" name="angebot_id" value="a-3">' in form


def test_reiter_angebote_leer(mensch, eingerichtet, monkeypatch):
    _liefern(monkeypatch, [])
    assert "Zu diesem Kontakt gibt es in der Abrechnung noch kein Angebot." in _seite(mensch, _lead())


def test_reiter_angebote_abrechnung_weg(mensch, eingerichtet, monkeypatch):
    _liefern(monkeypatch, fehler=abrechnung_client.AbrechnungFehler("nicht_erreichbar"))
    lead = _lead(name="Kopf Kartenprobe")
    h = _seite(mensch, lead)
    assert "Die Abrechnung ist gerade nicht erreichbar." in h
    assert "Kopf Kartenprobe</h1>" in h
    assert 'aria-label="Bereiche"' in h

    _liefern(monkeypatch, fehler=abrechnung_client.AbrechnungFehler("nicht_verbunden", 401))
    assert "Die Abrechnung ist nicht verbunden." in _seite(mensch, lead)
    _liefern(monkeypatch, fehler=abrechnung_client.AbrechnungFehler("unbekannt", 500))
    assert "Die Abrechnung hat unerwartet geantwortet." in _seite(mensch, lead)


def test_reiter_angebote_fremdtext_escaped(mensch, eingerichtet, monkeypatch):
    _liefern(monkeypatch, [_angebot(nummer="<b>x</b>", projekt_ref="<i>p</i>",
                                    anzeige_stand="<u>s</u>", gueltig_bis="<s>")])
    h = _seite(mensch, _lead())
    assert "&lt;b&gt;x&lt;/b&gt;" in h
    assert "<b>x</b>" not in h
    assert "<i>p</i>" not in h and "<u>s</u>" not in h and "<s>" not in h


def test_reiter_angebote_datum_extremwert(mensch, eingerichtet, monkeypatch):
    """Review M4: ein Zeitpunkt, den `astimezone` nicht darstellen kann, wird leer, kein 500."""
    _liefern(monkeypatch, [_angebot(vertrag={"id": "v-9", "unterschrieben_am": "0001-01-01T00:00:00+14:00",
                                             "weitergabe": "erledigt"})])
    h = _seite(mensch, _lead())
    assert "Vertrag unterschrieben" in h
    assert ui_angebote._datum("9999-12-31T23:59:59-14:00") == ""


def test_lesen_sieht_keinen_knopf(monkeypatch, leer, eingerichtet):
    c = _anmelden(monkeypatch, rolle="lesen")
    _liefern(monkeypatch, _drei())
    h = _seite(c, _lead())
    assert "AN-2026-0002" in h
    assert "Vertrag unterschrieben</button>" not in h
    assert "Kontakt auf gewonnen setzen" not in h
    assert _formulare(h, "/kontakte/angebote/vertrag") == []


def test_wachen_nur_in_ui_wachen():
    # Seit dem Selbstlauf der Werkbank (10.12.2026) ist ui_angebote der einzige Nutzer der Wachen.
    quelle = inspect.getsource(ui_angebote)
    for name in ("anmeldung_aktiv", "gleiche_herkunft", "_herkunft", "eigene_herkuenfte"):
        assert f"def {name}(" not in quelle, name
        assert callable(getattr(ui_wachen, name))
    assert "ui_wachen.gleiche_herkunft(request)" in quelle
    assert "ui_wachen.anmeldung_aktiv(request)" in quelle
    assert "ui_wachen.binden(ui)" in quelle


class _Anfrage:
    def __init__(self, koepfe, schema="http"):
        self.headers = koepfe
        self.url = type("U", (), {"scheme": schema})()
        self.scope = {}


def test_wachen_gleiche_herkunft(monkeypatch):
    monkeypatch.setattr(ui, "UI_BASIS_URL", f"http://127.0.0.1:{ui.PORT}")
    eigen = {"host": HOST_OK}
    assert ui_wachen.gleiche_herkunft(_Anfrage(eigen)) is True
    assert ui_wachen.gleiche_herkunft(_Anfrage({**eigen, "origin": f"http://{HOST_OK}"})) is True
    assert ui_wachen.gleiche_herkunft(_Anfrage({**eigen, "origin": "http://fremd.example.org"})) is False
    assert ui_wachen.gleiche_herkunft(_Anfrage({**eigen, "sec-fetch-site": "cross-site"})) is False
    assert ui_wachen.gleiche_herkunft(_Anfrage({**eigen, "origin": "null"})) is False
    assert ui_wachen.gleiche_herkunft(
        _Anfrage({**eigen, "origin": "null", "sec-fetch-site": "same-origin"})) is True


def test_wachen_anmeldung_aktiv(monkeypatch):
    anfrage = _Anfrage({})
    anfrage.scope = {"benutzer_name": "mira"}
    monkeypatch.setattr(ui, "UI_SESSION_SECRET", "")
    assert ui_wachen.anmeldung_aktiv(anfrage) is False
    monkeypatch.setattr(ui, "UI_SESSION_SECRET", "test-geheimnis-nur-fuer-die-suite")
    assert ui_wachen.anmeldung_aktiv(anfrage) is True
    anfrage.scope = {}
    assert ui_wachen.anmeldung_aktiv(anfrage) is False


def test_verlauf_name_vertrag_unterschrieben():
    assert ui.VERLAUF_NAMEN["vertrag_unterschrieben"] == "&#10003; Vertrag unterschrieben"

