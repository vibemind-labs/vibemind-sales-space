"""„Vertrag unterschrieben“ am Reiter Angebote, danach `won` (Pipeline Teil D, Aufgabe 11).

Zwei Schritte: `/kontakte/angebote/vertrag` zeigt die vorausgefuellten Rechnungsdaten und
schreibt nichts, `/kontakte/angebote/vertrag-bestaetigen` liest die Angebote neu, prueft den
Stand und traegt den Vertrag in der Abrechnung ein. Danach setzt Sales den Kontakt in einer
eigenen Transaktion auf `won` (Entscheidung 12). `/kontakte/angebote/gewonnen` holt das nach.

Die Abrechnung ist hier eine Attrappe: `abrechnung_client.angebote` und
`abrechnung_client.vertrag_unterschreiben` werden ersetzt und zeichnen jeden Aufruf auf.
Alle Werte sind erfunden.
"""
import itertools
import os
import re

import psycopg
import pytest

os.environ["SALES_DB_SCHEMA"] = "sales_test"
import abrechnung_client  # noqa: E402
import server  # noqa: E402
import ui  # noqa: E402
import ui_angebote  # noqa: E402

from starlette.testclient import TestClient  # noqa: E402

HOST_OK = "127.0.0.1:8791"
AID = "a-0001"
VID = "v-0001"
NUMMER = "AN-2026-0001"
MAIL = "probe@example.org"

VORSCHLAG = {"kunde_steht_fest": False, "rechnungsname": "Probe GmbH", "anschrift": "Probeweg 1",
             "steuernummer": "DE000000000"}
KUNDE_FEST = {"kunde_steht_fest": True, "rechnungsname": "Probe Kunde AG",
              "anschrift": "Kundenweg 7", "steuernummer": "DE111111111"}

GEAENDERT = "Das Angebot hat sich seit dem Ansehen geändert. Nichts eingetragen."
UNKLAR = ("Die Abrechnung hat nicht geantwortet. Ob der Vertrag eingetragen ist, ist unklar: "
          "Reiter Angebote neu laden.")
KEIN_VERTRAG = "Zu diesem Angebot gibt es keinen Vertrag."

WEGE = ("/kontakte/angebote/vertrag", "/kontakte/angebote/vertrag-bestaetigen",
        "/kontakte/angebote/gewonnen")


@pytest.fixture(scope="session", autouse=True)
def schema_wache():
    assert server.SCHEMA == "sales_test"


@pytest.fixture
def leer():
    with server.pool.connection() as conn:
        conn.execute("truncate sales_test.activities, sales_test.drafts, "
                     "sales_test.termin_akten, sales_test.leads cascade")
    yield


def _anmelden(monkeypatch, rolle="freigeben"):
    """Ein angemeldeter Mensch - Muster aus test_abrechnung_angebote.py."""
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


_NUMMERN = itertools.count(810)


def _lead(status="meeting", email=MAIL) -> str:
    telefon = f"+4915100001{next(_NUMMERN)}"
    return str(server._q(
        "insert into leads (name, phone, email, source, status) values (%s, %s, %s, 'whatsapp', %s) "
        "returning id", ("Probe Kontakt", telefon, email, status))[0]["id"])


def _status(lead: str) -> str:
    return server._q("select status from leads where id = %s", (lead,))[0]["status"]


def _aktivitaeten(lead: str) -> list[dict]:
    return server._q("select type, payload, actor from activities where lead_id = %s "
                     "order by created_at, type", (lead,))


def _angebot(**k) -> dict:
    a = {"id": AID, "nummer": NUMMER, "stand": "angenommen", "anzeige_stand": "angenommen",
         "summe_cent": 123456, "gueltig_bis": "2026-12-31", "gesendet_am": "2026-12-01T09:00:00+00:00",
         "projekt_ref": "probe-projekt", "vertrag": None, "unterschreibbar": True,
         "vorschlag": dict(VORSCHLAG)}
    a.update(k)
    return a


def _mit_vertrag(weitergabe="erledigt") -> dict:
    return _angebot(unterschreibbar=False, vorschlag=None,
                    vertrag={"id": VID, "unterschrieben_am": "2026-12-08T09:00:00+00:00",
                             "weitergabe": weitergabe})


