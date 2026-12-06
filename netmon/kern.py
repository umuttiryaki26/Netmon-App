"""
Prüf-Kern von Netmon
====================

Prüft Geräte per Ping und TCP-Port, verwaltet ihren Status (online, gestört,
offline) mit Alarm-Schwelle und kann Meldungen per Telegram verschicken.
Die Oberfläche (netmon.hauptfenster) baut darauf auf; dieses Modul selbst
braucht nur die Python-Standardbibliothek.

Hervorgegangen aus dem Terminal-Skript „Netzwerk-Monitor“
(https://github.com/umuttiryaki26/Netzwerk-Monitor).
"""

from __future__ import annotations

import http.client
import ipaddress
import json
import logging
import math
import platform
import re
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any, Callable

try:
    import tomllib  # Python 3.11+
except ModuleNotFoundError:  # pragma: no cover - nur Python 3.9/3.10
    try:
        import tomli as tomllib  # type: ignore[no-redef]
    except ModuleNotFoundError:
        tomllib = None  # type: ignore[assignment]

log = logging.getLogger("netmon")
log.addHandler(logging.NullHandler())  # ohne Einrichtung (z. B. in Tests) still


# =============================================================================
# Konfiguration
# =============================================================================


class KonfigFehler(Exception):
    """Fehler in der Konfiguration oder den Zugangsdaten."""


@dataclass
class Geraet:
    name: str
    host: str
    ports: list[int] = field(default_factory=list)
    ping: bool = True

    @property
    def bezeichnung(self) -> str:
        return self.name if self.name == self.host else f"{self.name} ({self.host})"


@dataclass
class Konfiguration:
    geraete: list[Geraet]
    intervall_sekunden: float = 60
    fehlversuche_bis_alarm: int = 3
    ping_timeout_sekunden: float = 2
    port_timeout_sekunden: float = 2
    logdatei: str = "monitor.log"
    telegram_aktiv: bool = True
    start_stopp_nachricht: bool = True
    bot_befehle: bool = True


ERLAUBTE_SCHLUESSEL = {
    "allgemein": {
        "intervall_sekunden",
        "fehlversuche_bis_alarm",
        "ping_timeout_sekunden",
        "port_timeout_sekunden",
        "logdatei",
    },
    "telegram": {"aktiv", "start_stopp_nachricht", "befehle"},
    "geraet": {"name", "host", "ports", "ping"},
}

# Ein Teil eines Hostnamens: 1–63 Zeichen, beginnt nicht mit "-". Dadurch kann ein
# Eintrag nie als Option an das ping-Programm übergeben werden.
HOSTNAME_TEIL = re.compile(r"[A-Za-z0-9_](?:[A-Za-z0-9_-]{0,61}[A-Za-z0-9_])?")


def host_gueltig(host: str) -> bool:
    """True für IPv4-/IPv6-Adressen (auch fe80::1%eth0) und gültige Hostnamen."""
    adresse, _, zone = host.partition("%")
    try:
        ip = ipaddress.ip_address(adresse)
    except ValueError:
        pass
    else:
        return not zone or (ip.version == 6 and HOSTNAME_TEIL.fullmatch(zone) is not None)
    name = host[:-1] if host.endswith(".") else host
    return 0 < len(name) <= 253 and all(HOSTNAME_TEIL.fullmatch(teil) for teil in name.split("."))


def _unbekannte_pruefen(bereich: str, werte: dict, erlaubt: set[str]) -> None:
    unbekannt = sorted(set(werte) - erlaubt)
    if unbekannt:
        raise KonfigFehler(
            f"{bereich}: unbekannte Einstellung(en) {', '.join(unbekannt)} "
            f"(erlaubt sind: {', '.join(sorted(erlaubt))})"
        )


def _tabelle(daten: dict, name: str) -> dict:
    wert = daten.get(name, {})
    if not isinstance(wert, dict):
        raise KonfigFehler(f"[{name}] muss ein Abschnitt sein, z. B.:\n[{name}]\n...")
    _unbekannte_pruefen(f"[{name}]", wert, ERLAUBTE_SCHLUESSEL[name])
    return wert


def _zahl(bereich: str, werte: dict, schluessel: str, standard: float,
          minimum: float, ganzzahl: bool = False) -> Any:
    wert = werte.get(schluessel, standard)
    erlaubte_typen = (int,) if ganzzahl else (int, float)
    if isinstance(wert, bool) or not isinstance(wert, erlaubte_typen):
        art = "eine ganze Zahl" if ganzzahl else "eine Zahl"
        raise KonfigFehler(f"{bereich}: '{schluessel}' muss {art} sein (ist: {wert!r})")
    if wert < minimum:
        raise KonfigFehler(f"{bereich}: '{schluessel}' muss mindestens {minimum} sein (ist: {wert})")
    return wert


def _bool(bereich: str, werte: dict, schluessel: str, standard: bool) -> bool:
    wert = werte.get(schluessel, standard)
    if not isinstance(wert, bool):
        raise KonfigFehler(f"{bereich}: '{schluessel}' muss true oder false sein (ist: {wert!r})")
    return wert


def _geraet_auswerten(nummer: int, roh: Any, bekannte_namen: set[str]) -> Geraet:
    bereich = f"[[geraet]] Nr. {nummer}"
    if not isinstance(roh, dict):
        raise KonfigFehler(f"{bereich}: ungültiger Eintrag")
    _unbekannte_pruefen(bereich, roh, ERLAUBTE_SCHLUESSEL["geraet"])

    name = roh.get("name")
    if not isinstance(name, str) or not name.strip():
        raise KonfigFehler(f"{bereich}: 'name' fehlt oder ist leer")
    name = name.strip()
    bereich = f"Gerät '{name}'"
    if name.casefold() in bekannte_namen:
        raise KonfigFehler(f"{bereich}: der Name ist doppelt vergeben")

    host = roh.get("host")
    if not isinstance(host, str) or not host_gueltig(host.strip()):
        raise KonfigFehler(f"{bereich}: 'host' muss eine IP-Adresse oder ein Hostname sein (ist: {host!r})")

    ports = roh.get("ports", [])
    if not isinstance(ports, list) or any(
        isinstance(p, bool) or not isinstance(p, int) or not 1 <= p <= 65535 for p in ports
    ):
        raise KonfigFehler(f"{bereich}: 'ports' muss eine Liste von Portnummern (1–65535) sein, z. B. [22, 443]")

    ping = _bool(bereich, roh, "ping", True)
    if not ping and not ports:
        raise KonfigFehler(f"{bereich}: 'ping = false' geht nur zusammen mit mindestens einem Port")

    bekannte_namen.add(name.casefold())
    return Geraet(name=name, host=host.strip(), ports=list(dict.fromkeys(ports)), ping=ping)


