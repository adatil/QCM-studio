# SPDX-License-Identifier: AGPL-3.0-or-later
import os
import random
import re
from collections import Counter
from pathlib import Path

from core.bank_levels import classify_bank_file, subject_dir_files, theme_blocks, theme_entries
from core.generators import get_template_by_id, get_templates, is_dynamic_qid
from core.paths import bank_root

RE_QCM_ONLY_PHRASING = re.compile(
    r"(?:parmi\s+les\s+.*?\s*suivant"
    r"|(?:laquelle|lequel|lesquelles)\s+des\s+.*?\s*suivant"
    r"|quelle\s+affirmation\s+est"
    r"|quel\s+est\s+le\s+seul\s+r[ée]sultat\s+vraisemblable"
    r"|(?:on\s+peut\s+(?:alors\s+)?en\s+d[ée]duire\s+que|on\s+peut\s+(?:alors\s+)?affirmer\s+que|que\s+peut-on\s+affirmer|que\s+penser\s+de\s+cette\s+affirmation|on\s+a\s+(?:alors\s*)?|correspond\s+[àa]|revient\s+[àa]\s+lui\s+appliquer)\s*:?\s*$)",
    re.IGNORECASE | re.DOTALL,
)


def resolve_qcmoucourt(text, answer_format="qcm"):
    """Remplace chaque \\qcmoucourt{texte QCM}{texte Rép. courte} selon answer_format ('qcm' ou 'short')."""
    if not text or "\\qcmoucourt" not in text:
        return text
    fmt = (answer_format or "qcm").lower()
    pattern = re.compile(r"\\qcmoucourt\b")
    out = text
    while True:
        m = pattern.search(out)
        if not m:
            break
        arg1, pos1 = extract_balanced_block(out, m.end())
        if arg1 is None:
            break
        arg2, pos2 = extract_balanced_block(out, pos1)
        if arg2 is None:
            break
        repl = arg2 if fmt == "short" else arg1
        out = out[:m.start()] + repl + out[pos2:]
    return out


def is_question_compatible(block_latex, answer_format="qcm"):
    """Vérifie si un bloc de question LaTeX est compatible avec le format demandé ('qcm' ou 'short')."""
    if not block_latex:
        return False

    has_choices = bool(re.search(r"\\begin\{(?:choices|reponses)(?:horiz)?\}", block_latex))
    has_short_macro = bool(re.search(r"\\reponsecourte(?:\[[^\]]*\])?\{", block_latex))
    has_dual_macro = "\\qcmoucourt" in block_latex
    fmt = (answer_format or "qcm").lower()

    if fmt == "short":
        if re.search(r"%\s*(?:qcm-only|format:qcm-only)\b", block_latex, re.IGNORECASE):
            return False
        if has_short_macro or has_dual_macro or re.search(r"%\s*(?:format:short|short-ok)\b", block_latex, re.IGNORECASE):
            return True
        if re.search(r"\\begin\{questionmult\}", block_latex):
            return False
        stmt = re.split(r"\\begin\{(?:choices|reponses)(?:horiz)?\}", block_latex, maxsplit=1)[0]
        # Retirer les commentaires de l'énoncé avant d'analyser la formulation
        stmt_clean = re.sub(r"(?<!\\)%.*", "", stmt).strip()
        if RE_QCM_ONLY_PHRASING.search(stmt_clean):
            return False
        meta = extract_question_metadata(block_latex, answer_format="short")
        if meta and len(meta.get("expected_display", "")) > 70:
            return False
        return True

    # Mode QCM par défaut
    if re.search(r"%\s*format:short-only\b", block_latex, re.IGNORECASE):
        return False
    if has_short_macro and not has_choices:
        return False
    return True


def _replace_latex_command_2args(text, cmd_names, fmt_fn):
    """Remplace proprement des commandes LaTeX à 2 arguments imbriqués (ex: \\dfrac{a}{b})."""
    pattern = re.compile(r"\\(?:" + "|".join(cmd_names) + r")\b")
    out = text
    while True:
        m = pattern.search(out)
        if not m:
            break
        arg1, pos1 = extract_balanced_block(out, m.end())
        if arg1 is None:
            break
        arg2, pos2 = extract_balanced_block(out, pos1)
        if arg2 is None:
            break
        repl = fmt_fn(arg1.strip(), arg2.strip())
        out = out[:m.start()] + repl + out[pos2:]
    return out


def _replace_latex_command_1arg(text, cmd_names, fmt_fn):
    """Remplace proprement des commandes LaTeX à 1 argument imbriqué (ex: \\sqrt{x}, \\text{...})."""
    pattern = re.compile(r"\\(?:" + "|".join(cmd_names) + r")\b")
    out = text
    while True:
        m = pattern.search(out)
        if not m:
            break
        arg1, pos1 = extract_balanced_block(out, m.end())
        if arg1 is None:
            break
        repl = fmt_fn(arg1.strip())
        out = out[:m.start()] + repl + out[pos1:]
    return out


