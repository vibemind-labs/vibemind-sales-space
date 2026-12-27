"""Die Prüfung der VibeMind-Anmeldung je Anfrage (`vibemind_anmeldung.py`), ohne Datenbank.

Zugangsdienst und Uhr sind gefälscht und kommen über `holen`, `rollen_holen` und `uhr` hinein; nur die Tests von
`organisationen_holen` sprechen echtes HTTP, mit einem kleinen Dienst auf 127.0.0.1.
"""
import base64
import hashlib
import http.server
import json
import logging
import socketserver
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

import vibemind_anmeldung as va
from spaces.zugang import einlass

ZUGANG = Path(__file__).resolve().parent.parent / "spaces" / "zugang"

# Gemessen am Original in vibemind-os, Commit e1329f73 (`git show e1329f73:spaces/zugang/<datei> | sha256sum`).
SHA_KOPIEN = {
    "einlass.py": "152b947c27667b2657ee9923c537d2af40c2d5a42506467aa5854bff85a0d274",
    "vertrauen.py": "575f0de8b34dd1d8aebb3ea124c1beb24e219f0eb01b913adfa4b666203f9de4",
}


@pytest.mark.parametrize("datei", sorted(SHA_KOPIEN))
def test_kopie_ist_unveraendert(datei):
    """Geändert wird nur das Original; hier wird danach neu kopiert und der Wert neu gemessen."""
    inhalt = (ZUGANG / datei).read_bytes().replace(b"\r\n", b"\n")
    assert hashlib.sha256(inhalt).hexdigest() == SHA_KOPIEN[datei]


# --- Gefälschter Zugangsdienst -----------------------------------------------------------------

MARKE = "eigene"
START = 1_800_000_000.0


def _wert(kennung: str) -> str:
    """Eine Anmeldung, wie die App sie mitschickt: drei Teile, Ablauf eine Stunde nach START."""
    rumpf = json.dumps({"sub": kennung, "exp": START + 3600}).encode()
    return "kopf." + base64.urlsafe_b64encode(rumpf).decode().rstrip("=") + ".unterschrift"


class Uhr:
    def __init__(self):
        self.jetzt = START

    def __call__(self):
        return self.jetzt


class Konto:
    def __init__(self, kennung, *, admin=False, betreiber=False):
        self.kennung, self.admin, self.betreiber = kennung, admin, betreiber
        self.art, self.mail = "member", kennung + "@beispiel.test"
        self.gesperrt, self.bereiche = False, ["sales"]
        self.in_der_liste = True     # steht die Marke in der Liste der Organisationen?


def rollen(konto) -> bytes:
    """Die Marke steht nie allein: Admin einer anderen zu sein darf nie zählen."""
    zeilen = [{"id": "1", "slug": "andere", "name": "A", "admin": True, "art": "marke", "via": "mitglied"}]
    if konto.in_der_liste:
        zeilen.append({"id": "2", "slug": MARKE, "name": "E", "admin": konto.admin, "art": "marke",
                       "via": "mitglied"})
    return json.dumps({"betreiber": konto.betreiber, "organizations": zeilen}).encode()


class Dienst:
    """Zugangsdienst im Speicher. `ausfall`: beide Wege scheitern; sonst nur der genannte."""

    def __init__(self, *konten):
        self.konten = {_wert(k.kennung): k for k in konten}
        self.ausfall = self.zugang_ausfall = self.rollen_ausfall = False
        self.rollen_antwort = None     # ersetzt die Antwort auf die Rollen-Frage
        self.gefragt, self.rollen_gefragt = [], []

    def holen(self, adresse, organisation, wert):
        self.gefragt.append((adresse, organisation, wert))
        if self.ausfall or self.zugang_ausfall:
            raise OSError("aus")
        konto = self.konten.get(wert)
        if konto is None:
            return 401, b"{}"
        wer = {"kind": konto.art, "id": konto.kennung}
        if konto.art == "member":
            wer["mail"] = konto.mail
        return 200, json.dumps({
            "organization": {"slug": organisation}, "subject": wer,
            "access": {"blocked": {"reason": "blocked"} if konto.gesperrt else None,
                       "spaces": konto.bereiche}}).encode()

    def rollen_holen(self, adresse, wert):
        self.rollen_gefragt.append((adresse, wert))
        if self.ausfall or self.rollen_ausfall:
            raise OSError("aus")
        if self.rollen_antwort is not None:
            return self.rollen_antwort
        return 200, rollen(self.konten[wert])


def bauen(dienst, stufe="scharf", *, uhr=None, holen=None, rollen_holen=None, **env):
    umgebung = {"VIBEMIND_ZUGANG_URL": "http://127.0.0.1:9", "VIBEMIND_ZUGANG_ORGANISATION": MARKE,
                "VIBEMIND_ZUGANG_STUFE_SALES": stufe, **env}
    return va.Anmeldung(umgebung, holen=holen or dienst.holen, rollen_holen=rollen_holen or dienst.rollen_holen,
                        uhr=uhr or Uhr())


