"""auftrag-bote (M8 Stufe A): fertige Marketing-Ergebnisse werden Kanal-Entwuerfe, Auftraege werden abgeschlossen.

Das Schema `auftrag` gibt es in keiner Test-DB: das Auftragsbuch ist hier ein Stub mit Auftraegen im Speicher.
`drafts`, `activities`, `kanal_status` und `einstellungen` sind echt in sales_test, die Entwuerfe entstehen ueber
dieselben Werkzeuge wie "Auf Kanaelen teilen" (server.kanal_post_entwurf / post_entwurf_erstellen).
"""
import json
import os
import struct
import urllib.parse
import uuid
from datetime import datetime, timedelta, timezone

import pytest

# HART, nicht setdefault (T5a): siehe test_linkedin_posts.py.
os.environ["SALES_DB_SCHEMA"] = "sales_test"
import auftrag_buch  # noqa: E402
import auftrag_bote as ab  # noqa: E402
import freigabe_eingang as fe  # noqa: E402
import kanaele  # noqa: E402
import marketing_pult  # noqa: E402
import medien  # noqa: E402
import server  # noqa: E402
from pult_http import PultFehler  # noqa: E402

T0 = datetime(2026, 11, 10, 12, 0, tzinfo=timezone.utc)
DATEI = "vid-0123abcd-drei-fehler.mp4"
FIRMA = "fin2gether"
LADEN = "testladen"


@pytest.fixture(scope="session", autouse=True)
def schema_wache():
    assert server.SCHEMA == "sales_test"


class Buch:
    """Auftragsbuch im Speicher, mit denselben Regeln wie Migration 096 fuer die Sales-Huellen."""

    UEBERGAENGE = {("erzeugt", "wartet_freigabe"), ("erzeugt", "fehler"), ("wartet_freigabe", "fertig"),
                   ("wartet_freigabe", "abgebrochen"), ("wartet_freigabe", "fehler")}
    # Migration 098 (R7/M13): fuer Videos darf Sales nur diese Uebergaenge setzen; 112: dazu erzeugt -> werkbank
    # (kein Kanal nimmt das Video, Rueckgabe an die Werkbank) und werkbank -> fertig (nur mit ergebnis.gesendet: ein
    # Entwurf ging hinaus, waehrend das Video in der Werkbank lag)
    UEBERGAENGE_VIDEO = {("erzeugt", "wartet_freigabe"), ("wartet_freigabe", "fertig"),
                         ("wartet_freigabe", "abgebrochen"), ("wartet_freigabe", "erzeugt"), ("erzeugt", "werkbank"),
                         ("werkbank", "fertig")}

    def __init__(self):
        self.auftraege: dict[str, dict] = {}
        self.jetzt = T0
        self.ablaufen_aufrufe = 0
        self.mischungen: list[tuple[str, dict]] = []
        # Marketing-API (GET /video): fertige Reels je Firma, aktuell und im Archiv
        self.reels = {FIRMA: [{"datei": DATEI, "status": "fertig", "archiviert": False},
                              {"datei": "vid-99999999-in-arbeit.mp4", "status": "in_arbeit", "archiviert": False}],
                      "andere-firma": [{"datei": "vid-77777777-fremd.mp4", "status": "fertig", "archiviert": True}]}
        self.pult_fehler = None

    def pult(self, methode, pfad, daten=None, roh=False, zeitlimit=None):
        if self.pult_fehler:
            raise self.pult_fehler
        assert methode == "GET" and pfad.startswith("/video?"), pfad
        abfrage = urllib.parse.parse_qs(pfad.split("?", 1)[1])
        archiv = abfrage["archiv"] == ["true"]
        return {"auftraege": [a for a in self.reels.get(abfrage["mandant"][0], []) if a["archiviert"] == archiv]}

    def neu(self, kanaele=("mastodon", "discord"), stand="erzeugt", **ergebnis) -> str:
        aid = str(uuid.uuid4())
        self.auftraege[aid] = {
            "id": aid, "von": "sales", "an": "marketing", "laden": LADEN, "mandant": FIRMA, "art": "reel",
            "stand": stand, "eingabe": {"thema": "Drei Fehler bei der bAV", "kanaele": list(kanaele)},
            "ergebnis": {"video": str(uuid.uuid4()), "datei": DATEI, "titel": "Drei Fehler bei der bAV",
                         "text_lang": "Drei Fehler, die fast jeder bei der bAV macht. #bAV",
                         "text_kurz": "Drei bAV-Fehler. #bAV", **ergebnis},
            "fehler": None, "erinnert_am": None,
            "verlauf": [{"stand": stand, "zeit": self.jetzt.isoformat()}]}
        return aid

    @staticmethod
    def _kopie(wert):
        return json.loads(json.dumps(wert))      # wie eine frisch gelesene jsonb-Zeile

    def ablaufen(self, q):
        self.ablaufen_aufrufe += 1
        return 0

    def eigene(self, q, laden, staende):
        return [self._kopie(a) for a in self.auftraege.values() if a["laden"] == laden and a["stand"] in staende]

    def ergebnis_mischen(self, q, aid, teil):
        a = self.auftraege[aid]
        if a["stand"] not in ("in_arbeit", "erzeugt", "wartet_freigabe", "werkbank"):
            return False
        self.mischungen.append((aid, self._kopie(teil)))
        a["ergebnis"] = {**a["ergebnis"], **self._kopie(teil)}
        return True

    def stand_setzen(self, q, aid, von, nach, fehler=None):
        a = self.auftraege[aid]
        erlaubt = self.UEBERGAENGE_VIDEO if a["art"] == "video" else self.UEBERGAENGE
        if a["stand"] != von or (von, nach) not in erlaubt:
            return False
        if (von, nach) == ("werkbank", "fertig") and a["ergebnis"].get("gesendet") is not True:
            return False
        a["stand"], a["fehler"] = nach, fehler or a["fehler"]
        a["verlauf"].append({"stand": nach, "zeit": self.jetzt.isoformat()})
        return True

    def erinnert(self, q, aid):
        self.auftraege[aid]["erinnert_am"] = self.jetzt.isoformat()
        return True


@pytest.fixture(autouse=True)
def buch(monkeypatch):
    with server.pool.connection() as conn:
        conn.execute("truncate sales_test.activities, sales_test.drafts, sales_test.personas, "
                     "sales_test.leads, sales_test.kanal_status, sales_test.medien_meta cascade")
        conn.execute("delete from sales_test.einstellungen where schluessel in (%s, %s)",
                     (ab.EINSTELLUNG_HERZSCHLAG, fe.EINSTELLUNG_HERZSCHLAG))
    sammel = str(server._q("insert into leads (name, source) values "
                           "('LINKEDIN (Eigenes Profil)', 'system') returning id")[0]["id"])
    monkeypatch.setattr(server, "LINKEDIN_POST_LEAD_ID", sammel)
    monkeypatch.setenv("LINKEDIN_POST_LEAD_ID", sammel)
    monkeypatch.setenv("MARKETING_MANDANT", FIRMA)
    monkeypatch.setenv("LADEN_PRAEFIX", LADEN)
    for kanal in ("mastodon", "discord", "youtube"):
        kanaele.status_schreiben(server._q, kanal, True, None)
    with open(os.path.join(medien.ERZEUGT_VERZEICHNIS, DATEI), "wb") as f:
        f.write(b"\x00\x00\x00\x18ftypisom" + b"0" * 20)
    b = Buch()
    monkeypatch.setattr(ab, "auftrag_buch", b)
    monkeypatch.setattr(marketing_pult, "anfrage", b.pult)
    # Nachholen der Uebergaben (video_uebergabe) hat eigene Tests; hier fasst der Bote die Tabelle nicht an.
    monkeypatch.setattr(ab.video_uebergabe, "nachholen", lambda *a, **kw: [])
    return b


def _durchgang(buch, jetzt=T0):
    buch.jetzt = jetzt
    return ab.durchgang(server._q, jetzt)


