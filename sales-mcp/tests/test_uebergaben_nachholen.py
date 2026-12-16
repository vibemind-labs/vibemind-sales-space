"""Einmal-Skript uebergaben_nachholen.py (Werkbank im Selbstlauf, Task 11) gegen die Tabellen in `sales_test`.

NUR IN DER CI bzw. gegen die Wegwerf-Datenbank lauffaehig. Das Schema `auftrag` gibt es in keiner Test-DB:
`auftrag_buch.anlegen` und `auftrag_buch.eigene` werden ersetzt (wie in test_video_uebergabe), der Ersatz schreibt
in kein echtes Auftragsbuch.
"""
import json
import os
from datetime import datetime, timezone

import pytest

os.environ["SALES_DB_SCHEMA"] = "sales_test"

import auftrag_bote  # noqa: E402
import auftrag_buch  # noqa: E402
import freigabe_eingang as fe  # noqa: E402
import server  # noqa: E402
import uebergaben_nachholen as skript  # noqa: E402
import video_konzept  # noqa: E402
import video_uebergabe as vu  # noqa: E402

AID = "0123abcd-0000-4000-8000-000000000001"
AID2 = "0123abce-0000-4000-8000-000000000002"
WARTET_ALT = "7777aaaa-0000-4000-8000-000000000003"     # Video in wartet_freigabe mit altem Eingangs-Eintrag
WARTET_NEU = "8888bbbb-0000-4000-8000-000000000004"     # Video in wartet_freigabe ohne Eintrag
REEL = "9999cccc-0000-4000-8000-000000000005"           # Reel in wartet_freigabe (kein Video)
TAGESGRENZE = "Heute sind schon zwei Videos bestellt – morgen wieder."
THEMA = "Sauerteig im Vertrieb"
HOOK = "Was kostet ein verlorener Laib?"


@pytest.fixture(scope="session", autouse=True)
def schema_wache():
    assert server.SCHEMA == "sales_test"


@pytest.fixture(autouse=True)
def leer():
    with server.pool.connection() as conn:
        conn.execute("truncate sales_test.video_uebergabe")
        conn.execute("truncate sales_test.freigabe_eintraege cascade")
    yield
    with server.pool.connection() as conn:
        conn.execute("truncate sales_test.video_uebergabe")
        conn.execute("truncate sales_test.freigabe_eintraege cascade")


class Buch:
    """Ersatz fuer auftrag_buch.anlegen und auftrag_buch.eigene."""

    def __init__(self):
        self.aufrufe = []
        self.ids = [AID, AID2]
        self.ablehnung = None
        self.ausfall = None
        geaendert = datetime(2026, 12, 9, 17, 0, tzinfo=timezone.utc).isoformat()
        self.auftraege = {
            WARTET_ALT: {"id": WARTET_ALT, "art": "video", "stand": "wartet_freigabe", "geaendert": geaendert},
            WARTET_NEU: {"id": WARTET_NEU, "art": "video", "stand": "wartet_freigabe", "geaendert": geaendert},
            REEL: {"id": REEL, "art": "reel", "stand": "wartet_freigabe", "geaendert": geaendert},
        }

    def __call__(self, q, laden, mandant, art, eingabe):
        if self.ablehnung:
            raise auftrag_buch.AuftragAbgelehnt(self.ablehnung)
        if self.ausfall:
            raise self.ausfall
        self.aufrufe.append((laden, mandant, art, eingabe))
        aid = self.ids.pop(0)
        self.auftraege[aid] = {"id": aid, "art": art, "stand": "offen", "geaendert": None}
        return aid

    def eigene(self, q, laden, staende):
        return [dict(a) for a in self.auftraege.values() if a["stand"] in staende]


@pytest.fixture
def buch(monkeypatch):
    b = Buch()
    monkeypatch.setattr(auftrag_buch, "anlegen", b)
    monkeypatch.setattr(auftrag_buch, "eigene", b.eigene)
    monkeypatch.setenv("MARKETING_MANDANT", "alpha")
    monkeypatch.delenv("MARKETING_MANDANTEN_ERLAUBT", raising=False)
    monkeypatch.setenv("LADEN_PRAEFIX", "alpha")
    return b