def konfiguration_auswerten(daten: dict, geraete_pflicht: bool = True) -> Konfiguration:
    """Prüft die eingelesene Struktur (aus TOML oder JSON) und baut daraus die
    Konfiguration. Die Desktop-App erlaubt mit geraete_pflicht=False auch eine
    leere Geräteliste (z. B. beim ersten Start)."""
    _unbekannte_pruefen("Konfiguration", daten, set(ERLAUBTE_SCHLUESSEL))
    allgemein = _tabelle(daten, "allgemein")
    telegram = _tabelle(daten, "telegram")

    geraete_roh = daten.get("geraet", [])
    if isinstance(geraete_roh, dict):
        raise KonfigFehler("Geräte müssen mit doppelten Klammern angegeben werden: [[geraet]]")
    if not isinstance(geraete_roh, list) or (geraete_pflicht and not geraete_roh):
        raise KonfigFehler("Es sind keine Geräte eingetragen. Lege mindestens einen [[geraet]]-Block an.")

    namen: set[str] = set()
    geraete = [_geraet_auswerten(nr, roh, namen) for nr, roh in enumerate(geraete_roh, start=1)]

    logdatei = allgemein.get("logdatei", "monitor.log")
    if not isinstance(logdatei, str):
        raise KonfigFehler(f"[allgemein]: 'logdatei' muss ein Text sein (ist: {logdatei!r})")

    return Konfiguration(
        geraete=geraete,
        intervall_sekunden=_zahl("[allgemein]", allgemein, "intervall_sekunden", 60, 5),
        fehlversuche_bis_alarm=_zahl("[allgemein]", allgemein, "fehlversuche_bis_alarm", 3, 1, ganzzahl=True),
        ping_timeout_sekunden=_zahl("[allgemein]", allgemein, "ping_timeout_sekunden", 2, 1),
        port_timeout_sekunden=_zahl("[allgemein]", allgemein, "port_timeout_sekunden", 2, 0.1),
        logdatei=logdatei.strip(),
        telegram_aktiv=_bool("[telegram]", telegram, "aktiv", True),
        start_stopp_nachricht=_bool("[telegram]", telegram, "start_stopp_nachricht", True),
        bot_befehle=_bool("[telegram]", telegram, "befehle", True),
    )


def konfiguration_laden(pfad: str) -> Konfiguration:
    if tomllib is None:
        raise KonfigFehler("Für Python 3.9/3.10 wird das Paket 'tomli' benötigt: pip install tomli")
    try:
        with open(pfad, "rb") as datei:
            daten = tomllib.load(datei)
    except FileNotFoundError:
        raise KonfigFehler(f"Die Datei '{pfad}' wurde nicht gefunden.") from None
    except tomllib.TOMLDecodeError as fehler:
        raise KonfigFehler(f"Syntaxfehler in '{pfad}': {fehler}") from None
    return konfiguration_auswerten(daten)


# Format eines Bot-Tokens von @BotFather
TOKEN_MUSTER = re.compile(r"\d+:[A-Za-z0-9_-]{20,}")


# =============================================================================
# Prüfungen
# =============================================================================


