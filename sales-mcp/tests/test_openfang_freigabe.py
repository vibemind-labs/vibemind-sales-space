"""OpenFang-Freigabe: Agenten-Schritte unter Technik, unterschriebene Entscheidungen (04.12.2026).

Der Pruefvektor (tests/fixtures/openfang_entscheidung_vektor.json) ist derselbe wie im
OpenFang-Fork (crates/openfang-types/tests/fixtures/human_decision_vector.json): was
Python hier unterschreibt, prueft Rust dort. Testschluessel, oeffentlich bekannt.
"""
import json
import os
from datetime import datetime, timezone
from pathlib import Path

os.environ["SALES_DB_SCHEMA"] = "sales_test"

import pytest  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

import freigabe_eingang as fe  # noqa: E402
import openfang_freigabe as of  # noqa: E402
import server  # noqa: E402
import ui  # noqa: E402
import ui_freigabe_eingang  # noqa: E402

VEKTOR = json.loads((Path(__file__).parent / "fixtures" / "openfang_entscheidung_vektor.json")
                    .read_text(encoding="utf-8"))
HOST = {"host": "127.0.0.1:8791"}
AGENTEN = "/freigaben?tab=technik&art=agenten"
SUMMARY = 'shell_exec: {"command":"dir"}'


@pytest.fixture
def schluessel(tmp_path, monkeypatch):
    datei = tmp_path / "seed.hex"
    datei.write_text(VEKTOR["seed_hex"], encoding="utf-8")
    monkeypatch.setenv(of.ENV_SCHLUESSEL_DATEI, str(datei))
    monkeypatch.setenv(of.ENV_SCHLUESSEL_ID, VEKTOR["schluessel_id"])
    return datei


def _pruefen(nutzlast: dict) -> dict:
    """Wie OpenFang: Unterschrift ueber die exakten Bytes, dann lesen."""
    Ed25519PublicKey.from_public_bytes(bytes.fromhex(VEKTOR["public_key_hex"])).verify(
        bytes.fromhex(nutzlast["signatur"]), nutzlast["entscheidung"].encode("utf-8"))
    return json.loads(nutzlast["entscheidung"])


# ---------------------------------------------------------------------------
# Unterschrift (ohne Datenbank)
# ---------------------------------------------------------------------------

def test_vektor_python_erzeugt_genau_den_text_und_die_unterschrift_von_rust(schluessel, monkeypatch):
    inhalt = json.loads(VEKTOR["entscheidung"])
    monkeypatch.setattr(of, "GUELTIG_SEKUNDEN", 600)  # der Vektor hat ein 10-Minuten-Fenster
    text = of.entscheidung_text(
        inhalt["weg"], inhalt["ref"], inhalt["ergebnis"], inhalt["bindung"], inhalt["entscheider"],
        inhalt["sales_kennung"], jetzt=datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc),
        nonce=inhalt["nonce"])
    assert text == VEKTOR["entscheidung"]
    nutzlast = of.unterschreiben(text)
    assert nutzlast == {"entscheidung": VEKTOR["entscheidung"], "schluessel_id": "test-1",
                        "signatur": VEKTOR["signatur_hex"]}
    assert inhalt["bindung"]["summary_sha256"] == of.summary_sha256(VEKTOR["anfrage"]["action_summary"])


def test_ohne_schluessel_wird_nichts_unterschrieben(monkeypatch, tmp_path):
    monkeypatch.delenv(of.ENV_SCHLUESSEL_DATEI, raising=False)
    monkeypatch.setenv(of.ENV_SCHLUESSEL_ID, "test-1")
    assert of.eingerichtet() is False
    with pytest.raises(of.NichtEingerichtet):
        of.unterschreiben("{}")
    kaputt = tmp_path / "kaputt.hex"
    kaputt.write_text("nicht-hex", encoding="utf-8")
    monkeypatch.setenv(of.ENV_SCHLUESSEL_DATEI, str(kaputt))
    with pytest.raises(of.NichtEingerichtet) as fehler:
        of.unterschreiben("{}")
    assert "nicht-hex" not in str(fehler.value)


