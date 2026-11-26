"""Tests von post_vektor: Zerlegen und Einbetten. Ollama ist ein lokaler HTTP-Stub."""
import json
import logging
import random
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

import post_struktur
import post_vektor as pv


def _mail(text="", **kw):
    m = {"betreff": "Hallo", "von": "a@x.de", "an": "b@y.de", "text": text, "sensibel": False}
    m.update(kw)
    return m


def _freier_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_teile_kopf_und_text():
    c = " ".join(f"w{i:04d}" for i in range(1000))[:4500]
    teile = pv.teile(_mail(c))
    assert [x[0] for x in teile] == [0, 1, 2, 3]
    assert teile[0][1] == "Betreff: Hallo\nVon: a@x.de"
    p1 = teile[1][1].split("\n", 1)[1]
    assert p1 == c[:2000]
    assert teile[2][1][:200] == p1[-200:]
    assert teile[2][1] == c[1800:3800]


def test_teile_an_in_teil_eins():
    teile = pv.teile(_mail("Text hier", an="x" * 1000))
    assert teile[1][1] == "An: " + "x" * post_struktur.PRUEF_KOPF_MAX + "\nText hier"
    assert "An:" not in teile[0][1]
    assert pv.teile(_mail("", an="b@y.de"))[1] == (1, "An: b@y.de", True)


def test_teile_sensibel_nur_kopf_ohne_empfaenger():
    for s in (True, None):
        teile = pv.teile(_mail("geheim " * 500, sensibel=s))
        assert teile == [(0, "Betreff: Hallo\nVon: a@x.de", True)]
    assert all("b@y.de" not in t for _, t, _ in teile)


def test_teile_leer():
    assert pv.teile(_mail("", an="", betreff="", von="")) == []
    assert pv.teile(_mail("", an=None)) == [(0, "Betreff: Hallo\nVon: a@x.de", True)]


def test_teile_hoechstens_sechs_textteile():
    t = " ".join(f"w{i}" for i in range(8000))[:20000]
    assert [x[0] for x in pv.teile(_mail(t))] == [0, 1, 2, 3, 4, 5, 6]


def test_agent_fenster_flag():
    t = " ".join(f"w{i:04d}" for i in range(2000))[:4500]
    f = {k: flag for k, _, flag in pv.teile(_mail(t))}
    assert f == {0: True, 1: True, 2: True, 3: False}


def test_agent_fenster_nutzt_zusammengefasstes_fenster():
    # 4000 Zeichen Rohtext enthalten viel Weissraum: das zusammengefasste Fenster ist kurz.
    roh = ("ab" + " " * 8) * 400 + "".join(f"x{i:04d} " for i in range(600))
    fenster = len(" ".join(roh[:post_struktur.PRUEF_TEXT_MAX].split()))
    assert fenster < pv.TEIL_LAENGE < len(" ".join(roh.split()))
    teile = pv.teile(_mail(roh))
    assert teile[1][2] is False         # Teil 1 endet bei 2000 > Fenster
    assert pv.teile(_mail("ab " * 100))[1][2] is True


def _text_flags(roh):
    return {k: flag for k, _, flag in pv.teile(_mail(roh)) if k > 0}


def test_agent_fenster_grenze_genau():
    # Fenster = 3800: Raw[:4000] = 3800 a + 200 Leerzeichen -> zusammengefasst 3800 Zeichen.
    # Teil 2 endet bei 3800 (== Fenster) -> True; Teil 3 (ab 3600) endet dahinter -> False.
    f = _text_flags("a" * 3800 + " " * 300 + "b" * 2000)
    assert f[2] is True and f[3] is False
    # Fenster = 3799: Teil 2 endet ein Zeichen hinter dem Fenster -> False.
    f = _text_flags("a" * 3799 + " " * 300 + "b" * 2000)
    assert f[1] is True and f[2] is False


