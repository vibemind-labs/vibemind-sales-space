"""Welche Zeile in `benutzer` zu einem VibeMind-Konto gehört: `vibemind_benutzer.py`, `benutzer_verbinden.py` und
`db/zugang-konto.sql`.

Tests mit der Fixture `db` laufen zweimal: gegen SQLite im Speicher (überall, prüft den Ablauf) und gegen Postgres.
Tests mit der Fixture `postgres` brauchen Postgres: Spalte, Index, Sperren und Rückweg gibt es nur dort.

Postgres läuft NUR mit SALES_TEST_WEGWERF_DB=1. Den Schalter setzen .github/workflows/tests.yml und
scripts/testdb-wegwerf.ps1, sonst niemand: diese Tests ändern die Tabelle und dürfen nie an eine echte Datenbank.
Mit Schalter wird nichts übersprungen, eine fehlende Datenbank ist dann ein Fehler.
"""
import contextlib
import os
import re
import sqlite3
import threading
import time
import uuid
from pathlib import Path

import psycopg
import pytest

os.environ["SALES_DB_SCHEMA"] = "sales_test"
import server  # noqa: E402
import ui  # noqa: E402
import benutzer_verbinden  # noqa: E402
import vibemind_benutzer as vb  # noqa: E402
from vibemind_anmeldung import Person  # noqa: E402

from starlette.testclient import TestClient  # noqa: E402

SCHALTER = "SALES_TEST_WEGWERF_DB"
DB_ORDNER = Path(__file__).resolve().parents[2] / "db"
KONTO = "0f8fad5b-d9cb-469f-a165-70867728950e"
ANDERES = "7c9e6679-7425-40de-944b-e07fc1f90ae7"
MAIL = "neu@example.org"


# --- Datenbanken --------------------------------------------------------------------------------

class _Sqlite:
    """Steht für `server.pool`: eine Verbindung, Commit am Ende, Rollback nach einem Fehler."""

    sperr_fehler = sqlite3.IntegrityError

    def __init__(self):
        sqlite3.register_adapter(uuid.UUID, str)
        sqlite3.register_converter("uuid", lambda roh: uuid.UUID(roh.decode()))
        sqlite3.register_converter("boolean", lambda roh: roh == b"1")
        self._conn = sqlite3.connect(":memory:", detect_types=sqlite3.PARSE_DECLTYPES, check_same_thread=False)
        self._conn.row_factory = lambda cur, zeile: {s[0]: w for s, w in zip(cur.description, zeile)}
        self._conn.executescript("""
            create table benutzer (
              name text primary key check (name <> '' and instr(name, '|') = 0 and instr(name, ':') = 0),
              rolle text not null check (rolle in ('lesen','freigeben','kalender')),
              passwort_hash text not null, aktiv boolean not null default true, email text, zugang_konto uuid);
            create unique index benutzer_zugang_konto on benutzer (zugang_konto) where zugang_konto is not null;""")

    def execute(self, sql, params=()):
        if sql.startswith("lock table"):       # gibt es in SQLite nicht
            return None
        return self._conn.execute(sql.replace("%s", "?"), params)

    @contextlib.contextmanager
    def connection(self):
        try:
            yield self
        except BaseException:
            self._conn.rollback()
            raise
        self._conn.commit()

    def q(self, sql, params=()):
        with self.connection():
            return self.execute(sql, params).fetchall()

    def ziel_sperren(self):
        self._conn.execute("create trigger ziel_gesperrt before update on benutzer "
                           "when new.name = 'erika' and new.zugang_konto is not null "
                           "begin select raise(abort, 'gesperrt'); end")


class _Postgres:
    sperr_fehler = psycopg.errors.CheckViolation

    def ziel_sperren(self):
        with server.pool.connection() as conn:
            conn.execute("alter table sales_test.benutzer add constraint ziel_gesperrt "
                         "check (not (name = 'erika' and zugang_konto is not null))")


def _skript(datei):
    """Eine Datei aus db/ ausführen, wie psql es mit -v schema=sales_test täte."""
    text = (DB_ORDNER / datei).read_text(encoding="utf-8").replace(':"schema"', '"sales_test"')
    with psycopg.connect(os.environ["SALES_DB_URL"], autocommit=True) as conn:
        conn.execute(re.sub(r"(?m)^\\.*$", "", text))


