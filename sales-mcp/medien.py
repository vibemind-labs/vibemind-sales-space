"""Medien-Anhaenge fuer Entwuerfe — eine Regel fuer Werkzeug und Versand.

Warum ein eigenes Modul und kein Code in server.py (gleiche Begruendung wie
`nummern.py`): `entwurf_erstellen` prueft eine Datei, BEVOR ein Entwurf
entsteht — der Dispatcher prueft sie ERNEUT unmittelbar vor dem Senden. Zwischen
Erstellung, Freigabe und Zustellung koennen Minuten liegen, und der Medienordner
ist ein Host-Bind: der Betreiber kann eine Datei dort jederzeit loeschen oder
austauschen. Beide Seiten muessen exakt dieselbe Regel anwenden, sonst gibt
jemand etwas frei, das der Versand anders bewertet. Ein Import statt zweier
Kopien; `dispatch.py` importiert `server.py`, ein Rueckimport waere ein
Zirkelimport.

GEMESSEN (openwa/upstream, ENGINE_TYPE=whatsapp-web.js) — daraus folgen die
Konstanten unten:

* Endpunkte: `POST /api/sessions/{id}/messages/send-image|send-audio|
  send-document|send-video` (message.controller.ts). Alle vier nehmen dasselbe
  DTO `SendMediaMessageDto` (dto/send-message.dto.ts). Der Dienst kennt noch
  send-text/-sticker/-voice/-location/-contact/-poll/-bulk/-template; die
  stehen bewusst nicht in ERLAUBT.
* Nutzlast: `{chatId, base64, mimetype, filename, caption}`. `base64` ist
  blankes Base64 oder eine `data:`-URI; `mimetype` ist PFLICHT, sobald `base64`
  gesetzt ist (`buildMediaInput`: BadRequest "mimetype is required when using
  base64 data"). `filename` wird nur bei Dokumenten gerendert (ohne Namen
  heisst der Anhang beim Empfaenger "file"). `caption` gilt fuer alle
  Media-Endpunkte (wwebjs-messaging.ts `sendMediaMessage` reicht sie
  unveraendert an `client.sendMessage` weiter) — deshalb genuegt EIN Aufruf je
  Entwurf, der Text reist als Bildunterschrift mit.
* Grenzen: `caption` hoechstens 1024 Zeichen (`@MaxLength(1024)` im DTO, Text
  waere 4096); Base64-Nutzlast hoechstens 50 MiB (`assertBase64WithinMediaCap`,
  Vorgabe MEDIA_DOWNLOAD_MAX_BYTES); Rumpf je Anfrage hoechstens 25 MB
  (`resolveBodyLimit`-Vorgabe, im Log des laufenden openwa bestaetigt:
  "Request body caps: 25mb per request"). Base64 blaeht um 4/3 auf — die
  25-MB-Schranke deckelt eine Datei also faktisch bei ~18,7 MB. MAX_BYTES = 15
  MB liegt bewusst darunter.
* `ptt` (Sprachnachricht) wird NICHT gesetzt: ein Anhang aus dem Medienordner
  ist eine Datei, keine aufgenommene Sprachnachricht.
"""
import os
import re
import uuid

# Ueberschreibbar fuer die Testsuite (die Tests biegen das Modulattribut auf ein
# tmp-Verzeichnis um) und fuer einen abweichenden Mount. Im Betrieb ist es der
# Host-Bind `./media:/media:ro` an sales-mcp und sales-dispatch — read-only,
# damit weder Werkzeugdienst noch Dispatcher je in den Ordner schreiben koennen.
MEDIA_VERZEICHNIS = os.environ.get("MEDIA_DIR", "/media")
# Ordner fuer ERZEUGTE Unterlagen (01.09.2026): Kalenderdateien aus
# `termin_bestaetigen`. media/ bleibt der Menschen-Ordner (nur lesbar,
# Begruendung im Compose); hierhin schreibt das System selbst.
ERZEUGT_VERZEICHNIS = os.environ.get("MEDIA_ERZEUGT_DIR", "/media-erzeugt")
# Chat-Eingang (14.10.2026): der Unterordner media/inbound des Gateway-
# Volumes, NUR LESEND an sales-mcp (Begruendung im Compose). Dort legt der
# Agent-Container ab, was im Chat an Bildern/Dateien ankommt — auch die,
# die der Betreiber an sich selbst schickt und die OpenWA nicht liefert.
CHAT_EINGANG_VERZEICHNIS = os.environ.get("CHAT_EINGANG_DIR", "/chat-eingang")

# 15 MB. Siehe Moduldocstring: OpenWA wuerde erst bei ~18,7 MB abriegeln, aber
# eine WhatsApp-Nachricht ist kein Dateiserver, und die Schranke soll sprechen,
# bevor der Empfaengerdienst es tut.
MAX_BYTES = 15 * 1024 * 1024
# Das fertige Video eines Werkbank-Auftrags (werkbank_video) geht nie ueber WhatsApp, sondern nur an die
# Beitragskanaele (pruefe_anhang mit beitragskanal=True). Dort entscheidet die Grenze des Kanals
# (kanaele.video_max_bytes); das hier ist nur die Obergrenze fuer alle - und LinkedIns Grenze, das keine eigene hat.
# 50 MiB (Abschlusspruefung F3, vorher 200 MiB): die Versanddienste lesen das Video ganz in den Speicher.
WERKBANK_VIDEO_MAX_BYTES = 50 * 1024 * 1024

