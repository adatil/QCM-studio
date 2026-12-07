#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Générateur de Corrigé Détaillé (IA) prêt à publier sur Pronote.

Contrairement au « Corrigé Prof » (qui reprend le sujet AMC avec les cases
cochées en vert et les mires OMR), ce module produit un document A4 propre,
pédagogique et rédigé étape par étape pour les élèves :
  - Extraction fidèle des questions exactes de l'évaluation depuis `source.tex`,
    `layout.csv`, `answer_key.json` et `meta.json` (y compris modes QCM,
    Réponses courtes et 2 versions Sujet A / Sujet B).
  - Conservation intégrale des énoncés LaTeX originaux (figures TikZ, tableaux
    tkz-tab, extraits de code) : l'IA rédige uniquement les réponses, démarches
    détaillées, encadrés « Méthode / Piège » et explications des distracteurs.
  - Aucune donnée d'élève n'est envoyée à l'IA (uniquement les énoncés).
  - Compilation LaTeX A4 isolée (tcolorbox breakable) + archivage `.tex` et `.pdf`
    dans le dossier de l'évaluation et à la racine du projet.
"""

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
import csv
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile

from core import config
from core.ai_service import run_unified_ai_generation, sanitize_latex_code
from core.compiler import PDFLATEX_TIMEOUT_S
from core.paths import code_root

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Utilitaires d'analyse LaTeX (équilibrage d'accolades)
# ---------------------------------------------------------------------------
def _extract_braced_arg(text, start_idx):
    """Extrait le contenu d'un groupe `{...}` commençant à `start_idx` (sur `{`).

    Retourne `(contenu, index_apres_accolade_fermante)` ou `(None, start_idx)`.
    """
    n = len(text)
    if start_idx >= n or text[start_idx] != "{":
        return None, start_idx
    depth = 0
    i = start_idx
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start_idx + 1 : i], i + 1
        i += 1
    return None, start_idx


def _find_macro_args(text, macro_name, optional_arg=False):
    """Retourne la liste des arguments `{...}` pour toutes les occurrences de `\\macro_name`."""
    results = []
    pattern = re.compile(rf"\\{re.escape(macro_name)}\b")
    pos = 0
    while True:
        m = pattern.search(text, pos)
        if not m:
            break
        idx = m.end()
        n = len(text)
        while idx < n and text[idx].isspace():
            idx += 1
        if optional_arg and idx < n and text[idx] == "[":
            end_opt = text.find("]", idx + 1)
            if end_opt != -1:
                idx = end_opt + 1
                while idx < n and text[idx].isspace():
                    idx += 1
        if idx < n and text[idx] == "{":
            arg, next_idx = _extract_braced_arg(text, idx)
            if arg is not None:
                results.append((arg, m.start(), next_idx))
                pos = next_idx
                continue
        pos = m.end()
    return results


def _resolve_qcmoucourt(text, short_answer_mode=False):
    """Remplace `\\qcmoucourt{a}{b}` par `b` en mode réponse courte, sinon `a`."""
    out = []
    pos = 0
    pattern = re.compile(r"\\qcmoucourt\b")
    n = len(text)
    while True:
        m = pattern.search(text, pos)
        if not m:
            out.append(text[pos:])
            break
        out.append(text[pos : m.start()])
        idx = m.end()
        while idx < n and text[idx].isspace():
            idx += 1
        arg1, idx1 = _extract_braced_arg(text, idx)
        if arg1 is None:
            out.append(text[m.start() : m.end()])
            pos = m.end()
            continue
        while idx1 < n and text[idx1].isspace():
            idx1 += 1
        arg2, idx2 = _extract_braced_arg(text, idx1)
        if arg2 is None:
            out.append(text[m.start() : idx1])
            pos = idx1
            continue
        out.append(arg2 if short_answer_mode else arg1)
        pos = idx2
    return "".join(out)


def _strip_macro_calls(text, macro_name, optional_arg=False):
    """Supprime toutes les invocations `\\macro_name[...]{...}` du texte."""
    matches = _find_macro_args(text, macro_name, optional_arg=optional_arg)
    if not matches:
        return text
    out = []
    last = 0
    for _arg, start, end in matches:
        out.append(text[last:start])
        last = end
    out.append(text[last:])
    return "".join(out)


def _extract_elements_from_tex(tex_code):
    """Extrait tous les blocs `\\element{groupe}{contenu}` de `source.tex`."""
    elements = []
    pattern = re.compile(r"\\element\s*\{")
    pos = 0
    n = len(tex_code)
    while True:
        m = pattern.search(tex_code, pos)
        if not m:
            break
        grp, idx = _extract_braced_arg(tex_code, m.end() - 1)
        if grp is None:
            pos = m.end()
            continue
        while idx < n and tex_code[idx].isspace():
            idx += 1
        body, next_idx = _extract_braced_arg(tex_code, idx)
        if body is None:
            pos = idx
            continue
        elements.append((grp.strip(), body))
        pos = next_idx
    return elements


def _parse_question_block(group_name, body, short_answer_mode=False, answer_key=None):
    """Parse le contenu d'un `\\element{...}{...}` en dictionnaire de question structuré."""
    m_q = re.search(
        r"\\begin\{(question(?:mult)?)\}\{([^}]+)\}([\s\S]*?)\\end\{\1\}",
        body,
    )
    if not m_q:
        return None

    qtype = m_q.group(1)
    qid = m_q.group(2).strip()
    q_inner = m_q.group(3)

    snippet_path = ""
    m_snip = re.search(r"\\renewcommand\{\\snippetpath\}\{([^}]+)\}", body)
    if m_snip:
        snippet_path = m_snip.group(1).strip()

    # Extraction des choix QCM (bonne(s) et mauvaise(s) réponses)
    correct_choices = [arg.strip() for arg, _, _ in _find_macro_args(q_inner, "correctchoice")]
    wrong_choices = [arg.strip() for arg, _, _ in _find_macro_args(q_inner, "wrongchoice")]

    # Extraction d'une éventuelle macro \reponsecourte[...]{...}
    short_matches = _find_macro_args(q_inner, "reponsecourte", optional_arg=True)
    short_answer_tex = short_matches[0][0].strip() if short_matches else ""
    if not short_answer_tex and correct_choices:
        short_answer_tex = correct_choices[0]

    # Surcharge par answer_key.json si le professeur a corrigé la réponse attendue
    if isinstance(answer_key, dict) and qid in answer_key:
        ak_entry = answer_key[qid]
        if isinstance(ak_entry, dict):
            ak_ans = (ak_entry.get("expected_latex") or ak_entry.get("expected") or "").strip()
            if ak_ans:
                short_answer_tex = ak_ans
        elif isinstance(ak_entry, str) and ak_entry.strip():
            short_answer_tex = ak_entry.strip()

    # Nettoyage de l'énoncé (retrait du bloc choices, de \reponsecourte et des tags commentaires)
    stmt = re.sub(
        r"\\begin\{choices(?:horiz)?\}[\s\S]*?\\end\{choices(?:horiz)?\}",
        "",
        q_inner,
    )
    stmt = _strip_macro_calls(stmt, "reponsecourte", optional_arg=True)
    stmt = re.sub(r"^\s*%\s*(?:short-ok|qcm-only|format:\S+).*$", "", stmt, flags=re.MULTILINE)
    stmt = _resolve_qcmoucourt(stmt, short_answer_mode=short_answer_mode).strip()

    expected_answers = [short_answer_tex] if short_answer_mode else (correct_choices or ([short_answer_tex] if short_answer_tex else []))

    return {
        "qid": qid,
        "group": group_name,
        "qtype": qtype,
        "is_multi": qtype == "questionmult",
        "is_short": bool(short_answer_mode or (short_matches and not correct_choices)),
        "statement_tex": stmt,
        "correct_choices": correct_choices,
        "wrong_choices": wrong_choices,
        "expected_answers": [a for a in expected_answers if a],
        "snippet_path": snippet_path,
    }