def kopf(kennung: str) -> str:
    return "Bearer " + _wert(kennung)


def lesen(anmeldung, kennung="p1", marke=None):
    return anmeldung.pruefen(kopf(kennung), marke, False)


def schreiben(anmeldung, kennung="p1", marke=None):
    return anmeldung.pruefen(kopf(kennung), marke, True)


# Die festen Texte (Titel, Text)
KEIN_ZUGANG = ("Kein Zugang zu Sales",
               "Deine Anmeldung ist für Sales nicht freigeschaltet. Das ändert ein Admin in der Verwaltung.")
FEHLT = ("Anmeldung fehlt", "Die Anmeldung der App kam nicht an. Öffne den Reiter noch einmal.")
NICHT_PRUEFBAR = ("Anmeldung gerade nicht prüfbar",
                  "Der Zugangsdienst antwortet nicht. Nichts wurde getan. Versuche es gleich noch einmal.")
GESPERRT = ("Zugang gesperrt", "Dein Zugang ist gesperrt. Nichts wurde getan.")
KEINE_MARKE = ("Kein Sales für diese Marke",
               "Für die gewählte Marke gibt es hier noch kein Sales. Wechsle oben die Marke.")


GRUND = {KEINE_MARKE: "andere-marke", KEIN_ZUGANG: "kein-zugang", GESPERRT: "gesperrt",
         FEHLT: "nicht-angemeldet", NICHT_PRUEFBAR: "nicht-pruefbar"}


def abgelehnt(urteil, status, hinweis):
    assert urteil == va.Urteil("abgelehnt", None, status, *hinweis, GRUND[hinweis])


EIGENE = va.Urteil("eigene")


# --- Stufen und Köpfe --------------------------------------------------------------------------

@pytest.mark.parametrize("stufe", ["", "aus"])
def test_aus_ignoriert_alles(stufe):
    dienst = Dienst(Konto("p1", admin=True))
    anmeldung = bauen(dienst, stufe)
    assert anmeldung.stufe == "aus"
    assert lesen(anmeldung) == EIGENE
    assert schreiben(anmeldung, marke="andere") == EIGENE
    assert dienst.gefragt == dienst.rollen_gefragt == []


@pytest.mark.parametrize("stufe", ["melden", "scharf"])
def test_ohne_koepfe_gilt_die_eigene(stufe):
    dienst = Dienst()
    assert bauen(dienst, stufe).pruefen(None, None, True) == EIGENE
    # auch ohne Einstellungen: wer ohne VibeMind kommt, merkt davon nichts
    assert bauen(dienst, stufe, VIBEMIND_ZUGANG_URL="").pruefen(None, None, False) == EIGENE
    assert dienst.gefragt == []


@pytest.mark.parametrize("env", [{"VIBEMIND_ZUGANG_URL": ""}, {"VIBEMIND_ZUGANG_ORGANISATION": ""}])
def test_fehlende_einstellungen(env):
    dienst = Dienst(Konto("p1", admin=True))
    for koepfe in ((kopf("p1"), None), (None, MARKE), (kopf("p1"), MARKE)):
        abgelehnt(bauen(dienst, **env).pruefen(*koepfe, False), 503, NICHT_PRUEFBAR)
        assert bauen(dienst, "melden", **env).pruefen(*koepfe, False) == EIGENE
    assert dienst.gefragt == dienst.rollen_gefragt == []


def test_unbekannte_stufe_gilt_als_scharf():
    anmeldung = bauen(Dienst(), "schraf")
    assert anmeldung.stufe == "scharf"
    abgelehnt(lesen(anmeldung, "niemand"), 401, FEHLT)


# --- Wer es ist --------------------------------------------------------------------------------

def test_admin_und_mitglied():
    dienst = Dienst(Konto("p1", admin=True), Konto("p2"))
    anmeldung = bauen(dienst)
    assert lesen(anmeldung, marke=MARKE) == va.Urteil(
        "person", va.Person("p1", "p1@beispiel.test", admin=True, betreiber=False))
    for schreibend in (False, True):
        person = anmeldung.pruefen(kopf("p2"), None, schreibend).person
        assert (person.konto, person.admin, person.betreiber) == ("p2", False, False)
    assert dienst.gefragt[0] == ("http://127.0.0.1:9", MARKE, _wert("p1"))
    assert dienst.rollen_gefragt[0] == ("http://127.0.0.1:9", _wert("p1"))


def test_betreiber_ohne_mitgliedschaft_admin():
    konto = Konto("p1", betreiber=True)
    anmeldung = bauen(Dienst(konto))
    person = lesen(anmeldung).person
    assert (person.betreiber, person.admin) == (True, False)
    konto.in_der_liste = False       # die Marke fehlt ganz, Admin ist die Person nur in der anderen
    person = schreiben(anmeldung).person
    assert (person.betreiber, person.admin) == (True, False)