class _Abrechnung:
    """Ersetzt beide Aufrufe des Clients und zeichnet sie auf."""

    def __init__(self, monkeypatch, angebote, weitergabe="erledigt", fehler=None, lese_fehler=None):
        self.angebote = angebote
        self.weitergabe = weitergabe
        self.fehler = fehler
        self.lese_fehler = lese_fehler
        self.gelesen: list[str] = []
        self.vertraege: list[tuple] = []
        monkeypatch.setattr(abrechnung_client, "angebote", self._lesen)
        monkeypatch.setattr(abrechnung_client, "vertrag_unterschreiben", self._unterschreiben)

    def _lesen(self, lead_id):
        self.gelesen.append(lead_id)
        if self.lese_fehler is not None:
            raise self.lese_fehler
        return [dict(a) for a in self.angebote]

    def _unterschreiben(self, angebot_id, lead_id, wer, rechnungsdaten):
        self.vertraege.append((angebot_id, lead_id, wer, rechnungsdaten))
        if self.fehler is not None:
            raise self.fehler
        return {"vertrag": {"id": VID, "unterschrieben_am": "2026-12-08T09:00:00+00:00",
                            "weitergabe": self.weitergabe},
                "nummer": NUMMER, "kunde": {"rechnungsname": "Probe GmbH"},
                "weitergabe": self.weitergabe}


def _schritt1(client, lead, angebot_id=AID, **extra):
    daten = {"csrf": ui.CSRF_TOKEN, "lead_id": lead, "angebot_id": angebot_id, **extra}
    return client.post("/kontakte/angebote/vertrag", data=daten, follow_redirects=False)


def _formular2(lead, angebot=None, **k) -> dict:
    daten = {"csrf": ui.CSRF_TOKEN, "lead_id": lead, "angebot_id": AID,
             "stand": ui_angebote.stand_von(angebot or _angebot()),
             "rechnungsname": "Probe GmbH", "anschrift": "Probeweg 2", "mail": MAIL,
             "steuernummer": "DE000000000"}
    daten.update(k)
    return daten


def _schritt2(client, daten, **koepfe):
    return client.post("/kontakte/angebote/vertrag-bestaetigen", data=daten, headers=koepfe or None,
                       follow_redirects=False)


def _gewonnen(client, lead, angebot_id=AID, **koepfe):
    return client.post("/kontakte/angebote/gewonnen",
                       data={"csrf": ui.CSRF_TOKEN, "lead_id": lead, "angebot_id": angebot_id},
                       headers=koepfe or None, follow_redirects=False)


def _formulare(h: str, aktion: str) -> list[str]:
    return re.findall(rf'<form[^>]*action="{re.escape(aktion)}"[^>]*>.*?</form>', h, re.S)


# --- stand_von und Wege ----------------------------------------------------------------------

def test_stand_von():
    a = _angebot()
    s = ui_angebote.stand_von(a)
    assert re.fullmatch(r"[0-9a-f]{32}", s)
    assert ui_angebote.stand_von(dict(a)) == s
    # Felder ausserhalb der sechs aendern den Stand nicht ...
    assert ui_angebote.stand_von({**a, "gueltig_bis": "2027-01-31", "projekt_ref": "x"}) == s
    # ... jedes der sechs schon.
    for feld, wert in (("id", "a-2"), ("nummer", "AN-2026-0002"), ("stand", "gesendet"),
                       ("summe_cent", 123457), ("unterschreibbar", False),
                       ("vorschlag", {**VORSCHLAG, "anschrift": "Probeweg 3"})):
        assert ui_angebote.stand_von({**a, feld: wert}) != s, feld


def test_wege_sind_post():
    wege = {r.path: r for r in ui_angebote.routen(ui)}
    # Teil E (Aufgabe 5) haengt "Angebot per Mail" an dieselben Wege an (tests/test_angebot_mail_ui.py).
    assert sorted(wege) == sorted(WEGE + ("/kontakte/angebot-mail",))
    for r in wege.values():
        assert r.methods == {"POST"}
    pfade = [getattr(r, "path", None) for r in ui.app.routes]
    for weg in WEGE:
        assert weg in pfade


# --- Schritt 1 -------------------------------------------------------------------------------

def test_schritt1_zeigt_vorausgefuellte_felder(mensch, eingerichtet, monkeypatch):
    lead = _lead()
    ab = _Abrechnung(monkeypatch, [_angebot(id="a-andere", nummer="AN-2026-0009"), _angebot()])
    r = _schritt1(mensch, lead)
    assert r.status_code == 200
    h = r.text
    assert 'input name="rechnungsname" value="Probe GmbH"' in h
    assert "Probeweg 1" in h and 'name="anschrift"' in h
    assert 'input name="steuernummer" value="DE000000000"' in h
    assert f'input name="mail" value="{MAIL}"' in h
    assert f'<input type="hidden" name="stand" value="{ui_angebote.stand_von(_angebot())}">' in h
    assert f'<input type="hidden" name="csrf" value="{ui.CSRF_TOKEN}">' in h
    assert f'<input type="hidden" name="lead_id" value="{lead}">' in h
    assert f'<input type="hidden" name="angebot_id" value="{AID}">' in h
    assert "Erst mit ‚Bestätigen‘ wird der Vertrag eingetragen." in h
    (form,) = _formulare(h, "/kontakte/angebote/vertrag-bestaetigen")
    assert 'method="post"' in form
    assert NUMMER in h and "1.234,56 €" in h
    assert "<script" not in h.lower()
    assert ab.gelesen == [lead]
    assert ab.vertraege == []
    assert _aktivitaeten(lead) == []
    assert _status(lead) == "meeting"


