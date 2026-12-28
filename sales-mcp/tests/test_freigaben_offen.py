"""Freigaben fuer die App: Seiten ohne Rahmen, eine Karte gezielt oeffnen, Liste als JSON.

Die meisten Tests laufen ohne Datenbank (`tabellen` ersetzt server._q). Die mit
`test_db_` brauchen das Schema sales_test wie die Nachbardateien."""
import os
import re
import time
from datetime import datetime, timezone

os.environ["SALES_DB_SCHEMA"] = "sales_test"
os.environ.setdefault("SALES_DB_URL", "postgresql://x:y@127.0.0.1:1/x")

import pytest  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

import bewerbung_pult  # noqa: E402
import marketing_pult  # noqa: E402
import server  # noqa: E402
import ui  # noqa: E402
import ui_freigabe_bewerbung  # noqa: E402
import ui_freigabe_newsletter  # noqa: E402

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

    def __call__(self, sql, params=()):
        for wort, fehler in self.kaputt.items():
            if wort in sql:
                raise fehler
        if "from drafts" in sql:
            if "d.id = %s" in sql or "where id = %s" in sql:
                return [z for z in self.entwuerfe if z["id"] == params[0]]
            status = re.search(r"status = '(\w+)'", sql)[1]
            return [z for z in self.entwuerfe if z["status"] == status][:params[0] if params else None]
        if "from postfach_mails where status = 'vorgeschlagen'" in sql:
            if "count(*)" in sql:
                return [{"n": len(self.mails), "seit": min((m["gesehen_am"] for m in self.mails), default=None)}]
            return self.mails
        if sql.startswith("select * from freigabe_eintraege where status = 'offen'"):
            return self.eingang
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
