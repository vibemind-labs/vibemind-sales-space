"""Video-Uebergaben aus Rowboat (Konzept-Flaeche, Spec 14; Werkbank im Selbstlauf, 10.12.2026).

`POST /api/auftraege/video` legt eine Zeile in `video_uebergabe` an (`anlegen`, Status `offen`) und bestaetigt
sie sofort (`bestaetigen(kennung, "rowboat", ablehnung_verwirft=True)`): erst damit entsteht der Auftrag (mit der
Tagesgrenze des Auftragsbuchs), ohne Klick in Sales. Die Tabelle bleibt das Protokoll jeder Uebergabe. Tabelle und
Rechte: db/video-uebergabe.sql, je Laden-Schema.

- Doppelschutz: Laeuft aus demselben Konzept (gleicher Schluessel `konzept_sha`) noch ein Auftrag (irgendeine
  bestaetigte Uebergabe, deren Auftrag nicht `fertig`, `abgebrochen`, `fehler` oder `abgelaufen` ist), entsteht keine
  neue Uebergabe (`Anlage.laeuft` = dessen volle id). Dazu bleibt der alte Schutz: dasselbe Konzept hoechstens einmal
  `offen`/`wird_uebergeben`, hoechstens OFFEN_MAX offen. Beides laeuft unter einer Beratungssperre je Schema.
- Schluessel (`schluessel`): der Hash ueber den Inhalt des Konzepts ohne `firma` und `marke`, dazu die Marke des
  Auftrags, wenn es nicht die des Ladens ist. Er haengt also nicht daran, auf welchem Weg die Marke ankam (ohne
  `firma`, mit `firma` aus der Datei oder mit `marke` aus Rowboat). Fuer ein Konzept ohne `firma` ist er byte-gleich
  zum Hash von vor Welle 1c. Zeilen von davor mit einer `firma` tragen den Hash samt `firma`; fuer die Marke des
  Ladens werden die alten Hashes mit gefragt (nie gespeichert), s. `schluessel`.
- Marke (Welle 1c): `marke_des_auftrags` bestimmt sie bei der Annahme und bei jedem Ja neu. Die Freigabeliste
  MARKETING_MANDANTEN_ERLAUBT gilt NUR fuer das Feld `marke`, das Rowboat-Auftraege aus der aktiven Marke der App
  setzt, nie fuer eine `firma` aus dem Konzept (die Konzeptdatei schreibt das Modell). Ohne `marke` gilt fuer `firma`
  die Regel von vor Welle 1c. Dasselbe Konzept fuer zwei Marken sind zwei Uebergaben (zwei Schluessel).
- Ablehnung des Auftragsbuchs (Firma, Marke, Pruefer, Doppelschutz): mit `ablehnung_verwirft` wird die Uebergabe
  `verworfen`, der Satz steht in `fehler`; ein neuer Versuch ist moeglich. Ausnahmen, die Zeile bleibt `offen` und
  der Satz steht in `fehler`: die Tagesgrenze (voruebergehend; die Annahme antwortet 429, die Nachholung legt den
  Auftrag an, sobald die Grenze es zulaesst) und Saetze, die am Laden liegen (kein Auftragsbuch, keine Firma) -
  in beiden Faellen ist am Konzept nichts falsch.
- Stoerung (Rechte, Netz): alles zurueck, die Zeile bleibt `offen`. `nachholen` (der Auftrag-Bote je Takt) heilt das.
- Nachholen: `nachholen()` bestaetigt die offenen Zeilen der letzten 24 Stunden. Das Einmal-Skript ruft
  `nachholen(alte_tage=14)` und nimmt die in diesen Tagen abgelaufenen dazu (ohne die 24-Stunden-Grenze).

Ablauf des Ja in EINER Transaktion: `server.pool.connection()` erreicht mit derselben Verbindung das Schema
des Ladens und das Schema `auftrag` (alle auftrag.*-Aufrufe sind voll qualifiziert). Beratungssperre, Anspruch
(Update auf `wird_uebergeben`), Pruefung, Doppelschutz, `auftrag.sales_anlegen` (in einem Sicherungspunkt, damit
eine Ablehnung die Transaktion nicht abbricht) und der Statuswechsel werden gemeinsam bestaetigt oder gemeinsam
zurueckgenommen; `wird_uebergeben` ist nie ausserhalb der Transaktion sichtbar. Die Beratungssperre kommt vor jeder
Zeilensperre (wie in `anlegen`), damit sich die beiden nicht gegenseitig blockieren.

Kurzvideo-Konzepte (`POST /api/auftraege/kurzvideo`, Stufe 4) liegen als Umschlag in derselben Spalte `konzept`
(`kurzvideo_konzept.ist_umschlag`) und gehen denselben Weg; anders sind nur Pruefer, Schluessel, Angaben und der
Schalter `KURZVIDEO_BESTELLEN`. Ist er aus, bleibt eine offene Uebergabe liegen und verfaellt.

Strich-Reels (`POST /api/auftraege/strich`, `strich_konzept`) sind eine Form dieses Umschlags (`form: "strich"`), mit
eigenem Pruefer, eigenem Schluessel und eigenem Schalter; ausgeschaltet gilt dasselbe wie beim Kurzvideo.
Song-Reels (`POST /api/auftraege/song`, `song_konzept`, `form: "song"`) genauso. `EIGENE_FORMEN` nennt beide.

Nichts vom Inhalt des Konzepts gelangt ins Log: nur Kennung (8 Zeichen), Status und Hash-Anfang.
"""
from __future__ import annotations

