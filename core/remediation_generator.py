#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Générateur direct de fiche de remédiation classe (+ corrigé) en 1 clic.
Produit deux PDF propres (sans mires OMR ni QR codes) dans <eval_dir>/exports/remediation/ :
  - fiche_remediation_<classe>_<date>.pdf
  - fiche_remediation_<classe>_<date>_corrige.pdf
"""

from datetime import datetime
import os
import random
import re
import shutil
import subprocess
import tempfile

from core.generators import get_template_by_id, get_templates
from core.latex_engine import extract_all_elements, is_question_compatible
from core.paths import app_file, bank_root
from core.skills import build_skill_resolver, extract_skill_tag, slugify_skill


def _collect_static_bank(base_dir, subject_hint=""):
    """Indexe les blocs de questions statiques par qid, par tag % skill: et par thème."""
    by_qid = {}
    by_theme = {}
    by_skill = {}
    q_root = os.fspath(bank_root(base_dir))
    if not os.path.isdir(q_root):
        return by_qid, by_theme, by_skill

    for root, _dirs, files in os.walk(q_root):
        for fname in sorted(files):
            if not fname.endswith(".tex"):
                continue
            fpath = os.path.join(root, fname)
            theme_name = os.path.splitext(fname)[0]
            try:
                with open(fpath, "r", encoding="utf-8") as f:
                    content = f.read()
            except Exception:
                continue
            elements = extract_all_elements(content, theme_name)
            for block in elements:
                m_id = re.search(r"\\begin\{question(?:mult)?\}\{([^}]+)\}", block)
                if not m_id:
                    continue
                qid = m_id.group(1).strip()
                in_subject = (not subject_hint) or (subject_hint.lower() in root.lower())
                if qid not in by_qid or in_subject:
                    by_qid[qid] = (theme_name, block)
                by_theme.setdefault(theme_name, []).append((qid, block))
                tag = extract_skill_tag(block)
                if tag:
                    sk_slug = slugify_skill(tag)
                    if sk_slug:
                        by_skill.setdefault(sk_slug, []).append((qid, block))
    return by_qid, by_theme, by_skill


def _select_remediation_blocks(base_dir, target_skills, nb_questions, subject="", answer_format="short", seed=None):
    """Sélectionne exactement `nb_questions` blocs LaTeX (dynamiques neufs + statiques ciblés)."""
    rng = random.Random(seed if seed is not None else random.randint(1, 999999))
    seen_dyn_sigs = set()
    used_static_qids = set()
    blocks = []

    by_qid, by_theme, by_skill = _collect_static_bank(base_dir, subject_hint=subject)
    target_themes = []
    for sk in target_skills:
        th = (sk.get("theme") or "").strip()
        if th and th not in target_themes:
            target_themes.append(th)

    # Passe 1 : tour de table sur les compétences ciblées (priorité aux générateurs dynamiques)
    dyn_templates = []
    static_candidates = []
    for sk in target_skills:
        sid = sk.get("skill_id", "")
        tpl = get_template_by_id(sid)
        if tpl is not None and tpl.is_compatible(answer_format):
            dyn_templates.append(tpl)
            continue
        # 1a. Questions statiques partageant le même tag explicite % skill:
        matched = False
        if sid in by_skill:
            for qid, blk in by_skill[sid]:
                if qid not in used_static_qids and is_question_compatible(blk, answer_format=answer_format):
                    static_candidates.append((qid, blk))
                    used_static_qids.add(qid)
                    matched = True
        # 1b. Sinon question statique exacte (ou ses variantes -A/-B)
        if not matched:
            for cand_id in ([sid] + list(sk.get("qids") or [])):
                if cand_id in by_qid and cand_id not in used_static_qids:
                    _th, blk = by_qid[cand_id]
                    if is_question_compatible(blk, answer_format=answer_format):
                        static_candidates.append((cand_id, blk))
                        used_static_qids.add(cand_id)
                        matched = True
                        break
        if not matched and sk.get("theme") in by_theme:
            for qid, blk in by_theme[sk["theme"]]:
                if qid not in used_static_qids and is_question_compatible(blk, answer_format=answer_format):
                    static_candidates.append((qid, blk))
                    used_static_qids.add(qid)
                    break

    # Intercaler questions statiques exactes et tirages dynamiques neufs
    static_idx = 0
    dyn_idx = 0
    safety = 0
    while len(blocks) < nb_questions and safety < nb_questions * 6:
        safety += 1
        added_this_round = False
        if dyn_templates and len(blocks) < nb_questions:
            tpl = dyn_templates[dyn_idx % len(dyn_templates)]
            dyn_idx += 1
            inst = tpl.generate_distinct(rng, seen_dyn_sigs)
            qid_out = f"{tpl.id}-rem-{len(blocks) + 1}"
            blocks.append(tpl.format_latex_block(inst, qid_override=qid_out))
            added_this_round = True
        if static_idx < len(static_candidates) and len(blocks) < nb_questions:
            _qid, blk = static_candidates[static_idx]
            static_idx += 1
            blocks.append(blk)
            added_this_round = True
        if not added_this_round:
            break

    # Passe 2 : compléter avec d'autres questions des mêmes thèmes si besoin
    if len(blocks) < nb_questions:
        extra_dyn = [
            t for t in get_templates(subject=subject or None)
            if (not target_themes or t.theme in target_themes) and t.is_compatible(answer_format)
        ]
        while len(blocks) < nb_questions and extra_dyn:
            tpl = extra_dyn[len(blocks) % len(extra_dyn)]
            inst = tpl.generate_distinct(rng, seen_dyn_sigs)
            blocks.append(tpl.format_latex_block(inst, qid_override=f"{tpl.id}-rem-{len(blocks) + 1}"))

    if len(blocks) < nb_questions:
        for th in target_themes:
            for qid, blk in by_theme.get(th, []):
                if len(blocks) >= nb_questions:
                    break
                if qid not in used_static_qids and is_question_compatible(blk, answer_format=answer_format):
                    blocks.append(blk)
                    used_static_qids.add(qid)

    return blocks[:nb_questions]


def _escape_tex(text):
    return (
        str(text or "")
        .replace("\\", r"\textbackslash{}")
        .replace("_", r"\_")
        .replace("&", r"\&")
        .replace("%", r"\%")
        .replace("#", r"\#")
        .replace("→", r"$\rightarrow$")
    )


def _build_remediation_tex(blocks, classe, subject, skills_labels, answer_format="short", is_solution=False):
    sol_cmd = r"\setProfessorSolution" if is_solution else ""
    short_cmd = r"\setShortAnswerMode" if answer_format == "short" else ""
    title_suffix = " — CORRIGÉ" if is_solution else ""
    banner_color = r"\color{green!45!black}" if is_solution else r"\color{black}"
    notions_str = ", ".join(_escape_tex(s) for s in skills_labels[:6])
    date_str = datetime.now().strftime("%d/%m/%Y")

    body = "\n\n".join(blocks)
    return rf"""\documentclass[a4paper,11pt]{{article}}
