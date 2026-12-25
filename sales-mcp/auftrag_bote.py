"""Der Auftrag-Bote (M8 Stufe A): macht aus fertigen Marketing-Reels Kanal-Entwuerfe und schliesst Auftraege ab.

Stufe A: nur VibeMind-Laden (Schema sales; sales_test fuer die Suite). Weitere Laeden haben noch keine
Rechte auf das Auftragsbuch; dort wartet der Bote, ohne einen Durchgang zu machen.

Je Durchgang (Takt 60 s):
0. Offene Video-Uebergaben aus Rowboat nachholen (video_uebergabe.nachholen; eine Stoerung bei der Annahme liess
   sie offen). Ein Fehler dabei steht im Herzschlag, haelt den Durchgang aber nicht auf.
0b. Uebernahme-Takt (kanal_uebernahme.py), nur mit KANAL_UEBERNAHME=an: offene Marketing-Versandauftraege fuer die
   Beitragskanaele aufs eigene Profil werden wartende Entwuerfe (hoechstens 5 je Takt). Auftraege an Menschen
   bleiben beim Chat-Agenten. Ein Fehler steht im Herzschlag, haelt den Durchgang aber nicht auf.
1. Auftraege nach Fristende auf `abgelaufen` (auftrag.ablaufen).
2. Eigene Auftraege im Stand `erzeugt`: je Ziel-Kanal (eingabe.kanaele geschnitten mit reel_teilen.ziele) ein
   Entwurf ueber dieselben Werkzeuge wie "Auf Kanaelen teilen" der Reels-Seite, mit drafts.auftrag = Auftrag.
   Danach `wartet_freigabe`. Veroeffentlicht wird nichts: die Entwuerfe warten in /freigaben auf den Betreiber.
   Ein Kanal, der den Entwurf nicht annimmt (oder nicht mehr verbunden ist), steht einmal mit kurzem Satz in
   ergebnis.kanal_fehler; nimmt kein Kanal an, wird der Auftrag `fehler` (Videos: zurueck an die Werkbank).
3. Eigene Auftraege in `wartet_freigabe`: sind alle Entwuerfe gesendet oder verworfen, `fertig` (mit den
   Beitrags-Links) bzw. `abgebrochen`. Ein gescheiterter Versand (failed, oder "in Zustellung" seit ueber
   30 Minuten) steht einmal in ergebnis.kanal_fehler; nach 48 h wird einmal erinnert.

ergebnis.kanal_fehler = {kanal: kurzer Satz fuer den Betreiber}, je Kanal hoechstens ein Eintrag (Task 7 meldet ihn).

Hoechstens ein Entwurf je Auftrag und Kanal, auch ueber Neustarts:
- ein Kanal mit einem Entwurf dieses Auftrags wird uebersprungen;
- ein Entwurf ohne Auftrag mit derselben Reel-Datei auf demselben Kanal wird uebernommen statt neu angelegt. Das ist
  der Entwurf eines Durchgangs, der vor dem Zuordnen abbrach - oder einer, den der Betreiber auf der Reels-Seite
  selbst angelegt hat. Ist der schon gesendet (oder verworfen), schliesst er den Auftrag fuer diesen Kanal ab:
  dieselbe Datei ein zweites Mal zu posten waere ein Doppel;
- der eindeutige Index drafts_auftrag_kanal_uidx (db/provision.sql) sichert das in der Datenbank. Verliert ein
  frisch angelegter Entwurf dort gegen einen anderen, nimmt der Bote ihn sofort zurueck (rejected).
Vor dem ersten Entwurf dieselbe Eigentumspruefung wie auf der Reels-Seite (reel_teilen.fertige_reels ueber die
Marketing-API). Kein Sprachmodell.

Videos (Video-Werkbank im Selbstlauf, art == "video"): wie Reels, mit drei Unterschieden.
- Die Datei muss das fertige Video DIESES Auftrags sein (medien.werkbank_video, Praefix = Auftrag[:8]); sonst bleibt
  der Auftrag in `erzeugt` (Problem einmal im Log und in ergebnis.freigabe_problem, der naechste Durchgang prueft
  neu). Der Text des Entwurfs: Titel und Beschreibung des Videos (ergebnis), nie eingabe.beschreibung.
- Nimmt kein Kanal das Video, geht der Auftrag zurueck an die Werkbank (`werkbank`, nie `fehler`, 098/112) mit
  ergebnis.kein_kanal (KEIN_KANAL, Gruende je Kanal) und ergebnis.kein_kanal_fassung (Zahl). Kein neuer Versuch je
  Takt: erst wenn Marketing das Video wieder an Sales gibt.
- Sobald ein Entwurf gesendet ist, steht ergebnis.gesendet = true (Marketing sperrt dann Aenderungen). Steht der
  Auftrag wieder auf `werkbank` (eine Szene wurde geoeffnet), werden ungesendete Entwuerfe verworfen und vom Auftrag
  geloest; ist nichts gesendet, vergisst das Ergebnis Entwuerfe, Kanalfehler und gesendet. Ist dort alles gesendet
  (ein Versand lief, waehrend das Video in die Werkbank ging), wird der Auftrag fertig (werkbank -> fertig, 112).
Ein Video in `wartet_freigabe` ohne Entwuerfe (Altbestand aus dem Freigabe-Eingang) geht zurueck nach `erzeugt`, sein
alter Eingangs-Eintrag wird geschlossen.
"""
import json
import logging
import os
import re
import signal
import sys
import threading
from datetime import datetime, timedelta, timezone