def _read_layout_order(layout_path):
    """Lit `layout.csv` et retourne `{copy_id_int: [qid1, qid2, ...]}` dans l'ordre d'apparition."""
    if not layout_path or not os.path.exists(layout_path):
        return {}
    by_copy = {}
    try:
        with open(layout_path, "r", encoding="utf-8", errors="ignore") as f:
            reader = csv.DictReader(f, delimiter=";")
            for row in reader:
                qid = (row.get("qid") or "").strip()
                if not qid or qid == "NAMEFIELD":
                    continue
                try:
                    copy_num = int(row.get("copy") or 0)
                except ValueError:
                    copy_num = 0
                lst = by_copy.setdefault(copy_num, [])
                if qid not in lst:
                    lst.append(qid)
    except OSError as exc:
        logger.warning("Lecture layout.csv (%s) impossible : %s", layout_path, exc)
    return by_copy


def _detect_tex_def(tex_code, macro_name, default=""):
    """Détecte la valeur d'une macro définie via `\\providecommand`, `\\newcommand`, `\\renewcommand` ou `\\def`."""
    pat = re.compile(
        rf"\\(?:(?:provide|(?:re)?new)command\*?\s*\{{\\{re.escape(macro_name)}\}}|def\s*\\{re.escape(macro_name)})\s*\{{([^}}]*)\}}"
    )
    matches = list(pat.finditer(tex_code))
    return matches[-1].group(1).strip() if matches else default