@pytest.fixture
def postgres():
    if os.environ.get(SCHALTER) != "1":
        pytest.skip(f"braucht die Wegwerf-Postgres ({SCHALTER}=1 setzen nur die CI und scripts/testdb-wegwerf.ps1)")
    assert server.SCHEMA == "sales_test"
    with server.pool.connection() as conn:
        conn.execute("truncate sales_test.benutzer cascade")
    yield _Postgres()
    with server.pool.connection() as conn:
        conn.execute("alter table sales_test.benutzer drop constraint if exists ziel_gesperrt")
        conn.execute("truncate sales_test.benutzer cascade")


@pytest.fixture(params=["sqlite", "postgres"])
def db(request, monkeypatch):
    if request.param == "postgres":
        return request.getfixturevalue("postgres")
    ersatz = _Sqlite()
    monkeypatch.setattr(server, "pool", ersatz)
    monkeypatch.setattr(server, "_q", ersatz.q)
    return ersatz


def _person(konto=KONTO, mail=MAIL, admin=False, betreiber=False):
    return Person(konto, mail, admin=admin, betreiber=betreiber)


def _zeile(name="erika", rolle="freigeben", passwort_hash="scrypt$aa$bb", aktiv=True, konto=None):
    server._q("insert into benutzer (name, rolle, passwort_hash, aktiv, zugang_konto) values (%s, %s, %s, %s, %s) "
              "returning name", (name, rolle, passwort_hash, aktiv, konto and uuid.UUID(konto)))


def _alle():
    """Alle Zeilen, je Name: (rolle, passwort_hash, aktiv, email, zugang_konto als Text oder None)."""
    return {z["name"]: (z["rolle"], z["passwort_hash"], z["aktiv"], z["email"],
                        z["zugang_konto"] and str(z["zugang_konto"]))
            for z in server._q("select name, rolle, passwort_hash, aktiv, email, zugang_konto from benutzer")}


# --- benutzer_fuer ------------------------------------------------------------------------------

def test_verknuepfte_zeile_behaelt_ihren_namen(db):
    _zeile("erika", "kalender", konto=KONTO)
    vorher = _alle()
    assert vb.benutzer_fuer(_person()) == {"name": "erika", "rolle": "kalender"}
    assert vb.benutzer_fuer(_person(admin=True)) == {"name": "erika", "rolle": "freigeben"}
    assert _alle() == vorher


def test_neue_person_bekommt_zeile(db):
    assert vb.benutzer_fuer(_person()) == {"name": MAIL, "rolle": "lesen"}
    assert _alle() == {MAIL: ("lesen", "kein-passwort", True, None, KONTO)}


def test_gespeichert_wird_auch_beim_admin_nur_lesen(db):
    """Verliert jemand den Admin, bleibt in Sales kein Recht zurück."""
    assert vb.benutzer_fuer(_person(admin=True)) == {"name": MAIL, "rolle": "freigeben"}
    assert _alle()[MAIL][0] == "lesen"
    assert vb.benutzer_fuer(_person()) == {"name": MAIL, "rolle": "lesen"}


def test_neue_person_kommt_nicht_ueber_login(db, monkeypatch):
    monkeypatch.setattr(ui, "UI_SESSION_SECRET", "test-geheimnis-nur-fuer-die-suite")
    monkeypatch.setattr(ui, "ANMELDE_BREMSE", {"fehler": 0, "gesperrt_bis": 0.0})
    vb.benutzer_fuer(_person())
    assert MAIL in _alle()
    client = TestClient(ui.app)
    antwort = client.post("/login", data={"name": MAIL, "passwort": "kein-passwort", "csrf": ui.CSRF_TOKEN},
                          headers={"host": "127.0.0.1:8791"}, follow_redirects=False)
    assert antwort.status_code == 200 and "fehlgeschlagen" in antwort.text
    assert ui.SITZUNG_COOKIE not in client.cookies


@pytest.mark.parametrize("mail", ["", "a|b@example.org", "a:b@example.org"])
def test_ohne_mail_oder_mit_sonderzeichen(db, mail):
    assert vb.benutzer_fuer(_person(mail=mail)) == {"name": "vibemind-0f8fad5b", "rolle": "lesen"}
    assert _alle()["vibemind-0f8fad5b"][4] == KONTO