def test_agent_fenster_eigenschaft_zufallstexte():
    rnd = random.Random(20261124)
    for _ in range(60):
        woerter = []
        for _ in range(rnd.randint(300, 2500)):
            woerter.append("".join(rnd.choice("abcdefgh") for _ in range(rnd.randint(1, 12))))
            woerter.append(rnd.choice([" ", "  ", "\n", " \t\n ", " " * rnd.randint(5, 400)]))
        roh = "".join(woerter)[: rnd.randint(1000, 12000)]
        fenster = " ".join(roh[: post_struktur.PRUEF_TEXT_MAX].split())
        voll = " ".join(roh.split())
        for k, inhalt, flag in pv.teile(_mail(roh)):
            if k == 0:
                continue
            chunk = inhalt.split("\n", 1)[1] if k == 1 and inhalt.startswith("An: ") else inhalt
            start = (k - 1) * pv.TEIL_SCHRITT
            assert voll[start:start + pv.TEIL_LAENGE] == chunk
            if flag:
                assert fenster[start:start + len(chunk)] == chunk and chunk in fenster
            else:
                assert start + len(chunk) > len(fenster)


class _Stub:
    def __init__(self, dim=pv.DIMENSIONEN, antwort=None):
        self.anfragen, self.dim, self.antwort = [], dim, antwort
        stub = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _senden(self, out):
                data = json.dumps(out).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                stub.anfragen.append((self.path, body))
                self._senden(stub.antwort if stub.antwort is not None else
                             {"embeddings": [[0.5] * stub.dim for _ in body["input"]]})

            def do_GET(self):
                self._senden({"models": []})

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


def test_einbetten_sendet_modell_praefix_und_keep_alive(stub):
    v = pv.einbetten(["a", "b"])
    assert len(v) == 2 and len(v[0]) == pv.DIMENSIONEN
    pfad, body = stub.anfragen[-1]
    assert pfad == "/api/embed"
    assert body == {"model": "qwen3-embedding:0.6b", "input": ["a", "b"],
                    "keep_alive": "2m", "truncate": True}
    pv.einbetten(["was kostet es"], frage=True)
    assert stub.anfragen[-1][1]["input"] == [pv.FRAGE_PRAEFIX + "was kostet es"]
    assert pv.FRAGE_PRAEFIX == "Instruct: Finde E-Mails, die zu dieser Suche passen\nQuery: "


def test_ohne_url_oder_pc_aus_none(monkeypatch):
    monkeypatch.setenv("POST_EMBEDDING_TIMEOUT_S", "5")
    monkeypatch.delenv("POST_EMBEDDING_URL", raising=False)
    t0 = time.monotonic()
    assert pv.einbetten(["x"]) is None
    assert pv.bereit() is False
    monkeypatch.setenv("POST_EMBEDDING_URL", f"http://127.0.0.1:{_freier_port()}")
    assert pv.einbetten(["x"]) is None
    assert pv.bereit() is False
    assert time.monotonic() - t0 < 5


def test_bereit_und_timeout_env(stub, monkeypatch):
    assert pv.bereit() is True
    monkeypatch.setenv("POST_EMBEDDING_TIMEOUT_S", "")
    assert pv._timeout() == 20.0
    monkeypatch.setenv("POST_EMBEDDING_TIMEOUT_S", "abc")
    assert pv._timeout() == 20.0
    monkeypatch.setenv("POST_EMBEDDING_TIMEOUT_S", "7")
    assert pv._timeout() == 7.0


def test_zeit_laeuft_ab_gibt_none(monkeypatch):
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)           # nimmt an, antwortet nie
    monkeypatch.setenv("POST_EMBEDDING_URL", f"http://127.0.0.1:{srv.getsockname()[1]}")
    try:
        t0 = time.monotonic()
        assert pv.einbetten(["x"], zeitgrenze_s=0.5) is None
        assert time.monotonic() - t0 < 5
    finally:
        srv.close()


