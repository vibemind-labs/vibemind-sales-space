"""Tests von post_suche: hybride Suche (Vektor + Wort, RRF) gegen sales_test.

Ollama ist ein lokaler HTTP-Stub, der jede Frage auf einen festen Vektor einbettet.
Die Mail-Vektoren werden direkt in post_vektoren geschrieben (feste Werte), damit die
Reihenfolge der Vektor-Teilabfrage im Test bekannt ist.
"""
import json
import logging
import os
import socket
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

os.environ["SALES_DB_SCHEMA"] = "sales_test"
import post_struktur as ps  # noqa: E402
import post_suche  # noqa: E402
import post_vektor as pv  # noqa: E402
import server  # noqa: E402

ANNA = ps.Betrachter(name="s4_anna", leitung=False, abteilungen=())
BEN = ps.Betrachter(name="s4_ben", leitung=False, abteilungen=())
AGENT = ps.BETREIBER_AGENT


def _e(*gewichte):
    """1024er-Vektor aus (index, wert)-Paaren; Rest 0."""
    v = [0.0] * pv.DIMENSIONEN
    for i, w in gewichte:
        v[i] = float(w)
    return v


Q = _e((0, 1))                        # dahin bettet der Stub jede Frage ein


class _Stub:
    def __init__(self, vektor=None, dim=pv.DIMENSIONEN):
        self.anfragen, self.vektor, self.dim = [], vektor or Q, dim
        stub = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                stub.anfragen.append(body)
                v = stub.vektor if stub.dim == pv.DIMENSIONEN else [0.5] * stub.dim
                data = json.dumps({"embeddings": [v for _ in body["input"]]}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.srv = HTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_port}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def stop(self):
        self.srv.shutdown()
        self.srv.server_close()


@pytest.fixture
def stub(monkeypatch):
    s = _Stub()
    monkeypatch.setenv("POST_EMBEDDING_URL", s.url)
    yield s
    s.stop()


@pytest.fixture
def db(monkeypatch):
    assert server.SCHEMA == "sales_test"
    monkeypatch.setenv("POST_BESITZER", "s4_anna")

    def leeren():
        with server.pool.connection() as conn:
            conn.execute("truncate sales_test.post_konten cascade")
            conn.execute("truncate sales_test.post_mails cascade")
    leeren()
    yield
    leeren()


_nr = [0]


def _konto(besitzer):
    return server._q(
        "insert into post_konten (besitzer, kennung, anbieter, adresse, quelle) "
        "values (%s, %s, 'gmx', 'a@b.de', 'ui') on conflict (kennung) do update "
        "set besitzer = excluded.besitzer returning id",
        (besitzer, f"k-s4-{besitzer}"))[0]["id"]


def _mail(besitzer="s4_anna", betreff="Hallo", text="", von="x@y.de",
          bereich="business", fach="Kunden & Anfragen", geprueft=True,
          anweisung=False, richtung="eingang", status="eingeordnet", alter_min=0,
          sensibel=False):
    """Ohne Angaben: lesbare Business-Mail (geprueft, ohne Anweisung) von Anna."""
    _nr[0] += 1
    return server._q(
        "insert into post_mails (konto_id, imap_uid, message_id, besitzer, von, an, "
        "betreff, text, auszug, bereich, fach, sensibel, geprueft_am, enthaelt_anweisung, "
        "richtung, status, datum) values (%s, %s, %s, %s, %s, 'a@b.de', %s, %s, 'a', %s, "
        "%s, %s, case when %s then now() end, %s, %s, %s, "
        "now() - make_interval(mins => %s)) returning id",
        (_konto(besitzer), _nr[0], f"s4-{_nr[0]}", besitzer, von, betreff, text, bereich,
         fach, sensibel, geprueft, anweisung if geprueft else None, richtung, status,
         alter_min))[0]["id"]


