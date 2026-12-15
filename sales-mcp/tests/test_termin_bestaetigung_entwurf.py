"""Vertragstests: ein neu gebuchter Kundentermin legt die Bestaetigung an den
Kunden automatisch als PENDING-Entwurf an (Plan 2026-12-15, Task 2).
Versendet wird nie etwas; ein fehlgeschlagener Entwurf kostet nie den Termin."""
import json
import os
from datetime import datetime, timedelta, timezone

import pytest

os.environ["SALES_DB_SCHEMA"] = "sales_test"
import server  # noqa: E402
import mail_dispatch  # noqa: E402  (nach `import server`, siehe test_termin_einladen)
import medien  # noqa: E402
import recherche  # noqa: E402


@pytest.fixture(autouse=True)
def leer(tmp_path, monkeypatch):
    monkeypatch.setattr(recherche, "REPORT_VERZEICHNIS", str(tmp_path))
    monkeypatch.setattr(medien, "ERZEUGT_VERZEICHNIS", str(tmp_path / "erzeugt"))
    for name in ("CALDAV_URL", "CALDAV_USER", "CALDAV_PASSWORT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(server, "belegungen", lambda tage_voraus=60: ([], []))
    monkeypatch.setattr(mail_dispatch, "EMAIL_ABSENDER", "buero@vibemind.space")
    with server.pool.connection() as conn:
        conn.execute("truncate sales_test.activities, sales_test.drafts, "
                     "sales_test.personas, sales_test.leads cascade")
    yield


def _tag(n=1):
    return (datetime.now(timezone.utc).date() + timedelta(days=n)).isoformat()


def _lead_mail(name="Ivan Kunde", email="ivan@vibemind.space"):
    return str(server._q(
        "insert into leads (name, email, phone, source, consent_status) "
        "values (%s, %s, '+491701234567', 'whatsapp', 'existing_customer') "
        "returning id", (name, email))[0]["id"])


def _lead_whatsapp(name="Wanda Handy"):
    return str(server._q(
        "insert into leads (name, phone, source, consent_status, enrichment) "
        "values (%s, '+491701234568', 'whatsapp', 'existing_customer', "
        "%s::jsonb) returning id",
        (name, json.dumps({"whatsapp_freigabe": {"freigegeben": True}})))[0]["id"])


def _lead_ohne_kanal(name="Kai Stumm"):
    return str(server._q(
        "insert into leads (name, source, consent_status) "
        "values (%s, 'whatsapp', 'existing_customer') returning id",
        (name,))[0]["id"])


def _status(lead):
    return [z["status"] for z in server._q(
        "select status from drafts where lead_id = %s", (lead,))]


def _einladungen(lead):
    """Nutzlasten der Aktivitaeten einladung_entworfen, aelteste zuerst."""
    return [z["payload"] for z in server._q(
        "select payload from activities where lead_id = %s and "
        "type = 'einladung_entworfen' order by created_at, "
        "(payload->>'folge')::int", (lead,))]


def test_mail_kontakt_bekommt_pending_einladung():
    lead = _lead_mail()
    a = json.loads(server.termin_bestaetigen(lead, _tag(3), "14:30", thema="Beratung"))
    assert a["kunden_entwurf"]["kanal"] == "email"
    assert a["kunden_entwurf"]["draft_id"]
    d = server._q("select status, subject, media_ref from drafts where lead_id = %s", (lead,))
    assert [z["status"] for z in d] == ["pending"]
    assert d[0]["subject"] == "Terminbestätigung: Beratung" and d[0]["media_ref"].endswith(".ics")
    assert "zur Freigabe" in a["hinweis"]
    assert "entwurf_erstellen" not in a["hinweis"]


def test_whatsapp_kontakt_bekommt_text():
    lead = _lead_whatsapp()
    a = json.loads(server.termin_bestaetigen(lead, _tag(3), "10:00"))
    assert a["kunden_entwurf"]["kanal"] == "whatsapp"
    d = server._q("select status, body from drafts where lead_id = %s", (lead,))
    assert [z["status"] for z in d] == ["pending"]
    body = d[0]["body"]
    assert body.startswith("Hallo Wanda,") and "Ihr Termin steht" in body
    # Vorgabe-Thema: echter Umlaut im Kundentext (Fix-Runde 1, Punkt 1).
    assert "(Erstgespräch)" in body and "Erstgespraech" not in body


def test_vorgabe_thema_mail_traegt_echten_umlaut():
    lead = _lead_mail()
    a = json.loads(server.termin_bestaetigen(lead, _tag(3), "14:30"))
    assert a["kunden_entwurf"]["kanal"] == "email"
    d = server._q("select subject, body from drafts where lead_id = %s", (lead,))
    assert d[0]["subject"] == "Terminbestätigung: Erstgespräch"
    assert "Erstgespraech" not in d[0]["subject"] + d[0]["body"]
    # Der gespeicherte Termin bleibt, wie er war.
    assert server._termin_zeile(lead, a["termin"]["uid"])["payload"]["thema"] == "Erstgespraech"


def test_ohne_kanal_termin_steht_mit_hinweis():
    lead = _lead_ohne_kanal()
    a = json.loads(server.termin_bestaetigen(lead, _tag(3), "10:00"))
    assert a["termin"]["uid"] and a["kunden_entwurf_hinweis"] == server.KEIN_KANAL_HINWEIS
    assert "kunden_entwurf" not in a
    assert _status(lead) == []


def test_bucht_keine_einwilligung():
    # wie tests/test_ui_kalender.py:367: Mail vorhanden, consent_status bleibt
    # beim DB-Standard 'unknown'.
    lead = str(server._q(
        "insert into leads (name, email, source) values "
        "('Uwe Unbekannt', 'uwe@example.org', 'whatsapp') returning id")[0]["id"])
    json.loads(server.termin_bestaetigen(lead, _tag(3), "11:00"))
    assert _status(lead) == ["pending"]
    assert server._q("select consent_status from leads where id = %s",
                     (lead,))[0]["consent_status"] == "unknown"
    assert not server._q("select 1 from activities where lead_id = %s "
                         "and type = 'werbe_einwilligung'", (lead,))


def test_gesperrter_kontakt_termin_steht_ohne_entwurf():      # Review Focus 1
    lead = _lead_mail()
    json.loads(server.kontakt_privat_setzen(lead))
    a = json.loads(server.termin_bestaetigen(lead, _tag(3), "11:00"))
    assert a["termin"]["uid"] and a["kunden_entwurf_hinweis"] and _status(lead) == []
    assert a["kunden_entwurf_hinweis"].startswith("Keine Bestätigung angelegt: ")
    assert server._termin_zeile(lead, a["termin"]["uid"]) is not None
    assert a["wiedervorlage"]["aktivitaets_id"]
    # Aufgeraeumt: keine verwaiste Einladungsdatei, die Termindatei bleibt.
    namen = os.listdir(medien.ERZEUGT_VERZEICHNIS)
    assert not any(n.startswith("einladung-") for n in namen)
    assert any(n.startswith("termin-") for n in namen)


def test_aenderung_nach_bestaetigung_schreibt_uid_fort():     # Review Focus 2
    lead = _lead_mail()
    t = json.loads(server.termin_bestaetigen(lead, _tag(3), "14:30"))["termin"]
    erste = _einladungen(lead)
    assert len(erste) == 1 and erste[0]["bestaetigung"] is True
    uid_kunde = erste[0]["uid"]
    r = server.kunde_benachrichtigen(lead, t, {**t, "uhrzeit": "16:00"})
    assert r.get("kanal") == "email" and r.get("draft_id"), r
    neu = _einladungen(lead)[-1]
    assert neu["uid"] == uid_kunde and neu["folge"] == 1


def test_aendern_und_verschieben_legen_keine_bestaetigung_an():  # Review Focus 3
    lead = _lead_mail()
    t = json.loads(server.termin_bestaetigen(lead, _tag(3), "14:30"))["termin"]
    r = json.loads(server.termin_aendern(lead, t["uid"], uhrzeit="15:00"))
    assert "fehler" not in r, r
    assert "kunden_entwurf" not in r and "kunden_entwurf_hinweis" not in r
    t2_uid = r["uid_neu"]
    v = json.loads(server.termin_verschieben(lead, t2_uid, _tag(4), "09:00"))
    assert "fehler" not in v, v
    assert "kunden_entwurf" not in v and "kunden_entwurf_hinweis" not in v
    assert _status(lead) == ["pending"]          # nur die erste Bestätigung


def test_ohne_absender_termin_steht_mit_hinweis(monkeypatch):  # Review Focus 4
    monkeypatch.setattr(mail_dispatch, "EMAIL_ABSENDER", "")
    lead = _lead_mail()
    a = json.loads(server.termin_bestaetigen(lead, _tag(3), "14:30"))
    assert a["termin"]["uid"] and "Absender" in a["kunden_entwurf_hinweis"]
    assert server._termin_zeile(lead, a["termin"]["uid"]) is not None
    assert _status(lead) == []
    assert not any(n.startswith("einladung-") for n in os.listdir(medien.ERZEUGT_VERZEICHNIS))


def test_datenbankfehler_im_entwurf_kostet_den_termin_nicht(monkeypatch):
    import psycopg

    def kaputt(lead_id, termin):
        raise psycopg.OperationalError("weg")
    monkeypatch.setattr(server, "kunde_bestaetigen", kaputt)
    lead = _lead_mail()
    a = json.loads(server.termin_bestaetigen(lead, _tag(3), "14:30"))
    assert a["termin"]["uid"]
    assert "Datenbank nicht erreichbar" in a["kunden_entwurf_hinweis"]
    assert server._termin_zeile(lead, a["termin"]["uid"]) is not None


def test_anderer_fehler_im_entwurf_kostet_den_termin_nicht(monkeypatch):
    def kaputt(*a, **kw):
        raise RuntimeError("unerwartet")
    monkeypatch.setattr(server, "_termin_einladen", kaputt)
    lead = _lead_mail()
    a = json.loads(server.termin_bestaetigen(lead, _tag(3), "14:30"))
    assert a["termin"]["uid"]
    assert a["kunden_entwurf_hinweis"] == (
        "Keine Bestätigung angelegt: interner Fehler (RuntimeError)")
    assert server._termin_zeile(lead, a["termin"]["uid"]) is not None
    assert a["wiedervorlage"]["aktivitaets_id"]
    assert _status(lead) == []


def test_angenommene_einladung_bekommt_keine_zweite():
    lead = _lead_mail()
    tag = _tag(3)
    e = json.loads(server._termin_einladen(lead, tag, "14:30", thema="Beratung"))
    assert e.get("draft_id"), e
    a = json.loads(server.termin_bestaetigen(lead, tag, "14:30", thema="Beratung"))
    assert a["termin"]["uid"]
    assert "kunden_entwurf" not in a
    assert "bereits eine Einladung" in a["kunden_entwurf_hinweis"]
    assert _status(lead) == ["pending"]          # nur die Einladung
    assert len(_einladungen(lead)) == 1
    assert server._termin_zeile(lead, a["termin"]["uid"]) is not None


def test_neubuchung_nach_absage_bekommt_neue_bestaetigung():
    lead = _lead_mail()
    tag = _tag(3)
    a1 = json.loads(server.termin_bestaetigen(lead, tag, "14:30", thema="Beratung"))
    assert a1["kunden_entwurf"]["kanal"] == "email"
    server.termin_absagen(lead, a1["termin"]["uid"], "test")
    a2 = json.loads(server.termin_bestaetigen(lead, tag, "14:30", thema="Beratung"))
    assert a2["kunden_entwurf"]["kanal"] == "email", a2
    assert "kunden_entwurf_hinweis" not in a2
    assert a2["kunden_entwurf"]["draft_id"] != a1["kunden_entwurf"]["draft_id"]
    d = server._q("select status, subject from drafts where lead_id = %s", (lead,))
    assert [z["status"] for z in d] == ["pending", "pending"]
    assert all(z["subject"] == "Terminbestätigung: Beratung" for z in d)
    assert [e.get("bestaetigung") for e in _einladungen(lead)] == [True, True]


def test_festhalten_ohne_kunde_entwurf_legt_nichts_an():
    lead = _lead_mail()
    a = json.loads(server._termin_festhalten(lead, _tag(3), "14:30", kunde_entwurf=False))
    assert a["termin"]["uid"]
    assert "kunden_entwurf" not in a and "kunden_entwurf_hinweis" not in a
    assert _status(lead) == []


def test_kunde_bestaetigen_ist_kein_werkzeug():
    assert server.kunde_bestaetigen not in server.WERKZEUGE
    assert server._termin_festhalten not in server.WERKZEUGE