def _entwuerfe():
    return server._q("select id, channel, auftrag, media_ref, status, subject from drafts order by channel")


def _status(kanal, status, error=None):
    server._q("update drafts set status = %s, error = %s where channel = %s returning id", (status, error, kanal))


def _beleg(kanal, **payload):
    z = server._q("select id, lead_id from drafts where channel = %s", (kanal,))[0]
    server._q("insert into activities (lead_id, type, payload) values (%s, 'versand', %s) returning id",
              (z["lead_id"], json.dumps({"draft_id": str(z["id"]), "kanal": kanal, **payload})))


def test_erzeugt_legt_je_kanal_einen_entwurf_mit_auftrag_an(buch):
    aid = buch.neu(kanaele=("mastodon", "discord", "youtube", "linkedin"))
    zaehler = _durchgang(buch)
    entwuerfe = _entwuerfe()
    assert [e["channel"] for e in entwuerfe] == ["discord", "linkedin", "mastodon", "youtube"]
    assert all(str(e["auftrag"]) == aid and e["media_ref"] == DATEI and e["status"] == "pending"
               for e in entwuerfe)
    youtube = [e for e in entwuerfe if e["channel"] == "youtube"][0]
    assert youtube["subject"] == "Drei Fehler bei der bAV"          # Titel ist Pflicht: das Thema
    a = buch.auftraege[aid]
    assert a["stand"] == "wartet_freigabe"
    assert a["ergebnis"]["entwuerfe"] == {e["channel"]: str(e["id"]) for e in entwuerfe}
    assert zaehler == {"abgelaufen": 0, "entwuerfe": 4, "abgeschlossen": 0, "erinnert": 0}
    assert buch.ablaufen_aufrufe == 1


def test_zweiter_durchgang_legt_keine_doppelten_entwuerfe_an(buch):
    aid = buch.neu()
    _durchgang(buch)
    _durchgang(buch)
    assert len(_entwuerfe()) == 2
    # Neustart nach dem Anlegen, vor dem Standwechsel: der Auftrag steht noch auf erzeugt.
    buch.auftraege[aid]["stand"] = "erzeugt"
    assert _durchgang(buch)["entwuerfe"] == 0
    assert len(_entwuerfe()) == 2 and buch.auftraege[aid]["stand"] == "wartet_freigabe"
    # Neustart zwischen Anlegen und Zuordnen: der Entwurf traegt noch keinen Auftrag.
    server._q("update drafts set auftrag = null where channel = 'discord' returning id")
    buch.auftraege[aid]["stand"] = "erzeugt"
    assert _durchgang(buch)["entwuerfe"] == 0
    entwuerfe = _entwuerfe()
    assert len(entwuerfe) == 2 and all(str(e["auftrag"]) == aid for e in entwuerfe)
    assert buch.auftraege[aid]["ergebnis"]["entwuerfe"] == {e["channel"]: str(e["id"]) for e in entwuerfe}


def test_alle_gesendet_macht_fertig_mit_urls(buch):
    aid = buch.neu(kanaele=("mastodon", "youtube", "linkedin"))
    _durchgang(buch)
    for kanal in ("mastodon", "youtube", "linkedin"):
        _status(kanal, "sent")
    _beleg("mastodon", beitrag="1101", url="https://social.example/@haus/1101")
    _beleg("youtube", beitrag="abc", url="https://youtube.com/shorts/abc")
    _beleg("linkedin", beitrag="urn:li:share:7")
    zaehler = _durchgang(buch, T0 + timedelta(minutes=5))
    a = buch.auftraege[aid]
    assert a["stand"] == "fertig" and zaehler["abgeschlossen"] == 1
    assert a["ergebnis"]["beitraege"] == {"mastodon": "https://social.example/@haus/1101",
                                          "youtube": "privat", "linkedin": "https://www.linkedin.com/feed/update/urn:li:share:7"}


def test_alle_verworfen_macht_abgebrochen(buch):
    aid = buch.neu()
    _durchgang(buch)
    _status("mastodon", "rejected")
    assert _durchgang(buch)["abgeschlossen"] == 0          # discord wartet noch
    _status("discord", "rejected")
    assert _durchgang(buch)["abgeschlossen"] == 1
    a = buch.auftraege[aid]
    assert a["stand"] == "abgebrochen" and "beitraege" not in a["ergebnis"]


def test_failed_dann_rejected_schliesst_ab(buch):
    aid = buch.neu()
    _durchgang(buch)
    _status("mastodon", "sent")
    _beleg("mastodon", beitrag="1", url="https://social.example/@haus/1")
    _status("discord", "failed", "Discord: HTTP 500")
    _durchgang(buch)
    assert buch.auftraege[aid]["stand"] == "wartet_freigabe"
    _status("discord", "rejected", "Discord: HTTP 500")
    _durchgang(buch)
    a = buch.auftraege[aid]
    assert a["stand"] == "fertig"
    assert a["ergebnis"]["beitraege"] == {"mastodon": "https://social.example/@haus/1"}


def test_failed_haelt_offen_und_vermerkt_kanalfehler_einmal(buch):
    aid = buch.neu(kanaele=("mastodon", "discord", "youtube"))
    _durchgang(buch)
    _status("discord", "failed", "Discord: HTTP 500")
    _status("youtube", "failed", "in Zustellung seit 2026-11-10T12:01:00+00:00 (dispatcher 1a2b3c4d)")
    _durchgang(buch)
    _durchgang(buch)
    a = buch.auftraege[aid]
    assert a["stand"] == "wartet_freigabe"
    assert a["ergebnis"]["kanal_fehler"] == {"discord": ab.VERSAND_FEHLGESCHLAGEN}   # in Zustellung: noch kein Fehler
    assert [t for _, t in buch.mischungen if "kanal_fehler" in t] == [
        {"kanal_fehler": {"discord": ab.VERSAND_FEHLGESCHLAGEN}}]
    _status("youtube", "failed", "YouTube: Kontingent erschoepft")
    _durchgang(buch)
    assert buch.auftraege[aid]["ergebnis"]["kanal_fehler"] == {"discord": ab.VERSAND_FEHLGESCHLAGEN,
                                                               "youtube": ab.VERSAND_FEHLGESCHLAGEN}


def test_erinnerung_nach_48h_einmal(buch):
    aid = buch.neu()
    _durchgang(buch)
    assert _durchgang(buch, T0 + timedelta(hours=47))["erinnert"] == 0
    assert buch.auftraege[aid]["erinnert_am"] is None
    assert _durchgang(buch, T0 + timedelta(hours=49))["erinnert"] == 1
    assert buch.auftraege[aid]["erinnert_am"] is not None
    assert _durchgang(buch, T0 + timedelta(hours=72))["erinnert"] == 0


def test_kein_kanal_macht_fehler(buch):
    nicht_verbunden = buch.neu(kanaele=("telegram_kanal",))
    os.remove(os.path.join(medien.ERZEUGT_VERZEICHNIS, DATEI))
    ohne_datei = buch.neu(kanaele=("mastodon",))
    _durchgang(buch)
    assert _entwuerfe() == []
    a = buch.auftraege[nicht_verbunden]
    assert a["stand"] == "fehler"
    assert a["fehler"] == "Kein Kanal nahm den Entwurf an: Telegram-Kanal: Der Kanal ist nicht verbunden."
    b = buch.auftraege[ohne_datei]
    assert b["stand"] == "fehler"
    assert b["fehler"] == "Kein Kanal nahm den Entwurf an: Mastodon: Die Reel-Datei ließ sich nicht anhängen."


def test_fremdes_reel_wird_nicht_geteilt(buch, monkeypatch):
    """Wie nicht_eigenes_reel auf der Reels-Seite: nur ein Reel der Firma dieses Ladens."""
    fremd = buch.neu()
    buch.auftraege[fremd]["mandant"] = "andere-firma"
    kaputt = buch.neu(datei="../media/geheim.mp4")
    _durchgang(buch)
    assert _entwuerfe() == []
    assert buch.auftraege[fremd]["stand"] == "fehler"
    assert buch.auftraege[kaputt]["stand"] == "fehler"


