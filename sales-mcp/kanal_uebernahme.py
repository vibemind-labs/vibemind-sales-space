"""Uebernahme-Takt (25.12.2026): offene Marketing-Auftraege fuer die Beitragskanaele werden ohne Chat-Agent zu
Entwuerfen, die in /freigaben auf den Betreiber warten.

Laeuft im Auftrag-Boten (auftrag_bote.durchgang, Takt 60 s), kein eigener Dienst. Schalter KANAL_UEBERNAHME:
nur der Wert "an" schaltet ein, alles andere (auch fehlend) ist aus. Er wird je Takt einmal gelesen. Ohne
MARKETING_MANDANT arbeitet der Takt nicht (fail-closed).

Was der Takt nimmt: Auftraege aus marketing.versandauftraege_offen (SECURITY-DEFINER-Funktion, dieselbe wie das
Werkzeug versandauftraege_pruefen) mit einem Kanal aus lead_fluss.POST_KANAL, ohne Empfaenger (leer oder
"eigenes-profil") und mit einer Quelle der eigenen Firma ("marketing-oberflaeche:<firma>:..." oder
"verteiler:<firma>:...", <firma> genau MARKETING_MANDANT). Alles andere - E-Mail, WhatsApp, Telegram an eine
Person, LinkedIn-Nachricht, ein Beitragskanal mit Empfaenger, ein unbekannter Auftragskanal, eine fremde Firma,
eine andere oder leere Quelle - bleibt liegen, fuer den Chat-Agenten, den Betreiber oder den Takt des richtigen
Ladens. Der Takt bucht daran nichts.

Wie: ueber server.beitragsauftrag_uebernehmen, denselben Weg wie das Werkzeug versandauftrag_uebernehmen. Dort
stehen alle Pruefungen (Sammelkontakt, Kanal bekannt und verbunden, Grenzen aus kanaele.py, Medienpruefung,
Doppel-Thema) und die Buchung am Auftrag (angenommen mit Entwurf, oder abgelehnt mit Grund). Es entsteht nur ein
Entwurf im Stand 'pending'; freigeben, senden oder einen bestehenden Entwurf aendern kann dieser Takt nicht.

Kein neuer Versuch je Minute: eine Absage steht am Auftrag, er ist danach nicht mehr offen. Zusaetzlich merkt sich
der Prozess jeden versuchten Auftrag (falls die Buchung scheitert). Ausnahme: ein Datenbankausfall beim Anlegen
laesst den Auftrag ungebucht offen, der naechste Takt versucht ihn neu.

Haengt am Auftrag eine Datei, die nicht von den erzeugten Medien stammt (medien.nur_erzeugt), fasst der Takt ihn
nicht an: keine Buchung, kein Entwurf, er bleibt offen fuer das Chat-Werkzeug - wie ein Auftrag einer fremden
Firma. Er zaehlt nicht gegen die Grenze und steht einmal je Prozess im Log.

Hoechstens HOECHSTENS_JE_TAKT Auftraege je Takt, der Rest wartet auf den naechsten. Im Log nur die ersten acht
Zeichen der Auftragsnummer und der Auftragskanal - nie Text, Thema, Empfaenger oder Datei.
"""
import logging
import os

import psycopg

import lead_fluss
import server

LOG = logging.getLogger("auftrag-bote")

SCHALTER = "KANAL_UEBERNAHME"
HOECHSTENS_JE_TAKT = 5
LESEN_HOECHSTENS = 100          # wie server._auftrag_holen: fremde Auftraege sollen eigene Beitraege nicht verdecken
EIGENES_PROFIL = ("", "eigenes-profil")
# Die Firma eines Auftrags steht nur in `quelle` (marketing.versandauftraege hat keine Firmen-Spalte), in genau
# diesen Formen: "marketing-oberflaeche:<firma>:<art>:<id>" (Teilen von Hand, Marketing api/teilen.py) und
# "verteiler:<firma>:<art>:<kennung>" (Verteiler in Marketing).
QUELLE_VORSAETZE = ("marketing-oberflaeche", "verteiler")
_NICHT_NOCHMAL: set[str] = set()  # in diesem Prozess schon versucht (angelegt, abgesagt, Ausnahme, uebersprungen)


VERBINDUNGSFEHLER = (psycopg.OperationalError, psycopg.InterfaceError)
AUSNAHME_GRUND = "Interner Fehler bei der Übernahme ohne Chat ({typ}) – bitte im Chat prüfen."


def _ausnahme_absagen(q, aid: str, e: Exception) -> bool:
    """Eine andere Ausnahme: den Auftrag einmal absagen, Grund nur mit dem Typnamen. -> False, wenn dabei die
    Datenbank wegbrach (dann Schluss fuer diesen Takt)."""
    try:
        lead_fluss.versandauftrag_erledigen(q, aid, "abgelehnt", "", AUSNAHME_GRUND.format(typ=type(e).__name__))
    except VERBINDUNGSFEHLER as weg:
        LOG.warning("Versandauftrag %s: Absage nicht gebucht (%s)", aid[:8], type(weg).__name__)
        return False
    except Exception as anders:  # noqa: BLE001
        LOG.error("Versandauftrag %s: Absage nicht gebucht (%s)", aid[:8], type(anders).__name__)
    return True