def test_ohne_mail():
    konto = Konto("p1")
    konto.mail = None
    assert lesen(bauen(Dienst(konto))).person.mail == ""


def test_mail_steht_in_keiner_darstellung():
    assert "beispiel.test" not in repr(lesen(bauen(Dienst(Konto("p1")))))


def test_dienst_schluessel_nie():
    konto = Konto("k1", admin=True)
    konto.art = "key"
    dienst = Dienst(konto)
    anmeldung = bauen(dienst)
    for schreibend in (False, True):
        abgelehnt(anmeldung.pruefen("Bearer vmk_x", None, schreibend), 403, KEIN_ZUGANG)
    assert dienst.gefragt == []
    for schreibend in (False, True):
        abgelehnt(anmeldung.pruefen(kopf("k1"), None, schreibend), 403, KEIN_ZUGANG)
    assert dienst.rollen_gefragt == []


def test_gesperrt_und_bereich_fehlt():
    gesperrt, ohne = Konto("p1", admin=True), Konto("p2", admin=True)
    gesperrt.gesperrt, ohne.bereiche = True, ["marketing"]
    anmeldung = bauen(Dienst(gesperrt, ohne))
    for schreibend in (False, True):
        abgelehnt(anmeldung.pruefen(kopf("p1"), None, schreibend), 403, GESPERRT)
        abgelehnt(anmeldung.pruefen(kopf("p2"), None, schreibend), 403, KEIN_ZUGANG)


def test_andere_marke():
    dienst = Dienst(Konto("p1", admin=True))
    anmeldung = bauen(dienst, VIBEMIND_ZUGANG_UEBER="oben")
    abgelehnt(lesen(anmeldung, marke="andere"), 403, KEINE_MARKE)
    abgelehnt(schreiben(anmeldung, marke="andere"), 403, KEINE_MARKE)
    assert dienst.gefragt == dienst.rollen_gefragt == []


@pytest.mark.parametrize("marke", ["../x", "", "EIGENE", "eigene "])
def test_ungueltiger_markenkopf(marke):
    dienst = Dienst(Konto("p1", admin=True))
    abgelehnt(lesen(bauen(dienst), marke=marke), 403, KEINE_MARKE)
    assert dienst.gefragt == []


def test_marke_ohne_anmeldung():
    dienst = Dienst()
    abgelehnt(bauen(dienst).pruefen(None, MARKE, False), 401, FEHLT)
    assert bauen(dienst, "melden").pruefen(None, MARKE, False) == EIGENE


@pytest.mark.parametrize("wert", ["", "Bearer", "Basic abc", "Bearer a b", "Bearer ä", "Bearer " + "x" * 9000])
def test_unbrauchbarer_wert(wert):
    dienst = Dienst()
    abgelehnt(bauen(dienst).pruefen(wert, None, True), 401, FEHLT)
    assert dienst.gefragt == []


def test_unbekannter_wert():
    abgelehnt(lesen(bauen(Dienst()), "niemand"), 401, FEHLT)


# --- Sperre und Entzug -------------------------------------------------------------------------

def test_sperre_wirkt_beim_schreiben_sofort():
    konto = Konto("p1", admin=True)
    anmeldung = bauen(Dienst(konto))
    assert lesen(anmeldung).art == schreiben(anmeldung).art == "person"
    konto.gesperrt = True
    abgelehnt(schreiben(anmeldung), 403, GESPERRT)


def test_sperre_wirkt_beim_lesen_nach_5s():
    konto, uhr = Konto("p1"), Uhr()
    dienst = Dienst(konto)
    anmeldung = bauen(dienst, uhr=uhr)
    assert lesen(anmeldung).art == "person"
    konto.gesperrt = True
    uhr.jetzt = START + 4.9
    assert lesen(anmeldung).art == "person"
    assert (len(dienst.gefragt), len(dienst.rollen_gefragt)) == (1, 1)     # wirklich gemerkt
    uhr.jetzt = START + 5
    abgelehnt(lesen(anmeldung), 403, GESPERRT)


def test_admin_entzug_wirkt_beim_schreiben_sofort():
    konto = Konto("p1", admin=True, betreiber=True)
    anmeldung = bauen(Dienst(konto))
    assert lesen(anmeldung).person.admin and schreiben(anmeldung).person.admin
    konto.admin = konto.betreiber = False
    # die neuere Antwort gilt danach auch beim Lesen, noch in derselben Sekunde
    for person in (schreiben(anmeldung).person, lesen(anmeldung).person):
        assert (person.admin, person.betreiber) == (False, False)


def test_admin_entzug_wirkt_beim_lesen_nach_5s():
    konto, uhr = Konto("p1", admin=True), Uhr()
    anmeldung = bauen(Dienst(konto), uhr=uhr)
    assert lesen(anmeldung).person.admin
    konto.admin = False
    uhr.jetzt = START + 4.9
    assert lesen(anmeldung).person.admin
    uhr.jetzt = START + 5
    assert not lesen(anmeldung).person.admin


