"""Tests für den Netzwerk-Scan (ohne Netzwerk: Prüfungen, ARP und Namen sind ersetzt)."""

import ipaddress
import os
import socket
import struct
import sys
import threading
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from netmon import kern as nm  # noqa: E402
from netmon import scan  # noqa: E402
from netmon.scan import Fund  # noqa: E402

AVM, SYNOLOGY, HP, ZUFALL = "3C:A6:2F:11:22:33", "00:11:32:AA:BB:CC", "00:01:E6:00:00:01", "DA:A1:19:00:00:01"


class ArpTest(unittest.TestCase):
    def test_linux_proc(self):
        text = ("IP address       HW type     Flags       HW address            Mask     Device\n"
                "192.168.178.1    0x1         0x2         3c:a6:2f:11:22:33     *        wlan0\n"
                "192.168.178.99   0x1         0x0         00:00:00:00:00:00     *        wlan0\n")
        self.assertEqual(scan.arp_auswerten(text), {"192.168.178.1": AVM})

    def test_linux_ip_neigh(self):
        text = ("192.168.178.20 dev wlan0 lladdr 00:11:32:aa:bb:cc REACHABLE\n"
                "192.168.178.30 dev wlan0  FAILED\n"
                "fe80::1 dev wlan0 lladdr 3c:a6:2f:11:22:33 router STALE\n")
        self.assertEqual(scan.arp_auswerten(text), {"192.168.178.20": SYNOLOGY})

    def test_windows(self):
        text = ("Schnittstelle: 192.168.178.23 --- 0xb\n"
                "  Internetadresse       Physische Adresse     Typ\n"
                "  192.168.178.1         3c-a6-2f-11-22-33     dynamisch\n"
                "  192.168.178.255       ff-ff-ff-ff-ff-ff     statisch\n"
                "  224.0.0.22            01-00-5e-00-00-16     statisch\n")
        self.assertEqual(scan.arp_auswerten(text), {"192.168.178.1": AVM})

    def test_macos(self):
        text = ("? (192.168.178.20) at 0:11:32:aa:bb:cc on en0 ifscope [ethernet]\n"
                "? (192.168.178.40) at (incomplete) on en0 ifscope [ethernet]\n"
                "fritz.box (192.168.178.1) at 3c:a6:2f:11:22:33 on en0 ifscope [ethernet]\n")
        self.assertEqual(scan.arp_auswerten(text), {"192.168.178.20": SYNOLOGY, "192.168.178.1": AVM})

    def test_mac_normalisieren(self):
        self.assertEqual(scan.mac_normalisieren("0:1:e6:a-b-c"), "00:01:E6:0A:0B:0C")


class HerstellerTest(unittest.TestCase):
    def test_bekannte_hersteller(self):
        self.assertEqual(scan.hersteller(AVM), "AVM")
        self.assertEqual(scan.hersteller(SYNOLOGY), "Synology")
        self.assertEqual(scan.hersteller(HP), "HP")
        self.assertEqual(scan.hersteller("B8:27:EB:00:00:01"), "Raspberry Pi")

    def test_virtuelle_maschinen_und_zufaellige_adressen(self):
        self.assertEqual(scan.hersteller("08:00:27:00:00:01"), "VirtualBox (VM)")
        self.assertEqual(scan.hersteller(ZUFALL), "")  # lokal vergeben
        self.assertEqual(scan.hersteller(""), "")

    def test_liste_ist_vollstaendig(self):
        scan.hersteller(AVM)
        self.assertGreater(len(scan._hersteller), 30000)


def dns_antwort(fragename: str, antwortname: str) -> bytes:
    kopf = struct.pack("!6H", 7, 0x8180, 1, 1, 0, 0)
    frage = scan._dns_name(fragename) + struct.pack("!2H", 12, 1)
    daten = scan._dns_name(antwortname)
    antwort = b"\xc0\x0c" + struct.pack("!2HIH", 12, 1, 120, len(daten)) + daten  # Name komprimiert
    return kopf + frage + antwort


