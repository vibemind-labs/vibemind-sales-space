"""Die Anmeldung aus der VibeMind-App in der Oberfläche (`ui.AnmeldeWache`), ohne Datenbank.

Die Wachen stehen vor einer kleinen Probe-App, die zeigt, was bei ihr ankommt. Echt sind die Wachen und die Prüfung
(`vibemind_anmeldung`), gefälscht der Zugangsdienst (aus test_vibemind_anmeldung), `ui.benutzer_fuer` und
`ui._benutzer_lesen`. Jede andere Abfrage lässt den Test scheitern. Echte Seiten: test_vibemind_seiten.py.
"""
import asyncio
import os
import threading
import time

os.environ["SALES_DB_SCHEMA"] = "sales_test"

import psycopg  # noqa: E402
import psycopg_pool  # noqa: E402
import pytest  # noqa: E402
from starlette.concurrency import run_in_threadpool  # noqa: E402
from starlette.responses import JSONResponse  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402
from starlette.websockets import WebSocket, WebSocketDisconnect  # noqa: E402

import marketing_mandant  # noqa: E402
import marketing_pult  # noqa: E402
import server  # noqa: E402
import ui  # noqa: E402
from test_vibemind_anmeldung import MARKE, Dienst, Konto, bauen, kopf  # noqa: E402
from vibemind_benutzer import KeinBenutzer, rolle_fuer  # noqa: E402

HOST = "127.0.0.1:8791"
WIRT_PFADE = ("/team/laden-anlegen", "/team/tailscale-einladen", "/whatsapp/besitzer-verbinden")
DIENSTWEGE = (("POST", ui.ui_auftraege_api.PFAD), ("POST", ui.ui_auftraege_api.PFAD_KURZVIDEO),
              ("POST", ui.ui_auftraege_api.PFAD_STRICH), ("POST", ui.ui_auftraege_api.PFAD_SONG),
              ("POST", "/api/freigaben/abc"), ("GET", "/api/freigaben/abc"),
              ("GET", "/marketing/schrift/schriften.css"), ("GET", f"/marketing/bild/1.{'a' * 64}/bild.png"))


async def _probe(scope, receive, send):
    """Antwortet mit dem, was die Wache weitergibt, und mit dem, was Menü und Knöpfe daraus machen."""
    if scope["type"] == "websocket":
        ws = WebSocket(scope, receive, send)
        await ws.accept()
        await ws.send_json([scope.get("benutzer_name"), scope.get("benutzer_rolle")])
        await ws.close()
        return
    rolle = scope.get("benutzer_rolle") or ""
    await JSONResponse({
        "name": scope.get("benutzer_name"), "rolle": rolle,
        "menue": [pfad for _, eintraege in ui._menue_gruppen(rolle) for pfad, _ in eintraege],
        "besitzer_knopf": ui._pfad_erlaubt(rolle, ui._WA_BESITZER_PFAD),
        "abmelden": bool(ui._abmelden_formular())})(scope, receive, send)


@pytest.fixture(autouse=True)
def keine_datenbank(monkeypatch):
    def nie(*_a, **_kw):
        raise AssertionError("Datenbankzugriff im Test")
    monkeypatch.setattr(server, "_q", nie)
    monkeypatch.setattr(server.pool, "connection", nie)


@pytest.fixture(autouse=True)
def geheimnis(monkeypatch):
    monkeypatch.setattr(ui, "UI_SESSION_SECRET", "test-geheimnis-nur-fuer-die-suite")
    monkeypatch.setattr(ui, "_ABSAGE_GELOGGT", {})


@pytest.fixture
def zeilen(monkeypatch):
    """Die Tabelle `benutzer`: Name -> gespeicherte Rolle. Die Person p1 gehört zur Zeile „app-p1“."""
    tabelle = {"erika": "freigeben", "ludwig": "lesen", "app-p1": "lesen"}
    monkeypatch.setattr(ui, "_benutzer_lesen",
                        lambda name: {"name": name, "rolle": tabelle[name]} if name in tabelle else None)

    def benutzer_fuer(person):
        name = "app-" + person.konto
        return {"name": name, "rolle": rolle_fuer(person, tabelle[name])}
    monkeypatch.setattr(ui, "benutzer_fuer", benutzer_fuer)
    return tabelle