import json
import logging
import os
import re
from typing import NamedTuple

import psycopg

import auftrag_buch
import kurzvideo_konzept
import server
import song_konzept
import strich_konzept
# Link und id-Pruefung leben in marketing_anzeige (ohne `import server`, s. dort); hier weitergereicht.
from marketing_anzeige import MARKETING_ANZEIGE_ENV, werkbank_link  # noqa: F401 (Wiederausfuhr)
from marketing_anzeige import volle_id as _gueltig
import video_konzept
from konzept_lesen import js_trim

LOG = logging.getLogger("sales-ui")

OFFEN_MAX = 5
VERFALL = "interval '24 hours'"          # feste SQL-Konstante, kein Eingabewert

SATZ_DOPPELT = "Dieses Konzept ist schon zur Übergabe vorbereitet."
# Werkbank im Selbstlauf (10.12.2026): in Sales wird nichts mehr entschieden; offene Uebergaben holt der
# Auftrag-Bote je Takt nach.
SATZ_VOLL = "Es sind schon 5 Übergaben offen. Sie werden nachgeholt, bitte später noch einmal."
SATZ_LAEUFT = "Dieses Konzept läuft schon als Auftrag {kurz}."
SATZ_ABGELAUFEN = "Diese Übergabe ist abgelaufen."
SATZ_ENTSCHIEDEN = "Diese Übergabe ist schon entschieden."
SATZ_FEHLT = "Diese Übergabe gibt es nicht."
SATZ_KEINE_FIRMA = "Für diesen Laden ist keine Marketing-Firma eingetragen."
SATZ_FIRMA = "Das Konzept gehört zu einer anderen Firma als dieser Laden."
# Welle 1c: das Feld `marke` ist ein Kurzname, aber dieser Laden darf fuer sie keine Auftraege geben. Liegt am
# Konzept, nicht am Laden: die Uebergabe wird verworfen (nicht in SAETZE_LADEN).
SATZ_MARKE_NICHT_FREI = "Dieser Laden ist für die Marke {marke} nicht freigegeben."
MANDANTEN_ERLAUBT_ENV = "MARKETING_MANDANTEN_ERLAUBT"
_KURZNAME = re.compile(r"^[a-z][a-z0-9]{1,30}$")
SATZ_KEIN_AUFTRAGSBUCH = "Aufträge gibt es in diesem Laden noch nicht."     # derselbe Satz wie bei der Annahme
SATZ_NICHT_EINGERICHTET = "Die Übergabe ist auf diesem Laden noch nicht eingerichtet."
SATZ_NICHT_LESBAR = "Die Übergaben sind gerade nicht lesbar."
SATZ_UNKLAR = ("Ob der Auftrag angelegt wurde, ist unklar. Die Übergabe ist gespeichert und wird "
               "bei Bedarf automatisch nachgeholt.")
# Fehlt die Tabelle (oder die Funktion/das Recht im Auftragsbuch), ist die Uebergabe auf diesem Laden nicht
# eingerichtet: das ist ein Ausfall, keine Ablehnung.
NICHT_EINGERICHTET = (psycopg.errors.UndefinedTable, psycopg.errors.UndefinedFunction,
                      psycopg.errors.InsufficientPrivilege, psycopg.errors.InvalidSchemaName)