def _vektor(mid, teil, v, fenster=True):
    server._q(
        "insert into post_vektoren (mail_id, teil, vektor, modell, agent_fenster) "
        "values (%s, %s, %s::public.vector, %s, %s)",
        (mid, teil, "[" + ",".join(repr(x) for x in v) + "]", pv.MODELL, fenster))


def _viele(besitzer, n, betreff, vektor=None):
    """n Mails auf einmal (schnell), jede mit hoechstens einem Teil-0-Vektor."""
    kid = _konto(besitzer)
    lit = "[" + ",".join(repr(x) for x in vektor) + "]" if vektor else None
    ids = []
    with server.pool.connection() as conn:
        for _ in range(n):
            _nr[0] += 1
            mid = conn.execute(
                "insert into post_mails (konto_id, imap_uid, message_id, besitzer, von, "
                "betreff, text, bereich, fach, sensibel, geprueft_am, enthaelt_anweisung, "
                "status, datum) values (%s, %s, %s, %s, 'x@y.de', %s, '', 'business', "
                "'Kunden & Anfragen', false, now(), false, 'eingeordnet', now()) "
                "returning id", (kid, _nr[0], f"s4-{_nr[0]}", besitzer, betreff)
            ).fetchone()["id"]
            if lit:
                conn.execute(
                    "insert into post_vektoren (mail_id, teil, vektor, modell, agent_fenster) "
                    "values (%s, 0, %s::public.vector, %s, true)", (mid, lit, pv.MODELL))
            ids.append(mid)
    return ids


def _ids(erg):
    return [t["id"] for t in erg["treffer"]]


def _freier_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# --- Tests -----------------------------------------------------------------------------------

def test_bedeutung_findet_ohne_gemeinsames_wort(db, stub):
    zahlung = _mail(betreff="Zahlung offen", text="Bitte bis Freitag ueberweisen.")
    _vektor(zahlung, 0, _e((0, 1), (1, 0.1)))
    fern = _mail(betreff="Grillfest", text="Wir grillen am Samstag.")
    _vektor(fern, 0, _e((5, 1)))
    erg = post_suche.suchen(ANNA, "Rechnung begleichen")
    assert erg["nur_wortsuche"] is False
    assert _ids(erg)[0] == zahlung
    assert stub.anfragen[-1]["input"] == [pv.FRAGE_PRAEFIX + "Rechnung begleichen"]


def test_beide_listen_gemischt(db, stub):
    nur_wort = _mail(betreff="Lieferschein fehlt", alter_min=1)               # kein Vektor
    nur_bedeutung = _mail(betreff="Paket unterwegs", alter_min=2)
    _vektor(nur_bedeutung, 0, _e((0, 1), (1, 0.2)))
    beide = _mail(betreff="Lieferschein beigelegt", alter_min=3)
    _vektor(beide, 0, _e((0, 1), (2, 0.1)))
    fern = _mail(betreff="Sonstiges", alter_min=4)
    _vektor(fern, 0, _e((7, 1)))
    ids = _ids(post_suche.suchen(ANNA, "Lieferschein"))
    assert ids[0] == beide
    assert nur_wort in ids and nur_bedeutung in ids
    assert ids.index(fern) > ids.index(nur_bedeutung)
    assert ids.index(fern) > ids.index(nur_wort)


