"""Tests für die Desktop-App. Laufen ohne Bildschirm (Qt "offscreen").
Werden übersprungen, wenn PySide6 nicht installiert ist."""

import ipaddress
import json
import socket
import os
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from netmon import kern as nm  # noqa: E402

try:
    from PySide6.QtCore import QCoreApplication, QSettings, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QDialog
except ImportError:  # pragma: no cover
    QApplication = None

if QApplication is not None:
    from netmon.autostart import (
        MacAutostart, WindowsAutostart, XdgAutostart, desktop_exec, startbefehl,
    )
    from netmon.einstellungen import (
        EinstellungsSpeicher, TelegramSpeicher, TelegramZugang, geraete_zusammenfuehren, leere_konfiguration,
    )
    from netmon.einstellungen_dialog import ChatSucheDialog, EinstellungsDialog, Oberflaeche
    from netmon.geraet_dialog import GeraetDialog, ports_auswerten
    from netmon.einzelinstanz import Einzelinstanz
    from netmon.hauptfenster import Hauptfenster
    from netmon.modell import SPALTE_STATUS
    from netmon.texte import dauer_kurz, namen_aufzaehlen as _namen
    from netmon import scan
    from netmon.scan_dialog import SPALTE_HINWEIS, SPALTE_NAME, ScanDialog

APP = None


def setUpModule():
    global APP
    if QApplication is None:
        raise unittest.SkipTest("PySide6 ist nicht installiert")
    QCoreApplication.setOrganizationName("Netmon-Test")
    QCoreApplication.setApplicationName("Netmon-Test")
    QSettings.setDefaultFormat(QSettings.Format.IniFormat)
    QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, tempfile.mkdtemp())
    APP = QApplication.instance() or QApplication([])


def warten_bis(bedingung, sekunden=5.0):
    ende = time.monotonic() + sekunden
    while time.monotonic() < ende:
        QApplication.processEvents()
        if bedingung():
            return True
        time.sleep(0.02)
    return bedingung()


def geraet(name, host="10.0.0.1", ports=(), ping=True):
    return nm.Geraet(name=name, host=host, ports=list(ports), ping=ping)


TOKEN = "123456789:" + "A" * 35


class FakeTelegramApi(nm.Telegram):
    """Ersetzt die Bot-API in den Tests (kein Netzwerk). senden/an_alle bleiben echt."""

    def __init__(self, token, chat_ids):
        super().__init__(token, chat_ids)
        self.anfragen = []
        self.fehler = {}  # Methode oder (Methode, chat_id) → TelegramFehler
        self.updates = []
        FakeTelegramApi.letzte = self

    @property
    def gesendet(self):
        return [(p["chat_id"], p["text"]) for m, p in self.anfragen if m == "sendMessage"]

    def anfrage(self, methode, parameter=None, timeout=15):
        parameter = dict(parameter or {})
        fehler = self.fehler.get((methode, parameter.get("chat_id"))) or self.fehler.get(methode)
        if fehler:
            raise fehler
        self.anfragen.append((methode, parameter))  # nur erfolgreiche Anfragen
        if methode == "getMe":
            return {"id": 1, "is_bot": True, "first_name": "Netmon Test", "username": "netmon_test_bot"}
        if methode == "getUpdates":
            if parameter.get("timeout"):
                time.sleep(0.05)  # Long-Polling andeuten, ohne die CPU zu belasten
            updates, self.updates = self.updates, []
            return updates
        return {}


class EinstellungenTest(unittest.TestCase):
    def setUp(self):
        self.ordner = Path(tempfile.mkdtemp())
        self.speicher = EinstellungsSpeicher(self.ordner)

    def test_ohne_datei_leer(self):
        self.assertEqual(self.speicher.laden().geraete, [])

    def test_speichern_und_laden(self):
        konfig = nm.konfiguration_auswerten({"geraet": [
            {"name": "NAS", "host": "192.168.1.2", "ports": [22]},
            {"name": "PC", "host": "pc.local", "ping": False, "ports": [3389]},
        ], "allgemein": {"intervall_sekunden": 30}})
        self.speicher.speichern(konfig)
        geladen = self.speicher.laden()
        self.assertEqual(geladen.geraete, konfig.geraete)
        self.assertEqual(geladen.intervall_sekunden, 30)
        self.assertEqual(json.loads(self.speicher.pfad.read_text("utf-8"))["version"], 1)
        self.assertEqual([p.name for p in self.ordner.iterdir()], ["einstellungen.json"])  # keine Reste

    def test_beschaedigte_datei(self):
        self.speicher.pfad.write_text("{kaputt", encoding="utf-8")
        with self.assertRaisesRegex(nm.KonfigFehler, "beschädigt"):
            self.speicher.laden()
        sicherung = self.speicher.beschaedigte_datei_sichern()
        self.assertTrue(sicherung.exists())
        self.assertEqual(self.speicher.laden().geraete, [])

    def test_ungueltige_werte_werden_nicht_gespeichert(self):
        konfig = leere_konfiguration()
        konfig.geraete.append(geraet("X", host="-c 5"))
        with self.assertRaises(nm.KonfigFehler):
            self.speicher.speichern(konfig)
        self.assertFalse(self.speicher.pfad.exists())

    def test_zusammenfuehren(self):
        liste, uebersprungen = geraete_zusammenfuehren([geraet("NAS")], [geraet("nas"), geraet("PC")])
        self.assertEqual([g.name for g in liste], ["NAS", "PC"])
        self.assertEqual([g.name for g in uebersprungen], ["nas"])


class HilfsfunktionenTest(unittest.TestCase):
    def test_ports(self):
        self.assertEqual(ports_auswerten("22, 443 22;8080"), [22, 443, 8080])
        self.assertEqual(ports_auswerten("  "), [])
        for falsch in ("abc", "0", "70000", "-1", "22²", "①"):
            with self.subTest(falsch), self.assertRaises(ValueError):
                ports_auswerten(falsch)

    def test_namen(self):
        self.assertEqual(_namen(["A"]), "A")
        self.assertEqual(_namen(["A", "B", "C"]), "A, B und C")
        self.assertEqual(_namen(["A", "B", "C", "D", "E"]), "A, B, C und 2 weitere")

    def test_dauer_kurz(self):
        from datetime import timedelta
        self.assertEqual(dauer_kurz(timedelta(days=3, hours=2, minutes=5)), "3 Tg. 2 Std.")
        self.assertEqual(dauer_kurz(timedelta(seconds=40)), "40 Sek.")


