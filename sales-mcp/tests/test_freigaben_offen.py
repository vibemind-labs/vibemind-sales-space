"""Freigaben fuer die App: Seiten ohne Rahmen, eine Karte gezielt oeffnen, Liste als JSON.

Die meisten Tests laufen ohne Datenbank (`tabellen` ersetzt server._q). Die mit
`test_db_` brauchen das Schema sales_test wie die Nachbardateien."""
import asyncio
import json
import os
import re
import threading
import time
from datetime import datetime, timedelta, timezone

os.environ["SALES_DB_SCHEMA"] = "sales_test"
os.environ.setdefault("SALES_DB_URL", "postgresql://x:y@127.0.0.1:1/x")

import psycopg  # noqa: E402
import pytest  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

import bewerbung_pult  # noqa: E402
import freigabe_eingang as fe  # noqa: E402
import marketing_pult  # noqa: E402
import server  # noqa: E402
import ui  # noqa: E402
import ui_freigabe_bewerbung  # noqa: E402
import ui_freigabe_newsletter  # noqa: E402
import ui_freigabe_offen  # noqa: E402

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
        self.eingang = []           # Zeilen aus freigabe_eintraege
        self.kaputt = {}            # Wort in der Abfrage -> Ausnahme
        self.abfragen = []          # (SQL, Werte), wie sie kamen

    @staticmethod
    def _neueste(zeilen, zeit, hoechstens):
        """Wie `order by … desc limit` mit `count(*) over ()`: die Zählung sieht alle Zeilen."""
        folge = sorted(zeilen, key=lambda z: (z[zeit], str(z["id"])), reverse=True)
        return [{**z, "gesamt": len(folge)} for z in folge[:hoechstens]]

    def __call__(self, sql, params=()):
        self.abfragen.append((sql, params))
        for wort, fehler in self.kaputt.items():
            if wort in sql:
                raise fehler
        if "from drafts" in sql:
            if "d.id = %s" in sql or "where id = %s" in sql:
                return [z for z in self.entwuerfe if z["id"] == params[0]]
            if "d.status = any(%s)" in sql:
                treffer = [z for z in self.entwuerfe if z["status"] in params[0]]
                return (self._neueste(treffer, "created_at", params[1]) if "count(*) over ()" in sql
                        else treffer[:params[1]])
            status = re.search(r"status = '(\w+)'", sql)[1]
            return [z for z in self.entwuerfe if z["status"] == status][:params[0] if params else None]
        if "from postfach_mails where status = 'vorgeschlagen'" in sql:
            if "count(*)" in sql:
                return [{"n": len(self.mails), "seit": min((m["gesehen_am"] for m in self.mails), default=None)}]
            return self.mails
        if sql.startswith("select * from freigabe_eintraege where status = 'offen'"):
            return self.eingang
        if "from freigabe_eintraege where status = 'offen' and art = any(%s)" in sql:
            return self._neueste([z for z in self.eingang if z["art"] in params[0]], "erstellt_am", params[1])
        return []


class Pulte:
    """Ersetzt die beiden Pult-Clients: Marketing-API und Bewerbungs-Zentrale."""

    def __init__(self):
        self.marketing = []
        self.bewerbungen = []
        self.fehler = {}            # "marketing" / "bewerbungen" -> Ausnahme
        self.zeitlimits = []

    def anfrage_marketing(self, methode, pfad, daten=None, roh=False, zeitlimit=None):
        return self._antwort("marketing", "freigaben", pfad, "status=eingereicht", self.marketing, zeitlimit)

    def anfrage_bewerbung(self, methode, pfad, daten=None, roh=False, zeitlimit=None):
        return self._antwort("bewerbungen", "bewerbungen", pfad, "status=offen", self.bewerbungen, zeitlimit)

    def _antwort(self, wer, feld, pfad, offen, liste, zeitlimit):
        self.zeitlimits.append(zeitlimit)
        if wer in self.fehler:
            raise self.fehler[wer]
        return liste if isinstance(liste, dict) else {feld: liste if offen in pfad else []}


@pytest.fixture
def tabellen(monkeypatch):
    t = Tabellen()
    monkeypatch.setattr(server, "_q", t)
    monkeypatch.setattr(ui, "_seitenleiste", lambda abmelden: MENUE)
    monkeypatch.setattr(ui, "_laden_stil", lambda: "")
    monkeypatch.setattr(marketing_pult, "eingerichtet", lambda: False)
    monkeypatch.setattr(bewerbung_pult, "eingerichtet", lambda: False)
    monkeypatch.setenv("POST_BESITZER", "anna")
    return t


@pytest.fixture
def pulte(monkeypatch, tabellen):
    p = Pulte()
    monkeypatch.setattr(marketing_pult, "anfrage", p.anfrage_marketing)
    monkeypatch.setattr(marketing_pult, "eingerichtet", lambda: True)
    monkeypatch.setattr(bewerbung_pult, "anfrage", p.anfrage_bewerbung)
    monkeypatch.setattr(bewerbung_pult, "eingerichtet", lambda: True)
    for modul in (ui_freigabe_newsletter, ui_freigabe_bewerbung):
        modul._cache_leeren()
    yield p
    for modul in (ui_freigabe_newsletter, ui_freigabe_bewerbung):
        modul._cache_leeren()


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
            "approved_at": None, "zu_alt": False, "created_at": datetime(2026, 12, 28, tzinfo=timezone.utc), **mehr}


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


def _wege(antwort):
    """Wohin die Verweise einer Seite führen."""
    return re.findall(r'<a [^>]*href="([^"]*)"', antwort.text)


@pytest.mark.parametrize("mehr, ziel", [
    ({}, "/freigaben?tab=nachrichten&amp;art=whatsapp"),
    ({"channel": "linkedin", "recipient": "eigenes-profil"}, "/freigaben?tab=marketing&amp;art=linkedin")])
