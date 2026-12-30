"""Kommende Termine als JSON fuer die App (GET /termine/kommende.json).

Die Datenbank ist sales_test; die Akten stehen direkt in der Tabelle, der Bot ist
nicht beteiligt."""
import logging
import os
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import psycopg
import pytest
from psycopg_pool import PoolTimeout
from starlette.testclient import TestClient

os.environ["SALES_DB_SCHEMA"] = "sales_test"
import server  # noqa: E402
import termin_akte  # noqa: E402
import ui  # noqa: E402
import termin_takt  # noqa: E402
import ui_termin_liste  # noqa: E402
import vexa  # noqa: E402

WEG = "/termine/kommende.json"
HOST = {"host": "127.0.0.1:8791"}
APP = {"user-agent": "Test VibeMind-Ohne-Rahmen"}
JETZT = datetime(2027, 1, 12, 12, 0, tzinfo=timezone.utc)      # 13:00 in Berlin
SONDER_UID = "abc@example.test#2027-01-12T09:00:00+00:00"
MINUTE, STUNDE = timedelta(minutes=1), timedelta(hours=1)


@pytest.fixture
def leer():
    with server.pool.connection() as conn:
        conn.execute("truncate sales_test.termin_akten, sales_test.activities, "
                     "sales_test.drafts, sales_test.leads cascade")
        conn.execute("truncate compliance_test.sperrliste")


def _akte(uid="u1", **spalten):
    beginn = spalten.pop("beginn", JETZT + STUNDE)
    werte = {"uid": uid, "herkunft": "sales-claw", "beginn": beginn, "ende": beginn + STUNDE,
             "titel": "Beratung", "thema": "Erstgespräch", "link": "https://meet.example.test/raum",
             "status": "geplant", **spalten}
    server._q(f"insert into termin_akten ({', '.join(werte)}) values "
              f"({', '.join(['%s'] * len(werte))}) returning uid", list(werte.values()))
    return uid


def _teilnehmer(uid, grund=None):
    server._q("insert into termin_teilnehmer (uid, adresse, rolle, grund) "
              "values (%s, 'gast@example.test', 'gast', %s) returning uid", (uid, grund))


def _pause(uid, von, bis=None):
    server._q("insert into termin_pausen (uid, von, bis, angefordert_von) "
              "values (%s, %s, %s, 'test') returning id", (uid, von, bis))


def _liste(jetzt=JETZT):
    return ui_termin_liste.liste(jetzt)


def _uids(jetzt=JETZT):
    """Die uids der Liste, aus den Zielen zurueckgelesen."""
    wege = {f"/termine/{quote(z['uid'], safe='')}": z["uid"]
            for z in server._q("select uid from termin_akten")}
    return [wege[e["ziel"].removesuffix("/live")] for e in _liste(jetzt)["eintraege"]]


def _stand(uid="u1", jetzt=JETZT):
    kennung = ui_termin_liste.kennung(uid)
    return next(e["stand"] for e in _liste(jetzt)["eintraege"] if e["kennung"] == kennung)


def _get(*koepfe, pfad=WEG):
    alle = dict(HOST)
    for k in koepfe:
        alle.update(k)
    return TestClient(ui.app, raise_server_exceptions=False).get(
        pfad, headers=alle, follow_redirects=False)


@pytest.fixture
def als(monkeypatch):
    """Schaltet die Anmeldung scharf; liefert die Kopfzeilen einer Person."""
    def tun(rolle):
        monkeypatch.setattr(ui, "UI_SESSION_SECRET", "test-geheimnis-nur-fuer-die-suite")
        monkeypatch.setattr(ui, "_benutzer_lesen", lambda n: {"name": n, "rolle": rolle})
        return {"cookie": f"{ui.SITZUNG_COOKIE}=" + ui._sitzung_bauen("anna", time.time() + 3600)}
    return tun


# --- Stand: jede Zeile der Regeln ---------------------------------------------

def _zeile(status, **mehr):
    return {"status": status, "beginn": JETZT + STUNDE, "kein_bot": False, "aufnahme_wunsch": "an",
            "aufnahme_wunsch_am": None, "aufnahme_pausiert_seit": None, "aufnahme_pause_fehler": None,
            "aufnahme_notbremse_am": None, "pause_von": None, "weiter_am": None, "bot_geht": False,
            **mehr}


