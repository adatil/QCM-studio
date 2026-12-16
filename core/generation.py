# SPDX-License-Identifier: AGPL-3.0-or-later
"""Génération complète d'une évaluation AMC, indépendante de l'interface (Web, CLI).

Étapes : source LaTeX monolithique → compilation isolée (2 passes ``pdflatex``) dans un
dossier temporaire → imposition A5 → A4 paysage (optionnelle) → corrigé → ``answer_key``
→ archivage dans ``evaluations/``. Rien n'est écrit dans le dépôt hors ``evaluations/``.
"""

from __future__ import annotations

import os
import random
import shutil
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from core.compiler import extract_latex_errors, run_latex_compilation
from core.latex_engine import build_monolithic_latex
from core.paths import app_file, bank_root, build_tmpdir
from core.progress import NullProgressReporter, ProgressReporter

__all__ = [
    "GenerationError",
    "generate_evaluation",
    "link_project_dirs",
    "tail_text",
]

LOG_TAIL_CHARS = 6000
PDFLATEX_CMD = ("pdflatex", "-no-shell-escape", "-interaction=nonstopmode", "-halt-on-error")
ANONYMOUS_COPIES = 30


class GenerationError(ValueError):
    """Entrée invalide ou ressource manquante pour la génération."""


def link_project_dirs(base: Path, build_dir: Path) -> None:
    """Liens symboliques vers ``core/`` et ``src/`` (ou copie minimale sous Windows sans droits admin)."""
    minimal_files = {
        "core": ("qcm_engine.sty",),
        "src": ("preamble.tex",),
    }
    for name in ("core", "src"):
        target = app_file(base, name)  # repli sur le code si base = espace de travail séparé
        if not target.is_dir():
            continue
        dst = build_dir / name
        try:
            os.symlink(target, dst, target_is_directory=True)
        except (OSError, NotImplementedError):
            # Sous Windows sans droits admin : copier uniquement les 2 gabarits LaTeX utiles
            # (évite de copier des centaines de fichiers .tex de src/questions/ à chaque passe).
            dst.mkdir(parents=True, exist_ok=True)
            copied_any = False
            for fname in minimal_files[name]:
                src_f = target / fname
                if src_f.is_file():
                    shutil.copy2(src_f, dst / fname)
                    copied_any = True
            if not copied_any:
                shutil.copytree(target, dst, dirs_exist_ok=True)


def tail_text(text: str, limit: int = LOG_TAIL_CHARS) -> str:
    """Derniers ``limit`` caractères d'un journal."""
    return text[-limit:] if len(text) > limit else text