def test_abbrechen_bleibt_ohne_rahmen_in_den_freigaben(tabellen, als, mehr, ziel):
    """`/` spränge in der App aus dem Blatt heraus."""
    ich = als()
    tabellen.entwuerfe = [entwurf(1, "approved", **mehr)]
    ohne = _post("/aktion/verwerfen", {"draft_id": _uuid(1)}, ich, APP)
    mit = _post("/aktion/verwerfen", {"draft_id": _uuid(1)}, ich)
    assert ohne.status_code == mit.status_code == 409
    assert f'<a href="{ziel}">Abbrechen, nichts tun</a>' in ohne.text and _wege(ohne) == [ziel]
    assert '<a href="/">Abbrechen, nichts tun</a>' in mit.text


@pytest.mark.parametrize("pfad, daten, status", [
    ("/aktion/freigeben", {"draft_id": "kaputt"}, 400),
    ("/aktion/freigeben", {"draft_id": _uuid(1)}, 409),              # steht nicht auf pending
    ("/aktion/ablehnen", {"draft_id": _uuid(1)}, 409),
    ("/aktion/verwerfen", {"draft_id": _uuid(7)}, 404),
    ("/aktion/verwerfen", {"draft_id": _uuid(2)}, 409),              # offen: Ablehnen ist der Weg
    ("/aktion/verwerfen", {"draft_id": _uuid(3)}, 409),              # vielleicht schon zugestellt
    ("/aktion/eingang-label", {"csrf": "falsch"}, 403),
    ("/freigaben/post-anweisung", {"csrf": "falsch"}, 403),
    ("/freigaben/agent-schritt", {"csrf": "falsch"}, 403),
    ("/posteingang/aufraeumen", {"entscheidung": "anders"}, 422)])
def test_fehlerseiten_fuehren_in_die_freigaben_zurueck(tabellen, als, pfad, daten, status):
    tabellen.entwuerfe = [entwurf(1, "approved"), entwurf(2),
                          entwurf(3, "failed", error=server._CLAIM_MARKE_PRAEFIX + "x")]
    antwort = _post(pfad, daten, als(), APP)
    assert antwort.status_code == status
    _ohne_menue(antwort)
    assert _wege(antwort) == ["/freigaben"]


def test_fremder_host_ohne_rahmen(tabellen):
    antwort = _get("/freigaben", {"host": "fremd.example.test"}, APP)
    assert antwort.status_code == 421
    _ohne_menue(antwort)


SEITE = "x-vibemind-seite"


def test_eigene_seiten_tragen_den_kopf(tabellen, als):
    """Daran erkennt die App vor dem Laden, dass die Seite von Sales stammt und nicht von einem Proxy."""
    ich = als()
    tabellen.entwuerfe = [entwurf(1, "approved")]
    aufrufe = [lambda *k: _get("/freigaben", ich, *k),
               lambda *k: _get("/login", *k),
               lambda *k: _post("/aktion/verwerfen", {"draft_id": _uuid(1)}, ich, *k),
               lambda *k: _post("/aktion/freigeben", {"draft_id": "kaputt"}, ich, *k),
               lambda *k: _post("/aktion/freigeben", {}, *k),
               lambda *k: _get("/freigaben", {"host": "fremd.example.test"}, *k)]
    for aufruf, status in zip(aufrufe, (200, 200, 409, 400, 403, 421), strict=True):
        ohne, mit = aufruf(APP), aufruf()
        assert ohne.status_code == mit.status_code == status
        assert ohne.headers[SEITE] == "ohne-rahmen" and RAHMENLOS in ohne.text
        assert SEITE not in mit.headers and RAHMENLOS not in mit.text


@pytest.mark.parametrize("fehler, status, text", [
    (marketing_pult.PultFehler("nicht_erreichbar", "Zeitlimit"), 504, "Ergebnis unklar"),
    (marketing_pult.PultFehler("nicht_verbunden", "x"), 503, "Marketing nicht verbunden")])
def test_entscheidung_mit_5xx_traegt_den_kopf(pulte, als, fehler, status, text):
    pulte.fehler = {"marketing": fehler}
    antwort = _post(f"/freigaben/newsletter/{_uuid(1)}/freigeben", {"fassung": "1", "bestaetigt": "ja"}, als(), APP)
    assert antwort.status_code == status and text in antwort.text
    assert antwort.headers[SEITE] == "ohne-rahmen"


def test_datenbank_weg_traegt_den_kopf(tabellen, als):
    ich = als()
    tabellen.kaputt = {"from drafts": psycopg.OperationalError("x")}
    antwort = _get("/freigaben", ich, APP)
    assert (antwort.status_code, antwort.headers[SEITE]) == (503, "ohne-rahmen")


def test_was_keine_eigene_seite_ist_traegt_den_kopf_nicht(tabellen, als, monkeypatch):
    ich = als()
    umleitung = _get("/freigaben", APP)
    fehlt = _get("/gibt-es-nicht", ich, APP)
    assert (umleitung.status_code, fehlt.status_code) == (303, 404)
    monkeypatch.setattr(ui, "_entwuerfe_offen", lambda: 1 / 0)
    kaputt = TestClient(ui.app, raise_server_exceptions=False).get("/freigaben", headers={**HOST, **ich, **APP})
    assert kaputt.status_code == 500
    for antwort in (umleitung, fehlt, kaputt, _get("/freigaben/offen.json", ich, APP),
                    _get("/kalender?rahmen=ohne", ich)):        # der Kalender hat seinen eigenen Weg
        assert SEITE not in antwort.headers


def test_absage_an_die_app_ohne_rahmen():
    urteil = ui.Urteil("abgelehnt", None, 403, "Zugang gesperrt", "Text", "gesperrt")
    voll = ui._hinweis_seite(urteil).body.decode()
    assert SEITE not in ui._hinweis_seite(urteil).headers
    assert "</head><body><div" in voll and '<a href="/">Erneut versuchen</a>' in voll
    marke = ui._OHNE_RAHMEN.set(True)
    try:
        ohne = ui._hinweis_seite(urteil).body.decode()
        assert RAHMENLOS in ohne and '<a href="/freigaben">Erneut versuchen</a>' in ohne
        assert ui._hinweis_seite(urteil).headers[SEITE] == "ohne-rahmen"
    finally:
        ui._OHNE_RAHMEN.reset(marke)