EBEN, LANGE = JETZT - timedelta(seconds=3), JETZT - 5 * MINUTE


@pytest.mark.parametrize("status, normal", [("laeuft", "laeuft"), ("wartet_auf_einlass", "wartet")])
@pytest.mark.parametrize("felder, soll", [
    ({}, None),
    # Pause geklickt, noch nicht bestaetigt: es wird noch aufgenommen.
    ({"aufnahme_wunsch": "pause", "pause_von": EBEN}, None),
    ({"aufnahme_wunsch": "pause", "pause_von": LANGE}, "pruefen"),
    ({"aufnahme_wunsch": "pause", "pause_von": LANGE, "aufnahme_pausiert_seit": LANGE}, "pausiert"),
    ({"aufnahme_wunsch": "pause", "pause_von": EBEN, "aufnahme_pause_fehler": "nicht_bestaetigt"}, "pruefen"),
    ({"aufnahme_pausiert_seit": LANGE, "weiter_am": EBEN}, None),
    ({"aufnahme_pausiert_seit": LANGE, "weiter_am": LANGE}, "pruefen"),
    ({"aufnahme_pause_fehler": "weiter_nicht_bestaetigt"}, "pruefen"),
    ({"aufnahme_wunsch": "notbremse", "aufnahme_wunsch_am": EBEN}, None),
    ({"aufnahme_wunsch": "notbremse", "aufnahme_wunsch_am": LANGE}, "pruefen"),
    ({"aufnahme_wunsch": "notbremse", "aufnahme_wunsch_am": EBEN,
      "aufnahme_pause_fehler": "notbremse_nicht_bestaetigt"}, "pruefen"),
    ({"aufnahme_wunsch": "notbremse", "aufnahme_wunsch_am": LANGE, "aufnahme_notbremse_am": EBEN}, "beendet"),
    # Was fuer geplante Termine zaehlt, zaehlt hier nicht.
    ({"kein_bot": True, "beginn": LANGE}, None)])
def test_stand_in_aufnahme(status, normal, felder, soll):
    assert ui_termin_liste.stand_aus(_zeile(status, **felder), JETZT, False) == (soll or normal)


@pytest.mark.parametrize("status, soll", [
    ("fertig", "beendet"), ("fehlgeschlagen", "pruefen"), ("ohne_aufnahme", "ohne-aufnahme"),
    ("kein_link", "kein-link")])
def test_stand_ohne_bot_im_raum(status, soll):
    for mehr in ({}, {"kein_bot": True}, {"beginn": LANGE}, {"aufnahme_wunsch": "notbremse"}):
        assert ui_termin_liste.stand_aus(_zeile(status, **mehr), JETZT, False) == soll


@pytest.mark.parametrize("felder, gesperrt, soll", [
    ({}, False, "kommt"),
    ({"kein_bot": True}, False, "ohne-bot"),
    ({}, True, "ohne-bot"),
    ({"beginn": JETZT}, False, "kommt"),
    ({"beginn": JETZT - 2 * MINUTE}, False, "kommt"),
    ({"beginn": JETZT - 2 * MINUTE - timedelta(seconds=1)}, False, "pruefen"),
    ({"beginn": LANGE, "kein_bot": True}, False, "ohne-bot"),
    ({"beginn": LANGE}, True, "ohne-bot")])
def test_stand_geplant(felder, gesperrt, soll):
    assert ui_termin_liste.stand_aus(_zeile("geplant", **felder), JETZT, gesperrt) == soll


@pytest.mark.parametrize("status, felder", [
    ("ohne_aufnahme", {}), ("kein_link", {}), ("fehlgeschlagen", {}), ("geplant", {"kein_bot": True}),
    ("geplant", {})])
def test_stand_solange_der_bot_noch_entfernt_wird(status, felder):
    zeile = _zeile(status, bot_geht=True, **felder)
    assert ui_termin_liste.stand_aus(zeile, JETZT, False) == "pruefen"


# --- Stand aus der Datenbank --------------------------------------------------