@pytest.fixture
def einschalten(monkeypatch, zeilen):
    """Stellt die Stufe ein. Liefert (Konto von p1, Zugangsdienst)."""
    def tun(stufe="scharf", **rechte):
        konto = Konto("p1", **rechte)
        dienst = Dienst(konto)
        monkeypatch.setattr(ui, "VIBEMIND_ANMELDUNG", bauen(dienst, stufe))
        return konto, dienst
    return tun


def _app():
    return ui.HostWache(ui.AnmeldeWache(_probe))


def _cookie(name="erika"):
    return {"cookie": f"{ui.SITZUNG_COOKIE}=" + ui._sitzung_bauen(name, time.time() + 3600)}


APP = {"authorization": kopf("p1"), "x-vibemind-organisation": MARKE}


def _anfrage(methode, pfad, *koepfe, app=None):
    alle = {"host": HOST}
    for k in koepfe:
        alle.update(k)
    return TestClient(app or _app()).request(methode, pfad, headers=alle, follow_redirects=False)


GRUND = {"Kein Sales für diese Marke": "andere-marke", "Kein Zugang zu Sales": "kein-zugang",
         "Benutzer nicht zugeordnet": "kein-zugang", "Zugang gesperrt": "gesperrt",
         "Anmeldung fehlt": "nicht-angemeldet", "Anmeldung gerade nicht prüfbar": "nicht-pruefbar"}


def _hinweis(antwort, status, titel):
    assert antwort.status_code == status
    assert antwort.headers["x-vibemind-hinweis"] == "1"
    assert antwort.headers["x-vibemind-grund"] == GRUND[titel]
    assert antwort.headers["cache-control"] == "no-store"
    assert "set-cookie" not in antwort.headers and "location" not in antwort.headers
    text = antwort.text
    assert f"<h1>{titel}</h1>" in text
    assert "<nav" not in text and "zaehler\">" not in text and "<form" not in text
    assert text.count("<a ") == 1 and '<a href="/">Erneut versuchen</a>' in text


# --- Stufen -------------------------------------------------------------------------------------

def test_aus_alles_wie_heute(einschalten, monkeypatch):
    """Ohne Einstellung wird weder gefragt noch ein Thread genommen."""
    einschalten("aus")

    async def nie(*_a, **_kw):
        raise AssertionError("Umweg über einen Thread")
    monkeypatch.setattr(ui, "_anmeldung_im_thread", nie)
    monkeypatch.setattr(ui.VIBEMIND_ANMELDUNG, "pruefen", nie)
    antwort = _anfrage("GET", "/", APP)
    assert (antwort.status_code, antwort.headers["location"]) == (303, "/login")
    assert _anfrage("POST", "/aktion/freigeben", APP).status_code == 403
    assert _anfrage("GET", "/", APP, _cookie()).json()["name"] == "erika"
    assert _anfrage("GET", "/login", APP).status_code == 200


def test_aus_websocket_wie_heute(einschalten):
    einschalten("aus", admin=True)
    assert _websocket(APP) == 1008
    assert _websocket(APP, _cookie()) == ["erika", "freigeben"]
    assert _websocket(APP, _cookie("ludwig")) == 1008


def test_vorgabe_ist_aus():
    assert os.environ.get("VIBEMIND_ZUGANG_STUFE_SALES") or ui.VIBEMIND_ANMELDUNG.stufe == "aus"


@pytest.mark.parametrize("stufe", ["melden", "scharf"])
def test_admin_landet_direkt(einschalten, stufe):
    einschalten(stufe, admin=True)
    antwort = _anfrage("GET", "/", APP)
    assert antwort.status_code == 200 and "set-cookie" not in antwort.headers
    assert (antwort.json()["name"], antwort.json()["rolle"]) == ("app-p1", "freigeben")
    assert _anfrage("POST", "/aktion/freigeben", APP).json()["name"] == "app-p1"


def test_mitglied_sieht_und_aendert_nicht_an_der_wache(einschalten):
    einschalten()
    assert _anfrage("GET", "/freigaben", APP).json()["rolle"] == "lesen"
    antwort = _anfrage("POST", "/aktion/freigeben", APP)
    assert antwort.status_code == 403 and "Nur Lesen" in antwort.text


def test_mitglied_mit_kalender_zeile(einschalten, zeilen):
    zeilen["app-p1"] = "kalender"
    einschalten()
    assert _anfrage("GET", "/team/kalender", APP).status_code == 200
    assert _anfrage("POST", "/team/kalender/verbinden", APP).status_code == 200
    assert _anfrage("GET", "/kontakte", APP).status_code == 403


