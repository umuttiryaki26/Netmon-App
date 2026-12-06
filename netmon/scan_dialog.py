"""Fenster „Netzwerk durchsuchen“: findet Geräte und übernimmt die ausgewählten."""

from __future__ import annotations

import ipaddress
import socket
import threading
import time
from typing import Any, Callable

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtNetwork import QAbstractSocket, QNetworkInterface
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QHBoxLayout, QHeaderView, QLabel,
    QProgressBar, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from . import kern as nm

from . import scan
from .symbole import STATUSFARBEN, dezent

SPALTE_NAME, SPALTE_ADRESSE, SPALTE_HERSTELLER, SPALTE_DIENSTE, SPALTE_HINWEIS = range(5)
FUND_ROLLE = Qt.ItemDataRole.UserRole
BEARBEITET_ROLLE = Qt.ItemDataRole.UserRole + 1

ScanFabrik = Callable[[ipaddress.IPv4Network], scan.Scan]


def netze_des_systems() -> list[scan.NetzVorschlag]:
    """Lokale IPv4-Netze aller aktiven Netzwerkschnittstellen."""
    adressen: list[tuple[str, int, str]] = []
    for schnittstelle in QNetworkInterface.allInterfaces():
        flags = schnittstelle.flags()
        if not (flags & QNetworkInterface.InterfaceFlag.IsUp and flags & QNetworkInterface.InterfaceFlag.IsRunning) \
                or flags & QNetworkInterface.InterfaceFlag.IsLoopBack:
            continue
        for eintrag in schnittstelle.addressEntries():
            ip = eintrag.ip()
            if ip.protocol() == QAbstractSocket.NetworkLayerProtocol.IPv4Protocol:
                adressen.append((ip.toString(), eintrag.prefixLength(), schnittstelle.humanReadableName()))
    return scan.netze_vorschlagen(adressen, scan.eigene_ip())


def hinweise(fund: scan.Fund, ueberwacht_als: str | None = None) -> list[tuple[str, str]]:
    """Hinweise zu einem Fund als (kurzer Text für die Tabelle, Erklärung für den Tooltip)."""
    if ueberwacht_als is not None:
        return [("wird schon überwacht", f"Wird schon als „{ueberwacht_als}“ überwacht.")]
    teile = []
    if fund.router:
        teile.append(("Router", "Standardgateway – über dieses Gerät geht der Verkehr ins Internet."))
    if fund.eigener:
        teile.append(("dieser Computer", "Der Computer, auf dem Netmon gerade läuft."))
    if not fund.antwortet:
        teile.append(("antwortet nicht – Überwachung kaum möglich",
                      "Das Gerät steht in der ARP-Tabelle, hat aber weder auf Ping noch auf einen der geprüften "
                      "Ports geantwortet (vermutlich eine Firewall). Es würde dauerhaft als offline angezeigt."))
    elif not fund.ping and fund.ports:
        port = scan.pruefung_vorschlagen(fund)[1][0]
        teile.append((f"kein Ping – Prüfung über Port {port}",
                      f"Das Gerät antwortet nicht auf Ping (typisch für Windows-Rechner). Netmon prüft es "
                      f"stattdessen über den offenen Port {port}."))
    if fund.zufaellige_mac:
        teile.append(("private MAC-Adresse – IP kann wechseln",
                      "Das Gerät (meist ein Smartphone oder Tablet) benutzt eine zufällige MAC-Adresse. Der Router "
                      "gibt ihm deshalb womöglich später eine andere IP-Adresse."))
    return teile


class _Bote(QObject):
    fund = Signal(object)
    fortschritt = Signal(str, int, int)
    fertig = Signal(object)  # Liste der Funde oder Exception
    aufgeloest = Signal(dict)  # IP → Name eines vorhandenen Geräts, das per Hostname überwacht wird


def hostnamen_aufloesen(geraete: list[nm.Geraet], timeout: float = 3.0) -> dict[str, str]:
    """IP-Adressen der Geräte, die über einen Namen (z. B. nas.fritz.box) überwacht werden –
    damit sie im Scan schon vor der Namenssuche als „wird schon überwacht“ erscheinen."""
    ergebnis: dict[str, str] = {}

    def aufloesen(geraet: nm.Geraet) -> None:
        try:
            for ip in socket.gethostbyname_ex(geraet.host)[2]:
                ergebnis.setdefault(ip, geraet.name)
        except (OSError, UnicodeError):
            pass

    threads = []
    for geraet in geraete:
        try:
            ipaddress.ip_address(geraet.host.partition("%")[0])
        except ValueError:
            threads.append(threading.Thread(target=aufloesen, args=(geraet,), daemon=True))
            threads[-1].start()
    ende = time.monotonic() + timeout
    for thread in threads:
        thread.join(max(0.0, ende - time.monotonic()))
    return dict(ergebnis)


