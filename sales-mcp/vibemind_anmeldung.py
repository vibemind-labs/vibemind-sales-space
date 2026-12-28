"""Wer eine Anfrage aus der VibeMind-App stellt, entschieden je Anfrage beim Zugangsdienst.

Die App schickt zwei Köpfe mit: `Authorization: Bearer <Anmeldung>` und `X-VibeMind-Organisation: <Marke>`.
`Anmeldung.pruefen` macht daraus ein `Urteil`:

    person      der Zugangsdienst kennt die Person und erlaubt ihr Sales; wer Admin ist, sagt nur er
    eigene      es gilt die eigene Anmeldung von Sales, wie ohne VibeMind
    abgelehnt   mit Status, Titel und Text für die Seite und dem Grund als Wort für die App

Einstellungen wie im Einlass (`spaces/zugang/einlass.py`, unveränderte Kopie aus vibemind-os), Dienst `sales`:
VIBEMIND_ZUGANG_URL, VIBEMIND_ZUGANG_ORGANISATION und VIBEMIND_ZUGANG_STUFE_SALES (aus | melden | scharf, Vorgabe
aus). Ohne beide Köpfe gilt in jeder Stufe die eigene Anmeldung. In `melden` wird aus jeder Ablehnung `eigene`.

Gemerkt wird nur fürs Lesen, LESEN_MERKEN_S lang; antwortet der Dienst nicht, gilt beim Lesen die letzte Antwort
weiter, solange der Einlass sie noch gelten lässt. Eine Änderung stellt immer eigene Fragen und scheitert, wenn der
Dienst nicht antwortet. In Logzeilen steht nur die Art der Ablehnung, nie ein Wert, eine Mail oder eine Kennung.
"""
from __future__ import annotations

import hashlib
import itertools
import json
import logging
import queue
import threading
import time
import urllib.error
import urllib.request
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Callable, Mapping

from spaces.zugang import einlass
from spaces.zugang.einlass import (
    AUSFALL_S, GLEICHZEITIG_MAX, MELDEN_S, SCHLUESSEL_VORSATZ, ZEITGRENZE_S, Auskunft, Einlass, bearer_aus,
    einstellungen_lesen, http_holen, organisation_aus)

KOPF_HINWEIS = "X-VibeMind-Hinweis"
KOPF_GRUND = "X-VibeMind-Grund"        # sagt nie mehr als die Seite selbst
KOPF_SEITE = "X-VibeMind-Seite"        # nur Aussehen: Sales hat die Seite selbst gezeichnet, ohne Menue
LESEN_MERKEN_S = 5
ROLLEN_MAX = 500        # so viele Personen stehen höchstens im Gedächtnis der Rollen
BEREICH = "sales"

_log = logging.getLogger("vibemind_anmeldung")

_KEIN_ZUGANG = (403, "Kein Zugang zu Sales",
                "Deine Anmeldung ist für Sales nicht freigeschaltet. Das ändert ein Admin in der Verwaltung.",
                "kein-zugang")
_FEHLT = (401, "Anmeldung fehlt", "Die Anmeldung der App kam nicht an. Öffne den Reiter noch einmal.",
          "nicht-angemeldet")
_NICHT_PRUEFBAR = (503, "Anmeldung gerade nicht prüfbar",
                   "Der Zugangsdienst antwortet nicht. Nichts wurde getan. Versuche es gleich noch einmal.",
                   "nicht-pruefbar")
_ABLEHNUNG = {
    "andere_marke": (403, "Kein Sales für diese Marke",
                     "Für die gewählte Marke gibt es hier noch kein Sales. Wechsle oben die Marke.",
                     "andere-marke"),
    "gesperrt": (403, "Zugang gesperrt", "Dein Zugang ist gesperrt. Nichts wurde getan.", "gesperrt"),
    "bereich_fehlt": _KEIN_ZUGANG,
    "fremd": _KEIN_ZUGANG,
    "schluessel": _KEIN_ZUGANG,
    "kein_wert": _FEHLT,
    "unbekannt": _FEHLT,
    "nicht_erreichbar": _NICHT_PRUEFBAR,
    "nicht_eingerichtet": _NICHT_PRUEFBAR,
}

# Ablehnungen, die der Dienst nur zu einer gültigen Anmeldung gibt. Nur sie legen einen Stand an: sonst verdrängten
# erfundene Werte die Stände anderer.
_MIT_ANMELDUNG = ("gesperrt", "bereich_fehlt", "fremd")


