"""Annahme POST /api/auftraege/strich (Rowboat -> Werkbank, Strich-Reel), ohne Datenbank.

Rekorder und Fixtures aus test_auftraege_api.py, wie test_auftraege_kurzvideo_api.py. `strich_lesen.py` stammt aus
vibemind-os (`spaces/rowboat/deploy/headless/auftraege/`) und liegt hier BYTE-GLEICH: nie hier aendern, sondern dort,
danach neu kopieren und den Hash nachziehen. Seine Regeln prueft vibemind-os (`test_auftraege_strich.py`)."""
import copy
import hashlib
import json
from pathlib import Path

import pytest

from test_auftraege_api import AID, ANZEIGE, FREMD, KOPF, UID, buch, client  # noqa: F401
from test_auftraege_kurzvideo_api import URL as URL_KURZVIDEO, bestellt, rumpf as kurzvideo_rumpf

import kurzvideo_konzept
import strich_konzept
import strich_lesen
import video_uebergabe as vu

URL = "/api/auftraege/strich"
PFAD, NAME = "knowledge/Konzepte/Strich/Folge 1.html", "Folge 1"
SHA_PRUEFER = "7a8e2df58cbc8c2796458e0c7b21e4e0103981d0594c93986f02ba7800b0da45"
STRICH = {
    "titel": "PROBE", "thema": "Handy am Esstisch",
    "rollen": {"TIM": {"art": "tim", "farbe": [24, 24, 28]}},
    "sketche": [{"figuren": {"TIM": {"x": 300}}, "ablauf": [{"wer": "TIM", "text": "Erst ein Foto."}]}] * 2,
    "schluss": {"gross": "{s} Sekunden.", "danach": "Gern.", "frage": "Und jetzt?", "klein": "Ende."},
}


@pytest.fixture(autouse=True)
def laden(buch, monkeypatch):  # noqa: F811
    monkeypatch.setenv("MARKETING_MANDANT", "markea")
    monkeypatch.setenv("MARKETING_MANDANTEN_ERLAUBT", "markeb")
    monkeypatch.setenv("LADEN_PRAEFIX", "ladena")
    monkeypatch.setenv(strich_konzept.AN_ENV, "an")
    monkeypatch.delenv(kurzvideo_konzept.AN_ENV, raising=False)  # die Schalter haengen nicht zusammen
    monkeypatch.delenv(strich_konzept.ZEICHEN_ENV, raising=False)
    buch.bestellen = True


def strich(**ueber):
    return {**copy.deepcopy(STRICH), **ueber}


def senden(client, kopf=KOPF, **ueber):  # noqa: F811
    r = {"thema": "Handy am Esstisch", "strich": strich(), "pfad": PFAD, "name": NAME, **ueber}
    return client.post(URL, json=r, headers=kopf)


def test_pruefer_byte_gleich_gepinnt():
    roh = Path(strich_lesen.__file__).read_bytes()
    assert hashlib.sha256(roh).hexdigest() == SHA_PRUEFER and roh.isascii() and b"\r" not in roh
    wurzel = Path(__file__).resolve().parents[2]
    assert "sales-mcp/strich_lesen.py -text" in (wurzel / ".gitattributes").read_text(encoding="utf-8").splitlines()


@pytest.mark.parametrize("marke, mandant", [(None, "markea"), ("markeb", "markeb")])
def test_gueltig_legt_den_auftrag_an(client, buch, monkeypatch, marke, mandant):  # noqa: F811
    monkeypatch.setenv("MARKETING_ANZEIGE_URL", ANZEIGE)
    dazu = {"marke": marke} if marke else {}
    r = senden(client, **dazu)
    assert r.status_code == 200 and r.json() == {"status": "angelegt", "auftrag": AID[:8], "marke": mandant,
                                                 "link": f"{ANZEIGE}/oberflaeche/werkbank/{AID}"}
    (_, sha), = buch.anlegen
    assert bestellt(buch) == ("ladena", mandant, "video", {
        "thema": "Handy am Esstisch", "von": "rowboat",
        "kurzvideo": {"form": "strich", "strich": STRICH, "pfad": PFAD, "name": NAME, **dazu},
        "konzept_sha": sha, "uebergabe": UID})


@pytest.mark.parametrize("wert", [None, "", "1", "AN", "aus"])
def test_ausgeschaltet_ist_die_vorgabe(client, buch, monkeypatch, wert):  # noqa: F811
    monkeypatch.setenv(kurzvideo_konzept.AN_ENV, "an")           # der Schalter der Kurzvideos zaehlt hier nicht
    if wert is None:
        monkeypatch.delenv(strich_konzept.AN_ENV)
    else:
        monkeypatch.setenv(strich_konzept.AN_ENV, wert)
    r = senden(client)
    assert r.status_code == 409 and r.json() == {"fehler": strich_konzept.SATZ_AUS} and buch.anlegen == []


