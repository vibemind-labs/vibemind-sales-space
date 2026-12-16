"""Video-Uebergaben (video_uebergabe.py) gegen die echte Tabelle `sales_test.video_uebergabe`.

NUR IN DER CI lauffaehig (Postgres mit db/video-uebergabe.sql fuer sales_test). Das Schema `auftrag` gibt es in
keiner Test-DB: `auftrag_buch.anlegen` und `auftrag_buch.eigene` werden durch einen Ersatz ersetzt, der die
Bestellung aufzeichnet oder wie das Auftragsbuch ablehnt und die Staende der Auftraege im Speicher haelt. Der Ersatz
schreibt nichts in ein echtes Auftragsbuch.
"""
import json
import logging
import os
import threading
import time

import pytest

os.environ["SALES_DB_SCHEMA"] = "sales_test"

import auftrag_buch  # noqa: E402
import server  # noqa: E402
import video_konzept  # noqa: E402
import video_uebergabe as vu  # noqa: E402

AID = "0123abcd-0000-4000-8000-000000000001"
TAGESGRENZE = "Heute sind schon zwei Videos bestellt – morgen wieder."
SERIE = "KI im Vertrieb <b>fett</b>"


@pytest.fixture(scope="session", autouse=True)
def schema_wache():
    assert server.SCHEMA == "sales_test"


@pytest.fixture(autouse=True)
def leer():
    with server.pool.connection() as conn:
        conn.execute("truncate sales_test.video_uebergabe")
    yield


class Bestellungen:
    """Ersatz fuer auftrag_buch.anlegen: zeichnet auf, wartet optional, lehnt optional ab oder scheitert."""

    def __init__(self):
        self.aufrufe = []            # (laden, mandant, art, eingabe)
        self.ablehnung = None        # AuftragAbgelehnt-Satz
        self.ausfall = None          # Ausnahme, wie bei einem DB-Fehler
        self.dauer = 0.0
        self.drin = threading.Event()   # gesetzt, sobald ein Aufruf im Auftragsbuch steckt (haelt dann die Zeilensperre)
        self.staende = {}            # Auftrags-id -> Stand (fuer auftrag_buch.eigene)
        self.eigene_aufrufe = []     # (laden, staende)
        self.ids = []                # vorgegebene ids der naechsten Auftraege (sonst AID)

    def __call__(self, q, laden, mandant, art, eingabe):
        self.drin.set()
        time.sleep(self.dauer)
        if self.ablehnung:
            raise auftrag_buch.AuftragAbgelehnt(self.ablehnung)
        if self.ausfall:
            raise self.ausfall
        self.aufrufe.append((laden, mandant, art, eingabe))
        aid = self.ids.pop(0) if self.ids else AID
        self.staende[aid] = "offen"
        return aid

    def eigene(self, q, laden, staende):
        self.eigene_aufrufe.append((laden, list(staende)))
        return [{"id": aid, "laden": laden, "stand": st} for aid, st in self.staende.items() if st in staende]


@pytest.fixture
def buch(monkeypatch):
    b = Bestellungen()
    monkeypatch.setattr(auftrag_buch, "anlegen", b)
    monkeypatch.setattr(auftrag_buch, "eigene", b.eigene)
    monkeypatch.setenv("MARKETING_MANDANT", "fin2gether")
    monkeypatch.delenv("MARKETING_MANDANTEN_ERLAUBT", raising=False)
    monkeypatch.setenv("LADEN_PRAEFIX", "ivan")
    return b


def konzept(**ueber):
    k = {
        "thema": "KI im Vertrieb", "zielgruppe": "Entscheider 34+", "minuten": 4,
        "hook": "Was kostet ein verlorener Lead?", "kernaussage": "Wer früh antwortet, gewinnt.",
        "stufen": [
            {"name": "Problem", "szenen": [{"kurz": f"Szene {i}", "bildart": "slide"} for i in range(4)]},
            {"name": "Lösung", "szenen": [{"kurz": f"Szene {i}", "bildart": "clip", "notiz": "n"}
                                         for i in range(4, 8)]},
        ],
        "abschluss": "Jetzt anfragen.", "auftrag": None, "firma": "fin2gether",
        "pfad": "knowledge/Konzepte/ki.html", "name": "ki",
    }
    k.update(ueber)
    return k


def vorbereiten(**ueber):
    k = konzept(**ueber)
    return vu.anlegen(k, video_konzept.block_hash(k))


def eine_id():
    return str(server._q("select id from video_uebergabe order by erstellt_am limit 1")[0]["id"])


def zeile(kennung=None):
    sql = "select * from video_uebergabe " + ("where id = %s" if kennung else "")
    return server._q(sql, (kennung,) if kennung else ())[0]


def altern(stunden, kennung=None):
    server._q("update video_uebergabe set erstellt_am = now() - make_interval(hours => %s) "
              + ("where id = %s " if kennung else "") + "returning id", (stunden, kennung) if kennung else (stunden,))


# --- Anlegen --------------------------------------------------------------------------------------------

def test_anlegen_legt_genau_eine_offene_uebergabe_an(buch):
    anlage = vorbereiten()
    assert anlage.satz is None and anlage.laeuft is None
    z = zeile()
    assert str(z["id"]) == anlage.kennung and z["status"] == "offen"
    assert z["konzept"] == konzept() and z["konzept_sha"] == video_konzept.block_hash(konzept())
    assert z["auftrag_id"] is None and z["entschieden_am"] is None
    assert buch.aufrufe == []                                    # keine Bestellung


def test_gleicher_hash_solange_offen_409(buch):
    assert vorbereiten()[1] is None
    assert vorbereiten() == vu.Anlage("", vu.SATZ_DOPPELT, None)
    assert vorbereiten(name="anders", pfad="knowledge/Konzepte/anders.html", auftrag="abcd1234")[1] == vu.SATZ_DOPPELT
    assert server._q("select count(*) as n from video_uebergabe")[0]["n"] == 1


def test_nach_nein_ja_und_verfall_wieder_moeglich(buch):
    assert vorbereiten()[1] is None
    assert vu.verwerfen(eine_id(), "mira") is True
    assert vorbereiten()[1] is None                              # nach Nein
    kennung = [str(r["id"]) for r in server._q("select id from video_uebergabe where status = 'offen'")][0]
    assert vu.bestaetigen(kennung, "mira")[0] == "ok"
    buch.staende[AID] = "fertig"                                 # Doppelschutz nur solange der Auftrag laeuft
    assert vorbereiten()[1] is None                              # nach Ja
    altern(25)
    assert vorbereiten()[1] is None                              # nach Verfall
    assert {r["status"] for r in server._q("select status from video_uebergabe")} == {
        "verworfen", "bestaetigt", "abgelaufen", "offen"}


def test_sechste_offene_uebergabe_429(buch):
    for i in range(5):
        assert vorbereiten(hook=f"Hook {i}")[1] is None
    assert vorbereiten(hook="Hook 6") == vu.Anlage("", vu.SATZ_VOLL, None)
    assert vu.verwerfen(eine_id(), "mira")
    assert vorbereiten(hook="Hook 7")[1] is None                 # Platz ist wieder frei
    # In Sales wird nichts mehr entschieden (Werkbank im Selbstlauf): offene Uebergaben holt der Auftrag-Bote nach.
    assert vu.SATZ_VOLL == "Es sind schon 5 Übergaben offen. Sie werden nachgeholt, bitte später noch einmal."


def test_abgelaufene_zaehlen_nicht_zur_grenze(buch):
    for i in range(5):
        vorbereiten(hook=f"Hook {i}")
    altern(25)
    assert vorbereiten(hook="Hook neu")[1] is None


def test_gleichzeitige_anlagen_an_der_grenze_ergeben_hoechstens_fuenf(buch):
    for i in range(3):
        assert vorbereiten(hook=f"Hook {i}")[1] is None
    ergebnisse = []

    def los(i):
        ergebnisse.append(vorbereiten(hook=f"Parallel {i}"))

    faeden = [threading.Thread(target=los, args=(i,)) for i in range(3)]
    for f in faeden:
        f.start()
    for f in faeden:
        f.join()
    assert sorted(e.satz for e in ergebnisse if e.satz) == [vu.SATZ_VOLL]
    assert server._q("select count(*) as n from video_uebergabe where status = 'offen'")[0]["n"] == 5