@pytest.mark.parametrize("fremdes_konto", [None, ANDERES])
def test_namenskonflikt_uebernimmt_nie(db, fremdes_konto):
    _zeile(MAIL, "freigeben", konto=fremdes_konto)
    vorher = _alle()
    with pytest.raises(vb.KeinBenutzer):
        vb.benutzer_fuer(_person(admin=True))
    assert _alle() == vorher


def test_inaktive_zeile_bleibt_draussen(db):
    _zeile("erika", aktiv=False, konto=KONTO)
    vorher = _alle()
    with pytest.raises(vb.KeinBenutzer):
        vb.benutzer_fuer(_person(admin=True, betreiber=True))
    assert _alle() == vorher


def test_verknuepft_waehrend_die_zeile_entsteht(db, monkeypatch):
    """Zwischen Lesen und Anlegen verknüpft jemand das Konto: dann gilt dessen Zeile, es kommt keine zweite."""
    echt, gelesen = server._q, []

    def dazwischen(sql, params=()):
        zeilen = echt(sql, params)
        if not gelesen:
            gelesen.append(sql)
            _zeile("erika", "kalender", konto=KONTO)
        return zeilen

    monkeypatch.setattr(server, "_q", dazwischen)
    assert vb.benutzer_fuer(_person()) == {"name": "erika", "rolle": "kalender"}
    assert list(_alle()) == ["erika"]