class GeraetDialogTest(unittest.TestCase):
    def dialog(self, **kwargs):
        dlg = GeraetDialog(None, {"Router"}, **kwargs)
        self.addCleanup(dlg.deleteLater)
        return dlg

    def test_neues_geraet(self):
        dlg = self.dialog()
        self.assertFalse(dlg._speichern_knopf.isEnabled())
        dlg.name.setText("  NAS ")
        dlg.host.setText("192.168.1.20")
        dlg.ports.setText("22, 445")
        dlg.accept()
        self.assertEqual(dlg.ergebnis, geraet("NAS", "192.168.1.20", [22, 445]))

    def test_fehler_werden_angezeigt(self):
        faelle = [("router", "10.0.0.1", "", True, "schon ein Gerät"),
                  ("NAS", "nas..local", "", True, "gültige IP-Adresse"),
                  ("NAS", "10.0.0.1", "99999", True, "Portnummer"),
                  ("NAS", "10.0.0.1", "", False, "Ohne Ping")]
        for name, host, ports, ping, erwartet in faelle:
            with self.subTest(erwartet):
                dlg = self.dialog()
                dlg.name.setText(name)
                dlg.host.setText(host)
                dlg.ports.setText(ports)
                dlg.ping.setChecked(ping)
                dlg.accept()
                self.assertIsNone(dlg.ergebnis)
                self.assertIn(erwartet, dlg.fehler.text())

    def test_bearbeiten_vorbelegt(self):
        dlg = self.dialog(geraet=geraet("PC", "pc.local", [3389], ping=False))
        self.assertEqual((dlg.name.text(), dlg.host.text(), dlg.ports.text(), dlg.ping.isChecked()),
                         ("PC", "pc.local", "3389", False))

    def test_haeufige_ports_ergaenzen(self):
        dlg = self.dialog()
        dlg.ports.setText("22")
        dlg._port_hinzufuegen(443)
        dlg._port_hinzufuegen(22)
        self.assertEqual(dlg.ports.text(), "22, 443")

    def test_verbindung_testen(self):
        dlg = self.dialog()
        dlg.host.setText("10.0.0.1")
        with mock.patch.object(nm, "geraet_pruefen", return_value=(False, "keine Antwort auf Ping")):
            dlg._testen()
            self.assertTrue(warten_bis(lambda: "Nicht erreichbar" in dlg.test_ergebnis.text()))


class FensterTestBasis(unittest.TestCase):
    MIT_INFOBEREICH = False

    def setUp(self):
        patcher = mock.patch.object(nm.Monitor, "MIN_ABSTAND_SEKUNDEN", 0)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.erreichbar = {}
        self.freigabe = threading.Event()  # gelöscht = Prüfungen warten (zum Beobachten von Zwischenständen)
        self.freigabe.set()
        self.addCleanup(self.freigabe.set)
        self.speicher = EinstellungsSpeicher(Path(tempfile.mkdtemp()))
        QSettings().remove("oberflaeche")
        self.autostart = XdgAutostart(self.speicher.ordner / "autostart", ["netmon", "--minimiert"])
        self.fenster = Hauptfenster(self.speicher, nm.konfiguration_auswerten(
            {"allgemein": {"fehlversuche_bis_alarm": 1}}, geraete_pflicht=False), pruefer=self.pruefer,
            infobereich=self.MIT_INFOBEREICH, zugang=self.zugang(), autostart=self.autostart,
            telegram_fabrik=FakeTelegramApi)
        self.addCleanup(self.fenster.herunterfahren)

    def zugang(self):
        return None

    def pruefer(self, g, *_):
        self.freigabe.wait(5)
        ok = self.erreichbar.get(g.name, True)
        return ok, "" if ok else "keine Antwort auf Ping"

    def zustaende(self):
        return {g.name: s.zustand for g, s in self.fenster.monitor.status_kopie()}


class HauptfensterTest(FensterTestBasis):
    def test_leerer_start(self):
        self.assertIs(self.fenster.stapel.currentWidget(), self.fenster.leer)
        self.assertFalse(self.fenster.banner.isVisibleTo(self.fenster))
        self.assertFalse(self.fenster.aktion_pruefen.isEnabled())

    def test_geraete_verwalten_und_status(self):
        f = self.fenster
        self.assertTrue(f._geraete_uebernehmen([geraet("NAS", "10.0.0.2"), geraet("Drucker", "10.0.0.3")], "ok"))
        self.assertIs(f.stapel.currentWidget(), f.tabelle)
        self.assertTrue(warten_bis(lambda: set(self.zustaende().values()) == {nm.ONLINE}))
        f.aktualisieren()
        self.assertEqual(f.banner.titel.text(), "Alles in Ordnung")
        self.assertEqual(f.modell.rowCount(), 2)

        # Gespeichert?
        self.assertEqual([g.name for g in self.speicher.laden().geraete], ["NAS", "Drucker"])

        # "Jetzt prüfen" zeigt die Störung sofort, löst aber keinen Alarm aus
        self.erreichbar["Drucker"] = False
        self.freigabe.clear()
        f.jetzt_pruefen()
        self.assertEqual(f.status_links.text(), "Prüfe alle Geräte …")
        self.freigabe.set()
        self.assertTrue(warten_bis(lambda: self.zustaende()["Drucker"] == nm.GESTOERT))
        self.assertTrue(warten_bis(lambda: (f.aktualisieren(), f.status_links.text())[1].startswith("Letzte Prüfung")))
        self.assertEqual(f.banner.titel.text(), "Störung wird beobachtet")
        self.assertEqual(f.proxy.index(1, SPALTE_STATUS).data(), "Gestört")  # ohne (0/1)

        # Erst eine reguläre Runde löst den Alarm aus → Banner und Sortierung nach Status
        f.monitor.pruefrunde()
        self.assertEqual(self.zustaende()["Drucker"], nm.OFFLINE)
        f.aktualisieren()
        self.assertEqual(f.banner.titel.text(), "Drucker ist nicht erreichbar")
        self.assertIn("Keine Antwort auf Ping", f.banner.text.text())
        f.tabelle.sortByColumn(SPALTE_STATUS, Qt.SortOrder.AscendingOrder)
        self.assertEqual(f.proxy.index(0, 1).data(), "Drucker")

        # Suche
        f.suche.setText("nas")
        self.assertEqual(f.proxy.rowCount(), 1)
        f.suche.clear()

        # Entfernen: erst abbrechen, dann bestätigen
        f._auswaehlen("Drucker")
        self.assertEqual([g.name for g in f.ausgewaehlte_geraete()], ["Drucker"])
        with mock.patch.object(f, "_bestaetigen", return_value=False):
            f.geraete_entfernen()
        self.assertEqual(len(f.monitor.konfig.geraete), 2)
        with mock.patch.object(f, "_bestaetigen", return_value=True):
            f.geraete_entfernen()
        self.assertEqual(list(self.zustaende()), ["NAS"])
        self.assertEqual([g.name for g in self.speicher.laden().geraete], ["NAS"])
        self.assertEqual(self.zustaende()["NAS"], nm.ONLINE)  # Status bleibt beim Entfernen anderer erhalten

    def test_bearbeiten_behaelt_auswahl(self):
        f = self.fenster
        f._geraete_uebernehmen([geraet("A", "10.0.0.1"), geraet("B", "10.0.0.2")], "ok")
        f._auswaehlen("B")
        with mock.patch("netmon.hauptfenster.GeraetDialog") as dialog_klasse:
            dialog = dialog_klasse.return_value
            dialog.exec.return_value = 1
            dialog.ergebnis = geraet("B neu", "10.0.0.2")
            f.geraet_bearbeiten()
        self.assertEqual([g.name for g in f.monitor.konfig.geraete], ["A", "B neu"])
        self.assertEqual([g.name for g in f.ausgewaehlte_geraete()], ["B neu"])

    def test_speicherfehler_aendert_nichts(self):
        f = self.fenster
        with mock.patch.object(self.speicher, "speichern", side_effect=OSError("Datenträger voll")), \
                mock.patch("netmon.hauptfenster.QMessageBox.critical") as fehlermeldung:
            self.assertFalse(f._geraete_uebernehmen([geraet("A")], "ok"))
        fehlermeldung.assert_called_once()
        self.assertEqual(f.monitor.konfig.geraete, [])

    def test_importieren(self):
        f = self.fenster
        f._geraete_uebernehmen([geraet("Router", "10.0.0.1")], "ok")
        toml = Path(tempfile.mkdtemp()) / "config.toml"
        toml.write_text('[[geraet]]\nname = "router"\nhost = "10.0.0.9"\n\n'
                        '[[geraet]]\nname = "NAS"\nhost = "10.0.0.2"\nports = [22]\n', encoding="utf-8")
        with mock.patch("netmon.hauptfenster.QFileDialog.getOpenFileName", return_value=(str(toml), "")), \
                mock.patch("netmon.hauptfenster.QMessageBox.information") as info:
            f.importieren()
        self.assertEqual([g.name for g in f.monitor.konfig.geraete], ["Router", "NAS"])
        self.assertIn("übersprungen", info.call_args.args[2].lower())

    def test_monitor_stoppt_beim_schliessen(self):
        self.fenster.close()
        self.fenster._monitor_thread.join(timeout=2)
        self.assertFalse(self.fenster._monitor_thread.is_alive())


