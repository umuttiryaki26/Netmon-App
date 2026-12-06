"""Netzwerk-Scan: findet die Geräte im lokalen Netz.

Ablauf (ohne Administratorrechte, nur Python-Standardbibliothek):
  1. Jede Adresse des Netzes wird angepingt und auf ein paar typische Ports
     geprüft. Auch eine abgelehnte Verbindung verrät, dass dort ein Gerät ist.
  2. Die ARP-Tabelle des Systems liefert die MAC-Adressen – und Geräte, die
     weder Pings noch Verbindungen beantworten (z. B. mit Firewall).
  3. Namen kommen per Reverse-DNS (z. B. vom Router), mDNS (Apple, Linux,
     Drucker) und NetBIOS (Windows, Samba); der Hersteller aus der MAC-Adresse.

Gescannt werden nur private Netze (z. B. 192.168.x.x) mit höchstens 1024
Adressen – Netmon ist kein Werkzeug, um fremde Netze abzusuchen.
"""

from __future__ import annotations

import errno
import gzip
import ipaddress
import logging
import os
import platform
import re
import selectors
import socket
import struct
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable

from . import kern as nm

log = logging.getLogger("netmon")

MAX_ADRESSEN = 1024

# Ports, an denen sich typische Geräte zu erkennen geben
PROBE_PORTS = (80, 443, 22, 445, 3389, 9100, 631, 554, 5000, 8080, 53, 62078)
PORT_NAMEN = {
    22: "SSH", 53: "DNS", 80: "Web", 443: "HTTPS", 445: "Windows-Freigabe", 554: "Kamera-Stream",
    631: "Drucken", 3389: "Remote Desktop", 5000: "Web (5000)", 8080: "Web (8080)", 9100: "Drucken",
    62078: "iPhone/iPad",
}
# Reihenfolge für den Vorschlag, welcher Port überwacht werden soll
PORT_VORLIEBE = (443, 80, 445, 3389, 22, 9100, 631, 554, 8080, 5000, 53, 62078)

# Bekannte MAC-Bereiche von virtuellen Maschinen
VIRTUELL = {"080027": "VirtualBox (VM)", "525400": "QEMU/KVM (VM)", "000C29": "VMware (VM)",
            "005056": "VMware (VM)", "00155D": "Hyper-V (VM)"}

_LAEUFT = (errno.EINPROGRESS, errno.EWOULDBLOCK, errno.EALREADY, 10035)  # 10035: WSAEWOULDBLOCK
_ABGELEHNT = (errno.ECONNREFUSED, 10061)                                 # 10061: WSAECONNREFUSED


class ScanFehler(Exception):
    pass


@dataclass
class Fund:
    ip: str
    ping: bool = False                                # hat auf Ping geantwortet
    ports: list[int] = field(default_factory=list)    # offene Ports
    antwortet: bool = False                           # Ping, offener oder abgelehnter Port
    mac: str = ""
    hersteller: str = ""
    name: str = ""            # Gerätename (aus DNS, mDNS oder NetBIOS)
    hostname: str = ""        # vollständiger DNS-Name, der wieder auf diese IP zeigt
    router: bool = False
    eigener: bool = False     # dieser Computer

    @property
    def zufaellige_mac(self) -> bool:
        """Lokal vergebene MAC-Adresse – z. B. Smartphones mit „privater WLAN-Adresse“."""
        return bool(self.mac) and int(self.mac[:2], 16) & 0x02 != 0 and not self.hersteller

    @property
    def sortierschluessel(self) -> int:
        return int(ipaddress.IPv4Address(self.ip))


# =============================================================================
# Netze
# =============================================================================

@dataclass(frozen=True)
class NetzVorschlag:
    netz: ipaddress.IPv4Network
    bezeichnung: str          # z. B. "192.168.178.0/24 – WLAN"
    eigene_ip: str


VIRTUELLE_SCHNITTSTELLEN = ("docker", "br-", "veth", "virbr", "vboxnet", "vmnet", "lxc", "lxd", "podman",
                            "cni", "flannel", "tailscale", "zt", "utun", "wg", "vEthernet")