def extract_evaluation_questions(eval_dir):
    """Extrait les métadonnées et toutes les questions d'une évaluation archivée.

    Retourne un dictionnaire :
    ```python
    {
        "eval_dir": str,
        "classe": str,
        "subject": str,
        "level": str,
        "date": str,
        "two_versions": bool,
        "short_answer_mode": bool,
        "sections": [
            {"label": "Sujet A" | "Sujet B" | "", "questions": [dict, ...]},
            ...
        ],
    }
    ```
    """
    source_path = os.path.join(eval_dir, "source.tex")
    if not os.path.exists(source_path):
        raise FileNotFoundError(f"Fichier source.tex introuvable dans {eval_dir}")

    with open(source_path, "r", encoding="utf-8", errors="replace") as f:
        tex_code = f.read()

    meta = {}
    meta_path = os.path.join(eval_dir, "meta.json")
    if os.path.exists(meta_path):
        try:
            with open(meta_path, "r", encoding="utf-8") as mf:
                meta = json.load(mf)
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Lecture meta.json (%s) impossible : %s", meta_path, exc)

    answer_key = {}
    ak_path = os.path.join(eval_dir, "answer_key.json")
    if os.path.exists(ak_path):
        try:
            with open(ak_path, "r", encoding="utf-8") as akf:
                answer_key = json.load(akf)
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Lecture answer_key.json (%s) impossible : %s", ak_path, exc)

    two_versions = _detect_tex_def(tex_code, "twoversions", "0") == "1"
    short_answer_mode = _detect_tex_def(tex_code, "shortanswermode", "0") == "1"
    classe = meta.get("classe") or _detect_tex_def(tex_code, "targetclasse", "Classe")
    subject = meta.get("subject") or _detect_tex_def(tex_code, "targetsubject", "Évaluation")
    level = meta.get("level") or ""
    date_str = meta.get("date") or datetime.now().strftime("%Y-%m-%d")

    elements = _extract_elements_from_tex(tex_code)
    parsed_list = []
    by_qid = {}
    for grp, body in elements:
        q = _parse_question_block(grp, body, short_answer_mode=short_answer_mode, answer_key=answer_key)
        if q and q["qid"] not in by_qid:
            by_qid[q["qid"]] = q
            parsed_list.append(q)

    if not parsed_list:
        raise ValueError("Aucune question n'a pu être extraite de source.tex.")

    layout_by_copy = _read_layout_order(os.path.join(eval_dir, "layout.csv"))
    sections = []

    if two_versions:
        # Sujet A = copie impaire (1), Sujet B = copie paire (2)
        order_a = layout_by_copy.get(1, [])
        order_b = layout_by_copy.get(2, [])

        q_a = []
        seen_a = set()
        for qid in order_a:
            if qid in by_qid and qid not in seen_a:
                q_a.append(by_qid[qid])
                seen_a.add(qid)
        for q in parsed_list:
            if q["qid"] not in seen_a and (q["group"].endswith("-A") or q["qid"].endswith("-A")):
                q_a.append(q)
                seen_a.add(q["qid"])

        q_b = []
        seen_b = set()
        for qid in order_b:
            if qid in by_qid and qid not in seen_b:
                q_b.append(by_qid[qid])
                seen_b.add(qid)
        for q in parsed_list:
            if q["qid"] not in seen_b and (q["group"].endswith("-B") or q["qid"].endswith("-B")):
                q_b.append(q)
                seen_b.add(q["qid"])

        if q_a:
            sections.append({"label": "Sujet A", "questions": q_a})
        if q_b:
            sections.append({"label": "Sujet B", "questions": q_b})
        if not sections:
            sections.append({"label": "", "questions": parsed_list})
    else:
        ordered = []
        seen = set()
        if layout_by_copy:
            for copy_num in sorted(layout_by_copy):
                for qid in layout_by_copy[copy_num]:
                    if qid in by_qid and qid not in seen:
                        ordered.append(by_qid[qid])
                        seen.add(qid)
        if not ordered:
            ordered = parsed_list
        sections.append({"label": "", "questions": ordered})

    return {
        "eval_dir": eval_dir,
        "classe": classe,
        "subject": subject,
        "level": level,
        "date": date_str,
        "two_versions": two_versions,
        "short_answer_mode": short_answer_mode,
        "sections": sections,
    }


def find_active_evaluation_dir(base_dir, classe, subject, last_eval_dir=None):
    """Retrouve le dossier d'évaluation le plus récent pour `(classe, subject)`."""
    if last_eval_dir and os.path.exists(last_eval_dir):
        meta_p = os.path.join(last_eval_dir, "meta.json")
        if os.path.exists(meta_p) and os.path.exists(os.path.join(last_eval_dir, "source.tex")):
            try:
                with open(meta_p, "r", encoding="utf-8") as mf:
                    m = json.load(mf)
                if m.get("classe") == classe and m.get("subject") == subject:
                    return last_eval_dir
            except (OSError, json.JSONDecodeError) as exc:
                logger.warning("Lecture meta.json (%s) impossible : %s", meta_p, exc)

    class_eval_dir = os.path.join(base_dir, "evaluations", classe)
    if os.path.isdir(class_eval_dir):
        candidates = []
        for d in os.listdir(class_eval_dir):
            full_d = os.path.join(class_eval_dir, d)
            meta_p = os.path.join(full_d, "meta.json")
            if os.path.isdir(full_d) and os.path.exists(meta_p) and os.path.exists(os.path.join(full_d, "source.tex")):
                try:
                    with open(meta_p, "r", encoding="utf-8") as mf:
                        m = json.load(mf)
                    if m.get("classe") == classe and m.get("subject") == subject:
                        created_at = m.get("created_at") or str(os.path.getmtime(full_d))
                        candidates.append((created_at, full_d))
                except (OSError, json.JSONDecodeError) as exc:
                    logger.warning("Lecture meta.json (%s) ignorée : %s", meta_p, exc)
        if candidates:
            candidates.sort(key=lambda item: item[0], reverse=True)
            return candidates[0][1]
    return None