class HintergrundTest(FensterTestBasis):
    """Symbol im Infobereich, Benachrichtigungen, Pause und Weiterlaufen im Hintergrund."""
    MIT_INFOBEREICH = True

    def setUp(self):
        super().setUp()
        QSettings().remove("hinweise/hintergrund")
        self.gemeldet = []
        patcher = mock.patch.object(self.fenster.infobereich, "melden",
                                    side_effect=lambda *a, **k: self.gemeldet.append((a, k)))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_schliessen_laeuft_im_hintergrund_weiter(self):
        f = self.fenster
        f.show()
        self.assertFalse(QApplication.quitOnLastWindowClosed())
        f.close()
        self.assertFalse(f.isVisible())
        self.assertTrue(f._monitor_thread.is_alive())
        self.assertEqual(len(self.gemeldet), 1)
        self.assertIn("läuft im Hintergrund weiter", self.gemeldet[0][0][0])
        f.zeigen()
        self.assertTrue(f.isVisible())
        f.close()
        self.assertEqual(len(self.gemeldet), 1)  # Hinweis nur beim ersten Mal

        with mock.patch("netmon.hauptfenster.QApplication.quit") as quit:
            f.beenden()
        quit.assert_called_once()
        f._monitor_thread.join(timeout=2)
        self.assertFalse(f._monitor_thread.is_alive())
        self.assertFalse(f.infobereich.isVisible())

    def test_beenden_durch_das_system(self):
        f = self.fenster
        f.show()
        f.beenden_vormerken()  # z. B. Abmelden oder "Beenden" im Dock
        f.close()
        f._monitor_thread.join(timeout=2)
        self.assertFalse(f._monitor_thread.is_alive())

    def test_benachrichtigung_bei_ausfall_und_klick(self):
        f = self.fenster
        f._geraete_uebernehmen([geraet("NAS", "10.0.0.2"), geraet("Drucker", "10.0.0.3")], "ok")
        self.assertTrue(warten_bis(lambda: set(self.zustaende().values()) == {nm.ONLINE}))
        self.erreichbar["Drucker"] = False
        f.monitor.pruefrunde()  # aus dem Testthread – wie aus dem Prüf-Thread über ein Signal zugestellt
        self.assertTrue(warten_bis(lambda: self.gemeldet))
        (titel, text, kritisch), _ = self.gemeldet[-1]
        self.assertEqual(titel, "Drucker ist nicht erreichbar")
        self.assertIn("Keine Antwort auf Ping", text)
        self.assertTrue(kritisch)
        self.assertEqual(f.infobereich.status_aktion.text(), "Drucker ist nicht erreichbar")
        self.assertIn("Drucker ist nicht erreichbar", f.infobereich.toolTip())

        # Klick auf die Benachrichtigung zeigt das Fenster und wählt das Gerät aus
        f.hide()
        f.infobereich.messageClicked.emit()
        self.assertTrue(f.isVisible())
        self.assertEqual([g.name for g in f.ausgewaehlte_geraete()], ["Drucker"])

        self.erreichbar["Drucker"] = True
        f.monitor.pruefrunde()
        self.assertTrue(warten_bis(lambda: self.gemeldet[-1][0][0] == "Drucker ist wieder erreichbar"))
        f.aktualisieren()
        self.assertEqual(f.infobereich.status_aktion.text(), "Alles in Ordnung")

    def test_pause_haelt_benachrichtigungen_zurueck(self):
        f = self.fenster
        f._geraete_uebernehmen([geraet("NAS", "10.0.0.2")], "ok")
        self.assertTrue(warten_bis(lambda: self.zustaende()["NAS"] == nm.ONLINE))
        self.assertFalse(f.aktion_fortsetzen.isEnabled())
        self.assertEqual(f.pause_knopf.text(), "Benachrichtigungen")

        bis = datetime.now() + timedelta(hours=1)
        f.pausieren(bis)
        self.assertEqual(f.monitor.stumm_bis, bis)
        self.assertTrue(f.pause_knopf.text().startswith("Pausiert bis "))
        self.assertTrue(f.aktion_fortsetzen.isEnabled())
        self.assertTrue(f.pause_info.isVisible())
        self.assertIn("pausiert bis", f.infobereich.toolTip())

        self.erreichbar["NAS"] = False
        f.monitor.pruefrunde()
        QApplication.processEvents()
        self.assertEqual(self.gemeldet, [])  # während der Pause keine Benachrichtigung

        f.fortsetzen()
        self.assertTrue(warten_bis(lambda: self.gemeldet))
        self.assertIn("Pause beendet – 1 Meldung", self.gemeldet[-1][0][0])
        self.assertIn("NAS", self.gemeldet[-1][0][1])
        self.assertTrue(warten_bis(lambda: f.pause_knopf.text() == "Benachrichtigungen"))
        self.assertFalse(f.aktion_fortsetzen.isEnabled())

    def test_pause_ueber_das_menue(self):
        f = self.fenster
        texte = [a.text() for a in f.pause_menue.actions() if a.text()]
        self.assertEqual(texte, ["Für 30 Minuten", "Für 1 Stunde", "Für 4 Stunden", "Bis 8:00 Uhr morgens", "Fortsetzen"])
        vorher = datetime.now()
        next(a for a in f.pause_menue.actions() if a.text() == "Für 1 Stunde").trigger()
        self.assertAlmostEqual((f.pausiert_bis() - vorher).total_seconds(), 3600, delta=5)
        next(a for a in f.pause_menue.actions() if a.text() == "Bis 8:00 Uhr morgens").trigger()
        self.assertEqual((f.pausiert_bis().hour, f.pausiert_bis().minute), (8, 0))
        # Das Pause-Menü steckt auch im Menü des Symbols im Infobereich
        self.assertIn(f.pause_menue.menuAction(), f.infobereich.menue.actions())

    def test_abgelaufene_pause_gilt_als_beendet(self):
        f = self.fenster
        f.monitor.stumm_bis = datetime.now() - timedelta(seconds=1)
        f.aktualisieren()
        self.assertIsNone(f.pausiert_bis())
        self.assertEqual(f.pause_knopf.text(), "Benachrichtigungen")

    def test_symbol_zeigt_den_zustand(self):
        f = self.fenster
        f._geraete_uebernehmen([geraet("NAS", "10.0.0.2")], "ok")
        self.erreichbar["NAS"] = False
        f.monitor.pruefrunde()
        f.aktualisieren()
        self.assertEqual(f.infobereich._zustand, nm.OFFLINE)
        self.assertFalse(f.infobereich.icon().isNull())


