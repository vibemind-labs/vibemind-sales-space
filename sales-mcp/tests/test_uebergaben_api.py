"""Uebergaben fuer den Marketing-Reiter (K13): GET /api/uebergaben, POST /api/uebergaben/ja|nein.

Ohne Datenbank: `server._q` beantwortet nur die Schluessel-Abfrage (der echte Aufloeser laeuft mit);
`video_uebergabe.offene/bestaetigen/verwerfen/warum_nicht` werden ersetzt. Die Regeln des Ja selbst pruefen
test_video_uebergabe*.py (CI mit sales_test).

WELCHE KAPUTTE FASSUNG FAENGT DAS?
-------------------------------------------------------------------------
Ein Endpunkt, den der Rowboat-Schluessel oder gar keiner erreicht; ein Ja, das an `bestaetigen` vorbei einen
Auftrag anlegt; ein Fehlertext oder Schluessel im Log; unsichtbare Steuerzeichen, die ungesehen hinausgehen;
eine Wache, die neben diesen Pfaden noch andere ohne Sitzung durchlaesst.
"""
import logging
import os

import pytest

os.environ["SALES_DB_SCHEMA"] = "sales_test"
os.environ.setdefault("SALES_DB_URL", "postgresql://x:y@127.0.0.1:1/x")

from starlette.testclient import TestClient  # noqa: E402

import freigabe_eingang as fe  # noqa: E402
import server  # noqa: E402
import ui  # noqa: E402
import ui_uebergaben_api as api  # noqa: E402
import video_uebergabe  # noqa: E402

HOST = {"host": "127.0.0.1:8791"}
SCHLUESSEL = "test-schluessel-marketing-uebergabe-nur-fuer-die-suite"
ROWBOAT = "test-schluessel-rowboat-nur-fuer-die-suite"
UID = "0123abcd-0000-4000-8000-0000000000aa"
AID = "0123abcd-0000-4000-8000-0000000000bb"
KOPF = {"Authorization": "Bearer " + SCHLUESSEL}


class Laden:
    def __init__(self):
        self.offen = []
        self.ja = []
        self.nein = []
        self.antwort_ja = ("ok", {"auftrag": AID[:8], "id": AID})
        self.verworfen = True
        self.fehler = None
        self.schluessel = [{"herkunft": "marketing-uebergabe", "hash": fe._hash(SCHLUESSEL)},
                           {"herkunft": "rowboat", "hash": fe._hash(ROWBOAT)}]

    def q(self, sql, params=()):
        if "freigabe_schluessel" in sql:
            return list(self.schluessel)
        raise AssertionError(f"unerwartete Abfrage: {sql}")

    def offene(self):
        if self.fehler:
            raise self.fehler
        return list(self.offen)

    def bestaetigen(self, kennung, von):
        if self.fehler:
            raise self.fehler
        self.ja.append((kennung, von))
        return self.antwort_ja

    def verwerfen(self, kennung, von):
        self.nein.append((kennung, von))
        return self.verworfen

    def warum_nicht(self, kennung):
        return "entschieden", video_uebergabe.SATZ_ENTSCHIEDEN


@pytest.fixture(scope="session", autouse=True)
def schema_wache():
    assert server.SCHEMA == "sales_test"


@pytest.fixture
def laden(monkeypatch):
    l = Laden()
    monkeypatch.setattr(server, "_q", l.q)
    for name in ("offene", "bestaetigen", "verwerfen", "warum_nicht"):
        monkeypatch.setattr(video_uebergabe, name, getattr(l, name))
    monkeypatch.setenv("MARKETING_MANDANT", "beispielfirma")
    monkeypatch.setattr(ui, "UI_SESSION_SECRET", "test-geheimnis-nur-fuer-die-suite")
    return l


@pytest.fixture
def client(laden):
    return TestClient(ui.app, headers=HOST)


def zeile(**ueber):
    k = {"thema": "Beispielthema‮", "minuten": 4, "zielgruppe": "Leute", "hook": "h", "kernaussage": "k",
         "abschluss": "a", "firma": "beispielfirma", "name": "beispiel", "pfad": "knowledge/Konzepte/b.html",
         "stufen": [{"name": "Eins", "szenen": [{"kurz": "S1", "bildart": "slide", "notiz": "n"}, "kaputt"]}]}
    z = {"id": UID, "konzept": k, "konzept_sha": "x", "fehler": None, "erstellt_am": None, "alter_s": 120,
         "frueher_auftrag": None}
    z.update(ueber)
    return z


