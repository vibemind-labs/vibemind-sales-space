"""Uebernahme-Takt (25.12.2026): offene Marketing-Auftraege fuer Beitragskanaele
werden ohne Chat-Agent zu wartenden Entwuerfen.

Ohne Datenbank: `q` ist ein Verteiler nach SQL-Teilstrings (wie
test_versandauftrag.py). Wo es um die Schutzkanten geht, laufen die ECHTEN
Werkzeuge kanal_post_entwurf und post_entwurf_erstellen gegen diesen
Verteiler: so ist bewiesen, welches SQL der Takt ueberhaupt absetzen kann.

Was hier festgehalten ist:
  * aus, solange KANAL_UEBERNAHME nicht genau "an" ist;
  * nur Beitraege aufs eigene Profil - nie ein Auftrag an einen Menschen;
  * es entsteht nur ein Entwurf 'pending', nichts wird freigegeben, gesendet
    oder an einem bestehenden Entwurf geaendert;
  * Absagen stehen am Auftrag, kein neuer Versuch je Minute;
  * hoechstens 5 Auftraege je Takt;
  * im Log weder Text noch Empfaenger noch Datei.
"""
import inspect
import json
import logging
import os
import re
from datetime import datetime, timezone

import psycopg
import pytest

os.environ["SALES_DB_SCHEMA"] = "sales_test"
os.environ.setdefault("SALES_DB_URL", "postgresql://x:y@127.0.0.1:1/x")

import kanal_uebernahme as ku  # noqa: E402
import lead_fluss  # noqa: E402
import server  # noqa: E402

SAMMEL = "11111111-2222-3333-4444-555555555555"
FIRMA = "testfirma"


def verteiler(antworten):
    aufrufe = []

    def q(sql, params=()):
        aufrufe.append((sql, params))
        for teil, wert in antworten:
            if teil in sql:
                return wert() if callable(wert) else wert
        return []
    q.aufrufe = aufrufe
    return q


def auftrag(nr=1, **felder):
    return {"id": f"0000000{nr}-aaaa-bbbb-cccc-000000000000", "kanal": "bluesky_post",
            "empfaenger": "", "betreff": f"Herbstthema {nr}", "nachricht": f"Geheimer Beitragstext {nr}",
            "medien_datei": "", "kampagne": "Herbst",
            "quelle": f"marketing-oberflaeche:{FIRMA}:reel:0000000{nr}-0000-0000-0000-000000000000",
            "seit": "2026-12-24", **felder}


def echte_db(offene, verbunden=("bluesky", "mastodon", "devto", "youtube"), erledigt=True, meta=()):
    """Antworten fuer den echten Weg durch kanal_post_entwurf/post_entwurf_erstellen. `meta`: Zeilen von
    medien_meta (dateiname, bot_darf_senden, herkunft)."""
    status = [{"kanal": k, "verbunden": True, "geprueft_am": None, "letzter_fehler": None} for k in verbunden]
    return verteiler([
        ("versandauftraege_offen", offene),
        # Anlegen mit Buchung in einer Anweisung (Behebungsrunde 3): leer, wenn der Auftrag nicht mehr offen war.
        ("with buchung", [{"id": "d-neu", "status": "pending"}] if erledigt else []),
        ("versandauftrag_erledigen", [{"ok": erledigt}]),
        ("from kanal_status", status),
        ("from medien_meta", list(meta)),
        ("from drafts", []),                      # kein Doppel-Thema
        ("from leads where id", [{"id": SAMMEL}]),
        ("insert into drafts", [{"id": "d-neu", "status": "pending"}]),
    ])


@pytest.fixture(autouse=True)
def umgebung(monkeypatch):
    monkeypatch.setenv(ku.SCHALTER, "an")
    monkeypatch.setenv("MARKETING_MANDANT", FIRMA)
    monkeypatch.setattr(ku, "_NICHT_NOCHMAL", set())
    monkeypatch.setattr(server, "LINKEDIN_POST_LEAD_ID", SAMMEL)


def _takt(monkeypatch, q):
    monkeypatch.setattr(server, "_q", q)
    return ku.takt(q)


def _bleibt_offen(q, zaehler):
    """Runde 2/B: der Takt fasst den Auftrag nicht an - nichts gezaehlt, nichts gebucht, kein Entwurf."""
    assert sum(zaehler.values()) == 0, zaehler
    assert _erledigt(q) == []
    assert all("insert into drafts" not in sql and "with buchung" not in sql for sql, _ in q.aufrufe)


def _erledigt(q):
    """Buchungen als (auftrag, status, draft_id, grund) - auch die Buchung in der Anlege-Anweisung."""
    return [(p[0], "angenommen", p[1], "") if "with buchung" in sql else p
            for sql, p in q.aufrufe if "versandauftrag_erledigen" in sql]


class NachgebauteDB:
    """Haelt drafts und Buchungen wie die Datenbank (Vorlage: Probe des Pruefers). Die Doppel-Thema-Abfrage wird wie
    in Postgres ausgewertet (lower(btrim(thema)) = lower(%s)); die Anlege-Anweisung mit Buchung ist atomar: wirft die
    Buchung, entsteht kein Entwurf; war der Auftrag nicht mehr offen, auch nicht."""

    def __init__(self, offene, buchung_wirft=False):
        self.offene = offene
        self.drafts = []
        self.erledigt = []
        self.buchung_wirft = buchung_wirft
        self.vor_dem_anlegen = None
        self.aufrufe = []

    def _offen(self, aid):
        return not any(e[0] == aid for e in self.erledigt)

    def _entwurf(self, did, kanal, betreff, thema):
        self.drafts.append({"id": did, "channel": kanal, "subject": betreff, "thema": thema, "status": "pending"})
        return [{"id": did, "status": "pending"}]

    def __call__(self, sql, params=()):
        self.aufrufe.append((sql, params))
        if "versandauftraege_offen" in sql:
            # Wie Postgres: die Marketing-Funktion kappt INNEN (aelteste zuerst, hoechstens 100), der Filter des Takts
            # (lead_fluss.beitragsauftraege_offen) wirkt erst danach.
            zeilen = [a for a in self.offene if self._offen(a["id"])][: min(params[0], 100)]
            if "split_part" in sql:
                _limit, kanaele, firma = params
                zeilen = [a for a in zeilen if a["kanal"] in kanaele
                          and (a["empfaenger"] or "").strip().lower() in ("", "eigenes-profil")
                          and (a.get("quelle") or "").split(":")[0] in ("marketing-oberflaeche", "verteiler")
                          and ((a.get("quelle") or "").split(":") + ["", "", "", ""])[1] == firma
                          and all(((a.get("quelle") or "").split(":") + ["", "", "", ""])[2:4])]
            return zeilen
        if "with buchung" in sql:
            aid, did, did2, lead, kanal, betreff, text, media, thema = params
            assert did == did2
            if self.buchung_wirft:
                raise psycopg.OperationalError("weg")
            if not self._offen(aid):
                return []
            self.erledigt.append((aid, "angenommen", did, ""))
            return self._entwurf(did, kanal, betreff, thema)
        if "versandauftrag_erledigen" in sql:
            if not self._offen(params[0]):
                return [{"ok": False}]
            self.erledigt.append(params)
            return [{"ok": True}]
        if "from kanal_status" in sql:
            return [{"kanal": "bluesky", "verbunden": True, "geprueft_am": None, "letzter_fehler": None}]
        if "from medien_meta" in sql:
            return []
        if "from drafts where channel = %s" in sql:
            kanal, thema = params
            treffer = [d for d in self.drafts if d["channel"] == kanal and d["status"] != "rejected"
                       and (d["thema"] or "").strip().lower() == thema.lower()]
            if self.vor_dem_anlegen:
                schritt, self.vor_dem_anlegen = self.vor_dem_anlegen, None
                schritt()
            return [{"status": d["status"], "created_at": datetime(2026, 12, 1, tzinfo=timezone.utc)}
                    for d in treffer[:1]]
        if "from drafts where channel = 'linkedin'" in sql:
            (betreff,) = params
            return [{"status": d["status"], "created_at": datetime(2026, 12, 1, tzinfo=timezone.utc)}
                    for d in self.drafts if d["channel"] == "linkedin" and d["status"] != "rejected"
                    and d["subject"].lower() == betreff.lower()][:1]
        if "from leads where id" in sql:
            return [{"id": SAMMEL}]
        if "insert into drafts" in sql:
            lead, kanal, betreff, text, media, thema = params
            return self._entwurf(f"d{len(self.drafts) + 1}", kanal, betreff, thema)
        return []


# --- Schalter ----------------------------------------------------------------