class EinzelinstanzTest(unittest.TestCase):
    def test_zweiter_start_holt_das_fenster(self):
        ordner = Path(tempfile.mkdtemp())
        erste = Einzelinstanz(ordner)
        self.assertTrue(erste.sperren())
        self.addCleanup(erste.freigeben)
        aufrufe = []
        erste.aufgerufen.connect(lambda: aufrufe.append(1))

        zweite = Einzelinstanz(ordner)
        self.assertFalse(zweite.sperren())
        ergebnis = []
        # Der zweite Start wartet blockierend; die erste Instanz antwortet über die Ereignisschleife
        thread = threading.Thread(target=lambda: ergebnis.append(zweite.vorhandene_aufrufen(2000)))
        thread.start()
        self.assertTrue(warten_bis(lambda: aufrufe))
        thread.join(3)
        self.assertEqual(ergebnis, [True])

    def test_ohne_laufende_instanz(self):
        ordner = Path(tempfile.mkdtemp())
        self.assertFalse(Einzelinstanz(ordner).vorhandene_aufrufen(200))
        instanz = Einzelinstanz(ordner)
        self.assertTrue(instanz.sperren())
        instanz.freigeben()
        self.assertTrue(Einzelinstanz(ordner).sperren())  # nach dem Freigeben wieder frei


class TelegramSpeicherTest(unittest.TestCase):
    def setUp(self):
        self.ordner = Path(tempfile.mkdtemp())
        self.speicher = TelegramSpeicher(self.ordner)

    def test_ohne_datei_nicht_eingerichtet(self):
        self.assertEqual(self.speicher.laden(), TelegramZugang())

    def test_speichern_und_laden(self):
        zugang = TelegramZugang(TOKEN, [nm.TelegramChat(42, "Umut"), nm.TelegramChat(-100123)])
        self.speicher.speichern(zugang)
        self.assertEqual(self.speicher.laden(), zugang)
        self.assertEqual(self.speicher.laden().chat_ids, [42, -100123])
        self.assertEqual([p.name for p in self.ordner.iterdir()], ["telegram.json"])  # keine Reste
        if os.name == "posix":
            self.assertEqual(self.speicher.pfad.stat().st_mode & 0o777, 0o600, "nur für den Benutzer lesbar")

    def test_beschaedigte_datei(self):
        for inhalt in ("{kaputt", "[]", '{"token": "abc"}', '{"chats": [{"id": "42"}]}',
                       '{"chats": [{"id": true}]}', '{"chats": 42}'):
            with self.subTest(inhalt):
                self.speicher.pfad.write_text(inhalt, encoding="utf-8")
                with self.assertRaises(nm.KonfigFehler) as fehler:
                    self.speicher.laden()
                self.assertNotIn(TOKEN, str(fehler.exception))

    def test_ungueltiger_token_wird_nicht_gespeichert(self):
        with self.assertRaises(nm.KonfigFehler):
            self.speicher.speichern(TelegramZugang("kein-token"))
        self.assertFalse(self.speicher.pfad.exists())


class AutostartTest(unittest.TestCase):
    def setUp(self):
        self.ordner = Path(tempfile.mkdtemp())

    def test_linux_desktop_datei(self):
        autostart = XdgAutostart(self.ordner / "autostart", ["/usr/bin/python3", "/opt/netmon/starten.py",
                                                             "--minimiert"])
        self.assertFalse(autostart.aktiv())
        autostart.einschalten()
        self.assertTrue(autostart.aktiv() and autostart.aktuell())
        inhalt = autostart.pfad.read_text("utf-8")
        self.assertIn("Exec=/usr/bin/python3 /opt/netmon/starten.py --minimiert\n", inhalt)
        self.assertIn("Name=Netmon\n", inhalt)
        # So schaltet z. B. GNOME einen Eintrag ab, ohne ihn zu löschen
        autostart.pfad.write_text(inhalt + "Hidden=true\n", "utf-8")
        self.assertFalse(autostart.aktiv())
        autostart.setzen(True)
        self.assertTrue(autostart.aktiv())
        autostart.setzen(False)
        self.assertFalse(autostart.pfad.exists())
        autostart.ausschalten()  # schon aus: kein Fehler

    def test_eintrag_wird_nach_dem_verschieben_aufgefrischt(self):
        alt = XdgAutostart(self.ordner, ["/alter/ort/netmon", "--minimiert"])
        alt.einschalten()
        neu = XdgAutostart(self.ordner, ["/neuer/ort/netmon", "--minimiert"])
        self.assertFalse(neu.aktuell())
        self.assertTrue(neu.auffrischen())
        self.assertIn("/neuer/ort/netmon", neu.pfad.read_text("utf-8"))
        self.assertFalse(neu.auffrischen())
        neu.ausschalten()
        self.assertFalse(neu.auffrischen(), "ein abgeschalteter Autostart wird nicht wieder angelegt")
        self.assertFalse(neu.pfad.exists())

    def test_exec_zeile_maskiert_sonderzeichen(self):
        self.assertEqual(desktop_exec(["/a/b", "--x"]), "/a/b --x")
        self.assertEqual(desktop_exec(["/home/max/Meine Apps/netmon"]), '"/home/max/Meine Apps/netmon"')
        self.assertEqual(desktop_exec(['/a/"b"$c']), r'"/a/\\"b\\"\\$c"')
        self.assertEqual(desktop_exec(["/a/100%"]), "/a/100%%")

    def test_macos_launch_agent(self):
        import plistlib
        autostart = MacAutostart(self.ordner / "LaunchAgents", ["/Applications/Netmon.app/Contents/MacOS/Netmon",
                                                                "--minimiert"])
        self.assertFalse(autostart.aktiv())
        autostart.einschalten()
        daten = plistlib.loads(autostart.pfad.read_bytes())
        self.assertEqual(daten["ProgramArguments"][-1], "--minimiert")
        self.assertTrue(daten["RunAtLoad"])
        self.assertTrue(autostart.aktiv() and autostart.aktuell())
        autostart.ausschalten()
        self.assertFalse(autostart.aktiv())

    def test_windows_registry(self):
        registry = {}

        class TestAutostart(WindowsAutostart):
            def _lesen(self, schluessel):
                return registry.get(schluessel)

            def _schreiben(self, wert):
                registry[self.SCHLUESSEL] = wert

            def _loeschen(self, schluessel):
                registry.pop(schluessel, None)

        autostart = TestAutostart([r"C:\Program Files\Netmon\Netmon.exe", "--minimiert"])
        self.assertFalse(autostart.aktiv())
        autostart.einschalten()
        self.assertEqual(registry[autostart.SCHLUESSEL], r'"C:\Program Files\Netmon\Netmon.exe" --minimiert')
        self.assertTrue(autostart.aktiv())
        registry[autostart.FREIGABE] = bytes([3]) + bytes(11)  # im Task-Manager deaktiviert
        self.assertFalse(autostart.aktiv())
        autostart.einschalten()
        self.assertTrue(autostart.aktiv())
        autostart.ausschalten()
        self.assertEqual(registry, {})

    def test_startbefehl(self):
        befehl = startbefehl()
        self.assertEqual(befehl[-1], "--minimiert")
        self.assertTrue(Path(befehl[0]).exists())
        self.assertTrue(befehl[1].endswith("starten.py"))


