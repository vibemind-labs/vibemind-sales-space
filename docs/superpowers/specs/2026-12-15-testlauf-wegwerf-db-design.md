# Testläufe mit eigener Wegwerf-Datenbank je Lauf

Stand: 2026-12-15 · Entscheidung Felix: **Weg B** (Wegwerf-Datenbank im Alltag, echter Lauf gegen
`sales_test` vor dem Ausrollen) · Zweig `cc/sales-testschema` · nur Entwurf, nichts gebaut.

## Worum es geht

Die Suite (rund 9.100 Tests in 272 Dateien) läuft heute auf der VM `offload-vm` seriell gegen das
**eine** Schema `sales_test` in der produktiven Supabase (`debian-supabase-db-1`), als Rolle
`sales_app`. Ein Lauf dauert rund 75 Minuten. Weil alle Läufe dieses Schema teilen, darf nur einer
zur Zeit laufen, und andere Sessions warten.

Ziel: Läufe sollen sich nicht mehr gegenseitig sperren und deutlich schneller fertig werden.

### Was die Erkundung gezeigt hat

- **GitHub-CI läuft dieselbe Suite in 7:20 Minuten**, seriell, gegen eine leere
  `pgvector/pgvector:pg16` (Lauf 49501691529, 15.12.: 9085 bestanden, 72 übersprungen). Die VM
  braucht das Zehnfache. Der größte Hebel ist also die Datenbank, nicht die Parallelität. Warum die
  echte Supabase so langsam ist, ist nicht gemessen; die Messung unten zeigt, wie viel davon bleibt.
- **Ein eigenes Schema `sales_test_<id>` wäre teuer.** `sales_test` steht hart an 699 Stellen in
  186 Testdateien (`truncate sales_test.leads`, `sales_test.<tabelle>` in Zusicherungen) und in
  190 Zeilen `os.environ["SALES_DB_SCHEMA"] = "sales_test"`. Dazu prüft Produktcode an 6 Stellen
  ausdrücklich auf `sales`/`sales_test` (`auftrag_abholer.ERLAUBTE_SCHEMAS`,
  `auftrag_bote.ERLAUBTE_SCHEMAS`, `freigabe_bote.ERLAUBTE_SCHEMAS`, `server._AUFTRAG_SCHEMAS`,
  `ui.py`/`ui_freigabe_agenten.py` Freigabe-Recht, `sperrliste.py` → `compliance_test`).
- **`sales_app` darf in der echten Datenbank keine Schemas anlegen** (`provision.sql`:
  `nocreatedb nocreaterole`, keine DDL). Schemas je Lauf in der Supabase bräuchten eine
  Rechteänderung an der Prod-DB.
- **Die Tests verbinden fast nur über `server.pool`** (358 Stellen). `server.py` liest
  `SALES_DB_URL` und `SALES_DB_SCHEMA` beim Import und setzt `search_path=<schema>,extensions`.
  Wer die URL vor dem ersten Import von `server` umstellt, stellt die ganze Suite um.
- **Ports sind unkritisch** (alle Testserver binden Port 0). **Geteilt** sind nur:
  der feste Testordner `<tmp>/sales-mcp-test-dateien` in `tests/conftest.py` und Rollen (in
  Postgres gelten Rollen für den ganzen Server, nicht je Datenbank).
- **Die VM**: 12 Kerne, 19 GB RAM, davon nur rund **3 GB frei**. `pgvector/pgvector:pg16` liegt
  dort schon. Neue Docker-Netze sind auf der VM nicht mehr möglich (Adressbereiche voll).
- **`pytest-xdist` ist nicht im Image** (`sales-mcp/requirements.txt`).

## Ziele

1. Ein Alltags-Lauf („Wegwerf-Lauf“) bekommt eine **eigene, frisch aufgebaute Postgres** auf der VM
   und fasst die echte Supabase nicht an.
2. Mehrere Wegwerf-Läufe (verschiedene Sessions) laufen **gleichzeitig**, begrenzt nur durch den
   Speicher der VM.
3. Innerhalb eines Laufs verteilt **`pytest-xdist`** die Tests auf mehrere Prozesse.
4. Der **echte Lauf** gegen `sales_test` als `sales_app` bleibt möglich, genau wie heute (seriell,
   mit Sperre), für die Prüfung vor dem Ausrollen.
5. **Messung vorher und nachher**, mit Zahlen im Repo.