@pytest.mark.parametrize("wert", [None, "", "aus", "ja", "true", "1", "an-ab"])
def test_ohne_an_fasst_der_takt_nichts_an(monkeypatch, wert):
    if wert is None:
        monkeypatch.delenv(ku.SCHALTER)
    else:
        monkeypatch.setenv(ku.SCHALTER, wert)
    q = echte_db([auftrag()])
    assert _takt(monkeypatch, q) == {"angelegt": 0, "abgesagt": 0, "offen": 0, "fehler": 0, "vergeben": 0}
    assert q.aufrufe == []


def test_an_wird_je_takt_neu_gelesen(monkeypatch):
    q = echte_db([auftrag()])
    monkeypatch.setenv(ku.SCHALTER, " AN ")
    assert _takt(monkeypatch, q)["angelegt"] == 1
    monkeypatch.setenv(ku.SCHALTER, "aus")
    vorher = len(q.aufrufe)
    _takt(monkeypatch, q)
    assert len(q.aufrufe) == vorher


# --- Nur Beitraege aufs eigene Profil ------------------------------------------

@pytest.mark.parametrize("fremd", [
    {"kanal": "email", "empfaenger": "jemand@beispiel.test"},
    {"kanal": "whatsapp", "empfaenger": "+49 000 0000000"},
    {"kanal": "telegram", "empfaenger": "1234567"},
    {"kanal": "linkedin", "empfaenger": "jemand@beispiel.test"},
    {"kanal": "linkedin", "empfaenger": ""},
    {"kanal": "email", "empfaenger": ""},
    # Ein Beitragskanal mit Empfaenger ist kein Beitrag aufs eigene Profil.
    {"kanal": "bluesky_post", "empfaenger": "jemand@beispiel.test"},
    {"kanal": "linkedin_post", "empfaenger": "+49 000 0000000"},
    # Unbekannter Auftragskanal: bleibt beim Chat und beim Menschen.
    {"kanal": "tiktok_post", "empfaenger": ""},
])
def test_auftraege_an_menschen_nimmt_der_takt_nie(monkeypatch, fremd):
    def nie(*a, **kw):
        raise AssertionError("der Takt hat einen fremden Auftrag angefasst")
    for name in ("entwurf_erstellen", "kanal_post_entwurf", "post_entwurf_erstellen",
                 "beitragsauftrag_uebernehmen"):
        monkeypatch.setattr(server, name, nie)
    monkeypatch.setattr(lead_fluss, "empfaenger_leads", nie)
    q = echte_db([auftrag(**fremd)])

    zaehler = _takt(monkeypatch, q)
    assert zaehler == {"angelegt": 0, "abgesagt": 0, "offen": 0, "fehler": 0, "vergeben": 0}
    assert _erledigt(q) == []                       # weder angenommen noch abgesagt
    assert [sql for sql, _ in q.aufrufe if "versandauftraege_offen" not in sql] == []


# --- Nur Auftraege der eigenen Firma (Behebungsrunde 1) ---------------------------

@pytest.mark.parametrize("quelle", [
    "marketing-oberflaeche:fremdefirma:reel:00000000-0000-0000-0000-000000000001",
    "verteiler:fremdefirma:folge:k-1",
    f"marketing-oberflaeche:{FIRMA}2:reel:x",          # Vorsilbe allein reicht nicht
    f"marketing-oberflaeche:{FIRMA}",                  # unvollstaendig
    f"marketing-oberflaeche:{FIRMA}:reel:",
    f"irgendwas:{FIRMA}:reel:x",
    f"{FIRMA}:reel:x",
    "broadcast_proposal:x",
    "",
    None,
])
def test_auftrag_fremder_firma_oder_ohne_firma_bleibt_offen(monkeypatch, quelle):
    def nie(*a, **kw):
        raise AssertionError("der Takt hat einen fremden Auftrag angefasst")
    for name in ("kanal_post_entwurf", "post_entwurf_erstellen", "beitragsauftrag_uebernehmen"):
        monkeypatch.setattr(server, name, nie)
    q = echte_db([auftrag(quelle=quelle)])
    assert sum(_takt(monkeypatch, q).values()) == 0      # auch kein Versuch, der an `nie` scheiterte
    assert _erledigt(q) == []
    assert all("insert" not in sql for sql, _ in q.aufrufe)


@pytest.mark.parametrize("quelle", [
    f"marketing-oberflaeche:{FIRMA}:reel:00000000-0000-0000-0000-000000000001",
    f"verteiler:{FIRMA}:folge:kennung:mit:doppelpunkt",
])
def test_auftrag_der_eigenen_firma_wird_genommen(monkeypatch, quelle):
    q = echte_db([auftrag(quelle=quelle)])
    assert _takt(monkeypatch, q)["angelegt"] == 1


@pytest.mark.parametrize("wert", [None, "", "   "])
def test_ohne_marketing_mandant_tut_der_takt_nichts(monkeypatch, wert):
    if wert is None:
        monkeypatch.delenv("MARKETING_MANDANT")
    else:
        monkeypatch.setenv("MARKETING_MANDANT", wert)
    q = echte_db([auftrag(quelle="marketing-oberflaeche::reel:x")])
    assert _takt(monkeypatch, q)["angelegt"] == 0
    assert q.aufrufe == []


def test_eigener_beitrag_auch_mit_ausdruecklichem_eigenen_profil():
    assert ku.eigener_beitrag(auftrag(empfaenger="eigenes-profil"), FIRMA)
    assert ku.eigener_beitrag(auftrag(empfaenger="  "), FIRMA)
    assert not ku.eigener_beitrag(auftrag(empfaenger="eigenes-profil-von-jemand"), FIRMA)
    assert not ku.eigener_beitrag(auftrag(), "anderefirma")
    assert not ku.eigener_beitrag(auftrag(), "")


# --- Nur erzeugte Medien (Behebungsrunde 2) -----------------------------------------

def _datei(ordner, name, inhalt=b"\x89PNG\r\n\x1a\n" + b"0" * 64):
    with open(os.path.join(ordner, name), "wb") as f:
        f.write(inhalt)


def _system(*namen):
    return [{"dateiname": n, "bot_darf_senden": True, "herkunft": "system"} for n in namen]


def test_erzeugte_datei_wird_angehaengt(monkeypatch):
    import medien
    _datei(medien.ERZEUGT_VERZEICHNIS, "bild-erzeugt.png")
    q = echte_db([auftrag(medien_datei="bild-erzeugt.png")], meta=_system("bild-erzeugt.png"))
    assert _takt(monkeypatch, q)["angelegt"] == 1
    eingefuegt = [p for sql, p in q.aufrufe if "insert into drafts" in sql]
    assert any("bild-erzeugt.png" in [str(x) for x in p] for p in eingefuegt)


# --- Herkunft statt nur Ordner (Behebungsrunde 6) -------------------------------------

REEL = "vid-0123abcd-herbst.mp4"
WERKBANK = "wb-0123abcd-video-f2.mp4"


@pytest.mark.parametrize("herkunft", ["chat", "hochgeladen"])
@pytest.mark.parametrize("name", ["bild-erzeugt.png", REEL])
def test_gebuchte_herkunft_chat_oder_hochgeladen_bleibt_offen(monkeypatch, herkunft, name):
    """Aus dem Chat uebernommene Dateien liegen AUCH im Ordner der erzeugten Medien (inbox._anhang_sichern,
    medien_aus_chat_uebernehmen). Die gebuchte Herkunft entscheidet vor dem Namen."""
    import medien
    _datei(medien.ERZEUGT_VERZEICHNIS, name)
    meta = [{"dateiname": name, "bot_darf_senden": True, "herkunft": herkunft}]
    q = echte_db([auftrag(kanal="linkedin_post", medien_datei=name)], meta=meta)
    _bleibt_offen(q, _takt(monkeypatch, q))


def test_ohne_gebuchte_herkunft_und_ohne_muster_bleibt_offen(monkeypatch):
    """Fail-closed: das Buchen der Herkunft kann scheitern, waehrend die Datei liegen bleibt (inbox.py)."""
    import medien
    _datei(medien.ERZEUGT_VERZEICHNIS, "chat-0123456789ab.png")
    q = echte_db([auftrag(medien_datei="chat-0123456789ab.png")])
    _bleibt_offen(q, _takt(monkeypatch, q))


@pytest.mark.parametrize("name", [REEL, WERKBANK])
def test_bekanntes_muster_ohne_gebuchte_herkunft_wird_angehaengt(monkeypatch, name):
    import medien
    _datei(medien.ERZEUGT_VERZEICHNIS, name, b"\x00\x00\x00\x18ftypmp42" + b"0" * 64)
    q = echte_db([auftrag(kanal="linkedin_post", medien_datei=name)])
    zaehler = _takt(monkeypatch, q)
    assert zaehler["angelegt"] == 1, _erledigt(q)


