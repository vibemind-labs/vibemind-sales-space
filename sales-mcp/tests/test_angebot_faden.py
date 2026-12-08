"""Antworten im Angebotsfaden, nach dem Vertrag still (Pipeline Teil E, Aufgabe 6).

Sales erkennt eine Antwort im Faden einer Angebotsmail an der eigenen Message-ID in In-Reply-To
und References (die juengste Angebots-ID zuerst, wie pm-claw), ersatzweise an der Nummer im
Betreff, jeweils nur mit einer Zeile in `angebot_mails` zu Kontakt und Nummer (Entscheidung 4).

Steht der Kontakt auf `won`, entwirft der Agent keine Mail mehr (`NACH_VERTRAG_MAIL`, auch mit
Auftrag), ausser der Faden gehoert zu einem Angebot ohne Vertrag (Entscheidung 10, 11). Andere
Kanaele nur mit Auftrag des Betreibers (`NACH_VERTRAG_ANDERE`). Angebots-Entwuerfe gibt nur ein
Mensch in der Oberflaeche frei oder aendert sie (Entscheidung 7, `NUR_MENSCH_ANGEBOT`).

IMAP ist die Attrappe aus test_mail_beantworten.py (postfach.lesen ersetzt), fuer die Koepfe ein
Stub wie in test_postfach.py. Beispielwerte nur: kundin@example.org, AN-2026-0001.
"""
import email.message
import itertools
import json
import os
import uuid

import pytest

os.environ["SALES_DB_SCHEMA"] = "sales_test"
import angebot_versand  # noqa: E402
import auto  # noqa: E402
import medien  # noqa: E402
import postfach  # noqa: E402
import server  # noqa: E402
import ui  # noqa: E402

from starlette.testclient import TestClient  # noqa: E402

HOST_OK = "127.0.0.1:8791"
MAIL_ADRESSE = "kundin@example.org"
ABSENDER = "Laden Probe <post@example.org>"
N1, N2 = "AN-2026-0001", "AN-2026-0002"
DATEI1 = "Angebot-AN-2026-0001.pdf"
_TELEFON = itertools.count(300)


@pytest.fixture(scope="session", autouse=True)
def schema_wache():
    assert server.SCHEMA == "sales_test"


@pytest.fixture(autouse=True)
def leer():
    with server.pool.connection() as conn:
        conn.execute("truncate sales_test.activities, sales_test.drafts, "
                     "sales_test.personas, sales_test.leads cascade")
        conn.execute("truncate compliance_test.sperrliste")
    yield


def _lead(status="contacted", enrichment=None, email=MAIL_ADRESSE) -> str:
    return str(server._q(
        "insert into leads (name, phone, email, source, status, consent_status, enrichment) "
        "values ('Kundin Probe', %s, %s, 'email', %s, 'existing_customer', %s) returning id",
        (f"+4915100003{next(_TELEFON)}", email, status, json.dumps(enrichment or {})))[0]["id"])


def _angebotsmail(lead, nummer, status="sent", text=None) -> str:
    """Ein Angebots-Entwurf mit Zeile in angebot_mails -> draft_id."""
    draft = str(server._q(
        "insert into drafts (lead_id, channel, recipient, subject, body, media_ref, status) "
        "values (%s, 'email', %s, %s, %s, %s, %s) returning id",
        (lead, MAIL_ADRESSE, f"Angebot {nummer}",
         text or f"Guten Tag,\n\nanbei erhalten Sie unser Angebot {nummer}.",
         f"Angebot-{nummer}.pdf", status))[0]["id"])
    server._q("insert into angebot_mails (draft_id, lead_id, angebot_id, angebotsnummer, datei) "
              "values (%s, %s, %s, %s, %s) returning draft_id",
              (draft, lead, uuid.uuid4().hex, nummer, f"Angebot-{nummer}.pdf"))
    return draft


def _mid(nummer, draft) -> str:
    """Message-ID der Angebotsmail ohne spitze Klammern (so liefert postfach.lesen die Koepfe)."""
    return angebot_versand.message_id(nummer, draft, ABSENDER).strip("<>")


_OHNE_FELD = object()


def _vertrag(lead, nummer, vertrag_id="v-probe-1", weitergabe="gemeldet"):
    """Die Aktivitaet in der Form von Teil D (ui_angebote.gewonnen_buchen). `_OHNE_FELD` laesst
    `weitergabe` ganz weg."""
    payload = {"angebot_id": "f" * 32, angebot_versand.VERTRAG_NUMMER_SCHLUESSEL: nummer,
               "vertrag_id": vertrag_id}
    if weitergabe is not _OHNE_FELD:
        payload["weitergabe"] = weitergabe
    server._q("insert into activities (lead_id, type, payload, actor) values (%s, %s, %s, 'human') "
              "returning id",
              (lead, angebot_versand.VERTRAG_AKTIVITAET, json.dumps(payload)))