# Whitelist: Endung -> (OpenWA-Endpunkt, MIME-Typ). Was hier nicht steht, wird
# nicht angehaengt — keine Herleitung aus dem Dateiinhalt, keine Ausnahmen.
ERLAUBT = {
    ".pdf":  ("send-document", "application/pdf"),
    ".jpg":  ("send-image",    "image/jpeg"),
    ".jpeg": ("send-image",    "image/jpeg"),
    ".png":  ("send-image",    "image/png"),
    ".mp3":  ("send-audio",    "audio/mpeg"),
    ".ogg":  ("send-audio",    "audio/ogg"),
    # Video. Nachgesehen im laufenden Dienst, nicht angenommen:
    # message.controller.js traegt `Post('send-video')` mit RequireRole
    # OPERATOR und demselben `SendMediaMessageDto` wie send-image/-audio/
    # -document. Nutzlast, Bildunterschrift und Groessengrenze gelten also
    # unveraendert. Nur .mp4, kein .mov/.webm: mp4/H.264 ist das Einzige, was
    # WhatsApp auf allen Endgeraeten ohne Umkodierung abspielt.
    ".mp4":  ("send-video",    "video/mp4"),
    # Stufe 9: Kalendereinladungen. `termin_bestaetigen` legt sie nach
    # /reports ab (der einzige beschreibbare Bind) — wer eine davon
    # mitschicken will, kopiert sie von Hand nach `media\`. Der Weg ueber
    # den Menschen bleibt, `media/` bleibt `:ro`; hier steht nur, dass die
    # Endung ueberhaupt anhaengbar IST. `send-document` mit dem
    # registrierten MIME-Typ `text/calendar` (RFC 5545 §8.1): WhatsApp
    # zeigt sie als Datei, Mail-Programme als Termin.
    ".ics":  ("send-document", "text/calendar"),
    # Editor-Anhaenge (Gestaltungs-Chat, 06.10.2026): nur Endungs-Erlaubnis.
    # Alle gehen ueber dieselben Endpunkte und dieselbe Pruefung wie die
    # uebrigen Eintraege; ein Bot-Weg verschickt nichts davon von selbst
    # (entwurf_erstellen braucht den Namen ausdruecklich, `bot_darf_senden`
    # gilt unveraendert).
    ".webp": ("send-image",    "image/webp"),
    ".docx": ("send-document",
              "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
    ".txt":  ("send-document", "text/plain"),
    ".md":   ("send-document", "text/markdown"),
}

# Editor-Anhang: was der Gestaltungs-Chat annimmt (Untermenge von ERLAUBT).
ANHANG_BILD = (".jpg", ".jpeg", ".png", ".webp")
ANHANG_DOKUMENT = (".pdf", ".docx", ".txt", ".md")
# Das Muster, das Marketings Arbeiter und API fuer Anhangsnamen erzwingen.
ANHANG_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,119}\.(png|jpe?g|gif|webp|pdf|docx|txt|md)")
_ANHANG_STAMM_MAX = 100   # laesst Platz fuer das Kollisions-Suffix "-NN"
_UMLAUTE = {"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss",
            "Ä": "Ae", "Ö": "Oe", "Ü": "Ue", "ẞ": "SS"}

# Gemessene Obergrenze der Bildunterschrift (DTO `@MaxLength(1024)`). Ein
# laengerer Text wuerde am Endpunkt mit HTTP 400 abprallen — das faellt lieber
# beim Erstellen des Entwurfs auf als beim Zustellen eines freigegebenen.
CAPTION_MAXLAENGE = 1024


def _reiner_dateiname(name: str) -> bool:
    """Ist das nur ein Dateiname — kein Pfad, in keiner Konvention?

    `os.path.basename` allein genuegt hier NICHT: im Linux-Container ist der
    Backslash kein Trennzeichen, `..\\windows\\system.ini` ist fuer basename ein
    voellig normaler Dateiname und kaeme unveraendert durch. Der Medienordner
    wird aber von einem Windows-Host befuellt, Eingaben in beiden Schreibweisen
    sind also zu erwarten. Deshalb wird gegen BEIDE Trennzeichen geprueft,
    bevor irgendetwas das Dateisystem beruehrt — und der Doppelpunkt gleich
    mit, der die laufwerksrelative Windows-Form (`C:datei.pdf`) traegt und in
    einem legitimen Dateinamen aus diesem Ordner ohnehin nicht vorkommen kann.
    """
    if not name or name in (".", ".."):
        return False
    if "/" in name or "\\" in name or ":" in name:
        return False
    if "\x00" in name:
        # Ein NUL-Byte wuerde erst unten in realpath() als ValueError platzen —
        # `pruefe` verspricht aber (None, fehler) statt einer Ausnahme. Hier
        # abgefangen, bevor irgendetwas das Dateisystem beruehrt.
        return False
    if name.startswith("."):
        # Auch `..foo` und versteckte Dateien bleiben draussen: der Ordner ist
        # eine Ablage fuer Unterlagen, nichts davon heisst legitim `.irgendwas`.
        return False
    return name == os.path.basename(name)


def wurzel() -> str:
    """Aufgeloester Medienordner. Zur Aufrufzeit gelesen, damit die Tests
    `MEDIA_VERZEICHNIS` umbiegen koennen."""
    return os.path.realpath(MEDIA_VERZEICHNIS)


def erzeugt_wurzel() -> str:
    return os.path.realpath(ERZEUGT_VERZEICHNIS)


def wurzeln() -> tuple:
    """Beide Quellen in RANGFOLGE (01.09.2026): erst der Menschen-Ordner,
    dann der fuer erzeugte Unterlagen.

    Der Grund fuer den zweiten Ordner: `termin_bestaetigen` legte die
    Kalenderdatei in reports/ ab — versendbar ist aber nur, was in
    media/ liegt, und dort darf ausschliesslich ein Mensch ablegen
    (Begruendung im Compose beim :ro-Bind). Die .ics war damit erzeugt
    und unbrauchbar; der Betreiber musste sie von Hand kopieren.

    Die Menschen-Regel bleibt unangetastet: media/ ist weiterhin nur
    lesbar. Daneben steht jetzt ein Ordner, in den das System selbst
    schreibt — und bei Namensgleichheit gewinnt der Mensch.
    """
    return (wurzel(), erzeugt_wurzel())


def pfad(basis: str) -> str:
    """Vollstaendiger Pfad einer bereits geprueften Datei — aus dem
    Ordner, in dem sie tatsaechlich liegt (Menschen-Ordner zuerst)."""
    for ordner in wurzeln():
        ziel = os.path.join(ordner, basis)
        if os.path.isfile(ziel):
            return ziel
    return os.path.join(wurzel(), basis)


def erzeugtes_stueck(name: str) -> bool:
    """Traegt `name` die Form eines vom System erzeugten Stuecks, das als Beitrag hinausgehen darf: Reel-MP4
    (REEL_MUSTER), fertiges Werkbank-Video (WERKBANK_VIDEO_MUSTER) oder Bild eines Bildbeitrags aus Marketing
    (MARKETING_BILD_MUSTER)? Genau (fullmatch, Gross/Klein genau). Nur reservierte Namen: Hochladen und die
    Uebernahme aus dem Chat lehnen sie ab (pruefe_neuen_namen, geschuetzter_name), ein solcher Name kann also nicht
    von einem Menschen stammen. Bewusst NICHT dabei: ki-*.jpg (nicht reserviert) und das Reel-Vorschaubild (nie ein
    Anhang)."""
    basis = name or ""
    return ((bool(REEL_MUSTER.fullmatch(basis)) and basis.endswith(".mp4")) or werkbank_video(basis)
            or marketing_bild(basis))


def erzeugtes_stueck_locker(name: str) -> bool:
    """Wie `erzeugtes_stueck`, aber ohne Ruecksicht auf Gross/Klein (Behebungsrunde 9): auf einem Dateisystem ohne
    diesen Unterschied (Windows-Bind-Mount) ist VID-0123ABCD-X.MP4 dieselbe Datei wie vid-0123abcd-x.mp4. Fuer das
    RESERVIEREN (`reservierter_name`); fuer das Annehmen gilt das genaue `erzeugtes_stueck`."""
    basis = name or ""
    return bool(_REEL_MP4_LOCKER.fullmatch(basis) or _WERKBANK_VIDEO_LOCKER.fullmatch(basis)
                or _MARKETING_BILD_LOCKER.fullmatch(basis))


