"""Uebernahme-Takt (25.12.2026): offene Marketing-Auftraege fuer die Beitragskanaele werden ohne Chat-Agent zu
Entwuerfen, die in /freigaben auf den Betreiber warten.

Laeuft im Auftrag-Boten (auftrag_bote.durchgang, Takt 60 s), kein eigener Dienst. Schalter KANAL_UEBERNAHME:
nur der Wert "an" schaltet ein, alles andere (auch fehlend) ist aus. Er wird je Takt einmal gelesen.

Was der Takt nimmt: Auftraege aus marketing.versandauftraege_offen (SECURITY-DEFINER-Funktion, dieselbe wie das
Werkzeug versandauftraege_pruefen) mit einem Kanal aus lead_fluss.POST_KANAL und ohne Empfaenger (leer oder
"eigenes-profil"). Alles andere - E-Mail, WhatsApp, Telegram an eine Person, LinkedIn-Nachricht, ein
Beitragskanal mit Empfaenger, ein unbekannter Auftragskanal - bleibt liegen, fuer den Chat-Agenten und den
Betreiber. Der Takt bucht daran nichts.

Wie: ueber server.beitragsauftrag_uebernehmen, denselben Weg wie das Werkzeug versandauftrag_uebernehmen. Dort
stehen alle Pruefungen (Sammelkontakt, Kanal bekannt und verbunden, Grenzen aus kanaele.py, Medienpruefung,
Doppel-Thema) und die Buchung am Auftrag (angenommen mit Entwurf, oder abgelehnt mit Grund). Es entsteht nur ein
Entwurf im Stand 'pending'; freigeben, senden oder einen bestehenden Entwurf aendern kann dieser Takt nicht.

Kein neuer Versuch je Minute: eine Absage steht am Auftrag, er ist danach nicht mehr offen. Zusaetzlich merkt sich
der Prozess jeden versuchten Auftrag (falls die Buchung scheitert). Ausnahme: ein Datenbankausfall beim Anlegen
laesst den Auftrag ungebucht offen, der naechste Takt versucht ihn neu.

Hoechstens HOECHSTENS_JE_TAKT Auftraege je Takt, der Rest wartet auf den naechsten. Im Log nur die ersten acht
Zeichen der Auftragsnummer und der Auftragskanal - nie Text, Thema, Empfaenger oder Datei.
"""
import logging
import os

import lead_fluss
import server

LOG = logging.getLogger("auftrag-bote")

SCHALTER = "KANAL_UEBERNAHME"
HOECHSTENS_JE_TAKT = 5
LESEN_HOECHSTENS = 100          # wie server._auftrag_holen: fremde Auftraege sollen eigene Beitraege nicht verdecken
EIGENES_PROFIL = ("", "eigenes-profil")
_NICHT_NOCHMAL: set[str] = set()  # in diesem Prozess schon versucht (angelegt, abgesagt, Ausnahme)


def eingeschaltet() -> bool:
    return os.environ.get(SCHALTER, "").strip().lower() == "an"


def eigener_beitrag(auftrag: dict) -> bool:
    """Nur ein Beitrag aufs eigene Profil: bekannter Beitragskanal und kein Empfaenger."""
    kanal = str(auftrag.get("kanal") or "").strip()
    empfaenger = str(auftrag.get("empfaenger") or "").strip().lower()
    return kanal in lead_fluss.POST_KANAL and empfaenger in EIGENES_PROFIL


def takt(q) -> dict:
    """Ein Takt. -> Zaehler {angelegt, abgesagt, offen, fehler}."""
    zaehler = {"angelegt": 0, "abgesagt": 0, "offen": 0, "fehler": 0}
    if not eingeschaltet():
        return zaehler
    for auftrag in lead_fluss.versandauftraege_offen(q, LESEN_HOECHSTENS):
        if sum(zaehler.values()) >= HOECHSTENS_JE_TAKT:
            break
        aid = str(auftrag.get("id") or "")
        if not aid or aid in _NICHT_NOCHMAL or not eigener_beitrag(auftrag):
            continue
        kanal = str(auftrag.get("kanal") or "").strip()
        _NICHT_NOCHMAL.add(aid)
        try:
            out = server.beitragsauftrag_uebernehmen(auftrag, db_fehler_offen_lassen=True)
        except Exception as e:  # noqa: BLE001 - nur der Typ ins Log, nie der Text
            zaehler["fehler"] += 1
            LOG.error("Versandauftrag %s auf %s: %s", aid[:8], kanal, type(e).__name__)
            continue
        if out.get("draft_id"):
            zaehler["angelegt"] += 1
            LOG.info("Versandauftrag %s auf %s: Entwurf wartet auf Freigabe", aid[:8], kanal)
        elif out.get("abgelehnt"):
            zaehler["abgesagt"] += 1
            LOG.warning("Versandauftrag %s auf %s: abgesagt, Grund steht am Auftrag", aid[:8], kanal)
        else:
            zaehler["offen"] += 1
            _NICHT_NOCHMAL.discard(aid)              # Datenbankausfall: naechster Takt versucht neu
            LOG.warning("Versandauftrag %s auf %s: Datenbank nicht erreichbar, bleibt offen", aid[:8], kanal)
            continue
        if not out.get("auftrag_erledigt"):
            LOG.warning("Versandauftrag %s: Buchung am Auftrag nicht bestaetigt, kein neuer Versuch", aid[:8])
    return zaehler
