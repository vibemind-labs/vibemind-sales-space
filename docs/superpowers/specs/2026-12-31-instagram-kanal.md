# Instagram als siebter Kanal

Stand 31.12.2026. Stufe 1 (Reels nach Freigabe posten) ist gebaut, aber nicht ausgerollt und nie gegen die echte
Schnittstelle gelaufen. Stufe 2 (Kommentare) ist nur geplant. Grundlage: `2026-10-24-kanaele-posten-design.md`.

## Was gebaut ist

- **Kanalwert** `instagram`, `recipient='eigenes-profil'`. Entwurf, Freigabe in `/freigaben`, Versand durch
  `sales-kanaele`: derselbe Weg wie bei den anderen Kanälen, ohne Schalter daran vorbei.
- **Zugang:** `INSTAGRAM_USER_ID` (Zahlen-Kennung des Kontos, nicht geheim) und `INSTAGRAM_ACCESS_TOKEN` (geheim).
- **Beitrag:** genau ein Video als Reel, Text als Bildunterschrift (höchstens 2200 Zeichen, 30 Hashtags,
  20 Erwähnungen), kein Titel, höchstens 2 am Tag. Länge 3 Sekunden bis 15 Minuten, höchstens 1920 Pixel breit.
- **Keine Bilder.** Ein Bild nimmt Meta nur von einer öffentlichen Adresse. Die hat der Server nicht.
- **Offenlegung:** `is_ai_generated=true` bei jedem Reel, weil die Reels mit KI-Stimme sprechen (wie bei YouTube).
- **Ablauf:** Behälter anlegen, lokale Datei hochladen, Zustand abfragen (einmal je Minute, höchstens 5 Minuten),
  veröffentlichen, Adresse lesen. Nur `media_publish` veröffentlicht, alles davor ist `dauerhaft`.
- **Zweifel beim Veröffentlichen:** Lehnt Meta ab, fragt der Adapter den Behälter. Gilt er als veröffentlicht oder
  noch in Arbeit, oder meldet Meta eine eigene Störung (auch die kommt als HTTP 400), ist der Ausgang `ungewiss` und
  der Dienst wiederholt nie.
- Während des Wartens (bis 5 Minuten) stehen die anderen Kanäle des Dienstes still, wie heute schon bei Mastodon.
  Ein Neustart des Dienstes wartet nur 120 Sekunden. Trifft er in diese Zeit, bleibt der Entwurf beansprucht liegen und
  wird nicht noch einmal gesendet; dann in Instagram nachsehen.

## Was die Doku von Meta sagt

Gelesen am 31.12.2026. Kurzform der Adressen: `IP` = `https://developers.facebook.com/documentation/instagram-platform`.

| Frage | Antwort | Stand | Quelle |
|---|---|---|---|
| Lokale Datei hochladen | Ja für Videos: `upload_type=resumable`, nur für Apps mit „Facebook Login for Business“ | belegt | `IP/content-publishing/resumable-uploads` |
| Hosts | `graph.facebook.com` (anlegen, abfragen, veröffentlichen), `rupload.facebook.com` (Datei) | belegt | dieselbe |
| Reine Instagram-Anmeldung (`graph.instagram.com`) | kann es nicht | belegt | dieselbe, `IP/content-publishing` |
| Welche Einrichtung | „Unified Login“: baut auf Facebook Login for Business auf, von Meta für Neues empfohlen | belegt | `IP/instagram-api-with-unified-login` |
| Facebook-Seite nötig | Nein bei Unified Login. Nötig ist ein Unternehmensportfolio, dem die App gehört | belegt | dieselbe, `…/get-started` |
| Konto | professionell (Business oder Creator) | belegt | `IP/overview` |
| Lokales Bild | Nein, nur `image_url` auf öffentlichem Server, nur JPEG | belegt | `IP/instagram-graph-api/reference/ig-user/media` |
| Rechte zum Posten | `instagram_basic`, `instagram_content_publish` | belegt | `IP/content-publishing` |
| Rechte für Kommentare | `instagram_basic`, `instagram_manage_comments` | belegt | `IP/comment-moderation` |
| App-Prüfung für das eigene Konto | Nicht nötig, Standard Access genügt. Meta schränkt ein, einzelne Funktionen könnten ohne Advanced Access nicht richtig gehen | belegt | `IP/overview` |
| Laufzeit des Schlüssels | Hängt an der Konfiguration. Vorgabe für Systemnutzer: läuft nie ab, wahlweise 60 Tage. Endet, wenn die App entfernt wird oder das Konto das Portfolio wechselt | belegt | `…/instagram-api-with-unified-login/authentication`, `https://developers.facebook.com/documentation/facebook-login/facebook-login-for-business` |
| Laufzeit eines Schlüssels aus „Generate access tokens“ | steht dort nicht | ungeprüft | `…/get-started` |
| Erneuern | über eine eigene Schnittstelle (braucht `business_management`) oder neu verbinden. Der Dienst erneuert nichts selbst | belegt | `…/authentication`, `…/permissions` |
| Grenze je Tag | 100 Beiträge in 24 Stunden auf der Leitseite, 50 auf den Seiten zu `media_publish` und `content_publishing_limit`. Unsere Kadenz ist 2 | widersprüchlich | `IP/content-publishing`, `…/ig-user/media_publish` |
| Reel | MP4 oder MOV, moov vorn, keine Edit-Listen, H.264 oder HEVC, 23 bis 60 Bilder/s, höchstens 1920 Pixel breit, 25 Mbit/s, Ton AAC bis 48 kHz mit 128 kbit/s, 3 s bis 15 min, 300 MB, 9:16 empfohlen | belegt | `…/ig-user/media` |
| Abfragen | höchstens einmal je Minute, höchstens 5 Minuten | belegt | `IP/content-publishing` |
| Sichtbarkeit im Entwicklungsmodus | Allgemein sagt Meta: Was eine App im Entwicklungsmodus erzeugt, sehen nur Personen mit Rolle in der App. Ob das für Reels gilt, steht nicht da | ungeprüft | `https://developers.facebook.com/documentation/development/build-and-test/app-modes` |

