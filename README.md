# Trem News: Trading Journal

Setups per Screenshot sammeln, Gedanken dazu festhalten, sehen was funktioniert.

## Starten

- **Windows:** [Python](https://www.python.org/downloads/) 3.10 oder neuer installieren, dann Doppelklick auf `start.bat`.
- **macOS, Linux:** `./start.sh`
- **GitHub Codespaces:** startet von selbst.

Danach läuft das Journal unter http://localhost:8501, solange das Fenster offen ist.

## Benutzen

- **Eintragen:** Screenshot mit Strg + V einfügen, Gedanken tippen oder diktieren (Chrome, Edge), speichern. Alles andere ist freiwillig.
- **Abschließen:** Trade öffnen und unter „Nach dem Trade“ das Ergebnis eintragen. Aus Einstieg, Stop und Ausstieg rechnet das Journal R selbst aus.
- **Auswerten:** nach Setup, Stimmung, Plan, Fehlern, Markt, Richtung, Zeitrahmen, Wochentag und Uhrzeit.
- **Tasten:** `N` neuer Trade, `/` suchen, `Strg + Enter` speichern, Pfeiltasten blättern.

## Kennzahlen

| Kennzahl | Rechnung |
| --- | --- |
| Trefferquote | Gewinne / (Gewinne + Verluste), ohne Break-even und offene Trades |
| R | (Ausstieg − Einstieg) / (Einstieg − Stop) |
| Profit-Faktor | Summe der Gewinne / Summe der Verluste |
| Nötige Trefferquote | 1 / (1 + Ø Gewinn / Ø Verlust) |
| Größter Rückgang | tiefster Fall der Ergebniskurve unter ihren vorherigen Höchststand |
| Spanne der Trefferquote | 95-%-Intervall nach Wilson |

## KI-Auswertung (optional)

Ohne Einrichtung kopiert das Journal fertige Anfragen für einen KI-Chat. Die Antwort zu einem Trade fügst du mit Strg + V wieder ein.

Für die Auswertung direkt im Journal `.env.example` als `.env` kopieren und `ANTHROPIC_API_KEY` eintragen. Screenshots und Notizen gehen nur beim Klick auf „Mit KI auswerten“ oder „Trades auswerten“ an die Claude-API und kosten dort Guthaben. Das voreingestellte Modell `claude-opus-5-6` setzt voraus, dass Anthropic Anfragen 30 Tage aufbewahren darf.

## Daten

Einträge und Screenshots liegen im Ordner `data/` auf deinem Rechner, nicht auf GitHub.

- Unter „Einstellungen“ lädst du ein Backup mit allen Trades und Screenshots herunter und spielst es wieder ein.
- Eine Kopie der Einträge ohne Screenshots landet beim ersten Start am Tag in `data/backups/`, die neuesten 14 bleiben.
- Gelöschte Trades bleiben 30 Tage in der Datenbank.

## Tests

`pip install -r requirements-dev.txt && pytest`