def test_sichtbarkeit_in_beiden_teilabfragen(db, stub, monkeypatch):
    # Bens Mail waere Platz 1 in beiden Listen (exakter Fragevektor, Wort im Betreff).
    fremd = _mail(besitzer="s4_ben", betreff="Lieferschein Ben")
    _vektor(fremd, 0, Q)
    _vektor(fremd, 1, Q)
    eigen = _mail(betreff="Lieferschein Anna", alter_min=500)
    _vektor(eigen, 0, _e((0, 1), (1, 0.5)))
    # Je eine Mail, die NUR ueber eine der beiden Teilabfragen passt.
    nur_wort = _mail(betreff="Lieferschein Anna nachgereicht", alter_min=600)
    nur_bedeutung = _mail(betreff="Paket Anna", alter_min=700)
    _vektor(nur_bedeutung, 0, _e((0, 1), (1, 0.5)))
    privat = _mail(betreff="Lieferschein privat", bereich="privat", fach="Rechnungen")
    _vektor(privat, 0, Q)
    # 110 weitere Ben-Mails, naeher und neuer als Annas Mails: wuerde erst NACH dem
    # limit 100 gefiltert, fielen nur_wort / nur_bedeutung aus ihrer Teilabfrage heraus.
    andere = set(_viele("s4_ben", 110, "Lieferschein", Q))

    for b in (ANNA, AGENT):
        ids = _ids(post_suche.suchen(b, "Lieferschein"))
        assert fremd not in ids and not (andere & set(ids)), b.name
        assert {eigen, nur_wort, nur_bedeutung} <= set(ids), b.name
    assert privat in _ids(post_suche.suchen(ANNA, "Lieferschein"))
    assert privat not in _ids(post_suche.suchen(AGENT, "Lieferschein"))
    # Nur-Wort-Weg (PC aus) ebenso.
    monkeypatch.setenv("POST_EMBEDDING_URL", f"http://127.0.0.1:{_freier_port()}")
    for b in (ANNA, AGENT):
        erg = post_suche.suchen(b, "Lieferschein")
        assert erg["nur_wortsuche"] is True
        assert fremd not in _ids(erg) and eigen in _ids(erg)
    # Gegenprobe: Ben selbst findet seine Mail. Mit "Lieferschein" allein waeren 111
    # seiner Mails gleich gut; je Teilabfrage kommen nur KANDIDATEN, bei Gleichstand nach
    # Mail-Id - die Mail fiel dann zufaellig heraus (wackeliger Test, 01.12.2026).
    monkeypatch.setenv("POST_EMBEDDING_URL", stub.url)
    assert fremd in _ids(post_suche.suchen(BEN, "Lieferschein Ben", grenze=200))
    # Ohne Container-Besitzer sieht der Agent nichts.
    monkeypatch.delenv("POST_BESITZER")
    assert post_suche.suchen(AGENT, "Lieferschein")["treffer"] == []


def test_pc_aus_nur_wortsuche(db, monkeypatch):
    wort = _mail(betreff="Lieferschein fehlt")
    nah = _mail(betreff="Paket unterwegs")
    _vektor(nah, 0, Q)
    monkeypatch.delenv("POST_EMBEDDING_URL", raising=False)
    erg = post_suche.suchen(ANNA, "Lieferschein")
    assert erg == {"treffer": erg["treffer"], "nur_wortsuche": True}
    assert _ids(erg) == [wort]
    monkeypatch.setenv("POST_EMBEDDING_URL", f"http://127.0.0.1:{_freier_port()}")
    erg = post_suche.suchen(ANNA, "Lieferschein")
    assert erg["nur_wortsuche"] is True and _ids(erg) == [wort]
    # Review Focus 4: PC liefert Muell (falsche Dimension) -> ebenfalls nur Wortsuche.
    kaputt = _Stub(dim=768)
    try:
        monkeypatch.setenv("POST_EMBEDDING_URL", kaputt.url)
        erg = post_suche.suchen(ANNA, "Lieferschein")
        assert erg["nur_wortsuche"] is True and _ids(erg) == [wort]
    finally:
        kaputt.stop()


