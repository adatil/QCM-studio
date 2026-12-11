#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Générateur direct de fiches de remédiation (+ corrigés) sans mires OMR ni QR codes.

- :func:`generate_remediation_sheet` : une fiche classe (+ corrigé) dans
  ``<eval_dir>/exports/remediation/``.
- :func:`generate_remediation_lot` : un lot par groupes de besoins (une fiche + corrigé par
  groupe, récapitulatif enseignant, archive ZIP) dans ``<eval_dir>/exports/remediation/<lot_id>/``.

La sélection des exercices respecte le niveau et la matière de l'évaluation (banque statique et
générateurs dynamiques), exclut les questions déjà posées à la classe et limite les répétitions
par compétence. Les questions NSI/SNT utilisant ``\\codeSNT`` reçoivent un ``\\snippetpath``
absolu (voir :func:`core.latex_engine._wrap_snippet_path`).
"""

import json
import math
import os
import random
import re
import shutil
import tempfile
import threading
import uuid
import zipfile
from datetime import datetime

from core.generators import get_template_by_id, get_templates
from core.latex_engine import (
    _wrap_snippet_path,
    escape_latex,
    extract_all_elements,
    extract_balanced_block,
    is_question_compatible,
    latex_to_plain_display,
    resolve_qcmoucourt,
)
from core.paths import app_file, bank_root
from core.short_mosaic_helpers import normalize_skill_id
from core.skills import build_skill_resolver, extract_skill_tag, slugify_skill

PDFLATEX_CMD = ("pdflatex", "-no-shell-escape", "-interaction=nonstopmode", "-halt-on-error")
COMPILE_TIMEOUT_S = 90
# Matières « mathématiques » : les automatismes (générateurs dynamiques) y sont rattachés
_MATHS_FAMILY = frozenset({"maths", "automatismes"})
_DYN_SUBJECT = "automatismes"
_QID_RE = re.compile(r"\\begin\{question(?:mult)?\}\{([^}]+)\}")

# --------------------------------------------------------------------------- index de la banque

_BANK_CACHE = {}
_BANK_CACHE_LOCK = threading.Lock()


def _bank_signature(q_root):
    """Empreinte légère (chemins, tailles, dates) des fichiers ``.tex`` de la banque."""
    sig = []
    for root, _dirs, files in os.walk(q_root):
        for fname in files:
            if fname.endswith(".tex"):
                fpath = os.path.join(root, fname)
                try:
                    st = os.stat(fpath)
                except OSError:
                    continue
                sig.append((fpath, st.st_mtime_ns, st.st_size))
    sig.sort()
    return tuple(sig)


def _index_bank(q_root):
    """Liste des questions statiques : dicts ``{qid, theme, level, subject, block, skill}``.

    Mise en cache par racine de banque, invalidée dès qu'un fichier ``.tex`` change."""
    q_root = os.path.abspath(q_root)
    signature = _bank_signature(q_root)
    with _BANK_CACHE_LOCK:
        cached = _BANK_CACHE.get(q_root)
        if cached is not None and cached[0] == signature:
            return cached[1]

    entries = []
    for fpath, _mtime, _size in signature:
        rel = os.path.relpath(fpath, q_root).replace("\\", "/").split("/")
        level = rel[0] if len(rel) >= 3 else ""
        subject = rel[1] if len(rel) >= 3 else ""
        theme_name = os.path.splitext(os.path.basename(fpath))[0]
        try:
            with open(fpath, encoding="utf-8") as f:
                content = f.read()
        except (OSError, UnicodeDecodeError):
            continue
        for block in extract_all_elements(content, theme_name):
            m_id = _QID_RE.search(block)
            if not m_id:
                continue
            tag = extract_skill_tag(block)
            entries.append(
                {
                    "qid": m_id.group(1).strip(),
                    "theme": theme_name,
                    "level": level,
                    "subject": subject,
                    "block": block,
                    "skill": slugify_skill(tag) if tag else "",
                }
            )
    entries = tuple(entries)
    with _BANK_CACHE_LOCK:
        _BANK_CACHE[q_root] = (signature, entries)
    return entries


def clear_bank_cache():
    """Vide le cache d'index de la banque (tests, rechargement manuel)."""
    with _BANK_CACHE_LOCK:
        _BANK_CACHE.clear()


def _subject_family(subject):
    subj = (subject or "").strip().lower()
    if not subj:
        return set()
    if subj in _MATHS_FAMILY:
        return set(_MATHS_FAMILY)
    return {subj}