def test_schritt1_fremdtext_escaped(mensch, eingerichtet, monkeypatch):
    lead = _lead(email=None)
    _Abrechnung(monkeypatch, [_angebot(nummer="<b>n</b>", vorschlag={
        **VORSCHLAG, "rechnungsname": '"><i>x</i>', "anschrift": "</textarea><u>a</u>"})])
    h = _schritt1(mensch, lead).text
    assert "<b>n</b>" not in h and "<i>x</i>" not in h and "<u>a</u>" not in h
    assert "&lt;b&gt;n&lt;/b&gt;" in h
    assert 'input name="mail" value=""' in h


def test_schritt1_kunde_steht_fest(mensch, eingerichtet, monkeypatch):
    lead = _lead()
    ab = _Abrechnung(monkeypatch, [_angebot(vorschlag=dict(KUNDE_FEST))])
    r = _schritt1(mensch, lead)
    assert r.status_code == 200
    h = r.text
    assert "Rechnungsdaten aus dem vorhandenen Kunden" in h
    for text in ("Probe Kunde AG", "Kundenweg 7", "DE111111111"):
        assert text in h
    for feld in ("rechnungsname", "anschrift", "mail", "steuernummer"):
        assert f'name="{feld}"' not in h, feld
    stand = ui_angebote.stand_von(_angebot(vorschlag=dict(KUNDE_FEST)))
    assert f'<input type="hidden" name="stand" value="{stand}">' in h
    assert ab.vertraege == []
    assert _aktivitaeten(lead) == []


def test_schritt1_nicht_mehr_unterschreibbar(mensch, eingerichtet, monkeypatch):
    lead = _lead()
    ab = _Abrechnung(monkeypatch, [_mit_vertrag()])
    r = _schritt1(mensch, lead)
    assert r.status_code == 409
    assert _formulare(r.text, "/kontakte/angebote/vertrag-bestaetigen") == []
    assert ab.vertraege == []
    assert _aktivitaeten(lead) == []


def test_schritt1_angebot_unbekannt(mensch, eingerichtet, monkeypatch):
    lead = _lead()
    ab = _Abrechnung(monkeypatch, [_angebot()])
    r = _schritt1(mensch, lead, angebot_id="a-fremd")
    assert r.status_code == 404
    assert "Angebot nicht gefunden." in r.text
    r = _schritt1(mensch, lead, angebot_id="")
    assert r.status_code == 404
    assert ab.vertraege == []


def test_schritt1_abrechnung_weg(mensch, eingerichtet, monkeypatch):
    lead = _lead()
    _Abrechnung(monkeypatch, [], lese_fehler=abrechnung_client.AbrechnungFehler("nicht_erreichbar"))
    r = _schritt1(mensch, lead)
    assert r.status_code == 503
    assert "Die Abrechnung ist gerade nicht erreichbar." in r.text


# --- Schritt 2 -------------------------------------------------------------------------------

def test_schritt2_bucht_vertrag_und_gewonnen(mensch, eingerichtet, monkeypatch):
    lead = _lead()
    ab = _Abrechnung(monkeypatch, [_angebot()])
    r = _schritt2(mensch, _formular2(lead))
    assert r.status_code == 200
    assert ab.vertraege == [(AID, lead, "mira", {"rechnungsname": "Probe GmbH",
                                                 "anschrift": "Probeweg 2", "mail": MAIL,
                                                 "steuernummer": "DE000000000"})]
    assert _status(lead) == "won"
    akt = _aktivitaeten(lead)
    assert [(a["type"], a["actor"]) for a in akt] == [("stufenwechsel", "human"),
                                                      ("vertrag_unterschrieben", "human")]
    assert akt[0]["payload"] == {"von": "termin", "nach": "gewonnen",
                                 "begruendung": f"Vertrag unterschrieben (Angebot {NUMMER})"}
    assert akt[1]["payload"] == {"angebot_id": AID, "angebot_nummer": NUMMER, "vertrag_id": VID,
                                 "weitergabe": "erledigt"}
    h = r.text
    assert "Vertrag eingetragen" in h
    assert "Der Kontakt steht jetzt auf gewonnen." in h
    assert "Weitergabe an Aufträge: erledigt" in h
    assert f'href="/kontakte/{lead}?reiter=angebote"' in h
    assert "<script" not in h.lower()