def test_liste_mit_mandant_und_sichtbaren_steuerzeichen(client, laden):
    laden.offen = [zeile()]
    r = client.get(api.PFAD, headers=KOPF)
    assert r.status_code == 200
    d = r.json()
    assert d["mandant"] == "beispielfirma" and d["hinweis"]
    (u,) = d["uebergaben"]
    assert u["id"] == UID and u["vorgang"] == UID[:8]
    assert u["thema"] == "Beispielthema⟨U+202E⟩"
    assert u["stufen"] == [{"name": "Eins", "szenen": [{"kurz": "S1", "bildart": "slide", "notiz": "n"}]}]
    assert u["doppelt"] is False and u["frueher_auftrag"] == ""


def test_doppelte_datei_wird_markiert(client, laden):
    laden.offen = [zeile(), zeile(id=AID)]
    assert [u["doppelt"] for u in client.get(api.PFAD, headers=KOPF).json()["uebergaben"]] == [True, True]


@pytest.mark.parametrize("kopf", [{}, {"Authorization": "Bearer " + ROWBOAT}, {"Authorization": "Bearer falsch"}])
@pytest.mark.parametrize("methode,pfad", [("GET", api.PFAD), ("POST", api.PFAD + "/ja"), ("POST", api.PFAD + "/nein")])
def test_nur_der_marketing_schluessel(client, laden, kopf, methode, pfad):
    r = client.request(methode, pfad, json={"id": UID}, headers=kopf, follow_redirects=False)
    assert r.status_code == 401
    assert laden.ja == [] and laden.nein == []


def test_ja_geht_durch_bestaetigen(client, laden):
    r = client.post(api.PFAD + "/ja", json={"id": UID}, headers=KOPF)
    assert r.status_code == 200 and r.json() == {"ergebnis": "ok", "auftrag": AID[:8], "id": AID}
    assert laden.ja == [(UID, api.AKTEUR)]


def test_ja_abgelehnt_ist_409_mit_satz(client, laden):
    laden.antwort_ja = ("abgelehnt", "Heute sind schon genug Videos bestellt.")
    r = client.post(api.PFAD + "/ja", json={"id": UID}, headers=KOPF)
    assert r.status_code == 409
    assert r.json() == {"fehler": "Heute sind schon genug Videos bestellt.", "ergebnis": "abgelehnt"}


@pytest.mark.parametrize("rumpf", [{"id": "kein-uuid"}, {}, [UID], {"id": 5}])
def test_ungueltige_kennung_404(client, laden, rumpf):
    r = client.post(api.PFAD + "/ja", json=rumpf, headers=KOPF)
    assert r.status_code == 404 and r.json()["ergebnis"] == "fehlt"
    assert laden.ja == []


def test_zu_grosser_rumpf_413(client, laden):
    r = client.post(api.PFAD + "/nein", content=b'{"id": "' + b"x" * 5000 + b'"}', headers=KOPF)
    assert r.status_code == 413 and laden.nein == []


def test_nein_verwirft_oder_sagt_warum_nicht(client, laden):
    assert client.post(api.PFAD + "/nein", json={"id": UID}, headers=KOPF).json() == {"ergebnis": "verworfen"}
    assert laden.nein == [(UID, api.AKTEUR)]
    laden.verworfen = False
    r = client.post(api.PFAD + "/nein", json={"id": UID}, headers=KOPF)
    assert r.status_code == 409 and r.json()["ergebnis"] == "entschieden"


def test_ausfall_ohne_text_im_log(client, laden, caplog):
    laden.fehler = RuntimeError("geheimer Inhalt")
    with caplog.at_level(logging.ERROR, logger="sales-ui"):
        r1 = client.get(api.PFAD, headers=KOPF)
        r2 = client.post(api.PFAD + "/ja", json={"id": UID}, headers=KOPF)
    assert r1.status_code == 503 and r1.json() == {"fehler": video_uebergabe.SATZ_NICHT_LESBAR}
    assert r2.status_code == 503 and r2.json() == {"fehler": video_uebergabe.SATZ_UNKLAR}
    assert "geheimer" not in caplog.text and SCHLUESSEL not in caplog.text


def test_wache_laesst_nur_diese_pfade_durch(client, laden):
    assert client.get(api.PFAD, headers=KOPF, follow_redirects=False).status_code == 200
    assert client.get(api.PFAD + "/andere", headers=KOPF, follow_redirects=False).status_code in (303, 401)
    assert client.get("/", follow_redirects=False).status_code in (303, 401)


def test_herkunft_hat_einen_schluessel_aber_keine_freigabe():
    import ui_freigabe_api
    assert "marketing-uebergabe" in fe._SCHLUESSEL_HERKUENFTE
    assert "marketing-uebergabe" not in ui_freigabe_api.FREIGABE_HERKUENFTE
    assert "marketing-uebergabe" not in fe.ART_JE_HERKUNFT
