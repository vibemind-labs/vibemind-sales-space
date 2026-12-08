"""Knopf „Angebot per Mail“ am Kontakt (Pipeline Teil E, Aufgabe 5).

Ein Klick im Reiter Angebote liest die Angebote neu, holt das Blatt aus der Abrechnung, laesst es
als PDF drucken und legt einen Mail-Entwurf mit dem PDF zur Freigabe an. Dazu eine Zeile in
`angebot_mails` und die Aktivitaet `angebot_mail_entwurf`. Hoechstens ein offener Entwurf je
Angebot; jeder Fehler hinterlaesst nichts.

Abrechnung und Druck sind Attrappen: `abrechnung_client.angebote`, `abrechnung_client.druck_holen`
und `kurs_pdf.pdf_aus_html` werden ersetzt. Alle Werte sind erfunden.
"""
import http.server
import inspect
import itertools
import json
import os
import re
import threading
from datetime import date

import psycopg
import pytest

os.environ["SALES_DB_SCHEMA"] = "sales_test"
import abrechnung_client  # noqa: E402
import angebot_versand  # noqa: E402
import kurs_pdf  # noqa: E402
import medien  # noqa: E402
import server  # noqa: E402
import ui  # noqa: E402
import ui_angebote  # noqa: E402

from starlette.testclient import TestClient  # noqa: E402

HOST_OK = "127.0.0.1:8791"
AID = "a" * 32
NUMMER = "AN-2026-0001"
MAIL = "probe@example.org"
WEG = "/kontakte/angebot-mail"
PDF = b"%PDF-1.4\n% Probe-Angebot AN-2026-0001\n%%EOF\n"
BLATT = "<!DOCTYPE html><html><body><h1>Angebot AN-2026-0001</h1><p>1.234,56 EUR</p></body></html>"
DATEI = "Angebot-AN-2026-0001.pdf"
TEXT_GUELTIG = ("Guten Tag Probe Kontakt,\n\nanbei erhalten Sie unser Angebot AN-2026-0001. "
                "Es gilt bis zum 01.04.2026.\n\n"
                "Wenn Sie Fragen haben, antworten Sie einfach auf diese Mail.\n\nViele Grüße")


@pytest.fixture(scope="session", autouse=True)
def schema_wache():
    assert server.SCHEMA == "sales_test"


@pytest.fixture
def leer():
    with server.pool.connection() as conn:
        conn.execute("truncate sales_test.activities, sales_test.drafts, "
                     "sales_test.termin_akten, sales_test.leads cascade")
        conn.execute("truncate compliance_test.sperrliste")
    yield


def _anmelden(monkeypatch, rolle="freigeben"):
    """Ein angemeldeter Mensch - Muster aus test_abrechnung_vertrag.py."""
    monkeypatch.setattr(ui, "UI_SESSION_SECRET", "test-geheimnis-nur-fuer-die-suite")
    ui.ANMELDE_BREMSE.update({"fehler": 0, "gesperrt_bis": 0.0})
    with server.pool.connection() as conn:
        conn.execute("truncate sales_test.benutzer cascade")
    server._q("insert into benutzer (name, rolle, passwort_hash, aktiv) values (%s,%s,%s,true)",
              ("mira", rolle, ui._passwort_hashen("korrekt-pferd-9")))
    c = TestClient(ui.app, headers={"host": HOST_OK})
    r = c.post("/login", data={"name": "mira", "passwort": "korrekt-pferd-9",
                               "csrf": ui.CSRF_TOKEN}, follow_redirects=False)
    assert r.status_code == 303
    return c


@pytest.fixture
def mensch(monkeypatch, leer):
    c = _anmelden(monkeypatch)
    yield c
    ui.ANMELDE_BREMSE.update({"fehler": 0, "gesperrt_bis": 0.0})


@pytest.fixture
def eingerichtet(monkeypatch):
    monkeypatch.setattr(abrechnung_client, "eingerichtet", lambda: True)


_NUMMERN = itertools.count(510)


def _lead(email=MAIL, name="Probe Kontakt", consent="unknown") -> str:
    telefon = f"+4915100002{next(_NUMMERN)}"
    return str(server._q(
        "insert into leads (name, phone, email, source, status, consent_status) "
        "values (%s, %s, %s, 'whatsapp', 'meeting', %s) returning id",
        (name, telefon, email, consent))[0]["id"])