def _senden(signal, *werte: Any) -> None:
    try:
        signal.emit(*werte)
    except RuntimeError:
        pass  # Fenster wurde inzwischen geschlossen


class _Tabelle(QTableWidget):
    """Leertaste setzt oder entfernt das Häkchen der Zeile, egal in welcher Spalte man steht."""

    def keyPressEvent(self, event) -> None:
        zeile = self.currentRow()
        if event.key() in (Qt.Key.Key_Space, Qt.Key.Key_Select) and zeile >= 0 \
                and self.state() != QAbstractItemView.State.EditingState:
            eintrag = self.item(zeile, SPALTE_NAME)
            if eintrag is not None and eintrag.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                eintrag.setCheckState(Qt.CheckState.Unchecked if eintrag.checkState() == Qt.CheckState.Checked
                                      else Qt.CheckState.Checked)
            event.accept()
            return
        super().keyPressEvent(event)


class ScanDialog(QDialog):
    def __init__(self, parent: QWidget | None, vorhandene: list[nm.Geraet],
                 netze: list[scan.NetzVorschlag] | None = None, scan_fabrik: ScanFabrik = scan.Scan,
                 automatisch_starten: bool = True,
                 aufloesen: Callable[[list[nm.Geraet]], dict[str, str]] = hostnamen_aufloesen):
        super().__init__(parent)
        self.setWindowTitle("Netzwerk durchsuchen")
        self.resize(980, 560)
        self._vorhandene = vorhandene
        self._ueberwachte_hosts = {g.host.casefold().rstrip('.'): g.name for g in vorhandene}
        self._fabrik = scan_fabrik
        self._scan: scan.Scan | None = None
        self._beginn = 0.0
        self._zeilen: dict[str, int] = {}  # IP → Tabellenzeile
        self.ergebnis: list[nm.Geraet] = []

        # Netzauswahl
        self.netz = QComboBox()
        self.netz.setEditable(True)
        self.netz.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.netz.setMinimumWidth(320)
        for vorschlag in (netze if netze is not None else netze_des_systems()):
            self.netz.addItem(vorschlag.bezeichnung, str(vorschlag.netz))
        self.netz.lineEdit().setPlaceholderText("z. B. 192.168.178.0/24")
        self.start_knopf = QPushButton("Suchen")
        self.start_knopf.setAutoDefault(False)
        self.start_knopf.clicked.connect(self.starten_oder_abbrechen)
        zeile = QHBoxLayout()
        zeile.addWidget(QLabel("Netz:"))
        zeile.addWidget(self.netz, 1)
        zeile.addWidget(self.start_knopf)

        erklaerung = QLabel("Netmon prüft jede Adresse des Netzes per Ping und auf typische Ports und fragt nach "
                            "Gerätenamen. Bei einem üblichen Heimnetz dauert das etwa 10 Sekunden.")
        erklaerung.setWordWrap(True)
        dezent(erklaerung)

        self.fortschritt = QProgressBar()
        self.fortschritt.setTextVisible(False)
        self.fortschritt.setMaximumHeight(8)
        self.fortschritt.hide()
        self.status = QLabel()
        self.status.setWordWrap(True)

        # Ergebnisse
        self.tabelle = _Tabelle(0, 5)
        self.tabelle.setTabKeyNavigation(False)  # Tab verlässt die Tabelle
        self.tabelle.setHorizontalHeaderLabels(["Name", "Adresse", "Hersteller", "Dienste", "Hinweis"])
        self.tabelle.verticalHeader().hide()
        self.tabelle.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tabelle.setEditTriggers(QAbstractItemView.EditTrigger.DoubleClicked
                                     | QAbstractItemView.EditTrigger.EditKeyPressed
                                     | QAbstractItemView.EditTrigger.SelectedClicked)
        self.tabelle.setAlternatingRowColors(True)
        self.tabelle.setShowGrid(False)
        self.tabelle.setWordWrap(False)
        self.tabelle.verticalHeader().setDefaultSectionSize(self.fontMetrics().height() + 12)
        kopf = self.tabelle.horizontalHeader()
        kopf.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        kopf.setHighlightSections(False)
        kopf.setStretchLastSection(True)
        for spalte, breite in ((SPALTE_NAME, 190), (SPALTE_ADRESSE, 115), (SPALTE_HERSTELLER, 115),
                               (SPALTE_DIENSTE, 220)):
            self.tabelle.setColumnWidth(spalte, breite)
        kopf.setSectionResizeMode(SPALTE_HINWEIS, QHeaderView.ResizeMode.Stretch)
        self.tabelle.itemChanged.connect(self._eintrag_geaendert)

        self.hostnamen = QCheckBox("Hostnamen statt IP-Adressen verwenden, wo möglich")
        self.hostnamen.setChecked(True)
        self.hostnamen.setToolTip("Zum Beispiel „nas.fritz.box“ statt 192.168.178.20 – die Überwachung "
                                  "funktioniert dann weiter, wenn der Router dem Gerät eine neue Adresse gibt.")
        tipp = QLabel("Häkchen setzen, um Geräte zu übernehmen. Namen lassen sich per Doppelklick ändern.")
        dezent(tipp)

        self.knoepfe = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Close)
        self.hinzufuegen_knopf = self.knoepfe.button(QDialogButtonBox.StandardButton.Ok)
        self.hinzufuegen_knopf.setEnabled(False)
        self.knoepfe.button(QDialogButtonBox.StandardButton.Close).setText("Schließen")
        self.knoepfe.accepted.connect(self.accept)
        self.knoepfe.rejected.connect(self.reject)
        self._knoepfe_aktualisieren()

        layout = QVBoxLayout(self)
        layout.addLayout(zeile)
        layout.addWidget(erklaerung)
        layout.addWidget(self.fortschritt)
        layout.addWidget(self.status)
        layout.addWidget(self.tabelle, 1)
        layout.addWidget(tipp)
        layout.addWidget(self.hostnamen)
        layout.addWidget(self.knoepfe)

        self._bote = _Bote(self)
        self._bote.fund.connect(self._fund_anzeigen)
        self._bote.fortschritt.connect(self._fortschritt_anzeigen)
        self._bote.fertig.connect(self._fertig)
        self._bote.aufgeloest.connect(self._aufgeloest)
        bote = self._bote
        threading.Thread(target=lambda: _senden(bote.aufgeloest, aufloesen(vorhandene)),
                         name="namen-aufloesen", daemon=True).start()

        if self.netz.count() == 0:
            self._status_setzen(False, "Kein lokales Netzwerk gefunden. Gib das Netz oben selbst ein, "
                                       "z. B. 192.168.178.0/24.")
        elif automatisch_starten:
            self.starten()

    # --- Scan ---------------------------------------------------------------

    def _gewaehltes_netz(self) -> ipaddress.IPv4Network:
        text = self.netz.currentText()
        index = self.netz.findText(text)
        return scan.netz_auswerten(self.netz.itemData(index) if index >= 0 else text)

    def starten_oder_abbrechen(self) -> None:
        if self._scan is not None:
            self._scan.abbrechen()
            self._status_setzen(None, "Wird abgebrochen …")
        else:
            self.starten()

    def starten(self) -> None:
        try:
            netz = self._gewaehltes_netz()
            laufender_scan = self._fabrik(netz)
        except scan.ScanFehler as fehler:
            self._status_setzen(False, str(fehler))
            return
        # Bisherige Ergebnisse verwerfen, Häkchen und eigene Namen gehen dabei verloren
        self.tabelle.setRowCount(0)
        self._zeilen.clear()
        self._scan = laufender_scan
        self._beginn = time.monotonic()
        self.netz.setEnabled(False)
        self.tabelle.setFocus()  # gleich mit den Pfeiltasten und der Leertaste auswählen
        self.start_knopf.setText("Abbrechen")
        self.fortschritt.setRange(0, 0)
        self.fortschritt.show()
        self._status_setzen(None, f"Durchsuche {netz} …")
        self._knoepfe_aktualisieren()
        bote = self._bote

        def ausfuehren() -> None:
            try:
                ergebnis: Any = laufender_scan.laufen(
                    lambda fund: _senden(bote.fund, fund),
                    lambda text, erledigt, gesamt: _senden(bote.fortschritt, text, erledigt, gesamt))
            except Exception as fehler:
                ergebnis = fehler
            _senden(bote.fertig, ergebnis)

        threading.Thread(target=ausfuehren, name="netzwerk-scan", daemon=True).start()

    def _fortschritt_anzeigen(self, text: str, erledigt: int, gesamt: int) -> None:
        if self._scan is None:
            return
        if gesamt:
            self.fortschritt.setRange(0, gesamt)
            self.fortschritt.setValue(erledigt)
            text = f"{text} {erledigt} von {gesamt}"
        else:
            self.fortschritt.setRange(0, 0)
        anzahl = len(self._zeilen)
        self._status_setzen(None, f"{text} · {anzahl} {'Gerät' if anzahl == 1 else 'Geräte'} gefunden")

    def _fertig(self, ergebnis: Any) -> None:
        abgebrochen = self._scan is not None and self._scan.abbruch.is_set()
        self._scan = None
        self.netz.setEnabled(True)
        self.start_knopf.setText("Erneut suchen")
        self.fortschritt.hide()
        if isinstance(ergebnis, Exception):
            self._status_setzen(False, f"Die Suche ist fehlgeschlagen: {ergebnis}")
        else:
            anzahl = self.tabelle.rowCount()
            dauer = time.monotonic() - self._beginn
            text = f"{anzahl} {'Gerät' if anzahl == 1 else 'Geräte'} gefunden"
            if abgebrochen:
                self._status_setzen(None, f"Abgebrochen – {text}.")
            else:
                hinweis = scan.system_hinweis()
                self._status_setzen(True, f"Fertig: {text} ({dauer:.0f} s)." + (f" {hinweis}" if hinweis else ""))
        self._knoepfe_aktualisieren()

    def _status_setzen(self, ok: bool | None, text: str) -> None:
        self.status.setStyleSheet("" if ok is None else f"color: {STATUSFARBEN[nm.ONLINE if ok else nm.OFFLINE]};")
        self.status.setText(text)

    # --- Tabelle ------------------------------------------------------------

    def _ueberwacht_als(self, fund: scan.Fund) -> str | None:
        """Name des vorhandenen Geräts mit dieser Adresse (IP oder einer der gefundenen Namen)."""
        for adresse in (fund.ip, fund.hostname, fund.name, fund.name and scan.kurzname(fund.name)):
            if adresse and adresse.casefold().rstrip(".") in self._ueberwachte_hosts:
                return self._ueberwachte_hosts[adresse.casefold().rstrip(".")]
        return None

    def _aufgeloest(self, adressen: dict[str, str]) -> None:
        neu = {ip: name for ip, name in adressen.items() if ip not in self._ueberwachte_hosts}
        if not neu:
            return
        self._ueberwachte_hosts.update(neu)
        for ip, zeile in self._zeilen.items():
            if ip in neu:
                self._fund_anzeigen(self.tabelle.item(zeile, SPALTE_NAME).data(FUND_ROLLE))

    def _fund_anzeigen(self, fund: scan.Fund) -> None:
        if self._scan is None and fund.ip not in self._zeilen:
            return  # Nachzügler eines abgebrochenen Scans
        self.tabelle.blockSignals(True)
        try:
            zeile = self._zeilen.get(fund.ip)
            if zeile is None:
                zeile = self._zeile_einfuegen(fund)
            name_eintrag = self.tabelle.item(zeile, SPALTE_NAME)
            name_eintrag.setData(FUND_ROLLE, fund)
            ueberwacht_als = self._ueberwacht_als(fund)
            if ueberwacht_als is not None:
                name_eintrag.setText(ueberwacht_als)
                name_eintrag.setData(Qt.ItemDataRole.CheckStateRole, None)
            elif not name_eintrag.data(BEARBEITET_ROLLE):
                name_eintrag.setText(scan.name_vorschlagen(fund))
            liste = hinweise(fund, ueberwacht_als)
            texte = {
                SPALTE_ADRESSE: (fund.ip, "\n".join(t for t in (fund.ip, fund.hostname,
                                                                 fund.mac and f"MAC-Adresse {fund.mac}") if t)),
                SPALTE_HERSTELLER: (fund.hersteller, fund.hersteller),
                SPALTE_DIENSTE: (scan.dienste_text(fund) or ("Ping" if fund.ping else ""), scan.dienste_text(fund)),
                SPALTE_HINWEIS: (" · ".join(kurz for kurz, _ in liste), "\n\n".join(lang for _, lang in liste)),
            }
            for spalte, (text, tipp) in texte.items():
                eintrag = self.tabelle.item(zeile, spalte)
                eintrag.setText(text)
                eintrag.setToolTip(tipp)
            if ueberwacht_als is not None:  # ausgegraut, nicht auswählbar
                for spalte in range(self.tabelle.columnCount()):
                    self.tabelle.item(zeile, spalte).setFlags(Qt.ItemFlag.NoItemFlags)
        finally:
            self.tabelle.blockSignals(False)
        self._knoepfe_aktualisieren()

    def _zeile_einfuegen(self, fund: scan.Fund) -> int:
        """Fügt eine Zeile ein, nach IP-Adresse sortiert."""
        zeile = sum(1 for ip in self._zeilen if int(ipaddress.IPv4Address(ip)) < fund.sortierschluessel)
        for ip, z in self._zeilen.items():
            if z >= zeile:
                self._zeilen[ip] = z + 1
        self._zeilen[fund.ip] = zeile
        self.tabelle.insertRow(zeile)
        name = QTableWidgetItem()
        name.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsUserCheckable
                      | Qt.ItemFlag.ItemIsEditable)
        name.setCheckState(Qt.CheckState.Unchecked)
        self.tabelle.setItem(zeile, SPALTE_NAME, name)
        for spalte in range(1, 5):
            eintrag = QTableWidgetItem()
            eintrag.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            self.tabelle.setItem(zeile, spalte, eintrag)
        return zeile

    def _eintrag_geaendert(self, eintrag: QTableWidgetItem) -> None:
        if eintrag.column() == SPALTE_NAME:
            fund = eintrag.data(FUND_ROLLE)
            # Selbst vergebene Namen nicht mehr durch spätere Funde (z. B. DNS-Namen) überschreiben
            if fund is not None and eintrag.text() != scan.name_vorschlagen(fund):
                eintrag.setData(BEARBEITET_ROLLE, True)
        self._knoepfe_aktualisieren()

    def _ausgewaehlt(self) -> list[tuple[scan.Fund, str]]:
        auswahl = []
        for zeile in range(self.tabelle.rowCount()):
            eintrag = self.tabelle.item(zeile, SPALTE_NAME)
            if eintrag.checkState() == Qt.CheckState.Checked and eintrag.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                auswahl.append((eintrag.data(FUND_ROLLE), eintrag.text().strip()))
        return auswahl

    def _knoepfe_aktualisieren(self) -> None:
        anzahl = len(self._ausgewaehlt())
        self.hinzufuegen_knopf.setEnabled(anzahl > 0)
        self.hinzufuegen_knopf.setText(
            "Hinzufügen" if anzahl == 0 else f"{anzahl} {'Gerät' if anzahl == 1 else 'Geräte'} hinzufügen")

    # --- Übernehmen ---------------------------------------------------------

    def geraete_erstellen(self) -> list[nm.Geraet]:
        """Macht aus der Auswahl neue Geräte mit eindeutigen Namen und passender Prüfung."""
        vergeben = {g.name.casefold() for g in self._vorhandene}
        geraete = []
        for fund, name in self._ausgewaehlt():
            name = name or scan.name_vorschlagen(fund)
            basis, nummer = name, 2
            while name.casefold() in vergeben:
                name, nummer = f"{basis} ({nummer})", nummer + 1
            vergeben.add(name.casefold())
            host = fund.hostname if self.hostnamen.isChecked() and fund.hostname else fund.ip
            if not nm.host_gueltig(host):
                host = fund.ip
            ping, ports = scan.pruefung_vorschlagen(fund)
            geraete.append(nm.Geraet(name=name, host=host, ports=ports, ping=ping))
        return geraete

    def keyPressEvent(self, event) -> None:
        # Eingabetaste im Netz-Feld startet die Suche, statt den Dialog zu schließen
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self.netz.hasFocus():
            if self._scan is None:
                self.starten()
            return
        super().keyPressEvent(event)

    def accept(self) -> None:
        self.ergebnis = self.geraete_erstellen()
        if self.ergebnis:
            super().accept()

    def scan_abbrechen(self) -> None:
        if self._scan is not None:
            self._scan.abbrechen()

    def done(self, ergebnis: int) -> None:
        self.scan_abbrechen()
        super().done(ergebnis)
