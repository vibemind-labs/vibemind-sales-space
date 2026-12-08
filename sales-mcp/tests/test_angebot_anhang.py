"""Angebots-PDFs: gesperrte Dateiart, Ablage, Message-ID und Versand (Pipeline Teil E, Aufgabe 4).

Entscheidung 6 im Plan: ein Angebots-PDF (`Angebot-AN-....pdf` in media-erzeugt) ist in Listen
verborgen, und `medien.pruefe_anhang` weist es ab, ausser der Aufrufer schaltet
`angebot_erlaubt=True`. sales-mail prueft vor dem Versand erneut, dass Datei und Entwurf in
`angebot_mails` zusammengehoeren, und setzt dann die Message-ID des Angebotsfadens
(Entscheidung 4).

Zwei Teile:
  * rein: Medienordner aus conftest (Temp), keine Datenbank.
  * Versand: sales_test plus eine SMTP-Attrappe auf 127.0.0.1 (wie test_mail_dispatch.py);
    `mail_dispatch._verbindung` ist auf eine blanke Verbindung zur Attrappe umgebogen.
Beispielwerte nur: probe@example.org, AN-2026-0001.
"""
import email
import os
import smtplib
import socketserver
import threading
import uuid

import psycopg
import pytest

os.environ["SALES_DB_SCHEMA"] = "sales_test"
import angebot_versand  # noqa: E402
import mail_dispatch  # noqa: E402
import medien  # noqa: E402
import server  # noqa: E402

NAME = "Angebot-AN-2026-0001.pdf"
PDF = b"%PDF-1.4 probe"


def _ins_erzeugt(name=NAME, inhalt=PDF):
    with open(os.path.join(medien.ERZEUGT_VERZEICHNIS, name), "wb") as f:
        f.write(inhalt)


# --- rein --------------------------------------------------------------------------------------

def test_angebots_pdf_ist_verborgen_und_gesperrt():
    _ins_erzeugt()
    assert medien.angebot_pdf(NAME) is True
    assert medien.verborgen(NAME) is True
    assert medien.pruefe_anhang(NAME) == (None, medien.ANGEBOT_PDF_GESPERRT)
    assert medien.pruefe_anhang(NAME, angebot_erlaubt=True) == (NAME, None)
    assert medien.pruefe(NAME) == (NAME, None)                      # Ansehen unter /medien/datei
    assert medien.ANGEBOT_PDF_GESPERRT == (
        "Ein Angebots-PDF geht nur mit der Angebots-Mail hinaus, für die es erzeugt wurde.")
    # nicht in Listen, nicht als neuer Name waehlbar
    assert NAME not in [n for n, _ in medien.liste()]
    assert NAME not in [n for n, _ in medien.liste(nur_anhaenge=True)]
    assert medien.pruefe_neuen_namen(NAME)[0] is None


@pytest.mark.parametrize("name, erwartet", [
    ("Angebot-AN-2026-0001.pdf", True),
    ("Angebot-AN-2026-123456789.pdf", True),
    ("Angebot-AN-2026-0001-2.pdf", True),
    ("Angebot-AN-2026-0001-999.pdf", True),
    ("Angebot-AN-2026-0001-1000.pdf", False),
    ("Angebot-AN-2026-001.pdf", False),
    ("angebot-AN-2026-0001.pdf", True),           # Gross/Klein egal: Windows-Bind-Mount
    ("angebot-an-2026-0001.PDF", True),
    ("ANGEBOT-AN-2026-0001-2.Pdf", True),
    ("Angebot-AN-2026-0001.pdf\n", False),
    ("Angebot-AN-２０２６-0001.pdf", False),
    ("Angebot.pdf", False),
    ("", False),
])
def test_muster_des_angebots_pdfs(name, erwartet):
    assert medien.angebot_pdf(name) is erwartet


def test_typangabe_von_nummer_aus_kopf():
    import inspect
    assert str(inspect.signature(angebot_versand.nummer_aus_kopf).parameters["references"].annotation) in (
        "list[str] | str", "'list[str] | str'")