@pytest.mark.parametrize("name, herkunft, erwartet", [
    ("bild-erzeugt.png", "system", True),
    ("bild-erzeugt.png", None, False),                 # unbekannte Herkunft, kein Muster
    ("bild-erzeugt.png", "chat", False),
    ("bild-erzeugt.png", "hochgeladen", False),
    ("bild-erzeugt.png", "irgendwas", False),
    (REEL, None, True), (WERKBANK, None, True),
    (REEL, "chat", False), (WERKBANK, "hochgeladen", False),
    ("vid-0123abcd-herbst.jpg", None, False),         # Vorschaubild, kein Anhang
    ("wb-0123abcd-s01-f1.mp4", None, False),          # Clip, kein fertiges Video
    ("VID-0123ABCD-HERBST.MP4", None, False),         # nicht reserviert (Hochladen erlaubt den Namen)
    ("ki-0123abcd-1-1.jpg", None, False),             # nicht reserviert, s. Bericht
    ("nl-0123abcd-herbst.jpg", None, False),          # Bild-Arbeiter Marketing: Sales kennt das Muster nicht
])
def test_nur_erzeugt_mit_herkunft(name, herkunft, erwartet):
    import medien
    _datei(medien.ERZEUGT_VERZEICHNIS, name)
    assert medien.nur_erzeugt(name, herkunft) is erwartet


def test_erlaubte_muster_sind_reservierte_namen():
    """Ein Name nach Muster darf nur gelten, wenn ihn niemand hochladen oder aus dem Chat uebernehmen kann."""
    import medien
    for name in (REEL, WERKBANK):
        assert medien.erzeugtes_stueck(name)
        assert medien.pruefe_neuen_namen(name)[0] is None


@pytest.mark.parametrize("lage", ["mensch", "beide", "liste"])
def test_datei_aus_dem_menschen_ordner_bleibt_offen_grund_ohne_namen(monkeypatch, lage):
    import medien
    if lage in ("mensch", "beide", "liste"):
        _datei(medien.MEDIA_VERZEICHNIS, "privat-foto.png")
    if lage == "beide":
        _datei(medien.ERZEUGT_VERZEICHNIS, "privat-foto.png")    # gleicher Name: der Mensch gewinnt (medien.pfad)
    _datei(medien.ERZEUGT_VERZEICHNIS, "bild-erzeugt.png")
    datei = "bild-erzeugt.png, privat-foto.png" if lage == "liste" else "privat-foto.png"
    q = echte_db([auftrag(medien_datei=datei)], meta=_system("bild-erzeugt.png", "privat-foto.png"))
    _bleibt_offen(q, _takt(monkeypatch, q))
    grund = server.NUR_ERZEUGTE_MEDIEN
    assert "privat-foto" not in grund and os.sep not in grund and "/" not in grund


@pytest.mark.parametrize("lage", ["mensch", "unbekanntes-muster"])
def test_unpassende_datei_bleibt_offen_und_der_naechste_wird_genommen(monkeypatch, caplog, lage):
    """Runde 2/B: kein Absagen mehr - der Auftrag bleibt offen fuer das Chat-Werkzeug, der naechste dahinter wird im
    selben Takt genommen, der zweite Takt loggt den uebersprungenen nicht noch einmal."""
    import medien
    name = "privat-foto.png" if lage == "mensch" else "nl-0123abcd-herbst.jpg"
    _datei(medien.MEDIA_VERZEICHNIS if lage == "mensch" else medien.ERZEUGT_VERZEICHNIS, name)
    erster, zweiter = auftrag(1, medien_datei=name), auftrag(2)
    q = echte_db([erster, zweiter])
    caplog.set_level(logging.INFO, logger="auftrag-bote")
    assert _takt(monkeypatch, q) == {"angelegt": 1, "abgesagt": 0, "offen": 0, "fehler": 0, "vergeben": 0}
    buchungen = _erledigt(q)
    assert [b[0] for b in buchungen] == [zweiter["id"]]           # am ersten nichts gebucht
    assert all(erster["id"] not in [str(x) for x in p] for _, p in q.aufrufe)
    uebersprungen = [r for r in caplog.records if "bleibt offen fuer den Chat" in r.getMessage()]
    assert len(uebersprungen) == 1 and erster["id"][:8] in uebersprungen[0].getMessage()
    assert name not in caplog.text and erster["nachricht"] not in caplog.text
    caplog.clear()
    vorher = len(q.aufrufe)
    _takt(monkeypatch, q)
    assert "bleibt offen fuer den Chat" not in caplog.text
    assert all(erster["id"] not in [str(x) for x in p] for _, p in q.aufrufe[vorher:])


def test_uebersprungene_zaehlen_nicht_gegen_die_grenze(monkeypatch):
    import medien
    _datei(medien.MEDIA_VERZEICHNIS, "privat-foto.png")
    offene = ([auftrag(nr, medien_datei="privat-foto.png") for nr in range(1, 8)]
              + [auftrag(nr) for nr in range(8, 15)])
    q = echte_db(offene)
    assert _takt(monkeypatch, q)["angelegt"] == ku.HOECHSTENS_JE_TAKT
    assert len(_erledigt(q)) == ku.HOECHSTENS_JE_TAKT
    assert {b[0] for b in _erledigt(q)} <= {a["id"] for a in offene[7:]}


def test_medienpruefung_laeuft_vor_jeder_buchung_und_schreibt_nichts(monkeypatch):
    import medien
    _datei(medien.MEDIA_VERZEICHNIS, "privat-foto.png")
    q = echte_db([])
    monkeypatch.setattr(server, "_q", q)
    out = server.beitragsauftrag_uebernehmen(auftrag(medien_datei="privat-foto.png"), vom_takt=True)
    assert out == {"uebersprungen": True, "grund": server.NUR_ERZEUGTE_MEDIEN}
    assert all(sql.lstrip().lower().startswith("select") for sql, _ in q.aufrufe), q.aufrufe


def test_chat_werkzeug_haengt_menschen_medien_weiter_an(monkeypatch):
    """Nur der Takt ist auf erzeugte Medien beschraenkt; das Werkzeug bleibt, wie es ist."""
    import medien
    _datei(medien.MEDIA_VERZEICHNIS, "privat-foto.png")
    a = auftrag(medien_datei="privat-foto.png")
    q = echte_db([a])
    monkeypatch.setattr(server, "_q", q)
    out = json.loads(server.versandauftrag_uebernehmen(a["id"]))
    assert out["status"] == "pending"


@pytest.mark.parametrize("name, erwartet", [
    ("bild-erzeugt.png", True), ("fehlt.png", False), ("privat-foto.png", False),
    ("../bild-erzeugt.png", False), ("", False), (".versteckt.png", False),
])
def test_nur_erzeugt(name, erwartet):
    import medien
    _datei(medien.ERZEUGT_VERZEICHNIS, "bild-erzeugt.png")
    _datei(medien.MEDIA_VERZEICHNIS, "privat-foto.png")
    _datei(medien.ERZEUGT_VERZEICHNIS, "privat-foto.png")
    assert medien.nur_erzeugt(name, "system") is erwartet


# --- Namen erzeugter Stuecke nicht von aussen (Behebungsrunde 8) ------------------------

@pytest.mark.parametrize("name", ["vid-0123abcd.mp4", "VID-0123ABCD.MP4", "Vid-0123abcd.mp4",
                                  "ms-0123abcd-1.jpg",
                                  # Runde 2/A: trifft ein Muster nur locker -> Vorsatz statt Ablehnung
                                  "GS-0123456789AB.JPG", "MS-0123ABCD-1-12.JPG", "VID-0123ABCD-HERBST.JPG",
                                  "VID-0123ABCD-HERBST.MP4", "VID-20251224-WA0001.mp4"])
def test_ablegen_vergibt_nie_einen_reservierten_namen(name):
    """Auch nicht ueber das Zaehler-Suffix (ms-...-1 -> ms-...-1-10 waere ein Bildstueck) und in keiner
    Schreibweise (Behebungsrunde 9)."""
    import medien
    vergeben = [medien.ablegen(name, b"x", medien.ERZEUGT_VERZEICHNIS) for _ in range(11)]
    assert len({v.casefold() for v in vergeben}) == 11
    for basis in vergeben:
        assert not medien.reservierter_name(basis), basis
        assert not medien.erzeugtes_stueck_locker(basis) and not medien.nur_erzeugt(basis), basis
        assert basis in os.listdir(medien.ERZEUGT_VERZEICHNIS)


