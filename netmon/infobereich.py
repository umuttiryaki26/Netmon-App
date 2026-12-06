"""Symbol im Infobereich (Windows: Taskleiste, macOS: Menüleiste, Linux: Kontrollleiste).

Zeigt den Gesamtzustand als farbigen Punkt am App-Symbol, bietet ein kleines Menü
und verschickt die Desktop-Benachrichtigungen."""

from __future__ import annotations

from PySide6.QtGui import QAction, QIcon
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from . import kern as nm

from . import APP_NAME
from .symbole import punkt_icon, status_app_icon, statusfarbe
from .texte import Lage

ANZEIGEDAUER_MS = 10_000


class Infobereich(QSystemTrayIcon):
    def __init__(self, oeffnen: QAction, pruefen: QAction, pause_menue: QMenu, einstellungen: QAction,
                 beenden: QAction, parent=None):
        super().__init__(parent)
        self._icons: dict[str, QIcon] = {}
        self._zustand: str | None = None

        self.menue = QMenu()
        # Erste Zeile: aktueller Zustand (nur zur Information, nicht anklickbar)
        self.status_aktion = self.menue.addAction("")
        self.status_aktion.setEnabled(False)
        self.menue.addSeparator()
        self.menue.addAction(oeffnen)
        self.menue.setDefaultAction(oeffnen)
        self.menue.addAction(pruefen)
        self.menue.addMenu(pause_menue)
        self.menue.addSeparator()
        self.menue.addAction(einstellungen)
        self.menue.addAction(beenden)
        self.setContextMenu(self.menue)

        self.anzeigen(Lage(nm.UNBEKANNT, "Wird gestartet …", ""), "")

    def anzeigen(self, lage: Lage, pause: str) -> None:
        """Aktualisiert Symbol, Tooltip und Statuszeile im Menü.
        `pause` ist z. B. 'Benachrichtigungen pausiert bis 14:30 Uhr' oder leer."""
        if lage.zustand != self._zustand:
            self._zustand = lage.zustand
            if lage.zustand not in self._icons:
                self._icons[lage.zustand] = status_app_icon(lage.zustand)
            self.setIcon(self._icons[lage.zustand])
            self.status_aktion.setIcon(punkt_icon(statusfarbe(lage.zustand), auch_deaktiviert=True))
        tooltip = "\n".join(teil for teil in (APP_NAME, lage.titel, pause) if teil)
        if tooltip != self.toolTip():
            self.setToolTip(tooltip)
        if self.status_aktion.text() != lage.titel:
            self.status_aktion.setText(lage.titel)

    def melden(self, titel: str, text: str, kritisch: bool) -> None:
        symbol = (QSystemTrayIcon.MessageIcon.Critical if kritisch
                  else QSystemTrayIcon.MessageIcon.Information)
        self.showMessage(titel, text, symbol, ANZEIGEDAUER_MS)