def test_gleichzeitig_derselbe_hash_ergibt_eine_uebergabe(buch):
    ergebnisse = []
    faeden = [threading.Thread(target=lambda: ergebnisse.append(vorbereiten())) for _ in range(3)]
    for f in faeden:
        f.start()
    for f in faeden:
        f.join()
    assert sorted(e.satz or "" for e in ergebnisse) == ["", vu.SATZ_DOPPELT, vu.SATZ_DOPPELT]
    assert server._q("select count(*) as n from video_uebergabe")[0]["n"] == 1


# --- Lesen ----------------------------------------------------------------------------------------------

def test_offene_zeigt_nur_nicht_abgelaufene_mit_alter(buch):
    vorbereiten(hook="neu")
    vorbereiten(hook="alt")
    server._q("update video_uebergabe set erstellt_am = now() - interval '25 hours' "
              "where konzept ->> 'hook' = 'alt' returning id")
    offene = vu.offene()
    assert len(offene) == 1 and offene[0]["konzept"]["hook"] == "neu"
    assert 0 <= offene[0]["alter_s"] < 60


def test_offene_nennt_fruehere_bestaetigung_desselben_konzepts(buch):
    vorbereiten()
    assert vu.offene()[0]["frueher_auftrag"] is None
    assert vu.bestaetigen(eine_id(), "mira")[0] == "ok"
    buch.staende[AID] = "fertig"                                   # Doppelschutz nur solange der Auftrag laeuft
    vorbereiten()                                                  # gleicher Inhalt noch einmal
    (z,) = vu.offene()
    assert str(z["frueher_auftrag"]) == AID


def test_zustand_liefert_nur_status_auftrag_und_fehler(buch):
    vorbereiten()
    kennung = eine_id()
    assert vu.zustand(kennung) == {"status": "offen", "auftrag_id": None, "fehler": None}
    assert vu.zustand("kaputt") is None and vu.zustand("0123abcd-0000-4000-8000-00000000ffff") is None
    vu.bestaetigen(kennung, "mira")
    z = vu.zustand(kennung)
    assert z["status"] == "bestaetigt" and str(z["auftrag_id"]) == AID and "konzept" not in z


# --- Ja --------------------------------------------------------------------------------------------------

def test_ja_legt_auftrag_an_und_setzt_bestaetigt(buch):
    vorbereiten()
    kennung = eine_id()
    art, wert = vu.bestaetigen(kennung, "mira")
    assert (art, wert) == ("ok", {"auftrag": AID[:8], "id": AID})
    (laden, mandant, bart, eingabe), = buch.aufrufe
    assert (laden, mandant, bart) == ("ivan", "fin2gether", "video")
    assert eingabe["von"] == "rowboat" and eingabe["konzept"] == konzept()
    # Ins Auftragsbuch geht der Schluessel des Doppelschutzes: fuer die Laden-Marke der Hash ohne `firma`.
    ohne_firma = {k: v for k, v in konzept().items() if k != "firma"}
    assert eingabe["konzept_sha"] == video_konzept.block_hash(ohne_firma) and eingabe["uebergabe"] == kennung
    assert eingabe["beschreibung"] == "Wer früh antwortet, gewinnt.\n\nJetzt anfragen."
    z = zeile(kennung)
    assert z["status"] == "bestaetigt" and str(z["auftrag_id"]) == AID
    assert z["entschieden_von"] == "mira" and z["entschieden_am"] is not None and z["fehler"] is None


def test_tagesgrenze_beim_ja_haelt_die_uebergabe_offen(buch):
    vorbereiten()
    kennung = eine_id()
    buch.ablehnung = TAGESGRENZE
    assert vu.bestaetigen(kennung, "mira") == ("abgelehnt", TAGESGRENZE)
    z = zeile(kennung)
    assert z["status"] == "offen" and z["fehler"] == TAGESGRENZE
    assert z["entschieden_von"] is None and z["auftrag_id"] is None
    buch.ablehnung = None                                         # am naechsten Tag klappt es
    assert vu.bestaetigen(kennung, "mira")[0] == "ok"
    assert zeile(kennung)["fehler"] is None


def test_pruefung_beim_ja_auch_fuer_ein_schon_gespeichertes_konzept(buch):
    k = konzept(firma="andere-firma")                             # am Annahme-Weg vorbei in die Tabelle
    server._q("insert into video_uebergabe (konzept, konzept_sha) values (%s::jsonb, %s) returning id",
              (json.dumps(k), "a" * 64))
    assert vu.bestaetigen(eine_id(), "mira") == ("abgelehnt", vu.SATZ_FIRMA)
    assert buch.aufrufe == [] and zeile()["status"] == "offen"


def test_ja_prueft_auch_das_schema_wie_die_annahme(buch, monkeypatch):
    vorbereiten()
    monkeypatch.setattr(server, "SCHEMA", "ivan_x")                  # kein Auftragsbuch in diesem Laden
    assert vu.bestaetigen(eine_id(), "mira") == ("abgelehnt", "Aufträge gibt es in diesem Laden noch nicht.")
    assert buch.aufrufe == [] and zeile()["status"] == "offen"
    assert zeile()["fehler"] == "Aufträge gibt es in diesem Laden noch nicht."


def test_firma_wird_beim_ja_wie_javascript_getrimmt(buch):
    k = konzept(firma="\ufefffin2gether\u00a0")                      # nur JavaScript trimmt U+FEFF
    server._q("insert into video_uebergabe (konzept, konzept_sha) values (%s::jsonb, %s) returning id",
              (json.dumps(k), "b" * 64))
    assert vu.bestaetigen(eine_id(), "mira")[0] == "ok"


def test_firma_mit_u0085_am_rand_ist_beim_ja_eine_andere_firma(buch):
    k = konzept(firma="\x85fin2gether")                               # Python strip() entfernt U+0085, JavaScript nicht
    server._q("insert into video_uebergabe (konzept, konzept_sha) values (%s::jsonb, %s) returning id",
              (json.dumps(k), "c" * 64))
    assert vu.bestaetigen(eine_id(), "mira") == ("abgelehnt", vu.SATZ_FIRMA)


def test_ja_ohne_marketing_firma(buch, monkeypatch):
    vorbereiten()
    monkeypatch.setenv("MARKETING_MANDANT", "")
    assert vu.bestaetigen(eine_id(), "mira") == ("abgelehnt", vu.SATZ_KEINE_FIRMA)


def test_abgelaufene_uebergabe_laesst_sich_nicht_bestaetigen(buch):
    vorbereiten()
    kennung = eine_id()
    altern(25, kennung)
    assert vu.bestaetigen(kennung, "mira") == ("abgelaufen", "Diese Übergabe ist abgelaufen.")
    assert zeile(kennung)["status"] == "abgelaufen" and buch.aufrufe == []
    assert vu.verwerfen(kennung, "mira") is False


def test_zweites_ja_ist_schon_entschieden(buch):
    vorbereiten()
    kennung = eine_id()
    assert vu.bestaetigen(kennung, "mira")[0] == "ok"
    assert vu.bestaetigen(kennung, "mira") == ("entschieden", "Diese Übergabe ist schon entschieden.")
    assert len(buch.aufrufe) == 1


def test_doppelklick_zwei_gleichzeitige_ja_ergeben_genau_einen_auftrag(buch):
    vorbereiten()
    kennung = eine_id()
    buch.dauer = 1.0                                              # das erste Ja haelt die Zeilensperre
    ergebnisse = []
    faeden = [threading.Thread(target=lambda: ergebnisse.append(vu.bestaetigen(kennung, "mira")))
              for _ in range(2)]
    faeden[0].start()
    assert buch.drin.wait(10)               # erst wenn das erste Ja im Buch steckt, kommt das zweite: Ueberlappung erzwungen
    faeden[1].start()
    for f in faeden:
        f.join()
    assert sorted(a for a, _ in ergebnisse) == ["entschieden", "ok"]
    assert len(buch.aufrufe) == 1 and zeile(kennung)["status"] == "bestaetigt"