def test_zwei_anfragen_zugleich(postgres, monkeypatch):
    """Beide lesen „noch keine Zeile“, bevor eine anlegt."""
    echt, treffpunkt, je_thread = server._q, threading.Barrier(2, timeout=20), threading.local()

    def beide_lesen_zuerst(sql, params=()):
        zeilen = echt(sql, params)
        if not getattr(je_thread, "gelesen", False):
            je_thread.gelesen = True
            assert zeilen == []
            treffpunkt.wait()
        return zeilen

    monkeypatch.setattr(server, "_q", beide_lesen_zuerst)
    antworten = []
    threads = [threading.Thread(target=lambda: antworten.append(vb.benutzer_fuer(_person()))) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    monkeypatch.setattr(server, "_q", echt)
    assert antworten == [{"name": MAIL, "rolle": "lesen"}] * 2
    assert list(_alle()) == [MAIL]


# --- benutzer_verbinden -------------------------------------------------------------------------

def test_verbinden_und_loesen(db):
    _zeile("erika", "kalender")
    assert benutzer_verbinden.verbinden(" erika ", KONTO.upper()).startswith("OK: ")
    assert _alle() == {"erika": ("kalender", "scrypt$aa$bb", True, None, KONTO)}
    assert vb.benutzer_fuer(_person())["name"] == "erika"
    assert benutzer_verbinden.loesen("erika").startswith("OK: ")
    assert _alle() == {"erika": ("kalender", "scrypt$aa$bb", True, None, None)}


def test_verbinden_prueft(db):
    _zeile("erika", konto=KONTO)
    _zeile("ludwig")
    vorher = _alle()
    for name, konto in (("niemand", ANDERES),        # unbekannter Name
                        ("ludwig", "keine-kennung"),
                        ("ludwig", ""),
                        ("ludwig", KONTO),           # Kennung an einer echten Zeile
                        ("erika", ANDERES)):         # Ziel hat schon eine andere
        meldung = benutzer_verbinden.verbinden(name, konto)
        assert meldung.startswith("FEHLER: "), (name, konto)
        assert KONTO not in meldung and ANDERES not in meldung
        assert _alle() == vorher


def test_verbinden_zweimal_aendert_nichts(db):
    """Auch dann nicht, wenn das Ziel selbst die automatische Zeile ist."""
    vb.benutzer_fuer(_person())
    vorher = _alle()
    assert benutzer_verbinden.verbinden(MAIL, KONTO).startswith("OK: ")
    assert _alle() == vorher


def test_verbinden_loest_die_automatische_zeile_ab(db):
    _zeile("erika", "kalender")
    vb.benutzer_fuer(_person())                      # die Person kam vor der Verknüpfung
    meldung = benutzer_verbinden.verbinden("erika", KONTO)
    assert meldung.startswith("OK: ")
    assert MAIL not in meldung and KONTO not in meldung
    assert _alle() == {MAIL: ("lesen", "kein-passwort", False, None, None),
                       "erika": ("kalender", "scrypt$aa$bb", True, None, KONTO)}
    assert vb.benutzer_fuer(_person())["name"] == "erika"


def test_verbinden_ist_eine_transaktion(db):
    """Scheitert das Verknüpfen des Ziels, bleibt die automatische Zeile, wie sie war."""
    _zeile("erika")
    vb.benutzer_fuer(_person())
    vorher = _alle()
    db.ziel_sperren()
    with pytest.raises(db.sperr_fehler):
        benutzer_verbinden.verbinden("erika", KONTO)
    assert _alle() == vorher


def test_verbinden_sagt_wenn_der_benutzer_abgeschaltet_ist(db):
    _zeile("erika", aktiv=False)
    meldung = benutzer_verbinden.verbinden("erika", KONTO)
    assert meldung.startswith("OK: ") and "abgeschaltet" in meldung
    assert _alle()["erika"][2] is False


def test_verbinden_wartet_auf_eine_entstehende_zeile(postgres):
    """Die automatische Zeile ist angelegt, aber noch nicht festgeschrieben: das Skript wartet und löst sie ab."""
    _zeile("erika")
    meldungen = []
    skript = threading.Thread(target=lambda: meldungen.append(benutzer_verbinden.verbinden("erika", KONTO)))
    with server.pool.connection() as conn:
        conn.execute("insert into benutzer (name, rolle, passwort_hash, zugang_konto) values (%s, 'lesen', %s, %s)",
                     (MAIL, vb.KEIN_PASSWORT, uuid.UUID(KONTO)))
        skript.start()
        time.sleep(0.5)
    skript.join(30)
    assert len(meldungen) == 1 and meldungen[0].startswith("OK: ")
    assert _alle()[MAIL][2:] == (False, None, None)
    assert _alle()["erika"][4] == KONTO


@pytest.mark.parametrize("name", ["niemand", "erika"])
def test_loesen_ohne_verknuepfung(db, name):
    _zeile("erika")
    vorher = _alle()
    assert benutzer_verbinden.loesen(name).startswith("FEHLER: ")
    assert _alle() == vorher


# --- Spalte, Index, Rückweg ---------------------------------------------------------------------

def _aufbau():
    spalten = server._q("select column_name, data_type, is_nullable, column_default from information_schema.columns "
                        "where table_schema = 'sales_test' and table_name = 'benutzer' order by column_name")
    indizes = server._q("select indexname, indexdef from pg_indexes "
                        "where schemaname = 'sales_test' and tablename = 'benutzer' order by indexname")
    return spalten, indizes


def test_spalte_und_index(postgres):
    spalten, _ = _aufbau()
    assert [s for s in spalten if s["column_name"] == "zugang_konto"] == [
        {"column_name": "zugang_konto", "data_type": "uuid", "is_nullable": "YES", "column_default": None}]
    for recht in ("select", "insert", "update"):
        assert server._q("select has_column_privilege('sales_app', 'sales_test.benutzer', 'zugang_konto', %s) as ja",
                         (recht,))[0]["ja"], recht
    _zeile("ohne-1")
    _zeile("ohne-2")                                 # mehrere ohne Kennung sind erlaubt
    _zeile("erika", konto=KONTO)
    with pytest.raises(psycopg.errors.UniqueViolation):
        _zeile("ludwig", konto=KONTO)


def test_rueckweg_und_wieder_hin(postgres):
    vorher = _aufbau()
    _zeile("erika", konto=KONTO)
    try:
        for _ in range(2):                           # beide Skripte sind wiederholbar
            _skript("zugang-konto-zurueck.sql")
        spalten, indizes = _aufbau()
        assert spalten == [s for s in vorher[0] if s["column_name"] != "zugang_konto"]
        assert indizes == [i for i in vorher[1] if i["indexname"] != "benutzer_zugang_konto"]
        assert len(indizes) == len(vorher[1]) - 1
        assert server._q("select name, aktiv from benutzer") == [{"name": "erika", "aktiv": True}]
    finally:
        for _ in range(2):
            _skript("zugang-konto.sql")
    assert _aufbau() == vorher
    assert _alle()["erika"][4] is None
