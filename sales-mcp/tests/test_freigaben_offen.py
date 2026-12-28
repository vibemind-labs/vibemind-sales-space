"""Freigaben fuer die App: Seiten ohne Rahmen, eine Karte gezielt oeffnen, Liste als JSON.

Die meisten Tests laufen ohne Datenbank (`tabellen` ersetzt server._q). Die mit
`test_db_` brauchen das Schema sales_test wie die Nachbardateien."""
import os
import re
import time

os.environ["SALES_DB_SCHEMA"] = "sales_test"
os.environ.setdefault("SALES_DB_URL", "postgresql://x:y@127.0.0.1:1/x")

import pytest  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

import marketing_pult  # noqa: E402
import server  # noqa: E402
import ui  # noqa: E402

HOST = {"host": "127.0.0.1:8791"}
APP = {"user-agent": "Mozilla/5.0 Electron/33.3.1 VibeMind-Ohne-Rahmen"}
MENUE = '<nav class="seite">Menü</nav>'
RAHMENLOS = '<body class="ohne-rahmen">'


def _uuid(nr: int) -> str:
    return f"00000000-0000-4000-8000-{nr:012d}"


class Tabellen:
    """Ersetzt server._q: antwortet nach der Tabelle, die in der Abfrage steht."""

    def __init__(self):
        self.entwuerfe = []         # Zeilen wie aus drafts, mit "status"
        self.mails = []             # Vorschläge zum Aufräumen
        self.kaputt = {}            # Wort in der Abfrage -> Ausnahme

    def __call__(self, sql, params=()):
        for wort, fehler in self.kaputt.items():
            if wort in sql:
                raise fehler
        if "from drafts" in sql:
            if "d.id = %s" in sql or "where id = %s" in sql:
                return [z for z in self.entwuerfe if z["id"] == params[0]]
            status = re.search(r"status = '(\w+)'", sql)[1]
            return [z for z in self.entwuerfe if z["status"] == status]
        if "from postfach_mails where status = 'vorgeschlagen'" in sql:
            if "count(*)" in sql:
                return [{"n": len(self.mails), "seit": min((m["gesehen_am"] for m in self.mails), default=None)}]
            return self.mails
        return []


@pytest.fixture
def tabellen(monkeypatch):
    t = Tabellen()
    monkeypatch.setattr(server, "_q", t)
    monkeypatch.setattr(ui, "_seitenleiste", lambda abmelden: MENUE)
    monkeypatch.setattr(ui, "_laden_stil", lambda: "")
    monkeypatch.setattr(marketing_pult, "eingerichtet", lambda: False)
    monkeypatch.setenv("POST_BESITZER", "anna")
    return t


@pytest.fixture
def als(monkeypatch):
    """Meldet mit der eigenen Anmeldung an; liefert die Kopfzeilen."""
    def tun(name="anna", rolle="freigeben"):
        monkeypatch.setattr(ui, "UI_SESSION_SECRET", "test-geheimnis-nur-fuer-die-suite")
        monkeypatch.setattr(ui, "_benutzer_lesen",
                            lambda n: {"name": n, "rolle": rolle} if n == name else None)
        return {"cookie": f"{ui.SITZUNG_COOKIE}=" + ui._sitzung_bauen(name, time.time() + 3600)}
    return tun


def _get(pfad, *koepfe):
    alle = dict(HOST)
    for k in koepfe:
        alle.update(k)
    return TestClient(ui.app).get(pfad, headers=alle, follow_redirects=False)


def _post(pfad, daten, *koepfe):
    alle = dict(HOST)
    for k in koepfe:
        alle.update(k)
    return TestClient(ui.app).post(pfad, data={"csrf": ui.CSRF_TOKEN, **daten}, headers=alle,
                                   follow_redirects=False)


def entwurf(nr=1, status="pending", **mehr):
    return {"id": _uuid(nr), "status": status, "channel": "whatsapp", "recipient": "+490000000",
            "body": f"Geheimer Text {nr}", "body_html": None, "subject": None, "cc": None,
            "newsletter": None, "media_ref": None, "alter_h": 1.0, "lead_id": None, "thema": None,
            "postfach": None, "name": f"Testkontakt {nr}", "consent_status": "opt_in",
            "error": "Zeitlimit" if status == "failed" else None, "approved_by": "anna",
            "approved_at": None, "zu_alt": False, **mehr}


# --- Seiten ohne Rahmen ------------------------------------------------------