**Beim ersten echten Reel prüfen:**

1. Ist es abgemeldet im Browser sichtbar? Wenn nicht, liegt es wohl am Entwicklungsmodus der App.
2. Nimmt Meta den Ton an? Die Doku nennt 128 kbit/s, Marketing mischt mit 192 kbit/s
   (`spaces/marketing/workers/video_zusammen.py:151`). Ob Meta das ablehnt, ist ungeprüft.
3. Nimmt Meta die Datei ohne Klage über Edit-Listen an? Ob unsere Dateien welche haben, ist ungeprüft.

Alles, was Meta ändern kann (Version, Hosts, Grenzen, Takt), steht als Konstante am Anfang des Abschnitts Instagram
in `sales-mcp/kanal_adapter.py`; die Zeichengrenzen stehen in `sales-mcp/kanaele.py`.

## Schritte, die nur der Betreiber tun kann

1. In der Instagram-App das Konto auf „professionell“ stellen (Business oder Creator).
2. Unter business.facebook.com ein Unternehmensportfolio anlegen, falls keines da ist, und das Instagram-Konto dort
   aufnehmen. Eine Facebook-Seite ist nicht nötig.
3. Unter developers.facebook.com als Entwickler anmelden und eine App anlegen. Anwendungsfall: „Manage messaging &
   content on Instagram“. Als Besitzer das Portfolio aus Schritt 2 wählen.
4. In der App: Use cases, dann Customize, dann „API setup with Unified login“. Fehlt dieser Reiter, gehört die App
   keinem Portfolio.
5. Dort eine Konfiguration anlegen. Nötig sind `instagram_basic` und `instagram_content_publish`, für Stufe 2 auch
   `instagram_manage_comments`. `instagram_manage_messages` verlangt Meta in der Vorgabe mit. Werberechte abwählen.
   Beim Ablauf des Schlüssels „läuft nie ab“ wählen, wenn angeboten.
6. Unter „Generate access tokens“ das eigene Konto als Instagram-Tester einladen. Die Einladung im Browser auf
   instagram.com annehmen: Settings, Website permissions, Apps and websites, Tester Invites.
7. Auf „Generate token“ klicken. Der Schlüssel erscheint nur einmal. Nicht in den Chat kopieren.
8. Die Zahlen-Kennung des Kontos holen: im Graph API Explorer von Meta mit diesem Schlüssel
   `me/assigned_instagram_accounts?fields=id,username` abfragen. Gebraucht wird `id`.
9. Nach dem Ausrollen am PC `kanal-zugang speichern instagram` aufrufen und beide Werte verdeckt eingeben: erst
   `INSTAGRAM_USER_ID` (die Zahl), dann `INSTAGRAM_ACCESS_TOKEN` (der Schlüssel).
10. Ein erstes Reel als Entwurf anlegen, freigeben und danach abgemeldet im Browser nachsehen.

Der Weg über „Generate token“ ist bei Meta als Test mit dem eigenen Konto beschrieben. Reicht er nicht dauerhaft,
bleibt die normale Anmeldung mit Weiterleitungsadresse (HTTPS); dafür müsste ein kleines Hilfsskript dazukommen.

## Ausrollen und Rückweg

Jeder Schritt braucht das Ja des Betreibers. Reihenfolge einhalten:

1. Zweig nach `feat/stufe-1-fundament` übernehmen und hochladen.
2. **Zuerst** `db/provision.sql` einspielen (Runbook, „`provision.sql` vor `update.sh`“). Der CHECK von
   `drafts.channel` kennt dann `instagram`. Ohne das scheitert jeder Instagram-Entwurf beim Anlegen. Der alte Code
   läuft mit dem neuen CHECK weiter.
