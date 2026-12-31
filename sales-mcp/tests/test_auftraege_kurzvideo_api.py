"""Annahme POST /api/auftraege/kurzvideo (Rowboat -> Werkbank, Kurzvideo Stufe 4), ohne Datenbank.

Rekorder und Fixtures kommen aus test_auftraege_api.py; hier bestellt `bestaetigen` immer wie das echte Ja
(`video_uebergabe._bestellung`), damit die Angaben des Auftrags mitgeprueft werden. Der Laden heisst `markea`."""
import copy
import json
from pathlib import Path

import pytest

from test_auftraege_api import (AID, ANZEIGE, FREMD, KOPF, UID, URL as URL_VIDEO, buch, client,  # noqa: F401
                                konzept as videokonzept, rumpf as video_rumpf)

import kurzvideo_konzept
import kurzvideo_lesen
import server
import video_uebergabe as vu

URL = "/api/auftraege/kurzvideo"
BASIS = json.loads(Path(__file__).with_name("kurzvideo_vektoren.json").read_text(encoding="utf-8"))["basis"]
PFAD, NAME = "knowledge/Konzepte/Reel.html", "Reel"
PASST_NICHT = {"fehler": "Die Angaben passen nicht zum Konzept."}


@pytest.fixture(autouse=True)
def laden(buch, monkeypatch):  # noqa: F811
    monkeypatch.setenv("MARKETING_MANDANT", "markea")
    monkeypatch.setenv("MARKETING_MANDANTEN_ERLAUBT", "markeb")
    monkeypatch.setenv("LADEN_PRAEFIX", "ladena")
    buch.bestellen = True


def kurzvideo(**ueber):
    return {**copy.deepcopy(BASIS), **ueber}


def rumpf(k=None, **ueber):
    k = kurzvideo() if k is None else k
    r = {"thema": str(k.get("thema")).strip(), "zielgruppe": str(k.get("zielgruppe")).strip(),
         "sekunden": k.get("sekunden"), "kurzvideo": k, "pfad": PFAD, "name": NAME}
    r.update(ueber)
    return r


def senden(client, **ueber):  # noqa: F811
    return client.post(URL, json=rumpf(**ueber), headers=KOPF)


def bestellt(buch):  # noqa: F811
    """-> (laden, mandant, art, eingabe) des einzigen Aufrufs von auftrag.sales_anlegen."""
    ((_, params),) = buch.buch_aufrufe
    return params[0], params[1], params[2], json.loads(params[3])


@pytest.mark.parametrize("marke, mandant", [(None, "markea"), ("markea", "markea"), ("markeb", "markeb")])
def test_gueltig_legt_den_auftrag_an(client, buch, monkeypatch, marke, mandant):  # noqa: F811
    monkeypatch.setenv("MARKETING_ANZEIGE_URL", ANZEIGE)
    r = senden(client, **({"marke": marke} if marke else {}))
    assert r.status_code == 200
    assert r.json() == {"status": "angelegt", "auftrag": AID[:8], "marke": mandant,
                        "link": f"{ANZEIGE}/oberflaeche/werkbank/{AID}"}
    (_, sha), = buch.anlegen
    dazu = {"pfad": PFAD, "name": NAME, **({"marke": marke} if marke else {})}
    assert bestellt(buch) == ("ladena", mandant, "video", {
        "thema": BASIS["thema"].strip(), "zielgruppe": BASIS["zielgruppe"].strip(), "sekunden": BASIS["sekunden"],
        "von": "rowboat", "kurzvideo": {**BASIS, **dazu}, "konzept_sha": sha, "uebergabe": UID})
    assert buch.bestaetigungen == [(UID, "rowboat", (), {"ablehnung_verwirft": True})]


def test_ganze_zahlen_werden_int(client, buch):  # noqa: F811
    assert senden(client, k=kurzvideo(version=2.0, sekunden=float(BASIS["sekunden"]))).status_code == 200
    eingabe = bestellt(buch)[3]
    for wert in (eingabe["sekunden"], eingabe["kurzvideo"]["sekunden"], eingabe["kurzvideo"]["version"]):
        assert type(wert) is int
    assert senden(client).status_code == 409                       # 30 und 30.0 sind dasselbe Konzept


