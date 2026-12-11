# Nachbesserungen aus dem F4-Review (Befunde B2/B3/B4). Bewusst eine eigene,
# DB-freie Datei: hier wird ausschliesslich das Modul `medien` geprueft, kein
# Werkzeug und kein Dispatcher — sie laeuft damit auch ohne SALES_DB_URL und
# kollidiert mit keiner Fixture der anderen Dateien.
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import medien  # noqa: E402

# Symlinks brauchen POSIX; die Suite laeuft ohnehin im Linux-Container.
nur_posix = pytest.mark.skipif(os.name != "posix", reason="braucht Symlinks")


@pytest.fixture
def medienordner(tmp_path, monkeypatch):
    ordner = tmp_path / "media"
    ordner.mkdir()
    monkeypatch.setattr(medien, "MEDIA_VERZEICHNIS", str(ordner))
    return ordner


@nur_posix
def test_symlink_nach_draussen_wird_am_realpath_abgefangen(medienordner, tmp_path):
    # B3: der einzige Zweig, der ein TATSAECHLICHES Entkommen verhindert —
    # alle anderen Traversal-Formen scheitern schon an der Namenspruefung.
    # Hier ist der Name voellig legitim, erst die Aufloesung zeigt nach
    # draussen.
    aussen = tmp_path / "aussen.pdf"
    aussen.write_bytes(b"%PDF-aussen")
    os.symlink(aussen, medienordner / "harmlos.pdf")

    basis, fehler = medien.pruefe("harmlos.pdf")
    assert basis is None
    assert "zeigt aus dem Medienordner heraus" in fehler


@nur_posix
def test_symlink_innerhalb_des_ordners_bleibt_erlaubt(medienordner):
    # Gegenprobe: realpath darf nur NACH DRAUSSEN zeigende Links ablehnen,
    # sonst waere die Regel strenger als ihre Begruendung.
    echt = medienordner / "original.pdf"
    echt.write_bytes(b"%PDF-echt")
    os.symlink(echt, medienordner / "alias.pdf")

    basis, fehler = medien.pruefe("alias.pdf")
    assert fehler is None
    assert basis == "alias.pdf"


def test_nul_byte_gibt_fehlertext_statt_ausnahme(medienordner):
    # B2: os.path.realpath wirft bei eingebettetem NUL einen ValueError —
    # `pruefe` verspricht aber (None, fehler) und haelt das jetzt auch hier.
    basis, fehler = medien.pruefe("datei\x00.pdf")
    assert basis is None
    assert fehler  # sprechender Text, keine Ausnahme


def test_liste_bietet_nur_an_was_die_pruefung_nimmt(medienordner, monkeypatch):
    # B4: die Liste ist ein Versprechen an den Agenten ("genau diese Namen
    # nimmt entwurf_erstellen") — sie darf nichts nennen, was die Pruefung
    # dann ablehnt.
    monkeypatch.setattr(medien, "MAX_BYTES", 100)

    (medienordner / "gut.pdf").write_bytes(b"%PDF-ok")
    (medienordner / "leer.pdf").write_bytes(b"")
    (medienordner / ".versteckt.pdf").write_bytes(b"%PDF-versteckt")
    (medienordner / "riesig.pdf").write_bytes(b"x" * 101)
    (medienordner / "notiz.exe").write_bytes(b"keine Whitelist-Endung")

    eintraege = medien.liste()
    assert eintraege == [("gut.pdf", 7)]
    # Property: alles, was die Liste nennt, nimmt die Pruefung auch an.
    for name, _ in eintraege:
        assert medien.pruefe(name)[1] is None


@nur_posix
def test_liste_verschweigt_nach_draussen_zeigende_symlinks(medienordner, tmp_path):
    aussen = tmp_path / "geheim.pdf"
    aussen.write_bytes(b"%PDF-geheim")
    os.symlink(aussen, medienordner / "koeder.pdf")
    (medienordner / "gut.pdf").write_bytes(b"%PDF-ok")

    assert medien.liste() == [("gut.pdf", 7)]

def test_erzeugte_datei_wird_gefunden(tmp_path, monkeypatch):
    erzeugt = tmp_path / "erzeugt"
    erzeugt.mkdir()
    (erzeugt / "termin-sabrina-2026-09-04.ics").write_text("BEGIN:VCALENDAR")
    monkeypatch.setattr(medien, "ERZEUGT_VERZEICHNIS", str(erzeugt))
    basis, fehler = medien.pruefe("termin-sabrina-2026-09-04.ics")
    assert fehler is None
    assert basis == "termin-sabrina-2026-09-04.ics"
    assert medien.pfad(basis) == str(erzeugt / basis)


