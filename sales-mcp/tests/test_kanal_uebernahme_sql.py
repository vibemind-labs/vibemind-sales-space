"""Uebernahme-Takt gegen ECHTES SQL: der Filter `lead_fluss.beitragsauftraege_offen` und die gemeinsame Anlege-
Anweisung `server._beitrag_einfuegen` (Runde 2/C). Die Tests in test_kanal_uebernahme.py pruefen dort nur Teilstuecke
des SQL-Textes; sie blieben auch mit falschem SQL gruen.

NUR IN DER CI lauffaehig und nur mit SALES_TEST_AUFTRAG_STANDIN=1, das ausschliesslich .github/workflows/tests.yml
setzt - dieselbe Regel wie test_video_uebergabe_sql.py: ohne sie wird das ganze Modul uebersprungen und nichts
angelegt. Die Versandauftraege von Marketing gibt es in keiner Test-DB, darum legt dieses Modul ein Test-Schema
`marketing` aus tests/marketing_versand_standin.sql an (gleiche Namen und Signaturen wie Marketing-Migration 043) und
wirft es am Ende weg.

Schutz, alles zusammen: (1) die Umgebungsvariable, (2) das Test-Schema `sales_test`, (3) das Schema `marketing`
existiert entweder nicht oder traegt die Marke dieses Ersatzes. Existiert ein anderes `marketing` (ein echtes),
wird ALLES uebersprungen und nichts angefasst. Entwuerfe und Kontakt dieses Moduls werden nach jedem Test entfernt,
andere Zeilen in sales_test bleiben unberuehrt.
"""
import os
from pathlib import Path

import psycopg
import pytest

os.environ["SALES_DB_SCHEMA"] = "sales_test"

import lead_fluss  # noqa: E402
import server  # noqa: E402

SCHALTER = "SALES_TEST_AUFTRAG_STANDIN"
MARKE = "TEST-STANDIN fuer kanal_uebernahme (kein echtes Marketing)"
SQL = Path(__file__).with_name("marketing_versand_standin.sql")
FIRMA = "firma-a"


@pytest.fixture(scope="module", autouse=True)
def standin():
    if os.environ.get(SCHALTER) != "1":
        pytest.skip(f"nur in der CI: {SCHALTER}=1 setzt allein der Workflow")
    if server.SCHEMA != "sales_test":
        pytest.skip("nur gegen das Test-Schema sales_test")
    vorhanden = server._q("select obj_description(oid, 'pg_namespace') as c from pg_namespace "
                          "where nspname = 'marketing'")
    if vorhanden and vorhanden[0]["c"] != MARKE:
        pytest.skip("Schema `marketing` gehoert einem echten Marketing - nichts angefasst")
    try:
        with server.pool.connection() as conn:
            conn.execute("drop schema if exists marketing cascade")   # nur der eigene Ersatz kann hier stehen
            conn.execute(SQL.read_text(encoding="utf-8"))
        yield
    finally:                                                         # auch nach einem Fehler beim Anlegen oder Testen
        with server.pool.connection() as conn:
            conn.execute("drop schema if exists marketing cascade")


@pytest.fixture
def kontakt():
    """Ein eigener Sammelkontakt; danach nur die eigenen Entwuerfe und der Kontakt weg."""
    with server.pool.connection() as conn:
        conn.execute("truncate marketing.versandauftraege")
    lead = server._q("insert into leads (name, phone, source) values "
                     "('Sammel Beitraege', '+491700000099', 'whatsapp') returning id")[0]["id"]
    try:
        yield lead
    finally:
        server._q("delete from drafts where lead_id = %s returning id", (lead,))
        server._q("delete from leads where id = %s returning id", (lead,))


def anlegen(kanal="bluesky_post", quelle=f"verteiler:{FIRMA}:art:1", empfaenger=""):
    return str(server._q(
        "insert into marketing.versandauftraege (kanal, empfaenger, nachricht, quelle) "
        "values (%s, %s, 'Beitragstext', %s) returning id", (kanal, empfaenger, quelle))[0]["id"])


def auftrag(aid):
    return server._q("select status, draft_id, grund from marketing.versandauftraege where id = %s", (aid,))[0]


def entwuerfe(lead):
    return server._q("select id, status, channel, recipient from drafts where lead_id = %s", (lead,))


def offen_fuer(firma):
    return {a["id"] for a in lead_fluss.beitragsauftraege_offen(server._q, firma)}


# --- (1) Filter beitragsauftraege_offen ---------------------------------------------------------------------------