def test_bindung_werkzeug_und_plan():
    weg, ref, b = of.bindung({"weg": "werkzeug", "ref": "r1", "agent_id": "a1", "tool_name": "shell_exec",
                              "summary_sha256": of.summary_sha256(SUMMARY)})
    assert (weg, ref, set(b)) == ("werkzeug", "r1", {"agent_id", "tool_name", "summary_sha256"})
    weg, _, b = of.bindung({"weg": "plan", "ref": "r2", "agent_id": "a1", "plan_id": "p",
                            "plan_revision": 2, "space_id": "s", "max_plan_cost_microusd": 5000})
    assert weg == "plan" and b["max_plan_cost_microusd"] == 5000
    for kaputt in ({}, {"weg": "werkzeug", "ref": "r", "agent_id": "a", "tool_name": "x"},
                   {"weg": "plan", "ref": "r", "agent_id": "a", "plan_id": "p", "plan_revision": True,
                    "space_id": "s", "max_plan_cost_microusd": 1}):
        with pytest.raises(of.BindungFehlt):
            of.bindung(kaputt)


def test_entscheider_ist_kein_name():
    k = of.entscheider_kennung("mira")
    assert k.startswith("u-") and "mira" not in k and k == of.entscheider_kennung("mira")


# ---------------------------------------------------------------------------
# Eingang und Auftraege (sales_test)
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def leer(request):
    if "db" not in request.fixturenames and "client" not in request.fixturenames \
            and "client_lesen" not in request.fixturenames:
        yield
        return
    assert server.SCHEMA == "sales_test"
    with server.pool.connection() as conn:
        conn.execute("truncate sales_test.freigabe_eintraege, sales_test.freigabe_schluessel cascade")
    yield


@pytest.fixture
def db():
    return server


def _schritt(ref="5b0e2c1a-0000-4000-8000-0000000000aa", weg="werkzeug", laeuft_ab="2099-01-01T00:00:00Z"):
    details = ({"weg": "werkzeug", "ref": ref, "agent_id": VEKTOR["anfrage"]["agent_id"],
                "agent_name": "coder", "tool_name": "shell_exec", "zusammenfassung": SUMMARY,
                "summary_sha256": of.summary_sha256(SUMMARY), "laeuft_ab": laeuft_ab}
               if weg == "werkzeug" else
               {"weg": "plan", "ref": ref, "agent_id": "a1", "agent_name": "planer", "plan_id": "p-1",
                "plan_revision": 1, "space_id": "s-1", "max_plan_cost_microusd": 2_500_000})
    return fe.eintragen("openfang", "agent_schritt", f"{weg}:{ref}", "Agent will etwas tun",
                        None, details)[0]


def test_eintrag_und_auftrag_mit_unterschrift(db, schluessel):
    k = _schritt()
    e = fe.offene("openfang")[0]
    nutzlast = of.entscheiden(e["details"], "zustimmen", "mira", k)
    auftrag = fe.auftrag_anlegen(k, "openfang_entscheidung", nutzlast, "mira")
    abgeholt = fe.auftraege_abholen("openfang")
    assert [str(a["id"]) for a in abgeholt] == [auftrag]
    inhalt = _pruefen(abgeholt[0]["nutzlast"])           # jsonb laesst den Text unveraendert
    assert inhalt["ergebnis"] == "zustimmen" and inhalt["sales_kennung"] == k
    assert fe.auftrag_ergebnis(auftrag, "openfang", True, None)
    assert fe.offene("openfang") == []


@pytest.mark.parametrize("nutzlast", [
    {}, {"entscheidung": "{}", "schluessel_id": "k", "signatur": "zz"},
    {"entscheidung": "{}", "schluessel_id": "k", "signatur": "a" * 128, "extra": "x"},
    {"entscheidung": "x" * 5000, "schluessel_id": "k", "signatur": "a" * 128}])
def test_nutzlast_ohne_gueltige_form_wird_abgewiesen(db, nutzlast):
    k = _schritt()
    with pytest.raises(fe.EingabeFehler):
        fe.auftrag_anlegen(k, "openfang_entscheidung", nutzlast, "mira")


def test_agenten_schritte_gehen_nicht_nach_rowboat():
    assert "agent_schritt" in fe.NICHT_NACH_ROWBOAT
    assert fe.ART_JE_HERKUNFT["openfang"] == "agent_schritt"


# ---------------------------------------------------------------------------
# Seite und Knopf
# ---------------------------------------------------------------------------

def _anmelden(rolle: str) -> TestClient:
    with server.pool.connection() as conn:
        conn.execute("truncate sales_test.benutzer cascade")
    server._q("insert into benutzer (name, rolle, passwort_hash, aktiv) values (%s,%s,%s,true)",
              ("mira", rolle, ui._passwort_hashen("korrekt-pferd-9")))
    c = TestClient(ui.app, headers=HOST)
    r = c.post("/login", data={"name": "mira", "passwort": "korrekt-pferd-9", "csrf": ui.CSRF_TOKEN},
               follow_redirects=False)
    assert r.status_code == 303
    return c