@pytest.mark.parametrize("name", ["terminkarte-x.pdf", "TERMINKARTE-x.pdf", "muster-v-f1-r2.pdf",
                                  "gs-0123456789ab.jpg", "vid-0123abcd-herbst.mp4", "wb-0123abcd-video-f2.mp4",
                                  "Wb-0123abcd-Video-F2.mp4", "ms-0123abcd-1-12.jpg", "vid-0123abcd-x.mp4",
                                  "vid-0123abcd-herbst.jpg", "Angebot-AN-2026-0001.pdf"])
def test_ablegen_waescht_keinen_geschuetzten_namen(name):
    """Kein Vorsatz fuer interne oder verborgene Namen - sonst fiele ihre Schutzpruefung weg (Behebungsrunde 9)."""
    import medien
    assert medien.geschuetzter_name(name)
    with pytest.raises(medien.ReservierterName):
        medien.ablegen(name, b"x", medien.ERZEUGT_VERZEICHNIS)
    assert _erzeugt_leer()


@pytest.mark.parametrize("name", ["terminkarte-x.pdf", "muster-v-f1-r2.pdf"])
def test_selbst_chat_anhang_mit_internem_namen_wird_abgelehnt(monkeypatch, name):
    import inbox
    import medien
    monkeypatch.setattr(inbox, "ERZEUGT_VERZEICHNIS", medien.ERZEUGT_VERZEICHNIS)
    monkeypatch.setattr(inbox, "_anhang_bytes", lambda daten, mid: (
        b"%PDF-1.4 x", {"filename": name, "mimetype": "application/pdf"}))
    monkeypatch.setattr(server, "medien_meta_setzen", lambda *a, **kw: None)
    basis, grund = inbox._anhang_sichern({"type": "document"}, "m-1")
    assert basis is None and "reserviert" in grund
    assert _erzeugt_leer()


@pytest.mark.parametrize("name", ["VID-0123ABCD-HERBST.MP4", "Vid-0123abcd-herbst.mp4", "wb-0123abcd-VIDEO-f2.mp4"])
def test_takt_nimmt_andere_schreibweise_nicht_als_erzeugt(monkeypatch, name):
    import medien
    _datei(medien.ERZEUGT_VERZEICHNIS, name)
    assert not medien.nur_erzeugt(name)
    q = echte_db([auftrag(kanal="linkedin_post", medien_datei=name)])
    _bleibt_offen(q, _takt(monkeypatch, q))


def test_nur_erzeugt_verlangt_genau_den_namen_der_verzeichnisliste(monkeypatch):
    """Auf einem Dateisystem ohne Gross/Klein findet isfile auch BILD.PNG; angenommen wird nur der Name, der genau so
    im Ordner steht - und die Herkunft wird in jeder Schreibweise nachgeschlagen."""
    import medien
    _datei(medien.ERZEUGT_VERZEICHNIS, "bild.png")
    assert medien.nur_erzeugt("bild.png", "system")
    assert not medien.nur_erzeugt("BILD.PNG", "system")
    meta = [{"dateiname": "bild.png", "bot_darf_senden": True, "herkunft": "system"},
            {"dateiname": "Bild.png", "bot_darf_senden": True, "herkunft": "chat"}]
    q = echte_db([auftrag(medien_datei="bild.png")], meta=meta)
    _bleibt_offen(q, _takt(monkeypatch, q))


def test_menschen_ordner_in_anderer_schreibweise_schlaegt_den_takt(monkeypatch):
    import medien
    _datei(medien.ERZEUGT_VERZEICHNIS, REEL)
    _datei(medien.MEDIA_VERZEICHNIS, REEL.upper())
    assert not medien.nur_erzeugt(REEL)


def test_unlesbarer_menschen_ordner_fuehrt_zur_ablehnung(monkeypatch):
    """Fail-closed (Behebungsrunde 10): wirft os.listdir, gilt die Datei nicht als erzeugt."""
    import medien
    _datei(medien.ERZEUGT_VERZEICHNIS, REEL)
    assert medien.nur_erzeugt(REEL)
    echt = os.listdir

    def wirft(ordner):
        if os.path.normcase(os.path.abspath(ordner)) == os.path.normcase(os.path.abspath(medien.wurzel())):
            raise PermissionError("unlesbar")
        return echt(ordner)
    monkeypatch.setattr(medien.os, "listdir", wirft)
    assert not medien.nur_erzeugt(REEL)


@pytest.mark.parametrize("name", ["gs-0123456789ab.jpg", "ms-0123abcd-1-12.jpg", "vid-0123abcd-herbst.jpg",
                                  "vid-0123abcd-x.mp4"])
def test_chat_uebernahme_weist_system_muster_in_genauer_schreibweise_ab(monkeypatch, name):
    import medien
    _chat_eingang(monkeypatch, name)
    monkeypatch.setattr(server, "medien_meta_setzen", lambda *a, **kw: None)
    out = json.loads(inspect.unwrap(server.medien_aus_chat_uebernehmen)("/chat-eingang/" + name))
    assert "reservierter Name" in out["fehler"]
    assert _erzeugt_leer()


MESSENGER_VIDEO = "VID-20251224-WA0001.mp4"


def test_messenger_video_ueber_das_werkzeug_bekommt_den_vorsatz(monkeypatch):
    """Runde 2/A: der uebliche Name eines Messenger-Videos trifft das Reel-Muster nur ohne Gross/Klein. Er wird
    angenommen und umbenannt, nicht abgelehnt."""
    import medien
    gebucht = []
    _chat_eingang(monkeypatch, MESSENGER_VIDEO)
    monkeypatch.setattr(server, "medien_meta_setzen", lambda basis, **kw: gebucht.append(basis))
    out = json.loads(inspect.unwrap(server.medien_aus_chat_uebernehmen)("/chat-eingang/" + MESSENGER_VIDEO))
    assert out["medien_datei"] == "datei-" + MESSENGER_VIDEO and gebucht == [out["medien_datei"]]
    assert out["medien_datei"] in os.listdir(medien.ERZEUGT_VERZEICHNIS)
    assert not medien.nur_erzeugt(out["medien_datei"]) and not medien.nur_erzeugt(out["medien_datei"], "chat")


def test_messenger_video_im_selbst_chat_bekommt_den_vorsatz(monkeypatch):
    import inbox
    import medien
    monkeypatch.setattr(inbox, "ERZEUGT_VERZEICHNIS", medien.ERZEUGT_VERZEICHNIS)
    monkeypatch.setattr(inbox, "_anhang_bytes", lambda daten, mid: (
        b"\x00\x00\x00\x18ftypmp42", {"filename": MESSENGER_VIDEO, "mimetype": "video/mp4"}))
    monkeypatch.setattr(server, "medien_meta_setzen", lambda *a, **kw: None)
    basis, grund = inbox._anhang_sichern({"type": "video"}, "m-1")
    assert grund is None and basis == "datei-" + MESSENGER_VIDEO
    assert not medien.nur_erzeugt(basis)


_ALLE_MUSTER = ["ENTWURF_MUSTER", "MAILSTUECK_MUSTER", "REEL_MUSTER", "KI_REEL_MUSTER", "WERKBANK_MUSTER",
                "WERKBANK_VIDEO_MUSTER", "WERKBANK_HF_MUSTER", "ANGEBOT_MUSTER", "INTERN_MUSTER",
                "_WERKBANK_LOCKER", "_WERKBANK_HF_LOCKER", "_ENTWURF_LOCKER", "_MAILSTUECK_LOCKER", "_REEL_LOCKER",
                "_REEL_MP4_LOCKER", "_WERKBANK_VIDEO_LOCKER", "MARKETING_BILD_MUSTER", "_MARKETING_BILD_LOCKER"]


@pytest.mark.parametrize("name", ["gs-0123456789ab.jpg", "ms-0123abcd-1-12.jpg", "vid-0123abcd-x.mp4",
                                  "VID-20251224-WA0001.mp4", "ki-0123abcd-1-1.jpg", "wb-0123abcd-s01-f1.mp4",
                                  "wb-0123abcd-video-f2.mp4", "wb-0123abcd-h01-f1.mp4", "Angebot-AN-2026-0001.pdf",
                                  "terminkarte-x.pdf", "muster-v-f1-r2.pdf", "nl-0123abcd-bild.jpg",
                                  "nl-0123abcd-bild-frei.png", "NL-0123ABCD-BILD.JPG"])
def test_vorsatz_trifft_kein_muster_genau_oder_locker(name):
    """Alle Muster sind am Anfang verankert: datei-<name> trifft keines, auch nicht locker (Runde 2/A)."""
    import medien
    neu = medien.DATEI_VORSATZ + name
    for muster in _ALLE_MUSTER:
        rx = getattr(medien, muster)
        assert not rx.match(neu) and not rx.fullmatch(neu), (muster, neu)
        assert not re.compile(rx.pattern, rx.flags | re.IGNORECASE).match(neu), (muster, neu)
    assert not medien.reservierter_name(neu)