def eingeschaltet() -> bool:
    return os.environ.get(SCHALTER, "").strip().lower() == "an"


def eigene_firma() -> str:
    """MARKETING_MANDANT oder "": ohne ihn arbeitet der Takt nicht (wie der Bote bei Reels, _eigenes_reel)."""
    return os.environ.get("MARKETING_MANDANT", "").strip()


def firma_der_quelle(quelle) -> str | None:
    """Die Firma aus einer der beiden Quellen-Formen, sonst None (jede andere, leere oder unvollstaendige Quelle)."""
    teile = str(quelle or "").split(":", 3)
    if len(teile) != 4 or teile[0] not in QUELLE_VORSAETZE or not all(teile[1:]):
        return None
    return teile[1]


def eigener_beitrag(auftrag: dict, firma: str) -> bool:
    """Nur ein Beitrag aufs eigene Profil der eigenen Firma: bekannter Beitragskanal, kein Empfaenger und eine
    Quelle, deren Firma genau `firma` ist."""
    kanal = str(auftrag.get("kanal") or "").strip()
    empfaenger = str(auftrag.get("empfaenger") or "").strip().lower()
    return (bool(firma) and kanal in lead_fluss.POST_KANAL and empfaenger in EIGENES_PROFIL
            and firma_der_quelle(auftrag.get("quelle")) == firma)


def takt(q) -> dict:
    """Ein Takt. -> Zaehler {angelegt, abgesagt, offen, fehler, vergeben}. vergeben: der Auftrag war beim Anlegen
    nicht mehr offen (das Chat-Werkzeug war schneller), es entstand kein Entwurf."""
    zaehler = {"angelegt": 0, "abgesagt": 0, "offen": 0, "fehler": 0, "vergeben": 0}
    firma = eigene_firma()
    if not eingeschaltet() or not firma:
        return zaehler
    for auftrag in lead_fluss.beitragsauftraege_offen(q, firma, LESEN_HOECHSTENS):
        if sum(zaehler.values()) >= HOECHSTENS_JE_TAKT:
            break
        aid = str(auftrag.get("id") or "")
        # Zweite Pruefung in Python, falls die SQL-Seite einmal weiter wird als gedacht.
        if not aid or aid in _NICHT_NOCHMAL or not eigener_beitrag(auftrag, firma):
            continue
        kanal = str(auftrag.get("kanal") or "").strip()
        _NICHT_NOCHMAL.add(aid)
        try:
            out = server.beitragsauftrag_uebernehmen(auftrag, vom_takt=True)
        except VERBINDUNGSFEHLER as e:
            # Datenbank weg: der Auftrag bleibt offen (in der Anlege-Anweisung ist nichts gebucht), Schluss fuer
            # diesen Takt; der naechste versucht ihn neu.
            zaehler["offen"] += 1
            _NICHT_NOCHMAL.discard(aid)
            LOG.warning("Versandauftrag %s auf %s: Datenbank nicht erreichbar (%s), bleibt offen", aid[:8], kanal,
                        type(e).__name__)
            break
        except Exception as e:  # noqa: BLE001 - nur der Typ ins Log und in den Grund, nie der Text
            zaehler["fehler"] += 1
            LOG.error("Versandauftrag %s auf %s: %s", aid[:8], kanal, type(e).__name__)
            if not _ausnahme_absagen(q, aid, e):
                break
            continue
        if out.get("draft_id"):
            zaehler["angelegt"] += 1
            LOG.info("Versandauftrag %s auf %s: Entwurf wartet auf Freigabe", aid[:8], kanal)
        elif out.get("abgelehnt"):
            zaehler["abgesagt"] += 1
            LOG.warning("Versandauftrag %s auf %s: abgesagt, Grund steht am Auftrag", aid[:8], kanal)
        elif out.get("vergeben"):
            zaehler["vergeben"] += 1
            LOG.info("Versandauftrag %s auf %s: schon anderweitig uebernommen", aid[:8], kanal)
            continue
        elif out.get("uebersprungen"):
            # Datei nicht von den erzeugten Medien: nichts gebucht, der Auftrag bleibt offen fuer das Chat-Werkzeug.
            # Zaehlt nicht gegen die Grenze; er bleibt in _NICHT_NOCHMAL, also einmal je Prozess im Log.
            LOG.info("Versandauftrag %s auf %s: Datei nicht von den erzeugten Medien, bleibt offen fuer den Chat",
                     aid[:8], kanal)
            continue
        if not out.get("auftrag_erledigt"):
            LOG.warning("Versandauftrag %s: Buchung am Auftrag nicht bestaetigt, kein neuer Versuch", aid[:8])
    return zaehler