def test_pausenzeiten_kommen_aus_der_datenbank(leer):
    """Klickzeiten stehen in termin_pausen, nicht in der Akte."""
    laeuft = {"beginn": JETZT - STUNDE, "status": "laeuft"}
    for uid, wunsch, seit, von, bis in (
            ("eben-pause", "pause", None, EBEN, None), ("lange-pause", "pause", None, LANGE, None),
            ("eben-weiter", "an", LANGE, LANGE, EBEN), ("lange-weiter", "an", LANGE, LANGE, LANGE + MINUTE)):
        _akte(uid, aufnahme_wunsch=wunsch, aufnahme_pausiert_seit=seit, aufnahme_wunsch_am=EBEN, **laeuft)
        _pause(uid, von, bis)
    assert [_stand(u) for u in ("eben-pause", "lange-pause", "eben-weiter", "lange-weiter")] == [
        "laeuft", "pruefen", "laeuft", "pruefen"]


def test_gesperrter_teilnehmer_heisst_ohne_bot(leer):
    _akte("frei")
    _teilnehmer("frei")
    _akte("zu")
    _teilnehmer("zu", "gesperrt")
    _akte("zu-begonnen", beginn=LANGE)
    _teilnehmer("zu-begonnen", "gesperrt")
    assert [_stand(u) for u in ("frei", "zu", "zu-begonnen")] == ["kommt", "ohne-bot", "ohne-bot"]


def test_sperre_nur_fragen_wenn_sie_zaehlt(leer, monkeypatch):
    gefragt = []
    monkeypatch.setattr(termin_akte, "hat_gesperrte", lambda uid: bool(gefragt.append(uid)))
    for status in termin_akte.ALLE_STATUS:
        _akte(status, status=status)
    _akte("ohne", kein_bot=True)
    _liste()
    assert gefragt == ["geplant"]


@pytest.mark.parametrize("fehler", [RuntimeError("geheim"), psycopg.OperationalError("geheim")])
def test_gescheiterte_sperrpruefung_trifft_nur_den_einen(leer, monkeypatch, caplog, fehler):
    def pruefen(uid):
        if uid == "kaputt":
            raise fehler
        return False
    monkeypatch.setattr(termin_akte, "hat_gesperrte", pruefen)
    for n, uid in enumerate(("a", "kaputt", "b")):
        _akte(uid, beginn=JETZT + (n + 1) * STUNDE, titel="Vertraulich")
    with caplog.at_level(logging.WARNING):
        daten = _liste()
    assert [e["stand"] for e in daten["eintraege"]] == ["kommt", "pruefen", "kommt"]
    assert (daten["gesamt"], daten["unvollstaendig"]) == (3, False)
    assert type(fehler).__name__ in caplog.text
    assert not [w for w in ("geheim", "Vertraulich", "kaputt") if w in caplog.text]


def _warnung(caplog):
    return [r.getMessage() for r in caplog.records if r.getMessage().startswith("Termine-Liste")]


def test_ohne_verbindung_wartet_nur_die_erste_pruefung(leer, monkeypatch, caplog):
    """Jede weitere wartete sonst wieder die volle Frist auf eine freie Verbindung."""
    gefragt = []

    def pruefen(uid):
        gefragt.append(uid)
        raise PoolTimeout("geheim")
    monkeypatch.setattr(termin_akte, "hat_gesperrte", pruefen)
    for uid in "abc":
        _akte(uid)
    assert [e["stand"] for e in _liste()["eintraege"]] == ["pruefen"] * 3 and gefragt == ["a"]
    assert _warnung(caplog) == ["Termine-Liste: Sperrpruefung 1-mal gescheitert (PoolTimeout), 2-mal nicht mehr gefragt"]


