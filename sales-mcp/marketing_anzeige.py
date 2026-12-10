"""Link auf die Werkbank-Seite eines Video-Auftrags in Marketing (Werkbank im Selbstlauf, 10.12.2026).

Eigenes kleines Modul OHNE `import server`: auftrag_meldung (in sales-mcp, dort laeuft server.py als `__main__`)
braucht den Link fuer die Meldung "Rohvideo fertig". Kaeme er aus video_uebergabe (das `server` importiert),
luede Python server.py ein zweites Mal als `server` (zweiter Pool, zweiter MCPServer). Wache:
tests/test_server_als_main.py. video_uebergabe reicht `werkbank_link` und `MARKETING_ANZEIGE_ENV` weiter.
"""
from __future__ import annotations

import os
import re
import urllib.parse

MARKETING_ANZEIGE_ENV = "MARKETING_ANZEIGE_URL"

_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def volle_id(kennung) -> bool:
    """Ist das eine volle Kennung (uuid, klein geschrieben)?"""
    return isinstance(kennung, str) and bool(_UUID.fullmatch(kennung))


def werkbank_link(aid) -> str | None:
    """Link auf die Werkbank-Seite dieses Auftrags in Marketing: `{MARKETING_ANZEIGE_URL}/oberflaeche/werkbank/{aid}`.
    None ohne gueltige http(s)-Adresse in der Env (ohne Abfrage und Anker) oder ohne volle Auftrags-id."""
    if not volle_id(aid):
        return None
    basis = os.environ.get(MARKETING_ANZEIGE_ENV, "").strip().rstrip("/")
    if not basis or any(z.isspace() for z in basis):
        return None
    teile = urllib.parse.urlsplit(basis)
    if teile.scheme.lower() not in ("http", "https") or not teile.netloc or teile.query or teile.fragment \
            or "?" in basis or "#" in basis:
        return None
    return f"{basis}/oberflaeche/werkbank/{aid}"