def test_schritt2_weitergabe_offen(mensch, eingerichtet, monkeypatch):
    lead = _lead()
    _Abrechnung(monkeypatch, [_angebot()], weitergabe="offen")
    r = _schritt2(mensch, _formular2(lead))
    assert r.status_code == 200
    assert "Weitergabe an Aufträge: offen, die Abrechnung holt sie nach" in r.text
    assert _aktivitaeten(lead)[-1]["payload"]["weitergabe"] == "offen"


def test_schritt2_weitergabe_abgelehnt(mensch, eingerichtet, monkeypatch):
    lead = _lead()
    _Abrechnung(monkeypatch, [_angebot()], weitergabe="abgelehnt")
    r = _schritt2(mensch, _formular2(lead))
    assert r.status_code == 200
    assert "Vertrag eingetragen" in r.text
    assert "Weitergabe an Aufträge: abgelehnt – bitte von Hand klären" in r.text
    assert _status(lead) == "won"
    (vertrag,) = [a for a in _aktivitaeten(lead) if a["type"] == "vertrag_unterschrieben"]
    assert vertrag["payload"]["weitergabe"] == "abgelehnt"


def test_schritt2_kunde_steht_fest_schickt_keine_daten(mensch, eingerichtet, monkeypatch):
    lead = _lead()
    angebot = _angebot(vorschlag=dict(KUNDE_FEST))
    ab = _Abrechnung(monkeypatch, [angebot])
    # Auch mitgeschickte Felder (gebasteltes Formular) gehen nicht mit.
    r = _schritt2(mensch, _formular2(lead, angebot))
    assert r.status_code == 200
    ((_, _, _, rechnungsdaten),) = ab.vertraege
    assert rechnungsdaten is None
    assert _status(lead) == "won"


def test_schritt2_schon_gewonnen(mensch, eingerichtet, monkeypatch):
    lead = _lead(status="won")
    _Abrechnung(monkeypatch, [_angebot()])
    r = _schritt2(mensch, _formular2(lead))
    assert r.status_code == 200
    assert "stand schon auf gewonnen" in r.text
    assert [a["type"] for a in _aktivitaeten(lead)] == ["vertrag_unterschrieben"]
    assert _status(lead) == "won"


def test_schritt2_stand_veraendert(mensch, eingerichtet, monkeypatch):
    lead = _lead()
    daten = _formular2(lead)
    # Ein Angebot mit Vertrag hat einen eigenen Text (T11-M1, test_schritt2_doppelklick_...).
    for jetzt in (_angebot(summe_cent=99900), _angebot(stand="gesendet")):
        ab = _Abrechnung(monkeypatch, [jetzt])
        r = _schritt2(mensch, daten)
        assert r.status_code == 409
        assert GEAENDERT in r.text
        assert ab.vertraege == []
    # Ein Stand aus einem anderen Angebot oder gar keiner gilt ebenso nicht.
    ab = _Abrechnung(monkeypatch, [_angebot()])
    for stand in ("", "0" * 32):
        r = _schritt2(mensch, {**daten, "stand": stand})
        assert r.status_code == 409
        assert GEAENDERT in r.text
    assert ab.vertraege == []
    assert _aktivitaeten(lead) == []
    assert _status(lead) == "meeting"


def _keine_spur(ab, lead):
    assert ab.vertraege == []
    assert _aktivitaeten(lead) == []
    assert _status(lead) == "meeting"