class EinstellungsDialogTest(unittest.TestCase):
    def dialog(self, konfig=None, zugang=None, autostart=None, infobereich=True):
        konfig = konfig or nm.konfiguration_auswerten({}, geraete_pflicht=False)
        dlg = EinstellungsDialog(None, konfig, zugang or TelegramZugang(), Oberflaeche(), autostart,
                                 infobereich, FakeTelegramApi)
        self.addCleanup(dlg.deleteLater)
        return dlg

    def test_werte_uebernehmen(self):
        autostart = XdgAutostart(Path(tempfile.mkdtemp()), ["netmon"])
        dlg = self.dialog(autostart=autostart)
        self.assertEqual((dlg.intervall.value(), dlg.fehlversuche.value()), (60, 3))
        self.assertEqual(dlg.fehlversuche.suffix(), " Fehlversuchen")
        self.assertIn("3 Minuten", dlg.alarm_hinweis.text())
        dlg.intervall.setValue(30)
        dlg.fehlversuche.setValue(1)
        self.assertEqual(dlg.fehlversuche.suffix(), " Fehlversuch")
        self.assertIn("30 Sekunden", dlg.alarm_hinweis.text())
        dlg.port_timeout.setValue(1.5)
        dlg.autostart_box.setChecked(True)
        dlg.desktop.setChecked(False)
        dlg.telegram_aktiv.setChecked(False)
        dlg.accept()
        self.assertEqual(dlg.result(), QDialog.DialogCode.Accepted)
        self.assertEqual(dlg.konfig_werte["intervall_sekunden"], 30)
        self.assertEqual(dlg.konfig_werte["fehlversuche_bis_alarm"], 1)
        self.assertEqual(dlg.konfig_werte["port_timeout_sekunden"], 1.5)
        self.assertFalse(dlg.konfig_werte["telegram_aktiv"])
        self.assertTrue(dlg.autostart_an)
        self.assertEqual(dlg.oberflaeche, Oberflaeche(im_hintergrund=True, desktop_benachrichtigungen=False))

    def test_genauere_werte_bleiben_erhalten(self):
        konfig = nm.konfiguration_auswerten({"allgemein": {"intervall_sekunden": 7.5, "ping_timeout_sekunden": 1.5}},
                                            geraete_pflicht=False)
        dlg = self.dialog(konfig)
        dlg.accept()
        self.assertEqual(dlg.konfig_werte["intervall_sekunden"], 7.5)
        self.assertEqual(dlg.konfig_werte["ping_timeout_sekunden"], 1.5)

    def test_ohne_infobereich_und_autostart(self):
        dlg = self.dialog(autostart=None, infobereich=False)
        self.assertFalse(dlg.autostart_box.isEnabled())
        self.assertFalse(dlg.hintergrund.isEnabled())
        dlg.accept()
        self.assertIsNone(dlg.autostart_an)

    def test_token_pruefen(self):
        dlg = self.dialog()
        self.assertFalse(dlg.knopf_suchen.isEnabled())
        dlg.token.setText("falsch")
        self.assertIn("nicht wie ein Bot-Token", dlg.token_status.text())
        dlg.token.setText(f"  {TOKEN} ")  # Leerzeichen vom Kopieren
        self.assertTrue(dlg.knopf_suchen.isEnabled())
        dlg._token_timer.setInterval(0)
        self.assertTrue(warten_bis(lambda: "Verbunden" in dlg.token_status.text()))
        self.assertIn("@netmon_test_bot", dlg.token_status.text())
        self.assertEqual(dlg._bot_name, "netmon_test_bot")
        self.assertFalse(dlg.test_knopf.isEnabled(), "ohne Empfänger keine Testnachricht")
        dlg.accept()
        self.assertEqual(dlg.zugang, TelegramZugang(TOKEN, []))

    def test_abgelehnter_token(self):
        class Abgelehnt(FakeTelegramApi):
            def anfrage(self, methode, parameter=None, timeout=15):
                raise nm.TelegramFehler("HTTP 401 Unauthorized", 401)

        dlg = EinstellungsDialog(None, leere_konfiguration(), TelegramZugang(TOKEN), Oberflaeche(), None, True,
                                 Abgelehnt)
        self.addCleanup(dlg.deleteLater)
        self.assertTrue(warten_bis(lambda: "kennt diesen Bot-Token nicht" in dlg.token_status.text()))

    def test_ungueltiger_token_verhindert_speichern(self):
        dlg = self.dialog()
        dlg.token.setText("123:abc")
        dlg.accept()
        self.assertNotEqual(dlg.result(), QDialog.DialogCode.Accepted)
        self.assertFalse(dlg.fehler.isHidden())
        self.assertEqual(dlg.reiter.currentIndex(), EinstellungsDialog.REITER_TELEGRAM)

    def test_chats_verwalten_und_testnachricht(self):
        dlg = self.dialog(zugang=TelegramZugang(TOKEN, [nm.TelegramChat(42, "Umut")]))
        self.assertEqual(dlg.chats.item(0).text(), "Umut (42)")
        with mock.patch("netmon.einstellungen_dialog.QInputDialog.getText", return_value=("-100123", True)):
            dlg.chat_eingeben()
        with mock.patch("netmon.einstellungen_dialog.QInputDialog.getText", return_value=("42", True)):
            dlg.chat_eingeben()  # schon vorhanden
        with mock.patch("netmon.einstellungen_dialog.QInputDialog.getText", return_value=("abc", True)), \
                mock.patch("netmon.einstellungen_dialog.QMessageBox.warning") as warnung:
            dlg.chat_eingeben()
        warnung.assert_called_once()
        self.assertEqual([c.id for c in dlg._chat_liste()], [42, -100123])

        # Testnachricht: an den einen Chat klappt es, der andere ist unbekannt
        class TeilweiseFehler(FakeTelegramApi):
            def __init__(self, token, chat_ids):
                super().__init__(token, chat_ids)
                self.fehler[("sendMessage", -100123)] = nm.TelegramFehler("HTTP 400 Bad Request: chat not found", 400)

        self.assertTrue(warten_bis(lambda: "Verbunden" in dlg.token_status.text()))  # Token-Prüfung abwarten
        dlg._fabrik = TeilweiseFehler
        self.assertTrue(dlg.test_knopf.isEnabled())
        dlg.test_senden()
        self.assertTrue(warten_bis(lambda: "✗" in dlg.test_ergebnis.text()))
        self.assertIn("Chat -100123: Chat nicht gefunden", dlg.test_ergebnis.text())
        self.assertEqual([chat for chat, _ in FakeTelegramApi.letzte.gesendet], [42])

        dlg._fabrik = FakeTelegramApi
        dlg.test_senden()
        self.assertTrue(warten_bis(lambda: "Gesendet an 2 Chats" in dlg.test_ergebnis.text()))

        dlg.chats.setCurrentRow(0)
        dlg.chats_entfernen()
        dlg.accept()
        self.assertEqual(dlg.zugang.chat_ids, [-100123])

    def test_telegram_aus_sperrt_die_felder(self):
        dlg = self.dialog()
        dlg.telegram_aktiv.setChecked(False)
        self.assertFalse(dlg.gruppe_bot.isEnabled())
        dlg.telegram_aktiv.setChecked(True)
        self.assertTrue(dlg.gruppe_bot.isEnabled())