# ---------------------------------------------------------------------------
# Construction du prompt IA et parsing de la réponse
# ---------------------------------------------------------------------------
def build_detailed_solution_prompt(
    eval_data,
    *,
    detail_level="standard",
    include_tips=True,
    explain_distractors=False,
    custom_instructions="",
):
    """Construit le prompt pédagogique envoyé à l'IA pour rédiger le corrigé détaillé."""
    level = eval_data.get("level") or "lycée"
    subject = eval_data.get("subject") or "Mathématiques"
    short_mode = bool(eval_data.get("short_answer_mode"))

    detail_guides = {
        "concis": (
            "Niveau de détail : CONCIS. Donne les étapes essentielles en 2 à 4 lignes "
            "maximum par question, sans blabla inutile."
        ),
        "standard": (
            "Niveau de détail : STANDARD. Rédige une démarche claire, structurée étape "
            "par étape, accessible à un élève qui révise seul depuis Pronote."
        ),
        "approfondi": (
            "Niveau de détail : APPROFONDI. Rédige une explication très pédagogique en "
            "rappelant la formule ou propriété du cours utilisée avant d'appliquer le calcul."
        ),
    }
    detail_text = detail_guides.get(detail_level, detail_guides["standard"])

    tip_instruction = (
        "Remplis la balise <<<METHODE>>> avec un court encadré « Méthode / À retenir » ou « Piège fréquent » "
        "(1 à 2 phrases max) dès que c'est utile pour l'élève ; laisse-la vide si la question est triviale."
        if include_tips
        else "Laisse la balise <<<METHODE>>> vide."
    )

    distractor_instruction = (
        "Pour les questions QCM, remplis <<<PIEGE_QCM>>> en expliquant brièvement (1 phrase par piège utile) "
        "pourquoi les autres propositions sont fausses."
        if (explain_distractors and not short_mode)
        else "Laisse la balise <<<PIEGE_QCM>>> vide."
    )

    custom_block = ""
    if (custom_instructions or "").strip():
        custom_block = f"\nCONSIGNES PARTICULIÈRES DE L'ENSEIGNANT :\n{custom_instructions.strip()}\n"

    questions_blocks = []
    for sec in eval_data.get("sections", []):
        sec_label = sec.get("label") or "Sujet unique"
        for idx, q in enumerate(sec.get("questions", []), 1):
            q_mode = (
                "Réponse courte"
                if q.get("is_short")
                else ("QCM à réponses multiples" if q.get("is_multi") else "QCM à réponse unique")
            )
            exp_str = " ; ".join(q.get("expected_answers") or []) or "(non précisée)"
            block_lines = [
                f"--- [{sec_label}] Question {idx} | ID={q['qid']} | Format={q_mode} ---",
                f"Énoncé LaTeX :\n{q['statement_tex']}",
                f"Bonne(s) réponse(s) attendue(s) : {exp_str}",
            ]
            if not short_mode and q.get("wrong_choices"):
                block_lines.append("Mauvais choix (distracteurs) : " + " | ".join(q["wrong_choices"]))
            questions_blocks.append("\n".join(block_lines))

    questions_dump = "\n\n".join(questions_blocks)

    return f"""Agis en tant qu'enseignant expert de lycée en {subject} (niveau {level}).
Tu dois rédiger un CORRIGÉ DÉTAILLÉ pédagogique destiné à être publié sur Pronote pour les élèves.

{detail_text}
{tip_instruction}
{distractor_instruction}
{custom_block}
RÈGLES STRICTES DE RÉDACTION & LATEX :
1. Rédige en français clair, bienveillant et rigoureux, adapté au niveau {level}.
2. Utilise du LaTeX standard compatible `pdflatex` (`$...$`, `\\[ ... \\]`, `\\begin{{aligned}}...\\end{{aligned}}`, `\\dfrac`, `\\times`, `\\text{{...}}`, `\\texttt{{...}}`, `\\begin{{itemize}}...\\end{{itemize}}`).
3. INTERDICTION STRICTE d'utiliser `\\documentclass`, `\\begin{{document}}`, `\\usepackage`, `\\verb`, `\\lstinline`, `\\begin{{verbatim}}`, `\\begin{{lstlisting}}`, ou du Markdown (`**gras**`, `` `code` ``, ```). Utilise `\\textbf{{...}}` et `\\texttt{{...}}` à la place.
4. Ne recopie PAS l'énoncé de la question (il est déjà affiché automatiquement au-dessus de ta correction).
5. Assure-toi que chaque calcul conduit exactement à la bonne réponse attendue indiquée.
6. N'utilise AUCUN outil externe, terminal ou recherche de fichier.

FORMAT DE SORTIE OBLIGATOIRE (RESPECTER EXACTEMENT CES BALISES POUR CHAQUE ID) :
Pour CHAQUE question listée ci-dessous, produis exactement un bloc :

<<<QUESTION id="ID_EXACT">>>
<<<REPONSE>>>
Réponse finale concise en LaTeX (ex: $11$ ou $-2$)
<<<DEMARCHE>>>
Démarche détaillée étape par étape en LaTeX...
<<<METHODE>>>
Conseil méthode ou piège fréquent (ou vide)
<<<PIEGE_QCM>>>
Explication des distracteurs QCM (ou vide)
<<<END_QUESTION>>>

LISTE DES QUESTIONS À CORRIGER :

{questions_dump}
""".strip()


def _wrap_bare_aligned(text):
    """Encadre tout `\\begin{aligned}...\\end{aligned}` hors mode math dans `\\[ ... \\]`."""
    out = []
    pos = 0
    pat = re.compile(r"\\begin\{aligned\}[\s\S]*?\\end\{aligned\}")
    for m in pat.finditer(text):
        before = text[pos : m.start()]
        out.append(before)
        # Vérifie si le bloc est déjà dans un environnement math affiché (\[ ... \] ou $$ ... $$ ou equation)
        prefix_all = "".join(out)
        in_display = (
            prefix_all.rfind(r"\[") > prefix_all.rfind(r"\]")
            or prefix_all.count("$$") % 2 == 1
            or prefix_all.rfind(r"\begin{equation") > prefix_all.rfind(r"\end{equation")
            or prefix_all.rfind(r"\begin{gather") > prefix_all.rfind(r"\end{gather")
        )
        if in_display:
            out.append(m.group(0))
        else:
            out.append("\\[\n" + m.group(0) + "\n\\]")
        pos = m.end()
    out.append(text[pos:])
    return "".join(out)