@pytest.mark.parametrize("datei", ["vid-77777777-fremd.mp4",        # fertiges Reel einer anderen Firma
                                   "vid-99999999-in-arbeit.mp4",    # eigenes, aber nicht fertig
                                   "vid-55555555-unbekannt.mp4"])   # Marketing kennt die Datei nicht
def test_datei_ist_kein_fertiges_reel_der_firma(buch, datei):
    """Dieselbe Eigentumspruefung wie die Reels-Seite (reel_teilen.fertige_reels): die Datei liegt im
    Medienordner und hat die Reel-Form, gehoert laut Marketing-API aber nicht zu den fertigen Reels der Firma."""
    with open(os.path.join(medien.ERZEUGT_VERZEICHNIS, datei), "wb") as f:
        f.write(b"\x00\x00\x00\x18ftypisom" + b"0" * 20)
    aid = buch.neu(datei=datei)
    _durchgang(buch)
    assert _entwuerfe() == []
    a = buch.auftraege[aid]
    assert a["stand"] == "fehler" and a["fehler"] == "Das Reel gehört nicht zur Firma dieses Ladens."


def test_marketing_api_weg_laesst_auftrag_stehen(buch):
    """Ohne Antwort der Marketing-API ist nichts geprueft: kein Entwurf, der Auftrag bleibt `erzeugt`, der
    Herzschlag meldet den Fehler; der naechste Durchgang holt es nach."""
    aid = buch.neu()
    buch.pult_fehler = PultFehler("nicht_erreichbar", "weg")
    _durchgang(buch)
    assert _entwuerfe() == [] and buch.auftraege[aid]["stand"] == "erzeugt"
    h = fe.herzschlag_lesen(jetzt=T0, schluessel=ab.EINSTELLUNG_HERZSCHLAG)
    assert h["fehler"] == "Auftrag.PultFehler"
    buch.pult_fehler = None
    _durchgang(buch)
    assert len(_entwuerfe()) == 2 and buch.auftraege[aid]["stand"] == "wartet_freigabe"


def test_herzschlag_eigener_schluessel(buch, monkeypatch):
    buch.neu()
    _durchgang(buch)
    h = fe.herzschlag_lesen(jetzt=T0, schluessel=ab.EINSTELLUNG_HERZSCHLAG)
    assert ab.EINSTELLUNG_HERZSCHLAG == "auftrag_bote_herzschlag"
    assert h["zustand"] == "ok" and h["fehler"] is None
    assert fe.herzschlag_lesen(jetzt=T0)["zustand"] == "unbekannt"   # der Freigabe-Bote bleibt unberuehrt
    von = server._q("select geaendert_von from einstellungen where schluessel = %s",
                    (ab.EINSTELLUNG_HERZSCHLAG,))[0]["geaendert_von"]
    assert von == "auftrag-bote"
    assert fe.herzschlag_pruefzeile(jetzt=T0, schluessel=ab.EINSTELLUNG_HERZSCHLAG).startswith("ok ")

    def weg(*a, **kw):
        raise RuntimeError("Auftragsbuch weg")
    monkeypatch.setattr(buch, "eigene", weg)
    _durchgang(buch, T0 + timedelta(minutes=1))
    h = fe.herzschlag_lesen(jetzt=T0 + timedelta(minutes=1), schluessel=ab.EINSTELLUNG_HERZSCHLAG)
    assert h["fehler"] == "RuntimeError"


# --- Fix-Runde 1 ---------------------------------------------------------------------------------------------

def test_abgelehnter_kanal_wird_einmal_vermerkt(buch, caplog):
    """YouTube lehnt ab (schon ein Beitrag zum Thema), Telegram-Kanal ist nicht verbunden, Mastodon und
    Discord nehmen an: der Auftrag wartet, die zwei Kanaele stehen je einmal mit Satz in kanal_fehler."""
    anderes = "vid-11111111-altes-reel.mp4"
    with open(os.path.join(medien.ERZEUGT_VERZEICHNIS, anderes), "wb") as f:
        f.write(b"\x00\x00\x00\x18ftypisom" + b"0" * 20)
    alt = json.loads(server.kanal_post_entwurf("youtube", "Drei Fehler bei der bAV", "Frueher", titel="Frueher",
                                               medien_dateien=anderes))
    assert "draft_id" in alt
    aid = buch.neu(kanaele=("mastodon", "discord", "youtube", "telegram_kanal"))
    caplog.set_level("WARNING", logger="auftrag-bote")
    _durchgang(buch)
    a = buch.auftraege[aid]
    assert a["stand"] == "wartet_freigabe"
    assert set(a["ergebnis"]["entwuerfe"]) == {"mastodon", "discord"}
    assert a["ergebnis"]["kanal_fehler"] == {"youtube": "Zu diesem Thema gibt es dort schon einen Beitrag.",
                                             "telegram_kanal": ab.NICHT_VERBUNDEN}
    log = caplog.text
    assert "youtube" in log and "telegram_kanal" in log and "trotzdem" not in log
    # Neustart vor dem Standwechsel: kein zweiter Vermerk
    a["stand"] = "erzeugt"
    _durchgang(buch)
    assert len([t for _, t in buch.mischungen if "kanal_fehler" in t]) == 1


@pytest.mark.parametrize("grund, satz", [
    ("Zum Thema 'X' gibt es auf YouTube schon einen Beitrag (Zustand 'pending', vom 10.11.2026). Zwei Beitraege "
     "zum selben Thema fallen auf. ... ruf erneut auf mit trotzdem=True.",
     "Zu diesem Thema gibt es dort schon einen Beitrag."),
    ("Kanal Mastodon ist noch nicht verbunden – es entsteht kein Entwurf. Zugang am PC speichern: kanal-zugang "
     "speichern mastodon", ab.NICHT_VERBUNDEN),
    ("Datei 'vid-1.mp4' liegt nicht im Medienordner. medien_liste() zeigt, was verfuegbar ist.",
     "Die Reel-Datei ließ sich nicht anhängen."),
    ("Die Datei 'vid-1.mp4' ist fuer den Bot gesperrt — der Schalter ...",
     "Die Reel-Datei ist in den Medien für den Bot gesperrt."),
    ("Mastodon: der Text hat 600 Zeichen, erlaubt sind mit Medien höchstens 500",
     "Text oder Titel passen nicht in die Grenzen des Kanals."),
    ("etwas ganz anderes", ab.UNBEKANNT_ABGELEHNT),
])
def test_ablehnungen_werden_kurze_saetze(grund, satz):
    assert ab.ablehnung_satz(grund) == satz
    assert len(satz) <= 120 and "trotzdem" not in satz


def test_haengende_zustellung_nach_30_min_einmal(buch):
    aid = buch.neu()
    _durchgang(buch)
    marke = f"in Zustellung seit {(T0 + timedelta(minutes=1)).isoformat()} (dispatcher 1a2b3c4d)"
    _status("discord", "failed", marke)
    _durchgang(buch, T0 + timedelta(minutes=20))
    assert "kanal_fehler" not in buch.auftraege[aid]["ergebnis"]
    _durchgang(buch, T0 + timedelta(minutes=40))
    _durchgang(buch, T0 + timedelta(minutes=50))
    a = buch.auftraege[aid]
    assert a["stand"] == "wartet_freigabe"
    assert a["ergebnis"]["kanal_fehler"] == {"discord": ab.VERSAND_HAENGT}
    assert len([t for _, t in buch.mischungen if "kanal_fehler" in t]) == 1