def latex_to_plain_display(latex_str):
    """Convertit une expression ou un énoncé LaTeX en texte UTF-8 lisible pour l'UI et les PDF."""
    if not latex_str:
        return ""
    s = str(latex_str).strip()
    s = re.sub(r"(?<!\\)%.*", "", s)
    s = re.sub(r"\\begin\{tikzpicture\}[\s\S]*?\\end\{tikzpicture\}", "[Figure]", s)
    s = re.sub(r"\\begin\{minipage\}(?:\[[^\]]*\])?\{[^}]*\}", " ", s)
    s = re.sub(r"\\(?:begin|end)\{(?:center|minipage|flushleft|flushright|quote|itemize|enumerate)\}", " ", s)
    s = re.sub(r"\\[hv]space\*?\{[^}]*\}", " ", s)
    s = re.sub(r"\\begin\{pmatrix\}\s*([^\\]+?)\s*\\\\\s*([^\\]+?)\s*\\end\{pmatrix\}", r"(\1 ; \2)", s)
    s = _replace_latex_command_2args(s, ["dfrac", "frac", "tfrac"], lambda a, b: f"({a})/({b})" if ("+" in a or "-" in a or "+" in b or "-" in b) else f"{a}/{b}")
    s = _replace_latex_command_1arg(s, ["sqrt"], lambda a: f"√({a})")
    s = _replace_latex_command_1arg(s, ["text", "textbf", "textit", "mathrm", "mathcal", "mathbb"], lambda a: a)
    s = _replace_latex_command_1arg(s, ["overline"], lambda a: f"non({a})")

    replacements = [
        (r"\\times\b", "×"),
        (r"\\cdot\b", "·"),
        (r"\\div\b", "÷"),
        (r"\\leqslant\b", "≤"),
        (r"\\geqslant\b", "≥"),
        (r"\\leq\b", "≤"),
        (r"\\geq\b", "≥"),
        (r"\\neq\b", "≠"),
        (r"\\approx\b", "≈"),
        (r"\\notin\b", "∉"),
        (r"\\in\b", "∈"),
        (r"\\cup\b", "∪"),
        (r"\\cap\b", "∩"),
        (r"\\emptyset\b", "∅"),
        (r"\\varnothing\b", "∅"),
        (r"\\infty\b", "∞"),
        (r"\\pi\b", "π"),
        (r"\\Delta\b", "Δ"),
        (r"\\alpha\b", "α"),
        (r"\\beta\b", "β"),
        (r"\\pm\b", "±"),
        (r"\\euro\b", "€"),
        (r"\\rightarrow\b", "→"),
        (r"\\to\b", "→"),
        (r"\\Rightarrow\b", "⇒"),
        (r"\\left\s*\\\{", "\uE000"),
        (r"\\right\s*\\\}", "\uE001"),
        (r"\\\{", "\uE000"),
        (r"\\\}", "\uE001"),
        (r"\\left\s*([(\[|])", r"\1"),
        (r"\\right\s*([)\]|])", r"\1"),
        (r"\\lvert\b", "|"),
        (r"\\rvert\b", "|"),
        (r"\\,", " "),
        (r"\\;", " "),
        (r"\\:", " "),
        (r"\\!", ""),
        (r"\\quad\b", " "),
        (r"\\qquad\b", " "),
        (r"\\%", "%"),
        (r"\\&", "&"),
        (r"\\_", "_"),
        (r"\{,\}", ","),
        (r"\\\\", " "),
    ]
    for pat, rep in replacements:
        s = re.sub(pat, rep, s)

    s = re.sub(r"\^\{?2\}?(?![0-9])", "²", s)
    s = re.sub(r"\^\{?3\}?(?![0-9])", "³", s)
    s = re.sub(r"\^\{(-?\d+)\}", r"^\1", s)
    s = re.sub(r"_\{([^}]+)\}", r"_\1", s)
    s = s.replace("$", "")
    s = re.sub(r"\\[a-zA-Z]+\*?", "", s)
    s = s.replace("{", "").replace("}", "")
    s = s.replace("\uE000", "{").replace("\uE001", "}")
    return " ".join(s.split()).strip()


def extract_question_metadata(block_latex, theme_name="", answer_format="short"):
    """Extrait l'ID, l'énoncé, la réponse attendue et les contraintes pédagogiques d'une question."""
    if not block_latex:
        return None
    m_q = re.search(r"\\begin\{question(?:mult)?\}\{([^}]+)\}([\s\S]*?)\\end\{question(?:mult)?\}", block_latex)
    if not m_q:
        return None
    qid = m_q.group(1).strip()
    inner = m_q.group(2)

    # Réponse attendue : \reponsecourte[...]{...} ou \correctchoice{...} / \bonne{...}
    expected_items = []
    m_short = re.search(r"\\reponsecourte(?:\s*\[[^\]]*\])?", inner)
    if m_short:
        ans, _ = extract_balanced_block(inner, m_short.end())
        if ans is not None:
            expected_items.append(ans.strip())
        stmt_raw = inner[:m_short.start()]
    else:
        stmt_raw = re.split(r"\\begin\{(?:choices|reponses)(?:horiz)?\}", inner, maxsplit=1)[0]
        for m_c in re.finditer(r"\\(?:correctchoice|bonne)\b", inner):
            ans, _ = extract_balanced_block(inner, m_c.end())
            if ans is not None:
                expected_items.append(ans.strip())

    expected_latex = " ; ".join(expected_items)
    stmt_resolved = resolve_qcmoucourt(stmt_raw, answer_format=answer_format)
    stmt_clean = re.sub(r"(?<!\\)%.*", "", stmt_resolved).strip()
    stmt_text = latex_to_plain_display(stmt_clean)
    expected_display = latex_to_plain_display(expected_latex)
    stmt_lower = stmt_text.lower()
    exp_compact = expected_latex.replace(" ", "")
    is_exp_frac = bool(re.fullmatch(r"[+-]?\\(?:d|t)?frac\{[+-]?\d+\}\{[+-]?\d+\}", exp_compact))
    is_exp_sci = bool(
        re.fullmatch(
            r"[+-]?\d+(?:[.,]|\{,\})?\d*(?:\\times|\\cdot|\*)10\^\{?[+-]?\d+\}?",
            exp_compact,
        )
    )

    return {
        "qid": qid,
        "theme": theme_name,
        "statement_latex": stmt_clean,
        "statement_text": stmt_text,
        "expected_latex": expected_latex,
        "expected_display": expected_display,
        "constraints": {
            "irreducible": ("irréductible" in stmt_lower or "irreductible" in stmt_lower or is_exp_frac),
            "developed": any(k in stmt_lower for k in ("développ", "developp", "réduire", "reduire", "ax+b", "ax^2+bx+c")),
            "factored": ("factoris" in stmt_lower or "produit de facteurs" in stmt_lower),
            "scientific": ("scientifique" in stmt_lower or is_exp_sci),
            "radical_reduced": (
                r"\sqrt" in expected_latex
                and any(k in stmt_lower for k in ("sous la forme", "simplifi", "écrire"))
            ),
        },
    }


