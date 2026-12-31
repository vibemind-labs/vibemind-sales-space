"""Strich-Reel (Strichmaennchen) aus Rowboat, 31.12.2026: Schalter, Pruefung, gespeicherte Form und Schluessel.

Das Strich-Reel ist eine weitere Form des Kurzvideos und geht denselben Weg: dieselbe Tabelle, derselbe Umschlag,
derselbe Auftrag (`eingabe.kurzvideo`). Gespeichert wird
`{"kurzvideo": {"form": "strich", "strich": {<Auftragsdatei>}, "pfad", "name", "marke"?}}`; an `form` erkennt es auch der
Werkbank-Arbeiter am PC. Die Regeln der Auftragsdatei stehen im gemeinsamen Pruefer `strich_lesen.py` (byte-gleich aus
vibemind-os vendort, per Hash gepinnt).

Umgebung (an `sales-ui` UND `auftrag-bote`, der Bote holt offene Uebergaben nach): `STRICH_REEL_BESTELLEN=an` schaltet
die Form ein (Vorgabe aus), `STRICH_ZEICHEN` ist die Hoechstzahl gesprochener Zeichen je Reel (Vorgabe 600).
"""
from __future__ import annotations

import hashlib
import json
import os
import re

import strich_lesen
from konzept_lesen import js_trim, utf16_laenge
from kurzvideo_konzept import BLOCK_MAX, FELD_MAX

FORM = "strich"
AN_ENV, ZEICHEN_ENV = "STRICH_REEL_BESTELLEN", "STRICH_ZEICHEN"
SATZ_AUS = "Strich-Reels sind hier noch nicht eingeschaltet. Es wurde nichts bestellt."
FELDER = ("form", FORM, "pfad", "name", "marke")


def an() -> bool:
    return os.environ.get(AN_ENV, "").strip() == "an"


def zeichen_max() -> int:
    """Leer heisst Vorgabe, ein ungueltiger Wert 0 (dann geht nichts durch); nie mehr als die harte Grenze."""
    roh = os.environ.get(ZEICHEN_ENV, "").strip()
    if not roh:
        return strich_lesen.ZEICHEN_VORGABE
    return min(int(roh), strich_lesen.ZEICHEN_HOECHST) if re.fullmatch(r"[0-9]{1,6}", roh) else 0


def ist_strich(konzept) -> bool:
    """Ist die gespeicherte Form ein Strich-Reel? (Umschlag des Kurzvideos mit `form`)"""
    kurzvideo = konzept.get("kurzvideo") if isinstance(konzept, dict) else None
    return isinstance(kurzvideo, dict) and kurzvideo.get("form") == FORM


def _kanonisch(strich) -> str:
    return json.dumps(strich, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def pruefen(strich, pfad, name) -> str | None:
    """Der erste Fehlersatz, oder None."""
    fehler = strich_lesen.pruefen(strich, zeichen_max())
    if fehler:
        return fehler[0]
    for feld, wert in (("pfad", pfad), ("name", name)):
        if wert is not None and (not isinstance(wert, str) or utf16_laenge(wert) > FELD_MAX):
            return f"Das Feld {feld} des Konzepts muss ein kurzer Text sein."
    if utf16_laenge(_kanonisch(strich)) > BLOCK_MAX:
        return f"Das Konzept ist größer als {BLOCK_MAX} Zeichen."
    return None


def umschlag(strich: dict, pfad, name, marke) -> dict:
    """Die gespeicherte Form eines Auftrags, der `pruefen` bestanden hat. Felder ohne Wert fehlen."""
    dazu = {k: w for k, w in (("pfad", pfad), ("name", name), ("marke", marke)) if w is not None}
    return {"kurzvideo": {"form": FORM, FORM: strich, **dazu}}


def umschlag_pruefen(konzept: dict) -> str | None:
    """`pruefen` fuer die gespeicherte Form (bei jedem Ja neu, auch beim Nachholen), dazu der Schalter."""
    if not an():
        return SATZ_AUS
    kurzvideo = konzept["kurzvideo"]
    if any(k not in FELDER for k in kurzvideo):
        return "Das Strich-Reel hat ein unbekanntes Feld."
    return pruefen(kurzvideo.get(FORM), kurzvideo.get("pfad"), kurzvideo.get("name"))


def thema(strich: dict) -> str:
    return js_trim(strich.get("thema") or strich["titel"])


def schluessel(konzept: dict, marke: str | None) -> str:
    """Schluessel des Doppelschutzes: sha256 (hex) ueber die Auftragsdatei; `marke` nur, wenn es nicht die Marke des
    Ladens ist. Der Vorsatz trennt ihn von den Schluesseln der anderen Formen."""
    return hashlib.sha256(f"strich:{marke or ''}:{_kanonisch(konzept['kurzvideo'][FORM])}".encode("utf-8")).hexdigest()