def test_failed_dann_rejected_ohne_gesendet_macht_abgebrochen(buch):
    aid = buch.neu()
    _durchgang(buch)
    _status("mastodon", "rejected")
    _status("discord", "failed", "Discord: HTTP 500")
    _durchgang(buch)
    assert buch.auftraege[aid]["stand"] == "wartet_freigabe"
    _status("discord", "rejected", "Discord: HTTP 500")
    _durchgang(buch)
    assert buch.auftraege[aid]["stand"] == "abgebrochen"


def test_verwaister_gesendeter_entwurf_schliesst_den_kanal_ab(buch):
    """Ein von Hand auf der Reels-Seite angelegter, schon gesendeter Entwurf derselben Datei wird uebernommen:
    dieselbe Datei ein zweites Mal zu posten waere ein Doppel."""
    hand = json.loads(server.kanal_post_entwurf("discord", "Von Hand", "Schon draussen", medien_dateien=DATEI))
    _status("discord", "sent")
    aid = buch.neu()
    _durchgang(buch)
    discord = [e for e in _entwuerfe() if e["channel"] == "discord"]
    assert len(discord) == 1 and str(discord[0]["id"]) == str(hand["draft_id"])
    assert str(discord[0]["auftrag"]) == aid


def test_doppel_beim_zuordnen_wird_zurueckgenommen(buch, monkeypatch):
    """Ein zweiter Bote (oder ein Rennen) hat dem Auftrag fuer Discord schon einen Entwurf zugeordnet, waehrend
    dieser Durchgang seinen anlegt: der eigene verliert am eindeutigen Index und wird sofort zurueckgenommen."""
    aid = buch.neu()
    echt = ab._anlegen

    def mit_rennen(info, thema, ergebnis, datei):
        if info.name == "discord":
            server._q("insert into drafts (lead_id, channel, recipient, subject, body, thema, auftrag) "
                      "values (%s, 'discord', 'eigenes-profil', 'Post: anders', 'x', 'anders', %s) returning id",
                      (server.LINKEDIN_POST_LEAD_ID, aid))
        return echt(info, thema, ergebnis, datei)
    monkeypatch.setattr(ab, "_anlegen", mit_rennen)
    zaehler = _durchgang(buch)
    discord = server._q("select id, status, auftrag from drafts where channel = 'discord' order by created_at")
    assert [(d["status"], d["auftrag"] is not None) for d in discord] == [("pending", True), ("rejected", False)]
    assert buch.auftraege[aid]["ergebnis"]["entwuerfe"]["discord"] == str(discord[0]["id"])
    assert zaehler["entwuerfe"] == 1 and buch.auftraege[aid]["stand"] == "wartet_freigabe"


def test_fremdes_schema_wartet_ohne_durchgang(monkeypatch):
    """Stufe A: nur VibeMind-Laden. In einem anderen Schema kein Exit (sonst Neustartschleife), sondern warten."""
    monkeypatch.setattr(server, "SCHEMA", "sales_ivan")
    monkeypatch.setattr(ab.signal, "signal", lambda *a: None)
    monkeypatch.setattr(ab, "_logging_einrichten", lambda: None)
    monkeypatch.setattr(ab, "durchgang", lambda *a, **k: pytest.fail("kein Durchgang"))
    ab._STOPP.set()                       # wie SIGTERM: das Warten endet sofort
    try:
        assert ab.main() == 0
    finally:
        ab._STOPP.clear()


def test_ungewisser_versand_steht_als_unklar_nicht_als_fehlgeschlagen(buch):
    aid = buch.neu(kanaele=("discord",))
    _durchgang(buch)
    _status("discord", "failed", "UNGEWISS: Antwort verloren, der Beitrag KANN oeffentlich stehen")
    _durchgang(buch, T0 + timedelta(minutes=5))
    assert buch.auftraege[aid]["ergebnis"]["kanal_fehler"] == {"discord": auftrag_buch.VERSAND_UNGEWISS}


def test_linkedin_urn_wird_zum_link(buch):
    aid = buch.neu(kanaele=("linkedin", "mastodon"))
    _durchgang(buch)
    for kanal in ("linkedin", "mastodon"):
        _status(kanal, "sent")
    _beleg("linkedin", beitrag="urn:li:ugcPost:9")
    _beleg("mastodon", beitrag="urn:li:share:keinlinkedin", url="https://social.example/@haus/1")
    _durchgang(buch, T0 + timedelta(minutes=5))
    assert buch.auftraege[aid]["ergebnis"]["beitraege"] == {
        "linkedin": "https://www.linkedin.com/feed/update/urn:li:ugcPost:9",
        "mastodon": "https://social.example/@haus/1"}


# --- Video (Werkbank im Selbstlauf, 10.12.2026): Rohvideo -> Kanal-Entwuerfe wie beim Reel ----------------------

TITEL = "KI im Vertrieb: drei Schritte"
BESCHREIBUNG = "Wie ein kleines Team KI im Vertrieb nutzt, ohne den Kunden aus dem Blick zu verlieren."
GEHEIM = "Geheimer Wunsch des Betreibers"


def _box(typ: bytes, inhalt: bytes) -> bytes:
    return struct.pack(">I", 8 + len(inhalt)) + typ + inhalt


def _mp4(sekunden: float = 60, breite: int = 1080, hoehe: int = 1920) -> bytes:
    """Kleinstes lesbares MP4 (mvhd + tkhd, wie in test_kanal_youtube): YouTube vermisst Werkbank-Videos schon
    beim Anlegen (Fix-Runde Task 7)."""
    mvhd = _box(b"mvhd", struct.pack(">I", 0) + struct.pack(">IIII", 0, 0, 1000, int(sekunden * 1000)) + b"\x00" * 80)
    tkhd = _box(b"tkhd", struct.pack(">I", 0) + struct.pack(">IIIII", 0, 0, 1, 0, 0) + b"\x00" * 52
                + struct.pack(">II", breite << 16, hoehe << 16))
    return (_box(b"ftyp", b"isom\x00\x00\x02\x00isomiso2mp41") + _box(b"moov", mvhd + _box(b"trak", tkhd))
            + _box(b"mdat", b"\x00" * 64))


MP4 = _mp4()


@pytest.fixture(autouse=True)
def eingang_leer():
    """Vor jedem Test leere Eintraege; danach auch keine Entwuerfe und Belege mehr: sie duerfen nicht in die
    Tests des Freigabe-Boten (test_freigabe_bote) hineinragen, die alphabetisch danach laufen."""
    with server.pool.connection() as conn:
        conn.execute("truncate sales_test.freigabe_eintraege cascade")
    yield
    with server.pool.connection() as conn:
        conn.execute("truncate sales_test.freigabe_eintraege, sales_test.activities, sales_test.drafts cascade")


def _wb(aid: str, fassung: int = 1) -> str:
    return f"wb-{aid[:8]}-video-f{fassung}.mp4"


def _video_datei(name: str) -> None:
    with open(os.path.join(medien.ERZEUGT_VERZEICHNIS, name), "wb") as f:
        f.write(MP4)


def _video(buch, stand="erzeugt", fassung=1, **ergebnis) -> str:
    """Ein Video-Auftrag mit Rohvideo der Fassung `fassung`; die Datei liegt im Erzeugt-Ordner."""
    aid = str(uuid.uuid4())
    _video_datei(_wb(aid, fassung))
    buch.auftraege[aid] = {
        "id": aid, "von": "sales", "an": "marketing", "laden": LADEN, "mandant": FIRMA, "art": "video",
        "stand": stand, "eingabe": {"thema": "KI im Vertrieb", "beschreibung": GEHEIM,
                                    "minuten": 4, "zielgruppe": "Entscheider 34+, die eine Schulung suchen"},
        "ergebnis": {"datei": _wb(aid, fassung), "titel": TITEL, "beschreibung": BESCHREIBUNG, "dauer_s": 241,
                     "fassung": fassung, "ki_hinweis": True, **ergebnis},
        "fehler": None, "erinnert_am": None, "verlauf": [{"stand": stand, "zeit": buch.jetzt.isoformat()}]}
    return aid