import psycopg

import auftrag_buch
from auftrag_buch import VERSAND_UNGEWISS
import freigabe_eingang as fe
import kanaele
import kanal_uebernahme
import medien
import reel_teilen
import server
import video_uebergabe

LOG = logging.getLogger("auftrag-bote")

TAKT_S = 60
ERINNERN_NACH = timedelta(hours=48)
ZUSTELLUNG_HAENGT_NACH = timedelta(minutes=30)
EINSTELLUNG_HERZSCHLAG = "auftrag_bote_herzschlag"
ERLAUBTE_SCHEMAS = ("sales", "sales_test")
_STOPP = threading.Event()

VIDEO_HERKUNFT = "marketing-video"    # Freigabe-Eingang vor dem Selbstlauf: alte Eintraege werden geschlossen
# I2: nennt das Ergebnis nicht das fertige Video dieses Auftrags, bleibt der Auftrag in `erzeugt`; die Art des Problems
# steht einmal im Log (je Auftrag und Prozess) und als ergebnis.freigabe_problem fuer auftrag_meldung.
VIDEO_PROBLEM_DATEI = "datei"          # ergebnis.datei ist nicht wb-<Auftrag 8 hex>-video-f<n>.mp4
# I6: es gibt keinen Status "ueberholt"; ein Eintrag zu einer alten Fassung wird verworfen MIT diesem Vermerk.
VIDEO_UEBERHOLT = "überholt – eine neue Fassung wird gebaut"
# Altbestand: ein Eintrag aus der Zeit vor dem Selbstlauf; das Video wartet jetzt als Kanal-Entwuerfe.
VIDEO_ABGELOEST = "abgelöst – das Video wartet jetzt als Kanal-Entwürfe in /freigaben"
# Nimmt kein Kanal das Video: Satz fuer die Werkbank-Seite in Marketing (ergebnis.kein_kanal), Gruende je Kanal.
KEIN_KANAL = "Kein Kanal nimmt dieses Video: {gruende}"
KEIN_VIDEO_KANAL = "kein Video-Kanal verbunden"
_GELOGGT: set[tuple[str, str]] = set()  # (Auftrag, Anlass): schon einmal ins Log geschrieben

# Saetze fuer den Betreiber (ergebnis.kanal_fehler, auftrag.fehler): kurz, ohne Werkzeug-Begriffe.
VERSAND_FEHLGESCHLAGEN = "Der Versand ist fehlgeschlagen."
VERSAND_HAENGT = "Der Versand hängt seit über 30 Minuten."
NICHT_VERBUNDEN = "Der Kanal ist nicht verbunden."
UNBEKANNT_ABGELEHNT = "Kanal hat den Entwurf abgelehnt"
KEIN_SHORT = "Das Video ist kein Short (quer, länger als 3 Minuten oder nicht lesbar)."
# Bekannte Ablehnungen der Werkzeuge (kanal_post_entwurf, post_entwurf_erstellen, medien.pruefe_anhang,
# kanaele.pruefe_entwurf) -> Satz. Erster Treffer gewinnt; der Werkzeugtext selbst wird nie gespeichert.
_ABLEHNUNGEN = (
    (("schon einen Beitrag",), "Zu diesem Thema gibt es dort schon einen Beitrag."),
    (("kein Short",), KEIN_SHORT),
    (("nicht verbunden",), NICHT_VERBUNDEN),
    (("fuer den Bot gesperrt",), "Die Reel-Datei ist in den Medien für den Bot gesperrt."),
    (("Sammelkontakt", "LINKEDIN_POST_LEAD_ID"), "Der Sammelkontakt für Beiträge fehlt."),
    (("Datenbank",), "Die Datenbank war nicht erreichbar."),
    (("Medienordner", "lesbar", "(0 Bytes)", "MB gross", "Endung", "Dateiname", "passt nicht zu einem Beitrag",
      "zu groß"), "Die Reel-Datei ließ sich nicht anhängen."),
    (("Zeichen", "Titel", "Pflicht", "nicht möglich", "höchstens"),
     "Text oder Titel passen nicht in die Grenzen des Kanals."),
)
_CLAIM_SEIT = re.compile(r"seit (\S+)")