def extract_all_elements(content, theme):
    """Extrait tous les blocs \\element{theme}{...} d'un fichier .tex."""
    blocks = []
    pattern = rf"\\element\{{{re.escape(theme)}\}}"
    for match in re.finditer(pattern, content):
        block, _ = extract_balanced_block(content, match.end())
        if block:
            blocks.append(block)
    return blocks


_LATEX_ESCAPE_MAP = {
    "\\": r"\textbackslash{}",
    "{": r"\{",
    "}": r"\}",
    "~": r"\textasciitilde{}",
    "^": r"\textasciicircum{}",
    "&": r"\&",
    "%": r"\%",
    "$": r"\$",
    "#": r"\#",
    "_": r"\_",
}
_LATEX_ESCAPE_RE = re.compile("|".join(re.escape(k) for k in _LATEX_ESCAPE_MAP))


def escape_latex(text):
    """Échappe tous les caractères spéciaux LaTeX en une seule passe."""
    return _LATEX_ESCAPE_RE.sub(lambda m: _LATEX_ESCAPE_MAP[m.group(0)], str(text))


def _sub_providecommand(content, macro_name, value):
    """Remplace \\providecommand{\\<macro_name>}{...} sans interprétation regex de value."""
    pattern = rf"\\providecommand\{{\\{re.escape(macro_name)}\}}\{{.*?\}}"
    replacement = f"\\providecommand{{\\{macro_name}}}{{{value}}}"
    return re.sub(pattern, lambda _m: replacement, content)


def _is_escaped(text, idx):
    """Retourne True si le caractère à l'index idx est précédé d'un nombre impair de backslashes."""
    slash_count = 0
    j = idx - 1
    while j >= 0 and text[j] == '\\':
        slash_count += 1
        j -= 1
    return (slash_count % 2) == 1


def write_questions_imports(questions_root, level, subject, dest_dir):
    """Écrit ``<dest_dir>/questions_imports.tex`` listant les thèmes en **chemins absolus**.

    Les chemins absolus permettent de compiler hors du dossier du code (``make -C <build>``).
    Retourne le chemin du fichier écrit, ou ``None`` si la matière n'existe pas.
    """
    q_dir = os.path.join(os.path.abspath(questions_root), level, subject)
    if not os.path.isdir(q_dir):
        return None
    imports_path = os.path.join(dest_dir, "questions_imports.tex")
    with open(imports_path, "w", encoding="utf-8") as f:
        f.write("% Fichier généré automatiquement pour les imports de thèmes\n")
        # Racine de la matière et ses domaines (ex. maths/automatismes/), snippets exclus
        for path in subject_dir_files(Path(q_dir)):
            f.write(f"\\input{{{os.fspath(path).replace(chr(92), '/')}}}\n")
    return imports_path


def patch_main_tex(base_dir, classe, subject, themes_str, shuffle, columns, spacing, show_themes, short_answer_mode=False, paper_format="A4", two_versions=False):
    """Injecte dynamiquement les variables dans main.tex."""
    main_path = os.path.join(base_dir, "main.tex")
    if not os.path.exists(main_path):
        return False

    with open(main_path, encoding="utf-8") as f:
        content = f.read()

    shuffle_val = "1" if shuffle in (True, 1, "1") else "0"
    show_themes_val = "1" if show_themes in (True, 1, "1") else "0"
    short_val = "1" if short_answer_mode in (True, 1, "1") else "0"
    paper_val = "a5" if str(paper_format).strip().lower() == "a5" else "a4"
    two_ver_val = "1" if two_versions in (True, 1, "1") else "0"
    effective_cols = 1 if paper_val == "a5" else columns
    escaped_classe = escape_latex(classe)
    escaped_subject = escape_latex(subject)
    content = _sub_providecommand(content, "targetclasse", escaped_classe)
    content = _sub_providecommand(content, "targetsubject", escaped_subject)
    content = _sub_providecommand(content, "targetthemes", themes_str)
    content = _sub_providecommand(content, "globalshuffle", shuffle_val)
    content = _sub_providecommand(content, "targetcolumns", effective_cols)
    content = _sub_providecommand(content, "targetspacing", spacing)
    content = _sub_providecommand(content, "showthemes", show_themes_val)
    content = _sub_providecommand(content, "shortanswermode", short_val)
    content = _sub_providecommand(content, "paperformat", paper_val)
    content = _sub_providecommand(content, "twoversions", two_ver_val)

    with open(main_path, "w", encoding="utf-8") as f:
        f.write(content)
    return True

def extract_question_latex(theme_file, theme_name, q_id):
    """Extrait le code LaTeX d'une question spécifique à partir de son ID."""
    try:
        with open(theme_file, encoding="utf-8") as f:
            content = f.read()

        sep = f"\\element{{{theme_name}}}"
        parts = content.split(sep)

        for part in parts[1:]:
            if f"{{{q_id}}}" in part:
                count = 0
                for i, char in enumerate(part):
                    if char in ('{', '}') and _is_escaped(part, i):
                        continue
                    if char == '{':
                        count += 1
                    elif char == '}':
                        count -= 1
                        if count == 0:
                            return sep + part[:i+1]
        return ""
    except Exception as e:
        print(f"Erreur extraction: {e}")
        return ""

def extract_balanced_block(content, start_pos):
    """Extrait un bloc entre accolades équilibrées en ignorant les accolades échappées (\\{ et \\})."""
    brace_count = 0
    found_start = False
    block_start = -1
    for i in range(start_pos, len(content)):
        ch = content[i]
        if ch in ('{', '}') and _is_escaped(content, i):
            continue
        if ch == '{':
            if not found_start:
                found_start = True
                block_start = i
            brace_count += 1
        elif ch == '}':
            if not found_start:
                continue
            brace_count -= 1
            if brace_count == 0:
                return content[block_start+1:i], i + 1
    return None, -1