## Nicht-Ziele

- Keine Änderung an der Prod-DB, an `sales_test`, an Rechten oder Rollen der Supabase.
- Keine Änderung am Produktcode und an den 699 Stellen `sales_test.` in den Tests.
- Das veraltete `sales_test` (fehlende Spalte `kalender_termine.beschreibung`, `sales_app` nicht
  Eigentümer von `kalender_quellen`) wird hier **nicht** repariert. Das braucht eine
  Migration als Admin mit eigenem Ja; bis dahin bleiben `test_termin_akte.py` und
  `test_belegungen.py` im echten Lauf rot. Im Wegwerf-Lauf sind sie grün, weil das Schema
  jedes Mal frisch entsteht.
- Kein xdist in der GitHub-CI (sie ist mit 7:20 schnell genug); die CI soll aber dasselbe
  Aufbauskript benutzen (siehe unten).
- Keine Testläufe am Windows-PC.

## Anti-Ziele (wäre ein Fehlschlag, auch wenn es technisch läuft)

- Ein Wegwerf-Lauf erreicht irgendwie die echte Datenbank (falsche URL, geerbte `.env`).
- Ein Lauf drückt der VM den Speicher weg, und der OOM-Killer trifft produktive Container.
- Abgebrochene Läufe hinterlassen Container, Daten oder Ordner, die niemand wegräumt.
- Die Suite wird nur unter xdist grün oder nur seriell grün; beide Wege müssen dieselben Tests
  bestehen.
- Das Aufbauskript der CI und das der VM laufen auseinander.

## Wege (Approaches)

| Weg | Inhalt | Für | Gegen |
|---|---|---|---|
| A | Nur noch Wegwerf-Datenbank | schnell, parallel, keine Prod-DB im Spiel | Rechtefehler der echten Supabase (Grants für `sales_app`, echte Marketing-Funktionen) fallen nicht mehr auf |
| **B (gewählt)** | Wegwerf-Datenbank im Alltag, vor dem Ausrollen ein echter Lauf wie heute | schnell im Alltag; die echten Rechte werden vor jedem Ausrollen trotzdem geprüft | zwei Laufarten, die echte bleibt langsam und gesperrt |
| C | Eigene Schemas je Lauf in der echten Supabase | nah an der Produktion | Rechteänderung an der Prod-DB, Umbau von 699 Teststellen und 6 Produktstellen, Reste in der Prod-DB nach Abbruch |

Felix hat am 15.12. **B** gewählt.

Innerhalb von B hat dieser Entwurf zwei Unterentscheidungen getroffen (Claudes Wahl, korrigierbar):

- **Je xdist-Prozess eine eigene Datenbank, nicht ein eigenes Schema.** In jeder Datenbank heißt
  das Schema weiter `sales_test`, dazu `compliance_test`, `extensions` und (Standin) `auftrag`.
  Damit ändert sich keine der 699 Teststellen und keine Produktstelle; nur die Datenbank in
  `SALES_DB_URL` wechselt. Die Datenbanken entstehen per `create database … template vorlage`
  aus einer einmal aufgebauten Vorlage (Dateikopie, Sekundenbruchteile).
- **Die Wegwerf-Postgres läuft auf der VM, nicht am PC.** Dort liegen Image, Testabbild und der
  heutige Ablauf; am PC ist der Speicher des Wirts ohnehin knapp.

## Entwurf

### 1. Ein Aufbauskript für CI und VM: `db/testdb-aufbauen.sh`

Bekommt eine psql-URL auf eine **leere** Datenbank (als Eigentümer/Superuser) und spielt genau das
ein, was heute als Block in `.github/workflows/tests.yml` steht, in derselben Reihenfolge:
Erweiterungen (`vector`; `pgcrypto` und `pg_trgm` in `extensions`), `provision.sql`,
`compliance-test.sql`, `kalender-verbinden.sql` (`schema=sales_test`, `besitzer=felix`),
`post-sammelstelle.sql`, `freigabe-eingang.sql`, `video-uebergabe.sql` (zweimal),
`abrechnung-bruecke.sql` (erst ohne Rolle → muss an „Rolle abrechnung_dienst fehlt“ scheitern,
dann Rolle `nologin` anlegen, dann zweimal), `angebot-versand.sql` (zweimal).

