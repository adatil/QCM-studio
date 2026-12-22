# SPDX-License-Identifier: AGPL-3.0-or-later
"""Convertisseur LaTeX AMC MathALÉA (CoopMaths) → blocs ``\\element`` QCM Studio.

Normalise les exercices générés par MathALÉA (``qcmMono``, ``qcmMult``, ``AMCNum``, ``AMCOpen``)
pour les rendre compatibles avec ``core/qcm_engine.sty``, ``src/preamble.tex`` et ``utils/linter.py`` :

- réécriture de ``\\element{<theme>}`` (Règle 5 du linter) ;
- identifiants uniques conformes à ``core.question_model.validate_id`` (sans ``_``) ;
- conversion ``reponses`` / ``reponseshoriz`` / ``\\bonne`` / ``\\mauvaise`` → ``choices`` / ``\\correctchoice`` / ``\\wrongchoice`` ;
- conversion ``questionmultx`` + ``\\AMCnumericChoices`` et ``\\notation`` → ``\\reponsecourte{...}`` ;
- suppression propre (accolades équilibrées) de ``\\AMClabel{...}``, ``\\explain{...}``, ``\\lastchoices``, ``multicols`` ;
- attribution ``% origine: mathalea-coopmaths`` et ``% licence: CC-BY-SA-4.0``.
"""

from __future__ import annotations

import re
from typing import Any

from core.latex_engine import extract_balanced_block, latex_to_plain_display
from core.question_model import QuestionModelError, escape_text, validate_id

__all__ = [
    "AMCOPEN_PLACEHOLDER",
    "REF_RE",
    "convert_amc_tex",
    "forbidden_reason",
]

# Aligné sur ``core.ai_service._AI_FORBIDDEN_TEX_RE`` (E/S, redéfinitions, inclusions de fichiers)
# + ``\QuestionIndicative`` (réservé à QCM Studio) + notation hexadécimale TeX ``^^`` (contournement).
_FORBIDDEN_TEX_RE = re.compile(
    r"\\(?:input|include|includeonly|write|openout|openin|immediate|catcode|read|special|directlua"
    r"|usepackage|documentclass|def|gdef|edef|xdef|let|newcommand|renewcommand|providecommand"
    r"|snippetpath|codeSNT|lstinputlisting|includegraphics)(?![A-Za-z])"
    r"|\\(?:begin|end)\{document\}|\\QuestionIndicative\b|\^\^"
)
# Même grammaire que ``core.mathalea_client._REF_RE`` (référence d'exercice CoopMaths).
REF_RE = re.compile(r"^[A-Za-z0-9_.-]{1,60}$")
AMCOPEN_PLACEHOLDER = "Réponse attendue"
_QID_MAX = 120
_PLAIN_SPACING_RE = re.compile(r"\\[ ,;:!]")
_NUMERIC_RE = re.compile(r"^[-+]?\d+(?:[.,]\d+)?$")
_ELEMENT_START_RE = re.compile(r"\\element\s*\{")
_QUESTION_ENV_RE = re.compile(r"\\begin\{(question(?:multx|mult)?)\}\{([^{}]*)\}")
_MULTICOLS_BEGIN_RE = re.compile(r"\\begin\{multicols\}\{[^{}]*\}\s*")
_MULTICOLS_END_RE = re.compile(r"\\end\{multicols\}\s*")
_NOTATION_RE = re.compile(r"\\notation\s*\{")
_CHOICE_RE = re.compile(r"\\(correctchoice|wrongchoice)\s*\{")
_AMCNUM_RE = re.compile(r"\\AMCnumericChoices\s*\{")
_ENUM_BLOCK_RE = re.compile(r"\\begin\{enumerate\}(?:\[[^\]]*\])?([\s\S]*?)\\end\{enumerate\}")
_ENONCE_INDICATIVE_RE = re.compile(
    r"\\begin\{question\}\{[^{}]*\}\s*\\QuestionIndicative(?:\{\}|(?![A-Za-z]))\s*([\s\S]*?)\\end\{question\}"
)
_AMC_NO_NUM_RE = re.compile(r"\\def\\AMCbeginQuestion#1#2\{\}\s*(?:\\AMCquestionNumberfalse\b\s*)?")
_TIKZPICTURE_RE = re.compile(r"\\begin\{tikzpicture\}[\s\S]*?\\end\{tikzpicture\}")