def extract_specific_elements(content, theme, sel_ids):
    """Extrait les blocs \\element{theme}{...} qui contiennent les IDs sélectionnés."""
    blocks = []
    pattern = rf"\\element\{{{re.escape(theme)}\}}"
    for match in re.finditer(pattern, content):
        block, _ = extract_balanced_block(content, match.end())
        if block:
            for q_id in sel_ids:
                if f"{{{q_id}}}" in block:
                    blocks.append(block)
                    break
    return blocks

def inline_snippets_in_block(text):
    """Option d'inlining (désactivée pour stabilité)."""
    return text

def _shuffle_different_order(blocks, rng):
    """Retourne une copie mélangée dans un ordre garanti différent si len(blocks) > 1."""
    if len(blocks) <= 1:
        return list(blocks)
    out = list(blocks)
    for _ in range(10):
        rng.shuffle(out)
        if out != blocks:
            return out
    return blocks[1:] + blocks[:1]


def _split_ab_blocks(blocks, count, rng, is_manual=False, split_manual_ab=False):
    """Partitionne les questions d'un thème en deux versions (Sujet A et Sujet B).
    - Tirage aléatoire : 100% disjoint si len(blocks) >= 2*count, sinon maximum d'inédites.
    - Sélection manuelle :
        * split_manual_ab=True : partage en 2 par alternance 1 sur 2 (impaires -> A, paires -> B).
        * split_manual_ab=False : mêmes questions dans un ordre garanti différent.
    """
    if not blocks:
        return [], []
    if is_manual:
        if split_manual_ab and len(blocks) >= 2:
            blocks_a = list(blocks[0::2])
            blocks_b = list(blocks[1::2])
            return blocks_a, blocks_b
        blocks_a = list(blocks)
        blocks_b = _shuffle_different_order(blocks_a, rng)
        return blocks_a, blocks_b

    pool = list(blocks)
    rng.shuffle(pool)
    n = max(1, min(int(count), len(pool)))
    blocks_a = pool[:n]
    if len(pool) >= 2 * n:
        blocks_b = pool[n : 2 * n]
    elif len(pool) > n:
        unseen = pool[n:]
        fill = list(blocks_a)
        rng.shuffle(fill)
        blocks_b = unseen + fill[: n - len(unseen)]
        rng.shuffle(blocks_b)
    else:
        blocks_b = _shuffle_different_order(blocks_a, rng)
    return blocks_a, blocks_b


def _snippet_dir(level, subject, banque_dir=None):
    """Valeur de ``\\snippetpath`` : ``<banque>/<niveau>/<matière>/snippets`` (absolu) si la banque
    est connue, sinon le chemin relatif historique ``src/questions/<niveau>/<matière>/snippets``."""
    if banque_dir is None:
        return f"src/questions/{level}/{subject}/snippets"
    return os.path.join(os.fspath(banque_dir), level, subject, "snippets").replace("\\", "/")


def _wrap_snippet_path(block, level, subject, banque_dir=None):
    snip = _snippet_dir(level, subject, banque_dir)
    return f"\\renewcommand{{\\snippetpath}}{{{snip}}}\n" + inline_snippets_in_block(block)


def _index_static_blocks(content, theme):
    """Retourne un dict {qid: block_inner} pour tous les \\element{theme}{...}."""
    idx = {}
    for b in extract_all_elements(content, theme):
        m = re.search(r"\\begin\{question(?:mult)?\}\{([^}]+)\}", b)
        if m:
            idx[m.group(1).strip()] = b
    return idx


def _selection_domain(bank, entries, templates):
    """Domaine commun (ex. ``automatismes``) des questions d'un thème, ``""`` si aucun ou mixte."""
    domains = set()
    for entry in entries:
        cls = classify_bank_file(bank, entry.path)
        domains.add(cls["domain"] if cls else "")
    domains.update(getattr(tpl, "domain", "") or "" for tpl in templates)
    return domains.pop() if len(domains) == 1 else ""


def exam_domain(theme_domains):
    """Domaine de l'épreuve : celui de **tous** les thèmes retenus, sinon ``""``."""
    found = set(theme_domains)
    return found.pop() if len(found) == 1 else ""


def _index_static_items(items):
    """``{qid: (bloc, niveau d'origine)}`` à partir de :func:`core.bank_levels.theme_blocks`."""
    idx = {}
    for block, home in items:
        m = re.search(r"\\begin\{question(?:mult)?\}\{([^}]+)\}", block)
        if m:
            idx.setdefault(m.group(1).strip(), (block, home))
    return idx


