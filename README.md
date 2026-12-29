# Trem News: Trading Journal

Setups per Screenshot sammeln, Gedanken dazu festhalten, Trefferquoten sehen.

## Starten

- **Windows:** Doppelklick auf `start.bat` (Python 3.10 oder neuer muss installiert sein).
- **macOS, Linux:** `./start.sh`
- **GitHub Codespaces:** startet von selbst.

Danach läuft das Journal unter http://localhost:8501.

## KI-Auswertung (optional)

`.env.example` als `.env` kopieren und `ANTHROPIC_API_KEY` eintragen. Screenshots und Notizen gehen dann beim Klick auf „Mit KI auswerten“ oder „Muster suchen“ an die Claude-API. Ohne Schlüssel funktioniert alles andere.

## Daten

Einträge und Screenshots liegen im Ordner `data/` und werden nicht zu GitHub hochgeladen. Für ein Backup diesen Ordner kopieren.

## Tests

`pip install -r requirements-dev.txt && pytest`