@pytest.mark.parametrize("agent", [None, "Mozilla/5.0", "VibeMind-Ohne-Rahmen",
                                   "Mozilla/5.0 VibeMind-Ohne-Rahmen/2", "Mozilla/5.0 vibemind-ohne-rahmen"])
def test_ohne_die_marke_wie_vorher(tabellen, als, agent):
    antwort = _get("/freigaben", als(), {"user-agent": agent} if agent else {})
    assert "</head><body><div" in antwort.text and MENUE in antwort.text


async def _direkt(pfad, koepfe):
    """Ein GET ohne TestClient: mehrere laufen so im selben Event-Loop, wie im Betrieb."""
    stuecke = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(nachricht):
        stuecke.append(nachricht.get("body", b""))
    await ui.app({"type": "http", "method": "GET", "path": pfad, "raw_path": pfad.encode(),
                  "query_string": b"", "scheme": "http", "server": ("127.0.0.1", 8791),
                  "client": ("127.0.0.1", 1), "root_path": "", "http_version": "1.1",
                  "headers": [(k.encode(), v.encode()) for k, v in {**HOST, **koepfe}.items()]}, receive, send)
    return b"".join(stuecke).decode()


def test_marke_gilt_nur_fuer_ihre_anfrage(tabellen, als):
    """Zwei Anfragen im selben Kontext: die zweite erbt nichts."""
    ich = als()

    async def beide():
        return await _direkt("/freigaben", {**ich, **APP}), await _direkt("/freigaben", ich)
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


def inhalt(nr=1, **mehr):
    return {"id": _uuid(nr), "mandant": "m", "mandant_name": "Testmarke", "art": "newsletter",
            "titel": f"Rundbrief {nr}", "betreff": "", "status": "eingereicht", "eingereichte_fassung": 1,
            "eingereicht_am": "2026-12-27T08:00:00Z", "eingereicht_von": "agent", "rueckmeldungen": [],
            "export": {}, **mehr}


def bewerbung(nr=1, **mehr):
    return {"application_id": f"bw-{nr}", "firma": f"Testfirma {nr}", "rolle": "Rolle", "fassung": 1,
            "bindung": "sha256:" + "ab" * 32, "score": 4.2, "kanal": "email", "pruefhinweise": [],
            "anschreiben": "Geheimes Anschreiben", "seit": "2026-12-26T08:00:00+00:00", **mehr}


def eintrag(nr=1, art="kursfreigabe", herkunft="werkstatt", **mehr):
    return {"id": _uuid(900 + nr), "kennung": "fg-" + "abcdefghi" + "abcdefgh"[nr], "herkunft": herkunft,
            "art": art, "quelle_ref": f"q{nr}", "titel": f"Eintrag {nr}", "link": None, "details": {},
            "vermerk": None, "rowboat_stand": "ungesichtet", "status": "offen",
            "erstellt_am": datetime(2026, 12, 25, 8, nr, tzinfo=timezone.utc), **mehr}


# --- Eine Karte gezielt oeffnen (auf=) ---------------------------------------

ERLEDIGT = "Diese Freigabe ist schon erledigt."
WHATSAPP = "/freigaben?tab=nachrichten&art=whatsapp"


def _karten(antwort):
    """{id: aufgeklappt} der aufklappbaren Karten mit Kennung."""
    return {kennung: bool(offen) for kennung, offen in
            re.findall(r'<details class="karte" id="([^"]+)"( open)?>', antwort.text)}


def test_auf_klappt_genau_diese_karte_auf(tabellen, als):
    tabellen.entwuerfe = [entwurf(1), entwurf(2), entwurf(3, "failed")]
    antwort = _get(f"{WHATSAPP}&auf=entwurf-{_uuid(2)}", als())
    assert _karten(antwort) == {f"entwurf-{_uuid(1)}": False, f"entwurf-{_uuid(2)}": True}
    assert f'<div class="karte" id="entwurf-{_uuid(3)}">' in antwort.text
    assert ERLEDIGT not in antwort.text


def test_ohne_auf_bleiben_die_karten_zu(tabellen, als):
    tabellen.entwuerfe = [entwurf(1), entwurf(2)]
    antwort = _get(WHATSAPP, als())
    assert set(_karten(antwort).values()) == {False}
    assert ERLEDIGT not in antwort.text


def test_auf_einer_gescheiterten_ist_nicht_erledigt(tabellen, als):
    tabellen.entwuerfe = [entwurf(3, "failed")]
    assert ERLEDIGT not in _get(f"{WHATSAPP}&auf=entwurf-{_uuid(3)}", als()).text


@pytest.mark.parametrize("bestand", [[], [entwurf(1, "approved")], [entwurf(2)]])
def test_auf_ohne_karte_sagt_erledigt(tabellen, als, bestand):
    """Auch eine freigegebene, die nur noch auf den Versand wartet, ist entschieden."""
    tabellen.entwuerfe = bestand
    antwort = _get(f"{WHATSAPP}&auf=entwurf-{_uuid(1)}", als())
    assert antwort.text.count(ERLEDIGT) == 1
    assert True not in _karten(antwort).values()


def test_auf_im_falschen_reiter_ist_nicht_erledigt(tabellen, als):
    tabellen.entwuerfe = [entwurf(1)]
    assert ERLEDIGT not in _get(f"/freigaben?tab=technik&auf=entwurf-{_uuid(1)}", als()).text


@pytest.mark.parametrize("auf", ["", "entwurf 1", "x" * 81, "%3Cscript%3Ealert(1)%3C/script%3E",
                                 "abc%0A", "%22onload%3D1", "%C3%A4bc"])
def test_auf_ausserhalb_der_regel_wird_uebergangen(tabellen, als, auf):
    tabellen.entwuerfe = [entwurf(1)]
    ich = als()
    assert _get(f"{WHATSAPP}&auf={auf}", ich).text == _get(WHATSAPP, ich).text


def test_auf_wird_nie_ausgegeben(tabellen, als):
    antwort = _get(f"{WHATSAPP}&auf=unbekannte-kennung-77", als())
    assert ERLEDIGT in antwort.text and "unbekannte-kennung-77" not in antwort.text