def test_ablegen_aendert_gewoehnliche_namen_nicht():
    import medien
    assert medien.ablegen("foto.png", b"x", medien.ERZEUGT_VERZEICHNIS) == "foto.png"
    assert medien.ablegen("foto.png", b"x", medien.ERZEUGT_VERZEICHNIS) == "foto-2.png"


def _chat_eingang(monkeypatch, name):
    import medien
    monkeypatch.setattr(medien, "aus_chat_eingang_lesen", lambda datei: (name, b"\x00\x00\x00\x18ftypmp42", None))


def _herkunft_scheitert(monkeypatch):
    def kaputt(*a, **kw):
        raise psycopg.OperationalError("weg")
    monkeypatch.setattr(server, "medien_meta_setzen", kaputt)


def _erzeugt_leer():
    import medien
    return [n for n in os.listdir(medien.ERZEUGT_VERZEICHNIS) if not n.startswith(".")] == []


@pytest.mark.parametrize("vorher", [False, True])
def test_chat_uebernahme_ohne_herkunft_laesst_keine_datei_liegen(monkeypatch, vorher):
    import medien
    if vorher:                                         # Kollision: das Suffix ergaebe vid-0123abcd-2.mp4
        _datei(medien.ERZEUGT_VERZEICHNIS, "vid-0123abcd.mp4")
    davor = set(os.listdir(medien.ERZEUGT_VERZEICHNIS))
    _chat_eingang(monkeypatch, "vid-0123abcd.mp4")
    _herkunft_scheitert(monkeypatch)
    out = json.loads(inspect.unwrap(server.medien_aus_chat_uebernehmen)("/chat-eingang/vid-0123abcd.mp4"))
    assert "fehler" in out
    assert set(os.listdir(medien.ERZEUGT_VERZEICHNIS)) == davor
    assert not medien.nur_erzeugt("vid-0123abcd-2.mp4")


def test_chat_uebernahme_mit_herkunft_bucht_chat(monkeypatch):
    import medien
    gebucht = []
    _chat_eingang(monkeypatch, "vid-0123abcd.mp4")
    monkeypatch.setattr(server, "medien_meta_setzen", lambda basis, **kw: gebucht.append((basis, kw)))
    out = json.loads(inspect.unwrap(server.medien_aus_chat_uebernehmen)("/chat-eingang/vid-0123abcd.mp4"))
    assert out["medien_datei"] == "vid-0123abcd.mp4" and gebucht == [("vid-0123abcd.mp4", {"herkunft": "chat"})]
    assert not medien.nur_erzeugt(out["medien_datei"], "chat")


@pytest.mark.parametrize("vorher", [False, True])
def test_selbst_chat_anhang_ohne_herkunft_laesst_keine_datei_liegen(monkeypatch, vorher):
    import inbox
    import medien
    monkeypatch.setattr(inbox, "ERZEUGT_VERZEICHNIS", medien.ERZEUGT_VERZEICHNIS)
    if vorher:
        _datei(medien.ERZEUGT_VERZEICHNIS, "vid-0123abcd.mp4")
    davor = set(os.listdir(medien.ERZEUGT_VERZEICHNIS))
    monkeypatch.setattr(inbox, "_anhang_bytes", lambda daten, mid: (
        b"\x00\x00\x00\x18ftypmp42", {"filename": "vid-0123abcd.mp4", "mimetype": "video/mp4"}))
    _herkunft_scheitert(monkeypatch)
    basis, grund = inbox._anhang_sichern({"type": "video"}, "m-1")
    assert basis is None and "Herkunft" in grund
    assert set(os.listdir(medien.ERZEUGT_VERZEICHNIS)) == davor
    assert not medien.nur_erzeugt("vid-0123abcd-2.mp4")


# --- Nie zwei Entwuerfe aus einem Auftrag (Behebungsrunde 3) ----------------------

def _neustart(monkeypatch, db):
    monkeypatch.setattr(ku, "_NICHT_NOCHMAL", set())        # neuer Prozess
    return _takt(monkeypatch, db)


@pytest.mark.parametrize("laenge", [50, 250])
@pytest.mark.parametrize("kanal", ["bluesky_post", "linkedin_post"])
def test_neustart_nach_gescheiterter_buchung_ergibt_genau_einen_entwurf(monkeypatch, laenge, kanal):
    db = NachgebauteDB([auftrag(kanal=kanal, betreff="T" * laenge)], buchung_wirft=True)
    zaehler = _neustart(monkeypatch, db)
    assert zaehler["angelegt"] == 0 and db.drafts == [] and db.erledigt == []
    db.buchung_wirft = False
    assert _neustart(monkeypatch, db)["angelegt"] == 1
    _neustart(monkeypatch, db)
    assert len(db.drafts) == 1
    assert db.erledigt == [(auftrag()["id"], "angenommen", db.drafts[0]["id"], "")]


@pytest.mark.parametrize("laenge", [50, 250])
def test_werkzeug_und_takt_verschraenkt_ergeben_genau_einen_entwurf(monkeypatch, laenge):
    """Das Chat-Werkzeug laeuft zwischen Doppel-Pruefung und Anlegen des Takts."""
    a = auftrag(betreff="T" * laenge)
    db = NachgebauteDB([a])
    monkeypatch.setattr(server, "_q", db)
    werkzeug = []
    db.vor_dem_anlegen = lambda: werkzeug.append(json.loads(server.versandauftrag_uebernehmen(a["id"])))
    zaehler = ku.takt(db)
    assert len(db.drafts) == 1
    assert werkzeug[0]["status"] == "pending" and werkzeug[0]["auftrag_erledigt"] is True
    assert zaehler["angelegt"] == 0 and zaehler["vergeben"] == 1
    assert len(db.erledigt) == 1


def test_takt_und_werkzeug_verschraenkt_werkzeug_sagt_nicht_mehr_offen(monkeypatch):
    a = auftrag()
    db = NachgebauteDB([a])
    monkeypatch.setattr(server, "_q", db)
    db.vor_dem_anlegen = lambda: ku.takt(db)
    out = json.loads(server.versandauftrag_uebernehmen(a["id"]))
    assert len(db.drafts) == 1 and "nicht mehr offen" in out["fehler"]


@pytest.mark.parametrize("laenge", [50, 250])
def test_doppel_thema_greift_auch_ueber_200_zeichen(monkeypatch, laenge):
    """Gespeichert wird thema[:200]; verglichen wurde mit dem vollen Thema - ueber 200 Zeichen griff die Regel nie."""
    db = NachgebauteDB([auftrag(1, betreff="T" * laenge), auftrag(2, betreff="T" * laenge)])
    zaehler = _takt(monkeypatch, db)
    assert zaehler["angelegt"] == 1 and zaehler["abgesagt"] == 1
    assert len(db.drafts) == 1
    assert "schon einen" in db.erledigt[1][3]


def test_anlegen_und_buchen_ist_eine_anweisung(monkeypatch):
    db = NachgebauteDB([auftrag()])
    _takt(monkeypatch, db)
    anlegen = [sql for sql, _ in db.aufrufe if "insert into drafts" in sql]
    assert len(anlegen) == 1
    sql = anlegen[0]
    assert "with buchung as materialized" in sql and "marketing.versandauftrag_erledigen" in sql
    assert sql.index("versandauftrag_erledigen") < sql.index("insert into drafts")
    assert "where buchung.ok" in sql
    # Keine zweite Buchung danach.
    assert [s for s, _ in db.aufrufe if "versandauftrag_erledigen" in s] == [sql]


# --- Vorfilter in SQL und Fehlerklassen (Behebungsrunde 4) --------------------------

def test_offene_auftraege_werden_schon_in_sql_gefiltert(monkeypatch):
    db = NachgebauteDB([auftrag()])
    _takt(monkeypatch, db)
    sql, params = db.aufrufe[0]
    assert "from marketing.versandauftraege_offen(%s)" in sql
    assert "kanal = any(%s)" in sql and "lower(btrim(coalesce(empfaenger, ''))) in ('', 'eigenes-profil')" in sql
    assert "split_part(quelle, ':', 1) in ('marketing-oberflaeche', 'verteiler')" in sql
    assert "split_part(quelle, ':', 2) = %s" in sql
    assert params == (ku.LESEN_HOECHSTENS, sorted(lead_fluss.POST_KANAL), FIRMA)
    # Texte fremder Auftraege erreichen den Takt nicht mehr.
    assert "from marketing.versandauftraege " not in sql


