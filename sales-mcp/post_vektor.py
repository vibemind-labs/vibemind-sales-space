"""Post-Sammelstelle Stufe 2: Mails in Teile zerlegen und am PC einbetten.

Eingebettet wird nur ueber Ollama am PC (`POST_EMBEDDING_URL`), nie auf der VM.
`OLLAMA_URL` (KI-Tor) ist NICHT diese URL. Nur `urllib` aus der Standardbibliothek.

KUNDENTEXT: Texte, Fragen, die URL und Antwortkoerper stehen nie in Logs oder
Fehlertexten; geloggt werden nur Exception-Typnamen und Anzahlen.
"""
from __future__ import annotations

import http.client
import json
import logging
import math
import os
import threading
import time
import urllib.error
import urllib.request

import post_struktur

log = logging.getLogger("post_vektor")

MODELL = "qwen3-embedding:0.6b"
DIMENSIONEN = 1024
TEIL_LAENGE = 2000
TEIL_SCHRITT = 1800            # 200 Zeichen Ueberlappung
MAX_TEXTTEILE = 6
MAX_PRO_ANFRAGE = 32
KEEP_ALIVE = "2m"
FRAGE_PRAEFIX = "Instruct: Finde E-Mails, die zu dieser Suche passen\nQuery: "
TIMEOUT_STANDARD_S = 20.0
BEREIT_TIMEOUT_S = 3.0
ANTWORT_MAX_BYTES = 8 * 1024 * 1024


class Unbrauchbar(Exception):
    """Ollama antwortet, aber nicht mit passenden Vektoren."""


def _basis() -> str:
    return os.environ.get("POST_EMBEDDING_URL", "").strip().rstrip("/")


def _timeout() -> float:
    try:
        wert = float(os.environ.get("POST_EMBEDDING_TIMEOUT_S", "") or TIMEOUT_STANDARD_S)
    except ValueError:
        return TIMEOUT_STANDARD_S
    return wert if 0 < wert < float("inf") else TIMEOUT_STANDARD_S


def _glatt(s: object) -> str:
    return " ".join(str(s or "").split())


def teile(mail: dict) -> list[tuple[int, str, bool]]:
    """Zerlegt eine Mail in (teil, text, agent_fenster).

    Der Flag wird beim Schreiben eingefroren: wird PRUEF_TEXT_MAX gesenkt, muessen alle
    Vektoren neu eingebettet werden (Erhoehen ist nur zu streng, also sicher).

    Teil 0: `Betreff: ..\\nVon: ..` (immer agent_fenster=True). Teil 1..6: Text in
    Stuecken zu 2000 Zeichen, Schritt 1800, auf weissraum-zusammengefasstem Text; Teil 1
    traegt zusaetzlich `An: <an[:PRUEF_KOPF_MAX]>`. Sensible Mails (sensibel is not False,
    also auch None) bekommen nur Teil 0. agent_fenster eines Textteils: er endet innerhalb
    dessen, was der Agent von einer lesbaren Mail sieht (die ersten PRUEF_TEXT_MAX Zeichen).
    """
    betreff, von = _glatt(mail.get("betreff")), _glatt(mail.get("von"))
    kopf = f"Betreff: {betreff}\nVon: {von}" if (betreff or von) else ""
    ergebnis: list[tuple[int, str, bool]] = []
    if kopf:
        ergebnis.append((0, kopf, True))
    if mail.get("sensibel") is not False:
        return ergebnis

    roh = str(mail.get("text") or "")
    text = _glatt(roh)
    an = str(mail.get("an") or "")[: post_struktur.PRUEF_KOPF_MAX]
    an_zeile = f"An: {an}\n" if an.strip() else ""
    fenster = len(_glatt(roh[: post_struktur.PRUEF_TEXT_MAX]))

    for k in range(1, MAX_TEXTTEILE + 1):
        start = (k - 1) * TEIL_SCHRITT
        if k > 1 and (start >= len(text) or start - TEIL_SCHRITT + TEIL_LAENGE >= len(text)):
            break
        stueck = text[start:start + TEIL_LAENGE]
        if k == 1:
            if not stueck and not an_zeile:
                break
            inhalt = an_zeile + stueck if stueck else an_zeile.rstrip("\n")
        else:
            inhalt = stueck
        ende = min(start + TEIL_LAENGE, len(text))
        ergebnis.append((k, inhalt, ende <= fenster))
    return ergebnis


def _zahl(x: object) -> bool:
    if not isinstance(x, (int, float)) or isinstance(x, bool):
        return False
    try:
        return math.isfinite(x)
    except OverflowError:       # riesiger JSON-Integer
        return False