def test_gescheiterte_ueber_der_grenze_bleibt_auffindbar(tabellen, als):
    """Die Seite zeigt sonst nur die juengsten; die angeklickte darf nicht als erledigt gelten."""
    tabellen.entwuerfe = [entwurf(n, "failed") for n in range(server.FEHLGESCHLAGEN_MAX + 5)]
    ich, letzte = als(), f'id="entwurf-{_uuid(server.FEHLGESCHLAGEN_MAX + 4)}"'
    assert letzte not in _get(WHATSAPP, ich).text
    antwort = _get(f"{WHATSAPP}&auf={letzte[4:-1]}", ich)
    assert letzte in antwort.text and ERLEDIGT not in antwort.text


PULT = "/freigaben?tab=marketing&art=pult"


def test_auf_im_marketing_pult(pulte, als):
    pulte.marketing = [inhalt(1), inhalt(2)]
    ich = als()
    assert _karten(_get(PULT, ich)) == {f"pult-{_uuid(1)}": True, f"pult-{_uuid(2)}": True}   # wie bisher
    antwort = _get(f"{PULT}&auf=pult-{_uuid(2)}", ich)
    assert _karten(antwort) == {f"pult-{_uuid(1)}": False, f"pult-{_uuid(2)}": True}
    assert ERLEDIGT not in antwort.text
    antwort = _get(f"{PULT}&auf=pult-{_uuid(3)}", ich)
    assert ERLEDIGT in antwort.text and set(_karten(antwort).values()) == {True}


def test_auf_an_der_grenze_des_marketing_pults_heisst_nicht_erledigt(pulte, als):
    """Die Marketing-API liefert nur die neuesten 100: eine ältere fehlt, obwohl sie wartet."""
    ich, adresse = als(), f"{PULT}&auf=pult-{_uuid(500)}"
    pulte.marketing = [inhalt(n) for n in range(100)]
    text = _get(adresse, ich).text
    assert ERLEDIGT not in text
    assert "Diese Freigabe ist gerade nicht zu sehen" in text and "neuesten 100" in text
    pulte.marketing = pulte.marketing[:99]
    text = _get(adresse, ich).text
    assert ERLEDIGT in text and "nicht zu sehen" not in text


def test_auf_bei_den_bewerbungen(pulte, als):
    pulte.bewerbungen = [bewerbung(1), bewerbung(2)]
    ich = als()
    antwort = _get("/freigaben?tab=bewerbungen&auf=karte-bw-2", ich)
    assert _karten(antwort) == {"karte-bw-1": False, "karte-bw-2": True}
    assert ERLEDIGT not in antwort.text
    assert ERLEDIGT in _get("/freigaben?tab=bewerbungen&auf=karte-bw-3", ich).text


@pytest.mark.parametrize("wer, adresse", [("marketing", f"{PULT}&auf=pult-{_uuid(1)}"),
                                          ("bewerbungen", "/freigaben?tab=bewerbungen&auf=karte-bw-1")])
def test_nicht_erreichbar_ist_nicht_erledigt(pulte, als, wer, adresse):
    pulte.fehler[wer] = marketing_pult.PultFehler("nicht_erreichbar", "Zeitlimit")
    ich = als()
    for _ in range(2):                               # frisch gescheitert und gemerkt gescheitert
        antwort = _get(adresse, ich)
        assert "nicht erreichbar" in antwort.text and ERLEDIGT not in antwort.text


def test_auf_im_eingang_und_bei_den_mails(tabellen, als):
    tabellen.eingang = [eintrag(1)]
    ich = als()
    kennung = tabellen.eingang[0]["kennung"]
    antwort = _get(f"/freigaben?tab=kurse&auf={kennung}", ich)
    assert f'<div class="karte" id="{kennung}">' in antwort.text and ERLEDIGT not in antwort.text
    assert ERLEDIGT in _get("/freigaben?tab=kurse&auf=fg-zzzzzzzzzz", ich).text
    mails = "/freigaben?tab=nachrichten&art=aufraeumen&auf=mails"
    assert ERLEDIGT in _get(mails, ich).text
    tabellen.mails = [mail()]
    antwort = _get(mails, ich)
    assert 'id="mails"' in antwort.text and ERLEDIGT not in antwort.text


def mail(nr=1):
    return {"message_id": f"<{nr}@example.test>", "von": "shop@example.test", "betreff": f"Geheimer Betreff {nr}",
            "grund": "Werbung", "gesehen_am": datetime(2026, 12, 24, 8, nr, tzinfo=timezone.utc)}


def test_angesprungene_karte_hat_einen_rand():
    regel = re.search(r"\.karte:target \{([^}]*)\}", ui._STIL)[1]
    assert "var(--akzent)" in regel and "#" not in regel


def test_kasten_stufe_2_nur_mit_rahmen(tabellen, als):
    """Der Kasten schaltet eine Sperre um, ist keine Freigabe; die App lässt ihn aus dem Blatt nicht zu."""
    tabellen.eingang = [eintrag(1, "debugger_pr", "debugger-claw")]
    ich = als()
    technik = "/freigaben?tab=technik"
    mit, ohne = _get(technik, ich).text, _get(technik, ich, APP).text
    assert "<h3>Stufe 2</h3>" in mit and "Eintrag 1" in mit
    assert RAHMENLOS in ohne and "Eintrag 1" in ohne
    assert "Stufe 2" not in ohne and 'class="stufe2"' not in ohne


def _nach_aussen(antwort):
    """Die öffnenden Marken aller Links, die Sales verlassen."""
    return re.findall(r'<a [^>]*href="https?://[^>]*>', antwort.text)