def _postfach(monkeypatch, in_reply_to="", references=None, betreff="Frage zum Angebot",
              message_id="antwort-1@example.org"):
    mail = {"uid": "7", "postfach": postfach.HAUPT, "von": f"Kundin Probe <{MAIL_ADRESSE}>",
            "an": "post@example.org", "betreff": betreff,
            "datum": "Tue, 01 Dec 2026 09:00:00 +0100", "text": "Hallo, eine Frage ...",
            "message_id": message_id, "in_reply_to": in_reply_to,
            "references": list(references or [])}
    monkeypatch.setattr(server.postfach, "konfiguriert", lambda: True)
    monkeypatch.setattr(server.postfach, "lesen", lambda uid, **k: mail if uid == "7" else None)
    return mail


def _entwuerfe(lead) -> list:
    return server._q("select id, status, body, subject, media_ref from drafts where lead_id = %s "
                     "and status = 'pending' order by created_at", (lead,))


def _kundenantworten(lead) -> int:
    return server._q("select count(*) n from activities where lead_id = %s and type = 'kundenantwort'",
                     (lead,))[0]["n"]


# --- Koepfe aus dem Postfach -------------------------------------------------------------------

class _StubImap:
    def __init__(self, mails):
        self.mails = mails

    def select(self, ordner, readonly=False):
        return "OK", [b"1"]

    def uid(self, befehl, *args):
        if befehl == "fetch" and args[0] in self.mails:
            return "OK", [(args[0] + b" (RFC822 ...)", self.mails[args[0]])]
        return "NO", [None]

    def logout(self):
        return "BYE", []


def _rfc822(koepfe: dict) -> bytes:
    m = email.message.Message()
    m["From"] = f"Kundin Probe <{MAIL_ADRESSE}>"
    m["To"] = "post@example.org"
    m["Subject"] = "Re: Angebot"
    m["Date"] = "Tue, 01 Dec 2026 09:00:00 +0100"
    m["Message-ID"] = "<antwort-1@example.org>"
    for k, v in koepfe.items():
        m[k] = v
    m.set_payload("Hallo")
    return m.as_bytes()


def test_postfach_liefert_faden_koepfe(monkeypatch):
    monkeypatch.setattr(postfach, "IMAP_HOST", "imap.test.invalid")
    monkeypatch.setattr(postfach, "IMAP_USER", "test@test.invalid")
    viele = [f"<r{i}@example.org>" for i in range(25)]
    kasten = _StubImap({
        b"1": _rfc822({"In-Reply-To": "<a1@example.org>",
                       "References": "<r0@example.org>\r\n <r1@example.org> <a1@example.org>"}),
        b"2": _rfc822({"In-Reply-To": "<a2@example.org>", "References": " ".join(viele)}),
        b"3": _rfc822({}),
    })
    monkeypatch.setattr(postfach, "_verbinden", lambda: kasten)
    eins = postfach.lesen("1", protokollieren=False)
    assert eins["in_reply_to"] == "a1@example.org"
    assert eins["references"] == ["r0@example.org", "r1@example.org", "a1@example.org"]
    zwei = postfach.lesen("2", protokollieren=False)
    assert zwei["references"] == [f"r{i}@example.org" for i in range(5, 25)]
    assert len(zwei["references"]) == 20
    drei = postfach.lesen("3", protokollieren=False)
    assert drei["in_reply_to"] == "" and drei["references"] == []
    # Auch eine Nur-Kopf-Mail (der Agent sieht nur den Kopf) traegt den Faden weiter.
    assert "in_reply_to" in server._NUR_KOPF_FELDER and "references" in server._NUR_KOPF_FELDER


# --- Erkennung des Fadens ----------------------------------------------------------------------

def test_juengste_angebots_id_zaehlt():
    """Wie pm-claw (mailparse): In-Reply-To zuerst, dann References von hinten."""
    d1, d2 = str(uuid.uuid4()), str(uuid.uuid4())
    alt, neu = _mid(N1, d1), _mid(N2, d2)
    assert angebot_versand.nummer_aus_kopf("", [alt, neu]) == N2
    assert angebot_versand.nummer_aus_kopf("", [neu, "x@example.org", alt]) == N1
    assert angebot_versand.nummer_aus_kopf(alt, [neu]) == N1
    lead = _lead()
    m1, m2 = _angebotsmail(lead, N1), _angebotsmail(lead, N2)
    assert angebot_versand.faden(lead, "", [_mid(N1, m1), _mid(N2, m2)], "") == N2
    assert angebot_versand.faden(lead, "", [_mid(N2, m2), _mid(N1, m1)], "") == N1