def test_angebot_ablegen():
    assert medien.angebot_ablegen("AN-2026-0001", PDF) == NAME
    assert medien.angebot_ablegen("AN-2026-0001", PDF) == "Angebot-AN-2026-0001-2.pdf"
    with open(os.path.join(medien.erzeugt_wurzel(), NAME), "rb") as f:
        assert f.read() == PDF
    for nummer in ("../x", "AN-2026-001", "AN-2026-0001/../x", ""):
        with pytest.raises(ValueError):
            medien.angebot_ablegen(nummer, PDF)
    with pytest.raises(ValueError):
        medien.angebot_ablegen("AN-2026-0002", b"kein pdf")
    with pytest.raises(ValueError):
        medien.angebot_ablegen("AN-2026-0002", b"%PDF" + b"x" * (medien.ANGEBOT_PDF_MAX - 3))
    with pytest.raises(ValueError):
        medien.angebot_ablegen("AN-2026-0002", b"")
    assert medien.ANGEBOT_PDF_MAX == mail_dispatch.ANHANG_MAX_BYTES == 8 * 1024 * 1024
    # nichts Halbes liegen geblieben
    assert sorted(os.listdir(medien.erzeugt_wurzel())) == sorted([NAME, "Angebot-AN-2026-0001-2.pdf"])


def test_andere_schreibweise_ist_ebenso_verborgen_und_gesperrt():
    """Auf einem Dateisystem ohne Gross/Klein-Unterschied (Windows-Bind-Mount) ist das dieselbe Datei."""
    name = "angebot-an-2026-0001.PDF"
    _ins_erzeugt(name)
    assert medien.verborgen(name) is True
    assert medien.pruefe_anhang(name) == (None, medien.ANGEBOT_PDF_GESPERRT)
    assert medien.pruefe_neuen_namen(name)[0] is None
    assert name not in [n for n, _ in medien.liste()]


def test_angebot_ablegen_meidet_den_menschen_ordner():
    """pfad()/pruefe() lesen den Menschen-Ordner zuerst: dort belegte Namen nie vergeben."""
    menschen = medien.wurzel()
    with open(os.path.join(menschen, NAME), "wb") as f:
        f.write(b"%PDF alt")
    with open(os.path.join(menschen, "Angebot-AN-2026-0001-2.pdf"), "wb") as f:
        f.write(b"%PDF alt2")
    assert medien.angebot_ablegen("AN-2026-0001", PDF) == "Angebot-AN-2026-0001-3.pdf"
    with open(os.path.join(menschen, NAME), "rb") as f:
        assert f.read() == b"%PDF alt"
    assert medien.lies("Angebot-AN-2026-0001-3.pdf") == PDF


@pytest.mark.parametrize("ohne_hardlink", [False, True])
def test_angebot_ablegen_gleichzeitig_ueberschreibt_nie(monkeypatch, ohne_hardlink):
    if ohne_hardlink:
        def kein_link(*_a, **_kw):
            raise PermissionError("kein Hardlink auf diesem Dateisystem")
        monkeypatch.setattr(medien.os, "link", kein_link)
    anzahl = 12
    start = threading.Barrier(anzahl)
    namen, fehler = [None] * anzahl, []

    def ablegen(i):
        try:
            start.wait()
            namen[i] = medien.angebot_ablegen("AN-2026-0001", b"%PDF-" + str(i).encode())
        except Exception as e:                      # noqa: BLE001
            fehler.append(e)

    faeden = [threading.Thread(target=ablegen, args=(i,)) for i in range(anzahl)]
    for f in faeden:
        f.start()
    for f in faeden:
        f.join()
    assert fehler == []
    assert len(set(namen)) == anzahl
    for i, name in enumerate(namen):
        assert medien.lies(name) == b"%PDF-" + str(i).encode()
    # keine Zwischendateien liegen geblieben
    assert sorted(os.listdir(medien.erzeugt_wurzel())) == sorted(namen)