def _laden() -> str:
    return os.environ.get("LADEN_PRAEFIX", "").strip() or "sales"


def _zeit(wert) -> datetime | None:
    try:
        z = datetime.fromisoformat(str(wert))
    except (TypeError, ValueError):
        return None
    return z if z.tzinfo else z.replace(tzinfo=timezone.utc)


def ablehnung_satz(grund: str, video: bool = False) -> str:
    """Werkzeugtext -> kurzer Satz fuer den Betreiber (hoechstens 120 Zeichen). `video`: das fertige Video eines
    Werkbank-Auftrags - die Saetze sagen dann Video-Datei statt Reel-Datei."""
    for muster, satz in _ABLEHNUNGEN:
        if any(m in grund for m in muster):
            return satz.replace("Die Reel-Datei", "Die Video-Datei") if video else satz
    return UNBEKANNT_ABGELEHNT


def _anzeige(kanal: str) -> str:
    info = kanaele.KANAELE.get(kanal)
    return info.anzeige if info else reel_teilen.LINKEDIN.anzeige if kanal == "linkedin" else kanal


def _kanal_fehler(ergebnis: dict) -> dict:
    alt = ergebnis.get("kanal_fehler")
    return dict(alt) if isinstance(alt, dict) else {}


def _entwuerfe(q, aid: str) -> list[dict]:
    return q("select id, channel, status, error from drafts where auftrag = %s order by created_at", (aid,))


def _verwaist(q, kanal: str, datei: str):
    """Entwurf ohne Auftrag mit derselben Reel-Datei auf diesem Kanal (siehe Moduldoku)."""
    z = q("select id from drafts where auftrag is null and channel = %s and recipient = 'eigenes-profil' "
          "and media_ref = %s order by created_at limit 1", (kanal, datei))
    return str(z[0]["id"]) if z else None


def _zuordnen(q, aid: str, draft_id: str) -> bool:
    """drafts.auftrag setzen; False, wenn der Entwurf schon einen Auftrag hat oder der Kanal dieses Auftrags
    schon einen Entwurf hat (eindeutiger Index)."""
    try:
        return bool(q("update drafts set auftrag = %s where id = %s and auftrag is null returning id",
                      (aid, draft_id)))
    except psycopg.errors.UniqueViolation:
        return False


def _eigenes_reel(a: dict, datei: str) -> str | None:
    """Wie nicht_eigenes_reel auf der Reels-Seite: None, wenn `datei` ein fertiges Reel der Firma dieses
    Ladens ist (laut Marketing-API, reel_teilen.fertige_reels), sonst der Grund. Ist die Marketing-API
    nicht erreichbar, wirft das PultFehler: der Auftrag bleibt `erzeugt` und der naechste Durchgang prueft neu."""
    firma = os.environ.get("MARKETING_MANDANT", "").strip()
    if not firma or a.get("mandant") != firma:
        return "Das Reel gehört nicht zur Firma dieses Ladens."
    if not (medien.reeldatei(datei) and datei.endswith(".mp4")):
        return "Das Ergebnis nennt keine gültige Reel-Datei."
    if datei not in reel_teilen.fertige_reels(firma):
        return "Das Reel gehört nicht zur Firma dieses Ladens."
    return None


def _anlegen(info, thema: str, ergebnis: dict, datei: str, video: bool = False) -> tuple[str | None, str]:
    """(draft_id, "") oder (None, Satz fuer den Betreiber). LinkedIn geht wie auf der Reels-Seite ueber
    post_entwurf_erstellen."""
    titel, text = reel_teilen.fassung(info, thema, ergebnis)
    if info.name == reel_teilen.LINKEDIN.name:
        roh = server.post_entwurf_erstellen(thema, text, datei)
    else:
        roh = server.kanal_post_entwurf(info.name, thema, text, titel=titel, medien_dateien=datei)
    antwort = json.loads(roh)
    if isinstance(antwort, dict) and antwort.get("draft_id"):
        return str(antwort["draft_id"]), ""
    grund = antwort.get("fehler") if isinstance(antwort, dict) else None
    return None, ablehnung_satz(str(grund or ""), video=video)


def _zuruecknehmen(q, aid: str, draft_id: str, kanal: str) -> None:
    """Ein frisch angelegter Entwurf, der sich nicht zuordnen liess, waere ein Doppel ohne Auftrag in /freigaben."""
    q("update drafts set status = 'rejected' where id = %s and auftrag is null and status = 'pending' returning id",
      (draft_id,))
    LOG.warning("Auftrag %s: Doppel-Entwurf auf %s zurueckgenommen", aid[:8], kanal)


