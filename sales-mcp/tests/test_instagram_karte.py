"""Der Vorschlag aus Marketing (Bildtext und Hashtags) steht auf der Freigabe-Karte und ist dort vor der
Freigabe aenderbar (01.01.2027). Ohne Datenbank: server._q und die Medienpruefung sind Attrappen."""
import json
import os

import pytest

os.environ["SALES_DB_SCHEMA"] = "sales_test"
import kanaele  # noqa: E402
import server  # noqa: E402
import ui  # noqa: E402

ID = "0123abcd-1111-4111-8111-111111111111"
TEXT = "Brot selbst backen.\n\n#Brot #Sauerteig"


def _zeile(**kw):
    return {"id": ID, "lead_id": None, "channel": "instagram", "recipient": "eigenes-profil",
            "status": "pending", "body": TEXT, "subject": "Post: Brot", "media_ref": "vid-0123abcd-brot.mp4",
            "cc": None, "newsletter": None, **kw}


@pytest.fixture
def db(monkeypatch):
    import angebot_versand
    befehle, zeile = [], _zeile()

    def q(sql, params=()):
        befehle.append((sql, params))
        return [dict(zeile)]
    monkeypatch.setattr(server, "_q", q)
    monkeypatch.setattr(server, "_kanal_medien",
                        lambda info, roh: ([roh], [(roh, "video", 1000)], None))
    monkeypatch.setattr(angebot_versand, "zur_mail", lambda draft_id: None)
    return befehle, zeile


def _updates(befehle):
    return [b for b in befehle if b[0].startswith("update drafts")]


def test_karte_zeigt_vorschlag_im_textfeld_mit_grenzen():
    feld = ui._entwurf_bearbeiten_form(_zeile(), TEXT)
    assert f">{TEXT}</textarea>" in feld and 'maxlength="2200"' in feld
    assert 'action="/aktion/bearbeiten"' in feld
    assert f"2200 Zeichen und {kanaele.INSTAGRAM_HASHTAGS_MAX} Hashtags" in feld


def test_andere_kanaele_ohne_den_hinweis():
    feld = ui._entwurf_bearbeiten_form(_zeile(channel="youtube"), TEXT)
    assert "Vorschlag" not in feld and 'maxlength="4096"' in feld


def test_geaenderter_text_wird_gespeichert_und_nicht_freigegeben(db):
    befehle, _ = db
    antwort = json.loads(server.entwurf_bearbeiten(draft_id=ID, text="Neuer Text. #Brot"))
    assert "fehler" not in antwort
    (update,) = _updates(befehle)
    assert "Neuer Text. #Brot" in update[1]
    assert "approved" not in update[0].split(" where ")[0]


def test_mehr_als_fuenf_hashtags_werden_nicht_gespeichert(db):
    befehle, _ = db
    antwort = json.loads(server.entwurf_bearbeiten(draft_id=ID, text="#a1 #a2 #a3 #a4 #a5 #a6"))
    assert "höchstens 5" in antwort["fehler"] and _updates(befehle) == []


def test_nach_der_freigabe_nicht_mehr_aenderbar(db):
    befehle, zeile = db
    zeile["status"] = "approved"
    antwort = json.loads(server.entwurf_bearbeiten(draft_id=ID, text="Zu spät"))
    assert "fehler" in antwort and _updates(befehle) == []
