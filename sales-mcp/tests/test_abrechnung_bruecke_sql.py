"""Lesewege fuer die Abrechnung: db/abrechnung-bruecke.sql (Pipeline Teil B, Aufgabe 2, 07.12.2026).

Zwei SECURITY-DEFINER-Funktionen, die nur die Rolle `abrechnung_dienst` ausfuehren darf:
`lead_fuer_abrechnung(p_lead_id uuid)` und `mails_fuer_abrechnung(p_lead_id uuid, p_tage integer)`.
Ihre Signaturen sind ein Vertrag mit der Abrechnung (vibemind-os), darum stehen sie hier woertlich.

Zwei Teile:
  * Ohne Datenbank: Tests, die nur den Text des Skripts lesen. Sie laufen ueberall.
  * Mit Datenbank: NUR mit SALES_TEST_ABRECHNUNG_BRUECKE=1, die ausschliesslich
    .github/workflows/tests.yml setzt (dort ist das Skript auf sales_test eingespielt). Ohne
    die Variable werden diese Tests uebersprungen. Ist sie gesetzt und fehlt die Funktion, ist
    das ein Fehler, kein Ueberspringen. Die Tests legen eigene Zeilen in sales_test.leads und
    sales_test.post_mails an und loeschen danach nur diese.
"""
import json
import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg
import pytest

os.environ["SALES_DB_SCHEMA"] = "sales_test"

SCHALTER = "SALES_TEST_ABRECHNUNG_BRUECKE"
# Muss zur CI-Zeile passen: psql ... -v schema=sales_test -v besitzer=felix -f db/abrechnung-bruecke.sql
BESITZER = "felix"
SKRIPT = Path(__file__).resolve().parents[2] / "db" / "abrechnung-bruecke.sql"
LEAD = "sales_test.lead_fuer_abrechnung(uuid)"
MAILS = "sales_test.mails_fuer_abrechnung(uuid,integer)"
ROLLE_FEHLT = ("abrechnung-bruecke: Rolle abrechnung_dienst fehlt, zuerst die Abrechnung einspielen "
               "(db/001_abrechnung.sql).")
BESITZER_FEHLT = "abrechnung-bruecke: -v besitzer=<Post-Besitzer> fehlt."


def _skript() -> str:
    return SKRIPT.read_text(encoding="utf-8")


def _ohne_kommentare(text: str) -> str:
    return "\n".join(zeile for zeile in text.splitlines() if not zeile.lstrip().startswith("--"))


# --- Ohne Datenbank: der Text des Skripts ------------------------------------------------------------

def test_bricht_ohne_rolle_und_ohne_besitzer_ab_bevor_es_etwas_anlegt():
    text = _ohne_kommentare(_skript())
    erste_funktion = text.lower().index("create or replace function")
    assert ROLLE_FEHLT in text and BESITZER_FEHLT in text
    assert text.index(ROLLE_FEHLT) < erste_funktion
    assert text.index(BESITZER_FEHLT) < erste_funktion
    # Der Pruefblock steht in der Transaktion, also vor dem ersten Anlegen und nach begin.
    zeilen = [z.strip().lower() for z in text.splitlines()]
    assert zeilen.index("begin;") < min(i for i, z in enumerate(zeilen) if "create or replace function" in z)


def test_genau_zwei_funktionen_und_eine_transaktion():
    text = _ohne_kommentare(_skript()).lower()
    assert text.count("create or replace function") == 2
    assert re.findall(r"create or replace function %1\$i\.(\w+)\(", text) == [
        "lead_fuer_abrechnung", "mails_fuer_abrechnung"]
    zeilen = [z.strip() for z in text.splitlines()]
    assert zeilen.count("begin;") == 1 and zeilen.count("commit;") == 1
    assert zeilen.index("begin;") < zeilen.index("commit;")
    # Nach dem commit legt das Skript nichts mehr an.
    assert "create" not in "\n".join(zeilen[zeilen.index("commit;"):])


def test_security_definer_mit_festem_search_path():
    text = _ohne_kommentare(_skript()).lower()
    assert text.count("security definer") == 2
    assert text.count("language sql stable security definer") == 2
    assert text.count("set search_path = pg_catalog, pg_temp") == 2
    assert "security invoker" not in text


def _normal(text: str) -> str:
    return " ".join(text.split())