\input{{src/preamble.tex}}
\usepackage{{core/qcm_engine}}
\ClearShipoutPictureBG
\geometry{{a4paper, hmargin=1.6cm, top=1.6cm, bottom=1.6cm}}
\setlength{{\parindent}}{{0pt}}
\setCopyId{{0}}
{short_cmd}
{sol_cmd}
\begin{{document}}
\begin{{center}}
  {{\Large\bfseries {banner_color} Fiche de Remédiation{title_suffix}}}\\[0.4ex]
  {{\normalsize Classe : \textbf{{{_escape_tex(classe)}}} \quad|\quad Matière : \textbf{{{_escape_tex(subject or 'Entraînement')}}} \quad|\quad {date_str}}}
\end{{center}}
\vspace{{0.4ex}}
\hrule
\vspace{{0.6ex}}
{{\small\itshape Notions ciblées : {notions_str}}}
\vspace{{1.2ex}}

{body}

\end{{document}}
"""


def generate_remediation_sheet(
    base_dir,
    eval_dir,
    classe,
    subject,
    target_skills,
    nb_questions=6,
    answer_format="short",
):
    """
    Génère en 1 clic une fiche de remédiation PDF (+ son corrigé PDF)
    dans <eval_dir>/exports/remediation/.
    """
    base_dir = os.path.abspath(base_dir)
    nb_questions = max(1, min(30, int(nb_questions)))
    if not target_skills:
        raise ValueError("Aucune compétence sélectionnée pour la remédiation.")

    blocks = _select_remediation_blocks(
        base_dir,
        target_skills,
        nb_questions=nb_questions,
        subject=subject,
        answer_format=answer_format,
    )
    if not blocks:
        raise RuntimeError(
            "Impossible de trouver des questions compatibles dans la banque pour ces compétences."
        )

    resolver = build_skill_resolver(base_dir)
    skills_labels = []
    for sk in target_skills:
        sid = sk.get("skill_id", "")
        lbl = (sk.get("label") or "").strip() or resolver.label_for_skill_id(sid, theme_hint=sk.get("theme", ""))
        if lbl and lbl not in skills_labels:
            skills_labels.append(lbl)

    if eval_dir and os.path.isdir(eval_dir):
        out_dir = os.path.join(eval_dir, "exports", "remediation")
    else:
        out_dir = os.path.join(base_dir, "evaluations", classe, "remediation")
    os.makedirs(out_dir, exist_ok=True)

    stamp = datetime.now().strftime("%Y-%m-%d_%H%M")
    safe_cls = re.sub(r"[^a-zA-Z0-9_-]+", "_", classe or "classe")
    base_name = f"fiche_remediation_{safe_cls}_{stamp}"

    temp_dir = tempfile.mkdtemp(prefix="amc_remediation_")
    try:
        core_tmp = os.path.join(temp_dir, "core")
        os.makedirs(core_tmp, exist_ok=True)
        sty_src = os.fspath(app_file(base_dir, "core", "qcm_engine.sty"))
        if os.path.exists(sty_src):
            shutil.copy2(sty_src, os.path.join(core_tmp, "qcm_engine.sty"))
        from core.compiler import link_or_copy_dir, run_latex_compilation

        src_dir = os.fspath(app_file(base_dir, "src"))
        if os.path.isdir(src_dir):
            link_or_copy_dir(src_dir, os.path.join(temp_dir, "src"))

        outputs = {}
        for key, is_sol, suffix in [("pdf", False, ""), ("corrige_pdf", True, "_corrige")]:
            tex_code = _build_remediation_tex(
                blocks,
                classe=classe,
                subject=subject,
                skills_labels=skills_labels,
                answer_format=answer_format,
                is_solution=is_sol,
            )
            tex_name = f"rem{suffix}.tex"
            with open(os.path.join(temp_dir, tex_name), "w", encoding="utf-8") as f:
                f.write(tex_code)

            _rc, out, err = run_latex_compilation(
                ["pdflatex", "-interaction=nonstopmode", tex_name],
                cwd=temp_dir,
                timeout=90,
            )
            pdf_tmp = os.path.join(temp_dir, f"rem{suffix}.pdf")
            if not os.path.exists(pdf_tmp):
                raise RuntimeError(f"Échec compilation pdflatex remédiation :\n{(out + err)[-800:]}")

            dest_pdf = os.path.join(out_dir, f"{base_name}{suffix}.pdf")
            shutil.copy2(pdf_tmp, dest_pdf)
            outputs[key] = dest_pdf

        return {
            "pdf": outputs["pdf"],
            "corrige_pdf": outputs["corrige_pdf"],
            "out_dir": out_dir,
            "count": len(blocks),
            "skills": skills_labels,
        }
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)