def test_menschenordner_gewinnt_bei_namensgleichheit(tmp_path, monkeypatch):
    """Legt ein Mensch eine Datei mit demselben Namen ab, gilt seine —
    er ist die hoehere Instanz, nicht die Maschine."""
    mensch = tmp_path / "media"
    erzeugt = tmp_path / "erzeugt"
    mensch.mkdir()
    erzeugt.mkdir()
    (mensch / "doppelt.pdf").write_bytes(b"%PDF-mensch")
    (erzeugt / "doppelt.pdf").write_bytes(b"%PDF-maschine")
    monkeypatch.setattr(medien, "MEDIA_VERZEICHNIS", str(mensch))
    monkeypatch.setattr(medien, "ERZEUGT_VERZEICHNIS", str(erzeugt))
    basis, fehler = medien.pruefe("doppelt.pdf")
    assert fehler is None
    assert medien.pfad(basis) == str(mensch / "doppelt.pdf")


def test_traversal_greift_auch_im_erzeugt_ordner(tmp_path, monkeypatch):
    erzeugt = tmp_path / "erzeugt"
    erzeugt.mkdir()
    monkeypatch.setattr(medien, "ERZEUGT_VERZEICHNIS", str(erzeugt))
    for boesartig in ("../geheim.pdf", "unterordner/x.ics", "..\\x.ics"):
        basis, fehler = medien.pruefe(boesartig)
        assert basis is None and fehler


def test_liste_nennt_beide_ordner(tmp_path, monkeypatch):
    mensch = tmp_path / "media"
    erzeugt = tmp_path / "erzeugt"
    mensch.mkdir()
    erzeugt.mkdir()
    (mensch / "checkliste.pdf").write_bytes(b"%PDF-1")
    (erzeugt / "termin-x-2026-09-04.ics").write_text("BEGIN:VCALENDAR")
    monkeypatch.setattr(medien, "MEDIA_VERZEICHNIS", str(mensch))
    monkeypatch.setattr(medien, "ERZEUGT_VERZEICHNIS", str(erzeugt))
    namen = [name for name, _ in medien.liste()]
    assert "checkliste.pdf" in namen
    assert "termin-x-2026-09-04.ics" in namen


# Werkbank im Selbstlauf (10.12.2026): das fertige Video eines Auftrags (wb-<8 hex>-video-f<n>.mp4) geht als
# Anhang an Kanal-Entwuerfe. Clips, Higgsfield-Uebergaenge und Standbilder der Werkbank bleiben gesperrt, und
# das Video bleibt in Listen und Picker verborgen (kein Medium, nur der Auftrag-Bote nennt es).
WB_VIDEO = "wb-0123abcd-video-f1.mp4"


def test_werkbank_video_ist_anhang_clip_nicht(tmp_path, monkeypatch):
    erzeugt = tmp_path / "erzeugt"
    erzeugt.mkdir()
    monkeypatch.setattr(medien, "MEDIA_VERZEICHNIS", str(tmp_path))
    monkeypatch.setattr(medien, "ERZEUGT_VERZEICHNIS", str(erzeugt))
    for gut in (WB_VIDEO, "wb-0123abcd-video-f12.mp4", "wb-ffffffff-video-f999.mp4"):
        assert medien.werkbank_video(gut)
    for schlecht in ("wb-0123abcd-s03-f1.mp4", "wb-0123abcd-h03-f1.mp4", "wb-0123abcd-s03-f1-a.jpg",
                     "wb-0123abcd-video-f1.mov", "wb-0123ABCD-video-f1.mp4", "WB-0123ABCD-VIDEO-F1.MP4",
                     "wb-0123abcd-video-f1000.mp4", "wb-0123abcd-video-f.mp4", "x-" + WB_VIDEO,
                     WB_VIDEO + "\n", "wb-0123abc-video-f1.mp4", "", None):
        assert not medien.werkbank_video(schlecht), schlecht
    clips = ("wb-0123abcd-s03-f1.mp4", "wb-0123abcd-h03-f1.mp4", "wb-0123abcd-s03-f1-a.jpg",
             "WB-0123ABCD-VIDEO-F1.MP4", "wb-0123abcd-S03-f1.mp4")
    for name in (WB_VIDEO, *clips):
        (erzeugt / name).write_bytes(b"\x00\x00\x00\x18ftypisom" + b"0" * 20)
    assert medien.pruefe(WB_VIDEO) == (WB_VIDEO, None)
    assert medien.pruefe_anhang(WB_VIDEO) == (WB_VIDEO, None)
    for clip in clips:
        basis, fehler = medien.pruefe_anhang(clip)
        assert basis is None and "Video-Werkbank" in fehler, clip
    assert medien.verborgen(WB_VIDEO)
    assert all(name != WB_VIDEO for name, _ in medien.liste(nur_anhaenge=True))
    assert all(name != WB_VIDEO for name, _ in medien.liste())
    assert medien.pruefe_neuen_namen(WB_VIDEO)[0] is None          # als Name weiter reserviert


