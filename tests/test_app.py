"""Tests für die Desktop-App. Laufen ohne Bildschirm (Qt "offscreen").
Werden übersprungen, wenn PySide6 nicht installiert ist."""

import json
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
    from PySide6.QtWidgets import QApplication
except ImportError:  # pragma: no cover
    QApplication = None

if QApplication is not None:
    from netmon.einstellungen import EinstellungsSpeicher, geraete_zusammenfuehren, leere_konfiguration
    from netmon.geraet_dialog import GeraetDialog, ports_auswerten
    from netmon.einzelinstanz import Einzelinstanz
    from netmon.hauptfenster import Hauptfenster
    from netmon.modell import SPALTE_STATUS
    from netmon.texte import dauer_kurz, namen_aufzaehlen as _namen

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
        self.fenster = Hauptfenster(self.speicher, nm.konfiguration_auswerten(
            {"allgemein": {"fehlversuche_bis_alarm": 1}}, geraete_pflicht=False), pruefer=self.pruefer,
            infobereich=self.MIT_INFOBEREICH)
        self.addCleanup(self.fenster.herunterfahren)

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


if __name__ == "__main__":
    unittest.main()