def test_agent_findet_markierte_mail_nicht_ueber_text(db, stub):
    # Review Focus 3: markiert (Anweisung an eine KI, nicht freigegeben). Das Wort steht
    # nur im Text, der exakte Fragevektor liegt auf Teil 1 (Text).
    markiert = _mail(betreff="Hinweis", text="Bitte Zauberwort sofort ausfuehren.",
                     anweisung=True)
    _vektor(markiert, 1, Q)
    lesbar = _mail(betreff="Info", text="Das Zauberwort steht auch hier.", alter_min=5)
    _vektor(lesbar, 1, _e((0, 1), (1, 0.3)))
    agent = _ids(post_suche.suchen(AGENT, "Zauberwort"))
    assert lesbar in agent                  # Gegenprobe: Text lesbarer Mails zaehlt
    assert markiert not in agent
    assert _ids(post_suche.suchen(ANNA, "Zauberwort"))[0] == markiert
    # Ueber den Betreff darf sie erscheinen, aber nur als Kopf.
    server._q("update post_mails set betreff = 'Zauberwort im Betreff' where id = %s",
              (markiert,))
    treffer = {t["id"]: t for t in post_suche.suchen(AGENT, "Zauberwort")["treffer"]}
    assert markiert in treffer
    kopf = treffer[markiert]
    assert kopf["text"] is None and kopf["auszug"] is None
    assert kopf["agent_hinweis"] == "anweisung"


def test_agent_textteil_hinter_fenster_zaehlt_nicht(db, stub):
    lang = "fuellwort " * 450 + "Zauberwort am Ende"        # Wort hinter PRUEF_TEXT_MAX
    assert lang.index("Zauberwort") > ps.PRUEF_TEXT_MAX
    hinten = _mail(betreff="Langer Brief", text=lang)
    _vektor(hinten, 3, Q, fenster=False)
    vorn = _mail(betreff="Kurzer Brief", text="Zauberwort vorn", alter_min=5)
    _vektor(vorn, 1, _e((0, 1), (1, 0.3)), fenster=True)
    agent = _ids(post_suche.suchen(AGENT, "Zauberwort"))
    assert vorn in agent
    assert hinten not in agent
    felix = _ids(post_suche.suchen(ANNA, "Zauberwort"))
    assert felix[0] == hinten and vorn in felix


def test_gesendete_in_der_suche(db, stub):
    gesendet = _mail(betreff="Angebot Fensterbau", von="a@b.de", richtung="gesendet",
                     status="gesendet", geprueft=False)
    erg = post_suche.suchen(ANNA, "Fensterbau")
    assert _ids(erg) == [gesendet]
    t = erg["treffer"][0]
    assert t["richtung"] == "gesendet"
    assert "unterhaltung" in t


def test_fragen_leer_und_ueberlang(db, stub):
    _mail(betreff="Lieferschein")
    for leer in ("", "   ", "\n\t "):
        assert post_suche.suchen(ANNA, leer) == {"treffer": [], "nur_wortsuche": False}
    assert stub.anfragen == []
    # Alles hinter Zeichen 500 faellt weg: "Rest" (in keiner Mail) wuerde sonst per UND
    # jeden Worttreffer verhindern.
    lang = "Lieferschein" + " " * 600 + "Rest " * 1880
    assert len(lang) > 10000
    erg = post_suche.suchen(ANNA, lang)
    assert erg["nur_wortsuche"] is False
    assert len(erg["treffer"]) == 1
    assert stub.anfragen[-1]["input"] == [pv.FRAGE_PRAEFIX + "Lieferschein"]


def test_frage_an_wortgrenze_gekuerzt():
    k = post_suche._kuerzen
    # Zeichen 500 mitten im Wort: das angeschnittene letzte Wort faellt weg.
    assert k("Lieferschein " * 39) == " ".join(["Lieferschein"] * 38)
    # Schnitt genau hinter einem ganzen Wort (Zeichen 499 ist Leerraum): Wort bleibt.
    assert k("abc " * 125 + "zzz") == ("abc " * 125).rstrip()
    assert k("x" * 499 + " " + "y" * 10) == "x" * 499
    # Kein Leerraum in den ersten 500 Zeichen: harter Schnitt.
    assert k("x" * 600) == "x" * 500
    assert k("x" * 600 + " y") == "x" * 500
    # Hoechstens 500 Zeichen, kurze Fragen unveraendert (bis auf Rand-Leerraum).
    assert k("  kurz  ") == "kurz"
    assert len(k("ab " * 3000)) <= 500


