"""Das Ja gegen ECHTES SQL: Anspruch, Auftrag, Sicherungspunkt und Statuswechsel laufen wirklich in einer Transaktion.

NUR IN DER CI lauffaehig (Postgres mit db/video-uebergabe.sql fuer sales_test) und nur mit der Umgebungsvariable
SALES_TEST_AUFTRAG_STANDIN=1, die ausschliesslich .github/workflows/tests.yml setzt: ohne sie wird das ganze Modul
uebersprungen und nichts angelegt, auch nicht gegen eine Entwickler-DB ohne Auftragsbuch. Im Unterschied zu test_video_uebergabe.py
ersetzt hier NICHTS `auftrag_buch.anlegen`: der echte Code ruft `auftrag.sales_anlegen`. Das Auftragsbuch gibt es in
keiner Test-DB, darum legt dieses Modul ein Test-Schema `auftrag` aus tests/auftrag_standin.sql an (gleiche Namen,
Signaturen und Fehlertexte wie 096/098 in vibemind-os) und wirft es am Ende weg.

Schutz, alles zusammen: (1) die Umgebungsvariable, (2) das Test-Schema `sales_test`, (3) das Schema `auftrag`
existiert entweder nicht oder traegt die Marke dieses Ersatzes. Existiert ein anderes `auftrag` (ein echtes
Auftragsbuch), wird ALLES uebersprungen und nichts angefasst. Der Ersatz wird im `finally` der Fixture entfernt.
"""
import json
import os
from pathlib import Path

import psycopg
import pytest

os.environ["SALES_DB_SCHEMA"] = "sales_test"

import auftrag_buch  # noqa: E402
import kurzvideo_konzept  # noqa: E402
import server  # noqa: E402
import video_konzept  # noqa: E402
import video_uebergabe as vu  # noqa: E402

SCHALTER = "SALES_TEST_AUFTRAG_STANDIN"
MARKE = "TEST-STANDIN fuer video_uebergabe (kein echtes Auftragsbuch)"
SQL = Path(__file__).with_name("auftrag_standin.sql")
TAGESGRENZE = "Heute sind schon zwei Videos bestellt – morgen wieder."


@pytest.fixture(scope="module", autouse=True)
def standin():
    if os.environ.get(SCHALTER) != "1":
        pytest.skip(f"nur in der CI: {SCHALTER}=1 setzt allein der Workflow")
    if server.SCHEMA != "sales_test":
        pytest.skip("nur gegen das Test-Schema sales_test")
    vorhanden = server._q("select obj_description(oid, 'pg_namespace') as c from pg_namespace "
                          "where nspname = 'auftrag'")
    if vorhanden and vorhanden[0]["c"] != MARKE:
        pytest.skip("Schema `auftrag` gehoert einem echten Auftragsbuch - nichts angefasst")
    try:
        with server.pool.connection() as conn:
            conn.execute("drop schema if exists auftrag cascade")    # nur der eigene Ersatz kann hier stehen
            conn.execute(SQL.read_text(encoding="utf-8"))
        yield
    finally:                                                          # auch nach einem Fehler beim Anlegen oder Testen
        with server.pool.connection() as conn:
            conn.execute("drop schema if exists auftrag cascade")


@pytest.fixture(autouse=True)
def sauber(monkeypatch):
    with server.pool.connection() as conn:
        conn.execute("truncate sales_test.video_uebergabe")
        conn.execute("truncate auftrag.auftraege")
        conn.execute("update auftrag.test_modus set modus = 'ok'")
    monkeypatch.setenv("MARKETING_MANDANT", "fin2gether")
    monkeypatch.delenv("MARKETING_MANDANTEN_ERLAUBT", raising=False)
    monkeypatch.setenv("LADEN_PRAEFIX", "ivan")
    yield


def modus(wert):
    server._q("update auftrag.test_modus set modus = %s returning modus", (wert,))