def _erzeugt(q, a: dict, zaehler: dict) -> None:
    aid = str(a["id"])
    eingabe = a.get("eingabe") if isinstance(a.get("eingabe"), dict) else {}
    ergebnis = a.get("ergebnis") if isinstance(a.get("ergebnis"), dict) else {}
    datei = str(ergebnis.get("datei") or "")
    abgelehnt_reel = _eigenes_reel(a, datei)
    if abgelehnt_reel:
        auftrag_buch.stand_setzen(q, aid, "erzeugt", "fehler", abgelehnt_reel)
        return
    thema = str(ergebnis.get("titel") or eingabe.get("thema") or "").strip()
    nur = eingabe.get("kanaele")
    nur = [str(k) for k in nur] if isinstance(nur, list) else None
    vorhanden = {z["channel"]: str(z["id"]) for z in _entwuerfe(q, aid)}
    ziele = reel_teilen.ziele(q, nur)
    abgelehnt: dict[str, str] = {}                       # kanal -> Satz
    for kanal in nur or []:
        if kanal not in vorhanden and kanal not in {i.name for i in ziele}:
            abgelehnt[kanal] = NICHT_VERBUNDEN
    for info in ziele:
        if info.name in vorhanden:                       # Idempotenz: schon ein Entwurf dieses Auftrags
            continue
        alt = _verwaist(q, info.name, datei)
        if alt and _zuordnen(q, aid, alt):
            vorhanden[info.name] = alt
            continue
        draft_id, satz = _anlegen(info, thema, ergebnis, datei)
        if draft_id is None:
            abgelehnt[info.name] = satz
            continue
        if not _zuordnen(q, aid, draft_id):
            _zuruecknehmen(q, aid, draft_id, info.name)
            vorhanden.update({z["channel"]: str(z["id"]) for z in _entwuerfe(q, aid)})
            continue
        vorhanden[info.name] = draft_id
        zaehler["entwuerfe"] += 1
    for kanal in abgelehnt:                              # nur der Kanalname ins Log, nie ein Text
        LOG.warning("Auftrag %s: kein Entwurf auf %s", aid[:8], kanal)
    if not vorhanden:
        grund = "; ".join(f"{_anzeige(k)}: {s}" for k, s in abgelehnt.items()) or "kein verbundener Kanal nimmt Videos"
        auftrag_buch.stand_setzen(q, aid, "erzeugt", "fehler", f"Kein Kanal nahm den Entwurf an: {grund}")
        return
    teil: dict = {"entwuerfe": vorhanden}
    bisher = _kanal_fehler(ergebnis)
    neu = {k: s for k, s in abgelehnt.items() if k not in bisher and k not in vorhanden}
    if neu:
        teil["kanal_fehler"] = {**bisher, **neu}
    auftrag_buch.ergebnis_mischen(q, aid, teil)
    auftrag_buch.stand_setzen(q, aid, "erzeugt", "wartet_freigabe")


def _beitrag_link(wert: str) -> str:
    """LinkedIn liefert eine URN (urn:li:share:... / urn:li:ugcPost:...): daraus den Link auf den Beitrag bauen."""
    if re.match(r"^urn:li:(share|ugcPost):\S+$", wert):
        return f"https://www.linkedin.com/feed/update/{wert}"
    return wert


def _beitraege(q, gesendet: list[dict]) -> dict[str, str]:
    """Je gesendetem Kanal der Link: URL aus dem Versand-Beleg, sonst die Beitrags-Kennung (LinkedIn);
    YouTube laedt privat hoch und steht deshalb als "privat"."""
    belege = q("select payload->>'draft_id' as draft_id, payload->>'url' as url, "
               "payload->>'beitrag' as beitrag from activities where type = 'versand' "
               "and payload->>'draft_id' = any(%s) order by created_at",
               ([str(z["id"]) for z in gesendet],))
    beleg: dict[str, str] = {}
    for b in belege:
        wert = b["url"] or b["beitrag"]
        if wert:
            beleg.setdefault(str(b["draft_id"]), _beitrag_link(str(wert)))
    return {z["channel"]: "privat" if z["channel"] == "youtube" else beleg.get(str(z["id"]), "gesendet")
            for z in gesendet}


def _wartet_seit(a: dict) -> datetime | None:
    for eintrag in reversed(a.get("verlauf") or []):
        if isinstance(eintrag, dict) and eintrag.get("stand") == "wartet_freigabe":
            return _zeit(eintrag.get("zeit"))
    return _zeit(a.get("geaendert"))


