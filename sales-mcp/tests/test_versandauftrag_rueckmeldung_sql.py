"""db/versandauftrag-rueckmeldung.sql: der Trigger meldet nur, haelt den Versand nie auf. Ohne Datenbank.

Die Marketing-Funktion gibt es in keiner Test-DB; CI spielt die Datei nur auf sales_test ein (dort ist
der Trigger ein Leerlauf). Geprueft wird hier ihr Text gegen die Regeln, die sie halten muss.

WELCHE KAPUTTE FASSUNG FAENGT DAS?
-------------------------------------------------------------------------
Ein BEFORE-Trigger (ein Fehler beim Melden haette den Statuswechsel umgeworfen), ein Trigger auf jeden
Wechsel statt nur sent/rejected, eine Funktion ohne festen search_path, ein Aufruf ohne Pruefung, ob es
die Marketing-Funktion gibt, ein Fehler, der nicht abgefangen wird, oder Text/Empfaenger in der Meldung.
"""
import re
from pathlib import Path

WURZEL = Path(__file__).resolve().parents[2]
SQL = (WURZEL / "db" / "versandauftrag-rueckmeldung.sql").read_text(encoding="utf-8")
CODE = "\n".join(z for z in SQL.splitlines() if not z.lstrip().startswith("--"))


def _funktion() -> str:
    treffer = re.search(r"create or replace function :\"schema\"\.versandauftrag_rueckmelden\(\).*?\$\$(.*?)\$\$;",
                        CODE, re.S)
    assert treffer, "Funktion fehlt"
    return treffer.group(0)


def test_trigger_nach_dem_wechsel_und_nur_fuer_sent_und_rejected():
    treffer = re.search(r"create trigger versandauftrag_rueckmeldung(.*?);", CODE, re.S)
    assert treffer
    kopf = " ".join(treffer.group(1).split())
    assert kopf.startswith("after update of status on :\"schema\".drafts for each row")
    assert "when (new.status in ('sent', 'rejected') and old.status is distinct from new.status)" in kopf
    assert "drop trigger if exists versandauftrag_rueckmeldung on :\"schema\".drafts" in CODE


def test_funktion_mit_festem_suchpfad_und_ohne_einfluss_auf_die_zeile():
    f = _funktion()
    assert "security definer set search_path = pg_catalog, pg_temp" in f
    assert re.findall(r"return (\w+);", f) == ["null", "null"]
    assert not re.search(r"\bnew\.\w+\s*:=", f)                 # aendert den Entwurf nie


def test_ohne_marketing_funktion_nichts_und_jeder_fehler_nur_warnung():
    f = _funktion()
    assert "to_regprocedure('marketing.versandauftrag_versand(text, text)') is null" in f
    assert "exception when others then" in f
    warnung = re.search(r"raise warning '([^']*)', (\w+);", f)
    assert warnung and warnung.group(2) == "sqlstate"           # kein Inhalt im Log
    assert "raise exception" not in f


def test_gemeldet_wird_nur_id_und_status():
    aufrufe = re.findall(r"marketing\.\w+\([^)]*\)", _funktion())
    assert aufrufe == ["marketing.versandauftrag_versand(text, text)",
                       "marketing.versandauftrag_versand(new.id::text, new.status)"]
    for feld in ("body", "subject", "recipient", "empfaenger", "nachricht", "text"):
        assert f"new.{feld}" not in _funktion()


def test_niemand_ruft_die_funktion_direkt():
    assert "revoke all on function %I.versandauftrag_rueckmelden() from public" in CODE
    assert "grant" not in CODE.lower()
