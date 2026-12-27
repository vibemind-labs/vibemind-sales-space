"""Einen Benutzer mit einem VibeMind-Konto verknüpfen oder die Verknüpfung lösen — der Schritt des Betreibers.

Aufruf im Container, je Laden in dessen eigenem:

    docker exec sales-mcp python benutzer_verbinden.py <name> <kennung>
    docker exec sales-mcp python benutzer_verbinden.py --loesen <name>

<kennung> ist die Konto-Kennung des Zugangsdienstes (uuid). Kam die Person vor der Verknüpfung schon über die App,
hängt ihr Konto an einer automatisch angelegten Zeile. Die wird dann gelöst und abgeschaltet. An einer anderen
echten Zeile wird nichts umgehängt: erst dort lösen. Meldungen nennen nie die Kennung und keinen anderen Namen als
den eingegebenen. Vertragstests: tests/test_vibemind_benutzer.py.
"""
import sys
import uuid

import server
from vibemind_benutzer import KEIN_PASSWORT


def verbinden(name: str, konto: str) -> str:
    name = name.strip()
    try:
        kennung = uuid.UUID(konto.strip())
    except ValueError:
        return "FEHLER: Die Kennung ist keine gültige Konto-Kennung (uuid)."
    with server.pool.connection() as conn:          # eine Transaktion
        # Hält Schreiber an, Leser nicht: zwischen Prüfen und Ändern legt so keine Anfrage der App eine Zeile an.
        conn.execute("lock table benutzer in share row exclusive mode")
        ziel = conn.execute("select aktiv, zugang_konto from benutzer where name = %s", (name,)).fetchone()
        if ziel is None:
            return "FEHLER: Diesen Benutzer gibt es nicht."
        if ziel["zugang_konto"] not in (None, kennung):
            return f"FEHLER: Benutzer '{name}' ist schon mit einem anderen Konto verknüpft. Erst lösen: --loesen."
        if ziel["zugang_konto"] is None:
            bisher = conn.execute("select name, passwort_hash from benutzer where zugang_konto = %s",
                                  (kennung,)).fetchone()
            if bisher and bisher["passwort_hash"] != KEIN_PASSWORT:
                return "FEHLER: Die Kennung hängt an einem anderen Benutzer. Erst dort lösen: --loesen."
            if bisher:
                conn.execute("update benutzer set zugang_konto = null, aktiv = false where name = %s",
                             (bisher["name"],))
            conn.execute("update benutzer set zugang_konto = %s where name = %s", (kennung, name))
    zusatz = "" if ziel["aktiv"] else " Er ist abgeschaltet, so kommt die Person nicht hinein."
    return f"OK: Benutzer '{name}' ist mit dem Konto verknüpft.{zusatz}"


def loesen(name: str) -> str:
    name = name.strip()
    geloest = server._q("update benutzer set zugang_konto = null where name = %s and zugang_konto is not null "
                        "returning name", (name,))
    if not geloest:
        return "FEHLER: Diesen Benutzer gibt es nicht, oder er ist mit keinem Konto verknüpft."
    return f"OK: Benutzer '{name}' ist mit keinem Konto mehr verknüpft."


def main() -> int:
    argumente = sys.argv[1:]
    if len(argumente) != 2:
        print("Aufruf: benutzer_verbinden.py <name> <kennung>  oder  benutzer_verbinden.py --loesen <name>")
        return 2
    meldung = loesen(argumente[1]) if argumente[0] == "--loesen" else verbinden(*argumente)
    print(meldung)
    return 0 if meldung.startswith("OK") else 1


if __name__ == "__main__":
    sys.exit(main())
