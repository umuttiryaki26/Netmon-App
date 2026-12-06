"""Tests für die Texte von Statusübersicht, Infobereich und Benachrichtigungen (ohne Qt)."""

import os
import sys
import unittest
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from netmon import kern as nm  # noqa: E402
from netmon import texte  # noqa: E402

JETZT = datetime(2026, 12, 5, 14, 0)


def zeile(name, zustand, grund="", ausfall_seit=None):
    return nm.Geraet(name, "10.0.0.1"), nm.GeraetStatus(zustand=zustand, grund=grund, ausfall_seit=ausfall_seit)


def ausfall(name, detail="Keine Antwort auf Ping – seit 13:58", minute=58):
    return nm.Meldung("🚨", f"{name} ist nicht erreichbar", True, name, detail, JETZT.replace(hour=13, minute=minute))


def wieder(name, detail="Ausfall: 5 Min."):
    return nm.Meldung("✅", f"{name} ist wieder erreichbar", False, name, detail, JETZT)


class LageTest(unittest.TestCase):
    def test_keine_geraete(self):
        self.assertEqual(texte.lage_beschreiben([], 3, JETZT).titel, "Noch keine Geräte")

    def test_alles_in_ordnung(self):
        lage = texte.lage_beschreiben([zeile("A", nm.ONLINE), zeile("B", nm.UNBEKANNT)], 3, JETZT)
        self.assertEqual((lage.zustand, lage.titel), (nm.ONLINE, "Alles in Ordnung"))
        self.assertEqual(lage.text, "1 von 2 Geräten erreichbar · 1 noch nicht geprüft")

    def test_erste_pruefung(self):
        lage = texte.lage_beschreiben([zeile("A", nm.UNBEKANNT)], 3, JETZT)
        self.assertEqual((lage.zustand, lage.text), (nm.UNBEKANNT, "1 Gerät wird geprüft."))

    def test_stoerung(self):
        lage = texte.lage_beschreiben([zeile("A", nm.GESTOERT), zeile("B", nm.ONLINE)], 3, JETZT)
        self.assertEqual((lage.zustand, lage.titel), (nm.GESTOERT, "Störung wird beobachtet"))
        self.assertIn("A antwortet gerade nicht", lage.text)

    def test_ein_ausfall(self):
        lage = texte.lage_beschreiben([zeile("Drucker", nm.OFFLINE, "keine Antwort auf Ping",
                                             JETZT - timedelta(minutes=34)), zeile("Kamera", nm.GESTOERT)], 3, JETZT)
        self.assertEqual((lage.zustand, lage.titel), (nm.OFFLINE, "Drucker ist nicht erreichbar"))
        self.assertEqual(lage.text, "Keine Antwort auf Ping – seit 13:26 (34 Min.) · Außerdem gestört: Kamera")

    def test_mehrere_ausfaelle(self):
        zeilen = [zeile(n, nm.OFFLINE, "x", JETZT) for n in "ABCDE"]
        lage = texte.lage_beschreiben(zeilen, 3, JETZT)
        self.assertEqual(lage.titel, "5 Geräte sind nicht erreichbar")
        self.assertEqual(lage.text, "Betroffen: A, B, C und 2 weitere")

    def test_namen_aufzaehlen(self):
        self.assertEqual(texte.namen_aufzaehlen(["A"]), "A")
        self.assertEqual(texte.namen_aufzaehlen(["A", "B", "C"]), "A, B und C")
        self.assertEqual(texte.namen_aufzaehlen(["A", "B", "C", "D"]), "A, B, C und 1 weiteres")