def test_faden_nur_mit_zeile_zum_kontakt():
    lead, fremd = _lead(), _lead(email="andere@example.org")
    m1 = _angebotsmail(lead, N1)
    assert angebot_versand.faden(lead, _mid(N1, m1), [], "") == N1
    assert angebot_versand.faden(fremd, _mid(N1, m1), [], "") is None
    assert angebot_versand.faden(lead, "", [], f"Re: Angebot {N1}") == N1
    assert angebot_versand.faden(lead, "", [], f"Re: Angebot {N2}") is None
    assert angebot_versand.faden(lead, "", [], "Hallo") is None


# --- mail_beantworten --------------------------------------------------------------------------

def test_antwort_im_angebotsfaden_vor_vertrag(monkeypatch):
    lead = _lead("contacted")
    m1 = _angebotsmail(lead, N1)
    _postfach(monkeypatch, in_reply_to=_mid(N1, m1), references=[_mid(N1, m1)])
    a = json.loads(server.mail_beantworten("7", "Gern beantworte ich Ihre Frage."))
    assert "fehler" not in a, a
    assert a["angebot"] == N1 and a["lead_id"] == lead
    assert [str(d["id"]) for d in _entwuerfe(lead)] == [a["draft_id"]]


def test_antwort_ohne_faden_ohne_angebot(monkeypatch):
    lead = _lead("contacted")
    _postfach(monkeypatch)
    a = json.loads(server.mail_beantworten("7", "Danke!"))
    assert "fehler" not in a and "angebot" not in a and a["lead_id"] == lead


def test_won_ohne_faden_bleibt_liegen(monkeypatch):
    lead = _lead("won")
    _angebotsmail(lead, N1)
    _vertrag(lead, N1)
    _postfach(monkeypatch)
    a = json.loads(server.mail_beantworten("7", "Danke!"))
    assert a == {"fehler": angebot_versand.NACH_VERTRAG_MAIL}
    assert _entwuerfe(lead) == []
    assert _kundenantworten(lead) == 0


def test_won_im_unterschriebenen_faden_bleibt_liegen(monkeypatch):
    lead = _lead("won")
    m1 = _angebotsmail(lead, N1)
    _vertrag(lead, N1)
    _postfach(monkeypatch, in_reply_to=_mid(N1, m1), references=[_mid(N1, m1)])
    a = json.loads(server.mail_beantworten("7", "Danke!"))
    assert a == {"fehler": angebot_versand.NACH_VERTRAG_MAIL}
    assert _entwuerfe(lead) == [] and _kundenantworten(lead) == 0


def test_folgeangebot_nach_vertrag(monkeypatch):
    lead = _lead("won")
    _angebotsmail(lead, N1)
    m2 = _angebotsmail(lead, N2)
    _vertrag(lead, N1)
    _postfach(monkeypatch, in_reply_to=_mid(N2, m2), references=[_mid(N2, m2)])
    a = json.loads(server.mail_beantworten("7", "Gern zum neuen Angebot."))
    assert "fehler" not in a, a
    assert a["angebot"] == N2
    assert len(_entwuerfe(lead)) == 1 and _kundenantworten(lead) == 1


def test_faden_ueber_betreff_wenn_kopf_fehlt(monkeypatch):
    lead = _lead("won")
    _angebotsmail(lead, N1)
    _angebotsmail(lead, N2)
    _vertrag(lead, N1)
    _postfach(monkeypatch, betreff=f"Re: Angebot {N2}")
    a = json.loads(server.mail_beantworten("7", "Gern zum neuen Angebot."))
    assert "fehler" not in a, a
    assert a["angebot"] == N2


def test_betreff_ohne_zeile_zaehlt_nicht(monkeypatch):
    lead = _lead("won")
    _angebotsmail(lead, N1)
    _vertrag(lead, N1)
    _postfach(monkeypatch, betreff=f"Re: Angebot {N2}")
    a = json.loads(server.mail_beantworten("7", "Hallo"))
    assert a == {"fehler": angebot_versand.NACH_VERTRAG_MAIL}
    assert _entwuerfe(lead) == []


