"""Post-Assistent 3b: Kernfunktionen der Agenten-Werkzeuge (Suchen, Lesen, Uebersicht).

Jede Funktion bekommt den `Betrachter` als Parameter und gibt ein Dict zurueck. Was ein
Betrachter sehen darf, entscheiden allein `post_struktur.sichtbar_sql` und
`post_struktur._spalten(agent=...)`; hier wird nichts aufgeweicht, nur zusammengesetzt.
`server.py` meldet die Werkzeuge mit `BETREIBER_AGENT` an (nur Business); 3c meldet
dieselben Funktionen an einem eigenen Zugang mit einem anderen Betrachter an.

Vertrag:
- REIN LESEND: kein Schreiben in `post_mails`, kein IMAP.
- Nur geprueft lesbare Mails liefern Auszug oder Text; alle anderen (ungeprueft, markiert,
  gesendet, sensibel) nur Kopf und `hinweis` (3a.4/3a.5, Ruling S1).
- Keine Mailinhalte, Betreffe, Fragen oder Adressen in Logs.

Rulings (Plan 2026-11-24, 3b):
- W1 "Wir warten auf Antwort": die letzte sichtbare Mail einer Unterhaltung ist gesendet,
  aelter als WARTEN_TAGE und juenger als WARTEN_HORIZONT_TAGE, und ihre Empfaenger sind
  nicht nur Adressen eigener Konten.
- W2 "Heute wichtig": offene eingehende Mails mit (fuer den Betrachter sichtbarer)
  Dringlichkeit sofort/heute, zuerst sofort, dann die neuesten.
- W3 "Ohne Handlungsbedarf": eingehende Mails seit gestern 0:00 mit Dringlichkeit nichts
  oder Ziel zur_info/loeschen, nur als Anzahl.
"""
from __future__ import annotations

import email.utils
import logging
import uuid
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

import post_erledigt
import post_struktur as ps

log = logging.getLogger("post_werkzeuge")

BERLIN = ZoneInfo("Europe/Berlin")
WARTEN_TAGE = 5
WARTEN_HORIZONT_TAGE = 60
LISTE_MAX = 10
ANZAHL_MAX = 50
NICHT_GEFUNDEN = "Mail nicht gefunden."


def _mail_id(roh) -> str | None:
    """`post:<uuid>` oder blanke UUID -> UUID-Text; alles andere None."""
    text = str(roh or "").strip()
    if text.lower().startswith("post:"):
        text = text[5:].strip()
    try:
        return str(uuid.UUID(text))
    except ValueError:
        return None


def _zusatz(b: ps.Betrachter, ids: list) -> dict:
    """Je Mail-Id: erledigt, beantwortet, unterhaltung_laenge, postfach.

    Unterhaltungen zaehlen nur Mails, die `b` sieht (sichtbar_sql auch innen):
    sonst verriete die Laenge eine private Mail im selben Faden."""
    import server
    if not ids:
        return {}
    innen, innen_p = ps.sichtbar_sql(b, "u")
    aussen, aussen_p = ps.sichtbar_sql(b)
    zeilen = server._q(
        "select m.id, m.erledigt_am is not null as erledigt, k.kennung as postfach, "
        "case when m.richtung = 'eingang' and m.unterhaltung is not null then exists ("
        "select 1 from post_mails u where u.unterhaltung = m.unterhaltung "
        "and u.besitzer = m.besitzer and u.richtung = 'gesendet' "
        f"and u.status <> 'geloescht' and u.datum > m.datum and {innen}) "
        "else false end as beantwortet, "
        "case when m.unterhaltung is null then 1 else (select count(*) from post_mails u "
        "where u.unterhaltung = m.unterhaltung and u.besitzer = m.besitzer "
        f"and u.status <> 'geloescht' and {innen}) end as unterhaltung_laenge "
        "from post_mails m left join post_konten k on k.id = m.konto_id "
        f"where m.id = any(%s) and {aussen}",
        innen_p + innen_p + [[str(i) for i in ids]] + aussen_p)
    return {str(z["id"]): z for z in zeilen}