def konzept(**ueber):
    k = {
        "thema": "KI im Vertrieb", "zielgruppe": "Entscheider 34+", "minuten": 4,
        "hook": "Was kostet ein verlorener Lead?", "kernaussage": "Wer früh antwortet, gewinnt.",
        "stufen": [
            {"name": "Problem", "szenen": [{"kurz": f"Szene {i}", "bildart": "slide"} for i in range(4)]},
            {"name": "Lösung", "szenen": [{"kurz": f"Szene {i}", "bildart": "clip", "notiz": "n"}
                                         for i in range(4, 8)]},
        ],
        "abschluss": "Jetzt anfragen.", "auftrag": None, "firma": "fin2gether",
        "pfad": "knowledge/Konzepte/ki.html", "name": "ki",
    }
    k.update(ueber)
    return k


def vorbereiten():
    k = konzept()
    assert vu.anlegen(k, video_konzept.block_hash(k))[1] is None
    return str(server._q("select id from video_uebergabe")[0]["id"])


def uebergabe(kennung):
    return server._q("select * from video_uebergabe where id = %s", (kennung,))[0]


def auftraege():
    return server._q("select * from auftrag.auftraege order by angelegt")


def zwei_videos_heute():
    for _ in range(2):
        server._q("insert into auftrag.auftraege (von, an, laden, mandant, art) "
                  "values ('sales', 'marketing', 'ivan', 'fin2gether', 'video') returning id")


def test_standin_hat_die_echte_signatur():
    # Der Ersatz wird so aufgerufen wie das echte Auftragsbuch: auftrag_buch.anlegen -> auftrag.sales_anlegen(...)
    aid = auftrag_buch.anlegen(server._q, "ivan", "fin2gether", "video", {"x": 1})
    assert len(aid) == 36 and len(auftraege()) == 1


def test_erfolg_bestaetigt_und_der_auftrag_existiert(monkeypatch):
    kennung = vorbereiten()
    art, wert = vu.bestaetigen(kennung, "mira")
    assert art == "ok"
    (a,) = auftraege()
    assert str(a["id"]) == wert["id"] and wert["auftrag"] == wert["id"][:8]
    assert (a["von"], a["an"], a["laden"], a["mandant"], a["art"]) == ("sales", "marketing", "ivan", "fin2gether", "video")
    assert a["eingabe"]["von"] == "rowboat" and a["eingabe"]["uebergabe"] == kennung
    assert a["eingabe"]["konzept"] == konzept()
    z = uebergabe(kennung)
    assert z["status"] == "bestaetigt" and str(z["auftrag_id"]) == str(a["id"]) and z["entschieden_von"] == "mira"


def test_tagesgrenze_rollt_den_auftrag_zurueck_und_die_uebergabe_bleibt_offen():
    kennung = vorbereiten()
    zwei_videos_heute()
    assert vu.bestaetigen(kennung, "mira") == ("abgelehnt", TAGESGRENZE)
    assert len(auftraege()) == 2                                  # nichts dazugekommen
    z = uebergabe(kennung)
    assert z["status"] == "offen" and z["fehler"] == TAGESGRENZE            # Update nach dem abgebrochenen Statement ging
    assert z["entschieden_von"] is None and z["auftrag_id"] is None
    server._q("delete from auftrag.auftraege where id = (select id from auftrag.auftraege limit 1) returning id")
    assert vu.bestaetigen(kennung, "mira")[0] == "ok"             # am naechsten Tag (hier: Platz frei) klappt es
    assert uebergabe(kennung)["fehler"] is None


def test_allgemeine_ablehnung_des_buchs_ist_eine_ablehnung():
    kennung = vorbereiten()
    modus("ablehnung")
    assert vu.bestaetigen(kennung, "mira") == ("abgelehnt", "Das Auftragsbuch hat den Auftrag nicht angenommen.")
    assert auftraege() == [] and uebergabe(kennung)["status"] == "offen"


def test_fehlende_rechte_sind_ein_ausfall_keine_ablehnung():
    kennung = vorbereiten()
    modus("rechte")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        vu.bestaetigen(kennung, "mira")
    z = uebergabe(kennung)
    assert z["status"] == "offen" and z["fehler"] is None and auftraege() == []