# Herkunft in medien_meta, die der Uebernahme-Takt annimmt (db/provision.sql: hochgeladen, chat, system).
HERKUNFT_ERZEUGT = "system"


def _steht_genau_in(ordner: str, name: str) -> bool:
    """Steht genau dieser Name (gleiche Schreibweise) in der Verzeichnisliste?"""
    try:
        return name in os.listdir(ordner)
    except OSError:
        return False


def _steht_in_irgendeiner_schreibweise(ordner: str, name: str) -> bool:
    """Steht der Name in irgendeiner Schreibweise im Ordner? Ein OSError (Ordner unlesbar) geht an den Aufrufer:
    hier hiesse False „steht nicht dort“ und waere fail-open (Behebungsrunde 10); nur_erzeugt lehnt dann ab."""
    gefaltet = name.casefold()
    return any(n.casefold() == gefaltet for n in os.listdir(ordner))


def nur_erzeugt(name: str, herkunft: str | None = None) -> bool:
    """Darf der Uebernahme-Takt (25.12.2026) `name` ohne Chat anhaengen?

    Ordner: ein reiner Dateiname, die Datei im erzeugt-Ordner (ohne Symlink nach draussen) und keine gleichnamige im
    Menschen-Ordner - die gewaenne bei `pfad` und ginge statt der erzeugten hinaus.

    Herkunft (Erlaubnisliste, Behebungsrunde 6): der Ordner allein reicht nicht, aus dem Chat uebernommene Dateien
    liegen auch dort. `herkunft` ist die in medien_meta gebuchte (None = keine Zeile). Nur 'system' gilt; ohne Zeile
    nur ein Name nach `erzeugtes_stueck`. 'chat', 'hochgeladen' und alles andere: nein - auch bei passendem Namen.
    Fail-closed, weil das Buchen der Herkunft scheitern kann, waehrend die Datei liegen bleibt (inbox.py).

    Gross/Klein (Behebungsrunde 9): genau dieser Name muss in der Verzeichnisliste des erzeugt-Ordners stehen
    (os.listdir, exakter Vergleich), und im Menschen-Ordner darf er in KEINER Schreibweise stehen."""
    roh = (name or "").strip()
    if not roh or not _reiner_dateiname(roh):
        return False
    if herkunft is None:
        if not erzeugtes_stueck(roh):
            return False
    elif herkunft != HERKUNFT_ERZEUGT:
        return False
    ordner = erzeugt_wurzel()
    kandidat = os.path.join(ordner, roh)
    try:
        if os.path.lexists(os.path.join(wurzel(), roh)) or _steht_in_irgendeiner_schreibweise(wurzel(), roh):
            return False
        if not _steht_genau_in(ordner, roh):
            return False
        return os.path.realpath(kandidat).startswith(ordner + os.sep) and os.path.isfile(kandidat)
    except (OSError, ValueError):
        return False


def endpunkt_und_typ(basis: str):
    """(OpenWA-Endpunkt, MIME-Typ) zur Endung. Nur fuer gepruefte Namen."""
    return ERLAUBT[os.path.splitext(basis)[1].lower()]


def pruefe(name: str, grenze: int | None = None):
    """Darf diese Datei an einen Entwurf? -> (basisname, None) | (None, fehler).

    `grenze`: hoechste Groesse in Bytes, sonst MAX_BYTES (zur Laufzeit gelesen); nur pruefe_anhang hebt sie an
    (fertiges Werkbank-Video).

    Die Reihenfolge ist Absicht: erst der Name (ohne jeden Dateizugriff), dann
    die Endung, dann das Dateisystem. Ein Traversal-Versuch beruehrt so nie
    einen Pfad ausserhalb des Ordners — auch nicht lesend.
    """
    roh = (name or "").strip()
    if not roh:
        return None, "Kein Dateiname angegeben."
    if not _reiner_dateiname(roh):
        return None, (
            f"'{roh}' ist kein reiner Dateiname. Erlaubt ist ausschliesslich "
            f"der Name einer Datei aus dem Medienordner, ohne jede Pfadangabe "
            f"(kein '/', kein '\\', kein '..'). medien_liste() zeigt, was da "
            f"liegt.")
    # `basename` ist nach der Pruefung oben ein No-op — es steht hier trotzdem,
    # weil der Wert von hier aus in `drafts.media_ref` und spaeter in einen
    # Dateizugriff geht: die Erzwingung soll an der Stelle stehen, an der der
    # Name die Funktion verlaesst, nicht nur in einer vorgelagerten Pruefung.
    basis = os.path.basename(roh)
    endung = os.path.splitext(basis)[1].lower()
    if endung not in ERLAUBT:
        return None, (
            f"Endung '{endung or '(keine)'}' ist nicht zugelassen. Erlaubt: "
            f"{', '.join(sorted(ERLAUBT))}.")

    # Beide Ordner in Rangfolge (Menschen-Ordner zuerst) — die Pruefungen
    # je Ordner bleiben unveraendert, insbesondere die Symlink-Kante.
    ziel, gefunden = os.path.join(wurzel(), basis), False
    try:
        for ordner in wurzeln():
            kandidat = os.path.join(ordner, basis)
            # Ein Symlink im Ordner, der nach draussen zeigt, waere der letzte
            # Weg aus dem Verzeichnis heraus — realpath loest ihn auf, der
            # Vergleich faengt ihn ab. (Der Bind kommt von einem Windows-Host
            # und kennt das praktisch nicht; die Kante kostet eine Zeile.)
            if not os.path.realpath(kandidat).startswith(ordner + os.sep):
                return None, (f"'{basis}' zeigt aus dem Medienordner heraus "
                              f"und wird nicht angehaengt.")
            if os.path.isfile(kandidat):
                ziel, gefunden = kandidat, True
                break
        if not gefunden:
            return None, (f"Datei '{basis}' liegt nicht im Medienordner. "
                          f"medien_liste() zeigt, was verfuegbar ist.")
        if not os.access(ziel, os.R_OK):
            return None, f"Datei '{basis}' ist nicht lesbar."
        groesse = os.path.getsize(ziel)
    except (OSError, ValueError) as e:
        # ValueError als zweite Linie: os-Funktionen werfen ihn u. a. bei
        # eingebettetem NUL — die Namenspruefung oben faengt das frueher ab,
        # aber dieses Versprechen (`(None, fehler)`, nie eine Ausnahme) soll
        # nicht an der Reihenfolge zweier Pruefungen haengen.
        return None, f"Medienordner nicht lesbar ({type(e).__name__})."
    if groesse == 0:
        return None, f"Datei '{basis}' ist leer (0 Bytes)."
    grenze = MAX_BYTES if grenze is None else grenze
    if groesse > grenze:
        return None, (f"Datei '{basis}' ist {groesse / 1048576:.1f} MB gross — "
                      f"erlaubt sind hoechstens {grenze // 1048576} MB.")
    return basis, None