def test_won_von_hand_ohne_vertrag(monkeypatch):
    lead = _lead("won")
    m1 = _angebotsmail(lead, N1)
    _postfach(monkeypatch, in_reply_to=_mid(N1, m1))
    a = json.loads(server.mail_beantworten("7", "Gern."))
    assert "fehler" not in a, a
    assert a["angebot"] == N1 and len(_entwuerfe(lead)) == 1


# --- Die Sperre selbst --------------------------------------------------------------------------

def test_nach_vertrag_sperre():
    sperre = angebot_versand.nach_vertrag_sperre
    offen = _lead("meeting")
    assert sperre(offen, "email", None, False) is None
    won = _lead("won", email="won@example.org")
    _vertrag(won, N1)
    assert angebot_versand.mit_vertrag(won) == {N1}
    assert angebot_versand.mit_vertrag(offen) == set()
    assert sperre(won, "email", None, True) == angebot_versand.NACH_VERTRAG_MAIL
    assert sperre(won, "email", N1, True) == angebot_versand.NACH_VERTRAG_MAIL
    assert sperre(won, "email", N2, False) is None
    assert sperre(won, "whatsapp", None, False) == angebot_versand.NACH_VERTRAG_ANDERE
    assert sperre(won, "whatsapp", None, True) is None
    assert sperre(str(uuid.uuid4()), "email", None, False) is None


# --- Endpruefung I1: Vertrag ohne Projekt in pm-claw ---------------------------------------------
# Bei `nicht_noetig` (Kundenangebot, gehoert zu keinem Projekt) und `abgelehnt` fuehrt pm-claw die
# Mails nicht. Sales bleibt dann zustaendig, sonst antwortet niemand.

@pytest.mark.parametrize("weitergabe", ["nicht_noetig", "abgelehnt"])
def test_vertrag_ohne_projekt_mail_im_faden(monkeypatch, weitergabe):
    lead = _lead("won")
    m1 = _angebotsmail(lead, N1)
    _vertrag(lead, N1, weitergabe=weitergabe)
    assert angebot_versand.mit_vertrag(lead) == set()
    _postfach(monkeypatch, in_reply_to=_mid(N1, m1), references=[_mid(N1, m1)])
    a = json.loads(server.mail_beantworten("7", "Gern beantworte ich Ihre Frage."))
    assert "fehler" not in a, a
    assert a["angebot"] == N1 and len(_entwuerfe(lead)) == 1


@pytest.mark.parametrize("weitergabe", ["nicht_noetig", "abgelehnt"])
def test_vertrag_ohne_projekt_mail_ohne_faden(monkeypatch, weitergabe):
    lead = _lead("won")
    _angebotsmail(lead, N1)
    _vertrag(lead, N1, weitergabe=weitergabe)
    _postfach(monkeypatch)
    a = json.loads(server.mail_beantworten("7", "Danke!"))
    assert "fehler" not in a and "angebot" not in a, a
    assert len(_entwuerfe(lead)) == 1 and _kundenantworten(lead) == 1


@pytest.mark.parametrize("weitergabe", ["offen", _OHNE_FELD, "erledigt"])
def test_vertrag_mit_projekt_sperrt_weiter(monkeypatch, weitergabe):
    """Gegenprobe: `offen`, ein fehlendes Feld und jeder andere Wert zaehlen als Vertrag."""
    lead = _lead("won")
    m1 = _angebotsmail(lead, N1)
    _vertrag(lead, N1, weitergabe=weitergabe)
    assert angebot_versand.mit_vertrag(lead) == {N1}
    for koepfe in ({}, {"in_reply_to": _mid(N1, m1), "references": [_mid(N1, m1)]}):
        _postfach(monkeypatch, **koepfe)
        a = json.loads(server.mail_beantworten("7", "Danke!"))
        assert a == {"fehler": angebot_versand.NACH_VERTRAG_MAIL}, koepfe
    assert _entwuerfe(lead) == [] and _kundenantworten(lead) == 0


def test_vertrag_ohne_projekt_neben_vertrag_mit_projekt():
    """Ein zweiter Vertrag mit Projekt haelt die Mails ohne Faden bei pm-claw."""
    sperre = angebot_versand.nach_vertrag_sperre
    lead = _lead("won")
    _vertrag(lead, N1, vertrag_id="v-probe-1", weitergabe="nicht_noetig")
    _vertrag(lead, N2, vertrag_id="v-probe-2", weitergabe="offen")
    assert angebot_versand.mit_vertrag(lead) == {N2}
    assert sperre(lead, "email", None, True) == angebot_versand.NACH_VERTRAG_MAIL
    assert sperre(lead, "email", N1, True) is None
    assert sperre(lead, "email", N2, True) == angebot_versand.NACH_VERTRAG_MAIL