def test_ausfall_nach_dem_insert_im_auftragsbuch_nimmt_beides_zurueck():
    kennung = vorbereiten()
    modus("ausfall_nach_insert")
    with pytest.raises(psycopg.errors.DivisionByZero):
        vu.bestaetigen(kennung, "mira")
    z = uebergabe(kennung)
    assert auftraege() == [] and z["status"] == "offen" and z["entschieden_von"] is None and z["fehler"] is None


def test_ausfall_nach_dem_auftrag_beim_statuswechsel_nimmt_beides_zurueck():
    """Der Auftrag ist angelegt, der Sicherungspunkt freigegeben - erst der letzte Update scheitert."""
    kennung = vorbereiten()
    with server.pool.connection() as conn:
        conn.execute("alter table sales_test.video_uebergabe "
                     "add constraint test_nie_bestaetigt check (status <> 'bestaetigt')")
    try:
        with pytest.raises(psycopg.errors.CheckViolation):
            vu.bestaetigen(kennung, "mira")
    finally:
        with server.pool.connection() as conn:
            conn.execute("alter table sales_test.video_uebergabe drop constraint if exists test_nie_bestaetigt")
    z = uebergabe(kennung)
    assert auftraege() == []
    assert z["status"] == "offen" and z["auftrag_id"] is None and z["entschieden_von"] is None


def test_ausfall_im_python_nach_der_anlage_nimmt_beides_zurueck(monkeypatch):
    kennung = vorbereiten()
    echt = auftrag_buch.anlegen

    def danach(*args, **kw):
        echt(*args, **kw)
        raise RuntimeError("nach dem Auftrag")

    monkeypatch.setattr(auftrag_buch, "anlegen", danach)
    with pytest.raises(RuntimeError):
        vu.bestaetigen(kennung, "mira")
    assert auftraege() == [] and uebergabe(kennung)["status"] == "offen"
    monkeypatch.setattr(auftrag_buch, "anlegen", echt)
    assert vu.bestaetigen(kennung, "mira")[0] == "ok" and len(auftraege()) == 1      # Wiederholen: genau ein Auftrag


def test_doppeltes_ja_legt_genau_einen_auftrag_an():
    kennung = vorbereiten()
    assert vu.bestaetigen(kennung, "mira")[0] == "ok"
    assert vu.bestaetigen(kennung, "mira")[0] == "entschieden"
    assert len(auftraege()) == 1


def test_gespeichertes_konzept_geht_unveraendert_in_den_auftrag():
    kennung = vorbereiten()
    vu.bestaetigen(kennung, "mira")
    (a,) = auftraege()
    assert json.dumps(a["eingabe"]["konzept"], sort_keys=True) == json.dumps(konzept(), sort_keys=True)


# --- Werkbank im Selbstlauf (10.12.2026): die Annahme legt sofort den Auftrag an, alles gegen echtes SQL ----------

URL = "/api/auftraege/video"
ANZEIGE = "https://marketing.example:8443"


@pytest.fixture
def annahme(monkeypatch):
    """Die echte Annahme (ui.app) gegen echtes video_uebergabe und den Ersatz des Auftragsbuchs. Nur die Pruefung des
    Rowboat-Schluessels ist ersetzt (die Schluesseltabelle ist hier nicht Thema)."""
    from starlette.testclient import TestClient
    import ui
    import ui_freigabe_api
    monkeypatch.setattr(ui_freigabe_api, "_herkunft", lambda request: "rowboat")
    monkeypatch.setattr(ui, "UI_SESSION_SECRET", "test-geheimnis-nur-fuer-die-suite")
    monkeypatch.setenv(vu.MARKETING_ANZEIGE_ENV, ANZEIGE)
    return TestClient(ui.app, headers={"host": "127.0.0.1:8791"})


def rumpf(k=None):
    k = konzept() if k is None else k
    return {"thema": k["thema"], "minuten": k["minuten"], "zielgruppe": k["zielgruppe"],
            "beschreibung": video_konzept.beschreibung_aus(k), "konzept": k}