# Die Saetze, die auftrag_buch._satz fuer die Tagesgrenzen bildet (Annahme: 429 statt 409).
SAETZE_TAGESGRENZE = frozenset({"Heute sind schon zwei Videos bestellt – morgen wieder.",
                                "Die Tagesgrenze für Aufträge ist erreicht – morgen wieder."})
# Formen des Kurzvideos mit eigenem Schalter, Pruefer und Schluessel, erkannt an `form` im Umschlag.
EIGENE_FORMEN = (strich_konzept, song_konzept)
# Ablehnungen, die am Laden liegen und nicht am Konzept: die Uebergabe wird dafuer nie verworfen.
SAETZE_LADEN = frozenset({SATZ_KEIN_AUFTRAGSBUCH, SATZ_KEINE_FIRMA, kurzvideo_konzept.SATZ_AUS,
                          *(f.SATZ_AUS for f in EIGENE_FORMEN)})
# Staende eines Auftrags, der noch laeuft (alle ausser fertig, abgebrochen, fehler, abgelaufen; 096/098).
LAUFENDE_STAENDE = ("offen", "in_arbeit", "werkbank", "erzeugt", "wartet_freigabe")

NACHHOLUNG = "nachholung"                # entschieden_von der nachgeholten Uebergaben

_LAEUFT = re.compile(r"^Dieses Konzept läuft schon als Auftrag [0-9a-f]{8}\.$")


class Anlage(NamedTuple):
    """Ergebnis von `anlegen`: die volle id der neuen Uebergabe ("" wenn keine), der Satz einer Abweisung und bei
    Doppelschutz die volle id des Auftrags, der aus demselben Konzept noch laeuft."""
    kennung: str
    satz: str | None
    laeuft: str | None


def _log(status: str, kennung, sha: str) -> None:
    LOG.info("video-uebergabe status=%s id=%s hash=%s", status, str(kennung)[:8], str(sha)[:8])


def ist_tagesgrenze(satz) -> bool:
    return satz in SAETZE_TAGESGRENZE


def ist_laeuft(satz) -> bool:
    """Ist das der Satz des Doppelschutzes (SATZ_LAEUFT mit Kurz-id)?"""
    return isinstance(satz, str) and bool(_LAEUFT.fullmatch(satz))


def _sperre(conn) -> None:
    conn.execute("select pg_advisory_xact_lock(hashtext(%s))", ("video_uebergabe:" + server.SCHEMA,))


def _laden() -> str:
    return os.environ.get("LADEN_PRAEFIX", "").strip() or "sales"


def _eigene_form(konzept: dict):
    """Das Modul der Form eines Umschlags (EIGENE_FORMEN), None beim gewoehnlichen Kurzvideo und beim langen Konzept."""
    if not kurzvideo_konzept.ist_umschlag(konzept):
        return None
    return next((f for f in EIGENE_FORMEN if konzept["kurzvideo"].get("form") == f.FORM), None)


def schluessel(konzept: dict, marke: str) -> tuple[str, ...]:
    """Die Schluessel des Doppelschutzes fuer ein (bereinigtes) Konzept und die Marke des Auftrags (aus
    `marke_des_auftrags`). Der erste wird gespeichert und geht ins Auftragsbuch: der Hash ueber das Konzept ohne
    `firma` und `marke`, fuer eine andere Marke als die des Ladens mit dieser Marke als `marke`. Fuer die Marke des
    Ladens folgen die Hashes von vor Welle 1c (samt `firma`), soweit sie anders sind: so wurden die Zeilen von davor
    gespeichert, und nur fuer die Marke des Ladens gab es sie. Gefragt werden die `firma` dieses Konzepts, `firma`
    gleich MARKETING_MANDANT in der eingetragenen Schreibweise und `firma: ""` (vor Welle 1c wie keine Firma
    angenommen): hoechstens vier Schluessel. Andere alte Schreibweisen (Leerzeichen oder BOM am Rand, nur
    Leerzeichen) findet nur der Weg mit genau dieser `firma` (Runbook, Video-Uebergaben).
    Ein Kurzvideo hat genau einen Schluessel (alte Hashes gibt es dort nicht)."""
    laden = os.environ.get("MARKETING_MANDANT", "").strip()
    if kurzvideo_konzept.ist_umschlag(konzept):
        form = _eigene_form(konzept) or kurzvideo_konzept
        return (form.schluessel(konzept, None if marke == laden else marke),)
    inhalt = {k: v for k, v in konzept.items() if k not in ("firma", "marke")}
    if marke != laden:
        inhalt["marke"] = marke
        return (video_konzept.block_hash(inhalt),)
    schl = [video_konzept.block_hash(inhalt)]
    eigene = {k: v for k, v in konzept.items() if k != "marke"}
    for alt in (eigene, {**inhalt, "firma": laden}, {**inhalt, "firma": ""}):
        h = video_konzept.block_hash(alt)
        if h not in schl:
            schl.append(h)
    return tuple(schl)


