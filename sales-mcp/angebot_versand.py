"""Angebots-Mails: Zuordnung, Message-ID und Erkennung des Fadens (Pipeline Teil E, Aufgabe 4).

Die Tabelle `angebot_mails` (db/angebot-versand.sql) haelt fest, fuer welchen E-Mail-Entwurf welches
Angebot und welches PDF gilt. sales-mail liest sie vor dem Versand (`zur_mail`): nur dann darf das
Angebots-PDF an diesen Entwurf, und nur dann bekommt die Mail die Message-ID des Angebotsfadens.

Message-ID (Entscheidung 4): `<angebot.{Nummer}.{draft_id als 32 hex}@{Domain des Absenders}>`, ohne
brauchbare Domain `sales.invalid`. Die Nummer steht in der ID, damit pm-claw eine Antwort ohne Rueckfrage
bei Sales einem Angebot zuordnen kann. Erkannt wird ein Faden zuerst an dieser ID in In-Reply-To und
References, ersatzweise an der Nummer im Betreff.

Kein Zirkelimport: mail_dispatch importiert dieses Modul, dieses nur `server`.
"""
import email.utils
import logging
import re
import uuid

import psycopg

import server

LOG = logging.getLogger("angebot_versand")

# re.ASCII: \d ist dann nur 0-9 (sonst zaehlten Unicode-Ziffern).
_NUMMER = r"AN-\d{4}-\d{4,9}"
NUMMER_MUSTER = re.compile(_NUMMER, re.ASCII)
KOPF_MUSTER = re.compile(r"(?i)^angebot\.(" + _NUMMER + r")\.[0-9a-f]{32}@", re.ASCII)
BETREFF_MUSTER = re.compile(r"\b(" + _NUMMER + r")\b", re.ASCII)
ERSATZ_DOMAIN = "sales.invalid"
_DOMAIN = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+",
                     re.ASCII)
_KENNUNG = re.compile(r"<([^<>\s]+)>")


def _domain(absender) -> str:
    """Domain der Absenderadresse (`Name <post@example.org>` oder blank), sonst die Ersatz-Domain."""
    _, adresse = email.utils.parseaddr(str(absender or ""))
    domain = adresse.rpartition("@")[2].strip().lower() if "@" in adresse else ""
    return domain if _DOMAIN.fullmatch(domain) else ERSATZ_DOMAIN


def message_id(nummer: str, draft_id: str, absender: str) -> str:
    """Message-ID der Angebotsmail. ValueError bei fremder Nummer oder Entwurfskennung."""
    if not isinstance(nummer, str) or not NUMMER_MUSTER.fullmatch(nummer):
        raise ValueError("Angebotsnummer hat nicht die Form AN-JJJJ-NNNN.")
    kennung = uuid.UUID(str(draft_id)).hex
    return f"<angebot.{nummer}.{kennung}@{_domain(absender)}>"


def _kennungen(wert) -> list:
    """Message-IDs aus einem Kopf (mit oder ohne <>), in Kopfreihenfolge."""
    text = str(wert or "")
    gefunden = _KENNUNG.findall(text)
    if not gefunden and text.strip():
        gefunden = text.split()
    return gefunden


def nummer_aus_kopf(in_reply_to: str, references: list[str] | str) -> str | None:
    """Angebotsnummer aus In-Reply-To, sonst aus References (Liste oder Kopftext), sonst None."""
    if isinstance(references, (list, tuple)):
        refs = [k for r in references for k in _kennungen(r)]
    else:
        refs = _kennungen(references)
    # Nach In-Reply-To die References von hinten: die juengste Mail des Fadens steht dort zuletzt.
    for kennung in _kennungen(in_reply_to) + list(reversed(refs)):
        treffer = KOPF_MUSTER.match(kennung.strip())
        if treffer:
            return treffer.group(1).upper()
    return None


def nummer_aus_betreff(betreff: str) -> str | None:
    """Ersatz, wenn die Koepfe fehlen: die erste Angebotsnummer im Betreff."""
    treffer = BETREFF_MUSTER.search(str(betreff or ""))
    return treffer.group(1) if treffer else None


def zur_mail(draft_id: str) -> dict | None:
    """Zuordnung des Entwurfs zu einem Angebot -> {"angebotsnummer", "datei"} | None."""
    try:
        kennung = str(uuid.UUID(str(draft_id)))
    except (TypeError, ValueError, AttributeError):
        return None
    try:
        zeilen = server._q("select angebotsnummer, datei from angebot_mails where draft_id = %s", (kennung,))
    except psycopg.errors.UndefinedTable:
        # db/angebot-versand.sql noch nicht eingespielt: dann gibt es keine Angebots-Mail. sales-mail
        # versendet alles andere weiter, Angebots-PDFs bleiben gesperrt (fail closed).
        LOG.warning("angebot_mails fehlt (db/angebot-versand.sql nicht eingespielt) - Angebots-PDFs gesperrt")
        return None
    if not zeilen:
        return None
    return {"angebotsnummer": zeilen[0]["angebotsnummer"], "datei": zeilen[0]["datei"]}


def ist_angebots_entwurf(draft_id: str) -> bool:
    return zur_mail(draft_id) is not None