class NamenTest(unittest.TestCase):
    def test_ptr_anfrage(self):
        anfrage = scan.ptr_anfrage("192.168.178.20", 5)
        self.assertEqual(anfrage[:2], b"\x00\x05")
        self.assertIn(b"\x0220\x03178\x03168\x03192\x07in-addr\x04arpa\x00", anfrage)
        self.assertEqual(anfrage[-4:], struct.pack("!2H", 12, 1))

    def test_ptr_antwort(self):
        antwort = dns_antwort("20.178.168.192.in-addr.arpa", "DiskStation.local")
        self.assertEqual(scan.ptr_antwort_auswerten(antwort), "DiskStation.local")

    def test_kaputte_antworten(self):
        self.assertEqual(scan.ptr_antwort_auswerten(b""), "")
        self.assertEqual(scan.ptr_antwort_auswerten(b"\x00" * 5), "")
        schleife = struct.pack("!6H", 0, 0x8180, 1, 0, 0, 0) + b"\xc0\x0c"  # Zeiger auf sich selbst
        self.assertEqual(scan.ptr_antwort_auswerten(schleife), "")
        abgeschnitten = dns_antwort("1.0.0.10.in-addr.arpa", "nas.lan")[:-6]
        self.assertEqual(scan.ptr_antwort_auswerten(abgeschnitten), "")

    def test_netbios(self):
        def eintrag(name: str, suffix: int, flags: int) -> bytes:
            return name.encode().ljust(15) + bytes([suffix]) + struct.pack("!H", flags)
        antwort = (struct.pack("!6H", 0x4E4D, 0x8400, 0, 1, 0, 0) + b"\x20" + b"CK" + b"A" * 30 + b"\x00"
                   + struct.pack("!2HIH", 0x21, 1, 0, 0) + bytes([3])
                   + eintrag("WORKGROUP", 0x00, 0x8400)        # Gruppe
                   + eintrag("DESKTOP-UMUT", 0x20, 0x0400)     # Dateidienst
                   + eintrag("DESKTOP-UMUT", 0x00, 0x0400))    # Arbeitsstation
        self.assertEqual(scan.nbstat_antwort_auswerten(antwort), "DESKTOP-UMUT")
        self.assertEqual(scan.nbstat_antwort_auswerten(antwort[:40]), "")

    def test_kurzname(self):
        for name, erwartet in (("nas.fritz.box", "nas"), ("Umuts-MacBook.local", "Umuts-MacBook"),
                               ("server.example.com", "server"), ("host.lan.", "host"),
                               ("pi.home.arpa", "pi"), ("192.168.1.5", "192.168.1.5"), ("DESKTOP-UMUT", "DESKTOP-UMUT")):
            with self.subTest(name):
                self.assertEqual(scan.kurzname(name), erwartet)

    def test_udp_abfragen_echt(self):
        """Ein kleiner UDP-Server auf 127.0.0.1 antwortet wie ein mDNS-Gerät."""
        server = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        server.bind(("127.0.0.1", 0))
        self.addCleanup(server.close)

        def antworten():
            daten, absender = server.recvfrom(512)
            server.sendto(dns_antwort("1.0.0.127.in-addr.arpa", "testgeraet.local"), absender)
        threading.Thread(target=antworten, daemon=True).start()
        namen = scan._udp_abfragen(["127.0.0.1"], server.getsockname()[1], scan.ptr_anfrage,
                                   scan.ptr_antwort_auswerten, 2.0)
        self.assertEqual(namen, {"127.0.0.1": "testgeraet.local"})


