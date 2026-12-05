#!/usr/bin/env python3
"""
Netmon – Netzwerk-Monitor als Desktop-App (Linux, Windows, macOS)

Start:            python3 starten.py
Vorher einmalig:  pip install -r requirements.txt
"""

import sys

try:
    from netmon.start import main
except ModuleNotFoundError as fehler:
    if fehler.name and fehler.name.startswith("PySide6"):
        sys.exit("Für Netmon wird PySide6 benötigt:  pip install -r requirements.txt")
    raise

if __name__ == "__main__":
    sys.exit(main())