class ChatSucheDialogTest(unittest.TestCase):
    def test_gefundenen_chat_uebernehmen(self):
        telegram = FakeTelegramApi(TOKEN, [])
        telegram.updates = [
            {"update_id": 1, "message": {"chat": {"id": 42, "first_name": "Umut"}, "date": int(time.time())}},
            {"update_id": 2, "message": {"chat": {"id": 7, "first_name": "Schon da"}, "date": int(time.time())}},
        ]
        dlg = ChatSucheDialog(None, telegram, "netmon_test_bot", vorhanden={7})
        self.addCleanup(dlg.deleteLater)
        self.assertFalse(dlg._uebernehmen.isEnabled())
        self.assertTrue(warten_bis(lambda: dlg.liste.count() == 2))
        self.assertIn("schon eingetragen", dlg.liste.item(1).text())
        self.assertTrue(dlg._uebernehmen.isEnabled())
        self.assertIn((42, nm.ChatSuche.BEGRUESSUNG.format(id=42)), telegram.gesendet)
        dlg.accept()
        self.assertEqual(dlg.ergebnis, [nm.TelegramChat(42, "Umut")])
        self.assertTrue(dlg._abbruch.is_set(), "Suche endet mit dem Dialog")

    def test_fehler_wird_angezeigt(self):
        telegram = FakeTelegramApi(TOKEN, [])
        telegram.fehler["getUpdates"] = nm.TelegramFehler("HTTP 401 Unauthorized", 401)
        dlg = ChatSucheDialog(None, telegram)
        self.addCleanup(dlg.deleteLater)
        self.assertTrue(warten_bis(lambda: "kennt diesen Bot-Token nicht" in dlg.status.text()))
        dlg.reject()


class EinstellungenImFensterTest(FensterTestBasis):
    MIT_INFOBEREICH = True

    def zugang(self):
        return TelegramZugang(TOKEN, [nm.TelegramChat(42, "Umut")])

    def setUp(self):
        super().setUp()
        self.gemeldet = []
        patcher = mock.patch.object(self.fenster.infobereich, "melden",
                                    side_effect=lambda *a, **k: self.gemeldet.append(a))
        patcher.start()
        self.addCleanup(patcher.stop)

    def bedienen(self, aenderungen):
        """Öffnet die Einstellungen, führt `aenderungen(dialog)` aus und speichert."""
        f = self.fenster
        beobachtet = {}

        def exec_ersatz(dialog):
            beobachtet["bot_waehrend_dialog"] = f._bot
            aenderungen(dialog)
            dialog.accept()
            return dialog.result()

        with mock.patch.object(EinstellungsDialog, "exec", exec_ersatz):
            f.einstellungen_oeffnen()
        return beobachtet

    def test_telegram_beim_start(self):
        f = self.fenster
        self.assertIsInstance(f.monitor.telegram, FakeTelegramApi)
        self.assertEqual(f.monitor.telegram.chat_ids, [42])
        self.assertTrue(f._bot is not None and not f._bot.stopp.is_set())
        self.assertTrue(warten_bis(lambda: any("gestartet" in t for _, t in f.monitor.telegram.gesendet)))
        f.aktualisieren()
        self.assertIn("Telegram aktiv", f.status_rechts.text())

    def test_einstellungen_werden_gespeichert_und_sofort_genutzt(self):
        f = self.fenster
        alter_bot = f._bot

        def aendern(dialog):
            dialog.intervall.setValue(120)
            dialog.fehlversuche.setValue(5)
            dialog.befehle.setChecked(False)
            dialog.autostart_box.setChecked(True)
            with mock.patch("netmon.einstellungen_dialog.QInputDialog.getText", return_value=("99", True)):
                dialog.chat_eingeben()

        beobachtet = self.bedienen(aendern)
        self.assertIsNone(beobachtet["bot_waehrend_dialog"], "Bot pausiert, solange die Einstellungen offen sind")
        self.assertTrue(alter_bot.stopp.is_set())
        self.assertEqual((f.monitor.konfig.intervall_sekunden, f.monitor.konfig.fehlversuche_bis_alarm), (120, 5))
        gespeichert = self.speicher.laden()
        self.assertEqual((gespeichert.intervall_sekunden, gespeichert.bot_befehle), (120, False))
        self.assertEqual(f.telegram_speicher.laden().chat_ids, [42, 99])
        self.assertEqual(f.monitor.telegram.chat_ids, [42, 99])
        self.assertIsNone(f._bot, "ohne Befehle läuft kein Bot")
        self.assertTrue(self.autostart.aktiv())
        self.assertIn("Prüfintervall 120 s · Alarm nach 5 Fehlversuchen", f.status_rechts.text())

    def test_telegram_ausschalten(self):
        f = self.fenster
        self.bedienen(lambda dialog: dialog.telegram_aktiv.setChecked(False))
        self.assertIsNone(f.monitor.telegram)
        self.assertIsNone(f._bot)
        self.assertNotIn("Telegram", f.status_rechts.text())

    def test_abbrechen_startet_den_bot_wieder(self):
        f = self.fenster
        with mock.patch.object(EinstellungsDialog, "exec", return_value=QDialog.DialogCode.Rejected):
            f.einstellungen_oeffnen()
        self.assertIsNotNone(f._bot)
        self.assertFalse(f._bot.stopp.is_set())

    def test_desktop_benachrichtigungen_abschalten(self):
        f = self.fenster
        self.bedienen(lambda dialog: dialog.desktop.setChecked(False))
        self.assertFalse(Oberflaeche.laden().desktop_benachrichtigungen)
        f._geraete_uebernehmen([geraet("NAS", "10.0.0.2")], "ok")
        f.monitor.pruefrunde()
        self.erreichbar["NAS"] = False
        f.monitor.pruefrunde()
        self.assertTrue(warten_bis(lambda: f._gemeldete_namen == ["NAS"]))
        self.assertEqual(self.gemeldet, [])
        self.assertTrue(warten_bis(lambda: any("NAS" in t for _, t in f.monitor.telegram.gesendet)),
                        "Telegram meldet weiterhin")

    def test_schliessen_ohne_hintergrund_beendet(self):
        f = self.fenster
        self.bedienen(lambda dialog: dialog.hintergrund.setChecked(False))
        f.show()
        with mock.patch("netmon.hauptfenster.QApplication.quit") as quit:
            f.close()
        quit.assert_called_once()
        self.assertFalse(f._monitor_thread.is_alive() and not f.monitor.stopp.is_set())
        self.assertTrue(f.monitor.stopp.is_set())
        self.assertTrue(any("beendet" in t for _, t in f.monitor.telegram.gesendet), "Stoppnachricht")

    def test_speicherfehler(self):
        f = self.fenster
        with mock.patch.object(self.speicher, "speichern", side_effect=OSError("Datenträger voll")), \
                mock.patch("netmon.hauptfenster.QMessageBox.critical") as fehlermeldung:
            self.bedienen(lambda dialog: dialog.intervall.setValue(300))
        fehlermeldung.assert_called_once()
        self.assertEqual(f.monitor.konfig.intervall_sekunden, 60)
        self.assertIsNotNone(f._bot, "Telegram läuft mit den alten Einstellungen weiter")