def _filter_entries(entries, level="", subject=""):
    """Restreint la banque au niveau et à la matière demandés.

    Un filtre qui ne correspond à aucun dossier de la banque (matière personnalisée, niveau
    inconnu) est ignoré plutôt que de vider la sélection."""
    out = list(entries)
    lvl = (level or "").strip()
    if lvl:
        by_level = [e for e in out if e["level"] == lvl]
        if by_level:
            out = by_level
    family = _subject_family(subject)
    if family:
        by_subject = [e for e in out if e["subject"].lower() in family]
        if by_subject:
            out = by_subject
    return out


def _collect_static_bank(base_dir, subject_hint="", level=""):
    """Indexe les blocs de questions statiques par qid, par thème et par tag ``% skill:``.

    Chaque valeur est un dict d'entrée (voir :func:`_index_bank`)."""
    by_qid = {}
    by_theme = {}
    by_skill = {}
    q_root = os.fspath(bank_root(base_dir))
    if not os.path.isdir(q_root):
        return by_qid, by_theme, by_skill
    for entry in _filter_entries(_index_bank(q_root), level=level, subject=subject_hint):
        by_qid.setdefault(entry["qid"], entry)
        by_theme.setdefault(entry["theme"], []).append(entry)
        if entry["skill"]:
            by_skill.setdefault(entry["skill"], []).append(entry)
    return by_qid, by_theme, by_skill


def _dynamic_templates(level="", subject="", answer_format="short"):
    """Générateurs dynamiques compatibles avec le niveau et la matière (automatismes de maths)."""
    family = _subject_family(subject)
    if family and not (family & _MATHS_FAMILY):
        return []  # NSI, SNT, histoire… : aucun générateur d'automatismes
    return get_templates(level=(level or None), subject=_DYN_SUBJECT, answer_format=answer_format)


def _template_allowed(tpl, level="", subject="", answer_format="short"):
    if tpl is None or not tpl.is_compatible(answer_format):
        return False
    if level and tpl.levels and level not in tpl.levels:
        return False
    family = _subject_family(subject)
    return not family or bool(family & _MATHS_FAMILY)


# --------------------------------------------------------------------------- sélection


def _statement_preview(block, answer_format="short", limit=160):
    """Énoncé lisible (texte brut) d'un bloc de question, tronqué."""
    m = re.search(r"\\begin\{question(?:mult)?\}\{[^}]*\}([\s\S]*?)(?:\\begin\{(?:choices|reponses)|\\reponsecourte|\\end\{question)", block)
    raw = m.group(1) if m else block
    raw = re.sub(r"(?m)^\s*%.*$", "", raw)
    raw = re.sub(r"\\codeSNT\{[^}]*\}", "[code]", raw)
    try:
        text = latex_to_plain_display(resolve_qcmoucourt(raw, answer_format=answer_format))
    except Exception:
        text = raw
    text = re.sub(r"\s+", " ", str(text)).strip()
    return text[: limit - 1] + "…" if len(text) > limit else text


def _prepare_static(entry, bank):
    """Bloc statique prêt à compiler (``\\snippetpath`` absolu si la question contient du code)."""
    block = entry["block"]
    if "\\codeSNT" in block or "\\snippetpath" in block:
        return _wrap_snippet_path(block, entry["level"], entry["subject"], bank)
    return block