def test_tropfender_server_hat_harte_gesamtfrist(monkeypatch):
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    stop = threading.Event()

    def tropfen():
        c, _ = srv.accept()
        try:
            c.recv(65536)
            c.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 100000\r\n\r\n")
            while not stop.is_set():
                c.sendall(b"x")
                time.sleep(0.5)
        except OSError:
            pass
        finally:
            c.close()

    threading.Thread(target=tropfen, daemon=True).start()
    monkeypatch.setenv("POST_EMBEDDING_URL", f"http://127.0.0.1:{srv.getsockname()[1]}")
    try:
        t0 = time.monotonic()
        assert pv.einbetten(["x"], zeitgrenze_s=1) is None
        assert time.monotonic() - t0 < 2
    finally:
        stop.set()
        srv.close()


def test_riesiger_integer_ist_unbrauchbar(monkeypatch):
    s = _Stub(antwort=None)
    s.antwort = {"embeddings": [[10 ** 400] + [0.1] * 1023]}
    monkeypatch.setenv("POST_EMBEDDING_URL", s.url)
    try:
        with pytest.raises(pv.Unbrauchbar):
            pv.einbetten(["x"])
    finally:
        s.stop()


def test_falsche_dimension_wird_verworfen(monkeypatch):
    s = _Stub(dim=768)
    monkeypatch.setenv("POST_EMBEDDING_URL", s.url)
    try:
        with pytest.raises(pv.Unbrauchbar):
            pv.einbetten(["x"])
    finally:
        s.stop()


@pytest.mark.parametrize("antwort", [
    {"embeddings": []},
    {"embeddings": [[0.1] * 1024, [0.1] * 1024]},
    {"embeddings": [[float("nan")] + [0.1] * 1023]},
    {"embeddings": [["a"] * 1024]},
    {"embeddings": [[True] * 1024]},
    {"embeddings": "x"},
    {"nope": 1},
    [1, 2],
])
def test_unbrauchbare_antworten(monkeypatch, antwort):
    s = _Stub(antwort=antwort)
    monkeypatch.setenv("POST_EMBEDDING_URL", s.url)
    try:
        with pytest.raises(pv.Unbrauchbar):
            pv.einbetten(["x"])
    finally:
        s.stop()


def test_mehr_als_32_texte_ist_aufruferfehler(stub):
    with pytest.raises(ValueError):
        pv.einbetten(["x"] * 33)
    assert len(pv.einbetten(["x"] * 32)) == 32


def test_logs_ohne_text(monkeypatch, caplog):
    geheim, frage = "GEHEIMER-MAILTEXT-4711", "GEHEIME-FRAGE-0815"
    port = _freier_port()
    url = f"http://127.0.0.1:{port}"
    monkeypatch.setenv("POST_EMBEDDING_URL", url)
    caplog.set_level(logging.DEBUG)
    assert pv.einbetten([geheim]) is None
    assert pv.einbetten([frage], frage=True) is None
    st = _Stub(dim=3)
    monkeypatch.setenv("POST_EMBEDDING_URL", st.url)
    try:
        with pytest.raises(pv.Unbrauchbar):
            pv.einbetten([geheim])
    finally:
        st.stop()
    assert caplog.records
    for tabu in (geheim, frage, url, st.url, str(port)):
        assert tabu not in caplog.text


# --- nachholen (Task 3): DB-Tests gegen sales_test, Ollama bleibt ein lokaler Stub -----------
import os  # noqa: E402

os.environ["SALES_DB_SCHEMA"] = "sales_test"
import post_abholen  # noqa: E402
import server  # noqa: E402

KONTO = "k-s2-t3-nachholen"


@pytest.fixture
def db():
    assert server.SCHEMA == "sales_test"

    def leeren():
        with server.pool.connection() as conn:
            conn.execute("truncate sales_test.post_konten cascade")
            conn.execute("truncate sales_test.post_mails cascade")
    leeren()
    yield
    leeren()