def schicken(annahme, k=None):
    return annahme.post(URL, json=rumpf(k), headers={"Authorization": "Bearer egal"})


def stand(aid, wert):
    server._q("update auftrag.auftraege set stand = %s where id = %s returning id", (wert, aid))


def test_standin_eigene_hat_die_echte_signatur():
    aid = auftrag_buch.anlegen(server._q, "ivan", "fin2gether", "video", {"x": 1})
    (a,) = auftrag_buch.eigene(server._q, "ivan", ["offen"])
    assert a["id"] == aid and a["stand"] == "offen"
    assert auftrag_buch.eigene(server._q, "ivan", ["fertig"]) == []
    assert auftrag_buch.eigene(server._q, "anderer", ["offen"]) == []


def test_annahme_legt_sofort_den_auftrag_an(annahme):
    r = schicken(annahme)
    assert r.status_code == 200
    (a,) = auftraege()
    aid = str(a["id"])
    assert r.json() == {"status": "angelegt", "auftrag": aid[:8], "marke": os.environ["MARKETING_MANDANT"],
                        "link": f"{ANZEIGE}/oberflaeche/werkbank/{aid}"}
    (z,) = server._q("select * from video_uebergabe")
    assert z["status"] == "bestaetigt" and str(z["auftrag_id"]) == aid and z["entschieden_von"] == "rowboat"
    assert a["eingabe"]["uebergabe"] == str(z["id"]) and a["art"] == "video"


def test_annahme_doppelt_409_mit_link(annahme):
    assert schicken(annahme).status_code == 200
    (a,) = auftraege()
    aid = str(a["id"])
    stand(aid, "werkbank")
    r = schicken(annahme)
    assert r.status_code == 409
    assert r.json() == {"fehler": f"Dieses Konzept läuft schon als Auftrag {aid[:8]}.",
                        "link": f"{ANZEIGE}/oberflaeche/werkbank/{aid}"}
    assert len(auftraege()) == 1                                          # kein zweiter Auftrag
    assert server._q("select count(*) as n from video_uebergabe")[0]["n"] == 1


def test_annahme_nach_ende_wieder_erlaubt(annahme):
    assert schicken(annahme).status_code == 200
    stand(str(auftraege()[0]["id"]), "fertig")
    r = schicken(annahme)
    assert r.status_code == 200 and r.json()["status"] == "angelegt"
    assert len(auftraege()) == 2


def test_annahme_abgelehnt_wird_verworfen(annahme):
    modus("ablehnung")
    r = schicken(annahme)
    satz = "Das Auftragsbuch hat den Auftrag nicht angenommen."
    assert r.status_code == 409 and r.json() == {"fehler": satz}
    (z,) = server._q("select * from video_uebergabe")
    assert z["status"] == "verworfen" and z["fehler"] == satz and auftraege() == []
    modus("ok")
    assert schicken(annahme).status_code == 200                           # ein neuer Versuch ist moeglich


def test_annahme_tagesgrenze_429(annahme):
    zwei_videos_heute()
    r = schicken(annahme)
    assert r.status_code == 429 and r.json() == {"fehler": TAGESGRENZE}
    (z,) = server._q("select * from video_uebergabe")
    assert z["status"] == "offen" and z["fehler"] == TAGESGRENZE and len(auftraege()) == 2   # wartet, nicht verworfen
    assert vu.nachholen()[0]["ergebnis"] == "abgelehnt"                   # derselbe Tag: weiter offen
    assert server._q("select status from video_uebergabe")[0]["status"] == "offen"
    server._q("update auftrag.auftraege set angelegt = angelegt - interval '1 day' returning id")   # naechster Tag
    (e,) = vu.nachholen()
    assert e["ergebnis"] == "ok" and len(auftraege()) == 3
    (z,) = server._q("select * from video_uebergabe")
    assert z["status"] == "bestaetigt" and z["fehler"] is None and str(z["auftrag_id"]) == str(auftraege()[-1]["id"])