# Ohne Proxy: PC-Verkehr (und die 127.0.0.1-Stubs der Tests) darf nie ueber http_proxy laufen.
_OEFFNER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _holen(req: urllib.request.Request, grenze: float, maximum: int) -> bytes | None:
    """Fuehrt `req` in einem Daemon-Thread aus und wartet hoechstens `grenze` Sekunden
    (harte Gesamtfrist, auch gegen tropfende Server und haengende DNS-Antworten). None bei
    Ablauf oder Verbindungsfehler; der Thread endet spaetestens am Socket-Timeout.
    Logs: nur Typname und HTTP-Statuscode."""
    ergebnis: dict[str, object] = {}

    def arbeit() -> None:
        try:
            with _OEFFNER.open(req, timeout=grenze) as r:
                ergebnis["roh"] = r.read(maximum + 1)
        except urllib.error.HTTPError as e:
            ergebnis["http"] = e.code
            ergebnis["fehler"] = f"{type(e).__name__} {e.code}"
        except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as e:
            ergebnis["fehler"] = type(e).__name__

    t = threading.Thread(target=arbeit, daemon=True, name="post-vektor-http")
    t.start()
    t.join(grenze)
    if t.is_alive():
        log.warning("einbetten: Frist von %.1f s abgelaufen", grenze)
        return None
    if "http" in ergebnis:
        # Der PC antwortet, aber mit einem Fehler: kein "PC aus", sondern ein Fehler dieser
        # Anfrage (z. B. 500 bei einem Text, an dem das Modell scheitert).
        log.warning("einbetten: Fehlerantwort (HTTP %s)", ergebnis["http"])
        raise Unbrauchbar(f"HTTP {ergebnis['http']}")
    if "roh" not in ergebnis:
        log.warning("einbetten: PC nicht erreichbar (%s)", ergebnis.get("fehler", "?"))
        return None
    return ergebnis["roh"]  # type: ignore[return-value]


def einbetten(texte: list[str], frage: bool = False,
              zeitgrenze_s: float | None = None) -> list[list[float]] | None:
    """Bettet `texte` ein (ein Request). Gibt None zurueck, wenn die URL fehlt, der PC nicht
    erreichbar ist oder die Zeit ablaeuft; wirft dann nicht. Wirft `Unbrauchbar`, wenn der PC
    mit einem HTTP-Fehler (4xx/5xx) antwortet oder die Antwort kein Vektor-Array passender Laenge mit je DIMENSIONEN endlichen Zahlen ist.
    Mehr als 32 Texte sind ein Aufruferfehler (Stapelung ist Sache des Aufrufers): ValueError.
    Die Zeitgrenze ist eine harte Gesamtfrist (Worker-Thread); der Socket-Timeout gleicher Hoehe
    beendet den Thread von selbst.
    """
    if len(texte) > MAX_PRO_ANFRAGE:
        raise ValueError(f"hoechstens {MAX_PRO_ANFRAGE} Texte je Anfrage")
    basis = _basis()
    if not basis or not basis.startswith(("http://", "https://")):
        return None
    if not texte:
        return []
    eingabe = [(FRAGE_PRAEFIX + t) if frage else t for t in texte]
    body = json.dumps({"model": MODELL, "input": eingabe, "keep_alive": KEEP_ALIVE,
                       "truncate": True}).encode("utf-8")
    req = urllib.request.Request(basis + "/api/embed", data=body, method="POST",
                                 headers={"Content-Type": "application/json"})
    grenze = _timeout() if zeitgrenze_s is None or not (0 < zeitgrenze_s < float("inf")) \
        else float(zeitgrenze_s)
    roh = _holen(req, grenze, ANTWORT_MAX_BYTES)
    if roh is None:
        return None
    if len(roh) > ANTWORT_MAX_BYTES:
        raise Unbrauchbar("Antwort zu gross")
    try:
        daten = json.loads(roh)
    except ValueError as e:
        log.warning("einbetten: Antwort kein JSON (%s)", type(e).__name__)
        raise Unbrauchbar("Antwort kein JSON") from None
    vektoren = daten.get("embeddings") if isinstance(daten, dict) else None
    if not isinstance(vektoren, list) or len(vektoren) != len(texte):
        log.warning("einbetten: falsche Anzahl Vektoren (%d Texte)", len(texte))
        raise Unbrauchbar("falsche Anzahl Vektoren")
    for v in vektoren:
        if not isinstance(v, list) or len(v) != DIMENSIONEN or not all(_zahl(x) for x in v):
            log.warning("einbetten: Vektor unbrauchbar (%d Texte)", len(texte))
            raise Unbrauchbar("Vektor hat falsche Form")
    return [[float(x) for x in v] for v in vektoren]