def _konto():
    return server._q(
        "insert into post_konten (besitzer, kennung, anbieter, adresse, quelle) "
        "values ('s2_anna', %s, 'gmx', 'a@b.de', 'ui') returning id", (KONTO,))[0]["id"]


def _mails(n, text="Inhalt der Mail", sensibel=False):
    kid = _konto()
    ids = []
    for i in range(n):
        ids.append(server._q(
            "insert into post_mails (konto_id, imap_uid, message_id, besitzer, von, an, "
            "betreff, text, auszug, sensibel, datum) values "
            "(%s, %s, %s, 's2_anna', 'x@y.de', 'a@b.de', %s, %s, 'a', %s, "
            "now() - make_interval(mins => %s)) returning id",
            (kid, i + 1, f"s2-t3-{i}", f"Betreff {i}", text, sensibel, i))[0]["id"])
    return ids


def _gesendet():
    kid = server._q("select id from post_konten where kennung = %s", (KONTO,))[0]["id"]
    return server._q(
        "insert into post_mails (konto_id, imap_uid, message_id, besitzer, von, an, betreff, "
        "text, auszug, sensibel, richtung, status) values (%s, 99, 's2-t3-g', 's2_anna', "
        "'a@b.de', 'x@y.de', 'Gesendet', 'Antwort', 'a', false, 'gesendet', 'gesendet') "
        "returning id", (kid,))[0]["id"]


def _stand():
    return {r["id"]: (r["vektor_am"] is not None, r["n"]) for r in server._q(
        "select m.id, m.vektor_am, (select count(*) from post_vektoren v "
        "where v.mail_id = m.id) as n from post_mails m")}


def _stub_mit(monkeypatch, eigen):
    """Stub, dessen do_POST durch `eigen(self, super_post)` ersetzt wird."""
    s = _Stub()
    orig = s.srv.RequestHandlerClass

    class H(orig):
        def do_POST(self):
            eigen(self, lambda: orig.do_POST(self))

    s.srv.RequestHandlerClass = H
    monkeypatch.setenv("POST_EMBEDDING_URL", s.url)
    return s


def test_nachholen_speichert_alle_teile_und_markiert(db, stub):
    ids = _mails(3, text="wort " * 600)             # Kopf + 2 Textteile je Mail
    ids.append(_gesendet())                          # beide Richtungen
    assert pv.nachholen() == {"eingebettet": 4, "status": "ok"}
    stand = _stand()
    erwartet = len(pv.teile(_mail("wort " * 600)))
    assert all(stand[i][0] for i in ids)
    assert [stand[i][1] for i in ids[:3]] == [erwartet] * 3
    rows = server._q("select teil, modell, agent_fenster, public.vector_dims(vektor) as d "
                     "from post_vektoren where mail_id = %s order by teil", (ids[0],))
    assert [x["teil"] for x in rows] == list(range(len(rows)))
    assert {x["modell"] for x in rows} == {pv.MODELL} and {x["d"] for x in rows} == {1024}
    assert rows[0]["agent_fenster"] is True
    assert pv.nachholen() == {"eingebettet": 0, "status": "ok"}     # nichts mehr offen
    assert all(len(b["input"]) <= pv.MAX_PRO_ANFRAGE for _, b in stub.anfragen)


def test_geloeschte_und_leere_mails(db, stub):
    ids = _mails(2)
    server._q("update post_mails set status = 'geloescht' where id = %s", (ids[0],))
    server._q("update post_mails set betreff = '', von = '', an = '', text = '' "
              "where id = %s", (ids[1],))
    assert pv.nachholen() == {"eingebettet": 0, "status": "ok"}
    stand = _stand()
    assert stand[ids[0]] == (False, 0)
    assert stand[ids[1]] == (True, 0)       # nichts einzubetten, trotzdem nie mehr Kandidat
    assert stub.anfragen == []