Die CI ruft danach nur noch dieses Skript auf (psql weiter aus dem `pgvector`-Image). So kann
ein neues SQL-Skript nur noch an einer Stelle vergessen werden.

### 2. Ein Testabbild aus dem eigenen Arbeitsbaum: `sales-mcp/Dockerfile.test`

Das Testabbild entsteht aus dem **Dockerfile und der `requirements.txt` des Arbeitsbaums**, nicht
aus dem ausgerollten `sales-claw-sales-mcp:local` (Claudes Wahl nach der Prüfung: sonst testet ein
Zweig, der Abhängigkeiten ändert, neuen Code mit alten Abhängigkeiten, anders als die CI).
`Dockerfile.test` baut auf dem Produktions-Dockerfile auf (mehrstufig oder `FROM` eines vorher
gebauten Zwischen-Tags) und legt nur eine **feste** `pytest-xdist`-Version dazu. Tag
`sales-mcp-test:<hash>`, wobei der Hash über `requirements.txt`, `Dockerfile` und
`Dockerfile.test` geht. Gebaut wird nur, wenn es den Tag noch nicht gibt, und nur gedeckelt
(`docker build --memory` bzw. ohne BuildKit-Parallelität; auf der VM hat ein ungedeckelter Build
schon Swap-Not ausgelöst). Alte `sales-mcp-test:*`-Tags älter als 7 Tage räumt das Laufskript
weg. Das Produktions-Image und `requirements.txt` bleiben unverändert; der Code kommt wie heute
über das eingehängte `/work`.

### 3. Das Laufskript: `scripts/testlauf.sh` (Git Bash am PC)

```
bash scripts/testlauf.sh [--echt] [-n N] [pytest-Argumente …]
```

**Wegwerf-Lauf (Vorgabe):**

1. **Vorprüfung auf der VM:** verfügbarer Speicher (`MemAvailable`) unter der Schwelle → Abbruch
   mit Code 3 und Meldung. Laufen schon `K` Wegwerf-Läufe (Container mit Label
   `sales-test.art=wegwerf`, Rolle `db`) → Abbruch mit Code 3 („BELEGT“). `K` und die Schwelle
   legt die Messung fest (Startwert `K=2`, Schwelle 2 GB).
2. **Reste wegräumen:** Container mit Label `sales-test.art=wegwerf`, die älter als 3 Stunden
   sind, und Ordner `/tmp/sales-test-*`, die älter als 3 Stunden sind.
3. **Lauf-ID** aus Zeit und Zufall. Arbeitsbaum per `git ls-files -co --exclude-standard | tar`
   nach `/tmp/sales-test-<id>` (wie heute, also auch Uncommittetes für rote TDD-Läufe).
4. **Postgres starten:** `pgvector/pgvector:pg16`, Name `sales-test-db-<id>`, Labels
   (`sales-test.art=wegwerf`, `sales-test.lauf=<id>`, `sales-test.rolle=db`),
   im vorhandenen Docker-Standardnetz `bridge` (kein neues Netz, **kein veröffentlichter Port**;
   so haben die Tests wie in der CI DNS und Netz nach außen; Claudes Wahl nach der Prüfung statt
   `--network none`, damit netzabhängige Tests sich wie in der CI verhalten), Daten auf `--tmpfs`,
   `--memory`-Deckel,
   `-c fsync=off -c synchronous_commit=off -c full_page_writes=off`, Passwort zufällig je Lauf.
   Warten auf `pg_isready`.
5. **Aufbauen:** `db/testdb-aufbauen.sh` gegen die Datenbank `vorlage`, danach
   `create database test_gw0 … test_gw<N-1>` und `test_master` aus `template vorlage`.
6. **Tests:** Container aus `sales-mcp-test:local`, `--network container:sales-test-db-<id>`
   (teilt das Netz der Postgres, erreicht sie über `127.0.0.1:5432`, kein neues Docker-Netz),
   `--memory`-Deckel, eigene Labels (`sales-test.rolle=pytest`). Umgebung **nur**:
   `SALES_DB_URL=postgresql://postgres:<pw>@127.0.0.1:5432/test`, `SALES_DB_SCHEMA=sales_test`,
   `SALES_TEST_WEGWERF=1`, `SALES_TEST_AUFTRAG_STANDIN=1`, `SALES_TEST_ABRECHNUNG_BRUECKE=1`,
   `PYTHONDONTWRITEBYTECODE=1`. **Keine** `~/sales-claw/.env`. Aufruf
   `python -m pytest -q -p no:cacheprovider -n N --dist loadfile …`.