@pytest.fixture
def anmeldung(monkeypatch):
    monkeypatch.setattr(ui, "UI_SESSION_SECRET", "test-geheimnis-nur-fuer-die-suite")
    ui.ANMELDE_BREMSE.update({"fehler": 0, "gesperrt_bis": 0.0})
    yield _anmelden
    ui.ANMELDE_BREMSE.update({"fehler": 0, "gesperrt_bis": 0.0})


@pytest.fixture
def client(anmeldung):
    return anmeldung("freigeben")


@pytest.fixture
def client_lesen(anmeldung):
    return anmeldung("lesen")


def _entscheiden(c, kennung, entscheid, csrf=True):
    daten = {"kennung": kennung, "entscheid": entscheid}
    if csrf:
        daten["csrf"] = ui.CSRF_TOKEN
    return c.post("/freigaben/agent-schritt", data=daten, follow_redirects=False)


def test_seite_zeigt_schritt_mit_knoepfen(client, schluessel):
    k = _schritt()
    r = client.get(AGENTEN)
    assert r.status_code == 200
    assert f'id="{k}"' in r.text and "Agenten-Schritte" in r.text
    assert "coder" in r.text and "shell_exec" in r.text and "Zustimmen" in r.text and "Ablehnen" in r.text
    assert "geht nicht nach Rowboat" in r.text


def test_zustimmen_legt_unterschriebenen_auftrag_an(client, schluessel):
    k = _schritt()
    r = _entscheiden(client, k, "zustimmen")
    assert r.status_code == 303 and "agent_zustimmen" in r.headers["location"]
    auftraege = fe.auftraege_abholen("openfang")
    assert len(auftraege) == 1
    inhalt = _pruefen(auftraege[0]["nutzlast"])
    assert inhalt["weg"] == "werkzeug" and inhalt["ergebnis"] == "zustimmen"
    assert inhalt["bindung"]["summary_sha256"] == of.summary_sha256(SUMMARY)
    assert "mira" not in auftraege[0]["nutzlast"]["entscheidung"]
    # Ein zweiter Klick legt keinen zweiten Auftrag an.
    r = _entscheiden(client, k, "ablehnen")
    assert "agent_laeuft" in r.headers["location"]


def test_ablehnen_wird_ebenfalls_unterschrieben(client, schluessel):
    k = _schritt(weg="plan")
    r = _entscheiden(client, k, "ablehnen")
    assert "agent_ablehnen" in r.headers["location"]
    inhalt = _pruefen(fe.auftraege_abholen("openfang")[0]["nutzlast"])
    assert inhalt["weg"] == "plan" and inhalt["ergebnis"] == "ablehnen"


def test_rolle_lesen_sieht_keinen_reiter_und_darf_nicht(client_lesen, schluessel):
    k = _schritt()
    r = client_lesen.get(AGENTEN)
    assert f'id="{k}"' not in r.text
    r = _entscheiden(client_lesen, k, "zustimmen")
    assert r.status_code in (303, 403)
    assert fe.auftraege_abholen("openfang") == []


def test_abgelaufener_schritt_hat_keinen_knopf_und_legt_nichts_an(client, schluessel):
    k = _schritt(laeuft_ab="2020-01-01T00:00:00Z")
    r = client.get(AGENTEN)
    karte = r.text[r.text.index(f'id="{k}"'):]
    karte = karte[:karte.index("</section>")]          # die einzige Karte im Abschnitt
    assert "abgelaufen" in karte and 'name="entscheid"' not in karte
    r = _entscheiden(client, k, "zustimmen")
    assert "agent_veraltet" in r.headers["location"]
    assert fe.auftraege_abholen("openfang") == []


def test_ohne_csrf_nichts(client, schluessel):
    k = _schritt()
    r = _entscheiden(client, k, "zustimmen", csrf=False)
    assert r.status_code == 403
    assert fe.auftraege_abholen("openfang") == []


def test_ohne_schluessel_nichts(client, monkeypatch):
    monkeypatch.delenv(of.ENV_SCHLUESSEL_DATEI, raising=False)
    k = _schritt()
    r = _entscheiden(client, k, "zustimmen")
    assert "agent_ohne_schluessel" in r.headers["location"]
    assert fe.auftraege_abholen("openfang") == []


def test_verwerfen_gilt_nicht_fuer_agenten_schritte(client):
    k = _schritt()
    r = client.post("/aktion/eingang-verwerfen", data={"kennung": k, "csrf": ui.CSRF_TOKEN},
                    follow_redirects=False)
    assert "abgewiesen" in r.headers["location"]
    assert [e["kennung"] for e in fe.offene("openfang")] == [k]
    assert ui_freigabe_eingang.sichtbar  # Modul geladen