def _kopf(z: dict, zusatz: dict) -> dict:
    """Ein Eintrag in Treffer- und Unterhaltungslisten (Form von `suchen`)."""
    import server
    extra = zusatz.get(str(z["id"]), {})
    hinweis = server._agent_hinweis(z)
    eintrag = {
        "id": f"post:{z['id']}",
        "richtung": z.get("richtung"),
        "von": z.get("von"),
        "an": z.get("an"),
        "betreff": z.get("betreff"),
        "datum": z.get("datum"),
        "postfach": extra.get("postfach") or "",
        "fach": z.get("fach"),
        "dringlichkeit": server._agent_dringlichkeit(z),
        "erledigt": bool(extra.get("erledigt")),
        "beantwortet": bool(extra.get("beantwortet")),
        "unterhaltung_laenge": int(extra.get("unterhaltung_laenge") or 1),
    }
    if hinweis:
        # Nur Kopf: kein Empfaenger, kein Auszug, keine Dringlichkeit (3a.5).
        eintrag["an"] = None
        eintrag["dringlichkeit"] = None
        eintrag.update(hinweis)
    else:
        eintrag["auszug"] = z.get("auszug")
    return eintrag


def _eintraege(b: ps.Betrachter, zeilen: list[dict]) -> list[dict]:
    zusatz = _zusatz(b, [z["id"] for z in zeilen])
    return [_kopf(z, zusatz) for z in zeilen]


def _konto_id(postfach: str) -> tuple[str, bool]:
    """(konto_id, gueltig) fuer eine Konto-Kennung des Container-Besitzers."""
    import server
    wahl = str(postfach or "").strip().lower()
    if not wahl:
        return "", True
    besitzer = ps.container_besitzer()
    if not besitzer:
        return "", False
    z = server._q("select id from post_konten where besitzer = %s and kennung = %s",
                  (besitzer, wahl))
    return (str(z[0]["id"]), True) if z else ("", False)


def suchen(b: ps.Betrachter, frage: str, postfach: str = "", anzahl: int = 20) -> dict:
    """Hybride Suche (Stufe 2) ueber die Mails, die `b` sieht, beide Richtungen.

    {"treffer": [...], "nur_wortsuche": bool}; ein unbekanntes Postfach ergibt keine
    Treffer und einen festen `hinweis` (ohne andere Kennungen zu nennen)."""
    import post_suche
    try:
        anzahl = max(1, min(int(anzahl), ANZAHL_MAX))
    except (TypeError, ValueError):
        anzahl = 20
    konto_id, gueltig = _konto_id(postfach)
    if not gueltig:
        return {"treffer": [], "nur_wortsuche": False,
                "hinweis": "Dieses Postfach ist nicht eingerichtet."}
    erg = post_suche.suchen(b, str(frage or ""), konto_id=konto_id, grenze=anzahl)
    return {"treffer": _eintraege(b, erg["treffer"]),
            "nur_wortsuche": bool(erg["nur_wortsuche"])}


def mail_lesen(b: ps.Betrachter, mail_id) -> dict:
    """{"mail": {...}, "unterhaltung": [...]} oder {"fehler": NICHT_GEFUNDEN}.

    Unbekannt, fremd, unsichtbar und kaputt antworten gleich. Text (im Pruefenster, mit
    `gekuerzt`), Empfaenger und Anhaenge nur bei lesbaren Mails; die Unterhaltung
    (aufsteigend nach Datum) traegt Eintraege in der Form von `suchen`, auch hier nur
    das, was `b` sieht. Ohne Unterhaltung ist sie leer."""
    mid = _mail_id(mail_id)
    if mid is None:
        return {"fehler": NICHT_GEFUNDEN}
    z = ps.mail_lesen(b, mid)
    if z is None:
        return {"fehler": NICHT_GEFUNDEN}
    mail = _kopf(z, _zusatz(b, [z["id"]]))
    if "hinweis" not in mail:
        mail.pop("auszug", None)
        mail["text"] = z.get("text")
        mail["gekuerzt"] = bool(z.get("text_gekuerzt"))
        mail["anhaenge"] = list(z.get("anhaenge") or [])
    return {"mail": mail, "unterhaltung": _eintraege(b, ps.unterhaltung_lesen(b, mid))}


def _eigene_adressen() -> set[str]:
    import server
    besitzer = ps.container_besitzer()
    if not besitzer:
        return set()
    return {str(z["adresse"]).strip().lower() for z in server._q(
        "select adresse from post_konten where besitzer = %s", (besitzer,))}


def _nur_eigene(an: str | None, eigene: set[str]) -> bool:
    """True, wenn es keinen Empfaenger gibt oder alle Empfaenger eigene Adressen sind."""
    adressen = {a.strip().lower() for _, a in email.utils.getaddresses([an or ""])
                if "@" in a}
    return not adressen or adressen <= eigene