def test_gesperrt_zeigt_hinweis(einschalten):
    konto, _ = einschalten()
    konto.gesperrt = True
    for methode in ("GET", "POST"):
        _hinweis(_anfrage(methode, "/", APP), 403, "Zugang gesperrt")
    assert _anfrage("HEAD", "/", APP).headers["x-vibemind-hinweis"] == "1"


def test_grund_auch_bei_head_und_nie_ohne_ablehnung(einschalten):
    einschalten(admin=True)
    assert "x-vibemind-grund" not in _anfrage("GET", "/", APP).headers
    assert "x-vibemind-grund" not in _anfrage("GET", "/").headers       # 303 zur eigenen Anmeldung
    assert _anfrage("HEAD", "/marketing", APP, {"x-vibemind-organisation": "andere"}).headers[
        "x-vibemind-grund"] == "andere-marke"


def test_status_kommt_aus_dem_urteil(einschalten):
    _, dienst = einschalten()
    _hinweis(_anfrage("GET", "/", {"x-vibemind-organisation": MARKE}), 401, "Anmeldung fehlt")
    _hinweis(_anfrage("GET", "/", APP, {"x-vibemind-organisation": "andere"}), 403, "Kein Sales für diese Marke")
    dienst.ausfall = True
    _hinweis(_anfrage("POST", "/", APP), 503, "Anmeldung gerade nicht prüfbar")


@pytest.mark.parametrize("pfad", ["/", "/login", "/passwort-neu"])
def test_scharf_cookie_umgeht_sperre_nicht(einschalten, pfad):
    konto, _ = einschalten()
    konto.gesperrt = True
    _hinweis(_anfrage("GET", pfad, APP, _cookie()), 403, "Zugang gesperrt")


def test_scharf_cookie_hebt_rolle_nicht(einschalten):
    einschalten()
    assert _anfrage("POST", "/aktion/freigeben", _cookie()).status_code == 200    # das Cookie allein darf es
    assert _anfrage("POST", "/aktion/freigeben", APP, _cookie()).status_code == 403
    assert _anfrage("GET", "/", APP, _cookie()).json()["name"] == "app-p1"


def test_melden_laesst_cookie_gelten(einschalten):
    konto, _ = einschalten("melden")
    konto.gesperrt = True
    assert _anfrage("GET", "/", APP, _cookie()).json()["name"] == "erika"
    antwort = _anfrage("GET", "/", APP)
    assert (antwort.status_code, antwort.headers["location"]) == (303, "/login")


def test_melden_nimmt_nichts_weg(einschalten, zeilen, monkeypatch):
    """Eine gültige eigene Sitzung gewinnt, auch wenn die App weniger erlaubt. Eine Anfrage mit ihrem Cookie liest
    und legt keine Zeile zur Person an. Die Prüfanfrage der App vor dem Öffnen kommt ohne Cookie, sie tut beides."""
    einschalten("melden")

    def nie(_person):
        raise AssertionError("Zeile zur Person gelesen")
    with monkeypatch.context() as m:
        m.setattr(ui, "benutzer_fuer", nie)
        seite = _anfrage("GET", "/", APP, _cookie()).json()
        assert (seite["name"], seite["rolle"], seite["abmelden"]) == ("erika", "freigeben", True)
        assert _anfrage("POST", "/aktion/freigeben", APP, _cookie()).json()["name"] == "erika"
        for pfad in WIRT_PFADE:
            assert _anfrage("POST", pfad, APP, _cookie()).status_code == 200
        assert _websocket(APP, _cookie()) == ["erika", "freigeben"]
    del zeilen["erika"]     # abgeschaltet: das Cookie zählt nicht mehr
    assert _anfrage("GET", "/", APP, _cookie()).json()["name"] == "app-p1"
    assert _websocket(APP, _cookie()) == 1008


def test_melden_ohne_ui_secret_bleibt_offen(einschalten, monkeypatch):
    """Ohne UI_SESSION_SECRET darf jeder alles; auch das nimmt `melden` niemandem weg."""
    monkeypatch.setattr(ui, "UI_SESSION_SECRET", "")
    einschalten("melden", admin=True)
    antwort = _anfrage("POST", "/aktion/freigeben", APP)
    assert antwort.status_code == 200 and antwort.json()["name"] is None
    assert _websocket() == 1008
    # Mit leerem Schlüssel könnte jeder ein Cookie bauen: es zählt nicht.
    assert _websocket(APP, _cookie()) == ["app-p1", "freigeben"]