def test_vertrag_ohne_projekt_sperre():
    """Ohne Faden und ohne Projekt: Mail wie die anderen Kanaele, also nur mit Auftrag. Die
    Ruhe-Regel fuer eigene Initiative des Agenten bleibt, nur pm-claw fuehrt die Mails nicht."""
    sperre = angebot_versand.nach_vertrag_sperre
    lead = _lead("won")
    _vertrag(lead, N1, weitergabe="nicht_noetig")
    assert sperre(lead, "email", None, True) is None
    assert sperre(lead, "email", None, False) == angebot_versand.NACH_VERTRAG_ANDERE
    assert sperre(lead, "email", N1, False) is None
    assert sperre(lead, "whatsapp", None, False) == angebot_versand.NACH_VERTRAG_ANDERE
    assert sperre(lead, "whatsapp", None, True) is None
    # Von Hand auf won, ganz ohne Vertrag: Mail ohne Faden bleibt gesperrt (unveraendert).
    von_hand = _lead("won", email="hand@example.org")
    assert sperre(von_hand, "email", None, True) == angebot_versand.NACH_VERTRAG_MAIL


@pytest.mark.parametrize("weitergabe", ["nicht_noetig", "abgelehnt"])
def test_agent_setzt_won_auch_ohne_projekt_nicht_zurueck(weitergabe):
    """Die Stufe haengt am Vertrag selbst, nicht an pm-claw: auch ohne Projekt setzt nur ein
    Mensch `won` zurueck."""
    lead = _lead("won")
    _vertrag(lead, N1, weitergabe=weitergabe)
    a = json.loads(server.kontakt_stufe_setzen(lead, "termin", "Kundin hat neue Fragen"))
    assert a == {"fehler": server.STUFE_NACH_VERTRAG}
    assert _stufe(lead) == "won"


def test_fehlertexte_wortgleich():
    assert angebot_versand.NACH_VERTRAG_MAIL == (
        "Für diesen Kontakt gibt es einen Vertrag. Mails führt jetzt pm-claw, Sales entwirft dazu "
        "nichts. Fragen zur Umsetzung gibst du mit hinweis_weitergeben weiter.")
    assert angebot_versand.NACH_VERTRAG_ANDERE == (
        "Für diesen Kontakt gibt es einen Vertrag. Ohne ausdrücklichen Auftrag des Betreibers "
        "entsteht kein Entwurf.")
    assert angebot_versand.NUR_MENSCH_ANGEBOT == (
        "Eine Angebots-Mail gibt nur ein Mensch in der Oberfläche von Sales frei oder ändert sie dort.")
    assert angebot_versand.VERTRAG_AKTIVITAET == "vertrag_unterschrieben"
    assert angebot_versand.VERTRAG_NUMMER_SCHLUESSEL == "angebot_nummer"


# --- entwurf_erstellen, antwort_entwerfen, antworten_faellig, auto ---------------------------

def test_entwurf_erstellen_nach_vertrag():
    lead = _lead("won", enrichment={"whatsapp_freigabe": {"freigegeben": True}})
    for auftrag in (False, True):
        a = json.loads(server.entwurf_erstellen(lead, "email", "Hallo", betreff="Hallo",
                                                auftrag_betreiber=auftrag))
        assert a == {"fehler": angebot_versand.NACH_VERTRAG_MAIL}, auftrag
    a = json.loads(server.entwurf_erstellen(lead, "whatsapp", "Hallo"))
    assert a == {"fehler": angebot_versand.NACH_VERTRAG_ANDERE}
    assert _entwuerfe(lead) == []
    a = json.loads(server.entwurf_erstellen(lead, "whatsapp", "Hallo", auftrag_betreiber=True))
    assert "draft_id" in a, a
    assert len(_entwuerfe(lead)) == 1


def test_entwurf_erstellen_vor_dem_doppel_check(monkeypatch):
    """Die Sperre steht vor _doppelt_vorab: nach dem Vertrag gibt es keine Doppel-Warnung."""
    lead = _lead("won")
    monkeypatch.setattr(server, "_doppelt_vorab",
                        lambda *a, **k: pytest.fail("Doppel-Pruefung vor der Sperre"))
    a = json.loads(server.entwurf_erstellen(lead, "email", "Hallo", thema="Folge"))
    assert a == {"fehler": angebot_versand.NACH_VERTRAG_MAIL}
    a = json.loads(server.antwort_entwerfen(lead, "Hallo", thema="Folge"))
    assert a == {"fehler": angebot_versand.NACH_VERTRAG_ANDERE}