def test_lesbarkeit_wie_beim_sales_agenten():
    """Drift-Waechter: Aendert Sales seine Leseregel (post_struktur.AGENT_LESBAR_SQL), muss das
    Skript nachziehen. Verglichen wird mit vereinheitlichtem Leerraum."""
    import post_struktur
    assert _normal(post_struktur.AGENT_LESBAR_SQL) in _normal(_skript())


def test_absender_streng_wie_in_sales():
    """Drift-Waechter fuer den Adressvergleich: das Skript nutzt die strenge Regel
    post_erledigt.absender_streng_sql('m') woertlich, nie die lockere absender_sql."""
    import post_erledigt
    text = _normal(_ohne_kommentare(_skript()))
    assert _normal(post_erledigt.absender_streng_sql("m")) in text
    assert _normal(post_erledigt.absender_sql("m")) not in text


def test_eingaben_werden_vor_dem_anlegen_geprueft():
    text = _ohne_kommentare(_skript())
    erste_funktion = text.lower().index("create or replace function")
    for muster in ("b !~ '^[A-Za-z0-9._@+-]+$'", "s !~ '^[a-z_][a-z0-9_]*$'",
                   "b text := btrim(current_setting('bruecke.besitzer'))"):
        assert muster in text and text.index(muster) < erste_funktion
    # Auch der Block, der die Funktionen anlegt, nimmt den getrimmten Besitzer.
    assert text.count("b text := btrim(current_setting('bruecke.besitzer'))") == 2
    assert "current_setting('bruecke.besitzer')" not in text.replace(
        "btrim(current_setting('bruecke.besitzer'))", "")


def test_sales_code_ruft_die_abrechnung_funktionen_nie_auf():
    """sales_app darf die Funktionen nicht ausfuehren. Riefe sales-mcp oder sales-ui sie je auf,
    waere die echte Seite kaputt (permission denied), waehrend die CI als Eigentuemer gruen
    bliebe. Geprueft werden alle .py-Dateien direkt im Ordner sales-mcp/ (nicht rekursiv, also
    ohne tests/ und andere Unterordner): keine nennt lead_fuer_abrechnung oder
    mails_fuer_abrechnung."""
    wurzel = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    treffer = []
    for name in sorted(os.listdir(wurzel)):
        if name.endswith(".py"):
            with open(os.path.join(wurzel, name), encoding="utf-8") as datei:
                inhalt = datei.read()
                if "lead_fuer_abrechnung" in inhalt or "mails_fuer_abrechnung" in inhalt:
                    treffer.append(name)
    assert treffer == []


# --- Mit Datenbank ------------------------------------------------------------------------------------

@pytest.fixture(scope="module")
def q():
    if os.environ.get(SCHALTER) != "1":
        pytest.skip(f"nur in der CI: {SCHALTER}=1 setzt allein der Workflow")
    import server
    if server.SCHEMA != "sales_test":
        pytest.skip("nur gegen das Test-Schema sales_test")
    (r,) = server._q("select to_regprocedure(%s) is not null as lead, to_regprocedure(%s) is not null as mails",
                     (LEAD, MAILS))
    if not (r["lead"] and r["mails"]):
        pytest.fail(f"{SCHALTER}=1, aber db/abrechnung-bruecke.sql ist auf sales_test nicht eingespielt")
    return server._q


class Zeilen:
    """Legt Leads und Mails an und merkt sich ihre Kennungen, damit nur sie wieder weg kommen."""

    def __init__(self, q):
        self.q = q
        self.leads: list[str] = []
        self.mails: list[str] = []

    def lead(self, name="Kundin Probe", email=None, company=None, status="new", enrichment=None) -> str:
        (z,) = self.q("insert into sales_test.leads (name, email, company, status, enrichment) "
                      "values (%s, %s, %s, %s, %s::jsonb) returning id",
                      (name, email, company, status, json.dumps(enrichment or {})))
        self.leads.append(z["id"])
        return str(z["id"])

    def mail(self, von, betreff="Anfrage", stunden=1.0, datum=True, text="Guten Tag, kurze Frage.",
             besitzer=BESITZER, bereich="business", sensibel=False, richtung="eingang", status="eingeordnet",
             geprueft=True, enthaelt_anweisung=False, anweisung_entscheid=None, gesehen_stunden=None) -> str:
        jetzt = datetime.now(timezone.utc)
        wann = jetzt - timedelta(hours=stunden) if datum else None
        gesehen = jetzt - timedelta(hours=gesehen_stunden) if gesehen_stunden is not None else jetzt
        if richtung == "gesendet":
            status = "gesendet"       # Check post_mails_richtung_status
        (z,) = self.q(
            "insert into sales_test.post_mails (imap_uid, message_id, besitzer, von, betreff, datum, text, "
            "bereich, sensibel, richtung, status, geprueft_am, enthaelt_anweisung, anweisung_entscheid, "
            "gesehen_am) values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) returning id",
            (uuid.uuid4().int % 2_000_000_000, f"<{uuid.uuid4()}@kundin.test>", besitzer, von, betreff, wann,
             text, bereich, sensibel, richtung, status, jetzt if geprueft else None, enthaelt_anweisung,
             anweisung_entscheid, gesehen))
        self.mails.append(z["id"])
        return str(z["id"])