def bereit() -> bool:
    """URL gesetzt und antwortet `GET /api/tags` innerhalb von 3 s mit 2xx?"""
    basis = _basis()
    if not basis.startswith(("http://", "https://")):
        return False
    try:
        return _holen(urllib.request.Request(basis + "/api/tags"), BEREIT_TIMEOUT_S, 1024) is not None
    except Unbrauchbar:
        return False


RUNDE_ZEIT_S = 45.0
KANDIDATEN_JE_RUNDE = 200
MIN_REST_S = 5.0            # weniger Zeit: keine neue Anfrage mehr beginnen
PROBE_TEXT = "Probe"        # Gegenprobe: scheitert auch sie, liegt es nicht an der Mail
MAX_VERSUCHE = 3            # so oft darf eine Mail allein scheitern, dann gilt sie als erledigt
_INHALT = ("betreff", "von", "an", "text", "sensibel")


def vektor_literal(v: list[float]) -> str:
    """Text-Literal `[x,y,..]` fuer `%s::public.vector` (pgvector, ohne Adapter)."""
    return "[" + ",".join(repr(x) for x in v) + "]"


def _speichern(mail: dict, teilevektoren: list[tuple[tuple[int, str, bool], list[float]]]) -> bool:
    """Eine Mail ganz speichern (alle Teile + vektor_am) in EINER kurzen Transaktion.
    Die Mailzeile wird gesperrt und mit dem gelesenen Stand verglichen: hat sich der Inhalt
    geaendert (oder ist die Mail inzwischen geloescht/schon markiert), wird nichts
    geschrieben und die Mail kommt in einer spaeteren Runde wieder. True = gespeichert."""
    import server           # spaet: server ist Sache der Laden-Verbindung (search_path)
    with server.pool.connection() as conn:
        jetzt = conn.execute(
            "select betreff, von, an, text, sensibel, vektor_am, status from post_mails "
            "where id = %s for update", (mail["id"],)).fetchone()
        if (jetzt is None or jetzt["vektor_am"] is not None or jetzt["status"] == "geloescht"
                or any(jetzt[k] != mail[k] for k in _INHALT)):
            return False
        conn.execute("delete from post_vektoren where mail_id = %s", (mail["id"],))
        for (teil, _text, fenster), vektor in teilevektoren:
            conn.execute(
                "insert into post_vektoren (mail_id, teil, vektor, modell, agent_fenster) "
                "values (%s, %s, %s::public.vector, %s, %s)",
                (mail["id"], teil, vektor_literal(vektor), MODELL, fenster))
        conn.execute("update post_mails set vektor_am = now() where id = %s", (mail["id"],))
    return True


def _fehlversuch(mail: dict) -> None:
    """Eine Mail ist (nachweislich mailbezogen) allein gescheitert: Versuch zaehlen; beim
    dritten gilt sie ohne Teile als erledigt (die Wortsuche findet sie weiter). EIN Statement
    mit demselben Inhaltsabgleich wie beim Speichern: eine inzwischen geaenderte (oder
    geloeschte/markierte) Mail wird weder gezaehlt noch aufgegeben. Im Protokoll nur die Id."""
    import server
    zeile = server._q(
        "update post_mails set vektor_versuche = vektor_versuche + 1, "
        "vektor_am = case when vektor_versuche + 1 >= %s then now() end "
        "where id = %s and vektor_am is null and status <> 'geloescht' "
        "and betreff is not distinct from %s and von is not distinct from %s "
        "and an is not distinct from %s and text is not distinct from %s "
        "and sensibel is not distinct from %s returning vektor_am",
        (MAX_VERSUCHE, mail["id"], *(mail[k] for k in _INHALT)))
    if zeile and zeile[0]["vektor_am"] is not None:
        log.warning("nachholen: Mail %s nach %d Fehlversuchen ohne Vektoren abgeschlossen",
                    mail["id"], MAX_VERSUCHE)


