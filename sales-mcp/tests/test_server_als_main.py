"""sales-mcp laeuft als `python server.py`: dort heisst server.py `__main__`. Importiert ein Modul, das server.py
laedt, seinerseits `server`, laedt Python server.py ein zweites Mal unter dem Namen `server` - mit zweitem
ConnectionPool, zweitem MCPServer und getrenntem Zustand. Die Tests sehen das nicht (dort ist server.py immer
`server`). Darum prueft dieser Test in einem frischen Prozess, dass kein Modul, das server.py importiert, `server`
nachlaedt (gefunden 10.12.2026: auftrag_meldung -> video_uebergabe -> server).
"""
import ast
import os
import subprocess
import sys
from pathlib import Path

import pytest

WURZEL = Path(__file__).resolve().parents[1]


def _modulebene(knoten):
    """Alle Knoten ausserhalb von Funktionen und Klassen (auch in try/if auf Modulebene)."""
    for kind in ast.iter_child_nodes(knoten):
        if isinstance(kind, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        yield kind
        yield from _modulebene(kind)


def _lokale_importe_von_server() -> list[str]:
    """Die lokalen Module, die server.py beim Start laedt. Spaete Importe in Funktionen (kalender_abgleich,
    kurs_handbuch, ...) zaehlen hier nicht: die laden `server` bewusst erst beim Aufruf (bekannt, eigener Punkt)."""
    lokal = {p.stem for p in WURZEL.glob("*.py")}
    namen = set()
    for knoten in _modulebene(ast.parse((WURZEL / "server.py").read_text(encoding="utf-8"))):
        if isinstance(knoten, ast.Import):
            namen.update(a.name.split(".")[0] for a in knoten.names)
        elif isinstance(knoten, ast.ImportFrom) and knoten.module and knoten.level == 0:
            namen.add(knoten.module.split(".")[0])
    return sorted(n for n in namen if n in lokal and n != "server")


def _laedt_server(modul: str) -> str:
    r = subprocess.run([sys.executable, "-c", f"import sys, {modul}; print('server' in sys.modules)"],
                       cwd=WURZEL, capture_output=True, text=True, timeout=120, env=dict(os.environ))
    assert r.returncode == 0, f"{modul}: {r.stderr[-500:]}"
    return r.stdout.strip()


def test_auftrag_meldung_laedt_server_nicht():
    assert "auftrag_meldung" in _lokale_importe_von_server()
    assert _laedt_server("auftrag_meldung") == "False"


def test_marketing_anzeige_laedt_server_nicht():
    assert _laedt_server("marketing_anzeige") == "False"


@pytest.mark.parametrize("modul", _lokale_importe_von_server())
def test_kein_modul_von_server_laedt_server(modul):
    assert _laedt_server(modul) == "False"