def _schluessel_der_zeile(konzept, gespeichert: str) -> list[str]:
    """Der gespeicherte Schluessel einer Zeile und die, die ihr Konzept heute ergibt (wenn die Marke bestimmbar ist)."""
    schl = [gespeichert]
    if not isinstance(konzept, dict):
        return schl
    marke, satz = marke_des_auftrags(konzept)
    if not satz:
        schl += [s for s in schluessel(konzept, marke) if s not in schl]
    return schl


def _laeuft(conn, *shas: str) -> str | None:
    """Volle id eines noch laufenden Auftrags aus einer bestaetigten Uebergabe mit einem dieser Schluessel (bei
    mehreren der juengsten Uebergabe), sonst None. Jede gefundene Uebergabe zaehlt, nicht nur die juengste: eine alte
    Zeile kann noch laufen, waehrend eine neuere unter einem anderen Schluessel fertig ist. Das Auftragsbuch wird nur
    gefragt, wenn es eine solche Uebergabe gibt."""
    zeilen = conn.execute("select auftrag_id from video_uebergabe where konzept_sha = any(%s) "
                          "and status = 'bestaetigt' and auftrag_id is not null "
                          "order by entschieden_am desc nulls last", (list(shas),)).fetchall()
    if not zeilen:
        return None

    def q(sql, params=()):
        cur = conn.execute(sql, params)
        return cur.fetchall() if cur.description else []

    laufend = {str(a.get("id")) for a in auftrag_buch.eigene(q, _laden(), list(LAUFENDE_STAENDE))
               if isinstance(a, dict)}
    for z in zeilen:
        if str(z["auftrag_id"]) in laufend:
            return str(z["auftrag_id"])
    return None


def anlegen(konzept: dict, sha: str, *frueher: str) -> Anlage:
    """-> Anlage(volle id, None, None) oder Anlage("", Fehlersatz, laufende Auftrags-id | None). `sha` ist der
    Schluessel, unter dem die Uebergabe gespeichert wird, `frueher` weitere, die nur gefragt werden (`schluessel`).
    Zaehlen, Doppelpruefungen und Einfuegen laufen unter einer Beratungssperre je Schema: zwei gleichzeitige Anlagen
    ergeben hoechstens OFFEN_MAX offene und nie zwei Auftraege aus demselben Konzept."""
    alle = [sha, *frueher]
    try:
        with server.pool.connection() as conn:
            _sperre(conn)
            conn.execute("update video_uebergabe set status = 'abgelaufen', entschieden_am = now() "
                         f"where status = 'offen' and erstellt_am <= now() - {VERFALL}")
            if conn.execute("select 1 as x from video_uebergabe where konzept_sha = any(%s) "
                            "and status in ('offen','wird_uebergeben')", (alle,)).fetchone():
                return Anlage("", SATZ_DOPPELT, None)
            laeuft = _laeuft(conn, *alle)
            if laeuft:                               # die Auftrags-id ist keine Uebergabe: eigenes Feld im Log
                LOG.info("video-uebergabe status=laeuft auftrag=%s hash=%s", laeuft[:8], str(sha)[:8])
                return Anlage("", SATZ_LAEUFT.format(kurz=laeuft[:8]), laeuft)
            n = conn.execute("select count(*) as n from video_uebergabe "
                             "where status in ('offen','wird_uebergeben')").fetchone()["n"]
            if n >= OFFEN_MAX:
                return Anlage("", SATZ_VOLL, None)
            z = conn.execute("insert into video_uebergabe (konzept, konzept_sha) values (%s::jsonb, %s) "
                             "returning id", (json.dumps(konzept, ensure_ascii=False), sha)).fetchone()
    except psycopg.errors.UniqueViolation:           # Rueckhalt: der Teil-Unique-Index auf konzept_sha
        return Anlage("", SATZ_DOPPELT, None)
    _log("vorbereitet", z["id"], sha)
    return Anlage(str(z["id"]), None, None)


