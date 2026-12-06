"""Hauptfenster: Statusübersicht, Gerätetabelle und Geräteverwaltung."""

from __future__ import annotations

import logging
import os
import sys
import threading
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Callable

from PySide6.QtCore import QEvent, QModelIndex, QSettings, QSortFilterProxyModel, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QAction, QDesktopServices, QFont, QGuiApplication, QKeySequence, QPalette, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QDialog, QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QMainWindow, QMenu, QMessageBox, QPushButton, QSizePolicy, QStackedWidget, QSystemTrayIcon,
    QTableView, QToolBar, QToolButton, QVBoxLayout, QWidget,
)

from . import kern as nm

from . import APP_BESCHREIBUNG, APP_NAME, APP_VERSION
from .autostart import Autostart, autostart_fuer_system
from .einstellungen import EinstellungsSpeicher, TelegramSpeicher, TelegramZugang, geraete_zusammenfuehren
from .einstellungen_dialog import EinstellungsDialog, Oberflaeche, TelegramFabrik
from .geraet_dialog import GeraetDialog
from .hintergrund import im_hintergrund
from .infobereich import Infobereich
from .modell import (
    NAME_ROLLE, SORTIER_ROLLE, SPALTE_ADRESSE, SPALTE_HINWEIS, SPALTE_NAME, SPALTE_PRUEFUNG,
    SPALTE_SEIT, SPALTE_STATUS, GeraeteModell,
)
from .scan_dialog import ScanDialog
from .symbole import app_icon, dezent, linien_icon, punkt_pixmap, statusfarbe
from .texte import (
    STOPP_NACHRICHT, benachrichtigung, geraete_anzahl, infobereich_ort, lage_beschreiben, nachtrag,
    naechster_morgen, namen_aufzaehlen, start_nachricht, uhrzeit_text,
)

REPO_URL = "https://github.com/umuttiryaki26/Netmon-App"
_SYSTEM = object()  # Standardwert: Autostart des laufenden Betriebssystems

log = logging.getLogger("netmon")


class SortierProxy(QSortFilterProxyModel):
    """Sortiert mit den Python-Werten aus SORTIER_ROLLE (z. B. Tupel), sucht in allen Spalten."""

    def lessThan(self, links: QModelIndex, rechts: QModelIndex) -> bool:
        return links.data(SORTIER_ROLLE) < rechts.data(SORTIER_ROLLE)


