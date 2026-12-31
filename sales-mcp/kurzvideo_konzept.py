"""Kurzvideo-Konzept (Reel) aus Rowboat, Stufe 4: Pruefung, gespeicherte Form und Schluessel (reine Funktionen).

Die Regeln des Konzepts stehen im gemeinsamen Pruefer `kurzvideo_lesen.py` (byte-gleich aus vibemind-os vendort, per
Hash gepinnt). Hier bleibt, was nur Sales betrifft: die Felder `pfad` und `name`, die Groesse, die gespeicherte Form.

Gespeichert wird ein Umschlag `{"kurzvideo": {<Konzept>, "pfad", "name", "marke"?}}` in derselben Spalte
`video_uebergabe.konzept` wie das lange Konzept. Er ist daran erkennbar, dass `kurzvideo` sein EINZIGER Schluessel ist
(`ist_umschlag`): ein langes Konzept hat immer weitere. Das Objekt darin geht so in den Auftrag; die Werkbank laesst
`pfad`, `name` und `marke` vor ihrer Pruefung weg.
"""
from __future__ import annotations

import hashlib
import json

import kurzvideo_lesen
from konzept_lesen import js_trim, utf16_laenge

BLOCK_MAX = 20_000                     # UTF-16-Einheiten des kompakten JSON ohne auftrag/pfad/name/marke
FELD_MAX = 500                         # pfad, name (wie beim langen Konzept)
EIGENE = ("pfad", "name", "marke")     # legt Sales neben das Konzept; der gemeinsame Pruefer kennt sie nicht


def ist_umschlag(konzept) -> bool:
    return isinstance(konzept, dict) and list(konzept) == ["kurzvideo"] and isinstance(konzept["kurzvideo"], dict)


def _nur_konzept(kurzvideo: dict) -> dict:
    """Ohne die Felder von Sales; `version` und `sekunden` als ganze Zahlen (JSON kennt keinen Unterschied zu 30.0)."""
    return {k: int(w) if k in ("version", "sekunden") and isinstance(w, float) and w.is_integer() else w
            for k, w in kurzvideo.items() if k not in EIGENE}


def _kanonisch(kurzvideo: dict) -> str:
    inhalt = {k: w for k, w in _nur_konzept(kurzvideo).items() if k != "auftrag"}
    return json.dumps(inhalt, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def pruefen(kurzvideo, pfad, name) -> str | None:
    """Der erste Fehlersatz zu einem Konzept OHNE die Felder von Sales, oder None."""
    fehler = kurzvideo_lesen.pruefen(kurzvideo)
    if fehler:
        return fehler[0]
    for feld, wert in (("pfad", pfad), ("name", name)):
        if wert is not None and (not isinstance(wert, str) or utf16_laenge(wert) > FELD_MAX):
            return f"Das Feld {feld} des Konzepts muss ein kurzer Text sein."
    if utf16_laenge(_kanonisch(kurzvideo)) > BLOCK_MAX:
        return f"Das Konzept ist größer als {BLOCK_MAX} Zeichen."
    return None


def umschlag(kurzvideo: dict, pfad, name, marke) -> dict:
    """Die gespeicherte Form eines Konzepts, das `pruefen` bestanden hat. Felder ohne Wert fehlen."""
    dazu = {k: w for k, w in zip(EIGENE, (pfad, name, marke)) if w is not None}
    return {"kurzvideo": {**_nur_konzept(kurzvideo), **dazu}}


def umschlag_pruefen(konzept: dict) -> str | None:
    """`pruefen` fuer die gespeicherte Form (bei jedem Ja neu, auch beim Nachholen)."""
    kurzvideo = konzept["kurzvideo"]
    return pruefen(_nur_konzept(kurzvideo), kurzvideo.get("pfad"), kurzvideo.get("name"))


def angaben(kurzvideo: dict) -> dict:
    """Die Angaben oben im Auftrag, aus dem Konzept (getrimmt wie in JavaScript)."""
    return {"thema": js_trim(kurzvideo["thema"]), "zielgruppe": js_trim(kurzvideo["zielgruppe"]),
            "sekunden": int(kurzvideo["sekunden"])}


def schluessel(konzept: dict, marke: str | None) -> str:
    """Schluessel des Doppelschutzes: sha256 (hex) ueber das Konzept ohne `auftrag`, `pfad` und `name`; `marke` nur,
    wenn es nicht die Marke des Ladens ist. Der Vorsatz trennt ihn von den Schluesseln der langen Konzepte."""
    return hashlib.sha256(f"kurzvideo:{marke or ''}:{_kanonisch(konzept['kurzvideo'])}".encode("utf-8")).hexdigest()