def test_handy_ohne_koepfe(einschalten):
    _, dienst = einschalten()
    antwort = _anfrage("GET", "/")
    assert (antwort.status_code, antwort.headers["location"]) == (303, "/login")
    assert _anfrage("GET", "/login").status_code == 200
    assert _anfrage("POST", "/aktion/freigeben").status_code == 403
    assert _anfrage("GET", "/", _cookie()).json()["name"] == "erika"
    assert dienst.gefragt == []


# --- Seiten der eigenen Anmeldung ---------------------------------------------------------------

def test_login_seite_leitet_weiter(einschalten):
    einschalten()
    antwort = _anfrage("GET", "/login", APP)
    assert (antwort.status_code, antwort.headers["location"]) == (303, "/")
    for methode, pfad in (("POST", "/login"), ("GET", "/passwort-neu"), ("POST", "/passwort-vergessen")):
        antwort = _anfrage(methode, pfad, APP)
        assert antwort.status_code == 200 and antwort.json()["name"] is None, pfad


def test_login_seite_bleibt_in_melden_erreichbar(einschalten):
    einschalten("melden", admin=True)
    for koepfe in ((APP,), (APP, _cookie())):
        antwort = _anfrage("GET", "/login", *koepfe)
        assert antwort.status_code == 200 and antwort.json()["name"] is None


@pytest.mark.parametrize("stufe,pfad", [("scharf", "/"), ("scharf", "/login"), ("melden", "/")])
def test_kalender_rolle_landet_auf_ihrer_startseite(einschalten, zeilen, stufe, pfad):
    """Die App öffnet immer „/“; das darf diese Rolle nicht sehen."""
    zeilen["app-p1"] = "kalender"
    einschalten(stufe)
    antwort = _anfrage("GET", pfad, APP)
    assert (antwort.status_code, antwort.headers["location"]) == (303, "/team/kalender")
    antwort = _anfrage("GET", antwort.headers["location"], APP)
    assert (antwort.status_code, antwort.json()["rolle"]) == (200, "kalender")


def test_startseite_leitet_nie_im_kreis(einschalten, zeilen, monkeypatch):
    zeilen["app-p1"] = "kalender"
    einschalten()
    monkeypatch.setattr(ui, "_ROLLE_STARTSEITE", {})
    assert _anfrage("GET", "/", APP).status_code == 403


def test_kalender_rolle_mit_eigener_sitzung_wie_heute(einschalten, zeilen):
    zeilen["ludwig"] = "kalender"
    einschalten()
    assert _anfrage("GET", "/", _cookie("ludwig")).status_code == 403


def test_abmelden_knopf(einschalten):
    einschalten(admin=True)
    assert _anfrage("GET", "/", APP).json()["abmelden"] is False
    assert _anfrage("GET", "/", _cookie()).json()["abmelden"] is True


# --- Rechte -------------------------------------------------------------------------------------

def test_freigabe_traegt_den_namen_der_zeile(einschalten, monkeypatch):
    """Die echte Route mit gefälschten Abfragen; gegen echte Entwürfe prüft es test_vibemind_seiten.py."""
    einschalten(admin=True)
    freigegeben = []

    def abfrage(sql, params=()):
        if sql.startswith("select body, body_html, status from drafts"):
            return [{"body": "Hallo!", "body_html": None, "status": "pending"}]
        if sql.startswith("update drafts set status = 'approved'"):
            freigegeben.append(params[0])
            return [{"id": params[1], "lead_id": None, "channel": "whatsapp"}]
        return []
    monkeypatch.setattr(server, "_q", abfrage)
    antwort = TestClient(ui.app).post(
        "/aktion/freigeben", headers={"host": HOST, **APP}, follow_redirects=False,
        data={"draft_id": "0f8fad5b-d9cb-469f-a165-70867728950e", "csrf": ui.CSRF_TOKEN,
              "stand": ui._text_stand("Hallo!")})
    assert (antwort.status_code, freigegeben) == (303, ["app-p1"])


