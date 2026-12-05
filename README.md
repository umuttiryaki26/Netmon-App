# Netmon

**Netmon** ist ein Netzwerk-Monitor als Desktop-App für **Linux, Windows und macOS**.
Die App prüft regelmäßig per Ping und Port-Prüfung, ob die Geräte in deinem Netzwerk erreichbar sind,
zum Beispiel Router, NAS, Drucker oder Server. Fällt etwas aus, meldet Netmon sich mit einer
Desktop-Benachrichtigung, auch wenn das Fenster geschlossen ist.

![Hauptfenster von Netmon](docs/hauptfenster.png)

<details>
<summary>Weitere Ansichten: dunkles Farbschema und Geräte-Dialog</summary>

![Hauptfenster im dunklen Farbschema](docs/hauptfenster-dunkel.png)

![Dialog zum Bearbeiten eines Geräts](docs/geraet-dialog.png)

</details>

> Lieber ohne Fenster, zum Beispiel auf einem Raspberry Pi oder Server?
> Dafür gibt es die Terminal-Version **[Netzwerk-Monitor](https://github.com/umuttiryaki26/Netzwerk-Monitor)**
> mit Telegram-Bot. Ihre `config.toml` kannst du in Netmon importieren.

> **In Entwicklung:** Netmon wird Schritt für Schritt aufgebaut (siehe [Fahrplan](#fahrplan)).

## Funktionen

- **Statusübersicht** oben im Fenster: alles in Ordnung, Störung oder Ausfall auf einen Blick
- **Gerätetabelle** mit Live-Status, Prüfart, Dauer des aktuellen Zustands und Fehlergrund.
  Sie ist sortierbar (z. B. Probleme zuerst) und durchsuchbar.
- Geräte **hinzufügen, bearbeiten und entfernen**, mit Eingabeprüfung, Vorschlägen für häufige Ports
  und einem Knopf **„Verbindung testen“**
- Prüfung per **Ping** und/oder **TCP-Port**. Geräte, die keine Pings beantworten (z. B. Windows-PCs),
  lassen sich über einen offenen Port prüfen.
- Erkennt **nicht auflösbare Hostnamen** (Tippfehler, DNS-Problem) als eigene Fehlerursache
- Alarm erst nach mehreren **Fehlversuchen in Folge**, damit kurze Aussetzer keinen Fehlalarm auslösen
- **Jetzt prüfen** (F5) und Einzeltest per Rechtsklick. Manuelle Prüfungen zeigen den aktuellen Zustand
  sofort an, zählen aber nicht als Fehlversuch (so löst schnelles Klicken keinen Fehlalarm aus).
- **Import** einer `config.toml` aus der Terminal-Version
- Passt sich dem **hellen und dunklen Farbschema** des Systems an
- Merkt sich Fenstergröße und Spaltenbreiten und läuft immer nur einmal gleichzeitig

### Im Hintergrund

- **Symbol im Infobereich** (Windows: Taskleiste, macOS: Menüleiste, Linux: Kontrollleiste).
  Bei einer Störung bekommt es einen gelben, bei einem Ausfall einen roten Punkt. Der Tooltip und
  die erste Zeile seines Menüs nennen den aktuellen Zustand.
- **Desktop-Benachrichtigung**, wenn ein Gerät ausfällt oder wieder erreichbar ist. Fallen mehrere
  Geräte gleichzeitig aus, kommt nur eine Benachrichtigung. Ein Klick darauf öffnet Netmon und wählt
  das betroffene Gerät aus (sofern das System Klicks auf Benachrichtigungen weitergibt).
- **Läuft weiter, wenn du das Fenster schließt.** Beendet wird Netmon über **Beenden** im Menü
  „Datei“ oder im Menü des Symbols (`Strg + Q`).
- **Benachrichtigungen pausieren** für 30 Minuten, 1 Stunde, 4 Stunden oder bis 8 Uhr morgens,
  z. B. während Wartungsarbeiten. Die Überwachung läuft weiter. Was in der Pause passiert ist,
  kommt danach gesammelt in einer Benachrichtigung.
- Ein **zweiter Start** öffnet einfach das Fenster der laufenden App.

Hat dein System keinen Infobereich, beendet das Schließen des Fensters die App wie gewohnt.

## Voraussetzungen

- Python 3.11 oder neuer
- [PySide6](https://pypi.org/project/PySide6/) (Qt für Python), wird unten installiert
- Der Befehl `ping` (ist auf Windows und macOS vorhanden; unter Linux ggf. `sudo apt install iputils-ping`)
- **Nur Linux:** Qt braucht die Systembibliothek `libxcb-cursor0`. Fehlt sie, startet die App mit
  „Could not load the Qt platform plugin xcb“. Abhilfe: `sudo apt install libxcb-cursor0`
- **Nur Linux mit GNOME** (z. B. Fedora, Debian): Für das Symbol im Infobereich braucht GNOME die
  Erweiterung *AppIndicator and KStatusNotifierItem Support* (bei Ubuntu schon dabei). Ohne sie
  gibt es kein Symbol, und Netmon beendet sich beim Schließen des Fensters.

## Starten

```bash
git clone https://github.com/umuttiryaki26/Netmon-App.git
cd Netmon-App
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt    # einmalig: installiert PySide6
python3 starten.py
```

Alternativ: `python3 -m netmon`

Nur mit dem Symbol im Infobereich starten, ohne Fenster (praktisch für den automatischen Start
beim Anmelden):

```bash
python3 starten.py --minimiert
```

## Tastenkürzel

| Kürzel         | Funktion                                |
|----------------|-----------------------------------------|
| `Strg + N`     | Gerät hinzufügen                        |
| `F2` / `Enter` | ausgewähltes Gerät bearbeiten           |
| `Entf`         | ausgewählte Geräte entfernen            |
| `F5`           | alle Geräte jetzt prüfen                |
| `Strg + F`     | Suche                                   |
| `Strg + W`     | Fenster schließen (Netmon läuft weiter) |
| `Strg + Q`     | Netmon beenden                          |

(Auf dem Mac jeweils `⌘` statt `Strg`.)

## Wo die Einstellungen liegen

| System  | Ordner                                  |
|---------|-----------------------------------------|
| Linux   | `~/.config/Netmon/`                     |
| Windows | `%APPDATA%\Netmon\`                     |
| macOS   | `~/Library/Application Support/Netmon/` |

Dort stehen `einstellungen.json` (Geräte und Einstellungen) und `monitor.log`.
Über **Datei → Einstellungsordner öffnen** gelangst du direkt dorthin.

## Fahrplan

1. ✅ **Grundgerüst:** Hauptfenster, Geräteverwaltung, Live-Status, Import
2. ✅ **Hintergrundbetrieb:** Symbol im Infobereich, Desktop-Benachrichtigungen, Pause, Weiterlaufen
   bei geschlossenem Fenster
3. **Einstellungen:** Prüfintervall, Schwellen, **Telegram-Benachrichtigungen**, Autostart
4. **Netzwerk-Scan:** Geräte im Netzwerk automatisch finden
5. **Verlauf:** Ausfallhistorie und Diagramme zur Erreichbarkeit
6. **Fertige Apps:** Installationspakete für Linux, Windows und macOS über GitHub Actions

Bis Schritt 3 verschickt Netmon noch **keine Telegram-Nachrichten**. Dafür vorerst die
[Terminal-Version](https://github.com/umuttiryaki26/Netzwerk-Monitor) nutzen.

## Projektaufbau

| Datei / Ordner            | Inhalt                                                                     |
|---------------------------|----------------------------------------------------------------------------|
| `starten.py`              | Startet die App (`--minimiert`: nur mit Symbol im Infobereich)             |
| `netmon/kern.py`          | Prüf-Kern ohne Oberfläche: Ping, Port-Prüfung, Alarmlogik, Pause, Telegram |
| `netmon/hauptfenster.py`  | Hauptfenster mit Statusübersicht und Gerätetabelle                         |
| `netmon/infobereich.py`   | Symbol im Infobereich und Desktop-Benachrichtigungen                       |
| `netmon/texte.py`         | Texte für Statusübersicht, Infobereich und Benachrichtigungen              |
| `netmon/geraet_dialog.py` | Dialog zum Hinzufügen und Bearbeiten                                       |
| `netmon/einstellungen.py` | Speichert Geräte und Einstellungen als JSON                                |
| `netmon/einzelinstanz.py` | Sorgt dafür, dass Netmon nur einmal läuft                                  |
| `netmon/modell.py`        | Tabellenmodell für die Gerätetabelle                                       |
| `netmon/symbole.py`       | Statusfarben und Symbole                                                   |
| `tests/`                  | Automatische Tests                                                         |

## Tests

```bash
python3 -m unittest discover -s tests
```

Die Oberflächentests laufen ohne Bildschirm (Qt „offscreen“) und werden übersprungen, wenn PySide6
nicht installiert ist.