# Terminkarten (24.09.2026, Spec §1): die ausgefuellte Karte traegt
# Kundendaten und ist fuer den Teamleiter, das Musterblatt ist ein interner
# Entwurf. Beide liegen in media-erzeugt, damit die Oberflaeche sie unter
# /medien/datei/ ausliefern kann — an einen Kunden-Entwurf duerfen sie nie.
#
# Terminkarten: jeder Name mit `terminkarte-`. Musterblaetter: NUR die Form,
# die vorlagenauftraege_pruefen erzeugt (`muster-<vorlage>-f<n>-r<n>.pdf`) —
# ein blosses `muster-` traefe auch Marketings Kunden-Unterlagen wie
# `muster-vorlage-warm-sand.pdf` (tests/test_mail_dispatch.py).
INTERN_MUSTER = re.compile(r"^(terminkarte-.*|muster-.+-f\d+-r\d+\.pdf)$", re.IGNORECASE)


# Entwurfsbilder der Gestaltungsflaechen (Newsletter-Editor): das Pult legt sie
# als gs-<hash12>.jpg in den Erzeugt-Ordner. Sie sind Zwischenstand, keine
# Medien: nicht in Listen/Picker, nicht als Anhang. `pruefe` (Anzeige unter
# /medien/datei/) laesst sie durch - der Editor zeigt Flaechen darueber.
ENTWURF_MUSTER = re.compile(r"^gs-[0-9a-f]{12}\.jpg$")


def entwurfsbild(basis: str) -> bool:
    return bool(ENTWURF_MUSTER.match(basis or ""))


# Bildstuecke der Collage-Mail (Freie Flaeche Stufe 4): das Pult legt sie als
# ms-<inhalt 8 hex>-<fassung>-<nr>[-n].jpg in den Erzeugt-Ordner. Wie die
# Entwurfsbilder kein Medium: nicht in Listen/Picker, nie Kundenanhang, als
# Name reserviert. `pruefe_anzeige` (Vorschau) und der Newsletter-Versand
# (mail_dispatch.newsletter_bilder) lesen sie weiter.
MAILSTUECK_MUSTER = re.compile(r"^ms-[0-9a-f]{8}-[0-9]{1,6}-[0-9]{2,3}(?:-[0-9]{1,3})?\.jpg$")


def mailstueck(basis: str) -> bool:
    return bool(MAILSTUECK_MUSTER.match(basis or ""))


# Reels (Reels Stufe 1): der Video-Claw legt das Reel als vid-<id 8 hex>-<slug>.mp4 und sein
# Vorschaubild als vid-<id 8 hex>-<slug>.jpg in den Erzeugt-Ordner (Form wie die Marketing-API,
# api/video.py _DATEI und Migration 085). Sie gehoeren zur Reels-Seite, nicht in /medien und nicht in den
# Picker; die Namen sind reserviert. Die Reels-Seiten zeigen beide ueber /medien/datei (`pruefe_anzeige`).
# Das Vorschaubild geht nie als Anhang; das Reel-MP4 schon - "Als LinkedIn-Post vorbereiten" auf der
# Reels-Seite gibt seinen Namen direkt an den Beitrag (pruefe_anhang im Entwurf und im LinkedIn-Versand).
REEL_MUSTER = re.compile(r"^vid-[0-9a-f]{8}-[a-z0-9-]{1,40}\.(?:jpg|mp4)$")


def reeldatei(basis: str) -> bool:
    return bool(REEL_MUSTER.match(basis or ""))


def reel_vorschaubild(basis: str) -> bool:
    return reeldatei(basis) and basis.endswith(".jpg")


# KI-Bilder der Reels (Reels Stufe 3, Migration 090): die Marketing-API legt jeden Versuch als
# ki-<auftrag 8 hex>-<nr>-<versuch>.jpg in den Erzeugt-Ordner, auch spaeter verworfene. Ob ein Versuch
# verworfen ist, steht nur in marketing.reel_bilder, die Sales nicht liest. Darum: alle ki-* fehlen in der
# Anhangsliste des Bots (liste(nur_anhaenge=True)) und im Picker "Aus Bildern" (ui_reels); /medien zeigt
# sie weiter, mit Hinweis, damit der Betreiber sie loeschen kann.
KI_REEL_MUSTER = re.compile(r"^ki-[0-9a-f]{8}-[1-5]-[0-9]{1,3}\.jpg$")    # wie der Check in 090


def ki_reelbild(basis: str) -> bool:
    return bool(KI_REEL_MUSTER.match(basis or ""))


# Clips und fertiges Video der Video-Werkbank (11.11.2026): wb-<Auftrag 8 hex>-s<Szene>-f<Fassung>.mp4 und
# wb-<Auftrag 8 hex>-video-f<Fassung>.mp4 (api/werkbank.py). Sie gehoeren zur Werkbank-Seite in Marketing
# (seit 10.12.2026 nicht mehr in Sales), nicht in /medien und nicht in den Picker.
WERKBANK_MUSTER = re.compile(r"^wb-[0-9a-f]{8}-(?:s[0-9]{2,3}|video)-f[0-9]{1,3}\.mp4$")


def werkbankdatei(basis: str) -> bool:
    return bool(WERKBANK_MUSTER.match(basis or ""))


# Werkbank im Selbstlauf (10.12.2026): das fertige Video eines Auftrags geht als Anhang an die Kanal-Entwuerfe des
# Auftrag-Boten. Nur diese Form, genau (fullmatch, kein Zeilenende); Clips, Uebergaenge und Standbilder bleiben
# gesperrt. In Listen, Picker und Namenswahl bleibt es verborgen (`verborgen`), /medien/datei zeigt es nur fuer
# einen eigenen Auftrag (ui.medien_datei).
WERKBANK_VIDEO_MUSTER = re.compile(r"^wb-[0-9a-f]{8}-video-f[0-9]{1,3}\.mp4$")


def werkbank_video(basis: str) -> bool:
    return bool(WERKBANK_VIDEO_MUSTER.fullmatch(basis or ""))


_WERKBANK_LOCKER = re.compile(WERKBANK_MUSTER.pattern, re.IGNORECASE)
# Fuer das Reservieren ohne Ruecksicht auf Gross/Klein (erzeugtes_stueck_locker, Behebungsrunde 9).
_REEL_MP4_LOCKER = re.compile(r"vid-[0-9a-f]{8}-[a-z0-9-]{1,40}\.mp4", re.IGNORECASE | re.ASCII)
_WERKBANK_VIDEO_LOCKER = re.compile(r"wb-[0-9a-f]{8}-video-f[0-9]{1,3}\.mp4", re.IGNORECASE | re.ASCII)

# Higgsfield-Uebergaenge der Werkbank (24.11.2026; vibemind-os Migration 102): der Uebergang
# wb-<Auftrag 8 hex>-h<Szene>-f<Versuch>.mp4 und die Standbilder der Szenen-Clips wb-...-s<Szene>-f<Variante>-a.jpg
# (erstes Bild) und -z.jpg (letztes Bild). Wie die Clips: nur ueber die Werkbank-Seite, kein Medium, kein Anhang.
# Bewusst NICHT in WERKBANK_MUSTER: das fertige Video eines Auftrags muss weiter auf sNN|video passen (auftrag_bote).
WERKBANK_HF_MUSTER = re.compile(
    r"^wb-[0-9a-f]{8}-(?:h[0-9]{2,3}-f[0-9]{1,3}\.mp4|s[0-9]{2,3}-f[0-9]{1,3}-[az]\.jpg)$")
