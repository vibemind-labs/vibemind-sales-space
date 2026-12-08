"""Die Abrechnung erreicht nur ein Mensch ueber die Oberflaeche (Pipeline Teil D, Aufgabe 10).

Einen Vertrag traegt kein Agent ein (Global Constraints: ein Agent unterschreibt keinen Vertrag).
Darum: kein Werkzeug des MCP-Servers fuehrt zur Abrechnung, nur `ui_angebote` ruft ihren Client,
nur der Dienst sales-ui bekommt Adresse und Schluessel, und das Gateway kennt den Weg nicht.
"""
import json
import os
from pathlib import Path

import yaml

os.environ["SALES_DB_SCHEMA"] = "sales_test"
import server  # noqa: E402

SALES_MCP = Path(__file__).resolve().parents[1]
WURZEL = SALES_MCP.parent


def test_kein_werkzeug_fuer_die_abrechnung():
    assert server.WERKZEUGE
    for werkzeug in server.WERKZEUGE:
        assert werkzeug.__module__ not in {"abrechnung_client", "ui_angebote"}, werkzeug.__name__
        assert "vertrag_unterschr" not in werkzeug.__name__
        assert "gewonnen_buchen" not in werkzeug.__name__


def test_nur_ui_angebote_ruft_den_client():
    treffer = sorted(name for name in os.listdir(SALES_MCP)
                     if name.endswith(".py")
                     and "abrechnung_client" in (SALES_MCP / name).read_text(encoding="utf-8"))
    # Der Client selbst darf sich nennen (muss aber nicht).
    assert [n for n in treffer if n != "abrechnung_client.py"] == ["ui_angebote.py"]


def _eintraege(wert) -> list[str]:
    if isinstance(wert, dict):
        return [f"{k}={v}" for k, v in wert.items()]
    return [str(x) if not isinstance(x, dict) else json.dumps(x) for x in (wert or [])]


def test_nur_sales_ui_kennt_die_abrechnung():
    compose = yaml.safe_load((WURZEL / "docker-compose.yml").read_text(encoding="utf-8"))
    mit = sorted(name for name, dienst in compose["services"].items()
                 if any("ABRECHNUNG_" in e for e in _eintraege((dienst or {}).get("environment"))
                        + _eintraege((dienst or {}).get("volumes"))))
    assert mit == ["sales-ui"]
    ui_dienst = compose["services"]["sales-ui"]
    umgebung = _eintraege(ui_dienst["environment"])
    assert "ABRECHNUNG_URL=${ABRECHNUNG_URL:-}" in umgebung
    assert "ABRECHNUNG_SCHLUESSEL_DATEI=/run/secrets/abrechnung-schluessel" in umgebung
    assert ("${ABRECHNUNG_SCHLUESSEL_HOST:-/dev/null}:/run/secrets/abrechnung-schluessel:ro"
            in _eintraege(ui_dienst["volumes"]))
    # Kein env_file: der Schluessel kommt nur als Datei, nie als Variable.
    assert "env_file" not in ui_dienst


def test_env_beispiel_nennt_die_abrechnung_ohne_werte():
    text = (WURZEL / ".env.example").read_text(encoding="utf-8")
    assert "# ABRECHNUNG_URL=https://<tailnet-name>:8176" in text
    for zeile in text.splitlines():
        if zeile.startswith("ABRECHNUNG_"):
            name, _, wert = zeile.partition("=")
            assert wert == "", name


def test_gateway_kennt_die_abrechnung_nicht():
    text = (WURZEL / "config" / "openclaw.json").read_text(encoding="utf-8")
    assert "/v1/sales" not in text
    assert "8176" not in text