@pytest.mark.parametrize("kopf", [{}, {"Authorization": "Bearer " + FREMD}])
def test_nur_mit_dem_schluessel_rowboat(client, buch, kopf):  # noqa: F811
    assert senden(client, kopf).status_code == 401 and buch.anlegen == []


@pytest.mark.parametrize("ueber, satz", [
    ({"strich": None}, "Der Auftrag muss ein Objekt sein."),
    ({"strich": strich(stimme="konto:x")}, 'Der Auftrag kennt kein Feld "stimme".'),
    ({"thema": "Etwas anderes"}, "Die Angaben passen nicht zum Konzept."),
    ({"thema": None}, "Die Angaben passen nicht zum Konzept."),
    ({"pfad": 3}, "Das Feld pfad des Konzepts muss ein kurzer Text sein."),
    ({"name": "x" * 501}, "Das Feld name des Konzepts muss ein kurzer Text sein."),
    ({"marke": "markec"}, "Dieser Laden ist für die Marke markec nicht freigegeben."),
])
def test_ungueltig_400(client, buch, ueber, satz):  # noqa: F811
    r = senden(client, **ueber)
    assert r.status_code == 400 and r.json() == {"fehler": satz} and buch.anlegen == []


@pytest.mark.parametrize("roh, grenze", [("27", 27), ("0", 0), ("viel", 0), ("-5", 0)])
def test_zeichengrenze(client, buch, monkeypatch, roh, grenze):  # noqa: F811
    monkeypatch.setenv(strich_konzept.ZEICHEN_ENV, roh)
    r = senden(client)
    n = strich_lesen.zeichen(STRICH)
    assert n > grenze and r.status_code == 400
    assert r.json() == {"fehler": f"Der gesprochene Text hat {n} Zeichen; erlaubt sind {grenze}."}


def test_zeichengrenze_vorgabe_und_harte_grenze(monkeypatch):
    assert strich_konzept.zeichen_max() == 600
    monkeypatch.setenv(strich_konzept.ZEICHEN_ENV, "99999")
    assert strich_konzept.zeichen_max() == strich_lesen.ZEICHEN_HOECHST


def test_doppelschutz_haengt_am_inhalt(client, buch):  # noqa: F811
    assert senden(client).status_code == 200
    assert senden(client, pfad="knowledge/Konzepte/Strich/B.html", name="B").json() == {"fehler": vu.SATZ_DOPPELT}
    assert senden(client, strich=strich(titel="FOLGE 2")).status_code == 200


def test_tagesgrenze_429(client, buch):  # noqa: F811
    grenze = "Heute sind schon zwei Videos bestellt – morgen wieder."
    buch.bestellen, buch.antwort = False, ("abgelehnt", grenze)
    r = senden(client)
    assert r.status_code == 429 and r.json() == {"fehler": grenze}


def test_nachholen_prueft_schalter_und_grenze_neu(client, buch, monkeypatch):  # noqa: F811
    assert senden(client).status_code == 200
    (zeile, sha), = buch.anlegen
    zeile = json.loads(json.dumps(zeile))
    (_, mandant, eingabe), satz = vu._bestellung(UID, zeile)
    assert satz is None and mandant == "markea" and eingabe["konzept_sha"] == sha
    monkeypatch.setenv(strich_konzept.ZEICHEN_ENV, "5")
    assert "erlaubt sind 5" in vu._bestellung(UID, zeile)[1]
    monkeypatch.delenv(strich_konzept.AN_ENV)
    assert vu._bestellung(UID, zeile) == (None, strich_konzept.SATZ_AUS)
    assert strich_konzept.SATZ_AUS in vu.SAETZE_LADEN             # die Uebergabe wird dafuer nie verworfen


def test_eingaenge_nehmen_nur_ihre_form(client, buch, monkeypatch):  # noqa: F811
    monkeypatch.setenv(kurzvideo_konzept.AN_ENV, "an")
    assert senden(client, strich=kurzvideo_rumpf()["kurzvideo"]).status_code == 400
    # `form` im Kurzvideo-Rumpf fuehrt nie am Schalter und am Pruefer des Strich-Reels vorbei
    verkleidet = {**kurzvideo_rumpf(), "kurzvideo": {"form": "strich", "strich": STRICH}}
    assert client.post(URL_KURZVIDEO, json=verkleidet, headers=KOPF).status_code == 400
    assert buch.anlegen == []


def test_schalter_steht_an_annahme_und_bote():
    compose = (Path(__file__).resolve().parents[2] / "docker-compose.yml").read_text(encoding="utf-8")
    for name in ("sales-ui", "auftrag-bote"):
        teil = compose.split(f"\n  {name}:\n", 1)[1].split("\n\n  ", 1)[0]
        assert "STRICH_REEL_BESTELLEN=${STRICH_REEL_BESTELLEN:-}" in teil and "STRICH_ZEICHEN=" in teil, name
