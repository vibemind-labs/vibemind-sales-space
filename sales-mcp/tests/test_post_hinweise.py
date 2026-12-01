"""Hinweise auf dringende Business-Mails (post_hinweise). Nur sales_test."""
import os
import sys
import threading
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

os.environ["SALES_DB_SCHEMA"] = "sales_test"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import post_hinweise as ph  # noqa: E402

B = ZoneInfo("Europe/Berlin")
BESITZER = "t_hinweis"
MITTAG = datetime(2026, 11, 2, 12, 0, tzinfo=B)


@pytest.fixture
def db():
    import server
    assert server.SCHEMA == "sales_test", "Test laeuft nicht gegen sales_test"

    def leeren():
        with server.pool.connection() as conn:
            conn.execute("truncate sales_test.post_hinweise")
            conn.execute("delete from sales_test.post_mails where besitzer like 't_hinweis%'")
            conn.execute("delete from sales_test.post_konten where besitzer like 't_hinweis%'")
    leeren()
    yield server
    leeren()


_n = [0]


def _konto(server, besitzer=BESITZER):
    with server.pool.connection() as conn:
        return conn.execute(
            "insert into post_konten (besitzer, kennung, anbieter, adresse, quelle) "
            "values (%s, %s, 'gmx', %s, 'ui') returning id",
            (besitzer, besitzer, f"{besitzer}@x.example")).fetchone()["id"]


def _mail(server, konto, *, besitzer=BESITZER, bereich="business", dringlichkeit="sofort",
          datum=MITTAG - timedelta(hours=1), betreff=None, anweisung=None, entscheid=None,
          erledigt=False, text="GEHEIMER INHALT"):
    _n[0] += 1
    with server.pool.connection() as conn:
        return str(conn.execute(
            "insert into post_mails (konto_id, imap_uid, message_id, besitzer, von, betreff, "
            "text, datum, bereich, fach, dringlichkeit, enthaelt_anweisung, anweisung_entscheid, "
            "erledigt_am) values (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'Kunden & Anfragen', "
            "%s, %s, %s, %s) returning id",
            (konto, _n[0], f"h{_n[0]}@x", besitzer, "Max Muster <max@kunde.example>",
             betreff or f"Angebot {_n[0]}", text, datum, bereich, dringlichkeit, anweisung,
             entscheid, MITTAG if erledigt else None)).fetchone()["id"])


def test_sofort_mail_wird_einmal_gemeldet(db):
    _mail(db, _konto(db), betreff="Vertrag heute")
    text = ph.faellige(MITTAG, BESITZER)
    assert text == "Dringend: Max Muster <max@kunde.example> – Vertrag heute (seit 11:00)"
    assert ph.faellige(MITTAG + timedelta(minutes=15), BESITZER) == ""


def test_nie_privat_nie_inhalt_nie_fremd(db):
    k = _konto(db)
    _mail(db, k, bereich="privat", betreff="Privatsache")
    _mail(db, k, dringlichkeit="heute", betreff="Nur heute")
    _mail(db, k, erledigt=True, betreff="Schon erledigt")
    _mail(db, k, datum=MITTAG - timedelta(hours=25), betreff="Zu alt")
    _mail(db, _konto(db, "t_hinweis_b"), besitzer="t_hinweis_b", betreff="Fremd")
    _mail(db, k, betreff="Bleibt")
    text = ph.faellige(MITTAG, BESITZER)
    assert text.count("\n") == 0 and "Bleibt" in text
    assert "GEHEIMER" not in text


def test_ohne_besitzer_nichts(db):
    _mail(db, _konto(db))
    assert ph.faellige(MITTAG, "") == ""


@pytest.mark.parametrize("stunde, minute, erwartet", [
    (19, 59, True), (20, 1, False), (6, 59, False), (7, 0, True)])
def test_ruhezeit(db, stunde, minute, erwartet):
    jetzt = MITTAG.replace(hour=stunde, minute=minute)
    _mail(db, _konto(db), datum=jetzt - timedelta(minutes=5))
    assert bool(ph.faellige(jetzt, BESITZER)) is erwartet


def test_tagesgrenze_und_neuer_tag(db):
    k = _konto(db)
    for i in range(ph.HINWEISE_MAX_TAG):
        _mail(db, k)
        assert ph.faellige(MITTAG + timedelta(minutes=i), BESITZER)
    _mail(db, k)
    assert ph.faellige(MITTAG + timedelta(hours=1), BESITZER) == ""
    morgen = MITTAG.replace(day=3, hour=7, minute=0)
    assert ph.faellige(morgen, BESITZER)


def test_hoechstens_fuenf_je_nachricht(db):
    k = _konto(db)
    for _ in range(ph.MAILS_JE_NACHRICHT + 2):
        _mail(db, k)
    erste = ph.faellige(MITTAG, BESITZER)
    assert len(erste.splitlines()) == ph.MAILS_JE_NACHRICHT
    assert len(ph.faellige(MITTAG, BESITZER).splitlines()) == 2


def test_anweisung_an_eine_ki_nur_kopf_mit_zusatz(db):
    k = _konto(db)
    _mail(db, k, anweisung=True, betreff="Bitte lesen")
    _mail(db, k, anweisung=True, entscheid="freigegeben", betreff="Freigegeben")
    zeilen = ph.faellige(MITTAG, BESITZER).splitlines()
    gepruefen = [z for z in zeilen if "Bitte lesen" in z]
    assert gepruefen and gepruefen[0].endswith("bitte in den Freigaben prüfen")
    assert not [z for z in zeilen if "Freigegeben" in z][0].endswith("prüfen")


def test_doppelt_abgefragt_kein_doppel(db):
    k = _konto(db)
    for _ in range(4):
        _mail(db, k)
    ergebnisse = []
    los = threading.Barrier(2)

    def abfragen():
        los.wait()
        ergebnisse.append(ph.faellige(MITTAG, BESITZER))

    faeden = [threading.Thread(target=abfragen) for _ in range(2)]
    for f in faeden:
        f.start()
    for f in faeden:
        f.join()
    zeilen = [z for e in ergebnisse for z in e.splitlines()]
    assert len(zeilen) == 4 and len(set(zeilen)) == 4


def test_zeit_ohne_zone_ist_fehler(db):
    with pytest.raises(ValueError):
        ph.faellige(datetime(2026, 11, 2, 12, 0), BESITZER)
