# funkSTONKS

Ausgaben-Tracker für eine Person. Importiert Kontoauszug, Kreditkarte,
PayPal, Splitwise und Depot, verrechnet und kategorisiert automatisch.
Läuft lokal im Browser, die Daten bleiben auf dem Rechner.

## Installieren (Windows)

1. [Neueste Version](../../releases/latest) laden und die ZIP entpacken.
2. `funkSTONKS.exe` starten. Der Browser öffnet die App.
3. Windows warnt beim ersten Start, weil die Datei nicht signiert ist:
   „Weitere Informationen“, dann „Trotzdem ausführen“.

Python ist nicht nötig. Updates installiert die App beim Start selbst.

## Mac oder mit Python

**Code → Download ZIP**, entpacken, `run.bat` (Windows) oder `run.command`
(Mac) starten. Unter Windows wird fehlendes Python auf Nachfrage
installiert.

## Daten

Die Datenbank ist `moneyflow.db` neben dem Programm. Ins Netz gehen nur die
Versionsprüfung und, falls eingeschaltet, Depotkurse. Sicherungen: in der
App unter *Sicherung*. Mehrere Geräte: *Einstellungen → Datenbank-Abgleich*
mit einem eigenen privaten GitHub-Repo.

## Änderungen

[PATCHNOTES.md](PATCHNOTES.md), auch bei jedem Release und in der App unter
*Hilfe*.

## Development

Flask + SQLite, package `funkstonks/`, entry point `app.py`. Tests:
`python tests/run_all.py`. Every push to `main` runs them, builds the EXE
and publishes it as a release (`.github/workflows/build.yml`).