def test_message_id_und_erkennung():
    draft = str(uuid.uuid4())
    hexid = uuid.UUID(draft).hex
    assert angebot_versand.message_id("AN-2026-0001", draft, "Laden <post@example.org>") == (
        f"<angebot.AN-2026-0001.{hexid}@example.org>")
    assert angebot_versand.message_id("AN-2026-0001", draft, "post@example.org") == (
        f"<angebot.AN-2026-0001.{hexid}@example.org>")
    for ohne in ("", "Laden", "post@", None):
        assert angebot_versand.message_id("AN-2026-0001", draft, ohne) == (
            f"<angebot.AN-2026-0001.{hexid}@sales.invalid>")
    with pytest.raises(ValueError):
        angebot_versand.message_id("../x", draft, "post@example.org")

    kennung = f"<angebot.AN-2026-0001.{hexid}@example.org>"
    assert angebot_versand.nummer_aus_kopf(kennung, []) == "AN-2026-0001"
    assert angebot_versand.nummer_aus_kopf("", ["<x@kundin.test>", kennung]) == "AN-2026-0001"
    assert angebot_versand.nummer_aus_kopf("", f"<x@kundin.test> {kennung}") == "AN-2026-0001"
    assert angebot_versand.nummer_aus_kopf("", f"<x@kundin.test>\r\n {kennung}") == "AN-2026-0001"
    assert angebot_versand.nummer_aus_kopf(kennung.lower(), None) == "AN-2026-0001"
    assert angebot_versand.nummer_aus_kopf(f"<ANGEBOT.AN-2026-0001.{hexid}@EXAMPLE.ORG>", "") == "AN-2026-0001"
    assert angebot_versand.nummer_aus_kopf("<x@kundin.test>", ["<y@kundin.test>"]) is None
    assert angebot_versand.nummer_aus_kopf("<angebot.AN-2026-0001.123@example.org>", []) is None
    assert angebot_versand.nummer_aus_kopf("<vorher.angebot.AN-2026-0001." + hexid + "@x.org>", []) is None
    assert angebot_versand.nummer_aus_kopf("", "") is None

    assert angebot_versand.nummer_aus_betreff("AW: Angebot AN-2026-0001") == "AN-2026-0001"
    assert angebot_versand.nummer_aus_betreff("Re: Ihre Frage") is None
    assert angebot_versand.nummer_aus_betreff("XAN-2026-0001") is None
    assert angebot_versand.nummer_aus_betreff(None) is None


# --- Versand -----------------------------------------------------------------------------------

class _Attrappe:
    def __init__(self):
        self.mails = []
        self.sperre = threading.Lock()


ATTRAPPE = _Attrappe()


class _Handler(socketserver.StreamRequestHandler):
    """Genau so viel SMTP, wie smtplib fuer einen Versand braucht (wie test_mail_dispatch.py)."""

    def _sag(self, text: bytes):
        self.wfile.write(text + b"\r\n")
        self.wfile.flush()

    def handle(self):
        self._sag(b"220 attrappe.invalid ESMTP")
        while True:
            zeile = self.rfile.readline()
            if not zeile:
                return
            oben = zeile.decode("utf-8", "replace").strip().upper()
            if oben.startswith(("EHLO", "HELO")):
                self._sag(b"250-attrappe.invalid\r\n250-AUTH PLAIN\r\n250 HELP")
            elif oben.startswith("AUTH"):
                self._sag(b"235 2.7.0 Authentication successful")
            elif oben.startswith(("MAIL FROM", "RCPT TO", "RSET", "NOOP")):
                self._sag(b"250 2.0.0 Ok")
            elif oben == "DATA":
                self._sag(b"354 End data with <CR><LF>.<CR><LF>")
                rumpf = []
                while True:
                    z = self.rfile.readline()
                    if not z or z in (b".\r\n", b".\n"):
                        break
                    rumpf.append(z)
                with ATTRAPPE.sperre:
                    ATTRAPPE.mails.append(b"".join(rumpf).decode("utf-8", "replace"))
                self._sag(b"250 2.0.0 Ok: queued")
            elif oben == "QUIT":
                self._sag(b"221 2.0.0 Bye")
                return
            else:
                self._sag(b"502 5.5.2 Not implemented")