7. **Aufräumen** per `trap … EXIT` im VM-seitigen Teil: beide Container `rm -f`, Ordner weg.
   Weil die Daten auf tmpfs liegen, bleibt nach `rm -f` nichts zurück. Läuft der VM-seitige Teil
   per `ssh` und bricht `ssh` ab, greift Schritt 2 beim nächsten Lauf.

**Das heutige Laufskript** liegt nicht im Repo, sondern je Session in deren Arbeitsbaum, z. B.
`wt-sales-terminbestaetigung/.superpowers/sdd/2026-12-15-terminbestaetigung-entwurf/run-tests.sh`.
Es prüft per `ssh offload-vm "docker ps --format '{{.Names}} {{.Command}}' | grep -q pytest"`
auf fremde Läufe (dann Code 3, „BELEGT“), kopiert den Arbeitsbaum per
`git ls-files -co --exclude-standard -z | tar` nach `/tmp/<ziel>`, schreibt eine
`/tmp/<ziel>.env` mit `umask 077` aus der Zeile `SALES_DB_URL=` der `~/sales-claw/.env` plus
`SALES_DB_SCHEMA=sales_test` und startet
`docker run --rm --network sales-claw_default --env-file <ziel>.env -e PYTHONDONTWRITEBYTECODE=1
-v <ziel>:/work -w /work/sales-mcp --entrypoint python sales-claw-sales-mcp:local -m pytest -q
-p no:cacheprovider …`. `scripts/testlauf.sh` ersetzt diese Kopien für alle neuen Pläne; die
bestehenden Kopien bleiben, wo sie sind, und laufen mit ihren Plänen aus.

**Echter Lauf (`--echt`):** genau dieser Ablauf, ins Repo übernommen: Sperre (kein anderer echter Lauf,
erkannt am Label `sales-test.art=echt` **und** an unbeschrifteten `pytest`-Containern alter
Skripte), nur `SALES_DB_URL` aus `~/sales-claw/.env`, `SALES_DB_SCHEMA=sales_test`, seriell, ohne
xdist. Mit Label `sales-test.art=echt`.

Verträglichkeit mit alten Skripten: Die Session-Skripte von heute (`grep pytest` in `docker ps`)
sehen einen laufenden Wegwerf-Lauf als „BELEGT“ und warten. Das ist harmlos und endet, sobald
die alten Pläne auslaufen (Claudes Wahl: nichts verstecken, um die alten Skripte zu täuschen). Umgekehrt achtet der
Wegwerf-Lauf nicht auf fremde echte Läufe, denn er teilt nichts mit ihnen.

### 4. `tests/conftest.py`

Ganz oben, bevor irgendein Test `server` importiert:

- Ist `SALES_TEST_WEGWERF=1` gesetzt: Host in `SALES_DB_URL` muss `127.0.0.1` oder `localhost`
  sein, sonst `pytest.exit` mit klarer Meldung (Schutz gegen eine geerbte echte URL). Dann wird
  der Datenbankname ersetzt durch `test_<worker>` (`PYTEST_XDIST_WORKER`, ohne xdist `master`).
- Ohne den Schalter ändert sich nichts (CI und echter Lauf verhalten sich wie heute).
- Der Testordner heißt künftig `sales-mcp-test-dateien-<worker>`, damit sich Prozesse eines
  Laufs nicht gegenseitig die Medien- und Berichtsordner leeren.

Eine Wache in `tests/test_testsperre.py` hält fest: Mit Schalter und fremdem Host bricht die
Suite ab; mit Schalter zeigt `server.pool` auf `test_<worker>`.

### 5. Geteilte Dinge innerhalb eines Laufs

- **Rollen** gelten für den ganzen Postgres-Server. `test_abrechnung_bruecke_sql.py` legt in einer
  zurückgerollten Transaktion `abr_test_fremd` an; zwei Prozesse gleichzeitig blockieren sich
  dort kurz, statt zu scheitern. Der Bau prüft alle `create role` in Tests und gibt sonst einen
  Namen je Prozess oder eine `xdist_group`.
- **Dateien im eingehängten Arbeitsbaum `/work`:** Der Bau sucht Tests, die in den Arbeitsbaum
  schreiben (nicht ins Temp-Verzeichnis), und biegt sie auf den Ordner je Prozess um.