def test_fremde_und_menschen_davor_verdecken_den_beitrag_nicht(monkeypatch):
    offene = [auftrag(i, kanal="email", empfaenger="x@beispiel.test") for i in range(50)]
    offene += [auftrag(100 + i, quelle="verteiler:fremdefirma:bild:k") for i in range(49)]
    offene.append(auftrag(999))
    db = NachgebauteDB(offene)
    assert _takt(monkeypatch, db)["angelegt"] == 1
    assert [e[0] for e in db.erledigt] == [auftrag(999)["id"]]


def test_grenze_der_marketing_funktion_bleibt(monkeypatch):
    """Bekannte Grenze, kein Ziel: marketing.versandauftraege_offen kappt innen bei 100 (Migration 043). Liegen 100
    aeltere offene Auftraege anderer davor, sieht der Takt den Beitrag nicht. Abhilfe braucht eine Marketing-Funktion
    mit Filter (Bericht, Behebungsrunde 4)."""
    offene = [auftrag(i, kanal="email", empfaenger="x@beispiel.test") for i in range(100)]
    offene.append(auftrag(999))
    db = NachgebauteDB(offene)
    assert _takt(monkeypatch, db)["angelegt"] == 0


@pytest.mark.parametrize("fehler", [psycopg.OperationalError("weg"), psycopg.InterfaceError("zu")])
def test_verbindungsfehler_laesst_offen_und_beendet_den_takt(monkeypatch, fehler):
    db = NachgebauteDB([auftrag(1), auftrag(2)])
    rufe = []
    echt = server.beitragsauftrag_uebernehmen

    def wirft(a, **kw):
        rufe.append(a["id"])
        raise fehler
    monkeypatch.setattr(server, "beitragsauftrag_uebernehmen", wirft)
    zaehler = _takt(monkeypatch, db)
    assert zaehler["offen"] == 1 and rufe == [auftrag(1)["id"]]      # Auftrag 2 nicht mehr versucht
    assert db.erledigt == []
    monkeypatch.setattr(server, "beitragsauftrag_uebernehmen", echt)
    assert _takt(monkeypatch, db)["angelegt"] == 2                   # naechster Takt (gleicher Prozess) versucht neu


def test_verbindungsfehler_beim_anlegen_wird_nicht_als_absage_gebucht(monkeypatch):
    """Die Werkzeuge werden ungeschuetzt gerufen: ein Ausfall kommt als Ausnahme an, nicht als Absage-Text."""
    db = NachgebauteDB([auftrag(1), auftrag(2)], buchung_wirft=True)
    zaehler = _takt(monkeypatch, db)
    assert zaehler["offen"] == 1 and zaehler["abgesagt"] == 0
    assert db.erledigt == [] and db.drafts == []
    assert sum("with buchung" in sql for sql, _ in db.aufrufe) == 1    # nach dem Ausfall Schluss
    db.buchung_wirft = False
    assert _takt(monkeypatch, db)["angelegt"] == 2


def test_andere_ausnahme_wird_einmal_mit_typname_abgesagt_und_es_geht_weiter(monkeypatch, caplog):
    db = NachgebauteDB([auftrag(1), auftrag(2)])
    echt = server.beitragsauftrag_uebernehmen

    def wirft_einmal(a, **kw):
        if a["id"] == auftrag(1)["id"]:
            raise KeyError("Geheimer Beitragstext 1")
        return echt(a, **kw)
    monkeypatch.setattr(server, "beitragsauftrag_uebernehmen", wirft_einmal)
    caplog.set_level(logging.INFO, logger="auftrag-bote")
    zaehler = _takt(monkeypatch, db)
    assert zaehler["fehler"] == 1 and zaehler["angelegt"] == 1
    absage = [e for e in db.erledigt if e[0] == auftrag(1)["id"]]
    assert len(absage) == 1 and absage[0][1] == "abgelehnt"
    assert "KeyError" in absage[0][3] and "Geheim" not in absage[0][3]
    assert "Geheim" not in caplog.text
    _takt(monkeypatch, db)
    assert len([e for e in db.erledigt if e[0] == auftrag(1)["id"]]) == 1


def test_takt_ruft_die_werkzeuge_ungeschuetzt_das_werkzeug_bleibt_geschuetzt(monkeypatch):
    """Im Takt kommt jede Datenbank-Ausnahme als Ausnahme an (Fehlerklassen); das Chat-Werkzeug antwortet wie immer
    mit der Meldung von _gesichert."""
    db = NachgebauteDB([auftrag()], buchung_wirft=True)
    monkeypatch.setattr(server, "_q", db)
    with pytest.raises(psycopg.OperationalError):
        server.beitragsauftrag_uebernehmen(auftrag(), vom_takt=True)
    out = json.loads(server.versandauftrag_uebernehmen(auftrag()["id"]))
    assert db.drafts == [] and out["grund"] == server.DB_FEHLER         # Werkzeug: wie bisher


# --- Gruende an Marketing ohne Kennung des Sammelkontakts (Behebungsrunde 5) ---------

class OhneSammel(NachgebauteDB):
    """Der Sammelkontakt ist gesetzt, fehlt aber in der Datenbank."""

    def __call__(self, sql, params=()):
        if "from leads where id" in sql:
            return []
        return super().__call__(sql, params)


@pytest.mark.parametrize("fall", ["fehlt_in_db", "nicht_gesetzt"])
@pytest.mark.parametrize("kanal", ["bluesky_post", "linkedin_post"])
def test_absage_wegen_sammelkontakt_nennt_seine_kennung_nicht(monkeypatch, fall, kanal):
    if fall == "nicht_gesetzt":
        monkeypatch.setattr(server, "LINKEDIN_POST_LEAD_ID", "")
        db = NachgebauteDB([auftrag(kanal=kanal)])
    else:
        db = OhneSammel([auftrag(kanal=kanal)])
    assert _takt(monkeypatch, db)["abgesagt"] == 1
    grund = db.erledigt[0][3]
    assert grund == server.SAMMELKONTAKT_FEHLT
    assert SAMMEL not in grund and "LINKEDIN_POST_LEAD_ID" not in grund


def test_werkzeug_nennt_den_sammelkontakt_weiter(monkeypatch):
    db = OhneSammel([auftrag()])
    monkeypatch.setattr(server, "_q", db)
    json.loads(server.versandauftrag_uebernehmen(auftrag()["id"]))
    assert SAMMEL in db.erledigt[0][3]


# --- Ergebnis ist immer ein wartender Entwurf -----------------------------------

def _nur_pending(q):
    for sql, _ in q.aufrufe:
        klein = sql.lower()
        assert "approved" not in klein and "'sent'" not in klein, sql
        assert "update drafts" not in klein and "delete" not in klein, sql
        if "insert" in klein:
            spalten = re.search(r"insert into drafts \(([^)]*)\)", klein)
            assert spalten and "status" not in spalten.group(1), sql


def test_beitragskanal_wird_entwurf_pending_und_auftrag_gebucht(monkeypatch):
    q = echte_db([auftrag(), auftrag(2, kanal="linkedin_post"), auftrag(3, kanal="devto_post")])
    zaehler = _takt(monkeypatch, q)
    assert zaehler == {"angelegt": 3, "abgesagt": 0, "offen": 0, "fehler": 0, "vergeben": 0}
    eingefuegt = [p for sql, p in q.aufrufe if "insert into drafts" in sql]
    assert len(eingefuegt) == 3
    assert [p[1] for p in _erledigt(q)] == ["angenommen"] * 3
    # Gebucht wird die Kennung, unter der der Entwurf in derselben Anweisung entsteht.
    assert all(p[1] == p[2] for sql, p in q.aufrufe if "with buchung" in sql)
    assert len({p[2] for p in _erledigt(q)}) == 3
    _nur_pending(q)


def test_kein_weg_des_takts_schreibt_approved(monkeypatch):
    """Alle Ausgaenge (angelegt, jede Absage, DB-Ausfall, Ausnahme) laufen hier
    durch; keiner setzt einen Status oder fasst einen bestehenden Entwurf an."""
    offene = [auftrag(1),
              auftrag(2, kanal="mastodon_post", nachricht="x" * 501),     # Grenze
              auftrag(3, kanal="discord_post"),                           # nicht verbunden
              auftrag(4, medien_datei="fehlt.png"),                       # Datei fehlt: bleibt offen
              auftrag(5, kanal="linkedin_post", betreff="")]              # kein Thema
    q = echte_db(offene)
    zaehler = _takt(monkeypatch, q)
    assert zaehler["angelegt"] == 1 and zaehler["abgesagt"] == 3
    _nur_pending(q)
    quelle = inspect.getsource(ku).lower()
    for verboten in ("approved", "update drafts", "'sent'", "trotzdem=true", "_freigeben", "dispatch",
                     "senden("):
        assert verboten not in quelle, verboten