def _clean_ai_latex_fragment(text, *, strip_tip_prefix=False):
    """Nettoie un fragment LaTeX renvoyé par l'IA (retire les reliquats Markdown éventuels)."""
    out = (text or "").strip()
    if not out:
        return ""
    # Convertir un éventuel **gras** Markdown oublié en \textbf{...}
    out = re.sub(r"\*\*([^\n*]+?)\*\*", r"\\textbf{\1}", out)
    # Convertir un éventuel `code` inline oublié en \texttt{...}
    out = re.sub(r"`([^`\n]+?)`", r"\\texttt{\1}", out)
    out = _wrap_bare_aligned(out)
    out = sanitize_latex_code(out)
    if strip_tip_prefix:
        tip_words = r"(?:Méthode|À retenir|Point de vigilance|Piège fréquent|Piège|Astuce|Conseil)"
        tip_phrase = rf"{tip_words}(?:\s*(?:/|et|-)\s*{tip_words})*"
        # Cas 1 : \textbf{Méthode / À retenir :} ... (retire le bloc entier, accolades comprises)
        out = re.sub(
            rf"^\\textbf\{{\s*{tip_phrase}\s*:?\s*\}}\s*:?\s*",
            "",
            out,
            flags=re.IGNORECASE,
        )
        # Cas 2 : texte nu « Méthode / À retenir : ... »
        out = re.sub(
            rf"^{tip_phrase}\s*:\s*",
            "",
            out,
            flags=re.IGNORECASE,
        )
    return out.strip()


def parse_detailed_solutions_response(raw_text):
    """Parse la réponse balisée `<<<QUESTION id="...">>> ... <<<END_QUESTION>>>`.

    Tolère les variations courantes des LLM : 2 ou 3 chevrons (`<<` / `<<<`, `>>` / `>>>`),
    accents sur les balises (`RÉPONSE`, `DÉMARCHE`, `MÉTHODE`, `PIÈGE_QCM`), ou omission
    de `<<<END_QUESTION>>>` sur le dernier bloc.

    Retourne `{qid: {"answer": str, "steps": str, "tip": str, "distractors": str}}`.
    """
    solutions = {}
    if not raw_text:
        return solutions

    header_re = re.compile(
        r'<{2,3}\s*QUESTION\s+id\s*[:=]\s*["\']?([^"\'>\s]+)["\']?\s*>{2,3}',
        re.IGNORECASE,
    )
    end_re = re.compile(r"<{2,3}\s*END_QUESTION\s*>{2,3}", re.IGNORECASE)
    any_tag = r"<{2,3}\s*(?:R[EÉ]PONSE|D[EÉ]MARCHE|M[EÉ]THODE|PI[EÈ]GE_QCM|END_QUESTION)\s*>{2,3}"

    matches = list(header_re.finditer(raw_text))
    for i, m in enumerate(matches):
        qid = m.group(1).strip()
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(raw_text)
        chunk = raw_text[start:end]
        m_end = end_re.search(chunk)
        if m_end:
            chunk = chunk[: m_end.start()]

        def _extract_tag(tag_pattern, strip_tip=False):
            pat = re.compile(
                rf"<{{2,3}}\s*{tag_pattern}\s*>{{2,3}}([\s\S]*?)(?={any_tag}|$)",
                re.IGNORECASE,
            )
            mt = pat.search(chunk)
            return _clean_ai_latex_fragment(mt.group(1), strip_tip_prefix=strip_tip) if mt else ""

        solutions[qid] = {
            "answer": _extract_tag(r"R[EÉ]PONSE"),
            "steps": _extract_tag(r"D[EÉ]MARCHE"),
            "tip": _extract_tag(r"M[EÉ]THODE", strip_tip=True),
            "distractors": _extract_tag(r"PI[EÈ]GE_QCM"),
        }

    return solutions


# ---------------------------------------------------------------------------
# Génération du document LaTeX A4 (Pronote) & compilation isolée
# ---------------------------------------------------------------------------
def _escape_tex_text(text):
    return (
        str(text or "")
        .replace("\\", r"\textbackslash{}")
        .replace("_", r"\_")
        .replace("&", r"\&")
        .replace("%", r"\%")
        .replace("#", r"\#")
        .replace("$", r"\$")
    )


def _format_date_fr(date_str):
    s = (date_str or "").strip()
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})$", s)
    if m:
        return f"{m.group(3)}/{m.group(2)}/{m.group(1)}"
    return s or datetime.now().strftime("%d/%m/%Y")


def _balance_inline_math(text):
    """Referme un `$` inline orphelin (ex. typo `$P \\times 1{,}44` dans un ancien source.tex)."""
    s = (text or "").strip()
    if not s:
        return s
    # Retire les \$ échappés et les $$ d'affichage avant de compter les $ simples
    cleaned = re.sub(r"\\\$", "", s)
    cleaned = cleaned.replace("$$", "")
    if cleaned.count("$") % 2 == 1:
        return s + "$"
    return s


def _format_choices_tex(question):
    """Affiche les propositions d'un QCM en indiquant la ou les bonnes réponses."""
    correct = question.get("correct_choices") or []
    wrong = question.get("wrong_choices") or []
    if not correct and not wrong:
        return ""

    items = []
    for c in correct:
        safe_c = _balance_inline_math(c)
        items.append(rf"\item[\textcolor{{corrGreen}}{{\bfseries\checkmark}}] {{\bfseries {safe_c}}}")
    for w in wrong:
        safe_w = _balance_inline_math(w)
        items.append(rf"\item[\textcolor{{black!45}}{{$\circ$}}] {safe_w}")
    return (
        "\\begin{itemize}[leftmargin=1.6em, itemsep=1pt, topsep=3pt, parsep=0pt]\n"
        + "\n".join(items)
        + "\n\\end{itemize}"
    )


