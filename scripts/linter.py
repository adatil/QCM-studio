#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Linter de la banque de questions.

Usage :
  scripts/linter.py                              # banque active (espace de travail, ex. ~/QCM-Studio/banque)
  scripts/linter.py --banque demo/banque         # une banque explicite (ex. la banque de démo)
  scripts/linter.py --level 2nde --subject snt   # un niveau / une matière
  scripts/linter.py ~/QCM-Studio/banque/1ere/nsi/nsi-listes.tex   # un fichier ou dossier

Contrôles notables : IDs uniques, Règle 5 (\\element == nom de fichier), Règle 8 (1ère NSI) et
format du tag multi-niveaux « % niveaux: 2nde, 1ere, Terminale » (en-tête de fichier ou question,
niveaux séparés par des virgules, sans doublon ; niveau inconnu de la banque = avertissement).
"""
import argparse
import os
import sys

# Ajouter le répertoire de base au chemin Python
base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if base_dir not in sys.path:
    sys.path.insert(0, base_dir)

from utils.linter import resolve_lint_target, run_linter


def main(argv=None):
    parser = argparse.ArgumentParser(description="Linter de la banque de questions AMC-QCM.")
    parser.add_argument("path", nargs="?", help="Fichier .tex ou dossier à analyser (optionnel).")
    parser.add_argument("--level", help="Niveau (ex: 2nde, 1ere).")
    parser.add_argument("--subject", help="Matière (ex: snt, nsi) ; nécessite --level.")
    parser.add_argument(
        "--banque",
        help="Racine de la banque de questions (défaut : banque active de l'espace de travail).",
    )
    args = parser.parse_args(argv)

    if args.banque:
        q_dir = os.path.abspath(args.banque)
    else:
        from core.paths import bank_root

        q_dir = os.fspath(bank_root())
    try:
        target = resolve_lint_target(q_dir, path=args.path, level=args.level, subject=args.subject)
    except ValueError as e:
        parser.error(str(e))
    return run_linter(target, bank_root=q_dir)


if __name__ == "__main__":
    sys.exit(main())