@pytest.fixture
def zeilen(q):
    z = Zeilen(q)
    yield z
    if z.mails:
        q("delete from sales_test.post_mails where id = any(%s)", (z.mails,))
    if z.leads:
        q("delete from sales_test.leads where id = any(%s)", (z.leads,))


def _darf(q, signatur: str) -> None:
    """Ausfuehren duerfen der Eigentuemer (CI) und abrechnung_dienst, nie sales_app. Laeuft die Suite
    als sales_app (VM), werden die Aufruf-Tests uebersprungen statt rot (Muster _fuer_marketing)."""
    (r,) = q("select has_function_privilege(current_user, %s, 'execute') as darf", (signatur,))
    if not r["darf"]:
        pytest.skip("Lesefunktion fuer die Abrechnung: Aufruf nur als Eigentuemer/abrechnung_dienst")


def _lead(q, lead_id) -> list[dict]:
    _darf(q, LEAD)
    return q("select * from sales_test.lead_fuer_abrechnung(%s::uuid)", (str(lead_id),))


def _mails(q, lead_id, tage) -> list[dict]:
    _darf(q, MAILS)
    return q("select * from sales_test.mails_fuer_abrechnung(%s::uuid, %s::integer)", (str(lead_id), tage))


def test_signaturen(q):
    erwartet = {
        LEAD: ("TABLE(name text, firma text, mail text, bereiche text[], stufe text)", "p_lead_id uuid"),
        MAILS: ("TABLE(betreff text, datum timestamp with time zone, anfang text)",
                "p_lead_id uuid, p_tage integer"),
    }
    for signatur, (ergebnis, argumente) in erwartet.items():
        (r,) = q("select pg_get_function_result(%s::regprocedure) as erg, "
                 "pg_get_function_identity_arguments(%s::regprocedure) as arg", (signatur, signatur))
        assert (r["erg"], r["arg"]) == (ergebnis, argumente)


def test_abgesichert(q):
    for signatur in (LEAD, MAILS):
        (p,) = q("select prosecdef, provolatile, proconfig, proacl is not null as hat_acl, "
                 "(select count(*) from aclexplode(proacl) a where a.grantee = 0) as public "
                 "from pg_proc where oid = %s::regprocedure", (signatur,))
        assert p["prosecdef"] is True and p["provolatile"] == "s"
        assert p["proconfig"] == ["search_path=pg_catalog, pg_temp"]
        # Ohne eigene ACL haette PUBLIC das Standardrecht EXECUTE.
        assert p["hat_acl"] is True and p["public"] == 0
        # Genau zwei Berechtigte: der Eigentuemer und abrechnung_dienst, sonst niemand.
        (g,) = q("select array_agg(distinct case when a.grantee = 0 then 'PUBLIC' "
                 "else a.grantee::regrole::text end) as rollen, p.proowner::regrole::text as eigentuemer "
                 "from pg_proc p, aclexplode(p.proacl) a where p.oid = %s::regprocedure "
                 "group by p.proowner", (signatur,))
        assert set(g["rollen"]) == {g["eigentuemer"], "abrechnung_dienst"}
        (r,) = q("select has_function_privilege('abrechnung_dienst', %s, 'EXECUTE') as dienst, "
                 "has_function_privilege('sales_app', %s, 'EXECUTE') as app", (signatur, signatur))
        assert r["dienst"] is True and r["app"] is False
    (r,) = q("select has_schema_privilege('abrechnung_dienst', 'sales_test', 'USAGE') as schema, "
             "has_table_privilege('abrechnung_dienst', 'sales_test.leads', 'SELECT') as leads, "
             "has_table_privilege('abrechnung_dienst', 'sales_test.post_mails', 'SELECT') as mails")
    assert (r["schema"], r["leads"], r["mails"]) == (True, False, False)