def test_filter_nimmt_nur_die_eigene_firma_genau(kontakt):
    eigen = {anlegen(quelle=f"verteiler:{FIRMA}:art:1"),
             anlegen(quelle=f"marketing-oberflaeche:{FIRMA}:reel:2"),
             anlegen(empfaenger="eigenes-profil"),
             anlegen(empfaenger=" Eigenes-Profil ")}
    fremd = {anlegen(quelle="verteiler:firma-b:art:1"),
             anlegen(quelle=f"verteiler:{FIRMA}2:art:1"),           # gleicher Anfang
             anlegen(quelle="verteiler:FIRMA-A:art:1"),             # andere Schreibweise
             anlegen(quelle="verteiler:firma%:art:1"),              # LIKE-Zeichen
             anlegen(quelle="verteiler:firma_a:art:1"),
             anlegen(quelle="verteiler:%:art:1"),
             anlegen(quelle=f"verteiler:{FIRMA}::1"),               # dritter Teil leer
             anlegen(quelle=f"verteiler:{FIRMA}:art:"),             # vierter Teil leer
             anlegen(quelle=f"verteiler:{FIRMA}:art"),              # vierter Teil fehlt
             anlegen(quelle=f"andere:{FIRMA}:art:1"),
             anlegen(quelle=""),
             anlegen(empfaenger="person@example.org"),
             anlegen(kanal="email"),
             anlegen(kanal="linkedin_nachricht")}
    gesehen = offen_fuer(FIRMA)
    assert gesehen == eigen
    assert not gesehen & fremd


@pytest.mark.parametrize("firma", ["%", "_", "firma-%", "firma_a", "FIRMA-A", "firma-a_", "firma-", ""])
def test_filter_wertet_die_firma_nie_als_muster(kontakt, firma):
    anlegen(quelle=f"verteiler:{FIRMA}:art:1")
    anlegen(quelle=f"verteiler:{FIRMA}2:art:1")
    assert offen_fuer(firma) == set()


def test_filter_sieht_nur_offene_und_alle_beitragskanaele(kontakt):
    kanaele = sorted(lead_fluss.POST_KANAL)
    ids = {anlegen(kanal=k) for k in kanaele}
    erledigt = anlegen()
    assert lead_fluss.versandauftrag_erledigen(server._q, erledigt, "abgelehnt", "", "Testgrund")
    assert offen_fuer(FIRMA) == ids


# --- (2) Gemeinsame Anlege-Anweisung _beitrag_einfuegen -----------------------------------------------------------

def einfuegen(aid, lead, kanal="bluesky"):
    with server._mit_buchung(aid):
        return server._beitrag_einfuegen(lead, kanal, "Herbstthema", "Beitragstext", None, "Herbstthema")


def test_buchung_wahr_ergibt_genau_einen_wartenden_entwurf(kontakt):
    aid = anlegen()
    (zeile,) = einfuegen(aid, kontakt)
    assert zeile["status"] == "pending"
    (entwurf,) = entwuerfe(kontakt)
    assert str(entwurf["id"]) == str(zeile["id"]) and entwurf["status"] == "pending"
    assert entwurf["recipient"] == "eigenes-profil" and entwurf["channel"] == "bluesky"
    a = auftrag(aid)
    assert a["status"] == "angenommen" and a["draft_id"] == str(zeile["id"])


def test_zweiter_aufruf_legt_keinen_entwurf_an(kontakt):
    aid = anlegen()
    (erster,) = einfuegen(aid, kontakt)
    assert einfuegen(aid, kontakt) == []
    assert len(entwuerfe(kontakt)) == 1
    assert auftrag(aid)["draft_id"] == str(erster["id"])


def test_schon_abgelehnter_auftrag_ergibt_keinen_entwurf(kontakt):
    aid = anlegen()
    assert lead_fluss.versandauftrag_erledigen(server._q, aid, "abgelehnt", "", "Testgrund")
    assert einfuegen(aid, kontakt) == []
    assert entwuerfe(kontakt) == [] and auftrag(aid)["status"] == "abgelehnt"


@pytest.mark.parametrize("fall", ["kanal", "kontakt"])
def test_scheitert_das_einfuegen_bleibt_der_auftrag_offen(kontakt, fall):
    aid = anlegen()
    kanal, lead = ("tiktok", kontakt) if fall == "kanal" else ("bluesky", "00000000-0000-0000-0000-0000000000ff")
    with pytest.raises(psycopg.errors.IntegrityError):              # CheckViolation bzw. ForeignKeyViolation
        einfuegen(aid, lead, kanal)
    a = auftrag(aid)
    assert a["status"] == "offen" and a["draft_id"] is None
    assert entwuerfe(kontakt) == []
    (zeile,) = einfuegen(aid, kontakt)                                # danach geht es mit gueltigen Werten
    assert auftrag(aid)["status"] == "angenommen" and auftrag(aid)["draft_id"] == str(zeile["id"])


def test_ohne_buchung_ein_schlichtes_insert(kontakt):
    aid = anlegen()
    (zeile,) = server._beitrag_einfuegen(kontakt, "bluesky", "Herbstthema", "Beitragstext", None, "Herbstthema")
    assert zeile["status"] == "pending" and auftrag(aid)["status"] == "offen"