@dataclass(frozen=True)
class Person:
    konto: str                       # Kennung ohne "member:"
    mail: str = field(repr=False)    # "" wenn der Dienst keine nennt
    admin: bool
    betreiber: bool


@dataclass(frozen=True)
class Urteil:
    art: str                         # "person" | "eigene" | "abgelehnt"
    person: Person | None = None
    status: int = 200                # nur bei "abgelehnt": 401, 403 oder 503
    titel: str = ""
    text: str = ""
    grund: str = ""                  # nur bei "abgelehnt": das Wort in KOPF_GRUND


_EIGENE = Urteil("eigene")


def organisationen_holen(adresse: str, wert: str) -> tuple[int, bytes]:
    """GET /v1/organisationen. Liefert (Status, Körper), ein Netzfehler ist ein OSError. Netzzugriff wie
    `einlass.http_holen`: keine Weiterleitung, kein Zwischenrechner, gleiche Zeit- und Größengrenze."""
    frist = time.monotonic() + ZEITGRENZE_S
    anfrage = urllib.request.Request(adresse + "/v1/organisationen", method="GET", headers={
        "Authorization": "Bearer " + wert, "Accept": "application/json"})
    try:
        with einlass._oeffner().open(anfrage, timeout=ZEITGRENZE_S) as antwort:
            return antwort.status, einlass._koerper_lesen(antwort, frist)
    except urllib.error.HTTPError as fehler:
        with fehler:
            return fehler.code, einlass._koerper_lesen(fehler, frist)


@dataclass(frozen=True)
class _Rolle:
    admin: bool
    betreiber: bool


def _rolle_lesen(koerper: bytes, organisation: str) -> _Rolle | None:
    """Die Rolle aus der Antwort von /v1/organisationen; None, wenn irgendetwas daran nicht passt."""
    try:
        daten = json.loads(koerper)
    except (ValueError, RecursionError):
        return None
    if not isinstance(daten, dict):
        return None
    betreiber, zeilen = daten.get("betreiber"), daten.get("organizations")
    if not isinstance(betreiber, bool) or not isinstance(zeilen, list):
        return None
    if not all(isinstance(z, dict) and isinstance(z.get("slug"), str) and isinstance(z.get("admin"), bool)
               for z in zeilen):
        return None
    return _Rolle(admin=any(z["slug"] == organisation and z["admin"] is True for z in zeilen), betreiber=betreiber)


@dataclass
class _Stand:
    """Was zu einem Anmeldewert gemerkt ist."""

    rolle: _Rolle | None = None    # None: noch keine Antwort, oder der Dienst hat die Frage zuletzt abgelehnt
    zeit: float = 0.0              # Beginn der Frage, aus der die Rolle stammt
    nummer: int = 0                # laufende Nummer dieser Frage
    pause_seit: float = float("-inf")    # wann die Rollen-Frage eines Lesens zuletzt scheiterte
    abgewiesen: int = 0            # laufende Nummer der letzten Ablehnung beim frischen Fragen; 0: keine


