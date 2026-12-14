# 🪴 Gießkalender – Pflanzen-Erinnerung fürs iPhone

Progressive Web App: Foto aufnehmen → Pflanze wird **auf dem Gerät** erkannt → Gießplan (Sommer/Winter)
→ Erinnerung per **Alarm im iPhone-Kalender** und App-Mitteilung/Badge.

## Funktionen
- Erkennung per Foto (CLIP, offline, privat), Top-3-Vorschläge zum Antippen, 50 Arten mit Pflegehinweisen
- Lernt mit: bestätigte Fotos verbessern die Erkennung derselben Pflanze
- Intervall je Jahreszeit (Mär–Okt / Nov–Feb), frei anpassbar
- „💧 Gegossen“-Knopf mit Rückgängig, Verlauf, überfällige Pflanzen oben
- Kalender-Export (.ics) mit Alarm pro Pflanze – funktioniert auch bei geschlossener App
- Mitteilung + App-Badge beim Öffnen (iOS ≥ 16.4, als Home-Bildschirm-App)
- Backup Export/Import, funktioniert offline

## Warum Kalender-Alarm?
iOS erlaubt Web-Apps keine zeitgesteuerten lokalen Benachrichtigungen ohne eigenen Push-Server.
Ein Kalendertermin mit Alarm ist serverlos, zuverlässig und datenschutzfreundlich.

## Installation aufs iPhone
1. Repo nach GitHub pushen, unter *Settings → Pages → Source: GitHub Actions* aktivieren.
   Der Workflow lädt Modell & Runtime (hash-geprüft) und veröffentlicht `app/`.
2. Auf dem iPhone die Pages-URL in **Safari** öffnen → *Teilen → Zum Home-Bildschirm*.
3. App öffnen → *⚙︎ → Mitteilungen erlauben* und *Kalender-Erinnerungen erstellen → Alle hinzufügen*.
4. Beim ersten Foto wird das Erkennungsmodell (~110 MB) einmalig geladen – am besten im WLAN.

## Entwicklung & Tests
```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/playwright install chromium webkit
python3 tools/fetch_vendor.py                      # Runtime + Modell, SHA-256-geprüft
.venv/bin/python -I tools/make_fixtures.py ~/Downloads/Pflanzenbilder   # private Testfotos (nicht im Git)
.venv/bin/pytest tests/ -p no:playwright           # Unit + E2E (Chromium & WebKit, iPhone-Viewport)
python3 tools/serve.py                             # http://127.0.0.1:8765/app/
```
Neuaufbau der Erkennungsdaten: `tools/fetch_references.py` → `tools/build_prototypes.py`,
`tools/build_embeddings.py`; Genauigkeit: `tools/evaluate.py`.

Erkennungsgenauigkeit auf den 22 echten (teils unübersichtlichen) Fotos: **Top-1 14/22, Top-3 19/22**.

Sicherheit: siehe [SECURITY.md](SECURITY.md).
