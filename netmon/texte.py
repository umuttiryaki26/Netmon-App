"""Texte für Statusübersicht, Infobereich und Desktop-Benachrichtigungen.

Bewusst ohne Qt, damit sich die Formulierungen einfach testen lassen."""

from __future__ import annotations

import sys
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta

from . import kern as nm


def namen_aufzaehlen(namen: list[str], hoechstens: int = 3) -> str:
    """['A', 'B', 'C', 'D'] → 'A, B, C und 1 weiteres'"""
    if len(namen) <= hoechstens:
        return " und ".join([", ".join(namen[:-1]), namen[-1]]) if len(namen) > 1 else namen[0]
    rest = len(namen) - hoechstens
    return f"{', '.join(namen[:hoechstens])} und {rest} {'weiteres' if rest == 1 else 'weitere'}"


def geraete_anzahl(anzahl: int) -> str:
    return f"{anzahl} {'Gerät' if anzahl == 1 else 'Geräte'}"


def dauer_kurz(dauer: timedelta) -> str:
    """Höchstens zwei Einheiten: '3 Tg. 2 Std.', '1 Std. 12 Min.', '40 Sek.'"""
    return " ".join(nm.dauer_text(dauer).split(" ")[:4])


# --- Gesamtlage (Statusübersicht im Fenster, Symbol im Infobereich) ------------

@dataclass(frozen=True)
class Lage:
    zustand: str  # bestimmt die Farbe: ONLINE, GESTOERT, OFFLINE oder UNBEKANNT
    titel: str
    text: str


def lage_beschreiben(zeilen: list[tuple[nm.Geraet, nm.GeraetStatus]], schwelle: int,
                     jetzt: datetime | None = None) -> Lage:
    jetzt = jetzt or datetime.now()
    if not zeilen:
        return Lage(nm.UNBEKANNT, "Noch keine Geräte", "Füge die Geräte hinzu, die überwacht werden sollen.")
    anzahl = Counter(status.zustand for _, status in zeilen)
    offline = [(g, s) for g, s in zeilen if s.zustand == nm.OFFLINE]
    gestoert = [g.name for g, s in zeilen if s.zustand == nm.GESTOERT]

    if offline:
        if len(offline) == 1:
            geraet, status = offline[0]
            titel = f"{geraet.name} ist nicht erreichbar"
            seit = status.ausfall_seit or jetzt
            text = (f"{status.grund[:1].upper()}{status.grund[1:]} – seit {nm.zeit_text(seit, jetzt)} "
                    f"({dauer_kurz(jetzt - seit)})")
        else:
            titel = f"{len(offline)} Geräte sind nicht erreichbar"
            text = "Betroffen: " + namen_aufzaehlen([g.name for g, _ in offline])
        if gestoert:
            text += f" · Außerdem gestört: {namen_aufzaehlen(gestoert)}"
        return Lage(nm.OFFLINE, titel, text)
    if gestoert:
        verb = "antwortet" if len(gestoert) == 1 else "antworten"
        return Lage(nm.GESTOERT, "Störung wird beobachtet",
                    f"{namen_aufzaehlen(gestoert)} {verb} gerade nicht. Ein Alarm folgt erst, wenn "
                    f"{schwelle} reguläre Prüfungen in Folge fehlschlagen.")
    if anzahl[nm.UNBEKANNT] == len(zeilen):
        verb = "wird" if len(zeilen) == 1 else "werden"
        return Lage(nm.UNBEKANNT, "Erste Prüfung läuft …", f"{geraete_anzahl(len(zeilen))} {verb} geprüft.")
    text = f"{anzahl[nm.ONLINE]} von {len(zeilen)} {'Gerät' if len(zeilen) == 1 else 'Geräten'} erreichbar"
    if anzahl[nm.UNBEKANNT]:
        text += f" · {anzahl[nm.UNBEKANNT]} noch nicht geprüft"
    return Lage(nm.ONLINE, "Alles in Ordnung", text)


# --- Desktop-Benachrichtigungen ------------------------------------------------

def _zeile(meldung: nm.Meldung, mit_zeit: bool = False) -> str:
    if meldung.ist_ausfall:
        zeile = f"✗ {meldung.name}: {meldung.detail}"
    else:
        zeile = f"✓ {meldung.name} wieder erreichbar ({meldung.detail})"
    if mit_zeit and meldung.zeitpunkt:
        zeile = f"{meldung.zeitpunkt:%H:%M}  {zeile}"
    return zeile


def _zeilen(meldungen: list[nm.Meldung], mit_zeit: bool = False, hoechstens: int = 5) -> str:
    zeilen = [_zeile(m, mit_zeit) for m in meldungen[:hoechstens]]
    if len(meldungen) > hoechstens:
        rest = len(meldungen) - hoechstens
        zeilen.append(f"… und {rest} {'weitere Meldung' if rest == 1 else 'weitere Meldungen'}")
    return "\n".join(zeilen)


def benachrichtigung(meldungen: list[nm.Meldung]) -> tuple[str, str]:
    """(Titel, Text) für die Meldungen einer Prüfrunde."""
    if len(meldungen) == 1:
        meldung = meldungen[0]
        zustand = "nicht erreichbar" if meldung.ist_ausfall else "wieder erreichbar"
        return f"{meldung.name} ist {zustand}", meldung.detail
    ausfaelle = sum(m.ist_ausfall for m in meldungen)
    wieder = len(meldungen) - ausfaelle
    if ausfaelle and wieder:
        titel = f"{geraete_anzahl(ausfaelle)} ausgefallen, {wieder} wieder erreichbar"
    elif ausfaelle:
        titel = f"{geraete_anzahl(ausfaelle)} sind nicht erreichbar"
    else:
        titel = f"{geraete_anzahl(wieder)} sind wieder erreichbar"
    return titel, _zeilen(meldungen)


