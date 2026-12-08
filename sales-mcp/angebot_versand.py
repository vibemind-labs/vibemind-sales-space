"""Angebots-Mails: Zuordnung, Message-ID und Erkennung des Fadens (Pipeline Teil E, Aufgabe 4).

Die Tabelle `angebot_mails` (db/angebot-versand.sql) haelt fest, fuer welchen E-Mail-Entwurf welches
Angebot und welches PDF gilt. sales-mail liest sie vor dem Versand (`zur_mail`): nur dann darf das
Angebots-PDF an diesen Entwurf, und nur dann bekommt die Mail die Message-ID des Angebotsfadens.

Message-ID (Entscheidung 4): `<angebot.{Nummer}.{draft_id als 32 hex}@{Domain des Absenders}>`, ohne
brauchbare Domain `sales.invalid`. Die Nummer steht in der ID, damit pm-claw eine Antwort ohne Rueckfrage
bei Sales einem Angebot zuordnen kann. Erkannt wird ein Faden zuerst an dieser ID in In-Reply-To und
References, ersatzweise an der Nummer im Betreff.

Aufgabe 5: `entwurf_anlegen` ist der Kern des Knopfs „Angebot per Mail“ am Kontakt (nur die
Oberflaeche ruft ihn, kein Werkzeug des Agenten). Der Klick ist der Auftrag des Betreibers
(Entscheidung 8), hoechstens ein offener Entwurf je Angebot (Entscheidung 9). Der Mailtext nennt
keinen Betrag: der Preis steht nur im PDF.

Aufgabe 6: `faden` erkennt eine Antwort im Angebotsfaden (die juengste Angebots-ID im Kopf zuerst,
wie pm-claw), `nach_vertrag_sperre` haelt die Agent-Wege nach dem Vertrag still (Entscheidung 10,
11). server.py importiert dieses Modul erst in der Funktion.

Kein Zirkelimport: mail_dispatch importiert dieses Modul, dieses nur `server` und `medien`.
"""
import email.utils
import json
import logging
import os
import re
import uuid
from datetime import date

import psycopg

import medien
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


# --- Aufgabe 5: Knopf „Angebot per Mail“ ----------------------------------------------------

ANGEBOT_KENNUNG = re.compile(r"[0-9a-f]{32}", re.ASCII)
# Offen heisst: wartet auf Freigabe oder ist freigegeben und noch nicht hinaus (Entscheidung 9).
OFFEN = ("pending", "approved")
AKTIVITAET = "angebot_mail_entwurf"
ABBRUCH_VERMERK = "Angebot per Mail abgebrochen - nichts versendet."


class AnlegenFehler(Exception):
    """Etwas ist nach dem Ablegen des PDFs gescheitert. `aufgeraeumt`: Datei und Entwurf sind
    wieder weg (der Entwurf steht auf rejected). Der Text traegt nie Daten."""

    def __init__(self, aufgeraeumt: bool):
        super().__init__("aufgeraeumt" if aufgeraeumt else "nicht aufgeraeumt")
        self.aufgeraeumt = aufgeraeumt


def mail_text(name: str, nummer: str, gueltig_bis: date | None) -> str:
    """Der Mailtext des Entwurfs, wortgleich mit dem Rahmen (Feste Werte). Kein Betrag."""
    name = " ".join(str(name or "").split())
    satz = f"anbei erhalten Sie unser Angebot {nummer}."
    if isinstance(gueltig_bis, date):
        satz += f" Es gilt bis zum {gueltig_bis.strftime('%d.%m.%Y')}."
    return (f"{f'Guten Tag {name},' if name else 'Guten Tag,'}\n\n{satz}\n\n"
            "Wenn Sie Fragen haben, antworten Sie einfach auf diese Mail.\n\nViele Grüße")


def _eigene_verbindung():
    """Eine Verbindung neben dem Pool: wer auf die Sperre wartet, haelt so keinen Platz im Pool,
    den der Halter fuer `_entwurf_erstellen` braucht."""
    return psycopg.connect(server.pool.conninfo, **server.pool.kwargs)


