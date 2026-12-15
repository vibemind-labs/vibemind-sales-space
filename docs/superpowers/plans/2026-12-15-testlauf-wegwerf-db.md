# Testlauf mit Wegwerf-Datenbank: Bauplan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Jeder Alltags-Testlauf von sales-claw bekommt auf der VM eine eigene, frisch aufgebaute
Postgres mit einer Datenbank je xdist-Prozess. Dadurch laufen mehrere Läufe gleichzeitig und
parallel. Der echte Lauf gegen `sales_test` bleibt vor dem Ausrollen erhalten.

**Architecture:** `scripts/testlauf.sh` (Git Bash am PC) kopiert den Arbeitsbaum auf die VM und ruft
dort `deploy/testlauf-vm.sh` auf. Das VM-Skript startet `pgvector/pgvector:pg16` auf tmpfs, baut
mit `db/testdb-aufbauen.sh` (das auch die CI nutzt) eine Vorlage-Datenbank, klont sie je Prozess
und startet pytest mit xdist im Netz der Postgres. `tests/conftest.py` biegt `SALES_DB_URL` je
Prozess auf `test_<worker>` um, aber nur mit `SALES_TEST_WEGWERF=1`.

**Tech Stack:** bash, Docker auf `offload-vm`, Postgres 16 mit pgvector, pytest, pytest-xdist,
GitHub Actions.

**Spec:** `docs/superpowers/specs/2026-12-15-testlauf-wegwerf-db-design.md`

## Global Constraints

- Nichts an der Prod-DB, an `sales_test`, an Rollen/Rechten der Supabase, an laufenden Diensten
  der VM ändern. Das Schema `sales` bleibt unberührt.
- Kein Umbau der 699 Stellen `sales_test.` in Tests und kein Produktcode-Umbau.
- `sales-mcp/requirements.txt`, `sales-mcp/Dockerfile` und das Image `sales-claw-sales-mcp:local`
  bleiben unverändert.
- Wegwerf-Lauf: keine `~/sales-claw/.env`, kein `--env-file`, kein veröffentlichter Port,
  kein neues Docker-Netz (Postgres im Standardnetz `bridge`, pytest per
  `--network container:<db>`).
- Labels: `sales-test.art=wegwerf|echt`, `sales-test.lauf=<id>`, `sales-test.rolle=db|pytest`,
  `sales-test.start=<epoch>`.
- Startwerte (Task 7 legt die echten fest): höchstens `K=2` Wegwerf-Läufe gleichzeitig,
  Start nur bei `MemAvailable` ≥ 2048 MB, Wächter-Abbruch unter 1024 MB, Deckel DB 768m
  (darin tmpfs 512m), Deckel pytest 1536m, Vorgabe `-n 4`.
- Reste älter als 3 Stunden (Container mit `sales-test.art=wegwerf`, Ordner `/tmp/sales-test-*`)
  räumt jeder Wegwerf-Lauf beim Start weg.
- Testabbild: `sales-mcp-test:<hash12>` (sha256 über `sales-mcp/requirements.txt`,
  `sales-mcp/Dockerfile`, `sales-mcp/Dockerfile.test`), gebaut aus dem eigenen Arbeitsbaum mit
  `DOCKER_BUILDKIT=0 docker build --memory 1g`; feste `pytest-xdist`-Version.
- Ausgangscodes des VM-Skripts: pytest-Code durchgereicht (0, 1, 2, 5 …), **3** belegt oder zu
  wenig Speicher, **6** Aufbau der Datenbank gescheitert, **7** vom Speicher-Wächter abgebrochen.
- Env-Werte nie ausgeben (auch nicht in Fehlermeldungen oder Messprotokollen).
- Keine Läufe auf der VM ohne Felix' Ja zum jeweiligen Schritt (Task 6 und Task 7). Nichts pushen.
- Commits: Conventional Commits, Zweig `cc/sales-testschema`.

## Review Focus

1. Abbruch am PC (Strg+C, ssh reißt ab) mitten im Lauf: Container und Ordner verschwinden spätestens
   beim nächsten Lauf; laufende fremde Wegwerf-Läufe (jünger als 3 h) bleiben unangetastet.
   → Task 3, `test_reste_nur_alte_eigener_art`.