def nachholen(zeitgrenze_s: float = RUNDE_ZEIT_S, stopp=None) -> dict:
    """Bettet Mails ohne Vektoren am PC ein (neueste zuerst) und speichert sie.

    Gibt {"eingebettet": n, "status": "ok" | "pc_aus" | "aus" | "unbrauchbar"} zurueck.
    Eine Mail wird nur ganz gespeichert (alle Teile + vektor_am, eine Transaktion); waehrend
    der Wartezeit auf den PC ist keine Transaktion offen. Anfragen mit hoechstens 32 Teilen,
    ganze Mails je Anfrage. Schluss ist bei `stopp()`, bei None (PC aus: "pc_aus") und wenn
    weniger als MIN_REST_S Sekunden bleiben (Status nach dem Erreichten). Antwortet der PC
    mit einem Fehler, wird der Stapel mail-weise wiederholt; scheitert eine Mail allein,
    zaehlt ihr Versuchszaehler, nach MAX_VERSUCHE gilt sie ohne Teile als erledigt. Status
    "unbrauchbar" nur, wenn nichts gespeichert wurde und etwas scheiterte.
    Logs: nur Anzahlen, Mail-Ids und Typnamen."""
    if not _basis():
        return {"eingebettet": 0, "status": "aus"}
    import server
    start = time.monotonic()
    zeilen = server._q(
        "select id, betreff, von, an, text, sensibel from post_mails "
        "where vektor_am is null and status <> 'geloescht' "
        "order by datum desc nulls last, gesehen_am desc nulls last, id desc limit %s",
        (KANDIDATEN_JE_RUNDE,))
    zaehler = {"fertig": 0, "fehler": 0}
    erfolg = [False]    # lief in DIESER Runde schon eine Anfrage durch? Sonst ist ein Fehler
                        # nicht der Mail zuzurechnen (PC/Modell systemisch kaputt): nichts zaehlen.

    def senden(stapel: list[tuple[dict, list[tuple[int, str, bool]]]]) -> str | None:
        """Schickt den Stapel; None = weiter, sonst "pc_aus" oder "zeit" (Runde endet)."""
        rest = zeitgrenze_s - (time.monotonic() - start)
        if rest < MIN_REST_S:
            return "zeit"
        texte = [t for _, ts in stapel for _, t, _ in ts]
        try:
            vektoren = einbetten(texte, zeitgrenze_s=min(rest, _timeout()))
        except Unbrauchbar as e:
            log.warning("nachholen: Antwort unbrauchbar (%s), %d Mails", type(e).__name__,
                        len(stapel))
            if not erfolg[0]:
                # Gegenprobe mit einem harmlosen Text: nur wenn sie klappt, ist die Mail schuld.
                rest = zeitgrenze_s - (time.monotonic() - start)
                if rest < MIN_REST_S:
                    return "zeit"
                try:
                    probe = einbetten([PROBE_TEXT], zeitgrenze_s=min(rest, _timeout()))
                except Unbrauchbar:
                    zaehler["fehler"] += 1
                    log.warning("nachholen: auch die Gegenprobe scheitert, Runde endet, "
                                "kein Fehlversuch gezaehlt")
                    return "systemisch"
                if probe is None:
                    return "pc_aus"
                erfolg[0] = True
            if len(stapel) == 1:
                zaehler["fehler"] += 1
                _fehlversuch(stapel[0][0])
                return None
            for eine in stapel:             # den Stoerer finden: Mail fuer Mail
                ende = senden([eine])
                if ende is not None:
                    return ende
            return None
        if vektoren is None:
            return "pc_aus"
        erfolg[0] = True
        pos = 0
        for mail, ts in stapel:
            paare = list(zip(ts, vektoren[pos:pos + len(ts)]))
            pos += len(ts)
            if _speichern(mail, paare):
                zaehler["fertig"] += 1
            else:
                log.info("nachholen: Mail %s hat sich geaendert, spaeter", mail["id"])
        return None

    ende: str | None = None
    stapel: list[tuple[dict, list[tuple[int, str, bool]]]] = []
    for mail in zeilen:
        if stopp is not None and stopp():
            break
        ts = teile(mail)
        if not ts:
            _speichern(mail, [])        # nichts einzubetten, aber nie wieder Kandidat
            continue
        if sum(len(t) for _, t in stapel) + len(ts) > MAX_PRO_ANFRAGE:
            ende = senden(stapel)
            stapel = []
            if ende is not None:
                break
        stapel.append((mail, ts))
    else:
        if stapel and not (stopp is not None and stopp()):
            ende = senden(stapel)
    if ende == "pc_aus":
        status = "pc_aus"
    elif zaehler["fehler"] and not zaehler["fertig"]:
        status = "unbrauchbar"
    else:
        status = "ok"
    return {"eingebettet": zaehler["fertig"], "status": status}