def _norm_ws(s: str) -> str:
    return " ".join(str(s or "").split())
_DECIMALS_RE = re.compile(r"\bdecimals\s*=\s*(\d+)")
_TPOINT_START_RE = re.compile(r"\bTpoint\s*=\s*\{")
_HIGHLIGHT_RE = re.compile(r"\{\s*(?:\\bfseries\s*)?\\color(?:\[[^\]]*\])?\{[^{}]*\}")
_HTML_TAG_RE = re.compile(r"<[^>]+>")


def _extract_amcopen_answer(explain_tex: str) -> str:
    """Extrait la conclusion mise en évidence dans ``\\explain{...}`` pour un exercice AMCOpen."""
    if not explain_tex:
        return ""
    clean_src = _HTML_TAG_RE.sub("", explain_tex)
    has_tikz = bool(_TIKZPICTURE_RE.search(clean_src))
    clean_src = _TIKZPICTURE_RE.sub("", clean_src)
    candidates: list[str] = []
    pos = 0
    while pos < len(clean_src):
        m = _HIGHLIGHT_RE.search(clean_src, pos)
        if not m:
            break
        block, next_pos = extract_balanced_block(clean_src, m.start())
        if block is None or next_pos < 0:
            pos = m.end()
            continue
        inner = re.sub(r"\\bfseries\b|\\boldsymbol\b|\\color(?:\[[^\]]*\])?\{[^{}]*\}", "", block)
        plain = " ".join(latex_to_plain_display(inner).split()).strip(" .:")
        if plain:
            candidates.append(plain)
        pos = next_pos

    # Évite de renvoyer uniquement une lettre de QCM ("A", "B"...) s'il y a un texte plus riche avant.
    rich = [c for c in candidates if len(c) > 2]
    if rich:
        return rich[-1][:140]
    if candidates:
        return candidates[-1][:140]
    if has_tikz:
        return ""

    lines = [
        " ".join(ln.split()).strip()
        for ln in latex_to_plain_display(clean_src).splitlines()
        if ln.strip()
    ]
    return lines[-1][:140] if lines else ""


def forbidden_reason(tex: str) -> str | None:
    """Message d'erreur si ``tex`` contient une commande LaTeX interdite, sinon ``None``."""
    m = _FORBIDDEN_TEX_RE.search(str(tex or ""))
    return f"Commande LaTeX interdite détectée dans le bloc MathALÉA : {m.group(0)}" if m else None


def _escape_answer(plain: str) -> str:
    """Échappe une réponse en texte brut pour ``\\reponsecourte{...}`` (``% & # _ ^ { } ~ \\`` …)."""
    flat = " ".join(_PLAIN_SPACING_RE.sub(" ", str(plain or "")).split())
    return escape_text(flat)


def _extract_tpoint(opts: str) -> str:
    m = _TPOINT_START_RE.search(opts)
    if not m:
        return ""
    val, _ = extract_balanced_block(opts, m.end() - 1)
    return val or ""


def _extract_amc_numeric_choices(text: str) -> tuple[str, list[tuple[str, str]], list[int]]:
    """Supprime les appels ``\\AMCnumericChoices{val}{opts}``.

    Renvoie ``(texte nettoyé, [(val, opts)], [positions des coupures dans le texte nettoyé])``.
    """
    captured: list[tuple[str, str]] = []
    cuts: list[int] = []
    out: list[str] = []
    pos = 0
    while pos < len(text):
        m = _AMCNUM_RE.search(text, pos)
        if not m:
            out.append(text[pos:])
            break
        out.append(text[pos : m.start()])
        cur = m.end() - 1
        val, next1 = extract_balanced_block(text, cur)
        if val is None or next1 < 0:
            out.append(text[m.start() : m.end()])
            pos = m.end()
            continue
        opts, next2 = extract_balanced_block(text, next1)
        if opts is None or next2 < 0:
            out.append(text[m.start() : m.end()])
            pos = m.end()
            continue
        captured.append((val.strip(), opts.strip()))
        cuts.append(sum(len(chunk) for chunk in out))
        while next2 < len(text) and text[next2] in " \t":
            next2 += 1
        pos = next2
    return "".join(out), captured, cuts