def ping_befehl(host: str, timeout: float) -> tuple[list[str], dict[str, Any]]:
    """Befehl für einen einzelnen Ping und Zusatzangaben für subprocess (je nach System)."""
    system = platform.system()
    sekunden = max(1, math.ceil(timeout))
    extra: dict[str, Any] = {}
    if system == "Windows":
        befehl = ["ping", "-n", "1", "-w", str(sekunden * 1000), host]
        extra["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    elif system in ("Darwin", "FreeBSD"):
        # Achtung: dort ist -W in Millisekunden angegeben, -t ist der Timeout in Sekunden
        befehl = ["ping", "-c", "1", "-t", str(sekunden), host]
    else:
        befehl = ["ping", "-c", "1", "-W", str(sekunden), host]
    return befehl, extra


def ping_erfolgreich(returncode: int | None, ausgabe: bytes) -> bool:
    if returncode != 0:
        return False
    if platform.system() == "Windows":
        # Windows meldet auch bei "Zielhost nicht erreichbar" Erfolg – nur eine
        # echte Antwort enthält "TTL=".
        return b"TTL=" in ausgabe.upper()
    return True


def ping(host: str, timeout: float) -> bool:
    """Schickt einen Ping. Funktioniert unter Linux, macOS, FreeBSD und Windows."""
    befehl, extra = ping_befehl(host, timeout)
    try:
        ergebnis = subprocess.run(
            befehl, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=max(1, math.ceil(timeout)) + 3,
            **extra,
        )
    except subprocess.TimeoutExpired:
        return False
    return ping_erfolgreich(ergebnis.returncode, ergebnis.stdout)


def port_offen(host: str, port: int, timeout: float) -> bool:
    """Versucht, eine TCP-Verbindung zum Port aufzubauen."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except (OSError, ValueError):  # ValueError/UnicodeError bei ungültigen Hostnamen
        return False


def name_aufloesbar(host: str, timeout: float = 5.0) -> bool | None:
    """True für IP-Adressen und auflösbare Hostnamen, False für unbekannte Namen,
    None, wenn die Namensauflösung länger als `timeout` Sekunden dauert."""
    try:
        ipaddress.ip_address(host.partition("%")[0])
        return True
    except ValueError:
        pass
    ergebnis: list[bool] = []

    def aufloesen() -> None:
        try:
            socket.getaddrinfo(host, None)
            ergebnis.append(True)
        except (OSError, UnicodeError):
            ergebnis.append(False)

    # getaddrinfo selbst kennt kein Zeitlimit – daher in einem eigenen Thread
    thread = threading.Thread(target=aufloesen, daemon=True, name="dns")
    thread.start()
    thread.join(timeout)
    return ergebnis[0] if ergebnis else None


def geraet_pruefen(geraet: Geraet, ping_timeout: float, port_timeout: float) -> tuple[bool, str]:
    """Gibt (erreichbar?, Fehlergrund) zurück."""
    # Hostnamen zuerst auflösen: Ein unbekannter Name ist eine andere Ursache als ein
    # ausgeschaltetes Gerät. (Ping & Co. würden den Namen sowieso auflösen, dank
    # Zwischenspeicher des Systems kostet das kaum Zeit.)
    aufloesbar = name_aufloesbar(geraet.host, timeout=max(ping_timeout, port_timeout) + 3)
    if aufloesbar is False:
        return False, "Name nicht auflösbar (Tippfehler oder DNS-Problem?)"
    if aufloesbar is None:
        return False, "Namensauflösung antwortet nicht (DNS-Problem?)"
    if geraet.ping and not ping(geraet.host, ping_timeout):
        return False, "keine Antwort auf Ping"
    geschlossen = [p for p in geraet.ports if not port_offen(geraet.host, p, port_timeout)]
    if geschlossen:
        art = "Port" if len(geschlossen) == 1 else "Ports"
        return False, f"{art} {', '.join(map(str, geschlossen))} nicht erreichbar"
    return True, ""


# =============================================================================
# Status-Logik
# =============================================================================

UNBEKANNT, ONLINE, GESTOERT, OFFLINE = "unbekannt", "online", "gestört", "offline"


@dataclass
class GeraetStatus:
    zustand: str = UNBEKANNT
    fehler_in_folge: int = 0
    grund: str = ""
    ausfall_seit: datetime | None = None  # Zeitpunkt des ersten Fehlschlags in Folge
    online_seit: datetime | None = None   # seit wann das Gerät (wieder) erreichbar ist
    letzte_pruefung: datetime | None = None


@dataclass
class Meldung:
    symbol: str  # nur für Telegram, im Log stehen keine Emojis
    text: str    # vollständiger Text für Telegram und Log
    ist_ausfall: bool
    name: str = ""     # Name des Geräts (für Oberflächen)
    detail: str = ""   # kurzer Zusatz ohne Gerätenamen, z. B. "Keine Antwort auf Ping – seit 14:02"
    zeitpunkt: datetime | None = None


def dauer_text(dauer: timedelta) -> str:
    sekunden = max(0, int(dauer.total_seconds()))
    tage, rest = divmod(sekunden, 86400)
    stunden, rest = divmod(rest, 3600)
    minuten, sekunden = divmod(rest, 60)
    teile = []
    if tage:
        teile.append(f"{tage} Tg.")
    if stunden:
        teile.append(f"{stunden} Std.")
    if minuten:
        teile.append(f"{minuten} Min.")
    return " ".join(teile) if teile else f"{sekunden} Sek."


def zeit_text(zeitpunkt: datetime, jetzt: datetime | None = None) -> str:
    jetzt = jetzt or datetime.now()
    if zeitpunkt.date() == jetzt.date():
        return zeitpunkt.strftime("%H:%M")
    return zeitpunkt.strftime("%d.%m. %H:%M")


def status_aktualisieren(geraet: Geraet, status: GeraetStatus, ok: bool, grund: str,
                         jetzt: datetime, schwelle: int, zaehlen: bool = True) -> Meldung | None:
    """Wertet ein Prüfergebnis aus. Gibt eine Meldung zurück, wenn sich der
    gemeldete Zustand ändert (Ausfall bzw. wieder erreichbar).

    Mit zaehlen=False (manuelle Prüfung, z. B. "Jetzt prüfen") wird ein Fehlschlag
    angezeigt, zählt aber nicht als Fehlversuch – sonst könnte man durch schnelles
    Klicken einen Alarm auslösen, bevor eine Störung wirklich anhält."""
    status.letzte_pruefung = jetzt
    if ok:
        meldung = None
        if status.zustand == OFFLINE:
            dauer = dauer_text(jetzt - status.ausfall_seit) if status.ausfall_seit else "unbekannt"
            meldung = Meldung("✅", f"{geraet.bezeichnung} ist wieder erreichbar (Ausfall: {dauer})", False,
                              geraet.name, f"Ausfall: {dauer}", jetzt)
        status.zustand, status.fehler_in_folge, status.grund, status.ausfall_seit = ONLINE, 0, "", None
        if status.online_seit is None:
            status.online_seit = jetzt
        return meldung

    status.grund = grund
    if status.ausfall_seit is None:
        status.ausfall_seit = jetzt
    if not zaehlen:
        if status.zustand != OFFLINE:
            status.zustand = GESTOERT
        return None
    status.fehler_in_folge += 1
    if status.zustand == OFFLINE:
        return None
    if status.fehler_in_folge >= schwelle:
        status.zustand = OFFLINE
        status.online_seit = None
        seit = zeit_text(status.ausfall_seit, jetzt)
        return Meldung(
            "🚨", f"{geraet.bezeichnung} ist nicht erreichbar: {grund} (seit {seit})", True,
            geraet.name, f"{grund[:1].upper()}{grund[1:]} – seit {seit}", jetzt,
        )
    status.zustand = GESTOERT
    return None


# =============================================================================
# Telegram
# =============================================================================


class TelegramFehler(Exception):
    def __init__(self, text: str, http_status: int | None = None):
        super().__init__(text)
        self.http_status = http_status


def nachricht_aufteilen(text: str, max_laenge: int = 4000) -> list[str]:
    """Teilt lange Texte an Zeilengrenzen (Telegram erlaubt max. 4096 Zeichen)."""
    teile: list[str] = []
    aktuell = ""
    for zeile in text.split("\n"):
        while len(zeile) > max_laenge:
            if aktuell:
                teile.append(aktuell)
                aktuell = ""
            teile.append(zeile[:max_laenge])
            zeile = zeile[max_laenge:]
        kandidat = f"{aktuell}\n{zeile}" if aktuell else zeile
        if len(kandidat) > max_laenge:
            teile.append(aktuell)
            aktuell = zeile
        else:
            aktuell = kandidat
    if aktuell.strip():
        teile.append(aktuell)
    return teile


class Telegram:
    """Minimaler Client für die Telegram-Bot-API (nur Standardbibliothek)."""

    API_BASIS = "https://api.telegram.org"

    def __init__(self, token: str, chat_ids: list[int]):
        self.token = token
        self.chat_ids = chat_ids

    def _ohne_token(self, text: str) -> str:
        return text.replace(self.token, "***") if self.token else text

    def anfrage(self, methode: str, parameter: dict | None = None, timeout: float = 15) -> Any:
        url = f"{self.API_BASIS}/bot{self.token}/{methode}"
        daten = urllib.parse.urlencode(parameter or {}).encode()
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data=daten), timeout=timeout) as antwort:
                inhalt = json.loads(antwort.read().decode("utf-8"))
        except urllib.error.HTTPError as fehler:
            try:
                beschreibung = json.loads(fehler.read().decode("utf-8")).get("description", "")
            except (ValueError, OSError, AttributeError):
                beschreibung = ""
            raise TelegramFehler(
                self._ohne_token(f"HTTP {fehler.code} {beschreibung}".strip()), fehler.code
            ) from None
        except urllib.error.URLError as fehler:  # z. B. kein Netz, Name nicht auflösbar
            raise TelegramFehler(self._ohne_token(str(fehler.reason) or type(fehler).__name__)) from None
        except (http.client.HTTPException, OSError, ValueError) as fehler:
            raise TelegramFehler(self._ohne_token(str(fehler) or type(fehler).__name__)) from None
        if not isinstance(inhalt, dict):
            raise TelegramFehler("unerwartete Antwort von Telegram")
        if not inhalt.get("ok"):
            raise TelegramFehler(self._ohne_token(str(inhalt.get("description", "unbekannter Fehler"))))
        return inhalt.get("result")

    def senden(self, chat_id: int, text: str) -> bool:
        for teil in nachricht_aufteilen(text):
            try:
                self.anfrage("sendMessage", {"chat_id": chat_id, "text": teil})
            except TelegramFehler as fehler:
                log.warning("Telegram-Nachricht an Chat %s fehlgeschlagen: %s", chat_id, fehler)
                return False
        return True

    def an_alle(self, text: str) -> bool:
        return all([self.senden(chat_id, text) for chat_id in self.chat_ids])


@dataclass(frozen=True)
class TelegramChat:
    id: int
    name: str = ""  # Name der Person oder der Gruppe (nur zur Anzeige)

    @property
    def bezeichnung(self) -> str:
        return f"{self.name} ({self.id})" if self.name else f"Chat {self.id}"


def chat_name(chat: dict) -> str:
    """Anzeigename eines Telegram-Chats: Gruppentitel oder Vor-/Nachname (@Benutzername)."""
    if chat.get("title"):
        return str(chat["title"])
    name = " ".join(str(chat[t]) for t in ("first_name", "last_name") if chat.get(t))
    if chat.get("username"):
        name = f"{name} (@{chat['username']})" if name else f"@{chat['username']}"
    return name


class ChatSuche:
    """Hilft beim Einrichten: Wartet auf Nachrichten an den Bot und meldet, aus
    welchen Chats sie kommen – so muss niemand seine Chat-ID selbst herausfinden.

    Darf nicht gleichzeitig mit einem TelegramBot für denselben Token laufen
    (Telegram liefert jede Nachricht nur an einen Abrufer)."""

    BEGRUESSUNG = ("👋 Hallo von Netmon!\n\nDieser Chat (ID {id}) wurde gefunden. Bestätige ihn jetzt "
                   "in den Einstellungen von Netmon, dann bekommst du hier die Meldungen.")

    def __init__(self, telegram: Telegram, max_alter: timedelta = timedelta(minutes=10)):
        self.telegram = telegram
        self.max_alter = max_alter  # ältere, liegengebliebene Nachrichten zählen nicht
        self.offset: int | None = None
        self.gefunden: list[TelegramChat] = []

    def abrufen(self, timeout: int = 10, begruessen: bool = True) -> list[TelegramChat]:
        """Wartet bis zu `timeout` Sekunden auf Nachrichten. Gibt die neu gefundenen
        Chats zurück und schickt ihnen (auf Wunsch) eine kurze Bestätigung."""
        parameter: dict[str, Any] = {"timeout": timeout, "allowed_updates": json.dumps(["message"])}
        if self.offset is not None:
            parameter["offset"] = self.offset
        updates = self.telegram.anfrage("getUpdates", parameter, timeout=timeout + 10) or []
        grenze = time.time() - self.max_alter.total_seconds()
        neu: list[TelegramChat] = []
        bekannt = {c.id for c in self.gefunden}
        for update in updates:
            self.offset = update["update_id"] + 1  # bestätigt die Nachricht beim nächsten Abruf
            nachricht = update.get("message") or {}
            chat = nachricht.get("chat") or {}
            if not isinstance(chat.get("id"), int) or nachricht.get("date", 0) < grenze:
                continue
            if chat["id"] not in bekannt:
                bekannt.add(chat["id"])
                neu.append(TelegramChat(chat["id"], chat_name(chat)))
        self.gefunden.extend(neu)
        if begruessen:
            for gefunden in neu:
                self.telegram.senden(gefunden.id, self.BEGRUESSUNG.format(id=gefunden.id))
        return neu


# =============================================================================
# Monitor
# =============================================================================


class Monitor:
    # Mindestabstand zwischen zwei Prüfrunden, auch wenn per aufwecken() sofort
    # geprüft werden soll – damit schnelles Klicken die Geräte nicht dauernd anpingt.
    # (Fehlalarme verhindert das nicht nötig: manuelle Runden zählen keine Fehlversuche.)
    MIN_ABSTAND_SEKUNDEN = 5.0

    def __init__(self, konfig: Konfiguration, telegram: Telegram | None = None,
                 pruefer: Callable[[Geraet, float, float], tuple[bool, str]] = geraet_pruefen):
        self.konfig = konfig
        self.telegram = telegram
        self.pruefer = pruefer
        self.status = {g.name: GeraetStatus() for g in konfig.geraete}
        self.stopp = threading.Event()
        self.stumm_bis: datetime | None = None
        self.gestartet = datetime.now()
        self.letzte_runde: datetime | None = None
        self.naechste_runde: datetime | None = None
        self.runden_begonnen = 0   # Zähler für Oberflächen ("ist meine angeforderte Runde fertig?")
        self.runden_beendet = 0
        # Rückrufe für Oberflächen (z. B. Desktop-Benachrichtigungen). Sie werden aus dem
        # Prüf-Thread aufgerufen und müssen selbst für den Wechsel in ihren Thread sorgen.
        # bei_meldungen: neue Meldungen einer Prüfrunde (nicht während einer Pause)
        # bei_pausenende: die während der Pause zurückgehaltenen Meldungen
        self.bei_meldungen: Callable[[list[Meldung]], None] | None = None
        self.bei_pausenende: Callable[[list[Meldung]], None] | None = None
        self._status_lock = threading.Lock()   # schützt self.konfig und self.status
        self._stumm_lock = threading.Lock()    # schützt stumm_bis und _verpasst
        self._verpasst: list[Meldung] = []     # während der Stummschaltung zurückgehaltene Meldungen
        self._signal = threading.Condition()   # weckt die Hauptschleife (sofort prüfen / stoppen / neu planen)
        self._jetzt_pruefen = False
        self._neu_planen = False               # Intervall geändert: Wartezeit neu berechnen
        # Threads werden erst bei Bedarf gestartet, 32 ist nur die Obergrenze.
        self._pool = ThreadPoolExecutor(max_workers=32, thread_name_prefix="pruefung")

    # --- Prüfen -------------------------------------------------------------

    def geraet_testen(self, geraet: Geraet, konfig: Konfiguration | None = None) -> tuple[bool, str]:
        konfig = konfig or self.konfig
        try:
            return self.pruefer(geraet, konfig.ping_timeout_sekunden, konfig.port_timeout_sekunden)
        except Exception as fehler:  # ein Gerät darf nie die ganze Prüfrunde abbrechen
            log.debug("Prüfung von %s fehlgeschlagen", geraet.bezeichnung, exc_info=True)
            return False, f"Prüfung fehlgeschlagen ({type(fehler).__name__}: {fehler})"

    def alle_testen(self, geraete: list[Geraet] | None = None,
                    konfig: Konfiguration | None = None) -> list[tuple[bool, str]]:
        """Prüft Geräte parallel, ohne den gespeicherten Status zu verändern."""
        konfig = konfig or self.konfig
        return list(self._pool.map(lambda g: self.geraet_testen(g, konfig),
                                   konfig.geraete if geraete is None else geraete))

    def pruefrunde(self, manuell: bool = False) -> None:
        """Prüft alle Geräte, aktualisiert den Status und verschickt Meldungen.
        Bei manuell=True (vorgezogene Runde) zählen Fehlschläge nicht als
        Fehlversuche, nur die regelmäßigen Prüfungen können einen Alarm auslösen."""
        konfig = self.konfig  # fester Stand für diese Runde, auch wenn sich die Konfiguration ändert
        ergebnisse = self.alle_testen(konfig.geraete, konfig)
        jetzt = datetime.now()
        schwelle = konfig.fehlversuche_bis_alarm
        meldungen: list[Meldung] = []
        with self._status_lock:
            aktuell = {g.name: g for g in self.konfig.geraete}
            for geraet, (ok, grund) in zip(konfig.geraete, ergebnisse):
                if aktuell.get(geraet.name) != geraet:
                    continue  # Gerät wurde während der Prüfung geändert oder entfernt
                status = self.status[geraet.name]
                meldung = status_aktualisieren(geraet, status, ok, grund, jetzt, schwelle, zaehlen=not manuell)
                if status.zustand == GESTOERT and not manuell:
                    log.warning("%s: %s [%d/%d]", geraet.bezeichnung, grund, status.fehler_in_folge, schwelle)
                if meldung:
                    meldungen.append(meldung)
            self.letzte_runde = jetzt

        for meldung in meldungen:
            log.log(logging.ERROR if meldung.ist_ausfall else logging.INFO, meldung.text)
        if meldungen:
            self.melden(meldungen)

    def konfiguration_aktualisieren(self, konfig: Konfiguration) -> None:
        """Übernimmt eine geänderte Konfiguration im laufenden Betrieb. Der Status
        bleibt für Geräte erhalten, deren Prüfung sich nicht geändert hat (auch
        wenn sie nur umbenannt wurden); neue oder geänderte starten bei 'unbekannt'."""
        with self._status_lock:
            alte = list(self.konfig.geraete)
            neuer_status: dict[str, GeraetStatus] = {}
            for geraet in konfig.geraete:
                treffer = next((g for g in alte if g == geraet), None)  # gleicher Name, gleiche Prüfung
                if treffer is None:  # umbenannt, aber gleiche Prüfung?
                    treffer = next((g for g in alte if (g.host, g.ports, g.ping)
                                    == (geraet.host, geraet.ports, geraet.ping)), None)
                if treffer is not None:
                    alte.remove(treffer)
                    neuer_status[geraet.name] = self.status[treffer.name]
                else:
                    neuer_status[geraet.name] = GeraetStatus()
            intervall_geaendert = konfig.intervall_sekunden != self.konfig.intervall_sekunden
            self.konfig = konfig
            self.status = neuer_status
        if intervall_geaendert:
            # Die laufende Wartezeit gleich an das neue Intervall anpassen
            with self._signal:
                self._neu_planen = True
                self._signal.notify_all()

    def status_kopie(self) -> list[tuple[Geraet, GeraetStatus]]:
        """Thread-sicherer Schnappschuss aller Geräte mit ihrem Status (für Oberflächen)."""
        with self._status_lock:
            return [(g, replace(self.status[g.name])) for g in self.konfig.geraete]

    def aufwecken(self) -> int:
        """Startet die nächste Prüfrunde sofort (frühestens MIN_ABSTAND_SEKUNDEN nach der
        letzten). Gibt die Nummer der Runde zurück, die die Anfrage erledigt: Sie ist
        fertig, sobald runden_beendet diese Zahl erreicht."""
        with self._signal:
            self._jetzt_pruefen = True
            self._signal.notify_all()
            return self.runden_begonnen + 1

    def stoppen(self) -> None:
        self.stopp.set()
        with self._signal:
            self._signal.notify_all()

    def _warten(self, beginn: float) -> None:
        """Wartet bis zur nächsten regulären Runde (gerechnet ab `beginn` der letzten),
        bis eine sofortige Prüfung angefordert oder der Monitor gestoppt wird. Ändert
        sich währenddessen das Intervall, wird die Wartezeit neu berechnet."""
        with self._signal:
            while True:
                rest = max(1.0, self.konfig.intervall_sekunden - (time.monotonic() - beginn))
                self.naechste_runde = datetime.now() + timedelta(seconds=rest)
                self._neu_planen = False
                geweckt = self._signal.wait_for(
                    lambda: self._jetzt_pruefen or self.stopp.is_set() or self._neu_planen, timeout=rest)
                if not geweckt or self._jetzt_pruefen or self.stopp.is_set():
                    return

    def laufen(self) -> None:
        """Hauptschleife: prüft im eingestellten Intervall, bis stopp gesetzt wird."""
        log.info(
            "Monitoring gestartet – %d Gerät(e), Intervall %ss, Alarm nach %d Fehlversuch(en)",
            len(self.konfig.geraete), self.konfig.intervall_sekunden, self.konfig.fehlversuche_bis_alarm,
        )
        try:
            while not self.stopp.is_set():
                # Eine bis jetzt eingegangene Anfrage wird von dieser Runde erledigt
                # (auch eine, die während der Mindestpause kam – keine Extra-Runde).
                with self._signal:
                    manuell, self._jetzt_pruefen = self._jetzt_pruefen, False
                    self.runden_begonnen += 1
                beginn = time.monotonic()
                try:
                    self.ist_stumm()  # beendet eine abgelaufene Stummschaltung (inkl. Nachtrag)
                    self.pruefrunde(manuell=manuell)
                except Exception:  # der Monitor soll wegen eines Fehlers nicht stehen bleiben
                    log.exception("Unerwarteter Fehler in der Prüfrunde")
                finally:
                    self.runden_beendet += 1
                self._warten(beginn)
                abstand = self.MIN_ABSTAND_SEKUNDEN - (time.monotonic() - beginn)
                if abstand > 0 and not self.stopp.is_set():
                    self.naechste_runde = datetime.now() + timedelta(seconds=abstand)
                    self.stopp.wait(abstand)
        finally:
            self.schliessen()

    def schliessen(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)

    # --- Benachrichtigungen -------------------------------------------------

    def stumm_schalten(self, bis: datetime) -> None:
        with self._stumm_lock:
            self.stumm_bis = bis

    def laut_schalten(self) -> bool:
        """Beendet die Stummschaltung und reicht verpasste Meldungen nach.
        Gibt zurück, ob überhaupt stummgeschaltet war."""
        with self._stumm_lock:
            war_stumm = self.stumm_bis is not None
            self.stumm_bis = None
            verpasst, self._verpasst = self._verpasst, []
        self._verpasste_senden(verpasst)
        return war_stumm

    def ist_stumm(self) -> bool:
        """Prüft die Stummschaltung; eine abgelaufene wird beendet (mit Nachtrag)."""
        with self._stumm_lock:
            if self.stumm_bis is None:
                return False
            if datetime.now() < self.stumm_bis:
                return True
            # Abgelaufen – innerhalb des Locks zurücksetzen, damit ein gleichzeitig
            # per /stumm gesetzter neuer Wert nicht überschrieben wird.
            self.stumm_bis = None
            verpasst, self._verpasst = self._verpasst, []
        log.info("Stummschaltung abgelaufen – Alarme sind wieder aktiv")
        self._verpasste_senden(verpasst)
        return False

    def _verpasste_senden(self, verpasst: list[Meldung]) -> None:
        if not verpasst:
            return
        zeilen = [f"[{m.zeitpunkt:%H:%M}] {m.symbol} {m.text}" if m.zeitpunkt else f"{m.symbol} {m.text}"
                  for m in verpasst]
        self.benachrichtigen("🔔 Stummschaltung beendet – verpasste Meldungen:\n\n" + "\n".join(zeilen))
        if self.bei_pausenende is not None:
            self.bei_pausenende(verpasst)

    def melden(self, meldungen: list[Meldung]) -> None:
        """Gibt Meldungen an Telegram und die Oberfläche weiter oder hält sie während
        einer Stummschaltung zurück. Fallen mehrere Geräte gleichzeitig aus, kommt
        nur eine Nachricht."""
        self.ist_stumm()  # beendet ggf. eine abgelaufene Stummschaltung
        with self._stumm_lock:
            if self.stumm_bis is not None:
                self._verpasst.extend(meldungen)
                del self._verpasst[:-100]  # nicht unbegrenzt sammeln
                log.info("Alarme sind stummgeschaltet – Meldung wird nach der Pause nachgereicht")
                return
        self.benachrichtigen("\n".join(f"{m.symbol} {m.text}" for m in meldungen))
        if self.bei_meldungen is not None:
            self.bei_meldungen(meldungen)

    def benachrichtigen(self, text: str) -> None:
        """Schickt einen Text an alle eingetragenen Telegram-Chats (falls eingerichtet)."""
        telegram = self.telegram  # kann von der Oberfläche jederzeit ausgetauscht werden
        if telegram is not None and telegram.chat_ids:
            telegram.an_alle(text)

    # --- Berichte -----------------------------------------------------------

    def statusbericht(self) -> str:
        jetzt = datetime.now()
        schwelle = self.konfig.fehlversuche_bis_alarm
        zeilen: list[str] = []
        anzahl = {UNBEKANNT: 0, ONLINE: 0, GESTOERT: 0, OFFLINE: 0}
        with self._status_lock:
            for geraet in self.konfig.geraete:
                st = self.status[geraet.name]
                anzahl[st.zustand] += 1
                if st.zustand == ONLINE:
                    zeilen.append(f"✅ {geraet.bezeichnung}")
                elif st.zustand == GESTOERT:
                    zaehler = f" ({st.fehler_in_folge}/{schwelle})" if st.fehler_in_folge else ""
                    zeilen.append(f"⚠️ {geraet.bezeichnung} – gestört{zaehler}: {st.grund}")
                elif st.zustand == OFFLINE:
                    seit = st.ausfall_seit or jetzt
                    zeilen.append(
                        f"🚨 {geraet.bezeichnung} – offline seit {zeit_text(seit, jetzt)} "
                        f"({dauer_text(jetzt - seit)}): {st.grund}"
                    )
                else:
                    zeilen.append(f"❔ {geraet.bezeichnung} – noch nicht geprüft")

        zusammenfassung = [f"{anzahl[ONLINE]} online"]
        if anzahl[GESTOERT]:
            zusammenfassung.append(f"{anzahl[GESTOERT]} gestört")
        if anzahl[OFFLINE]:
            zusammenfassung.append(f"{anzahl[OFFLINE]} offline")
        if anzahl[UNBEKANNT]:
            zusammenfassung.append(f"{anzahl[UNBEKANNT]} ungeprüft")

        fuss = [f"⏱ Monitor läuft seit {dauer_text(jetzt - self.gestartet)}"]
        stumm_bis = self.stumm_bis if self.ist_stumm() else None
        if stumm_bis:
            fuss.append(f"🔕 Alarme stummgeschaltet bis {zeit_text(stumm_bis, jetzt)}")
        return "\n".join(
            [f"📊 Netzwerk-Status ({jetzt.strftime('%d.%m. %H:%M')})", " · ".join(zusammenfassung), ""]
            + zeilen + [""] + fuss
        )


# =============================================================================
# Telegram-Bot (Befehle)
# =============================================================================

HILFE_TEXT = """🤖 Netmon – Befehle

/status – aktueller Status aller Geräte
/pruefen – alle Geräte jetzt sofort prüfen
/geraete – überwachte Geräte anzeigen
/ping <Name> – ein Gerät sofort prüfen
/stumm [Minuten] – Alarme pausieren (Standard: 60)
/laut – Alarme wieder einschalten
/hilfe – diese Übersicht"""

KEINE_GERAETE = "📋 Es sind noch keine Geräte eingetragen. Füge sie in der Netmon-App hinzu."


class TelegramBot:
    """Fragt per Long-Polling neue Nachrichten ab und beantwortet Befehle.

    Antwortet ausschließlich den eingetragenen Chats. Ist noch keine Chat-ID
    eingetragen, läuft der Bot im Einrichtungsmodus und nennt jedem, der ihm
    schreibt, seine Chat-ID.
    """

    def __init__(self, telegram: Telegram, monitor: Monitor):
        self.telegram = telegram
        self.monitor = monitor
        self.offset: int | None = None
        # Eigener Stopp, damit die Oberfläche den Bot z. B. nach einem Token-Wechsel
        # austauschen kann, ohne den Monitor anzuhalten
        self.stopp = threading.Event()
        self.befehle: dict[str, Callable[[str], str]] = {
            "start": self.befehl_hilfe,
            "hilfe": self.befehl_hilfe,
            "help": self.befehl_hilfe,
            "status": self.befehl_status,
            "pruefen": self.befehl_pruefen,
            "prüfen": self.befehl_pruefen,
            "check": self.befehl_pruefen,
            "geraete": self.befehl_geraete,
            "geräte": self.befehl_geraete,
            "ping": self.befehl_ping,
            "stumm": self.befehl_stumm,
            "laut": self.befehl_laut,
        }

    @property
    def einrichtungsmodus(self) -> bool:
        return not self.telegram.chat_ids

    def starten(self) -> threading.Thread:
        thread = threading.Thread(target=self.laufen, name="telegram-bot", daemon=True)
        thread.start()
        return thread

    def stoppen(self) -> None:
        """Beendet den Bot. Eine gerade laufende Abfrage (Long-Polling, bis 40 s) läuft
        im Hintergrund aus; ihr Ergebnis wird verworfen."""
        self.stopp.set()

    @property
    def gestoppt(self) -> bool:
        return self.stopp.is_set() or self.monitor.stopp.is_set()

    def laufen(self) -> None:
        wartezeit = 5
        while not self.gestoppt:
            try:
                if self.offset is None:
                    # Beim Start alte, liegengebliebene Befehle verwerfen – sonst würde
                    # z. B. ein /stumm von gestern sofort ausgeführt.
                    alte = self.telegram.anfrage("getUpdates", {"offset": -1, "timeout": 0})
                    self.offset = alte[-1]["update_id"] + 1 if alte else 0
                updates = self.telegram.anfrage(
                    "getUpdates",
                    {"offset": self.offset, "timeout": 30, "allowed_updates": json.dumps(["message"])},
                    timeout=40,
                )
                wartezeit = 5
            except TelegramFehler as fehler:
                if self.gestoppt:
                    return  # z. B. 409, weil schon der Nachfolger mit demselben Token abfragt
                if fehler.http_status == 409:
                    log.warning("Telegram-Bot: Ein anderes Programm ruft bereits Nachrichten für diesen "
                                "Bot ab (läuft z. B. das Terminal-Skript mit demselben Bot?)")
                else:
                    log.warning("Telegram-Bot: Abruf fehlgeschlagen (%s) – neuer Versuch in %ss", fehler, wartezeit)
                self.stopp.wait(wartezeit)
                wartezeit = min(wartezeit * 2, 300)
                continue

            if self.gestoppt:
                return  # während des Wartens beendet – Befehle nicht mehr ausführen
            for update in updates or []:
                self.offset = update["update_id"] + 1
                try:
                    self.verarbeiten(update)
                except Exception:
                    log.exception("Fehler beim Verarbeiten einer Telegram-Nachricht")

    def verarbeiten(self, update: dict) -> None:
        nachricht = update.get("message") or {}
        text = (nachricht.get("text") or "").strip()
        chat_id = (nachricht.get("chat") or {}).get("id")
        if not text or chat_id is None:
            return

        if self.einrichtungsmodus:
            log.info("Telegram: Nachricht von Chat-ID %s erhalten (Einrichtungsmodus)", chat_id)
            self.telegram.senden(
                chat_id,
                f"👋 Deine Chat-ID lautet: {chat_id}\n\n"
                "Trage sie in den Telegram-Einstellungen von Netmon ein.",
            )
            return

        if chat_id not in self.telegram.chat_ids:
            log.warning("Telegram: Nachricht von nicht freigegebenem Chat %s ignoriert", chat_id)
            return

        antwort = self.antwort_fuer(text)
        if antwort:
            self.telegram.senden(chat_id, antwort)

    def antwort_fuer(self, text: str) -> str:
        if not text.startswith("/"):
            return "Ich verstehe nur Befehle. /hilfe zeigt alle Befehle."
        teile = text[1:].split(maxsplit=1)
        befehl = teile[0].split("@", 1)[0].lower() if teile else ""  # /status@MeinBot in Gruppen
        argument = teile[1].strip() if len(teile) > 1 else ""
        funktion = self.befehle.get(befehl)
        if funktion is None:
            return f"Unbekannter Befehl: /{befehl}\n/hilfe zeigt alle Befehle."
        return funktion(argument)

    # --- Befehle ------------------------------------------------------------

    def befehl_hilfe(self, _: str) -> str:
        return HILFE_TEXT

    def befehl_status(self, _: str) -> str:
        return self.monitor.statusbericht()

    def befehl_pruefen(self, _: str) -> str:
        # Bewusst ohne Einfluss auf den Alarm-Status: Sonst könnten mehrere /pruefen
        # kurz hintereinander die Fehlversuche hochzählen und einen Fehlalarm auslösen.
        geraete = self.monitor.konfig.geraete
        if not geraete:
            return KEINE_GERAETE
        ergebnisse = self.monitor.alle_testen(geraete)
        erreichbar = sum(ok for ok, _ in ergebnisse)
        zeilen = [f"🔎 Sofortprüfung ({datetime.now().strftime('%d.%m. %H:%M')})",
                  f"{erreichbar} von {len(geraete)} erreichbar", ""]
        for geraet, (ok, grund) in zip(geraete, ergebnisse):
            zeilen.append(f"✅ {geraet.bezeichnung}" if ok else f"❌ {geraet.bezeichnung}: {grund}")
        return "\n".join(zeilen)

    def befehl_geraete(self, _: str) -> str:
        geraete = self.monitor.konfig.geraete
        if not geraete:
            return KEINE_GERAETE
        zeilen = [f"📋 Überwachte Geräte ({len(geraete)})", ""]
        for geraet in geraete:
            pruefungen = (["Ping"] if geraet.ping else []) + [f"Port {p}" for p in geraet.ports]
            zeilen.append(f"• {geraet.bezeichnung}: {', '.join(pruefungen)}")
        return "\n".join(zeilen)

    def geraete_suchen(self, suche: str) -> list[Geraet]:
        suche = suche.casefold()
        geraete = self.monitor.konfig.geraete
        exakt = [g for g in geraete if suche in (g.name.casefold(), g.host.casefold())]
        return exakt or [g for g in geraete if suche in g.name.casefold()]

    def befehl_ping(self, argument: str) -> str:
        geraete = self.monitor.konfig.geraete
        if not geraete:
            return KEINE_GERAETE
        namen = ", ".join(g.name for g in geraete)
        if not argument:
            return f"Bitte ein Gerät angeben, z. B. /ping {geraete[0].name}\nGeräte: {namen}"
        treffer = self.geraete_suchen(argument)
        if not treffer:
            return f"Kein Gerät „{argument}“ gefunden.\nGeräte: {namen}"
        if len(treffer) > 1:
            return f"„{argument}“ passt auf mehrere Geräte: {', '.join(g.name for g in treffer)}"
        geraet = treffer[0]
        ok, grund = self.monitor.geraet_testen(geraet)
        if ok:
            return f"✅ {geraet.bezeichnung} ist erreichbar"
        return f"❌ {geraet.bezeichnung} ist nicht erreichbar: {grund}"

    def befehl_stumm(self, argument: str) -> str:
        try:
            minuten = int(argument) if argument else 60
        except ValueError:
            return "Bitte die Dauer in Minuten angeben, z. B. /stumm 30"
        if not 1 <= minuten <= 7 * 24 * 60:
            return "Die Dauer muss zwischen 1 Minute und 7 Tagen (10080 Minuten) liegen."
        bis = datetime.now() + timedelta(minutes=minuten)
        self.monitor.stumm_schalten(bis)
        log.info("Alarme per Telegram für %d Minute(n) stummgeschaltet", minuten)
        return (f"🔕 Alarme pausiert bis {zeit_text(bis)}.\n"
                "Meldungen aus dieser Zeit bekommst du danach gesammelt. "
                "Mit /laut schaltest du die Alarme früher wieder ein.")

    def befehl_laut(self, _: str) -> str:
        if self.monitor.laut_schalten():
            log.info("Alarme per Telegram wieder eingeschaltet")
            return "🔔 Alarme sind wieder eingeschaltet."
        return "🔔 Alarme waren nicht stummgeschaltet."