def test_wirt_seiten_nur_betreiber(einschalten):
    pfade = [p + rest for p in WIRT_PFADE for rest in ("", "/anfordern")]

    def sicht(*koepfe):
        seite = _anfrage("GET", "/", *koepfe).json()
        return ({_anfrage(m, p, *koepfe).status_code for m in ("GET", "POST") for p in pfade},
                set(WIRT_PFADE[:2]) & set(seite["menue"]), seite["besitzer_knopf"])

    alles = ({200}, set(WIRT_PFADE[:2]), True)
    einschalten(admin=True)
    assert sicht(APP) == ({403}, set(), False)
    absage = _anfrage("GET", WIRT_PFADE[0], APP).text
    assert "<h1>Nur für den Betreiber</h1>" in absage
    assert "Diese Seite handelt am Server und ist dem Betreiber vorbehalten. Nichts wurde getan." in absage
    assert _anfrage("GET", "/marketing", APP).status_code == 200    # die übrigen Admin-Seiten bleiben
    assert sicht(_cookie()) == alles
    einschalten(betreiber=True)
    assert sicht(APP) == alles


STEUERZEICHEN = ("%0A", "%0D", "%00", "%7F", "%C2%85")
EIGENE_PFADE = (*WIRT_PFADE, "/marketing", "/kontakte", "/kalender", "/", "/login", "/passwort-neu", "/team%0Ax")


def _abgelehnt(pfad, *koepfe):
    """Kein Weg der Oberfläche enthält Steuerzeichen: 404 für jede Methode, kein WebSocket."""
    for methode in ("GET", "HEAD", "POST"):
        antwort = _anfrage(methode, pfad, *koepfe)
        text = "" if methode == "HEAD" else "Nicht gefunden"
        assert (antwort.status_code, antwort.text) == (404, text), (methode, pfad)
        assert "location" not in antwort.headers
    assert _websocket(*koepfe, pfad=pfad) == 1008, pfad


@pytest.mark.parametrize("stufe", ["melden", "scharf"])
@pytest.mark.parametrize("zeichen", STEUERZEICHEN)
def test_steuerzeichen_im_pfad(einschalten, zeichen, stufe):
    einschalten(stufe, admin=True)
    for pfad in EIGENE_PFADE:
        _abgelehnt(pfad + zeichen, APP)


@pytest.mark.parametrize("stufe", ["aus", "melden", "scharf"])
@pytest.mark.parametrize("name", ["erika", "ludwig", "karla"])
@pytest.mark.parametrize("zeichen", STEUERZEICHEN)
def test_steuerzeichen_im_pfad_eigene_sitzung(einschalten, zeilen, zeichen, name, stufe):
    zeilen["karla"] = "kalender"
    einschalten(stufe)
    for pfad in EIGENE_PFADE:
        _abgelehnt(pfad + zeichen, _cookie(name))


@pytest.mark.parametrize("geheim", ["test-geheimnis", ""])
@pytest.mark.parametrize("zeichen", STEUERZEICHEN)
def test_steuerzeichen_im_pfad_ohne_anmeldung(monkeypatch, zeichen, geheim):
    monkeypatch.setattr(ui, "UI_SESSION_SECRET", geheim)
    for pfad in EIGENE_PFADE:
        _abgelehnt(pfad + zeichen)


@pytest.mark.parametrize("methode,pfad", [
    ("GET", "/api/freigaben/abc%0A"), ("POST", "/api/freigaben/abc%0A"),
    ("GET", f"/marketing/bild/1.{'a' * 64}/bild%0A.png")])
def test_steuerzeichen_dienstwege_pruefen_selbst(methode, pfad):
    """Diese Wege tragen ihren eigenen Schlüssel oder ihre Signatur, die Wache reicht sie weiter wie bisher."""
    antwort = _anfrage(methode, pfad)
    assert antwort.status_code == 200 and antwort.json()["name"] is None


def test_schreibend_wird_als_solches_gefragt(einschalten, monkeypatch):
    einschalten(admin=True)
    gefragt = []
    echt = ui.VIBEMIND_ANMELDUNG.pruefen
    monkeypatch.setattr(ui.VIBEMIND_ANMELDUNG, "pruefen",
                        lambda a, m, schreibend: gefragt.append((a, m, schreibend)) or echt(a, m, schreibend))
    for methode in ("GET", "HEAD", "POST", "PUT", "DELETE", "OPTIONS"):
        _anfrage(methode, "/", APP)
    assert gefragt == [(kopf("p1"), MARKE, s) for s in (False, False, True, True, True, True)]
    gefragt.clear()
    for pfad in ("/team/kalender/google/zurueck", "/team/kalender/google/auswahl"):
        _anfrage("GET", pfad, APP)
    assert [s for _, _, s in gefragt] == [True, False]    # die Rückkehr von Google speichert etwas