def _versand_fehler(z: dict, jetzt: datetime) -> str | None:
    """Satz fuer einen gescheiterten Versand, sonst None. Die Claim-Marke "in Zustellung seit <Zeit> ..." ist
    ein laufender Versand - erst wenn sie aelter als 30 Minuten ist, haengt er."""
    if z["status"] != "failed":
        return None
    fehler = str(z["error"] or "")
    if fehler.startswith("UNGEWISS:"):
        return VERSAND_UNGEWISS
    if not fehler.startswith(server._CLAIM_MARKE_PRAEFIX):
        return VERSAND_FEHLGESCHLAGEN
    m = _CLAIM_SEIT.search(fehler)
    seit = _zeit(m.group(1)) if m else None
    return VERSAND_HAENGT if seit is not None and jetzt - seit > ZUSTELLUNG_HAENGT_NACH else None


def _wartet(q, a: dict, jetzt: datetime, zaehler: dict) -> None:
    aid = str(a["id"])
    ergebnis = a.get("ergebnis") if isinstance(a.get("ergebnis"), dict) else {}
    entwuerfe = _entwuerfe(q, aid)
    offen = [z for z in entwuerfe if z["status"] not in ("sent", "rejected")]
    if not offen:
        gesendet = [z for z in entwuerfe if z["status"] == "sent"]
        if gesendet:
            auftrag_buch.ergebnis_mischen(q, aid, {"beitraege": _beitraege(q, gesendet)})
            fertig = auftrag_buch.stand_setzen(q, aid, "wartet_freigabe", "fertig")
        else:
            fertig = auftrag_buch.stand_setzen(q, aid, "wartet_freigabe", "abgebrochen")
        zaehler["abgeschlossen"] += 1 if fertig else 0
        return
    # failed ist erst mit rejected zu Ende: der Auftrag bleibt offen, der Kanal wird einmal vermerkt.
    bisher = _kanal_fehler(ergebnis)
    neu = {}
    for z in offen:
        satz = _versand_fehler(z, jetzt)
        if satz and z["channel"] not in bisher:
            neu[z["channel"]] = satz
    if neu:
        auftrag_buch.ergebnis_mischen(q, aid, {"kanal_fehler": {**bisher, **neu}})
    seit = _wartet_seit(a)
    if not a.get("erinnert_am") and seit is not None and jetzt - seit > ERINNERN_NACH:
        if auftrag_buch.erinnert(q, aid):
            zaehler["erinnert"] += 1


def _einmal_loggen(aid: str, anlass: str, text: str, *args) -> None:
    """Je Auftrag und Anlass hoechstens eine Warnung je Prozess (kein Rauschen im Minutentakt)."""
    if (aid, anlass) in _GELOGGT:
        return
    _GELOGGT.add((aid, anlass))
    LOG.warning(text, aid[:8], *args)


def _video_problem(q, aid: str, ergebnis: dict, art: str) -> None:
    """I2: das Ergebnis nennt nicht das fertige Video dieses Auftrags. Der Auftrag bleibt in `erzeugt` (der naechste
    Durchgang prueft neu); die Art steht einmal im Log und in ergebnis.freigabe_problem (auftrag_meldung meldet sie
    einmal)."""
    _einmal_loggen(aid, "problem:" + art, "Auftrag %s: Video kann nicht geteilt werden (%s)", art)
    if ergebnis.get("freigabe_problem") != art:
        auftrag_buch.ergebnis_mischen(q, aid, {"freigabe_problem": art})


def _video_fassung(ergebnis: dict, datei: str) -> int:
    """Die Fassung des Rohvideos als Zahl: Marketing vergleicht kein_kanal_fassung als JSON-Zahl mit der Fassung des
    Werks (ein String blendet den Hinweis still aus). Aus dem Ergebnis, sonst aus dem Dateinamen (-f<n>.mp4)."""
    wert = ergebnis.get("fassung")
    if isinstance(wert, int) and not isinstance(wert, bool):
        return wert
    if isinstance(wert, str) and re.fullmatch(r"[0-9]{1,6}", wert.strip()):
        return int(wert.strip())
    return int(datei.rsplit("-f", 1)[1].removesuffix(".mp4"))


def _video_verwaist(q, kanal: str, datei: str):
    """Wie _verwaist, aber ohne verworfene Entwuerfe: ein verworfener Entwurf ohne Auftrag mit dieser Videodatei ist
    beim Zurueck an die Werkbank abgeraeumt worden und schliesst den Kanal nicht ab."""
    z = q("select id from drafts where auftrag is null and channel = %s and recipient = 'eigenes-profil' "
          "and media_ref = %s and status <> 'rejected' order by created_at limit 1", (kanal, datei))
    return str(z[0]["id"]) if z else None