def build_monolithic_latex(
    base_dir,
    template_path,
    preamble_path,
    level,
    subject,
    classe,
    selected_data,
    shuffle,
    columns,
    spacing,
    show_themes,
    fixed_selection,
    seed=None,
    is_solution=False,
    anonymous_mode=False,
    anonymous_copies=None,
    short_answer_mode=False,
    paper_format="A4",
    two_versions=False,
    split_manual_ab=False,
    manual_ab_targets=None,
    bank_source="all",
    students_csv=None,
    banque_dir=None,
):
    """Cœur du compilateur : fusionne tout dans un seul string LaTeX.

    ``students_csv`` : liste d'élèves servant au décompte des copies anonymes
    (défaut historique : ``<base_dir>/students.csv``).
    ``banque_dir`` : banque de questions active ; défaut :func:`core.paths.bank_root`
    (``<base_dir>/banque``, ``<base_dir>/src/questions`` ou ``resolve_paths().banque``).
    Les ``\\snippetpath`` générés pointent en absolu vers ``<banque>/<niveau>/<matière>/snippets``.
    """
    bank = os.fspath(bank_root(base_dir, banque_dir))
    if not os.path.exists(template_path):
        raise FileNotFoundError(f"Modèle introuvable : {template_path}")
    with open(template_path, encoding="utf-8") as f:
        template = f.read()

    with open(preamble_path, encoding="utf-8") as f:
        preamble = f.read()

    if seed is None:
        seed = random.randint(1000, 999999)

    paper_val = "a5" if str(paper_format).strip().lower() == "a5" else "a4"
    two_ver_bool = two_versions in (True, 1, "1")
    effective_cols = 1 if paper_val == "a5" else columns
    bank_src = (bank_source or "all").strip().lower()

    if paper_val == "a5":
        template = template.replace(
            "\\documentclass[a4paper]{article}",
            "\\documentclass[a5paper,10pt]{article}",
            1,
        )
        template = re.sub(
            r"\\geometry\{a4paper,\s*hmargin=1\.5cm,\s*top=[\d.]+cm,\s*bottom=2cm\}",
            r"\\geometry{a5paper, hmargin=1.0cm, top=2.8cm, bottom=1.1cm}",
            template,
            count=1,
        )

    if is_solution:
        template = template.replace("\\begin{document}", "\\begin{document}\n\\setProfessorSolution\n")

    template = template.replace("\\input{src/preamble.tex}", f"% --- DEBUT PREAMBULE INLINE ---\n{preamble}\n% --- FIN PREAMBULE INLINE ---")

    all_questions_tex = ["% --- BANQUE DE QUESTIONS INLINE ---"]
    themes_params = []
    answer_fmt = "short" if short_answer_mode in (True, 1, "1") else "qcm"
    ab_rng = random.Random(int(seed))

    theme_domains = []
    for theme, count_or_ids in selected_data:
        # Blocs visibles pour ce niveau : fichier(s) natif(s) + questions partagées (``% niveaux:``)
        entries = theme_entries(bank, level, subject, theme)
        static_items = [(e.block, e.home) for e in entries]
        if entries:
            for src in sorted({os.fspath(e.path) for e in entries}):
                all_questions_tex.append(f"\n% >>> SOURCE: {os.path.relpath(src, base_dir)}")
        else:
            all_questions_tex.append(f"\n% >>> SOURCE DYNAMIQUE: {level}/{subject}/{theme}")

        dyn_templates = get_templates(level=level, subject=subject, theme=theme, answer_format=answer_fmt)
        if not static_items and not dyn_templates:
            continue
        theme_domains.append(_selection_domain(bank, entries, dyn_templates))

        if isinstance(count_or_ids, list):
            grp_name = f"MANUAL{theme}"
            themes_params.append(f"{grp_name}/{len(count_or_ids)}")
            static_by_id = _index_static_items(static_items)
            total_counts = Counter(count_or_ids)
            seen_idx = Counter()
            seen_sigs = {}

            if two_ver_bool:
                theme_targets = (manual_ab_targets or {}).get(theme, {})
                has_explicit_routing = any(
                    theme_targets.get(qid, "AB") in ("A", "B")
                    for qid in count_or_ids
                )
                blocks_a, blocks_b = [], []
                for pos, qid in enumerate(count_or_ids):
                    if has_explicit_routing:
                        tgt = theme_targets.get(qid, "AB")
                    elif split_manual_ab and len(count_or_ids) >= 2:
                        tgt = "A" if pos % 2 == 0 else "B"
                    else:
                        tgt = "AB"

                    if is_dynamic_qid(qid):
                        tpl = get_template_by_id(qid)
                        if not tpl:
                            continue
                        seen_idx[qid] += 1
                        num_suf = f"-{seen_idx[qid]}" if total_counts[qid] > 1 else ""
                        sig_set = seen_sigs.setdefault(qid, set())
                        if tgt == "AB":
                            b_a, b_b = tpl.render_ab_pair(
                                ab_rng,
                                qid_a=f"{qid}{num_suf}-A",
                                qid_b=f"{qid}{num_suf}-B",
                                seen_signatures=sig_set,
                            )
                            blocks_a.append(_wrap_snippet_path(b_a, level, subject, bank))
                            blocks_b.append(_wrap_snippet_path(b_b, level, subject, bank))
                        elif tgt == "A":
                            b_a = tpl.render_latex_block(
                                ab_rng, qid_override=f"{qid}{num_suf}-A", seen_signatures=sig_set
                            )
                            blocks_a.append(_wrap_snippet_path(b_a, level, subject, bank))
                        elif tgt == "B":
                            b_b = tpl.render_latex_block(
                                ab_rng, qid_override=f"{qid}{num_suf}-B", seen_signatures=sig_set
                            )
                            blocks_b.append(_wrap_snippet_path(b_b, level, subject, bank))
                    else:
                        item = static_by_id.get(qid)
                        if not item:
                            continue
                        prep = _wrap_snippet_path(item[0], item[1], subject, bank)
                        if tgt in ("A", "AB"):
                            blocks_a.append(prep)
                        if tgt in ("B", "AB"):
                            blocks_b.append(prep)

                if blocks_a == blocks_b and len(blocks_b) > 1:
                    blocks_b = _shuffle_different_order(blocks_b, ab_rng)
                for b in blocks_a:
                    all_questions_tex.append(f"\\element{{{grp_name}-A}}{{{b}}}")
                for b in blocks_b:
                    all_questions_tex.append(f"\\element{{{grp_name}-B}}{{{b}}}")
            else:
                for qid in count_or_ids:
                    if is_dynamic_qid(qid):
                        tpl = get_template_by_id(qid)
                        if not tpl:
                            continue
                        seen_idx[qid] += 1
                        qid_inst = f"{qid}-{seen_idx[qid]}" if total_counts[qid] > 1 else qid
                        b = tpl.render_latex_block(
                            ab_rng,
                            qid_override=qid_inst,
                            seen_signatures=seen_sigs.setdefault(qid, set()),
                        )
                        all_questions_tex.append(f"\\element{{{grp_name}}}{{{_wrap_snippet_path(b, level, subject, bank)}}}")
                    else:
                        item = static_by_id.get(qid)
                        if item:
                            all_questions_tex.append(f"\\element{{{grp_name}}}{{{_wrap_snippet_path(item[0], item[1], subject, bank)}}}")
        else:
            req_n = max(1, int(count_or_ids))
            static_blocks = []
            if bank_src in ("all", "static") and static_items:
                static_blocks = [(b, h) for b, h in static_items if is_question_compatible(b, answer_fmt)]

            use_dyn = dyn_templates if bank_src in ("all", "dynamic") else []

            if not static_blocks and not use_dyn:
                raise ValueError(
                    f"Aucune question compatible avec le format '{answer_fmt}' dans le thème '{theme}'."
                )

            themes_params.append(f"{theme}/{req_n}")
            seen_sigs = {}

            if bank_src == "dynamic" or (not static_blocks and use_dyn):
                # Tirage 100% dynamique : peut boucler si req_n > len(use_dyn) en créant des tirages distincts
                chosen_tpls = []
                pool_tpls = list(use_dyn)
                while len(chosen_tpls) < req_n:
                    ab_rng.shuffle(pool_tpls)
                    chosen_tpls.extend(pool_tpls)
                chosen_tpls = chosen_tpls[:req_n]
                tpl_totals = Counter(t.id for t in chosen_tpls)
                tpl_idx = Counter()

                if two_ver_bool:
                    for tpl in chosen_tpls:
                        tpl_idx[tpl.id] += 1
                        num_suf = f"-{tpl_idx[tpl.id]}" if tpl_totals[tpl.id] > 1 else ""
                        b_a, b_b = tpl.render_ab_pair(
                            ab_rng,
                            qid_a=f"{tpl.id}{num_suf}-A",
                            qid_b=f"{tpl.id}{num_suf}-B",
                            seen_signatures=seen_sigs.setdefault(tpl.id, set()),
                        )
                        all_questions_tex.append(f"\\element{{{theme}-A}}{{{_wrap_snippet_path(b_a, level, subject, bank)}}}")
                        all_questions_tex.append(f"\\element{{{theme}-B}}{{{_wrap_snippet_path(b_b, level, subject, bank)}}}")
                else:
                    for tpl in chosen_tpls:
                        tpl_idx[tpl.id] += 1
                        qid_inst = f"{tpl.id}-{tpl_idx[tpl.id]}" if tpl_totals[tpl.id] > 1 else tpl.id
                        b = tpl.render_latex_block(
                            ab_rng,
                            qid_override=qid_inst,
                            seen_signatures=seen_sigs.setdefault(tpl.id, set()),
                        )
                        all_questions_tex.append(f"\\element{{{theme}}}{{{_wrap_snippet_path(b, level, subject, bank)}}}")
            else:
                # Pool mixte (statiques + dynamiques) ou 100% statique
                if two_ver_bool:
                    pool_items = [("static", _wrap_snippet_path(b, h, subject, bank)) for b, h in static_blocks]
                    pool_items.extend([("dyn", tpl) for tpl in use_dyn])
                    ab_rng.shuffle(pool_items)
                    n = max(1, min(req_n, len(pool_items)))
                    sel_a = pool_items[:n]
                    blocks_a, blocks_b = [], []
                    used_dyn_ids = set()

                    for kind, item in sel_a:
                        if kind == "dyn":
                            used_dyn_ids.add(item.id)
                            b_a, b_b = item.render_ab_pair(
                                ab_rng,
                                qid_a=f"{item.id}-A",
                                qid_b=f"{item.id}-B",
                                seen_signatures=seen_sigs.setdefault(item.id, set()),
                            )
                            blocks_a.append(_wrap_snippet_path(b_a, level, subject, bank))
                            blocks_b.append(_wrap_snippet_path(b_b, level, subject, bank))
                        else:
                            blocks_a.append(item)

                    # Compléter B avec des questions inédites (statiques ou dynamiques restantes) pour les slots statiques de A
                    needed_b = n - len(blocks_b)
                    if needed_b > 0:
                        rem = [it for it in pool_items[n:] if not (it[0] == "dyn" and it[1].id in used_dyn_ids)]
                        chosen_b_extra = rem[:needed_b]
                        for kind, item in chosen_b_extra:
                            if kind == "dyn":
                                b_b = item.render_latex_block(
                                    ab_rng,
                                    qid_override=f"{item.id}-B",
                                    seen_signatures=seen_sigs.setdefault(item.id, set()),
                                )
                                blocks_b.append(_wrap_snippet_path(b_b, level, subject, bank))
                            else:
                                blocks_b.append(item)
                        if len(blocks_b) < n:
                            fill_static = [b for k, b in sel_a if k == "static"]
                            ab_rng.shuffle(fill_static)
                            blocks_b.extend(fill_static[: n - len(blocks_b)])

                    if blocks_a == blocks_b and len(blocks_b) > 1:
                        blocks_b = _shuffle_different_order(blocks_b, ab_rng)
                    for b in blocks_a:
                        all_questions_tex.append(f"\\element{{{theme}-A}}{{{b}}}")
                    for b in blocks_b:
                        all_questions_tex.append(f"\\element{{{theme}-B}}{{{b}}}")
                else:
                    prepared = [_wrap_snippet_path(b, h, subject, bank) for b, h in static_blocks]
                    for tpl in use_dyn:
                        b = tpl.render_latex_block(
                            ab_rng,
                            qid_override=tpl.id,
                            seen_signatures=seen_sigs.setdefault(tpl.id, set()),
                        )
                        prepared.append(_wrap_snippet_path(b, level, subject, bank))
                    for b in prepared:
                        all_questions_tex.append(f"\\element{{{theme}}}{{{b}}}")

    questions_block = "\n".join(all_questions_tex)

    placeholder = "\\IfFileExists{questions_imports.tex}{\\input{questions_imports.tex}}{}"
    template = template.replace(placeholder, f"% --- QUESTIONS STANDALONE ---\n{questions_block}\n")

    escaped_classe = escape_latex(classe)
    escaped_subject = escape_latex(subject)
    escaped_domain = escape_latex(exam_domain(theme_domains))
    themes_str = ",".join(themes_params)

    shuffle_val = "1" if shuffle in (True, 1, "1") else "0"
    show_themes_val = "1" if show_themes in (True, 1, "1") else "0"
    fixed_selection_val = "1" if fixed_selection in (True, 1, "1") else "0"
    short_val = "1" if short_answer_mode in (True, 1, "1") else "0"
    two_ver_val = "1" if two_ver_bool else "0"

    template = re.sub(r"\\csvreader\[head to column names\]\{.*?\}", lambda _m: r"\csvreader[head to column names]{students.csv}", template)
    template = _sub_providecommand(template, "targetclasse", escaped_classe)
    template = _sub_providecommand(template, "targetsubject", escaped_subject)
    template = _sub_providecommand(template, "targetdomain", escaped_domain)
    template = _sub_providecommand(template, "targetthemes", themes_str)
    template = _sub_providecommand(template, "globalshuffle", shuffle_val)
    template = _sub_providecommand(template, "targetcolumns", effective_cols)
    template = _sub_providecommand(template, "targetspacing", spacing)
    template = _sub_providecommand(template, "showthemes", show_themes_val)
    template = _sub_providecommand(template, "fixedselection", fixed_selection_val)
    template = _sub_providecommand(template, "qcmseed", seed)
    template = _sub_providecommand(template, "shortanswermode", short_val)
    template = _sub_providecommand(template, "paperformat", paper_val)
    template = _sub_providecommand(template, "twoversions", two_ver_val)

    anon_val = "1" if (anonymous_mode and not is_solution) else "0"
    if anonymous_copies is None:
        students_csv = students_csv or os.path.join(base_dir, "students.csv")
        count_students = 0
        if os.path.exists(students_csv):
            from utils.csv_helper import read_text_with_fallback

            lines = [ln for ln in read_text_with_fallback(students_csv).splitlines() if ln.strip()]
            count_students = max(0, len(lines) - 1)
        anonymous_copies = max(1, count_students + 2) if count_students > 0 else 30

    template = _sub_providecommand(template, "anonymousmode", anon_val)
    template = _sub_providecommand(template, "anonymouscopies", int(anonymous_copies))


    def abs_snippet_repl(match):
        rel_sub_path = match.group(1)
        abs_path = os.path.join(bank, rel_sub_path, "snippets").replace("\\", "/")
        return f"{{{abs_path}}}"
    template = re.sub(r"\{src/questions/([^/]+/[^/]+)/snippets/?\}", abs_snippet_repl, template)

    return template