def test_takt_kommt_an_freigabe_und_versand_nicht_heran(monkeypatch):
    """Selbst wenn die Werkzeuge zum Freigeben und Senden da sind: der Takt ruft sie nie."""
    def nie(*a, **kw):
        raise AssertionError("Freigabe oder Versand aus dem Takt")
    for name in ("entwurf_freigeben", "entwurf_erneut_freigeben", "entwurf_bearbeiten",
                 "entwurf_verwerfen", "entwurf_manuell_gesendet"):
        if hasattr(server, name):
            monkeypatch.setattr(server, name, nie)
    q = echte_db([auftrag(1), auftrag(2, kanal="linkedin_post"), auftrag(3, kanal="youtube_post",
                                                                         medien_datei="fehlt.mp4")])
    assert _takt(monkeypatch, q)["angelegt"] == 2
    _nur_pending(q)


# --- Absagen stehen am Auftrag, kein neuer Versuch -------------------------------

@pytest.mark.parametrize("fall, erwartet", [
    ({"kanal": "mastodon_post", "nachricht": "x" * 501}, "höchstens 500"),
    ({"kanal": "discord_post"}, "nicht verbunden"),
])
def test_absage_mit_grund_und_kein_neuer_versuch(monkeypatch, caplog, fall, erwartet):
    a = auftrag(**fall)
    q = echte_db([a], erledigt=False)               # auch wenn das Buchen scheitert
    caplog.set_level(logging.INFO, logger="auftrag-bote")
    assert _takt(monkeypatch, q)["abgesagt"] == 1
    erledigt = _erledigt(q)
    assert len(erledigt) == 1 and erledigt[0][0] == a["id"] and erledigt[0][1] == "abgelehnt"
    assert erwartet in erledigt[0][3]
    vorher = len(q.aufrufe)
    assert _takt(monkeypatch, q) == {"angelegt": 0, "abgesagt": 0, "offen": 0, "fehler": 0, "vergeben": 0}
    assert all("versandauftraege_offen" in sql for sql, _ in q.aufrufe[vorher:])
    # Im Log kein Text, kein Thema, keine Datei.
    for geheim in (a["nachricht"], a["betreff"], "fehlt.png", "x" * 50):
        assert geheim not in caplog.text


def test_unbekanntes_ziel_wird_abgesagt(monkeypatch):
    monkeypatch.setitem(lead_fluss.POST_KANAL, "tiktok_post", "tiktok")
    q = echte_db([auftrag(kanal="tiktok_post")])
    assert _takt(monkeypatch, q)["abgesagt"] == 1
    assert "Unbekannter Beitragskanal" in _erledigt(q)[0][3]


def test_ohne_sammelkontakt_wird_abgesagt(monkeypatch):
    monkeypatch.setattr(server, "LINKEDIN_POST_LEAD_ID", "")
    q = echte_db([auftrag()])
    assert _takt(monkeypatch, q)["abgesagt"] == 1
    assert _erledigt(q)[0][3] == server.SAMMELKONTAKT_FEHLT          # neutral (Behebungsrunde 5)


def test_doppel_thema_wird_abgesagt(monkeypatch):
    from datetime import datetime, timezone
    q = echte_db([auftrag()])
    q_alt = q

    def q_doppelt(sql, params=()):
        if "from drafts" in sql:
            q_alt.aufrufe.append((sql, params))
            return [{"status": "pending", "created_at": datetime(2026, 12, 1, tzinfo=timezone.utc)}]
        return q_alt(sql, params)
    q_doppelt.aufrufe = q.aufrufe
    assert _takt(monkeypatch, q_doppelt)["abgesagt"] == 1
    assert "schon einen" in _erledigt(q)[0][3]
    assert all("insert into drafts" not in sql for sql, _ in q.aufrufe)


def test_datenbankausfall_laesst_den_auftrag_offen_naechster_takt_versucht_neu(monkeypatch):
    import psycopg
    ausfall = {"an": True}

    def status():
        if ausfall["an"]:
            raise psycopg.OperationalError("weg")
        return [{"kanal": "bluesky", "verbunden": True, "geprueft_am": None, "letzter_fehler": None}]
    q = verteiler([("versandauftraege_offen", [auftrag()]),
                   ("with buchung", [{"id": "d-neu", "status": "pending"}]),
                   ("versandauftrag_erledigen", [{"ok": True}]),
                   ("from kanal_status", status),
                   ("from leads where id", [{"id": SAMMEL}]),
                   ("insert into drafts", [{"id": "d-neu", "status": "pending"}])])
    assert _takt(monkeypatch, q)["offen"] == 1
    assert _erledigt(q) == []
    ausfall["an"] = False
    assert _takt(monkeypatch, q)["angelegt"] == 1
    assert _erledigt(q)[0][1] == "angenommen"


def test_ausnahme_wird_nicht_wiederholt_und_haelt_andere_nicht_auf(monkeypatch, caplog):
    rufe = []

    def wirft(a, **kw):
        rufe.append(a["id"])
        if a["id"] == auftrag(1)["id"]:
            raise RuntimeError("Geheimer Beitragstext 1")
        return {"draft_id": "d-2", "status": "pending", "kanal": a["kanal"], "auftrag_erledigt": True}
    monkeypatch.setattr(server, "beitragsauftrag_uebernehmen", wirft)
    q = verteiler([("versandauftraege_offen", [auftrag(1), auftrag(2)])])
    caplog.set_level(logging.INFO, logger="auftrag-bote")
    assert _takt(monkeypatch, q) == {"angelegt": 1, "abgesagt": 0, "offen": 0, "fehler": 1, "vergeben": 0}
    _takt(monkeypatch, q)
    assert rufe == [auftrag(1)["id"], auftrag(2)["id"]]
    assert "RuntimeError" in caplog.text and "Geheimer" not in caplog.text


# --- Im Auftrag-Boten --------------------------------------------------------------

class _LeeresBuch:
    def __init__(self):
        self.ablaufen_aufrufe = 0

    def ablaufen(self, q):
        self.ablaufen_aufrufe += 1
        return 0

    def eigene(self, q, laden, staende):
        return []


@pytest.fixture
def bote(monkeypatch):
    import auftrag_bote as ab
    buch = _LeeresBuch()
    herz = []
    monkeypatch.setattr(ab, "auftrag_buch", buch)
    monkeypatch.setattr(ab.video_uebergabe, "nachholen", lambda *a, **kw: [])
    monkeypatch.setattr(ab.fe, "herzschlag_schreiben",
                        lambda erfolg, fehler, jetzt, schluessel=None: herz.append((erfolg, fehler)))
    return ab, buch, herz


def test_der_auftrag_bote_ruft_den_takt_je_durchgang(monkeypatch, bote):
    ab, buch, herz = bote
    q = echte_db([auftrag()])
    monkeypatch.setattr(server, "_q", q)
    zaehler = ab.durchgang(q)
    # Die Zaehler des Boten bleiben, wie sie sind (test_auftrag_bote vergleicht sie genau).
    assert zaehler == {"abgelaufen": 0, "entwuerfe": 0, "abgeschlossen": 0, "erinnert": 0}
    assert [p[1] for p in _erledigt(q)] == ["angenommen"]
    assert herz == [(True, None)] and buch.ablaufen_aufrufe == 1


def test_der_auftrag_bote_ohne_schalter_fragt_keine_auftraege(monkeypatch, bote):
    ab, _buch, herz = bote
    monkeypatch.delenv(ku.SCHALTER)
    q = echte_db([auftrag()])
    monkeypatch.setattr(server, "_q", q)
    ab.durchgang(q)
    assert all("versandauftraege_offen" not in sql for sql, _ in q.aufrufe)
    assert herz == [(True, None)]


def test_ein_kaputter_takt_haelt_den_boten_nicht_auf(monkeypatch, bote, caplog):
    ab, buch, herz = bote

    def kaputt(q):
        raise RuntimeError("Geheimer Beitragstext")
    monkeypatch.setattr(ab.kanal_uebernahme, "takt", kaputt)
    caplog.set_level(logging.INFO, logger="auftrag-bote")
    ab.durchgang(verteiler([]))
    assert buch.ablaufen_aufrufe == 1
    assert herz == [(False, "Uebernahme.RuntimeError")]
    assert "Geheimer" not in caplog.text


def test_compose_gibt_den_schalter_nur_dem_auftrag_boten_mit_vorgabe_aus():
    import pathlib
    import yaml
    wurzel = pathlib.Path(__file__).resolve().parents[2]
    dienste = yaml.safe_load((wurzel / "docker-compose.yml").read_text(encoding="utf-8"))["services"]
    mit = {name for name, d in dienste.items()
           if any(str(e).startswith(ku.SCHALTER + "=") for e in (d.get("environment") or []))}
    assert mit == {"auftrag-bote"}
    assert f"{ku.SCHALTER}=${{{ku.SCHALTER}:-aus}}" in dienste["auftrag-bote"]["environment"]