def test_annahme_stoerung_bleibt_offen_503(annahme):
    modus("rechte")
    r = schicken(annahme)
    assert r.status_code == 503 and r.json() == {"fehler": vu.SATZ_NICHT_EINGERICHTET}
    (z,) = server._q("select * from video_uebergabe")
    assert z["status"] == "offen" and z["fehler"] is None and auftraege() == []
    modus("ok")
    (e,) = vu.nachholen()                                                 # der Bote heilt es im naechsten Takt
    assert e["ergebnis"] == "ok" and len(auftraege()) == 1
    assert server._q("select status from video_uebergabe")[0]["status"] == "bestaetigt"


# --- Kurzvideo (Stufe 4): derselbe Weg durch dieselbe Tabelle -------------------------------------------------------

def kurzvideo_schicken(annahme, **ueber):
    datei = Path(__file__).with_name("kurzvideo_vektoren.json")
    k = {**json.loads(datei.read_text(encoding="utf-8"))["basis"], **ueber}
    return annahme.post("/api/auftraege/kurzvideo", headers={"Authorization": "Bearer egal"}, json={
        "thema": k["thema"], "zielgruppe": k["zielgruppe"], "sekunden": k["sekunden"], "kurzvideo": k,
        "pfad": "knowledge/Konzepte/Reel.html", "name": "Reel"})


def test_kurzvideo_legt_an_und_schuetzt_doppelt(annahme, monkeypatch):
    monkeypatch.setenv(kurzvideo_konzept.AN_ENV, "an")
    assert kurzvideo_schicken(annahme).status_code == 200
    (a,) = auftraege()
    (z,) = server._q("select * from video_uebergabe")
    assert a["art"] == "video" and a["eingabe"]["kurzvideo"] == z["konzept"]["kurzvideo"]
    assert a["eingabe"]["kurzvideo"]["pfad"] == "knowledge/Konzepte/Reel.html" and "konzept" not in a["eingabe"]
    assert a["eingabe"]["konzept_sha"] == z["konzept_sha"] and a["eingabe"]["uebergabe"] == str(z["id"])
    assert z["status"] == "bestaetigt" and str(z["auftrag_id"]) == str(a["id"])
    assert kurzvideo_schicken(annahme, auftrag="0badc0de").status_code == 409
    assert len(auftraege()) == 1


def test_kurzvideo_an_der_tagesgrenze_holt_der_bote_nach(annahme, monkeypatch):
    monkeypatch.setenv(kurzvideo_konzept.AN_ENV, "an")
    zwei_videos_heute()
    assert kurzvideo_schicken(annahme).status_code == 429
    server._q("update auftrag.auftraege set angelegt = angelegt - interval '1 day' returning id")   # naechster Tag
    monkeypatch.delenv(kurzvideo_konzept.AN_ENV)                     # ausgeschaltet: bleibt offen, nichts angelegt
    (e,) = vu.nachholen()
    (z,) = server._q("select status, fehler from video_uebergabe")
    assert e["satz"] == z["fehler"] == kurzvideo_konzept.SATZ_AUS and z["status"] == "offen" and len(auftraege()) == 2
    monkeypatch.setenv(kurzvideo_konzept.AN_ENV, "an")
    (e,) = vu.nachholen()
    assert e["ergebnis"] == "ok" and "kurzvideo" in auftraege()[-1]["eingabe"]


def test_nachholen_echt_oeffnet_abgelaufene_in_derselben_transaktion():
    kennung = vorbereiten()
    server._q("update video_uebergabe set status = 'abgelaufen', erstellt_am = now() - interval '3 days' "
              "where id = %s returning id", (kennung,))
    modus("ausfall_nach_insert")
    (e,) = vu.nachholen(alte_tage=14)
    assert e["ergebnis"] == "stoerung"
    assert uebergabe(kennung)["status"] == "abgelaufen" and auftraege() == []   # alles zurueck, auch das Oeffnen
    modus("ok")
    (e,) = vu.nachholen(alte_tage=14)
    assert e["ergebnis"] == "ok" and uebergabe(kennung)["status"] == "bestaetigt" and len(auftraege()) == 1