2. `SALES_DB_URL` mit `localhost`, `127.0.0.1`, `[::1]`, mit Query (`?sslmode=disable`) oder ohne
   Datenbankpfad: Umbiegen klappt; jeder andere Host bricht ab, ohne die URL auszugeben.
   → Task 2, `test_wegwerf_url_*`.
3. pytest-Argumente mit Leerzeichen (`-k "a and b"`) kommen als **ein** Argument im Container an.
   → Task 5, `test_argumente_mit_leerzeichen`.
4. Speicher fällt mitten im Lauf unter die Grenze: Ausgang 7 mit Meldung „Speicher-Wächter“, nicht
   als „Tests rot“ getarnt; beide Container weg. → Task 3, `test_waechter_bricht_ab`.
5. Zwei Läufe starten fast gleichzeitig: verschiedene Lauf-IDs, keine geteilten Namen.
   → Task 5, `test_lauf_ids_eindeutig`.

---

### Task 1: Gemeinsames Aufbauskript für CI und VM

**Files:**
- Create: `db/testdb-aufbauen.sh`
- Modify: `.github/workflows/tests.yml` (Schritt „Schema provisionieren“ → ein Aufruf; host-suite um
  `scripts/tests/test_testdb_aufbau.py` erweitern; Kommentarkopf anpassen)
- Test: `scripts/tests/test_testdb_aufbau.py`

**Interfaces:**
- Produces: `bash db/testdb-aufbauen.sh <psql-url>`; läuft aus jedem Arbeitsverzeichnis (wechselt
  selbst ins Repo-Wurzelverzeichnis), braucht `psql` im PATH, Ausgang ≠ 0 bei jedem Fehler
  (`set -euo pipefail`, `-v ON_ERROR_STOP=1`). Gibt die URL nie aus.

- [ ] **Step 1: Write the failing test** `scripts/tests/test_testdb_aufbau.py`

```python
AUSNAHMEN = {"auftrag-empfang.sql", "laden-anlegen.sql", "pruefe-laden.sql"}  # nicht in der CI heute

def test_jedes_testrelevante_sql_wird_eingespielt():
    skript = (ROOT / "db" / "testdb-aufbauen.sh").read_text(encoding="utf-8")
    fehlend = {p.name for p in (ROOT / "db").glob("*.sql")} - AUSNAHMEN
    fehlend = {n for n in fehlend if f"db/{n}" not in skript}
    assert fehlend == set()

def test_reihenfolge_wie_bisher():
    # provision < compliance-test < kalender-verbinden < post-sammelstelle < freigabe-eingang
    # < video-uebergabe < abrechnung-bruecke < angebot-versand (erste Fundstelle im Skript)
    ...

def test_abrechnung_bruecke_erst_ohne_rolle_dann_mit():
    # Skript enthaelt die Pruefung auf "Rolle abrechnung_dienst fehlt" VOR "create role abrechnung_dienst"
    ...

def test_ci_ruft_nur_noch_das_skript():
    wf = (ROOT / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8")
    assert "bash db/testdb-aufbauen.sh" in wf
    assert "-f db/provision.sql" not in wf
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest scripts/tests/test_testdb_aufbau.py -q`
Expected: FAIL (Datei `db/testdb-aufbauen.sh` fehlt)

- [ ] **Step 3: Implement `db/testdb-aufbauen.sh`**

Genau der heutige Block aus `tests.yml` (Erweiterungen; `provision.sql`; `compliance-test.sql`;
`kalender-verbinden.sql` mit `-v schema=sales_test -v besitzer=felix`; `post-sammelstelle.sql`,
`freigabe-eingang.sql` mit `-v schema=sales_test`; `video-uebergabe.sql` zweimal;
`abrechnung-bruecke.sql` erst ohne Rolle mit Prüfung der Meldung, dann Rolle `nologin` anlegen,
dann zweimal mit `-v besitzer=felix`; `angebot-versand.sql` zweimal), mit `psql "$1"` statt der
CI-Funktion. Kommentare aus dem CI-Block wandern mit.

