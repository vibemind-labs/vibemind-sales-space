"""Instagram-Reels als siebter Beitragskanal (31.12.2026, Spec
2026-12-31-instagram-kanal): Registry, Zugang, Adapter.

Rein, ohne Datenbank. Nie echtes Netz: kanal_api.HTTP ist ein Rekorder mit
Riegel (conftest.py), gewartet wird nie wirklich."""
import json
import logging

import pytest

import kanal_adapter
import kanal_api
import kanaele
import reel_teilen
from kanaele import KANAELE, pruefe_entwurf, zugang_pruefen
from kanal_api import Beleg, KanalFehler, Medium
from test_kanal_youtube import _json, _mp4

MIB = 1024 * 1024
KONTO = "17841400000000001"
TOKEN = "EAAgeheimesInstagramToken0815"
IG = {"INSTAGRAM_USER_ID": KONTO, "INSTAGRAM_ACCESS_TOKEN": TOKEN}
BEHAELTER = "17889615691921648"
BEITRAG = "17920238422030506"
GRAPH = "https://graph.facebook.com/v27.0"
HOCHLADEN = f"https://rupload.facebook.com/ig-api-upload/v27.0/{BEHAELTER}"
LINK = "https://www.instagram.com/reel/AbC123/"


@pytest.fixture(autouse=True)
def rek(kanal_http):
    return kanal_http


@pytest.fixture(autouse=True)
def pausen(monkeypatch):
    gewartet = []
    monkeypatch.setattr(kanal_adapter, "warten", gewartet.append)
    return gewartet


def _video(**kw) -> Medium:
    return Medium("vid-1.mp4", "video/mp4", _mp4(**kw), "video")


def _angelegt(uri=HOCHLADEN):
    return _json({"id": BEHAELTER, "uri": uri})


def _hochgeladen():
    return _json({"success": True, "message": "Upload successful."})


def _zustand(code, status=""):
    return _json({"id": BEHAELTER, "status_code": code, "status": status})


def _raus(**mehr):
    return _json({"id": BEITRAG, **mehr})


def _fehler(code, http=400, subcode=0):
    return _json({"error": {"message": f"Fehler {TOKEN}", "type": "OAuthException",
                            "code": code, "error_subcode": subcode}}, http)


def _bis_fertig():
    return [_angelegt(), _hochgeladen(), _zustand("FINISHED")]


def _senden(text="Text #KI", medien=None):
    return kanal_adapter.senden_instagram(IG, text, medien or [_video()], "", "d1")


def _scheitert(**kw) -> KanalFehler:
    with pytest.raises(KanalFehler) as e:
        _senden(**kw)
    assert TOKEN not in str(e.value) and KONTO not in str(e.value)
    return e.value


# --- Registry, Zugang, Grenzen ------------------------------------------------------

def test_registry_instagram():
    info = KANAELE["instagram"]
    assert list(KANAELE)[-1] == "instagram"
    assert info.anzeige == "Instagram"
    assert info.env_namen == ("INSTAGRAM_USER_ID", "INSTAGRAM_ACCESS_TOKEN")
    assert info.geheim_namen == ("INSTAGRAM_ACCESS_TOKEN",)
    assert info.max_zeichen == info.max_zeichen_mit_medien == 2200
    # Bilder nimmt Instagram nur von einer oeffentlichen Adresse - die hat der Server nicht.
    assert (info.bilder_max, info.video_max, info.medien_max) == (0, 1, 1)
    assert info.video_pflicht is True and info.titel_pflicht is False
    assert info.kadenz_pro_tag == 2


def test_zugang_instagram_form():
    info = KANAELE["instagram"]
    assert zugang_pruefen(info, IG) is None
    grund = zugang_pruefen(info, {**IG, "INSTAGRAM_USER_ID": "@mein.konto"})
    assert grund == "INSTAGRAM_USER_ID hat kein gültiges Format"
    assert zugang_pruefen(info, {**IG, "INSTAGRAM_ACCESS_TOKEN": " "}) == "INSTAGRAM_ACCESS_TOKEN fehlt"


def test_pruefe_entwurf_instagram():
    info = KANAELE["instagram"]
    video = ("vid-1.mp4", "video", 10 * MIB)
    assert pruefe_entwurf(info, "x" * 2200, "", [video]) is None
    assert "2200" in pruefe_entwurf(info, "x" * 2201, "", [video])
    assert "Video ist Pflicht" in pruefe_entwurf(info, "Text", "", [])
    assert "Bilder sind hier nicht möglich" in pruefe_entwurf(info, "T", "", [("a.jpg", "bild", 9)])
    assert "höchstens 1" in pruefe_entwurf(info, "T", "", [video, video])
    assert "zu groß" in pruefe_entwurf(info, "T", "", [("v.mp4", "video", 256 * MIB + 1)])