def test_links_nach_aussen_oeffnen_ein_neues_fenster(pulte, tabellen, als, monkeypatch):
    """Ohne neues Fenster tut ein solcher Link im Blatt der App nichts."""
    weg = "https://beitrag.example.test/1"
    zeile = ui._verlauf_zeile_entwurf({**entwurf(1, "sent"), "wann": None, "beleg_url": weg})
    assert f'<a href="{weg}" target="_blank" rel="noopener noreferrer">Beitrag ansehen</a>' in zeile
    monkeypatch.setattr(server, "post_markierungen",
                        lambda i: [{"name": "Testfirma", "art": "firma", "profil": "https://profil.example.test/1"}])
    tabellen.entwuerfe = [entwurf(1, channel="linkedin", recipient="eigenes-profil")]
    tabellen.eingang = [eintrag(1, link="https://kurs.example.test/1"),
                        eintrag(2, "debugger_pr", "debugger-claw", link="https://pr.example.test/1")]
    pulte.bewerbungen = [bewerbung(1, anzeige_url="https://anzeige.example.test/1")]
    ich = als()
    for reiter in ("marketing&art=linkedin", "kurse", "technik", "bewerbungen"):
        links = _nach_aussen(_get(f"/freigaben?tab={reiter}", ich, APP))
        assert links and all('target="_blank"' in a and "noopener" in a for a in links), (reiter, links)


# --- Die Liste als JSON ------------------------------------------------------

OFFEN = "/freigaben/offen.json"
FELDER = {"kennung", "art", "titel", "seit", "gescheitert", "ziel"}


def _liste(*koepfe):
    antwort = _get(OFFEN, *koepfe)
    assert antwort.status_code == 200
    assert antwort.headers["cache-control"] == "no-store"
    assert antwort.headers["content-type"] == "application/json"
    daten = antwort.json()
    assert set(daten) == {"eintraege", "gesamt", "unvollstaendig"}
    for e in daten["eintraege"]:
        assert set(e) == FELDER and re.fullmatch(r"[A-Za-z0-9_-]{1,80}", e["kennung"])
    return daten


def _kurz(daten):
    return [(e["art"], e["titel"], e["gescheitert"]) for e in daten["eintraege"]]


def _am(tag, stunde=8):
    return datetime(2026, 12, tag, stunde, tzinfo=timezone.utc)


def test_leere_liste(pulte, als):
    assert _liste(als()) == {"eintraege": [], "gesamt": 0, "unvollstaendig": False}


def test_entwurf_wie_vereinbart(tabellen, als):
    tabellen.entwuerfe = [entwurf(1, created_at=_am(28, 10))]
    k = f"entwurf-{_uuid(1)}"
    assert _liste(als()) == {"eintraege": [
        {"kennung": k, "art": "WhatsApp", "titel": "Testkontakt 1", "seit": "2026-12-28T10:00:00+00:00",
         "gescheitert": False, "ziel": f"/freigaben?tab=nachrichten&art=whatsapp&auf={k}#{k}"}],
        "gesamt": 1, "unvollstaendig": False}


@pytest.fixture
def jede_quelle(pulte, tabellen):
    tabellen.entwuerfe = [
        entwurf(1, created_at=_am(20)), entwurf(2, "failed", channel="email", created_at=_am(19)),
        entwurf(3, channel="linkedin", recipient="eigenes-profil", created_at=_am(18)),
        entwurf(4, channel="email", newsletter=_uuid(9), created_at=_am(17)),
        entwurf(5, "approved", created_at=_am(1))]
    tabellen.mails = [mail(1), mail(2)]
    tabellen.eingang = [
        eintrag(1), eintrag(2, "debugger_pr", "debugger-claw"), eintrag(3, "selbstbild_rueckfrage", "selbstbild"),
        eintrag(4, "post_anweisung", "post"), eintrag(5, "agent_schritt", "openfang"),
        eintrag(6, "entwurf", "sales"), eintrag(7, "marketing_video", "marketing-video")]
    pulte.marketing = [inhalt(1)]
    pulte.bewerbungen = [bewerbung(1)]


def test_jede_quelle_ein_eintrag_neueste_zuerst(jede_quelle, als):
    daten = _liste(als())
    assert _kurz(daten) == [
        ("Newsletter", "Rundbrief 1", False), ("Bewerbung", "Testfirma 1 – Rolle", False),
        ("Agenten-Schritt", "Eintrag 5", False), ("Mail mit Anweisung", "Eintrag 4", False),
        ("Rückfrage", "Eintrag 3", False), ("Debugger-PR", "Eintrag 2", False),
        ("Kursfreigabe", "Eintrag 1", False), ("E-Mail", "Mails aufräumen (2)", False),
        ("WhatsApp", "Testkontakt 1", False), ("E-Mail", "Testkontakt 2", True),
        ("Beitrag", "LinkedIn (eigenes Profil)", False), ("Newsletter", "Testkontakt 4", False)]
    assert (daten["gesamt"], daten["unvollstaendig"]) == (12, False)
    assert daten["eintraege"][7]["kennung"] == "mails"
    assert daten["eintraege"][7]["seit"] == "2026-12-24T08:01:00+00:00"
    assert daten["eintraege"][0]["seit"] == "2026-12-27T08:00:00+00:00"


def test_jedes_ziel_fuehrt_zu_seiner_karte(jede_quelle, als):
    """Die Kennung ist die id der Karte auf genau der Seite, auf die das Ziel zeigt."""
    ich = als()
    for e in _liste(ich)["eintraege"]:
        adresse, _, anker = e["ziel"].partition("#")
        antwort = _get(adresse, ich, APP)
        assert anker == e["kennung"]
        assert f'id="{anker}"' in antwort.text and ERLEDIGT not in antwort.text, e
        assert not [k for k, offen in _karten(antwort).items() if offen and k != anker]


def test_kein_nachrichtentext_in_der_antwort(pulte, tabellen, als):
    tabellen.entwuerfe = [entwurf(1, channel="email", subject="Geheimer Betreff"), entwurf(2, "failed")]
    tabellen.mails = [mail()]
    tabellen.eingang = [eintrag(1, "agent_schritt", "openfang", details={"zusammenfassung": "Geheimer Schritt"})]
    pulte.marketing = [inhalt(1, rueckmeldungen=[{"text": "Geheime Notiz", "erledigt": True}])]
    pulte.bewerbungen = [bewerbung(1)]
    ich = als()
    assert _liste(ich)["gesamt"] == 6
    text = _get(OFFEN, ich).text
    assert "Geheim" not in text and "+49" not in text and "@example.test" not in text