def test_schritt2_wachen(monkeypatch, leer, eingerichtet):
    lead = _lead()
    ab = _Abrechnung(monkeypatch, [_angebot()])
    daten = _formular2(lead)
    formulare = {"/kontakte/angebote/vertrag": {k: daten[k] for k in ("csrf", "lead_id", "angebot_id")},
                 "/kontakte/angebote/vertrag-bestaetigen": daten,
                 "/kontakte/angebote/gewonnen": {k: daten[k] for k in ("csrf", "lead_id", "angebot_id")}}

    # Ohne Sitzungsgeheimnis laeuft die Oberflaeche ohne Anmeldung: dann traegt niemand etwas ein.
    monkeypatch.setattr(ui, "UI_SESSION_SECRET", "")
    offen = TestClient(ui.app, headers={"host": HOST_OK})
    for weg, form in formulare.items():
        r = offen.post(weg, data=form, follow_redirects=False)
        assert r.status_code == 403, weg
        assert "Nur mit Anmeldung." in r.text

    c = _anmelden(monkeypatch)
    for weg, form in formulare.items():
        r = c.post(weg, data={**form, "csrf": "falsch"}, follow_redirects=False)
        assert r.status_code == 403, weg
        r = c.post(weg, data=form, headers={"origin": "https://fremd.example"}, follow_redirects=False)
        assert r.status_code == 403, weg
        r = c.post(weg, data=form, headers={"sec-fetch-site": "cross-site"}, follow_redirects=False)
        assert r.status_code == 403, weg

    lesen = _anmelden(monkeypatch, rolle="lesen")
    for weg, form in formulare.items():
        r = lesen.post(weg, data=form, follow_redirects=False)
        assert r.status_code == 403, weg
    assert ab.gelesen == []
    _keine_spur(ab, lead)
    ui.ANMELDE_BREMSE.update({"fehler": 0, "gesperrt_bis": 0.0})


def test_rolle_wache_im_weg():
    """Die vierte Wache steht auch im Weg selbst, nicht nur in der AnmeldeWache."""
    for rolle, darf in (("lesen", False), ("kalender", False), ("freigeben", True)):
        anfrage = type("A", (), {"scope": {"benutzer_rolle": rolle}})()
        assert ui_angebote._darf_aendern(anfrage) is darf, rolle


def test_schritt2_abrechnung_lehnt_ab(mensch, eingerichtet, monkeypatch):
    lead = _lead()
    ab = _Abrechnung(monkeypatch, [_angebot()],
                     fehler=abrechnung_client.AbrechnungFehler("abgelehnt", 404, "Angebot nicht gefunden."))
    r = _schritt2(mensch, _formular2(lead))
    assert r.status_code == 404
    assert "Angebot nicht gefunden." in r.text
    assert len(ab.vertraege) == 1
    assert _status(lead) == "meeting"
    assert _aktivitaeten(lead) == []

    ab.fehler = abrechnung_client.AbrechnungFehler("abgelehnt", 422, "<b>Rechnungsname</b> fehlt.")
    r = _schritt2(mensch, _formular2(lead))
    assert r.status_code == 422
    assert "&lt;b&gt;Rechnungsname&lt;/b&gt; fehlt." in r.text
    assert "<b>Rechnungsname</b>" not in r.text
    assert _status(lead) == "meeting"
    assert _aktivitaeten(lead) == []


def test_schritt2_ausgang_unklar(mensch, eingerichtet, monkeypatch):
    lead = _lead()
    ab = _Abrechnung(monkeypatch, [_angebot()],
                     fehler=abrechnung_client.AbrechnungFehler("nicht_erreichbar"))
    r = _schritt2(mensch, _formular2(lead))
    assert r.status_code == 503
    assert UNKLAR in r.text
    assert f'href="/kontakte/{lead}?reiter=angebote"' in r.text
    assert _status(lead) == "meeting"
    assert _aktivitaeten(lead) == []

    # Unerwartete Antwort nach dem Absenden: ebenso unklar, nichts in Sales.
    ab.fehler = abrechnung_client.AbrechnungFehler("unbekannt", 500)
    r = _schritt2(mensch, _formular2(lead))
    assert r.status_code == 502
    assert "Ob der Vertrag eingetragen ist, ist unklar" in r.text
    assert _status(lead) == "meeting"


def test_schritt2_lesen_scheitert(mensch, eingerichtet, monkeypatch):
    lead = _lead()
    ab = _Abrechnung(monkeypatch, [], lese_fehler=abrechnung_client.AbrechnungFehler("nicht_verbunden", 401))
    r = _schritt2(mensch, _formular2(lead))
    assert r.status_code == 503
    assert "Die Abrechnung ist nicht verbunden." in r.text
    assert "Nichts eingetragen." in r.text
    _keine_spur(ab, lead)


def test_schritt2_antwort_ohne_vertrag(mensch, eingerichtet, monkeypatch):
    """Eine Antwort 200 ohne Kennung des Vertrags: unklar, nichts in Sales."""
    lead = _lead()
    ab = _Abrechnung(monkeypatch, [_angebot()])
    monkeypatch.setattr(abrechnung_client, "vertrag_unterschreiben",
                        lambda *a: ab.vertraege.append(a) or {"weitergabe": "erledigt"})
    r = _schritt2(mensch, _formular2(lead))
    assert r.status_code == 502
    assert "Ob der Vertrag eingetragen ist, ist unklar" in r.text
    assert _status(lead) == "meeting"
    assert _aktivitaeten(lead) == []


