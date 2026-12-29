"""Mitschriften fuer Rowboat: db/rowboat-mitschriften.sql, rowboat_mitschriften.py, Schritt im Takt.

Die CI und scripts/testdb-wegwerf.ps1 spielen das Skript auf sales_test ein. Selbst spielen es nur die
Tests mit der Fixture `wegwerf` ein, und nur mit SALES_TEST_WEGWERF_DB=1 (setzen allein die beiden).
Alle Namen und Inhalte sind erfunden."""
import json
import logging
import os
import re
import uuid
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg
import pytest

os.environ["SALES_DB_SCHEMA"] = "sales_test"
import kurs_mitschrift  # noqa: E402
import mitschrift_bericht  # noqa: E402
import mitschrift_einordnung  # noqa: E402
import neu_auswertung  # noqa: E402
import rowboat_mitschriften as rm  # noqa: E402
import server  # noqa: E402
import termin_akte  # noqa: E402
import termin_takt  # noqa: E402

WURZEL = Path(__file__).resolve().parents[2]
SKRIPT = WURZEL / "db" / "rowboat-mitschriften.sql"
JETZT = datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc)
BEGINN = datetime(2026, 12, 28, 9, 0, tzinfo=timezone.utc)
FELDER = {"kurzfassung", "entscheidungen", "zusagen_eigene", "zusagen_andere", "naechste_schritte",
          "offene_fragen", "themen", "ideen", "beteiligte"}
AUSWERTUNG = {
    "art": "kundentermin",
    "kurzfassung": "Es ging um die Planung.",
    "verlauf": [{"thema": "Planung", "inhalt": "Der Ablauf steht.", "von": 0, "bis": 4}],
    "entscheidungen": [{"text": "Start im Januar", "segment": 3}],
    "painpoints": [{"zitat": "GEHEIM-ZITAT", "zeit": "00:10", "sprecher": "Gast", "bedeutung": "GEHEIM-GRUND"}],
    "ziele": ["GEHEIM-ZIEL"], "fakten": ["GEHEIM-FAKT"], "einwaende": ["GEHEIM-EINWAND"],
    "ideen": ["Kurze Videos"],
    "zusagen_felix": [{"text": "Schickt die Unterlagen", "datum": "2027-01-05", "segment": 1}],
    "zusagen_kunde": [{"text": "Prüft den Entwurf", "segment": 2}],
    "naechste_schritte": [{"text": "Termin finden", "datum": None}],
    "beteiligte": ["Gast - Leitung"], "offene_fragen": ["Welcher Raum?"],
    "stimmung": "GEHEIM-STIMMUNG", "ergebnis": {"was": "GEHEIM-ERGEBNIS"},
    "felder": {"title": "GEHEIM-FELD"},
}


# --- Skript, ohne Datenbank -----------------------------------------------------------------------

def _anweisungen():
    return " ".join(re.sub(r"(?m)--.*$|^\\.*$", "", SKRIPT.read_text(encoding="utf-8")).split())


def test_skript_ist_nicht_eingespielt_markiert_und_laeuft_in_einer_transaktion():
    assert "NICHT EINGESPIELT, einspielen darf der Betreiber nach eigenem Ja" in SKRIPT.read_text(encoding="utf-8")
    text = _anweisungen()
    assert text.startswith("begin;") and text.endswith("commit;")
    assert text.index("raise exception") < text.index("create table if not exists")
    assert "revoke all on %I.rowboat_mitschriften, %I.rowboat_mitschriften_aus from sales_app" in text