_WERKBANK_HF_LOCKER = re.compile(WERKBANK_HF_MUSTER.pattern, re.IGNORECASE)


def werkbank_hf_datei(basis: str) -> bool:
    return bool(WERKBANK_HF_MUSTER.match(basis or ""))


# Bilder aus Marketing (25.12.2026): der Bild-Arbeiter legt das Bild eines Bildbeitrags in den Erzeugt-Ordner, als
# nl-<Bildauftrag 8 hex>-bild.jpg oder freigestellt nl-<Bildauftrag 8 hex>-bild-frei.png (Marketing api/bilder.py
# arbeiter_bild: f"nl-{a[:8]}-{platz}.jpg" bzw. "-frei.png", a = str(uuid.UUID(...)) also Kleinbuchstaben; der
# Bildbeitrag hat den Platz "bild", kanaele.bildbeitrag_dokument). NUR diese Form gilt als erzeugtes Stueck fuer den
# Uebernahme-Takt; andere Bildplaetze (Newsletter: nl-...-kopf.jpg) bleiben gewoehnliche Medien. Anders als die
# Reels NICHT verborgen: die Bilder stehen weiter in /medien und im Picker. Reserviert ist der Name trotzdem
# (pruefe_neuen_namen, geschuetzter_name, anhang_name), damit keine Datei von Menschen oder aus dem Chat so heisst.
MARKETING_BILD_MUSTER = re.compile(r"nl-[0-9a-f]{8}-bild(?:\.jpg|-frei\.png)", re.ASCII)   # nur mit fullmatch
_MARKETING_BILD_LOCKER = re.compile(MARKETING_BILD_MUSTER.pattern, re.IGNORECASE | re.ASCII)


def marketing_bild(basis: str) -> bool:
    return bool(MARKETING_BILD_MUSTER.fullmatch(basis or ""))


def werkbankname_verdaechtig(name: str) -> bool:
    """Sieht der Name nach einer Werkbank-Datei aus, auch nach dem, was `pruefe` abstreift oder faltet
    (Leerraum, Gross-/Kleinschreibung) und nach weiterem Prozent-Entschluesseln? Fuer die alte Medienroute:
    dort entscheidet nicht der rohe Wert, sondern jede Lesart, die zu einer Datei fuehren koennte."""
    import urllib.parse
    wert = name or ""
    for _ in range(4):
        if _WERKBANK_LOCKER.match(wert.strip()) or _WERKBANK_HF_LOCKER.match(wert.strip()):
            return True
        entschluesselt = urllib.parse.unquote(wert)
        if entschluesselt == wert:
            break
        wert = entschluesselt
    return False


# Angebots-PDFs (Pipeline Teil E, Entscheidung 6): die Aktion "Angebot per Mail" legt den Druck der
# Abrechnung als Angebot-<Nummer>.pdf in den Erzeugt-Ordner (angebot_ablegen). Eine gesperrte Dateiart:
# nicht in Listen/Picker, als Name reserviert, als Anhang nur mit `angebot_erlaubt=True` - das schaltet
# allein sales-mail, wenn angebot_mails Datei und Entwurf zusammenfuehrt. Ansehen (`pruefe`) geht.
# [0-9] statt \d (sonst zaehlten Unicode-Ziffern), fullmatch (sonst ginge ein Zeilenumbruch am Ende durch).
# Gross/Klein egal: auf einem Dateisystem ohne diesen Unterschied (Windows-Bind-Mount) ist
# `angebot-an-2026-0001.PDF` dieselbe Datei und darf die Sperre nicht umgehen. re.ASCII, damit nur
# ASCII-Buchstaben falten. Die Zuordnung in sales-mail vergleicht dagegen exakt mit angebot_mails.datei.
ANGEBOT_MUSTER = re.compile(r"Angebot-AN-[0-9]{4}-[0-9]{4,9}(?:-[0-9]{1,3})?\.pdf", re.IGNORECASE | re.ASCII)
_ANGEBOTSNUMMER = re.compile(r"AN-[0-9]{4}-[0-9]{4,9}")
# Wie mail_dispatch.ANHANG_MAX_BYTES (Test haelt beide gleich): groesser ginge es per Mail nicht hinaus.
ANGEBOT_PDF_MAX = 8 * 1024 * 1024
ANGEBOT_PDF_GESPERRT = "Ein Angebots-PDF geht nur mit der Angebots-Mail hinaus, für die es erzeugt wurde."


def angebot_pdf(basis: str) -> bool:
    return bool(ANGEBOT_MUSTER.fullmatch(basis or ""))


def verborgen(basis: str) -> bool:
    """Entwurfsbild, Bildstueck, Reel-, Werkbank-Datei oder Angebots-PDF: kein Medium (Listen, Picker,
    Namenswahl; als Anhang sperrt `pruefe_anhang` alle ausser dem Reel-MP4, dem fertigen Werkbank-Video und
    dem Angebots-PDF an seiner Angebots-Mail)."""
    return (entwurfsbild(basis) or mailstueck(basis) or reeldatei(basis) or werkbankdatei(basis)
            or bool(_WERKBANK_LOCKER.match(basis or "")) or bool(_WERKBANK_HF_LOCKER.match(basis or ""))
            or angebot_pdf(basis))


def intern(basis: str) -> bool:
    """Ist das eine interne Unterlage (Terminkarte, Musterblatt)?"""
    return bool(INTERN_MUSTER.match(basis or ""))