def konzept(**ueber):
    k = {
        "thema": THEMA, "zielgruppe": "Baecker 30+", "minuten": 4, "hook": HOOK,
        "kernaussage": "Wer frueh backt, gewinnt.",
        "stufen": [
            {"name": "Problem", "szenen": [{"kurz": f"Szene {i}", "bildart": "slide"} for i in range(4)]},
            {"name": "Lösung", "szenen": [{"kurz": f"Szene {i}", "bildart": "clip", "notiz": "n"}
                                         for i in range(4, 8)]},
        ],
        "abschluss": "Jetzt anfragen.", "auftrag": None, "firma": "alpha",
        "pfad": "knowledge/Konzepte/sauerteig.html", "name": "sauerteig",
    }
    k.update(ueber)
    return k


def _roh(k, stunden=0, status="offen"):
    return str(server._q("insert into video_uebergabe (konzept, konzept_sha, status, erstellt_am) "
                         "values (%s::jsonb, %s, %s, now() - make_interval(hours => %s)) returning id",
                         (json.dumps(k), video_konzept.block_hash(k), status, stunden))[0]["id"])


def _alter_eintrag(aid: str) -> None:
    server._q("insert into freigabe_eintraege (kennung, herkunft, art, quelle_ref, titel) "
              "values (%s, %s, 'marketing_video', %s, 'Video: Sauerteig') returning id",
              (fe.kennung_neu(), auftrag_bote.VIDEO_HERKUNFT, aid))


def _stand():
    return server._q("select id, status, fehler, entschieden_am, entschieden_von, auftrag_id "
                     "from video_uebergabe order by id")


def _zeilen(aus: str, kurz: str) -> list[str]:
    return [z for z in aus.splitlines() if kurz in z]


def _drei():
    """offen seit 2 h, abgelaufen seit 3 Tagen, abgelaufen seit 20 Tagen."""
    return (_roh(konzept(hook="A"), stunden=2),
            _roh(konzept(hook="B"), stunden=24 * 3, status="abgelaufen"),
            _roh(konzept(hook="C"), stunden=24 * 20, status="abgelaufen"))


def test_nachholen_skript_liste_ohne_schreiben(buch, capsys):
    offen, drei, zwanzig = _drei()
    _alter_eintrag(WARTET_ALT)
    _alter_eintrag(REEL)                                       # kein Video: gehoert nicht in die Liste
    vorher = _stand()
    eingang_vorher = server._q("select id, status from freigabe_eintraege order by id")

    assert skript.main([]) == 0
    aus = capsys.readouterr().out

    # die Liste aus nachholen(alte_tage=14, ausfuehren=False): offen und abgelaufen der letzten 14 Tage
    assert "offen" in _zeilen(aus, offen[:8])[0]
    assert "abgelaufen" in _zeilen(aus, drei[:8])[0]
    assert _zeilen(aus, zwanzig[:8]) == []                     # 20 Tage alt: nicht in der Liste
    assert aus.index(drei[:8]) < aus.index(offen[:8])          # aelteste zuerst
    # Videos in wartet_freigabe mit altem Eingangs-Eintrag
    assert "wartet_freigabe" in _zeilen(aus, WARTET_ALT[:8])[0]
    assert _zeilen(aus, WARTET_NEU[:8]) == [] and _zeilen(aus, REEL[:8]) == []
    # nichts geschrieben
    assert _stand() == vorher and buch.aufrufe == []
    assert server._q("select id, status from freigabe_eintraege order by id") == eingang_vorher
    # nur Kurzkennungen, kein Konzeptinhalt
    for voll in (offen, drei, zwanzig, WARTET_ALT):
        assert voll not in aus
    assert THEMA not in aus and HOOK not in aus and "Sauerteig" not in aus
    assert "--ausfuehren" in aus