@pytest.mark.parametrize("kopf", [{}, {"Authorization": "Bearer falsch"}, {"Authorization": "Bearer " + FREMD}])
def test_nur_mit_dem_schluessel_rowboat(client, buch, kopf):  # noqa: F811
    r = client.post(URL, json=rumpf(), headers=kopf)
    assert r.status_code == 401 and r.json() == {"fehler": "Nicht berechtigt."} and buch.anlegen == []


def test_nur_post_und_nur_genau_dieser_pfad_ohne_sitzung(client, buch):  # noqa: F811
    assert client.get(URL, headers=KOPF).status_code == 405
    for pfad in (URL + "/x", URL + "x", "/api/auftraege", "/api/auftraege/kurz"):
        assert client.post(pfad, json=rumpf(), headers=KOPF, follow_redirects=False).status_code in (303, 401, 403)
    assert buch.anlegen == []


@pytest.mark.parametrize("k", [
    kurzvideo(sekunden=5), kurzvideo(version=1), kurzvideo(abschnitte=[]), kurzvideo(firma="markeb"),
    kurzvideo(pfad="x"), kurzvideo(marke="markeb"), kurzvideo(steuerung={"ton": "x"}), {},
], ids=["sekunden", "version", "abschnitte", "firma", "pfad", "marke", "steuerung", "leer"])
def test_ungueltiges_konzept_erster_satz(client, buch, k):  # noqa: F811
    r = client.post(URL, json=rumpf(k), headers=KOPF)
    assert r.status_code == 400 and r.json() == {"fehler": kurzvideo_lesen.pruefen(k)[0]}
    assert buch.anlegen == []


@pytest.mark.parametrize("wert", [None, "x", [], 3])
def test_ohne_objekt_kurzvideo_400(client, buch, wert):  # noqa: F811
    r = client.post(URL, json={**rumpf(), "kurzvideo": wert}, headers=KOPF)
    assert r.status_code == 400 and r.json() == {"fehler": "Das Kurzvideo-Konzept muss ein Objekt sein."}


@pytest.mark.parametrize("ueber", [{"thema": "Etwas anderes"}, {"zielgruppe": "Andere"}, {"sekunden": 31},
                                   {"sekunden": True}, {"sekunden": "30"}, {"sekunden": None}])
def test_angaben_muessen_zum_konzept_passen(client, buch, ueber):  # noqa: F811
    r = senden(client, **ueber)
    assert r.status_code == 400 and r.json() == PASST_NICHT and buch.anlegen == []


@pytest.mark.parametrize("ueber", [{"thema": 3}, {"thema": None}, {"zielgruppe": ["x"]}])
def test_angaben_muessen_text_sein(client, buch, ueber):  # noqa: F811
    r = senden(client, **ueber)
    assert r.status_code == 400 and r.json() == {"fehler": "Thema und Zielgruppe müssen Text sein."}


@pytest.mark.parametrize("feld", ["pfad", "name"])
@pytest.mark.parametrize("wert", [3, "x" * 501, "\U0001f600" * 251])
def test_pfad_und_name_kurzer_text(client, buch, feld, wert):  # noqa: F811
    r = senden(client, **{feld: wert})
    assert r.status_code == 400 and buch.anlegen == []
    assert r.json() == {"fehler": f"Das Feld {feld} des Konzepts muss ein kurzer Text sein."}


def test_zu_grosses_konzept_400(client, buch, monkeypatch):  # noqa: F811
    monkeypatch.setattr(kurzvideo_konzept, "BLOCK_MAX", 500)
    r = senden(client)
    assert r.status_code == 400 and r.json() == {"fehler": "Das Konzept ist größer als 500 Zeichen."}
    assert buch.anlegen == []


def test_nul_im_text_400(client, buch):  # noqa: F811
    r = senden(client, k=kurzvideo(hook="a\x00b"))
    assert r.status_code == 400 and r.json() == {"fehler": "Der Rumpf enthält ungültige Zeichen."}


@pytest.mark.parametrize("marke, satz", [
    ("markec", "Dieser Laden ist für die Marke markec nicht freigegeben."),
    ("Marke B", "Das Konzept gehört zu einer anderen Firma als dieser Laden."),
    (7, "Das Konzept gehört zu einer anderen Firma als dieser Laden."),
])
def test_marke_nicht_frei_oder_kein_kurzname(client, buch, marke, satz):  # noqa: F811
    r = senden(client, marke=marke)
    assert r.status_code == 400 and r.json() == {"fehler": satz} and buch.anlegen == []