- [ ] **Step 4: CI umstellen**

Schritt „Schema provisionieren“ wird:
`docker run --rm --network host -v "$GITHUB_WORKSPACE:/w" -w /w pgvector/pgvector:pg16 bash db/testdb-aufbauen.sh "postgresql://postgres:ci@localhost:5432/postgres"`.
`scripts/tests/test_testdb_aufbau.py` an die Liste der host-suite hängen.

- [ ] **Step 5: Run tests to verify they pass**

Run: `python -m pytest scripts/tests/test_testdb_aufbau.py -q` und `bash -n db/testdb-aufbauen.sh`
Expected: alle grün, keine Syntaxfehler. (Der echte Durchlauf gegen Postgres kommt in Task 6;
die CI läuft erst nach einem Push mit Felix' Ja.)

- [ ] **Step 6: Commit**

```bash
git add db/testdb-aufbauen.sh .github/workflows/tests.yml scripts/tests/test_testdb_aufbau.py
git commit -m "test(db): ein Aufbauskript fuer die Testdatenbank in CI und VM"
```

---

### Task 2: conftest biegt die Datenbank je Prozess um

**Files:**
- Create: `sales-mcp/tests/wegwerf.py`
- Modify: `sales-mcp/tests/conftest.py` (Kopf: Umbiegen vor jedem Import von `server`;
  `_TESTORDNER` je Worker)
- Test: `sales-mcp/tests/test_wegwerf.py`, `sales-mcp/tests/test_testsperre.py` (neue Wache)

**Interfaces:**
- Produces: `wegwerf.wegwerf_url(url: str, worker: str) -> str` (ersetzt nur den Datenbanknamen
  durch `test_<worker>`, behält Nutzer, Passwort, Port, Query; wirft `ValueError` mit einer
  Meldung **ohne** URL, wenn der Host nicht `127.0.0.1`, `localhost` oder `::1` ist);
  `wegwerf.worker() -> str` (`PYTEST_XDIST_WORKER` oder `"master"`).
- Produces: Umgebung `SALES_TEST_WEGWERF=1` schaltet das Umbiegen an; ohne den Schalter ändert sich
  nichts.

- [ ] **Step 1: Write the failing tests** `sales-mcp/tests/test_wegwerf.py` (kein DB-Zugriff)

```python
def test_wegwerf_url_ersetzt_nur_den_datenbanknamen():
    assert wegwerf_url("postgresql://postgres:pw@127.0.0.1:5432/test", "gw3") \
        == "postgresql://postgres:pw@127.0.0.1:5432/test_gw3"

def test_wegwerf_url_behaelt_query():
    assert wegwerf_url("postgresql://u:p@localhost:5432/test?sslmode=disable", "master") \
        == "postgresql://u:p@localhost:5432/test_master?sslmode=disable"

def test_wegwerf_url_ipv6_und_ohne_pfad():
    assert wegwerf_url("postgresql://u:p@[::1]:5432", "gw0").endswith("@[::1]:5432/test_gw0")

def test_wegwerf_url_fremder_host_bricht_ab_ohne_url():
    with pytest.raises(ValueError) as fehler:
        wegwerf_url("postgresql://u:geheim@192.168.178.65:54322/postgres", "gw0")
    assert "geheim" not in str(fehler.value) and "192.168" not in str(fehler.value)

def test_worker_ohne_xdist_ist_master(monkeypatch):
    monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)
    assert worker() == "master"
```

In `test_testsperre.py`:

```python
@pytest.mark.skipif(os.environ.get("SALES_TEST_WEGWERF") != "1", reason="nur im Wegwerf-Lauf")
def test_wegwerf_lauf_spricht_mit_eigener_datenbank():
    import server
    (z,) = server._q("select current_database() as db")
    assert z["db"] == f"test_{wegwerf.worker()}"
```

- [ ] **Step 2: Run test to verify it fails**

Einzeltest ohne Datenbank auf der VM (leicht, kein DB-Kontakt, kein `.env`):
```bash
git ls-files -co --exclude-standard -z | tar --null -T - -cf - | ssh offload-vm "rm -rf /tmp/sales-test-einzel && mkdir -p /tmp/sales-test-einzel && tar -x -C /tmp/sales-test-einzel"
ssh offload-vm "docker run --rm --network none -v /tmp/sales-test-einzel:/work -w /work/sales-mcp --entrypoint python sales-claw-sales-mcp:local -m pytest -q -p no:cacheprovider tests/test_wegwerf.py; rm -rf /tmp/sales-test-einzel"
```
Expected: FAIL (`ModuleNotFoundError: wegwerf`)

- [ ] **Step 3: Implement `wegwerf.py` und den conftest-Kopf**

`urllib.parse.urlsplit`/`urlunsplit`; Host aus `hostname`. Im conftest ganz oben (vor `import
medien`): mit Schalter `os.environ["SALES_DB_URL"] = wegwerf_url(...)`, bei `ValueError`
`pytest.exit(<meldung>, returncode=4)`. `_TESTORDNER` = `…/sales-mcp-test-dateien-<worker>`.

- [ ] **Step 4: Run tests to verify they pass**

Wie Step 2. Expected: `test_wegwerf.py` grün. Die Wache in `test_testsperre.py` wird übersprungen
(kein Schalter); sie läuft erst in Task 6 wirklich.

- [ ] **Step 5: Commit**

```bash
git add sales-mcp/tests/wegwerf.py sales-mcp/tests/conftest.py sales-mcp/tests/test_wegwerf.py sales-mcp/tests/test_testsperre.py
git commit -m "test: Wegwerf-Lauf biegt die Datenbank je xdist-Prozess um"
```

---

### Task 3: VM-Skript, Lebenslauf eines Wegwerf-Laufs (Vorprüfung, Reste, Wächter, Aufräumen)

**Files:**
- Create: `deploy/testlauf-vm.sh`
- Test: `scripts/tests/test_testlauf_vm.py` (fährt das echte Skript gegen Attrappen für `docker`
  in einem `tmp_path`-PATH, Muster wie `scripts/tests/test_smoke_ui_session_secret.py`)

**Interfaces:**
- Produces: `bash deploy/testlauf-vm.sh wegwerf <ordner> <lauf-id> <n> [pytest-args…]`.
  Einstellbar über Umgebung: `TESTLAUF_MAX_LAEUFE` (2), `TESTLAUF_MIN_FREI_MB` (2048),
  `TESTLAUF_ABBRUCH_FREI_MB` (1024), `TESTLAUF_DB_MEM` (768m), `TESTLAUF_DB_TMPFS` (512m),
  `TESTLAUF_PYTEST_MEM` (1536m), `TESTLAUF_MEMINFO` (/proc/meminfo, für Tests),
  `TESTLAUF_MESSPROTOKOLL` (leer = aus; sonst je 5 s eine Zeile `<epoch> <MemAvailable_MB>` plus
  `docker stats --no-stream` beider Container).
- Produces: Containernamen `sales-test-db-<id>` und `sales-test-py-<id>`.
- Consumes: nichts aus früheren Tasks (Aufbau und pytest-Start kommen in Task 4 an die markierte
  Stelle).

- [ ] **Step 1: Write the failing tests**

```python
def test_zu_wenig_speicher_ausgang_3(attrappe):      # MemAvailable 1500 MB -> 3, kein docker run
def test_belegt_bei_k_laeufen_ausgang_3(attrappe):   # docker ps liefert 2 db-Container wegwerf -> 3
def test_reste_nur_alte_eigener_art(attrappe):        # Labels start=jetzt-4h -> rm -f; jetzt-1h -> bleibt;
                                                      # art=echt alt -> bleibt
def test_aufraeumen_bei_exit(attrappe):               # nach Ende: rm -f beider Namen, Ordner weg
def test_waechter_bricht_ab(attrappe):                # meminfo faellt auf 900 MB -> Ausgang 7,
                                                      # Ausgabe enthaelt "Speicher-Waechter", rm -f beider
def test_db_container_ohne_port_mit_tmpfs_und_deckel(attrappe):
    lauf = attrappe.docker_aufrufe("run")[0]
    assert "--tmpfs" in lauf and "--memory" in lauf
    assert not any(a in lauf for a in ("-p", "--publish", "--env-file"))
    assert "--network" not in lauf or "bridge" in lauf
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest scripts/tests/test_testlauf_vm.py -q` (am PC, Git Bash im PATH)
Expected: FAIL (Skript fehlt)

- [ ] **Step 3: Implement den Lebenslauf in `deploy/testlauf-vm.sh`**

Reihenfolge: Speicher prüfen → laufende Wegwerf-Läufe zählen → Reste (Label `sales-test.start`
älter 3 h, Ordner `/tmp/sales-test-*` per `find -mmin +180`) → `trap aufraeumen EXIT INT TERM HUP`
→ Postgres starten (Labels, `--tmpfs /var/lib/postgresql/data:size=$TESTLAUF_DB_TMPFS`,
`--memory`, `-v <ordner>:/work:ro`, Zufallspasswort per `openssl rand -hex 16`,
`-c fsync=off -c synchronous_commit=off -c full_page_writes=off`) → `pg_isready` per
`docker exec`, höchstens 60 s → Wächter als Hintergrundschleife → **[Task 4: Aufbau, Abbild,
pytest]** → Ausgang. Wächter-Abbruch schreibt eine Markierungsdatei, damit der Ausgang 7 statt des
pytest-Codes zurückkommt.

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest scripts/tests/test_testlauf_vm.py -q` und `bash -n deploy/testlauf-vm.sh`
Expected: grün

- [ ] **Step 5: Commit**

```bash
git add deploy/testlauf-vm.sh scripts/tests/test_testlauf_vm.py
git commit -m "test(lauf): Wegwerf-Lauf auf der VM mit Vorpruefung, Waechter und Aufraeumen"
```

---

### Task 4: Testabbild, Vorlage-Datenbank und pytest-Aufruf

**Files:**
- Create: `sales-mcp/Dockerfile.test`
- Modify: `deploy/testlauf-vm.sh` (die markierte Stelle aus Task 3)
- Test: `scripts/tests/test_testlauf_vm.py` (weitere Tests)

**Interfaces:**
- Consumes: `db/testdb-aufbauen.sh <url>` (Task 1), Umgebung `SALES_TEST_WEGWERF=1` (Task 2),
  Containernamen und Attrappe aus Task 3.
- Produces: Abbild `sales-mcp-test:<hash12>`; Datenbanken `vorlage`, `test_master`,
  `test_gw0 … test_gw<n-1>`.

- [ ] **Step 1: Write the failing tests**

```python
def test_abbild_tag_aus_hash_der_drei_dateien(attrappe):  # Tag = sha256(req+Dockerfile+Dockerfile.test)[:12]
def test_abbild_nur_bauen_wenn_tag_fehlt(attrappe):       # images -q liefert ID -> kein docker build
def test_bau_gedeckelt(attrappe):                          # build-Aufrufe mit DOCKER_BUILDKIT=0 und --memory 1g
def test_aufbau_ueber_skript_in_db_container(attrappe):    # docker exec ... bash /work/db/testdb-aufbauen.sh .../vorlage
def test_je_worker_eine_datenbank(attrappe):               # n=3 -> create database test_master, test_gw0..2 template vorlage
def test_aufbau_scheitert_ausgang_6(attrappe):             # exec von testdb-aufbauen.sh liefert 1 -> 6, kein pytest-run
def test_pytest_umgebung_nur_erlaubte_namen(attrappe):
    lauf = attrappe.docker_aufrufe("run")[1]
    namen = {e.split("=", 1)[0] for e in attrappe.env_argumente(lauf)}
    assert namen == {"SALES_DB_URL", "SALES_DB_SCHEMA", "SALES_TEST_WEGWERF",
                     "SALES_TEST_AUFTRAG_STANDIN", "SALES_TEST_ABRECHNUNG_BRUECKE",
                     "PYTHONDONTWRITEBYTECODE"}
    assert "--env-file" not in lauf
    assert "--network" in lauf and "container:sales-test-db-" in " ".join(lauf)
def test_n_null_ohne_dist(attrappe):                       # n=0 -> "-n 0", kein "--dist"
def test_n_vier_mit_loadfile(attrappe):                    # n=4 -> "-n 4 --dist loadfile"
def test_pytest_code_wird_durchgereicht(attrappe):         # pytest-run liefert 1 -> Ausgang 1
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest scripts/tests/test_testlauf_vm.py -q`
Expected: die neuen Tests FAIL

- [ ] **Step 3: Implement `Dockerfile.test` und den Mittelteil des VM-Skripts**

`Dockerfile.test`: `ARG BASIS` / `FROM ${BASIS}` / `RUN pip install --no-cache-dir pytest-xdist==<neueste 3.x, fest>`.
Bau in zwei Schritten: Basis aus `sales-mcp/Dockerfile` als `sales-mcp-testbasis:<hash12>`,
dann `Dockerfile.test` mit `--build-arg BASIS=…`. `sales-mcp-test:*`- und
`sales-mcp-testbasis:*`-Tags älter als 7 Tage entfernen. pytest-Aufruf:
`python -m pytest -q -p no:cacheprovider -n <n> [--dist loadfile] <args>` mit `-v <ordner>:/work
-w /work/sales-mcp`, Labels, `--memory $TESTLAUF_PYTEST_MEM`, URL
`postgresql://postgres:<pw>@127.0.0.1:5432/test`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest scripts/tests/test_testlauf_vm.py -q`
Expected: grün

- [ ] **Step 5: Commit**

```bash
git add sales-mcp/Dockerfile.test deploy/testlauf-vm.sh scripts/tests/test_testlauf_vm.py
git commit -m "test(lauf): Testabbild aus dem Arbeitsbaum, Datenbank je xdist-Prozess"
```

---

### Task 5: Echter Lauf und das Laufskript am PC

**Files:**
- Modify: `deploy/testlauf-vm.sh` (Modus `echt`)
- Create: `scripts/testlauf.sh`
- Test: `scripts/tests/test_testlauf_vm.py`, `scripts/tests/test_testlauf.py` (Attrappe für `ssh`,
  die den Befehl lokal in `bash -c` ausführt und mitschreibt)

**Interfaces:**
- Consumes: `deploy/testlauf-vm.sh wegwerf …` (Task 3/4).
- Produces: `bash deploy/testlauf-vm.sh echt <ordner> <lauf-id> [pytest-args…]`;
  `bash scripts/testlauf.sh [--echt] [-n N] [--] [pytest-args…]` mit Vorgabe `-n 4`, Lauf-ID
  `<YYYYmmddHHMMSS>-<8 Zeichen [a-z0-9] zufällig>`, Zielordner `/tmp/sales-test-<id>`.

- [ ] **Step 1: Write the failing tests**

```python
# test_testlauf_vm.py
def test_echt_belegt_bei_echtem_lauf(attrappe):          # Container art=echt -> 3
def test_echt_belegt_bei_altem_pytest_container(attrappe):# unbeschrifteter Container mit "pytest" im Command -> 3
def test_echt_ignoriert_wegwerf_laeufe(attrappe):         # nur art=wegwerf laeuft -> startet
def test_echt_wie_heute(attrappe):
    lauf = attrappe.docker_aufrufe("run")[0]
    assert "sales-claw-sales-mcp:local" in lauf and "sales-claw_default" in lauf
    assert "-n" not in lauf and "sales-test.art=echt" in " ".join(lauf)
def test_echt_envdatei_nur_url_und_schema_und_weg_danach(attrappe):
    # <ordner>.env hat genau SALES_DB_URL= und SALES_DB_SCHEMA=sales_test, Modus 600, nach Ende geloescht

# test_testlauf.py
def test_argumente_mit_leerzeichen(ssh_attrappe):         # -k "a and b" kommt als ein Argument an
def test_lauf_ids_eindeutig(ssh_attrappe):                 # zwei Aufrufe in derselben Sekunde -> verschiedene IDs
def test_echt_schalter_waehlt_modus(ssh_attrappe):         # --echt -> "testlauf-vm.sh echt"
def test_vorgabe_vier_prozesse(ssh_attrappe):              # ohne -n -> "wegwerf <ordner> <id> 4"
def test_ausgangscode_der_vm_kommt_durch(ssh_attrappe):    # VM-Skript endet mit 3 -> testlauf.sh endet mit 3
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest scripts/tests/test_testlauf_vm.py scripts/tests/test_testlauf.py -q`
Expected: die neuen Tests FAIL

- [ ] **Step 3: Implement Modus `echt` und `scripts/testlauf.sh`**

`echt`: Ablauf des heutigen `run-tests.sh` (Spec Abschnitt 3, „Das heutige Laufskript“) mit Labels
und erweiterter Sperre. `testlauf.sh`: `git rev-parse --show-toplevel`,
`git ls-files -co --exclude-standard -z | tar … | ssh -o BatchMode=yes offload-vm …`, dann
`ssh -o BatchMode=yes offload-vm "bash /tmp/sales-test-<id>/deploy/testlauf-vm.sh <modus> …"` mit
`printf ' %q'` für die Argumente.

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest scripts/tests -q -k "testlauf or testdb"`
Expected: grün

- [ ] **Step 5: Commit**

```bash
git add deploy/testlauf-vm.sh scripts/testlauf.sh scripts/tests/test_testlauf_vm.py scripts/tests/test_testlauf.py
git commit -m "test(lauf): echter Lauf wie bisher, Laufskript am PC"
```

---

### Task 6: Erster echter Wegwerf-Lauf auf der VM und Nacharbeit an der Suite

**Vorher: Felix' Ja einholen** („erster Wegwerf-Lauf auf der VM, seriell, rund 10–20 Minuten,
höchstens 2,3 GB“). Vorher in `C:\Users\User\Desktop\secondbrain\00_Meta\002_Koordination_Live.md`
claimen und den Claim committen (nur `git add <pfad>`, nie `commit -a`).

**Files:**
- Modify: nur Tests, die unter xdist kollidieren (Kandidaten: `create role` in Tests, Schreiben in
  den Arbeitsbaum `/work`), je mit Namen je Worker oder `@pytest.mark.xdist_group`.

- [ ] **Step 1: Seriell laufen lassen**

Run: `bash scripts/testlauf.sh -n 0`
Expected: Ausgang 0 oder dieselben Fehlschläge wie die CI auf demselben Stand (CI 15.12.: 9085
bestanden, 72 übersprungen, 0 rot). `test_termin_akte.py` und `test_belegungen.py` grün.
`test_wegwerf_lauf_spricht_mit_eigener_datenbank` läuft und ist grün.

- [ ] **Step 2: Mit `-n 2` laufen lassen**

Run: `bash scripts/testlauf.sh -n 2`
Expected: dieselbe Liste der Fehlschläge wie Step 1. Neue Fehlschläge sind Kollisionen; jede wird
in einem eigenen Commit behoben (Name je Worker oder `xdist_group`), dann Step 2 wiederholen.

- [ ] **Step 3: Nach dem Lauf prüfen, dass nichts liegen bleibt**

Run: `ssh offload-vm "docker ps -a --filter label=sales-test.art=wegwerf -q; ls -d /tmp/sales-test-* 2>/dev/null"`
Expected: leer

- [ ] **Step 4: Commit** (je Kollision, z. B.)

```bash
git add sales-mcp/tests/<datei>.py
git commit -m "test: <datei> kollidiert nicht mehr unter xdist"
```

---

### Task 7: Messung und Vorgaben festlegen

**Vorher: Felix' Ja einholen** (belastet die VM rund eine Stunde). Claim in der Koordinationsdatei
wie in Task 6.

**Files:**
- Create: `docs/operations/2026-12-<tt>-testlauf-messung.md`
- Modify: `deploy/testlauf-vm.sh` und `scripts/testlauf.sh` (Vorgaben `K`, `N`, Deckel aus der
  Messung), passende Tests in `scripts/tests/test_testlauf*.py`

- [ ] **Step 1: Messreihe**

Jeder Lauf mit `TESTLAUF_MIN_FREI_MB=3072` und `TESTLAUF_MESSPROTOKOLL=/tmp/sales-test-mess-<stufe>.log`:
`-n 0`, `-n 2`, `-n 4`, `-n 6`, `-n 8` (je `--dist loadfile`), der beste Wert einmal mit
`--dist load`, dann zwei Läufe gleichzeitig mit dem besten `N`. Obergrenze während der Messung:
Summe aller Deckel plus tmpfs ≤ 2,5 GB. Stufen darüber entfallen und werden als „nicht gemessen,
zu wenig Speicher“ notiert. Bricht der Wächter ab (Ausgang 7), wird das ebenfalls notiert.

- [ ] **Step 2: Messbericht schreiben**

Tabelle je Stufe: Dauer (Wanduhr), bestanden/rot/übersprungen, niedrigstes `MemAvailable`,
Spitze `docker stats` je Container. Daneben: echter Lauf 75 Minuten (Erfahrungswert, als solcher
markiert, oder frische Zahl, falls ohnehin ein echter Lauf anstand), CI 7:20.

- [ ] **Step 3: Vorgaben setzen**

`N` = schnellste Stufe, bei der `MemAvailable` über 1024 MB blieb; `K` = Läufe mit diesem `N`,
die gleichzeitig unter derselben Bedingung passen (mindestens 1). Deckel = gemessene Spitze plus
25 %. Tests für die Vorgaben anpassen.

- [ ] **Step 4: Run tests**

Run: `python -m pytest scripts/tests -q -k "testlauf or testdb"`
Expected: grün

- [ ] **Step 5: Commit**

```bash
git add docs/operations/2026-12-*-testlauf-messung.md deploy/testlauf-vm.sh scripts/testlauf.sh scripts/tests/test_testlauf*.py
git commit -m "docs(tests): Messung Wegwerf-Lauf, Vorgaben fuer Prozesse und Laeufe"
```

---

### Task 8: Doku

**Files:**
- Modify: `docs/03_RUNBOOK.md` (Abschnitt „Testsuite“), `docs/02_ARCHITECTURE.md`
  (Testrezept, „NIE zwei Läufe parallel“), `README.md` (Testaufruf)

- [ ] **Step 1: Texte anpassen**

Zwei Laufarten: Alltag `bash scripts/testlauf.sh` (Wegwerf, parallel, ohne `.env`); vor dem
Ausrollen `bash scripts/testlauf.sh --echt` (seriell, gesperrt, `sales_test` als `sales_app`).
„Nie zwei Läufe parallel“ gilt nur noch für den echten Lauf. Ausgangscodes 3, 6, 7 erklärt.
Offener Punkt: `sales_test` ist veraltet (Spalte `kalender_termine.beschreibung`, Eigentümer
`kalender_quellen`), Reparatur braucht eine Admin-Migration mit eigenem Ja.

- [ ] **Step 2: Prüfen**

Run: `grep -n "sales-mcp:dev python -m pytest" docs/03_RUNBOOK.md docs/02_ARCHITECTURE.md README.md`
Expected: keine Treffer mehr ohne Hinweis auf `scripts/testlauf.sh`

- [ ] **Step 3: Commit**

```bash
git add docs/03_RUNBOOK.md docs/02_ARCHITECTURE.md README.md
git commit -m "docs(tests): Wegwerf-Lauf im Alltag, echter Lauf vor dem Ausrollen"
```

---

## Nach dem Plan (nicht Teil der Tasks)

- Zusammenführen nach `feat/stufe-1-fundament` und Pushen nur mit Felix' Ja; erst dann läuft die
  CI mit dem neuen Aufbauskript.
- WORKBOARD-Claim `cc-sales-testschema` schließen, Koordinations-Claims der VM schließen.
- Sessions mit eigenen `run-tests.sh`-Kopien können für neue Pläne auf `scripts/testlauf.sh`
  wechseln.
