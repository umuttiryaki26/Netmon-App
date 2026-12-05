"""Einstellungsfenster: Prüfung, Start und Hintergrund, Telegram."""

from __future__ import annotations

import math
import re
import threading
from dataclasses import dataclass
from typing import Any, Callable

from PySide6.QtCore import QObject, QSettings, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QPalette
from PySide6.QtWidgets import (
    QAbstractSpinBox, QCheckBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout, QGroupBox,
    QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QProgressBar,
    QPushButton, QSpinBox, QTabWidget, QVBoxLayout, QWidget,
)

from . import kern as nm

from . import APP_NAME
from .autostart import Autostart
from .einstellungen import TelegramZugang, token_gueltig
from .hintergrund import im_hintergrund
from .symbole import STATUSFARBEN, dezent, linien_icon
from .texte import TEST_NACHRICHT, alarm_hinweis, infobereich_ort, telegram_fehler_text

TelegramFabrik = Callable[[str, list[int]], nm.Telegram]

BOTFATHER_URL = "https://t.me/BotFather"
CHAT_ROLLE = Qt.ItemDataRole.UserRole


@dataclass
class Oberflaeche:
    """Einstellungen, die nur die Desktop-App betreffen (gespeichert mit QSettings)."""
    im_hintergrund: bool = True               # Schließen = im Infobereich weiterlaufen
    desktop_benachrichtigungen: bool = True

    @classmethod
    def laden(cls) -> Oberflaeche:
        einstellungen = QSettings()
        return cls(einstellungen.value("oberflaeche/im_hintergrund", True, type=bool),
                   einstellungen.value("oberflaeche/desktop_benachrichtigungen", True, type=bool))

    def speichern(self) -> None:
        einstellungen = QSettings()
        einstellungen.setValue("oberflaeche/im_hintergrund", self.im_hintergrund)
        einstellungen.setValue("oberflaeche/desktop_benachrichtigungen", self.desktop_benachrichtigungen)


# --- Hilfen --------------------------------------------------------------------

def _hinweis(text: str = "") -> QLabel:
    label = QLabel(text)
    label.setWordWrap(True)
    dezent(label)
    return label


def _einheit(feld: QAbstractSpinBox, einzahl: str, mehrzahl: str) -> None:
    """Einheit hinter der Zahl, in Einzahl oder Mehrzahl ("1 Sekunde", "2 Sekunden")."""
    def setzen(wert: float) -> None:
        feld.setSuffix(f" {einzahl if wert == 1 else mehrzahl}")
    feld.valueChanged.connect(setzen)
    setzen(feld.value())


def _ergebnis(label: QLabel, ok: bool | None, text: str) -> None:
    """Zeigt ein Ergebnis grün (ok), rot (Fehler) oder neutral (None)."""
    label.setStyleSheet("" if ok is None else f"color: {STATUSFARBEN[nm.ONLINE if ok else nm.OFFLINE]};")
    label.setText(text)


def _knopf(text: str, ausloeser: Callable[[], None]) -> QPushButton:
    knopf = QPushButton(text)
    knopf.setAutoDefault(False)
    knopf.clicked.connect(ausloeser)
    return knopf


# --- Chat suchen ----------------------------------------------------------------

class _SucheBote(QObject):
    gefunden = Signal(list)
    fehler = Signal(str)


def _melden(signal, wert: Any) -> None:
    try:
        signal.emit(wert)
    except RuntimeError:
        pass  # Dialog wurde inzwischen geschlossen


def _chats_suchen(telegram: nm.Telegram, abbruch: threading.Event, bote: _SucheBote) -> None:
    """Läuft in einem eigenen Thread, bis der Dialog geschlossen wird."""
    suche = nm.ChatSuche(telegram)
    while not abbruch.is_set():
        try:
            neu = suche.abrufen(timeout=5)
        except nm.TelegramFehler as fehler:
            if abbruch.is_set():
                return
            _melden(bote.fehler, telegram_fehler_text(fehler))
            if fehler.http_status in (401, 404):
                return  # Token falsch – weiter versuchen hilft nicht
            abbruch.wait(3)
            continue
        if neu and not abbruch.is_set():
            _melden(bote.gefunden, neu)