def pruefe_anhang(name: str, angebot_erlaubt: bool = False, beitragskanal: bool = False):
    """`pruefe` plus die Kundenanhang-Regel -> (basisname, None) | (None, fehler).

    Fuer jeden Weg, auf dem eine Datei an einen Entwurf oder in einen
    Versand geht. Die Oberflaeche (Ansehen, Loeschen, Schalter) bleibt bei
    `pruefe` — sie liefert die Karte dem Mitglied aus, nicht dem Kunden.

    `angebot_erlaubt`: ein Angebots-PDF geht nur, wenn der Aufrufer belegt hat, dass es zu genau
    diesem Entwurf gehoert (sales-mail ueber angebot_mails). Jeder andere Weg laesst den Schalter aus.

    `beitragskanal`: nur die Wege der Beitragskanaele (Mastodon, Telegram, Discord, YouTube, LinkedIn) setzen ihn.
    Dann gilt fuer das fertige Werkbank-Video WERKBANK_VIDEO_MAX_BYTES statt MAX_BYTES; die Grenze des Kanals
    prueft der Aufrufer danach (kanaele.pruefe_entwurf). Reels, alle anderen Dateien, WhatsApp und Mail: MAX_BYTES.
    """
    werkbank = beitragskanal is True and werkbank_video(str(name or "").strip())
    grenze = WERKBANK_VIDEO_MAX_BYTES if werkbank else None
    basis, fehler = pruefe(name, grenze)
    if fehler:
        return None, fehler
    if angebot_pdf(basis):
        return (basis, None) if angebot_erlaubt is True else (None, ANGEBOT_PDF_GESPERRT)
    if entwurfsbild(basis):
        return None, (f"'{basis}' ist ein Entwurfsbild einer Gestaltungsflaeche "
                      f"(Entwurfsbild) und kein Medium - es geht nicht als Anhang.")
    if mailstueck(basis):
        return None, (f"'{basis}' ist ein Bildstück einer Collage-Mail und kein Medium - "
                      f"es geht nicht als Anhang.")
    if reel_vorschaubild(basis):
        return None, (f"'{basis}' ist das Vorschaubild eines Reels und kein Medium - "
                      f"es geht nicht als Anhang.")
    # Das fertige Video eines Auftrags geht (Kanal-Entwuerfe des Auftrag-Boten), jede andere Werkbank-Datei nicht -
    # auch nicht in anderer Gross-/Kleinschreibung (Windows-Bind-Mount: dieselbe Datei).
    if ((_WERKBANK_LOCKER.match(basis) or _WERKBANK_HF_LOCKER.match(basis)) and not werkbank_video(basis)):
        return None, (f"'{basis}' ist ein Clip oder Video der Video-Werkbank und kein Medium - "
                      f"es geht nicht als Anhang.")
    if intern(basis):
        return None, (f"'{basis}' ist eine interne Unterlage (Terminkarte oder "
                      f"Musterblatt) und geht nicht an Kunden - sie ist nur fuer "
                      f"das Mitglied bzw. den Teamleiter.")
    return basis, None


def pruefe_anzeige(name: str):
    """`pruefe` plus die Sperre fuer interne Unterlagen -> (basisname, None) | (None, fehler).

    Fuer die signierte Bildroute (Vorschau, Editor): sie zeigt auch
    Entwurfsbilder der Gestaltungsflaechen (gs-*), aber nie Terminkarten oder
    Musterblaetter. Anhaenge laufen weiter ueber `pruefe_anhang`.
    """
    basis, fehler = pruefe(name)
    if fehler:
        return None, fehler
    if intern(basis):
        return None, f"'{basis}' ist eine interne Unterlage."
    return basis, None


def pruefe_neuen_namen(name: str):
    """Darf eine Datei DIESES Namens neu abgelegt werden? -> (basis, fehler).

    Die Namenshaelfte von `pruefe`, ohne die Dateisystem-Haelfte: beim
    Hochladen gibt es die Datei ja noch nicht. Bewusst dieselben zwei
    Kanten in derselben Reihenfolge — reiner Name, dann Endung —, damit
    nicht zwei Wahrheiten darueber entstehen, was ein zulaessiger
    Medienname ist. Was hier durchkommt, muss `pruefe` anschliessend
    ebenfalls durchlassen.
    """
    roh = (name or "").strip()
    if not roh:
        return None, "Kein Dateiname angegeben."
    if not _reiner_dateiname(roh):
        return None, (
            f"'{roh}' ist kein reiner Dateiname. Erlaubt ist ausschliesslich "
            f"ein Name ohne jede Pfadangabe (kein '/', kein '\\', kein '..').")
    basis = os.path.basename(roh)
    endung = os.path.splitext(basis)[1].lower()
    if endung not in ERLAUBT:
        return None, (
            f"Endung '{endung or '(keine)'}' ist nicht zugelassen. Erlaubt: "
            f"{', '.join(sorted(ERLAUBT))}.")
    if verborgen(basis) or marketing_bild(basis):
        # Sonst laege eine hochgeladene Datei unsichtbar unter einem Namen, den
        # Marketing fuer Entwurfsbilder/Bildstuecke der Mail vergibt - oder sie
        # versperrte dem Uebernahme-Takt ein Bild aus Marketing (nur_erzeugt).
        return None, (f"'{basis}' ist ein reservierter Name (Entwurfsbild, Bildstück "
                      f"einer Collage-Mail, Reel, Bild aus Marketing oder Angebots-PDF) - bitte einen anderen "
                      f"Namen wählen.")
    return basis, None


DATEI_VORSATZ = "datei-"


def entfernen_nach_gescheiterter_herkunft(basis: str, ordner: str) -> None:
    """Eine eben per `ablegen` angelegte Datei wieder entfernen (Herkunft nicht gebucht). Nur reine Namen; eine
    schon fehlende Datei ist kein Fehler."""
    if not _reiner_dateiname(basis or ""):
        return
    try:
        os.unlink(os.path.join(ordner, basis))
    except FileNotFoundError:
        pass


# Ohne Ruecksicht auf Gross/Klein (Behebungsrunde 10, berichtigt in Runde 2/A). Sie lassen einen Namen NICHT
# abweisen - darauf passen gewoehnliche Dateien wie das Messenger-Video VID-20251224-WA0001.mp4 (acht Ziffern sind
# auch acht Hex-Zeichen) -, sondern nur umbenennen (DATEI_VORSATZ in `ablegen`). Zum Erkennen (Anzeige, Zuordnung)
# bleiben die genauen Muster oben in Gebrauch. Werkbank, Higgsfield, Angebot und intern sind schon genau locker.
_ENTWURF_LOCKER = re.compile(r"gs-[0-9a-f]{12}\.jpg", re.IGNORECASE | re.ASCII)
_MAILSTUECK_LOCKER = re.compile(r"ms-[0-9a-f]{8}-[0-9]{1,6}-[0-9]{2,3}(?:-[0-9]{1,3})?\.jpg", re.IGNORECASE | re.ASCII)
_REEL_LOCKER = re.compile(r"vid-[0-9a-f]{8}-[a-z0-9-]{1,40}\.(?:jpg|mp4)", re.IGNORECASE | re.ASCII)


def geschuetzter_name(basis: str) -> bool:
    """Ein Name, an dem eine Schutzpruefung haengt, in GENAUER Schreibweise (verborgen: kein Medium, intern: nie an
    Kunden, marketing_bild: der Uebernahme-Takt haengt es ohne Chat an). Wer so eine Datei von Menschen oder aus dem
    Chat bekommt, lehnt sie ab - ein Vorsatz wuerde die Pruefung aushebeln."""
    b = basis or ""
    return verborgen(b) or intern(b) or marketing_bild(b)


def nur_locker_reserviert(basis: str) -> bool:
    """Trifft der Name ein System-Muster nur ohne Ruecksicht auf Gross/Klein, nicht genau? Dann wird er nicht
    abgelehnt, sondern mit DATEI_VORSATZ abgelegt (alle Muster sind am Anfang verankert, der Vorsatz trifft keines)."""
    b = basis or ""
    if geschuetzter_name(b):
        return False
    return (bool(_ENTWURF_LOCKER.fullmatch(b)) or bool(_MAILSTUECK_LOCKER.fullmatch(b))
            or bool(_REEL_LOCKER.fullmatch(b)) or erzeugtes_stueck_locker(b))