def offene() -> list[dict]:
    """Offene, nicht abgelaufene Uebergaben, aelteste zuerst. `alter_s`: Alter in Sekunden nach der DB-Uhr."""
    return server._q("select u.id, u.konzept, u.konzept_sha, u.fehler, u.erstellt_am, "
                     "extract(epoch from (now() - u.erstellt_am))::int as alter_s, "
                     # schon einmal bestaetigt? (Auftragsnummer der juengsten Bestaetigung mit demselben Hash)
                     "(select b.auftrag_id from video_uebergabe b where b.konzept_sha = u.konzept_sha "
                     "and b.status = 'bestaetigt' order by b.entschieden_am desc limit 1) as frueher_auftrag "
                     "from video_uebergabe u where u.status = 'offen' "
                     f"and u.erstellt_am > now() - {VERFALL} order by u.erstellt_am")


def laeuft_fuer(kennung) -> str | None:
    """Volle id des Auftrags, der aus dem Konzept dieser Uebergabe noch laeuft (Doppelschutz), sonst None."""
    if not _gueltig(kennung):
        return None
    with server.pool.connection() as conn:
        z = conn.execute("select konzept, konzept_sha from video_uebergabe where id = %s", (kennung,)).fetchone()
        return _laeuft(conn, *_schluessel_der_zeile(z["konzept"], z["konzept_sha"])) if z else None


def zustand(kennung) -> dict | None:
    """Status, Auftrag und letzter Ablehnungssatz EINER Uebergabe (ohne das Konzept) - die Ergebniszeile der Seite
    leitet sich daraus ab, nicht aus Werten im Link. None: unbekannt."""
    if not _gueltig(kennung):
        return None
    z = server._q("select status, auftrag_id, fehler from video_uebergabe where id = %s", (kennung,))
    return z[0] if z else None


def warum_nicht(kennung, conn=None) -> tuple[str, str]:
    """Warum sich eine Uebergabe nicht entscheiden laesst: ("fehlt"|"abgelaufen"|"entschieden", Satz)."""
    if not _gueltig(kennung):
        return "fehlt", SATZ_FEHLT
    if conn is None:
        with server.pool.connection() as eigene:
            return warum_nicht(kennung, eigene)
    z = conn.execute("select status from video_uebergabe where id = %s", (kennung,)).fetchone()
    if z is None:
        return "fehlt", SATZ_FEHLT
    if z["status"] == "offen":           # offen, aber zu alt: jetzt als abgelaufen eintragen
        conn.execute("update video_uebergabe set status = 'abgelaufen', entschieden_am = now() "
                     "where id = %s and status = 'offen'", (kennung,))
        return "abgelaufen", SATZ_ABGELAUFEN
    if z["status"] == "abgelaufen":
        return "abgelaufen", SATZ_ABGELAUFEN
    return "entschieden", SATZ_ENTSCHIEDEN


def verwerfen(kennung, von: str) -> bool:
    if not _gueltig(kennung):
        return False
    z = server._q("update video_uebergabe set status = 'verworfen', entschieden_am = now(), "
                  "entschieden_von = %s where id = %s and status = 'offen' "
                  f"and erstellt_am > now() - {VERFALL} returning id, konzept_sha", (von, kennung))
    if z:
        _log("verworfen", z[0]["id"], z[0]["konzept_sha"])
    return bool(z)


def _erlaubte_marken() -> list[str]:
    """Die Kurznamen aus MARKETING_MANDANTEN_ERLAUBT (durch Komma getrennt, je getrimmt; leere Eintraege zaehlen
    nicht). Ein Eintrag, der kein Kurzname ist, zaehlt nicht; dazu eine Warnzeile, die den Wert nicht nennt."""
    eintraege = [e.strip() for e in os.environ.get(MANDANTEN_ERLAUBT_ENV, "").split(",")]
    eintraege = [e for e in eintraege if e]
    gueltig = [e for e in eintraege if _KURZNAME.fullmatch(e)]
    if len(gueltig) < len(eintraege):
        LOG.warning("%s: %d Eintraege sind keine Kurznamen und zaehlen nicht", MANDANTEN_ERLAUBT_ENV,
                    len(eintraege) - len(gueltig))
    return gueltig


