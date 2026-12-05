"""Startpunkt der Desktop-App.

Aufruf:  python3 starten.py [--minimiert]
  --minimiert   ohne Fenster starten, nur mit dem Symbol im Infobereich
                (z. B. für den automatischen Start beim Anmelden)"""

from __future__ import annotations

import logging
import logging.handlers
import shutil
import signal
import sys
from pathlib import Path

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication, QMessageBox

from . import kern as nm

from . import APP_NAME, APP_VERSION
from .einstellungen import EinstellungsSpeicher, TelegramSpeicher, TelegramZugang, leere_konfiguration
from .einzelinstanz import Einzelinstanz
from .hauptfenster import Hauptfenster
from .symbole import app_icon

log = logging.getLogger("netmon")


class NetmonApp(QApplication):
    # Das System oder der Benutzer möchte die App beenden (Abmelden, Dock-Menü, Strg+Q …)
    beenden_angefordert = Signal()

    def event(self, ereignis: QEvent) -> bool:
        if ereignis.type() == QEvent.Type.Quit:
            self.beenden_angefordert.emit()
        return super().event(ereignis)


def signale_abfangen(app: QApplication) -> None:
    """SIGTERM (z. B. beim Abmelden oder Herunterfahren) und Strg+C im Terminal beenden
    die App sauber – mit Stoppnachricht und Freigabe der Sperre. Python führt den
    Handler aus, sobald wieder Python-Code läuft (spätestens mit dem Sekunden-Takt
    des Hauptfensters)."""
    for name in ("SIGTERM", "SIGINT"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), lambda *_: app.quit())


def logging_einrichten(ordner: Path) -> None:
    handler: list[logging.Handler] = []
    if sys.stderr is not None:  # fehlt bei Windows-Apps ohne Konsole
        handler.append(logging.StreamHandler())
    try:
        handler.append(logging.handlers.RotatingFileHandler(
            ordner / "monitor.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8"))
    except OSError:
        pass  # ohne Logdatei weitermachen
    logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(levelname)-7s  %(message)s",
                        datefmt="%Y-%m-%d %H:%M:%S", handlers=handler, force=True)


def einstellungen_laden(speicher: EinstellungsSpeicher) -> nm.Konfiguration:
    try:
        return speicher.laden()
    except nm.KonfigFehler as fehler:
        log.error("Einstellungen nicht lesbar: %s", fehler)
        try:
            sicherung = speicher.beschaedigte_datei_sichern()
            ort = f"Die alte Datei wurde gesichert unter:\n{sicherung}\n\n" if sicherung else ""
        except OSError:
            ort = ""
        QMessageBox.warning(None, APP_NAME,
                            f"Die gespeicherten Einstellungen konnten nicht gelesen werden:\n\n{fehler}\n\n"
                            f"{ort}Die App startet mit leeren Einstellungen.")
        return leere_konfiguration()


def telegram_laden(speicher: TelegramSpeicher) -> TelegramZugang:
    try:
        return speicher.laden()
    except nm.KonfigFehler as fehler:
        log.error("Telegram-Zugangsdaten nicht lesbar: %s", fehler)
        QMessageBox.warning(None, APP_NAME,
                            f"Die Telegram-Zugangsdaten konnten nicht gelesen werden:\n\n{fehler}\n\n"
                            "Telegram bleibt ausgeschaltet, bis du es in den Einstellungen neu einrichtest.")
        return TelegramZugang()


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv if argv is None else argv)
    minimiert = "--minimiert" in argv[1:]
    QApplication.setApplicationName(APP_NAME)
    QApplication.setOrganizationName(APP_NAME)
    QApplication.setApplicationVersion(APP_VERSION)
    QGuiApplication.setDesktopFileName("netmon")
    app = NetmonApp(argv)
    app.setWindowIcon(app_icon())

    speicher = EinstellungsSpeicher()
    try:
        speicher.ordner.mkdir(parents=True, exist_ok=True)
    except OSError as fehler:
        QMessageBox.critical(None, APP_NAME, f"Der Ordner für die Einstellungen kann nicht angelegt werden:\n\n{fehler}")
        return 1

    # Nur eine Instanz gleichzeitig – sonst würden sich zwei Fenster gegenseitig die
    # Einstellungen überschreiben. Ein zweiter Start holt stattdessen das Fenster
    # der laufenden App nach vorne.
    instanz = Einzelinstanz(speicher.ordner)
    if not instanz.sperren():
        if not instanz.vorhandene_aufrufen():
            QMessageBox.information(None, APP_NAME, f"{APP_NAME} läuft bereits.")
        return 0

    logging_einrichten(speicher.ordner)
    log.info("%s %s gestartet, Einstellungen: %s", APP_NAME, APP_VERSION, speicher.pfad)
    konfig = einstellungen_laden(speicher)
    zugang = telegram_laden(TelegramSpeicher(speicher.ordner))

    if shutil.which("ping") is None:
        QMessageBox.warning(None, APP_NAME, "Das Programm „ping“ wurde nicht gefunden. Geräte, die per Ping "
                                            "geprüft werden, erscheinen deshalb als nicht erreichbar.")

    fenster = Hauptfenster(speicher, konfig, zugang=zugang)
    signale_abfangen(app)
    if fenster.autostart is not None:
        try:
            if fenster.autostart.auffrischen():  # App wurde verschoben oder aktualisiert
                log.info("Autostart-Eintrag aktualisiert: %s", fenster.autostart.ort)
        except OSError as fehler:
            log.warning("Autostart-Eintrag konnte nicht aktualisiert werden: %s", fehler)
    app.beenden_angefordert.connect(fenster.beenden_vormerken)
    app.aboutToQuit.connect(fenster.herunterfahren)  # auch wenn das Fenster gerade versteckt ist
    instanz.aufgerufen.connect(fenster.zeigen)
    if sys.platform == "darwin" and fenster.infobereich is not None:
        # Klick auf das Dock-Symbol, während das Fenster versteckt ist → Fenster zeigen
        app.applicationStateChanged.connect(
            lambda zustand: fenster.zeigen()
            if zustand == Qt.ApplicationState.ApplicationActive and not fenster.isVisible() else None)

    if minimiert and fenster.infobereich is not None:
        log.info("Im Hintergrund gestartet (nur Symbol im Infobereich)")
    else:
        if minimiert:
            log.warning("Kein Infobereich verfügbar – das Fenster wird trotz --minimiert angezeigt")
        fenster.show()
    code = app.exec()
    instanz.freigeben()
    log.info("%s beendet", APP_NAME)
    return code