def test_gesamtfrist_der_sperrpruefungen(leer, monkeypatch, caplog):
    """Die zweite Frage haengt (Datenbank oder Verbindung): die Liste kommt trotzdem,
    und nach der Frist wird niemand mehr gefragt."""
    gefragt, weiter = [], threading.Event()

    def pruefen(uid):
        gefragt.append(uid)
        if uid == "b":
            weiter.wait(20)
        return False
    monkeypatch.setattr(termin_akte, "hat_gesperrte", pruefen)
    monkeypatch.setattr(ui_termin_liste, "GESAMTFRIST_S", 0.2)
    for uid in "abcd":
        _akte(uid)
    _akte("ohne", kein_bot=True)
    try:
        assert [e["stand"] for e in _liste()["eintraege"]] == [
            "kommt", "pruefen", "pruefen", "pruefen", "ohne-bot"]
        assert _warnung(caplog) == [
            "Termine-Liste: Sperrpruefung 1-mal gescheitert (Gesamtfrist), 2-mal nicht mehr gefragt"]
    finally:
        weiter.set()
        for t in threading.enumerate():
            if t.name == ui_termin_liste.FADEN:
                t.join(20)
    assert gefragt == ["a", "b"]


# --- Auswahl -------------------------------------------------------------------

def test_auswahl(leer):
    gestern = JETZT - timedelta(days=1)
    _akte("gestern-laeuft", beginn=gestern, status="laeuft")
    _akte("gestern-wartet", beginn=gestern + MINUTE, status="wartet_auf_einlass")
    _akte("gestern-fertig", beginn=gestern, status="fertig")
    _akte("abgesagt-laeuft", beginn=gestern + 2 * MINUTE, status="laeuft", abgesagt_am=JETZT)
    _akte("abgesagt-geplant", abgesagt_am=JETZT)
    _akte("eben-zu-ende", beginn=JETZT - STUNDE, ende=JETZT)
    _akte("fast-zu-ende", beginn=JETZT - STUNDE, ende=JETZT + timedelta(seconds=1))
    _akte("spaeter")
    _akte("fern-laeuft", beginn=JETZT + timedelta(days=9), status="laeuft")
    assert _uids() == ["gestern-laeuft", "gestern-wartet", "abgesagt-laeuft", "fast-zu-ende",
                       "spaeter", "fern-laeuft"]
    assert _stand("abgesagt-laeuft") == "laeuft"


BOT_DA = {"vexa_meeting_id": 7, "vexa_plattform": "jitsi", "vexa_native_id": "raum"}
VORBEI = {"beginn": JETZT - 3 * STUNDE}
BOT_GEHT = {"abgelehnt": {"status": "ohne_aufnahme"}, "ohne-link": {"status": "kein_link"},
            "gescheitert": {"status": "fehlgeschlagen"},
            "kein-bot": {"kein_bot": True}, "abgesagt": {"abgesagt_am": JETZT}}


def test_bot_noch_im_raum_haelt_den_termin(leer):
    """Auch nach dem Ende und nach einer Absage, bis der Taktgeber den Bot gestoppt hat."""
    for uid, felder in BOT_GEHT.items():
        _akte(uid, **VORBEI, **BOT_DA, **felder)
        _akte(uid + "-weg", **VORBEI, **felder)
        # Bot gestoppt, nur das Loeschen bei Vexa haengt noch: kein Alarm.
        _akte(uid + "-rest", **VORBEI, vexa_meeting_id=7, **felder)
    _akte("abgelehnt-abgesagt", **VORBEI, **BOT_DA, status="ohne_aufnahme", abgesagt_am=JETZT)
    # Hier gilt die Regel nicht: vorbei ist vorbei.
    for status in ("fertig", "geplant"):
        _akte(status, **VORBEI, **BOT_DA, status=status)
    assert sorted(_uids()) == sorted([*BOT_GEHT, "abgelehnt-abgesagt"])
    assert {e["stand"] for e in _liste()["eintraege"]} == {"pruefen"}
    # Zu steuern gibt es nichts mehr: der Klick fuehrt zur Akte.
    assert not [e for e in _liste()["eintraege"] if e["ziel"].endswith("/live")]