# --- Hoechstens 5 je Takt --------------------------------------------------------

def test_hoechstens_fuenf_je_takt_der_rest_im_naechsten(monkeypatch):
    assert ku.HOECHSTENS_JE_TAKT == 5
    offene = [auftrag(i) for i in range(1, 9)]
    q = echte_db(offene)
    assert _takt(monkeypatch, q)["angelegt"] == 5
    assert [p[0] for p in _erledigt(q)] == [a["id"] for a in offene[:5]]
    assert _takt(monkeypatch, q)["angelegt"] == 3
    assert [p[0] for p in _erledigt(q)] == [a["id"] for a in offene]


def test_fremde_auftraege_zaehlen_nicht_zur_grenze(monkeypatch):
    offene = [auftrag(i, kanal="email", empfaenger="jemand@beispiel.test") for i in range(1, 8)]
    offene.append(auftrag(9))
    q = echte_db(offene)
    assert _takt(monkeypatch, q)["angelegt"] == 1
    lesen = [p for sql, p in q.aufrufe if "versandauftraege_offen" in sql]
    assert lesen == [(ku.LESEN_HOECHSTENS, sorted(lead_fluss.POST_KANAL), FIRMA)]


def test_log_nennt_nur_kennung_und_kanal(monkeypatch, caplog):
    a = auftrag(medien_datei="", betreff="Thema fuer niemanden")
    q = echte_db([a])
    caplog.set_level(logging.INFO, logger="auftrag-bote")
    _takt(monkeypatch, q)
    assert a["id"][:8] in caplog.text and "bluesky_post" in caplog.text
    for geheim in (a["nachricht"], a["betreff"], a["id"]):
        assert geheim not in caplog.text
    json.dumps(caplog.text)                          # nur Text, nichts Unlesbares


# --- Bilder aus Marketing (25.12.2026): nl-<Auftrag 8 hex>-bild.jpg und nl-<Auftrag 8 hex>-bild-frei.png -----------
# Form wie der Bild-Arbeiter in Marketing (api/bilder.py arbeiter_bild: f"nl-{a[:8]}-{platz}.jpg" bzw.
# f"nl-{a[:8]}-{platz}-frei.png", a = str(uuid.UUID(...)), also Kleinbuchstaben; der Bildbeitrag hat den Platz "bild").

NL_JPG = "nl-0123abcd-bild.jpg"
NL_PNG = "nl-0123abcd-bild-frei.png"
JPEG = b"\xff\xd8\xff\xe0" + b"0" * 64
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64


@pytest.mark.parametrize("name, erwartet", [
    (NL_JPG, True), (NL_PNG, True), ("nl-9f8e7d6c-bild.jpg", True),
    ("nl-0123abcd-bild.png", False),           # PNG nur freigestellt
    ("nl-0123abcd-bild-frei.jpg", False),
    ("nl-0123abcd-kopf.jpg", False),           # anderer Bildplatz (Newsletter), nicht der Bildbeitrag
    ("nl-0123abcd-bild-2.jpg", False),
    ("nl-0123ABCD-bild.jpg", False), ("NL-0123abcd-bild.jpg", False), ("nl-0123abcd-BILD.jpg", False),
    ("nl-0123abcd-bild.JPG", False), ("nl-0123abcd-bild-FREI.png", False),
    ("nl-0123abc-bild.jpg", False), ("nl-0123abcde-bild.jpg", False), ("nl-0123abcg-bild.jpg", False),
    ("nl-0123abcd-bild.jpg\n", False), ("x-nl-0123abcd-bild.jpg", False), ("nl-0123abcd-bild.jpg.png", False),
    # Gegenbeispiele: gewoehnliche Namen von Menschen-Dateien
    ("nl-sommerfest-bild.jpg", False), ("newsletter-bild-frei.png", False),
])
def test_marketing_bild_muster_ist_genau(name, erwartet):
    import medien
    assert medien.marketing_bild(name) is erwartet
    assert medien.erzeugtes_stueck(name) is erwartet


@pytest.mark.parametrize("name", [NL_JPG, NL_PNG])
def test_marketing_bild_ohne_herkunftszeile_ist_erzeugt(name):
    import medien
    _datei(medien.ERZEUGT_VERZEICHNIS, name)
    assert medien.nur_erzeugt(name)
    assert medien.nur_erzeugt(name, "system")
    for herkunft in ("chat", "hochgeladen"):
        assert not medien.nur_erzeugt(name, herkunft)


@pytest.mark.parametrize("name, inhalt", [(NL_JPG, JPEG), (NL_PNG, PNG)])
def test_takt_macht_aus_marketing_bild_einen_wartenden_entwurf(monkeypatch, name, inhalt):
    import medien
    _datei(medien.ERZEUGT_VERZEICHNIS, name, inhalt)
    q = echte_db([auftrag(kanal="bluesky_post", medien_datei=name)])
    assert _takt(monkeypatch, q) == {"angelegt": 1, "abgesagt": 0, "offen": 0, "fehler": 0, "vergeben": 0}
    (eingefuegt,) = [p for sql, p in q.aufrufe if "insert into drafts" in sql]
    assert name in [str(x) for x in eingefuegt]
    assert _erledigt(q)[0][1] == "angenommen"
    _nur_pending(q)


def test_marketing_bild_mit_herkunft_chat_bleibt_offen(monkeypatch):
    import medien
    _datei(medien.ERZEUGT_VERZEICHNIS, NL_JPG, JPEG)
    meta = [{"dateiname": NL_JPG, "bot_darf_senden": True, "herkunft": "chat"}]
    q = echte_db([auftrag(kanal="bluesky_post", medien_datei=NL_JPG)], meta=meta)
    _bleibt_offen(q, _takt(monkeypatch, q))


def test_grenze_des_kanals_gilt_auch_fuer_marketing_bilder(monkeypatch):
    """Bluesky nimmt Bilder bis 1 MB (kanaele.py); das freigestellte PNG aus Marketing darf bis 4 MB gross sein."""
    import medien
    _datei(medien.ERZEUGT_VERZEICHNIS, NL_PNG, PNG + b"0" * 1_000_000)
    q = echte_db([auftrag(kanal="bluesky_post", medien_datei=NL_PNG)])
    assert _takt(monkeypatch, q)["abgesagt"] == 1
    assert "höchstens" in _erledigt(q)[0][3]
    assert all("insert into drafts" not in sql for sql, _ in q.aufrufe)


@pytest.mark.parametrize("name", [NL_JPG, NL_PNG])
def test_marketing_bild_name_ist_reserviert(monkeypatch, name):
    """Genau: aus Chat und Hochladen abgelehnt, ablegen nimmt ihn nicht an."""
    import inbox
    import medien
    assert medien.geschuetzter_name(name) and medien.reservierter_name(name)
    assert medien.pruefe_neuen_namen(name)[0] is None
    with pytest.raises(medien.ReservierterName):
        medien.ablegen(name, b"x", medien.ERZEUGT_VERZEICHNIS)
    stamm, endung = medien.anhang_name(name)
    assert stamm + endung != name and not medien.reservierter_name(stamm + endung)
    _chat_eingang(monkeypatch, name)
    monkeypatch.setattr(server, "medien_meta_setzen", lambda *a, **kw: None)
    out = json.loads(inspect.unwrap(server.medien_aus_chat_uebernehmen)("/chat-eingang/" + name))
    assert "reservierter Name" in out["fehler"]
    monkeypatch.setattr(inbox, "ERZEUGT_VERZEICHNIS", medien.ERZEUGT_VERZEICHNIS)
    monkeypatch.setattr(inbox, "_anhang_bytes", lambda daten, mid: (
        JPEG if name.endswith(".jpg") else PNG, {"filename": name, "mimetype": "image/jpeg"}))
    basis, grund = inbox._anhang_sichern({"type": "image"}, "m-1")
    assert basis is None and "reserviert" in grund
    assert _erzeugt_leer()


@pytest.mark.parametrize("name", ["NL-0123ABCD-BILD.JPG", "Nl-0123abcd-Bild-Frei.png", "nl-0123ABCD-bild.jpg"])
def test_marketing_bild_in_anderer_schreibweise_bekommt_den_vorsatz(name):
    import medien
    assert not medien.geschuetzter_name(name) and medien.reservierter_name(name)
    vergeben = [medien.ablegen(name, b"x", medien.ERZEUGT_VERZEICHNIS) for _ in range(3)]
    assert vergeben[0] == medien.DATEI_VORSATZ + name
    for basis in vergeben:
        assert not medien.reservierter_name(basis) and not medien.nur_erzeugt(basis), basis