def build_detailed_solution_tex(eval_data, solutions_by_qid, *, title_override="", include_choices=True):
    """Assemble le fichier `.tex` complet du corrigé détaillé A4 pour Pronote."""
    classe = _escape_tex_text(eval_data.get("classe") or "Classe")
    subject = _escape_tex_text(eval_data.get("subject") or "Évaluation")
    level = _escape_tex_text(eval_data.get("level") or "")
    date_fr = _escape_tex_text(_format_date_fr(eval_data.get("date")))
    short_mode = bool(eval_data.get("short_answer_mode"))
    two_versions = bool(eval_data.get("two_versions"))

    main_title = _escape_tex_text(title_override) if title_override else f"Corrigé détaillé — {subject}"
    subtitle_parts = [f"Classe : \\textbf{{{classe}}}"]
    if level:
        subtitle_parts.append(f"Niveau : \\textbf{{{level}}}")
    subtitle_parts.append(f"Date : \\textbf{{{date_fr}}}")
    if two_versions:
        subtitle_parts.append("\\textbf{Sujets A \\& B}")
    subtitle_line = " \\quad|\\quad ".join(subtitle_parts)

    qcmoucourt_def = r"\renewcommand{\qcmoucourt}[2]{#2}" if short_mode else r"\renewcommand{\qcmoucourt}[2]{#1}"

    body_parts = []
    sections = eval_data.get("sections") or []
    for sec_idx, sec in enumerate(sections):
        sec_label = (sec.get("label") or "").strip()
        if sec_label:
            if sec_idx > 0:
                body_parts.append("\\newpage\n")
            body_parts.append(
                rf"""\begin{{tcolorbox}}[colback=corrBlue!8, colframe=corrBlue, arc=2mm, boxrule=0.8pt, left=8pt, right=8pt, top=5pt, bottom=5pt]
  {{\large\bfseries\color{{corrBlue}} {_escape_tex_text(sec_label)}}}
\end{{tcolorbox}}
\vspace{{0.4ex}}"""
            )

        for q_num, q in enumerate(sec.get("questions") or [], 1):
            qid = q["qid"]
            sol = (solutions_by_qid or {}).get(qid) or {}

            badge = " \\hfill {\\footnotesize\\itshape (Plusieurs réponses possibles)}" if q.get("is_multi") else ""
            q_header = f"Question {q_num}{badge}"

            stmt = _balance_inline_math(q.get("statement_tex") or "")
            if q.get("snippet_path"):
                stmt = rf"{{\renewcommand{{\snippetpath}}{{{q['snippet_path']}}}{stmt}}}"

            choices_block = ""
            if include_choices and not short_mode and not q.get("is_short"):
                choices_block = _format_choices_tex(q)

            ans_tex = _balance_inline_math(sol.get("answer") or " ; ".join(q.get("expected_answers") or []))
            steps_tex = sol.get("steps") or r"\textit{Démarche non renseignée.}"
            tip_tex = sol.get("tip") or ""
            dist_tex = sol.get("distractors") or ""

            card_lines = [
                rf"\begin{{tcolorbox}}[breakable, enhanced, colback=white, colframe=corrBlue!55, colbacktitle=corrBlue!10, coltitle=corrBlue!90!black, fonttitle=\bfseries, title={{{q_header}}}, arc=2mm, boxrule=0.6pt, top=6pt, bottom=6pt, left=8pt, right=8pt, before skip=8pt, after skip=8pt]",
                stmt,
            ]
            if choices_block:
                card_lines.append(choices_block)
            card_lines.append(r"\tcblower")
            if ans_tex:
                card_lines.append(
                    rf"\noindent\colorbox{{corrGreen!12}}{{\strut\hspace{{3pt}}\textcolor{{corrGreen}}{{\bfseries Réponse :}} {ans_tex}\hspace{{3pt}}}}\par\vspace{{0.7ex}}"
                )
            card_lines.append(r"\noindent{\bfseries\color{corrBlue!85!black} Démarche :}\par\vspace{0.3ex}")
            card_lines.append(steps_tex)

            if tip_tex:
                card_lines.append(
                    rf"""\vspace{{0.8ex}}
\begin{{tcolorbox}}[colback=corrAmber!10, colframe=corrAmber!80!black, arc=1.5mm, boxrule=0.5pt, left=6pt, right=6pt, top=4pt, bottom=4pt]
  \textbf{{\color{{corrAmber!75!black}} Méthode / Point de vigilance :}} {tip_tex}
\end{{tcolorbox}}"""
                )

            if dist_tex:
                card_lines.append(
                    rf"""\vspace{{0.6ex}}
{{\small\color{{black!75}}\textbf{{Autres propositions :}} {dist_tex}}}"""
                )

            card_lines.append(r"\end{tcolorbox}")
            body_parts.append("\n".join(card_lines))

    body_tex = "\n\n".join(body_parts)

    return rf"""\documentclass[a4paper,11pt]{{article}}
\input{{src/preamble.tex}}
\usepackage{{tcolorbox}}
\tcbuselibrary{{skins,breakable}}
\usepackage{{enumitem}}
\usepackage{{fancyhdr}}
\usepackage[hidelinks]{{hyperref}}

\geometry{{a4paper, hmargin=1.6cm, top=1.8cm, bottom=1.9cm, headheight=14pt}}
\setlength{{\parindent}}{{0pt}}

% Couleurs pédagogiques sobres et lisibles à l'écran comme à l'impression
\definecolor{{corrBlue}}{{RGB}}{{21, 101, 192}}
\definecolor{{corrGreen}}{{RGB}}{{27, 120, 55}}
\definecolor{{corrAmber}}{{RGB}}{{194, 120, 3}}

% Macros de compatibilité avec la banque AMC
{qcmoucourt_def}
\renewcommand{{\reponsecourte}}[2][15mm]{{}}

% En-tête et pied de page
\pagestyle{{fancy}}
\fancyhf{{}}
\renewcommand{{\headrulewidth}}{{0pt}}
\fancyfoot[L]{{\footnotesize\color{{black!60}} Corrigé détaillé — {subject} ({classe})}}
\fancyfoot[R]{{\footnotesize\color{{black!60}} Page \thepage}}

\begin{{document}}

\begin{{tcolorbox}}[colback=corrBlue!6, colframe=corrBlue, arc=2.5mm, boxrule=1pt, left=10pt, right=10pt, top=8pt, bottom=8pt]
  \begin{{center}}
    {{\Large\bfseries\color{{corrBlue}} {main_title}}}\\[0.5ex]
    {{\normalsize {subtitle_line}}}
  \end{{center}}
\end{{tcolorbox}}
\vspace{{0.6ex}}

{body_tex}

\end{{document}}
"""