class FakeScan:
    """Liefert vorgegebene Funde. `halt` (falls gesetzt) wird nach `halt_nach` Funden abgewartet."""

    def __init__(self, netz, funde, fehler=None, halt=None, halt_nach=0):
        self.netz, self.funde, self.fehler = netz, funde, fehler
        self.halt, self.halt_nach = halt, halt_nach
        self.abbruch = threading.Event()

    def abbrechen(self):
        self.abbruch.set()

    def laufen(self, bei_fund, bei_fortschritt):
        bei_fortschritt("Adressen werden geprüft …", 0, len(self.funde))
        for nummer, fund in enumerate(self.funde):
            if self.halt is not None and nummer == self.halt_nach:
                while not (self.halt.is_set() or self.abbruch.is_set()):
                    time.sleep(0.01)
            if self.abbruch.is_set():
                break
            bei_fund(fund)
            bei_fortschritt("Adressen werden geprüft …", nummer + 1, len(self.funde))
        if self.fehler:
            raise self.fehler
        return list(self.funde)


class ScanDialogTest(unittest.TestCase):

    def setUp(self):
        self.netze = [scan.NetzVorschlag(ipaddress.ip_network("10.0.0.0/24"), "10.0.0.0/24 – eth0", "10.0.0.5")]
        self.erstellt = []

    def dialog(self, funde, vorhandene=(), netze=None, aufgeloest=None, **optionen):
        def fabrik(netz):
            s = FakeScan(netz, funde, **optionen)
            self.erstellt.append(s)
            return s
        d = ScanDialog(None, list(vorhandene), self.netze if netze is None else netze, scan_fabrik=fabrik,
                       aufloesen=lambda geraete: aufgeloest or {})
        self.addCleanup(d.deleteLater)
        self.addCleanup(lambda: d._scan and d._scan.abbrechen())
        return d

    @staticmethod
    def fertig(d):
        return warten_bis(lambda: d._scan is None and d.start_knopf.text() == "Erneut suchen")

    @staticmethod
    def zeile(d, ip):
        return d._zeilen[ip]

    def ankreuzen(self, d, ip, name=None):
        eintrag = d.tabelle.item(self.zeile(d, ip), SPALTE_NAME)
        if name is not None:
            eintrag.setText(name)
        eintrag.setCheckState(Qt.CheckState.Checked)

    def test_funde_anzeigen_und_uebernehmen(self):
        funde = [scan.Fund("10.0.0.3", ports=[445, 3389], antwortet=True, name="pc.lan", hostname="pc.lan"),
                 scan.Fund("10.0.0.1", ping=True, ports=[80], antwortet=True, router=True, hersteller="AVM"),
                 scan.Fund("10.0.0.4", ping=True, antwortet=True, mac="DA:A1:19:00:00:01"),
                 scan.Fund("10.0.0.2", ping=True, antwortet=True)]
        d = self.dialog(funde, [geraet("NAS", "10.0.0.2")])
        self.assertTrue(self.fertig(d))
        self.assertEqual(self.erstellt[0].netz, ipaddress.ip_network("10.0.0.0/24"))
        self.assertEqual([d.tabelle.item(z, 1).text() for z in range(4)],
                         ["10.0.0.1", "10.0.0.2", "10.0.0.3", "10.0.0.4"])  # nach IP sortiert
        self.assertEqual([d.tabelle.item(z, SPALTE_NAME).text() for z in range(4)],
                         ["Router", "NAS", "pc", "Gerät 10.0.0.4"])
        self.assertIn("4 Geräte gefunden", d.status.text())

        # Schon überwachte Geräte sind ausgegraut und nicht wählbar
        ueberwacht = d.tabelle.item(self.zeile(d, "10.0.0.2"), SPALTE_NAME)
        self.assertFalse(ueberwacht.flags() & Qt.ItemFlag.ItemIsUserCheckable)
        self.assertIn("wird schon überwacht", d.tabelle.item(self.zeile(d, "10.0.0.2"), SPALTE_HINWEIS).text())
        self.assertIn("kein Ping – Prüfung über Port 445",
                      d.tabelle.item(self.zeile(d, "10.0.0.3"), SPALTE_HINWEIS).text())
        self.assertIn("private MAC-Adresse", d.tabelle.item(self.zeile(d, "10.0.0.4"), SPALTE_HINWEIS).text())

        self.assertFalse(d.hinzufuegen_knopf.isEnabled())
        # Die Leertaste setzt und entfernt das Häkchen – in jeder Spalte der Zeile
        d.tabelle.setCurrentCell(self.zeile(d, "10.0.0.4"), 3)
        QTest.keyClick(d.tabelle, Qt.Key.Key_Space)
        self.assertEqual(d.hinzufuegen_knopf.text(), "1 Gerät hinzufügen")
        QTest.keyClick(d.tabelle, Qt.Key.Key_Space)
        self.assertFalse(d.hinzufuegen_knopf.isEnabled())
        self.ankreuzen(d, "10.0.0.1", name="nas")  # gibt es schon (Groß-/Kleinschreibung egal)
        self.ankreuzen(d, "10.0.0.3")
        self.assertEqual(d.hinzufuegen_knopf.text(), "2 Geräte hinzufügen")
        d.accept()
        self.assertEqual(d.result(), QDialog.DialogCode.Accepted)
        self.assertEqual(d.ergebnis, [geraet("nas (2)", "10.0.0.1"), geraet("pc", "pc.lan", [445], ping=False)])

        d.hostnamen.setChecked(False)
        self.assertEqual(d.geraete_erstellen()[1].host, "10.0.0.3")

    def test_ueberwacht_auch_ueber_hostnamen(self):
        funde = [scan.Fund("10.0.0.7", ping=True, antwortet=True, name="nas.fritz.box", hostname="nas.fritz.box")]
        d = self.dialog(funde, [geraet("Mein NAS", "NAS.fritz.box.")])
        self.assertTrue(self.fertig(d))
        self.assertEqual(d.tabelle.item(0, SPALTE_NAME).text(), "Mein NAS")
        self.assertIn("wird schon überwacht", d.tabelle.item(0, SPALTE_HINWEIS).text())

    def test_ueberwacht_ueber_aufgeloesten_hostnamen(self):
        """Wird ein Gerät per Name überwacht, erkennt der Dialog es schon an der IP-Adresse."""
        funde = [scan.Fund("10.0.0.7", ping=True, antwortet=True)]
        d = self.dialog(funde, [geraet("Mein NAS", "nas.fritz.box")], aufgeloest={"10.0.0.7": "Mein NAS"})
        self.assertTrue(self.fertig(d))
        self.assertTrue(warten_bis(lambda: d.tabelle.item(0, SPALTE_NAME).text() == "Mein NAS"))
        self.assertEqual(d.tabelle.item(0, SPALTE_HINWEIS).text(), "wird schon überwacht")

    def test_hostnamen_aufloesen(self):
        from netmon.scan_dialog import hostnamen_aufloesen
        antworten = {"nas.fritz.box": ("nas.fritz.box", [], ["10.0.0.7"])}

        def gethostbyname_ex(host):
            if host not in antworten:
                raise socket.gaierror("unbekannt")
            return antworten[host]
        with mock.patch("socket.gethostbyname_ex", side_effect=gethostbyname_ex) as aufruf:
            ergebnis = hostnamen_aufloesen([geraet("NAS", "nas.fritz.box"), geraet("Weg", "gibt-es-nicht.lan"),
                                            geraet("Router", "10.0.0.1"), geraet("V6", "fe80::1%eth0")])
        self.assertEqual(ergebnis, {"10.0.0.7": "NAS"})
        self.assertEqual(aufruf.call_count, 2)  # IP-Adressen werden nicht aufgelöst

    def test_eigene_namen_bleiben_bei_ergaenzungen(self):
        halt = threading.Event()
        funde = [scan.Fund("10.0.0.8", ping=True, antwortet=True), scan.Fund("10.0.0.9", ping=True, antwortet=True),
                 scan.Fund("10.0.0.8", ping=True, antwortet=True, name="fernseher.lan"),
                 scan.Fund("10.0.0.9", ping=True, antwortet=True, name="laptop.lan")]
        d = self.dialog(funde, halt=halt, halt_nach=2)
        self.assertTrue(warten_bis(lambda: d.tabelle.rowCount() == 2))
        d.tabelle.item(self.zeile(d, "10.0.0.8"), SPALTE_NAME).setText("Wohnzimmer-TV")
        halt.set()
        self.assertTrue(self.fertig(d))
        self.assertEqual(d.tabelle.item(self.zeile(d, "10.0.0.8"), SPALTE_NAME).text(), "Wohnzimmer-TV")
        self.assertEqual(d.tabelle.item(self.zeile(d, "10.0.0.9"), SPALTE_NAME).text(), "laptop")

    def test_abbrechen(self):
        halt = threading.Event()
        funde = [scan.Fund("10.0.0.1", ping=True, antwortet=True), scan.Fund("10.0.0.2", ping=True, antwortet=True)]
        d = self.dialog(funde, halt=halt, halt_nach=1)
        self.assertTrue(warten_bis(lambda: d.tabelle.rowCount() == 1))
        self.assertEqual(d.start_knopf.text(), "Abbrechen")
        self.assertFalse(d.netz.isEnabled())
        d.start_knopf.click()
        self.assertTrue(self.fertig(d))
        self.assertIn("Abgebrochen – 1 Gerät gefunden", d.status.text())
        self.assertTrue(d.netz.isEnabled())

        # Erneut suchen beginnt von vorn
        halt.set()
        d.start_knopf.click()
        self.assertTrue(self.fertig(d))
        self.assertEqual(len(self.erstellt), 2)
        self.assertEqual(d.tabelle.rowCount(), 2)

    def test_schliessen_bricht_ab(self):
        d = self.dialog([scan.Fund("10.0.0.1", antwortet=True)], halt=threading.Event(), halt_nach=0)
        self.assertIsNotNone(d._scan)
        d.reject()
        self.assertTrue(self.erstellt[0].abbruch.is_set())

    def test_fehler_und_ungueltiges_netz(self):
        d = self.dialog([], fehler=RuntimeError("kaputt"))
        self.assertTrue(self.fertig(d))
        self.assertIn("fehlgeschlagen: kaputt", d.status.text())

        d.netz.setEditText("8.8.8.0/24")
        d.start_knopf.click()
        self.assertIn("kein privates Netz", d.status.text())
        self.assertEqual(len(self.erstellt), 1)

        d.netz.setEditText("10.1.2.3")  # einzelne Adresse: deren /24
        d.start_knopf.click()
        self.assertEqual(self.erstellt[-1].netz, ipaddress.ip_network("10.1.2.0/24"))

    def test_ohne_netzwerk(self):
        d = self.dialog([], netze=[])
        self.assertEqual(self.erstellt, [])
        self.assertIn("Kein lokales Netzwerk", d.status.text())