def _angebot(**k) -> dict:
    a = {"id": AID, "nummer": NUMMER, "stand": "gesendet", "gueltig_bis": "2026-04-01",
         "summe_cent": 123456}
    a.update(k)
    return a


class _Abrechnung:
    """Ersetzt Liste, Druck und PDF-Erzeugung und zeichnet jeden Aufruf auf."""

    def __init__(self, monkeypatch, angebote, druck_fehler=None, pdf_fehler=None, pdf=PDF):
        self.angebote = angebote
        self.druck_fehler = druck_fehler
        self.pdf_fehler = pdf_fehler
        self.pdf = pdf
        self.gelesen: list[str] = []
        self.gedruckt: list[tuple] = []
        self.html: list[str] = []
        monkeypatch.setattr(abrechnung_client, "angebote", self._lesen)
        monkeypatch.setattr(abrechnung_client, "druck_holen", self._druck)
        monkeypatch.setattr(kurs_pdf, "pdf_aus_html", self._pdf)

    def _lesen(self, lead_id):
        self.gelesen.append(lead_id)
        return [dict(a) for a in self.angebote]

    def _druck(self, angebot_id, kontakt_ref):
        self.gedruckt.append((angebot_id, kontakt_ref))
        if self.druck_fehler is not None:
            raise self.druck_fehler
        return BLATT

    def _pdf(self, html, *a, **k):
        self.html.append(html)
        if self.pdf_fehler is not None:
            raise self.pdf_fehler
        return self.pdf


def _klick(client, lead, angebot_id=AID, **koepfe):
    return client.post(WEG, data={"csrf": ui.CSRF_TOKEN, "lead_id": lead, "angebot_id": angebot_id},
                       headers=koepfe or None, follow_redirects=False)


def _entwuerfe(lead) -> list[dict]:
    return server._q("select id, status, channel, recipient, subject, body, media_ref, thema "
                     "from drafts where lead_id = %s order by created_at", (lead,))


def _zuordnungen() -> list[dict]:
    return server._q("select draft_id, lead_id, angebot_id, angebotsnummer, datei from angebot_mails")


def _aktivitaeten(lead, typ="angebot_mail_entwurf") -> list[dict]:
    return server._q("select payload, actor from activities where lead_id = %s and type = %s",
                     (lead, typ))


def _dateien() -> list[str]:
    ordner = medien.erzeugt_wurzel()
    return sorted(os.listdir(ordner)) if os.path.isdir(ordner) else []


def _nichts_entstanden(lead):
    assert _dateien() == []
    assert [d for d in _entwuerfe(lead) if d["status"] in ("pending", "approved")] == []
    assert _zuordnungen() == []
    assert _aktivitaeten(lead) == []


def _zeilen(h: str) -> list[str]:
    return re.findall(r"<tr>.*?</tr>", h, re.S)


# --- Mailtext --------------------------------------------------------------------------------

def test_mail_text():
    assert angebot_versand.mail_text("Probe Kontakt", NUMMER, date(2026, 4, 1)) == TEXT_GUELTIG
    assert angebot_versand.mail_text("Probe Kontakt", NUMMER, None) == (
        "Guten Tag Probe Kontakt,\n\nanbei erhalten Sie unser Angebot AN-2026-0001.\n\n"
        "Wenn Sie Fragen haben, antworten Sie einfach auf diese Mail.\n\nViele Grüße")
    for name in ("", None, "   "):
        text = angebot_versand.mail_text(name, NUMMER, None)
        assert text.startswith("Guten Tag,\n\n"), name
    assert "Es gilt" not in angebot_versand.mail_text("Probe", NUMMER, None)


# --- Knopf -----------------------------------------------------------------------------------

def test_knopf_nur_bei_gesendet(mensch, eingerichtet, monkeypatch):
    lead = _lead()
    staende = {"entwurf": "b" * 32, "gesendet": AID, "angenommen": "c" * 32, "abgelehnt": "d" * 32}
    _Abrechnung(monkeypatch, [_angebot(id=k, stand=s, nummer=f"AN-2026-000{i}")
                              for i, (s, k) in enumerate(staende.items(), start=1)])
    h = mensch.get(f"/kontakte/{lead}?reiter=angebote").text
    zeilen = _zeilen(h)
    for stand, kennung in staende.items():
        (zeile,) = [z for z in zeilen if kennung in z or f"AN-2026-000{list(staende).index(stand) + 1}" in z]
        mit = f'action="{WEG}"' in zeile
        assert mit is (stand == "gesendet"), stand
    (form,) = re.findall(rf'<form[^>]*action="{re.escape(WEG)}"[^>]*>.*?</form>', h, re.S)
    assert 'method="post"' in form
    assert f'<input type="hidden" name="angebot_id" value="{AID}">' in form
    assert f'<input type="hidden" name="lead_id" value="{lead}">' in form
    assert f'<input type="hidden" name="csrf" value="{ui.CSRF_TOKEN}">' in form
    assert "Angebot per Mail" in form
    assert "<script" not in h.lower()