def _split_eval_into_batches(eval_data, batch_size):
    """Découpe les questions de `eval_data` en sous-lots de `batch_size` questions max."""
    flat = []
    for sec in eval_data.get("sections") or []:
        sec_label = sec.get("label") or ""
        for q in sec.get("questions") or []:
            flat.append((sec_label, q))

    if len(flat) <= batch_size:
        return [eval_data]

    batches = []
    for i in range(0, len(flat), batch_size):
        chunk = flat[i : i + batch_size]
        sec_map = []
        for lbl, q in chunk:
            if sec_map and sec_map[-1]["label"] == lbl:
                sec_map[-1]["questions"].append(q)
            else:
                sec_map.append({"label": lbl, "questions": [q]})
        batch_data = dict(eval_data)
        batch_data["sections"] = sec_map
        batches.append(batch_data)
    return batches


def _filter_eval_by_qids(eval_data, target_qids):
    """Construit une copie de `eval_data` ne contenant que les questions dont l'ID est dans `target_qids`."""
    wanted = set(target_qids)
    new_sections = []
    for sec in eval_data.get("sections") or []:
        kept = [q for q in (sec.get("questions") or []) if q["qid"] in wanted]
        if kept:
            new_sections.append({"label": sec.get("label") or "", "questions": kept})
    out = dict(eval_data)
    out["sections"] = new_sections
    return out


def generate_detailed_solution_tex(
    eval_dir,
    *,
    engine="auto",
    agy_model=None,
    detail_level="standard",
    include_tips=True,
    explain_distractors=False,
    custom_instructions="",
    timeout_seconds=180,
    batch_size=None,
    max_workers=None,
    on_status_callback=None,
):
    """Pipeline complet : extraction -> appels IA (lots parallèles + rattrapage auto) -> `.tex` A4.

    Retourne un dictionnaire :
    `{"tex_code": str, "eval_data": dict, "solutions": dict, "engine_info": str, "missing_qids": list}`
    """
    if on_status_callback:
        on_status_callback("Extraction des questions exactes de l'évaluation...")
    eval_data = extract_evaluation_questions(eval_dir)

    all_qids = [
        q["qid"]
        for sec in eval_data["sections"]
        for q in sec["questions"]
    ]

    if engine == "albert" and not agy_model:
        agy_model = config.albert_code_model()

    # Lots parallèles : plus rapide et évite les blocages longs d'un seul gros appel
    if batch_size is None:
        batch_size = 4 if engine == "albert" else 8
    if max_workers is None:
        max_workers = 2

    batches = _split_eval_into_batches(eval_data, max(1, int(batch_size)))
    total_batches = len(batches)
    # Sur Albert en lots, un lot sain répond en 5-25 s : borner à 55 s pour réessayer vite si un slot fige
    batch_timeout = min(timeout_seconds, 55) if (engine == "albert" and total_batches > 1) else timeout_seconds

    def _run_batch(b_data, *, model_override=None, timeout_override=None):
        prompt = build_detailed_solution_prompt(
            b_data,
            detail_level=detail_level,
            include_tips=include_tips,
            explain_distractors=explain_distractors,
            custom_instructions=custom_instructions,
        )
        return run_unified_ai_generation(
            prompt,
            engine=engine,
            agy_model=model_override or agy_model,
            timeout_seconds=timeout_override or batch_timeout,
            on_status_callback=(on_status_callback if total_batches == 1 and not model_override else None),
        )

    solutions = {}
    engine_info = ""
    raw_samples = []
    errors = []

    if total_batches == 1:
        if on_status_callback:
            on_status_callback(f"Rédaction du corrigé détaillé par l'IA ({len(all_qids)} question(s))...")
        raw_response, engine_info = _run_batch(batches[0])
        raw_samples.append(raw_response)
        solutions.update(parse_detailed_solutions_response(raw_response))
    else:
        if on_status_callback:
            on_status_callback(
                f"Rédaction IA en parallèle : {len(all_qids)} questions en {total_batches} lots..."
            )
        done_batches = 0
        workers = min(max(1, int(max_workers)), total_batches)
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(_run_batch, b) for b in batches]
            for fut in as_completed(futures):
                done_batches += 1
                try:
                    raw_resp, eng_inf = fut.result()
                    if eng_inf:
                        engine_info = eng_inf
                    raw_samples.append(raw_resp)
                    solutions.update(parse_detailed_solutions_response(raw_resp))
                except Exception as exc:
                    logger.warning("Lot corrigé détaillé échoué : %s", exc)
                    errors.append(exc)
                if on_status_callback:
                    on_status_callback(
                        f"Rédaction IA : lot {done_batches}/{total_batches} terminé "
                        f"({len(solutions)}/{len(all_qids)} questions)..."
                    )

    # Passe de rattrapage automatique pour les questions manquantes (lot expiré ou question sautée)
    missing_qids = [qid for qid in all_qids if qid not in solutions]
    if missing_qids and (solutions or errors):
        retry_batches = _split_eval_into_batches(
            _filter_eval_by_qids(eval_data, missing_qids),
            max(1, int(batch_size)),
        )
        # Sur Albert, si openweight-code a expiré, basculer le rattrapage sur openweight-large (ou inversement)
        fallback_model = None
        if engine == "albert" and errors:
            alt = config.albert_generation_model()
            if alt and alt != agy_model:
                fallback_model = alt
        if on_status_callback:
            on_status_callback(
                f"Rattrapage automatique de {len(missing_qids)} question(s) manquante(s)..."
            )
        for rb in retry_batches:
            try:
                raw_resp, eng_inf = _run_batch(rb, model_override=fallback_model, timeout_override=min(timeout_seconds, 90))
                if eng_inf and not engine_info:
                    engine_info = eng_inf
                raw_samples.append(raw_resp)
                solutions.update(parse_detailed_solutions_response(raw_resp))
            except Exception as exc:
                logger.warning("Rattrapage corrigé détaillé échoué : %s", exc)
                errors.append(exc)

    if not solutions and errors:
        raise errors[0]

    if not solutions:
        preview = (raw_samples[0] if raw_samples else "").strip()[:400]
        raise RuntimeError(
            f"L'IA ({engine_info}) a répondu mais aucune question n'a pu être extraite de sa réponse.\n\n"
            f"Aperçu de la réponse reçue :\n{preview}"
        )
    missing_qids = [qid for qid in all_qids if qid not in solutions]

    tex_code = build_detailed_solution_tex(eval_data, solutions)
    return {
        "tex_code": tex_code,
        "eval_data": eval_data,
        "solutions": solutions,
        "engine_info": engine_info,
        "missing_qids": missing_qids,
    }