@pytest.mark.parametrize("geheim", ["test-geheimnis", ""])
@pytest.mark.parametrize("methode,pfad", DIENSTWEGE)
def test_dienstwege_unberuehrt(einschalten, monkeypatch, methode, pfad, geheim):
    _, dienst = einschalten()
    monkeypatch.setattr(ui, "UI_SESSION_SECRET", geheim)

    def nie(*_a):
        raise AssertionError("Anmeldung auf einem Dienstweg geprüft")
    monkeypatch.setattr(ui.VIBEMIND_ANMELDUNG, "pruefen", nie)
    antwort = _anfrage(methode, pfad, {"authorization": "Bearer dienst-schluessel"})
    assert antwort.status_code == 200 and antwort.json()["name"] is None


def test_loeschen_im_marketing_nennt_im_log_keinen_namen(einschalten, monkeypatch, caplog):
    """Der Name einer selbst angelegten Zeile ist die Mail der Person."""
    einschalten(admin=True)

    async def firma(_request):
        return "firma", []
    geloescht = []
    monkeypatch.setattr(ui, "benutzer_fuer", lambda _p: {"name": "neu@beispiel.test", "rolle": "freigeben"})
    monkeypatch.setattr(marketing_mandant, "firma", firma)
    monkeypatch.setattr(marketing_pult, "inhalt_loeschen", lambda iid, m, wer: geloescht.append(wer) or {})
    antwort = TestClient(ui.app).post(
        "/marketing/entwuerfe/loeschen-bestaetigen", headers={"host": HOST, **APP}, follow_redirects=False,
        data={"csrf": ui.CSRF_TOKEN, "bestaetigt": "ja", "iid": "11111111-1111-1111-1111-111111111111"})
    assert (antwort.status_code, geloescht) == (303, ["neu@beispiel.test"])
    assert "11111111-1111-1111-1111-111111111111 gelöscht" in caplog.text
    assert "beispiel.test" not in caplog.text


# --- WebSocket ----------------------------------------------------------------------------------

def _websocket(*koepfe, pfad="/freigaben/bewerbung/fenster"):
    """Was die Probe-App schickt, oder der Code, mit dem die Wache schließt."""
    alle = {"host": HOST, "origin": f"http://{HOST}"}
    for k in koepfe:
        alle.update(k)
    try:
        with TestClient(_app()).websocket_connect(pfad, headers=alle) as ws:
            return ws.receive_json()
    except WebSocketDisconnect as e:
        return e.code


def test_websocket_gleiche_pruefung(einschalten, monkeypatch):
    konto, _ = einschalten(admin=True)
    gefragt = []
    echt = ui.VIBEMIND_ANMELDUNG.pruefen
    monkeypatch.setattr(ui.VIBEMIND_ANMELDUNG, "pruefen",
                        lambda a, m, schreibend: gefragt.append(schreibend) or echt(a, m, schreibend))
    assert _websocket(APP) == ["app-p1", "freigeben"]
    assert _websocket(APP, pfad=WIRT_PFADE[0]) == 1008
    assert _websocket(APP, {"origin": "https://fremd.example"}) == 1008
    assert gefragt == [True, True]
    konto.admin = False
    assert _websocket(APP) == 1008
    konto.admin, konto.gesperrt = True, True
    assert _websocket(APP) == 1008
    assert _websocket(APP, _cookie()) == 1008
    assert _websocket(_cookie()) == ["erika", "freigeben"]
    assert _websocket() == 1008


def test_websocket_melden_faellt_auf_die_eigene_sitzung_zurueck(einschalten):
    konto, _ = einschalten("melden")
    konto.gesperrt = True
    assert _websocket(APP, _cookie()) == ["erika", "freigeben"]
    assert _websocket(APP) == 1008


# --- Zeile fehlt oder Datenbank antwortet nicht --------------------------------------------------