def _zwei_ziele(monkeypatch):
    """Nur Mastodon und Discord: YouTube getrennt, kein LinkedIn."""
    kanaele.status_schreiben(server._q, "youtube", False, None)
    monkeypatch.delenv("LINKEDIN_POST_LEAD_ID")


def _video_entwuerfe(aid=None):
    if aid is None:
        return server._q("select id, channel, auftrag, media_ref, status, subject, body from drafts order by channel")
    return server._q("select id, channel, auftrag, media_ref, status, subject, body from drafts where auftrag = %s "
                     "order by channel", (aid,))


@pytest.fixture
def log_frisch(monkeypatch):
    monkeypatch.setattr(ab, "_GELOGGT", set())


@pytest.fixture
def ziele_gezaehlt(monkeypatch):
    aufrufe = []
    echt = ab.reel_teilen.ziele

    def zaehlen(*a, **kw):
        aufrufe.append((a[1:], kw))
        return echt(*a, **kw)
    monkeypatch.setattr(ab.reel_teilen, "ziele", zaehlen)
    return aufrufe


def test_video_erzeugt_legt_entwurf_je_ziel_an(buch, monkeypatch):
    _zwei_ziele(monkeypatch)
    aid = _video(buch)
    zaehler = _durchgang(buch)
    entwuerfe = _video_entwuerfe()
    assert [e["channel"] for e in entwuerfe] == ["discord", "mastodon"]
    assert all(str(e["auftrag"]) == aid and e["media_ref"] == _wb(aid) and e["status"] == "pending"
               for e in entwuerfe)
    # Text = Titel und Beschreibung des Videos (ergebnis); der Wunsch des Betreibers (eingabe) geht nie hinaus
    assert all(e["body"] == f"{TITEL}\n\n{BESCHREIBUNG}" and GEHEIM not in e["body"] for e in entwuerfe)
    a = buch.auftraege[aid]
    assert a["stand"] == "wartet_freigabe"
    assert a["ergebnis"]["entwuerfe"] == {e["channel"]: str(e["id"]) for e in entwuerfe}
    assert "kanal_fehler" not in a["ergebnis"] and "kein_kanal" not in a["ergebnis"]
    assert zaehler == {"abgelaufen": 0, "entwuerfe": 2, "abgeschlossen": 0, "erinnert": 0}


def test_video_text_ohne_beschreibung_und_titel_aus_dem_thema(buch, monkeypatch):
    _zwei_ziele(monkeypatch)
    aid = _video(buch, titel=None, beschreibung=None)
    _durchgang(buch)
    assert [e["body"] for e in _video_entwuerfe(aid)] == ["KI im Vertrieb", "KI im Vertrieb"]


def test_video_langer_text_wird_je_kanal_gekuerzt_youtube_mit_titel(buch):
    lang = "Wort " * 200                                   # 1000 Zeichen: zu lang fuer Mastodon (500)
    aid = _video(buch, beschreibung=lang.strip())
    _durchgang(buch)
    entwuerfe = {e["channel"]: e for e in _video_entwuerfe(aid)}
    assert set(entwuerfe) == {"discord", "linkedin", "mastodon", "youtube"}
    assert len(entwuerfe["mastodon"]["body"]) <= 500 and entwuerfe["mastodon"]["body"].endswith("…")
    assert entwuerfe["mastodon"]["body"].startswith(TITEL)
    assert entwuerfe["discord"]["body"] == f"{TITEL}\n\n{lang.strip()}"
    assert entwuerfe["youtube"]["subject"] == TITEL                  # Titel ist dort Pflicht


def test_video_erzeugt_kanal_fehler_einmal(buch):
    """YouTube lehnt ab (schon ein Beitrag zum Thema), die anderen nehmen an: der Auftrag wartet, YouTube steht
    einmal mit Satz in kanal_fehler - auch nach einem Neustart vor dem Standwechsel."""
    _video_datei("wb-11111111-video-f1.mp4")
    alt = json.loads(server.kanal_post_entwurf("youtube", TITEL, "Frueher", titel="Frueher",
                                               medien_dateien="wb-11111111-video-f1.mp4"))
    assert "draft_id" in alt
    aid = _video(buch)
    _durchgang(buch)
    a = buch.auftraege[aid]
    assert a["stand"] == "wartet_freigabe"
    assert set(a["ergebnis"]["entwuerfe"]) == {"mastodon", "discord", "linkedin"}
    assert a["ergebnis"]["kanal_fehler"] == {"youtube": "Zu diesem Thema gibt es dort schon einen Beitrag."}
    a["stand"] = "erzeugt"                                 # Neustart vor dem Standwechsel
    _durchgang(buch)
    assert len([t for _, t in buch.mischungen if "kanal_fehler" in t]) == 1
    assert len(_video_entwuerfe(aid)) == 3 and a["stand"] == "wartet_freigabe"


def test_video_kein_kanal_zurueck_auf_werkbank(buch, monkeypatch):
    _zwei_ziele(monkeypatch)
    aid = _video(buch, fassung=2)
    os.remove(os.path.join(medien.ERZEUGT_VERZEICHNIS, _wb(aid, 2)))        # kein Kanal kann sie anhaengen
    _durchgang(buch)
    a = buch.auftraege[aid]
    assert a["stand"] == "werkbank" and a["fehler"] is None and _entwuerfe() == []
    assert a["ergebnis"]["kein_kanal"] == ("Kein Kanal nimmt dieses Video: Mastodon: Die Video-Datei ließ sich "
                                           "nicht anhängen.; Discord: Die Video-Datei ließ sich nicht anhängen.")
    assert ab.KEIN_KANAL == "Kein Kanal nimmt dieses Video: {gruende}"
    # Marketing liest kein_kanal_fassung als JSON-Zahl (ein String blendet den Hinweis still aus)
    teil = [t for _, t in buch.mischungen if "kein_kanal" in t]
    assert len(teil) == 1 and teil[0]["kein_kanal_fassung"] == 2
    assert type(teil[0]["kein_kanal_fassung"]) is int
    assert '"kein_kanal_fassung": 2' in json.dumps(teil[0])
    assert "entwuerfe" not in a["ergebnis"]


@pytest.mark.parametrize("fassung_im_ergebnis", ["3", None])
def test_video_kein_kanal_fassung_immer_als_zahl(buch, monkeypatch, fassung_im_ergebnis):
    """Steht die Fassung als Text oder gar nicht im Ergebnis, zaehlt die Nummer der Datei - als Zahl."""
    _zwei_ziele(monkeypatch)
    aid = _video(buch, fassung=3)
    buch.auftraege[aid]["ergebnis"]["fassung"] = fassung_im_ergebnis
    os.remove(os.path.join(medien.ERZEUGT_VERZEICHNIS, _wb(aid, 3)))
    _durchgang(buch)
    wert = buch.auftraege[aid]["ergebnis"]["kein_kanal_fassung"]
    assert type(wert) is int and wert == 3


def test_video_ohne_verbundenen_kanal_zurueck(buch, monkeypatch):
    for kanal in ("mastodon", "discord", "youtube"):
        kanaele.status_schreiben(server._q, kanal, False, None)
    monkeypatch.delenv("LINKEDIN_POST_LEAD_ID")
    aid = _video(buch)
    _durchgang(buch)
    a = buch.auftraege[aid]
    assert a["stand"] == "werkbank" and _entwuerfe() == []
    assert a["ergebnis"]["kein_kanal"] == "Kein Kanal nimmt dieses Video: kein Video-Kanal verbunden"
    assert a["ergebnis"]["kein_kanal_fassung"] == 1


