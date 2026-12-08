"""Tabelle angebot_mails: db/angebot-versand.sql (Pipeline Teil E, Aufgabe 4, 08.12.2026).

Die Tabelle ordnet einem E-Mail-Entwurf das Angebot zu, fuer das er entstand (Entscheidung 5 im
Plan). sales-mail prueft vor dem Versand dagegen, dass das Angebots-PDF zu genau diesem Entwurf
gehoert. Fuer sales_app ist sie nur `select, insert`: eine einmal geschriebene Zuordnung kann
die Anwendung weder umbiegen noch loeschen.

Die CI spielt das Skript zweimal auf sales_test ein (Wiederholbarkeit). Die Datenbank-Tests
laufen gegen dieses Schema; sie legen eigene Zeilen an, `truncate ... cascade` raeumt auf.
Beispielwerte nur: probe@example.org, AN-2026-0001.
"""
import os
import re
import uuid
from pathlib import Path

import psycopg
import pytest

os.environ["SALES_DB_SCHEMA"] = "sales_test"
import server  # noqa: E402

WURZEL = Path(__file__).resolve().parents[2]
SKRIPT = WURZEL / "db" / "angebot-versand.sql"
WORKFLOW = WURZEL / ".github" / "workflows" / "tests.yml"
ANGEBOT_ID = "0123456789abcdef0123456789abcdef"


# --- Ohne Datenbank ----------------------------------------------------------------------------

def test_skript_ist_nicht_eingespielt_markiert_und_wiederholbar():
    text = SKRIPT.read_text(encoding="utf-8")
    assert "NICHT EINGESPIELT, einspielen darf der Betreiber nach eigenem Ja" in text
    assert "create table if not exists" in text
    ohne_kommentar = re.sub(r"--[^\n]*", "", text).lower()
    assert not re.search(r"\bgrant\b[^;]*\b(update|delete|all)\b", ohne_kommentar)
    assert "revoke all on %i.angebot_mails from sales_app" in ohne_kommentar


def test_skript_laeuft_in_einer_transaktion():
    """Ein Abbruch (etwa im Rechte-Block) laesst nichts Halbes stehen: Tabelle ohne Rechte gaebe es nicht."""
    zeilen = [z.strip() for z in re.sub(r"--[^\n]*", "", SKRIPT.read_text(encoding="utf-8")).splitlines()
              if z.strip()]
    anfang, ende = zeilen.index("begin;"), zeilen.index("commit;")
    assert zeilen[-1] == "commit;"
    rumpf = "\n".join(zeilen[anfang:ende])
    for teil in ("create table if not exists", "create index if not exists", "revoke all", "grant %s"):
        assert teil in rumpf, teil


def test_fremdschluessel_regeln_im_text():
    text = SKRIPT.read_text(encoding="utf-8")
    assert re.search(r"lead_id uuid not null references :\"schema\"\.leads\(id\) on delete cascade,", text)
    assert re.search(r"draft_id uuid primary key references :\"schema\"\.drafts\(id\),", text)


def test_ci_spielt_skript_zweimal_ein():
    text = WORKFLOW.read_text(encoding="utf-8")
    schleife = re.search(
        r"for lauf in 1 2; do\s+psql [^\n]*\\\s*\n\s*-v schema=sales_test -f db/angebot-versand\.sql\s*\n\s*done",
        text)
    assert schleife, "tests.yml spielt db/angebot-versand.sql nicht zweimal auf sales_test ein"
    # nach der Abrechnungs-Bruecke (Teil B), die ihrerseits nach video-uebergabe.sql steht
    assert text.index("db/video-uebergabe.sql") < text.rindex("db/abrechnung-bruecke.sql") < schleife.start()


# --- Mit Datenbank -----------------------------------------------------------------------------

@pytest.fixture(autouse=False)
def leer():
    assert server.SCHEMA == "sales_test"
    with server.pool.connection() as conn:
        conn.execute("truncate sales_test.activities, sales_test.drafts, sales_test.leads cascade")
    yield


def _lead():
    return str(server._q("insert into sales_test.leads (name, email) values ('Kundin Probe', "
                         "'probe@example.org') returning id")[0]["id"])


def _draft(lead_id):
    return str(server._q(
        "insert into sales_test.drafts (lead_id, channel, recipient, subject, body, status) "
        "values (%s, 'email', 'probe@example.org', 'Angebot AN-2026-0001', 'Guten Tag,', 'pending') "
        "returning id", (lead_id,))[0]["id"])


def _eintragen(draft_id, lead_id, angebot_id=ANGEBOT_ID, nummer="AN-2026-0001",
               datei="Angebot-AN-2026-0001.pdf"):
    server._q("insert into sales_test.angebot_mails (draft_id, lead_id, angebot_id, angebotsnummer, datei) "
              "values (%s, %s, %s, %s, %s) returning draft_id",
              (draft_id, lead_id, angebot_id, nummer, datei))