def test_ausfall_beim_ja_nimmt_alles_zurueck(buch):
    vorbereiten()
    kennung = eine_id()
    buch.ausfall = RuntimeError("Datenbank weg")
    with pytest.raises(RuntimeError):
        vu.bestaetigen(kennung, "mira")
    z = zeile(kennung)
    assert z["status"] == "offen" and z["entschieden_von"] is None and z["auftrag_id"] is None
    buch.ausfall = None
    assert vu.bestaetigen(kennung, "mira")[0] == "ok"             # ein Wiederholen legt genau einen Auftrag an
    assert len(buch.aufrufe) == 1


@pytest.mark.parametrize("kennung", ["", "kaputt", "0123abcd-0000-4000-8000-00000000ffff", None, 5])
def test_unbekannte_kennung(buch, kennung):
    assert vu.bestaetigen(kennung, "mira") == ("fehlt", "Diese Übergabe gibt es nicht.")
    assert vu.verwerfen(kennung, "mira") is False


# --- Nein ------------------------------------------------------------------------------------------------

def test_nein_verwirft_ohne_bestellung(buch):
    vorbereiten()
    kennung = eine_id()
    assert vu.verwerfen(kennung, "mira") is True
    z = zeile(kennung)
    assert z["status"] == "verworfen" and z["entschieden_von"] == "mira" and buch.aufrufe == []
    assert vu.verwerfen(kennung, "mira") is False
    assert vu.bestaetigen(kennung, "mira")[0] == "entschieden"


# --- Log -------------------------------------------------------------------------------------------------

def test_log_nennt_nur_kennung_status_und_hash_anfang(buch, caplog):
    with caplog.at_level(logging.DEBUG):
        vorbereiten(kernaussage="Streng geheime Kernaussage", thema=SERIE)
        kennung = eine_id()
        vu.bestaetigen(kennung, "mira")
    text = caplog.text
    assert "video-uebergabe status=vorbereitet" in text and "video-uebergabe status=bestaetigt" in text
    assert kennung[:8] in text
    assert "geheime" not in text and "fett" not in text and "Entscheider" not in text


# --- Werkbank im Selbstlauf (10.12.2026): volle id, Doppelschutz ueber laufende Auftraege, Verwerfen, Nachholen --

AID2 = "0123abcd-0000-4000-8000-000000000002"


def bestaetigte(**ueber):
    """Uebergabe anlegen und sofort bestaetigen (wie die Annahme) -> volle Auftrags-id."""
    anlage = vorbereiten(**ueber)
    art, wert = vu.bestaetigen(anlage.kennung, "rowboat", ablehnung_verwirft=True)
    assert art == "ok"
    return wert["id"]


def test_anlegen_liefert_volle_id(buch):
    anlage = vorbereiten()
    assert isinstance(anlage, vu.Anlage) and anlage.satz is None and anlage.laeuft is None
    assert vu._gueltig(anlage.kennung) and anlage.kennung == eine_id()


def test_anlegen_doppelschutz_solange_der_auftrag_laeuft(buch):
    aid = bestaetigte()
    for stand in ("offen", "in_arbeit", "werkbank", "erzeugt", "wartet_freigabe"):
        buch.staende[aid] = stand
        anlage = vorbereiten()
        assert anlage == vu.Anlage("", vu.SATZ_LAEUFT.format(kurz=aid[:8]), aid), stand
    assert vu.SATZ_LAEUFT.format(kurz=aid[:8]) == f"Dieses Konzept läuft schon als Auftrag {aid[:8]}."
    assert server._q("select count(*) as n from video_uebergabe")[0]["n"] == 1
    assert len(buch.aufrufe) == 1
    laden, staende = buch.eigene_aufrufe[-1]
    assert laden == "ivan" and set(staende) == {"offen", "in_arbeit", "werkbank", "erzeugt", "wartet_freigabe"}


@pytest.mark.parametrize("stand", ["fertig", "abgebrochen", "fehler", "abgelaufen"])
def test_anlegen_nach_ende_des_auftrags_wieder_erlaubt(buch, stand):
    aid = bestaetigte()
    buch.staende[aid] = stand
    anlage = vorbereiten()
    assert anlage.satz is None and anlage.laeuft is None and vu._gueltig(anlage.kennung)


def test_anlegen_doppelschutz_fragt_nur_die_juengste_bestaetigung(buch):
    buch.ids = [AID, AID2]
    erster = bestaetigte()
    buch.staende[erster] = "fertig"
    zweiter = bestaetigte()                                         # derselbe Inhalt nach dem Ende des ersten
    assert zweiter == AID2
    assert vorbereiten().laeuft == AID2


def test_anlegen_ohne_frueheren_auftrag_fragt_das_buch_nicht(buch):
    vorbereiten()
    assert buch.eigene_aufrufe == []


def test_bestaetigen_mit_verwerfen_setzt_verworfen_und_fehler(buch):
    anlage = vorbereiten()
    satz = "Das Auftragsbuch hat den Auftrag nicht angenommen."
    buch.ablehnung = satz
    assert vu.bestaetigen(anlage.kennung, "rowboat", ablehnung_verwirft=True) == ("abgelehnt", satz)
    z = zeile(anlage.kennung)
    assert z["status"] == "verworfen" and z["fehler"] == satz and z["auftrag_id"] is None
    assert z["entschieden_von"] == "rowboat" and z["entschieden_am"] is not None
    buch.ablehnung = None
    assert vorbereiten().satz is None                              # ein neuer Versuch ist moeglich


def test_bestaetigen_mit_verwerfen_laesst_die_tagesgrenze_offen(buch):
    # Die Tagesgrenze ist voruebergehend, keine Absage an das Konzept: die Zeile bleibt offen, der Satz steht dabei.
    anlage = vorbereiten()
    buch.ablehnung = TAGESGRENZE
    assert vu.bestaetigen(anlage.kennung, "rowboat", ablehnung_verwirft=True) == ("abgelehnt", TAGESGRENZE)
    z = zeile(anlage.kennung)
    assert z["status"] == "offen" and z["fehler"] == TAGESGRENZE and z["entschieden_von"] is None
    buch.ablehnung = None                                          # am naechsten Tag ist Platz
    assert vu.bestaetigen(anlage.kennung, "nachholung", ablehnung_verwirft=True)[0] == "ok"


def test_bestaetigen_mit_verwerfen_laesst_laden_saetze_offen(buch, monkeypatch):
    # Fehlt dem Laden die Firma, liegt es nicht am Konzept: die Zeile bleibt offen (nichts geht verloren).
    anlage = vorbereiten()
    monkeypatch.setenv("MARKETING_MANDANT", "")
    assert vu.bestaetigen(anlage.kennung, "nachholung", ablehnung_verwirft=True) == ("abgelehnt", vu.SATZ_KEINE_FIRMA)
    assert zeile(anlage.kennung)["status"] == "offen"


def test_bestaetigen_alter_egal_ueberspringt_die_24_stunden(buch):
    anlage = vorbereiten()
    altern(30, anlage.kennung)
    assert vu.bestaetigen(anlage.kennung, "nachholung", alter_egal=True)[0] == "ok"
    assert zeile(anlage.kennung)["status"] == "bestaetigt"


def test_bestaetigen_doppelschutz_auch_beim_ja(buch):
    aid = bestaetigte()
    k = konzept()
    server._q("insert into video_uebergabe (konzept, konzept_sha) values (%s::jsonb, %s) returning id",
              (json.dumps(k), video_konzept.block_hash(k)))         # am Annahme-Weg vorbei
    kennung = str(server._q("select id from video_uebergabe where status = 'offen'")[0]["id"])
    satz = vu.SATZ_LAEUFT.format(kurz=aid[:8])
    assert vu.bestaetigen(kennung, "nachholung", ablehnung_verwirft=True) == ("abgelehnt", satz)
    assert zeile(kennung)["status"] == "verworfen" and zeile(kennung)["fehler"] == satz
    assert len(buch.aufrufe) == 1