def _strip_labels_near(text: str, cuts: list[int], words: tuple[str, ...], *, window: int = 60) -> str:
    """Retire les étiquettes ``words`` (ex. ``Base``/``Exposant``) uniquement au voisinage des champs."""
    spans: list[tuple[int, int]] = []
    for m in re.finditer(rf"\b(?:{'|'.join(map(re.escape, words))})\b[ \t]*", text):
        if any(abs(m.start() - c) <= window or abs(m.end() - c) <= window for c in cuts):
            spans.append((m.start(), m.end()))
    for start, end in reversed(spans):
        text = text[:start] + text[end:]
    return text


def _decode_amc_numeric(val: str, opts: str) -> str:
    """Décode une valeur ``\\AMCnumericChoices`` (fraction MathALÉA, décimal FR, entier)."""
    clean_val = val.strip()
    m_dec = _DECIMALS_RE.search(opts)
    decimals = int(m_dec.group(1)) if m_dec else 0
    tpoint = _extract_tpoint(opts)

    if r"\vrule" in tpoint or "/" in tpoint:
        sign = "-" if clean_val.startswith("-") else ""
        unsigned = clean_val.lstrip("+-")
        if "." in unsigned:
            num_str, frac_str = unsigned.split(".", 1)
            den_str = frac_str.ljust(decimals, "0") if decimals > 0 else frac_str
            try:
                num = int(num_str or "0")
                den = int(den_str or "0")
            except ValueError:
                return clean_val
            if den == 0:
                return clean_val
            if den == 1:
                return f"{sign}{num}"
            return f"${sign}\\dfrac{{{num}}}{{{den}}}$"

    if "." in clean_val and "," in tpoint:
        return clean_val.replace(".", ",")
    return clean_val


def _extract_choices(qcm_body: str) -> list[dict[str, Any]]:
    """Extrait les choix (texte lisible + correct) par accolades équilibrées."""
    out: list[dict[str, Any]] = []
    pos = 0
    while pos < len(qcm_body):
        m = _CHOICE_RE.search(qcm_body, pos)
        if not m:
            break
        arg_val, next_pos = extract_balanced_block(qcm_body, m.end() - 1)
        if arg_val is None or next_pos < 0:
            pos = m.end()
            continue
        out.append(
            {
                "text": latex_to_plain_display(arg_val).strip()[:400],
                "correct": m.group(1) == "correctchoice",
            }
        )
        pos = next_pos
    return out


def _err_card(qid: str, theme: str, ref: str, fmt: str, msg: str) -> dict[str, Any]:
    return {
        "id": qid,
        "theme": theme,
        "latex": "",
        "preview": "",
        "statement": "",
        "choices": [],
        "short_answer": "",
        "format": fmt,
        "ref": ref,
        "valid": False,
        "error": msg,
    }


def _strip_macro_arg(text: str, macro_name: str, *, num_args: int = 1) -> tuple[str, list[str]]:
    """Supprime toutes les occurrences de ``\\macro{...}`` (accolades équilibrées) et renvoie les 1ers args."""
    pattern = re.compile(rf"\\{re.escape(macro_name)}\s*\{{")
    captured: list[str] = []
    out: list[str] = []
    pos = 0
    while pos < len(text):
        m = pattern.search(text, pos)
        if not m:
            out.append(text[pos:])
            break
        out.append(text[pos : m.start()])
        cur = m.end() - 1
        first_arg = ""
        ok = True
        for arg_idx in range(num_args):
            arg_val, next_pos = extract_balanced_block(text, cur)
            if arg_val is None or next_pos < 0:
                ok = False
                break
            if arg_idx == 0:
                first_arg = arg_val
            cur = next_pos
        if not ok:
            out.append(text[m.start() : m.end()])
            pos = m.end()
            continue
        captured.append(first_arg)
        # Consommer les éventuels espaces/retours en fin de ligne après la macro
        while cur < len(text) and text[cur] in " \t":
            cur += 1
        pos = cur
    return "".join(out), captured