def test_pruefe_entwurf_schlagworte_und_erwaehnungen():
    info = KANAELE["instagram"]
    video = [("vid-1.mp4", "video", 10)]
    assert pruefe_entwurf(info, " ".join(f"#wort{i}" for i in range(30)), "", video) is None
    grund = pruefe_entwurf(info, " ".join(f"#wort{i}" for i in range(31)), "", video)
    assert "31 Hashtags" in grund and "höchstens 30" in grund
    assert pruefe_entwurf(info, " ".join(f"@konto{i}" for i in range(20)), "", video) is None
    grund = pruefe_entwurf(info, " ".join(f"@konto{i}" for i in range(21)), "", video)
    assert "21 Erwähnungen" in grund and "höchstens 20" in grund
    # E-Mail-Adressen sind keine Erwaehnung.
    assert pruefe_entwurf(info, " ".join(f"a{i}@b.de" for i in range(25)), "", video) is None
    # Andere Kanaele kennen die beiden Grenzen nicht.
    assert pruefe_entwurf(KANAELE["discord"], " ".join(f"#w{i}" for i in range(40)), "", []) is None


def test_reel_teilen_nimmt_instagram_als_ziel(monkeypatch):
    monkeypatch.delenv("LINKEDIN_POST_LEAD_ID", raising=False)

    def q(sql, params=()):
        return [{"kanal": k, "verbunden": True, "geprueft_am": None, "letzter_fehler": None}
                for k in kanaele.KANAELE]
    assert "instagram" in [i.name for i in reel_teilen.ziele(q)]
    assert "instagram" not in [i.name for i in reel_teilen.ziele(q, art="bild")]
    titel, text = reel_teilen.fassung(KANAELE["instagram"], "Thema",
                                      {"text_lang": "wort " * 600, "text_kurz": "Kurz."})
    assert (titel, text) == ("", "Kurz.")


# --- Ablauf -------------------------------------------------------------------------

def test_erfolg_ablauf(rek, pausen):
    rek.vorrat += [_angelegt(), _hochgeladen(), _zustand("IN_PROGRESS"), _zustand("FINISHED"),
                   _raus(), _json({"permalink": LINK, "id": BEITRAG})]
    assert _senden() == Beleg(BEITRAG, LINK)
    anlegen, hoch, stand1, stand2, raus, adresse = rek.anfragen

    assert (anlegen.methode, anlegen.url) == ("POST", f"{GRAPH}/{KONTO}/media")
    assert anlegen.kopf["Authorization"] == f"Bearer {TOKEN}"
    # Reels sprechen mit KI-Stimme: Offenlegung wie bei YouTube.
    assert json.loads(anlegen.daten) == {"media_type": "REELS", "upload_type": "resumable",
                                         "caption": "Text #KI", "is_ai_generated": True}

    assert (hoch.methode, hoch.url) == ("POST", HOCHLADEN)
    assert hoch.kopf["Authorization"] == f"OAuth {TOKEN}"
    assert hoch.kopf["offset"] == "0"
    assert hoch.kopf["file_size"] == str(len(_video().daten))
    assert hoch.daten == _video().daten and hoch.frist == kanal_api.FRIST_UPLOAD

    assert stand1.url == stand2.url == f"{GRAPH}/{BEHAELTER}?fields=status_code,status"
    assert stand1.methode == "GET"
    assert pausen == [60]                     # Meta: hoechstens eine Abfrage je Minute

    assert (raus.methode, raus.url) == ("POST", f"{GRAPH}/{KONTO}/media_publish")
    assert json.loads(raus.daten) == {"creation_id": BEHAELTER}
    assert adresse.url == f"{GRAPH}/{BEITRAG}?fields=permalink"
    assert all(TOKEN not in a.url for a in rek.anfragen)


@pytest.mark.parametrize("antwort", [TimeoutError("x"), _json({}, 500), _json({"id": BEITRAG}),
                                     _json({"permalink": "https://boese.example/x"})])
def test_ohne_adresse_trotzdem_veroeffentlicht(rek, antwort):
    rek.vorrat += _bis_fertig() + [_raus(), antwort]
    assert _senden() == Beleg(BEITRAG, "")


def test_teilerfolg_ohne_bildunterschrift_wird_gemeldet(rek, caplog):
    rek.vorrat += _bis_fertig() + [_raus(config_issue="CAPTION_NOT_ATTACHED"),
                                   _json({"permalink": LINK})]
    with caplog.at_level(logging.WARNING, logger="sales-kanaele"):
        assert _senden().beitrag == BEITRAG
    assert "CAPTION_NOT_ATTACHED" in caplog.text


# --- Vor dem Netz -------------------------------------------------------------------

@pytest.mark.parametrize("medien,satz", [
    ([Medium("a.jpg", "image/jpeg", b"\xff\xd8", "bild")], "genau ein Video"),
    ([_video(), _video()], "genau ein Video"),
    ([Medium("a.mp4", "video/mp4", b"kaputt", "video")], "nicht lesbar"),
    ([_video(sekunden=2.5)], "mindestens 3 Sekunden"),
    ([_video(sekunden=901)], "höchstens 15 Minuten"),
    ([_video(breite=2160, hoehe=3840)], "1920"),
])
def test_unbrauchbares_video_kein_netz(rek, medien, satz):
    fehler = _scheitert(medien=medien)
    assert fehler.art == "dauerhaft" and satz in str(fehler)
    assert rek.anfragen == []