def test_video_kein_neuer_versuch_je_takt(buch, monkeypatch, ziele_gezaehlt):
    _zwei_ziele(monkeypatch)
    aid = _video(buch)
    os.remove(os.path.join(medien.ERZEUGT_VERZEICHNIS, _wb(aid)))
    _durchgang(buch)
    assert buch.auftraege[aid]["stand"] == "werkbank" and len(ziele_gezaehlt) == 1
    vorher = list(buch.mischungen)
    _durchgang(buch, T0 + timedelta(minutes=1))
    _durchgang(buch, T0 + timedelta(minutes=2))
    assert len(ziele_gezaehlt) == 1                         # kein neuer Versuch, solange Marketing nichts tut
    assert buch.mischungen == vorher and buch.auftraege[aid]["stand"] == "werkbank"
    assert buch.auftraege[aid]["ergebnis"]["kein_kanal"].startswith("Kein Kanal nimmt dieses Video: ")


@pytest.mark.parametrize("art", ["clip", "fremd", "hf", "reel", "leer", "pfad", "mov", "gross", "zeilenende"])
def test_video_falsche_datei_meldet_problem(buch, caplog, log_frisch, ziele_gezaehlt, art):
    """Nur das fertige Video DIESES Auftrags (wb-<eigene 8 hex>-video-f<n>.mp4): Clipnamen, ein fremder Praefix
    und alles andere bleiben in `erzeugt`, mit ergebnis.freigabe_problem und einmal im Log; kein Entwurf."""
    aid = _video(buch)
    k = aid[:8]
    datei = {"clip": f"wb-{k}-s01-f1.mp4", "fremd": "wb-99999999-video-f1.mp4", "hf": f"wb-{k}-h01-f1.mp4",
             "reel": DATEI, "leer": "", "pfad": f"../media/wb-{k}-video-f1.mp4", "mov": f"wb-{k}-video-f1.mov",
             "gross": f"WB-{k.upper()}-VIDEO-F1.MP4", "zeilenende": f"wb-{k}-video-f1.mp4\n"}[art]
    if datei and "/" not in datei and "\n" not in datei:
        _video_datei(datei)
    buch.auftraege[aid]["ergebnis"]["datei"] = datei
    _durchgang(buch)
    _durchgang(buch)
    a = buch.auftraege[aid]
    assert a["stand"] == "erzeugt" and a["fehler"] is None and a["ergebnis"]["freigabe_problem"] == "datei"
    assert _entwuerfe() == [] and ziele_gezaehlt == []
    assert [m for m in buch.mischungen if m[0] == aid] == [(aid, {"freigabe_problem": "datei"})]     # einmal
    assert len([r for r in caplog.records if aid[:8] in r.getMessage()]) == 1


def test_video_problem_verschwindet_mit_der_richtigen_datei(buch, monkeypatch, log_frisch):
    _zwei_ziele(monkeypatch)
    aid = _video(buch)
    a = buch.auftraege[aid]
    a["ergebnis"]["datei"] = f"wb-{aid[:8]}-s01-f1.mp4"
    _durchgang(buch)
    assert a["ergebnis"]["freigabe_problem"] == "datei"
    a["ergebnis"]["datei"] = _wb(aid)
    _durchgang(buch)
    assert a["stand"] == "wartet_freigabe" and not a["ergebnis"].get("freigabe_problem")
    assert len(_video_entwuerfe(aid)) == 2


def test_video_wartet_fertig_wenn_einer_gesendet(buch, monkeypatch):
    _zwei_ziele(monkeypatch)
    aid = _video(buch)
    _durchgang(buch)
    _status("mastodon", "sent")
    _beleg("mastodon", beitrag="1101", url="https://social.example/@haus/1101")
    assert _durchgang(buch)["abgeschlossen"] == 0          # discord wartet noch
    _status("discord", "rejected")
    assert _durchgang(buch)["abgeschlossen"] == 1
    a = buch.auftraege[aid]
    assert a["stand"] == "fertig" and a["ergebnis"]["gesendet"] is True
    assert a["ergebnis"]["beitraege"] == {"mastodon": "https://social.example/@haus/1101"}


def test_video_wartet_abgebrochen_wenn_alle_verworfen(buch, monkeypatch):
    _zwei_ziele(monkeypatch)
    aid = _video(buch)
    _durchgang(buch)
    _status("mastodon", "rejected")
    _status("discord", "rejected")
    assert _durchgang(buch)["abgeschlossen"] == 1
    a = buch.auftraege[aid]
    assert a["stand"] == "abgebrochen" and "gesendet" not in a["ergebnis"] and "beitraege" not in a["ergebnis"]


def test_video_wartet_setzt_gesendet(buch, monkeypatch):
    """Sobald ein Entwurf gesendet ist, steht ergebnis.gesendet = true (JSON-Wahrheitswert): Marketing sperrt dann
    Verbessern, Ganz neu und Fertig. Einmal geschrieben, nicht in jedem Takt."""
    _zwei_ziele(monkeypatch)
    aid = _video(buch)
    _durchgang(buch)
    _durchgang(buch)
    assert "gesendet" not in buch.auftraege[aid]["ergebnis"]
    _status("discord", "sent")
    for minuten in (1, 2, 3):
        _durchgang(buch, T0 + timedelta(minutes=minuten))
    a = buch.auftraege[aid]
    assert a["stand"] == "wartet_freigabe" and a["ergebnis"]["gesendet"] is True
    assert [t for _, t in buch.mischungen if "gesendet" in t] == [{"gesendet": True}]
    assert json.dumps({"gesendet": a["ergebnis"]["gesendet"]}) == '{"gesendet": true}'


def test_video_wartet_kanal_fehler_und_erinnerung(buch, monkeypatch):
    _zwei_ziele(monkeypatch)
    aid = _video(buch)
    _durchgang(buch)
    _status("discord", "failed", "Discord: HTTP 500")
    _durchgang(buch)
    assert buch.auftraege[aid]["ergebnis"]["kanal_fehler"] == {"discord": ab.VERSAND_FEHLGESCHLAGEN}
    assert _durchgang(buch, T0 + timedelta(hours=47))["erinnert"] == 0
    assert _durchgang(buch, T0 + timedelta(hours=49))["erinnert"] == 1
    assert _durchgang(buch, T0 + timedelta(hours=72))["erinnert"] == 0


def _alter_eintrag(aid: str) -> str:
    """Ein Eintrag im Freigabe-Eingang aus der Zeit vor dem Selbstlauf (direkt in die Tabelle)."""
    kennung = fe.kennung_neu()
    server._q("insert into freigabe_eintraege (kennung, herkunft, art, quelle_ref, titel) "
              "values (%s, %s, 'marketing_video', %s, 'Video: KI im Vertrieb') returning id",
              (kennung, ab.VIDEO_HERKUNFT, aid))
    return kennung


def test_video_wartet_ohne_entwuerfe_zurueck_nach_erzeugt_und_schliesst_alten_eingang(buch, monkeypatch):
    """Altbestand: ein Video wartet noch im Freigabe-Eingang, Entwuerfe gibt es keine. Es geht zurueck nach
    `erzeugt` (nicht abgebrochen), der alte Eintrag wird geschlossen, der naechste Takt legt die Entwuerfe an."""
    _zwei_ziele(monkeypatch)
    aid = _video(buch, stand="wartet_freigabe", freigabe="fg-abcdefghij")
    kennung = _alter_eintrag(aid)
    assert _durchgang(buch)["abgeschlossen"] == 0
    a = buch.auftraege[aid]
    assert a["stand"] == "erzeugt"
    z = server._q("select status, geschlossen_von, vermerk from freigabe_eintraege where kennung = %s",
                  (kennung,))[0]
    assert z["status"] == "verworfen" and z["geschlossen_von"] == "auftrag-bote" and z["vermerk"] == ab.VIDEO_ABGELOEST
    _durchgang(buch, T0 + timedelta(minutes=1))
    assert a["stand"] == "wartet_freigabe" and len(_video_entwuerfe(aid)) == 2