def test_knopf_nicht_bei_abgelaufen_und_nicht_fuer_lesen(monkeypatch, leer, eingerichtet):
    lead = _lead()
    _Abrechnung(monkeypatch, [_angebot(anzeige_stand="abgelaufen")])
    c = _anmelden(monkeypatch)
    assert f'action="{WEG}"' not in c.get(f"/kontakte/{lead}?reiter=angebote").text
    _Abrechnung(monkeypatch, [_angebot()])
    lesen = _anmelden(monkeypatch, rolle="lesen")
    assert f'action="{WEG}"' not in lesen.get(f"/kontakte/{lead}?reiter=angebote").text
    ui.ANMELDE_BREMSE.update({"fehler": 0, "gesperrt_bis": 0.0})


# --- Klick -----------------------------------------------------------------------------------

def test_klick_legt_entwurf_an(mensch, eingerichtet, monkeypatch):
    lead = _lead()
    ab = _Abrechnung(monkeypatch, [_angebot()])
    r = _klick(mensch, lead)
    assert r.status_code == 303
    ziel = r.headers["location"]
    assert ziel.startswith(f"/kontakte/{lead}?") and "reiter=angebote" in ziel
    assert "gespeichert=angebot_mail" in ziel and ziel.endswith("#angebote")
    assert ab.gelesen == [lead]
    assert ab.gedruckt == [(AID, lead)]
    assert ab.html == [BLATT]

    (d,) = _entwuerfe(lead)
    assert (d["status"], d["channel"], d["recipient"]) == ("pending", "email", MAIL)
    assert d["subject"] == "Angebot AN-2026-0001"
    assert d["thema"] == "Angebot AN-2026-0001"
    assert d["media_ref"] == DATEI
    assert d["body"] == angebot_versand.mail_text("Probe Kontakt", NUMMER, date(2026, 4, 1))
    assert d["body"] == TEXT_GUELTIG
    for preis in ("€", "EUR", "1.234", "1234"):
        assert preis not in d["body"], preis

    assert _dateien() == [DATEI]
    with open(os.path.join(medien.erzeugt_wurzel(), DATEI), "rb") as f:
        assert f.read() == PDF

    (z,) = _zuordnungen()
    assert (str(z["draft_id"]), str(z["lead_id"]), z["angebot_id"], z["angebotsnummer"], z["datei"]) \
        == (str(d["id"]), lead, AID, NUMMER, DATEI)
    (akt,) = _aktivitaeten(lead)
    assert akt["payload"] == {"draft_id": str(d["id"]), "angebot_id": AID, "angebotsnummer": NUMMER}
    assert akt["actor"] == "human"
    # sales-mail darf genau dieses PDF an genau diesen Entwurf haengen.
    assert angebot_versand.zur_mail(str(d["id"])) == {"angebotsnummer": NUMMER, "datei": DATEI}

    # Der Hinweis auf dem Reiter.
    h = mensch.get(ziel).text
    assert "Entwurf liegt in der Freigabe." in h


def test_zweiter_klick_legt_keinen_zweiten_entwurf_an(mensch, eingerichtet, monkeypatch):
    lead = _lead()
    _Abrechnung(monkeypatch, [_angebot()])
    assert _klick(mensch, lead).status_code == 303
    r = _klick(mensch, lead)
    assert r.status_code == 303
    assert "gespeichert=angebot_mail_offen" in r.headers["location"]
    assert "Zu diesem Angebot wartet schon ein Entwurf." in mensch.get(r.headers["location"]).text
    assert len(_entwuerfe(lead)) == 1
    assert _dateien() == [DATEI]
    assert len(_zuordnungen()) == 1

    # Auch ein freigegebener Entwurf ist offen.
    server._q("update drafts set status = 'approved' where lead_id = %s", (lead,))
    assert "gespeichert=angebot_mail_offen" in _klick(mensch, lead).headers["location"]
    assert len(_entwuerfe(lead)) == 1

    # Nach rejected entsteht beim naechsten Klick ein neuer.
    server._q("update drafts set status = 'rejected' where lead_id = %s", (lead,))
    r = _klick(mensch, lead)
    assert "gespeichert=angebot_mail" in r.headers["location"]
    assert "angebot_mail_offen" not in r.headers["location"]
    staende = [d["status"] for d in _entwuerfe(lead)]
    assert staende == ["rejected", "pending"]
    assert _dateien() == sorted([DATEI, "Angebot-AN-2026-0001-2.pdf"])
    assert len(_zuordnungen()) == 2


