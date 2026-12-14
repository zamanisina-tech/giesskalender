# Security-Audit – Gießkalender (PWA)

Stand: 14.12.2026 · Umfang: gesamter Code in diesem Repo (App, Service Worker, Build-Tools, CI)

## Architektur & Angriffsfläche

| Komponente | Bewertung |
|---|---|
| Backend / Server-API | **keines** – statische Dateien (GitHub Pages, HTTPS) |
| Accounts / Passwörter / API-Keys | **keine** |
| Netzwerkzugriffe zur Laufzeit | ausschließlich eigener Origin (E2E-Test prüft jeden Request) |
| Pflanzenerkennung | CLIP-Modell läuft **auf dem Gerät** (WASM); Fotos verlassen das Gerät nie |
| Datenhaltung | IndexedDB auf dem iPhone (durch iOS-Datenschutz verschlüsselt) |
| Eingaben von außen | Fotos, Pflanzenname, Backup-JSON-Import |

Bewusste Entscheidung: Eine Cloud-Erkennung (z. B. Claude Vision) wurde **nicht** eingebaut, weil
sie einen API-Key im Browser und das Hochladen privater Wohnungsfotos erfordert hätte.

## Prüfpunkte und Ergebnisse

| # | Risiko | Maßnahme | Nachweis |
|---|---|---|---|
| 1 | XSS über Pflanzennamen | DOM nur über `textContent`/`createElement`, kein `innerHTML`/`eval` im App-Code | `test_xss_name_is_rendered_as_text`, grep-Scan |
| 2 | Script-Injection allgemein | Strikte CSP: `default-src 'none'; script-src 'self' 'wasm-unsafe-eval'`, keine Inline-Skripte/-Styles | jeder E2E-Test prüft 0 CSP-Verstöße; CSP blockiert nachweislich `eval` |
| 3 | Datenabfluss an Dritte | Kein CDN, kein Tracking; Modell & Runtime self-hosted, `allowRemoteModels=false`; `connect-src 'self'` | `assert_clean()` in allen E2E-Tests: keine Fremd-Requests |
| 4 | Standort-Leak über Foto-EXIF (GPS) | Foto wird über Canvas neu kodiert, zusätzlich alle APP1–APP15/COM-Segmente entfernt (WebKit schreibt eigenes EXIF) | `test_photo_recognition_creates_schedule` prüft: kein `Exif` im gespeicherten JPEG |
| 5 | Kalender-Injection (.ics) | RFC-5545-Escaping von `\ ; , \n`, Steuerzeichen entfernt, Zeilenfaltung, UID auf `[A-Za-z0-9-]` beschränkt | `test_ics_valid_escaped_and_folded` (Name mit `\nBEGIN:VEVENT…`) |
| 6 | Bösartiger Backup-Import | Plan-Backup (v1) max. 2 MB, Backup mit Fotos (v2) max. 60 MB; Fotos nur als gültiges 8-Bit-JPEG (≤ 3 MB, ≤ 4096 px/Achse), Metadaten werden entfernt; Vektoren normalisiert, Formatprüfung, Schema-Validierung je Feld (UID-Regex, Datum, Intervall 1–90, Länge), unbekannte Arten verworfen; Objekte werden neu aufgebaut (kein Prototype-Pollution) | `test_backup_roundtrip_and_malicious_import` (Pfad-Traversal-UID, Intervall 99999, `javascript:`-Datum, `__proto__`) |
| 7 | Clickjacking | GitHub Pages kann keine Header setzen → App verweigert Start im Frame (`top !== self`) | Code-Review |
| 8 | Supply Chain (Laufzeit) | transformers.js 3.0.2 + CLIP-Modell auf feste Version/Commit-SHA gepinnt, **SHA-256-Lockfile** (`tools/vendor.lock.json`), Abbruch bei Abweichung | `fetch_vendor.py` (läuft auch in CI) |
| 9 | Supply Chain (CI) | GitHub Actions auf Commit-SHAs gepinnt, `permissions: contents: read`, `persist-credentials: false`, nur `app/` wird veröffentlicht | `.github/workflows/pages.yml` |
| 10 | Bekannte Schwachstellen (ausgelieferter Code) | OSV-Abfrage `@huggingface/transformers@3.0.2`, gebündeltes `onnxruntime-web` 1.20/1.21-dev | **0 Funde** |
| 11 | Private Fotos im Repo | `.gitignore` für `*.jpeg`, `*.heic`, `tests/fixtures/`, `build-cache/` | `git status` geprüft |
| 12 | Service Worker | nur Same-Origin-GET, nur 200-Antworten gecacht, alte Caches werden gelöscht | Code-Review, Offline-Test |
| 13 | Dev-Server | bindet nur an 127.0.0.1, Pfad-Allowlist, kein Directory-Listing | Code-Review |
| 14 | Secrets | keine im Code / Repo | grep-Scan |

## Restrisiken (akzeptiert)