class NetzTest(unittest.TestCase):
    def test_netz_auswerten(self):
        self.assertEqual(scan.netz_auswerten(" 192.168.1.77 "), ipaddress.ip_network("192.168.1.0/24"))
        self.assertEqual(scan.netz_auswerten("10.0.0.0/23"), ipaddress.ip_network("10.0.0.0/23"))
        self.assertEqual(scan.netz_auswerten("169.254.3.0/24"), ipaddress.ip_network("169.254.3.0/24"))

    def test_ungueltige_netze(self):
        for text, teil in (("8.8.8.0/24", "kein privates Netz"), ("10.0.0.0/16", "höchstens 1024"),
                           ("abc", "kein gültiges Netz"), ("fd00::/120", "IPv4"),
                           ("127.0.0.0/24", "kein privates Netz")):
            with self.subTest(text), self.assertRaises(scan.ScanFehler) as fehler:
                scan.netz_auswerten(text)
            self.assertIn(teil, str(fehler.exception))

    def test_netze_vorschlagen(self):
        adressen = [("172.17.0.1", 16, "docker0"), ("192.168.178.23", 24, "wlan0"), ("10.8.0.2", 16, "eth0"),
                    ("127.0.0.1", 8, "lo"), ("8.8.8.8", 24, "x"), ("192.168.178.24", 24, "wlan1"),
                    ("10.9.9.9", 32, "tun0"), ("kaputt", 24, "y")]
        vorschlaege = scan.netze_vorschlagen(adressen, bevorzugt="10.8.0.2")
        self.assertEqual([v.bezeichnung for v in vorschlaege],
                         ["10.8.0.0/24 – eth0", "192.168.178.0/24 – wlan0", "172.17.0.0/24 – docker0"])
        self.assertEqual(vorschlaege[1].eigene_ip, "192.168.178.23")

    def test_standard_gateway(self):
        route = ("Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\t\tMTU\tWindow\tIRTT\n"
                 "wlan0\t00B2A8C0\t00000000\t0001\t0\t0\t600\t00FFFFFF\t0\t0\t0\n"
                 "wlan0\t00000000\t01B2A8C0\t0003\t0\t0\t600\t00000000\t0\t0\t0\n")
        with mock.patch.object(scan.sys, "platform", "linux"), mock.patch.object(scan, "Path") as pfad:
            pfad.return_value.read_text.return_value = route
            self.assertEqual(scan.standard_gateway(), "192.168.178.1")
        windows = ("IPv4-Routentabelle\n===\nAktive Routen:\n"
                   "     Netzwerkziel    Netzwerkmaske          Gateway    Schnittstelle Metrik\n"
                   "          0.0.0.0          0.0.0.0    192.168.178.1   192.168.178.23     35\n")
        mac = "   route to: default\ndestination: default\n    gateway: 192.168.1.254\n  interface: en0\n"
        for plattform, ausgabe, erwartet in (("win32", windows, "192.168.178.1"), ("darwin", mac, "192.168.1.254"),
                                             ("darwin", "", None)):
            with self.subTest(plattform), mock.patch.object(scan.sys, "platform", plattform), \
                    mock.patch.object(scan, "_befehl", return_value=ausgabe):
                self.assertEqual(scan.standard_gateway(), erwartet)


class PruefenTest(unittest.TestCase):
    def test_ports_echt(self):
        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        server.listen()
        self.addCleanup(server.close)
        offen = server.getsockname()[1]
        frei = socket.socket()
        frei.bind(("127.0.0.1", 0))
        zu = frei.getsockname()[1]
        frei.close()
        self.assertEqual(scan.ports_pruefen("127.0.0.1", (zu, offen), 2.0), ([offen], True))
        # Auch eine abgelehnte Verbindung zeigt: Das Gerät ist da
        self.assertEqual(scan.ports_pruefen("127.0.0.1", (zu,), 2.0), ([], True))

    def test_adresse_pruefen(self):
        with mock.patch.object(scan, "ports_pruefen", return_value=([], False)):
            with mock.patch.object(nm, "ping_befehl", return_value=([sys.executable, "-c", "print('TTL=64')"], {})):
                self.assertEqual(scan.adresse_pruefen("10.0.0.1"), (True, [], True))
            with mock.patch.object(nm, "ping_befehl", return_value=([sys.executable, "-c", "exit(1)"], {})):
                self.assertEqual(scan.adresse_pruefen("10.0.0.1"), (False, [], False))
            with mock.patch.object(nm, "ping_befehl", return_value=(["/gibt/es/nicht/ping"], {})):
                self.assertEqual(scan.adresse_pruefen("10.0.0.1"), (False, [], False))

    def test_parallelitaet(self):
        self.assertTrue(4 <= scan._parallelitaet(len(scan.PROBE_PORTS)) <= 64)