def test_zwei_gleichzeitige_aufrufe_ergeben_einen_entwurf(leer):
    lead = _lead()
    schranke = threading.Barrier(2)
    ergebnisse: list = []

    def lauf():
        schranke.wait()
        ergebnisse.append(angebot_versand.entwurf_anlegen(lead, AID, NUMMER, date(2026, 4, 1), PDF))

    faeden = [threading.Thread(target=lauf) for _ in range(2)]
    for f in faeden:
        f.start()
    for f in faeden:
        f.join(30)
    assert len(ergebnisse) == 2
    neu = [e for e in ergebnisse if "draft_id" in e]
    offen = [e for e in ergebnisse if "offen" in e]
    assert len(neu) == 1 and len(offen) == 1, ergebnisse
    assert offen[0]["offen"] == neu[0]["draft_id"]
    assert len(_entwuerfe(lead)) == 1
    assert _dateien() == [DATEI]
    assert len(_zuordnungen()) == 1


def test_stand_wird_beim_klick_neu_gelesen(mensch, eingerichtet, monkeypatch):
    lead = _lead()
    for stand in ("angenommen", "abgelehnt", "zurueckgezogen", "entwurf"):
        ab = _Abrechnung(monkeypatch, [_angebot(stand=stand)])
        r = _klick(mensch, lead)
        assert r.status_code == 409, stand
        assert "Das Angebot steht nicht mehr auf „gesendet“." in r.text
        assert ab.gelesen == [lead]
        assert ab.gedruckt == []
        _nichts_entstanden(lead)
    # Ein Angebot, das es beim Kontakt nicht (mehr) gibt.
    ab = _Abrechnung(monkeypatch, [_angebot(id="e" * 32)])
    r = _klick(mensch, lead)
    assert r.status_code == 404
    assert "Angebot nicht gefunden." in r.text
    assert ab.gedruckt == []
    _nichts_entstanden(lead)


def test_ausfall_hinterlaesst_nichts(mensch, eingerichtet, monkeypatch):
    lead = _lead()
    faelle = [
        ("druck", 502, "Die Abrechnung ist gerade nicht erreichbar. Es ist nichts entstanden.",
         dict(druck_fehler=abrechnung_client.AbrechnungFehler("nicht_erreichbar"))),
        ("pdf", 502, "Das PDF ließ sich nicht erzeugen. Es ist nichts entstanden.",
         dict(pdf_fehler=kurs_pdf.PdfFehler("Die PDF-Erzeugung ist gerade nicht erreichbar."))),
        ("gross", 413, "Es ist nichts entstanden.",
         dict(pdf=b"%PDF" + b"0" * medien.ANGEBOT_PDF_MAX)),
    ]
    for name, status, text, art in faelle:
        _Abrechnung(monkeypatch, [_angebot()], **art)
        r = _klick(mensch, lead)
        assert r.status_code == status, name
        assert text in r.text, name
        assert "Zurück zum Reiter Angebote" in r.text
        _nichts_entstanden(lead)

    # Fehler beim Insert in angebot_mails: Datei weg, Entwurf rejected, keine Zeile.
    _Abrechnung(monkeypatch, [_angebot()])

    def kaputt(*a, **k):
        raise psycopg.errors.InsufficientPrivilege("Probe: kein Recht")

    monkeypatch.setattr(angebot_versand, "_zuordnung_eintragen", kaputt)
    r = _klick(mensch, lead)
    assert r.status_code == 500
    assert "Der Entwurf ließ sich nicht anlegen. Es ist nichts entstanden." in r.text
    assert "Probe: kein Recht" not in r.text
    _nichts_entstanden(lead)
    (d,) = _entwuerfe(lead)
    assert d["status"] == "rejected"