def impose_a5_to_a4_landscape(a5_pdf_path, output_a4_pdf_path):
    """Assemble un PDF de pages A5 portrait en 2-par-page sur A4 paysage (841.89 x 595.28 pt)
    avec un léger trait de coupe vertical pointillé au centre.
    """
    import pymupdf

    src_doc = pymupdf.open(a5_pdf_path)
    out_doc = pymupdf.open()
    a4_w = 841.89
    a4_h = 595.28
    half_w = a4_w / 2.0
    left_rect = pymupdf.Rect(0, 0, half_w, a4_h)
    right_rect = pymupdf.Rect(half_w, 0, a4_w, a4_h)

    try:
        total = len(src_doc)
        for i in range(0, total, 2):
            page = out_doc.new_page(width=a4_w, height=a4_h)
            page.show_pdf_page(left_rect, src_doc, i)
            if i + 1 < total:
                page.show_pdf_page(right_rect, src_doc, i + 1)
            # Trait de coupe discret au centre (x = 148.5 mm)
            shape = page.new_shape()
            shape.draw_line(pymupdf.Point(half_w, 8), pymupdf.Point(half_w, a4_h - 8))
            shape.finish(color=(0.65, 0.65, 0.65), width=0.5, dashes="[4 4] 0")
            shape.commit()

        out_dir = os.path.dirname(output_a4_pdf_path)
        if out_dir:
            os.makedirs(out_dir, exist_ok=True)
        out_doc.save(output_a4_pdf_path)
    finally:
        out_doc.close()
        src_doc.close()
    return output_a4_pdf_path