def test_uhr_springt_zurueck():
    konto, uhr = Konto("p1", admin=True), Uhr()
    anmeldung = bauen(Dienst(konto), uhr=uhr)
    assert lesen(anmeldung).person.admin
    konto.admin = False
    uhr.jetzt = START - 100
    assert not lesen(anmeldung).person.admin


# --- Ausfall -----------------------------------------------------------------------------------

@pytest.mark.parametrize("admin", [True, False])
def test_ausfall_lesen_ja_schreiben_nein(admin):
    uhr = Uhr()
    dienst = Dienst(Konto("p1", admin=admin))
    anmeldung = bauen(dienst, uhr=uhr)
    # beide Wege haben eine gute Antwort im Gedächtnis
    assert lesen(anmeldung).person.admin is admin
    assert schreiben(anmeldung).person.admin is admin
    dienst.ausfall = True
    for spaeter in (0, 4, 5, 7, 11, 1800):
        uhr.jetzt = START + spaeter
        assert lesen(anmeldung).person == va.Person("p1", "p1@beispiel.test", admin, False)
        abgelehnt(schreiben(anmeldung), 503, NICHT_PRUEFBAR)
    uhr.jetzt = START + 3600     # die Anmeldung selbst ist abgelaufen
    abgelehnt(lesen(anmeldung), 503, NICHT_PRUEFBAR)


def test_ausfall_ohne_vorherige_antwort():
    dienst = Dienst(Konto("p1"))
    dienst.ausfall = True
    anmeldung = bauen(dienst)
    abgelehnt(lesen(anmeldung), 503, NICHT_PRUEFBAR)
    abgelehnt(schreiben(anmeldung), 503, NICHT_PRUEFBAR)


def test_nur_die_auskunft_faellt_aus():
    """Eine Änderung nutzt nie die alte Antwort zum Zugang, auch wenn die Rolle frisch zu haben wäre."""
    dienst = Dienst(Konto("p1", admin=True))
    anmeldung = bauen(dienst)
    assert schreiben(anmeldung).person.admin
    dienst.zugang_ausfall = True
    abgelehnt(schreiben(anmeldung), 503, NICHT_PRUEFBAR)
    assert len(dienst.rollen_gefragt) == 1


@pytest.mark.parametrize("wie", ["fehler", 500, 404, 302])
def test_nur_die_rollen_fallen_aus(wie):
    uhr = Uhr()
    dienst = Dienst(Konto("p1", admin=True), Konto("p2", admin=True))
    anmeldung = bauen(dienst, uhr=uhr)
    assert lesen(anmeldung).person.admin
    if wie == "fehler":
        dienst.rollen_ausfall = True
    else:
        dienst.rollen_antwort = (wie, rollen(Konto("p1", admin=True)))
    uhr.jetzt = START + 60
    assert lesen(anmeldung).person.admin                                 # letzte bekannte Rolle
    abgelehnt(schreiben(anmeldung), 503, NICHT_PRUEFBAR)
    abgelehnt(lesen(anmeldung, "p2"), 503, NICHT_PRUEFBAR)               # nie die Rolle von jemand anderem


def test_rollen_ausfall_macht_beim_lesen_eine_pause():
    uhr = Uhr()
    dienst = Dienst(Konto("p1", admin=True))
    anmeldung = bauen(dienst, uhr=uhr)
    assert lesen(anmeldung).person.admin
    dienst.rollen_ausfall = True
    for spaeter, fragen in ((60, 2), (60, 2), (64.9, 2), (65, 3)):
        uhr.jetzt = START + spaeter
        assert lesen(anmeldung).person.admin
        assert len(dienst.rollen_gefragt) == fragen
    abgelehnt(schreiben(anmeldung), 503, NICHT_PRUEFBAR)         # eine Änderung fragt trotz Pause
    assert len(dienst.rollen_gefragt) == 4
    dienst.rollen_ausfall = False
    assert schreiben(anmeldung).person.admin


def test_gescheiterte_fragen_geben_ihren_platz_frei():
    dienst = Dienst(Konto("p1", admin=True))
    anmeldung = bauen(dienst)
    for weg in ("zugang_ausfall", "rollen_ausfall"):
        setattr(dienst, weg, True)
        for _ in range(einlass.GLEICHZEITIG_MAX + 1):
            abgelehnt(schreiben(anmeldung), 503, NICHT_PRUEFBAR)
        setattr(dienst, weg, False)
        assert schreiben(anmeldung).person.admin