class VorschlagTest(unittest.TestCase):
    def test_namen(self):
        faelle = [
            (Fund("10.0.0.1", ping=True, router=True, name="fritz.box"), "Router"),
            (Fund("10.0.0.2", name="nas.fritz.box"), "nas"),
            (Fund("10.0.0.3", ports=[80, 9100], hersteller="HP"), "Drucker (HP)"),
            (Fund("10.0.0.4", ports=[445, 3389], hersteller="Microsoft"), "Windows-PC (Microsoft)"),
            (Fund("10.0.0.5", hersteller="Raspberry Pi"), "Raspberry Pi"),
            (Fund("10.0.0.6", hersteller="Synology"), "NAS (Synology)"),
            (Fund("10.0.0.7", ports=[62078]), "iPhone/iPad"),
            (Fund("10.0.0.8", hersteller="Sonos"), "Sonos-Gerät"),
            (Fund("10.0.0.9"), "Gerät 10.0.0.9"),
            (Fund("10.0.0.10", hersteller="QEMU/KVM (VM)"), "Virtuelle Maschine (QEMU/KVM (VM))"),
        ]
        for fund, erwartet in faelle:
            with self.subTest(erwartet):
                self.assertEqual(scan.name_vorschlagen(fund), erwartet)
        with mock.patch("socket.gethostname", return_value="laptop.local"):
            self.assertEqual(scan.name_vorschlagen(Fund("10.0.0.11", eigener=True)), "laptop")

    def test_pruefung(self):
        self.assertEqual(scan.pruefung_vorschlagen(Fund("1.1.1.1", ping=True, ports=[80])), (True, []))
        self.assertEqual(scan.pruefung_vorschlagen(Fund("1.1.1.1", ports=[22, 3389, 445])), (False, [445]))
        self.assertEqual(scan.pruefung_vorschlagen(Fund("1.1.1.1", ports=[12345])), (True, []))
        self.assertEqual(scan.pruefung_vorschlagen(Fund("1.1.1.1")), (True, []))

    def test_dienste_und_mac(self):
        self.assertEqual(scan.dienste_text(Fund("1.1.1.1", ports=[80, 631, 9100])), "Web, Drucken")
        self.assertEqual(scan.dienste_text(Fund("1.1.1.1", ports=[12345])), "12345")
        self.assertTrue(Fund("1.1.1.1", mac=ZUFALL).zufaellige_mac)
        self.assertFalse(Fund("1.1.1.1", mac=SYNOLOGY, hersteller="Synology").zufaellige_mac)
        self.assertFalse(Fund("1.1.1.1").zufaellige_mac)