def test_nachholen_skript_ausfuehren_legt_auftraege_an(buch, capsys):
    offen, drei, zwanzig = _drei()
    assert skript.main(["--ausfuehren"]) == 0
    aus = capsys.readouterr().out

    assert len(buch.aufrufe) == 2
    z = {str(r["id"]): r for r in _stand()}
    assert z[drei]["status"] == "bestaetigt" and str(z[drei]["auftrag_id"]) == AID       # aelteste zuerst
    assert z[offen]["status"] == "bestaetigt" and str(z[offen]["auftrag_id"]) == AID2
    assert z[drei]["entschieden_von"] == z[offen]["entschieden_von"] == vu.NACHHOLUNG
    assert z[zwanzig]["status"] == "abgelaufen"
    assert "ok" in _zeilen(aus, drei[:8])[-1] and AID[:8] in _zeilen(aus, drei[:8])[-1]
    assert "ok" in _zeilen(aus, offen[:8])[-1] and AID2[:8] in _zeilen(aus, offen[:8])[-1]
    for voll in (offen, drei, AID, AID2):
        assert voll not in aus
    assert THEMA not in aus and HOOK not in aus


def test_nachholen_skript_haelt_an_der_tagesgrenze(buch, capsys):
    offen, drei, _ = _drei()
    buch.ablehnung = TAGESGRENZE
    assert skript.main(["--ausfuehren"]) == 0
    aus = capsys.readouterr().out
    assert TAGESGRENZE in _zeilen(aus, drei[:8])[-1]
    assert "bleibt liegen" in aus
    z = {str(r["id"]): r["status"] for r in _stand()}
    assert z[drei] == "offen" and z[offen] == "offen"           # an der Grenze offen, der Rest unberuehrt


def test_nachholen_skript_stoerung_gibt_1(buch, capsys):
    offen, drei, _ = _drei()
    buch.ausfall = RuntimeError("Datenbank weg")
    assert skript.main(["--ausfuehren"]) == 1
    aus = capsys.readouterr().out
    assert "stoerung" in _zeilen(aus, drei[:8])[-1] and "bleibt liegen" in aus
    assert "Datenbank weg" not in aus


def test_nachholen_skript_fuehrt_nicht_aus_wenn_die_liste_scheitert(buch, monkeypatch, capsys):
    offen, drei, _ = _drei()

    def kaputt(q, laden, staende):
        raise RuntimeError("Auftragsbuch weg")

    monkeypatch.setattr(auftrag_buch, "eigene", kaputt)
    vorher = _stand()
    assert skript.main(["--ausfuehren"]) == 1
    aus = capsys.readouterr().out
    assert _stand() == vorher and buch.aufrufe == []           # nichts nachgeholt
    assert skript.SATZ_NICHT_AUSGEFUEHRT in aus and "Auftragsbuch weg" not in aus


def test_nachholen_prueft_liste_erneut(buch, monkeypatch):
    # Welle 1c: angenommen, als der Laden fuer markeb freigegeben war; beim Nachholen ist die Liste leer.
    # Die Marke steht im Feld `marke`, das Rowboat-Auftraege aus der aktiven Marke setzt.
    monkeypatch.setenv("MARKETING_MANDANTEN_ERLAUBT", "markeb")
    k = video_konzept.bereinigen(konzept(firma="markeb", marke="markeb"))
    assert k["marke"] == "markeb"
    assert vu.marke_des_auftrags(k) == ("markeb", None)
    kennung = _roh(k)
    monkeypatch.setenv("MARKETING_MANDANTEN_ERLAUBT", "")
    satz = vu.SATZ_MARKE_NICHT_FREI.format(marke="markeb")
    assert satz not in vu.SAETZE_LADEN                          # liegt am Konzept: die Uebergabe wird verworfen
    (e,) = vu.nachholen()
    assert (e["kennung8"], e["ergebnis"], e["satz"]) == (kennung[:8], "abgelehnt", satz)
    (z,) = _stand()
    assert z["status"] == "verworfen" and z["fehler"] == satz and z["auftrag_id"] is None
    assert buch.aufrufe == []


def test_nachholen_skript_hilfe_nennt_die_reihenfolge(capsys):
    with pytest.raises(SystemExit):
        skript.main(["--help"])
    hilfe = capsys.readouterr().out
    assert "--ausfuehren" in hilfe and "24" in hilfe and "Neustart" in hilfe
    assert "VOR dem Neustart" in skript.__doc__ and "24 Stunden" in skript.__doc__
