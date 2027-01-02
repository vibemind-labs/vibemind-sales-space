"""Annahme POST /api/auftraege/song (Rowboat -> Werkbank, Song-Reel), ohne Datenbank.

Rekorder und Fixtures aus test_auftraege_api.py, wie test_auftraege_strich_api.py. `song_lesen.py` stammt aus
vibemind-os (`spaces/marketing/workers/`) und liegt hier BYTE-GLEICH: nie hier aendern, sondern dort, danach neu
kopieren und den Hash nachziehen. Seine Regeln prueft vibemind-os."""
import copy
import hashlib
import json
from pathlib import Path

import pytest

from test_auftraege_api import AID, ANZEIGE, FREMD, KOPF, UID, buch, client  # noqa: F401
from test_auftraege_kurzvideo_api import URL as URL_KURZVIDEO, bestellt, rumpf as kurzvideo_rumpf
from test_auftraege_strich_api import STRICH, URL as URL_STRICH

import kurzvideo_konzept
import song_konzept
import song_lesen
import strich_konzept
import video_uebergabe as vu

URL = "/api/auftraege/song"
PFAD, NAME = "knowledge/Konzepte/Song/Folge 1.html", "Folge 1"
SHA_PRUEFER = "1f89ff86531730a7c8b2a25ec58407566386299ce84d7cb6f8dcdbc983a00afc"
SONG = {
    "titel": "AMPELLIED", "thema": "Warten an der Ampel", "song": "ampellied",
    "rollen": {"saenger": "igel", "partner": "ente"},
    "szenen": [{"ab_zeile": 0, "art": "spiel"}, {"ab_zeile": 2, "art": "nah", "zeichen": "herz"}],
    "schluss": {"gross": "Immer noch rot?", "marke": "Muster"},
}


@pytest.fixture(autouse=True)
def laden(buch, monkeypatch):  # noqa: F811
    monkeypatch.setenv("MARKETING_MANDANT", "markea")
    monkeypatch.setenv("MARKETING_MANDANTEN_ERLAUBT", "markeb")
    monkeypatch.setenv("LADEN_PRAEFIX", "ladena")
    monkeypatch.setenv(song_konzept.AN_ENV, "an")
    for form in (kurzvideo_konzept, strich_konzept):             # die Schalter haengen nicht zusammen
        monkeypatch.delenv(form.AN_ENV, raising=False)
    buch.bestellen = True


def song(**ueber):
    return {**copy.deepcopy(SONG), **ueber}


def senden(client, kopf=KOPF, **ueber):  # noqa: F811
    r = {"thema": "Warten an der Ampel", "song": song(), "pfad": PFAD, "name": NAME, **ueber}
    return client.post(URL, json=r, headers=kopf)


def test_pruefer_byte_gleich_gepinnt():
    roh = Path(song_lesen.__file__).read_bytes()
    assert hashlib.sha256(roh).hexdigest() == SHA_PRUEFER and roh.isascii() and b"\r" not in roh
    wurzel = Path(__file__).resolve().parents[2]
    assert "sales-mcp/song_lesen.py -text" in (wurzel / ".gitattributes").read_text(encoding="utf-8").splitlines()


@pytest.mark.parametrize("marke, mandant", [(None, "markea"), ("markeb", "markeb")])
def test_gueltig_legt_den_auftrag_an(client, buch, monkeypatch, marke, mandant):  # noqa: F811
    monkeypatch.setenv("MARKETING_ANZEIGE_URL", ANZEIGE)
    dazu = {"marke": marke} if marke else {}
    r = senden(client, **dazu)
    assert r.status_code == 200 and r.json() == {"status": "angelegt", "auftrag": AID[:8], "marke": mandant,
                                                 "link": f"{ANZEIGE}/oberflaeche/werkbank/{AID}"}
    (_, sha), = buch.anlegen
    assert bestellt(buch) == ("ladena", mandant, "video", {
        "thema": "Warten an der Ampel", "von": "rowboat",
        "kurzvideo": {"form": "song", "song": SONG, "pfad": PFAD, "name": NAME, **dazu},
        "konzept_sha": sha, "uebergabe": UID})


def test_ohne_thema_gilt_der_titel(client, buch):  # noqa: F811
    ohne = {k: w for k, w in song().items() if k != "thema"}
    assert senden(client, song=ohne).status_code == 400 and buch.anlegen == []
    assert senden(client, song=ohne, thema="AMPELLIED").status_code == 200


@pytest.mark.parametrize("wert", [None, "", "1", "AN", "aus"])
def test_ausgeschaltet_ist_die_vorgabe(client, buch, monkeypatch, wert):  # noqa: F811
    for form in (kurzvideo_konzept, strich_konzept):             # deren Schalter zaehlen hier nicht
        monkeypatch.setenv(form.AN_ENV, "an")
    if wert is None:
        monkeypatch.delenv(song_konzept.AN_ENV)
    else:
        monkeypatch.setenv(song_konzept.AN_ENV, wert)
    r = senden(client)
    assert r.status_code == 409 and r.json() == {"fehler": song_konzept.SATZ_AUS} and buch.anlegen == []


@pytest.mark.parametrize("kopf", [{}, {"Authorization": "Bearer " + FREMD}])
def test_nur_mit_dem_schluessel_rowboat(client, buch, kopf):  # noqa: F811
    assert senden(client, kopf).status_code == 401 and buch.anlegen == []