def test_fremdes_schema_400(client, buch, monkeypatch):  # noqa: F811
    monkeypatch.setattr(server, "SCHEMA", "laden_x")
    r = senden(client)
    assert r.status_code == 400 and r.json() == {"fehler": vu.SATZ_KEIN_AUFTRAGSBUCH}


def test_doppelschutz_haengt_am_inhalt(client, buch):  # noqa: F811
    assert senden(client).status_code == 200
    # auftrag, pfad, name und der Weg der Laden-Marke gehoeren nicht zum Inhalt ...
    for ueber in ({"pfad": "knowledge/Konzepte/B.html", "name": "B"}, {"marke": "markea"},
                  {"k": kurzvideo(auftrag="0badc0de")}):
        r = senden(client, **ueber)
        assert r.status_code == 409 and r.json() == {"fehler": vu.SATZ_DOPPELT}
    # ... eine andere Marke und ein anderer Text schon.
    assert senden(client, marke="markeb").status_code == 200
    assert senden(client, k=kurzvideo(kernaussage="Ein anderer Kern.")).status_code == 200
    assert len({sha for _, sha in buch.anlegen}) == 3


def test_antworten_des_doppelschutzes_und_der_grenzen(client, buch, monkeypatch):  # noqa: F811
    monkeypatch.setenv("MARKETING_ANZEIGE_URL", ANZEIGE)
    buch.satz = vu.SATZ_VOLL
    assert senden(client).status_code == 429
    buch.satz, buch.laeuft = None, AID
    r = senden(client)
    assert r.status_code == 409 and r.json() == {"fehler": f"Dieses Konzept läuft schon als Auftrag {AID[:8]}.",
                                                 "link": f"{ANZEIGE}/oberflaeche/werkbank/{AID}"}
    buch.laeuft, buch.bestellen = None, False
    grenze = "Heute sind schon zwei Videos bestellt – morgen wieder."
    buch.antwort = ("abgelehnt", grenze)
    r = senden(client)
    assert r.status_code == 429 and r.json() == {"fehler": grenze}


def test_stoerung_503(client, buch):  # noqa: F811
    buch.ausfall = RuntimeError("weg")
    r = senden(client)
    assert r.status_code == 503 and r.json() == {"fehler": vu.SATZ_UNKLAR}


# --- Die gespeicherte Zeile: das Nachholen des Auftrag-Boten bestellt allein aus ihr ------------------------------

def test_bestellung_aus_der_gespeicherten_zeile_prueft_neu(client, buch, monkeypatch):  # noqa: F811
    assert senden(client, marke="markeb").status_code == 200
    (zeile, sha), = buch.anlegen
    zeile = json.loads(json.dumps(zeile))                            # wie aus jsonb gelesen
    (laden_, mandant, eingabe), satz = vu._bestellung(UID, zeile)
    assert satz is None and (laden_, mandant) == ("ladena", "markeb") and eingabe["konzept_sha"] == sha
    assert vu._schluessel_der_zeile(zeile, sha) == [sha]
    monkeypatch.setenv("MARKETING_MANDANTEN_ERLAUBT", "")
    assert vu._bestellung(UID, zeile) == (None, "Dieser Laden ist für die Marke markeb nicht freigegeben.")
    zeile["kurzvideo"]["sekunden"] = 5
    assert vu._bestellung(UID, zeile)[0] is None


def test_langes_konzept_wird_nie_als_kurzvideo_gelesen(client, buch):  # noqa: F811
    # Ein Schluessel `kurzvideo` im langen Konzept (vom Modell geschrieben) darf die Regeln zur Marke nicht umgehen.
    k = videokonzept(firma="markea", kurzvideo={**BASIS, "marke": "markeb"})
    r = client.post(URL_VIDEO, json=video_rumpf(k), headers=KOPF)
    assert r.status_code == 200 and r.json()["marke"] == "markea"
    laden_, mandant, _, eingabe = bestellt(buch)
    assert mandant == "markea" and "kurzvideo" not in eingabe and "kurzvideo" not in eingabe["konzept"]


def test_eingaenge_nehmen_nur_ihre_form(client, buch):  # noqa: F811
    assert client.post(URL, json=video_rumpf(), headers=KOPF).status_code == 400
    assert client.post(URL_VIDEO, json=rumpf(), headers=KOPF).status_code == 400
    assert buch.anlegen == []