def test_tagesgrenze_saetze_des_auftragsbuchs_werden_erkannt():
    for text in ("Tagesgrenze erreicht: hoechstens 2 Video-Auftraege je Laden pro Tag",
                 "Tagesgrenze erreicht: hoechstens 5 Auftraege je Absender und Laden pro Tag"):
        assert vu.ist_tagesgrenze(auftrag_buch._satz(Exception(text)))
    assert not vu.ist_tagesgrenze("Das Auftragsbuch hat den Auftrag nicht angenommen.")
    assert not vu.ist_tagesgrenze(vu.SATZ_FIRMA)


@pytest.mark.parametrize("wert,link", [
    ("https://marketing.example:8443", "https://marketing.example:8443/oberflaeche/werkbank/" + AID),
    ("http://127.0.0.1:5510/", "http://127.0.0.1:5510/oberflaeche/werkbank/" + AID),
    (" HTTPS://m.example ", "HTTPS://m.example/oberflaeche/werkbank/" + AID),
    ("", None), ("marketing.example", None), ("ftp://m.example", None), ("https://", None),
    ("https://m.example/?x=1", None), ("https://m.example/#a", None), ("https://m .example", None),
    ("javascript:alert(1)", None),
    # F5: nur ein Ursprung (Schema, Host, Port), kein Pfad und keine Zugangsdaten
    ("https://m.example/pfad", None), ("https://m.example/a/b/", None), ("https://m.example//", None),
    ("https://nutzer@m.example", None), ("https://m.example:99999", None), ("https://m.example:x", None),
])
def test_werkbank_link(monkeypatch, wert, link):
    monkeypatch.setenv(vu.MARKETING_ANZEIGE_ENV, wert)
    assert vu.MARKETING_ANZEIGE_ENV == "MARKETING_ANZEIGE_URL"
    assert vu.werkbank_link(AID) == link


def test_werkbank_link_nur_fuer_eine_volle_id(monkeypatch):
    monkeypatch.setenv(vu.MARKETING_ANZEIGE_ENV, "https://m.example")
    for falsch in ("", AID[:8], "../x", None, AID.upper()):
        assert vu.werkbank_link(falsch) is None
    monkeypatch.delenv(vu.MARKETING_ANZEIGE_ENV)
    assert vu.werkbank_link(AID) is None


def test_werkbank_link_kommt_aus_marketing_anzeige():
    """Der Link lebt in marketing_anzeige (ohne `import server`), damit auftrag_meldung ihn in sales-mcp nutzen kann,
    ohne server.py ein zweites Mal zu laden (tests/test_server_als_main.py). video_uebergabe reicht ihn weiter."""
    import marketing_anzeige
    assert vu.werkbank_link is marketing_anzeige.werkbank_link
    assert vu.MARKETING_ANZEIGE_ENV is marketing_anzeige.MARKETING_ANZEIGE_ENV
    assert vu._gueltig is marketing_anzeige.volle_id


# --- Nachholen ------------------------------------------------------------------------------------------------

def _roh(k, stunden=0, status="offen"):
    """Zeile am Annahme-Weg vorbei (so liegen gebliebene Uebergaben aus), mit Alter und Status."""
    return str(server._q("insert into video_uebergabe (konzept, konzept_sha, status, erstellt_am) "
                         "values (%s::jsonb, %s, %s, now() - make_interval(hours => %s)) returning id",
                         (json.dumps(k), video_konzept.block_hash(k), status, stunden))[0]["id"])


def test_nachholen_bestaetigt_offene(buch):
    buch.ids = [AID, AID2]
    a = _roh(konzept(hook="A"), stunden=2)
    b = _roh(konzept(hook="B"), stunden=1)
    ergebnisse = vu.nachholen()
    assert [e["kennung8"] for e in ergebnisse] == [a[:8], b[:8]]                 # aelteste zuerst
    assert [e["ergebnis"] for e in ergebnisse] == ["ok", "ok"]
    assert [e["auftrag"] for e in ergebnisse] == [AID[:8], AID2[:8]]
    assert all(e["status"] == "offen" and e["erstellt_am"] is not None for e in ergebnisse)
    assert zeile(a)["status"] == zeile(b)["status"] == "bestaetigt"
    assert zeile(a)["entschieden_von"] == "nachholung" and len(buch.aufrufe) == 2
    assert vu.nachholen() == []                                                     # nichts mehr offen


def test_nachholen_abgelehnte_werden_verworfen(buch):
    a = _roh(konzept(firma="andere-firma"))
    (e,) = vu.nachholen()
    assert e["ergebnis"] == "abgelehnt" and e["satz"] == vu.SATZ_FIRMA
    assert zeile(a)["status"] == "verworfen" and zeile(a)["fehler"] == vu.SATZ_FIRMA


def test_nachholen_stoppt_bei_stoerung(buch):
    a = _roh(konzept(hook="A"), stunden=2)
    b = _roh(konzept(hook="B"), stunden=1)
    buch.ausfall = RuntimeError("Datenbank weg")
    ergebnisse = vu.nachholen()
    assert [(e["kennung8"], e["ergebnis"]) for e in ergebnisse] == [(a[:8], "stoerung")]
    assert zeile(a)["status"] == zeile(b)["status"] == "offen"
    assert zeile(a)["entschieden_von"] is None and buch.aufrufe == []


def test_nachholen_stoppt_an_der_tagesgrenze(buch):
    a = _roh(konzept(hook="A"), stunden=2)
    b = _roh(konzept(hook="B"), stunden=1)
    buch.ablehnung = TAGESGRENZE
    ergebnisse = vu.nachholen()
    assert [(e["kennung8"], e["ergebnis"], e["satz"]) for e in ergebnisse] == [(a[:8], "abgelehnt", TAGESGRENZE)]
    assert zeile(a)["status"] == zeile(b)["status"] == "offen"                     # beide warten auf morgen
    assert zeile(a)["fehler"] == TAGESGRENZE and zeile(b)["fehler"] is None
    buch.ablehnung = None                                            # naechster Tag: die Grenze laesst wieder zu
    buch.ids = [AID, AID2]
    assert [(e["kennung8"], e["ergebnis"]) for e in vu.nachholen()] == [(a[:8], "ok"), (b[:8], "ok")]
    assert zeile(a)["status"] == zeile(b)["status"] == "bestaetigt" and zeile(a)["fehler"] is None


def test_nachholen_stoppt_bei_einem_laden_satz(buch, monkeypatch):
    a = _roh(konzept(hook="A"), stunden=2)
    b = _roh(konzept(hook="B"), stunden=1)
    monkeypatch.setenv("MARKETING_MANDANT", "")
    ergebnisse = vu.nachholen()
    assert [(e["kennung8"], e["satz"]) for e in ergebnisse] == [(a[:8], vu.SATZ_KEINE_FIRMA)]
    assert zeile(a)["status"] == zeile(b)["status"] == "offen"


def test_nachholen_liste_ohne_ausfuehren_aendert_nichts(buch):
    a = _roh(konzept(hook="A"), stunden=2)
    b = _roh(konzept(hook="B"), stunden=30)                           # offen, aber ueber 24 h
    alt = _roh(konzept(hook="C"), stunden=24 * 3, status="abgelaufen")
    vorher = server._q("select id, status, fehler, entschieden_am from video_uebergabe order by id")
    assert vu.nachholen(ausfuehren=False) == [
        {"kennung8": a[:8], "status": "offen", "erstellt_am": zeile(a)["erstellt_am"]}]
    liste = vu.nachholen(alte_tage=14, ausfuehren=False)
    assert [(e["kennung8"], e["status"]) for e in liste] == [
        (alt[:8], "abgelaufen"), (b[:8], "offen"), (a[:8], "offen")]                # aelteste zuerst
    assert all(set(e) == {"kennung8", "status", "erstellt_am"} for e in liste)
    assert server._q("select id, status, fehler, entschieden_am from video_uebergabe order by id") == vorher
    assert buch.aufrufe == []


