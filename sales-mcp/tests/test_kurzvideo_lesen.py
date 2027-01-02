"""Der gemeinsame Pruefer `kurzvideo_lesen.py` und seine Pruefvektoren (reine Funktionen, keine Datenbank).

`kurzvideo_lesen.py` und `tests/kurzvideo_vektoren.json` stammen aus vibemind-os
(`spaces/rowboat/deploy/headless/auftraege/` und `spaces/rowboat/tests/`). Sie sind hier BYTE-GLEICH vendort und werden
NIE in diesem Repo bearbeitet: Aenderungen nur in vibemind-os, danach neu kopieren und den Hash unten nachziehen
(wie `konzept_lesen.py`, s. test_konzept_lesen.py). Dieselbe Datei prueft im MCP-Dienst und in der Werkbank.
"""
import copy
import hashlib
import json
from pathlib import Path

import pytest

import kurzvideo_lesen as kv

HIER = Path(__file__).resolve().parent
PRUEFER = HIER.parent / "kurzvideo_lesen.py"
VEKTOREN = HIER / "kurzvideo_vektoren.json"

# Herkunft: vibemind-os b92565c7 (beide Dateien) -- nie hier aendern.
SHA_PRUEFER = "a8c3c599851f9ca391b5215ed14a22c06c4887e47a88767ca8efd04462611cbc"
SHA_VEKTOREN = "497a5137c8ea4602e1aa47d42f2b199a1b8e5dd6834bc71a1dee312c679ce3b9"
DATEI = json.loads(VEKTOREN.read_text(encoding="utf-8"))
FAELLE = DATEI["faelle"]


def _anwenden(basis, aenderung):
    """Schritte ``["setze", pfad, wert]`` / ``["entferne", pfad]`` auf eine tiefe Kopie (wie in vibemind-os)."""
    objekt = copy.deepcopy(basis)
    for schritt in aenderung:
        art, pfad = schritt[0], schritt[1]
        if not pfad:
            assert art == "setze"
            objekt = copy.deepcopy(schritt[2])
            continue
        ziel = objekt
        for teil in pfad[:-1]:
            ziel = ziel[teil]
        letzter = pfad[-1]
        if art == "setze":
            if isinstance(ziel, list) and letzter == len(ziel):
                ziel.append(copy.deepcopy(schritt[2]))
            else:
                ziel[letzter] = copy.deepcopy(schritt[2])
        else:
            assert art == "entferne"
            del ziel[letzter]
    return objekt


def test_byte_gleich_gepinnt():
    assert hashlib.sha256(PRUEFER.read_bytes()).hexdigest() == SHA_PRUEFER
    assert hashlib.sha256(VEKTOREN.read_bytes()).hexdigest() == SHA_VEKTOREN


def test_pruefer_ist_reines_ascii_ohne_zeilenenden_umbau():
    roh = PRUEFER.read_bytes()
    assert roh.isascii() and b"\r" not in roh


def test_git_baut_die_zeilenenden_nie_um():
    zeilen = (HIER.parents[1] / ".gitattributes").read_text(encoding="utf-8").splitlines()
    assert {"sales-mcp/kurzvideo_lesen.py -text", "sales-mcp/tests/kurzvideo_vektoren.json -text"} <= set(zeilen)


def test_vektoren_vollzaehlig():
    assert len(FAELLE) == 202 and len({f["name"] for f in FAELLE}) == 202


@pytest.mark.parametrize("fall", FAELLE, ids=[f["name"] for f in FAELLE])
def test_vektor_pruefer(fall):
    fehler = kv.pruefen(_anwenden(DATEI["basis"], fall["aenderung"]))
    assert (fehler == []) is fall["gueltig"], fehler
    if not fall["gueltig"] and "fehler_enthaelt" in fall:
        assert fall["fehler_enthaelt"] in fehler[0], fehler