def reservierter_name(basis: str) -> bool:
    """Vergibt das System diesen Namen selbst, in irgendeiner Schreibweise (verborgen, intern, Entwurfsbild,
    Bildstueck, Reel, erzeugtes Stueck)? Dann nie unveraendert fuer eine Datei von Menschen oder aus dem Chat."""
    return geschuetzter_name(basis) or nur_locker_reserviert(basis)


class ReservierterName(ValueError):
    """`ablegen` bekam einen geschuetzten Namen; der Aufrufer haette ihn vorher ablehnen muessen."""


def ablegen(basis: str, inhalt: bytes, ordner: str) -> str:
    """Neue Datei atomar in `ordner` ablegen -> endgueltiger Name.

    Geschrieben wird nach `<ziel>.teil` und dann per os.replace umbenannt —
    ein halber Schreibvorgang taucht so nie unter einem gueltigen Namen in
    der Liste auf. Ein vorhandener Name wird NIE ueberschrieben (die alte
    Datei kann an einem freigegebenen Entwurf haengen, siehe liegt_schon),
    stattdessen -2, -3, … vor der Endung. `basis` muss vorher durch
    pruefe_neuen_namen gegangen sein. Wirft OSError; die Zwischendatei ist
    dann wieder weg.

    Gemeinsam fuer den Selbst-Chat-Anhang aus dem Webhook (inbox.py) und
    das Agent-Werkzeug medien_aus_chat_uebernehmen — eine Regel, zwei Wege.

    Nie ein reservierter Name (25.12.2026):
    * Ein geschuetzter Name in genauer Schreibweise (`geschuetzter_name`:
      verborgen oder intern) wird nicht angenommen (ReservierterName) - die
      Aufrufer lehnen ihn vorher ab; ein Vorsatz wuerde die Schutzpruefung
      wegwaschen.
    * Trifft der Name ein System-Muster nur in anderer Schreibweise
      (`nur_locker_reserviert`, z. B. das Messenger-Video
      VID-20251224-WA0001.mp4 oder VID-0123ABCD-X.MP4), oder ergaebe erst das
      Zaehler-Suffix einen reservierten Namen (vid-0123abcd.mp4 ->
      vid-0123abcd-2.mp4 = Reel), bekommt der Stamm den Vorsatz
      DATEI_VORSATZ - wie ui_editor.anhang_speichern. Der neue Name trifft
      kein Muster mehr (alle am Anfang verankert); so geht eine Datei aus dem
      Chat weder als erzeugtes Stueck durch (medien.nur_erzeugt) noch
      verschwindet sie als verborgene Datei.
    """
    if geschuetzter_name(basis):
        raise ReservierterName(basis)
    stamm, endung = os.path.splitext(basis)
    if reservierter_name(basis):
        stamm = DATEI_VORSATZ + stamm
        basis = f"{stamm}{endung}"
    ziel = os.path.join(ordner, basis)
    laufnummer = 2
    while os.path.exists(ziel):
        basis = f"{stamm}-{laufnummer}{endung}"
        if reservierter_name(basis):
            stamm = DATEI_VORSATZ + stamm
            basis = f"{stamm}-{laufnummer}{endung}"
        ziel = os.path.join(ordner, basis)
        laufnummer += 1
    zwischen = ziel + ".teil"
    try:
        os.makedirs(ordner, exist_ok=True)
        with open(zwischen, "wb") as datei:
            datei.write(inhalt)
        os.replace(zwischen, ziel)
    except OSError:
        try:
            os.unlink(zwischen)
        except OSError:
            pass
        raise
    return basis


def angebot_ablegen(nummer: str, pdf: bytes) -> str:
    """Den Druck eines Angebots als Angebot-<Nummer>.pdf in den Erzeugt-Ordner legen -> endgueltiger Name.

    Nummer nach dem Muster der Abrechnung, Inhalt beginnt mit %PDF und ist hoechstens ANGEBOT_PDF_MAX
    Bytes gross; sonst ValueError, bevor etwas geschrieben wird.

    Der Name (Angebot-<Nummer>.pdf, dann -2 ... -999) ist in KEINEM der beiden Ordner belegt: `pfad`
    und `pruefe` lesen den Menschen-Ordner zuerst, eine dort liegende Datei gleichen Namens ginge sonst
    statt des Drucks hinaus. Angelegt wird exklusiv (Muster ui.medien_ablegen(ersetzen=False)): erst eine
    versteckte Zwischendatei, dann per Hardlink unter den Namen, der scheitert, wenn es ihn schon gibt.
    Ohne Hardlinks (manche Binds) per open(..., "xb"). Zwei gleichzeitige Aufrufe ueberschreiben sich
    so nie. Ist bis -999 nichts frei: ValueError. OSError aus dem Schreiben geht weiter.
    """
    if not isinstance(nummer, str) or not _ANGEBOTSNUMMER.fullmatch(nummer):
        raise ValueError("Angebotsnummer hat nicht die Form AN-JJJJ-NNNN.")
    if not isinstance(pdf, (bytes, bytearray)) or not bytes(pdf[:4]) == b"%PDF":
        raise ValueError("Der Inhalt ist kein PDF.")
    if len(pdf) > ANGEBOT_PDF_MAX:
        raise ValueError(f"Das PDF ist groesser als {ANGEBOT_PDF_MAX // 1048576} MB.")
    inhalt = bytes(pdf)
    ordner = erzeugt_wurzel()
    os.makedirs(ordner, exist_ok=True)
    zwischen = os.path.join(ordner, f".angebot-{uuid.uuid4().hex}.teil")
    try:
        with open(zwischen, "xb") as datei:
            datei.write(inhalt)
        for laufnummer in range(1, 1000):
            name = f"Angebot-{nummer}.pdf" if laufnummer == 1 else f"Angebot-{nummer}-{laufnummer}.pdf"
            if any(os.path.lexists(os.path.join(o, name)) for o in wurzeln()):
                continue
            ziel = os.path.join(ordner, name)
            try:
                try:
                    os.link(zwischen, ziel)
                except FileExistsError:
                    raise
                except OSError:
                    raus = open(ziel, "xb")
                    try:
                        with raus:
                            raus.write(inhalt)
                    except BaseException:
                        os.unlink(ziel)     # nichts Halbes unter einem gueltigen Namen
                        raise
            except FileExistsError:
                continue                    # ein gleichzeitiger Aufruf war schneller
            return name
        raise ValueError("Zu viele Angebots-PDFs mit dieser Nummer.")
    finally:
        try:
            os.unlink(zwischen)
        except OSError:
            pass