def _select_remediation_items(
    base_dir,
    target_skills,
    nb_questions,
    subject="",
    answer_format="short",
    seed=None,
    level="",
    exclude_qids=None,
    max_per_skill=None,
):
    """Sélectionne au plus ``nb_questions`` exercices pour les compétences ciblées.

    Retourne une liste de dicts ``{qid, block, source, skill_id, theme, preview}`` :
    - tour de table sur les compétences (au plus ``max_per_skill`` exercices chacune, par défaut
      ``ceil(nb_questions / nb_compétences)``), priorité aux tirages dynamiques neufs, puis aux
      questions statiques de même tag ``% skill:``, de même thème, puis aux variantes ;
    - les questions de ``exclude_qids`` (déjà posées à la classe) ne sont jamais reprises ;
    - complément éventuel par d'autres exercices des mêmes thèmes si la fiche est incomplète.
    """
    rng = random.Random(seed if seed is not None else random.randint(1, 999999))
    nb_questions = max(1, int(nb_questions))
    skills = [sk for sk in (target_skills or []) if isinstance(sk, dict)]
    if not skills:
        return []
    cap = int(max_per_skill) if max_per_skill else max(1, math.ceil(nb_questions / len(skills)))

    excluded = set()
    for q in exclude_qids or ():
        q = str(q or "").strip()
        if q:
            excluded.add(q)
            excluded.add(normalize_skill_id(q))

    bank = os.fspath(bank_root(base_dir))
    by_qid, by_theme, by_skill = _collect_static_bank(base_dir, subject_hint=subject, level=level)
    used_static = set()
    seen_dyn_sigs = set()
    items = []

    def _is_free(entry):
        qid = entry["qid"]
        return (
            qid not in used_static
            and qid not in excluded
            and normalize_skill_id(qid) not in excluded
            and is_question_compatible(entry["block"], answer_format=answer_format)
        )

    def _static_item(entry, skill_id):
        used_static.add(entry["qid"])
        return {
            "qid": entry["qid"],
            "block": _prepare_static(entry, bank),
            "source": "static",
            "skill_id": skill_id,
            "theme": entry["theme"],
            "preview": _statement_preview(entry["block"], answer_format),
        }

    def _dyn_item(tpl, skill_id):
        inst = tpl.generate_distinct(rng, seen_dyn_sigs)
        qid_out = f"{tpl.id}-rem-{len(items) + 1}"
        block = tpl.format_latex_block(inst, qid_override=qid_out)
        return {
            "qid": qid_out,
            "block": block,
            "source": "dynamic",
            "skill_id": skill_id,
            "theme": tpl.theme,
            "preview": _statement_preview(block, answer_format),
        }

    # File de candidats par compétence (générateur dynamique ou questions statiques)
    plans = []
    for sk in skills:
        sid = str(sk.get("skill_id") or "").strip()
        tpl = get_template_by_id(sid)
        if not _template_allowed(tpl, level, subject, answer_format):
            tpl = None
        statics = []
        for entry in by_skill.get(sid, []):
            statics.append(entry)
        for cand in [sid, *list(sk.get("qids") or [])]:
            cand = normalize_skill_id(str(cand or ""))
            for suffix in ("", "-A", "-B"):
                hit = by_qid.get(cand + suffix)
                if hit is not None and hit not in statics:
                    statics.append(hit)
        theme_pool = list(by_theme.get(sk.get("theme") or "", []))
        rng.shuffle(theme_pool)
        plans.append({"skill_id": sid, "tpl": tpl, "statics": statics, "theme_pool": theme_pool, "count": 0})

    def _next_for(plan):
        if plan["tpl"] is not None:
            return _dyn_item(plan["tpl"], plan["skill_id"])
        for pool in (plan["statics"], plan["theme_pool"]):
            for entry in pool:
                if _is_free(entry):
                    return _static_item(entry, plan["skill_id"])
        return None

    # Passe 1 : tour de table borné par compétence
    progressed = True
    while len(items) < nb_questions and progressed:
        progressed = False
        for plan in plans:
            if len(items) >= nb_questions:
                break
            if plan["count"] >= cap:
                continue
            item = _next_for(plan)
            if item is None:
                plan["count"] = cap  # plus rien de neuf pour cette compétence
                continue
            items.append(item)
            plan["count"] += 1
            progressed = True

    # Passe 2 : compléter avec d'autres exercices des mêmes thèmes (dynamiques puis statiques)
    target_themes = []
    for sk in skills:
        th = (sk.get("theme") or "").strip()
        if th and th not in target_themes:
            target_themes.append(th)
    if len(items) < nb_questions and target_themes:
        extra_dyn = [t for t in _dynamic_templates(level, subject, answer_format) if t.theme in target_themes]
        idx = 0
        while len(items) < nb_questions and extra_dyn and idx < nb_questions * 2:
            tpl = extra_dyn[idx % len(extra_dyn)]
            idx += 1
            items.append(_dyn_item(tpl, normalize_skill_id(tpl.id)))
    if len(items) < nb_questions:
        for th in target_themes:
            for entry in by_theme.get(th, []):
                if len(items) >= nb_questions:
                    break
                if _is_free(entry):
                    items.append(_static_item(entry, entry["skill"] or normalize_skill_id(entry["qid"])))

    return items[:nb_questions]