def _zuordnung_eintragen(conn, draft_id: str, lead_id: str, angebot_id: str, nummer: str,
                         datei: str) -> None:
    """Zeile in angebot_mails und die Aktivitaet, in der Transaktion der Sperre."""
    conn.execute("insert into angebot_mails (draft_id, lead_id, angebot_id, angebotsnummer, datei) "
                 "values (%s, %s, %s, %s, %s)", (draft_id, lead_id, angebot_id, nummer, datei))
    conn.execute("insert into activities (lead_id, type, payload, actor) values (%s, %s, %s, %s)",
                 (lead_id, AKTIVITAET, server._json({"draft_id": draft_id, "angebot_id": angebot_id,
                                                     "angebotsnummer": nummer}),
                  server._akteur()))


def _aufraeumen(datei: str, draft_id: str | None) -> bool:
    """Nimmt zurueck, was nach dem Ablegen entstand: die Datei, und einen schon angelegten
    Entwurf (pending -> rejected). True, wenn beides geklappt hat."""
    ok = True
    try:
        os.unlink(os.path.join(medien.erzeugt_wurzel(), datei))
    except FileNotFoundError:
        pass
    except OSError as f:
        ok = False
        LOG.error("Angebot per Mail: PDF nicht geloescht (%s)", type(f).__name__)
    if draft_id is not None:
        try:
            server._q("update drafts set status = 'rejected', error = %s "
                      "where id = %s and status = 'pending'", (ABBRUCH_VERMERK, draft_id))
        except psycopg.Error as f:
            ok = False
            LOG.error("Angebot per Mail: Entwurf nicht zurueckgenommen (%s)", type(f).__name__)
    return ok


def entwurf_anlegen(lead_id: str, angebot_id: str, nummer: str, gueltig_bis: date | None,
                    pdf: bytes) -> dict:
    """Legt den Mail-Entwurf mit dem Angebots-PDF an -> {"draft_id"} | {"offen": draft_id} |
    {"fehler": text}.

    Unter einer Advisory-Sperre je Angebot (eigene Verbindung): gibt es schon einen offenen
    Entwurf zu diesem Angebot, entsteht nichts. Sonst: PDF ablegen, Entwurf ueber
    `server._entwurf_erstellen` (Verbotsliste, Loeschantrag, privat und UWG-Tor greifen dort
    unveraendert), Zeile in angebot_mails und Aktivitaet. Scheitert etwas nach dem Ablegen, werden
    Datei und Entwurf zurueckgenommen; ein Fehlertext von `_entwurf_erstellen` kommt als
    {"fehler"}, alles andere als AnlegenFehler."""
    if not isinstance(angebot_id, str) or not ANGEBOT_KENNUNG.fullmatch(angebot_id):
        return {"fehler": "Unbekannte Kennung des Angebots."}
    if not isinstance(nummer, str) or not NUMMER_MUSTER.fullmatch(nummer):
        return {"fehler": "Angebotsnummer hat nicht die Form AN-JJJJ-NNNN."}
    # `angelegt` haelt, was zurueckzunehmen ist, auch wenn erst der Commit scheitert.
    angelegt: dict = {"datei": None, "draft_id": None}
    try:
        with _eigene_verbindung() as conn, conn.transaction():
            conn.execute("select pg_advisory_xact_lock(hashtext('angebot_mail:' || %s))",
                         (angebot_id,))
            offen = conn.execute(
                "select m.draft_id from angebot_mails m join drafts d on d.id = m.draft_id "
                "where m.angebot_id = %s and d.status = any(%s) "
                "order by m.erstellt_am desc limit 1", (angebot_id, list(OFFEN))).fetchall()
            if offen:
                return {"offen": str(offen[0]["draft_id"])}
            lead = conn.execute("select name from leads where id = %s", (lead_id,)).fetchall()
            if not lead:
                return {"fehler": f"Kein Kontakt mit lead_id {lead_id}."}
            # ValueError/OSError hier: angebot_ablegen hinterlaesst selbst nichts.
            datei = angelegt["datei"] = medien.angebot_ablegen(nummer, pdf)
            antwort = json.loads(server._entwurf_erstellen(
                lead_id, "email", mail_text(lead[0]["name"], nummer, gueltig_bis),
                betreff=f"Angebot {nummer}", medien_datei=datei, auftrag_betreiber=True,
                thema=f"Angebot {nummer}", angebot=True))
            if "draft_id" not in antwort:
                # Abgewiesen (Verbotsliste, privat, ...): die Datei wieder weg, noch unter der Sperre.
                angelegt["datei"] = None
                if not _aufraeumen(datei, None):
                    raise AnlegenFehler(False)
                return {"fehler": str(antwort.get("fehler") or "Es ist kein Entwurf entstanden.")}
            draft_id = angelegt["draft_id"] = str(antwort["draft_id"])
            _zuordnung_eintragen(conn, draft_id, lead_id, angebot_id, nummer, datei)
    except AnlegenFehler:
        raise
    except Exception as f:
        if angelegt["datei"] is None:
            raise                       # vor dem Ablegen: es ist nichts entstanden
        ok = _aufraeumen(angelegt["datei"], angelegt["draft_id"])
        LOG.error("Angebot per Mail: abgebrochen (%s), aufgeraeumt=%s", type(f).__name__, ok)
        raise AnlegenFehler(ok) from None
    return {"draft_id": draft_id}