FEHLER = [
    (KeinBenutzer(), "art=kein_benutzer", 403, "Benutzer nicht zugeordnet", KeinBenutzer.text),
    (psycopg.errors.UndefinedColumn("geheimer Text"), "art=datenbank sqlstate=42703", 503, "Anmeldung gerade nicht prüfbar",
     "Die Datenbank antwortet nicht. Nichts wurde getan. Versuche es gleich noch einmal."),
    (psycopg_pool.PoolTimeout("geheimer Text"), "art=datenbank sqlstate=-", 503, "Anmeldung gerade nicht prüfbar",
     "Die Datenbank antwortet nicht. Nichts wurde getan. Versuche es gleich noch einmal."),
]


@pytest.fixture(params=FEHLER, ids=["kein_benutzer", "spalte_fehlt", "pool_wartet"])
def fehler(request, einschalten, monkeypatch):
    def werfen(_person):
        raise request.param[0]
    monkeypatch.setattr(ui, "benutzer_fuer", werfen)
    return request.param


def _absagen(caplog):
    return [z.getMessage() for z in caplog.records if z.name == "sales-ui"]


def test_spalte_fehlt(einschalten, fehler, caplog):
    _, art, status, titel, text = fehler
    einschalten(admin=True)
    antwort = _anfrage("GET", "/", APP, _cookie())
    _hinweis(antwort, status, titel)
    assert text in antwort.text
    assert _absagen(caplog) == [f"vibemind-anmeldung {art}"]
    for geheim in ("geheimer Text", "p1", "beispiel.test", APP["authorization"]):
        assert geheim not in caplog.text and geheim not in antwort.text
    assert _websocket(APP, _cookie()) == 1008


def test_absagen_stehen_je_art_hoechstens_einmal_je_minute_im_log(einschalten, monkeypatch, caplog):
    einschalten()

    def anfragen(fehler):
        def werfen(_person):
            raise fehler
        monkeypatch.setattr(ui, "benutzer_fuer", werfen)
        _anfrage("GET", "/", APP)
    for vergangen in (0, 50, 10):       # Sekunden seit der Runde davor
        for art in ui._ABSAGE_GELOGGT:
            ui._ABSAGE_GELOGGT[art] -= vergangen
        anfragen(KeinBenutzer())
        anfragen(psycopg.OperationalError("geheimer Text"))
    beide = ["vibemind-anmeldung art=kein_benutzer", "vibemind-anmeldung art=datenbank sqlstate=-"]
    assert _absagen(caplog) == beide * 2


def test_melden_nimmt_bei_fehler_die_eigene_sitzung(einschalten, fehler):
    einschalten("melden", admin=True)
    assert _anfrage("GET", "/", APP, _cookie()).json()["name"] == "erika"
    assert _anfrage("GET", "/", APP).headers["location"] == "/login"
    assert _websocket(APP, _cookie()) == ["erika", "freigeben"]


# --- Ohne UI_SESSION_SECRET ----------------------------------------------------------------------

def test_ohne_ui_secret(einschalten, monkeypatch):
    monkeypatch.setattr(ui, "UI_SESSION_SECRET", "")
    konto, _ = einschalten()
    offen = _anfrage("POST", "/aktion/freigeben")
    assert offen.status_code == 200 and offen.json()["name"] is None
    assert _anfrage("GET", "/", APP).json()["name"] == "app-p1"
    antwort = _anfrage("POST", "/aktion/freigeben", APP)    # die Absage zeigt kein Menü mit Zählern
    assert antwort.status_code == 403 and "<nav" not in antwort.text
    konto.gesperrt = True
    _hinweis(_anfrage("POST", "/", APP), 403, "Zugang gesperrt")
    _hinweis(_anfrage("GET", "/", APP), 403, "Zugang gesperrt")
    assert _websocket() == 1008


# --- Mehrere Anfragen ----------------------------------------------------------------------------

async def _asgi(app, pfad, *koepfe, methode="GET"):
    """Eine Anfrage im laufenden Task: (Status, Körper). TestClient nähme je Anfrage eine eigene Schleife."""
    alle = {"host": HOST}
    for k in koepfe:
        alle.update(k)
    gesendet = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(nachricht):
        gesendet.append(nachricht)
    await app({"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": methode, "scheme": "http",
               "path": pfad, "raw_path": pfad.encode(), "query_string": b"", "root_path": "",
               "headers": [(k.encode(), v.encode()) for k, v in alle.items()],
               "server": ("127.0.0.1", 8791), "client": ("127.0.0.1", 1)}, receive, send)
    return gesendet[0]["status"], b"".join(n.get("body", b"") for n in gesendet[1:])