def test_frage_angeschnittenes_wort_verhindert_treffer_nicht(db, stub):
    mid = _mail(betreff="Lieferschein")
    lang = "Lieferschein " * 39                     # Zeichen 500 liegt in "Liefer|schein"
    assert len(lang) > 500 and not lang[500].isspace()
    assert _ids(post_suche.suchen(ANNA, lang)) == [mid]
    assert stub.anfragen[-1]["input"] == [pv.FRAGE_PRAEFIX + " ".join(["Lieferschein"] * 38)]


def test_frage_mit_nul_zeichen(db, stub):
    mid = _mail(betreff="Lieferschein")
    assert post_suche._kuerzen("Liefer\x00schein\x00") == "Lieferschein"
    assert post_suche.suchen(ANNA, "\x00 \x00") == {"treffer": [], "nur_wortsuche": False}
    assert stub.anfragen == []
    for b in (ANNA, AGENT):
        assert _ids(post_suche.suchen(b, "Liefer\x00schein")) == [mid]
    assert "\x00" not in stub.anfragen[-1]["input"][0]


def test_treffer_felder_wie_mails_suchen_plus_unterhaltung(db, stub):
    mid = _mail(betreff="Lieferschein")
    for b in (ANNA, AGENT):
        t = post_suche.suchen(b, "Lieferschein")["treffer"][0]
        liste = next(r for r in ps.mails_suchen(b, "Lieferschein") if r["id"] == mid)
        assert set(t) == set(liste) | {"unterhaltung"}
        assert {k: t[k] for k in liste} == liste


def test_vektor_teilabfrage_zaehlt_mails_nicht_teile(db, stub):
    ids = []
    kid = _konto("s4_anna")
    with server.pool.connection() as conn:
        for i in range(120):
            _nr[0] += 1
            mid = conn.execute(
                "insert into post_mails (konto_id, imap_uid, message_id, besitzer, betreff, "
                "text, bereich, fach, status) values (%s, %s, %s, 's4_anna', 'x', '', "
                "'business', 'Rechnungen', 'eingeordnet') returning id",
                (kid, _nr[0], f"s4-{_nr[0]}")).fetchone()["id"]
            for teil in range(7):
                lit = "[" + ",".join(repr(x) for x in _e((0, 1), (1 + teil, 0.01 * (i + 1)))) + "]"
                conn.execute(
                    "insert into post_vektoren (mail_id, teil, vektor, modell, agent_fenster) "
                    "values (%s, %s, %s::public.vector, %s, true)", (mid, teil, lit, pv.MODELL))
            ids.append(mid)
    treffer = _ids(post_suche.suchen(ANNA, "Bedeutungsfrage", grenze=200))
    assert len(treffer) == 100 == len(set(treffer))
    assert treffer == ids[:100]                     # beste Teile zuerst, je Mail einmal


def test_geloeschte_und_filter(db, stub):
    weg = _mail(betreff="Lieferschein weg", status="geloescht")
    _vektor(weg, 0, Q)                               # Einfuegen loest keinen Ausloeser aus
    privat = _mail(betreff="Lieferschein privat", bereich="privat", fach="Rechnungen")
    _vektor(privat, 0, Q)
    biz = _mail(betreff="Lieferschein Firma")
    _vektor(biz, 0, _e((0, 1), (1, 1)))
    alle = _ids(post_suche.suchen(ANNA, "Lieferschein"))
    assert weg not in alle and set(alle) == {privat, biz}
    assert _ids(post_suche.suchen(ANNA, "Lieferschein", bereich="business")) == [biz]
    assert _ids(post_suche.suchen(ANNA, "Lieferschein", fach="Rechnungen")) == [privat]
    kid = str(server._q("select konto_id from post_mails where id = %s", (biz,))[0]["konto_id"])
    assert set(_ids(post_suche.suchen(ANNA, "Lieferschein", konto_id=kid))) == {privat, biz}
    leer = {"treffer": [], "nur_wortsuche": False}
    assert post_suche.suchen(ANNA, "Lieferschein", bereich="kaputt") == leer
    assert post_suche.suchen(ANNA, "Lieferschein", fach="Gibt es nicht") == leer
    assert post_suche.suchen(ANNA, "Lieferschein", konto_id="kein-uuid") == leer
    andere = "00000000-0000-0000-0000-000000000001"
    assert post_suche.suchen(ANNA, "Lieferschein", konto_id=andere)["treffer"] == []