def marke_des_auftrags(konzept: dict) -> tuple[str | None, str | None]:
    """Die Marke (mandant), fuer die der Auftrag angelegt wird -> (mandant, None) oder (None, Satz).

    Ohne Marke des Ladens (MARKETING_MANDANT leer) gibt es keinen Auftrag.

    Ohne Feld `marke` im Konzept gilt genau die Regel von vor Welle 1c: keine `firma` oder `firma` (wie JavaScript
    getrimmt) gleich der Marke des Ladens -> Marke des Ladens, jede andere `firma` -> SATZ_FIRMA. Die Freigabeliste
    wird auf diesem Weg nie gelesen: `firma` steht in der Konzeptdatei, und die schreibt das Modell.

    Das Feld `marke` setzt nur Rowboat-Auftraege, aus der aktiven Marke der App. Es muss genau ein Kurzname sein
    (nicht getrimmt, nicht klein geschrieben), sonst SATZ_FIRMA; eine `firma` daneben muss genau gleich sein, sonst
    SATZ_FIRMA (ein Widerspruch wird abgelehnt, nicht aufgeloest). Die Marke des Ladens (ohne Gross- und
    Kleinschreibung) gilt immer, sonst ein Eintrag aus MARKETING_MANDANTEN_ERLAUBT, sonst SATZ_MARKE_NICHT_FREI.
    Freier Text steht nie in einem Satz.

    Beim Kurzvideo (Umschlag) gilt dieselbe Regel fuer das Feld `marke` darin; eine `firma` gibt es dort nicht. Die
    `marke` setzt dort nicht die App, sondern der Agent, wenn der Betreiber sie im Gespraech nennt: allein die
    Freigabeliste begrenzt, fuer welche Marken das geht."""
    if kurzvideo_konzept.ist_umschlag(konzept):
        konzept = {k: w for k, w in konzept["kurzvideo"].items() if k == "marke"}
    mandant = os.environ.get("MARKETING_MANDANT", "").strip()
    if not mandant:
        return None, SATZ_KEINE_FIRMA
    firma = konzept.get("firma")
    if "marke" not in konzept:                           # wie vor Welle 1c
        if isinstance(firma, str) and js_trim(firma) and js_trim(firma) != mandant:
            return None, SATZ_FIRMA
        return mandant, None
    marke = konzept["marke"]
    if not isinstance(marke, str) or not _KURZNAME.fullmatch(marke):
        return None, SATZ_FIRMA
    if firma is not None and firma != marke:
        return None, SATZ_FIRMA
    if marke == mandant.lower():
        return mandant, None
    for eintrag in _erlaubte_marken():
        if eintrag == marke:
            return eintrag, None
    return None, SATZ_MARKE_NICHT_FREI.format(marke=marke)


def _angaben(konzept: dict) -> tuple[dict | None, str | None]:
    """Die Angaben des Auftrags aus dem gespeicherten Konzept, neu geprueft -> (Angaben, None) | (None, Satz)."""
    form = _eigene_form(konzept)
    if form:
        satz = form.umschlag_pruefen(konzept)
        if satz:
            return None, satz
        kurzvideo = konzept["kurzvideo"]
        return {"thema": form.thema(kurzvideo[form.FORM]), "von": "rowboat", "kurzvideo": kurzvideo}, None
    if kurzvideo_konzept.ist_umschlag(konzept):
        satz = kurzvideo_konzept.umschlag_pruefen(konzept)
        if satz:
            return None, satz
        kurzvideo = konzept["kurzvideo"]
        return {**kurzvideo_konzept.angaben(kurzvideo), "von": "rowboat", "kurzvideo": kurzvideo}, None
    satz = video_konzept.pruefen(konzept)                # der gemeinsame Pruefer, dieselben Regeln wie bei der Annahme
    if satz:
        return None, satz
    return {"thema": js_trim(konzept["thema"]), "beschreibung": video_konzept.beschreibung_aus(konzept),
            "minuten": int(konzept["minuten"]), "zielgruppe": js_trim(konzept["zielgruppe"]), "von": "rowboat",
            "konzept": konzept}, None


