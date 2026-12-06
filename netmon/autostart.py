"""Automatischer Start beim Anmelden – je nach Betriebssystem.

    Linux:    ~/.config/autostart/netmon.desktop   (XDG-Standard, z. B. GNOME, KDE, Xfce)
    Windows:  Registry HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run
    macOS:    ~/Library/LaunchAgents/io.github.umuttiryaki26.netmon.plist

Die App startet dann mit --minimiert, also nur mit dem Symbol im Infobereich.
Ob der Autostart eingeschaltet ist, steht nur im Eintrag des Systems selbst –
so stimmt die Anzeige auch, wenn er z. B. im Task-Manager abgeschaltet wurde."""

from __future__ import annotations

import os
import plistlib
import re
import subprocess
import sys
from pathlib import Path

from . import APP_BESCHREIBUNG, APP_NAME

ARGUMENT = "--minimiert"
MAC_LABEL = "io.github.umuttiryaki26.netmon"


def startbefehl() -> list[str]:
    """Befehl, der diese Installation von Netmon im Hintergrund startet."""
    if getattr(sys, "frozen", False):  # fertig gebaute App (z. B. PyInstaller)
        return [sys.executable, ARGUMENT]
    python = Path(sys.executable)
    if sys.platform == "win32":
        ohne_konsole = python.with_name("pythonw.exe")  # startet ohne schwarzes Konsolenfenster
        if ohne_konsole.exists():
            python = ohne_konsole
    skript = Path(__file__).resolve().parent.parent / "starten.py"
    if skript.exists():
        return [str(python), str(skript), ARGUMENT]
    return [str(python), "-m", "netmon", ARGUMENT]


class Autostart:
    """Gemeinsame Schnittstelle. Fehler beim Schreiben kommen als OSError."""

    ort = ""  # wo der Eintrag liegt (für Hinweise in den Einstellungen)

    def __init__(self, befehl: list[str]):
        self.befehl = befehl

    def aktiv(self) -> bool:
        raise NotImplementedError

    def einschalten(self) -> None:
        raise NotImplementedError

    def ausschalten(self) -> None:
        raise NotImplementedError

    def aktuell(self) -> bool:
        """Zeigt ein vorhandener Eintrag auf diese Installation?"""
        raise NotImplementedError

    def setzen(self, an: bool) -> None:
        self.einschalten() if an else self.ausschalten()

    def auffrischen(self) -> bool:
        """Wurde die App verschoben oder aktualisiert, zeigt ein vorhandener Eintrag
        evtl. noch auf den alten Ort – dann wird er neu geschrieben. True, wenn ja."""
        if self.aktiv() and not self.aktuell():
            self.einschalten()
            return True
        return False


# --- Linux (und andere XDG-Desktops) -------------------------------------------

_DESKTOP_RESERVIERT = set(" \t\n\"'\\><~|&;$*?#()`")


def desktop_exec(befehl: list[str]) -> str:
    """Befehl als Exec=-Zeile nach der Desktop-Entry-Spezifikation (Anführungszeichen,
    Maskierung von " ` $ \\ und %)."""
    teile = []
    for argument in befehl:
        if not argument or set(argument) & _DESKTOP_RESERVIERT:
            argument = '"' + re.sub(r'(["`$\\])', r"\\\1", argument) + '"'
        teile.append(argument.replace("%", "%%"))
    # Allgemeine Regel für Textwerte: ein Backslash wird selbst noch einmal maskiert
    return " ".join(teile).replace("\\", "\\\\")


class XdgAutostart(Autostart):
    def __init__(self, ordner: Path, befehl: list[str]):
        super().__init__(befehl)
        self.pfad = Path(ordner) / "netmon.desktop"
        self.ort = str(self.pfad)

    def inhalt(self) -> str:
        return "\n".join([
            "[Desktop Entry]",
            "Type=Application",
            f"Name={APP_NAME}",
            f"Comment={APP_BESCHREIBUNG} – startet im Hintergrund",
            f"Exec={desktop_exec(self.befehl)}",
            "Terminal=false",
            "X-GNOME-Autostart-enabled=true",
            "",
        ])

    def _lesen(self) -> str | None:
        try:
            return self.pfad.read_text(encoding="utf-8")
        except (FileNotFoundError, NotADirectoryError):
            return None
        except (OSError, UnicodeDecodeError):
            return ""  # vorhanden, aber unlesbar

    def aktiv(self) -> bool:
        text = self._lesen()
        if text is None:
            return False
        # So schalten Desktop-Umgebungen einen Eintrag ab, ohne ihn zu löschen
        abgeschaltet = re.search(r"^\s*(Hidden\s*=\s*true|X-GNOME-Autostart-enabled\s*=\s*false)\s*$",
                                 text, re.MULTILINE | re.IGNORECASE)
        return abgeschaltet is None

    def aktuell(self) -> bool:
        return self._lesen() == self.inhalt()

    def einschalten(self) -> None:
        self.pfad.parent.mkdir(parents=True, exist_ok=True)
        self.pfad.write_text(self.inhalt(), encoding="utf-8")

    def ausschalten(self) -> None:
        self.pfad.unlink(missing_ok=True)


