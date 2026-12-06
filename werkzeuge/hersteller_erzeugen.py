#!/usr/bin/env python3
"""Erzeugt netmon/daten/hersteller.tsv.gz aus der öffentlichen IEEE-Liste der
MAC-Adressbereiche (OUI/MA-L). Netmon zeigt damit beim Netzwerk-Scan den
Hersteller eines Geräts an (z. B. „AVM“, „Synology“, „Raspberry Pi“).

Aufruf:
    python3 werkzeuge/hersteller_erzeugen.py QUELLE

QUELLE ist die Liste der IEEE, entweder
  - oui.csv von https://standards-oui.ieee.org/oui/oui.csv  oder
  - oui.txt im selben Textformat (z. B. aus dem Python-Paket netaddr,
    Datei netaddr/eui/oui.txt)

Die mitgelieferte Liste stammt aus netaddr 1.3.0 (Stand 2024).
"""

from __future__ import annotations

import csv
import gzip
import re
import sys
from pathlib import Path

ZIEL = Path(__file__).resolve().parent.parent / "netmon" / "daten" / "hersteller.tsv.gz"

# Bekannte Hersteller mit kurzem, geläufigem Namen (Anfang des offiziellen Namens → Anzeige)
KURZNAMEN = [
    ("AVM Audiovisuelles", "AVM"), ("AVM GmbH", "AVM"), ("Raspberry Pi", "Raspberry Pi"),
    ("Apple", "Apple"), ("Hewlett Packard", "HP"), ("HP Inc", "HP"), ("Samsung", "Samsung"),
    ("Espressif", "Espressif"), ("Amazon", "Amazon"), ("Google", "Google"), ("Sonos", "Sonos"),
    ("Synology", "Synology"), ("QNAP", "QNAP"), ("TP-LINK", "TP-Link"), ("TP-Link", "TP-Link"),
    ("Intel Corporate", "Intel"), ("Microsoft", "Microsoft"), ("Brother", "Brother"),
    ("Seiko Epson", "Epson"), ("Canon", "Canon"), ("Ubiquiti", "Ubiquiti"), ("NETGEAR", "Netgear"),
    ("Xiaomi", "Xiaomi"), ("Beijing Xiaomi", "Xiaomi"), ("Huawei", "Huawei"), ("Philips Lighting", "Philips Hue"),
    ("Signify", "Philips Hue"), ("Nintendo", "Nintendo"), ("Sony", "Sony"), ("LG Electronics", "LG"),
    ("Dell", "Dell"), ("Lenovo", "Lenovo"), ("ASUSTek", "ASUS"), ("Cisco", "Cisco"), ("Shelly", "Shelly"),
    ("Allterco", "Shelly"), ("Tuya", "Tuya"), ("Hikvision", "Hikvision"), ("Hangzhou Hikvision", "Hikvision"),
    ("Zhejiang Dahua", "Dahua"), ("Reolink", "Reolink"), ("Ring LLC", "Ring"), ("Nest Labs", "Google Nest"),
    ("Devolo", "devolo"), ("devolo", "devolo"), ("Gigaset", "Gigaset"), ("Telekom", "Telekom"),
    ("Vodafone", "Vodafone"), ("Technicolor", "Technicolor"), ("Sagemcom", "Sagemcom"), ("Arcadyan", "Arcadyan"),
    ("Realtek", "Realtek"), ("Murata", "Murata"), ("AzureWave", "AzureWave"), ("Liteon", "Lite-On"),
    ("Hon Hai", "Foxconn"), ("Foxconn", "Foxconn"), ("Wistron", "Wistron"), ("Micro-Star", "MSI"),
    ("Gigabyte", "Gigabyte"), ("ASRock", "ASRock"), ("Super Micro", "Supermicro"), ("VMware", "VMware"),
    ("Oracle", "Oracle"), ("Kyocera", "Kyocera"), ("Lexmark", "Lexmark"), ("Ricoh", "Ricoh"), ("Xerox", "Xerox"),
    ("Roku", "Roku"), ("Nvidia", "Nvidia"), ("NVIDIA", "Nvidia"), ("Bose", "Bose"), ("Denon", "Denon"),
    ("Yamaha", "Yamaha"), ("Panasonic", "Panasonic"), ("Miele", "Miele"), ("BSH Hausger", "Bosch Siemens"),
    ("Bosch", "Bosch"), ("Siemens", "Siemens"), ("Vorwerk", "Vorwerk"), ("iRobot", "iRobot"),
    ("Ecovacs", "Ecovacs"), ("Roborock", "Roborock"), ("Withings", "Withings"), ("Netatmo", "Netatmo"),
    ("eQ-3", "eQ-3 (Homematic)"), ("Eq-3", "eQ-3 (Homematic)"), ("Lancom", "LANCOM"), ("LANCOM", "LANCOM"),
    ("Zyxel", "Zyxel"), ("ZyXEL", "Zyxel"), ("D-Link", "D-Link"), ("Linksys", "Linksys"), ("Belkin", "Belkin"),
    ("Edimax", "Edimax"), ("MikroTik", "MikroTik"), ("Routerboard", "MikroTik"), ("Aruba", "Aruba"),
    ("Juniper", "Juniper"), ("Fortinet", "Fortinet"), ("Palo Alto", "Palo Alto"), ("Western Digital", "Western Digital"),
    ("Seagate", "Seagate"), ("Buffalo", "Buffalo"), ("Ezviz", "EZVIZ"), ("Wyze", "Wyze"), ("Arlo", "Arlo"),
    ("Meross", "Meross"), ("Tado", "tado"), ("tado", "tado"), ("Ikea", "IKEA"), ("IKEA", "IKEA"),
    ("OnePlus", "OnePlus"), ("Oppo", "OPPO"), ("Guangdong Oppo", "OPPO"), ("Vivo Mobile", "vivo"), ("Motorola", "Motorola"),
    ("Nokia", "Nokia"), ("HMD Global", "Nokia"), ("zte", "ZTE"), ("Fairphone", "Fairphone"), ("Garmin", "Garmin"), ("Fitbit", "Fitbit"),
]