def test_nachholen_abgelaufene_14_tage_nur_mit_alte_tage(buch):
    buch.ids = [AID, AID2]
    drei = _roh(konzept(hook="drei"), stunden=24 * 3, status="abgelaufen")
    fuenfzehn = _roh(konzept(hook="fuenfzehn"), stunden=24 * 15, status="abgelaufen")
    assert vu.nachholen() == []                                       # der Bote holt nur `offen` nach
    assert zeile(drei)["status"] == "abgelaufen"
    ergebnisse = vu.nachholen(alte_tage=14)
    assert [(e["kennung8"], e["status"], e["ergebnis"]) for e in ergebnisse] == [(drei[:8], "abgelaufen", "ok")]
    z = zeile(drei)
    assert z["status"] == "bestaetigt" and str(z["auftrag_id"]) == AID and z["entschieden_von"] == "nachholung"
    assert zeile(fuenfzehn)["status"] == "abgelaufen"                 # 15 Tage alt: bleibt
    assert len(buch.aufrufe) == 1


def test_nachholen_abgelaufene_mit_gleichem_konzept_ergibt_einen_auftrag(buch):
    buch.ids = [AID, AID2]
    erste = _roh(konzept(), stunden=24 * 5, status="abgelaufen")
    zweite = _roh(konzept(), stunden=24 * 4, status="abgelaufen")
    ergebnisse = vu.nachholen(alte_tage=14)
    assert [e["ergebnis"] for e in ergebnisse] == ["ok", "abgelehnt"]
    assert ergebnisse[1]["satz"] == vu.SATZ_LAEUFT.format(kurz=AID[:8])
    assert zeile(erste)["status"] == "bestaetigt" and zeile(zweite)["status"] == "verworfen"
    assert len(buch.aufrufe) == 1


def test_nachholen_abgelaufene_neben_einer_offenen_desselben_konzepts(buch):
    alt = _roh(konzept(), stunden=24 * 5, status="abgelaufen")
    neu = _roh(konzept(), stunden=1)                                  # dasselbe Konzept liegt noch offen
    ergebnisse = vu.nachholen(alte_tage=14)
    assert [(e["kennung8"], e["ergebnis"]) for e in ergebnisse] == [(alt[:8], "doppelt"), (neu[:8], "ok")]
    assert zeile(alt)["status"] == "abgelaufen" and zeile(neu)["status"] == "bestaetigt"
    assert len(buch.aufrufe) == 1


def test_laeuft_fuer_nennt_den_laufenden_auftrag_des_konzepts(buch):
    aid = bestaetigte()
    k = konzept()
    kennung = str(server._q("insert into video_uebergabe (konzept, konzept_sha) values (%s::jsonb, %s) returning id",
                            (json.dumps(k), video_konzept.block_hash(k)))[0]["id"])
    assert vu.laeuft_fuer(kennung) == aid
    buch.staende[aid] = "fertig"
    assert vu.laeuft_fuer(kennung) is None
    assert vu.laeuft_fuer("kaputt") is None and vu.laeuft_fuer("0123abcd-0000-4000-8000-00000000ffff") is None


def test_log_doppelschutz_nennt_den_auftrag_nicht_als_uebergabe(buch, caplog):
    aid = bestaetigte()
    with caplog.at_level(logging.DEBUG):
        vorbereiten()
    zeilen = [r.getMessage() for r in caplog.records if "status=laeuft" in r.getMessage()]
    assert zeilen and all(f"auftrag={aid[:8]}" in z and "id=" not in z for z in zeilen)


# --- Welle 1c: die Marke aus dem Auftrag, wenn der Laden freigegeben ist -------------------------------------------
# Korrektur "Herkunft der Marke": die Freigabeliste gilt nur fuer das Feld `marke`, das Rowboat-Auftraege aus der
# aktiven Marke der App setzt. Ohne `marke` gilt fuer `firma` die Regel von vor Welle 1c, die Liste wird nie gelesen.

@pytest.fixture
def marken(monkeypatch):
    """Laden-Marke vibemind; freigegebene Marken setzt jeder Test selbst (leer = nur die Laden-Marke)."""
    monkeypatch.setenv("MARKETING_MANDANT", "vibemind")
    monkeypatch.delenv("MARKETING_MANDANTEN_ERLAUBT", raising=False)
    return lambda liste: monkeypatch.setenv("MARKETING_MANDANTEN_ERLAUBT", liste)


def _ohne_firma(**ueber):
    k = konzept(**ueber)
    del k["firma"]
    return k


def test_marke_ohne_firma_ist_laden(marken):
    assert vu.marke_des_auftrags(_ohne_firma()) == ("vibemind", None)
    assert vu.marke_des_auftrags(konzept(firma="  ")) == ("vibemind", None)
    assert vu.marke_des_auftrags(konzept(firma="\ufeffvibemind\u00a0")) == ("vibemind", None)   # wie vor Welle 1c


def test_firma_ohne_feld_marke_liest_die_liste_nie(marken, caplog):
    # Der Befund: ohne Feld `marke` legt eine `firma` aus der Liste keinen Auftrag fuer diese Marke an.
    marken("markeb, Marke_B")                                         # ein ungueltiger Eintrag: gelesen = Warnzeile
    with caplog.at_level(logging.DEBUG, logger="sales-ui"):
        for firma in ("markeb", " MarkeB ", "VibeMind", "acme"):
            assert vu.marke_des_auftrags(konzept(firma=firma)) == (None, vu.SATZ_FIRMA)
    assert not [r for r in caplog.records if r.levelno == logging.WARNING]


def test_marke_aus_liste(marken):
    marken("markeb, acme")
    assert vu.marke_des_auftrags(_ohne_firma(marke="markeb")) == ("markeb", None)
    assert vu.marke_des_auftrags(konzept(firma="acme", marke="acme")) == ("acme", None)
    assert vu.marke_des_auftrags(_ohne_firma(marke="vibemind")) == ("vibemind", None)    # die Laden-Marke gilt immer


def test_marke_mit_gleicher_firma(marken):
    marken("markeb")
    assert vu.marke_des_auftrags(konzept(firma="markeb", marke="markeb")) == ("markeb", None)


@pytest.mark.parametrize("firma", ["Acme", "acme", "MarkeB", " markeb", "vibemind"])
def test_marke_und_abweichende_firma(marken, firma):
    # Widerspruch zwischen den beiden Feldern: ablehnen, nicht eins von beiden nehmen.
    marken("markeb, acme")
    assert vu.marke_des_auftrags(konzept(firma=firma, marke="markeb")) == (None, vu.SATZ_FIRMA)


def test_marke_gross_geschrieben(marken, monkeypatch):
    # Das Feld `marke` wird weder getrimmt noch klein geschrieben; nur die Laden-Marke vergleicht ohne Gross/klein.
    marken("markeb, acme")
    for marke in (" markeb ", "MARKEB", "MarkeB", "\ufeffmarkeb"):
        assert vu.marke_des_auftrags(_ohne_firma(marke=marke)) == (None, vu.SATZ_FIRMA)
    monkeypatch.setenv("MARKETING_MANDANT", "VibeMind")
    assert vu.marke_des_auftrags(_ohne_firma(marke="vibemind")) == ("VibeMind", None)


def test_marke_nicht_frei(marken):
    assert vu.marke_des_auftrags(_ohne_firma(marke="markeb")) == (
        None, "Dieser Laden ist für die Marke markeb nicht freigegeben.")
    assert vu.SATZ_MARKE_NICHT_FREI == "Dieser Laden ist für die Marke {marke} nicht freigegeben."
    marken("acme")
    assert vu.marke_des_auftrags(konzept(firma="markeb", marke="markeb")) == (
        None, vu.SATZ_MARKE_NICHT_FREI.format(marke="markeb"))


def test_marke_gleich_laden_ohne_liste(marken):
    assert vu.marke_des_auftrags(konzept(firma="vibemind", marke="vibemind")) == ("vibemind", None)