# --- Aufgabe 6: Antworten im Angebotsfaden, nach dem Vertrag still ---------------------------

# Teil D (ui_angebote.gewonnen_buchen) bucht diese Aktivitaet beim Klick „Vertrag unterschrieben“,
# payload {angebot_id, angebot_nummer, vertrag_id, weitergabe}. Teil E liest sie nur.
VERTRAG_AKTIVITAET = "vertrag_unterschrieben"
VERTRAG_NUMMER_SCHLUESSEL = "angebot_nummer"
VERTRAG_WEITERGABE_SCHLUESSEL = "weitergabe"
# Vertraege ohne Projekt in pm-claw (ui_angebote.WEITERGABE_ERGEBNIS): pm-claw fuehrt deren Mails
# nicht, also bleibt Sales zustaendig (Endpruefung I1). `offen` zaehlt weiter, ebenso ein fehlendes
# Feld und jeder andere Wert.
WEITERGABE_OHNE_PROJEKT = frozenset({"nicht_noetig", "abgelehnt"})

NACH_VERTRAG_MAIL = ("Für diesen Kontakt gibt es einen Vertrag. Mails führt jetzt pm-claw, Sales "
                     "entwirft dazu nichts. Fragen zur Umsetzung gibst du mit hinweis_weitergeben "
                     "weiter.")
NACH_VERTRAG_ANDERE = ("Für diesen Kontakt gibt es einen Vertrag. Ohne ausdrücklichen Auftrag des "
                       "Betreibers entsteht kein Entwurf.")
NUR_MENSCH_ANGEBOT = ("Eine Angebots-Mail gibt nur ein Mensch in der Oberfläche von Sales frei oder "
                      "ändert sie dort.")
# Diese Aktivitaeten bucht nur die Oberflaeche (direkt per SQL), nie das Werkzeug aktivitaet_loggen
# eines Agenten: ein vorgetaeuschter Vertrag loeste sonst die Ruhe-Regel aus und verbarge den
# Nachhol-Knopf von Teil D.
NUR_OBERFLAECHE_AKTIVITAETEN = frozenset({VERTRAG_AKTIVITAET, AKTIVITAET})
NUR_OBERFLAECHE_TEXT = "Diese Aktivität bucht nur die Oberfläche von Sales."


def _hat_angebotsmail(lead_id: str, nummer: str) -> bool:
    try:
        return bool(server._q("select 1 from angebot_mails where lead_id = %s and angebotsnummer = %s "
                              "limit 1", (str(lead_id), nummer)))
    except psycopg.errors.UndefinedTable:
        LOG.warning("angebot_mails fehlt (db/angebot-versand.sql nicht eingespielt) - kein Angebotsfaden")
        return False
    except psycopg.errors.InvalidTextRepresentation:
        return False


