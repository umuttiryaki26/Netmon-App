# Netmon

**Netmon** ist ein Netzwerk-Monitor als Desktop-App für **Linux, Windows und macOS**.
Die App prüft regelmäßig per Ping und Port-Prüfung, ob die Geräte in deinem Netzwerk erreichbar sind,
zum Beispiel Router, NAS, Drucker oder Server. Fällt etwas aus, meldet Netmon sich mit einer
Desktop-Benachrichtigung und auf Wunsch **per Telegram aufs Handy**, auch wenn das Fenster
geschlossen ist.

![Hauptfenster von Netmon](docs/hauptfenster.png)

<details>
<summary>Weitere Ansichten: dunkles Farbschema, Geräte-Dialog und Einstellungen</summary>

![Hauptfenster im dunklen Farbschema](docs/hauptfenster-dunkel.png)

![Dialog zum Bearbeiten eines Geräts](docs/geraet-dialog.png)

![Einstellungen: Prüfung, Wartezeiten, Start und Hintergrund](docs/einstellungen-allgemein.png)

![Einstellungen: Telegram](docs/einstellungen-telegram.png)

</details>

> Lieber ohne Fenster, zum Beispiel auf einem Raspberry Pi oder Server?
> Dafür gibt es die Terminal-Version **[Netzwerk-Monitor](https://github.com/umuttiryaki26/Netzwerk-Monitor)**
> mit demselben Telegram-Bot. Ihre `config.toml` kannst du in Netmon importieren.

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
- **Läuft weiter, wenn du das Fenster schließt** (abschaltbar in den Einstellungen). Beendet wird
  Netmon über **Beenden** im Menü „Datei“ oder im Menü des Symbols (`Strg + Q`).
- **Benachrichtigungen pausieren** für 30 Minuten, 1 Stunde, 4 Stunden oder bis 8 Uhr morgens,
  z. B. während Wartungsarbeiten. Die Überwachung läuft weiter. Was in der Pause passiert ist,
  kommt danach gesammelt in einer Benachrichtigung.
- Ein **zweiter Start** öffnet einfach das Fenster der laufenden App.

Hat dein System keinen Infobereich, beendet das Schließen des Fensters die App wie gewohnt.

### Einstellungen

Unter **Datei → Einstellungen …** (`Strg + ,`, auf dem Mac im Menü „Netmon“), über das
Regler-Symbol rechts in der Werkzeugleiste oder im Menü des Symbols im Infobereich:

- **Prüfintervall** und **Alarm nach N Fehlversuchen**. Ein Hinweis darunter rechnet aus, nach
  welcher Zeit ein Ausfall spätestens gemeldet wird.
- **Wartezeit** auf die Antwort von Ping und Port-Verbindung (für langsame Verbindungen, z. B. VPN)
- **Beim Anmelden automatisch starten**: Netmon startet dann unauffällig im Hintergrund, nur mit dem
  Symbol im Infobereich.
- Beim Schließen im Hintergrund **weiterlaufen** oder beenden, Desktop-Benachrichtigungen **an oder aus**

Alle Änderungen gelten sofort, ohne Neustart.

### Telegram

Netmon meldet Ausfälle auf Wunsch zusätzlich per Telegram und beantwortet Befehle. Einrichten in
vier Schritten, ganz ohne Chat-IDs nachschlagen zu müssen:

1. In Telegram **[@BotFather](https://t.me/BotFather)** öffnen, `/newbot` senden und dem Bot einen
   Namen geben. BotFather schickt dir einen **Token** (sieht aus wie `123456789:ABCdef…`).
2. In Netmon **Einstellungen → Telegram** öffnen und den Token einfügen. Netmon prüft ihn sofort und
   zeigt den Namen deines Bots an.
3. **Chat suchen …** klicken und dem Bot in Telegram eine beliebige Nachricht schicken (oder auf
   *Starten* tippen). Netmon erkennt den Chat, du bestätigst mit **Übernehmen**. Für eine Gruppe den
   Bot hinzufügen und dort `/start` senden. Wer seine Chat-ID kennt, kann sie auch direkt eingeben.
4. **Testnachricht senden**, dann **Speichern**.

![Chat suchen: Netmon erkennt den Chat, sobald du dem Bot schreibst](docs/chat-suche.png)

Befehle, auf die der Bot antwortet (abschaltbar):

| Befehl             | Funktion                                        |
|--------------------|-------------------------------------------------|
| `/status`          | aktueller Status aller Geräte                   |
| `/pruefen`         | alle Geräte sofort prüfen                       |
| `/geraete`         | überwachte Geräte anzeigen                      |
| `/ping <Name>`     | ein Gerät sofort prüfen                         |
| `/stumm [Minuten]` | Meldungen pausieren (gilt auch für den Desktop) |
| `/laut`            | Meldungen wieder einschalten                    |
| `/hilfe`           | Übersicht der Befehle                           |

Gut zu wissen:

- Nur die eingetragenen Chats bekommen Meldungen, und nur sie dürfen dem Bot Befehle geben.
- Der Token liegt in `telegram.json` im Einstellungsordner, getrennt von den übrigen Einstellungen
  und nur für deinen Benutzer lesbar. In der Logdatei taucht er nie auf.
- Netmon und die Terminal-Version sollten **nicht gleichzeitig denselben Bot** nutzen: Telegram
  liefert jede Nachricht nur an ein Programm. Lege für jede Installation einen eigenen Bot an.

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
| `Strg + ,`     | Einstellungen                           |
| `Strg + W`     | Fenster schließen (Netmon läuft weiter) |
| `Strg + Q`     | Netmon beenden                          |

(Auf dem Mac jeweils `⌘` statt `Strg`.)

## Wo die Einstellungen liegen

| System  | Ordner                                  |
|---------|-----------------------------------------|
| Linux   | `~/.config/Netmon/`                     |
| Windows | `%APPDATA%\Netmon\`                     |
| macOS   | `~/Library/Application Support/Netmon/` |

Dort stehen `einstellungen.json` (Geräte und Einstellungen), `telegram.json` (Bot-Token und
Chat-IDs, nur wenn Telegram eingerichtet ist) und `monitor.log`.
Über **Datei → Einstellungsordner öffnen** gelangst du direkt dorthin.

Den automatischen Start trägt Netmon dort ein, wo das System ihn erwartet. Du kannst ihn auch dort
wieder abschalten, die Einstellungen zeigen dann den richtigen Stand:

| System  | Eintrag für den Autostart                                                   |
|---------|-----------------------------------------------------------------------------|
| Linux   | `~/.config/autostart/netmon.desktop`                                        |
| Windows | Registry `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`, Wert `Netmon` |
| macOS   | `~/Library/LaunchAgents/io.github.umuttiryaki26.netmon.plist`               |

## Fahrplan

1. ✅ **Grundgerüst:** Hauptfenster, Geräteverwaltung, Live-Status, Import
2. ✅ **Hintergrundbetrieb:** Symbol im Infobereich, Desktop-Benachrichtigungen, Pause, Weiterlaufen
   bei geschlossenem Fenster
3. ✅ **Einstellungen:** Prüfintervall, Schwellen, Wartezeiten, Telegram mit Chat-Suche und
   Befehlen, Autostart
4. **Netzwerk-Scan:** Geräte im Netzwerk automatisch finden
5. **Verlauf:** Ausfallhistorie und Diagramme zur Erreichbarkeit
6. **Fertige Apps:** Installationspakete für Linux, Windows und macOS über GitHub Actions

## Projektaufbau

| Datei / Ordner            | Inhalt                                                                     |
|---------------------------|----------------------------------------------------------------------------|
| `starten.py`              | Startet die App (`--minimiert`: nur mit Symbol im Infobereich)             |
| `netmon/kern.py`          | Prüf-Kern ohne Oberfläche: Ping, Port-Prüfung, Alarmlogik, Pause, Telegram |
| `netmon/hauptfenster.py`  | Hauptfenster mit Statusübersicht und Gerätetabelle                         |
| `netmon/infobereich.py`   | Symbol im Infobereich und Desktop-Benachrichtigungen                       |
| `netmon/texte.py`         | Texte für Statusübersicht, Infobereich, Benachrichtigungen und Telegram    |
| `netmon/geraet_dialog.py` | Dialog zum Hinzufügen und Bearbeiten                                       |
| `netmon/einstellungen_dialog.py` | Einstellungsfenster mit Telegram-Einrichtung und Chat-Suche         |
| `netmon/einstellungen.py` | Speichert Einstellungen (JSON) und Telegram-Zugangsdaten                   |
| `netmon/autostart.py`     | Automatischer Start beim Anmelden (Linux, Windows, macOS)                  |
| `netmon/einzelinstanz.py` | Sorgt dafür, dass Netmon nur einmal läuft                                  |
| `netmon/hintergrund.py`   | Führt Netzwerkzugriffe aus, ohne die Oberfläche einzufrieren               |
| `netmon/modell.py`        | Tabellenmodell für die Gerätetabelle                                       |
| `netmon/symbole.py`       | Statusfarben und Symbole                                                   |
| `tests/`                  | Automatische Tests                                                         |

## Tests

```bash
python3 -m unittest discover -s tests
```

Die Oberflächentests laufen ohne Bildschirm (Qt „offscreen“) und werden übersprungen, wenn PySide6
nicht installiert ist.
