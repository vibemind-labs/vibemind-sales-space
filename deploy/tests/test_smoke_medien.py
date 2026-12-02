"""deploy/smoke.sh Abschnitt 12b ("Medienordner sind je Laden verschieden").

Befund 02.12.2026 (VM): seit Post-Assistent 3c laeuft `sales-post-mcp`; der
Abschnitt nahm jeden `*-mcp`-Container und schrieb auch fuer Container OHNE
Medienordner eine leere Quelle "[]". Zusammen mit `event-mcp` stand "[]"
zweimal da -> ROT "geteilt: []", obwohl kein Ordner geteilt war.

Der Test schneidet den ECHTEN Abschnitt aus smoke.sh heraus und faehrt ihn
gegen eine Attrappe der Docker-CLI (bash noetig, kein Docker, kein Netz).

Laeuft mit pytest oder ohne:  python3 deploy/tests/test_smoke_medien.py
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SMOKE = ROOT / "deploy" / "smoke.sh"
ANFANG = 'echo "== Medienordner sind je Laden verschieden =="'
ENDE = "# 13)"

# Zustand: je laufendem Container "name|quelle /media|quelle /media-erzeugt"
# (leer = kein solcher Mount).
FAKE_DOCKER = r"""#!/usr/bin/env bash
case "${1:-}" in
  ps) cut -d'|' -f1 "$FAKE_DOCKER_STATE" ;;
  inspect)
    zeile="$(grep "^$2|" "$FAKE_DOCKER_STATE")" || exit 1
    case "$*" in
      *'Destination "/media-erzeugt"'*) printf '%s\n' "$(echo "$zeile" | cut -d'|' -f3)" ;;
      *'Destination "/media"'*) printf '%s\n' "$(echo "$zeile" | cut -d'|' -f2)" ;;
      *) echo "attrappe: unbekannte Vorlage" >&2; exit 98 ;;
    esac ;;
  *) echo "attrappe: unbekannt $1" >&2; exit 97 ;;
esac
"""


def abschnitt() -> str:
    text = SMOKE.read_text(encoding="utf-8").replace("\r\n", "\n")
    a = text.index(ANFANG)
    return text[a:text.index(ENDE, a)]


def fahren(container: list[str]) -> str:
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        (d / "bin").mkdir()
        docker = d / "bin" / "docker"
        docker.write_text(FAKE_DOCKER, encoding="utf-8", newline="\n")
        docker.chmod(0o755)
        zustand = d / "zustand"
        zustand.write_text("".join(z + "\n" for z in container), encoding="utf-8")
        skript = d / "abschnitt.sh"
        skript.write_text(
            "set -uo pipefail\nMODUS=voll\n"
            'gut() { echo "GUT $1"; }\nfehl() { echo "ROT $1: $2"; }\n'
            'melde() { echo "MELDE $1: $2"; }\n' + abschnitt(),
            encoding="utf-8", newline="\n")
        env = {**os.environ, "PATH": f"{d / 'bin'}{os.pathsep}{os.environ['PATH']}",
               "FAKE_DOCKER_STATE": str(zustand)}
        r = subprocess.run(["bash", str(skript)], capture_output=True, text=True, env=env)
        assert r.returncode == 0, r.stderr
        return r.stdout


@unittest.skipUnless(shutil.which("bash"), "bash fehlt")
class MedienJeLaden(unittest.TestCase):
    LADEN = ["sales-mcp|/srv/sales/media|/srv/sales/erzeugt",
             "ivan-mcp|/srv/ivan/media|/srv/ivan/erzeugt"]

    def test_container_ohne_medienordner_zaehlen_nicht(self):
        """Der VM-Befund: event-mcp und sales-post-mcp ohne Mount."""
        aus = fahren(self.LADEN + ["event-mcp||", "sales-post-mcp||"])
        self.assertIn("GUT medien je laden", aus)
        self.assertNotIn("ROT", aus)
        self.assertNotIn("[]", aus)

    def test_geteilter_ordner_bleibt_rot(self):
        aus = fahren(self.LADEN + ["lena-mcp|/srv/sales/media|/srv/lena/erzeugt",
                                   "event-mcp||"])
        self.assertIn("ROT medien je laden: geteilt: [/srv/sales/media]", aus)

    def test_ohne_mcp_container_gut(self):
        self.assertIn("GUT medien je laden", fahren([]))

    def test_nur_mcp_container_werden_betrachtet(self):
        aus = fahren(self.LADEN + ["sales-ui|/srv/sales/media|/srv/sales/erzeugt"])
        self.assertIn("GUT medien je laden", aus)


if __name__ == "__main__":
    unittest.main(verbosity=1)