class _Dienst(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


@pytest.fixture(scope="module")
def attrappe():
    dienst = _Dienst(("127.0.0.1", 0), _Handler)
    threading.Thread(target=dienst.serve_forever, daemon=True).start()
    yield dienst.server_address[1]
    dienst.shutdown()


@pytest.fixture
def versand(attrappe, monkeypatch):
    assert server.SCHEMA == "sales_test"
    monkeypatch.setattr(mail_dispatch, "SMTP_HOST", "127.0.0.1")
    monkeypatch.setattr(mail_dispatch, "SMTP_PORT", attrappe)
    monkeypatch.setattr(mail_dispatch, "SMTP_USER", "attrappe@example.org")
    monkeypatch.setattr(mail_dispatch, "SMTP_PASSWORT", "ATTRAPPE")
    monkeypatch.setattr(mail_dispatch, "EMAIL_ABSENDER", "post@example.org")
    for name in ("SYSTEM_SMTP_HOST", "SYSTEM_SMTP_USER", "SYSTEM_SMTP_PASSWORT", "SYSTEM_ABSENDER"):
        monkeypatch.setattr(mail_dispatch, name, "")
    monkeypatch.setattr(mail_dispatch, "SENDE_PAUSE_S", 0.0)
    monkeypatch.setattr(mail_dispatch, "SMTP_TIMEOUT_S", 5.0)
    assert mail_dispatch.SMTP_HOST == "127.0.0.1"

    def _blank(identitaet=None):
        verbindung = smtplib.SMTP("127.0.0.1", attrappe, timeout=5.0)
        verbindung.ehlo()
        return verbindung

    monkeypatch.setattr(mail_dispatch, "_verbindung", _blank)
    monkeypatch.setattr(mail_dispatch, "_sent_moeglich", lambda: False)
    ATTRAPPE.mails.clear()
    with server.pool.connection() as conn:
        conn.execute("truncate sales_test.activities, sales_test.drafts, sales_test.leads cascade")
    yield


def _lead():
    return str(server._q(
        "insert into leads (name, email, source, enrichment, consent_status) values "
        "('Kundin Probe', 'probe@example.org', 'email', '{}'::jsonb, 'existing_customer') "
        "returning id")[0]["id"])


def _draft(lead_id, medien_ref=NAME, betreff="Angebot AN-2026-0001"):
    return str(server._q(
        "insert into drafts (lead_id, channel, recipient, subject, body, media_ref, status, "
        "approved_by, approved_at) values (%s, 'email', 'probe@example.org', %s, %s, %s, "
        "'approved', 'betreiber', now()) returning id",
        (lead_id, betreff, "Guten Tag,\n\nanbei erhalten Sie unser Angebot AN-2026-0001.", medien_ref))[0]["id"])


def _zuordnen(draft_id, lead_id, datei=NAME):
    server._q("insert into angebot_mails (draft_id, lead_id, angebot_id, angebotsnummer, datei) "
              "values (%s, %s, '0123456789abcdef0123456789abcdef', 'AN-2026-0001', %s) returning draft_id",
              (draft_id, lead_id, datei))


def _zeile(draft_id):
    return server._q("select status, error from drafts where id = %s", (draft_id,))[0]


def test_zur_mail_und_ist_angebots_entwurf(versand):
    lead = _lead()
    mit, ohne = _draft(lead), _draft(lead, medien_ref=None, betreff="Hallo")
    _zuordnen(mit, lead)
    assert angebot_versand.zur_mail(mit) == {"angebotsnummer": "AN-2026-0001", "datei": NAME}
    assert angebot_versand.ist_angebots_entwurf(mit) is True
    assert angebot_versand.zur_mail(ohne) is None
    assert angebot_versand.ist_angebots_entwurf(ohne) is False
    assert angebot_versand.zur_mail("kein-uuid") is None
    assert angebot_versand.ist_angebots_entwurf("") is False


def test_versand_mit_angebot_setzt_message_id(versand):
    _ins_erzeugt()
    lead = _lead()
    draft = _draft(lead)
    _zuordnen(draft, lead)

    assert mail_dispatch.verarbeite_draft(draft) == "gesendet"

    assert _zeile(draft)["status"] == "sent"
    assert len(ATTRAPPE.mails) == 1
    nachricht = email.message_from_string(ATTRAPPE.mails[0])
    erwartet = f"<angebot.AN-2026-0001.{uuid.UUID(draft).hex}@example.org>"
    assert nachricht["Message-ID"] == erwartet
    assert erwartet == angebot_versand.message_id("AN-2026-0001", draft, "post@example.org")
    assert len(nachricht.get_all("Message-ID")) == 1
    anhaenge = [t for t in nachricht.walk() if t.get_filename()]
    assert [t.get_filename() for t in anhaenge] == [NAME]
    assert anhaenge[0].get_payload(decode=True) == PDF


@pytest.mark.parametrize("zuordnung", [None, "Angebot-AN-2026-0001-2.pdf"])
def test_angebots_pdf_an_fremdem_entwurf_geht_nicht(versand, zuordnung):
    _ins_erzeugt()
    _ins_erzeugt("Angebot-AN-2026-0001-2.pdf")
    lead = _lead()
    draft = _draft(lead)
    if zuordnung:
        _zuordnen(draft, lead, datei=zuordnung)

    mail_dispatch.verarbeite_draft(draft)

    zeile = _zeile(draft)
    assert zeile["status"] == "failed"
    assert medien.ANGEBOT_PDF_GESPERRT in zeile["error"]
    assert ATTRAPPE.mails == []


def test_zuordnung_vergleicht_den_namen_exakt(versand):
    """Andere Schreibweise am Entwurf als in angebot_mails: gesperrt, nichts geht hinaus."""
    _ins_erzeugt("angebot-an-2026-0001.PDF")
    lead = _lead()
    draft = _draft(lead, medien_ref="angebot-an-2026-0001.PDF")
    _zuordnen(draft, lead)                       # datei = Angebot-AN-2026-0001.pdf

    mail_dispatch.verarbeite_draft(draft)

    zeile = _zeile(draft)
    assert zeile["status"] == "failed" and medien.ANGEBOT_PDF_GESPERRT in zeile["error"]
    assert ATTRAPPE.mails == []


def test_ohne_tabelle_gehen_normale_mails_und_angebots_pdfs_nicht(versand, monkeypatch):
    """Code vor dem Skript ausgerollt: angebot_mails fehlt. Dann darf sales-mail nicht stehen bleiben."""
    _ins_erzeugt()
    lead = _lead()
    normal = _draft(lead, medien_ref=None, betreff="Ihre Frage")
    angebot = _draft(lead)
    _zuordnen(angebot, lead)
    echt = server._q

    def ohne_tabelle(sql, params=()):
        if "angebot_mails" in sql:
            raise psycopg.errors.UndefinedTable('relation "angebot_mails" does not exist')
        return echt(sql, params)

    monkeypatch.setattr(angebot_versand.server, "_q", ohne_tabelle)
    assert angebot_versand.zur_mail(angebot) is None
    assert mail_dispatch.verarbeite_draft(normal) == "gesendet"
    mail_dispatch.verarbeite_draft(angebot)
    assert medien.ANGEBOT_PDF_GESPERRT in _zeile(angebot)["error"]
    assert len(ATTRAPPE.mails) == 1


def test_normale_mail_ohne_eigene_message_id(versand):
    lead = _lead()
    draft = _draft(lead, medien_ref=None, betreff="Ihre Frage")

    assert mail_dispatch.verarbeite_draft(draft) == "gesendet"

    nachricht = email.message_from_string(ATTRAPPE.mails[0])
    assert nachricht["Message-ID"] is None
    assert not nachricht.is_multipart()