def uebersicht(b: ps.Betrachter, jetzt: datetime | None = None) -> dict:
    """Daten fuer die Morgenuebersicht (Spec §1). Alle Zahlen laufen ueber sichtbar_sql(b);
    Listen hoechstens LISTE_MAX Eintraege, `anzahl` immer die Gesamtzahl. "heute" und
    "seit gestern" gelten in Europe/Berlin."""
    import server
    jetzt = jetzt or datetime.now(BERLIN)
    if jetzt.tzinfo is None:
        raise ValueError("jetzt braucht eine Zeitzone")
    ort = jetzt.astimezone(BERLIN)
    gestern = datetime.combine(ort.date() - timedelta(days=1), time(0, 0), tzinfo=BERLIN)
    sicht, sp = ps.sichtbar_sql(b)
    spalten = ps._spalten(agent=b.ist_agent)

    # W2: die Dringlichkeit so, wie der Betrachter sie sieht (_spalten leert sie bei
    # Nur-Kopf-Mails) - eine markierte Mail kommt nicht ueber ihren Text nach oben.
    wichtig_sql = (f"from (select {spalten} from post_mails m "
                   f"where {sicht} and {post_erledigt.offen_sql()}) x "
                   "where x.dringlichkeit in ('sofort', 'heute')")
    wichtig_n = server._q(f"select count(*) as n {wichtig_sql}", sp)[0]["n"]
    wichtig = server._q(
        f"select x.* {wichtig_sql} order by (x.dringlichkeit = 'sofort') desc, "
        "x.datum desc nulls last, x.id limit %s", sp + [LISTE_MAX])

    # W1: Kandidaten in SQL, Empfaenger-Pruefung in Python (Adresslisten).
    innen, ip = ps.sichtbar_sql(b, "u")
    warten_roh = server._q(
        f"select {spalten}, m.an as an_roh from post_mails m where {sicht} "
        "and m.richtung = 'gesendet' and m.status <> 'geloescht' "
        "and m.datum <= %s and m.datum > %s "
        "and not exists (select 1 from post_mails u where u.besitzer = m.besitzer "
        "and u.unterhaltung = m.unterhaltung and u.id <> m.id "
        f"and coalesce(u.datum, u.gesehen_am) > m.datum and {innen}) "
        "order by m.datum asc, m.id",
        sp + [jetzt - timedelta(days=WARTEN_TAGE),
              jetzt - timedelta(days=WARTEN_HORIZONT_TAGE)] + ip)
    eigene = _eigene_adressen()
    warten_alle = [z for z in warten_roh if not _nur_eigene(z.get("an_roh"), eigene)]
    warten = _eintraege(b, warten_alle[:LISTE_MAX])
    for eintrag, z in zip(warten, warten_alle):
        eintrag["tage"] = (jetzt - z["datum"]).days

    erledigt_sql = (f"from post_mails m where {sicht} and m.richtung = 'eingang' "
                    "and m.erledigt_am >= %s")
    erledigt_n = server._q(f"select count(*) as n {erledigt_sql}", sp + [gestern])[0]["n"]
    erledigt = server._q(
        f"select {spalten} {erledigt_sql} order by m.erledigt_am desc, m.id limit %s",
        sp + [gestern, LISTE_MAX])

    def zahl(bedingung: str, extra: list | None = None) -> int:
        return int(server._q(
            f"select count(*) as n from post_mails m where {sicht} "
            f"and m.richtung = 'eingang' and {bedingung}", sp + (extra or []))[0]["n"])

    ergebnis = {
        "heute_wichtig": {"anzahl": int(wichtig_n), "mails": _eintraege(b, wichtig)},
        "wir_warten": {"anzahl": len(warten_alle), "mails": warten},
        "seit_gestern_erledigt": {"anzahl": int(erledigt_n),
                                  "mails": _eintraege(b, erledigt)},
        "zu_pruefen": {"anzahl": zahl(
            "m.status <> 'geloescht' and m.enthaelt_anweisung is true "
            "and m.anweisung_entscheid is null")},
        "ohne_handlungsbedarf": {"anzahl": zahl(
            "coalesce(m.datum, m.gesehen_am) >= %s "
            "and (m.dringlichkeit = 'nichts' or m.ziel in ('zur_info', 'loeschen'))",
            [gestern])},
        "noch_nicht_geprueft": {"anzahl": zahl(
            "m.status <> 'geloescht' and m.geprueft_am is null")},
    }
    log.info("uebersicht: wichtig=%d warten=%d erledigt=%d",
             ergebnis["heute_wichtig"]["anzahl"], ergebnis["wir_warten"]["anzahl"],
             ergebnis["seit_gestern_erledigt"]["anzahl"])
    return ergebnis