def test_vertrag_ok_gewonnen_scheitert(mensch, eingerichtet, monkeypatch):
    lead = _lead()
    ab = _Abrechnung(monkeypatch, [_angebot()])

    def kaputt(*args, **kwargs):
        raise psycopg.OperationalError("verbindung weg")
    monkeypatch.setattr(ui_angebote, "gewonnen_buchen", kaputt)
    r = _schritt2(mensch, _formular2(lead))
    assert r.status_code == 200
    h = r.text
    assert "Vertrag eingetragen" in h
    assert "Der Kontakt konnte nicht auf gewonnen gesetzt werden." in h
    assert "verbindung weg" not in h
    (form,) = _formulare(h, "/kontakte/angebote/gewonnen")
    assert f'<input type="hidden" name="angebot_id" value="{AID}">' in form
    assert f'<input type="hidden" name="lead_id" value="{lead}">' in form
    assert f'<input type="hidden" name="csrf" value="{ui.CSRF_TOKEN}">' in form
    assert len(ab.vertraege) == 1
    assert _status(lead) == "meeting"


# --- gewonnen_buchen und Nachholen -----------------------------------------------------------

def test_gewonnen_buchen_direkt(leer):
    lead = _lead(status="contacted")
    with server.als_mensch():
        assert ui_angebote.gewonnen_buchen(lead, AID, NUMMER, VID, "offen") == "gesetzt"
        assert ui_angebote.gewonnen_buchen(lead, AID, NUMMER, VID, "offen") == "schon"
    akt = _aktivitaeten(lead)
    assert [(a["type"], a["actor"]) for a in akt] == [("stufenwechsel", "human"),
                                                      ("vertrag_unterschrieben", "human")]
    assert akt[0]["payload"]["von"] == "kontaktiert"
    assert _status(lead) == "won"


def test_gewonnen_nachholen(mensch, eingerichtet, monkeypatch):
    lead = _lead()
    ab = _Abrechnung(monkeypatch, [_mit_vertrag("offen")])
    r = _gewonnen(mensch, lead)
    assert r.status_code == 200
    assert "Der Kontakt steht jetzt auf gewonnen." in r.text
    assert f'href="/kontakte/{lead}?reiter=angebote"' in r.text
    assert _status(lead) == "won"
    r = _gewonnen(mensch, lead)
    assert r.status_code == 200
    assert "stand schon auf gewonnen" in r.text
    akt = _aktivitaeten(lead)
    assert [a["type"] for a in akt] == ["stufenwechsel", "vertrag_unterschrieben"]
    assert akt[0]["payload"] == {"von": "termin", "nach": "gewonnen",
                                 "begruendung": f"Vertrag unterschrieben (Angebot {NUMMER})"}
    assert akt[1]["payload"] == {"angebot_id": AID, "angebot_nummer": NUMMER, "vertrag_id": VID,
                                 "weitergabe": "offen"}
    assert {a["actor"] for a in akt} == {"human"}
    assert ab.vertraege == []

    ohne = _lead()
    _Abrechnung(monkeypatch, [_angebot()])
    r = _gewonnen(mensch, ohne)
    assert r.status_code == 409
    assert KEIN_VERTRAG in r.text
    assert _status(ohne) == "meeting"
    assert _aktivitaeten(ohne) == []

    r = _gewonnen(mensch, ohne, angebot_id="a-fremd")
    assert r.status_code == 409
    assert KEIN_VERTRAG in r.text
    assert _aktivitaeten(ohne) == []


def test_gewonnen_nach_gescheitertem_won(mensch, eingerichtet, monkeypatch):
    """Vertrag eingetragen, won scheiterte, Nachholen: genau eine Aktivitaet vertrag_unterschrieben."""
    lead = _lead()
    ab = _Abrechnung(monkeypatch, [_angebot()])
    echt = ui_angebote.gewonnen_buchen

    def kaputt(*args, **kwargs):
        raise psycopg.OperationalError("weg")
    monkeypatch.setattr(ui_angebote, "gewonnen_buchen", kaputt)
    assert _schritt2(mensch, _formular2(lead)).status_code == 200
    monkeypatch.setattr(ui_angebote, "gewonnen_buchen", echt)
    ab.angebote = [_mit_vertrag("erledigt")]
    assert _gewonnen(mensch, lead).status_code == 200
    assert _gewonnen(mensch, lead).status_code == 200
    assert [a["type"] for a in _aktivitaeten(lead)] == ["stufenwechsel", "vertrag_unterschrieben"]
    assert _status(lead) == "won"


