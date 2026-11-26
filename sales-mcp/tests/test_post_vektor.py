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