# Fix-Runde Task 7 (Groessengrenze): auf den Beitragskanal-Wegen (beitragskanal=True) gilt fuer das fertige
# Werkbank-Video statt der 15 MB (WhatsApp) die Obergrenze 50 MiB (Abschlusspruefung F3: der Versand liest das Video
# ganz in den Speicher, vorher 200 MiB); die Grenze des Kanals (video_max_bytes) prueft
# danach kanaele.pruefe_entwurf. Alles andere - Reels, sonstige Anhaenge, WhatsApp und Mail - bleibt bei 15 MB.
MIB = 1024 * 1024


def _gross(ordner, name, groesse):
    with open(ordner / name, "wb") as f:            # duenn besetzt: kein echtes Schreiben von Megabytes
        f.truncate(groesse)


def test_werkbank_video_auf_beitragskanaelen_bis_50_mib(tmp_path, monkeypatch):
    erzeugt = tmp_path / "erzeugt"
    erzeugt.mkdir()
    monkeypatch.setattr(medien, "MEDIA_VERZEICHNIS", str(tmp_path))
    monkeypatch.setattr(medien, "ERZEUGT_VERZEICHNIS", str(erzeugt))
    assert medien.WERKBANK_VIDEO_MAX_BYTES == 50 * MIB
    _gross(erzeugt, WB_VIDEO, 45 * MIB)
    _gross(erzeugt, "wb-0123abcd-video-f2.mp4", 50 * MIB)
    _gross(erzeugt, "wb-0123abcd-video-f3.mp4", 50 * MIB + 1)
    _gross(erzeugt, "vid-0123abcd-langes-reel.mp4", 16 * MIB)
    _gross(erzeugt, "film.mp4", 16 * MIB)
    assert medien.pruefe_anhang(WB_VIDEO, beitragskanal=True) == (WB_VIDEO, None)
    assert medien.pruefe_anhang("wb-0123abcd-video-f2.mp4", beitragskanal=True)[1] is None
    for name, kanal in (("wb-0123abcd-video-f3.mp4", True), (WB_VIDEO, False),
                        ("vid-0123abcd-langes-reel.mp4", True), ("film.mp4", True)):
        basis, fehler = medien.pruefe_anhang(name, beitragskanal=kanal)
        assert basis is None and "MB gross" in fehler, (name, kanal)
    assert "hoechstens 50 MB" in medien.pruefe_anhang("wb-0123abcd-video-f3.mp4", beitragskanal=True)[1]
    assert "hoechstens 15 MB" in medien.pruefe_anhang(WB_VIDEO)[1]


# Umgezogen aus test_werkbank_ui.py und test_werkbank_hf_ui.py (Werkbank im Selbstlauf, 10.12.2026: die
# Werkbank-Seite in Sales ist weg, ihre Tests mit ihr). Was davon das Modul `medien` prueft, bleibt hier.
WB_CLIP = "wb-0123abcd-s03-f1.mp4"


def test_werkbankdatei_ist_kein_medium():
    assert medien.verborgen(WB_CLIP) and medien.verborgen(WB_VIDEO)
    assert medien.verborgen("wb-0123abcd-s100-f12.mp4")
    for name in ("wb-0123abcd-s3-f1.mp4", "wb-0123abcd-s03-f1.mov", "wb-0123ABCD-s03-f1.mp4", "wb-0123abcd-x-f1.mp4"):
        assert not medien.werkbankdatei(name)
    assert medien.pruefe_anhang(WB_CLIP)[0] is None


def test_medien_werkbankname_verdaechtig():
    assert medien.werkbankname_verdaechtig(f" {WB_CLIP} ") and medien.werkbankname_verdaechtig(WB_CLIP.upper())
    assert medien.werkbankname_verdaechtig("%77b-0123abcd-s03-f1.mp4")
    assert not medien.werkbankname_verdaechtig("vid-0123abcd-herbst.mp4") and not medien.werkbankname_verdaechtig("")


def test_verborgen_auch_bei_grossschreibung():
    assert medien.verborgen("WB-0123ABCD-S03-F1.MP4") and medien.verborgen(WB_CLIP)


def test_uebergang_und_standbild_sind_kein_medium_und_kein_fertiges_video():
    start, ende, clip = "wb-0123abcd-s02-f0-z.jpg", "wb-0123abcd-s03-f1-a.jpg", "wb-0123abcd-h03-f1.mp4"
    for name in (clip, start, ende, "wb-0123abcd-h100-f12.mp4"):
        assert medien.verborgen(name) and medien.werkbank_hf_datei(name) and medien.werkbankname_verdaechtig(name)
        assert medien.pruefe_anhang(name)[0] is None
        assert not medien.werkbankdatei(name)          # der Bote nimmt sie nie als fertiges Video eines Auftrags
    assert medien.werkbankname_verdaechtig("WB-0123ABCD-H03-F1.MP4") and medien.werkbankname_verdaechtig(" " + start)
    for name in ("wb-0123abcd-h3-f1.mp4", "wb-0123abcd-s02-f0-m.jpg", "wb-0123abcd-s02-f0-z.png", "urlaub-z.jpg"):
        assert not medien.werkbank_hf_datei(name)