def test_lead_liefert_nur_die_fuenf_felder(q, zeilen):
    a = zeilen.lead(name="N" * 300, email="Kundin@Beispiel.test", company="Beispiel Werkstatt GmbH",
                    status="won", enrichment={"bereiche": ["it", 3, "bav"], "firma": {"name": "Nicht diese"}})
    (z,) = _lead(q, a)
    assert set(z) == {"name", "firma", "mail", "bereiche", "stufe"}
    assert z["name"] == "N" * 200 and z["firma"] == "Beispiel Werkstatt GmbH"
    assert z["mail"] == "Kundin@Beispiel.test" and z["bereiche"] == ["it", "bav"] and z["stufe"] == "won"

    # Ohne company: Firma aus enrichment.firma.name (getrimmt); ohne Mail: leerer Text.
    b = zeilen.lead(name="Erika Probe", company="  ", enrichment={"firma": {"name": " Probe Atelier "}})
    (z,) = _lead(q, b)
    assert (z["firma"], z["mail"], z["bereiche"], z["stufe"]) == ("Probe Atelier", "", [], "new")

    # enrichment.firma kein Objekt, bereiche kein Array: leere Werte statt Fehler.
    c = zeilen.lead(name="Ohne Firma", email="ohne@firma.test",
                    enrichment={"firma": "Text statt Objekt", "bereiche": "it"})
    (z,) = _lead(q, c)
    assert (z["firma"], z["bereiche"]) == ("", [])

    d = zeilen.lead(name="Lange Firma", company="F" * 250, email="x" * 400 + "@lang.test")
    (z,) = _lead(q, d)
    assert len(z["firma"]) == 200 and len(z["mail"]) == 320


def test_lead_unbekannt_und_loeschantrag_leer(q, zeilen):
    assert _lead(q, uuid.uuid4()) == []
    weg = zeilen.lead(name="Geloescht Bitte", email="weg@kundin.test",
                      enrichment={"_loeschantrag": {"am": "2026-12-01"}})
    assert _lead(q, weg) == []
    # Privat schliesst wie in Sales (server._privat): jedes Objekt, auch ein leeres, ausser privat = false.
    for vermerk in ({"privat": True, "am": "2026-12-01"}, {}):
        privat = zeilen.lead(name="Privat Probe", email="privat@kundin.test", enrichment={"_privat": vermerk})
        assert _lead(q, privat) == []
    entzogen = zeilen.lead(name="Nicht mehr privat", email="entzogen@kundin.test",
                           enrichment={"_privat": {"privat": False}})
    assert len(_lead(q, entzogen)) == 1


def test_archivierter_lead_liefert_weiter(q, zeilen):
    """Archiviert heisst in Sales nur: aus den Listen genommen (server.kontakt_archivieren). Ein
    spaeterer Kunde kann archiviert sein, die Abrechnung sieht ihn weiter."""
    adresse = "archiv@kundin.test"
    lead = zeilen.lead(name="Archiv Probe", email=adresse, status="won",
                       enrichment={"archiviert": {"archiviert": True, "at": "2026-12-01T10:00:00+00:00"}})
    zeilen.mail(adresse, betreff="aus dem archiv")
    assert [z["stufe"] for z in _lead(q, lead)] == ["won"]
    assert [m["betreff"] for m in _mails(q, lead, 30)] == ["aus dem archiv"]


def test_privat_regel_wie_in_sales(q):
    """Drift-Waechter: das Skript nutzt server._privat_sql('l.enrichment') sinngleich, in
    beiden Funktionen."""
    import server
    text = _normal(_ohne_kommentare(_skript()))
    assert text.count("and not " + _normal(server._privat_sql("l.enrichment"))) == 2