def test_sperre_beim_schreiben_ueberlebt_den_ausfall():
    """Wer beim Schreiben schon abgelehnt war, kommt im Ausfall nicht über die ältere Antwort des Lesens hinein."""
    konto, uhr = Konto("p1", admin=True), Uhr()
    dienst = Dienst(konto)
    anmeldung = bauen(dienst, uhr=uhr)
    assert lesen(anmeldung).art == "person"
    konto.gesperrt = True
    abgelehnt(schreiben(anmeldung), 403, GESPERRT)
    abgelehnt(lesen(anmeldung), 403, GESPERRT)
    dienst.ausfall = True
    for spaeter in (0, 6, 60):
        uhr.jetzt = START + spaeter
        abgelehnt(lesen(anmeldung), 503, NICHT_PRUEFBAR)
    dienst.ausfall = konto.gesperrt = False
    uhr.jetzt = START + 120
    assert lesen(anmeldung).person.admin                                 # Sperre aufgehoben
    zahl = len(dienst.gefragt)
    for _ in range(3):
        assert lesen(anmeldung).person.admin
    assert len(dienst.gefragt) <= zahl + 1                               # und das Lesen merkt sich wieder


# --- Die Antwort zu den Rollen -----------------------------------------------------------------

def _antwort(betreiber=True, **felder) -> bytes:
    return json.dumps({"betreiber": betreiber,
                       "organizations": [{"slug": MARKE, "admin": True, **felder}]}).encode()


@pytest.mark.parametrize("koerper", [
    b"", b"kein json", b"\xff\xfe", b"[" * 60000, b"[]", b"null", b'"admin"', b"{}",
    b'{"betreiber": true}',
    b'{"organizations": [{"slug": "eigene", "admin": true}]}',
    b'{"betreiber": true, "organizations": null}',
    b'{"betreiber": true, "organizations": {"eigene": {"slug": "eigene", "admin": true}}}',
    b'{"betreiber": true, "organizations": ["eigene"]}',
    b'{"betreiber": true, "organizations": [{"slug": "eigene"}]}',
    _antwort(betreiber="true"), _antwort(betreiber=1), _antwort(slug=None), _antwort(admin="true"), _antwort(admin=1),
])
def test_unlesbare_rollen_antwort(koerper):
    uhr = Uhr()
    dienst = Dienst(Konto("p1", admin=True))
    dienst.rollen_antwort = (200, koerper)
    anmeldung = bauen(dienst, uhr=uhr)
    abgelehnt(lesen(anmeldung), 503, NICHT_PRUEFBAR)
    abgelehnt(schreiben(anmeldung), 503, NICHT_PRUEFBAR)
    # auch eine früher gute Antwort hilft dann nicht: der Dienst ist ja da
    dienst.rollen_antwort = None
    assert lesen(anmeldung).person.admin
    dienst.rollen_antwort = (200, koerper)
    uhr.jetzt = START + 60
    abgelehnt(lesen(anmeldung), 503, NICHT_PRUEFBAR)


@pytest.mark.parametrize("status, hinweis", [(401, FEHLT), (403, KEIN_ZUGANG)])
def test_abgelehnte_rollen_frage_vergisst_die_rolle(status, hinweis):
    uhr = Uhr()
    dienst = Dienst(Konto("p1", admin=True))
    anmeldung = bauen(dienst, uhr=uhr)
    assert lesen(anmeldung).person.admin
    dienst.rollen_antwort = (status, rollen(Konto("p1", admin=True)))
    abgelehnt(schreiben(anmeldung), status, hinweis)
    abgelehnt(lesen(anmeldung), status, hinweis)
    dienst.ausfall = True
    uhr.jetzt = START + 60
    abgelehnt(lesen(anmeldung), 503, NICHT_PRUEFBAR)


# --- Viele Anfragen zugleich -------------------------------------------------------------------

def festhalten(holen):
    """`holen`, dessen erste Antwort schon feststeht, aber erst nach `weiter.set()` zurückkommt."""
    unterwegs, weiter = threading.Event(), threading.Event()

    def gehalten(*frage):
        antwort = holen(*frage)
        if not unterwegs.is_set():
            unterwegs.set()
            assert weiter.wait(10)
        return antwort

    return gehalten, unterwegs, weiter


def test_aenderung_nutzt_keine_frage_von_vorher():
    konto = Konto("p1", admin=True)
    dienst = Dienst(konto)
    holen, unterwegs, weiter = festhalten(dienst.holen)
    anmeldung = bauen(dienst, holen=holen)
    with ThreadPoolExecutor(2) as pool:
        erste = pool.submit(schreiben, anmeldung)            # ihre Frage läuft, die Antwort ist noch "erlaubt"
        assert unterwegs.wait(10)
        konto.gesperrt = True
        zweite = pool.submit(schreiben, anmeldung)
        time.sleep(0.2)                                      # die zweite ist sicher in pruefen
        weiter.set()
        abgelehnt(zweite.result(10), 403, GESPERRT)
        assert erste.result(10).art == "person"              # sie begann vor der Sperre