def build_answer_key_from_latex(full_latex, short_answer_mode=False):
    """Extrait le dictionnaire {qid: metadata} directement du LaTeX monolithique généré.
    Garantit une synchronisation à 100 % avec les questions dynamiques (y compris paires A/B et doublons).
    """
    answer_key = {}
    answer_fmt = "short" if short_answer_mode in (True, 1, "1") else "qcm"
    if not full_latex:
        return answer_key

    for m in re.finditer(r"\\element\{([^}]+)\}", full_latex):
        raw_theme = m.group(1).strip()
        theme_clean = re.sub(r"^MANUAL", "", raw_theme)
        theme_clean = re.sub(r"-(?:A|B)$", "", theme_clean)
        block, _ = extract_balanced_block(full_latex, m.end())
        if not block:
            continue
        meta = extract_question_metadata(block, theme_name=theme_clean, answer_format=answer_fmt)
        if meta and meta.get("qid"):
            answer_key[meta["qid"]] = meta

    return answer_key


def build_answer_key(base_dir, level, subject, selected_data, short_answer_mode=False, banque_dir=None):
    """Construit le dictionnaire {qid: metadata} des réponses attendues pour une évaluation."""
    bank = os.fspath(bank_root(base_dir, banque_dir))
    answer_key = {}
    answer_fmt = "short" if short_answer_mode in (True, 1, "1") else "qcm"

    for theme, count_or_ids in selected_data:
        items = theme_blocks(bank, level, subject, theme)
        if not items:
            continue

        if isinstance(count_or_ids, list):
            by_id = _index_static_items(items)
            blocks = [by_id[q][0] for q in dict.fromkeys(str(q) for q in count_or_ids) if q in by_id]
        else:
            blocks = [b for b, _home in items if is_question_compatible(b, answer_fmt)]

        for block in blocks:
            meta = extract_question_metadata(block, theme_name=theme, answer_format=answer_fmt)
            if meta and meta.get("qid"):
                answer_key[meta["qid"]] = meta

    return answer_key