def test_pc_faellt_mitten_aus_keine_halben_mails(db, monkeypatch):
    ids = _mails(20, text="Text")           # 2 Teile je Mail: 16 Mails je Anfrage
    zahl = []

    def eigen(h, weiter):
        zahl.append(1)
        if len(zahl) == 1:
            weiter()                        # ab der zweiten Anfrage: Verbindung ohne Antwort zu

    s = _stub_mit(monkeypatch, eigen)
    try:
        r = pv.nachholen()
    finally:
        s.stop()
    assert r == {"eingebettet": 16, "status": "pc_aus"}
    stand = _stand()
    fertig = [i for i in ids if stand[i][0]]
    assert fertig == ids[:16]               # neueste zuerst
    assert all(stand[i][1] == 2 for i in fertig)
    assert all(stand[i] == (False, 0) for i in ids[16:])


def test_unbrauchbar_beendet_runde_mails_bleiben_offen(db, monkeypatch, caplog):
    ids = _mails(3)
    s = _Stub(dim=7)
    monkeypatch.setenv("POST_EMBEDDING_URL", s.url)
    try:
        with caplog.at_level(logging.DEBUG):
            r = pv.nachholen()
    finally:
        s.stop()
    assert r == {"eingebettet": 0, "status": "unbrauchbar"}
    assert all(_stand()[i] == (False, 0) for i in ids)
    assert "Betreff" not in caplog.text and "Inhalt" not in caplog.text


def test_ohne_url_status_aus_ohne_anfrage(db, monkeypatch):
    _mails(2)
    monkeypatch.setenv("POST_EMBEDDING_URL", "")
    monkeypatch.setattr(pv, "einbetten", lambda *a, **k: pytest.fail("keine Anfrage"))
    assert pv.nachholen() == {"eingebettet": 0, "status": "aus"}
    assert all(not v[0] for v in _stand().values())


def test_zeitgrenze_beendet_runde(db, monkeypatch):
    _mails(60, text="Text")                 # 4 Anfragen waeren noetig

    def eigen(h, weiter):
        time.sleep(2)
        weiter()

    s = _stub_mit(monkeypatch, eigen)
    try:
        t0 = time.monotonic()
        r = pv.nachholen(zeitgrenze_s=8)
        dauer = time.monotonic() - t0
    finally:
        s.stop()
    assert len(s.anfragen) == 2             # nach ~4 s bleiben < 5 s: keine dritte Anfrage
    assert dauer < 7
    assert r == {"eingebettet": 32, "status": "ok"}         # Zeit ist kein "pc_aus"


def test_weniger_als_fuenf_sekunden_keine_anfrage(db, stub):
    _mails(2)
    assert pv.nachholen(zeitgrenze_s=3) == {"eingebettet": 0, "status": "ok"}
    assert stub.anfragen == []


def test_inhalt_aendert_sich_waehrend_einbetten(db, monkeypatch):
    ids = _mails(2)

    def eigen(h, weiter):
        server._q("update post_mails set text = 'ganz neuer Text' where id = %s", (ids[0],))
        weiter()

    s = _stub_mit(monkeypatch, eigen)
    try:
        r = pv.nachholen()
    finally:
        s.stop()
    assert r == {"eingebettet": 1, "status": "ok"}
    stand = _stand()
    assert stand[ids[0]] == (False, 0)      # veraltet: nichts gespeichert
    assert stand[ids[1]][0] is True
    s2 = _Stub()                            # naechste Runde holt die Mail mit neuem Text
    monkeypatch.setenv("POST_EMBEDDING_URL", s2.url)
    try:
        assert pv.nachholen() == {"eingebettet": 1, "status": "ok"}
    finally:
        s2.stop()
    assert any("ganz neuer Text" in t for t in s2.anfragen[0][1]["input"])