def test_video_werkbank_raeumt_ungesendete_ab_und_gibt_index_frei(buch, monkeypatch):
    """Marketing oeffnet eine Szene, der Auftrag steht wieder auf `werkbank`: ungesendete Entwuerfe werden
    verworfen und vom Auftrag geloest (Index auftrag+kanal frei), das Ergebnis vergisst Entwuerfe und Kanalfehler.
    Die naechste Fassung bekommt wieder je Kanal einen Entwurf - ohne UniqueViolation."""
    _zwei_ziele(monkeypatch)
    aid = _video(buch)
    _durchgang(buch)
    alt = {e["channel"]: str(e["id"]) for e in _video_entwuerfe(aid)}
    _status("discord", "failed", "Discord: HTTP 500")
    _durchgang(buch)
    _status("discord", "rejected", "Discord: HTTP 500")      # vom Betreiber verworfen, haengt noch am Auftrag
    a = buch.auftraege[aid]
    assert a["ergebnis"]["kanal_fehler"] == {"discord": ab.VERSAND_FEHLGESCHLAGEN}
    a["stand"] = "werkbank"                                  # Marketing: Szene geoeffnet
    _durchgang(buch)
    zeilen = server._q("select id, channel, status, auftrag from drafts order by channel")
    assert [(z["channel"], z["status"], z["auftrag"]) for z in zeilen] == [("discord", "rejected", None),
                                                                           ("mastodon", "rejected", None)]
    assert {z["channel"]: str(z["id"]) for z in zeilen} == alt
    assert a["ergebnis"]["entwuerfe"] is None and a["ergebnis"]["kanal_fehler"] is None
    assert a["ergebnis"]["gesendet"] is None and a["stand"] == "werkbank"
    zahl = len(buch.mischungen)
    _durchgang(buch, T0 + timedelta(minutes=1))              # nichts mehr zu tun: kein Schreiben je Takt
    assert len(buch.mischungen) == zahl
    # Marketing baut Fassung 2 und gibt sie an Sales
    _video_datei(_wb(aid, 2))
    a["stand"], a["ergebnis"]["datei"], a["ergebnis"]["fassung"] = "erzeugt", _wb(aid, 2), 2
    zaehler = _durchgang(buch, T0 + timedelta(minutes=2))
    neu = _video_entwuerfe(aid)
    assert zaehler["entwuerfe"] == 2 and [e["channel"] for e in neu] == ["discord", "mastodon"]
    assert all(e["media_ref"] == _wb(aid, 2) and e["status"] == "pending" and str(e["id"]) not in alt.values()
               for e in neu)
    assert a["stand"] == "wartet_freigabe" and a["ergebnis"]["entwuerfe"] == {e["channel"]: str(e["id"]) for e in neu}


def test_video_erzeugt_raeumt_entwuerfe_alter_fassung_ab(buch, monkeypatch):
    """Der Bote lief nicht, waehrend Marketing Fassung 2 baute und weitergab: die Entwuerfe von Fassung 1 haengen
    noch am Auftrag. Ungesendete davon werden abgeraeumt, jeder Kanal bekommt die neue Datei; alte Kanalfehler
    gelten nicht mehr."""
    _zwei_ziele(monkeypatch)
    aid = _video(buch)
    _durchgang(buch)
    _status("discord", "failed", "Discord: HTTP 500")
    _durchgang(buch)
    a = buch.auftraege[aid]
    assert a["ergebnis"]["kanal_fehler"] == {"discord": ab.VERSAND_FEHLGESCHLAGEN}
    _video_datei(_wb(aid, 2))
    a["stand"], a["ergebnis"]["datei"], a["ergebnis"]["fassung"] = "erzeugt", _wb(aid, 2), 2
    _durchgang(buch, T0 + timedelta(minutes=5))
    neu = _video_entwuerfe(aid)
    assert [(e["channel"], e["media_ref"], e["status"]) for e in neu] == [("discord", _wb(aid, 2), "pending"),
                                                                          ("mastodon", _wb(aid, 2), "pending")]
    alt = server._q("select status from drafts where auftrag is null and media_ref = %s", (_wb(aid),))
    assert [z["status"] for z in alt] == ["rejected", "rejected"]
    assert a["stand"] == "wartet_freigabe" and a["ergebnis"]["kanal_fehler"] is None


def test_video_werkbank_laesst_gesendete_und_laufende_stehen(buch, monkeypatch):
    """Gesendet, in Zustellung oder ungewiss ist nicht "ungesendet": diese Entwuerfe bleiben am Auftrag, und ein
    gesendeter setzt ergebnis.gesendet (der Takt in `wartet_freigabe` hat es vielleicht nicht mehr gesehen)."""
    aid = _video(buch)
    _durchgang(buch)
    _status("mastodon", "sent")
    _status("discord", "failed", "in Zustellung seit 2026-11-10T12:01:00+00:00 (dispatcher 1a2b3c4d)")
    _status("youtube", "failed", "UNGEWISS: Antwort verloren, der Beitrag KANN oeffentlich stehen")
    a = buch.auftraege[aid]
    a["stand"] = "werkbank"
    _durchgang(buch)
    zeilen = {z["channel"]: z for z in server._q("select channel, status, auftrag from drafts")}
    assert {k: (z["status"], z["auftrag"] is not None) for k, z in zeilen.items()} == {
        "mastodon": ("sent", True), "discord": ("failed", True), "youtube": ("failed", True),
        "linkedin": ("rejected", False)}
    assert a["ergebnis"]["gesendet"] is True and a["ergebnis"]["entwuerfe"] is not None
    _durchgang(buch, T0 + timedelta(minutes=1))
    assert [t for _, t in buch.mischungen if "gesendet" in t] == [{"gesendet": True}]
    # F1c: solange einer noch zugestellt wird oder ungewiss ist, bleibt der Auftrag in der Werkbank stehen ...
    assert a["stand"] == "werkbank"
    # ... ist alles am Auftrag gesendet (der ungewisse vom Betreiber verworfen), ist er fertig, mit den Links
    _status("discord", "sent")
    _beleg("discord", beitrag="2202", url="https://discord.example/2202")
    _status("youtube", "rejected")
    zaehler = _durchgang(buch, T0 + timedelta(minutes=2))
    assert a["stand"] == "fertig" and zaehler["abgeschlossen"] == 1
    assert a["ergebnis"]["beitraege"] == {"mastodon": "gesendet", "discord": "https://discord.example/2202"}


def test_video_gesendet_waehrend_werkbank_wird_fertig(buch, monkeypatch):
    """F1: Senden auf LinkedIn (Upload laeuft), gleichzeitig Verbessern in Marketing: der Auftrag steht auf werkbank,
    der Entwurf geht danach hinaus. Frueher blieb der Auftrag fuer immer in der Werkbank (Marketing gesperrt, kein
    Weg nach fertig). Jetzt raeumt der Bote die ungesendeten ab und setzt werkbank -> fertig."""
    _zwei_ziele(monkeypatch)
    aid = _video(buch)
    _durchgang(buch)
    _status("mastodon", "failed", "in Zustellung seit 2026-11-10T12:01:00+00:00 (dispatcher 1a2b3c4d)")
    a = buch.auftraege[aid]
    a["stand"] = "werkbank"                                  # Marketing: Verbessern
    a["ergebnis"]["gesendet"] = True                         # der Versanddienst hat den Versand vermerkt
    _durchgang(buch)
    assert a["stand"] == "werkbank"
    assert [(z["channel"], z["status"], z["auftrag"] is not None)
            for z in server._q("select channel, status, auftrag from drafts order by channel")] == [
        ("discord", "rejected", False), ("mastodon", "failed", True)]
    _status("mastodon", "sent")
    _beleg("mastodon", beitrag="1101", url="https://social.example/@haus/1101")
    assert _durchgang(buch, T0 + timedelta(minutes=1))["abgeschlossen"] == 1
    assert a["stand"] == "fertig" and a["ergebnis"]["beitraege"] == {"mastodon": "https://social.example/@haus/1101"}
    assert _durchgang(buch, T0 + timedelta(minutes=2))["abgeschlossen"] == 0