def _merker():
    return ui._WIRT_ERLAUBT.get(), ui._UEBER_VIBEMIND.get()


VIBEMIND, EIGEN = (False, True), (True, False)


def test_merker_bleiben_nicht_fuer_die_naechste_anfrage(einschalten):
    """Nacheinander im selben Task, wie bei mehreren Anfragen über eine Verbindung."""
    einschalten(admin=True)
    gesehen = []

    async def app(scope, receive, send):
        gesehen.append((scope["path"], _merker()))
        await JSONResponse({})(scope, receive, send)

    async def lauf():
        wache = ui.AnmeldeWache(app)
        for koepfe in ((APP,), (_cookie(),), (APP,)):
            await _asgi(wache, "/", *koepfe)
        await _asgi(wache, "/api/freigaben/abc", APP)
        await _asgi(wache, "/", APP)
        await _asgi(wache, "/login")
    asyncio.run(lauf())
    assert gesehen == [("/", VIBEMIND), ("/", EIGEN), ("/", VIBEMIND), ("/api/freigaben/abc", EIGEN),
                       ("/", VIBEMIND), ("/login", EIGEN)]


def test_merker_gleichzeitiger_anfragen_vermischen_sich_nicht(einschalten):
    einschalten(admin=True)
    gesehen = {}

    async def lauf():
        beide_da = asyncio.Barrier(2)

        async def app(scope, receive, send):
            await beide_da.wait()
            gesehen[scope["benutzer_name"]] = _merker()
            await JSONResponse({})(scope, receive, send)
        wache = ui.AnmeldeWache(app)
        await asyncio.wait_for(asyncio.gather(_asgi(wache, "/", APP), _asgi(wache, "/", _cookie())), 10)
    asyncio.run(lauf())
    assert gesehen == {"app-p1": VIBEMIND, "erika": EIGEN}


def test_haengende_pruefung_haelt_eigene_sitzung_nicht_auf(einschalten, monkeypatch):
    """Mehr hängende Prüfungen, als der gemeinsame Vorrat Threads hat (40); die Seite braucht selbst einen."""
    einschalten(admin=True)
    los = threading.Event()
    echt = ui.VIBEMIND_ANMELDUNG.pruefen
    monkeypatch.setattr(ui.VIBEMIND_ANMELDUNG, "pruefen", lambda *a: los.wait(30) and echt(*a))

    async def app(scope, receive, send):
        await run_in_threadpool(lambda: None)
        await JSONResponse({"name": scope["benutzer_name"]})(scope, receive, send)

    async def lauf():
        wache = ui.AnmeldeWache(app)
        haengend = [asyncio.create_task(_asgi(wache, "/", APP)) for _ in range(60)]
        try:
            await asyncio.sleep(0.2)
            assert await asyncio.wait_for(_asgi(wache, "/", _cookie()), 5) == (200, b'{"name":"erika"}')
            assert not any(t.done() for t in haengend)
        finally:
            los.set()
        assert {a[0] for a in await asyncio.gather(*haengend)} == {200}
    asyncio.run(lauf())


def test_haengende_pruefungen_halten_die_zeile_nicht_auf(einschalten, monkeypatch):
    """Wessen Prüfung durch ist, der wartet nicht auf die Prüfungen anderer."""
    einschalten(admin=True)
    voll, los = threading.Event(), threading.Event()
    echt = ui.VIBEMIND_ANMELDUNG.pruefen

    def pruefen(authorization, marke, schreibend):
        assert (los if schreibend else voll).wait(30)
        return echt(authorization, marke, schreibend)
    monkeypatch.setattr(ui.VIBEMIND_ANMELDUNG, "pruefen", pruefen)

    async def lauf():
        wache = ui.AnmeldeWache(_probe)
        erste = asyncio.create_task(_asgi(wache, "/", APP))
        await asyncio.sleep(0.05)
        haengend = [asyncio.create_task(_asgi(wache, "/", APP, methode="POST")) for _ in range(40)]
        try:
            await asyncio.sleep(0.2)
            voll.set()
            assert (await asyncio.wait_for(erste, 5))[0] == 200
            assert not any(t.done() for t in haengend)
        finally:
            voll.set()
            los.set()
        await asyncio.gather(*haengend)
    asyncio.run(lauf())