def netz_pruefen(netz: ipaddress.IPv4Network) -> None:
    if netz.version != 4:
        raise ScanFehler("Es werden nur IPv4-Netze unterstützt.")
    if not (netz.is_private or netz.is_link_local) or netz.is_loopback:
        raise ScanFehler(f"{netz} ist kein privates Netz. Netmon durchsucht nur das eigene, lokale Netzwerk "
                         "(z. B. 192.168.x.x, 10.x.x.x oder 172.16–31.x.x).")
    if netz.num_addresses > MAX_ADRESSEN:
        raise ScanFehler(f"{netz} hat {netz.num_addresses} Adressen – höchstens {MAX_ADRESSEN} sind möglich "
                         "(z. B. /24 mit 254 Adressen).")


def netz_auswerten(text: str) -> ipaddress.IPv4Network:
    """'192.168.1.0/24' oder eine einzelne Adresse (dann deren /24-Netz)."""
    text = text.strip()
    try:
        netz = ipaddress.ip_network(text if "/" in text else f"{text}/24", strict=False)
    except ValueError:
        raise ScanFehler(f"„{text}“ ist kein gültiges Netz. Beispiel: 192.168.178.0/24") from None
    if not isinstance(netz, ipaddress.IPv4Network):
        raise ScanFehler("Es werden nur IPv4-Netze unterstützt.")
    netz_pruefen(netz)
    return netz


def netze_vorschlagen(adressen: list[tuple[str, int, str]], bevorzugt: str | None = None) -> list[NetzVorschlag]:
    """Macht aus den Adressen der Netzwerkschnittstellen (IP, Präfixlänge, Name)
    scanbare Netze. Größere Netze werden auf das /24 um die eigene Adresse begrenzt.
    Das Netz mit der Adresse `bevorzugt` (Standardroute) kommt zuerst, virtuelle zuletzt."""
    vorschlaege: list[NetzVorschlag] = []
    for ip_text, praefix, name in adressen:
        try:
            ip = ipaddress.IPv4Address(ip_text)
        except ValueError:
            continue
        if ip.is_loopback or not (ip.is_private or ip.is_link_local) or not 0 < praefix <= 32:
            continue
        # Größere Netze (z. B. /16) erst einmal nur im /24 um die eigene Adresse durchsuchen
        netz = ipaddress.IPv4Network(f"{ip}/{max(praefix, 24)}", strict=False)
        if netz.num_addresses < 4 or any(v.netz == netz for v in vorschlaege):
            continue
        vorschlaege.append(NetzVorschlag(netz, f"{netz} – {name}" if name else str(netz), str(ip)))

    def rang(v: NetzVorschlag) -> tuple[int, int]:
        name = v.bezeichnung.split(" – ", 1)[-1]
        virtuell = any(name.startswith(p) or name.lower().startswith(p.lower()) for p in VIRTUELLE_SCHNITTSTELLEN)
        return (0 if v.eigene_ip == bevorzugt else 1, 1 if virtuell else 0)

    return sorted(vorschlaege, key=rang)