def faden(lead_id: str, in_reply_to: str, references: list[str], betreff: str) -> str | None:
    """Angebotsnummer des Fadens, in dem eine Mail des Kontakts steht -> Nummer | None.

    Zuerst die Koepfe (In-Reply-To, dann References von der juengsten an, wie pm-claw), nur wenn
    dort keine Angebots-ID steht, der Betreff. Die Nummer zaehlt nur, wenn `angebot_mails` eine
    Zeile zu diesem Kontakt und dieser Nummer hat (Entscheidung 4)."""
    nummer = nummer_aus_kopf(in_reply_to, references) or nummer_aus_betreff(betreff)
    if nummer is None:
        return None
    return nummer if _hat_angebotsmail(lead_id, nummer) else None


def _vertraege(lead_id: str) -> list[dict]:
    """Alle Aktivitaeten `vertrag_unterschrieben` des Kontakts -> [{nummer, weitergabe}]."""
    try:
        return server._q("select payload->>%s as nummer, payload->>%s as weitergabe "
                         "from activities where lead_id = %s and type = %s",
                         (VERTRAG_NUMMER_SCHLUESSEL, VERTRAG_WEITERGABE_SCHLUESSEL, str(lead_id),
                          VERTRAG_AKTIVITAET))
    except psycopg.errors.InvalidTextRepresentation:
        return []


def _fuehrt_pm_claw(vertrag: dict) -> bool:
    """Zaehlt der Vertrag fuer die Ruhe-Regel? Nur `nicht_noetig` und `abgelehnt` nicht; `offen`,
    jeder andere Wert und ein fehlendes Feld zaehlen (Endpruefung I1)."""
    return vertrag.get("weitergabe") not in WEITERGABE_OHNE_PROJEKT


def hat_vertrag(lead_id: str) -> bool:
    """Gibt es zum Kontakt irgendeinen Vertrag, mit oder ohne Projekt in pm-claw?"""
    return bool(_vertraege(lead_id))


def mit_vertrag(lead_id: str) -> set[str]:
    """Angebotsnummern, zu denen der Kontakt einen Vertrag hat, dessen Mails pm-claw fuehrt.

    Gezaehlt wird jede Aktivitaet `vertrag_unterschrieben`, deren `weitergabe` nicht in
    `WEITERGABE_OHNE_PROJEKT` liegt (Endpruefung I1)."""
    return {z["nummer"] for z in _vertraege(lead_id) if z["nummer"] and _fuehrt_pm_claw(z)}


def nach_vertrag_sperre(lead_id: str, kanal: str, faden_nummer: str | None,
                        auftrag_betreiber: bool) -> str | None:
    """Die Ruhe-Regel fuer Agent-Wege (Entscheidung 10) -> Fehlertext | None.

    Nur fuer Kontakte auf `won`. Eine Antwort im Faden eines Angebots ohne Vertrag bleibt frei
    (Folgeangebot; ein Kontakt von Hand auf `won` hat zu keinem Angebot einen Vertrag). Dasselbe
    gilt fuer den Faden eines Vertrags ohne Projekt in pm-claw (`weitergabe` nicht_noetig oder
    abgelehnt, Endpruefung I1). Sonst ist eine Mail gesperrt, auch mit Auftrag (pm-claw fuehrt die
    Mails), ausser alle Vertraege des Kontakts sind ohne Projekt: dann gilt fuer die Mail dasselbe
    wie fuer andere Kanaele, gesperrt nur ohne ausdruecklichen Auftrag des Betreibers."""
    try:
        zeilen = server._q("select status from leads where id = %s", (str(lead_id),))
    except psycopg.errors.InvalidTextRepresentation:
        return None
    if not zeilen or zeilen[0].get("status") != "won":
        return None
    vertraege = _vertraege(lead_id)
    gezaehlt = [v for v in vertraege if _fuehrt_pm_claw(v)]
    if faden_nummer and faden_nummer not in {v["nummer"] for v in gezaehlt if v["nummer"]}:
        return None
    # Mail gesperrt, wenn pm-claw einen Vertrag fuehrt oder es gar keinen gibt (von Hand auf won).
    if kanal == "email" and (gezaehlt or not vertraege):
        return NACH_VERTRAG_MAIL
    if not auftrag_betreiber:
        return NACH_VERTRAG_ANDERE
    return None