@pytest.mark.parametrize("loeschen_haengt", [False, True])
def test_kein_alarm_mehr_sobald_der_taktgeber_den_bot_gestoppt_hat(leer, monkeypatch, loeschen_haengt):
    lage = {"weg": False}

    def stoppen(plattform, native_id):
        if not lage["weg"]:
            raise vexa.VexaNichtErreichbar("weg")

    def loeschen(mid):
        if loeschen_haengt:
            raise vexa.VexaFehler("haengt")
    monkeypatch.setattr(vexa, "bot_stoppen", stoppen)
    monkeypatch.setattr(vexa, "meeting_loeschen", loeschen)
    _akte(status="laeuft", beginn=JETZT - MINUTE, **BOT_DA)
    termin_akte.aufnahme_beenden("u1", "Kunde hat abgelehnt")
    termin_takt._nachloeschen(JETZT)
    assert _stand() == "pruefen"
    lage["weg"] = True
    termin_takt._nachloeschen(JETZT)
    assert _stand() == "ohne-aufnahme"


def test_gescheitert_haelt_nur_bis_der_bot_gestoppt_ist(leer, monkeypatch):
    """`fehlgeschlagen` heisst auch: das Meeting fehlt in der Liste von Vexa. Der Bot kann da sein."""
    def fehlt(mid):
        raise vexa.VexaNichtGefunden("weg")
    gestoppt = []
    monkeypatch.setattr(vexa, "meeting_lesen", fehlt)
    monkeypatch.setattr(vexa, "bot_stoppen", lambda *a: gestoppt.append(a))
    monkeypatch.setattr(vexa, "meeting_loeschen", lambda mid: None)
    _akte(status="laeuft", **VORBEI, **BOT_DA)
    termin_takt._verfolgen(JETZT)
    assert server._q("select status from termin_akten")[0]["status"] == "fehlgeschlagen"
    assert _stand() == "pruefen"
    termin_takt._nachloeschen(JETZT)
    assert gestoppt == [("jitsi", "raum")] and _uids() == []


@pytest.mark.parametrize("jetzt, grenze", [
    (JETZT, datetime(2027, 1, 15, 23, tzinfo=timezone.utc)),
    # Der Tag ist der in Berlin: 23:30 UTC ist dort schon der naechste.
    (JETZT.replace(hour=23, minute=30), datetime(2027, 1, 16, 23, tzinfo=timezone.utc)),
    # Dazwischen wird die Uhr vor- bzw. zurueckgestellt.
    (datetime(2027, 3, 26, 12, tzinfo=timezone.utc), datetime(2027, 3, 29, 22, tzinfo=timezone.utc)),
    (datetime(2027, 10, 29, 12, tzinfo=timezone.utc), datetime(2027, 11, 1, 23, tzinfo=timezone.utc))])
def test_heute_und_drei_tage(leer, jetzt, grenze):
    _akte("letzter", beginn=grenze - MINUTE)
    _akte("erster-draussen", beginn=grenze)
    assert _uids(jetzt) == ["letzter"]


def test_ab_51_terminen_fehlt_etwas(leer):
    for n in reversed(range(50)):
        _akte(f"t{n:02}", beginn=JETZT + n * MINUTE)
    daten = _liste()
    assert (len(daten["eintraege"]), daten["gesamt"], daten["unvollstaendig"]) == (50, 50, False)
    _akte("t50", beginn=JETZT + 50 * MINUTE)
    daten = _liste()
    assert (len(daten["eintraege"]), daten["gesamt"], daten["unvollstaendig"]) == (50, 51, True)
    assert _uids() == [f"t{n:02}" for n in range(50)]


def test_wer_aufgenommen_wird_faellt_nie_heraus(leer):
    for n in range(50):
        _akte(f"t{n:02}", beginn=JETZT + n * MINUTE)
    spaet = {"beginn": JETZT + 5 * STUNDE}
    _akte("laeuft", status="laeuft", **spaet)
    daten = _liste()
    assert (len(daten["eintraege"]), daten["gesamt"], daten["unvollstaendig"]) == (50, 51, True)
    assert _uids() == [*(f"t{n:02}" for n in range(49)), "laeuft"]
    _akte("wartet", status="wartet_auf_einlass", **spaet)
    assert _uids() == [*(f"t{n:02}" for n in range(48)), "laeuft", "wartet"]
    _akte("wird-entfernt", status="ohne_aufnahme", **spaet, **BOT_DA)
    assert _uids() == [*(f"t{n:02}" for n in range(47)), "laeuft", "wartet", "wird-entfernt"]


# --- Form ------------------------------------------------------------------------