def eigene_ip() -> str | None:
    """IP-Adresse, über die dieser Computer ins Netz geht (es wird nichts gesendet)."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
        try:
            udp.connect(("192.0.2.1", 9))  # Dokumentationsadresse; UDP-connect sendet kein Paket
            return udp.getsockname()[0]
        except OSError:
            return None


def _befehl(befehl: list[str], timeout: float = 5) -> str:
    extra = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if sys.platform == "win32" else {}
    try:
        ergebnis = subprocess.run(befehl, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=timeout, **extra)
    except (OSError, subprocess.SubprocessError):
        return ""
    return ergebnis.stdout.decode("utf-8", errors="replace")


def standard_gateway() -> str | None:
    """Adresse des Routers (Standardgateway) oder None."""
    if sys.platform.startswith("linux"):
        try:
            for zeile in Path("/proc/net/route").read_text().splitlines()[1:]:
                teile = zeile.split()
                if len(teile) > 3 and teile[1] == "00000000" and int(teile[3], 16) & 0x2:
                    return socket.inet_ntoa(struct.pack("<L", int(teile[2], 16)))
        except (OSError, ValueError):
            pass
        return None
    if sys.platform == "win32":
        treffer = re.search(r"^\s*0\.0\.0\.0\s+0\.0\.0\.0\s+(\d+\.\d+\.\d+\.\d+)", _befehl(["route", "print", "-4"]),
                            re.MULTILINE)
    else:  # macOS, BSD
        treffer = re.search(r"gateway:\s*(\d+\.\d+\.\d+\.\d+)", _befehl(["route", "-n", "get", "default"]))
    return treffer.group(1) if treffer else None


# =============================================================================
# Phase 1: Adressen prüfen
# =============================================================================

def ports_pruefen(ip: str, ports: tuple[int, ...], timeout: float) -> tuple[list[int], bool]:
    """Versucht gleichzeitig, eine TCP-Verbindung zu allen Ports aufzubauen.
    Gibt (offene Ports, Gerät hat geantwortet) zurück – auch eine abgelehnte
    Verbindung ist eine Antwort."""
    offen: list[int] = []
    antwort = False
    offene_versuche: dict[socket.socket, int] = {}
    auswahl = selectors.DefaultSelector()
    try:
        for port in ports:
            verbindung = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            verbindung.setblocking(False)
            fehler = verbindung.connect_ex((ip, port))
            if fehler in _LAEUFT:
                offene_versuche[verbindung] = port
                auswahl.register(verbindung, selectors.EVENT_WRITE)
                continue
            if fehler == 0:
                offen.append(port)
            antwort = antwort or fehler == 0 or fehler in _ABGELEHNT
            verbindung.close()
        ende = time.monotonic() + timeout
        while offene_versuche:
            rest = ende - time.monotonic()
            if rest <= 0:
                break
            for schluessel, _ in auswahl.select(rest):
                verbindung = schluessel.fileobj
                port = offene_versuche.pop(verbindung)
                auswahl.unregister(verbindung)
                fehler = verbindung.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
                if fehler == 0:
                    offen.append(port)
                antwort = antwort or fehler == 0 or fehler in _ABGELEHNT
                verbindung.close()
    finally:
        for verbindung in offene_versuche:
            verbindung.close()
        auswahl.close()
    return sorted(offen), antwort


def adresse_pruefen(ip: str, ping_timeout: float = 1.0, port_timeout: float = 0.6,
                    ports: tuple[int, ...] = PROBE_PORTS) -> tuple[bool, list[int], bool]:
    """Ping und Port-Prüfung gleichzeitig. Gibt (Ping ok, offene Ports, antwortet) zurück."""
    befehl, extra = nm.ping_befehl(ip, ping_timeout)
    try:
        prozess: subprocess.Popen | None = subprocess.Popen(
            befehl, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **extra)
    except OSError:  # kein ping vorhanden
        prozess = None
    try:
        offen, antwort = ports_pruefen(ip, ports, port_timeout)
    finally:
        ping_ok = False
        if prozess is not None:
            try:
                ausgabe, _ = prozess.communicate(timeout=ping_timeout + 3)
                ping_ok = nm.ping_erfolgreich(prozess.returncode, ausgabe)
            except subprocess.TimeoutExpired:
                prozess.kill()
                prozess.communicate()
    return ping_ok, offen, antwort or ping_ok


def _parallelitaet(ports_je_adresse: int) -> int:
    """Wie viele Adressen gleichzeitig geprüft werden können, ohne an die Grenze
    offener Dateien zu stoßen (macOS erlaubt anfangs nur 256)."""
    grenze = 512
    try:
        import resource
        weich, hart = resource.getrlimit(resource.RLIMIT_NOFILE)
        ziel = min(hart if hart != resource.RLIM_INFINITY else 4096, 4096)
        if weich < ziel:
            resource.setrlimit(resource.RLIMIT_NOFILE, (ziel, hart))
            weich = ziel
        grenze = weich
    except (ImportError, ValueError, OSError):
        pass
    return max(4, min(64, (grenze - 128) // (ports_je_adresse + 4)))


# =============================================================================
# Phase 2: ARP-Tabelle (MAC-Adressen)
# =============================================================================

_IP_MUSTER = re.compile(r"(?<![\d.])(\d{1,3}(?:\.\d{1,3}){3})(?![\d.])")
_MAC_MUSTER = re.compile(r"(?<![0-9A-Fa-f:-])((?:[0-9A-Fa-f]{1,2}[:-]){5}[0-9A-Fa-f]{1,2})(?![0-9A-Fa-f:-])")


def mac_normalisieren(mac: str) -> str:
    """'0:11:32:a-…' → '00:11:32:…' (Großbuchstaben, Doppelpunkte)"""
    return ":".join(teil.zfill(2) for teil in re.split(r"[:-]", mac)).upper()


def arp_auswerten(text: str) -> dict[str, str]:
    """Liest IP → MAC aus der Ausgabe von /proc/net/arp, `arp -a` (Windows, macOS) oder `ip neigh`."""
    tabelle: dict[str, str] = {}
    for zeile in text.splitlines():
        ips, macs = _IP_MUSTER.findall(zeile), _MAC_MUSTER.findall(zeile)
        if not ips or not macs:
            continue
        mac = mac_normalisieren(macs[0])
        if mac in ("00:00:00:00:00:00", "FF:FF:FF:FF:FF:FF") or int(mac[:2], 16) & 0x01:
            continue  # unvollständig, Broadcast oder Multicast
        tabelle.setdefault(ips[0], mac)
    return tabelle


def arp_tabelle() -> dict[str, str]:
    if sys.platform.startswith("linux"):
        try:
            return arp_auswerten(Path("/proc/net/arp").read_text())
        except OSError:
            return arp_auswerten(_befehl(["ip", "neigh"]))
    if sys.platform == "win32":
        return arp_auswerten(_befehl(["arp", "-a"]))
    return arp_auswerten(_befehl(["arp", "-a", "-n"]))


_hersteller: dict[str, str] | None = None
_hersteller_lock = threading.Lock()


def hersteller(mac: str) -> str:
    """Hersteller zu einer MAC-Adresse (aus der IEEE-Liste), sonst ''."""
    global _hersteller
    if not mac:
        return ""
    oui = mac.replace(":", "")[:6].upper()
    if oui in VIRTUELL:
        return VIRTUELL[oui]
    if int(oui[:2], 16) & 0x02:
        return ""  # lokal vergeben (zufällige Adresse), gehört keinem Hersteller
    with _hersteller_lock:
        if _hersteller is None:
            pfad = Path(__file__).resolve().parent / "daten" / "hersteller.tsv.gz"
            try:
                with gzip.open(pfad, "rt", encoding="utf-8") as datei:
                    _hersteller = dict(zeile.rstrip("\n").split("\t", 1) for zeile in datei if "\t" in zeile)
            except OSError:
                log.warning("Herstellerliste fehlt: %s", pfad)
                _hersteller = {}
    return _hersteller.get(oui, "")


# =============================================================================
# Phase 3: Namen (Reverse-DNS, mDNS, NetBIOS)
# =============================================================================

def _dns_name(name: str) -> bytes:
    return b"".join(bytes([len(teil)]) + teil.encode("ascii") for teil in name.split(".") if teil) + b"\0"


def ptr_anfrage(ip: str, kennung: int = 0) -> bytes:
    """DNS-Anfrage nach dem Namen zu einer IP (PTR auf x.x.x.x.in-addr.arpa)."""
    rueckwaerts = ".".join(reversed(ip.split("."))) + ".in-addr.arpa"
    return struct.pack("!6H", kennung, 0, 1, 0, 0, 0) + _dns_name(rueckwaerts) + struct.pack("!2H", 12, 1)


def _dns_name_lesen(daten: bytes, pos: int) -> tuple[str, int]:
    """Liest einen (evtl. komprimierten) Namen; gibt (Name, Position danach) zurück."""
    teile: list[str] = []
    ende = None
    for _ in range(64):  # Schutz vor Endlosschleifen in kaputten Paketen
        laenge = daten[pos]
        if laenge == 0:
            pos += 1
            break
        if laenge & 0xC0 == 0xC0:  # Zeiger auf einen früheren Namen
            if ende is None:
                ende = pos + 2
            pos = ((laenge & 0x3F) << 8) | daten[pos + 1]
            continue
        teile.append(daten[pos + 1:pos + 1 + laenge].decode("utf-8", errors="replace"))
        pos += 1 + laenge
    else:
        raise ValueError("Name zu lang")
    return ".".join(teile), ende if ende is not None else pos


def ptr_antwort_auswerten(daten: bytes) -> str:
    """Name aus der Antwort auf ptr_anfrage() oder ''."""
    try:
        _, _, fragen, antworten = struct.unpack("!4H", daten[:8])
        pos = 12
        for _ in range(fragen):
            _, pos = _dns_name_lesen(daten, pos)
            pos += 4
        for _ in range(antworten):
            _, pos = _dns_name_lesen(daten, pos)
            typ, _, _, laenge = struct.unpack("!2HIH", daten[pos:pos + 10])
            pos += 10
            if typ == 12:
                return _dns_name_lesen(daten, pos)[0]
            pos += laenge
    except (struct.error, IndexError, ValueError):
        pass
    return ""


NBSTAT_ANFRAGE = (struct.pack("!6H", 0x4E4D, 0, 1, 0, 0, 0) + b"\x20" + b"CK" + b"A" * 30 + b"\x00"
                  + struct.pack("!2H", 0x21, 1))


def nbstat_antwort_auswerten(daten: bytes) -> str:
    """Computername aus der Antwort auf eine NetBIOS-Statusabfrage oder ''."""
    try:
        pos = 12
        _, pos = _dns_name_lesen(daten, pos)
        pos += 10  # Typ, Klasse, TTL, Länge
        anzahl = daten[pos]
        pos += 1
        for _ in range(anzahl):
            eintrag = daten[pos:pos + 18]
            if len(eintrag) < 18:
                break
            name, suffix, flags = eintrag[:15], eintrag[15], struct.unpack("!H", eintrag[16:18])[0]
            if suffix == 0x00 and not flags & 0x8000:  # Arbeitsstationsname, keine Gruppe
                return name.decode("latin-1").strip()
            pos += 18
    except (IndexError, ValueError, struct.error):
        pass
    return ""


def _udp_abfragen(ips: list[str], port: int, anfrage: Callable[[str], bytes],
                  auswerten: Callable[[bytes], str], timeout: float) -> dict[str, str]:
    """Schickt jeder Adresse eine UDP-Anfrage über einen gemeinsamen Socket und sammelt
    die Antworten bis zum Zeitlimit."""
    namen: dict[str, str] = {}
    gesucht = set(ips)
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
            udp.settimeout(0.2)
            for ip in ips:
                try:
                    udp.sendto(anfrage(ip), (ip, port))
                except OSError:
                    pass
            ende = time.monotonic() + timeout
            while time.monotonic() < ende and len(namen) < len(gesucht):
                try:
                    daten, (absender, _) = udp.recvfrom(4096)
                except socket.timeout:
                    continue
                except OSError:  # z. B. Windows: "Port nicht erreichbar" einer früheren Anfrage
                    continue
                if absender in gesucht and absender not in namen:
                    name = auswerten(daten)
                    if name:
                        namen[absender] = name
    except OSError:
        pass
    return namen


def mdns_namen(ips: list[str], timeout: float = 1.5) -> dict[str, str]:
    """Fragt jedes Gerät direkt nach seinem mDNS-Namen (z. B. „Umuts-MacBook.local“)."""
    return _udp_abfragen(ips, 5353, ptr_anfrage, ptr_antwort_auswerten, timeout)


def netbios_namen(ips: list[str], timeout: float = 1.5) -> dict[str, str]:
    """Fragt Windows-Rechner und Samba-Server nach ihrem Computernamen."""
    return _udp_abfragen(ips, 137, lambda _: NBSTAT_ANFRAGE, nbstat_antwort_auswerten, timeout)


def dns_namen(ips: list[str], timeout: float = 3.0) -> dict[str, tuple[str, bool]]:
    """Reverse-DNS für alle Adressen gleichzeitig. Ergebnis: IP → (Name, Name zeigt
    wieder auf diese IP – dann taugt er als Adresse für die Überwachung)."""
    ergebnisse: dict[str, tuple[str, bool]] = {}

    def nachschlagen(ip: str) -> None:
        try:
            name = socket.gethostbyaddr(ip)[0]
        except (OSError, UnicodeError):
            return
        if not name or name == ip:
            return
        try:
            bestaetigt = ip in socket.gethostbyname_ex(name)[2]
        except (OSError, UnicodeError):
            bestaetigt = False
        ergebnisse[ip] = (name, bestaetigt)

    # Eigene Daemon-Threads: Eine hängende Namensauflösung darf das Beenden nicht aufhalten
    threads = [threading.Thread(target=nachschlagen, args=(ip,), daemon=True) for ip in ips]
    for thread in threads:
        thread.start()
    ende = time.monotonic() + timeout
    for thread in threads:
        thread.join(max(0.0, ende - time.monotonic()))
    return dict(ergebnisse)


_LOKALE_ENDUNGEN = (".local", ".lan", ".home", ".fritz.box", ".localdomain", ".home.arpa", ".box", ".intern",
                    ".internal", ".speedport.ip")


def kurzname(name: str) -> str:
    """'nas.fritz.box' → 'nas', 'Umuts-MacBook.local' → 'Umuts-MacBook'"""
    name = name.rstrip(".")
    for endung in _LOKALE_ENDUNGEN:
        if name.lower().endswith(endung) and len(name) > len(endung):
            return name[: -len(endung)].split(".")[0]
    return name.split(".")[0] if not _IP_MUSTER.fullmatch(name) else name


# =============================================================================
# Vorschläge für die Übernahme
# =============================================================================

def geraetetyp(fund: Fund) -> str:
    if fund.router:
        return "Router"
    if fund.eigener:
        return "Dieser Computer"
    if 9100 in fund.ports or 631 in fund.ports:
        return "Drucker"
    if 554 in fund.ports:
        return "Kamera"
    if fund.hersteller in ("Synology", "QNAP", "Western Digital", "Buffalo"):
        return "NAS"
    if 62078 in fund.ports:
        return "iPhone/iPad"
    if 3389 in fund.ports:
        return "Windows-PC"
    if fund.hersteller == "Raspberry Pi":
        return "Raspberry Pi"
    if fund.hersteller.endswith("(VM)"):
        return "Virtuelle Maschine"
    return ""


def name_vorschlagen(fund: Fund) -> str:
    if fund.router:
        return "Router"
    if fund.name:
        return kurzname(fund.name)
    typ = geraetetyp(fund)
    if typ and typ != "Dieser Computer":
        return f"{typ} ({fund.hersteller})" if fund.hersteller and fund.hersteller not in typ else typ
    if fund.eigener:
        return kurzname(socket.gethostname()) or "Dieser Computer"
    if fund.hersteller:
        return f"{fund.hersteller}-Gerät"
    return f"Gerät {fund.ip}"


def pruefung_vorschlagen(fund: Fund) -> tuple[bool, list[int]]:
    """(per Ping prüfen, Ports) – Ping, wenn das Gerät darauf antwortet, sonst ein offener Port."""
    if fund.ping:
        return True, []
    for port in PORT_VORLIEBE:
        if port in fund.ports:
            return False, [port]
    return True, []  # nur über ARP gefunden: Ping ist die einzige Möglichkeit


def dienste_text(fund: Fund) -> str:
    return ", ".join(dict.fromkeys(PORT_NAMEN.get(p, str(p)) for p in fund.ports))


# =============================================================================
# Ablauf
# =============================================================================

class Scan:
    """Ein Scan eines Netzes. Die Prüf- und Abfragefunktionen sind für Tests austauschbar."""

    def __init__(self, netz: ipaddress.IPv4Network,
                 pruefen: Callable[[str], tuple[bool, list[int], bool]] = adresse_pruefen,
                 arp: Callable[[], dict[str, str]] = arp_tabelle,
                 namen: Callable[[list[str]], dict[str, tuple[str, str]]] | None = None,
                 gateway: Callable[[], str | None] = standard_gateway,
                 eigene: Callable[[], str | None] = eigene_ip,
                 parallel: int | None = None):
        netz_pruefen(netz)
        self.netz = netz
        self._pruefen = pruefen
        self._arp = arp
        self._namen = namen or namen_finden
        self._gateway = gateway
        self._eigene = eigene
        self._parallel = parallel or _parallelitaet(len(PROBE_PORTS))
        self.abbruch = threading.Event()

    def abbrechen(self) -> None:
        self.abbruch.set()

    def laufen(self, bei_fund: Callable[[Fund], None] = lambda f: None,
               bei_fortschritt: Callable[[str, int, int], None] = lambda t, e, g: None) -> list[Fund]:
        """Führt den Scan aus (blockierend). `bei_fund` bekommt jeden neuen oder
        ergänzten Fund (als Kopie), `bei_fortschritt` (Text, erledigt, gesamt)."""
        adressen = [str(ip) for ip in self.netz.hosts()] or [str(ip) for ip in self.netz]
        im_netz = set(adressen)
        gateway, eigene = self._gateway(), self._eigene()
        funde: dict[str, Fund] = {}
        beginn = time.monotonic()
        log.info("Netzwerk-Scan gestartet: %s (%d Adressen)", self.netz, len(adressen))

        def melden(fund: Fund) -> None:
            bei_fund(replace(fund, ports=list(fund.ports)))

        # 1. Alle Adressen prüfen
        bei_fortschritt("Adressen werden geprüft …", 0, len(adressen))
        pool = ThreadPoolExecutor(max_workers=self._parallel, thread_name_prefix="scan")
        try:
            auftraege = {pool.submit(self._adresse_pruefen, ip): ip for ip in adressen}
            for erledigt, auftrag in enumerate(as_completed(auftraege), start=1):
                if self.abbruch.is_set():
                    break
                ip = auftraege[auftrag]
                try:
                    ping_ok, offen, antwortet = auftrag.result()
                except Exception:  # eine Adresse darf den Scan nicht abbrechen
                    log.debug("Prüfung von %s fehlgeschlagen", ip, exc_info=True)
                    ping_ok, offen, antwortet = False, [], False
                if antwortet or ip == eigene:
                    funde[ip] = Fund(ip, ping_ok, offen, antwortet, router=ip == gateway, eigener=ip == eigene)
                    melden(funde[ip])
                bei_fortschritt("Adressen werden geprüft …", erledigt, len(adressen))
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
        if self.abbruch.is_set():
            log.info("Netzwerk-Scan abgebrochen")
            return self._ergebnis(funde)

        # 2. MAC-Adressen aus der ARP-Tabelle – findet auch Geräte, die nicht antworten
        bei_fortschritt("MAC-Adressen werden gelesen …", 0, 0)
        for ip, mac in self._arp().items():
            if ip not in im_netz:
                continue
            fund = funde.get(ip) or Fund(ip, router=ip == gateway, eigener=ip == eigene)
            fund.mac, fund.hersteller = mac, hersteller(mac)
            funde[ip] = fund
            melden(fund)
        if self.abbruch.is_set():
            log.info("Netzwerk-Scan abgebrochen")
            return self._ergebnis(funde)

        # 3. Namen
        bei_fortschritt("Gerätenamen werden gesucht …", 0, 0)
        for ip, (name, hostname) in self._namen(list(funde)).items():
            if ip in funde:
                funde[ip].name, funde[ip].hostname = name, hostname
                melden(funde[ip])

        ergebnis = self._ergebnis(funde)
        log.info("Netzwerk-Scan beendet: %d Geräte in %.0f s", len(ergebnis), time.monotonic() - beginn)
        return ergebnis

    def _adresse_pruefen(self, ip: str) -> tuple[bool, list[int], bool]:
        # Nach einem Abbruch die restlichen Adressen sofort überspringen – sonst würde
        # z. B. das Beenden der App warten, bis alle Prüfungen abgearbeitet sind
        if self.abbruch.is_set():
            return False, [], False
        return self._pruefen(ip)

    @staticmethod
    def _ergebnis(funde: dict[str, Fund]) -> list[Fund]:
        return sorted(funde.values(), key=lambda f: f.sortierschluessel)


def namen_finden(ips: list[str]) -> dict[str, tuple[str, str]]:
    """IP → (Anzeigename, DNS-Name für die Überwachung oder ''). Fragt DNS, mDNS und
    NetBIOS gleichzeitig; DNS hat Vorrang, weil der Router die Namen meist kennt."""
    if not ips:
        return {}
    ergebnisse: dict[str, dict] = {}
    abfragen = {"dns": lambda: dns_namen(ips), "mdns": lambda: mdns_namen(ips), "netbios": lambda: netbios_namen(ips)}

    def ausfuehren(art: str) -> None:
        try:
            ergebnisse[art] = abfragen[art]()
        except Exception:
            log.debug("Namenssuche (%s) fehlgeschlagen", art, exc_info=True)
            ergebnisse[art] = {}

    threads = [threading.Thread(target=ausfuehren, args=(art,), daemon=True) for art in abfragen]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(5)
    namen: dict[str, tuple[str, str]] = {}
    for ip in ips:
        dns = ergebnisse.get("dns", {}).get(ip)
        if dns:
            namen[ip] = (dns[0], dns[0].rstrip(".") if dns[1] else "")
        elif ip in ergebnisse.get("mdns", {}):
            namen[ip] = (ergebnisse["mdns"][ip], "")
        elif ip in ergebnisse.get("netbios", {}):
            namen[ip] = (ergebnisse["netbios"][ip], "")
    return namen


def system_hinweis() -> str:
    """Hinweis, falls auf diesem System etwas fehlt."""
    if platform.system() != "Windows" and not any(
            os.access(os.path.join(p, "ping"), os.X_OK) for p in os.environ.get("PATH", "").split(os.pathsep)):
        return "Das Programm „ping“ fehlt – Geräte werden nur über Ports und die ARP-Tabelle gefunden."
    return ""
