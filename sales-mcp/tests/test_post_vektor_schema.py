"""Vektor-Tabelle und Ausloeser (Post-Assistent Stufe 2, Task 1)."""
import os

import pytest

os.environ["SALES_DB_SCHEMA"] = "sales_test"
import server  # noqa: E402

KONTO = "k-s2-t1-vektor"
VEKTOR = "[" + ",".join(["0.1"] * 1024) + "]"


@pytest.fixture(scope="session", autouse=True)
def schema_wache():
    assert server.SCHEMA == "sales_test"


def _aufraeumen():
    with server.pool.connection() as conn:
        conn.execute("delete from sales_test.post_mails where konto_id in "
                     "(select id from sales_test.post_konten where kennung=%s)",
                     (KONTO,))
        conn.execute("delete from sales_test.post_konten where kennung=%s",
                     (KONTO,))


@pytest.fixture
def mail():
    _aufraeumen()
    kid = server._q(
        "insert into post_konten (besitzer, kennung, anbieter, adresse, "
        "quelle) values ('s2_anna', %s, 'gmx', 'a@b.de', 'ui') returning id",
        (KONTO,))[0]["id"]
    mid = server._q(
        "insert into post_mails (konto_id, imap_uid, message_id, besitzer, "
        "von, an, betreff, text, auszug) values (%s, 1, 's2-t1-1', 's2_anna', "
        "'x@y.de', 'a@b.de', 'B', 'T', 'T') returning id", (kid,))[0]["id"]
    for teil in (0, 1):
        server._q("insert into post_vektoren (mail_id, teil, vektor, modell) "
                  "values (%s, %s, %s::public.vector, 'm')", (mid, teil, VEKTOR))
    server._q("update post_mails set vektor_am = now() where id=%s", (mid,))
    yield mid
    _aufraeumen()


def _stand(mid):
    n = server._q("select count(*) as n from post_vektoren where mail_id=%s",
                  (mid,))[0]["n"]
    va = server._q("select vektor_am from post_mails where id=%s",
                   (mid,))[0]["vektor_am"]
    return n, va


def test_tabelle_und_index_da():
    rows = server._q("select column_name, is_nullable, column_default from "
                     "information_schema.columns where table_schema="
                     "'sales_test' and table_name='post_vektoren'")
    spalten = {r["column_name"]: r for r in rows}
    assert {"mail_id", "teil", "vektor", "modell", "erstellt_am",
            "agent_fenster"} <= set(spalten)
    assert spalten["agent_fenster"]["is_nullable"] == "NO"
    assert spalten["agent_fenster"]["column_default"] == "false"
    idx = server._q("select indexdef from pg_indexes where schemaname="
                    "'sales_test' and tablename='post_vektoren'")
    assert any("hnsw" in r["indexdef"] and "vector_cosine_ops" in r["indexdef"]
               for r in idx)
    assert server._q("select 1 from information_schema.columns where "
                     "table_schema='sales_test' and table_name='post_mails' "
                     "and column_name='vektor_am'")


@pytest.mark.parametrize("satz", [
    "sensibel = true",
    "text = 'anderer Text'",
    "betreff = 'Anders'",
    "status = 'geloescht'",
    "von = 'neu@y.de'",
    "an = 'c@d.de'",
])
def test_ausloeser_loescht_vektoren_bei_schutz_oder_inhalt(mail, satz):
    n, va = _stand(mail)
    assert n == 2 and va is not None
    server._q(f"update post_mails set {satz} where id=%s", (mail,))
    assert _stand(mail) == (0, None)


def test_status_von_geloescht_zurueck_loescht_vektoren(mail):
    server._q("update post_mails set status='geloescht' where id=%s", (mail,))
    server._q("insert into post_vektoren (mail_id, teil, vektor, modell) "
              "values (%s, 0, %s::public.vector, 'm')", (mail, VEKTOR))
    server._q("update post_mails set vektor_am = now() where id=%s", (mail,))
    server._q("update post_mails set status='neu' where id=%s", (mail,))
    assert _stand(mail) == (0, None)


def test_ausloeser_ist_invoker_ohne_public_execute():
    r = server._q("select p.prosecdef, has_function_privilege("
                  "'public', p.oid, 'EXECUTE') as pub from pg_proc p join "
                  "pg_namespace n on n.oid=p.pronamespace where "
                  "n.nspname='sales_test' and p.proname='post_vektor_veraltet'")
    assert len(r) == 1
    assert r[0]["prosecdef"] is False
    assert r[0]["pub"] is False


def test_ausloeser_ignoriert_andere_spalten(mail):
    server._q("update post_mails set ziel='zur_info', erledigt_am=now(), "
              "dringlichkeit='heute', status='eingeordnet' where id=%s", (mail,))
    n, va = _stand(mail)
    assert n == 2 and va is not None


def test_vektor_am_setzen_laesst_vektoren_stehen(mail):
    server._q("update post_mails set vektor_am = null where id=%s", (mail,))
    server._q("update post_mails set vektor_am = now() where id=%s", (mail,))
    n, va = _stand(mail)
    assert n == 2 and va is not None


def test_mail_loeschen_kaskadiert(mail):
    server._q("delete from post_mails where id=%s", (mail,))
    assert server._q("select count(*) as n from post_vektoren where "
                     "mail_id=%s", (mail,))[0]["n"] == 0