def test_ausfall_beim_commit_hinterlaesst_nichts(leer, monkeypatch):
    """Scheitert erst der Commit der Sperr-Transaktion, wird trotzdem aufgeraeumt."""
    lead = _lead()
    echt = angebot_versand._zuordnung_eintragen

    def verschoben(conn, *a):
        echt(conn, *a)
        # Eine aufgeschobene Bedingung, die erst beim Commit scheitert.
        conn.execute("create temp table probe_fk (id int primary key) on commit drop")
        conn.execute("create temp table probe_ref (id int references probe_fk (id) "
                     "deferrable initially deferred) on commit drop")
        conn.execute("insert into probe_ref values (1)")

    monkeypatch.setattr(angebot_versand, "_zuordnung_eintragen", verschoben)
    with pytest.raises(angebot_versand.AnlegenFehler) as f:
        angebot_versand.entwurf_anlegen(lead, AID, NUMMER, None, PDF)
    assert f.value.aufgeraeumt is True
    _nichts_entstanden(lead)
    assert [d["status"] for d in _entwuerfe(lead)] == ["rejected"]


def test_ohne_mailadresse_409(mensch, eingerichtet, monkeypatch):
    for mail in (None, "", "   "):
        lead = _lead(email=mail)
        ab = _Abrechnung(monkeypatch, [_angebot()])
        r = _klick(mensch, lead)
        assert r.status_code == 409
        assert "Dieser Kontakt hat keine Mailadresse. Bitte zuerst eintragen." in r.text
        assert ab.gelesen == [] and ab.gedruckt == []
        _nichts_entstanden(lead)


def test_sperren_greifen(mensch, eingerichtet, monkeypatch):
    # Verbotsliste
    lead = _lead()
    server._lead_sperren(lead, "test", "Probe-Widerruf")
    erwartet = json.loads(server._entwurf_erstellen(lead, "email", "x"))["fehler"]
    assert "Verbotsliste" in erwartet
    _Abrechnung(monkeypatch, [_angebot()])
    r = _klick(mensch, lead)
    assert r.status_code == 409
    assert ui._e(erwartet) in r.text
    _nichts_entstanden(lead)
    assert _entwuerfe(lead) == []

    # privat
    lead = _lead(email="probe2@example.org")
    json.loads(server.kontakt_privat_setzen(lead))
    erwartet = json.loads(server._entwurf_erstellen(lead, "email", "x"))["fehler"]
    assert "PRIVAT" in erwartet
    r = _klick(mensch, lead)
    assert r.status_code == 409
    assert ui._e(erwartet) in r.text
    _nichts_entstanden(lead)
    assert _entwuerfe(lead) == []


# --- Wachen ----------------------------------------------------------------------------------

def test_wachen(monkeypatch, leer, eingerichtet):
    lead = _lead()
    ab = _Abrechnung(monkeypatch, [_angebot()])
    daten = {"csrf": ui.CSRF_TOKEN, "lead_id": lead, "angebot_id": AID}

    # Ohne Sitzungsgeheimnis keine echte Anmeldung: dann entsteht nichts.
    monkeypatch.setattr(ui, "UI_SESSION_SECRET", "")
    offen = TestClient(ui.app, headers={"host": HOST_OK})
    r = offen.post(WEG, data=daten, follow_redirects=False)
    assert r.status_code == 403
    assert "Nur mit Anmeldung." in r.text

    c = _anmelden(monkeypatch)
    assert c.post(WEG, data={**daten, "csrf": "falsch"}, follow_redirects=False).status_code == 403
    assert c.post(WEG, data={k: v for k, v in daten.items() if k != "csrf"},
                  follow_redirects=False).status_code == 403
    assert _klick(c, lead, origin="https://fremd.example").status_code == 403
    assert _klick(c, lead, **{"sec-fetch-site": "cross-site"}).status_code == 403

    lesen = _anmelden(monkeypatch, rolle="lesen")
    assert _klick(lesen, lead).status_code == 403

    assert ab.gelesen == [] and ab.gedruckt == [] and ab.html == []
    _nichts_entstanden(lead)
    ui.ANMELDE_BREMSE.update({"fehler": 0, "gesperrt_bis": 0.0})


def test_weg_ist_post_und_gebunden():
    wege = {r.path: r for r in ui_angebote.routen(ui)}
    assert wege[WEG].methods == {"POST"}
    assert WEG in [getattr(r, "path", None) for r in ui.app.routes]


# --- Agent ------------------------------------------------------------------------------------