def test_mails_nur_eingang_business_nicht_sensibel_des_besitzers(q, zeilen):
    absender = "Erika Probe <erika@kundin.test>"
    lead = zeilen.lead(name="Erika Probe", email="Erika@Kundin.test")
    zeilen.mail(absender, betreff="passt")
    zeilen.mail(absender, betreff="sensibel", sensibel=True)
    zeilen.mail(absender, betreff="privat", bereich="privat")
    zeilen.mail(absender, betreff="fremder besitzer", besitzer="anderer-besitzer")
    zeilen.mail(absender, betreff="gesendet", richtung="gesendet")
    zeilen.mail("Jemand Anders <jemand@anders.test>", betreff="anderer absender")
    zeilen.mail(absender, betreff="zu alt", stunden=31 * 24)
    zeilen.mail(absender, betreff="geloescht", status="geloescht")
    mails = _mails(q, lead, 30)
    assert [m["betreff"] for m in mails] == ["passt"]
    assert set(mails[0]) == {"betreff", "datum", "anfang"}
    assert mails[0]["anfang"] == "Guten Tag, kurze Frage."


def test_mails_anfang_nur_wenn_lesbar(q, zeilen):
    adresse = "lesbar@kundin.test"
    lead = zeilen.lead(name="Lesbar Probe", email=adresse)
    zeilen.mail(adresse, betreff="lang", text="t" * 900)
    zeilen.mail(adresse, betreff="ungeprueft", geprueft=False)
    zeilen.mail(adresse, betreff="anweisung", enthaelt_anweisung=True)
    zeilen.mail(adresse, betreff="anweisung freigegeben", enthaelt_anweisung=True,
                anweisung_entscheid="freigegeben")
    zeilen.mail(adresse, betreff="anweisung gesperrt", enthaelt_anweisung=True, anweisung_entscheid="gesperrt")
    zeilen.mail(adresse, betreff="gesperrt ohne anweisung", anweisung_entscheid="gesperrt")
    zeilen.mail(adresse, betreff="pruefung ohne ergebnis", enthaelt_anweisung=None)
    zeilen.mail(adresse, betreff="B" * 400)
    anfang = {m["betreff"]: m["anfang"] for m in _mails(q, lead, 30)}
    assert len(anfang["lang"]) == 500
    assert anfang["ungeprueft"] is None and anfang["anweisung"] is None
    assert anfang["anweisung freigegeben"] == "Guten Tag, kurze Frage."
    assert anfang["anweisung gesperrt"] is None and anfang["gesperrt ohne anweisung"] is None
    assert anfang["pruefung ohne ergebnis"] is None
    assert "B" * 300 in anfang and "B" * 400 not in anfang


def test_mails_tage_gekappt_und_hoechstens_20(q, zeilen):
    viele = "viele@kundin.test"
    lead = zeilen.lead(name="Viele Mails", email=viele)
    for i in range(25):
        zeilen.mail(viele, betreff=f"Mail {i:02d}", stunden=i + 1)
    mails = _mails(q, lead, 30)
    assert [m["betreff"] for m in mails] == [f"Mail {i:02d}" for i in range(20)]
    assert [m["datum"] for m in mails] == sorted((m["datum"] for m in mails), reverse=True)

    fenster = "fenster@kundin.test"
    lead = zeilen.lead(name="Fenster Probe", email=fenster)
    for tage in (0.5, 1.5, 20, 40, 300, 400):
        zeilen.mail(fenster, betreff=f"vor {tage} Tagen", stunden=tage * 24)
    # Ohne Datum zaehlt gesehen_am.
    zeilen.mail(fenster, betreff="ohne datum", datum=False, gesehen_stunden=2 * 24)

    def betreffe(tage):
        return [m["betreff"] for m in _mails(q, lead, tage)]

    assert betreffe(0) == betreffe(1) == ["vor 0.5 Tagen"]
    assert betreffe(-5) == betreffe(1)
    assert betreffe(None) == betreffe(30) == ["vor 0.5 Tagen", "vor 1.5 Tagen", "ohne datum", "vor 20 Tagen"]
    assert betreffe(10000) == betreffe(365) == ["vor 0.5 Tagen", "vor 1.5 Tagen", "ohne datum", "vor 20 Tagen",
                                                "vor 40 Tagen", "vor 300 Tagen"]
    (ohne,) = [m for m in _mails(q, lead, None) if m["betreff"] == "ohne datum"]
    assert ohne["datum"] is not None