def test_reiter_zeigt_gewonnen_nachholen(mensch, eingerichtet, monkeypatch):
    lead = _lead()
    _Abrechnung(monkeypatch, [_mit_vertrag()])
    r = mensch.get(f"/kontakte/{lead}?reiter=angebote")
    assert r.status_code == 200
    (form,) = _formulare(r.text, "/kontakte/angebote/gewonnen")
    assert ">Kontakt auf gewonnen setzen</button>" in form
    assert f'<input type="hidden" name="angebot_id" value="{AID}">' in form


# --- Korrekturwelle nach der Endpruefung (T7-M1, N1, T11-M1, T11-M4) --------------------------

SCHON_VERTRAG = "Dieses Angebot hat schon einen Vertrag."
NACHTRAGEN = "Vertrag am Kontakt nachtragen"


def test_stand_ohne_steuernummer_solange_kunde_offen():
    """T7-M1: die live gelesene Steuernummer ist nur ein Vorschlag, solange der Kunde nicht
    feststeht; gesendet wird das Formularfeld. Sie gehoert dann nicht in den Stand."""
    a = _angebot()
    s = ui_angebote.stand_von(a)
    for steuer in ("", "DE999999999", None):
        assert ui_angebote.stand_von({**a, "vorschlag": {**VORSCHLAG, "steuernummer": steuer}}) == s
    assert ui_angebote.stand_von({**a, "vorschlag": {k: v for k, v in VORSCHLAG.items()
                                                     if k != "steuernummer"}}) == s
    # Name, Anschrift und kunde_steht_fest bleiben im Stand.
    for feld, wert in (("rechnungsname", "Andere GmbH"), ("anschrift", "Probeweg 9"),
                       ("kunde_steht_fest", True)):
        assert ui_angebote.stand_von({**a, "vorschlag": {**VORSCHLAG, feld: wert}}) != s, feld
    # Steht der Kunde fest, ist die Steuernummer Teil des festgeschriebenen Empfaengers.
    fest = _angebot(vorschlag=dict(KUNDE_FEST))
    assert (ui_angebote.stand_von({**fest, "vorschlag": {**KUNDE_FEST, "steuernummer": "DE2"}})
            != ui_angebote.stand_von(fest))
    # Das Angebot selbst wird weiter geprueft.
    assert ui_angebote.stand_von({**a, "summe_cent": 1}) != s
    # Der Vorschlag des Aufrufers bleibt unveraendert.
    assert a["vorschlag"]["steuernummer"] == "DE000000000"


def test_schritt2_steuernummer_schwankt_kein_409(mensch, eingerichtet, monkeypatch):
    """T7-M1 ueber HTTP: pm-claw lieferte in Schritt 1 eine Steuernummer, in Schritt 2 keine."""
    lead = _lead()
    daten = _formular2(lead, _angebot(), steuernummer="DE000000000")
    ab = _Abrechnung(monkeypatch, [_angebot(vorschlag={**VORSCHLAG, "steuernummer": ""})])
    r = _schritt2(mensch, daten)
    assert r.status_code == 200, r.text
    ((_, _, _, rechnungsdaten),) = ab.vertraege
    assert rechnungsdaten["steuernummer"] == "DE000000000"
    assert _status(lead) == "won"


def test_reiter_vertrag_nachtragen_auch_bei_won(mensch, eingerichtet, monkeypatch):
    """N1: der Knopf haengt an der fehlenden Aktivitaet, nicht am Status des Kontakts."""
    lead = _lead(status="won")
    _Abrechnung(monkeypatch, [_mit_vertrag()])
    h = mensch.get(f"/kontakte/{lead}?reiter=angebote").text
    (form,) = _formulare(h, "/kontakte/angebote/gewonnen")
    assert f">{NACHTRAGEN}</button>" in form
    assert "Kontakt auf gewonnen setzen" not in h
    assert f'<input type="hidden" name="angebot_id" value="{AID}">' in form

    r = _gewonnen(mensch, lead)
    assert r.status_code == 200
    assert "stand schon auf gewonnen" in r.text
    assert "Der Vertrag steht jetzt am Kontakt." in r.text
    akt = _aktivitaeten(lead)
    assert [a["type"] for a in akt] == ["vertrag_unterschrieben"]
    assert akt[0]["payload"]["vertrag_id"] == VID
    assert _status(lead) == "won"

    # Ist die Aktivitaet gebucht, gibt es keinen Knopf mehr ...
    h = mensch.get(f"/kontakte/{lead}?reiter=angebote").text
    assert _formulare(h, "/kontakte/angebote/gewonnen") == []
    # ... und ein weiteres Nachholen bucht keine zweite.
    assert _gewonnen(mensch, lead).status_code == 200
    assert [a["type"] for a in _aktivitaeten(lead)] == ["vertrag_unterschrieben"]