- **`'wasm-unsafe-eval'`** in der CSP ist für die On-Device-KI (WebAssembly) nötig; erlaubt kein JS-`eval`.
- **Benachrichtigungstext** (Pflanzennamen) kann auf dem Sperrbildschirm erscheinen.
- **Dev-Werkzeuge**: `pip-audit` meldet Schwachstellen in transitiven Paketen der lokalen
  Python-3.9-Testumgebung (u. a. `urllib3`, `setuptools`). Fixes erfordern Python ≥ 3.10.
  Nicht ausgeliefert, nur lokal gegen 127.0.0.1 genutzt. **Empfehlung:** Testumgebung mit Python 3.12 aufsetzen.
- **Referenz-Embeddings** stammen aus iNaturalist-Fotos (CC-Lizenzen, teils NC) – nur Zahlenvektoren,
  keine Bilder werden ausgeliefert; für private, nicht-kommerzielle Nutzung vorgesehen.
- Falsche Arterkennung ist kein Sicherheits-, aber ein Pflegerisiko → Vorschläge müssen bestätigt werden,
  Intervall ist jederzeit editierbar. Keine Giftigkeitsaussagen in der App.

## Nachtrag: Code-Review durch Codex (14.12.2026)

Behoben (mit Regressionstests): nicht-atomarer Backup-Import mit Verlust von Fotos/Embeddings (hoch),
IndexedDB-Fehlerbehandlung und Wiederholbarkeit, strengere Import-Validierung (echte Kalenderdaten,
Typen, doppelte IDs), doppelte Kalender-UIDs nach Restore, Datums-/DST-Randfälle, Dev-Server-Allowlist
für HEAD und kanonische Pfade, Vendor-Downloads erst nach Hash-Prüfung veröffentlicht,
Foto-Wechsel während der Erkennung (hoch), veraltete Ansichten überschreiben neue nicht mehr,
Mehrfach-Mitteilungen über Tabs (Web Lock), Mitteilung wird erst nach erfolgreicher Anzeige vermerkt,
Service-Worker-Caches nach Scope und Asset-Version getrennt, HTML-Fallback nur für Navigationen,
Klick auf Mitteilung fokussiert nur die eigene App, Prototyp-Download wird nach Fehler erneut versucht.

Offen (mittel): Gießen/Rückgängig/Bearbeiten/Löschen lesen und schreiben in getrennten Schritten;
bei gleichzeitigen Aktionen auf derselben Pflanze kann die ältere gewinnen (Doppeltipp auf „Gegossen“
ist abgefangen). Nicht verifiziert: Import und Aktualisieren der Kalenderserien in Apple Kalender
auf einem echten iPhone.

## Nachtrag: Eigene Pflanzen-Datenbank (Foto-Wiedererkennung)

Neue Eingaben: Vergleichsfotos und Backup v2 mit Fotos. Review durch Codex; behoben: JPEG-Prüfung
(Rahmen, Abmessungen, dekodierbar, alle Metadaten entfernt), UTF-8-Größenlimits, Vektor-Validierung,
Wiederherstellung exakt nach Backup-Stand, stabiler (eingefrorener) Vergleichsvektor. Behoben in der App:
alle Änderungen an einer Pflanze laufen als ein einziger Lese-Schreib-Vorgang (kein Datenverlust durch
veraltete Formulare, Rückgängig überschreibt keine späteren Änderungen), keine Doppel-Bestätigungen,
keine doppelt angelegten Pflanzen, alte Ergebnisse verfallen beim nächsten Foto.

## Nachtrag: Alltagsfunktionen & Quick-Wins (14.12.2026)

Neue Eingaben & Felder: Standort/Zimmer (`room`, max. 40 Zeichen, Steuerzeichen entfernt), Notizen
(`notes`, max. 500 Zeichen, Steuerzeichen außer Zeilenumbruch entfernt), Verschiebedatum (`snoozeUntil`),
Dünge-Intervall (7–180 Tage) und Düngedatum (`lastFertilized`), Urlaubsplan-Textausgabe und Titelbild-Wechsel.
Alle neuen Felder werden in `store.validatePlant` streng typ- und formatgeprüft (auch bei Backup-Importen),
im DOM ausschließlich über `textContent`/`createElement` gerendert (kein `innerHTML`) und im `.ics`-Export
RFC-5545-escaped und gefaltet.

Aus dem vorherigen Review behoben:
- **Gleichzeitige Backup-Importe:** Serialisierung über Promise-Kette + Web Lock (`giesskalender-import`)
  sowie UI-Sperre im Einstellungs-Import.
- **Bildspeicher:** `normalizePhoto` prüft Bildabmessungen (`≤ 16384 px`, `≤ 100 MP`), setzt Canvas-Größe
  und `img.src` im `finally`-Block zurück und gibt ersetzte Vorschaubild-Object-URLs sofort per Slot frei.