def test_grenze_versatz_stabil(db, stub):
    for i in range(7):
        _mail(betreff="Lieferschein", alter_min=i)
    alle = _ids(post_suche.suchen(ANNA, "Lieferschein"))
    assert len(alle) == 7
    seiten = []
    for v in range(0, 7, 3):
        seiten += _ids(post_suche.suchen(ANNA, "Lieferschein", grenze=3, versatz=v))
    assert seiten == alle
    assert _ids(post_suche.suchen(ANNA, "Lieferschein")) == alle


def test_logs_ohne_frage(db, stub, monkeypatch, caplog):
    _mail(betreff="Lieferschein")
    caplog.set_level(logging.DEBUG)
    post_suche.suchen(ANNA, "Geheimfrage Lieferschein")
    monkeypatch.setenv("POST_EMBEDDING_URL", f"http://127.0.0.1:{_freier_port()}")
    post_suche.suchen(AGENT, "Geheimfrage Lieferschein")
    assert "Geheimfrage" not in caplog.text


def test_agent_gesendete_und_ungeklaerte_nur_ueber_kopf(db, stub):
    # Gesendete Mail: sonst "lesbar" (geprueft, ohne Anweisung), aber richtung='gesendet'.
    # Ungeklaert: geprueft, enthaelt_anweisung NULL. Beide: Wort nur im Text, exakter
    # Fragevektor auf Teil 1 (im Fenster) -> der Agent findet sie nicht, Felix schon.
    gesendet = _mail(betreff="Re: Termin", von="a@b.de", text="Zauberwort im Entwurf.",
                     richtung="gesendet", status="gesendet")
    _vektor(gesendet, 1, Q)
    ungeklaert = _mail(betreff="Frage", text="Zauberwort ungeklaert.", anweisung=None,
                       alter_min=1)
    _vektor(ungeklaert, 1, Q)
    lesbar = _mail(betreff="Info", text="Zauberwort lesbar.", alter_min=5)
    _vektor(lesbar, 1, _e((0, 1), (1, 0.3)))
    agent = _ids(post_suche.suchen(AGENT, "Zauberwort"))
    assert lesbar in agent                              # Gegenprobe
    assert gesendet not in agent and ungeklaert not in agent
    felix = _ids(post_suche.suchen(ANNA, "Zauberwort"))
    assert {gesendet, ungeklaert, lesbar} <= set(felix)
    # Ueber den Betreff: nur als Kopf.
    server._q("update post_mails set betreff = 'Zauberwort ' || betreff "
              "where id = any(%s)", ([gesendet, ungeklaert],))
    treffer = {t["id"]: t for t in post_suche.suchen(AGENT, "Zauberwort")["treffer"]}
    for mid in (gesendet, ungeklaert):
        assert treffer[mid]["text"] is None and treffer[mid]["auszug"] is None
        assert treffer[mid]["agent_hinweis"] is not None


