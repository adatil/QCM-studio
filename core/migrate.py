# SPDX-License-Identifier: AGPL-3.0-or-later
"""Migration d'un ancien dossier (dépôt historique) vers l'espace de travail QCM Studio.

Usage (via le lanceur ou directement) ::

    qcm-studio --import <ancien_dossier> [--dry-run] [--merge]
    python -m core.migrate <ancien_dossier> [--dry-run] [--merge] [--target <espace>]

Garanties :

* **copie seule** : la source n'est jamais modifiée, déplacée ni supprimée ;
* ``--dry-run`` liste ce qui serait copié sans rien écrire ;
* une cible non vide est refusée sauf ``--merge`` ; même avec ``--merge``, un fichier déjà
  présent dans la cible n'est **jamais écrasé** (il est signalé comme conflit) ;
* exclusions : profil navigateur Éléa, cookies de session, ``.env``, ``logs/``,
  ``__pycache__``, ``.git/`` et liens symboliques ;
* ``data/``, ``scans/``, ``evaluations/`` et ``logs/`` de la cible sont passés en 0700 ;
* seules les clés connues (``paths``, ``ai``, ``integrations``) de l'ancien ``config.json``
  sont fusionnées dans ``~/.config/qcm-studio/config.json`` (jamais ``workspace``, jamais de
  secret).
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from core import config
from core.paths import resolve_paths

__all__ = [
    "MIGRATABLE_CONFIG_KEYS",
    "MigrationError",
    "MigrationPlan",
    "build_plan",
    "main",
    "run_migration",
]

# (source relative à l'ancien dossier, destination relative à l'espace de travail)
DIR_MAPPINGS: tuple[tuple[str, str], ...] = (
    ("src/questions", "banque"),
    ("data", "data"),
    ("evaluations", "evaluations"),
    ("scans", "scans"),
)
# Repli : ancien espace de travail déjà séparé (banque/ au lieu de src/questions/)
BANK_FALLBACK = "banque"
PRIVATE_DIRS: tuple[str, ...] = ("data", "scans", "evaluations", "logs")
WORKSPACE_DIRS: tuple[str, ...] = ("banque", "data", "evaluations", "exports", "scans", "logs")

EXCLUDED_DIR_NAMES = frozenset({"__pycache__", ".git", "logs"})
EXCLUDED_FILE_NAMES = frozenset({".env", "secrets.env", "elea_session_cookies.json", ".git"})
# Chemins relatifs à l'ancien dossier, exclus avec tout leur contenu
EXCLUDED_REL_DIRS = frozenset({"data/elea_chrome_profile"})

# Clés de l'ancien config.json reprises (sections connues uniquement ; ``logs_dir`` ignoré :
# les journaux ne sont pas migrés).
_SKIPPED_CONFIG_KEYS = frozenset({"paths.logs_dir"})
MIGRATABLE_CONFIG_KEYS = frozenset(
    key
    for key in config._flatten({s: config.DEFAULTS[s] for s in ("paths", "ai", "integrations")})
    if key not in _SKIPPED_CONFIG_KEYS
)
# Chemins éventuellement relatifs à l'ancien dossier : rendus absolus avant fusion
_PATH_KEYS = frozenset({"paths.courses_dir", "paths.official_bo_pdf", "paths.claude_cli", "paths.agy_cli"})

MAX_LISTED_FILES = 200


class MigrationError(ValueError):
    """Migration impossible (message affichable)."""


@dataclass
class MigrationPlan:
    source: Path
    target: Path
    copies: list[tuple[Path, Path]] = field(default_factory=list)
    conflicts: list[Path] = field(default_factory=list)
    skipped: list[Path] = field(default_factory=list)
    config_patch: dict[str, object] = field(default_factory=dict)
    config_warning: str = ""

    @property
    def bytes_total(self) -> int:
        total = 0
        for src, _dst in self.copies:
            try:
                total += src.stat().st_size
            except OSError:
                pass
        return total


# --------------------------------------------------------------------------- analyse


def _is_relative_to(path: Path, other: Path) -> bool:
    try:
        path.relative_to(other)
    except ValueError:
        return False
    return True


def _has_files(root: Path) -> bool:
    """Vrai si ``root`` contient au moins un fichier (les dossiers vides ne comptent pas)."""
    if not root.is_dir():
        return False
    for _dirpath, _dirnames, filenames in os.walk(root):
        if filenames:
            return True
    return False


def _bank_source(source: Path) -> str | None:
    for rel in ("src/questions", BANK_FALLBACK):
        if (source / rel).is_dir():
            return rel
    return None


def _mappings(source: Path) -> list[tuple[str, str]]:
    result: list[tuple[str, str]] = []
    for src_rel, dst_rel in DIR_MAPPINGS:
        if dst_rel == "banque":
            bank = _bank_source(source)
            if bank:
                result.append((bank, dst_rel))
        elif (source / src_rel).is_dir():
            result.append((src_rel, dst_rel))
    return result


def _iter_source_files(source: Path, src_rel: str, skipped: list[Path]) -> Iterator[Path]:
    root = source / src_rel
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        current = Path(dirpath)
        kept_dirs = []
        for name in sorted(dirnames):
            child = current / name
            rel = child.relative_to(source).as_posix()
            if name in EXCLUDED_DIR_NAMES or rel in EXCLUDED_REL_DIRS:
                skipped.append(child)
            elif child.is_symlink():
                skipped.append(child)
            else:
                kept_dirs.append(name)
        dirnames[:] = kept_dirs
        for name in sorted(filenames):
            path = current / name
            if name in EXCLUDED_FILE_NAMES or path.is_symlink() or not path.is_file():
                skipped.append(path)
                continue
            yield path


def _old_config_patch(source: Path) -> tuple[dict[str, object], str]:
    """Clés connues de ``<source>/config.json`` (aplaties) et avertissement éventuel."""
    old = source / "config.json"
    if not old.is_file():
        return {}, ""
    try:
        with open(old, encoding="utf-8") as fh:
            payload = json.load(fh)
    except (OSError, ValueError) as exc:
        return {}, f"ancien config.json illisible, ignoré ({exc})"
    if not isinstance(payload, dict):
        return {}, "ancien config.json ignoré (la racine n'est pas un objet JSON)"
    kept, _dropped = config._filter_keys(payload, MIGRATABLE_CONFIG_KEYS)
    patch: dict[str, object] = {}
    for key, value in kept.items():
        if not isinstance(value, (str, int, float, bool)):
            continue
        if key in _PATH_KEYS and isinstance(value, str) and value.strip():
            expanded = os.path.expandvars(os.path.expanduser(value.strip()))
            if not os.path.isabs(expanded):
                expanded = os.path.normpath(os.fspath(source / expanded))
            value = expanded
        if config._valid_user_value(key, value):
            patch[key] = value
    return patch, ""


def build_plan(source: str | os.PathLike[str], target: str | os.PathLike[str] | None = None,
               *, merge: bool = False) -> MigrationPlan:
    """Analyse la migration sans rien écrire (lève :class:`MigrationError` si impossible)."""
    src = Path(os.path.expanduser(os.fspath(source))).resolve()
    if not src.is_dir():
        raise MigrationError(f"Dossier source introuvable : {src}")
    studio = resolve_paths()
    dst = Path(os.path.expanduser(os.fspath(target))).resolve() if target is not None else studio.workspace

    if dst == src or _is_relative_to(dst, src) or _is_relative_to(src, dst):
        raise MigrationError(
            f"La cible ({dst}) et la source ({src}) se chevauchent : choisissez un autre espace de "
            "travail (--target ou QCM_STUDIO_HOME)."
        )
    if dst == studio.app:
        raise MigrationError(
            f"L'espace de travail actuel ({dst}) est le dépôt de l'application (mode historique) : "
            "indiquez une cible avec --target ou QCM_STUDIO_HOME."
        )

    mappings = _mappings(src)
    plan = MigrationPlan(source=src, target=dst)
    plan.config_patch, plan.config_warning = _old_config_patch(src)
    if not mappings and not plan.config_patch:
        raise MigrationError(
            f"{src} ne ressemble pas à un ancien dossier QCM Studio (ni src/questions/, data/, "
            "evaluations/, scans/ ni config.json)."
        )

    if not merge:
        busy = [name for name in WORKSPACE_DIRS if _has_files(dst / name)]
        if busy:
            raise MigrationError(
                f"La cible {dst} n'est pas vide ({', '.join(busy)}). Relancez avec --merge pour "
                "fusionner (les fichiers existants ne sont jamais écrasés)."
            )

    for src_rel, dst_rel in mappings:
        root = src / src_rel
        for path in _iter_source_files(src, src_rel, plan.skipped):
            dest = dst / dst_rel / path.relative_to(root)
            if dest.exists() or dest.is_symlink():
                plan.conflicts.append(dest)
            else:
                plan.copies.append((path, dest))
    return plan


# --------------------------------------------------------------------------- exécution


def _secure_dirs(target: Path) -> None:
    for name in WORKSPACE_DIRS:
        (target / name).mkdir(parents=True, exist_ok=True)
    for name in PRIVATE_DIRS:
        os.chmod(target / name, 0o700)


def apply_plan(plan: MigrationPlan) -> None:
    """Copie les fichiers (jamais d'écrasement), sécurise les dossiers, fusionne la config."""
    plan.target.mkdir(parents=True, exist_ok=True)
    _secure_dirs(plan.target)
    for src, dest in plan.copies:
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists() or dest.is_symlink():  # apparu entre l'analyse et la copie
            plan.conflicts.append(dest)
            continue
        shutil.copy2(src, dest, follow_symlinks=False)
    # Les sous-dossiers créés par la copie héritent de l'umask : on resserre les dossiers privés.
    for name in PRIVATE_DIRS:
        for dirpath, _dirnames, _filenames in os.walk(plan.target / name):
            os.chmod(dirpath, 0o700)
    if plan.config_patch:
        config.save_user_config(plan.config_patch, allowed_keys=MIGRATABLE_CONFIG_KEYS)


def _print_plan(plan: MigrationPlan, *, dry_run: bool, out=sys.stdout) -> None:
    verb = "serait copié" if dry_run else "copié"
    print(f"Source : {plan.source}", file=out)
    print(f"Cible  : {plan.target}", file=out)
    shown = plan.copies[:MAX_LISTED_FILES] if dry_run else []
    for src, dest in shown:
        print(f"  + {src.relative_to(plan.source)} -> {dest.relative_to(plan.target)}", file=out)
    if dry_run and len(plan.copies) > len(shown):
        print(f"  … et {len(plan.copies) - len(shown)} autre(s) fichier(s)", file=out)
    size_mb = plan.bytes_total / 1_000_000
    print(f"{len(plan.copies)} fichier(s) {verb}(s) ({size_mb:.1f} Mo).", file=out)
    if plan.conflicts:
        print(f"{len(plan.conflicts)} fichier(s) déjà présent(s) dans la cible, conservé(s) tel(s) quel(s) :", file=out)
        for dest in plan.conflicts[:20]:
            print(f"  = {dest.relative_to(plan.target)}", file=out)
    if plan.skipped:
        print(f"{len(plan.skipped)} élément(s) exclu(s) (profil Éléa, cookies, .env, logs, caches, liens).", file=out)
    if plan.config_warning:
        print(f"Configuration : {plan.config_warning}", file=out)
    if plan.config_patch:
        state = "seraient fusionnées" if dry_run else "fusionnées"
        print(
            f"Configuration : {len(plan.config_patch)} clé(s) {state} dans {config.user_config_file_path()} : "
            f"{', '.join(sorted(plan.config_patch))}",
            file=out,
        )


def run_migration(source, target=None, *, dry_run: bool = False, merge: bool = False, out=sys.stdout) -> MigrationPlan:
    plan = build_plan(source, target, merge=merge)
    if not dry_run:
        apply_plan(plan)
    _print_plan(plan, dry_run=dry_run, out=out)
    if dry_run:
        print("Simulation (--dry-run) : rien n'a été écrit.", file=out)
    else:
        print("Migration terminée : la source n'a pas été modifiée.", file=out)
        if plan.target != resolve_paths().workspace:
            print(
                f"Note : l'espace de travail actif est {resolve_paths().workspace} ; pour utiliser "
                f"{plan.target}, définissez QCM_STUDIO_HOME ou la clé « workspace » de "
                f"{config.user_config_file_path()}.",
                file=out,
            )
    return plan


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="qcm-studio --import",
        description="Copie un ancien dossier QCM Studio / AMC Studio vers l'espace de travail (sans rien supprimer).",
    )
    parser.add_argument("source", help="ancien dossier (ex. l'ancien dépôt contenant src/questions/ et data/)")
    parser.add_argument("--dry-run", action="store_true", help="liste ce qui serait copié sans rien écrire")
    parser.add_argument("--merge", action="store_true", help="accepte une cible non vide (sans jamais écraser)")
    parser.add_argument("--target", help="espace de travail cible (défaut : espace de travail actif)")
    args = parser.parse_args(argv)
    try:
        run_migration(args.source, args.target, dry_run=args.dry_run, merge=args.merge)
    except (MigrationError, ValueError, OSError) as exc:
        print(f"Migration impossible : {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