def aus_chat_eingang_lesen(datei: str):
    """Datei aus dem Chat-Eingang -> (quellname, bytes, None) | (None, None, fehler).

    `datei` ist, was der Agent in der Zeile `[media attached: <pfad> …]`
    sieht — ein Pfad im AGENT-Container, den es hier gar nicht gibt. Genutzt
    wird deshalb ausschliesslich der letzte Namensteil (beide Trennzeichen,
    siehe _reiner_dateiname), gesucht nur in CHAT_EINGANG_VERZEICHNIS. Ein
    Symlink, der aus dem Ordner herauszeigt, wird ueber realpath abgefangen
    (gleiche Kante wie in `pruefe`).
    """
    roh = (datei or "").strip().replace("\\", "/")
    name = roh.rsplit("/", 1)[-1].strip()
    if not _reiner_dateiname(name):
        return None, None, (f"'{datei}' nennt keine Datei aus dem Chat. "
                            f"Uebergib den Pfad aus der Zeile "
                            f"[media attached: …] unveraendert.")
    nicht_da = (f"Datei '{name}' nicht im Chat-Eingang gefunden - bitte das "
                f"Bild bzw. die Datei erneut schicken.")
    try:
        wurzel_eingang = os.path.realpath(CHAT_EINGANG_VERZEICHNIS)
        quelle = os.path.join(wurzel_eingang, name)
        if not os.path.realpath(quelle).startswith(wurzel_eingang + os.sep):
            return None, None, (f"'{name}' zeigt aus dem Chat-Eingang heraus "
                                f"und wird nicht uebernommen.")
        if not os.path.isfile(quelle):
            return None, None, nicht_da
        groesse = os.path.getsize(quelle)
        if groesse == 0:
            return None, None, f"Datei '{name}' ist leer (0 Bytes)."
        if groesse > MAX_BYTES:
            return None, None, (f"Datei '{name}' ist {groesse / 1048576:.1f} MB "
                                f"gross - erlaubt sind hoechstens "
                                f"{MAX_BYTES // 1048576} MB.")
        with open(quelle, "rb") as f:
            inhalt = f.read(MAX_BYTES + 1)
    except FileNotFoundError:
        return None, None, nicht_da
    except (OSError, ValueError) as e:
        return None, None, f"Chat-Eingang nicht lesbar ({type(e).__name__})."
    if not inhalt or len(inhalt) > MAX_BYTES:
        return None, None, f"Datei '{name}' hat sich beim Lesen veraendert."
    return name, inhalt, None


def anhang_art(basis: str):
    """'bild' | 'dokument' | None fuer einen Editor-Anhang nach Endung."""
    endung = os.path.splitext(basis)[1].lower()
    if endung in ANHANG_BILD:
        return "bild"
    if endung in ANHANG_DOKUMENT:
        return "dokument"
    return None


def anhang_name(roh: str):
    """Hochgeladenen Dateinamen auf das Anhangs-Muster bringen -> (stamm, endung) | (None, fehler).

    Immer so, dass `stamm + endung` (auch mit angehaengtem "-NN") das Muster
    `ANHANG_NAME` erfuellt. Umlaute werden umschrieben, alles andere
    Nicht-ASCII und Leerzeichen werden "_"; Pfadanteile fallen weg, fuehrende
    Punkte/Unterstriche/Striche auch, Wiederholungen werden zusammengezogen,
    die Endung wird kleingeschrieben und der Stamm gekappt. Die Schreibweise
    des Stamms bleibt sonst erhalten.
    """
    name = re.split(r"[\\/]", (roh or "").strip())[-1]
    stamm, punkt, endung = name.rpartition(".")
    endung = ("." + endung.lower()) if punkt else ""
    if not punkt:
        stamm = name
    if endung not in ANHANG_BILD + ANHANG_DOKUMENT:
        return None, (f"Endung '{endung or '(keine)'}' ist als Anhang nicht zugelassen. "
                      f"Erlaubt: {', '.join(ANHANG_BILD + ANHANG_DOKUMENT)}.")
    for a, b in _UMLAUTE.items():
        stamm = stamm.replace(a, b)
    stamm = re.sub(r"[^A-Za-z0-9._-]", "_", stamm)
    stamm = re.sub(r"([._-])\1+", r"\1", stamm)
    stamm = re.sub(r"_{2,}", "_", stamm)
    stamm = re.sub(r"^[^A-Za-z0-9]+", "", stamm)
    stamm = stamm[:_ANHANG_STAMM_MAX].rstrip("._-")
    if not stamm:
        stamm = "anhang"
    if intern(stamm + endung) or verborgen(stamm + endung) or marketing_bild(stamm + endung):
        stamm = "anhang-" + stamm      # sonst waere die Datei in der Liste unsichtbar bzw. der Name reserviert
    return stamm, endung


def liegt_schon(basis: str) -> bool:
    """Gibt es diese Datei bereits? Fuer die Rueckfrage vor dem Ueberschreiben.

    Ein stilles Ueberschreiben waere hier der teuerste Fehler: die alte
    Datei kann bereits an einem freigegebenen Entwurf haengen, und der
    Dispatcher liest sie erst beim Zustellen.
    """
    try:
        return os.path.isfile(os.path.join(wurzel(), basis))
    except (OSError, ValueError):
        return False


def lies(basis: str) -> bytes:
    """Inhalt einer geprueften Datei. Wirft OSError, wenn sie inzwischen weg
    ist — der Aufrufer (Dispatcher) macht daraus eine Fehlerbuchung."""
    with open(pfad(basis), "rb") as f:
        return f.read()


def liste(nur_anhaenge: bool = False):
    """Anhaengbare Dateien im Medienordner: [(name, groesse_bytes)], sortiert.

    `nur_anhaenge=True` (fuer das Bot-Werkzeug medien_liste) laesst die
    internen Unterlagen weg, die `pruefe_anhang` ablehnt, und die KI-Bilder
    der Reels (ki-*, s. KI_REEL_MUSTER); die Oberflaeche zeigt beide weiter.

    Gefiltert ueber DIESELBE Pruefung, die `entwurf_erstellen` anwendet — die
    Liste ist ein Versprechen ("genau diese Namen nimmt entwurf_erstellen"),
    also darf sie nichts anbieten, was die Pruefung dann ablehnt: versteckte
    Dateien, leere, zu grosse, nach draussen zeigende Symlinks. Ein blosser
    Whitelist-Filter hatte genau diese Luecke. Wirft OSError, wenn der Ordner
    fehlt.
    """
    namen = set()
    for ordner in wurzeln():
        try:
            namen.update(os.listdir(ordner))
        except OSError:
            # Der ERZEUGT-Ordner darf fehlen (frischer Stack, alter Mount)
            # — der Menschen-Ordner nicht: sein Fehlen ist ein echter
            # Betriebsfehler und wirft weiter.
            if ordner == wurzel():
                raise
    eintraege = []
    for name in sorted(namen):
        if verborgen(name) or (nur_anhaenge and ki_reelbild(name)):
            continue
        basis, fehler = (pruefe_anhang if nur_anhaenge else pruefe)(name)
        if fehler is None:
            eintraege.append((basis, os.path.getsize(pfad(basis))))
    return eintraege