def _unwrap_macro_arg(text: str, macro_name: str) -> str:
    """Remplace ``\\macro{contenu}`` par ``contenu`` en respectant les accolades équilibrées."""
    pattern = re.compile(rf"\\{re.escape(macro_name)}\s*\{{")
    out: list[str] = []
    pos = 0
    while pos < len(text):
        m = pattern.search(text, pos)
        if not m:
            out.append(text[pos:])
            break
        out.append(text[pos : m.start()])
        arg_val, next_pos = extract_balanced_block(text, m.end() - 1)
        if arg_val is None or next_pos < 0:
            out.append(text[m.start() : m.end()])
            pos = m.end()
            continue
        out.append(arg_val)
        pos = next_pos
    return "".join(out)


def _strip_notation(text: str) -> str:
    """Supprime ``\\notation{...}[...][...]`` (macro AMCOpen)."""
    out: list[str] = []
    pos = 0
    while pos < len(text):
        m = _NOTATION_RE.search(text, pos)
        if not m:
            out.append(text[pos:])
            break
        out.append(text[pos : m.start()])
        _, cur = extract_balanced_block(text, m.end() - 1)
        if cur < 0:
            out.append(text[m.start() : m.end()])
            pos = m.end()
            continue
        while cur < len(text) and text[cur] == "[":
            end_br = text.find("]", cur + 1)
            if end_br < 0:
                break
            cur = end_br + 1
        pos = cur
    return "".join(out)


def _extract_element_bodies(raw_tex: str) -> list[str]:
    """Extrait tous les corps de blocs ``\\element{...}{...}``."""
    bodies: list[str] = []
    pos = 0
    while pos < len(raw_tex):
        m = _ELEMENT_START_RE.search(raw_tex, pos)
        if not m:
            break
        _, after_group = extract_balanced_block(raw_tex, m.end() - 1)
        if after_group < 0:
            pos = m.end()
            continue
        body, after_body = extract_balanced_block(raw_tex, after_group)
        if body is None or after_body < 0:
            pos = m.end()
            continue
        bodies.append(body)
        pos = after_body
    return bodies


def _slug_ref(ref: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9-]+", "-", str(ref or "").replace("_", "-")).strip("-")
    return cleaned[:40] or "exo"


def _next_qid(theme: str, ref_slug: str, idx: int, used: set[str]) -> tuple[str, int]:
    """Identifiant unique ``<thème>-ma-<ref>-<n>`` borné à 120 caractères (jamais ``dyn-``)."""
    cur = idx
    prefix = theme if (theme.endswith("-ma") or theme.startswith("mathalea-")) else f"{theme}-ma"
    prefix = re.sub(r"[^A-Za-z0-9-]+", "-", prefix).strip("-") or "ma"
    if prefix.lower().startswith("dyn-") or prefix.lower() == "dyn":
        prefix = f"ma-{prefix}"
    while True:
        suffix = f"-{ref_slug}-{cur}"
        head = prefix[: max(1, _QID_MAX - len(suffix))].rstrip("-") or "ma"
        try:
            cand = validate_id(f"{head}{suffix}")
        except QuestionModelError as exc:
            raise ValueError(f"Identifiant de question impossible à construire : {exc}") from exc
        if cand not in used:
            used.add(cand)
            return cand, cur + 1
        cur += 1


def _unwrap_mathalea_enonce(body: str) -> tuple[str, str]:
    """Déplie l'enveloppe ``\\begin{question}{...Enonce} \\QuestionIndicative{}...\\end{question}`` si une vraie question suit."""
    m = _ENONCE_INDICATIVE_RE.search(body)
    if not m or not _QUESTION_ENV_RE.search(body, m.end()):
        return "", body
    intro = m.group(1).strip()
    rest = body[: m.start()] + body[m.end() :]
    rest = _AMC_NO_NUM_RE.sub("", rest)
    return intro, rest


def _clean_amc_macros(text: str) -> tuple[str, list[str]]:
    """Nettoie les macros propres à AMC/MathALÉA et extrait les blocs ``\\explain{...}``."""
    work = _MULTICOLS_BEGIN_RE.sub("", text)
    work = _MULTICOLS_END_RE.sub("", work)
    work = work.replace(r"\lastchoices", "")
    work = work.replace(r"\euro", "€")
    work = _unwrap_macro_arg(work, "num")
    work = _unwrap_macro_arg(work, "np")
    work, _ = _strip_macro_arg(work, "AMClabel", num_args=1)
    work, explains = _strip_macro_arg(work, "explain", num_args=1)
    return work, explains