def test_video_werkbank_schliesst_alten_eingang(buch):
    aid = _video(buch, stand="werkbank")
    kennung = _alter_eintrag(aid)
    _durchgang(buch)
    z = server._q("select status, geschlossen_von, vermerk from freigabe_eintraege where kennung = %s",
                  (kennung,))[0]
    # I6: es gibt keinen Status "ueberholt"; der Status bleibt verworfen, der Vermerk sagt, warum
    assert z["status"] == "verworfen" and z["geschlossen_von"] == "auftrag-bote" and z["vermerk"] == ab.VIDEO_UEBERHOLT
    assert buch.auftraege[aid]["stand"] == "werkbank"


def test_video_werkbank_ohne_entwuerfe_tut_nichts(buch):
    aid = _video(buch, stand="werkbank")
    assert _durchgang(buch) == {"abgelaufen": 0, "entwuerfe": 0, "abgeschlossen": 0, "erinnert": 0}
    assert buch.auftraege[aid]["stand"] == "werkbank" and buch.mischungen == []


def test_video_wird_von_sales_nie_auf_fehler_gesetzt(buch, monkeypatch, log_frisch):
    """R7/M13: Sales setzt fuer Videos nie `fehler` (098); kein Kanal heisst zurueck an die Werkbank."""
    _zwei_ziele(monkeypatch)
    gesetzt = []
    echt = buch.stand_setzen
    monkeypatch.setattr(buch, "stand_setzen", lambda q, aid, von, nach, fehler=None:
                        gesetzt.append((von, nach)) or echt(q, aid, von, nach, fehler))
    _video(buch)
    _video(buch, datei="")
    ohne = _video(buch)
    os.remove(os.path.join(medien.ERZEUGT_VERZEICHNIS, _wb(ohne)))
    _durchgang(buch)
    assert sorted(gesetzt) == [("erzeugt", "wartet_freigabe"), ("erzeugt", "werkbank")]
    assert all(nach != "fehler" for _, nach in gesetzt)


def test_ein_kaputtes_video_haelt_ein_reel_nicht_auf(buch):
    _video(buch, datei="")
    reel = buch.neu()
    _durchgang(buch)
    assert buch.auftraege[reel]["stand"] == "wartet_freigabe"


def test_reel_und_video_nebeneinander(buch, monkeypatch):
    _zwei_ziele(monkeypatch)
    reel, video = buch.neu(), _video(buch)
    zaehler = _durchgang(buch)
    assert zaehler["entwuerfe"] == 4
    assert {e["media_ref"] for e in _video_entwuerfe(reel)} == {DATEI}
    assert {e["media_ref"] for e in _video_entwuerfe(video)} == {_wb(video)}
    assert buch.auftraege[video]["stand"] == "wartet_freigabe" and buch.auftraege[reel]["stand"] == "wartet_freigabe"
    assert fe.offene() == []


# --- Werkbank im Selbstlauf (10.12.2026): offene Uebergaben aus Rowboat werden je Takt nachgeholt ---------------

def test_bote_holt_offene_uebergaben_nach(buch, monkeypatch):
    aufrufe = []
    monkeypatch.setattr(ab.video_uebergabe, "nachholen", lambda *a, **kw: aufrufe.append((a, kw)) or [
        {"kennung8": "0123abcd", "status": "offen", "erstellt_am": T0, "ergebnis": "ok", "auftrag": "fedc4321"}])
    _durchgang(buch)
    _durchgang(buch, T0 + timedelta(minutes=1))
    assert aufrufe == [((), {}), ((), {})]                 # je Takt einmal, nur `offen` (keine alten Tage)
    h = fe.herzschlag_lesen(jetzt=T0 + timedelta(minutes=1), schluessel=ab.EINSTELLUNG_HERZSCHLAG)
    assert h["zustand"] == "ok" and h["fehler"] is None


def test_bote_stoerung_beim_nachholen_haelt_den_takt_nicht_auf(buch, monkeypatch):
    def weg(*a, **kw):
        raise RuntimeError("Uebergaben weg")
    monkeypatch.setattr(ab.video_uebergabe, "nachholen", weg)
    reel = buch.neu()
    assert _durchgang(buch)["entwuerfe"] == 2 and buch.auftraege[reel]["stand"] == "wartet_freigabe"
    h = fe.herzschlag_lesen(jetzt=T0, schluessel=ab.EINSTELLUNG_HERZSCHLAG)
    assert h["fehler"] == "Nachholen.RuntimeError"


def test_bote_gestoertes_nachholen_steht_im_herzschlag(buch, monkeypatch):
    monkeypatch.setattr(ab.video_uebergabe, "nachholen", lambda *a, **kw: [
        {"kennung8": "0123abcd", "status": "offen", "erstellt_am": T0, "ergebnis": "stoerung"}])
    _durchgang(buch)
    h = fe.herzschlag_lesen(jetzt=T0, schluessel=ab.EINSTELLUNG_HERZSCHLAG)
    assert h["fehler"] == "Nachholen.Stoerung"


# --- Fix-Runde Task 7: YouTube schon beim Anlegen, Saetze fuer Videos -------------------------------------------

@pytest.mark.parametrize("sekunden, breite, hoehe", [(60, 1920, 1080), (241, 1080, 1920)])
def test_video_youtube_lehnt_kein_short_schon_beim_anlegen_ab(buch, monkeypatch, sekunden, breite, hoehe):
    """Quer oder ueber 3 Minuten: YouTube nimmt es nie. Der Grund steht sofort in kanal_fehler, nicht erst nach
    dem Klick auf Senden."""
    monkeypatch.delenv("LINKEDIN_POST_LEAD_ID")
    aid = _video(buch)
    with open(os.path.join(medien.ERZEUGT_VERZEICHNIS, _wb(aid)), "wb") as f:
        f.write(_mp4(sekunden, breite, hoehe))
    _durchgang(buch)
    a = buch.auftraege[aid]
    assert a["stand"] == "wartet_freigabe"
    assert set(a["ergebnis"]["entwuerfe"]) == {"mastodon", "discord"}
    assert a["ergebnis"]["kanal_fehler"] == {"youtube": ab.KEIN_SHORT}
    assert {e["channel"] for e in _video_entwuerfe(aid)} == {"mastodon", "discord"}


def test_video_nur_youtube_und_kein_short_zurueck_auf_werkbank(buch, monkeypatch):
    for kanal in ("mastodon", "discord"):
        kanaele.status_schreiben(server._q, kanal, False, None)
    monkeypatch.delenv("LINKEDIN_POST_LEAD_ID")
    aid = _video(buch)
    with open(os.path.join(medien.ERZEUGT_VERZEICHNIS, _wb(aid)), "wb") as f:
        f.write(_mp4(60, 1920, 1080))
    _durchgang(buch)
    a = buch.auftraege[aid]
    assert a["stand"] == "werkbank" and _entwuerfe() == []
    assert a["ergebnis"]["kein_kanal"] == f"Kein Kanal nimmt dieses Video: YouTube: {ab.KEIN_SHORT}"


def test_ablehnung_satz_video_sagt_video_datei():
    grund = "Datei 'wb-0123abcd-video-f1.mp4' liegt nicht im Medienordner."
    assert ab.ablehnung_satz(grund) == "Die Reel-Datei ließ sich nicht anhängen."
    assert ab.ablehnung_satz(grund, video=True) == "Die Video-Datei ließ sich nicht anhängen."
    gesperrt = "Die Datei 'wb-0123abcd-video-f1.mp4' ist fuer den Bot gesperrt — der Schalter ..."
    assert ab.ablehnung_satz(gesperrt, video=True) == "Die Video-Datei ist in den Medien für den Bot gesperrt."
    assert ab.ablehnung_satz("etwas ganz anderes", video=True) == ab.UNBEKANNT_ABGELEHNT
    assert ab.ablehnung_satz("YouTube: das Video ist quer (1920x1080), kein Short möglich") == ab.KEIN_SHORT
    assert len(ab.KEIN_SHORT) <= 120 and "Reel" not in ab.KEIN_SHORT
