#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Ajoute l'en-tête SPDX AGPL-3.0-or-later aux fichiers Python de l'application.

Cibles : fichiers suivis par Git sous ``core/``, ``web/``, ``scripts/``, ``tools/`` et ``utils/``.
La ligne SPDX est insérée après un éventuel shebang et une éventuelle déclaration d'encodage
(PEP 263) ; les fichiers qui en possèdent déjà une sont ignorés.

Usage :
  tools/add_spdx_headers.py            # liste les fichiers sans en-tête (lecture seule)
  tools/add_spdx_headers.py --apply    # ajoute l'en-tête
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

SPDX_LINE = "# SPDX-License-Identifier: AGPL-3.0-or-later\n"
TARGET_DIRS = {"core", "web", "scripts", "tools", "utils"}
_CODING_RE = re.compile(r"^[ \t\f]*#.*?coding[:=][ \t]*[-\w.]+")


def tracked_python_files(repo: Path) -> list[str]:
    out = subprocess.run(
        ["git", "ls-files", "*.py"], cwd=repo, capture_output=True, text=True, check=True
    ).stdout.split()
    return [f for f in out if f.split("/")[0] in TARGET_DIRS]


def add_header(text: str) -> str:
    """Retourne ``text`` avec la ligne SPDX insérée (idempotent)."""
    if "SPDX-License-Identifier" in text:
        return text
    lines = text.splitlines(keepends=True)
    idx = 0
    if lines and lines[0].startswith("#!"):
        idx = 1
    if len(lines) > idx and _CODING_RE.match(lines[idx]):
        idx += 1
    lines.insert(idx, SPDX_LINE)
    return "".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apply", action="store_true", help="Écrire les en-têtes manquants.")
    args = parser.parse_args(argv)

    repo = Path(__file__).resolve().parent.parent
    missing = []
    for rel in tracked_python_files(repo):
        path = repo / rel
        text = path.read_text(encoding="utf-8")
        new = add_header(text)
        if new != text:
            missing.append(rel)
            if args.apply:
                path.write_text(new, encoding="utf-8", newline="")
    verb = "complétés" if args.apply else "sans en-tête SPDX"
    print(f"{len(missing)} fichier(s) {verb}.")
    for rel in missing:
        print(f"  {rel}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
