# Trem News: Trading Journal

Setups per Screenshot sammeln, Gedanken dazu festhalten, sehen was funktioniert.

## Online mit Vercel

1. Auf [vercel.com/new](https://vercel.com/new) mit GitHub anmelden, `trem-news` importieren und „Deploy“ wählen.
2. Im Projekt unter „Storage“ eine Neon-Datenbank anlegen (Region Frankfurt) und mit dem Projekt verbinden.
3. Unter „Deployments“ beim neuesten Eintrag „Redeploy“ wählen.
4. Die Seite öffnen und dein Passwort festlegen. Das geht nur einmal, mach es also gleich.

Danach öffnest du das Journal auf jedem Gerät über dieselbe Adresse. Jede Änderung am Standard-Branch geht von selbst online.

Passwort vergessen? Leg in den Vercel-Einstellungen unter „Environment Variables“ ein neues als `JOURNAL_PASSWORD` an (mindestens 8 Zeichen) und starte ein „Redeploy“. Es ersetzt das alte und meldet alle Geräte ab.

## Auf dem eigenen Rechner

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

Für die Auswertung direkt im Journal braucht es einen Claude-API-Schlüssel: online als `ANTHROPIC_API_KEY` in den Vercel-Einstellungen, auf dem eigenen Rechner in einer Kopie von `.env.example` mit dem Namen `.env`. Screenshots und Notizen gehen nur beim Klick auf „Mit KI auswerten“ oder „Trades auswerten“ an die Claude-API und kosten dort Guthaben. Das voreingestellte Modell `claude-opus-5-6` setzt voraus, dass Anthropic Anfragen 30 Tage aufbewahren darf.

## Daten

- **Online** liegen Trades und Screenshots in deiner Neon-Datenbank, erreichbar nur mit deinem Passwort.
- **Auf dem eigenen Rechner** liegen sie im Ordner `data/`, nicht auf GitHub. Eine Kopie der Einträge ohne Screenshots landet beim ersten Start am Tag in `data/backups/`, die neuesten 14 bleiben.
- **Backup und Umzug:** Unter „Einstellungen“ lädst du alle Trades und Screenshots als Datei herunter und spielst sie hier oder dort wieder ein. Vorhandene Trades bleiben dabei unverändert.
- Screenshots über 1,5 MB speichert das Journal als WebP.
- Gelöschte Trades bleiben 30 Tage in der Datenbank.

## Tests

`pip install -r requirements-dev.txt && pytest`

Die Tests der Online-Version laufen nur mit einer leeren Postgres-Datenbank in `TEST_DATABASE_URL`. Sie löschen darin vorhandene Tabellen des Journals.