def _convert_single_block(
    body: str,
    *,
    theme: str,
    qid: str,
    ref: str,
    levels: list[str],
    skill: str = "",
) -> dict[str, Any]:
    intro_raw, body_work = _unwrap_mathalea_enonce(body)
    if intro_raw:
        reason = forbidden_reason(intro_raw)
        if reason:
            return _err_card(qid, theme, ref, "qcm", reason)
    reason = forbidden_reason(body_work)
    if reason:
        return _err_card(qid, theme, ref, "qcm", reason)

    work, explains = _clean_amc_macros(body_work)
    intro_clean = _clean_amc_macros(intro_raw)[0].strip() if intro_raw else ""

    env_matches = list(_QUESTION_ENV_RE.finditer(work))
    if not env_matches:
        return _err_card(qid, theme, ref, "qcm", "Bloc question non reconnu (ni question, ni questionmult, ni questionmultx).")
    if len(env_matches) > 1:
        return _err_card(
            qid,
            theme,
            ref,
            "qcm",
            "Exercice MathALÉA hybride à plusieurs sous-questions dans un même bloc non pris en charge.",
        )

    m_env = env_matches[0]
    env_name = m_env.group(1)
    inner_start = m_env.end()
    end_tag = f"\\end{{{env_name}}}"
    inner_end = work.rfind(end_tag)
    if inner_end < inner_start:
        return _err_card(qid, theme, ref, "qcm", f"Balise fermante {end_tag} manquante.")
    inner = work[inner_start:inner_end].strip()
    outer_prefix = work[: m_env.start()].strip()

    prefix_parts = [p for p in (intro_clean, outer_prefix) if p]
    prefix = "\n\n".join(prefix_parts)
    if prefix:
        prefix_plain = _norm_ws(latex_to_plain_display(prefix))
        inner_head = re.split(r"\\begin\{(?:reponseshoriz|reponses|choiceshoriz|choices)\}", inner, maxsplit=1)[0]
        inner_plain = _norm_ws(latex_to_plain_display(inner_head))
        if prefix_plain and prefix_plain not in inner_plain:
            inner = re.sub(r"^(?:\\par\s*)+", "", inner)
            inner = f"{prefix}\n\n{inner}".strip()

    # Revérification après dépliage de \\num / \\np, préfixe et suppression des macros AMC.
    reason = forbidden_reason(inner)
    if reason:
        return _err_card(qid, theme, ref, "qcm", reason)

    meta_lines = [
        "% origine: mathalea-coopmaths",
        "% licence: CC-BY-SA-4.0",
    ]
    if ref:
        meta_lines.append(f"% mathalea-ref: {ref}")
    clean_skill = " ".join(str(skill or "").split())[:120]
    if clean_skill:
        meta_lines.append(f"% skill: {clean_skill}")
    if levels:
        meta_lines.append(f"% niveaux: {', '.join(levels)}")
    meta_block = "\n".join(f"    {ln}" for ln in meta_lines)

    # Cas 1 : AMCNum (questionmultx ou \AMCnumericChoices)
    num_count = len(_AMCNUM_RE.findall(inner))
    if num_count > 2:
        return _err_card(qid, theme, ref, "short", "Exercice hybride multi-champs numériques non pris en charge.")
    if env_name == "questionmultx" or num_count in (1, 2):
        cleaned_inner, num_pairs, cuts = _extract_amc_numeric_choices(inner)
        if not num_pairs:
            return _err_card(qid, theme, ref, "short", "Valeur numérique \\AMCnumericChoices introuvable.")
        if len(num_pairs) == 2:
            if not (re.search(r"\bBase\b", cleaned_inner) and re.search(r"\bExposant\b", cleaned_inner)):
                return _err_card(qid, theme, ref, "short", "Exercice hybride multi-champs numériques non pris en charge.")
            base_val = _decode_amc_numeric(*num_pairs[0])
            exp_val = _decode_amc_numeric(*num_pairs[1])
            expected = f"${base_val}^{{{exp_val}}}$"
            cleaned_inner = _strip_labels_near(cleaned_inner, cuts, ("Base", "Exposant"))
        else:
            expected = _decode_amc_numeric(*num_pairs[0])
        if not all(_NUMERIC_RE.fullmatch(v.strip()) for v, _ in num_pairs):
            return _err_card(qid, theme, ref, "short", "Valeur numérique \\AMCnumericChoices non reconnue.")
        stem = cleaned_inner.strip()
        latex_block = (
            f"\\element{{{theme}}}{{\n"
            f"  \\begin{{question}}{{{qid}}}\n"
            f"{meta_block}\n"
            f"    {stem}\n"
            f"    \\reponsecourte{{{expected}}}\n"
            f"  \\end{{question}}}}"
        )
        reason = forbidden_reason(latex_block)
        if reason:
            return _err_card(qid, theme, ref, "short", reason)
        statement = latex_to_plain_display(stem).strip()[:1200]
        empty_stmt = not statement.strip()
        return {
            "id": qid,
            "theme": theme,
            "latex": latex_block,
            "preview": statement[:180],
            "statement": statement,
            "choices": [],
            "short_answer": latex_to_plain_display(expected).strip()[:200],
            "format": "short",
            "ref": ref,
            "valid": not empty_stmt,
            "needs_answer": empty_stmt,
            "error": (
                "Énoncé vide après conversion MathALÉA : complétez l'énoncé via « ✎ Éditer » avant d'enregistrer."
                if empty_stmt
                else ""
            ),
        }

    # Cas 2 : AMCOpen (\notation{...})
    if _NOTATION_RE.search(inner):
        stem = re.sub(r"(?:\\par\s*)+$", "", _strip_notation(inner).strip()).strip()
        extracted = _extract_amcopen_answer(explains[0]) if explains else ""
        expected = " ".join(_PLAIN_SPACING_RE.sub(" ", extracted).split())
        has_answer = bool(expected)
        has_tikz_explain = any(_TIKZPICTURE_RE.search(ex) for ex in explains)
        if not has_answer:
            expected = AMCOPEN_PLACEHOLDER
        latex_block = (
            f"\\element{{{theme}}}{{\n"
            f"  \\begin{{question}}{{{qid}}}\n"
            f"{meta_block}\n"
            f"    {stem}\n"
            f"    \\reponsecourte{{{_escape_answer(expected)}}}\n"
            f"  \\end{{question}}}}"
        )
        reason = forbidden_reason(latex_block)
        if reason:
            return _err_card(qid, theme, ref, "short", reason)
        statement = latex_to_plain_display(stem).strip()[:1200]
        empty_stmt = not statement.strip()
        if not has_answer:
            err_msg = (
                "Réponse attendue graphique (tableau/figure) non extractible en réponse courte : "
                "vérifiez ou saisissez la réponse via « ✎ Éditer » avant d'enregistrer."
                if has_tikz_explain
                else (
                    "Réponse attendue introuvable dans l'export MathALÉA : saisissez ou vérifiez "
                    "la réponse via « ✎ Éditer » avant d'enregistrer."
                )
            )
            valid_open = False
            needs_ans = True
        elif empty_stmt:
            err_msg = "Énoncé vide après conversion MathALÉA : complétez l'énoncé via « ✎ Éditer » avant d'enregistrer."
            valid_open = False
            needs_ans = True
        else:
            err_msg = ""
            valid_open = True
            needs_ans = False
        return {
            "id": qid,
            "theme": theme,
            "latex": latex_block,
            "preview": statement[:180],
            "statement": statement,
            "choices": [],
            "short_answer": expected,
            "format": "short",
            "ref": ref,
            "valid": valid_open,
            "needs_answer": needs_ans,
            "error": err_msg,
        }

    # Cas 3 : QCM (question ou questionmult avec reponses / choices)
    qcm_body = inner
    qcm_body = re.sub(r"\\begin\{reponseshoriz\}(\[[^\]]*\])?", r"\\begin{choiceshoriz}\1", qcm_body)
    qcm_body = qcm_body.replace(r"\end{reponseshoriz}", r"\end{choiceshoriz}")
    qcm_body = re.sub(r"\\begin\{reponses\}(\[[^\]]*\])?", r"\\begin{choices}\1", qcm_body)
    qcm_body = qcm_body.replace(r"\end{reponses}", r"\end{choices}")
    qcm_body = re.sub(r"\\bonne\s*\{", r"\\correctchoice{", qcm_body)
    qcm_body = re.sub(r"\\mauvaise\s*\{", r"\\wrongchoice{", qcm_body)

    if r"\begin{choices" not in qcm_body:
        return _err_card(qid, theme, ref, "qcm", "Aucun environnement de choix (reponses/choices) trouvé.")
    if not re.search(r"\\correctchoice\s*\{", qcm_body):
        return _err_card(qid, theme, ref, "qcm", "QCM sans bonne réponse (aucun \\correctchoice).")

    target_env = "questionmult" if env_name == "questionmult" else "question"
    latex_block = (
        f"\\element{{{theme}}}{{\n"
        f"  \\begin{{{target_env}}}{{{qid}}}\n"
        f"{meta_block}\n"
        f"    {qcm_body.strip()}\n"
        f"  \\end{{{target_env}}}}}"
    )
    reason = forbidden_reason(latex_block)
    if reason:
        return _err_card(qid, theme, ref, "qcm", reason)
    stem_part = qcm_body.split(r"\begin{choices", 1)[0]
    statement = latex_to_plain_display(stem_part).strip()[:1200]
    empty_stmt = not statement.strip()
    return {
        "id": qid,
        "theme": theme,
        "latex": latex_block,
        "preview": statement[:180],
        "statement": statement,
        "choices": _extract_choices(qcm_body),
        "short_answer": "",
        "format": "qcm",
        "ref": ref,
        "valid": not empty_stmt,
        "needs_answer": empty_stmt,
        "error": (
            "Énoncé vide après conversion MathALÉA : complétez l'énoncé via « ✎ Éditer » avant d'enregistrer."
            if empty_stmt
            else ""
        ),
    }