# --- macOS ---------------------------------------------------------------------

class MacAutostart(Autostart):
    def __init__(self, ordner: Path, befehl: list[str]):
        super().__init__(befehl)
        self.pfad = Path(ordner) / f"{MAC_LABEL}.plist"
        self.ort = str(self.pfad)

    def daten(self) -> dict:
        return {
            "Label": MAC_LABEL,
            "ProgramArguments": list(self.befehl),
            "RunAtLoad": True,
            "ProcessType": "Interactive",
            "LimitLoadToSessionType": "Aqua",  # nur bei einer Anmeldung mit Oberfläche
        }

    def _lesen(self) -> dict | None:
        try:
            with open(self.pfad, "rb") as datei:
                daten = plistlib.load(datei)
        except (FileNotFoundError, NotADirectoryError):
            return None
        except Exception:  # beschädigt: gilt als vorhanden, wird beim Auffrischen ersetzt
            return {}
        return daten if isinstance(daten, dict) else {}

    def aktiv(self) -> bool:
        daten = self._lesen()
        return daten is not None and not daten.get("Disabled", False)

    def aktuell(self) -> bool:
        return self._lesen() == self.daten()

    def einschalten(self) -> None:
        self.pfad.parent.mkdir(parents=True, exist_ok=True)
        with open(self.pfad, "wb") as datei:
            plistlib.dump(self.daten(), datei)

    def ausschalten(self) -> None:
        self.pfad.unlink(missing_ok=True)


# --- Windows -------------------------------------------------------------------

class WindowsAutostart(Autostart):
    SCHLUESSEL = r"Software\Microsoft\Windows\CurrentVersion\Run"
    # Hier merkt sich Windows, ob ein Eintrag im Task-Manager deaktiviert wurde
    FREIGABE = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"

    def __init__(self, befehl: list[str], name: str = APP_NAME):
        super().__init__(befehl)
        self.name = name
        self.ort = rf"HKEY_CURRENT_USER\{self.SCHLUESSEL}"

    def befehlszeile(self) -> str:
        return subprocess.list2cmdline(self.befehl)

    # Registry-Zugriffe (in Tests ersetzbar)
    def _lesen(self, schluessel: str) -> object | None:
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, schluessel) as key:
                return winreg.QueryValueEx(key, self.name)[0]
        except OSError:  # FileNotFoundError: Schlüssel oder Wert fehlt
            return None

    def _schreiben(self, wert: str) -> None:
        import winreg
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, self.SCHLUESSEL) as key:
            winreg.SetValueEx(key, self.name, 0, winreg.REG_SZ, wert)

    def _loeschen(self, schluessel: str) -> None:
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, schluessel, 0, winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, self.name)
        except FileNotFoundError:
            pass

    def aktiv(self) -> bool:
        if self._lesen(self.SCHLUESSEL) is None:
            return False
        freigabe = self._lesen(self.FREIGABE)
        # Erstes Byte gerade (02) = erlaubt, ungerade (03) = im Task-Manager deaktiviert
        return not (isinstance(freigabe, bytes) and freigabe and freigabe[0] % 2 == 1)

    def aktuell(self) -> bool:
        return self._lesen(self.SCHLUESSEL) == self.befehlszeile()

    def einschalten(self) -> None:
        self._schreiben(self.befehlszeile())
        self._loeschen(self.FREIGABE)  # eine frühere Deaktivierung im Task-Manager aufheben

    def ausschalten(self) -> None:
        self._loeschen(self.SCHLUESSEL)
        self._loeschen(self.FREIGABE)


def autostart_fuer_system() -> Autostart:
    befehl = startbefehl()
    if sys.platform == "win32":
        return WindowsAutostart(befehl)
    if sys.platform == "darwin":
        return MacAutostart(Path.home() / "Library" / "LaunchAgents", befehl)
    basis = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return XdgAutostart(Path(basis) / "autostart", befehl)