- **Umgebungsvariablen** gelten je Prozess, Ports sind frei gewählt (Port 0): kein Handlungsbedarf.
- **`--dist loadfile`** als Vorgabe: Viele Dateien setzen Umgebung und Modulzustand beim Import;
  ganze Dateien bleiben so in einem Prozess. Die Messung vergleicht mit `--dist load`.

### 6. Messung

Vorher:

- Echter Lauf heute: 75 Minuten (Erfahrungswert aus den Sessions). Der Bau holt eine frische Zahl
  nur, wenn sowieso ein echter Lauf ansteht (er sperrt `sales_test` 75 Minuten); sonst gilt der
  Erfahrungswert, ausgewiesen als solcher.
- CI heute: 7:20 Minuten (Suite-Schritt), 9085 bestanden, 72 übersprungen.

**Schutz der VM während der Messung** (Claudes Wahl nach der Prüfung): Die VM ist produktiv. Vor
der Messung wird der VM-Eingriff in `secondbrain/00_Meta/002_Koordination_Live.md` geclaimt (laut
globaler Regel für maschinenweite Arbeit). Feste Obergrenze **während** der Messung, unabhängig
vom Ergebnis: Summe aller `--memory`-Deckel plus tmpfs höchstens 2,5 GB; jeder Messlauf startet
nur bei `MemAvailable` ≥ 3 GB; ein Wächter im Laufskript beendet den Lauf (`docker rm -f`),
sobald `MemAvailable` unter 1 GB fällt, und hält das im Messprotokoll fest. Stufen, die die
Obergrenze sprengen würden (z. B. `-n 8` oder zwei Läufe gleichzeitig), entfallen und werden als
„nicht gemessen, zu wenig Speicher“ notiert. Die Messung braucht vor ihrem Start ein eigenes Ja
von Felix, weil sie die VM rund eine Stunde belastet.

Nachher, alles auf der VM, Wegwerf-Lauf:

| Lauf | gemessen |
|---|---|
| seriell (`-n 0`) | Dauer, bestanden/fehlgeschlagen/übersprungen, Speicherspitze |
| `-n 2`, `-n 4`, `-n 6`, `-n 8`, je `--dist loadfile` | dasselbe |
| bester Wert mit `--dist load` | dasselbe |
| zwei Läufe gleichzeitig mit dem gewählten `N` | Dauer beider, Speicherspitze |

Speicherspitze: `MemAvailable` der VM und `docker stats` beider Container, alle 5 Sekunden
mitgeschrieben. Daraus folgen die Vorgaben: `N` = schnellster Wert, bei dem `MemAvailable` über
1 GB bleibt; `K` = wie viele Läufe mit diesem `N` gleichzeitig unter derselben Bedingung passen.
Ergebnis nach `docs/operations/2026-12-<tt>-testlauf-messung.md`.

Erfolg: Der Wegwerf-Lauf besteht dieselben Tests wie die CI (gleiche Liste der Fehlschläge,
im Idealfall keine), seriell und parallel. Die Dauer liegt bei einem Bruchteil der 75 Minuten.

### 7. Doku

- `docs/03_RUNBOOK.md`, Abschnitt Testsuite: zwei Laufarten, wann welche (Alltag vs. vor dem
  Ausrollen), Aufruf von `scripts/testlauf.sh`.
- `docs/02_ARCHITECTURE.md`, Testrezept: Verweis auf das Skript; „nie zwei Läufe parallel“ gilt
  nur noch für den echten Lauf.

## Was dem Bau überlassen ist

- Genaue `--memory`-Werte (aus der Messung), Startwerte `K=2`, Schwelle 2 GB.
- Feste `pytest-xdist`-Version (aktuelle stabile zum Bauzeitpunkt).
- Ob `scripts/testlauf.sh` den VM-seitigen Teil als eigenes Skript (`deploy/testlauf-vm.sh`)
  hinüberkopiert oder als Here-Doc schickt.
- Wie die Speicherspitze mitgeschrieben wird.

## Offen außerhalb dieses Entwurfs

- `sales_test` auf der VM gegen die Migrationen nachziehen (Admin, eigenes Ja). Danach sind
  `test_termin_akte.py` und `test_belegungen.py` auch im echten Lauf grün.
- Warum die echte Supabase zehnmal langsamer ist, wird hier nicht untersucht.