@pytest.mark.parametrize("gehalten", ["holen", "rollen_holen"])
def test_sperre_waehrend_des_ersten_lesens_ueberlebt_den_ausfall(gehalten):
    konto, uhr = Konto("p1", admin=True), Uhr()
    dienst = Dienst(konto)
    holen, unterwegs, weiter = festhalten(getattr(dienst, gehalten))
    anmeldung = bauen(dienst, uhr=uhr, **{gehalten: holen})
    with ThreadPoolExecutor(1) as pool:
        frueh = pool.submit(lesen, anmeldung)
        assert unterwegs.wait(10)
        konto.gesperrt = True
        abgelehnt(schreiben(anmeldung), 403, GESPERRT)
        weiter.set()
        frueh.result(10)                                     # begann vor der Sperre, beides ist recht
    abgelehnt(lesen(anmeldung), 403, GESPERRT)
    dienst.ausfall = True
    uhr.jetzt = START + 60
    abgelehnt(lesen(anmeldung), 503, NICHT_PRUEFBAR)


def test_rollen_fragen_haben_zeitgrenze_und_hoechstzahl(monkeypatch):
    monkeypatch.setattr(va, "ZEITGRENZE_S", 0.3)
    hoechstens = einlass.GLEICHZEITIG_MAX
    konten = [Konto(f"p{i}", admin=True) for i in range(hoechstens + 4)]
    dienst, weiter = Dienst(*konten), threading.Event()

    def rollen_holen(adresse, wert):
        antwort = dienst.rollen_holen(adresse, wert)
        assert weiter.wait(10)
        return antwort

    anmeldung = bauen(dienst, rollen_holen=rollen_holen)
    with ThreadPoolExecutor(len(konten)) as pool:
        for urteil in pool.map(lambda k: lesen(anmeldung, k.kennung), konten):
            abgelehnt(urteil, 503, NICHT_PRUEFBAR)
    assert len(dienst.rollen_gefragt) == hoechstens          # der Rest bekam keinen Platz
    abgelehnt(schreiben(anmeldung), 503, NICHT_PRUEFBAR)
    assert len(dienst.rollen_gefragt) == hoechstens
    dienst.rollen_ausfall = True
    weiter.set()
    for konto in konten:                                     # die verspäteten Antworten sind verfallen
        abgelehnt(lesen(anmeldung, konto.kennung), 503, NICHT_PRUEFBAR)
    dienst.rollen_ausfall = False
    assert schreiben(anmeldung).person.admin                 # und die Plätze sind wieder frei


class VollePlaetze:
    """Die Rollen-Fragen der Konten a0, a1, … hängen und belegen alle Plätze, bis `frei.set()`."""

    def __init__(self, *konten):
        self.andere = [Konto(f"a{i}") for i in range(einlass.GLEICHZEITIG_MAX)]
        self.dienst, self.uhr = Dienst(*konten, *self.andere), Uhr()
        self.frei, self.eigene_frei = threading.Event(), threading.Event()
        self.eigene_frei.set()
        self.belegt = threading.Semaphore(0)
        self.anmeldung = bauen(self.dienst, uhr=self.uhr, rollen_holen=self.rollen_holen)

    def rollen_holen(self, adresse, wert):
        antwort = self.dienst.rollen_holen(adresse, wert)
        if self.dienst.konten[wert] in self.andere:
            self.belegt.release()
            assert self.frei.wait(10)
        else:
            assert self.eigene_frei.wait(10)
        return antwort

    def belegen(self, pool):
        for konto in self.andere:
            pool.submit(lesen, self.anmeldung, konto.kennung)
        for _ in self.andere:
            assert self.belegt.acquire(timeout=10)


@pytest.mark.parametrize("platz", ["nie", "spaet"])
def test_volle_plaetze_halten_keinen_entzug_auf(platz, monkeypatch):
    """Die alte Rolle gilt nur nach dem Scheitern der eigenen Frage, nicht, weil andere die Plätze belegen."""
    konto = Konto("p1", admin=True)
    voll = VollePlaetze(konto)
    assert lesen(voll.anmeldung).person.admin
    monkeypatch.setattr(va, "ZEITGRENZE_S", 0.8)
    voll.uhr.jetzt = START + 60
    with ThreadPoolExecutor(einlass.GLEICHZEITIG_MAX + 1) as pool:
        voll.belegen(pool)
        if platz == "spaet":                                 # für die eigene Frage bleibt nur der Rest der Zeit
            voll.eigene_frei.clear()
            threading.Timer(0.3, voll.frei.set).start()
        abgelehnt(lesen(voll.anmeldung), 503, NICHT_PRUEFBAR)
        voll.frei.set()
        voll.eigene_frei.set()
    konto.admin = False
    assert lesen(voll.anmeldung).person.admin is False       # keine Pause: gleich wieder gefragt


