"""Sorgt dafür, dass Netmon nur einmal läuft.

Wird die App ein zweites Mal gestartet (z. B. per Doppelklick, während sie im
Hintergrund läuft), bittet der zweite Start die laufende App, ihr Fenster zu
zeigen, und beendet sich dann wieder."""

from __future__ import annotations

import hashlib
from pathlib import Path

from PySide6.QtCore import QLockFile, QObject, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket


class Einzelinstanz(QObject):
    # Ein weiterer Start möchte das Fenster sehen
    aufgerufen = Signal()

    def __init__(self, ordner: Path, parent=None):
        super().__init__(parent)
        # Sperrdatei im Einstellungsordner: gilt pro Benutzer. Eine verwaiste Sperre
        # nach einem Absturz erkennt Qt an der nicht mehr laufenden Prozess-ID.
        self._sperre = QLockFile(str(ordner / "app.lock"))
        self._sperre.setStaleLockTime(0)
        # Name des lokalen Kanals, ebenfalls pro Benutzer (abgeleitet vom Einstellungsordner)
        kennung = hashlib.sha256(str(ordner.resolve()).encode("utf-8")).hexdigest()[:16]
        self.name = f"netmon-{kennung}"
        self._server: QLocalServer | None = None

    def sperren(self) -> bool:
        """True, wenn dies die einzige laufende Instanz ist (dann wird auf weitere Starts gehört)."""
        if not self._sperre.tryLock(200):
            return False
        server = QLocalServer(self)
        server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        QLocalServer.removeServer(self.name)  # Überbleibsel eines Absturzes (wir halten ja die Sperre)
        if server.listen(self.name):
            server.newConnection.connect(self._verbindung)
            self._server = server
        return True

    def vorhandene_aufrufen(self, timeout_ms: int = 1000) -> bool:
        """Bittet die laufende Instanz, ihr Fenster zu zeigen. True bei Erfolg.
        (Schon die Verbindung ist die Bitte – es werden keine Daten übertragen.)"""
        verbindung = QLocalSocket()
        verbindung.connectToServer(self.name)
        verbunden = verbindung.waitForConnected(timeout_ms)
        verbindung.abort()
        return verbunden

    def freigeben(self) -> None:
        if self._server is not None:
            self._server.close()
            self._server = None
        self._sperre.unlock()

    def _verbindung(self) -> None:
        if self._server is None:
            return
        while self._server.hasPendingConnections():
            # Die Verbindung gehört dem Server und wird mit ihm aufgeräumt
            self._server.nextPendingConnection().abort()
        self.aufgerufen.emit()
