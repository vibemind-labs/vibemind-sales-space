"""Einmal-Skript beim Ausrollen der Werkbank im Selbstlauf (10.12.2026): liegen gebliebene Video-Uebergaben aus
Rowboat werden Auftraege.

Reihenfolge beim Ausrollen: dieses Skript zuerst OHNE --ausfuehren laufen lassen, VOR dem Neustart von Sales. Nach
dem Neustart bestaetigt der Auftrag-Bote im ersten Takt selbst alle offenen Uebergaben, die juenger als 24 Stunden
sind (video_uebergabe.nachholen()); diese Liste zeigt also nur vorher, was dann geschieht. Abgelaufene und
offene, die aelter als 24 Stunden sind, holt nur dieses Skript mit --ausfuehren nach.

Ohne --ausfuehren wird nur gelesen:
- die Liste aus video_uebergabe.nachholen(alte_tage=14, ausfuehren=False): offen und abgelaufen der letzten 14 Tage,
  aelteste zuerst;
- die Video-Auftraege in wartet_freigabe, zu denen noch ein alter Eintrag im Freigabe-Eingang offen ist (Altbestand;
  der Bote schliesst ihn und legt fuer ein Video ohne Entwuerfe die Kanal-Entwuerfe an).

Mit --ausfuehren: erst dieselbe Liste, dann video_uebergabe.nachholen(alte_tage=14) und je Zeile das Ergebnis. Es
haelt bei einer Stoerung, an der Tagesgrenze und bei einem Satz an, der am Laden liegt; der Rest bleibt liegen
(spaeter erneut aufrufen). Eine Zeile an der Tagesgrenze bleibt offen. Rueckgabe 1 bei Stoerung, sonst 0. Ist
die Liste nicht vollstaendig lesbar, wird nichts ausgefuehrt (Rueckgabe 1).

Ausgabe nur Kurz-ids, Status und Zeiten, kein Konzeptinhalt. Im Container von sales-mcp (dort stehen SALES_DB_URL,
SALES_DB_SCHEMA, LADEN_PRAEFIX und MARKETING_MANDANT):

    python uebergaben_nachholen.py
    python uebergaben_nachholen.py --ausfuehren
"""
from __future__ import annotations

import argparse
import sys

import auftrag_buch
from auftrag_bote import VIDEO_HERKUNFT
import server
import video_uebergabe

TAGE = 14
SATZ_NICHT_AUSGEFUEHRT = "Die Liste war nicht vollstaendig lesbar: nichts ausgefuehrt."


def _zeit(wert) -> str:
    if wert is None:
        return "-"
    if hasattr(wert, "strftime"):
        return wert.strftime("%Y-%m-%d %H:%M %z")
    return str(wert)[:16].replace("T", " ")


def alte_eingaenge() -> list[dict]:
    """Video-Auftraege in wartet_freigabe mit einem noch offenen Eintrag im Freigabe-Eingang, aelteste zuerst."""
    auftraege = [a for a in auftrag_buch.eigene(server._q, video_uebergabe._laden(), ["wartet_freigabe"])
                 if isinstance(a, dict) and a.get("art") == "video"]
    if not auftraege:
        return []
    offen = {str(z["quelle_ref"]): z["erstellt_am"] for z in server._q(
        "select quelle_ref, erstellt_am from freigabe_eintraege where herkunft = %s and status = 'offen' "
        "and quelle_ref = any(%s)", (VIDEO_HERKUNFT, [str(a["id"]) for a in auftraege]))}
    return [{"auftrag8": str(a["id"])[:8], "stand": a.get("stand"), "geaendert": a.get("geaendert"),
             "eingang_seit": offen[str(a["id"])]} for a in auftraege if str(a["id"]) in offen]


def _zeigen() -> int:
    liste = video_uebergabe.nachholen(alte_tage=TAGE, ausfuehren=False)
    print(f"Uebergaben offen oder abgelaufen (letzte {TAGE} Tage), aelteste zuerst: {len(liste)}")
    for e in liste:
        print(f"  {e['kennung8']}  {e['status']:<10}  erstellt {_zeit(e.get('erstellt_am'))}")
    try:
        eingaenge = alte_eingaenge()
    except Exception as f:  # noqa: BLE001 - Auftragsbuch nicht erreichbar: nur der Typ, nie der Text
        print(f"Videos in wartet_freigabe: nicht lesbar ({type(f).__name__})")
        return 1
    print(f"Videos in wartet_freigabe mit altem Eintrag im Freigabe-Eingang: {len(eingaenge)}")
    for e in eingaenge:
        print(f"  {e['auftrag8']}  {e['stand']}  geaendert {_zeit(e.get('geaendert'))}  "
              f"Eintrag seit {_zeit(e.get('eingang_seit'))}")
    return 0


def _ergebnis(e: dict) -> str:
    art = e.get("ergebnis")
    if art == "ok":
        return f"ok, Auftrag {e.get('auftrag')}"
    if art == "stoerung":
        return "stoerung"
    return f"{art}: {e.get('satz')}"


def _haelt_an(e: dict) -> bool:
    satz = e.get("satz")
    return e.get("ergebnis") == "stoerung" or (
        e.get("ergebnis") == "abgelehnt" and (video_uebergabe.ist_tagesgrenze(satz)
                                             or satz in video_uebergabe.SAETZE_LADEN))


def _ausfuehren() -> int:
    print(f"Ausfuehren: nachholen(alte_tage={TAGE})")
    ergebnisse = video_uebergabe.nachholen(alte_tage=TAGE)
    for e in ergebnisse:
        print(f"  {e['kennung8']}  {e['status']:<10}  erstellt {_zeit(e.get('erstellt_am'))}  -> {_ergebnis(e)}")
    if ergebnisse and _haelt_an(ergebnisse[-1]):
        print("Angehalten: der Rest bleibt liegen (spaeter erneut aufrufen).")
    print(f"Fertig: {sum(e.get('ergebnis') == 'ok' for e in ergebnisse)} Auftraege angelegt.")
    return 1 if any(e.get("ergebnis") == "stoerung" for e in ergebnisse) else 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="uebergaben_nachholen",
        description="Video-Uebergaben (offen und abgelaufen, letzte 14 Tage) zu Auftraegen machen. Ohne "
                    "--ausfuehren nur lesen. Die Liste VOR dem Neustart von Sales ansehen: danach bestaetigt der "
                    "Auftrag-Bote im ersten Takt selbst alle offenen Uebergaben juenger als 24 Stunden.")
    parser.add_argument("--ausfuehren", action="store_true",
                        help=f"nachholen(alte_tage={TAGE}) ausfuehren und je Zeile das Ergebnis zeigen")
    args = parser.parse_args(argv)
    rc = _zeigen()
    if not args.ausfuehren:
        print("Nur gelesen, nichts geaendert. Mit --ausfuehren werden die Uebergaben nachgeholt.")
        return rc
    if rc != 0:
        print(SATZ_NICHT_AUSGEFUEHRT)
        return rc
    return _ausfuehren()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