RECHTSFORMEN = re.compile(
    r"[\s,.]+(inc|incorporated|corp|corporation|co|company|ltd|limited|llc|gmbh|ag|kg|sa|s\.a|sas|bv|b\.v|nv|plc|"
    r"oy|ab|as|a/s|srl|s\.r\.l|spa|s\.p\.a|pty|pte|kk|k\.k|se|ug|e\.v|sp\. z o\.o|s\.l|lda|ltda|zrt)\.?$",
    re.IGNORECASE)


# Bereiche, die die IEEE in kleinere Blöcke weiterverteilt – der Hersteller ist daraus nicht ablesbar
OHNE_HERSTELLER = ("IEEE Registration Authority", "Private")


def kurzname(name: str) -> str:
    name = " ".join(name.split())
    if name.startswith(OHNE_HERSTELLER):
        return ""
    for anfang, kurz in KURZNAMEN:
        if name.lower().startswith(anfang.lower()):
            return kurz
    vorher = None
    while vorher != name:  # "Foo Technology Co., Ltd." → "Foo Technology"
        vorher = name
        name = RECHTSFORMEN.sub("", name).strip(" ,.")
    if name.isupper() and len(name) > 5:
        name = " ".join(w if len(w) <= 3 else w.capitalize() for w in name.split())
    return name[:40]


def einlesen(quelle: Path) -> dict[str, str]:
    eintraege: dict[str, str] = {}
    text = quelle.read_text(encoding="utf-8", errors="replace")
    if quelle.suffix.lower() == ".csv":
        for zeile in csv.DictReader(text.splitlines()):
            if zeile.get("Registry") == "MA-L":
                eintraege[zeile["Assignment"].upper()] = zeile["Organization Name"]
    else:
        for treffer in re.finditer(r"^([0-9A-Fa-f]{2})-([0-9A-Fa-f]{2})-([0-9A-Fa-f]{2})\s+\(hex\)\s+(.+)$",
                                   text, re.MULTILINE):
            eintraege["".join(treffer.group(1, 2, 3)).upper()] = treffer.group(4).strip()
    return eintraege


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    eintraege = einlesen(Path(sys.argv[1]))
    if len(eintraege) < 10_000:
        print(f"Nur {len(eintraege)} Einträge gefunden – ist das die richtige Datei?")
        return 1
    zeilen = [f"{oui}\t{kurzname(name)}" for oui, name in sorted(eintraege.items()) if kurzname(name)]
    ZIEL.parent.mkdir(parents=True, exist_ok=True)
    with gzip.GzipFile(ZIEL, "wb", compresslevel=9, mtime=0) as datei:  # mtime=0: gleiche Eingabe, gleiche Datei
        datei.write(("\n".join(zeilen) + "\n").encode("utf-8"))
    print(f"{len(zeilen)} Hersteller-Einträge → {ZIEL} ({ZIEL.stat().st_size // 1024} KB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