def compile_detailed_solution_tex(base_dir, tex_code, eval_dir, classe, subject):
    """Compile `tex_code` dans un dossier temporaire isolé et archive le PDF + `.tex`.

    Retourne `{"pdf_path": str, "eval_pdf_path": str, "eval_tex_path": str, "pdf_name": str}`
    ou lève `RuntimeError` avec le log LaTeX en cas d'échec.
    """
    base_dir = os.path.abspath(base_dir)
    temp_dir = tempfile.mkdtemp(prefix="corrige_detaille_")
    from core.compiler import link_or_copy_dir, run_latex_compilation

    try:
        # Gabarits : src/ de base_dir (tests, mode historique) sinon celui de l'application
        src_p = os.path.join(base_dir, "src")
        if not os.path.isdir(src_p):
            src_p = os.fspath(code_root() / "src")
        if os.path.isdir(src_p):
            link_or_copy_dir(src_p, os.path.join(temp_dir, "src"))

        tex_file = os.path.join(temp_dir, "corrige_detaille.tex")
        with open(tex_file, "w", encoding="utf-8") as f:
            f.write(tex_code)

        cmd = ["pdflatex", "-no-shell-escape", "-interaction=nonstopmode", "-halt-on-error", "corrige_detaille.tex"]
        _rc1, _out1, err1 = run_latex_compilation(cmd, cwd=temp_dir, timeout=PDFLATEX_TIMEOUT_S)
        if "Timeout dépassé" in (err1 or ""):
            raise RuntimeError(
                f"Compilation du corrigé détaillé interrompue : délai de {PDFLATEX_TIMEOUT_S} s dépassé "
                "(variable AMC_PDFLATEX_TIMEOUT pour l'augmenter)."
            )
        rc2, out2, err2 = run_latex_compilation(cmd, cwd=temp_dir, timeout=PDFLATEX_TIMEOUT_S)
        if "Timeout dépassé" in (err2 or ""):
            raise RuntimeError(
                f"Compilation du corrigé détaillé interrompue : délai de {PDFLATEX_TIMEOUT_S} s dépassé "
                "(variable AMC_PDFLATEX_TIMEOUT pour l'augmenter)."
            )

        pdf_temp = os.path.join(temp_dir, "corrige_detaille.pdf")
        if rc2 != 0 or not os.path.exists(pdf_temp):
            log_p = os.path.join(temp_dir, "corrige_detaille.log")
            if os.path.exists(log_p):
                with open(log_p, "r", encoding="utf-8", errors="ignore") as lf:
                    err_log = lf.read()
            else:
                err_log = (out2 or "") + "\n" + (err2 or "")
            raise RuntimeError(err_log)

        safe_cls = re.sub(r"[^a-zA-Z0-9_-]+", "_", str(classe or "classe"))
        safe_subj = re.sub(r"[^a-zA-Z0-9_-]+", "_", str(subject or "matiere"))
        pdf_name = f"corrige_detaille_{safe_cls}_{safe_subj}.pdf"
        tex_name = f"corrige_detaille_{safe_cls}_{safe_subj}.tex"

        # Copie de consultation dans <espace de travail>/exports (plus rien à la racine)
        exports_dir = os.path.join(base_dir, "exports")
        os.makedirs(exports_dir, exist_ok=True)
        root_pdf = os.path.join(exports_dir, pdf_name)
        shutil.copy2(pdf_temp, root_pdf)

        eval_pdf = ""
        eval_tex = ""
        if eval_dir and os.path.isdir(eval_dir):
            eval_pdf = os.path.join(eval_dir, pdf_name)
            eval_tex = os.path.join(eval_dir, tex_name)
            shutil.copy2(pdf_temp, eval_pdf)
            with open(eval_tex, "w", encoding="utf-8") as f:
                f.write(tex_code)

        return {
            "pdf_path": root_pdf,
            "eval_pdf_path": eval_pdf,
            "eval_tex_path": eval_tex,
            "pdf_name": pdf_name,
        }
    finally:
        if os.path.exists(temp_dir):
            shutil.rmtree(temp_dir, ignore_errors=True)