- **Tastaturfokus:** Sichtbare Fokus-Markierung für versteckte `<input type="file">`-Steuerelemente an den
  zugehörigen Foto- und Import-Buttons.

Offen (niedrig): Dekodierung extrem großer Benutzer-Uploads passiert im Browser vor der Auflösungsprüfung
(Backup-v2-JPEGs werden dagegen schon vor dem Dekodieren über den JPEG-Header auf ≤ 4096 px / 4 MP begrenzt).
In Browsern ohne Web-Locks-API (`navigator.locks`, iOS/Safari unterstützt sie ab 15.4) prüft der
Cross-Tab-Lease-Fallback für normale Schreibzugriffe außerhalb der Schreibtransaktion und bricht das
Warten nach 30 s ab.
Die Startdatenbank mit Fotos der Wohnung liegt bewusst nicht im (öffentlichen) Repository.

## Nachtrag: Katalog-Erweiterung & Kategorie-Suche (14.12.2026)

Der interne Pflanzenkatalog wurde von 169 auf 388 Arten erweitert (+219 Arten aus den Bereichen
Zimmerpflanzen, Balkon & Kübel, Küchenkräuter, Obst & Gemüse, Sukkulenten & Kakteen sowie
Orchideen, Farne & Karnivoren sowie Blühpflanzen). Alle Anreicherungen (Wikidata CC0) und
Referenz-Embeddings (iNaturalist) erfolgen ausschließlich zur Build-Zeit; zur Laufzeit entstehen
keine Fremd-Requests. Die ausgelieferte Prototyp-Abdeckung umfasst 179 Arten (4.064 int8-Vektoren,
geprüft auf den exakt ausgelieferten gekappten und quantisierten Vektoren ohne Nachfüllen auf
zurückgehaltenen Testbildern bis zum Fixpunkt); zusätzlich berücksichtigt `classifier.js` lokal
bestätigte Benutzerfotos (`userRefs`) und fällt bei fehlender oder ungültiger Prototyp-Datei
automatisch auf reine Text-Embeddings zurück.

Härtung nach Codex-Audit:
- **Build-Skripte:** `tools/fetch_references.py` nutzt manuelle per-Hop-HTTPS-Verbindungen auf Port 443
  mit Host-Allowlist (inkl. Redirect-Prüfung ohne Draining von Redirect-Bodies), eine gemeinsame
  Gesamt-Deadline mit aktivem Socket-`shutdown`/`close` für Connect, TLS-Handshake, Header- und
  Response-Body-Reads über Hops und Retries (die OS-DNS-Auflösung unterliegt im synchronen Python-Skript
  den System-Resolver-Grenzen), sofortigen Abbruch ohne Retry bei permanenten HTTP-Fehlern (z. B. 400/403/404),
  Pillow-Größenprüfung vor dem Dekodieren (`Image.MAX_IMAGE_PIXELS` + `im.size`), vollständige Decode-Prüfung
  lokal gecachter Bilder, positive Integer-Foto-IDs mit Pfad-Containment-Prüfung, `.tmp`-Staging und
  Non-Zero-Exit bei Taxon- oder Foto-Downloadfehlern. `tools/build_catalog.py` begrenzt Wikidata-Antworten auf 10 MB, entfernt
  Unicode-Steuer-/Formatzeichen (`Cc`/`Cf`) und prüft alle generierten Felder (inkl. `list`-Typ für
  `aliases`) mit regulären Exceptions. `tools/build_prototypes.py` nutzt SHA-256-Inhalts-Fingerprints
  (Fotos + ONNX-Modell + Resample) ohne Legacy-Vertrauen, prüft Vektor-Dimensionen, Endlichkeit und Normen
  und veröffentlicht `plants.json` und `prototypes.json` im Offline-Single-Writer-Build gestaged mit
  vorgestagtem Backup und Best-Effort-Rollback (inkl. expliziter Fehlermeldung, falls auch der Rollback scheitert).
- **Laufzeit & Service Worker:** `decodePrototypes()` in `app/js/classifier.js` prüft festes Format
  (`dim === 512`, `scale === 127`, signed int8 `[-127, 127]`, exakte Bytelänge), Float32-Endlichkeit,
  Nahe-Einheitsnorm (`0.9–1.1`) und Label-Zugehörigkeit zum Textkatalog für sauberen Fallback. `app/sw.js`
  (`v10`) löscht veraltete Shell-Caches beim Aktivieren, bereinigt nicht-kanonische Einträge und speichert
  nur bekannte `SHELL`-Pfade ohne Query-Strings.
- **DOM & Barrierefreiheit:** Kategorie-Filterleiste und Suchbegriffe in `app/js/app.js` nutzen
  ausschließlich `createElement`/`textContent` (kein `innerHTML`, keine Inline-Styles), beide
  Art-`<select>`-Felder besitzen barrierefreie Namen und Kategorie-Chips eine Touch-Höhe von 44 px.