def test_keine_zeilensperre_waehrend_pc_antwortet(db, monkeypatch):
    ids = _mails(1)
    gesehen = []

    def eigen(h, weiter):
        gesehen.append(server._q("select id from post_mails where id = %s for update nowait",
                                 (ids[0],)))
        weiter()

    s = _stub_mit(monkeypatch, eigen)
    try:
        assert pv.nachholen()["eingebettet"] == 1
    finally:
        s.stop()
    assert gesehen


def _runde_ruhig(monkeypatch):
    """eine_runde ohne Modell, Postfach und Aufraeumen: nur die Schritte, die hier zaehlen."""
    monkeypatch.setattr(post_abholen, "_STOPP", post_abholen.threading.Event())
    monkeypatch.setattr(post_abholen, "_einordnen", lambda bilanz: None)
    monkeypatch.setattr(post_abholen, "_aufraeumen", lambda bilanz: None)


def test_runde_laeuft_bei_fehler_weiter(db, monkeypatch, caplog):
    def kaputt(**k):
        raise RuntimeError("geheimer Text")
    monkeypatch.setattr(pv, "nachholen", kaputt)
    _runde_ruhig(monkeypatch)
    with caplog.at_level(logging.WARNING):
        bilanz = post_abholen.eine_runde()
    assert bilanz["vektoren"] == {"eingebettet": 0, "status": "fehler"}
    assert "RuntimeError" in caplog.text and "geheimer Text" not in caplog.text


def test_runde_traegt_vektoren_in_bilanz_ein(db, stub, monkeypatch):
    ids = _mails(2)
    _runde_ruhig(monkeypatch)
    bilanz = post_abholen.eine_runde()
    assert bilanz["vektoren"] == {"eingebettet": 2, "status": "ok"}
    assert all(_stand()[i][0] for i in ids)


def test_kein_modellaufruf_gezaehlt(db, stub):
    _mails(3)
    vorher = post_abholen.modellaufrufe_heute()
    assert pv.nachholen()["eingebettet"] == 3
    assert post_abholen.modellaufrufe_heute() == vorher


# --- Fehlerantwort des PC (Fix-Runde 1) ----------------------------------------------------

class _GiftStub:
    """Ollama-Stub: antwortet 500, wenn einer der Eingabetexte GIFT enthaelt."""

    def __init__(self):
        self.anfragen = []
        self.immer = False      # True: jede Anfrage scheitert (PC/Modell systemisch kaputt)
        stub = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                stub.anfragen.append(body["input"])
                if stub.immer or any("GIFT" in t for t in body["input"]):
                    data, code = b'{"error":"boese"}', 500
                else:
                    data = json.dumps({"embeddings": [[0.5] * pv.DIMENSIONEN
                                                      for _ in body["input"]]}).encode()
                    code = 200
                self.send_response(code)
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
def gift(monkeypatch):
    g = _GiftStub()
    monkeypatch.setenv("POST_EMBEDDING_URL", g.url)
    yield g
    g.stop()


def test_http_fehler_ist_unbrauchbar_nicht_pc_aus(gift, caplog):
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(pv.Unbrauchbar):
            pv.einbetten(["GIFT"])
    assert pv.bereit() is True
    assert "boese" not in caplog.text and "GIFT" not in caplog.text
    assert "HTTP 500" in caplog.text


def _versuche(mid):
    z = server._q("select vektor_versuche as v, vektor_am from post_mails where id=%s", (mid,))[0]
    return z["v"], z["vektor_am"] is not None