def _select_remediation_blocks(base_dir, target_skills, nb_questions, subject="", answer_format="short", seed=None,
                               level="", exclude_qids=None, max_per_skill=None):
    """Variante historique de :func:`_select_remediation_items` ne renvoyant que les blocs LaTeX."""
    items = _select_remediation_items(
        base_dir,
        target_skills,
        nb_questions,
        subject=subject,
        answer_format=answer_format,
        seed=seed,
        level=level,
        exclude_qids=exclude_qids,
        max_per_skill=max_per_skill,
    )
    return [it["block"] for it in items]


# --------------------------------------------------------------------------- rendu LaTeX

_UNICODE_MATH = {
    "→": r"$\rightarrow$",
    "≤": r"$\leq$",
    "≥": r"$\geq$",
    "≠": r"$\neq$",
    "×": r"$\times$",
}


def _escape_tex(text):
    """Échappe un texte libre (libellés, noms de classe) pour LaTeX, symboles usuels compris."""
    out = escape_latex(str(text or ""))
    for char, repl in _UNICODE_MATH.items():
        out = out.replace(char, repl)
    return out


def _memo_box(memo):
    """Encadré « Mémo / méthode » (contenu déjà assaini par :func:`core.ai_service.sanitize_sheet_memo`)."""
    memo = str(memo or "").strip()
    if not memo:
        return ""
    return (
        "\\par\\medskip\\noindent\\fbox{\\parbox{\\dimexpr\\linewidth-2\\fboxsep-2\\fboxrule\\relax}{%\n"
        "\\textbf{Mémo / méthode}\\par\\smallskip\n"
        f"{memo}\n"
        "}}\\par\\medskip\n"
    )


_ELEMENT_PREFIX_RE = re.compile(r"^\s*\\element\{[^}]*\}")


def _unwrap_element_block(block):
    """Retire l'enveloppe ``\\element{theme}{...}`` pour composer directement la question."""
    text = str(block or "")
    m = _ELEMENT_PREFIX_RE.match(text)
    if not m:
        return text
    inner, _ = extract_balanced_block(text, m.end())
    return inner.strip() if inner else text


def _build_remediation_tex(blocks, classe, subject, skills_labels, answer_format="short", is_solution=False,
                           title="Fiche d'entraînement", subtitle="", memo=""):
    sol_cmd = r"\setProfessorSolution" if is_solution else ""
    short_cmd = r"\setShortAnswerMode" if answer_format == "short" else ""
    title_suffix = " — CORRIGÉ" if is_solution else ""
    banner_color = r"\color{green!45!black}" if is_solution else r"\color{black}"
    notions_str = ", ".join(_escape_tex(s) for s in skills_labels[:6])
    date_str = datetime.now().strftime("%d/%m/%Y")
    subtitle_line = rf"{{\normalsize\itshape {_escape_tex(subtitle)}}}\\[0.3ex]" if subtitle else ""

    body = "\n\n".join(_unwrap_element_block(b) for b in blocks)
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
  {{\Large\bfseries {banner_color} {_escape_tex(title)}{title_suffix}}}\\[0.4ex]
  {subtitle_line}
  {{\normalsize Classe : \textbf{{{_escape_tex(classe)}}} \quad|\quad Matière : \textbf{{{_escape_tex(subject or 'Entraînement')}}} \quad|\quad {date_str}}}
\end{{center}}
\vspace{{0.4ex}}
\hrule
\vspace{{0.6ex}}
{{\small\itshape Notions ciblées : {notions_str}}}
{_memo_box(memo)}\vspace{{1.2ex}}

{body}