def test_alter_der_rolle_zaehlt_ab_der_frage_nicht_ab_dem_warten():
    voll = VollePlaetze(Konto("p1", admin=True))
    with ThreadPoolExecutor(einlass.GLEICHZEITIG_MAX + 1) as pool:
        voll.belegen(pool)
        wartet = pool.submit(lesen, voll.anmeldung)
        time.sleep(0.3)                                      # wartet jetzt sicher auf einen Platz
        voll.uhr.jetzt = START + 60
        voll.frei.set()
        assert wartet.result(10).person.admin
    zahl = len(voll.dienst.rollen_gefragt)
    assert lesen(voll.anmeldung).person.admin
    assert len(voll.dienst.rollen_gefragt) == zahl           # die Rolle ist frisch, nicht 60 s alt


@pytest.mark.parametrize("danach", ["mitglied", "abgelehnt"])
def test_spaete_alte_rolle_verdraengt_keine_neuere(danach):
    konto, uhr = Konto("p1", admin=True), Uhr()
    dienst = Dienst(konto)
    rollen_holen, unterwegs, weiter = festhalten(dienst.rollen_holen)
    anmeldung = bauen(dienst, uhr=uhr, rollen_holen=rollen_holen)
    with ThreadPoolExecutor(1) as pool:
        frueh = pool.submit(lesen, anmeldung)
        assert unterwegs.wait(10)
        if danach == "mitglied":
            konto.admin = False
            assert not schreiben(anmeldung).person.admin
        else:
            dienst.rollen_antwort = (403, b"{}")
            abgelehnt(schreiben(anmeldung), 403, KEIN_ZUGANG)
        weiter.set()
        spaet = frueh.result(10)
    dienst.ausfall = True
    uhr.jetzt = START + 60
    for urteil in (spaet, lesen(anmeldung)):
        if danach == "mitglied":
            assert urteil.person.admin is False
        else:
            abgelehnt(urteil, 503, NICHT_PRUEFBAR)


def test_ueberlappende_fragen_gelten_mit_den_engeren_rechten():
    """Die früher gestellte Frage kann die neuere Antwort bringen: im Zweifel zählt das kleinere Recht."""
    konto, uhr = Konto("p1", admin=True), Uhr()
    dienst = Dienst(konto)
    unterwegs, weiter = threading.Event(), threading.Event()

    def rollen_holen(adresse, wert):
        if not unterwegs.is_set():
            unterwegs.set()
            assert weiter.wait(10)       # der Dienst antwortet erst nach dem Entzug
        return dienst.rollen_holen(adresse, wert)

    anmeldung = bauen(dienst, uhr=uhr, rollen_holen=rollen_holen)
    with ThreadPoolExecutor(1) as pool:
        frueh = pool.submit(lesen, anmeldung)
        assert unterwegs.wait(10)
        assert schreiben(anmeldung).person.admin
        konto.admin = False
        weiter.set()
        assert not frueh.result(10).person.admin
    dienst.ausfall = True
    uhr.jetzt = START + 60
    assert not lesen(anmeldung).person.admin


def test_viele_zugleich_jeder_bekommt_seine_antwort():
    konten = [Konto(f"p{i}", admin=i % 2 == 0, betreiber=i % 3 == 0) for i in range(6)]
    anmeldung = bauen(Dienst(*konten))

    def einmal(i):
        konto = konten[i % 6]
        person = anmeldung.pruefen(kopf(konto.kennung), MARKE, i % 5 == 0).person
        return person == va.Person(konto.kennung, konto.mail, konto.admin, konto.betreiber)

    with ThreadPoolExecutor(6) as pool:
        assert all(pool.map(einmal, range(300)))


def test_gedaechtnis_ist_begrenzt():
    konten = [Konto(f"p{i}", admin=True) for i in range(501)]
    uhr, dienst = Uhr(), Dienst(*konten)
    anmeldung = bauen(dienst, uhr=uhr)
    for konto in konten:
        assert lesen(anmeldung, konto.kennung).person.admin
    dienst.ausfall = True
    uhr.jetzt = START + 60
    abgelehnt(lesen(anmeldung, "p0"), 503, NICHT_PRUEFBAR)      # die älteste Rolle ist verdrängt
    assert lesen(anmeldung, "p1").person.admin


@pytest.mark.parametrize("vorsatz", ["ä", "x" * (einlass.WERT_MAX + 1)], ids=["kein_ascii", "zu_lang"])
def test_unbrauchbare_werte_verdraengen_niemanden(vorsatz):
    uhr, dienst = Uhr(), Dienst(Konto("p1", admin=True))
    anmeldung = bauen(dienst, uhr=uhr)
    assert lesen(anmeldung).person.admin
    for i in range(va.ROLLEN_MAX + 1):
        abgelehnt(anmeldung.pruefen(f"Bearer {vorsatz}{i}", None, True), 401, FEHLT)
    dienst.ausfall = True
    uhr.jetzt = START + 60
    assert lesen(anmeldung).person.admin


# --- Meldungen ---------------------------------------------------------------------------------