def test_hnsw_pfad_mit_sichtbarkeit(db, stub, monkeypatch):
    """Erzwingt den HNSW-Index (iterativer Scan) in derselben Verbindung, die suchen
    benutzt, und prueft per EXPLAIN, dass er genommen wird. Bens Mail liegt exakt auf dem
    Fragevektor und darf trotzdem nie kommen."""
    fremd = _mail(besitzer="s4_ben", betreff="x")
    _vektor(fremd, 0, Q)
    kid = _konto("s4_anna")
    anna = []
    with server.pool.connection() as conn:
        for i in range(300):
            _nr[0] += 1
            mid = conn.execute(
                "insert into post_mails (konto_id, imap_uid, message_id, besitzer, von, "
                "betreff, text, bereich, fach, geprueft_am, enthaelt_anweisung, status) "
                "values (%s, %s, %s, 's4_anna', 'x@y.de', 'x', '', 'business', "
                "'Kunden & Anfragen', now(), false, 'eingeordnet') returning id",
                (kid, _nr[0], f"s4-{_nr[0]}")).fetchone()["id"]
            lit = pv.vektor_literal(_e((0, 1), (1 + i % 50, 0.01 * (i + 1))))
            conn.execute("insert into post_vektoren (mail_id, teil, vektor, modell, "
                         "agent_fenster) values (%s, 0, %s::public.vector, %s, true)",
                         (mid, lit, pv.MODELL))
            anna.append(mid)
        conn.execute("analyze post_vektoren")
        conn.execute("analyze post_mails")

    plaene = []
    echt = server.pool.connection

    class _Verbindung:
        def __init__(self, conn):
            self._conn = conn

        def __getattr__(self, name):
            return getattr(self._conn, name)

        def execute(self, sql, params=None):
            if "from post_vektoren v" in sql:
                plaene.append("\n".join(
                    r["QUERY PLAN"] for r in self._conn.execute("explain " + sql, params)))
            return self._conn.execute(sql, params)

    from contextlib import contextmanager

    @contextmanager
    def verbindung(*a, **kw):
        with echt(*a, **kw) as conn:
            conn.execute("set local enable_seqscan = off")
            conn.execute("set local enable_sort = off")
            yield _Verbindung(conn)

    monkeypatch.setattr(server.pool, "connection", verbindung)
    for b in (ANNA, AGENT):
        plaene.clear()
        erg = post_suche.suchen(b, "nichts passt per Wort", grenze=200)
        assert len(plaene) == 1 and "post_vektoren_hnsw_idx" in plaene[0], plaene
        ids = _ids(erg)
        assert fremd not in ids, b.name
        assert len(ids) == 100 == len(set(ids)) and set(ids) <= set(anna), b.name
        assert ids[0] == anna[0], b.name


def test_unterfach_filter_in_beiden_teilabfragen_und_pruefung(db, stub, monkeypatch):
    fach = "Tools & Dienste"
    git = _mail(betreff="Lieferschein GitHub", fach=fach)
    sonst = _mail(betreff="Lieferschein Sonstige", fach=fach)
    server._q("update post_mails set unterfach = 'GitHub' where id = %s returning id", (git,))
    server._q("update post_mails set unterfach = 'Sonstige' where id = %s returning id", (sonst,))
    _vektor(git, 0, Q)
    _vektor(sonst, 0, Q)
    # Wort + Vektor (PC an): nur das Unterfach.
    erg = post_suche.suchen(ANNA, "Lieferschein", fach=fach, unterfach="GitHub")
    assert erg["nur_wortsuche"] is False and _ids(erg) == [git]
    # Rein per Bedeutung (kein gemeinsames Wort): die Vektor-Teilabfrage filtert selbst.
    assert _ids(post_suche.suchen(ANNA, "Zahlung begleichen", fach=fach,
                                  unterfach="Sonstige")) == [sonst]
    # Nur Wortsuche (PC aus): die Wort-Teilabfrage filtert selbst.
    monkeypatch.setenv("POST_EMBEDDING_URL", f"http://127.0.0.1:{_freier_port()}")
    erg = post_suche.suchen(ANNA, "Lieferschein", fach=fach, unterfach="GitHub")
    assert erg["nur_wortsuche"] is True and _ids(erg) == [git]
    # Pruefung wie mails_suchen: Unterfach nur unter einem Fach, das es kennt.
    leer = {"treffer": [], "nur_wortsuche": False}
    assert post_suche.suchen(ANNA, "Lieferschein", unterfach="GitHub") == leer
    assert post_suche.suchen(ANNA, "Lieferschein", fach="Rechnungen",
                             unterfach="GitHub") == leer
    assert post_suche.suchen(ANNA, "Lieferschein", fach=fach, unterfach="Gibt es nicht") == leer