\end{{document}}
"""


def _prepare_build_dir(base_dir):
    """Dossier temporaire de compilation (``core/qcm_engine.sty`` + lien vers ``src/``)."""
    from core.compiler import link_or_copy_dir

    temp_dir = tempfile.mkdtemp(prefix="amc_remediation_")
    core_tmp = os.path.join(temp_dir, "core")
    os.makedirs(core_tmp, exist_ok=True)
    sty_src = os.fspath(app_file(base_dir, "core", "qcm_engine.sty"))
    if os.path.exists(sty_src):
        shutil.copy2(sty_src, os.path.join(core_tmp, "qcm_engine.sty"))
    src_dir = os.fspath(app_file(base_dir, "src"))
    if os.path.isdir(src_dir):
        link_or_copy_dir(src_dir, os.path.join(temp_dir, "src"))
    return temp_dir


def _latex_errors(temp_dir, stem, out, err):
    log_path = os.path.join(temp_dir, f"{stem}.log")
    if os.path.exists(log_path):
        try:
            with open(log_path, encoding="utf-8", errors="ignore") as lf:
                lines = [ln.rstrip() for ln in lf if ln.startswith("!") or "Error" in ln]
            if lines:
                return "\n".join(lines[-6:])
        except OSError:
            pass
    return ((out or "") + (err or ""))[-800:]


def _compile_tex(temp_dir, stem, tex_code):
    """Compile ``tex_code`` dans ``temp_dir`` (sans shell-escape, arrêt à la 1re erreur)."""
    from core.compiler import run_latex_compilation

    tex_name = f"{stem}.tex"
    with open(os.path.join(temp_dir, tex_name), "w", encoding="utf-8") as f:
        f.write(tex_code)
    rc, out, err = run_latex_compilation([*PDFLATEX_CMD, tex_name], cwd=temp_dir, timeout=COMPILE_TIMEOUT_S)
    pdf_tmp = os.path.join(temp_dir, f"{stem}.pdf")
    if rc != 0 or not os.path.exists(pdf_tmp):
        raise RuntimeError(f"Échec compilation pdflatex remédiation :\n{_latex_errors(temp_dir, stem, out, err)}")
    return pdf_tmp


def _unique_stamp():
    return f"{datetime.now().strftime('%Y-%m-%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"


def _safe_name(value, default="classe"):
    return re.sub(r"[^a-zA-Z0-9_-]+", "_", value or default).strip("_") or default


def _read_eval_meta(eval_dir):
    if not eval_dir:
        return {}
    meta_path = os.path.join(eval_dir, "meta.json")
    try:
        with open(meta_path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _skills_labels(base_dir, target_skills):
    resolver = build_skill_resolver(base_dir)
    labels = []
    for sk in target_skills:
        sid = sk.get("skill_id", "")
        lbl = (sk.get("label") or "").strip() or resolver.label_for_skill_id(sid, theme_hint=sk.get("theme", ""))
        if lbl and lbl not in labels:
            labels.append(lbl)
    return labels


def _default_exclusions(target_skills):
    out = set()
    for sk in target_skills or []:
        for q in sk.get("qids") or []:
            out.add(str(q))
    return out


# --------------------------------------------------------------------------- fiche classe


def generate_remediation_sheet(
    base_dir,
    eval_dir,
    classe,
    subject,
    target_skills,
    nb_questions=6,
    answer_format="short",
    level=None,
    exclude_qids=None,
    seed=None,
):
    """
    Génère en 1 clic une fiche de remédiation PDF (+ son corrigé PDF)
    dans <eval_dir>/exports/remediation/.

    ``level`` : niveau de la banque (par défaut celui de ``meta.json`` de l'évaluation).
    ``exclude_qids`` : questions à ne pas reproposer (par défaut celles déjà posées pour ces
    compétences, ``target_skills[*]["qids"]``).
    """
    base_dir = os.path.abspath(base_dir)
    nb_questions = max(1, min(30, int(nb_questions)))
    if not target_skills:
        raise ValueError("Aucune compétence sélectionnée pour la remédiation.")
    meta = _read_eval_meta(eval_dir)
    if level is None:
        level = str(meta.get("level") or "")
    if exclude_qids is None:
        exclude_qids = _default_exclusions(target_skills)

    blocks = _select_remediation_blocks(
        base_dir,
        target_skills,
        nb_questions=nb_questions,
        subject=subject,
        answer_format=answer_format,
        seed=seed,
        level=level,
        exclude_qids=exclude_qids,
    )
    if not blocks:
        raise RuntimeError(
            "Impossible de trouver des questions compatibles dans la banque pour ces compétences."
        )

    skills_labels = _skills_labels(base_dir, target_skills)

    if eval_dir and os.path.isdir(eval_dir):
        out_dir = os.path.join(eval_dir, "exports", "remediation")
    else:
        out_dir = os.path.join(base_dir, "evaluations", classe, "remediation")
    os.makedirs(out_dir, exist_ok=True)

    base_name = f"fiche_remediation_{_safe_name(classe)}_{_unique_stamp()}"

    temp_dir = _prepare_build_dir(base_dir)
    try:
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
            pdf_tmp = _compile_tex(temp_dir, f"rem{suffix}", tex_code)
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


# --------------------------------------------------------------------------- lot par groupes


def _build_recap_tex(classe, subject, scope_label, groups_out):
    rows = []
    for g in groups_out:
        members = ", ".join(_escape_tex(m) for m in g.get("member_labels", [])) or "—"
        skills = ", ".join(_escape_tex(s) for s in g.get("skills_labels", [])[:5]) or "—"
        rows.append(
            rf"\textbf{{{_escape_tex(g['name'])}}} ({len(g.get('member_labels', []))}) & {skills} & "
            rf"{g.get('count', 0)} & {members} \\ \hline"
        )
    table = "\n".join(rows) or r"\multicolumn{4}{c}{Aucun groupe} \\ \hline"
    date_str = datetime.now().strftime("%d/%m/%Y")
    return rf"""\documentclass[a4paper,10pt]{{article}}
\usepackage[utf8]{{inputenc}}
\usepackage[T1]{{fontenc}}
\usepackage[french]{{babel}}
\usepackage[a4paper, hmargin=1.4cm, vmargin=1.6cm]{{geometry}}
\usepackage{{array}}
\usepackage{{longtable}}
\setlength{{\parindent}}{{0pt}}
\begin{{document}}
{{\Large\bfseries Remédiation par groupes de besoins — récapitulatif enseignant}}\par\medskip
Classe : \textbf{{{_escape_tex(classe)}}} \quad|\quad Matière : \textbf{{{_escape_tex(subject or '—')}}} \quad|\quad {_escape_tex(scope_label)} \quad|\quad {date_str}
\par\medskip
{{\small\itshape Document à usage de l'enseignant (contient la composition des groupes).}}
\par\bigskip
\begin{{longtable}}{{|p{{3.6cm}}|p{{5.2cm}}|c|p{{6cm}}|}}
\hline
\textbf{{Groupe}} & \textbf{{Compétences travaillées}} & \textbf{{Ex.}} & \textbf{{Élèves}} \\ \hline
\endhead
{table}
\end{{longtable}}
\end{{document}}
"""


def generate_remediation_lot(
    base_dir,
    eval_dir,
    classe,
    subject,
    groups,
    nb_questions=6,
    answer_format="short",
    level=None,
    exclude_qids=None,
    scope_label="",
    reporter=None,
    seed=None,
):
    """Génère un lot de fiches de remédiation par groupe de besoins.

    ``groups`` : liste de dicts ``{id, name, kind, skills: [target_skill...], member_labels: [...],
    extra_blocks: [latex...], ai_only: bool, memo: str}`` (``extra_blocks`` : variantes IA validées par
    l'enseignant). Avec ``ai_only=True`` (fiche 100 % IA), **aucun** exercice n'est pioché dans la
    banque ni les générateurs : la fiche ne contient que ``extra_blocks`` et l'encadré ``memo``
    éventuel (retiré automatiquement s'il empêche la compilation).

    Produit dans ``<eval_dir>/exports/remediation/<lot_id>/`` une fiche + corrigé par groupe,
    ``recapitulatif_enseignant.pdf`` et ``lot.zip``. Retourne un manifeste JSON-sérialisable.
    """
    base_dir = os.path.abspath(base_dir)
    if not eval_dir or not os.path.isdir(eval_dir):
        raise ValueError("Évaluation de référence introuvable pour le lot de remédiation.")
    nb_questions = max(1, min(30, int(nb_questions)))
    groups = [g for g in (groups or []) if g.get("skills") or g.get("extra_blocks")]
    if not groups:
        raise ValueError("Aucun groupe avec des compétences à travailler.")
    meta = _read_eval_meta(eval_dir)
    if level is None:
        level = str(meta.get("level") or "")
    excluded = set(exclude_qids or ())

    lot_id = f"lot-{datetime.now().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
    lot_dir = os.path.join(eval_dir, "exports", "remediation", lot_id)
    os.makedirs(lot_dir, exist_ok=True)
    rng = random.Random(seed)

    def _progress(pct, msg):
        if reporter is not None:
            reporter.update(pct, msg)

    def _cancelled():
        return reporter is not None and reporter.cancelled()

    temp_dir = _prepare_build_dir(base_dir)
    files = []
    groups_out = []
    try:
        total = len(groups)
        for index, grp in enumerate(groups):
            if _cancelled():
                raise RuntimeError("Génération du lot annulée.")
            name = str(grp.get("name") or f"Groupe {index + 1}")
            _progress(5 + 80 * index / total, f"Groupe « {name} » ({index + 1}/{total})…")
            skills = list(grp.get("skills") or [])
            extra = [b for b in (grp.get("extra_blocks") or []) if isinstance(b, str) and b.strip()]
            ai_only = bool(grp.get("ai_only"))
            memo = str(grp.get("memo") or "") if ai_only else ""
            items = []
            if skills and not ai_only:  # fiche 100 % IA : aucune question de la banque
                items = _select_remediation_items(
                    base_dir,
                    skills,
                    max(1, nb_questions - len(extra)),
                    subject=subject,
                    answer_format=answer_format,
                    seed=grp.get("seed") or rng.randint(1, 999999),
                    level=level,
                    exclude_qids=excluded,
                )
            blocks = [it["block"] for it in items] + extra
            labels = _skills_labels(base_dir, skills) if skills else []
            entry = {
                "id": grp.get("id") or f"g{index + 1}",
                "name": name,
                "kind": grp.get("kind") or "custom",
                "skills_labels": labels,
                "member_labels": list(grp.get("member_labels") or []),
                "count": len(blocks),
                "source": "ai" if ai_only else "bank",
                "files": {},
            }
            if not blocks:
                entry["warning"] = (
                    "Aucun exercice IA valide pour ce groupe."
                    if ai_only
                    else "Aucun exercice inédit disponible dans la banque pour ce groupe."
                )
                groups_out.append(entry)
                continue
            stem = f"{index + 1:02d}_{_safe_name(name, 'groupe')}"[:60]
            title = "Fiche d'entraînement"

            def _compile_group(memo_text, blocks=blocks, labels=labels, title=title, name=name, stem=stem,
                               index=index):
                produced = {}
                for is_sol, suffix in ((False, ""), (True, "_corrige")):
                    tex = _build_remediation_tex(
                        blocks,
                        classe=classe,
                        subject=subject,
                        skills_labels=labels,
                        answer_format=answer_format,
                        is_solution=is_sol,
                        title=title,
                        subtitle=name,
                        memo=memo_text,
                    )
                    pdf_tmp = _compile_tex(temp_dir, f"g{index + 1}{suffix}", tex)
                    fname = f"{stem}{suffix}.pdf"
                    shutil.copy2(pdf_tmp, os.path.join(lot_dir, fname))
                    produced["corrige" if is_sol else "fiche"] = fname
                return produced

            try:
                try:
                    produced = _compile_group(memo)
                except RuntimeError:
                    if not memo:
                        raise
                    # Encadré mémo IA non compilable : on garde les exercices validés, sans mémo
                    produced = _compile_group("")
                    entry["memo_dropped"] = True
                entry["files"] = produced
                entry["has_memo"] = bool(memo) and not entry.get("memo_dropped")
                files.extend([produced["fiche"], produced["corrige"]])
            except RuntimeError as exc:
                entry["files"] = {}
                entry["error"] = (str(exc).strip().splitlines() or ["Erreur LaTeX."])[0][:200]
            groups_out.append(entry)

        if not files:
            details = "; ".join(g.get("error") or g.get("warning") or "" for g in groups_out if g.get("error") or g.get("warning"))
            raise RuntimeError(f"Aucune fiche n'a pu être produite. {details}".strip())

        _progress(88, "Récapitulatif enseignant…")
        recap_tmp = _compile_tex(temp_dir, "recap", _build_recap_tex(classe, subject, scope_label, groups_out))
        recap_name = "recapitulatif_enseignant.pdf"
        shutil.copy2(recap_tmp, os.path.join(lot_dir, recap_name))
        files.append(recap_name)

        _progress(95, "Archive ZIP…")
        zip_name = "lot.zip"
        with zipfile.ZipFile(os.path.join(lot_dir, zip_name), "w", zipfile.ZIP_DEFLATED) as zf:
            for fname in files:
                zf.write(os.path.join(lot_dir, fname), arcname=fname)

        manifest = {
            "lot_id": lot_id,
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "classe": classe,
            "subject": subject,
            "level": level,
            "scope": scope_label,
            "groups": [{k: v for k, v in g.items() if k != "member_labels"} for g in groups_out],
            "recap": recap_name,
            "zip": zip_name,
        }
        with open(os.path.join(lot_dir, "manifest.json"), "w", encoding="utf-8") as f:
            json.dump(manifest, f, ensure_ascii=False, indent=2)
        _progress(100, "Lot de remédiation prêt.")
        return manifest
    except Exception:
        shutil.rmtree(lot_dir, ignore_errors=True)
        raise
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def _norm_elea_tokens(text):
    """Normalise un nom complet en tuple trié de tokens ASCII pour apparier le CSV Éléa."""
    import unicodedata

    norm = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode("ascii").lower()
    tokens = [t for t in re.split(r"[^a-z0-9]+", norm) if t]
    return tuple(sorted(tokens))


def build_remediation_elea_zip(elea_worksheet_csv_path, student_assignments, output_zip_path, include_corrige=True):
    """Construit un ZIP de feedback Éléa associant chaque élève à la fiche PDF (+ corrigé) de son groupe.

    ``student_assignments`` : liste de dicts ``{nom, prenom, email?, pdf_path, corrige_path?}``.
    Format Moodle : ``<Nom complet>_<id_participant>_assignsubmission_file_<nom>.pdf``.
    """
    import csv

    by_email = {}
    by_tokens = {}
    for entry in student_assignments or []:
        pdf_path = str(entry.get("pdf_path") or "")
        if not pdf_path or not os.path.exists(pdf_path):
            continue
        email = str(entry.get("email") or "").strip().lower()
        if email:
            by_email.setdefault(email, entry)
        tok = _norm_elea_tokens(f"{entry.get('nom', '')} {entry.get('prenom', '')}")
        if tok:
            by_tokens.setdefault(tok, []).append(entry)

    raw_text = None
    for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            with open(elea_worksheet_csv_path, encoding=enc) as f:
                raw_text = f.read()
            break
        except UnicodeDecodeError:
            continue
    if raw_text is None:
        raise ValueError("Impossible de décoder le CSV Éléa (encodage inconnu).")

    first_line = raw_text.splitlines()[0] if raw_text.splitlines() else ""
    delimiter = ";" if first_line.count(";") > first_line.count(",") else ","
    rows = list(csv.reader(raw_text.splitlines(), delimiter=delimiter))
    if not rows:
        raise ValueError("La feuille d'évaluation Éléa est vide.")

    headers = rows[0]
    header_map = {h.strip().lower(): i for i, h in enumerate(headers)}

    def _col(*candidates):
        for c in candidates:
            if c.lower() in header_map:
                return header_map[c.lower()]
        return None

    idx_id = _col("Identifiant", "Identifier")
    idx_name = _col("Nom complet", "Full name")
    idx_email = _col("Adresse de courriel", "Email address", "Courriel", "Email")
    if idx_name is None:
        raise ValueError(
            "Colonne 'Nom complet' introuvable dans le CSV Éléa.\n"
            f"Colonnes détectées : {', '.join(headers)}"
        )

    matched_count = 0
    pdfs_added = 0
    elea_total = 0
    used_arcnames = set()
    os.makedirs(os.path.dirname(os.path.abspath(output_zip_path)), exist_ok=True)
    with zipfile.ZipFile(output_zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for r in rows[1:]:
            if not any(cell.strip() for cell in r):
                continue
            elea_total += 1
            while len(r) < len(headers):
                r.append("")
            full_name = r[idx_name].strip()
            email_val = r[idx_email].strip().lower() if idx_email is not None else ""
            raw_ident = r[idx_id].strip() if idx_id is not None else ""
            m_pid = re.search(r"(\d+)", raw_ident)
            participant_id = m_pid.group(1) if m_pid else raw_ident

            entry = by_email.get(email_val) if email_val else None
            if entry is None:
                cands = by_tokens.get(_norm_elea_tokens(full_name), [])
                if len(cands) == 1:
                    entry = cands[0]
            if entry is None:
                continue
            matched_count += 1
            if participant_id:
                safe_name = re.sub(r'[:*?"<>|/\\]+', "-", full_name).strip() or "eleve"
                safe_pid = re.sub(r'[:*?"<>|/\\]+', "-", str(participant_id)).strip()
                arcname = f"{safe_name}_{safe_pid}_assignsubmission_file_fiche_entrainement.pdf"
                if arcname not in used_arcnames:
                    zf.write(entry["pdf_path"], arcname=arcname)
                    used_arcnames.add(arcname)
                    pdfs_added += 1
                corrige_path = str(entry.get("corrige_path") or "") if include_corrige else ""
                if corrige_path and os.path.exists(corrige_path):
                    corr_arc = f"{safe_name}_{safe_pid}_assignsubmission_file_fiche_entrainement_corrige.pdf"
                    if corr_arc not in used_arcnames:
                        zf.write(corrige_path, arcname=corr_arc)
                        used_arcnames.add(corr_arc)
                        pdfs_added += 1

    return {
        "elea_total": elea_total,
        "matched_count": matched_count,
        "pdfs_added": pdfs_added,
    }