def test_leere_liste(leer):
    assert _liste() == {"eintraege": [], "gesamt": 0, "unvollstaendig": False}


def test_eintrag_wie_vereinbart(leer):
    _akte(SONDER_UID)
    weg = "/termine/abc%40example.test%232027-01-12T09%3A00%3A00%2B00%3A00"
    # Fest: aendert sich der Namensraum, hielte die App jeden Termin fuer einen neuen.
    soll = {"kennung": "95f9a5ff-697d-513c-971a-c43d265c324a", "titel": "Beratung",
            "beginn": "2027-01-12T13:00:00+00:00", "ende": "2027-01-12T14:00:00+00:00",
            "stand": "kommt", "ziel": weg}
    assert _liste() == {"eintraege": [soll], "gesamt": 1, "unvollstaendig": False}
    for status, stand in (("laeuft", "laeuft"), ("wartet_auf_einlass", "wartet")):
        server._q("update termin_akten set status = %s returning uid", (status,))
        assert _liste()["eintraege"] == [{**soll, "stand": stand, "ziel": weg + "/live"}]


def test_kennung_ohne_uid():
    kennungen = {ui_termin_liste.kennung(u) for u in ("u1", "U1", SONDER_UID)}
    assert len(kennungen) == 3
    assert all(re.fullmatch(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", k) for k in kennungen)


@pytest.mark.parametrize("titel, thema, soll", [
    ("Beratung", "Thema", "Beratung"), (None, "Thema", "Thema"), (" \n ", "Thema", "Thema"),
    (None, None, "Kundentermin"), ("", " ", "Kundentermin"),
    ("Zeile 1\r\n\tZeile  2", None, "Zeile 1 Zeile 2"), ("x" * 130, None, "x" * 120)])
def test_titel(leer, titel, thema, soll):
    _akte(titel=titel, thema=thema)
    assert _liste()["eintraege"][0]["titel"] == soll


# --- Route -----------------------------------------------------------------------

def _bald(uid="u1", **spalten):
    return _akte(uid, beginn=datetime.now(timezone.utc) + 5 * MINUTE, **spalten)


def test_route_antwortet_json_trotz_catchall(leer, als):
    _bald(SONDER_UID)
    for rolle in ("freigeben", "lesen"):
        ich = als(rolle)
        antwort = _get(ich, APP)
        assert antwort.status_code == 200
        assert antwort.headers["content-type"] == "application/json"
        assert antwort.headers["cache-control"] == "no-store"
        daten = antwort.json()
        assert daten["gesamt"] == 1 and daten["eintraege"][0]["stand"] == "kommt"
        akte = _get(ich, APP, pfad=daten["eintraege"][0]["ziel"])
        assert akte.status_code == 200 and "<h1>Beratung</h1>" in akte.text


def test_ziel_der_aufnahme_ist_die_steuerseite(leer, als):
    _bald(status="laeuft")
    ich = als("freigeben")
    seite = _get(ich, APP, pfad=_get(ich, APP).json()["eintraege"][0]["ziel"])
    assert seite.status_code == 200 and "Notbremse" in seite.text


def test_ohne_zugang_keine_daten(leer, als):
    _bald(titel="Vertraulich")
    schmal = _get(als("kalender"), APP)
    assert schmal.status_code == 403 and "Vertraulich" not in schmal.text
    ohne = _get(APP)
    assert (ohne.status_code, ohne.headers["location"], ohne.text) == (303, "/login", "")
    assert ohne.headers["x-vibemind-grund"] == "nicht-angemeldet"


@pytest.mark.parametrize("fehler", [psycopg.OperationalError("geheim"), PoolTimeout("geheim"),
                                    psycopg.errors.UndefinedTable("geheim"), RuntimeError("geheim")])
def test_datenbankfehler_ist_nie_eine_leere_liste(als, monkeypatch, fehler):
    def kaputt(sql, params=()):
        raise fehler
    ich = als("freigeben")
    monkeypatch.setattr(server, "_q", kaputt)
    antwort = _get(ich, APP)
    assert antwort.status_code >= 500
    assert "eintraege" not in antwort.text and "geheim" not in antwort.text