def nachtrag(meldungen: list[nm.Meldung]) -> tuple[str, str]:
    """(Titel, Text) für die Meldungen, die während einer Pause zurückgehalten wurden."""
    anzahl = f"{len(meldungen)} {'Meldung' if len(meldungen) == 1 else 'Meldungen'}"
    return f"Pause beendet – {anzahl} in der Zwischenzeit", _zeilen(meldungen, mit_zeit=True)


# --- Pause ---------------------------------------------------------------------

def uhrzeit_text(zeitpunkt: datetime, jetzt: datetime | None = None) -> str:
    """'14:30 Uhr', 'morgen, 8:00 Uhr' oder '07.12., 8:00 Uhr'"""
    jetzt = jetzt or datetime.now()
    uhr = f"{zeitpunkt.hour}:{zeitpunkt.minute:02d} Uhr"
    tage = (zeitpunkt.date() - jetzt.date()).days
    if tage == 0:
        return uhr
    if tage == 1:
        return f"morgen, {uhr}"
    return f"{zeitpunkt:%d.%m.}, {uhr}"


def naechster_morgen(jetzt: datetime | None = None, stunde: int = 8) -> datetime:
    """Der nächste Zeitpunkt um `stunde` Uhr (heute, falls es noch früher ist, sonst morgen)."""
    jetzt = jetzt or datetime.now()
    morgen = jetzt.replace(hour=stunde, minute=0, second=0, microsecond=0)
    return morgen if morgen > jetzt else morgen + timedelta(days=1)


def infobereich_ort() -> str:
    """Wo das Symbol der App zu finden ist – je nach Betriebssystem."""
    if sys.platform == "darwin":
        return "in der Menüleiste oben rechts"
    if sys.platform == "win32":
        return "im Infobereich der Taskleiste (ggf. hinter dem Pfeil ˄)"
    return "im Infobereich der Kontrollleiste"


# --- Einstellungen und Telegram -------------------------------------------------

def zeitspanne_text(sekunden: float) -> str:
    """45 → '45 Sekunden', 180 → '3 Minuten', 150 → '2,5 Minuten', 5400 → '1,5 Stunden'"""
    def zahl(wert: float) -> str:
        return f"{wert:g}" if wert == int(wert) else f"{wert:.1f}".replace(".", ",")

    if sekunden < 60:
        wert, einzahl, mehrzahl = round(sekunden), "Sekunde", "Sekunden"
    elif sekunden < 3600:
        wert, einzahl, mehrzahl = round(sekunden / 60, 1), "Minute", "Minuten"
    else:
        wert, einzahl, mehrzahl = round(sekunden / 3600, 1), "Stunde", "Stunden"
    return f"{zahl(wert)} {einzahl if wert == 1 else mehrzahl}"


def alarm_hinweis(intervall: float, fehlversuche: int) -> str:
    """Erklärt, wie schnell ein Ausfall gemeldet wird."""
    if fehlversuche == 1:
        return (f"Ein Ausfall wird spätestens nach etwa {zeitspanne_text(intervall)} gemeldet – "
                "schon bei der ersten fehlgeschlagenen Prüfung.")
    gesamt = f"Ein Ausfall wird spätestens nach etwa {zeitspanne_text(intervall * fehlversuche)} gemeldet. "
    if fehlversuche == 2:
        return gesamt + "Eine einzelne fehlgeschlagene Prüfung löst noch keinen Alarm aus."
    return gesamt + (f"Kürzere Aussetzer (bis zu {fehlversuche - 1} fehlgeschlagene Prüfungen in Folge) "
                     "lösen keinen Alarm aus.")


def telegram_fehler_text(fehler: nm.TelegramFehler) -> str:
    """Verständliche Erklärung eines Telegram-Fehlers (der Token ist darin nie enthalten)."""
    text = str(fehler)
    if fehler.http_status in (401, 404):  # 404: Token falsch aufgebaut
        return "Telegram kennt diesen Bot-Token nicht. Prüfe, ob er vollständig kopiert wurde."
    if fehler.http_status == 403:
        return "Der Bot darf in diesen Chat nicht schreiben – wurde er blockiert oder aus der Gruppe entfernt?"
    if fehler.http_status == 400 and "chat not found" in text.lower():
        return "Chat nicht gefunden. Aus diesem Chat muss dem Bot zuerst eine Nachricht geschickt werden."
    if fehler.http_status == 409:
        return ("Ein anderes Programm ruft gerade Nachrichten für diesen Bot ab – läuft z. B. das "
                "Terminal-Skript mit demselben Bot?")
    if fehler.http_status == 429:
        return "Zu viele Anfragen an Telegram – bitte einen Moment warten."
    if fehler.http_status is None:
        return f"Telegram ist nicht erreichbar ({text}). Besteht eine Internetverbindung?"
    return f"Telegram meldet einen Fehler: {text}"


def start_nachricht(anzahl_geraete: int) -> str:
    if anzahl_geraete == 0:
        return "▶️ Netmon wurde gestartet – es sind noch keine Geräte eingetragen."
    return f"▶️ Netmon wurde gestartet und überwacht {geraete_anzahl(anzahl_geraete)}."


STOPP_NACHRICHT = "⏹ Netmon wurde beendet – Ausfälle werden bis zum nächsten Start nicht gemeldet."
TEST_NACHRICHT = "✅ Testnachricht von Netmon – die Verbindung zu Telegram funktioniert!"
