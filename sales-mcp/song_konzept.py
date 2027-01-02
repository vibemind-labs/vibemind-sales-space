"""Song-Reel (Musikvideo zu einem eigenen Song) aus Rowboat, 02.01.2027: Schalter, Pruefung, gespeicherte Form und
Schluessel.

Das Song-Reel ist eine Form des Kurzvideos wie das Strich-Reel (`strich_konzept`) und geht denselben Weg: dieselbe
Tabelle, derselbe Umschlag, derselbe Auftrag (`eingabe.kurzvideo`). Gespeichert wird
`{"kurzvideo": {"form": "song", "song": {<Auftragsdatei>}, "pfad", "name", "marke"?}}`; an `form` erkennt es auch der
Werkbank-Arbeiter am PC. Die Regeln der Auftragsdatei stehen im gemeinsamen Pruefer `song_lesen.py` (byte-gleich aus
vibemind-os vendort, per Hash gepinnt). Der Songtext steht nie in der Auftragsdatei, darum gibt es hier keine
Zeichengrenze; ob es Song und Zeilen gibt, prueft erst der Arbeiter.

Umgebung (an `sales-ui` UND `auftrag-bote`, der Bote holt offene Uebergaben nach): `SONG_REEL_BESTELLEN=an` schaltet die
Form ein (Vorgabe aus).
"""
from __future__ import annotations

import hashlib
import json
import os

import song_lesen
from konzept_lesen import js_trim, utf16_laenge
from kurzvideo_konzept import BLOCK_MAX, FELD_MAX

FORM = "song"
AN_ENV = "SONG_REEL_BESTELLEN"
SATZ_AUS = "Song-Reels sind hier noch nicht eingeschaltet. Es wurde nichts bestellt."
FELDER = ("form", FORM, "pfad", "name", "marke")


def an() -> bool:
    return os.environ.get(AN_ENV, "").strip() == "an"


def _kanonisch(song) -> str:
    return json.dumps(song, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def pruefen(song, pfad, name) -> str | None:
    """Der erste Fehlersatz, oder None."""
    fehler = song_lesen.pruefen(song)
    if fehler:
        return fehler[0]
    for feld, wert in (("pfad", pfad), ("name", name)):
        if wert is not None and (not isinstance(wert, str) or utf16_laenge(wert) > FELD_MAX):
            return f"Das Feld {feld} des Konzepts muss ein kurzer Text sein."
    if utf16_laenge(_kanonisch(song)) > BLOCK_MAX:
        return f"Das Konzept ist größer als {BLOCK_MAX} Zeichen."
    return None


def umschlag(song: dict, pfad, name, marke) -> dict:
    """Die gespeicherte Form eines Auftrags, der `pruefen` bestanden hat. Felder ohne Wert fehlen."""
    dazu = {k: w for k, w in (("pfad", pfad), ("name", name), ("marke", marke)) if w is not None}
    return {"kurzvideo": {"form": FORM, FORM: song, **dazu}}


def umschlag_pruefen(konzept: dict) -> str | None:
    """`pruefen` fuer die gespeicherte Form (bei jedem Ja neu, auch beim Nachholen), dazu der Schalter."""
    if not an():
        return SATZ_AUS
    kurzvideo = konzept["kurzvideo"]
    if any(k not in FELDER for k in kurzvideo):
        return "Das Song-Reel hat ein unbekanntes Feld."
    return pruefen(kurzvideo.get(FORM), kurzvideo.get("pfad"), kurzvideo.get("name"))


def thema(song: dict) -> str:
    return js_trim(song.get("thema") or song["titel"])


def schluessel(konzept: dict, marke: str | None) -> str:
    """Schluessel des Doppelschutzes: sha256 (hex) ueber die Auftragsdatei; `marke` nur, wenn es nicht die Marke des
    Ladens ist. Der Vorsatz trennt ihn von den Schluesseln der anderen Formen."""
    return hashlib.sha256(f"song:{marke or ''}:{_kanonisch(konzept['kurzvideo'][FORM])}".encode("utf-8")).hexdigest()