class ScanAblaufTest(unittest.TestCase):
    NETZ = ipaddress.ip_network("10.0.0.0/29")  # 10.0.0.1 … 10.0.0.6

    @staticmethod
    def pruefen(ip):
        if ip == "10.0.0.3":
            raise OSError("kaputt")  # darf den Scan nicht abbrechen
        return {"10.0.0.1": (True, [53, 80], True), "10.0.0.2": (False, [445], True)}.get(ip, (False, [], False))

    def test_ablauf(self):
        namen = mock.Mock(return_value={"10.0.0.1": ("fritz.box", "fritz.box"), "10.0.0.2": ("DESKTOP-X", "")})
        arp = {"10.0.0.1": AVM, "10.0.0.5": SYNOLOGY, "192.168.1.1": HP}  # Letzte liegt außerhalb
        s = scan.Scan(self.NETZ, pruefen=self.pruefen, arp=lambda: arp, namen=namen,
                      gateway=lambda: "10.0.0.1", eigene=lambda: "10.0.0.6", parallel=2)
        gemeldet, fortschritt = [], []
        ergebnis = s.laufen(gemeldet.append, lambda *a: fortschritt.append(a))

        self.assertEqual([f.ip for f in ergebnis], ["10.0.0.1", "10.0.0.2", "10.0.0.5", "10.0.0.6"])
        router, pc, nas, ich = ergebnis
        self.assertEqual((router.router, router.ping, router.ports, router.mac, router.hersteller, router.name),
                         (True, True, [53, 80], AVM, "AVM", "fritz.box"))
        self.assertEqual((pc.ping, pc.ports, pc.name, pc.hostname), (False, [445], "DESKTOP-X", ""))
        self.assertEqual((nas.antwortet, nas.hersteller), (False, "Synology"))  # nur aus der ARP-Tabelle
        self.assertTrue(ich.eigener)
        self.assertEqual(sorted(namen.call_args.args[0]), ["10.0.0.1", "10.0.0.2", "10.0.0.5", "10.0.0.6"])

        self.assertIn(("Adressen werden geprüft …", 6, 6), fortschritt)
        self.assertEqual(fortschritt[-1][0], "Gerätenamen werden gesucht …")
        # Gemeldet werden Kopien: Spätere Ergänzungen ändern frühere Meldungen nicht
        erste = next(f for f in gemeldet if f.ip == "10.0.0.1")
        self.assertEqual(erste.mac, "")
        erste.ports.append(1)
        self.assertEqual(router.ports, [53, 80])

    def test_abbruch(self):
        arp, namen = mock.Mock(return_value={}), mock.Mock(return_value={})
        s = scan.Scan(ipaddress.ip_network("10.0.0.0/24"), pruefen=lambda ip: (True, [], True), arp=arp,
                      namen=namen, gateway=lambda: None, eigene=lambda: None, parallel=1)
        gemeldet = []

        def bei_fund(fund):
            gemeldet.append(fund)
            s.abbrechen()
        ergebnis = s.laufen(bei_fund)
        self.assertLess(len(ergebnis), 5)
        arp.assert_not_called()
        namen.assert_not_called()

    def test_abbruch_ueberspringt_restliche_adressen(self):
        geprueft = []
        s = scan.Scan(ipaddress.ip_network("10.0.0.0/24"), pruefen=lambda ip: geprueft.append(ip) or (False, [], False),
                      arp=dict, namen=lambda ips: {}, gateway=lambda: None, eigene=lambda: None, parallel=2)
        s.abbrechen()
        self.assertEqual(s._adresse_pruefen("10.0.0.1"), (False, [], False))
        self.assertEqual(s.laufen(), [])
        self.assertEqual(geprueft, [])

    def test_ungueltiges_netz(self):
        with self.assertRaises(scan.ScanFehler):
            scan.Scan(ipaddress.ip_network("8.8.8.0/24"))

    def test_namen_finden_reihenfolge(self):
        """DNS-Namen gehen vor mDNS und NetBIOS; nur bestätigte DNS-Namen taugen als Adresse."""
        with mock.patch.object(scan, "dns_namen", return_value={"10.0.0.1": ("nas.lan", True),
                                                                "10.0.0.2": ("pc.isp.example", False)}), \
                mock.patch.object(scan, "mdns_namen", return_value={"10.0.0.1": "DiskStation.local",
                                                                    "10.0.0.3": "MacBook.local"}), \
                mock.patch.object(scan, "netbios_namen", return_value={"10.0.0.2": "DESKTOP-X",
                                                                       "10.0.0.4": "SERVER"}):
            namen = scan.namen_finden(["10.0.0.1", "10.0.0.2", "10.0.0.3", "10.0.0.4", "10.0.0.5"])
        self.assertEqual(namen, {"10.0.0.1": ("nas.lan", "nas.lan"), "10.0.0.2": ("pc.isp.example", ""),
                                 "10.0.0.3": ("MacBook.local", ""), "10.0.0.4": ("SERVER", "")})


if __name__ == "__main__":
    unittest.main()