def _ohne_menue(antwort):
    assert RAHMENLOS in antwort.text
    assert "<nav class=\"seite\"" not in antwort.text and 'class="tabs"' not in antwort.text


def test_freigaben_ohne_rahmen(tabellen, als):
    ich = als()
    antwort = _get("/freigaben", ich, APP)
    assert antwort.status_code == 200
    _ohne_menue(antwort)
    assert "<h1>Freigaben</h1>" in antwort.text


def test_warnseite_und_fehlerseite_ohne_rahmen(tabellen, als):
    ich = als()
    tabellen.entwuerfe = [entwurf(1, "approved")]
    warnung = _post("/aktion/verwerfen", {"draft_id": _uuid(1)}, ich, APP)
    assert warnung.status_code == 409 and "Verwerfen bestätigen" in warnung.text
    _ohne_menue(warnung)
    fehler = _post("/aktion/freigeben", {"draft_id": "kaputt"}, ich, APP)
    assert fehler.status_code == 400
    _ohne_menue(fehler)


def test_fremder_host_ohne_rahmen(tabellen):
    antwort = _get("/freigaben", {"host": "fremd.example.test"}, APP)
    assert antwort.status_code == 421
    _ohne_menue(antwort)


def test_absage_an_die_app_ohne_rahmen():
    urteil = ui.Urteil("abgelehnt", None, 403, "Zugang gesperrt", "Text", "gesperrt")
    assert "</head><body><div" in ui._hinweis_seite(urteil).body.decode()
    marke = ui._OHNE_RAHMEN.set(True)
    try:
        assert RAHMENLOS in ui._hinweis_seite(urteil).body.decode()
    finally:
        ui._OHNE_RAHMEN.reset(marke)


@pytest.mark.parametrize("agent", [None, "Mozilla/5.0", "VibeMind-Ohne-Rahmen",
                                   "Mozilla/5.0 VibeMind-Ohne-Rahmen/2", "Mozilla/5.0 vibemind-ohne-rahmen"])
def test_ohne_die_marke_wie_vorher(tabellen, als, agent):
    antwort = _get("/freigaben", als(), {"user-agent": agent} if agent else {})
    assert "</head><body><div" in antwort.text and MENUE in antwort.text


def test_marke_gilt_nur_fuer_ihre_anfrage(tabellen, als):
    """Zwei Anfragen im selben Kontext: die zweite erbt nichts."""
    import asyncio
    ich = als()

    async def anfrage(koepfe):
        stuecke = []

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(nachricht):
            stuecke.append(nachricht.get("body", b""))
        await ui.app({"type": "http", "method": "GET", "path": "/freigaben", "raw_path": b"/freigaben",
                      "query_string": b"", "scheme": "http", "server": ("127.0.0.1", 8791),
                      "client": ("127.0.0.1", 1), "root_path": "", "http_version": "1.1",
                      "headers": [(k.encode(), v.encode()) for k, v in koepfe.items()]}, receive, send)
        return b"".join(stuecke).decode()

    async def beide():
        return await anfrage({**HOST, **ich, **APP}), await anfrage({**HOST, **ich})
    mit, ohne = asyncio.run(beide())
    assert RAHMENLOS in mit
    assert RAHMENLOS not in ohne and MENUE in ohne


def test_ohne_sitzung_nennt_die_marke_den_grund(tabellen, als):
    als()                                            # Anmeldung scharf, Anfrage ohne Cookie
    mit, ohne = _get("/freigaben", APP), _get("/freigaben")
    for antwort in (mit, ohne):
        assert (antwort.status_code, antwort.headers["location"]) == (303, "/login")
    assert mit.headers["x-vibemind-grund"] == "nicht-angemeldet"
    assert "x-vibemind-grund" not in ohne.headers
    mit, ohne = _post("/aktion/ablehnen", {}, APP), _post("/aktion/ablehnen", {})
    assert mit.status_code == ohne.status_code == 403
    assert mit.headers["x-vibemind-grund"] == "nicht-angemeldet"
    assert "x-vibemind-grund" not in ohne.headers


def test_marke_aendert_keine_rechte(tabellen, als):
    ich = als("ben", "kalender")
    antwort = _get("/freigaben", ich, APP)
    assert antwort.status_code == 403
    _ohne_menue(antwort)
    assert "x-vibemind-grund" not in antwort.headers
    assert _post("/aktion/freigeben", {}, als("ben", "lesen"), APP).status_code == 403