@pytest.mark.parametrize("ueber, satz", [
    ({"song": None}, "Der Auftrag muss ein Objekt sein."),
    ({"song": "ampellied"}, "Der Auftrag muss ein Objekt sein."),
    ({"song": song(songtext="la la")}, 'Der Auftrag kennt kein Feld "songtext".'),
    ({"song": song(rollen={"saenger": "igel"})}, 'Szene 1 braucht einen "partner" in "rollen".'),
    ({"thema": "Etwas anderes"}, "Die Angaben passen nicht zum Konzept."),
    ({"thema": None}, "Die Angaben passen nicht zum Konzept."),
    ({"pfad": 3}, "Das Feld pfad des Konzepts muss ein kurzer Text sein."),
    ({"name": "x" * 501}, "Das Feld name des Konzepts muss ein kurzer Text sein."),
    ({"marke": "markec"}, "Dieser Laden ist für die Marke markec nicht freigegeben."),
])
def test_ungueltig_400(client, buch, ueber, satz):  # noqa: F811
    r = senden(client, **ueber)
    assert r.status_code == 400 and r.json() == {"fehler": satz} and buch.anlegen == []


def test_groessengrenze(monkeypatch):
    assert song_konzept.pruefen(SONG, PFAD, NAME) is None
    monkeypatch.setattr(song_konzept, "BLOCK_MAX", 50)
    assert song_konzept.pruefen(SONG, PFAD, NAME) == "Das Konzept ist größer als 50 Zeichen."


def test_doppelschutz_haengt_am_inhalt(client, buch):  # noqa: F811
    assert senden(client).status_code == 200
    r = senden(client, pfad="knowledge/Konzepte/Song/B.html", name="B")
    assert r.status_code == 409 and r.json() == {"fehler": vu.SATZ_DOPPELT}
    assert senden(client, song=song(titel="FOLGE 2")).status_code == 200


def test_schluessel_je_marke_und_form():
    umschlag = song_konzept.umschlag(SONG, PFAD, NAME, None)
    eigener, fremder = vu.schluessel(umschlag, "markea"), vu.schluessel(umschlag, "markeb")
    assert eigener == (song_konzept.schluessel(umschlag, None),) and len(fremder) == 1 and eigener != fremder
    # derselbe Inhalt als Strich-Reel haette einen anderen Schluessel: der Vorsatz trennt die Formen
    assert eigener[0] != strich_konzept.schluessel({"kurzvideo": {"strich": SONG}}, None)


def test_tagesgrenze_429(client, buch):  # noqa: F811
    grenze = "Heute sind schon zwei Videos bestellt – morgen wieder."
    buch.bestellen, buch.antwort = False, ("abgelehnt", grenze)
    r = senden(client)
    assert r.status_code == 429 and r.json() == {"fehler": grenze}


def test_nachholen_prueft_schalter_und_inhalt_neu(client, buch, monkeypatch):  # noqa: F811
    assert senden(client).status_code == 200
    (zeile, sha), = buch.anlegen
    zeile = json.loads(json.dumps(zeile))
    (_, mandant, eingabe), satz = vu._bestellung(UID, zeile)
    assert satz is None and mandant == "markea" and eingabe["konzept_sha"] == sha
    fremdes_feld = {"kurzvideo": {**zeile["kurzvideo"], "stimme": "x"}}
    assert vu._bestellung(UID, fremdes_feld) == (None, "Das Song-Reel hat ein unbekanntes Feld.")
    kaputt = {"kurzvideo": {**zeile["kurzvideo"], "song": song(szenen=[])}}
    assert vu._bestellung(UID, kaputt) == (None, '"szenen" muss eine Liste mit 1 bis 80 Szenen sein.')
    monkeypatch.delenv(song_konzept.AN_ENV)
    assert vu._bestellung(UID, zeile) == (None, song_konzept.SATZ_AUS)
    assert song_konzept.SATZ_AUS in vu.SAETZE_LADEN              # die Uebergabe wird dafuer nie verworfen


def test_eingaenge_nehmen_nur_ihre_form(client, buch, monkeypatch):  # noqa: F811
    for form in (kurzvideo_konzept, strich_konzept):
        monkeypatch.setenv(form.AN_ENV, "an")
    assert senden(client, song=STRICH).status_code == 400
    assert senden(client, song=kurzvideo_rumpf()["kurzvideo"]).status_code == 400
    als_strich = {"thema": SONG["thema"], "strich": SONG, "pfad": PFAD, "name": NAME}
    assert client.post(URL_STRICH, json=als_strich, headers=KOPF).status_code == 400
    # `form` im Kurzvideo-Rumpf fuehrt nie am Schalter und am Pruefer des Song-Reels vorbei
    verkleidet = {**kurzvideo_rumpf(), "kurzvideo": {"form": "song", "song": SONG}}
    assert client.post(URL_KURZVIDEO, json=verkleidet, headers=KOPF).status_code == 400
    assert buch.anlegen == []


def test_schalter_steht_an_annahme_und_bote():
    compose = (Path(__file__).resolve().parents[2] / "docker-compose.yml").read_text(encoding="utf-8")
    for name in ("sales-ui", "auftrag-bote"):
        teil = compose.split(f"\n  {name}:\n", 1)[1].split("\n\n  ", 1)[0]
        assert "SONG_REEL_BESTELLEN=${SONG_REEL_BESTELLEN:-}" in teil, name