def test_agent_kann_angebot_nicht_setzen(leer):
    assert "angebot" not in inspect.signature(server.entwurf_erstellen).parameters
    assert "angebot" in inspect.signature(server._entwurf_erstellen).parameters
    lead = _lead(consent="existing_customer")
    assert medien.angebot_ablegen(NUMMER, PDF) == DATEI
    antwort = json.loads(server.entwurf_erstellen(lead, "email", "x", medien_datei=DATEI))
    assert antwort == {"fehler": medien.ANGEBOT_PDF_GESPERRT}
    assert _entwuerfe(lead) == []
    # Auch der Kern ohne Schalter nicht.
    antwort = json.loads(server._entwurf_erstellen(lead, "email", "x", medien_datei=DATEI))
    assert antwort == {"fehler": medien.ANGEBOT_PDF_GESPERRT}


def test_kern_prueft_kennung_und_nummer(leer):
    lead = _lead()
    assert "fehler" in angebot_versand.entwurf_anlegen(lead, "a-0001", NUMMER, None, PDF)
    assert "fehler" in angebot_versand.entwurf_anlegen(lead, AID, "AN-26-1", None, PDF)
    _nichts_entstanden(lead)


# --- Client: druck_holen ----------------------------------------------------------------------

class _Blattdienst:
    def __init__(self):
        self.anfragen: list[dict] = []
        self.antwort: tuple[int, bytes, dict] = (200, BLATT.encode("utf-8"),
                                                  {"Content-Type": "text/html; charset=utf-8"})
        dienst = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                dienst.anfragen.append({"pfad": self.path, "koepfe": dict(self.headers.items())})
                status, inhalt, koepfe = dienst.antwort
                self.send_response(status)
                for name, wert in koepfe.items():
                    self.send_header(name, wert)
                self.send_header("Content-Length", str(len(inhalt)))
                self.end_headers()
                self.wfile.write(inhalt)

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


@pytest.fixture
def blattdienst(tmp_path, monkeypatch):
    d = _Blattdienst()
    pfad = tmp_path / "schluessel"
    pfad.write_text("probe-schluessel-3Kd9", encoding="ascii")
    monkeypatch.setenv("ABRECHNUNG_SCHLUESSEL_DATEI", str(pfad))
    monkeypatch.setenv("ABRECHNUNG_URL", d.url)
    yield d
    d.server.shutdown()
    d.server.server_close()


def test_druck_holen(blattdienst):
    lead = "11111111-2222-3333-4444-555555555555"
    assert abrechnung_client.druck_holen(AID, lead) == BLATT
    (a,) = blattdienst.anfragen
    assert a["pfad"] == f"/v1/sales/angebote/{AID}/druck?kontakt_ref={lead}"
    assert a["koepfe"]["Authorization"] == "Bearer probe-schluessel-3Kd9"
    assert a["koepfe"]["Accept"] == "text/html"

    abrechnung_client.druck_holen("a/../b", "x&y=z")
    assert blattdienst.anfragen[-1]["pfad"] == "/v1/sales/angebote/a%2F..%2Fb/druck?kontakt_ref=x%26y%3Dz"


def test_druck_holen_fehlerbild(blattdienst, monkeypatch):
    def fehler():
        with pytest.raises(abrechnung_client.AbrechnungFehler) as f:
            abrechnung_client.druck_holen(AID, "k")
        for text in (str(f.value), repr(f.value.__cause__), repr(f.value.__context__)):
            assert "probe-schluessel-3Kd9" not in text
        return f.value

    for status, art in ((404, "abgelehnt"), (409, "abgelehnt"), (422, "abgelehnt"),
                        (403, "nicht_verbunden"), (503, "nicht_erreichbar"), (500, "unbekannt"),
                        (302, "unbekannt")):
        blattdienst.antwort = (status, b'{"fehler": "x"}', {"Content-Type": "application/json",
                                                             "Location": "http://127.0.0.1:1/"})
        assert fehler().art == art, status
    # 200, aber kein Blatt: JSON oder zu gross.
    blattdienst.antwort = (200, b'{"a": 1}', {"Content-Type": "application/json"})
    assert fehler().art == "unbekannt"
    monkeypatch.setattr(abrechnung_client, "DRUCK_MAX", 10)
    blattdienst.antwort = (200, BLATT.encode(), {"Content-Type": "text/html; charset=utf-8"})
    assert fehler().art == "unbekannt"
    monkeypatch.setenv("ABRECHNUNG_URL", "http://example.org")
    assert fehler().art == "nicht_verbunden"