def test_oberflaeche_bleibt_frei():
    """Entscheidung 10: Oberflaechenwege (z. B. die Newsletter-Frage am Kontakt) sperrt die
    Ruhe-Regel nicht - sie gilt den Agent-Wegen."""
    lead = _lead("won")
    with server.als_mensch():
        a = json.loads(server.entwurf_erstellen(lead, "email", "Hallo", betreff="Hallo"))
    assert "draft_id" in a, a


def _kundennachricht(lead):
    server._q("insert into activities (lead_id, type, payload) values (%s, 'kundenantwort', %s) "
              "returning id",
              (lead, json.dumps({"text": "Haben Sie kurz Zeit?", "richtung": "eingehend",
                                 "message_id": "wamid-probe"})))


def test_keine_auto_antwort_nach_vertrag(monkeypatch):
    monkeypatch.setattr(auto, "SAMMELFENSTER_S", 0)
    frei = {"whatsapp_freigabe": {"freigegeben": True}}
    won = _lead("won", enrichment=frei, email="won@example.org")
    offen = _lead("meeting", enrichment=frei, email="offen@example.org")
    for lead in (won, offen):
        assert "fehler" not in json.loads(server.kontakt_autonomie_setzen(lead, "auto"))
        _kundennachricht(lead)
    _vertrag(won, N1)
    faellig = json.loads(server.antworten_faellig())
    drin = {str(e["lead_id"]) for e in faellig["eintraege"]}
    assert offen in drin and won not in drin
    assert faellig["uebersprungen_weil_vertrag"] == 1
    assert faellig["uebersprungen_weil_manuell"] == 0
    a = json.loads(server.antwort_entwerfen(won, "Hallo"))
    assert a == {"fehler": angebot_versand.NACH_VERTRAG_ANDERE}
    assert _entwuerfe(won) == []
    kandidaten = {str(z["lead_id"]) for z in auto.kandidaten()}
    assert offen in kandidaten and won not in kandidaten


# --- Angebots-Entwuerfe nur in der Oberflaeche ---------------------------------------------------

def _anmelden(monkeypatch):
    """Ein angemeldeter Mensch - Muster aus test_angebot_mail_ui.py."""
    monkeypatch.setattr(ui, "UI_SESSION_SECRET", "test-geheimnis-nur-fuer-die-suite")
    ui.ANMELDE_BREMSE.update({"fehler": 0, "gesperrt_bis": 0.0})
    with server.pool.connection() as conn:
        conn.execute("truncate sales_test.benutzer cascade")
    server._q("insert into benutzer (name, rolle, passwort_hash, aktiv) values (%s,%s,%s,true)",
              ("mira", "freigeben", ui._passwort_hashen("korrekt-pferd-9")))
    c = TestClient(ui.app, headers={"host": HOST_OK})
    r = c.post("/login", data={"name": "mira", "passwort": "korrekt-pferd-9",
                               "csrf": ui.CSRF_TOKEN}, follow_redirects=False)
    assert r.status_code == 303
    return c


def _zeile(draft):
    return server._q("select status, body, media_ref from drafts where id = %s", (draft,))[0]


def test_angebots_entwurf_nur_in_der_oberflaeche(monkeypatch):
    lead = _lead("meeting")
    draft = _angebotsmail(lead, N1, status="pending")
    vorher = _zeile(draft)
    assert server._akteur() != "human"
    nur_mensch = {"fehler": angebot_versand.NUR_MENSCH_ANGEBOT}
    assert json.loads(server.entwurf_freigeben(draft)) == nur_mensch
    assert json.loads(server.entwurf_bearbeiten(draft, "Anderer Text")) == nur_mensch
    assert _zeile(draft) == vorher
    server._q("update drafts set status = 'failed', error = 'smtp' where id = %s returning id", (draft,))
    assert json.loads(server.entwurf_erneut_freigeben(draft)) == nur_mensch
    assert json.loads(server.entwurf_erneut_freigeben(draft, bestaetigt=True)) == nur_mensch
    assert _zeile(draft)["status"] == "failed"
    server._q("update drafts set status = 'pending', error = null where id = %s returning id", (draft,))
    # Ein gewoehnlicher Entwurf bleibt fuer den Agenten freigebbar.
    gewoehnlich = json.loads(server.entwurf_erstellen(lead, "email", "Hallo", betreff="Hallo"))
    assert json.loads(server.entwurf_freigeben(gewoehnlich["draft_id"]))["status"] == "approved"

    c = _anmelden(monkeypatch)
    try:
        # UI-Bearbeiten (server.entwurf_bearbeiten unter actor human) aendert den Text.
        r = c.post("/aktion/bearbeiten", data={"csrf": ui.CSRF_TOKEN, "draft_id": draft,
                                               "text": "Geaenderter Text zum Angebot."},
                   follow_redirects=False)
        assert r.status_code == 303, r.text
        assert _zeile(draft)["body"] == "Geaenderter Text zum Angebot."
        assert _zeile(draft)["media_ref"] == DATEI1
        # UI-Freigabe setzt ihn auf approved.
        stand = ui._entwurf_stand({"body": "Geaenderter Text zum Angebot.", "body_html": None})
        r = c.post("/aktion/freigeben", data={"csrf": ui.CSRF_TOKEN, "draft_id": draft,
                                              "stand": stand}, follow_redirects=False)
        assert r.status_code == 303, r.text
        assert _zeile(draft)["status"] == "approved"
    finally:
        ui.ANMELDE_BREMSE.update({"fehler": 0, "gesperrt_bis": 0.0})