def test_reiter_kein_knopf_wenn_vertrag_schon_gebucht(mensch, eingerichtet, monkeypatch):
    """N1: steht die Aktivitaet schon da (der Kontakt wurde danach woanders hingeschoben), bietet
    der Reiter kein Nachholen an."""
    lead = _lead()
    with server.als_mensch():
        ui_angebote.gewonnen_buchen(lead, AID, NUMMER, VID, "erledigt")
    server._q("update leads set status = 'meeting' where id = %s returning id", (lead,))
    _Abrechnung(monkeypatch, [_mit_vertrag()])
    h = mensch.get(f"/kontakte/{lead}?reiter=angebote").text
    assert _formulare(h, "/kontakte/angebote/gewonnen") == []
    assert "Vertrag seit 08.12.2026" in h


def test_schritt2_doppelklick_sagt_schon_vertrag(mensch, eingerichtet, monkeypatch):
    """T11-M1: der zweite Klick liest den Vertrag des ersten und sagt das."""
    lead = _lead()
    daten = _formular2(lead)
    ab = _Abrechnung(monkeypatch, [_angebot()])
    assert _schritt2(mensch, daten).status_code == 200
    ab.angebote = [_mit_vertrag()]
    r = _schritt2(mensch, daten)
    assert r.status_code == 409
    assert SCHON_VERTRAG in r.text
    assert GEAENDERT not in r.text
    assert "Nichts eingetragen." not in r.text
    # Der erste Klick hat die Aktivitaet gebucht: kein Knopf noetig.
    assert _formulare(r.text, "/kontakte/angebote/gewonnen") == []
    assert f'href="/kontakte/{lead}?reiter=angebote"' in r.text
    assert len(ab.vertraege) == 1
    assert [a["type"] for a in _aktivitaeten(lead)] == ["stufenwechsel", "vertrag_unterschrieben"]
    assert "<script" not in r.text.lower()


def test_schritt2_schon_vertrag_bietet_nachholen(mensch, eingerichtet, monkeypatch):
    """T11-M1: hat das Angebot einen Vertrag, aber Sales noch keine Aktivitaet (won scheiterte
    beim ersten Klick), bietet die Seite das Nachholen an."""
    lead = _lead()
    ab = _Abrechnung(monkeypatch, [_mit_vertrag()])
    r = _schritt2(mensch, _formular2(lead))
    assert r.status_code == 409
    assert SCHON_VERTRAG in r.text
    (form,) = _formulare(r.text, "/kontakte/angebote/gewonnen")
    assert ">Kontakt auf gewonnen setzen</button>" in form
    assert f'<input type="hidden" name="lead_id" value="{lead}">' in form
    assert f'<input type="hidden" name="csrf" value="{ui.CSRF_TOKEN}">' in form
    assert ab.vertraege == []
    _keine_spur(ab, lead)

    gewonnen = _lead(status="won")
    r = _schritt2(mensch, _formular2(gewonnen))
    (form,) = _formulare(r.text, "/kontakte/angebote/gewonnen")
    assert f">{NACHTRAGEN}</button>" in form


def test_schritt2_wer_getrimmt(monkeypatch, leer, eingerichtet):
    """T11-M4: `wer` geht ohne Rand-Leerzeichen hinaus; die Laenge prueft die Abrechnung."""
    import time
    monkeypatch.setattr(ui, "UI_SESSION_SECRET", "test-geheimnis-nur-fuer-die-suite")
    with server.pool.connection() as conn:
        conn.execute("truncate sales_test.benutzer cascade")
    server._q("insert into benutzer (name, rolle, passwort_hash, aktiv) values (%s,%s,%s,true)",
              ("  mira  ", "freigeben", ui._passwort_hashen("korrekt-pferd-9")))
    c = TestClient(ui.app, headers={"host": HOST_OK})
    c.cookies.set(ui.SITZUNG_COOKIE, ui._sitzung_bauen("  mira  ", time.time() + 600))
    lead = _lead()
    ab = _Abrechnung(monkeypatch, [_angebot()])
    r = _schritt2(c, _formular2(lead))
    assert r.status_code == 200, r.text
    ((_, _, wer, _),) = ab.vertraege
    assert wer == "mira"