def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def generate_evaluation(
    base_dir: str | os.PathLike[str],
    *,
    classe: str,
    level: str,
    subject: str,
    selected_data: Sequence[tuple[str, Sequence[str]]],
    students_csv: str | os.PathLike[str] | None = None,
    eval_name: str = "",
    answer_format: str = "qcm",
    columns: int = 2,
    paper_format: str = "A4",
    two_versions: bool = False,
    split_manual_ab: bool = False,
    manual_ab_targets: dict[str, dict[str, str]] | None = None,
    anonymous_mode: bool = False,
    shuffle: bool = False,
    show_themes: bool = True,
    seed: int | None = None,
    workspace: str | os.PathLike[str] | None = None,
    reporter: ProgressReporter | None = None,
) -> dict[str, Any]:
    """Génère et archive une évaluation complète.

    :param base_dir: racine contenant ``src/questions``, ``main.template.tex``, ``core/``.
    :param selected_data: ``[(thème, [qid, ...]), ...]`` (entrées déjà validées par l'appelant).
    :param students_csv: liste d'élèves copiée en ``students.csv`` (facultative en mode anonyme).
    :param workspace: racine où créer ``evaluations/`` (défaut : ``base_dir``).
    :returns: ``{ok, eval_id, eval_name, subject_pdf, corrige_pdf, errors}`` ou, en cas
        d'échec LaTeX, ``{ok: False, errors, log}``.
    :raises GenerationError: sélection vide, gabarit ou liste d'élèves manquants.
    """
    from core.evaluation_manager import archive_generation_artifacts, create_evaluation, get_evaluation_paths
    from core.latex_engine import build_answer_key_from_latex, impose_a5_to_a4_landscape

    rep: ProgressReporter = reporter if reporter is not None else NullProgressReporter()
    base = Path(base_dir).resolve()
    archive_root = Path(workspace).resolve() if workspace is not None else base
    fmt = "short" if str(answer_format).strip().lower() == "short" else "qcm"
    short_mode = fmt == "short"
    cols = 1 if int(columns) == 1 else 2
    paper = "A5" if str(paper_format).strip().upper() == "A5" else "A4"
    data = [(theme, list(qids)) for theme, qids in selected_data if qids]
    if not data:
        raise GenerationError("Sélectionnez au moins une question avant de générer.")

    students = Path(students_csv) if students_csv is not None else None
    if students is not None and not students.is_file():
        students = None
    if not anonymous_mode and students is None:
        raise GenerationError(f"Fichier de classe introuvable : {classe}.")

    template_path = app_file(base, "main.template.tex")
    preamble_path = app_file(base, "src", "preamble.tex")
    if not template_path.is_file() or not preamble_path.is_file():
        raise GenerationError("Gabarit LaTeX (main.template.tex / src/preamble.tex) introuvable.")
    banque_path = bank_root(base)
    exam_seed = int(seed) if seed is not None else random.randint(1000, 999999)

    def _build_tex(*, is_solution: bool) -> str:
        return build_monolithic_latex(
            str(base),
            str(template_path),
            str(preamble_path),
            level,
            subject,
            classe,
            data,
            shuffle=bool(shuffle),
            columns=cols,
            spacing=4,
            show_themes=bool(show_themes),
            fixed_selection=True,
            seed=exam_seed,
            is_solution=is_solution,
            anonymous_mode=True if is_solution else bool(anonymous_mode),
            anonymous_copies=1 if is_solution else (ANONYMOUS_COPIES if (anonymous_mode and students is None) else None),
            short_answer_mode=short_mode,
            paper_format="A4" if is_solution else paper,
            two_versions=bool(two_versions),
            split_manual_ab=bool(split_manual_ab),
            manual_ab_targets=manual_ab_targets,
            students_csv=str(students) if students is not None else None,
            banque_dir=str(banque_path),
        )

    rep.update(10, "Préparation du source LaTeX du sujet…")
    tex_subject = _build_tex(is_solution=False)

    with build_tmpdir() as tmp_str:
        build_dir = Path(tmp_str)
        link_project_dirs(base, build_dir)
        if students is not None:
            shutil.copy2(students, build_dir / "students.csv")
        (build_dir / "main.tex").write_text(tex_subject, encoding="utf-8")

        rep.update(28, "Compilation du sujet (passe 1/2)…")
        cmd = [*PDFLATEX_CMD, "main.tex"]
        try:
            rc, out, err = run_latex_compilation(cmd, cwd=str(build_dir))
            if rc == 0 and not rep.cancelled():
                rep.update(52, "Compilation du sujet (passe 2/2)…")
                rc, out, err = run_latex_compilation(cmd, cwd=str(build_dir))
        except FileNotFoundError:
            return {"ok": False, "errors": ["pdflatex est introuvable sur cette machine."], "log": ""}
        main_log = build_dir / "main.log"
        log_out = _read_text(main_log) if main_log.is_file() else f"{out}\n{err}".strip()

        pdf_src = build_dir / "main.pdf"
        if rc != 0 or not pdf_src.is_file():
            errs = extract_latex_errors(log_out) or ["Échec de la compilation LaTeX du sujet."]
            return {"ok": False, "errors": errs, "log": tail_text(log_out)}

        # Sauvegarder layout.csv du sujet AVANT de compiler corrige.tex :
        # corrige.tex appelle aussi \openLayoutFile{layout.csv} en 1 seule passe
        # et écraserait les coordonnées valides du sujet par des (0, 0).
        subject_layout = build_dir / "subject_layout.csv"
        if (build_dir / "layout.csv").is_file():
            shutil.copy2(build_dir / "layout.csv", subject_layout)

        if paper == "A5":
            rep.update(64, "Imposition A5 → A4 paysage…")
            imposed = build_dir / "main_a4.pdf"
            impose_a5_to_a4_landscape(str(pdf_src), str(imposed))
            pdf_src = imposed

        rep.update(72, "Compilation du corrigé…")
        corrige_pdf = None
        (build_dir / "corrige.tex").write_text(_build_tex(is_solution=True), encoding="utf-8")
        rc_sol, _out, _err = run_latex_compilation([*PDFLATEX_CMD, "corrige.tex"], cwd=str(build_dir))
        if rc_sol == 0 and (build_dir / "corrige.pdf").is_file():
            corrige_pdf = build_dir / "corrige.pdf"

        rep.update(86, "Archivage de l'évaluation…")
        answer_key = build_answer_key_from_latex(tex_subject, short_answer_mode=short_mode)
        eval_dir_str = create_evaluation(
            str(archive_root),
            classe,
            subject,
            level=level,
            custom_name=(eval_name or "").strip() or None,
        )
        eval_dir = Path(eval_dir_str)
        paths = get_evaluation_paths(eval_dir_str)
        layout = subject_layout if subject_layout.is_file() else (build_dir / "layout.csv")
        paths = archive_generation_artifacts(
            eval_dir_str,
            str(pdf_src),
            str(layout) if layout.is_file() else "",
            str(build_dir / "main.tex"),
            str(students) if students is not None else "",
            meta_extra={
                "paper_format": paper,
                "two_versions": bool(two_versions),
                "anonymous_mode": bool(anonymous_mode),
                "answer_format": fmt,
            },
            answer_key=answer_key,
        )
        if corrige_pdf is not None:
            shutil.copy2(corrige_pdf, eval_dir / "corrige.pdf")

        rep.update(100, "Évaluation générée et archivée.")
        subject_pdf_path = paths.get("subject_pdf") or paths.get("pdf") or ""
        return {
            "ok": True,
            "eval_id": f"{eval_dir.parent.name}~{eval_dir.name}",
            "eval_name": eval_dir.name,
            "subject_pdf": bool(subject_pdf_path) and Path(subject_pdf_path).is_file(),
            "corrige_pdf": (eval_dir / "corrige.pdf").is_file(),
            "errors": [],
        }