class StatusBanner(QFrame):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("banner")
        self._zustand = nm.UNBEKANNT
        self.punkt = QLabel()
        self.titel = QLabel()
        schrift = self.titel.font()
        schrift.setPointSizeF(schrift.pointSizeF() * 1.3)
        schrift.setWeight(QFont.Weight.DemiBold)
        self.titel.setFont(schrift)
        self.text = QLabel()
        self.text.setWordWrap(True)
        dezent(self.text)

        texte = QVBoxLayout()
        texte.setSpacing(2)
        texte.addWidget(self.titel)
        texte.addWidget(self.text)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(12)
        layout.addWidget(self.punkt, 0, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(texte, 1)

    def setzen(self, zustand: str, titel: str, text: str) -> None:
        self.titel.setText(titel)
        self.text.setText(text)
        if zustand != self._zustand or self.punkt.pixmap().isNull():
            self._zustand = zustand
            farbe = statusfarbe(zustand)
            hoehe = self.titel.fontMetrics().height()
            self.punkt.setPixmap(punkt_pixmap(farbe, 14, self.devicePixelRatioF()))
            self.punkt.setContentsMargins(0, max(0, (hoehe - 14) // 2), 0, 0)
            r, g, b = farbe.red(), farbe.green(), farbe.blue()
            self.setStyleSheet(
                f"#banner {{ background-color: rgba({r}, {g}, {b}, 0.10);"
                f" border: 1px solid rgba({r}, {g}, {b}, 0.45); border-radius: 10px; }}"
            )


class LeerAnsicht(QWidget):
    """Wird angezeigt, solange noch keine Geräte eingetragen sind."""

    def __init__(self, durchsuchen: QAction, hinzufuegen: QAction, importieren: QAction, parent=None):
        super().__init__(parent)
        symbol = QLabel()
        symbol.setPixmap(app_icon().pixmap(72, 72))
        titel = QLabel("Noch keine Geräte")
        schrift = titel.font()
        schrift.setPointSizeF(schrift.pointSizeF() * 1.5)
        schrift.setWeight(QFont.Weight.DemiBold)
        titel.setFont(schrift)
        text = QLabel("Füge die Geräte hinzu, die überwacht werden sollen –\n"
                      "zum Beispiel Router, NAS, Drucker oder Server.\n"
                      "Am schnellsten geht es, wenn Netmon dein Netzwerk durchsucht.")
        text.setAlignment(Qt.AlignmentFlag.AlignCenter)
        dezent(text)

        self.knopf_scan = QPushButton("Netzwerk durchsuchen …")
        self.knopf_scan.setDefault(True)
        self.knopf_scan.clicked.connect(durchsuchen.trigger)
        knopf_neu = QPushButton("Gerät von Hand hinzufügen")
        knopf_neu.clicked.connect(hinzufuegen.trigger)
        knopf_import = QPushButton("Aus config.toml importieren …")
        knopf_import.clicked.connect(importieren.trigger)
        knoepfe = QHBoxLayout()
        knoepfe.addStretch()
        for knopf in (self.knopf_scan, knopf_neu, knopf_import):
            knoepfe.addWidget(knopf)
        knoepfe.addStretch()

        layout = QVBoxLayout(self)
        layout.addStretch()
        for widget in (symbol, titel, text):
            layout.addWidget(widget, 0, Qt.AlignmentFlag.AlignHCenter)
        layout.addSpacing(12)
        layout.addLayout(knoepfe)
        layout.addStretch()
        layout.setSpacing(8)


class Hauptfenster(QMainWindow):
    # Brücke vom Prüf-Thread in den Oberflächen-Thread (Qt stellt Signale aus
    # anderen Threads automatisch über die Ereignisschleife zu)
    _meldungen_eingegangen = Signal(list)
    _pause_beendet = Signal(list)

    def __init__(self, speicher: EinstellungsSpeicher, konfig: nm.Konfiguration,
                 pruefer: Callable[[nm.Geraet, float, float], tuple[bool, str]] = nm.geraet_pruefen,
                 infobereich: bool | None = None, zugang: TelegramZugang | None = None,
                 autostart: Autostart | None | object = _SYSTEM, telegram_fabrik: TelegramFabrik = nm.Telegram):
        """infobereich: Symbol im Infobereich anzeigen und beim Schließen im Hintergrund
        weiterlaufen. None = automatisch, wenn das System einen Infobereich hat.
        zugang: Bot-Token und Chat-IDs für Telegram (None = nicht eingerichtet).
        autostart, telegram_fabrik: austauschbar für Tests."""
        super().__init__()
        self.speicher = speicher
        self.telegram_speicher = TelegramSpeicher(speicher.ordner)
        self.zugang = zugang or TelegramZugang()
        self.autostart: Autostart | None = autostart_fuer_system() if autostart is _SYSTEM else autostart
        self.oberflaeche = Oberflaeche.laden()
        self._telegram_fabrik = telegram_fabrik
        self._bot: nm.TelegramBot | None = None
        self._einstellungs_dialog: EinstellungsDialog | None = None
        self._scan_dialog: ScanDialog | None = None
        self.monitor = nm.Monitor(konfig, pruefer=pruefer)
        self._angeforderte_runde: int | None = None
        self._geschlossen = False
        self._beenden_angefordert = False
        self._gemeldete_namen: list[str] = []  # Geräte der letzten Benachrichtigung
        self._pause_stand: tuple | None = None
        if infobereich is None:
            infobereich = QSystemTrayIcon.isSystemTrayAvailable()

        self.setWindowTitle(f"{APP_NAME} – {APP_BESCHREIBUNG}")
        self.setWindowIcon(app_icon())
        self.resize(1040, 620)

        self.modell = GeraeteModell(self)
        self.proxy = SortierProxy(self)
        self.proxy.setSourceModel(self.modell)
        self.proxy.setFilterCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.proxy.setFilterKeyColumn(-1)

        self._aktionen_erstellen()
        self._pause_menue_erstellen()
        self._menue_erstellen(infobereich)
        self._werkzeugleiste_erstellen()
        self._inhalt_erstellen()
        self._statusleiste_erstellen()
        self.infobereich = self._infobereich_erstellen() if infobereich else None
        self._icons_aktualisieren()
        self._fensterzustand_laden()

        self._meldungen_eingegangen.connect(self._meldungen_anzeigen)
        self._pause_beendet.connect(self._nachtrag_anzeigen)
        self.monitor.bei_meldungen = self._meldungen_eingegangen.emit
        self.monitor.bei_pausenende = self._pause_beendet.emit
        self._telegram_starten()
        if self.monitor.konfig.start_stopp_nachricht:
            self._telegram_senden(start_nachricht(len(konfig.geraete)))
        self._monitor_thread = threading.Thread(target=self.monitor.laufen, name="monitor", daemon=True)
        self._monitor_thread.start()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self.aktualisieren)
        self._timer.start(1000)
        self.aktualisieren()

    # =========================================================================
    # Aufbau
    # =========================================================================

    def _aktion(self, text: str, ausloeser: Callable[[], None], kuerzel=None, tipp: str = "") -> QAction:
        aktion = QAction(text, self)
        aktion.triggered.connect(ausloeser)
        if kuerzel is not None:
            aktion.setShortcut(kuerzel)
        if tipp:
            kuerzel_text = aktion.shortcut().toString(QKeySequence.SequenceFormat.NativeText)
            aktion.setToolTip(f"{tipp} ({kuerzel_text})" if kuerzel_text else tipp)
        return aktion

    def _aktionen_erstellen(self) -> None:
        self.aktion_hinzufuegen = self._aktion("Gerät hinzufügen", self.geraet_hinzufuegen,
                                               QKeySequence.StandardKey.New, "Neues Gerät überwachen")
        self.aktion_durchsuchen = self._aktion("Netzwerk durchsuchen …", self.netzwerk_durchsuchen,
                                               QKeySequence("Ctrl+Shift+N"), "Geräte im lokalen Netzwerk finden")
        self.aktion_durchsuchen.setIconText("Netzwerk-Scan")
        self.aktion_bearbeiten = self._aktion("Bearbeiten", self.geraet_bearbeiten,
                                              QKeySequence("F2"), "Ausgewähltes Gerät bearbeiten")
        self.aktion_entfernen = self._aktion("Entfernen", self.geraete_entfernen,
                                             QKeySequence.StandardKey.Delete, "Ausgewählte Geräte entfernen")
        # Entf soll nur in der Tabelle wirken, nicht z. B. im Suchfeld
        self.aktion_entfernen.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.aktion_pruefen = self._aktion("Jetzt prüfen", self.jetzt_pruefen,
                                           QKeySequence.StandardKey.Refresh, "Alle Geräte sofort prüfen")
        self.aktion_einzeln = self._aktion("Dieses Gerät jetzt testen", self.geraet_einzeln_testen)
        self.aktion_kopieren = self._aktion("Adresse kopieren", self.adresse_kopieren)
        self.aktion_importieren = self._aktion("Aus config.toml importieren …", self.importieren)
        self.aktion_ordner = self._aktion("Einstellungsordner öffnen", self.ordner_oeffnen)
        kuerzel = QKeySequence(QKeySequence.StandardKey.Preferences)
        self.aktion_einstellungen = self._aktion(
            "Einstellungen …", lambda: self.einstellungen_oeffnen(),  # ohne "checked" als Reiter-Nummer
            kuerzel if not kuerzel.isEmpty() else QKeySequence("Ctrl+,"),
            "Prüfintervall, Telegram, Autostart")
        self.aktion_einstellungen.setMenuRole(QAction.MenuRole.PreferencesRole)
        self.aktion_oeffnen = self._aktion(f"{APP_NAME} öffnen", self.zeigen)
        self.aktion_fenster_schliessen = self._aktion("Fenster schließen", self.close, QKeySequence.StandardKey.Close)
        self.aktion_beenden = self._aktion("Beenden", self.beenden, QKeySequence.StandardKey.Quit)
        self.aktion_beenden.setMenuRole(QAction.MenuRole.QuitRole)
        self.aktion_ueber = self._aktion(f"Über {APP_NAME}", self.ueber_anzeigen)
        self.aktion_ueber.setMenuRole(QAction.MenuRole.AboutRole)

    def _pause_menue_erstellen(self) -> None:
        """Menü zum Pausieren der Benachrichtigungen (Werkzeugleiste, Menüleiste und Infobereich)."""
        self.pause_menue = QMenu("Benachrichtigungen pausieren", self)
        self.pause_info = self.pause_menue.addAction("")  # "Pausiert bis …", nur zur Information
        self.pause_info.setEnabled(False)
        self._pause_info_trenner = self.pause_menue.addSeparator()
        for text, minuten in (("Für 30 Minuten", 30), ("Für 1 Stunde", 60), ("Für 4 Stunden", 240)):
            # "_" fängt den Parameter "checked" von triggered ab, sonst landete er in m
            self.pause_menue.addAction(self._aktion(
                text, lambda _=False, m=minuten: self.pausieren(datetime.now() + timedelta(minutes=m))))
        self.pause_menue.addAction(self._aktion("Bis 8:00 Uhr morgens", lambda: self.pausieren(naechster_morgen())))
        self.pause_menue.addSeparator()
        self.aktion_fortsetzen = self._aktion("Fortsetzen", self.fortsetzen)
        self.pause_menue.addAction(self.aktion_fortsetzen)

    def _menue_erstellen(self, mit_infobereich: bool) -> None:
        datei = self.menuBar().addMenu("&Datei")
        datei.addAction(self.aktion_hinzufuegen)
        datei.addAction(self.aktion_durchsuchen)
        datei.addAction(self.aktion_importieren)
        datei.addSeparator()
        datei.addAction(self.aktion_einstellungen)
        datei.addAction(self.aktion_ordner)
        datei.addSeparator()
        if mit_infobereich:  # sonst beendet schon das Schließen des Fensters die App
            datei.addAction(self.aktion_fenster_schliessen)
        datei.addAction(self.aktion_beenden)
        geraete = self.menuBar().addMenu("&Geräte")
        for aktion in (self.aktion_bearbeiten, self.aktion_entfernen, None, self.aktion_pruefen, None):
            geraete.addSeparator() if aktion is None else geraete.addAction(aktion)
        geraete.addMenu(self.pause_menue)
        hilfe = self.menuBar().addMenu("&Hilfe")
        hilfe.addAction(self.aktion_ueber)

    def _werkzeugleiste_erstellen(self) -> None:
        leiste = QToolBar("Werkzeugleiste", self)
        leiste.setObjectName("werkzeugleiste")
        leiste.setMovable(False)
        leiste.setFloatable(False)
        leiste.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        leiste.toggleViewAction().setEnabled(False)
        for aktion in (self.aktion_hinzufuegen, self.aktion_durchsuchen, self.aktion_bearbeiten,
                       self.aktion_entfernen):
            leiste.addAction(aktion)
        leiste.addSeparator()
        leiste.addAction(self.aktion_pruefen)

        self.pause_knopf = QToolButton()
        self.pause_knopf.setMenu(self.pause_menue)
        self.pause_knopf.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.pause_knopf.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.pause_knopf.setAutoRaise(True)
        self.pause_knopf.setToolTip("Benachrichtigungen pausieren oder fortsetzen")
        leiste.addWidget(self.pause_knopf)

        platzhalter = QWidget()
        platzhalter.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        leiste.addWidget(platzhalter)

        self.suche = QLineEdit(placeholderText="Suchen …", clearButtonEnabled=True)
        self.suche.setFixedWidth(240)
        self.suche.textChanged.connect(self.proxy.setFilterFixedString)
        self._suche_symbol = self.suche.addAction(linien_icon("suchen", QPalette().color(QPalette.ColorRole.Text)),
                                                  QLineEdit.ActionPosition.LeadingPosition)
        leiste.addWidget(self.suche)
        QShortcut(QKeySequence.StandardKey.Find, self, activated=self._suche_fokussieren)
        einstellungen_knopf = QToolButton()
        einstellungen_knopf.setDefaultAction(self.aktion_einstellungen)
        einstellungen_knopf.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        einstellungen_knopf.setAutoRaise(True)
        leiste.addWidget(einstellungen_knopf)
        self.addToolBar(leiste)

    def _inhalt_erstellen(self) -> None:
        self.banner = StatusBanner()
        self.leer = LeerAnsicht(self.aktion_durchsuchen, self.aktion_hinzufuegen, self.aktion_importieren)

        self.tabelle = QTableView()
        self.tabelle.setModel(self.proxy)
        self.tabelle.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tabelle.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tabelle.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tabelle.setAlternatingRowColors(True)
        self.tabelle.setShowGrid(False)
        self.tabelle.setWordWrap(False)
        self.tabelle.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.tabelle.verticalHeader().hide()
        self.tabelle.verticalHeader().setDefaultSectionSize(self.fontMetrics().height() + 14)
        kopf = self.tabelle.horizontalHeader()
        kopf.setHighlightSections(False)
        kopf.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        kopf.setStretchLastSection(True)
        for spalte, breite in ((SPALTE_STATUS, 130), (SPALTE_NAME, 190), (SPALTE_ADRESSE, 150),
                               (SPALTE_PRUEFUNG, 170), (SPALTE_SEIT, 130), (SPALTE_HINWEIS, 200)):
            self.tabelle.setColumnWidth(spalte, breite)
        self.tabelle.setSortingEnabled(True)
        kopf.setSortIndicator(-1, Qt.SortOrder.AscendingOrder)  # zunächst eigene Reihenfolge
        self.proxy.sort(-1)

        self.tabelle.doubleClicked.connect(lambda _: self.geraet_bearbeiten())
        self.tabelle.selectionModel().selectionChanged.connect(lambda *_: self._aktionen_aktualisieren())
        self.tabelle.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tabelle.customContextMenuRequested.connect(self._kontextmenue)
        self.tabelle.addAction(self.aktion_entfernen)
        for taste in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            QShortcut(QKeySequence(taste), self.tabelle, activated=self.geraet_bearbeiten,
                      context=Qt.ShortcutContext.WidgetShortcut)

        self.stapel = QStackedWidget()
        self.stapel.addWidget(self.leer)
        self.stapel.addWidget(self.tabelle)

        inhalt = QWidget()
        layout = QVBoxLayout(inhalt)
        layout.setContentsMargins(12, 12, 12, 6)
        layout.setSpacing(10)
        layout.addWidget(self.banner)
        layout.addWidget(self.stapel, 1)
        self.setCentralWidget(inhalt)

    def _statusleiste_erstellen(self) -> None:
        self.status_links = QLabel()
        self.status_rechts = QLabel()
        dezent(self.status_rechts)
        self.status_links.setContentsMargins(6, 0, 0, 0)
        self.status_rechts.setContentsMargins(0, 0, 8, 0)
        self.statusBar().addWidget(self.status_links, 1)
        self.statusBar().addPermanentWidget(self.status_rechts)
        self.statusBar().setSizeGripEnabled(False)

    def _infobereich_erstellen(self) -> Infobereich:
        infobereich = Infobereich(self.aktion_oeffnen, self.aktion_pruefen, self.pause_menue,
                                  self.aktion_einstellungen, self.aktion_beenden, self)
        infobereich.activated.connect(self._infobereich_angeklickt)
        infobereich.messageClicked.connect(self._benachrichtigung_angeklickt)
        infobereich.show()
        # Das Fenster zu schließen soll die App nicht beenden – das geht über "Beenden".
        QApplication.setQuitOnLastWindowClosed(False)
        return infobereich

    def _icons_aktualisieren(self) -> None:
        """Symbole in der Textfarbe des aktuellen Farbschemas (hell/dunkel) zeichnen."""
        farbe = self.palette().color(QPalette.ColorRole.WindowText)
        grau = self.palette().color(QPalette.ColorGroup.Disabled, QPalette.ColorRole.WindowText)
        for aktion, name in ((self.aktion_hinzufuegen, "hinzufuegen"), (self.aktion_bearbeiten, "bearbeiten"),
                             (self.aktion_entfernen, "entfernen"), (self.aktion_pruefen, "pruefen"),
                             (self.aktion_importieren, "importieren"), (self.aktion_ordner, "ordner"),
                             (self.aktion_kopieren, "kopieren"), (self.aktion_einstellungen, "einstellungen"),
                             (self.aktion_durchsuchen, "radar")):
            aktion.setIcon(linien_icon(name, farbe, grau))
        self._suche_symbol.setIcon(linien_icon("suchen", self.palette().color(QPalette.ColorRole.PlaceholderText)))
        self._glocke = linien_icon("glocke", farbe, grau)
        self._glocke_aus = linien_icon("glocke_aus", farbe, grau)
        self._pause_stand = None  # Symbol des Pause-Knopfs neu setzen
        self._pause_anzeigen()

    def changeEvent(self, event: QEvent) -> None:
        if event.type() in (QEvent.Type.PaletteChange, QEvent.Type.ApplicationPaletteChange) \
                and hasattr(self, "_suche_symbol"):
            self._icons_aktualisieren()
        super().changeEvent(event)

    # =========================================================================
    # Anzeige aktualisieren (jede Sekunde)
    # =========================================================================

    def aktualisieren(self) -> None:
        zeilen = self.monitor.status_kopie()
        konfig = self.monitor.konfig
        lage = lage_beschreiben(zeilen, konfig.fehlversuche_bis_alarm)
        self.modell.aktualisieren(zeilen, konfig.fehlversuche_bis_alarm)
        self.stapel.setCurrentWidget(self.tabelle if zeilen else self.leer)
        self.banner.setVisible(bool(zeilen))
        self.suche.setEnabled(bool(zeilen))
        if zeilen:
            self.banner.setzen(lage.zustand, lage.titel, lage.text)
        self._statusleiste_aktualisieren(konfig, bool(zeilen))
        self._aktionen_aktualisieren()
        pause = self._pause_anzeigen()
        if self.infobereich is not None:
            self.infobereich.anzeigen(lage, pause)

    def pausiert_bis(self) -> datetime | None:
        """Ende der laufenden Pause oder None. (Eine abgelaufene Pause beendet der
        Monitor erst bei der nächsten Runde – sie gilt hier schon als vorbei.)"""
        bis = self.monitor.stumm_bis
        return bis if bis is not None and bis > datetime.now() else None

    def _pause_anzeigen(self) -> str:
        """Zeigt den Pause-Zustand an Knopf und Menü; gibt den Text für den Tooltip zurück."""
        bis = self.pausiert_bis()
        text = f"Benachrichtigungen pausiert bis {uhrzeit_text(bis)}" if bis else ""
        if (bis, text) != self._pause_stand:
            self._pause_stand = (bis, text)
            self.pause_knopf.setText(f"Pausiert bis {uhrzeit_text(bis)}" if bis else "Benachrichtigungen")
            self.pause_knopf.setIcon(self._glocke_aus if bis else self._glocke)
            self.pause_info.setText(text)
            self.pause_info.setVisible(bool(bis))
            self._pause_info_trenner.setVisible(bool(bis))
            self.aktion_fortsetzen.setEnabled(bool(bis))
        return text

    def _statusleiste_aktualisieren(self, konfig: nm.Konfiguration, hat_geraete: bool) -> None:
        intervall = f"{konfig.intervall_sekunden:g}"
        telegram = self.monitor.telegram
        self.status_rechts.setText(f"Prüfintervall {intervall} s · Alarm nach {konfig.fehlversuche_bis_alarm} "
                                   f"Fehlversuch{'en' if konfig.fehlversuche_bis_alarm != 1 else ''}"
                                   + (" · Telegram aktiv" if telegram is not None and telegram.chat_ids else ""))
        if not hat_geraete:
            self.status_links.setText("Keine Geräte eingetragen")
            return
        letzte, naechste = self.monitor.letzte_runde, self.monitor.naechste_runde
        if self._angeforderte_runde is not None and self.monitor.runden_beendet < self._angeforderte_runde:
            self.status_links.setText("Prüfe alle Geräte …")
            return
        self._angeforderte_runde = None
        if letzte is None:
            self.status_links.setText("Erste Prüfung läuft …")
            return
        rest = (naechste - datetime.now()).total_seconds() if naechste else 0
        naechste_text = f"nächste in {int(rest) + 1} s" if rest > 0 else "nächste läuft …"
        self.status_links.setText(f"Letzte Prüfung {letzte:%H:%M:%S} · {naechste_text}")

    def _aktionen_aktualisieren(self) -> None:
        anzahl = len(self.ausgewaehlte_geraete())
        self.aktion_bearbeiten.setEnabled(anzahl == 1)
        self.aktion_einzeln.setEnabled(anzahl == 1)
        self.aktion_kopieren.setEnabled(anzahl == 1)
        self.aktion_entfernen.setEnabled(anzahl >= 1)
        self.aktion_pruefen.setEnabled(bool(self.monitor.konfig.geraete))

    # =========================================================================
    # Geräte verwalten
    # =========================================================================

    def ausgewaehlte_geraete(self) -> list[nm.Geraet]:
        zeilen = sorted(self.proxy.mapToSource(i).row() for i in self.tabelle.selectionModel().selectedRows())
        return [self.modell.geraet(z) for z in zeilen]

    def geraet_hinzufuegen(self) -> None:
        konfig = self.monitor.konfig
        dialog = GeraetDialog(self, {g.name for g in konfig.geraete},
                              ping_timeout=konfig.ping_timeout_sekunden, port_timeout=konfig.port_timeout_sekunden)
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.ergebnis:
            neu = dialog.ergebnis
            if self._geraete_uebernehmen(konfig.geraete + [neu], f"„{neu.name}“ hinzugefügt"):
                self._auswaehlen(neu.name)

    def netzwerk_durchsuchen(self) -> None:
        if self._scan_dialog is not None:
            self._scan_dialog.raise_()
            self._scan_dialog.activateWindow()
            return
        self.zeigen()
        dialog = ScanDialog(self, list(self.monitor.konfig.geraete))
        self._scan_dialog = dialog
        try:
            angenommen = dialog.exec() == QDialog.DialogCode.Accepted
        finally:
            dialog.scan_abbrechen()  # exec() endet auch ohne done(), z. B. wenn die App beendet wird
            self._scan_dialog = None
            dialog.deleteLater()
        neue = dialog.ergebnis
        if not angenommen or not neue or self._geschlossen:
            return
        meldung = f"„{neue[0].name}“ hinzugefügt" if len(neue) == 1 else f"{geraete_anzahl(len(neue))} hinzugefügt"
        if self._geraete_uebernehmen(self.monitor.konfig.geraete + neue, meldung):
            self._auswaehlen(neue[0].name)
            log.info("Netzwerk-Scan: %s übernommen", geraete_anzahl(len(neue)))

    def geraet_bearbeiten(self) -> None:
        auswahl = self.ausgewaehlte_geraete()
        if len(auswahl) != 1:
            return
        alt = auswahl[0]
        konfig = self.monitor.konfig
        dialog = GeraetDialog(self, {g.name for g in konfig.geraete if g.name != alt.name}, alt,
                              ping_timeout=konfig.ping_timeout_sekunden, port_timeout=konfig.port_timeout_sekunden)
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.ergebnis and dialog.ergebnis != alt:
            neu = dialog.ergebnis
            liste = [neu if g.name == alt.name else g for g in konfig.geraete]
            if self._geraete_uebernehmen(liste, f"„{neu.name}“ gespeichert"):
                self._auswaehlen(neu.name)

    def geraete_entfernen(self) -> None:
        auswahl = self.ausgewaehlte_geraete()
        if not auswahl:
            return
        frage = (f"Soll „{auswahl[0].name}“ nicht mehr überwacht werden?" if len(auswahl) == 1
                 else f"Sollen diese {len(auswahl)} Geräte nicht mehr überwacht werden?\n\n"
                      + "\n".join(f"• {g.name}" for g in auswahl[:10])
                      + ("\n• …" if len(auswahl) > 10 else ""))
        titel = "Geräte entfernen" if len(auswahl) > 1 else "Gerät entfernen"
        if not self._bestaetigen(titel, frage, "Entfernen"):
            return
        namen = {g.name for g in auswahl}
        rest = [g for g in self.monitor.konfig.geraete if g.name not in namen]
        meldung = f"„{auswahl[0].name}“ entfernt" if len(auswahl) == 1 else f"{len(auswahl)} Geräte entfernt"
        self._geraete_uebernehmen(rest, meldung)

    def _bestaetigen(self, titel: str, frage: str, knopf: str) -> bool:
        box = QMessageBox(QMessageBox.Icon.Question, titel, frage, parent=self)
        ja = box.addButton(knopf, QMessageBox.ButtonRole.DestructiveRole)
        nein = box.addButton("Abbrechen", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(ja)
        box.setEscapeButton(nein)
        box.exec()
        return box.clickedButton() is ja

    def _geraete_uebernehmen(self, geraete: list[nm.Geraet], meldung: str) -> bool:
        """Speichert die neue Geräteliste und übergibt sie dem laufenden Monitor."""
        konfig = replace(self.monitor.konfig, geraete=geraete)
        try:
            self.speicher.speichern(konfig)
        except (nm.KonfigFehler, OSError) as fehler:
            QMessageBox.critical(self, "Speichern fehlgeschlagen",
                                 f"Die Änderung konnte nicht gespeichert werden:\n\n{fehler}")
            return False
        self.monitor.konfiguration_aktualisieren(konfig)
        if geraete:
            self.monitor.aufwecken()  # neue/geänderte Geräte gleich prüfen
        self.aktualisieren()
        self.statusBar().showMessage(meldung, 5000)
        return True

    def _auswaehlen(self, name: str) -> None:
        for zeile in range(self.proxy.rowCount()):
            index = self.proxy.index(zeile, SPALTE_NAME)
            if index.data(NAME_ROLLE) == name:
                self.tabelle.selectRow(zeile)
                self.tabelle.scrollTo(index)
                return

    # =========================================================================
    # Weitere Aktionen
    # =========================================================================

    def jetzt_pruefen(self) -> None:
        if not self.monitor.konfig.geraete:
            return
        self._angeforderte_runde = self.monitor.aufwecken()
        self.aktualisieren()

    def geraet_einzeln_testen(self) -> None:
        auswahl = self.ausgewaehlte_geraete()
        if len(auswahl) != 1:
            return
        geraet = auswahl[0]
        self.statusBar().showMessage(f"Teste „{geraet.name}“ …")
        im_hintergrund(lambda: self.monitor.geraet_testen(geraet),
                       lambda ergebnis: self._einzeltest_fertig(geraet, ergebnis), self)

    def _einzeltest_fertig(self, geraet: nm.Geraet, ergebnis) -> None:
        ok, grund = ergebnis if isinstance(ergebnis, tuple) else (False, str(ergebnis))
        text = (f"✓ „{geraet.name}“ ist erreichbar" if ok
                else f"✗ „{geraet.name}“ ist nicht erreichbar: {grund}")
        self.statusBar().showMessage(text, 10000)

    def adresse_kopieren(self) -> None:
        auswahl = self.ausgewaehlte_geraete()
        if len(auswahl) == 1:
            QGuiApplication.clipboard().setText(auswahl[0].host)
            self.statusBar().showMessage(f"Adresse {auswahl[0].host} kopiert", 3000)

    def _kontextmenue(self, position) -> None:
        index = self.tabelle.indexAt(position)
        if not index.isValid():
            return
        if not self.tabelle.selectionModel().isRowSelected(index.row(), QModelIndex()):
            self.tabelle.selectRow(index.row())
        menue = QMenu(self)
        for aktion in (self.aktion_bearbeiten, self.aktion_einzeln, self.aktion_kopieren, None,
                       self.aktion_entfernen):
            menue.addSeparator() if aktion is None else menue.addAction(aktion)
        menue.exec(self.tabelle.viewport().mapToGlobal(position))

    def _suche_fokussieren(self) -> None:
        if self.suche.isEnabled():
            self.suche.setFocus()
            self.suche.selectAll()

    def importieren(self) -> None:
        start = os.path.expanduser("~")
        pfad, _ = QFileDialog.getOpenFileName(self, "Konfiguration importieren", start,
                                              "Konfiguration des Terminal-Skripts (*.toml);;Alle Dateien (*)")
        if not pfad:
            return
        try:
            importiert = nm.konfiguration_laden(pfad)
        except nm.KonfigFehler as fehler:
            QMessageBox.warning(self, "Import nicht möglich", f"Die Datei konnte nicht importiert werden:\n\n{fehler}")
            return
        liste, uebersprungen = geraete_zusammenfuehren(self.monitor.konfig.geraete, importiert.geraete)
        anzahl = len(importiert.geraete) - len(uebersprungen)
        hinweis = (f"\n\nÜbersprungen, weil es den Namen schon gibt: {namen_aufzaehlen([g.name for g in uebersprungen], 5)}"
                   if uebersprungen else "")
        if anzahl == 0:
            QMessageBox.information(self, "Keine neuen Geräte", f"Alle Geräte aus der Datei sind schon vorhanden.{hinweis}")
            return
        if self._geraete_uebernehmen(liste, f"{geraete_anzahl(anzahl)} importiert"):
            QMessageBox.information(self, "Import abgeschlossen", f"{geraete_anzahl(anzahl)} importiert.{hinweis}")

    def ordner_oeffnen(self) -> None:
        self.speicher.ordner.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.speicher.ordner)))

    def ueber_anzeigen(self) -> None:
        QMessageBox.about(
            self, f"Über {APP_NAME}",
            f"<h3>{APP_NAME} {APP_VERSION}</h3>"
            f"<p><b>{APP_BESCHREIBUNG}</b> – überwacht die Geräte in deinem Netzwerk per Ping "
            "und Port-Prüfung und meldet Ausfälle.</p>"
            f"<p><a href='{REPO_URL}'>{REPO_URL}</a></p>"
            f"<p>Einstellungen: <code>{self.speicher.pfad}</code></p>",
        )

    # =========================================================================
    # Benachrichtigungen und Pause
    # =========================================================================

    def _meldungen_anzeigen(self, meldungen: list[nm.Meldung]) -> None:
        titel, text = benachrichtigung(meldungen)
        self._benachrichtigen(titel, text, meldungen)

    def _nachtrag_anzeigen(self, meldungen: list[nm.Meldung]) -> None:
        titel, text = nachtrag(meldungen)
        self._benachrichtigen(titel, text, meldungen)

    def _benachrichtigen(self, titel: str, text: str, meldungen: list[nm.Meldung]) -> None:
        self.aktualisieren()
        kritisch = any(m.ist_ausfall for m in meldungen)
        # Beim Klick auf die Benachrichtigung wird das (erste ausgefallene) Gerät ausgewählt
        self._gemeldete_namen = [m.name for m in meldungen if m.ist_ausfall] or [m.name for m in meldungen]
        if self.infobereich is not None:
            if self.oberflaeche.desktop_benachrichtigungen:
                self.infobereich.melden(titel, text, kritisch)
        elif kritisch:
            QApplication.alert(self)  # ohne Infobereich: Eintrag in der Taskleiste hervorheben

    def _benachrichtigung_angeklickt(self) -> None:
        self.zeigen()
        if self._gemeldete_namen:
            self.suche.clear()
            self._auswaehlen(self._gemeldete_namen[0])

    def pausieren(self, bis: datetime) -> None:
        self.monitor.stumm_schalten(bis)
        log.info("Benachrichtigungen pausiert bis %s", f"{bis:%d.%m.%Y %H:%M}")
        self.aktualisieren()
        self.statusBar().showMessage(f"Benachrichtigungen pausiert bis {uhrzeit_text(bis)}", 5000)

    def fortsetzen(self) -> None:
        if self.monitor.stumm_bis is None:
            return
        log.info("Benachrichtigungen wieder eingeschaltet")
        # Im Hintergrund: Das Nachreichen verpasster Meldungen kann Netzwerkzugriffe auslösen (Telegram).
        im_hintergrund(self.monitor.laut_schalten, lambda _: self.aktualisieren(), self)
        self.statusBar().showMessage("Benachrichtigungen sind wieder eingeschaltet", 5000)

    # =========================================================================
    # Einstellungen und Telegram
    # =========================================================================

    def einstellungen_oeffnen(self, reiter: int = EinstellungsDialog.REITER_ALLGEMEIN) -> None:
        if self._einstellungs_dialog is not None:  # z. B. noch einmal über den Infobereich aufgerufen
            self._einstellungs_dialog.raise_()
            self._einstellungs_dialog.activateWindow()
            return
        self.zeigen()
        # Die Chat-Suche im Dialog ruft selbst Nachrichten ab – der Bot pausiert so lange
        self._bot_stoppen()
        dialog = EinstellungsDialog(self, self.monitor.konfig, self.zugang, self.oberflaeche, self.autostart,
                                    self.infobereich is not None, self._telegram_fabrik)
        dialog.reiter.setCurrentIndex(reiter)
        self._einstellungs_dialog = dialog
        try:
            if dialog.exec() == QDialog.DialogCode.Accepted:
                self._einstellungen_uebernehmen(dialog)
        finally:
            self._einstellungs_dialog = None
            dialog.deleteLater()
            if not self._geschlossen:
                self._telegram_starten()
                self.aktualisieren()

    def _einstellungen_uebernehmen(self, dialog: EinstellungsDialog) -> None:
        konfig = replace(self.monitor.konfig, **dialog.konfig_werte)
        try:
            self.speicher.speichern(konfig)
        except (nm.KonfigFehler, OSError) as fehler:
            QMessageBox.critical(self, "Speichern fehlgeschlagen",
                                 f"Die Einstellungen konnten nicht gespeichert werden:\n\n{fehler}")
            return
        probleme: list[str] = []
        if dialog.zugang != self.zugang:
            try:
                self.telegram_speicher.speichern(dialog.zugang)
                self.zugang = dialog.zugang
            except (nm.KonfigFehler, OSError) as fehler:
                probleme.append(f"Telegram-Zugangsdaten: {fehler}")
        if dialog.autostart_an is not None and self.autostart is not None:
            try:
                if dialog.autostart_an != self.autostart.aktiv():
                    self.autostart.setzen(dialog.autostart_an)
                    log.info("Autostart %s (%s)", "eingeschaltet" if dialog.autostart_an else "ausgeschaltet",
                             self.autostart.ort)
            except OSError as fehler:
                probleme.append(f"Autostart: {fehler}")
        self.oberflaeche = dialog.oberflaeche
        self.oberflaeche.speichern()
        self.monitor.konfiguration_aktualisieren(konfig)
        log.info("Einstellungen gespeichert – Intervall %ss, Alarm nach %d Fehlversuch(en), Telegram %s",
                 f"{konfig.intervall_sekunden:g}", konfig.fehlversuche_bis_alarm,
                 "an" if konfig.telegram_aktiv and self.zugang.token else "aus")
        self.aktualisieren()
        if probleme:
            QMessageBox.warning(self, "Nicht alles gespeichert",
                                "Einige Einstellungen konnten nicht übernommen werden:\n\n" + "\n".join(probleme))
        else:
            self.statusBar().showMessage("Einstellungen gespeichert", 5000)

    def _telegram_starten(self) -> None:
        """Richtet Telegram nach den aktuellen Einstellungen (neu) ein: Meldungen und Bot."""
        self._bot_stoppen()
        konfig, zugang = self.monitor.konfig, self.zugang
        if not (konfig.telegram_aktiv and zugang.token):
            self.monitor.telegram = None
            return
        telegram = self._telegram_fabrik(zugang.token, zugang.chat_ids)
        self.monitor.telegram = telegram
        # Ohne Empfänger läuft der Bot im Einrichtungsmodus und nennt jedem seine Chat-ID
        if konfig.bot_befehle or not zugang.chats:
            self._bot = nm.TelegramBot(telegram, self.monitor)
            self._bot.starten()

    def _bot_stoppen(self) -> None:
        if self._bot is not None:
            self._bot.stoppen()
            self._bot = None

    def _telegram_senden(self, text: str) -> threading.Thread:
        """Schickt einen Text an alle Empfänger, ohne die Oberfläche warten zu lassen."""
        thread = threading.Thread(target=self.monitor.benachrichtigen, args=(text,),
                                  name="telegram-senden", daemon=True)
        thread.start()
        return thread

    # =========================================================================
    # Hintergrundbetrieb
    # =========================================================================

    def zeigen(self) -> None:
        """Holt das Fenster nach vorne (auch aus dem Hintergrund oder minimiert)."""
        self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
        self.show()
        self.raise_()
        self.activateWindow()

    def _infobereich_angeklickt(self, grund: QSystemTrayIcon.ActivationReason) -> None:
        if sys.platform == "darwin":
            return  # auf dem Mac öffnet ein Klick das Menü
        if grund in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self.zeigen()

    def _hintergrund_hinweis(self) -> None:
        """Beim ersten Schließen erklären, dass die App weiterläuft."""
        einstellungen = QSettings()
        if einstellungen.value("hinweise/hintergrund", False, type=bool):
            return
        einstellungen.setValue("hinweise/hintergrund", True)
        self._gemeldete_namen = []
        self.infobereich.melden(
            f"{APP_NAME} läuft im Hintergrund weiter",
            f"Deine Geräte werden weiter überwacht. Du findest {APP_NAME} {infobereich_ort()}, "
            "dort kannst du es auch beenden.", kritisch=False)

    # =========================================================================
    # Fensterzustand und Beenden
    # =========================================================================

    def _fensterzustand_laden(self) -> None:
        einstellungen = QSettings()
        geometrie = einstellungen.value("fenster/geometrie")
        if geometrie is not None:
            self.restoreGeometry(geometrie)
        kopf = einstellungen.value("fenster/tabellenkopf")
        if kopf is not None:
            self.tabelle.horizontalHeader().restoreState(kopf)

    def _fensterzustand_speichern(self) -> None:
        einstellungen = QSettings()
        einstellungen.setValue("fenster/geometrie", self.saveGeometry())
        einstellungen.setValue("fenster/tabellenkopf", self.tabelle.horizontalHeader().saveState())

    def closeEvent(self, event) -> None:
        if self.infobereich is not None and self.oberflaeche.im_hintergrund and not self._beenden_angefordert:
            # Mit Infobereich bedeutet Schließen: im Hintergrund weiterlaufen
            event.ignore()
            self._fensterzustand_speichern()
            self.hide()
            self._hintergrund_hinweis()
            return
        self.herunterfahren()
        super().closeEvent(event)
        if self.infobereich is not None and not self._beenden_angefordert:
            # Weiterlaufen im Hintergrund ist abgeschaltet: Schließen beendet die App
            # (mit Infobereich passiert das nicht von selbst, siehe setQuitOnLastWindowClosed)
            QApplication.quit()

    def beenden_vormerken(self) -> None:
        """Das System oder der Benutzer will die App beenden (z. B. Abmelden, Dock-Menü):
        das Fenster darf sich dann wirklich schließen statt sich zu verstecken."""
        self._beenden_angefordert = True

    def beenden(self) -> None:
        self.beenden_vormerken()
        self.close()
        QApplication.quit()

    def herunterfahren(self) -> None:
        """Hält die Überwachung an und räumt auf. Darf mehrfach aufgerufen werden."""
        if self._geschlossen:
            return
        self._geschlossen = True
        if self._scan_dialog is not None:  # z. B. über den Infobereich beendet, während ein Scan läuft
            self._scan_dialog.reject()
        self._fensterzustand_speichern()
        self._timer.stop()
        if self.infobereich is not None:
            self.infobereich.hide()
        self._bot_stoppen()
        self.monitor.stoppen()
        if self.monitor.konfig.start_stopp_nachricht and self.monitor.telegram is not None:
            # Kurz warten, damit die Nachricht noch rausgeht – aber nicht ewig ohne Netz
            self._telegram_senden(STOPP_NACHRICHT).join(timeout=5.0)
        self._monitor_thread.join(timeout=1.0)
        # Rückverweise lösen, damit das Fenster nicht über den Monitor am Leben bleibt
        self.monitor.bei_meldungen = self.monitor.bei_pausenende = None