def _video_abraeumen(q, aid: str, datei: str | None = None) -> int:
    """Ungesendete Entwuerfe des Auftrags verwerfen und vom Auftrag loesen (Index drafts_auftrag_kanal_uidx wird frei);
    mit `datei` nur die einer anderen Videodatei (alte Fassung). Gesendet, in Zustellung (Claim-Marke) oder ungewiss
    bleibt am Auftrag. -> Zahl der geloesten Entwuerfe."""
    sql = ("update drafts set status = 'rejected', auftrag = null where auftrag = %s and status <> 'sent' "
           "and not (status = 'failed' and (coalesce(error, '') like %s or coalesce(error, '') like %s))")
    werte: list = [aid, server._CLAIM_MARKE_PRAEFIX + "%", "UNGEWISS%"]
    if datei is not None:
        sql += " and media_ref is distinct from %s"
        werte.append(datei)
    geloest = q(sql + " returning channel", tuple(werte))
    for z in geloest:                                    # nur der Kanalname ins Log
        LOG.info("Auftrag %s: Entwurf auf %s ueberholt", aid[:8], z["channel"])
    return len(geloest)


def _video_erzeugt(q, a: dict, zaehler: dict) -> None:
    """Rohvideo, von Marketing an Sales gegeben -> je Ziel-Kanal ein Entwurf wie beim Reel, dann `wartet_freigabe`.
    Nimmt kein Kanal das Video, geht der Auftrag mit kein_kanal (Satz) und kein_kanal_fassung zurueck an die
    Werkbank (kein `fehler`, 098; kein neuer Versuch je Takt, erst wenn Marketing es wieder gibt)."""
    aid = str(a["id"])
    eingabe = a.get("eingabe") if isinstance(a.get("eingabe"), dict) else {}
    ergebnis = a.get("ergebnis") if isinstance(a.get("ergebnis"), dict) else {}
    datei = str(ergebnis.get("datei") or "")
    if not (medien.werkbank_video(datei) and datei[3:11] == aid[:8]):
        _video_problem(q, aid, ergebnis, VIDEO_PROBLEM_DATEI)
        return
    # Text = Titel und Beschreibung des Videos (Marketing, ergebnis). eingabe.beschreibung ist der Wunsch des
    # Betreibers an Marketing und geht nie hinaus.
    thema = str(ergebnis.get("titel") or eingabe.get("thema") or "").strip()
    beschreibung = str(ergebnis.get("beschreibung") or "").strip()
    texte = {"text_lang": f"{thema}\n\n{beschreibung}" if beschreibung else thema}
    nur = eingabe.get("kanaele")
    nur = [str(k) for k in nur] if isinstance(nur, list) else None
    # Entwuerfe einer alten Fassung, die der Takt in `werkbank` nicht mehr abgeraeumt hat (Bote lief nicht): weg damit,
    # sonst bekaeme dieser Kanal das neue Video nicht. Ihre Kanalfehler gelten dann auch nicht mehr.
    alte_weg = _video_abraeumen(q, aid, datei) > 0
    vorhanden = {z["channel"]: str(z["id"]) for z in _entwuerfe(q, aid)}
    ziele = reel_teilen.ziele(q, nur, art="video")
    abgelehnt: dict[str, str] = {}                       # kanal -> Satz
    for kanal in nur or []:
        if kanal not in vorhanden and kanal not in {i.name for i in ziele}:
            abgelehnt[kanal] = NICHT_VERBUNDEN
    for info in ziele:
        if info.name in vorhanden:                       # Idempotenz: schon ein Entwurf dieses Auftrags
            continue
        alt = _video_verwaist(q, info.name, datei)
        if alt and _zuordnen(q, aid, alt):
            vorhanden[info.name] = alt
            continue
        draft_id, satz = _anlegen(info, thema, texte, datei, video=True)
        if draft_id is None:
            abgelehnt[info.name] = satz
            continue
        if not _zuordnen(q, aid, draft_id):
            _zuruecknehmen(q, aid, draft_id, info.name)
            vorhanden.update({z["channel"]: str(z["id"]) for z in _entwuerfe(q, aid)})
            continue
        vorhanden[info.name] = draft_id
        zaehler["entwuerfe"] += 1
    for kanal in abgelehnt:                              # nur der Kanalname ins Log, nie ein Text
        LOG.warning("Auftrag %s: kein Entwurf auf %s", aid[:8], kanal)
    if not vorhanden:
        gruende = "; ".join(f"{_anzeige(k)}: {s}" for k, s in abgelehnt.items()) or KEIN_VIDEO_KANAL
        teil = {"kein_kanal": KEIN_KANAL.format(gruende=gruende),
                "kein_kanal_fassung": _video_fassung(ergebnis, datei)}
        if auftrag_buch.ergebnis_mischen(q, aid, teil):
            auftrag_buch.stand_setzen(q, aid, "erzeugt", "werkbank")
        return
    teil: dict = {"entwuerfe": vorhanden, **({"freigabe_problem": None} if ergebnis.get("freigabe_problem") else {})}
    bisher = {} if alte_weg else _kanal_fehler(ergebnis)
    neu = {k: s for k, s in abgelehnt.items() if k not in bisher and k not in vorhanden}
    if neu or (alte_weg and ergebnis.get("kanal_fehler") is not None):
        teil["kanal_fehler"] = {**bisher, **neu} or None
    if not auftrag_buch.ergebnis_mischen(q, aid, teil):
        LOG.warning("Auftrag %s: Entwuerfe nicht gespeichert - naechster Durchgang", aid[:8])
        return
    for anlass in [k for k in _GELOGGT if k[0] == aid]:     # ein spaeteres Problem darf wieder ins Log
        _GELOGGT.discard(anlass)
    auftrag_buch.stand_setzen(q, aid, "erzeugt", "wartet_freigabe")