def compile_short_catalogue(base_dir, level, subject, themes_list, out_pdf_path, timeout=60, banque_dir=None):
    """Compile un catalogue PDF 2 colonnes adapté au mode Réponses courtes (questions compatibles + corrigés verts)."""
    import shutil
    import tempfile

    base_dir_abs = os.path.abspath(base_dir)
    bank = os.fspath(bank_root(base_dir_abs, banque_dir))
    elements_parts = []
    insertions_parts = []
    total_q = 0
    sample_rng = random.Random(2026)

    for theme in themes_list:
        compatible = [
            (b, home) for b, home in theme_blocks(bank, level, subject, theme) if is_question_compatible(b, "short")
        ]

        dyn_tpls = get_templates(level=level, subject=subject, theme=theme, answer_format="short")
        for tpl in dyn_tpls:
            compatible.append((tpl.render_latex_block(sample_rng), level))

        if not compatible:
            continue

        total_q += len(compatible)
        escaped_t = escape_latex(theme)
        insertions_parts.append(f"\\section*{{Thème : {escaped_t} ({len(compatible)} questions)}}")
        insertions_parts.append(r"\begin{multicols}{2}")
        insertions_parts.append(f"\\insertgroup{{{theme}}}")
        insertions_parts.append(r"\end{multicols}")

        for b, home in compatible:
            m_q = re.search(r"(\\begin\{question(?:mult)?\}\{([^}]+)\}\s*\n?)", b)
            if m_q:
                raw_qid = m_q.group(2).strip()
                qid_disp = escape_latex(raw_qid)
                rest = b[m_q.end():]
                # Placer le badge d'ID après d'éventuelles lignes de commentaires (% format:short, etc.)
                rest_lines = rest.splitlines(keepends=True)
                insert_idx = 0
                while insert_idx < len(rest_lines) and rest_lines[insert_idx].lstrip().startswith("%"):
                    insert_idx += 1
                if is_dynamic_qid(raw_qid):
                    badge = f"{{\\scriptsize\\color{{blue}}\\texttt{{[AUTO {qid_disp}]}}}}~"
                else:
                    badge = f"{{\\scriptsize\\color{{gray}}\\texttt{{[{qid_disp}]}}}}~"
                b = b[:m_q.end()] + "".join(rest_lines[:insert_idx]) + badge + "".join(rest_lines[insert_idx:])

            b_wrapped = f"\\renewcommand{{\\snippetpath}}{{{_snippet_dir(home, subject, bank)}}}\n" + b
            elements_parts.append(f"\\element{{{theme}}}{{{b_wrapped}}}")

    if total_q == 0:
        return False, "Aucune question compatible avec le mode Réponses courtes dans les thèmes sélectionnés."

    escaped_subj = escape_latex(subject)
    escaped_lvl = escape_latex(level)
    tex_doc = rf"""\documentclass[a4paper]{{article}}
\input{{src/preamble.tex}}
\usepackage{{core/qcm_engine}}
\setupAMCShared
\geometry{{a4paper, hmargin=1.2cm, top=2cm, bottom=1.8cm}}
\columnsep=1.0cm
\parindent=0pt

{chr(10).join(elements_parts)}

\begin{{document}}
\setShortAnswerMode
\setProfessorSolution
\begin{{center}}
  {{\Large\bfseries Catalogue Réponses Courtes — {escaped_subj} ({escaped_lvl})}}\\[0.5ex]
  {{\normalsize\itshape Aperçu des questions compatibles (énoncé adapté et corrigé)}}
\end{{center}}
\vspace{{1ex}}

{chr(10).join(insertions_parts)}
\end{{document}}
"""

    from core.compiler import link_or_copy_dir, run_latex_compilation

    tmp_dir = tempfile.mkdtemp(prefix="amc_short_cat_")
    try:
        link_or_copy_dir(os.path.join(base_dir_abs, "core"), os.path.join(tmp_dir, "core"))
        link_or_copy_dir(os.path.join(base_dir_abs, "src"), os.path.join(tmp_dir, "src"))

        tex_path = os.path.join(tmp_dir, "short_catalogue.tex")
        with open(tex_path, "w", encoding="utf-8") as f:
            f.write(tex_doc)

        cmd = ["pdflatex", "-interaction=nonstopmode", "-halt-on-error", "short_catalogue.tex"]
        rc1, out1, err1 = run_latex_compilation(cmd, cwd=tmp_dir, timeout=timeout)
        if rc1 != 0:
            log_path = os.path.join(tmp_dir, "short_catalogue.log")
            if os.path.exists(log_path):
                with open(log_path, encoding="utf-8", errors="ignore") as lf:
                    return False, lf.read()
            return False, (out1 or "") + "\n" + (err1 or "")
        rc2, out2, err2 = run_latex_compilation(cmd, cwd=tmp_dir, timeout=timeout)
        pdf_tmp = os.path.join(tmp_dir, "short_catalogue.pdf")
        if rc2 == 0 and os.path.exists(pdf_tmp):
            shutil.copy2(pdf_tmp, out_pdf_path)
            return True, ""
        log_path = os.path.join(tmp_dir, "short_catalogue.log")
        if os.path.exists(log_path):
            with open(log_path, encoding="utf-8", errors="ignore") as lf:
                return False, lf.read()
        return False, (out2 or "") + "\n" + (err2 or "")
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
