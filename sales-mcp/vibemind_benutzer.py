"""Welcher Benutzer von Sales zu einer Person aus der VibeMind-App gehört.

Die Spalte `benutzer.zugang_konto` (db/zugang-konto.sql) trägt die Konto-Kennung des Zugangsdienstes. Hat keine Zeile
die Kennung, legt `benutzer_fuer` eine an. Eine vorhandene Zeile übernimmt es nie, auch nicht bei gleichem Namen: das
Zuordnen ist Sache des Betreibers (`benutzer_verbinden.py`). Datenbankfehler gehen unverändert an den Aufrufer.
"""
import uuid

import server
from vibemind_anmeldung import Person

# Kein scrypt-Eintrag, darum passt nie ein Passwort (ui._passwort_pruefen). Zugleich die Marke der Zeilen, die
# benutzer_fuer angelegt hat.
KEIN_PASSWORT = "kein-passwort"


class KeinBenutzer(Exception):
    """Zu dieser Person gehört hier kein aktiver Benutzer. Titel und Text sind für die Hinweis-Seite."""
    titel = "Benutzer nicht zugeordnet"
    text = "Zu deiner Anmeldung passt hier kein Benutzer. Das ordnet der Betreiber zu."


def rolle_fuer(person: Person, zeilen_rolle: str) -> str:
    """Die Rolle für diese eine Anfrage. Wer freigeben darf, sagt nur der Zugangsdienst, nie die Zeile."""
    if person.admin or person.betreiber:
        return "freigeben"
    return "kalender" if zeilen_rolle == "kalender" else "lesen"


def _zeile_lesen(konto: uuid.UUID) -> dict | None:
    zeilen = server._q("select name, rolle, aktiv from benutzer where zugang_konto = %s", (konto,))
    return zeilen[0] if zeilen else None


def _neuer_name(mail: str, konto: uuid.UUID) -> str:
    """Die Mail, außer sie fehlt oder enthält ein Zeichen, das die Tabelle in Namen verbietet."""
    if not mail or "|" in mail or ":" in mail:
        return f"vibemind-{str(konto)[:8]}"
    return mail


def benutzer_fuer(person: Person) -> dict:
    """{"name", "rolle"} zu dieser Person; legt ihre Zeile bei Bedarf an. Sonst KeinBenutzer."""
    try:
        konto = uuid.UUID(person.konto)
    except ValueError:
        raise KeinBenutzer from None
    zeile = _zeile_lesen(konto)
    if zeile is None:
        # Nichts passiert, wenn der Name vergeben ist oder eine zweite Anfrage schneller war. Welches von beiden,
        # zeigt das Lesen danach.
        server._q("insert into benutzer (name, rolle, passwort_hash, zugang_konto) values (%s, 'lesen', %s, %s) "
                  "on conflict do nothing", (_neuer_name(person.mail, konto), KEIN_PASSWORT, konto))
        zeile = _zeile_lesen(konto)
    if zeile is None or not zeile["aktiv"]:
        raise KeinBenutzer
    return {"name": zeile["name"], "rolle": rolle_fuer(person, zeile["rolle"])}