@pytest.mark.parametrize("marke", ["Marke B", "", 7, " markeb ", "MARKEB", None, ["markeb"]])
def test_marke_kein_kurzname(marken, marke):
    marken("markeb")
    gefunden, satz = vu.marke_des_auftrags(_ohne_firma(marke=marke))
    assert (gefunden, satz) == (None, vu.SATZ_FIRMA)
    assert "Marke B" not in satz                                      # der freie Text steht nicht im Satz


# Zu kurz, Unterstrich, Ziffer vorn, zu lang, Kelvinzeichen (wird klein zu "k"), U+0085 (trimmt JavaScript nicht).
@pytest.mark.parametrize("marke", ["marke_b", "m", "1markeb", "a" * 32, "marKeb", "\x85markeb", "markeb\n"])
def test_marke_kurzname_grenzen(marken, marke):
    marken("markeb")
    assert vu.marke_des_auftrags(_ohne_firma(marke=marke)) == (None, vu.SATZ_FIRMA)
    marken("a" * 31)
    assert vu.marke_des_auftrags(_ohne_firma(marke="a" * 31)) == ("a" * 31, None)    # 31 Zeichen sind die Obergrenze


def test_liste_mit_ungueltigem_eintrag(marken, caplog):
    marken("markeb, Marke_B,")
    with caplog.at_level(logging.DEBUG, logger="sales-ui"):
        assert vu.marke_des_auftrags(_ohne_firma(marke="markeb")) == ("markeb", None)
    warnungen = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnungen) == 1 and "MARKETING_MANDANTEN_ERLAUBT" in warnungen[0].getMessage()
    assert "Marke_B" not in caplog.text and "marke_b" not in caplog.text
    marken("MarkeC")                                                  # Grossbuchstaben in der Liste: kein Kurzname
    assert vu.marke_des_auftrags(_ohne_firma(marke="markec")) == (None, vu.SATZ_MARKE_NICHT_FREI.format(marke="markec"))


def test_ohne_laden_marke(marken, monkeypatch):
    monkeypatch.setenv("MARKETING_MANDANT", "")
    marken("markeb")
    assert vu.marke_des_auftrags(konzept(firma="markeb", marke="markeb")) == (None, vu.SATZ_KEINE_FIRMA)
    assert vu.marke_des_auftrags(_ohne_firma()) == (None, vu.SATZ_KEINE_FIRMA)


def test_ja_fuer_die_marke_aus_dem_feld(buch, monkeypatch):
    # Das echte Ja: die Marke kommt aus dem gespeicherten Feld `marke`, nicht aus `firma` allein.
    monkeypatch.setenv("MARKETING_MANDANTEN_ERLAUBT", "markeb")
    monkeypatch.setenv("LADEN_PRAEFIX", "laden1")
    k = video_konzept.bereinigen(konzept(firma="markeb", marke="markeb"))
    assert k["marke"] == "markeb"                                     # das Feld bleibt im gespeicherten Konzept
    assert vu.anlegen(k, video_konzept.block_hash(k)).satz is None
    assert vu.bestaetigen(eine_id(), "rowboat")[0] == "ok"
    (laden, mandant, art, eingabe), = buch.aufrufe
    assert (laden, mandant, art) == ("laden1", "markeb", "video") and eingabe["konzept"]["marke"] == "markeb"


def test_ja_firma_aus_der_liste_ohne_feld_marke_legt_nichts_an(buch, monkeypatch):
    monkeypatch.setenv("MARKETING_MANDANTEN_ERLAUBT", "markeb")
    vorbereiten(firma="markeb")
    assert vu.bestaetigen(eine_id(), "rowboat", ablehnung_verwirft=True) == ("abgelehnt", vu.SATZ_FIRMA)
    assert buch.aufrufe == [] and zeile()["status"] == "verworfen"


def test_dasselbe_konzept_fuer_zwei_marken_sind_zwei_auftraege(buch, monkeypatch):
    # Der Schluessel des Doppelschutzes umfasst die Marke des Auftrags: dasselbe Konzept fuer zwei Marken sind zwei
    # Auftraege.
    monkeypatch.setenv("MARKETING_MANDANTEN_ERLAUBT", "markeb, acme")
    buch.ids = [AID, "0123abce-0000-4000-8000-000000000002"]
    for marke in ("markeb", "acme"):
        k = video_konzept.bereinigen(konzept(firma=marke, marke=marke))
        anlage = vu.anlegen(k, *vu.schluessel(k, marke))
        assert anlage.satz is None
        assert vu.bestaetigen(anlage.kennung, "rowboat")[0] == "ok"
    assert [a[1] for a in buch.aufrufe] == ["markeb", "acme"]
    k = video_konzept.bereinigen(konzept(firma="markeb", marke="markeb"))
    assert vu.anlegen(k, *vu.schluessel(k, "markeb")).laeuft == AID   # dieselbe Marke noch einmal: Doppelschutz


# --- Korrektur Doppelschutz: der Schluessel haengt am Inhalt und an der Marke des Auftrags, nicht am Weg -----------
# Dasselbe Konzept fuer die Marke des Ladens kommt auf drei Wegen an: ohne `firma` (Konzeptdatei ohne Firma, keine
# aktive Marke), mit `firma` gleich der Laden-Marke (aus der Datei) oder mit `marke` (Rowboat setzt dann auch `firma`
# gleich). Alle drei sind derselbe Auftrag. Die Annahme laeuft hier echt (ui.app), nur das Auftragsbuch ist ersetzt.

URL = "/api/auftraege/video"
# Hash von 192f1af (vor Welle 1c) fuer `konzept()` ohne `firma`, mit dem damaligen Code berechnet: bleibt der Schluessel.
ALT_OHNE_FIRMA = "0e6fba40132942116a154b5ff34af39703bb0049f8e5759d3b4747a540536579"
# Ebenso fuer `konzept(firma="vibemind")`: so stehen Zeilen von vor Welle 1c mit einer `firma` in der Tabelle.
ALT_MIT_FIRMA = "998ef9405c4d4656ce9d9de60ab663d783776916c6546fef502c526add886c34"

WEGE = {
    "ohne": lambda: _ohne_firma(),
    "firma": lambda: konzept(firma="vibemind"),
    "marke": lambda: konzept(firma="vibemind", marke="vibemind"),
}
PAARE = [("ohne", "marke"), ("marke", "ohne"), ("firma", "marke"), ("marke", "firma"), ("ohne", "firma"),
         ("firma", "ohne")]


@pytest.fixture
def annahme(buch, marken, monkeypatch):
    """POST /api/auftraege/video ueber die echte Annahme; nur die Pruefung des Rowboat-Schluessels ist ersetzt."""
    from starlette.testclient import TestClient
    import ui
    import ui_freigabe_api
    monkeypatch.setattr(ui_freigabe_api, "_herkunft", lambda request: "rowboat")
    monkeypatch.setattr(ui, "UI_SESSION_SECRET", "test-geheimnis-nur-fuer-die-suite")
    monkeypatch.delenv(vu.MARKETING_ANZEIGE_ENV, raising=False)
    client = TestClient(ui.app, headers={"host": "127.0.0.1:8791"})

    def schicken(k):
        rumpf = {"thema": k["thema"], "minuten": k["minuten"], "zielgruppe": k["zielgruppe"],
                 "beschreibung": video_konzept.beschreibung_aus(k), "konzept": k}
        return client.post(URL, json=rumpf, headers={"Authorization": "Bearer egal"})
    return schicken


def _anzahl():
    return server._q("select count(*) as n from video_uebergabe")[0]["n"]


@pytest.mark.parametrize("erst,dann", PAARE)
def test_doppelschutz_laeuft_auf_jedem_weg_der_laden_marke(annahme, buch, erst, dann):
    assert annahme(WEGE[erst]()).status_code == 200
    r = annahme(WEGE[dann]())
    assert r.status_code == 409 and r.json()["fehler"] == vu.SATZ_LAEUFT.format(kurz=AID[:8])
    assert len(buch.aufrufe) == 1 and _anzahl() == 1