def test_melden_faellt_zurueck_und_meldet(caplog):
    konto, uhr = Konto("p1", admin=True), Uhr()
    anmeldung = bauen(Dienst(konto), "melden", uhr=uhr)
    with caplog.at_level(logging.DEBUG):
        assert lesen(anmeldung).person.admin                 # eine gültige gilt
        assert caplog.records == []
        konto.gesperrt = True
        assert schreiben(anmeldung) == schreiben(anmeldung) == EIGENE
        assert lesen(anmeldung, marke="andere") == EIGENE
        zeilen = [r.getMessage() for r in caplog.records]
        assert len(zeilen) == 2                              # je Art eine Zeile in der Minute
        assert "stufe=melden art=gesperrt anzahl=1" in zeilen[0]
        assert "stufe=melden art=andere_marke anzahl=1" in zeilen[1]
        uhr.jetzt = START + 60
        assert schreiben(anmeldung) == EIGENE
        assert "art=gesperrt anzahl=2" in caplog.records[-1].getMessage()
    for geheim in (_wert("p1"), "p1", "beispiel.test", "Bearer"):
        assert geheim not in caplog.text


def test_scharf_meldet_auch(caplog):
    with caplog.at_level(logging.DEBUG):
        abgelehnt(lesen(bauen(Dienst()), "niemand"), 401, FEHLT)
    assert [r.levelno for r in caplog.records] == [logging.WARNING]
    assert "stufe=scharf art=unbekannt anzahl=1" in caplog.text


# --- organisationen_holen über echtes HTTP -----------------------------------------------------

@pytest.fixture
def http_dienst():
    """Ein kleiner Dienst auf 127.0.0.1; `antworten[pfad]` = (Status, Köpfe, Körper), `anfragen` = was ankam."""
    antworten, anfragen = {}, []

    class Griff(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            anfragen.append((self.path, self.headers.get("Authorization")))
            status, koepfe, koerper = antworten[self.path]
            try:
                self.send_response(status)
                for name, wert in koepfe.items():
                    self.send_header(name, wert)
                self.send_header("Content-Length", str(len(koerper)))
                self.end_headers()
                self.wfile.write(koerper)
            except OSError:
                pass       # der Fragende hat an einer Grenze aufgehört

        def log_message(self, *_args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Griff)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", antworten, anfragen
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("status", [200, 401, 403, 500])
def test_organisationen_holen(http_dienst, status):
    adresse, antworten, anfragen = http_dienst
    antworten["/v1/organisationen"] = (status, {}, b'{"a": 1}')
    assert va.organisationen_holen(adresse, "wert-1") == (status, b'{"a": 1}')
    assert anfragen == [("/v1/organisationen", "Bearer wert-1")]


def test_organisationen_holen_folgt_keiner_weiterleitung(http_dienst):
    adresse, antworten, anfragen = http_dienst
    antworten["/v1/organisationen"] = (302, {"Location": adresse + "/woanders"}, b"")
    antworten["/woanders"] = (200, {}, b"{}")
    assert va.organisationen_holen(adresse, "wert-1")[0] == 302
    assert [pfad for pfad, _ in anfragen] == ["/v1/organisationen"]


def test_organisationen_holen_groessengrenze(http_dienst):
    adresse, antworten, _ = http_dienst
    antworten["/v1/organisationen"] = (200, {}, b"x" * (einlass.KOERPER_MAX * 3))
    assert va.organisationen_holen(adresse, "wert-1") == (200, b"x" * einlass.KOERPER_MAX)


def test_organisationen_holen_kein_dienst():
    with pytest.raises(OSError):
        va.organisationen_holen("http://127.0.0.1:1", "wert-1")


def test_langsame_kopfzeilen_halten_niemanden_auf(monkeypatch):
    """Jeder Schritt bleibt unter der Grenze eines Netzschritts, alle zusammen dauern viel länger."""
    monkeypatch.setattr(va, "ZEITGRENZE_S", 0.5)
    ende = threading.Event()

    class Tropfen(socketserver.BaseRequestHandler):
        def handle(self):
            self.request.recv(4096)
            try:
                self.request.sendall(b"HTTP/1.1 200 OK\r\nX-Langsam: ")
                while not ende.wait(0.1):
                    self.request.sendall(b"x")
            except OSError:
                pass

    dienst = Dienst(Konto("p1", admin=True))
    with socketserver.ThreadingTCPServer(("127.0.0.1", 0), Tropfen) as server:
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        adresse = f"http://127.0.0.1:{server.server_address[1]}"
        threading.Timer(4, ende.set).start()                 # ohne Grenze endet der Test trotzdem
        anmeldung = bauen(dienst, rollen_holen=va.organisationen_holen, VIBEMIND_ZUGANG_URL=adresse)
        for schreibend in (False, True):
            beginn = time.monotonic()
            abgelehnt(anmeldung.pruefen(kopf("p1"), None, schreibend), 503, NICHT_PRUEFBAR)
            assert time.monotonic() - beginn < 1.5
        ende.set()
        server.shutdown()