class Anmeldung:
    """Ein Stück je Prozess; darf aus mehreren Threads gerufen werden."""

    def __init__(self, env: Mapping[str, str], *, holen: einlass.Holen = http_holen,
                 rollen_holen: Callable[[str, str], tuple[int, bytes]] = organisationen_holen,
                 uhr: Callable[[], float] = time.time) -> None:
        self._einstellungen = einstellungen_lesen(env, BEREICH)
        self.stufe = self._einstellungen.stufe
        self._holen = holen
        self._rollen_holen = rollen_holen
        self._uhr = uhr
        self._gemerkt = Einlass(self._einstellungen, holen=holen, uhr=uhr, merken_s=LESEN_MERKEN_S)
        self._plaetze = threading.BoundedSemaphore(GLEICHZEITIG_MAX)    # für die Fragen aus _begrenzt
        self._sperre = threading.Lock()
        self._nummern = itertools.count(1)
        self._staende: OrderedDict[str, _Stand] = OrderedDict()    # SHA-256 des Werts -> Stand
        self._gemeldet: dict[str, tuple[float, int]] = {}          # Art -> (letzte Zeile, Anzahl seitdem)

    def pruefen(self, authorization: str | None, marke: str | None, schreibend: bool) -> Urteil:
        """`authorization`, `marke`: die rohen Köpfe, None, wenn sie fehlen. `schreibend`: die Anfrage kann etwas
        ändern."""
        if self.stufe == "aus" or (authorization is None and marke is None):
            return _EIGENE
        ergebnis = self._entscheiden(authorization, marke, schreibend)
        if isinstance(ergebnis, Person):
            return Urteil("person", ergebnis)
        self._melden(ergebnis)
        if self.stufe == "melden":
            return _EIGENE
        status, titel, text, grund = _ABLEHNUNG[ergebnis]
        return Urteil("abgelehnt", None, status, titel, text, grund)

    def _entscheiden(self, authorization: str | None, marke: str | None, schreibend: bool) -> Person | str:
        """Die Person, oder die Art der Ablehnung (ein Schlüssel aus _ABLEHNUNG)."""
        e = self._einstellungen
        if not e.vollstaendig:
            return "nicht_eingerichtet"
        if marke is not None and organisation_aus(marke) != e.organisation:
            return "andere_marke"
        wert = bearer_aus(authorization)
        if wert is None:
            return "kein_wert"
        if wert.startswith(SCHLUESSEL_VORSATZ):
            return "schluessel"
        kennung = hashlib.sha256(wert.encode("utf-8", "surrogatepass")).hexdigest()
        auskunft = self._fragen(kennung, wert, schreibend)
        if auskunft.art != "erlaubt":
            return auskunft.art
        art, _, konto = auskunft.subjekt.partition(":")
        if art != "member":
            return "schluessel"
        rolle = self._rolle(kennung, wert, schreibend, auskunft.alt)
        if isinstance(rolle, str):
            return rolle
        return Person(konto, auskunft.mail, admin=rolle.admin, betreiber=rolle.betreiber)

    def _fragen(self, kennung: str, wert: str, schreibend: bool) -> Auskunft:
        """Die Auskunft zum Zugang; `alt` ist sie höchstens beim Lesen.

        Hat eine frische Frage eine Ablehnung gebracht, fragt auch das Lesen frisch, bis der Zugang wieder erlaubt
        ist: sonst ließe die ältere Antwort im Gedächtnis des Lesens die Person im Ausfall wieder hinein."""
        with self._sperre:
            beginn = next(self._nummern)
            stand = self._staende.get(kennung)
            frisch = schreibend or (stand is not None and stand.abgewiesen > 0)
        if frisch:
            # Ein eigener Einlass je Frage: ein gemeinsamer teilte eine Frage, die schon vor dieser Anfrage lief.
            auskunft = Einlass(self._einstellungen, holen=self._holen_begrenzt, uhr=self._uhr).fragen(wert, BEREICH)
        else:
            auskunft = self._gemerkt.fragen(wert, BEREICH)
        with self._sperre:
            if auskunft.art == "erlaubt":
                if not auskunft.alt:
                    stand = self._stand(kennung)    # schon vor der Rollen-Frage, damit eine Ablehnung haftet
                    if frisch and beginn > stand.abgewiesen:    # erst nach der Ablehnung gefragt
                        stand.abgewiesen = 0
            elif frisch and (auskunft.art in _MIT_ANMELDUNG
                             or auskunft.art == "unbekannt" and kennung in self._staende):
                self._stand(kennung).abgewiesen = next(self._nummern)
        return auskunft

    def _stand(self, kennung: str) -> _Stand:
        """Unter der Sperre: der Stand zu diesem Wert, wenn nötig neu; der am längsten ungenutzte weicht."""
        stand = self._staende.setdefault(kennung, _Stand())
        self._staende.move_to_end(kennung)
        while len(self._staende) > ROLLEN_MAX:
            self._staende.popitem(last=False)
        return stand

    def _begrenzt(self, frist: float, holen: Callable[..., tuple[int, bytes]],
                  *frage: str) -> tuple[int, bytes] | None:
        """Die Antwort auf eine Frage an den Dienst; None, wenn sie scheitert oder bis zur Frist (time.monotonic)
        nicht da ist. Wer ruft, hat schon einen Platz aus `_plaetze`.

        Gefragt wird in einem eigenen Thread, weil die Zeitgrenze von urllib nur je Netzschritt gilt. Den Platz gibt
        er frei, wenn er wirklich endet; was er zu spät bringt, verfällt."""
        ergebnis: queue.SimpleQueue[tuple[int, bytes] | None] = queue.SimpleQueue()

        def arbeiten() -> None:
            antwort = None
            try:
                antwort = holen(*frage)
            except Exception:  # noqa: BLE001 - zählt als nicht erreichbar
                pass
            finally:
                self._plaetze.release()
                ergebnis.put(antwort)

        try:
            threading.Thread(target=arbeiten, name="vibemind-anmeldung", daemon=True).start()
        except RuntimeError:    # kein Thread zu haben
            self._plaetze.release()
            return None
        try:
            return ergebnis.get(timeout=max(0.0, frist - time.monotonic()))
        except queue.Empty:
            return None

    def _holen_begrenzt(self, adresse: str, organisation: str, wert: str) -> tuple[int, bytes]:
        frist = time.monotonic() + ZEITGRENZE_S
        if not self._plaetze.acquire(timeout=ZEITGRENZE_S):
            raise OSError("Zugangsdienst: kein freier Platz")
        antwort = self._begrenzt(frist, self._holen, adresse, organisation, wert)
        if antwort is None:
            raise OSError("Zugangsdienst: keine Antwort")
        return antwort

    def _rolle(self, kennung: str, wert: str, schreibend: bool, ausfall: bool) -> _Rolle | str:
        """Die Rolle, oder die Art der Ablehnung. `ausfall`: der Einlass hat gerade selbst keine Antwort
        bekommen; dann gilt die letzte Rolle ohne neue Frage."""
        jetzt = self._uhr()
        with self._sperre:
            stand = self._staende.get(kennung)
            if not schreibend and stand is not None and stand.rolle is not None and (
                    ausfall or 0 <= jetzt - stand.zeit < LESEN_MERKEN_S
                    or 0 <= jetzt - stand.pause_seit < AUSFALL_S):
                return stand.rolle
        if ausfall:
            return "nicht_erreichbar"
        frist = time.monotonic() + ZEITGRENZE_S
        sofort = self._plaetze.acquire(blocking=False)
        if not sofort and not self._plaetze.acquire(timeout=ZEITGRENZE_S):
            return "nicht_erreichbar"
        # Nummer und Zeit erst jetzt, kurz vor dem Senden: das Warten auf den Platz macht keine Antwort älter
        beginn = self._uhr()
        with self._sperre:
            nummer = next(self._nummern)
        antwort = self._begrenzt(frist, self._rollen_holen, self._einstellungen.adresse, wert)
        status, koerper = antwort or (0, b"")
        if status == 200:
            rolle = _rolle_lesen(koerper, self._einstellungen.organisation)
            if rolle is None:
                return "nicht_erreichbar"
            return self._merken(kennung, nummer, beginn, rolle) or "nicht_erreichbar"
        if status in (401, 403):
            self._merken(kennung, nummer, beginn, None)
            return "unbekannt" if status == 401 else "fremd"
        # Die alte Rolle gilt nur nach dem Scheitern der EIGENEN Frage. Wer auf einen Platz warten musste, hatte nicht
        # die volle Zeit: sonst hielten andere Anfragen einen Entzug auf.
        if not schreibend and sofort:
            with self._sperre:
                stand = self._staende.get(kennung)
                if stand is not None and stand.rolle is not None:
                    stand.pause_seit = self._uhr()
                    return stand.rolle
        return "nicht_erreichbar"

    def _merken(self, kennung: str, nummer: int, zeit: float, rolle: _Rolle | None) -> _Rolle | None:
        """Merkt eine Antwort und liefert, was danach gilt.

        Hat eine später gestellte Frage schon geantwortet, ist offen, welche der beiden Antworten die neuere
        ist. Dann gilt nur, was beide erlauben."""
        with self._sperre:
            stand = self._stand(kennung)
            if nummer > stand.nummer:
                stand.rolle, stand.zeit, stand.nummer = rolle, zeit, nummer
            elif rolle is None or stand.rolle is None:
                stand.rolle = None
            else:
                stand.rolle = _Rolle(rolle.admin and stand.rolle.admin, rolle.betreiber and stand.rolle.betreiber)
            return stand.rolle

    def _melden(self, art: str) -> None:
        """Je Art höchstens eine Zeile je MELDEN_S, mit der Anzahl seit der letzten."""
        jetzt = self._uhr()
        with self._sperre:
            zuletzt, anzahl = self._gemeldet.get(art, (float("-inf"), 0))
            anzahl += 1
            faellig = jetzt - zuletzt >= MELDEN_S
            self._gemeldet[art] = (jetzt, 0) if faellig else (zuletzt, anzahl)
        if faellig:
            _log.warning("vibemind-anmeldung stufe=%s art=%s anzahl=%d", self.stufe, art, anzahl)