@pytest.mark.parametrize("erst,dann", PAARE)
def test_doppelschutz_offen_auf_jedem_weg_der_laden_marke(annahme, buch, erst, dann):
    buch.ablehnung = TAGESGRENZE
    assert annahme(WEGE[erst]()).status_code == 429                     # die Uebergabe bleibt offen
    r = annahme(WEGE[dann]())
    assert r.status_code == 409 and r.json() == {"fehler": vu.SATZ_DOPPELT}
    assert _anzahl() == 1
    buch.ablehnung = None                                               # der Bote holt die eine nach
    assert [e["ergebnis"] for e in vu.nachholen()] == ["ok"] and len(buch.aufrufe) == 1


@pytest.mark.parametrize("weg", sorted(WEGE))
def test_schluessel_der_laden_marke_ist_der_von_vor_welle_1c(annahme, buch, weg):
    # Gespeichert, beim Ja neu gebaut und ins Auftragsbuch gegeben: auf jedem Weg derselbe Wert, und der ist
    # byte-gleich zum Hash von 192f1af fuer das Konzept ohne `firma` und ohne `marke`.
    assert annahme(WEGE[weg]()).status_code == 200
    assert zeile()["konzept_sha"] == ALT_OHNE_FIRMA
    assert buch.aufrufe[0][3]["konzept_sha"] == ALT_OHNE_FIRMA
    assert video_konzept.block_hash(video_konzept.bereinigen(_ohne_firma())) == ALT_OHNE_FIRMA


def test_andere_marke_anderer_schluessel(annahme, buch, marken):
    marken("markeb")
    buch.ids = [AID, AID2]
    assert annahme(_ohne_firma()).status_code == 200
    r = annahme(konzept(firma="markeb", marke="markeb"))
    assert r.status_code == 200 and r.json()["marke"] == "markeb"
    assert [a[1] for a in buch.aufrufe] == ["vibemind", "markeb"]
    laden, markeb = (z["konzept_sha"] for z in server._q("select konzept_sha from video_uebergabe order by erstellt_am"))
    assert laden == ALT_OHNE_FIRMA and markeb != laden
    assert buch.aufrufe[1][3]["konzept_sha"] == markeb                 # beim Ja neu gebaut: gleich dem gespeicherten
    r = annahme(_ohne_firma(marke="markeb"))                            # dieselbe Marke ohne `firma`: Doppelschutz
    assert r.status_code == 409 and r.json()["fehler"] == vu.SATZ_LAEUFT.format(kurz=AID2[:8])
    assert len(buch.aufrufe) == 2


def _alte_zeile(status="offen", auftrag=None, firma="vibemind", stunden=0):
    """Eine Zeile, wie sie 192f1af gespeichert hat: Hash ueber das Konzept samt `firma`."""
    k = video_konzept.bereinigen(konzept(firma=firma))
    return str(server._q("insert into video_uebergabe (konzept, konzept_sha, status, auftrag_id, erstellt_am, "
                         "entschieden_am) values (%s::jsonb, %s, %s, %s::uuid, now() - make_interval(hours => %s), "
                         "case when %s then now() end) returning id",
                         (json.dumps(k), video_konzept.block_hash(k), status, auftrag, stunden,
                          status != "offen"))[0]["id"])


@pytest.mark.parametrize("weg", ["firma", "marke"])
def test_alte_zeile_mit_firma_die_laeuft_wird_erkannt(annahme, buch, weg):
    alt = _alte_zeile("bestaetigt", AID)
    assert zeile(alt)["konzept_sha"] == ALT_MIT_FIRMA
    buch.staende[AID] = "werkbank"
    r = annahme(WEGE[weg]())
    assert r.status_code == 409 and r.json()["fehler"] == vu.SATZ_LAEUFT.format(kurz=AID[:8])
    assert buch.aufrufe == [] and _anzahl() == 1


@pytest.mark.parametrize("weg", ["firma", "marke"])
def test_alte_offene_zeile_mit_firma_wird_erkannt(annahme, buch, weg):
    _alte_zeile()
    r = annahme(WEGE[weg]())
    assert r.status_code == 409 and r.json() == {"fehler": vu.SATZ_DOPPELT}
    assert buch.aufrufe == [] and _anzahl() == 1


def test_alte_abgelaufene_zeile_neben_einer_neuen_offenen(annahme, buch):
    alt = _alte_zeile("abgelaufen", stunden=48)
    buch.ablehnung = TAGESGRENZE
    assert annahme(WEGE["marke"]()).status_code == 429                  # neue Zeile, neuer Schluessel, offen
    buch.ablehnung = None
    ergebnisse = vu.nachholen(alte_tage=14)
    assert [(e["kennung8"], e["ergebnis"]) for e in ergebnisse][0] == (alt[:8], "doppelt")
    assert zeile(alt)["status"] == "abgelaufen" and len(buch.aufrufe) == 1


def test_alte_zeile_bestaetigt_beim_ja_gegen_neue_laufende(annahme, buch):
    # Eine alte offene Zeile (Hash mit `firma`) wird nachgeholt, waehrend derselbe Auftrag schon auf neuem Weg laeuft.
    alt = _alte_zeile(stunden=30)                                       # ueber 24 h: die Annahme sieht sie nicht mehr
    assert annahme(WEGE["marke"]()).status_code == 200
    (e,) = vu.nachholen(alte_tage=14)
    assert (e["kennung8"], e["ergebnis"]) == (alt[:8], "abgelehnt") and e["satz"] == vu.SATZ_LAEUFT.format(kurz=AID[:8])
    assert len(buch.aufrufe) == 1


@pytest.mark.parametrize("firma", [" vibemind", "\ufeffvibemind", " "])
def test_luecke_alte_zeile_mit_firma_mit_leerzeichen(annahme, buch, firma):
    # Die verbleibende Luecke (im Bericht und im Runbook genannt): eine alte Zeile, deren `firma` die Laden-Marke mit
    # Leerzeichen oder BOM am Rand war oder nur aus Leerzeichen bestand, hat einen Hash, den der Weg mit `marke` nicht
    # nachbauen kann. Dann entsteht ein zweiter Auftrag, solange die alte Zeile offen liegt oder ihr Auftrag laeuft.
    _alte_zeile("bestaetigt", AID, firma=firma)
    buch.staende[AID] = "werkbank"
    buch.ids = [AID2]
    assert annahme(WEGE["marke"]()).status_code == 200
    assert len(buch.aufrufe) == 1


@pytest.mark.parametrize("firma", [" vibemind", " "])
def test_alte_zeile_mit_leerzeichen_auf_dem_weg_mit_firma_erkannt(annahme, buch, firma):
    # Dieselbe Konzeptdatei ohne aktive Marke traegt dieselbe `firma`: ihr alter Hash wird mit gefragt.
    _alte_zeile("bestaetigt", AID, firma=firma)
    buch.staende[AID] = "werkbank"
    r = annahme(konzept(firma=firma))
    assert r.status_code == 409 and r.json()["fehler"] == vu.SATZ_LAEUFT.format(kurz=AID[:8])


@pytest.mark.parametrize("weg", ["marke", "marke_ohne_firma", "ohne"])
def test_alte_zeile_mit_leerer_firma_wird_erkannt(annahme, buch, weg):
    # Vor Welle 1c galt `firma: ""` wie keine Firma, der Hash enthielt sie aber.
    _alte_zeile("bestaetigt", AID, firma="")
    buch.staende[AID] = "werkbank"
    k = _ohne_firma(marke="vibemind") if weg == "marke_ohne_firma" else WEGE[weg]()
    r = annahme(k)
    assert r.status_code == 409 and r.json()["fehler"] == vu.SATZ_LAEUFT.format(kurz=AID[:8])
    assert buch.aufrufe == []


@pytest.mark.parametrize("k", [lambda: konzept(firma="vibemind", marke="vibemind"),
                               lambda: _ohne_firma(marke="vibemind"), lambda: _ohne_firma()])