def _bestellung(kennung: str, konzept: dict):
    """Die Angaben des Auftrags aus dem gespeicherten Konzept, mit denselben Pruefungen wie bei der Annahme
    (Laden mit Auftragsbuch, gemeinsamer Pruefer, Marke) -> ((laden, mandant, eingabe), None) oder (None, Fehlersatz).
    Die Marke wird hier neu bestimmt: gilt die Freigabe nicht mehr, wird nichts angelegt."""
    if server.SCHEMA not in server._AUFTRAG_SCHEMAS:      # wie bei der Annahme; die Zeile bleibt offen, der Satz steht dabei
        return None, SATZ_KEIN_AUFTRAGSBUCH
    angaben, satz = _angaben(konzept)
    if satz:
        return None, satz
    mandant, satz = marke_des_auftrags(konzept)
    if satz:
        return None, satz
    laden = _laden()
    sha = schluessel(konzept, mandant)[0]                # derselbe Schluessel wie bei der Annahme
    return (laden, mandant, {**angaben, "konzept_sha": sha, "uebergabe": kennung}), None


def bestaetigen(kennung, von: str, ablehnung_verwirft: bool = False,
                alter_egal: bool = False) -> tuple[str, dict | str]:
    """Das Ja. -> ("ok", {"auftrag": 8 Hex, "id": UUID}) | ("abgelehnt", Satz; der Satz steht in `fehler`, die
    Uebergabe bleibt offen bzw. wird mit `ablehnung_verwirft` verworfen - nie bei der Tagesgrenze und bei Saetzen,
    die am Laden liegen) | ("fehlt"|"abgelaufen"|"entschieden", Satz).
    `alter_egal` ueberspringt die 24-Stunden-Grenze (nur fuer die Nachholung). Eine Stoerung wirft (alles zurueck)."""
    if not _gueltig(kennung):
        return "fehlt", SATZ_FEHLT
    with server.pool.connection() as conn:
        return _bestaetigen(conn, kennung, von, ablehnung_verwirft, alter_egal)


def _bestaetigen(conn, kennung: str, von: str, ablehnung_verwirft: bool, alter_egal: bool,
                 wieder_oeffnen: bool = False) -> tuple[str, dict | str]:
    """Das Ja in der Transaktion von `conn`. `wieder_oeffnen`: eine abgelaufene Uebergabe vorher (in derselben
    Transaktion) auf `offen` setzen - nur die Nachholung; ("doppelt", Satz), wenn dasselbe Konzept noch offen liegt."""
    stoerung: list[Exception] = []

    def q(sql, params=()):
        try:
            cur = conn.execute(sql, params)
        except psycopg.errors.RaiseException:
            raise                                    # Ablehnung des Auftragsbuchs (RAISE EXCEPTION, P0001)
        except Exception as f:                       # noqa: BLE001 - Stoerung: Rechte, fehlende Funktion, Netz
            stoerung.append(f)
            raise
        return cur.fetchall() if cur.description else []

    _sperre(conn)                                    # vor jeder Zeilensperre, wie in `anlegen`
    if wieder_oeffnen:
        a = conn.execute("select konzept, konzept_sha from video_uebergabe where id = %s", (kennung,)).fetchone()
        if a and conn.execute("select 1 as x from video_uebergabe where id <> %s and konzept_sha = any(%s) "
                              "and status in ('offen','wird_uebergeben')",
                              (kennung, _schluessel_der_zeile(a["konzept"], a["konzept_sha"]))).fetchone():
            return "doppelt", SATZ_DOPPELT
        conn.execute("update video_uebergabe set status = 'offen', entschieden_am = null, entschieden_von = null "
                     "where id = %s and status = 'abgelaufen'", (kennung,))
    # 1. Anspruch: nur eine offene (sonst nicht abgelaufene) Uebergabe; die Zeilensperre haelt bis zum Ende.
    alter = "" if alter_egal else f"and erstellt_am > now() - {VERFALL}"
    z = conn.execute("update video_uebergabe set status = 'wird_uebergeben', entschieden_am = now(), "
                     f"entschieden_von = %s where id = %s and status = 'offen' {alter} "
                     "returning id, konzept, konzept_sha", (von, kennung)).fetchone()
    if z is None:
        return warum_nicht(kennung, conn)
    konzept = z["konzept"] if isinstance(z["konzept"], dict) else {}
    # 2. Pruefungen, Doppelschutz und Auftrag (mit der Tagesgrenze) in diesem Moment; Sicherungspunkt um die Anlage.
    bestellung, satz = _bestellung(kennung, konzept)
    aid = None
    if bestellung is not None:                       # gespeicherter Schluessel und die, die das Konzept heute ergibt
        laeuft = _laeuft(conn, z["konzept_sha"], *schluessel(konzept, bestellung[1]))
        if laeuft:
            satz = SATZ_LAEUFT.format(kurz=laeuft[:8])
    if bestellung is not None and satz is None:
        try:
            with conn.transaction():
                aid = auftrag_buch.anlegen(q, *bestellung[:2], "video", bestellung[2])
        except auftrag_buch.AuftragAbgelehnt as e:
            if stoerung:
                # `auftrag_buch.anlegen` macht aus JEDEM Fehler einen Ablehnungssatz. Eine Stoerung (fehlende
                # Rechte, fehlende Funktion, Verbindung) ist aber keine Ablehnung: alles zurueck, 503 an die Seite.
                raise stoerung[0] from None
            satz = e.grund
    if satz is not None:
        if ablehnung_verwirft and satz not in SAETZE_LADEN and not ist_tagesgrenze(satz):
            conn.execute("update video_uebergabe set status = 'verworfen', fehler = %s where id = %s",
                         (satz, kennung))
            _log("verworfen", z["id"], z["konzept_sha"])
        else:
            conn.execute("update video_uebergabe set status = 'offen', fehler = %s, entschieden_am = null, "
                         "entschieden_von = null where id = %s", (satz, kennung))
            _log("abgelehnt", z["id"], z["konzept_sha"])
        return "abgelehnt", satz
    # 3. Statuswechsel in derselben Transaktion wie die Anlage.
    conn.execute("update video_uebergabe set status = 'bestaetigt', auftrag_id = %s::uuid, fehler = null "
                 "where id = %s", (aid, kennung))
    _log("bestaetigt", kennung, z["konzept_sha"])
    return "ok", {"auftrag": aid[:8], "id": aid}


