#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Range les automatismes comme **domaine des mathématiques** (et non comme matière).

Déplacements effectués dans la banque (``--banque``, défaut : banque active)::

    <banque>/<niveau>/automatismes/**   →  <banque>/<niveau>/maths/automatismes/**
    <banque>/automatismes/**            →  <banque>/maths/automatismes/**     (rangement par matière)

et, avec ``--data`` (défaut : ``<espace de travail>/data``), la matière des classes
``data/classes_meta.json`` passe de ``automatismes`` à ``maths``.

Les identifiants de questions (``qid``) et les noms de thèmes sont inchangés : l'historique
« Déjà posée », les évaluations passées et les statistiques restent valides. Les ``meta.json`` des
évaluations déjà générées ne sont pas modifiés (l'application accepte l'ancien nom comme alias).

Par défaut le script **simule** (aucune écriture) ; ``--apply`` effectue les déplacements. Il
s'arrête sans rien modifier si un fichier cible existe déjà.

Usage ::

    python tools/migrate_automatismes_domain.py                 # simulation
    python tools/migrate_automatismes_domain.py --apply         # migration
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.bank_levels import AUTOMATISMES_DOMAIN, MATHS_SUBJECT, canon_subject, is_subject_root  # noqa: E402


def _legacy_dirs(bank: Path) -> list[tuple[Path, Path]]:
    """``[(ancien dossier, nouveau dossier)]`` à migrer."""
    pairs = []
    if not bank.is_dir():
        return pairs
    top_legacy = bank / AUTOMATISMES_DOMAIN
    if top_legacy.is_dir():
        pairs.append((top_legacy, bank / MATHS_SUBJECT / AUTOMATISMES_DOMAIN))
    for level_dir in sorted(p for p in bank.iterdir() if p.is_dir() and not p.name.startswith(".")):
        if level_dir == top_legacy or level_dir.name == MATHS_SUBJECT:
            continue
        legacy = level_dir / AUTOMATISMES_DOMAIN
        if legacy.is_dir() and not is_subject_root(level_dir):  # dossier de niveau uniquement
            pairs.append((legacy, level_dir / MATHS_SUBJECT / AUTOMATISMES_DOMAIN))
    return pairs


def plan_moves(bank: Path) -> tuple[list[tuple[Path, Path]], list[str], list[str]]:
    """``(déplacements fichier → fichier, conflits, avertissements)``."""
    moves, conflicts, warnings = [], [], []
    for old_dir, new_dir in _legacy_dirs(bank):
        maths_dir = new_dir.parent
        for src in sorted(p for p in old_dir.rglob("*") if p.is_file()):
            dst = new_dir / src.relative_to(old_dir)
            if dst.exists():
                conflicts.append(f"{dst.relative_to(bank)} existe déjà")
                continue
            moves.append((src, dst))
            homonym = maths_dir / src.name
            if src.suffix == ".tex" and src.parent == old_dir and homonym.is_file():
                warnings.append(
                    f"thème « {src.stem} » présent aussi dans {homonym.relative_to(bank)} : "
                    "les deux fichiers alimenteront le même thème"
                )
    return moves, conflicts, warnings


def _remove_empty_dirs(path: Path) -> None:
    for sub in sorted((p for p in path.rglob("*") if p.is_dir()), key=lambda p: len(p.parts), reverse=True):
        if not any(sub.iterdir()):
            sub.rmdir()
    if path.is_dir() and not any(path.iterdir()):
        path.rmdir()


def migrate_classes_meta(data_dir: Path, apply: bool) -> list[str]:
    """Classes dont la matière vaut ``automatismes`` → ``maths`` (``classes_meta.json``)."""
    meta_path = data_dir / "classes_meta.json"
    if not meta_path.is_file():
        return []
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    changed = []
    for name, info in meta.items():
        if isinstance(info, dict) and str(info.get("subject") or "").strip().casefold() == AUTOMATISMES_DOMAIN:
            info["subject"] = canon_subject(info["subject"])
            changed.append(name)
    if changed and apply:
        tmp = meta_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=4) + "\n", encoding="utf-8")
        os.replace(tmp, meta_path)
    return changed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    parser.add_argument("--banque", type=Path, help="Racine de la banque (défaut : banque active).")
    parser.add_argument("--data", type=Path, help="Dossier data/ des classes (défaut : espace de travail).")
    parser.add_argument("--apply", action="store_true", help="Effectue la migration (sinon : simulation).")
    args = parser.parse_args(argv)

    from core.paths import bank_root, resolve_paths

    bank = (args.banque or bank_root()).resolve()
    data_dir = args.data or resolve_paths().data
    mode = "MIGRATION" if args.apply else "SIMULATION (ajoutez --apply pour migrer)"
    print(f"[{mode}] banque : {bank}")

    moves, conflicts, warnings = plan_moves(bank)
    if conflicts:
        print("Conflits — rien n'a été modifié :")
        for msg in conflicts:
            print(f"  ✗ {msg}")
        return 1
    for src, dst in moves:
        print(f"  {src.relative_to(bank)}  →  {dst.relative_to(bank)}")
    for msg in warnings:
        print(f"  ⚠ {msg}")
    if not moves:
        print("  Aucun dossier « automatismes » à migrer.")

    if args.apply:
        for src, dst in moves:
            dst.parent.mkdir(parents=True, exist_ok=True)
            os.replace(src, dst)
        for old_dir, _new in _legacy_dirs(bank):
            _remove_empty_dirs(old_dir)

    classes = migrate_classes_meta(Path(data_dir), args.apply)
    for name in classes:
        print(f"  classe {name} : matière automatismes → {MATHS_SUBJECT}")
    print(f"[OK] {len(moves)} fichier(s), {len(classes)} classe(s){'' if args.apply else ' (simulation)'}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