def _video_wartet(q, a: dict, jetzt: datetime, zaehler: dict) -> None:
    """Wie beim Reel (_wartet), dazu ergebnis.gesendet = true, sobald ein Entwurf gesendet ist (Marketing sperrt dann
    Aenderungen). Ohne Entwuerfe (Altbestand aus dem Freigabe-Eingang) zurueck nach `erzeugt`, der alte Eintrag wird
    geschlossen; der naechste Durchgang legt die Entwuerfe an."""
    aid = str(a["id"])
    ergebnis = a.get("ergebnis") if isinstance(a.get("ergebnis"), dict) else {}
    entwuerfe = _entwuerfe(q, aid)
    if not entwuerfe:
        _einmal_loggen(aid, "ohne_entwuerfe", "Auftrag %s: Video wartete ohne Entwuerfe - zurueck nach erzeugt")
        fe.schliessen(VIDEO_HERKUNFT, aid, "verworfen", "auftrag-bote", vermerk=VIDEO_ABGELOEST)
        auftrag_buch.stand_setzen(q, aid, "wartet_freigabe", "erzeugt")
        return
    if any(z["status"] == "sent" for z in entwuerfe) and ergebnis.get("gesendet") is not True:
        auftrag_buch.ergebnis_mischen(q, aid, {"gesendet": True})
    _wartet(q, a, jetzt, zaehler)


def _video_werkbank(q, a: dict, zaehler: dict) -> None:
    """Das Video ist wieder in der Werkbank (eine Szene geoeffnet, Ganz neu, oder kein Kanal nahm es). Ungesendete
    Entwuerfe sind ueberholt: verworfen und vom Auftrag geloest, damit die naechste Fassung je Kanal wieder einen
    Entwurf bekommt (Index drafts_auftrag_kanal_uidx). Gesendet, in Zustellung oder ungewiss bleibt am Auftrag; ein
    gesendeter setzt ergebnis.gesendet. Ist alles am Auftrag gesendet (ein Versand lief, waehrend das Video in die
    Werkbank ging), ist der Auftrag fertig: Links in ergebnis.beitraege, werkbank -> fertig (112, nur mit gesendet).
    Ist nichts mehr am Auftrag, vergisst das Ergebnis Entwuerfe, Kanalfehler und gesendet. Ein noch offener
    Eingangs-Eintrag aus der Zeit vor dem Selbstlauf wird als ueberholt geschlossen."""
    aid = str(a["id"])
    ergebnis = a.get("ergebnis") if isinstance(a.get("ergebnis"), dict) else {}
    fe.schliessen(VIDEO_HERKUNFT, aid, "verworfen", "auftrag-bote", vermerk=VIDEO_UEBERHOLT)
    _video_abraeumen(q, aid)
    rest = _entwuerfe(q, aid)
    if any(z["status"] == "sent" for z in rest):
        if ergebnis.get("gesendet") is not True:
            auftrag_buch.ergebnis_mischen(q, aid, {"gesendet": True})
        if all(z["status"] == "sent" for z in rest):
            auftrag_buch.ergebnis_mischen(q, aid, {"beitraege": _beitraege(q, rest)})
            zaehler["abgeschlossen"] += 1 if auftrag_buch.stand_setzen(q, aid, "werkbank", "fertig") else 0
    elif not rest and any(ergebnis.get(k) is not None for k in ("entwuerfe", "kanal_fehler", "gesendet")):
        auftrag_buch.ergebnis_mischen(q, aid, {"entwuerfe": None, "kanal_fehler": None, "gesendet": None})


def _herzschlag(erfolg: bool, fehler: str | None, jetzt: datetime) -> None:
    """Der Herzschlag darf den Durchgang nie stoppen."""
    try:
        fe.herzschlag_schreiben(erfolg, fehler, jetzt, schluessel=EINSTELLUNG_HERZSCHLAG)
    except Exception as e:  # noqa: BLE001
        LOG.error("Herzschlag nicht geschrieben: %s", type(e).__name__)