def test_mensch_haengt_kein_anderes_pdf_an():
    lead = _lead("meeting")
    draft = _angebotsmail(lead, N1, status="pending")
    with open(os.path.join(medien.wurzel(), "flyer.pdf"), "wb") as f:
        f.write(b"%PDF-1.4 flyer")
    with server.als_mensch():
        for andere in ("flyer.pdf", "Angebot-AN-2026-0002.pdf", "-"):
            a = json.loads(server.entwurf_bearbeiten(draft, "Neuer Text", medien_datei=andere))
            assert a == {"fehler": medien.ANGEBOT_PDF_GESPERRT}, andere
            assert _zeile(draft)["media_ref"] == DATEI1
        a = json.loads(server.entwurf_bearbeiten(draft, "Neuer Text", medien_datei=DATEI1))
        assert "fehler" not in a, a
    assert _zeile(draft)["body"] == "Neuer Text" and _zeile(draft)["media_ref"] == DATEI1


# --- aktivitaet_loggen bucht keinen Vertrag ------------------------------------------------------

@pytest.mark.parametrize("typ", ["vertrag_unterschrieben", "angebot_mail_entwurf",
                                 " Vertrag_Unterschrieben ", "ANGEBOT_MAIL_ENTWURF"])
def test_aktivitaet_loggen_bucht_keinen_vertrag(typ):
    lead = _lead("meeting")
    a = json.loads(server.aktivitaet_loggen(lead, typ, json.dumps({"angebot_nummer": N1})))
    assert a == {"fehler": "Diese Aktivität bucht nur die Oberfläche von Sales."}
    assert server._q("select count(*) n from activities where lead_id = %s", (lead,))[0]["n"] == 0
    assert angebot_versand.mit_vertrag(lead) == set()


def test_aktivitaet_loggen_sonst_unveraendert():
    lead = _lead("meeting")
    assert json.loads(server.aktivitaet_loggen(lead, "notiz", "Rueckruf vereinbart")) == {"geloggt": True}


# --- Fixrunde 1 ----------------------------------------------------------------------------------

def test_werkzeug_entwurf_erstellen_ohne_ruhe_parameter():
    import inspect
    parameter = inspect.signature(server.entwurf_erstellen).parameters
    assert "ruhe" not in parameter and "angebot" not in parameter


def _versandauftrag(monkeypatch, kanal, empfaenger):
    """Marketing-Einzelauftrag; die SECURITY-DEFINER-Funktionen von Marketing sind ersetzt."""
    auftrag = {"id": "a-probe-1", "kanal": kanal, "empfaenger": empfaenger,
               "betreff": "Neues aus dem Laden", "nachricht": "Hallo, kurz zu unserem Herbst.",
               "medien_datei": "", "kampagne": "Herbst", "quelle": "probe", "seit": "2026-12-01"}
    erledigt = []
    monkeypatch.setattr(server, "_auftrag_holen", lambda auftrag_id: auftrag)
    monkeypatch.setattr(server.lead_fluss, "versandauftrag_erledigen",
                        lambda q, a, status, draft, grund: erledigt.append((status, grund)) or True)
    return erledigt


