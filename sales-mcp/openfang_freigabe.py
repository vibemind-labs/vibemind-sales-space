"""Unterschriebene Entscheidungen fuer die OpenFang-Freigabe (nur ein Mensch entscheidet).

OpenFang laesst mit `[human_approval] required` nur noch Entscheidungen zu, die mit
einem Ed25519-Schluessel unterschrieben sind, dessen oeffentlicher Teil dort
hinterlegt ist. Der private Teil liegt NUR hier (sales-ui), nie auf dem PC und nie
bei einem Agenten. Unterschrieben wird erst nach einem Klick eines angemeldeten
Menschen (Sitzung, CSRF, Rolle) auf /freigaben.

Die Unterschrift deckt die exakten UTF-8-Bytes des Entscheidungstextes. Der Text
reist als Zeichenkette (jsonb aendert Zeichenketten nicht), der Abholer reicht
ihn Byte fuer Byte an OpenFang weiter.

Einrichtung (Betreiber, nicht im Code): zwei Umgebungsvariablen, nur die Namen
stehen hier. Die Datei enthaelt den 32-Byte-Seed als 64 Hex-Zeichen.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
from datetime import datetime, timedelta, timezone

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

LOG = logging.getLogger("sales-ui")

ENV_SCHLUESSEL_DATEI = "OPENFANG_FREIGABE_SCHLUESSEL_DATEI"
ENV_SCHLUESSEL_ID = "OPENFANG_FREIGABE_SCHLUESSEL_ID"
# Wie lange eine Unterschrift gilt. OpenFang laesst hoechstens max_age_secs (600) zu.
GUELTIG_SEKUNDEN = 300
WEGE = ("werkzeug", "plan")
ERGEBNISSE = ("zustimmen", "ablehnen")
_SCHLUESSEL_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
_HEX64 = re.compile(r"^[0-9a-fA-F]{64}$")


class NichtEingerichtet(Exception):
    """Kein (lesbarer) Unterschrift-Schluessel. Der Text nennt nie den Inhalt."""


class BindungFehlt(ValueError):
    """Dem Eintrag fehlen Angaben, an die die Entscheidung gebunden wird."""


def summary_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def entscheider_kennung(name: str) -> str:
    """Undurchsichtige Kennung des Menschen: OpenFang (oeffentlich) sieht nie einen Namen."""
    return "u-" + hashlib.sha256(str(name or "").encode("utf-8")).hexdigest()[:16]


def _schluessel_id() -> str:
    sid = os.environ.get(ENV_SCHLUESSEL_ID, "").strip()
    if not _SCHLUESSEL_ID_RE.match(sid):
        raise NichtEingerichtet("Schluessel-ID fehlt oder ist ungueltig.")
    return sid


def _privat() -> Ed25519PrivateKey:
    pfad = os.environ.get(ENV_SCHLUESSEL_DATEI, "").strip()
    if not pfad:
        raise NichtEingerichtet("Schluesseldatei nicht eingerichtet.")
    try:
        with open(pfad, encoding="utf-8") as f:
            seed = f.read().strip()
    except OSError as e:
        raise NichtEingerichtet(f"Schluesseldatei nicht lesbar ({type(e).__name__}).") from None
    if not _HEX64.match(seed):
        raise NichtEingerichtet("Schluesseldatei hat nicht das Format 64 Hex-Zeichen.")
    return Ed25519PrivateKey.from_private_bytes(bytes.fromhex(seed))


def eingerichtet() -> bool:
    try:
        _schluessel_id()
        _privat()
    except NichtEingerichtet:
        return False
    return True


def _zeit(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def bindung(details: dict) -> tuple[str, str, dict]:
    """(weg, ref, bindung) aus den Details eines Agenten-Schritts; BindungFehlt sonst."""
    weg, ref = details.get("weg"), details.get("ref")
    agent = details.get("agent_id")
    if weg not in WEGE or not isinstance(ref, str) or not ref or not isinstance(agent, str) or not agent:
        raise BindungFehlt("weg, ref oder agent_id fehlt.")
    if weg == "werkzeug":
        tool, sha = details.get("tool_name"), details.get("summary_sha256")
        if not isinstance(tool, str) or not tool or not isinstance(sha, str) or not re.match(r"^[0-9a-f]{64}$", sha):
            raise BindungFehlt("tool_name oder summary_sha256 fehlt.")
        return weg, ref, {"agent_id": agent, "tool_name": tool, "summary_sha256": sha}
    plan_id, rev, space = details.get("plan_id"), details.get("plan_revision"), details.get("space_id")
    kosten = details.get("max_plan_cost_microusd")
    ganz = lambda w: isinstance(w, int) and not isinstance(w, bool) and w >= 0  # noqa: E731
    if not (isinstance(plan_id, str) and plan_id and ganz(rev) and isinstance(space, str) and space
            and ganz(kosten)):
        raise BindungFehlt("Plan-Angaben fehlen.")
    return weg, ref, {"agent_id": agent, "plan_id": plan_id, "plan_revision": rev,
                      "space_id": space, "max_plan_cost_microusd": kosten}


def entscheidung_text(weg: str, ref: str, ergebnis: str, bindung_: dict, entscheider: str,
                      kennung: str, jetzt: datetime | None = None, nonce: str | None = None) -> str:
    """Der Text, den OpenFang prueft (sortierte Schluessel, ohne Leerraum)."""
    if weg not in WEGE or ergebnis not in ERGEBNISSE:
        raise ValueError("Unbekannter Weg oder unbekanntes Ergebnis.")
    jetzt = jetzt or datetime.now(timezone.utc)
    inhalt = {
        "v": 1, "weg": weg, "ref": ref, "ergebnis": ergebnis, "bindung": bindung_,
        "ausgestellt": _zeit(jetzt), "gueltig_bis": _zeit(jetzt + timedelta(seconds=GUELTIG_SEKUNDEN)),
        "nonce": nonce or secrets.token_hex(16), "entscheider": entscheider, "sales_kennung": kennung,
    }
    return json.dumps(inhalt, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def unterschreiben(text: str) -> dict:
    """{entscheidung, schluessel_id, signatur} - der Rumpf fuer POST /api/approvals/decide."""
    sid = _schluessel_id()
    signatur = _privat().sign(text.encode("utf-8")).hex()
    return {"entscheidung": text, "schluessel_id": sid, "signatur": signatur}


def entscheiden(details: dict, ergebnis: str, von: str, kennung: str) -> dict:
    """Unterschriebene Entscheidung fuer einen Agenten-Schritt (Nutzlast des Auftrags)."""
    weg, ref, b = bindung(details)
    text = entscheidung_text(weg, ref, ergebnis, b, entscheider_kennung(von), kennung)
    nutzlast = unterschreiben(text)
    LOG.info("openfang-freigabe weg=%s ergebnis=%s kennung=%s", weg, ergebnis, kennung)
    return nutzlast