def _einzeln(schritt, a: dict) -> str | None:
    """Ein kaputter Auftrag haelt die anderen nicht auf; nur der Typ ins Log, nie der Text."""
    try:
        schritt()
    except Exception as e:  # noqa: BLE001
        LOG.error("Auftrag %s: %s", str(a.get("id"))[:8], type(e).__name__)
        return f"Auftrag.{type(e).__name__}"
    return None


def _uebergaben_nachholen() -> str | None:
    """Schritt 0: offene Uebergaben werden Auftraege. -> Fehlermarke fuer den Herzschlag oder None."""
    try:
        ergebnisse = video_uebergabe.nachholen()
    except Exception as e:  # noqa: BLE001
        LOG.error("Nachholen abgebrochen: %s", type(e).__name__)
        return f"Nachholen.{type(e).__name__}"
    return "Nachholen.Stoerung" if any(e.get("ergebnis") == "stoerung" for e in ergebnisse) else None


def _kanal_uebernahme(q) -> str | None:
    """Uebernahme-Takt (kanal_uebernahme.py, Schalter KANAL_UEBERNAHME): Marketing-Auftraege fuer Beitragskanaele
    werden wartende Entwuerfe. -> Fehlermarke fuer den Herzschlag oder None; haelt den Durchgang nie auf."""
    try:
        kanal_uebernahme.takt(q)
    except Exception as e:  # noqa: BLE001
        LOG.error("Uebernahme abgebrochen: %s", type(e).__name__)
        return f"Uebernahme.{type(e).__name__}"
    return None


def durchgang(q, jetzt: datetime | None = None) -> dict:
    jetzt = jetzt or datetime.now(timezone.utc)
    zaehler = {"abgelaufen": 0, "entwuerfe": 0, "abgeschlossen": 0, "erinnert": 0}
    fehler = _uebergaben_nachholen()
    fehler = _kanal_uebernahme(q) or fehler
    try:
        zaehler["abgelaufen"] = auftrag_buch.ablaufen(q)
        laden = _laden()
        for a in auftrag_buch.eigene(q, laden, ["erzeugt"]):
            if a.get("art") == "reel":
                fehler = _einzeln(lambda: _erzeugt(q, a, zaehler), a) or fehler
            elif a.get("art") == "video":
                fehler = _einzeln(lambda: _video_erzeugt(q, a, zaehler), a) or fehler
        for a in auftrag_buch.eigene(q, laden, ["wartet_freigabe"]):
            if a.get("art") == "reel":
                fehler = _einzeln(lambda: _wartet(q, a, jetzt, zaehler), a) or fehler
            elif a.get("art") == "video":
                fehler = _einzeln(lambda: _video_wartet(q, a, jetzt, zaehler), a) or fehler
        for a in auftrag_buch.eigene(q, laden, ["werkbank"]):
            if a.get("art") == "video":
                fehler = _einzeln(lambda: _video_werkbank(q, a, zaehler), a) or fehler
    except Exception as e:  # noqa: BLE001
        LOG.error("Durchgang abgebrochen: %s", type(e).__name__)
        fehler = type(e).__name__
    _herzschlag(fehler is None, fehler, jetzt)
    LOG.info("Durchgang: %d abgelaufen, %d Entwuerfe, %d abgeschlossen, %d erinnert",
             zaehler["abgelaufen"], zaehler["entwuerfe"], zaehler["abgeschlossen"], zaehler["erinnert"])
    return zaehler


def _stopp_anfordern(signum, _rahmen) -> None:
    LOG.info("%s empfangen - nach diesem Durchgang ist Schluss.", signal.Signals(signum).name)
    _STOPP.set()


def _logging_einrichten() -> None:
    if LOG.handlers:
        return
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    LOG.addHandler(handler)
    LOG.setLevel(logging.INFO)
    LOG.propagate = False


def main() -> int:
    _logging_einrichten()
    signal.signal(signal.SIGTERM, _stopp_anfordern)
    signal.signal(signal.SIGINT, _stopp_anfordern)
    if server.SCHEMA not in ERLAUBTE_SCHEMAS:
        # Kein Exit: mit restart: unless-stopped wuerde daraus eine Neustartschleife. Einmal sagen, dann warten.
        LOG.error("Schema %s wird nicht bedient (Stufe A: nur sales oder sales_test) - der Bote wartet ohne "
                  "Durchgang.", server.SCHEMA)
        _STOPP.wait()
        return 0
    LOG.info("Start: schema=%s laden=%s takt=%ds", server.SCHEMA, _laden(), TAKT_S)
    while not _STOPP.is_set():
        durchgang(server._q)
        _STOPP.wait(TAKT_S)
    return 0


if __name__ == "__main__":
    sys.exit(main())