@pytest.mark.parametrize("name, rolle, fehlen", [
    ("anna", "freigeben", set()),
    # Agenten-Schritte sieht auf /freigaben auch, wer hier Admin ist.
    ("ben", "freigeben", {"mails", "post_anweisung"}),
    ("ben", "lesen", {"mails", "post_anweisung", "agent_schritt", "pulte"}),
    ("anna", "lesen", {"mails", "post_anweisung", "agent_schritt", "pulte"})])
def test_rechte_wie_auf_der_seite(jede_quelle, als, name, rolle, fehlen):
    daten = _liste(als(name, rolle))
    arten = {e["art"] for e in daten["eintraege"]}
    assert ("mails" in {e["kennung"] for e in daten["eintraege"]}) == ("mails" not in fehlen)
    assert ("Mail mit Anweisung" in arten) == ("post_anweisung" not in fehlen)
    assert ("Agenten-Schritt" in arten) == ("agent_schritt" not in fehlen)
    assert ("Bewerbung" in arten) == ("pulte" not in fehlen)
    assert ("Rundbrief 1" in {e["titel"] for e in daten["eintraege"]}) == ("pulte" not in fehlen)
    assert {"WhatsApp", "Kursfreigabe", "Debugger-PR", "Rückfrage"} <= arten
    assert daten["unvollstaendig"] is False          # was man nicht sehen darf, fehlt nicht


def test_ohne_zugang_kein_inhalt(tabellen, als):
    tabellen.entwuerfe = [entwurf(1)]
    schmal = _get(OFFEN, als("ben", "kalender"))
    ohne = _get(OFFEN, APP)
    assert schmal.status_code == 403 and "Testkontakt" not in schmal.text
    assert (ohne.status_code, ohne.headers["location"], ohne.text) == (303, "/login", "")
    assert ohne.headers["x-vibemind-grund"] == "nicht-angemeldet"


PULT_WEG = marketing_pult.PultFehler("nicht_erreichbar", "Zeitlimit")


@pytest.mark.parametrize("kaputt, bleibt", [
    ({"from drafts": psycopg.errors.InsufficientPrivilege("x")}, {"mails", "eingang", "pult", "karte"}),
    ({"from postfach_mails": psycopg.OperationalError("x")}, {"entwurf", "eingang", "pult", "karte"}),
    ({"from freigabe_eintraege": psycopg.OperationalError("x")}, {"entwurf", "mails", "pult", "karte"}),
    ({"marketing": PULT_WEG}, {"entwurf", "mails", "eingang", "karte"}),
    ({"bewerbungen": PULT_WEG}, {"entwurf", "mails", "eingang", "pult"}),
    ({"bewerbungen": RuntimeError("x")}, {"entwurf", "mails", "eingang", "pult"})])
def test_eine_quelle_faellt_aus(pulte, tabellen, als, kaputt, bleibt):
    tabellen.entwuerfe, tabellen.mails, tabellen.eingang = [entwurf(1)], [mail()], [eintrag(1)]
    pulte.marketing, pulte.bewerbungen = [inhalt(1)], [bewerbung(1)]
    tabellen.kaputt = pulte.fehler = kaputt
    ich = als()
    for _ in range(2):                               # auch solange der Fehlschlag nur gemerkt ist
        daten = _liste(ich)
        assert daten["unvollstaendig"] is True
        assert {e["kennung"].split("-")[0].replace("fg", "eingang") for e in daten["eintraege"]} == bleibt
        assert daten["gesamt"] == 4


def test_fehlende_tabellen_des_eingangs_sind_kein_fehler(tabellen, als):
    """Ein Laden ohne Freigabe-Eingang hat dort nichts, was fehlen könnte."""
    tabellen.kaputt = {"from freigabe_eintraege": psycopg.errors.UndefinedTable("x")}
    assert _liste(als())["unvollstaendig"] is False


@pytest.mark.parametrize("wer", ["marketing", "bewerbungen"])
def test_antwort_ohne_liste_ist_unvollstaendig(pulte, als, wer):
    setattr(pulte, wer, {"meldung": "Wartung"})
    ich = als()
    assert _liste(ich) == {"eintraege": [], "gesamt": 0, "unvollstaendig": True}
    adresse = PULT if wer == "marketing" else "/freigaben?tab=bewerbungen"
    assert ERLEDIGT not in _get(f"{adresse}&auf=karte-1", ich).text


def test_pulte_mit_kurzem_zeitlimit_und_gleichzeitig(pulte, als, monkeypatch):
    treffen = threading.Barrier(2, timeout=5)        # bricht, wenn nacheinander gelesen wird

    def warten(antwort):
        def anfrage(*a, **kw):
            treffen.wait()
            return antwort(*a, **kw)
        return anfrage
    monkeypatch.setattr(marketing_pult, "anfrage", warten(pulte.anfrage_marketing))
    monkeypatch.setattr(bewerbung_pult, "anfrage", warten(pulte.anfrage_bewerbung))
    assert _liste(als())["unvollstaendig"] is False
    assert len(pulte.zeitlimits) == 2 and max(pulte.zeitlimits) <= 3


@pytest.mark.parametrize("anzahl, unvollstaendig", [(99, False), (100, True)])
def test_volle_marketing_liste_ist_unvollstaendig(pulte, als, anzahl, unvollstaendig):
    """Mehr als 100 liest Sales dort nicht: bei genau 100 kann etwas fehlen."""
    pulte.marketing = [inhalt(n) for n in range(anzahl)]
    daten = _liste(als())
    assert (len(daten["eintraege"]), daten["gesamt"], daten["unvollstaendig"]) == (50, anzahl, unvollstaendig)


def test_quellen_ohne_grenze_bleiben_vollstaendig(pulte, tabellen, als):
    """Bewerbungen und gescheiterte Entwürfe werden ohne Obergrenze gelesen."""
    pulte.bewerbungen = [bewerbung(n) for n in range(100)]
    tabellen.entwuerfe = [entwurf(n, "failed") for n in range(100)]
    daten = _liste(als())
    assert (daten["gesamt"], daten["unvollstaendig"]) == (200, False)