@pytest.mark.parametrize("kanal", ["email", "whatsapp"])
def test_marketing_auftrag_an_won_kontakt(monkeypatch, kanal):
    """Fixrunde 1, I1: ein Marketing-Auftrag ist keine Gespraechsantwort - auch ein gewonnener
    Kunde mit Vertrag bekommt den Entwurf (zur Freigabe)."""
    lead = _lead("won", enrichment={"whatsapp_freigabe": {"freigegeben": True}})
    _vertrag(lead, N1)
    telefon = server._q("select phone from leads where id = %s", (lead,))[0]["phone"]
    erledigt = _versandauftrag(monkeypatch, kanal, MAIL_ADRESSE if kanal == "email" else telefon)
    a = json.loads(server.versandauftrag_uebernehmen("a-probe-1"))
    assert "draft_id" in a, (a, erledigt)
    assert erledigt and erledigt[0][0] == "angenommen"
    (d,) = _entwuerfe(lead)
    assert str(d["id"]) == str(a["draft_id"]) and d["status"] == "pending"
    # Das Werkzeug selbst bleibt fuer den Agenten gesperrt.
    assert json.loads(server.entwurf_erstellen(lead, "email", "Hallo", betreff="x")) == {
        "fehler": angebot_versand.NACH_VERTRAG_MAIL}


def test_marketing_auftrag_bleibt_am_tor_haengen(monkeypatch):
    """Nur die Ruhe-Regel faellt weg: die Verbotsliste greift weiter."""
    lead = _lead("won")
    import sperrliste
    assert sperrliste.SCHEMA == "compliance_test"
    sperrliste.sperren(server._q, email=MAIL_ADRESSE, quelle="sales:loeschantrag", grund="Probe")
    erledigt = _versandauftrag(monkeypatch, "email", MAIL_ADRESSE)
    a = json.loads(server.versandauftrag_uebernehmen("a-probe-1"))
    assert a.get("abgelehnt") is True and erledigt[0][0] == "abgelehnt"
    assert _entwuerfe(lead) == []


def test_zustimmung_anfragen_bei_won():
    lead = _lead("won", enrichment={"whatsapp_freigabe": {"freigegeben": True}})
    _vertrag(lead, N1)
    a = json.loads(server.zustimmung_anfragen(lead))
    assert "fehler" not in a, a
    assert len(_entwuerfe(lead)) == 1


def _stufe(lead):
    return server._q("select status from leads where id = %s", (lead,))[0]["status"]


def test_agent_setzt_won_mit_vertrag_nicht_zurueck():
    lead = _lead("won")
    _vertrag(lead, N1)
    for stufe in ("termin", "verloren", "kontaktiert"):
        a = json.loads(server.kontakt_stufe_setzen(lead, stufe, "Kundin hat neue Fragen"))
        assert a == {"fehler": "Für diesen Kontakt gibt es einen Vertrag. Die Stufe ändert nur ein "
                               "Mensch in der Oberfläche."}, stufe
    assert server.STUFE_NACH_VERTRAG == a["fehler"]
    assert _stufe(lead) == "won"
    assert server._q("select count(*) n from activities where lead_id = %s and type = 'stufenwechsel'",
                     (lead,))[0]["n"] == 0
    # Die Oberflaeche (angemeldeter Mensch) bleibt frei.
    with server.als_mensch():
        a = json.loads(server.kontakt_stufe_setzen(lead, "termin", "Vertrag storniert"))
    assert a.get("nach") == "termin" and _stufe(lead) == "meeting"


def test_won_von_hand_bleibt_beweglich():
    lead = _lead("won")
    a = json.loads(server.kontakt_stufe_setzen(lead, "termin", "Doch noch kein Abschluss"))
    assert a.get("nach") == "termin" and _stufe(lead) == "meeting"


def test_stufen_abgleich_rueckt_won_nicht_zurueck():
    lead = _lead("won")
    _vertrag(lead, N1)
    _kundennachricht(lead)
    server.stufen_abgleichen()
    assert _stufe(lead) == "won"


def test_auto_prueft_status_unter_der_sperre(monkeypatch):
    """Fixrunde 1, M3: wird der Kontakt zwischen Auswahl und Anspruch gewonnen, entsteht nichts."""
    monkeypatch.setattr(auto, "SAMMELFENSTER_S", 0)
    lead = _lead("meeting", enrichment={"whatsapp_freigabe": {"freigegeben": True}})
    assert "fehler" not in json.loads(server.kontakt_autonomie_setzen(lead, "auto"))
    _kundennachricht(lead)

    def _antwort(kandidat):
        server._q("update leads set status = 'won' where id = %s returning id", (lead,))
        return {"antwort": "Gern, bis bald.", "stopp_wunsch": False, "beraterin_noetig": False}

    monkeypatch.setattr(auto, "antwort_erzeugen", _antwort)
    assert auto.eine_runde() == {"nach_vertrag": 1}
    assert server._q("select count(*) n from drafts where lead_id = %s", (lead,))[0]["n"] == 0
    assert server._q("select count(*) n from activities where lead_id = %s and type = 'auto_antwort'",
                     (lead,))[0]["n"] == 0
