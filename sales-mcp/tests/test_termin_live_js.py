"""static/termine/live.js in node: Abruf mit Zeitgrenze, Status, Knoepfe.

Der Browser ist nachgebaut (Elemente, Uhr, fetch); das Skript laeuft unveraendert."""
import json
import os
import shutil
import subprocess

import pytest

os.environ["SALES_DB_SCHEMA"] = "sales_test"
import termin_akte  # noqa: E402
import ui_termin_live  # noqa: E402

BROWSER = r"""
const fs = require("fs"), vm = require("vm");
const { skript, bei, antworten, zeiten } = JSON.parse(fs.readFileSync(0, "utf8"));
const el = (attr = {}) => ({
  attr, hidden: false, textContent: "",
  getAttribute(n) { return n in attr ? attr[n] : null; },
  setAttribute(n, w) { attr[n] = w; }, appendChild() {} });
const formulare = Object.entries(bei).map(([name, b]) => Object.assign(el({ "data-bei": b.join(" ") }), { name }));
const elemente = { live: Object.assign(el({ "data-json": "/termine/u1/live.json" }), { querySelectorAll: () => formulare }) };
for (const id of ["live-zustand", "live-verbindung", "live-text", "live-bilder", "live-bilder-raster"]) elemente[id] = el();
elemente["live-verbindung"].hidden = true;

let uhr = 0, wecker = [], nummer = 0;
const setTimeout = (fn, ms) => { wecker.push({ id: ++nummer, um: uhr + ms, fn }); return nummer; };
const clearTimeout = (id) => { wecker = wecker.filter((w) => w.id !== id); };

const abrufe = [];
let gleichzeitig = 0;
const fetch = (url, wahl) => {
  const antwort = antworten[Math.min(abrufe.length, antworten.length - 1)];
  const abruf = { offen: true, signal: wahl.signal };
  abrufe.push(abruf);
  gleichzeitig = Math.max(gleichzeitig, abrufe.filter((a) => a.offen).length);
  // haengt, bis das Skript abbricht
  const nie = () => new Promise((_, nein) => {
    if (wahl.signal) wahl.signal.addEventListener("abort", () => { abruf.offen = false; nein(new Error("abgebrochen")); });
  });
  if (antwort === "haengt") return nie();
  const json = antwort === "text haengt" ? nie : async () => { abruf.offen = false; return antwort; };
  return Promise.resolve({ ok: true, status: 200, json });
};

const ruhe = async () => { for (let i = 0; i < 5; i += 1) await new Promise((r) => setImmediate(r)); };
const bis = async (ziel) => {
  for (;;) {
    await ruhe();
    const w = wecker.filter((x) => x.um <= ziel).sort((a, b) => a.um - b.um || a.id - b.id)[0];
    if (!w) break;
    clearTimeout(w.id); uhr = w.um; w.fn();
  }
  uhr = ziel;
};
const document = { getElementById: (id) => elemente[id] || null, createElement: () => el(), createDocumentFragment: () => el() };
(async () => {
  vm.runInNewContext(fs.readFileSync(skript, "utf8"),
    { window: { setTimeout, clearTimeout }, document, fetch, AbortController });
  const bilder = [];
  for (const t of zeiten) {
    await bis(t);
    bilder.push({ abrufe: abrufe.length, offen: abrufe.filter((a) => a.offen).length,
      abgebrochen: abrufe.filter((a) => a.signal && a.signal.aborted).length, gleichzeitig,
      unterbrochen: !elemente["live-verbindung"].hidden, text: elemente["live-zustand"].textContent,
      zustand: elemente["live-zustand"].attr["data-zustand"],
      knoepfe: formulare.filter((f) => !f.hidden).map((f) => f.name) });
  }
  console.log(JSON.stringify(bilder));
})();
"""


def _lauf(antworten, zeiten):
    if shutil.which("node") is None:
        pytest.skip("kein node")
    r = subprocess.run(["node", "-e", BROWSER], capture_output=True, text=True, encoding="utf-8", timeout=30,
                       input=json.dumps({"skript": str(ui_termin_live.LIVE_JS), "bei": ui_termin_live.KNOEPFE,
                                         "antworten": antworten, "zeiten": zeiten}))
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def _antwort(status, zustand="an", text="● Aufnahme läuft"):
    return {"status": status, "zustand": zustand, "zustand_text": text, "segmente": [], "pausen": [],
            "bilder": [], "bilder_anzahl": 0}


@pytest.mark.parametrize("status", [None, "neuer-status"])
def test_ohne_bekannten_status_gilt_der_zustand(status):
    """Sales zurueckgenommen, Blatt noch offen: die Notbremse muss bleiben."""
    antworten = [_antwort(status), _antwort(status, "nicht_bestaetigt", "unklar")]
    if status is None:
        for a in antworten:
            del a["status"]
    laeuft, unklar = _lauf(antworten, [0, 3000])
    assert (laeuft["zustand"], laeuft["knoepfe"]) == ("an", ["pause", "notbremse"])
    assert (unklar["zustand"], unklar["knoepfe"]) == ("nicht_bestaetigt", ["weiter", "notbremse"])


@pytest.mark.parametrize("status", [s for s in termin_akte.ALLE_STATUS if s not in termin_akte.WUNSCH_STATUS])
def test_ohne_aufnahme_kein_knopf(status):
    ende = _lauf([_antwort(status)], [0])[0]
    assert (ende["zustand"], ende["knoepfe"]) == ("", [])


@pytest.mark.parametrize("haenger", ["haengt", "text haengt"])
def test_haengender_abruf_endet_nach_zehn_sekunden(haenger):
    """Sonst stuende da fuer immer der letzte Zustand."""
    vorher, danach, warten, wieder = _lauf([haenger, _antwort("laeuft")], [9900, 10000, 19900, 20000])
    assert (vorher["abrufe"], vorher["offen"], vorher["unterbrochen"]) == (1, 1, False)
    assert (danach["abrufe"], danach["offen"], danach["unterbrochen"]) == (1, 0, True)
    assert warten["abrufe"] == 1 and warten["unterbrochen"]
    assert (wieder["abrufe"], wieder["unterbrochen"], wieder["text"]) == (2, False, "● Aufnahme läuft")
    assert wieder["gleichzeitig"] == 1


def test_schnelle_antworten_werden_nie_abgebrochen():
    ende = _lauf([_antwort("laeuft")], [30000])[0]
    assert (ende["abrufe"], ende["abgebrochen"], ende["unterbrochen"], ende["gleichzeitig"]) == (11, 0, False, 1)


def test_offenes_blatt_wechselt_mit_dem_status():
    wartet, laeuft, pause, vorbei = _lauf([
        _antwort("wartet_auf_einlass", text="Bot wartet auf Einlass"), _antwort("laeuft"),
        _antwort("laeuft", "nicht_bestaetigt", "unklar"),
        _antwort("fertig", "nicht_bestaetigt", "Die Aufnahme läuft nicht mehr.")], [0, 3000, 6000, 9000])
    assert (wartet["text"], wartet["knoepfe"]) == ("Bot wartet auf Einlass", ["pause", "notbremse"])
    assert (laeuft["text"], laeuft["knoepfe"]) == ("● Aufnahme läuft", ["pause", "notbremse"])
    assert (pause["zustand"], pause["knoepfe"]) == ("nicht_bestaetigt", ["weiter", "notbremse"])
    # Kein Knopf mehr, und auch die Warnfarbe der Pause ist weg.
    assert (vorbei["text"], vorbei["zustand"], vorbei["knoepfe"]) == ("Die Aufnahme läuft nicht mehr.", "", [])