@pytest.mark.parametrize("wer, bleibt", [("marketing", {"entwurf", "karte"}), ("bewerbungen", {"entwurf", "pult"})])
def test_troepfelnde_gegenstelle(pulte, tabellen, als, monkeypatch, wer, bleibt):
    """Das Zeitlimit gilt je Socket-Operation. Die Gesamtfrist rettet die übrigen Einträge, und
    solange die alte Lesung hängt, kommt keine neue dazu."""
    tabellen.entwuerfe = [entwurf(1)]
    pulte.marketing, pulte.bewerbungen = [inhalt(1)], [bewerbung(1)]
    modul, speicher = ((marketing_pult, ui_freigabe_newsletter._speicher) if wer == "marketing"
                       else (bewerbung_pult, ui_freigabe_bewerbung._speicher))
    weiter, gestartet, echt = threading.Event(), [], modul.anfrage

    def troepfelt(*a, **kw):
        gestartet.append(a)
        weiter.wait(20)
        return echt(*a, **kw)
    monkeypatch.setattr(modul, "anfrage", troepfelt)
    monkeypatch.setattr(ui_freigabe_offen, "GESAMTFRIST_S", 0.3)
    ich = als()

    async def ablauf():
        async def liste():
            daten = json.loads(await _direkt(OFFEN, ich))
            return {e["kennung"].split("-")[0] for e in daten["eintraege"]}, daten["unvollstaendig"]
        try:
            beginn = time.monotonic()
            erste = await asyncio.gather(liste(), liste())
            for _ in range(3):
                speicher.leeren()                    # die 60 s Sperre ist vorbei, die Lesung hängt noch
                erste.append(await liste())
            assert time.monotonic() - beginn < 5
            assert erste == [(bleibt, True)] * 5 and len(gestartet) == 1
        finally:
            weiter.set()
        await asyncio.sleep(0.2)
        speicher.leeren()
        assert await liste() == ({"entwurf", "pult", "karte"}, False) and len(gestartet) == 2
    asyncio.run(ablauf())


def test_gesamtfrist_liegt_unter_dem_zeitlimit_der_app():
    assert ui_freigabe_newsletter.LESE_ZEITLIMIT_S < ui_freigabe_offen.GESAMTFRIST_S == 6 < 15


def test_liste_liest_schlank(jede_quelle, tabellen, als):
    """Rowboat fragt jede Minute: keine Texte, nie mehr Zeilen als gezeigt werden."""
    ich = als()
    tabellen.abfragen.clear()
    assert _liste(ich)["gesamt"] == 12
    gelesen = [(s, w) for s, w in tabellen.abfragen if "from drafts" in s or "from freigabe_eintraege" in s]
    assert len(gelesen) == 2
    for sql, werte in gelesen:
        assert "body" not in sql and "select *" not in sql and "details" not in sql
        assert "limit %s" in sql and werte[-1] == 50


def _von_der_seite(ich):
    """Kennungen aller Karten auf /freigaben über alle Reiter und die Summe der Zahlen in der Leiste."""
    def leiste(text, klasse):
        nav = re.search(rf'<nav class="{klasse}".*?</nav>', text, re.S)
        return re.findall(r'<a[^>]* href="([^"]*)"[^>]*>[^<]*<span class="zaehler[^"]*">(\d+)</span>',
                          nav[0] if nav else "")
    oben = leiste(_get("/freigaben", ich).text, "reiter")
    kennungen = []
    for reiter, _ in oben:
        seite = _get(reiter.replace("&amp;", "&"), ich).text
        for adresse in [a for a, _ in leiste(seite, "reiter unter")] or [reiter]:
            text = _get(adresse.replace("&amp;", "&"), ich).text
            kennungen += re.findall(r'id="((?:entwurf|pult|karte|fg)-[^"]+|mails)"', text)
    # Erst jetzt zählen: die Pult-Zahlen stehen nach dem Lesen fest.
    return sorted(kennungen), sum(int(n) for _, n in leiste(_get("/freigaben", ich).text, "reiter"))


@pytest.mark.parametrize("name, rolle", [("anna", "freigeben"), ("ben", "freigeben"), ("ben", "lesen")])
def test_seite_und_liste_sind_sich_einig(jede_quelle, tabellen, als, name, rolle):
    tabellen.mails = [mail(1)]                       # die Seite zählt jede Mail, die Liste alle als eine
    ich = als(name, rolle)
    kennungen, zahl = _von_der_seite(ich)
    daten = _liste(ich)
    assert sorted(e["kennung"] for e in daten["eintraege"]) == kennungen
    assert daten["gesamt"] == zahl == len(kennungen) > 4


def test_mehr_als_fuenfzig(tabellen, als):
    tabellen.entwuerfe = ([entwurf(n, created_at=_am(20) + timedelta(minutes=n)) for n in range(40)]
                          + [entwurf(100 + n, "failed", created_at=_am(19) + timedelta(minutes=n))
                             for n in range(30)])
    daten = _liste(als())
    assert (len(daten["eintraege"]), daten["gesamt"], daten["unvollstaendig"]) == (50, 70, False)
    assert [e["gescheitert"] for e in daten["eintraege"]] == [False] * 40 + [True] * 10
    zeiten = [e["seit"] for e in daten["eintraege"]]
    assert zeiten == sorted(zeiten, reverse=True)


@pytest.mark.parametrize("kennung", ["bw/47 11", "bw-ä", "x" * 80, "", None, 4711, "bw-1\n"])
def test_kennung_ausserhalb_der_regel_zaehlt_trotzdem(pulte, als, kennung):
    pulte.bewerbungen = [bewerbung(1, application_id=kennung), bewerbung(2)]
    ich = als()
    daten = _liste(ich)
    fremd = next(e for e in daten["eintraege"] if e["titel"].startswith("Testfirma 1"))
    assert daten["gesamt"] == 2 and fremd["ziel"] == "/freigaben?tab=bewerbungen"
    assert fremd["kennung"].startswith("x-")
    assert _liste(ich) == daten                      # stabil von Abruf zu Abruf
    assert not any(_karten(_get("/freigaben?tab=bewerbungen", ich)).values())