class BenachrichtigungTest(unittest.TestCase):
    def test_ein_ausfall(self):
        self.assertEqual(texte.benachrichtigung([ausfall("NAS")]),
                         ("NAS ist nicht erreichbar", "Keine Antwort auf Ping – seit 13:58"))

    def test_wieder_erreichbar(self):
        self.assertEqual(texte.benachrichtigung([wieder("NAS")]), ("NAS ist wieder erreichbar", "Ausfall: 5 Min."))

    def test_gemischt(self):
        titel, text = texte.benachrichtigung([ausfall("NAS"), ausfall("Drucker"), wieder("Router")])
        self.assertEqual(titel, "2 Geräte ausgefallen, 1 wieder erreichbar")
        self.assertEqual(text.splitlines(), [
            "✗ NAS: Keine Antwort auf Ping – seit 13:58",
            "✗ Drucker: Keine Antwort auf Ping – seit 13:58",
            "✓ Router wieder erreichbar (Ausfall: 5 Min.)",
        ])

    def test_viele_meldungen_werden_gekuerzt(self):
        titel, text = texte.benachrichtigung([ausfall(f"Gerät {i}") for i in range(8)])
        self.assertEqual(titel, "8 Geräte sind nicht erreichbar")
        self.assertEqual(len(text.splitlines()), 6)
        self.assertEqual(text.splitlines()[-1], "… und 3 weitere Meldungen")

    def test_mehrere_wieder_erreichbar(self):
        self.assertEqual(texte.benachrichtigung([wieder("A"), wieder("B")])[0], "2 Geräte sind wieder erreichbar")

    def test_nachtrag_mit_uhrzeit(self):
        titel, text = texte.nachtrag([ausfall("NAS", minute=5), wieder("NAS")])
        self.assertEqual(titel, "Pause beendet – 2 Meldungen in der Zwischenzeit")
        self.assertEqual(text.splitlines(), [
            "13:05  ✗ NAS: Keine Antwort auf Ping – seit 13:58",
            "14:00  ✓ NAS wieder erreichbar (Ausfall: 5 Min.)",
        ])
        self.assertIn("1 Meldung in", texte.nachtrag([wieder("A")])[0])


class PauseTest(unittest.TestCase):
    def test_uhrzeit_text(self):
        self.assertEqual(texte.uhrzeit_text(JETZT.replace(hour=15, minute=5), JETZT), "15:05 Uhr")
        self.assertEqual(texte.uhrzeit_text(datetime(2026, 12, 6, 8, 0), JETZT), "morgen, 8:00 Uhr")
        self.assertEqual(texte.uhrzeit_text(datetime(2026, 12, 8, 8, 0), JETZT), "08.12., 8:00 Uhr")

    def test_naechster_morgen(self):
        self.assertEqual(texte.naechster_morgen(datetime(2026, 12, 5, 7, 0)), datetime(2026, 12, 5, 8, 0))
        self.assertEqual(texte.naechster_morgen(datetime(2026, 12, 5, 8, 0)), datetime(2026, 12, 6, 8, 0))
        self.assertEqual(texte.naechster_morgen(datetime(2026, 12, 31, 22, 0)), datetime(2027, 1, 1, 8, 0))


class EinstellungenTexteTest(unittest.TestCase):
    def test_zeitspanne(self):
        self.assertEqual(texte.zeitspanne_text(1), "1 Sekunde")
        self.assertEqual(texte.zeitspanne_text(45), "45 Sekunden")
        self.assertEqual(texte.zeitspanne_text(60), "1 Minute")
        self.assertEqual(texte.zeitspanne_text(150), "2,5 Minuten")
        self.assertEqual(texte.zeitspanne_text(7200), "2 Stunden")

    def test_alarm_hinweis(self):
        self.assertTrue(texte.alarm_hinweis(60, 3).startswith("Ein Ausfall wird spätestens nach etwa 3 Minuten"))
        self.assertIn("bis zu 2 fehlgeschlagene Prüfungen", texte.alarm_hinweis(60, 3))
        self.assertIn("Eine einzelne fehlgeschlagene Prüfung", texte.alarm_hinweis(60, 2))
        self.assertIn("schon bei der ersten", texte.alarm_hinweis(30, 1))

    def test_telegram_fehler(self):
        def text(beschreibung, status):
            return texte.telegram_fehler_text(nm.TelegramFehler(beschreibung, status))
        self.assertIn("kennt diesen Bot-Token nicht", text("HTTP 401 Unauthorized", 401))
        self.assertIn("Chat nicht gefunden", text("HTTP 400 Bad Request: chat not found", 400))
        self.assertIn("blockiert", text("HTTP 403 Forbidden: bot was blocked by the user", 403))
        self.assertIn("Internetverbindung", text("timed out", None))
        self.assertIn("Fehler: HTTP 500", text("HTTP 500", 500))

    def test_start_nachricht(self):
        self.assertIn("überwacht 1 Gerät.", texte.start_nachricht(1))
        self.assertIn("noch keine Geräte", texte.start_nachricht(0))


if __name__ == "__main__":
    unittest.main()