def test_mails_unklarer_absender_gehoert_zu_keinem_kontakt(q, zeilen):
    """Strenger Absender (post_erledigt.absender_streng_sql): wer die Lead-Adresse nur in den
    Anzeigenamen oder in eine Adressliste schreibt, wird ihr nicht zugeordnet."""
    adresse = "erika@kundin.test"
    lead = zeilen.lead(name="Erika Probe", email="Erika@Kundin.test")
    zeilen.mail("Erika Probe <erika@kundin.test>", betreff="echt")
    zeilen.mail("erika@kundin.test", betreff="blosse adresse")
    zeilen.mail("erika@kundin.test <taeter@boese.test>", betreff="adresse im anzeigenamen")
    zeilen.mail('"erika@kundin.test" <taeter@boese.test>', betreff="zitierter anzeigename")
    zeilen.mail("Erika <erika@kundin.test>, Taeter <taeter@boese.test>", betreff="zwei adressen")
    zeilen.mail("Taeter <taeter@boese.test>, Erika <erika@kundin.test>", betreff="zwei adressen umgekehrt")
    zeilen.mail("Taeter <erika@kundin.test> <taeter@boese.test>", betreff="zwei klammern")
    zeilen.mail("Gruppe: erika@kundin.test;", betreff="gruppe")
    zeilen.mail("Erika (erika@kundin.test) <taeter@boese.test>", betreff="kommentar")
    zeilen.mail(f"{adresse} taeter@boese.test", betreff="leerzeichenliste")
    assert sorted(m["betreff"] for m in _mails(q, lead, 30)) == ["blosse adresse", "echt"]


def test_mails_bei_loeschantrag_leer(q, zeilen):
    adresse = "loeschen@kundin.test"
    lead = zeilen.lead(name="Loeschen Bitte", email=adresse, enrichment={"_loeschantrag": {"am": "2026-12-01"}})
    zeilen.mail(adresse, betreff="haette gepasst")
    assert _mails(q, lead, 30) == []


def test_mails_bei_privatem_lead_leer(q, zeilen):
    adresse = "privatmail@kundin.test"
    lead = zeilen.lead(name="Privat Mail", email=adresse, enrichment={"_privat": {"privat": True}})
    zeilen.mail(adresse, betreff="haette gepasst")
    assert _mails(q, lead, 30) == []


def _bloecke() -> list[str]:
    """Die do-Bloecke des Skripts: [Pruefungen vor dem Anlegen, Funktionen und Rechte]."""
    bloecke = re.findall(r"^do \$\$\r?\n.*?^end \$\$;", _skript(), re.S | re.M)
    assert len(bloecke) == 2 and "create or replace function" in bloecke[1]
    return bloecke


def _pruefblock() -> str:
    """Der erste do-Block des Skripts: die Pruefungen vor dem Anlegen."""
    block = _bloecke()[0]
    assert "raise exception" in block and "create or replace function" not in block
    return block


def _pruefen(schema: str, besitzer: str):
    """Fuehrt den Pruefblock mit diesen Eingaben aus (lokale Einstellungen, Transaktion wird
    zurueckgerollt). Gibt die Fehlermeldung zurueck oder None."""
    import server
    with server.pool.connection() as conn:
        try:
            with conn.transaction(force_rollback=True):
                conn.execute("select set_config('bruecke.schema', %s, true), "
                             "set_config('bruecke.besitzer', %s, true)", (schema, besitzer))
                conn.execute(_pruefblock())
        except psycopg.errors.RaiseException as fehler:
            return fehler.diag.message_primary
    return None


def test_pruefblock_lehnt_unsaubere_eingaben_ab(q):
    assert _pruefen("sales_test", BESITZER) is None
    assert _pruefen("sales_test", f"  {BESITZER}  ") is None          # Rand wird abgeschnitten
    assert _pruefen("sales_test", "   ") == BESITZER_FEHLT
    besitzer_falsch = ("abrechnung-bruecke: -v besitzer= enthaelt unzulaessige Zeichen "
                       "(erlaubt: A-Z a-z 0-9 . _ @ + -).")
    for besitzer in ("felix' or ''='", "fe lix", "felix;", "fälix", "fe\nlix", "felix\n"):
        assert _pruefen("sales_test", besitzer) == besitzer_falsch
    schema_falsch = ("abrechnung-bruecke: -v schema= ist kein zulaessiger Schemaname "
                     "(erlaubt: a-z 0-9 _, nicht mit einer Ziffer vorn).")
    for schema in ("Sales_test", "sales_test; drop", 'sales"test', "1sales", "sales-test", ""):
        assert _pruefen(schema, BESITZER) == schema_falsch
    assert _pruefen("sales_gibtsnicht", BESITZER) == (
        "abrechnung-bruecke: sales_gibtsnicht.leads fehlt, zuerst db/provision.sql einspielen.")