class ChatSucheDialog(QDialog):
    """Wartet, bis jemand dem Bot schreibt, und bietet diesen Chat als Empfänger an."""

    def __init__(self, parent: QWidget | None, telegram: nm.Telegram, bot_name: str = "",
                 vorhanden: set[int] | None = None):
        super().__init__(parent)
        self.setWindowTitle("Chat suchen")
        self.setMinimumWidth(460)
        self.ergebnis: list[nm.TelegramChat] = []
        self._vorhanden = vorhanden or set()
        self._abbruch = threading.Event()

        bot = f" <b>@{bot_name}</b>" if bot_name else ""
        schritte = [
            f"<b>1.</b> Öffne in Telegram den Chat mit deinem Bot{bot} und tippe auf <b>Starten</b> "
            "– oder schicke ihm eine beliebige Nachricht.",
            "<b>2.</b> Für eine Gruppe: Füge den Bot der Gruppe hinzu und schicke dort <b>/start</b>.",
        ]
        oeffnen = _knopf(f"Chat mit @{bot_name} öffnen" if bot_name else "Telegram öffnen",
                         lambda: QDesktopServices.openUrl(QUrl(f"https://t.me/{bot_name}")))
        oeffnen.setVisible(bool(bot_name))

        self.status = QLabel("Warte auf eine Nachricht an den Bot …")
        self.status.setWordWrap(True)
        self.fortschritt = QProgressBar()
        self.fortschritt.setRange(0, 0)  # läuft hin und her: "wird gesucht"
        self.fortschritt.setTextVisible(False)
        self.fortschritt.setMaximumHeight(8)
        self.liste = QListWidget()
        self.liste.setMaximumHeight(110)
        self.liste.hide()
        self.liste.itemChanged.connect(lambda _: self._knoepfe_aktualisieren())

        knoepfe = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self._uebernehmen = knoepfe.button(QDialogButtonBox.StandardButton.Ok)
        self._uebernehmen.setText("Übernehmen")
        self._uebernehmen.setEnabled(False)
        knoepfe.button(QDialogButtonBox.StandardButton.Cancel).setText("Abbrechen")
        knoepfe.accepted.connect(self.accept)
        knoepfe.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        for schritt in schritte:  # einzelne Labels: mehrzeiliger Rich-Text würde sonst abgeschnitten
            label = QLabel(schritt)
            label.setWordWrap(True)
            layout.addWidget(label)
        layout.addWidget(oeffnen, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addSpacing(8)
        layout.addWidget(self.status)
        layout.addWidget(self.fortschritt)
        layout.addWidget(self.liste)
        layout.addSpacing(8)
        layout.addWidget(knoepfe)

        bote = _SucheBote(self)
        bote.gefunden.connect(self._gefunden)
        bote.fehler.connect(self._fehler)
        threading.Thread(target=_chats_suchen, args=(telegram, self._abbruch, bote),
                         name="chat-suche", daemon=True).start()

    def _gefunden(self, chats: list[nm.TelegramChat]) -> None:
        for chat in chats:
            eintrag = QListWidgetItem(chat.bezeichnung)
            eintrag.setData(CHAT_ROLLE, chat)
            if chat.id in self._vorhanden:
                eintrag.setText(f"{chat.bezeichnung} – schon eingetragen")
                eintrag.setFlags(Qt.ItemFlag.NoItemFlags)
            else:
                eintrag.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
                eintrag.setCheckState(Qt.CheckState.Checked)
            self.liste.addItem(eintrag)
        self.liste.show()
        _ergebnis(self.status, True, "Gefunden! Diese Chats bekommen nach dem Speichern die Meldungen "
                                     "(weitere können sich noch melden):")
        self._knoepfe_aktualisieren()

    def _fehler(self, text: str) -> None:
        _ergebnis(self.status, False, text)

    def _ausgewaehlt(self) -> list[nm.TelegramChat]:
        eintraege = (self.liste.item(i) for i in range(self.liste.count()))
        return [e.data(CHAT_ROLLE) for e in eintraege if e.checkState() == Qt.CheckState.Checked]

    def _knoepfe_aktualisieren(self) -> None:
        self._uebernehmen.setEnabled(bool(self._ausgewaehlt()))

    def accept(self) -> None:
        self.ergebnis = self._ausgewaehlt()
        super().accept()

    def done(self, ergebnis: int) -> None:
        self._abbruch.set()  # Suche beenden, sobald der Dialog zugeht
        super().done(ergebnis)


# --- Einstellungsfenster ---------------------------------------------------------

class EinstellungsDialog(QDialog):
    REITER_ALLGEMEIN, REITER_TELEGRAM = 0, 1

    def __init__(self, parent: QWidget | None, konfig: nm.Konfiguration, zugang: TelegramZugang,
                 oberflaeche: Oberflaeche, autostart: Autostart | None, hat_infobereich: bool,
                 telegram_fabrik: TelegramFabrik = nm.Telegram):
        super().__init__(parent)
        self.setWindowTitle("Einstellungen")
        self.setMinimumWidth(540)
        self._konfig = konfig
        self._fabrik = telegram_fabrik
        self._autostart = autostart
        self._bot_name = ""      # Benutzername des Bots, sobald der Token geprüft ist
        self._token_nummer = 0   # verwirft Prüfergebnisse zu einem inzwischen geänderten Token
        self._test_nummer = 0

        # Ergebnisse (gültig nach accept)
        self.konfig_werte: dict[str, Any] = {}
        self.zugang = zugang
        self.oberflaeche = oberflaeche
        self.autostart_an: bool | None = None

        self.reiter = QTabWidget()
        self.reiter.addTab(self._allgemein_erstellen(konfig, oberflaeche, hat_infobereich), "Allgemein")
        self.reiter.addTab(self._telegram_erstellen(konfig, zugang), "Telegram")

        self.fehler = QLabel()
        self.fehler.setWordWrap(True)
        self.fehler.setStyleSheet(f"color: {STATUSFARBEN[nm.OFFLINE]};")
        self.fehler.hide()

        knoepfe = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        knoepfe.button(QDialogButtonBox.StandardButton.Save).setText("Speichern")
        knoepfe.button(QDialogButtonBox.StandardButton.Cancel).setText("Abbrechen")
        knoepfe.accepted.connect(self.accept)
        knoepfe.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(self.reiter)
        layout.addWidget(self.fehler)
        layout.addWidget(knoepfe)

    # =========================================================================
    # Reiter "Allgemein"
    # =========================================================================

    def _allgemein_erstellen(self, konfig: nm.Konfiguration, oberflaeche: Oberflaeche,
                             hat_infobereich: bool) -> QWidget:
        self.intervall = QSpinBox()
        self.intervall.setRange(5, 24 * 3600)
        self.intervall.setSingleStep(5)
        self.intervall.setValue(round(konfig.intervall_sekunden))
        _einheit(self.intervall, "Sekunde", "Sekunden")
        self.fehlversuche = QSpinBox()
        self.fehlversuche.setRange(1, 100)
        self.fehlversuche.setValue(konfig.fehlversuche_bis_alarm)
        _einheit(self.fehlversuche, "Fehlversuch", "Fehlversuchen")
        self.alarm_hinweis = _hinweis()
        for feld in (self.intervall, self.fehlversuche):
            feld.valueChanged.connect(self._alarm_hinweis_aktualisieren)
        self._alarm_hinweis_aktualisieren()

        pruefung = QGroupBox("Prüfung")
        formular = QFormLayout(pruefung)
        formular.addRow("Prüfen alle:", self.intervall)
        formular.addRow("Alarm nach:", self.fehlversuche)
        formular.addRow(self.alarm_hinweis)

        self.ping_timeout = QSpinBox()
        self.ping_timeout.setRange(1, 30)  # ping kennt nur ganze Sekunden
        self.ping_timeout.setValue(math.ceil(konfig.ping_timeout_sekunden))
        _einheit(self.ping_timeout, "Sekunde", "Sekunden")
        self.port_timeout = QDoubleSpinBox()
        self.port_timeout.setDecimals(1)
        self.port_timeout.setRange(0.1, 30)
        self.port_timeout.setSingleStep(0.5)
        self.port_timeout.setValue(konfig.port_timeout_sekunden)
        _einheit(self.port_timeout, "Sekunde", "Sekunden")

        wartezeit = QGroupBox("Wartezeit auf eine Antwort")
        formular = QFormLayout(wartezeit)
        formular.addRow("Ping:", self.ping_timeout)
        formular.addRow("Port-Verbindung:", self.port_timeout)
        formular.addRow(_hinweis("Bei langsamen Verbindungen (z. B. über VPN oder WLAN-Repeater) "
                                 "kann eine längere Wartezeit Fehlalarme vermeiden."))

        self.autostart_box = QCheckBox("Beim Anmelden automatisch starten")
        if self._autostart is None:
            self.autostart_box.setEnabled(False)
            self.autostart_box.setToolTip("Auf diesem System nicht verfügbar")
        else:
            try:
                self.autostart_box.setChecked(self._autostart.aktiv())
            except OSError:
                pass
            self.autostart_box.setToolTip(f"Eintrag: {self._autostart.ort}")
        self.hintergrund = QCheckBox("Beim Schließen des Fensters im Hintergrund weiterlaufen")
        self.hintergrund.setChecked(oberflaeche.im_hintergrund)
        self.desktop = QCheckBox("Desktop-Benachrichtigungen bei Ausfällen anzeigen")
        self.desktop.setChecked(oberflaeche.desktop_benachrichtigungen)

        start = QGroupBox("Start und Hintergrund")
        spalte = QVBoxLayout(start)
        spalte.addWidget(self.autostart_box)
        spalte.addWidget(_hinweis(f"{APP_NAME} startet dann ohne Fenster, nur mit dem Symbol {infobereich_ort()}."
                                  if hat_infobereich else f"{APP_NAME} startet dann mit seinem Fenster."))
        spalte.addSpacing(6)
        spalte.addWidget(self.hintergrund)
        spalte.addWidget(self.desktop)
        if not hat_infobereich:
            for box in (self.hintergrund, self.desktop):
                box.setEnabled(False)
            spalte.addWidget(_hinweis("Diese beiden Optionen brauchen einen Infobereich in der Taskleiste "
                                      "bzw. Kontrollleiste – auf diesem System gibt es keinen."))

        seite = QWidget()
        layout = QVBoxLayout(seite)
        for gruppe in (pruefung, wartezeit, start):
            layout.addWidget(gruppe)
        layout.addStretch()
        return seite

    def _alarm_hinweis_aktualisieren(self) -> None:
        self.alarm_hinweis.setText(alarm_hinweis(self.intervall.value(), self.fehlversuche.value()))

    # =========================================================================
    # Reiter "Telegram"
    # =========================================================================

    def _telegram_erstellen(self, konfig: nm.Konfiguration, zugang: TelegramZugang) -> QWidget:
        einleitung = _hinweis("Netmon kann Ausfälle zusätzlich per Telegram melden und auf Befehle wie "
                              "/status antworten – so bist du auch unterwegs informiert.")
        self.telegram_aktiv = QCheckBox("Meldungen per Telegram senden")
        self.telegram_aktiv.setChecked(konfig.telegram_aktiv)

        # 1. Bot
        self.token = QLineEdit(placeholderText="z. B. 123456789:ABCdefGhIJKlmNoPQRstuVwxyZ")
        self.token.setEchoMode(QLineEdit.EchoMode.Password)
        self.token.setText(zugang.token)
        farbe = self.palette().color(QPalette.ColorRole.PlaceholderText)
        self._token_zeigen = self.token.addAction(linien_icon("auge", farbe), QLineEdit.ActionPosition.TrailingPosition)
        self._token_zeigen.setToolTip("Token anzeigen")
        self._token_zeigen.triggered.connect(self._token_sichtbar_umschalten)
        self.token_status = QLabel()
        self.token_status.setWordWrap(True)
        self._token_timer = QTimer(self, singleShot=True, interval=600)
        self._token_timer.timeout.connect(self._token_pruefen)
        self.token.textChanged.connect(self._token_geaendert)
        anleitung = _hinweis(f'Einen eigenen Bot legst du in Telegram bei <a href="{BOTFATHER_URL}">@BotFather</a> '
                             "mit dem Befehl /newbot an. Er schickt dir danach den Token.")
        anleitung.setTextFormat(Qt.TextFormat.RichText)
        anleitung.setOpenExternalLinks(True)

        self.gruppe_bot = QGroupBox("Bot")
        formular = QFormLayout(self.gruppe_bot)
        formular.addRow("Bot-Token:", self.token)
        formular.addRow("", self.token_status)
        formular.addRow(anleitung)

        # 2. Empfänger
        self.chats = QListWidget()
        self.chats.setMaximumHeight(96)
        self.chats.itemSelectionChanged.connect(self._knoepfe_aktualisieren)
        for chat in zugang.chats:
            self._chat_eintragen(chat)
        self.chats_leer = _hinweis("Noch kein Empfänger eingetragen. Mit „Chat suchen“ findet Netmon "
                                   "deinen Chat automatisch, sobald du dem Bot schreibst.")
        self.knopf_suchen = _knopf("Chat suchen …", self.chat_suchen)
        self.knopf_eingeben = _knopf("Chat-ID eingeben …", self.chat_eingeben)
        self.knopf_entfernen = _knopf("Entfernen", self.chats_entfernen)
        knoepfe = QHBoxLayout()
        for knopf in (self.knopf_suchen, self.knopf_eingeben, self.knopf_entfernen):
            knoepfe.addWidget(knopf)
        knoepfe.addStretch()

        self.gruppe_empfaenger = QGroupBox("Empfänger")
        spalte = QVBoxLayout(self.gruppe_empfaenger)
        spalte.addWidget(self.chats)
        spalte.addWidget(self.chats_leer)
        spalte.addLayout(knoepfe)
        spalte.addWidget(_hinweis("Nur diese Chats bekommen Meldungen und dürfen dem Bot Befehle geben."))

        # 3. Optionen
        self.start_stopp = QCheckBox("Nachricht beim Starten und Beenden von Netmon")
        self.start_stopp.setChecked(konfig.start_stopp_nachricht)
        self.befehle = QCheckBox("Auf Befehle antworten (/status, /pruefen, /stumm …)")
        self.befehle.setChecked(konfig.bot_befehle)
        self.gruppe_optionen = QGroupBox("Optionen")
        spalte = QVBoxLayout(self.gruppe_optionen)
        spalte.addWidget(self.start_stopp)
        spalte.addWidget(self.befehle)

        # Testnachricht
        self.test_knopf = _knopf("Testnachricht senden", self.test_senden)
        self.test_ergebnis = QLabel()
        self.test_ergebnis.setWordWrap(True)
        self.test_zeile = QWidget()
        zeile = QHBoxLayout(self.test_zeile)
        zeile.setContentsMargins(0, 0, 0, 0)
        zeile.addWidget(self.test_knopf, 0, Qt.AlignmentFlag.AlignTop)
        zeile.addWidget(self.test_ergebnis, 1)

        seite = QWidget()
        layout = QVBoxLayout(seite)
        layout.addWidget(einleitung)
        layout.addWidget(self.telegram_aktiv)
        for teil in (self.gruppe_bot, self.gruppe_empfaenger, self.gruppe_optionen, self.test_zeile):
            layout.addWidget(teil)
        layout.addStretch()

        self.telegram_aktiv.toggled.connect(self._knoepfe_aktualisieren)
        self._token_geaendert(pruefen_nach_ms=0)
        return seite

    def _token(self) -> str:
        return self.token.text().strip()

    def _token_sichtbar_umschalten(self) -> None:
        sichtbar = self.token.echoMode() == QLineEdit.EchoMode.Password
        self.token.setEchoMode(QLineEdit.EchoMode.Normal if sichtbar else QLineEdit.EchoMode.Password)
        self._token_zeigen.setToolTip("Token verbergen" if sichtbar else "Token anzeigen")

    def _token_geaendert(self, *_, pruefen_nach_ms: int = 600) -> None:
        self._token_nummer += 1
        self._bot_name = ""
        self._token_timer.stop()
        token = self._token()
        if not token:
            _ergebnis(self.token_status, None, "")
        elif not token_gueltig(token):
            _ergebnis(self.token_status, False, "Das sieht nicht wie ein Bot-Token aus "
                                                "(Aufbau: Zahlen, Doppelpunkt, mindestens 20 Zeichen).")
        else:
            _ergebnis(self.token_status, None, "Token wird geprüft …")
            self._token_timer.start(pruefen_nach_ms)
        self._knoepfe_aktualisieren()

    def _token_pruefen(self) -> None:
        token, nummer, fabrik = self._token(), self._token_nummer, self._fabrik
        im_hintergrund(lambda: fabrik(token, []).anfrage("getMe", timeout=10),
                       lambda ergebnis: self._token_geprueft(nummer, ergebnis), self)

    def _token_geprueft(self, nummer: int, ergebnis: Any) -> None:
        if nummer != self._token_nummer:
            return  # Token wurde inzwischen geändert
        if isinstance(ergebnis, nm.TelegramFehler):
            _ergebnis(self.token_status, False, telegram_fehler_text(ergebnis))
        elif isinstance(ergebnis, Exception) or not isinstance(ergebnis, dict):
            _ergebnis(self.token_status, False, f"Prüfung fehlgeschlagen: {ergebnis}")
        else:
            self._bot_name = str(ergebnis.get("username", ""))
            anzeige = str(ergebnis.get("first_name", "")) or self._bot_name
            _ergebnis(self.token_status, True, f"✓ Verbunden mit dem Bot „{anzeige}“ (@{self._bot_name})")
        self._knoepfe_aktualisieren()

    # --- Empfänger ----------------------------------------------------------

    def _chat_liste(self) -> list[nm.TelegramChat]:
        return [self.chats.item(i).data(CHAT_ROLLE) for i in range(self.chats.count())]

    def _chat_eintragen(self, chat: nm.TelegramChat) -> None:
        if chat.id in {c.id for c in self._chat_liste()}:
            return
        eintrag = QListWidgetItem(chat.bezeichnung)
        eintrag.setData(CHAT_ROLLE, chat)
        self.chats.addItem(eintrag)

    def chat_suchen(self) -> None:
        if not token_gueltig(self._token()):
            return
        telegram = self._fabrik(self._token(), [])
        dialog = ChatSucheDialog(self, telegram, self._bot_name, {c.id for c in self._chat_liste()})
        if dialog.exec() == QDialog.DialogCode.Accepted:
            for chat in dialog.ergebnis:
                self._chat_eintragen(chat)
            self._knoepfe_aktualisieren()

    def chat_eingeben(self) -> None:
        text, ok = QInputDialog.getText(
            self, "Chat-ID eingeben",
            "Chat-ID (bei Gruppen beginnt sie mit einem Minus, z. B. -1001234567890):")
        if not ok or not text.strip():
            return
        if not re.fullmatch(r"-?[0-9]{1,20}", text.strip()):
            QMessageBox.warning(self, "Chat-ID eingeben", f"„{text.strip()}“ ist keine gültige Chat-ID. "
                                "Sie besteht nur aus Ziffern, bei Gruppen mit einem Minus davor.")
            return
        self._chat_eintragen(nm.TelegramChat(int(text.strip())))
        self._knoepfe_aktualisieren()

    def chats_entfernen(self) -> None:
        for eintrag in self.chats.selectedItems():
            self.chats.takeItem(self.chats.row(eintrag))
        self._knoepfe_aktualisieren()

    def _knoepfe_aktualisieren(self) -> None:
        aktiv = self.telegram_aktiv.isChecked()
        for teil in (self.gruppe_bot, self.gruppe_empfaenger, self.gruppe_optionen, self.test_zeile):
            teil.setEnabled(aktiv)
        token_ok = token_gueltig(self._token())
        hat_chats = self.chats.count() > 0
        self.chats.setVisible(hat_chats)
        self.chats_leer.setVisible(not hat_chats)
        self.knopf_suchen.setEnabled(token_ok)
        self.knopf_entfernen.setEnabled(bool(self.chats.selectedItems()))
        self.test_knopf.setEnabled(token_ok and hat_chats)
        self.test_knopf.setToolTip("" if token_ok and hat_chats
                                   else "Dafür braucht es einen Bot-Token und mindestens einen Empfänger.")

    # --- Testnachricht ------------------------------------------------------

    def test_senden(self) -> None:
        token, chats, fabrik = self._token(), self._chat_liste(), self._fabrik
        self._test_nummer += 1
        nummer = self._test_nummer
        self.test_knopf.setEnabled(False)
        _ergebnis(self.test_ergebnis, None, "Wird gesendet …")

        def senden() -> list[tuple[nm.TelegramChat, str]]:
            telegram = fabrik(token, [c.id for c in chats])
            fehler = []
            for chat in chats:
                try:
                    telegram.anfrage("sendMessage", {"chat_id": chat.id, "text": TEST_NACHRICHT}, timeout=10)
                except nm.TelegramFehler as grund:
                    fehler.append((chat, telegram_fehler_text(grund)))
            return fehler

        im_hintergrund(senden, lambda ergebnis: self._test_fertig(nummer, len(chats), ergebnis), self)

    def _test_fertig(self, nummer: int, anzahl: int, ergebnis: Any) -> None:
        self._knoepfe_aktualisieren()
        if nummer != self._test_nummer:
            return
        if isinstance(ergebnis, Exception):
            _ergebnis(self.test_ergebnis, False, f"Senden fehlgeschlagen: {ergebnis}")
        elif not ergebnis:
            chats = "einen Chat" if anzahl == 1 else f"{anzahl} Chats"
            _ergebnis(self.test_ergebnis, True, f"✓ Gesendet an {chats} – schau in Telegram nach.")
        else:
            zeilen = [f"✗ {chat.bezeichnung}: {grund}" for chat, grund in ergebnis]
            _ergebnis(self.test_ergebnis, False, "\n".join(zeilen))

    # =========================================================================
    # Abschluss
    # =========================================================================

    def telegram_zeigen(self) -> None:
        self.reiter.setCurrentIndex(self.REITER_TELEGRAM)

    def _wert(self, alt: float, neu: float, gerundet: float) -> float:
        """Behält einen genaueren alten Wert (z. B. 7.5 s aus einer config.toml), wenn er
        im Fenster nicht verändert wurde."""
        return alt if gerundet == neu else neu

    def accept(self) -> None:
        token = self._token()
        if token and not token_gueltig(token):
            self.telegram_zeigen()
            self.token.setFocus()
            self.fehler.setText("Der Bot-Token hat nicht das richtige Format. Kopiere ihn noch einmal "
                                "vollständig aus dem Chat mit @BotFather – oder lass das Feld leer.")
            self.fehler.show()
            return
        k = self._konfig
        self.konfig_werte = {
            "intervall_sekunden": self._wert(k.intervall_sekunden, self.intervall.value(),
                                             round(k.intervall_sekunden)),
            "fehlversuche_bis_alarm": self.fehlversuche.value(),
            "ping_timeout_sekunden": self._wert(k.ping_timeout_sekunden, self.ping_timeout.value(),
                                                math.ceil(k.ping_timeout_sekunden)),
            "port_timeout_sekunden": self._wert(k.port_timeout_sekunden, self.port_timeout.value(),
                                                round(k.port_timeout_sekunden, 1)),
            "telegram_aktiv": self.telegram_aktiv.isChecked(),
            "start_stopp_nachricht": self.start_stopp.isChecked(),
            "bot_befehle": self.befehle.isChecked(),
        }
        self.zugang = TelegramZugang(token, self._chat_liste())
        self.oberflaeche = Oberflaeche(self.hintergrund.isChecked(), self.desktop.isChecked())
        self.autostart_an = self.autostart_box.isChecked() if self._autostart is not None else None
        super().accept()