class ScanImFensterTest(FensterTestBasis):
    def test_leere_ansicht_bietet_scan_an(self):
        f = self.fenster
        neue = [geraet("NAS", "10.0.0.2"), geraet("PC", "10.0.0.3", [445], ping=False)]
        aufrufe = []

        class FakeDialog:
            def __init__(self, parent, vorhandene):
                aufrufe.append(vorhandene)
                self.ergebnis = neue

            def exec(self):
                return QDialog.DialogCode.Accepted

            def deleteLater(self):
                pass

            def scan_abbrechen(self):
                pass

        with mock.patch("netmon.hauptfenster.ScanDialog", FakeDialog):
            f.leer.knopf_scan.click()
        self.assertEqual(aufrufe, [[]])
        self.assertEqual([g.name for g in self.speicher.laden().geraete], ["NAS", "PC"])
        self.assertIs(f.stapel.currentWidget(), f.tabelle)
        self.assertEqual(f.statusBar().currentMessage(), "2 Geräte hinzugefügt")
        self.assertEqual([g.name for g in f.ausgewaehlte_geraete()], ["NAS"])

        # Abbrechen ändert nichts
        FakeDialog.exec = lambda self: QDialog.DialogCode.Rejected
        with mock.patch("netmon.hauptfenster.ScanDialog", FakeDialog):
            f.aktion_durchsuchen.trigger()
        self.assertEqual(len(f.monitor.konfig.geraete), 2)
        self.assertEqual(aufrufe[-1], neue)


if __name__ == "__main__":
    unittest.main()