def test_fremdes_recht_aus_default_privileges_bricht_ab(q):
    """Ein `alter default privileges ... grant execute on functions` fuer eine andere Rolle
    ueberlebte das revoke der bekannten Rollen. Das Skript bricht dann ab und nennt die Rolle.
    Alles (Rolle, Schema, Default-Privileg) entsteht in EINER Transaktion, die zurueckgerollt
    wird: nichts davon bleibt fuer andere Tests liegen."""
    import server
    (r,) = q("select (select rolsuper or rolcreaterole from pg_roles where rolname = current_user) "
             "and has_database_privilege(current_database(), 'CREATE') as darf")
    if not r["darf"]:
        pytest.skip("braucht Rechte fuer create role/create schema (CI als Eigentuemer, nicht sales_app)")
    rolle, schema = "abr_test_fremd", "abr_test_fremd_schema"
    pruefen, anlegen = _bloecke()
    meldung = None
    with server.pool.connection() as conn:
        try:
            with conn.transaction(force_rollback=True):
                conn.execute(f"create role {rolle} nologin")
                conn.execute(f"create schema {schema}")
                conn.execute(f"create table {schema}.leads (like sales_test.leads including defaults)")
                conn.execute(f"create table {schema}.post_mails (like sales_test.post_mails including defaults)")
                conn.execute(f"alter default privileges in schema {schema} grant execute on functions to {rolle}")
                conn.execute("select set_config('bruecke.schema', %s, true), "
                             "set_config('bruecke.besitzer', %s, true)", (schema, BESITZER))
                conn.execute(pruefen)
                conn.execute(anlegen)
        except psycopg.errors.RaiseException as fehler:
            meldung = fehler.diag.message_primary
    assert meldung == (f"abrechnung-bruecke: {schema}.lead_fuer_abrechnung(uuid) hat ein unerwartetes Recht "
                       f"fuer die Rolle {rolle} (Default-Privileges?), nichts eingespielt.")
    (z,) = q("select to_regrole(%s) is null as rolle_weg, to_regnamespace(%s) is null as schema_weg, "
             "not exists (select 1 from pg_default_acl d join pg_namespace n on n.oid = d.defaclnamespace "
             "where n.nspname = %s) as default_weg", (rolle, schema, schema))
    assert (z["rolle_weg"], z["schema_weg"], z["default_weg"]) == (True, True, True)


def test_mails_bei_leerer_lead_mail_leer(q, zeilen):
    # Ein leerer Absender traefe sonst eine leere Lead-Mail.
    for email in (None, "", "  "):
        lead = zeilen.lead(name="Ohne Mail", email=email)
        zeilen.mail("", betreff="leerer absender")
        zeilen.mail("<>", betreff="leere klammern")
        assert _mails(q, lead, 30) == []


def test_als_abrechnung_dienst_aufrufbar_aber_keine_tabellen(q, zeilen):
    import server
    (r,) = q("select pg_has_role(current_user, 'abrechnung_dienst', 'MEMBER') as darf")
    if not r["darf"]:
        pytest.skip("current_user darf die Rolle abrechnung_dienst nicht annehmen (Suite als sales_app)")
    adresse = "dienst@kundin.test"
    lead = zeilen.lead(name="Dienst Probe", email=adresse, status="won")
    zeilen.mail(adresse, betreff="fuer den dienst")
    with server.pool.connection() as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with conn.transaction():
                conn.execute("set local role abrechnung_dienst")
                kontakt = conn.execute("select * from sales_test.lead_fuer_abrechnung(%s::uuid)",
                                       (lead,)).fetchall()
                mails = conn.execute("select * from sales_test.mails_fuer_abrechnung(%s::uuid, 30)",
                                     (lead,)).fetchall()
                conn.execute("select 1 from sales_test.leads")
    assert [z["stufe"] for z in kontakt] == ["won"]
    assert [m["betreff"] for m in mails] == ["fuer den dienst"]