def convert_amc_tex(
    raw_tex: str,
    *,
    theme: str,
    ref: str = "",
    levels: list[str] | None = None,
    skill: str = "",
    existing_ids: set[str] | None = None,
    start_index: int = 1,
) -> list[dict[str, Any]]:
    """Convertit un export LaTeX AMC MathALÉA en liste de cartes QCM Studio."""
    clean_theme = str(theme or "").strip()
    if not clean_theme:
        raise ValueError("Le nom du thème cible est obligatoire.")
    clean_ref = str(ref or "").strip()
    if clean_ref and not REF_RE.fullmatch(clean_ref):
        raise ValueError("Référence d'exercice MathALÉA invalide (lettres, chiffres, « . », « - », « _ »).")
    bodies = _extract_element_bodies(str(raw_tex or ""))
    if not bodies:
        return []

    used = set(existing_ids or ())
    slug_ref = _slug_ref(clean_ref or clean_theme)
    cur_idx = max(1, int(start_index or 1))
    clean_levels = [" ".join(str(lv).split()) for lv in (levels or []) if str(lv).strip()]
    cards: list[dict[str, Any]] = []
    prev_enum_texts: list[str] = []

    for body in bodies:
        qid, cur_idx = _next_qid(clean_theme, slug_ref, cur_idx, used)
        card = _convert_single_block(
            body,
            theme=clean_theme,
            qid=qid,
            ref=clean_ref,
            levels=clean_levels,
            skill=skill,
        )
        enum_matches = list(_ENUM_BLOCK_RE.finditer(body))
        if card.get("valid"):
            stmt_norm = _norm_ws(card.get("statement", ""))
            if len(stmt_norm) >= 20 and any(stmt_norm in prev for prev in prev_enum_texts):
                card["valid"] = False
                card["needs_answer"] = True
                card["error"] = (
                    "Sous-question dépendante de l'énoncé précédent dans MathALÉA : "
                    "complétez l'énoncé via « ✎ Éditer » avant ajout."
                )
            elif any(len(re.findall(r"\\item\b", m.group(1))) >= 2 for m in enum_matches):
                card["valid"] = False
                card["needs_answer"] = True
                card["error"] = (
                    "Exercice MathALÉA à plusieurs sous-questions (a, b…) : "
                    "vérifiez l'énoncé via « ✎ Éditer » avant ajout."
                )
        for m in enum_matches:
            prev_enum_texts.append(_norm_ws(latex_to_plain_display(m.group(1))))
            prev_enum_texts.append(_norm_ws(m.group(1)))
        cards.append(card)
    return cards