@pytest.mark.parametrize("seit, soll", [
    ("2026-12-26T08:00:00", "2026-12-26T08:00:00+00:00"), ("2026-12-26T10:00:00+02:00", "2026-12-26T08:00:00+00:00"),
    ("gestern", None), (None, None), (5, None), ("0001-01-01T00:00:00+14:00", None)])
def test_seit_ist_ein_zeitpunkt_oder_leer(pulte, als, seit, soll):
    pulte.bewerbungen = [bewerbung(1, seit=seit), bewerbung(2)]
    daten = _liste(als())
    assert [e["seit"] for e in daten["eintraege"] if e["titel"].startswith("Testfirma 1")] == [soll]
    if soll is None:
        assert daten["eintraege"][-1]["seit"] is None                    # ohne Zeit ans Ende


def test_titel_einzeilig_kurz_und_kodierbar(pulte, als):
    pulte.marketing = [inhalt(1, titel="Zeile\n  zwei \ud800" + "x" * 300), inhalt(2, titel=None)]
    titel = {e["kennung"][-1]: e["titel"] for e in _liste(als())["eintraege"]}
    assert titel["1"].startswith("Zeile zwei ?x") and len(titel["1"]) == 120
    assert titel["2"] == "(ohne Titel)"


# --- Gegen die Testdatenbank (laeuft auf GitHub) -----------------------------

@pytest.fixture
def datenbank(monkeypatch):
    assert server.SCHEMA == "sales_test"
    with server.pool.connection() as conn:
        conn.execute("truncate sales_test.activities, sales_test.drafts, sales_test.personas, "
                     "sales_test.leads, sales_test.postfach_mails cascade")
        conn.execute("truncate sales_test.freigabe_eintraege, sales_test.freigabe_schluessel cascade")
    monkeypatch.setattr(marketing_pult, "eingerichtet", lambda: False)
    monkeypatch.setattr(bewerbung_pult, "eingerichtet", lambda: False)
    monkeypatch.setenv("POST_BESITZER", "anna")


def test_db_liste_und_karte(datenbank, als):
    lead = server._q("insert into leads (name, phone, source) values ('Testkontakt', '+491701234567', 'whatsapp') "
                     "returning id")[0]["id"]
    ids = {status: str(server._q(
        "insert into drafts (lead_id, channel, recipient, body, status) "
        "values (%s, 'whatsapp', '+491701234567', 'Geheimer Text', %s) returning id", (lead, status))[0]["id"])
        for status in ("pending", "failed", "approved", "sent", "rejected")}
    server._q("insert into postfach_mails (message_id, von, betreff, status) "
              "values ('<1@example.test>', 'shop@example.test', 'Geheim', 'vorgeschlagen') returning 1")
    kurs = fe.eintragen("werkstatt", "kursfreigabe", "kurs-1", "Testkurs")[0]
    ich = als()
    daten = _liste(ich)
    assert {e["kennung"]: e["gescheitert"] for e in daten["eintraege"]} == {
        f"entwurf-{ids['pending']}": False, f"entwurf-{ids['failed']}": True, "mails": False, kurs: False}
    assert (daten["gesamt"], daten["unvollstaendig"]) == (4, False)
    assert all(e["seit"] for e in daten["eintraege"]) and "Geheim" not in str(daten)
    for e in daten["eintraege"]:
        antwort = _get(e["ziel"].partition("#")[0], ich, APP)
        assert f'id="{e["kennung"]}"' in antwort.text and ERLEDIGT not in antwort.text
    server._q("update drafts set status = 'approved' where id = %s returning 1", (ids["pending"],))
    assert ERLEDIGT in _get(f"{WHATSAPP}&auf=entwurf-{ids['pending']}", ich).text


def test_db_seite_und_liste_sind_sich_einig(datenbank, als):
    for kanal, an in (("whatsapp", "+491701234567"), ("email", "a@example.test"), ("linkedin", "eigenes-profil"),
                      ("bluesky", "eigenes-profil")):
        for status in ("pending", "pending", "failed", "approved", "sent", "rejected"):
            server._q("insert into drafts (channel, recipient, body, status) values (%s, %s, 'x', %s) returning id",
                      (kanal, an, status))
    fe.eintragen("werkstatt", "kursfreigabe", "k-1", "Testkurs")
    fe.eintragen("debugger-claw", "debugger_pr", "p-1", "Test-PR")
    fe.eintragen("selbstbild", "selbstbild_rueckfrage", "r-1", "Testfrage")
    server._q("insert into postfach_mails (message_id, von, betreff, status) "
              "values ('<1@example.test>', 'shop@example.test', 'x', 'vorgeschlagen') returning 1")
    ich = als()
    kennungen, zahl = _von_der_seite(ich)
    daten = _liste(ich)
    assert sorted(e["kennung"] for e in daten["eintraege"]) == kennungen
    assert daten["gesamt"] == zahl == len(kennungen) == 16
    zeiten = [e["seit"] for e in daten["eintraege"]]
    assert zeiten == sorted(zeiten, reverse=True)


def test_db_liste_zeigt_die_neuesten_und_zaehlt_alle(datenbank, als):
    for n in range(60):
        server._q("insert into drafts (channel, recipient, body, status, created_at) values ('whatsapp', "
                  "'+491701234567', 'x', %s, now() - make_interval(hours => %s)) returning id",
                  ("failed" if n % 2 else "pending", n + 1))
    daten = _liste(als())
    assert (len(daten["eintraege"]), daten["gesamt"]) == (50, 60)
    alle = server._q("select id from drafts order by created_at desc limit 50")
    assert [e["kennung"] for e in daten["eintraege"]] == [f"entwurf-{z['id']}" for z in alle]


def test_db_gescheiterte_ohne_grenze(datenbank, als):
    for _ in range(server.FEHLGESCHLAGEN_MAX + 1):
        server._q("insert into drafts (channel, recipient, body, status) "
                  "values ('whatsapp', '+491701234567', 'x', 'failed') returning id")
    assert _liste(als())["gesamt"] == server.FEHLGESCHLAGEN_MAX + 1
