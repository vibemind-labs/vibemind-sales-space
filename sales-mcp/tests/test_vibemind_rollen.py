"""Rollen, Eingabeprüfung und Dateien zur Verknüpfung mit dem VibeMind-Konto. Braucht keine Datenbank.

Was Zeilen liest oder schreibt, steht in test_vibemind_benutzer.py.
"""
import os
import re
import sys
from pathlib import Path

import pytest

os.environ["SALES_DB_SCHEMA"] = "sales_test"
import server  # noqa: E402
import ui  # noqa: E402
import benutzer_verbinden  # noqa: E402
import vibemind_benutzer as vb  # noqa: E402
from vibemind_anmeldung import Person  # noqa: E402

WURZEL = Path(__file__).resolve().parents[2]
KONTO = "0f8fad5b-d9cb-469f-a165-70867728950e"


@pytest.fixture(autouse=True)
def keine_datenbank(monkeypatch):
    def nie(*_a, **_kw):
        raise AssertionError("Datenbankzugriff in einem Test ohne Datenbank")
    monkeypatch.setattr(server, "_q", nie)
    monkeypatch.setattr(server, "pool", None)


@pytest.mark.parametrize("admin, betreiber, zeile, erwartet", [
    (True, False, "lesen", "freigeben"),
    (True, False, "kalender", "freigeben"),
    (True, False, "freigeben", "freigeben"),
    (False, True, "lesen", "freigeben"),
    (False, True, "kalender", "freigeben"),
    (True, True, "lesen", "freigeben"),
    (False, False, "kalender", "kalender"),
    (False, False, "lesen", "lesen"),
    (False, False, "freigeben", "lesen"),
])
def test_rollen(admin, betreiber, zeile, erwartet):
    assert vb.rolle_fuer(Person(KONTO, "", admin=admin, betreiber=betreiber), zeile) == erwartet


def test_kein_passwort_oeffnet_nichts():
    for versuch in ("", vb.KEIN_PASSWORT):
        assert ui._passwort_pruefen(versuch, vb.KEIN_PASSWORT) is False


@pytest.mark.parametrize("konto", ["", "keine-kennung", KONTO[:-1], KONTO + "'; --"])
def test_ungueltige_kennung_fragt_die_datenbank_nicht(konto):
    with pytest.raises(vb.KeinBenutzer) as fehler:
        vb.benutzer_fuer(Person(konto, "neu@example.org", admin=True, betreiber=True))
    assert fehler.value.titel == "Benutzer nicht zugeordnet"
    assert fehler.value.text == "Zu deiner Anmeldung passt hier kein Benutzer. Das ordnet der Betreiber zu."
    assert "example.org" not in str(fehler.value)


@pytest.mark.parametrize("konto", ["", "keine-kennung", KONTO[:-1]])
def test_verbinden_ohne_gueltige_kennung(konto):
    meldung = benutzer_verbinden.verbinden("erika", konto)
    assert meldung.startswith("FEHLER: ") and (not konto or konto not in meldung)


@pytest.mark.parametrize("argumente, aufruf, meldung, ende", [
    (["erika", KONTO], ("verbinden", "erika", KONTO), "OK: steht", 0),
    (["erika", KONTO], ("verbinden", "erika", KONTO), "FEHLER: nein", 1),
    (["--loesen", "erika"], ("loesen", "erika"), "OK: steht", 0),
    ([], None, None, 2),
    (["erika"], None, None, 2),
    (["--loesen", "erika", KONTO], None, None, 2),
])
def test_aufruf_des_skripts(monkeypatch, capsys, argumente, aufruf, meldung, ende):
    aufrufe = []
    for name in ("verbinden", "loesen"):
        monkeypatch.setattr(benutzer_verbinden, name, lambda *a, name=name: aufrufe.append((name, *a)) or meldung)
    monkeypatch.setattr(sys, "argv", ["benutzer_verbinden.py", *argumente])
    assert benutzer_verbinden.main() == ende
    assert aufrufe == ([aufruf] if aufruf else [])
    assert (meldung or "Aufruf: ") in capsys.readouterr().out


# --- Dateien ------------------------------------------------------------------------------------

def _lesen(*teile):
    return WURZEL.joinpath(*teile).read_text(encoding="utf-8")


def _anweisungen(datei):
    return " ".join(re.sub(r"(?m)--.*$|^\\.*$", "", _lesen("db", datei)).lower().split())


def test_skript_und_rueckweg_laufen_je_in_einer_transaktion_und_ohne_rechte():
    for datei in ("zugang-konto.sql", "zugang-konto-zurueck.sql"):
        text = _anweisungen(datei)
        assert text.startswith("begin;") and text.endswith("commit;"), datei
        assert not re.search(r"\b(grant|revoke|insert|update|delete|cascade)\b", text), datei


def test_ci_spielt_das_skript_zweimal_ein_und_laesst_die_datenbank_tests_laufen():
    workflow = _lesen(".github", "workflows", "tests.yml")
    assert re.search(r"for lauf in 1 2; do\s+psql [^\n]*\\\s*\n\s*-v schema=sales_test -f db/zugang-konto\.sql"
                     r"\s*\n\s*done", workflow)
    # Ohne den Schalter wuerden die Postgres-Tests in der CI still uebersprungen.
    suite = workflow[workflow.index("- name: Suite"):workflow.index("host-suite:\n")]
    assert "-e SALES_TEST_WEGWERF_DB=1" in suite


def test_wegwerf_datenbank_entsteht_wie_in_der_ci():
    ci = dict.fromkeys(re.findall(r"-f db/([\w-]+\.sql)", _lesen(".github", "workflows", "tests.yml")))
    skript = dict.fromkeys(re.findall(r"'([\w-]+\.sql)'", _lesen("scripts", "testdb-wegwerf.ps1")))
    assert list(skript) == list(ci)