def test_alte_zeile_mit_mandant_in_grossbuchstaben_wird_erkannt(annahme, buch, monkeypatch, k):
    # MARKETING_MANDANT=VibeMind: alte Zeilen tragen `firma` in genau dieser Schreibweise, der Weg mit `marke` ist klein.
    monkeypatch.setenv("MARKETING_MANDANT", "VibeMind")
    _alte_zeile("bestaetigt", AID, firma="VibeMind")
    buch.staende[AID] = "werkbank"
    r = annahme(k())
    assert r.status_code == 409 and r.json()["fehler"] == vu.SATZ_LAEUFT.format(kurz=AID[:8])
    assert buch.aufrufe == []


def test_alte_offene_zeile_mit_mandant_in_grossbuchstaben_wird_erkannt(annahme, buch, monkeypatch):
    monkeypatch.setenv("MARKETING_MANDANT", "VibeMind")
    _alte_zeile(firma="VibeMind")
    r = annahme(konzept(firma="vibemind", marke="vibemind"))
    assert r.status_code == 409 and r.json() == {"fehler": vu.SATZ_DOPPELT}


def _juengere_zeile_fertig(aid):
    """Eine neuere bestaetigte Zeile mit dem Inhalts-Schluessel, deren Auftrag fertig ist."""
    server._q("update video_uebergabe set entschieden_am = now() - interval '1 hour' returning id")
    k = video_konzept.bereinigen(_ohne_firma())
    server._q("insert into video_uebergabe (konzept, konzept_sha, status, auftrag_id, entschieden_am) "
              "values (%s::jsonb, %s, 'bestaetigt', %s::uuid, now()) returning id",
              (json.dumps(k), ALT_OHNE_FIRMA, aid))


def test_laeuft_irgendein_auftrag_nicht_nur_der_juengste(annahme, buch):
    # Beispiel des Pruefers: alte Zeile X (Hash mit `firma`) laeuft noch, neuere Zeile Y (Inhalts-Schluessel) ist fertig.
    x = _alte_zeile("bestaetigt", AID)
    _juengere_zeile_fertig(AID2)
    buch.staende.update({AID: "werkbank", AID2: "fertig"})
    satz = vu.SATZ_LAEUFT.format(kurz=AID[:8])
    for k in (WEGE["marke"](), WEGE["ohne"]()):
        r = annahme(k)
        assert r.status_code == 409 and r.json()["fehler"] == satz
    assert buch.aufrufe == []
    # Das Ja und `laeuft_fuer` sehen es ebenso (eine offene Zeile am Annahme-Weg vorbei).
    k = video_konzept.bereinigen(_ohne_firma())
    offen = str(server._q("insert into video_uebergabe (konzept, konzept_sha) values (%s::jsonb, %s) returning id",
                          (json.dumps(k), "d" * 64))[0]["id"])
    assert vu.laeuft_fuer(offen) == AID and vu.laeuft_fuer(x) == AID
    assert vu.bestaetigen(offen, "nachholung", ablehnung_verwirft=True) == ("abgelehnt", satz)


def test_laeuft_bei_mehreren_der_juengste(annahme, buch):
    _alte_zeile("bestaetigt", AID)
    _juengere_zeile_fertig(AID2)
    buch.staende.update({AID: "werkbank", AID2: "in_arbeit"})
    r = annahme(WEGE["marke"]())
    assert r.status_code == 409 and r.json()["fehler"] == vu.SATZ_LAEUFT.format(kurz=AID2[:8])


def test_laeuft_gegenprobe_beide_fertig(annahme, buch):
    _alte_zeile("bestaetigt", AID)
    _juengere_zeile_fertig(AID2)
    buch.staende.update({AID: "fertig", AID2: "fertig"})
    buch.ids = ["0123abcd-0000-4000-8000-000000000003"]
    assert annahme(WEGE["marke"]()).status_code == 200
    assert len(buch.aufrufe) == 1


# --- Lesefunktion fuer den Marketing-Chat (db/video-uebergabe.sql) ----------------------------------------------
# Umgezogen aus test_video_uebergabe_ui.py (Werkbank im Selbstlauf, 10.12.2026: die Werkbank-Seite in Sales ist weg).
# Die SQL-Funktion bleibt: der Marketing-Chat liest sie weiter (api/chat_lesen.py).

def _fuer_marketing(firma: str) -> list[dict]:
    """Die Funktion darf nur der Eigentuemer und die Rolle marketing ausfuehren, nie sales_app
    (siehe test_marketing_funktion_kuerzt_und_ist_abgesichert). Die CI verbindet als Eigentuemer,
    eine Suite auf der VM als sales_app: dort werden die Aufruf-Tests uebersprungen statt rot."""
    (r,) = server._q("select has_function_privilege(current_user, "
                     "'sales_test.video_uebergaben_fuer_marketing(text)', 'execute') as darf")
    if not r["darf"]:
        pytest.skip("Lesefunktion fuer Marketing: Aufruf nur als Eigentuemer/marketing (CI), nicht als sales_app")
    return server._q("select * from sales_test.video_uebergaben_fuer_marketing(%s)", (firma,))


def test_sales_code_ruft_die_marketing_funktion_nie_auf():
    """sales_app darf die Funktion nicht ausfuehren. Riefe sales-ui sie je auf, waere die
    echte Seite nach einem Neubau kaputt (permission denied), waehrend die CI als Eigentuemer
    gruen bliebe. Darum: kein Modul ausser den Tests nennt sie."""
    wurzel = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    treffer = []
    for name in sorted(os.listdir(wurzel)):
        if name.endswith(".py"):
            with open(os.path.join(wurzel, name), encoding="utf-8") as datei:
                if "video_uebergaben_fuer_marketing" in datei.read():
                    treffer.append(name)
    assert treffer == []


def test_marketing_funktion_liefert_nur_eigene_offene_und_aendert_nichts():
    for ueber in ({"firma": "beispielfirma", "pfad": "a.html"},
                  {"firma": "andere-firma", "pfad": "b.html", "thema": "Fremdes Thema"},
                  {"firma": None, "pfad": "c.html", "thema": "Ohne Firma", "hook": "nicht zeigen"},
                  {"firma": "beispielfirma", "pfad": "d.html", "thema": "Zu alt"}):
        assert vorbereiten(**ueber).satz is None
    server._q("update video_uebergabe set erstellt_am = now() - interval '25 hours' "
              "where konzept->>'thema' = 'Zu alt' returning id")
    vorher = server._q("select id, status, erstellt_am from video_uebergabe order by id")
    zeilen = _fuer_marketing("beispielfirma")
    assert server._q("select id, status, erstellt_am from video_uebergabe order by id") == vorher
    eigene = [z for z in zeilen if not z["firma_fehlt"]]
    ohne = [z for z in zeilen if z["firma_fehlt"]]
    assert [z["thema"] for z in eigene] == ["KI im Vertrieb"]
    assert eigene[0]["stufen"] == 2 and eigene[0]["szenen"] == 8 and eigene[0]["minuten"] == "4"
    assert len(ohne) == 1 and ohne[0]["thema"] is None and ohne[0]["hook"] is None
    assert set(zeilen[0]) == {"id", "erstellt_am", "alter_s", "thema", "minuten", "stufen", "szenen", "zielgruppe",
                              "hook", "kernaussage", "abschluss", "fehler", "schon_uebergeben", "firma_fehlt"}


def test_marketing_funktion_kuerzt_und_ist_abgesichert():
    # Erst die Absicherung (laeuft unter jeder Rolle), dann der Aufruf (nur Eigentuemer).
    (p,) = server._q("select prosecdef, provolatile, proconfig from pg_proc "
                     "where proname = 'video_uebergaben_fuer_marketing' "
                     "and pronamespace = 'sales_test'::regnamespace")
    assert p["prosecdef"] is True and p["provolatile"] == "s"
    assert any(c.startswith("search_path=") for c in p["proconfig"])
    (r,) = server._q("select has_function_privilege('sales_app', "
                     "'sales_test.video_uebergaben_fuer_marketing(text)', 'execute') as darf")
    assert r["darf"] is False
    assert vorbereiten(firma="beispielfirma", hook="h" * 900).satz is None
    (z,) = _fuer_marketing("beispielfirma")
    assert len(z["hook"]) == 300