def test_giftmail_blockiert_aeltere_nicht_und_gibt_nach_drei_runden_auf(db, gift, caplog):
    ids = _mails(20, text="Text")                  # 2 Teile je Mail, 16 Mails je Stapel
    server._q("update post_mails set betreff = 'GIFT' where id = %s", (ids[0],))  # die neueste
    r = pv.nachholen()
    assert r == {"eingebettet": 19, "status": "ok"}
    stand = _stand()
    assert all(stand[i] == (True, 2) for i in ids[1:])      # auch die aelteren Mails
    assert stand[ids[0]] == (False, 0) and _versuche(ids[0]) == (1, False)
    with caplog.at_level(logging.WARNING):
        r2 = pv.nachholen()
        assert r2 == {"eingebettet": 0, "status": "unbrauchbar"}
        assert _versuche(ids[0]) == (2, False)
        pv.nachholen()
    assert _versuche(ids[0]) == (3, True)
    assert _stand()[ids[0]] == (True, 0)                    # ohne Teile erledigt
    assert str(ids[0]) in caplog.text and "GIFT" not in caplog.text
    n = len(gift.anfragen)
    assert pv.nachholen() == {"eingebettet": 0, "status": "ok"}
    assert len(gift.anfragen) == n                          # nie wieder Kandidat


def test_inhaltsaenderung_setzt_versuche_zurueck(db, gift):
    (mid,) = _mails(1)
    server._q("update post_mails set betreff = 'GIFT' where id = %s", (mid,))
    pv.nachholen()
    pv.nachholen()
    assert _versuche(mid) == (2, False)
    server._q("update post_mails set betreff = 'gut' where id = %s", (mid,))
    assert _versuche(mid) == (0, False)
    assert pv.nachholen() == {"eingebettet": 1, "status": "ok"}


def test_sensibel_wechselt_waehrend_einbetten_nichts_gespeichert(db, monkeypatch):
    ids = _mails(1, text="geheimer Inhalt")

    def eigen(h, weiter):
        server._q("update post_mails set sensibel = true where id = %s", (ids[0],))
        weiter()

    s = _stub_mit(monkeypatch, eigen)
    try:
        assert pv.nachholen() == {"eingebettet": 0, "status": "ok"}
    finally:
        s.stop()
    assert _stand()[ids[0]] == (False, 0)


def test_kundenpause_nachholen_laeuft_trotzdem(db, stub, monkeypatch):
    ids = _mails(2)
    monkeypatch.setattr(post_abholen, "_STOPP", post_abholen.threading.Event())
    monkeypatch.setattr(post_abholen, "_aufraeumen", lambda bilanz: None)
    with server.pool.connection() as conn:
        conn.execute("insert into activities (type, payload, actor, created_at) values "
                     "('kundenantwort', '{}'::jsonb, 'human', now())")
    try:
        bilanz = post_abholen.eine_runde()
    finally:
        server._q("delete from activities where type = 'kundenantwort'")
    assert bilanz.get("pause") == "kundenantwort"
    assert bilanz["vektoren"] == {"eingebettet": 2, "status": "ok"}
    assert all(_stand()[i][0] for i in ids)


def test_systemischer_fehler_zaehlt_keiner_mail_etwas(db, gift):
    ids = _mails(5, text="Text")
    gift.immer = True
    for _ in range(5):
        assert pv.nachholen() == {"eingebettet": 0, "status": "unbrauchbar"}
    for i in ids:
        assert _versuche(i) == (0, False)
    assert all(_stand()[i] == (False, 0) for i in ids)


def test_fehlversuch_einzelstatement_mit_inhaltsabgleich(db):
    (mid,) = _mails(1)
    zeile = server._q("select id, betreff, von, an, text, sensibel from post_mails "
                      "where id = %s", (mid,))[0]
    pv._fehlversuch(zeile)
    pv._fehlversuch(zeile)
    assert _versuche(mid) == (2, False)
    server._q("update post_mails set text = 'anders' where id = %s", (mid,))
    pv._fehlversuch(zeile)              # veralteter Stand: weder gezaehlt noch aufgegeben
    assert _versuche(mid) == (0, False)
    server._q("update post_mails set vektor_versuche = 2 where id = %s", (mid,))
    pv._fehlversuch(zeile)
    assert _versuche(mid) == (2, False)
    frisch = server._q("select id, betreff, von, an, text, sensibel from post_mails "
                       "where id = %s", (mid,))[0]
    pv._fehlversuch(frisch)
    assert _versuche(mid) == (3, True)