def test_ci_spielt_das_skript_zweimal_ein():
    workflow = (WURZEL / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8")
    assert re.search(r"for lauf in 1 2; do\s+psql [^\n]*\\\s*\n\s*-v schema=sales_test "
                     r"-f db/rowboat-mitschriften\.sql\s*\n\s*done", workflow)


def test_compose_reicht_den_schalter_nur_an_den_taktgeber():
    compose = (WURZEL / "docker-compose.yml").read_text(encoding="utf-8")
    assert compose.count("${ROWBOAT_MITSCHRIFTEN:-}") == 1
    dienst = compose[compose.index("\n  sales-termine:"):]
    dienst = dienst[:re.search(r"\n  [a-z][\w-]*:\n", dienst[1:]).start() + 1]
    assert "ROWBOAT_MITSCHRIFTEN: ${ROWBOAT_MITSCHRIFTEN:-}" in dienst
    assert "\nROWBOAT_MITSCHRIFTEN=\n" in (WURZEL / ".env.example").read_text(encoding="utf-8")


# --- Skript, mit Datenbank ------------------------------------------------------------------------

def _einspielen(schema):
    """Das Skript ausfuehren, wie psql es mit -v schema=<schema> taete."""
    text = SKRIPT.read_text(encoding="utf-8").replace(":'schema'", f"'{schema}'").replace(':"schema"', f'"{schema}"')
    with psycopg.connect(os.environ["SALES_DB_URL"], autocommit=True) as conn:
        conn.execute(re.sub(r"(?m)^\\.*$", "", text))


@pytest.fixture
def wegwerf():
    if os.environ.get("SALES_TEST_WEGWERF_DB") != "1":
        pytest.skip("braucht die Wegwerf-Postgres (SALES_TEST_WEGWERF_DB=1 setzen nur CI und testdb-wegwerf.ps1)")


def test_skript_ist_wiederholbar(wegwerf, leer):
    _mitschrift("a@x")
    lernend = _lead()
    b = _mitschrift("b@x", rubrik="Kurse", kurs_lead_id=lernend)
    _loeschantrag(lernend)
    assert rm.abgleichen(JETZT) == 1
    vorher = _zeilen()
    for _ in range(2):
        _einspielen("sales_test")
    assert _zeilen() == vorher and _vermerkt() == {b}


def test_skript_weist_andere_schemas_ab(wegwerf):
    fremd = "sales_probe_fremd"
    with psycopg.connect(os.environ["SALES_DB_URL"], autocommit=True) as conn:
        conn.execute(f"create schema {fremd}")
        try:
            conn.execute(f"create table {fremd}.termin_mitschriften (id uuid primary key)")
            with pytest.raises(psycopg.errors.RaiseException, match="nur fuer die Schemas"):
                _einspielen(fremd)
            assert conn.execute(f"select to_regclass('{fremd}.rowboat_mitschriften')").fetchone() == (None,)
        finally:
            conn.execute(f"drop schema {fremd} cascade")


def _rechte(tabelle):
    return [r for r in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")
            if server._q("select has_table_privilege('sales_app', %s, %s) as d", (f"sales_test.{tabelle}", r))[0]["d"]]


def test_spalten_und_rechte(leer):
    spalten = server._q(
        "select column_name as n, data_type as t, is_nullable as l from information_schema.columns "
        "where table_schema = 'sales_test' and table_name = 'rowboat_mitschriften' order by ordinal_position")
    assert [(s["n"], s["t"], s["l"]) for s in spalten] == [
        ("mitschrift_id", "uuid", "NO"), ("titel", "text", "NO"), ("beginn", "timestamp with time zone", "NO"),
        ("art", "text", "NO"), ("inhalt", "jsonb", "NO"), ("handbuch", "boolean", "NO"), ("stand", "text", "NO"),
        ("aktualisiert_am", "timestamp with time zone", "NO")]
    assert _rechte("rowboat_mitschriften") == ["SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE"]


def test_vermerk_traegt_nur_kennung_und_zeit(leer):
    spalten = server._q(
        "select column_name as n, data_type as t, is_nullable as l from information_schema.columns "
        "where table_schema = 'sales_test' and table_name = 'rowboat_mitschriften_aus' order by ordinal_position")
    assert [(s["n"], s["t"], s["l"]) for s in spalten] == [
        ("mitschrift_id", "uuid", "NO"), ("seit", "timestamp with time zone", "NO")]
    assert _rechte("rowboat_mitschriften_aus") == ["SELECT", "INSERT", "TRUNCATE"]


# --- inhalt_aus -----------------------------------------------------------------------------------

def test_inhalt_nimmt_genau_die_vereinbarten_felder():
    assert rm.inhalt_aus(AUSWERTUNG) == {
        "kurzfassung": "Es ging um die Planung.",
        "entscheidungen": ["Start im Januar"],
        "zusagen_eigene": [{"text": "Schickt die Unterlagen", "datum": "2027-01-05"}],
        "zusagen_andere": [{"text": "Prüft den Entwurf", "datum": None}],
        "naechste_schritte": [{"text": "Termin finden", "datum": None}],
        "offene_fragen": ["Welcher Raum?"],
        "themen": [{"thema": "Planung", "inhalt": "Der Ablauf steht."}],
        "ideen": ["Kurze Videos"],
        "beteiligte": ["Gast - Leitung"]}


def test_inhalt_ohne_wortlaut_und_einschaetzung():
    text = json.dumps(rm.inhalt_aus(AUSWERTUNG))
    assert "GEHEIM" not in text
    for schluessel in ("painpoints", "stimmung", "segment", "von", "bis", "felder", "einwaende", "ziele", "fakten"):
        assert f'"{schluessel}"' not in text


@pytest.mark.parametrize("kaputt", [None, 7, True, "", [], {}, [None, 3.5, [], {"x": 1}], {"text": None}])
def test_inhalt_uebersteht_fehlende_und_kaputte_felder(kaputt):
    leer = rm.inhalt_aus({})
    assert set(leer) == FELDER and leer["kurzfassung"] == "" and not any(leer.values())
    aus = rm.inhalt_aus({schluessel: kaputt for schluessel in AUSWERTUNG})
    assert set(aus) == FELDER and isinstance(aus["kurzfassung"], str)
    for feld in ("entscheidungen", "offene_fragen", "ideen", "beteiligte"):
        assert all(isinstance(x, str) and x for x in aus[feld])
    for feld in ("zusagen_eigene", "zusagen_andere", "naechste_schritte"):
        assert all(set(x) == {"text", "datum"} and x["text"] for x in aus[feld])
    assert all(set(x) == {"thema", "inhalt"} for x in aus["themen"])


def test_inhalt_datum_nur_als_echter_tag():
    schritte = [{"text": str(n), "datum": d} for n, d in enumerate(
        ["2027-02-28", "2027-02-30", "28.02.2027", "bald", 20270228, "2027-02-28T10:00"])]
    assert [s["datum"] for s in rm.inhalt_aus({"naechste_schritte": schritte})["naechste_schritte"]] == [
        "2027-02-28", None, None, None, None, None]


# --- abgleichen -----------------------------------------------------------------------------------

@pytest.fixture
def leer(monkeypatch, tmp_path):
    assert server.SCHEMA == "sales_test"
    monkeypatch.setenv(rm.SCHALTER, "an")
    monkeypatch.setenv("MITSCHRIFTEN_PFAD", str(tmp_path / "keine-ablage"))
    monkeypatch.setattr(rm, "_letzter", None)

    def raeumen():
        with server.pool.connection() as conn:
            conn.execute("truncate sales_test.termin_akten, sales_test.activities, sales_test.drafts, "
                         "sales_test.leads cascade")
            conn.execute("truncate compliance_test.sperrliste")
    raeumen()
    yield
    raeumen()


def _mitschrift(uid, status="fertig", rubrik="Kundentermine", titel="Planung", thema=None, auswertung=AUSWERTUNG,
                **spalten):
    server._q("insert into termin_akten (uid, herkunft, beginn, ende, titel, thema, status) "
              "values (%s, 'sales-claw', %s, %s, %s, %s, 'fertig')",
              (uid, BEGINN, BEGINN + timedelta(hours=1), titel, thema))
    werte = {"uid": uid, "segmente": json.dumps([{"sprecher": "Gast", "beginn": BEGINN.isoformat(),
                                                  "text": "Wir reden heute über die Planung.", "sprache": "de"}]),
             "auswertung_status": status, "rubrik": rubrik, "auswertung_am": BEGINN,
             "auswertung_json": None if auswertung is None else json.dumps(auswertung), **spalten}
    return str(server._q(f"insert into termin_mitschriften ({', '.join(werte)}) "
                         f"values ({', '.join(['%s'] * len(werte))}) returning id", tuple(werte.values()))[0]["id"])


def _setzen(uid, **spalten):
    assert server._q(f"update termin_mitschriften set {', '.join(f'{n} = %s' for n in spalten)} "
                     "where uid = %s returning id", (*spalten.values(), uid))


def _lead(mail="gast@example.org"):
    return str(server._q("insert into leads (name, email) values ('Gast Probe', %s) returning id",
                         (mail,))[0]["id"])


def _teilnehmer(uid, adresse="gast@example.org"):
    server._q("insert into termin_teilnehmer (uid, adresse, name, rolle) values (%s, %s, 'Gast', 'gast')",
              (uid, adresse))


def _sperren(adresse="gast@example.org"):
    server._q("select compliance_test.sperren(%s, 'test', 'probe')", (f"email:{adresse}",))


def _zeilen():
    return {str(z["mitschrift_id"]): z for z in server._q("select * from rowboat_mitschriften")}


def _vermerkt():
    return {str(z["mitschrift_id"]) for z in server._q("select mitschrift_id from rowboat_mitschriften_aus")}


def _loeschantrag(lead):
    antwort = json.loads(server.loeschantrag_vermerken(lead, "Telefonat"))
    assert "vermerkt_am" in antwort, antwort


def _lernender(uid):
    return server._q("select kurs_lead_id as l from termin_mitschriften where uid = %s", (uid,))[0]["l"]


def _lauf(n=1):
    """Der n-te Lauf, jeweils nach Ablauf der Pause."""
    return rm.abgleichen(JETZT + n * rm.ALLE)


def test_fertige_mitschrift_wird_bereitgestellt(leer):
    kennung = _mitschrift("a@x")
    assert _lauf() == 1
    (z,) = _zeilen().values()
    assert str(z["mitschrift_id"]) == kennung
    assert (z["titel"], z["beginn"], z["art"], z["handbuch"]) == ("Planung", BEGINN, "Kundentermine", False)
    assert z["inhalt"] == rm.inhalt_aus(AUSWERTUNG) and z["stand"]


@pytest.mark.parametrize("wert", [None, "", "aus", "1", "An", "true"])
def test_ohne_schalter_wird_die_datenbank_nicht_gefragt(leer, monkeypatch, wert):
    if wert is None:
        monkeypatch.delenv(rm.SCHALTER)
    else:
        monkeypatch.setenv(rm.SCHALTER, wert)
    monkeypatch.setattr(server, "_q", lambda *a: pytest.fail("Datenbank gefragt"))
    assert _lauf() == 0


def test_anderes_schema_wird_nicht_gefragt(leer, monkeypatch):
    monkeypatch.setattr(server, "SCHEMA", "sales_zweiter")
    monkeypatch.setattr(server, "_q", lambda *a: pytest.fail("Datenbank gefragt"))
    assert _lauf() == 0


def test_hoechstens_alle_zwei_minuten(leer, monkeypatch):
    fragen = []
    monkeypatch.setattr(server, "_q", lambda *a: fragen.append(a) or [])
    for sekunden, erwartet in ((0, 1), (30, 1), (119, 1), (120, 2), (150, 2), (100, 3)):   # 100: Uhr ging zurueck
        assert rm.abgleichen(JETZT + timedelta(seconds=sekunden)) == 0
        assert len(fragen) == erwartet, sekunden


def test_zweiter_lauf_aendert_nichts(leer):
    _mitschrift("a@x")
    _mitschrift("b@x")
    assert _lauf(1) == 2
    vorher = _zeilen()
    assert _lauf(2) == 0
    assert _zeilen() == vorher


@pytest.mark.parametrize("spalten", [
    {"status": "offen"}, {"status": "fehler"}, {"status": "leer"}, {"rubrik": None}, {"auswertung": None},
    {"auswertung": []}])
def test_nicht_freigegeben(leer, spalten):
    _mitschrift("a@x", **spalten)
    assert _lauf() == 0 and _zeilen() == {}


def test_unsortiert_zaehlt_erst_wenn_es_feststeht(leer):
    unsortiert = mitschrift_bericht.UNSORTIERT
    _mitschrift("a@x", rubrik=unsortiert, einordnung_versuche=mitschrift_einordnung.MAX_VERSUCHE - 1)
    b = _mitschrift("b@x", rubrik=unsortiert, rubrik_manuell=True)
    c = _mitschrift("c@x", rubrik=unsortiert, einordnung_versuche=mitschrift_einordnung.MAX_VERSUCHE)
    assert _lauf() == 2 and set(_zeilen()) == {b, c}


@pytest.mark.parametrize("titel, thema, erwartet", [
    ("Titel", "Thema", "Titel"), ("", "Thema", "Thema"), (None, None, "Termin")])
def test_titel_wie_im_bericht(leer, titel, thema, erwartet):
    _mitschrift("a@x", titel=titel, thema=thema)
    _lauf()
    assert [z["titel"] for z in _zeilen().values()] == [erwartet]


@pytest.mark.parametrize("aenderung", [
    "update termin_akten set titel = 'Neu' where uid = 'a@x'",
    "update termin_akten set beginn = beginn + interval '1 hour' where uid = 'a@x'",
    "update termin_mitschriften set rubrik = 'Kurse' where uid = 'a@x'",
    "update termin_mitschriften set auswertung_json = '{\"kurzfassung\": \"Neu\"}' where uid = 'a@x'"])
def test_aenderung_kommt_an(leer, aenderung):
    _mitschrift("a@x")
    _lauf(1)
    (vorher,) = _zeilen().values()
    server._q(aenderung)
    assert _lauf(2) == 1
    (nachher,) = _zeilen().values()
    assert nachher["stand"] != vorher["stand"] and nachher["aktualisiert_am"] > vorher["aktualisiert_am"]
    assert _lauf(3) == 0


def test_nicht_ausgeliefertes_aendert_den_stand_nicht(leer):
    _mitschrift("a@x")
    _lauf(1)
    _setzen("a@x", auswertung_json=json.dumps({**AUSWERTUNG, "stimmung": "anders", "painpoints": []}))
    assert _lauf(2) == 0


# Sperren

def test_gesperrter_teilnehmer_vor_dem_anlegen(leer):
    _mitschrift("a@x")
    _teilnehmer("a@x")
    _sperren()
    assert _lauf() == 0 and _zeilen() == {}


@pytest.mark.parametrize("status", ["fertig", "offen", "fehler", "leer"])
def test_sperre_nach_dem_anlegen_entfernt_in_jedem_stand(leer, status):
    _mitschrift("a@x")
    b = _mitschrift("b@x")
    _teilnehmer("a@x")
    assert _lauf(1) == 2
    _setzen("a@x", auswertung_status=status, auswertung_json=None)
    _sperren()
    assert _lauf(2) == 1 and set(_zeilen()) == {b}
    assert _lauf(3) == 0


def test_gesperrter_lernender(leer):
    lernend = _lead("lernend@example.org")
    _mitschrift("a@x", rubrik="Kurse", kurs_lead_id=lernend)
    assert _lauf(1) == 1
    _sperren("lernend@example.org")
    assert _lauf(2) == 1 and _zeilen() == {}
    assert _lauf(3) == 0


@pytest.mark.parametrize("modul, name", [(termin_akte, "hat_gesperrte"), (kurs_mitschrift, "lernender_gesperrt")])
@pytest.mark.parametrize("vorhanden", [False, True])
def test_pruefung_wirft_bei_einer_von_zweien(leer, monkeypatch, caplog, modul, name, vorhanden):
    """Weder Neues freigeben noch Vorhandenes anfassen; die andere Mitschrift laeuft weiter."""
    eins, zwei = _lead("eins@example.org"), _lead("zwei@example.org")
    a = _mitschrift("a@x", titel="Geheimtitel", rubrik="Kurse", kurs_lead_id=eins)
    if vorhanden:
        assert _lauf(1) == 1
    vorher = _zeilen()
    b = _mitschrift("b@x", rubrik="Kurse", kurs_lead_id=zwei)
    server._q("update termin_akten set titel = 'Geheimtitel neu' where uid = 'a@x'")
    echt = getattr(modul, name)

    def pruefen(wert):
        if wert in ("a@x", eins):
            raise RuntimeError("Geheimtitel im Fehlertext")
        return echt(wert)
    monkeypatch.setattr(modul, name, pruefen)
    caplog.set_level(logging.DEBUG)
    assert _lauf(2) == 1
    nachher = _zeilen()
    assert nachher.pop(b)["titel"] == "Planung"
    assert nachher == vorher and (a in nachher) is vorhanden
    assert "RuntimeError" in caplog.text and mitschrift_bericht.uid8("a@x") in caplog.text
    assert "Geheimtitel" not in caplog.text and "a@x" not in caplog.text and "Kurse" not in caplog.text


def test_scheitert_das_schreiben_laufen_die_anderen_weiter(leer, monkeypatch):
    _mitschrift("a@x", titel="Kaputt")
    b = _mitschrift("b@x")
    echt = rm._schreiben
    monkeypatch.setattr(rm, "_schreiben",
                        lambda z: 1 / 0 if z["titel"] == "Kaputt" else echt(z))
    assert _lauf() == 1 and set(_zeilen()) == {b}


# Weg der Mitschrift

def test_neu_auswertung_laesst_die_zeile_stehen(leer):
    _mitschrift("a@x")
    _lauf(1)
    vorher = _zeilen()
    neu_auswertung.neu_auswerten("a@x")
    assert server._q("select auswertung_status as s from termin_mitschriften")[0]["s"] == "offen"
    assert _lauf(2) == 0 and _zeilen() == vorher
    _setzen("a@x", auswertung_status="fehler")
    assert _lauf(3) == 0 and _zeilen() == vorher
    _setzen("a@x", auswertung_status="fertig", auswertung_json=json.dumps({"kurzfassung": "Neu"}))
    assert _lauf(4) == 1
    assert [z["inhalt"]["kurzfassung"] for z in _zeilen().values()] == ["Neu"]


def test_leere_auswertung_entfernt_die_zeile(leer):
    _mitschrift("a@x")
    _lauf(1)
    _setzen("a@x", auswertung_status="leer", auswertung_json=None)
    assert _lauf(2) == 1 and _zeilen() == {}


def test_loeschen_der_mitschrift_entfernt_die_zeile(leer):
    _mitschrift("a@x")
    _lauf(1)
    termin_akte.mitschrift_entfernen("a@x")
    assert _zeilen() == {}


def test_waehrend_des_laufs_geloeschte_mitschrift_entsteht_nicht_neu(leer, monkeypatch):
    _mitschrift("a@x")
    b = _mitschrift("b@x")

    def pruefen(uid):
        if uid == "a@x":
            server._q("delete from termin_mitschriften where uid = 'a@x'")
        return False
    monkeypatch.setattr(termin_akte, "hat_gesperrte", pruefen)
    assert _lauf() == 1 and set(_zeilen()) == {b}


# Loeschantrag des Lernenden: er war nicht Teilnehmer, die Mitschrift bleibt

@pytest.fixture
def kurs(leer):
    """(Lernender, seine Mitschrift, die Mitschrift eines anderen Lernenden)"""
    lernend = _lead("lernend@example.org")
    return (lernend, _mitschrift("a@x", rubrik="Kurse", kurs_lead_id=lernend),
            _mitschrift("b@x", rubrik="Kurse", kurs_lead_id=_lead("anderer@example.org")))


def test_loeschantrag_entfernt_die_zeile_sofort_und_fuer_immer(kurs):
    lernend, a, b = kurs
    assert _lauf(1) == 2
    _loeschantrag(lernend)
    assert set(_zeilen()) == {b} and _vermerkt() == {a} and _lernender("a@x") is None
    server._q("update termin_akten set titel = 'Neu' where uid = 'a@x'")
    assert _lauf(2) == 0 and set(_zeilen()) == {b}
    server._q("delete from leads where id = %s", (lernend,))
    assert _lauf(3) == 0 and set(_zeilen()) == {b} and _vermerkt() == {a}


def test_loeschantrag_nachdem_die_sperre_die_zeile_schon_nahm(kurs):
    lernend, a, b = kurs
    _lauf(1)
    _sperren("lernend@example.org")
    assert _lauf(2) == 1 and set(_zeilen()) == {b}
    _loeschantrag(lernend)
    assert _vermerkt() == {a}
    assert _lauf(3) == 0 and set(_zeilen()) == {b}


def test_loeschantrag_bei_ausgeschaltetem_schalter(kurs, monkeypatch):
    lernend, a, b = kurs
    _lauf(1)
    monkeypatch.delenv(rm.SCHALTER)
    _loeschantrag(lernend)
    assert set(_zeilen()) == {b} and _vermerkt() == {a}
    monkeypatch.setenv(rm.SCHALTER, "an")
    assert _lauf(2) == 0 and set(_zeilen()) == {b}


def test_vermerk_gilt_auch_nach_neuer_wahl_eines_lernenden(kurs):
    lernend, a, b = kurs
    _loeschantrag(lernend)
    assert kurs_mitschrift.lernender_setzen("a@x", _lead("dritter@example.org"))
    assert _lauf() == 1 and set(_zeilen()) == {b}


def test_vermerkte_mit_vorhandener_zeile_wird_entfernt(kurs):
    _, a, b = kurs
    _lauf(1)
    server._q("insert into rowboat_mitschriften_aus (mitschrift_id) values (%s) returning seit", (a,))
    assert _lauf(2) == 1 and set(_zeilen()) == {b}


def test_abwahl_und_umwahl_von_hand_vermerken_nichts(kurs):
    _, a, b = kurs
    _lauf(1)
    assert kurs_mitschrift.lernender_setzen("a@x", None)
    assert kurs_mitschrift.lernender_setzen("b@x", _lead("dritter@example.org"))
    assert _vermerkt() == set()
    _lauf(2)
    assert set(_zeilen()) == {a, b}


def test_sperre_allein_vermerkt_nichts(kurs):
    _sperren("lernend@example.org")
    _lauf()
    assert _vermerkt() == set()


def test_loeschen_der_mitschrift_nimmt_den_vermerk_mit(kurs):
    lernend, a, _ = kurs
    _loeschantrag(lernend)
    assert _vermerkt() == {a}
    termin_akte.mitschrift_entfernen("a@x")
    assert _vermerkt() == set()


def test_loeschantrag_waehrend_des_laufs(kurs, monkeypatch):
    lernend, a, b = kurs

    def pruefen(uid):
        if uid == "a@x":
            _loeschantrag(lernend)
        return False
    monkeypatch.setattr(termin_akte, "hat_gesperrte", pruefen)
    monkeypatch.setattr(kurs_mitschrift, "lernender_gesperrt", lambda lead: False)
    assert _lauf() == 1 and set(_zeilen()) == {b}


def test_vermerk_waehrend_des_laufs_gilt_sofort(kurs, monkeypatch):
    """Nur der Vermerk, etwa von Hand eingetragen: der Lernende bleibt derselbe."""
    _, a, b = kurs

    def pruefen(uid):
        if uid == "a@x":
            server._q("insert into rowboat_mitschriften_aus (mitschrift_id) values (%s) returning seit", (a,))
        return False
    monkeypatch.setattr(termin_akte, "hat_gesperrte", pruefen)
    assert _lauf() == 1 and set(_zeilen()) == {b}


def test_schreiben_wartet_auf_einen_laufenden_loeschantrag(kurs):
    """Der Antrag hat seine Zeilen schon entfernt, ist aber noch nicht bestaetigt."""
    lernend, a, b = kurs
    with ThreadPoolExecutor(1) as nebenher:
        with server.pool.connection() as conn:
            conn.execute("update termin_mitschriften set kurs_lead_id = null where kurs_lead_id = %s", (lernend,))
            rm.ausnehmen(conn, [a])
            lauf = nebenher.submit(_lauf)
            with pytest.raises(TimeoutError):
                lauf.result(timeout=1)
        assert lauf.result(timeout=20) == 1
    assert set(_zeilen()) == {b}


def test_loeschantrag_im_laden_ohne_tabellen(wegwerf, kurs):
    lernend, _, _ = kurs
    server._q("drop table rowboat_mitschriften, rowboat_mitschriften_aus")
    try:
        _loeschantrag(lernend)
        assert _lernender("a@x") is None
    finally:
        _einspielen("sales_test")


def test_gescheiterter_vermerk_laesst_alles_stehen_und_ist_wiederholbar(wegwerf, kurs):
    lernend, a, b = kurs
    _handbuch(lernend)
    _lauf(1)
    vorher = _zeilen()
    server._q("alter table rowboat_mitschriften_aus rename column mitschrift_id to verstellt")
    try:
        antwort = json.loads(server.loeschantrag_vermerken(lernend, "Telefonat"))
    finally:
        server._q("alter table rowboat_mitschriften_aus rename column verstellt to mitschrift_id")
    assert "erneut ausfuehren" in antwort["fehler"]
    assert str(_lernender("a@x")) == lernend and _zeilen() == vorher and _vermerkt() == set()
    assert len(server._q("select 1 as x from kurs_handbuch")) == 1
    (kontakt,) = server._q("select enrichment from leads where id = %s", (lernend,))
    assert not server._loeschantrag(kontakt["enrichment"])
    _loeschantrag(lernend)
    assert _lernender("a@x") is None and set(_zeilen()) == {b} and _vermerkt() == {a}
    assert server._q("select 1 as x from kurs_handbuch") == []


@pytest.mark.parametrize("fehlt", ["rowboat_mitschriften", "rowboat_mitschriften_aus"])
def test_fehlt_nur_eine_tabelle_scheitert_der_loeschantrag_sichtbar(wegwerf, kurs, fehlt):
    lernend, _, _ = kurs
    server._q(f"drop table {fehlt}")
    try:
        assert "erneut ausfuehren" in json.loads(server.loeschantrag_vermerken(lernend, "Telefonat"))["fehler"]
        assert str(_lernender("a@x")) == lernend
    finally:
        _einspielen("sales_test")


# Handbuch

def _handbuch(lead, pfad="_handbuecher/handbuch-x.html"):
    server._q("insert into kurs_handbuch (lead_id, pfad) values (%s, %s)", (lead, pfad))


def test_handbuch_nur_bei_kursen_mit_ausgegebener_datei(leer):
    eins, zwei = _lead("eins@example.org"), _lead("zwei@example.org")
    _handbuch(eins)
    _handbuch(zwei, None)
    erwartet = {
        _mitschrift("a@x", rubrik="Kurse", kurs_lead_id=eins): True,
        _mitschrift("b@x", rubrik="kurse", kurs_lead_id=eins): True,
        _mitschrift("c@x", rubrik="Kurse", kurs_lead_id=zwei): False,
        _mitschrift("d@x", rubrik="Kurse"): False,
        _mitschrift("e@x", rubrik="Kundentermine", kurs_lead_id=eins): False}
    assert _lauf(1) == 5
    assert {k: z["handbuch"] for k, z in _zeilen().items()} == erwartet
    server._q("update kurs_handbuch set pfad = null")
    assert _lauf(2) == 2 and not any(z["handbuch"] for z in _zeilen().values())


# Im Takt

def test_letzter_schritt_im_takt(leer, monkeypatch):
    assert [n for n, _ in termin_takt.SCHRITTE][-1] == "rowboat"
    monkeypatch.setattr(termin_takt, "SCHRITTE", termin_takt.SCHRITTE[-1:])
    kennung = _mitschrift("a@x")
    assert termin_takt.runde(JETZT) == {"rowboat": 1} and set(_zeilen()) == {kennung}
    monkeypatch.delenv(rm.SCHALTER)
    assert termin_takt.runde(JETZT + rm.ALLE) == {"rowboat": 0}


def test_kennung_ist_eine_kleine_uuid(leer):
    _mitschrift("a@x")
    _lauf()
    (kennung,) = server._q("select mitschrift_id::text as k from rowboat_mitschriften")
    assert str(uuid.UUID(kennung["k"])) == kennung["k"]