def nachholen(alte_tage: int = 0, ausfuehren: bool = True) -> list[dict]:
    """Liegen gebliebene Uebergaben zu Auftraegen machen (Spec 5.6), aelteste zuerst.

    Die Zeilen: `offen` der letzten 24 Stunden; mit `alte_tage > 0` dazu `offen` und `abgelaufen` dieser Tage.
    Ohne `ausfuehren` nur die Liste [{kennung8, status, erstellt_am}], es aendert sich nichts. Mit `ausfuehren`
    wird jede Zeile bestaetigt (von "nachholung", Ablehnung -> verworfen, mit `alte_tage` ohne 24-Stunden-Grenze;
    eine abgelaufene vorher in derselben Transaktion wieder `offen`); jeder Eintrag bekommt `ergebnis` ("ok" mit
    `auftrag`, sonst mit `satz`, oder "stoerung"). Bei einer Stoerung, an der Tagesgrenze und bei einem Satz, der am
    Laden liegt, hoert es auf: der Rest bleibt liegen. Eine Zeile an der Tagesgrenze bleibt `offen` und wird in
    spaeteren Takten wieder versucht, bis die Grenze den Auftrag zulaesst (spaetestens bis sie nach 24 h verfaellt)."""
    tage = max(int(alte_tage), 0)
    if tage:
        zeilen = server._q("select id, status, erstellt_am from video_uebergabe "
                           "where status in ('offen','abgelaufen') and erstellt_am > now() - make_interval(days => %s) "
                           "order by erstellt_am, id", (tage,))
    else:
        zeilen = server._q("select id, status, erstellt_am from video_uebergabe where status = 'offen' "
                           f"and erstellt_am > now() - {VERFALL} order by erstellt_am, id")
    ergebnisse: list[dict] = []
    for z in zeilen:
        kennung = str(z["id"])
        eintrag = {"kennung8": kennung[:8], "status": z["status"], "erstellt_am": z["erstellt_am"]}
        ergebnisse.append(eintrag)
        if not ausfuehren:
            continue
        try:
            with server.pool.connection() as conn:
                art, wert = _bestaetigen(conn, kennung, NACHHOLUNG, True, bool(tage),
                                         wieder_oeffnen=z["status"] == "abgelaufen")
        except Exception as f:                       # noqa: BLE001 - Stoerung: der Rest bleibt liegen
            LOG.error("video-uebergabe nachholen abgebrochen: %s id=%s", type(f).__name__, kennung[:8])
            eintrag["ergebnis"] = "stoerung"
            break
        eintrag["ergebnis"] = art
        if art == "ok":
            eintrag["auftrag"] = wert["auftrag"]
            continue
        eintrag["satz"] = wert
        if art == "abgelehnt" and (ist_tagesgrenze(wert) or wert in SAETZE_LADEN):
            break
    return ergebnisse
