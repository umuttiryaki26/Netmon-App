"""Speichert die Einstellungen der Desktop-App als JSON-Datei im Benutzerordner.

Speicherort:
    Linux:    ~/.config/Netmon/einstellungen.json
    Windows:  %APPDATA%\\Netmon\\einstellungen.json
    macOS:    ~/Library/Application Support/Netmon/einstellungen.json

Die Datei enthält dieselben Abschnitte wie config.toml des Konsolen-Skripts
und wird mit derselben Prüfung eingelesen.

Bot-Token und Chat-IDs für Telegram liegen getrennt davon in telegram.json im
selben Ordner (nur für den eigenen Benutzer lesbar). So lässt sich
einstellungen.json weitergeben, ohne den Token preiszugeben.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from . import kern as nm

from . import APP_NAME

DATEINAME = "einstellungen.json"
TELEGRAM_DATEINAME = "telegram.json"
FORMAT_VERSION = 1


def konfig_ordner() -> Path:
    """Ordner für Einstellungen und Logdatei, je nach Betriebssystem."""
    if sys.platform == "win32":
        basis = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    elif sys.platform == "darwin":
        basis = str(Path.home() / "Library" / "Application Support")
    else:
        basis = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(basis) / APP_NAME


def leere_konfiguration() -> nm.Konfiguration:
    return nm.konfiguration_auswerten({}, geraete_pflicht=False)


def konfiguration_als_dict(konfig: nm.Konfiguration) -> dict:
    return {
        "allgemein": {
            "intervall_sekunden": konfig.intervall_sekunden,
            "fehlversuche_bis_alarm": konfig.fehlversuche_bis_alarm,
            "ping_timeout_sekunden": konfig.ping_timeout_sekunden,
            "port_timeout_sekunden": konfig.port_timeout_sekunden,
            "logdatei": konfig.logdatei,
        },
        "telegram": {
            "aktiv": konfig.telegram_aktiv,
            "start_stopp_nachricht": konfig.start_stopp_nachricht,
            "befehle": konfig.bot_befehle,
        },
        "geraet": [
            {"name": g.name, "host": g.host, "ports": list(g.ports), "ping": g.ping}
            for g in konfig.geraete
        ],
    }


class EinstellungsSpeicher:
    def __init__(self, ordner: Path | None = None):
        self.ordner = Path(ordner) if ordner else konfig_ordner()
        self.pfad = self.ordner / DATEINAME

    def laden(self) -> nm.Konfiguration:
        """Lädt die Einstellungen. Gibt es noch keine Datei, ist die Geräteliste leer.
        Wirft KonfigFehler, wenn die Datei beschädigt ist."""
        try:
            text = self.pfad.read_text(encoding="utf-8")
        except FileNotFoundError:
            return leere_konfiguration()
        except OSError as fehler:
            raise nm.KonfigFehler(f"'{self.pfad}' kann nicht gelesen werden: {fehler}") from None
        try:
            daten = json.loads(text)
        except ValueError as fehler:
            raise nm.KonfigFehler(f"'{self.pfad}' ist beschädigt: {fehler}") from None
        if not isinstance(daten, dict) or not isinstance(daten.get("monitor"), dict):
            raise nm.KonfigFehler(f"'{self.pfad}' hat ein unbekanntes Format.")
        return nm.konfiguration_auswerten(daten["monitor"], geraete_pflicht=False)

    def speichern(self, konfig: nm.Konfiguration) -> None:
        """Prüft die Konfiguration und schreibt sie atomar (erst Hilfsdatei, dann
        umbenennen) – ein Absturz beim Schreiben kann die Datei nie halb zerstören."""
        monitor_daten = konfiguration_als_dict(konfig)
        nm.konfiguration_auswerten(monitor_daten, geraete_pflicht=False)  # wirft KonfigFehler
        inhalt = json.dumps({"version": FORMAT_VERSION, "monitor": monitor_daten}, ensure_ascii=False, indent=2)

        atomar_schreiben(self.pfad, inhalt + "\n")

    def beschaedigte_datei_sichern(self) -> Path | None:
        """Benennt eine unlesbare Einstellungsdatei um, damit neu begonnen werden kann."""
        if not self.pfad.exists():
            return None
        ziel = self.pfad.with_name(f"{DATEINAME}.defekt-{datetime.now():%Y%m%d-%H%M%S}")
        os.replace(self.pfad, ziel)
        return ziel


def atomar_schreiben(pfad: Path, inhalt: str) -> None:
    """Schreibt erst eine Hilfsdatei und benennt sie dann um – ein Absturz beim
    Schreiben kann die Datei so nie halb zerstören. Die Datei ist danach nur für
    den eigenen Benutzer lesbar (mkstemp legt sie mit den Rechten 0600 an)."""
    pfad.parent.mkdir(parents=True, exist_ok=True)
    fd, hilfspfad = tempfile.mkstemp(prefix=f".{pfad.stem}-", suffix=".tmp", dir=pfad.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as datei:
            datei.write(inhalt)
            datei.flush()
            os.fsync(datei.fileno())
        os.replace(hilfspfad, pfad)
    except BaseException:
        try:
            os.unlink(hilfspfad)
        except OSError:
            pass
        raise


# --- Telegram-Zugangsdaten ------------------------------------------------------

@dataclass
class TelegramZugang:
    token: str = ""
    chats: list[nm.TelegramChat] = field(default_factory=list)

    @property
    def chat_ids(self) -> list[int]:
        return [chat.id for chat in self.chats]


def token_gueltig(token: str) -> bool:
    """Hat der Text das Format eines Bot-Tokens von @BotFather (123456:ABC-…)?"""
    return nm.TOKEN_MUSTER.fullmatch(token) is not None


class TelegramSpeicher:
    """Bot-Token und Chat-IDs in telegram.json. Der Token wird nie geloggt."""

    def __init__(self, ordner: Path):
        self.pfad = Path(ordner) / TELEGRAM_DATEINAME

    def laden(self) -> TelegramZugang:
        """Gibt es noch keine Datei, ist Telegram nicht eingerichtet (leerer Zugang).
        Wirft KonfigFehler, wenn die Datei beschädigt ist."""
        try:
            daten = json.loads(self.pfad.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return TelegramZugang()
        except (OSError, ValueError) as fehler:
            raise nm.KonfigFehler(f"'{self.pfad}' kann nicht gelesen werden: {fehler}") from None
        if not isinstance(daten, dict):
            raise nm.KonfigFehler(f"'{self.pfad}' hat ein unbekanntes Format.")
        token = daten.get("token", "")
        if not isinstance(token, str) or (token and not token_gueltig(token)):
            raise nm.KonfigFehler(f"'{self.pfad}': Der Bot-Token hat ein ungültiges Format.")
        chats: list[nm.TelegramChat] = []
        roh = daten.get("chats", [])
        for eintrag in roh if isinstance(roh, list) else [None]:
            if not isinstance(eintrag, dict) or type(eintrag.get("id")) is not int \
                    or not isinstance(eintrag.get("name", ""), str):
                raise nm.KonfigFehler(f"'{self.pfad}': Ungültiger Eintrag bei den Chats: {eintrag!r}")
            if eintrag["id"] not in {c.id for c in chats}:
                chats.append(nm.TelegramChat(eintrag["id"], eintrag.get("name", "")))
        return TelegramZugang(token, chats)

    def speichern(self, zugang: TelegramZugang) -> None:
        if zugang.token and not token_gueltig(zugang.token):
            raise nm.KonfigFehler("Der Bot-Token hat ein ungültiges Format.")
        inhalt = json.dumps({
            "version": FORMAT_VERSION,
            "token": zugang.token,
            "chats": [{"id": c.id, "name": c.name} for c in zugang.chats],
        }, ensure_ascii=False, indent=2)
        atomar_schreiben(self.pfad, inhalt + "\n")


def geraete_zusammenfuehren(vorhanden: list[nm.Geraet],
                            neu: list[nm.Geraet]) -> tuple[list[nm.Geraet], list[nm.Geraet]]:
    """Hängt neue Geräte an; Namen, die es schon gibt, werden übersprungen.
    Gibt (neue Gesamtliste, übersprungene Geräte) zurück."""
    namen = {g.name.casefold() for g in vorhanden}
    ergebnis, uebersprungen = list(vorhanden), []
    for geraet in neu:
        if geraet.name.casefold() in namen:
            uebersprungen.append(geraet)
        else:
            namen.add(geraet.name.casefold())
            ergebnis.append(geraet)
    return ergebnis, uebersprungen