def test_tabelle_hat_die_spalten(leer):
    spalten = server._q(
        "select column_name, data_type, is_nullable, column_default from information_schema.columns "
        "where table_schema = 'sales_test' and table_name = 'angebot_mails' order by ordinal_position")
    assert [(s["column_name"], s["data_type"], s["is_nullable"]) for s in spalten] == [
        ("draft_id", "uuid", "NO"),
        ("lead_id", "uuid", "NO"),
        ("angebot_id", "text", "NO"),
        ("angebotsnummer", "text", "NO"),
        ("datei", "text", "NO"),
        ("erstellt_am", "timestamp with time zone", "NO"),
    ]
    assert spalten[-1]["column_default"] == "now()"
    (pk,) = server._q(
        "select a.attname from pg_index i join pg_attribute a on a.attrelid = i.indrelid "
        "and a.attnum = any(i.indkey) where i.indrelid = 'sales_test.angebot_mails'::regclass "
        "and i.indisprimary")
    assert pk["attname"] == "draft_id"
    indizes = {z["d"] for z in server._q(
        "select pg_get_indexdef(indexrelid) as d from pg_index "
        "where indrelid = 'sales_test.angebot_mails'::regclass and not indisprimary")}
    assert any(d.endswith("(lead_id, angebotsnummer)") for d in indizes), indizes
    assert any(d.endswith("(angebot_id)") for d in indizes), indizes


def test_gueltige_zeile_geht(leer):
    lead = _lead()
    draft = _draft(lead)
    _eintragen(draft, lead)
    _eintragen(_draft(lead), lead, nummer="AN-2026-123456789", datei="Angebot-AN-2026-123456789-12.pdf")
    assert len(server._q("select draft_id from sales_test.angebot_mails")) == 2


@pytest.mark.parametrize("feld, wert", [
    ("angebot_id", "0123456789ABCDEF0123456789ABCDEF"),
    ("angebot_id", "0123456789abcdef"),
    ("angebot_id", str(uuid.uuid4())),
    ("nummer", "AN-26-0001"),
    ("nummer", "AN-2026-001"),
    ("nummer", "an-2026-0001"),
    ("nummer", "AN-2026-0001 "),
    ("datei", "Angebot-AN-2026-0001.PDF"),
    ("datei", "../Angebot-AN-2026-0001.pdf"),
    ("datei", "Angebot-AN-2026-0001-1234.pdf"),
    ("datei", "angebot.pdf"),
])
def test_ungueltige_werte_scheitern_am_check(leer, feld, wert):
    lead = _lead()
    draft = _draft(lead)
    with pytest.raises(psycopg.errors.CheckViolation):
        _eintragen(draft, lead, **{feld: wert})


def test_unbekannter_entwurf_scheitert_am_fk(leer):
    lead = _lead()
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        _eintragen(str(uuid.uuid4()), lead)


def test_unbekannter_kontakt_scheitert_am_fk(leer):
    lead = _lead()
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        _eintragen(_draft(lead), str(uuid.uuid4()))


def test_loeschen_des_kontakts_entfernt_die_zuordnung_und_laesst_den_entwurf(leer):
    """DSGVO-Loeschantrag Schritt 2 (docs/06_DSGVO.md): `delete from leads` muss durchgehen."""
    (r,) = server._q("select has_table_privilege(current_user, 'sales_test.leads', 'DELETE') as darf")
    if not r["darf"]:
        pytest.skip("Loeschen eines Kontakts nur als Eigentuemer (CI), nicht als sales_app")
    lead = _lead()
    draft = _draft(lead)
    _eintragen(draft, lead)
    server._q("delete from sales_test.leads where id = %s returning id", (lead,))
    assert server._q("select draft_id from sales_test.angebot_mails") == []
    (entwurf,) = server._q("select id, lead_id from sales_test.drafts where id = %s", (draft,))
    assert entwurf["lead_id"] is None                       # drafts.lead_id: on delete set null


def test_rechte_von_sales_app():
    (r,) = server._q(
        "select has_table_privilege('sales_app', 'sales_test.angebot_mails', 'UPDATE') as u, "
        "has_table_privilege('sales_app', 'sales_test.angebot_mails', 'DELETE') as d, "
        "has_table_privilege('sales_app', 'sales_test.angebot_mails', 'INSERT') as i, "
        "has_table_privilege('sales_app', 'sales_test.angebot_mails', 'SELECT') as s, "
        "has_table_privilege('sales_app', 'sales_test.angebot_mails', 'TRUNCATE') as t")
    assert (r["u"], r["d"], r["i"], r["s"], r["t"]) == (False, False, True, True, True)


def test_truncate_drafts_cascade_leert_angebot_mails(leer):
    lead = _lead()
    _eintragen(_draft(lead), lead)
    with server.pool.connection() as conn:
        conn.execute("truncate sales_test.drafts cascade")
    assert server._q("select draft_id from sales_test.angebot_mails") == []