# --- Vor dem Veroeffentlichen: immer dauerhaft ----------------------------------------

@pytest.mark.parametrize("vorrat", [
    [TimeoutError("x")],
    [_json({"id": ""})],
    [_json({"id": "../me"})],
    [_angelegt(uri="https://boese.example/ig-api-upload/1")],
    [_angelegt(uri=None)],
    [_angelegt(), TimeoutError("x")],
    [_angelegt(), _json({"success": False})],
    [_angelegt(), _json({"debug_info": {"retriable": False, "message": TOKEN}}, 400)],
    [_angelegt(), _hochgeladen(), _json({}, 500)],
    [_angelegt(), _hochgeladen(), _zustand("EXPIRED")],
])
def test_vor_dem_veroeffentlichen_dauerhaft(rek, vorrat):
    rek.vorrat += vorrat
    fehler = _scheitert()
    assert fehler.art == "dauerhaft"
    assert not any(a.url.endswith("/media_publish") for a in rek.anfragen)
    assert not any("boese" in a.url for a in rek.anfragen)


def test_verarbeitung_gescheitert_nennt_grund(rek):
    rek.vorrat += [_angelegt(), _hochgeladen(), _zustand("ERROR", f"Error: 2207026 {TOKEN}")]
    fehler = _scheitert()
    assert fehler.art == "dauerhaft" and "2207026" in str(fehler)


def test_zeitgrenze_beim_warten(rek, pausen):
    rek.vorrat += [_angelegt(), _hochgeladen()] + [_zustand("IN_PROGRESS")] * 6
    fehler = _scheitert()
    assert pausen == [60] * 5
    assert fehler.art == "dauerhaft" and "300 s" in str(fehler)
    assert "veröffentlicht wurde nichts" in str(fehler)


def test_behaelter_schon_veroeffentlicht_ist_ungewiss(rek):
    rek.vorrat += [_angelegt(), _hochgeladen(), _zustand("PUBLISHED")]
    assert _scheitert().art == "ungewiss"


# --- Zugang -------------------------------------------------------------------------

def test_token_abgelaufen_klarer_satz(rek):
    rek.vorrat.append(_fehler(190, 401))
    fehler = _scheitert()
    assert fehler.art == "dauerhaft"
    assert "INSTAGRAM_ACCESS_TOKEN" in str(fehler) and "abgelaufen oder widerrufen" in str(fehler)


@pytest.mark.parametrize("code", [10, 200])
def test_recht_fehlt_klarer_satz(rek, code):
    rek.vorrat.append(_fehler(code, 403))
    assert "instagram_content_publish" in str(_scheitert())


# --- Veroeffentlichen: im Zweifel ungewiss ----------------------------------------------

def test_ungewiss_behauptet_nie_dass_nichts_steht(rek):
    rek.vorrat += _bis_fertig() + [_fehler(10, 403), _zustand("PUBLISHED")]
    fehler = _scheitert()
    assert fehler.art == "ungewiss" and "UNBEKANNT" in str(fehler)
    assert "veröffentlicht wurde nichts" not in str(fehler)


@pytest.mark.parametrize("antwort", [TimeoutError("x"), _json({}, 503), _json({"ok": 1})])
def test_veroeffentlichen_ohne_antwort_ungewiss(rek, antwort):
    rek.vorrat += _bis_fertig() + [antwort]
    assert _scheitert().art == "ungewiss"
    assert len(rek.anfragen) == 4


@pytest.mark.parametrize("fehler,danach,art", [
    # Klare Absage, Behaelter unveroeffentlicht: sicher nichts entstanden.
    (_fehler(9, subcode=2207042), _zustand("FINISHED"), "dauerhaft"),
    (_fehler(9, subcode=2207042), TimeoutError("x"), "dauerhaft"),
    (_fehler(190, 401), _fehler(190, 401), "dauerhaft"),
    # Meta meldet einen Fehler, der Behaelter gilt aber als veroeffentlicht.
    (_fehler(9007, subcode=2207027), _zustand("PUBLISHED"), "ungewiss"),
    (_fehler(9007, subcode=2207027), _zustand("IN_PROGRESS"), "ungewiss"),
    # Serverfehler kommen bei Meta auch als HTTP 400: wie ein 5xx behandeln.
    (_fehler(-1, subcode=2207001), _zustand("FINISHED"), "ungewiss"),
    (_fehler(2), TimeoutError("x"), "ungewiss"),
    (_fehler(4, subcode=2207051), _zustand("FINISHED"), "dauerhaft"),
    (_fehler(-1, subcode=2207001), _zustand("ERROR"), "dauerhaft"),
])
def test_absage_beim_veroeffentlichen(rek, fehler, danach, art):
    rek.vorrat += _bis_fertig() + [fehler, danach]
    assert _scheitert().art == art
    assert sum(a.url.endswith("/media_publish") for a in rek.anfragen) == 1


def test_instagram_steht_in_sender():
    assert kanal_adapter.SENDER["instagram"] is kanal_adapter.senden_instagram