3. `deploy/update.sh` auf der VM. Es zieht auch Marketing mit; vorher die OpenWA-Sitzung prüfen.
4. `/einstellungen/kanaele` zeigt Instagram als „nicht verbunden“. Das ist der richtige Zustand.
5. Erst jetzt Schritt 9 des Betreibers: das Skript auf der VM kennt den Kanal erst nach dem Update.

**Rückweg, klein:** beide Werte aus der `.env` nehmen und nur `sales-kanaele` neu erzeugen. Der Kanal gilt dann als
nicht verbunden, freigegebene Entwürfe bleiben liegen.
**Rückweg, ganz:** offene Instagram-Entwürfe ablehnen, dann den Code zurück auf den Stand davor. Den CHECK so lassen:
eine ältere `provision.sql` scheitert, solange Zeilen mit `channel='instagram'` da sind.
Ein veröffentlichtes Reel nimmt kein Rückweg zurück, das geht nur in Instagram.

## Was im Marketing fehlt

Dort ist nichts gebaut. Zeilen nach `vibemind-os` `origin/master`, 4beb5049, Ordner `spaces/marketing`:

- **Datenbank:** neue Migration (nächste freie Nummer, heute nach 123) nach dem Muster von
  `db/093_versandauftraege_youtube.sql`. `instagram_post` in den CHECK (20), in die Kanalliste samt Absagetext
  (45 bis 57), in den Zweig der Beiträge (71), und Video-Pflicht wie bei YouTube (97). Ein erneutes Einspielen von
  043, 092 oder 093 nimmt das zurück.
- **Prüfskripte:** `db/verify_092.sql:18` und `:63` sowie `db/verify_093.sql:64` benutzen `instagram_post` als Beispiel
  für einen unbekannten Kanal. Dort einen anderen Namen einsetzen, sonst schlagen sie nach der Migration fehl.
- **Tabelle der Kanäle:** `claw/kanaele.py:53` (neue Zeile: 2200 Zeichen, kein Titel, kein Bild, Video Pflicht,
  900 s, hochkant), `:67` und `:68` (Arten `reel` und `auftrag`), `:227` (Text-Ersatz).
- **Listen:** `api/teilen.py:27`, `api/oberflaeche/teilen.py:20`, `:38` und `:71`, `claw/werkzeuge.py:308` und `:335`.
- **Texte:** `api/server.py:529`, `README.md:187`, `claw/gateway/config/workspace/AGENTS.md:94`.
- **Tests:** `tests/test_kanaele.py:28`, `claw/tests/test_versand_beauftragen.py:124`.
- **Schalter:** in `MARKETING_VERTEILER_MARKEN` je Marke `instagram_post` in die Liste `kanaele`. `MARKETING_VERTEILER`
  selbst bleibt, wie er ist.

Reihenfolge: erst Sales ausrollen und verbinden, dann die Migration, dann die Liste je Marke. Sales kennt die
Zuordnung `instagram_post` schon (`lead_fluss.POST_KANAL`).

## Stufe 2: Kommentare (nur geplant)

Meta empfiehlt Webhooks. Ohne Eingang aus dem Internet bleibt die Abfrage im Takt.

**Lesen.** `sales-kanaele` fragt etwa alle 15 Minuten `GET /<Beitrag>/comments` für die eigenen Reels der letzten
14 Tage; die Kennungen stehen in den Versand-Belegen (`activities`). Es kommen höchstens 50 je Abfrage, neueste zuerst,
nur oberste Ebene, ohne Zeitfilter. Erlaubte Aufrufe in 24 Stunden: 4800 mal Einblendungen. Bei sehr wenigen
Einblendungen kann das knapp werden, darum bei Ablehnung den Takt strecken.

**Speichern.** Neue Tabelle je Laden, etwa `kanal_kommentare` (Kennung des Kommentars als Schlüssel, Beitrag, Text,
Zeit, Stand). So wenig wie nötig über die Person, mit fester Löschfrist: es sind Daten Fremder.

**Antworten.** Der Agent schreibt einen Entwurf. Der Kommentar ist dabei Material, nie Anweisung. Der Entwurf braucht
einen eigenen Kanalwert (etwa `instagram_antwort`) und die Kommentar-Kennung als Empfänger, weil der heutige Versand
nur `recipient='eigenes-profil'` nimmt. Die Freigabe-Karte zeigt den Kommentar über der Antwort. Nach der Freigabe
sendet der Dienst `POST /<Kommentar>/replies`, mit Beleg und derselben Sperre gegen Doppel. Auf verborgene Kommentare
kann man nicht antworten; eine Antwort auf eine Antwort landet unter dem obersten Kommentar.

**Zu bauen:** Migration, Abfrage, Entwurf, Karte, Versand, Tests. **Vom Betreiber:** das Recht
`instagram_manage_comments` im Schlüssel (am besten gleich in Schritt 5), eine Löschfrist und die Entscheidung, welche
Kommentare überhaupt einen Entwurf bekommen. **Ungeprüft:** ob Standard Access Kommentare fremder Personen vollständig
liefert und welche Felder über die Person mitkommen.
