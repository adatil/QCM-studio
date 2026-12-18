# SPDX-License-Identifier: AGPL-3.0-or-later
import ast
import os
import re

# Color codes for output
RED = "\033[91m"
YELLOW = "\033[93m"
GREEN = "\033[92m"
RESET = "\033[0m"

# Regex patterns
RE_QUESTION = re.compile(r'\\begin\{question(mult)?\}\{(.*?)\}')
RE_ELEMENT = re.compile(r'\\element\{(.*?)\}\{', re.DOTALL)
RE_CHOICES = re.compile(r'\\begin\{(?:choices|reponses)(?:horiz)?\}')
RE_CORRECT = re.compile(r'\\(?:correctchoice|bonne)\b')
RE_SHORT_ANSWER = re.compile(r'\\reponsecourte(?:\[[^\]]*\])?\{')


class NSI1ereRule8Checker(ast.NodeVisitor):
    """Analyseur syntaxique AST strict pour la Règle 8 du programme de 1ère NSI :
    - Pas de slicing (ex: L[1:3], s[i:j], L[-2:], L[::2])
    - Pas de méthode .get(), .extend(), .update(), .pop()
    - Pas de fusion de conteneurs (L1 + L2, [1] + L, L += [4], [*a, *b], d1 | d2)
    """
    def __init__(self):
        self.violations = []

    def visit_Slice(self, node):
        self.violations.append(f"slicing [x:y] (ligne {getattr(node, 'lineno', '?')})")
        self.generic_visit(node)

    def visit_Call(self, node):
        if isinstance(node.func, ast.Attribute):
            method_name = node.func.attr
            if method_name in ("get", "extend", "update", "pop"):
                self.violations.append(f"méthode .{method_name}() interdite (ligne {node.lineno})")
        self.generic_visit(node)

    def visit_BinOp(self, node):
        if isinstance(node.op, ast.Add):
            if isinstance(node.left, ast.List) or isinstance(node.right, ast.List):
                self.violations.append(f"fusion de conteneurs avec '+' (ligne {node.lineno})")
            elif isinstance(node.left, ast.Name) and isinstance(node.right, ast.Name):
                if any(node.left.id.lower().startswith(p) for p in ("l", "liste", "t", "d")) and \
                   any(node.right.id.lower().startswith(p) for p in ("l", "liste", "t", "d")):
                    self.violations.append(f"fusion de conteneurs ({node.left.id} + {node.right.id}, ligne {node.lineno})")
        elif isinstance(node.op, ast.BitOr):
            self.violations.append(f"fusion de conteneurs avec '|' (ligne {node.lineno})")
        self.generic_visit(node)

    def visit_AugAssign(self, node):
        if isinstance(node.op, ast.Add) and isinstance(node.value, ast.List):
            self.violations.append(f"fusion de conteneurs avec '+=' (ligne {node.lineno})")
        self.generic_visit(node)

    def visit_List(self, node):
        for elt in node.elts:
            if isinstance(elt, ast.Starred):
                self.violations.append(f"fusion avec décompression '*' (ligne {node.lineno})")
        self.generic_visit(node)

def strip_latex_comments(content):
    """
    Supprime tous les commentaires LaTeX (% non précédé d'un nombre impair d'anti-slashs)
    pour éviter les faux-positifs dans l'analyse.
    """
    clean_lines = []
    for line in content.splitlines():
        idx = 0
        comment_idx = -1
        while True:
            comment_idx = line.find('%', idx)
            if comment_idx == -1:
                break

            # Compter les anti-slashs précédant le %
            slash_count = 0
            j = comment_idx - 1
            while j >= 0 and line[j] == '\\':
                slash_count += 1
                j -= 1

            if slash_count % 2 == 0:
                # Vrai commentaire
                break
            else:
                # % échappé
                idx = comment_idx + 1

        if comment_idx != -1:
            clean_lines.append(line[:comment_idx])
        else:
            clean_lines.append(line)

    return "\n".join(clean_lines)

RE_NIVEAUX_LINE = re.compile(r"^[ \t]*%[ \t]*niveaux\b(?P<rest>[^\n]*)$", re.IGNORECASE | re.MULTILINE)
RE_LEVEL_TOKEN = re.compile(r"^[a-z0-9][a-z0-9-]*$")


def _canon_level(token):
    import unicodedata

    text = unicodedata.normalize("NFKD", str(token)).encode("ascii", "ignore").decode("ascii")
    return text.strip().casefold()


def _find_bank_root(filepath):
    """Trouve la racine de la banque contenant ``filepath``.

    Gère l'arborescence par niveau (avec ou sans sous-dossiers de domaine, ex.
    ``<banque>/1ere/maths/automatismes/calcul.tex``) ainsi que le rangement par
    matière (``<banque>/maths/[automatismes/]calcul.tex``).
    """
    from pathlib import Path

    from core.bank_levels import is_level_name, is_subject_root

    path = Path(filepath).resolve()
    parents = path.parents
    # Rangement par niveau : <banque>/<niveau>/<matière>/[<domaine>/...]<thème>.tex
    # <niveau> est au moins à parents[1] (parents[0] est la matière ou un domaine).
    best_bank = None
    for idx in range(1, min(len(parents) - 1, 6)):
        cand = parents[idx]
        parent = parents[idx + 1]
        if is_level_name(cand.name):
            best_bank = parent
            if not is_subject_root(parent):
                return best_bank
    if best_bank is not None:
        return best_bank
    # Rangement par matière : <banque>/<matière>/[<domaine>/...]<thème>.tex
    # Remonter tant que le parent est aussi une racine de matière (ex. maths/automatismes → maths).
    subject_bank = None
    for idx in range(0, min(len(parents) - 1, 5)):
        cand = parents[idx]
        if is_subject_root(cand):
            subject_bank = parents[idx + 1]
        elif subject_bank is not None:
            return subject_bank
    if subject_bank is not None:
        return subject_bank
    # Repli historique : <banque>/<niveau>/<matière>/<thème>.tex
    if len(parents) >= 3:
        return parents[2]
    return None


def _known_levels(filepath, bank_root=None):
    """Niveaux de la banque (``<banque>/<niveau>/<matière>/[<domaine>/]<thème>.tex``), ``None`` si indéterminable."""
    from pathlib import Path

    from core.bank_levels import level_dirs

    bank = None
    if bank_root:
        root_path = Path(bank_root).resolve()
        if not filepath or Path(filepath).resolve().is_relative_to(root_path):
            bank = root_path
    if bank is None and filepath:
        bank = _find_bank_root(filepath)
    if bank is None:
        return None
    try:
        names = [n for n in level_dirs(bank) if not n.startswith(".")]
    except OSError:
        return None
    return {_canon_level(n) for n in names} or None


def check_niveaux_tags(content, filepath="", bank_root=None):
    """Valide les tags ``% niveaux: 2nde, 1ere, Terminale`` (banque multi-niveaux).

    Erreurs : syntaxe invalide (``:`` manquant, liste vide, séparateur autre que la virgule,
    niveau mal formé, doublon), tag placé hors de l'en-tête et hors de tout ``\\element``,
    plusieurs tags dans l'en-tête ou dans un même bloc.
    Avertissement : niveau absent de la banque.
    """
    from core.latex_engine import extract_balanced_block

    errors, warnings = [], []
    matches = list(RE_NIVEAUX_LINE.finditer(content))
    if not matches:
        return errors, warnings

    spans = []
    for m_el in re.finditer(r"\\element\s*\{[^{}]*\}", content):
        _block, end = extract_balanced_block(content, m_el.end())
        if end != -1:
            spans.append((m_el.start(), end))
    first_element = spans[0][0] if spans else len(content)
    known = _known_levels(filepath, bank_root=bank_root) if (filepath or bank_root) else None

    header_count = 0
    per_block = {}
    for m in matches:
        line_no = content.count("\n", 0, m.start()) + 1
        where = f"ligne {line_no}"
        rest = m.group("rest")
        stripped = rest.lstrip()
        if not stripped.startswith(":"):
            errors.append(f"Tag niveaux ({where}) : format attendu '% niveaux: 2nde, 1ere, Terminale'.")
            continue
        value = stripped[1:].strip()
        if not value:
            errors.append(f"Tag niveaux ({where}) : liste de niveaux vide.")
            continue
        if re.search(r"[;/|]", value):
            errors.append(f"Tag niveaux ({where}) : séparez les niveaux par des virgules (',').")
            continue
        tokens = [t.strip() for t in value.split(",")]
        if any(not t for t in tokens):
            errors.append(f"Tag niveaux ({where}) : niveau vide (virgule en trop).")
            continue
        seen = set()
        for token in tokens:
            canon = _canon_level(token)
            if not RE_LEVEL_TOKEN.fullmatch(canon):
                errors.append(f"Tag niveaux ({where}) : niveau invalide '{token}'.")
            elif canon in seen:
                errors.append(f"Tag niveaux ({where}) : niveau '{token}' en double.")
            else:
                seen.add(canon)
                if known is not None and canon not in known:
                    warnings.append(f"Tag niveaux ({where}) : niveau '{token}' inconnu dans la banque.")

        pos = m.start()
        if pos < first_element:
            header_count += 1
            if header_count == 2:
                errors.append(f"Tag niveaux ({where}) : un seul tag '% niveaux:' autorisé en en-tête de fichier.")
            continue
        span = next((sp for sp in spans if sp[0] <= pos < sp[1]), None)
        if span is None:
            errors.append(
                f"Tag niveaux ({where}) : à placer en en-tête de fichier (avant le premier \\element) "
                "ou à l'intérieur d'une question."
            )
            continue
        per_block[span] = per_block.get(span, 0) + 1
        if per_block[span] == 2:
            errors.append(f"Tag niveaux ({where}) : un seul tag '% niveaux:' par question.")
    return errors, warnings


def check_file(filepath, bank_root=None):
    errors = []
    warnings = []
    q_ids = []

    try:
        with open(filepath, encoding='utf-8') as f:
            content = f.read()
    except Exception as e:
        return [f"Could not read file: {e}"], [], []

    # Nettoyage des commentaires pour éviter les faux-positifs
    clean_content = strip_latex_comments(content)

    # 1. Global matching of elements and questions
    all_questions = RE_QUESTION.findall(clean_content)
    for _q_type, q_id in all_questions:
        q_ids.append(q_id)
        if "_" in q_id:
            warnings.append(f"Question ID '{q_id}' contains underscores (prefer hyphens).")

    # 2. Check blocks
    chunks = re.split(r'\\begin\{question(?:mult)?\}', clean_content)
    for chunk in chunks[1:]:
        q_id_match = re.search(r'\{(.*?)\}', chunk)
        q_id = q_id_match.group(1) if q_id_match else "unknown"

        has_choices = bool(RE_CHOICES.search(chunk))
        has_short = bool(RE_SHORT_ANSWER.search(chunk))
        if not has_choices and not has_short:
            errors.append(f"Question '{q_id}': Missing \\begin{{choices}} or \\reponsecourte.")
        elif has_choices and not RE_CORRECT.search(chunk):
            errors.append(f"Question '{q_id}': Missing \\correctchoice.")

    # 3. Check element wrapping & Rule 5 (element name == filename)
    element_names = RE_ELEMENT.findall(clean_content)
    element_count = len(element_names)
    expected_element = os.path.splitext(os.path.basename(filepath))[0]

    for name in element_names:
        if name and name[-1].isdigit():
            errors.append(f"CRITICAL: \\element name '{name}' ends with a digit. AMC will crash with 'Missing number'.")
        if name != expected_element:
            errors.append(f"Règle 5 violation: \\element{{{name}}} ne correspond pas au nom de fichier '{expected_element}'.")

    question_count = len(all_questions)
    if element_count < question_count:
        errors.append(f"Found {question_count} questions but only {element_count} \\element blocks. Some questions might be orphaned.")

    # 4. Check for unbalanced braces (ignore escaped \{ and \})
    open_braces = 0
    close_braces = 0
    for idx, ch in enumerate(clean_content):
        if ch == '{' or ch == '}':
            slash_count = 0
            j = idx - 1
            while j >= 0 and clean_content[j] == '\\':
                slash_count += 1
                j -= 1
            if slash_count % 2 == 1:
                continue
            if ch == '{':
                open_braces += 1
            else:
                close_braces += 1
    if open_braces != close_braces:
        errors.append(f"Unbalanced braces: {open_braces} open '{{' vs {close_braces} close '}}'.")

    # 5. Check for raw underscores (outside math mode)
    content_no_math = re.sub(r'\$.*?\$', '', clean_content, flags=re.DOTALL)
    content_no_math = re.sub(r'\\\[.*?\\\]', '', content_no_math, flags=re.DOTALL)
    raw_underscores = len(re.findall(r'(?<!\\)_', content_no_math))
    if raw_underscores > 0:
        warnings.append(f"Found {raw_underscores} unprotected underscore(s) '_'. This often causes 'Missing $' errors in LaTeX.")

    # 6. Tags « % niveaux: » (banque multi-niveaux) — analysés sur le contenu brut (commentaires)
    niv_errors, niv_warnings = check_niveaux_tags(content, filepath, bank_root=bank_root)
    errors.extend(niv_errors)
    warnings.extend(niv_warnings)

    # 7. Règle 8 (1ère NSI : pas de .get(), pas de slicing, pas de fusion de conteneurs)
    norm_path = filepath.replace("\\", "/")
    if "1ere/nsi" in norm_path:
        if re.search(r"\.get\(", clean_content):
            errors.append("Règle 8 violation (1ère NSI): la méthode .get() est interdite.")
        if re.search(r"[a-zA-Z0-9_]+\[[^\[\]\n\$\\\\]*:[^\[\]\n\$\\\\]*\]", clean_content):
            errors.append("Règle 8 violation (1ère NSI): le découpage (slicing) est interdit.")

        # Contrôle approfondi via AST des snippets Python référencés
        snippets_dir = os.path.join(os.path.dirname(filepath), "snippets")
        for snip_name in re.findall(r"\\codeSNT\{([^}]+)\}", clean_content):
            snip_path = os.path.join(snippets_dir, f"{snip_name}.py")
            if os.path.exists(snip_path):
                try:
                    with open(snip_path, encoding="utf-8") as sf:
                        snip_c = sf.read()
                    try:
                        tree = ast.parse(snip_c)
                        checker = NSI1ereRule8Checker()
                        checker.visit(tree)
                        for viol in checker.violations:
                            errors.append(f"Règle 8 violation dans snippet '{snip_name}.py': {viol}.")
                    except SyntaxError:
                        # Ignorer les snippets de pseudo-code ou d'assembleur AQA (ex: nsi-asm-*)
                        if not snip_name.startswith("nsi-asm-"):
                            errors.append(f"Erreur de syntaxe Python dans snippet '{snip_name}.py'.")
                except Exception as e:
                    errors.append(f"Impossible de lire le snippet '{snip_name}.py': {e}")

    return errors, warnings, q_ids

def resolve_lint_target(questions_root, path=None, level=None, subject=None):
    """Détermine la cible du linter.

    - path : fichier .tex ou dossier explicite (prioritaire) ;
    - level / subject : restreint à <questions_root>/<niveau>[/<matière>] ;
    - rien : toute la banque (questions_root).
    """
    if path:
        return path
    target = questions_root
    if level:
        target = os.path.join(target, level)
        if subject:
            target = os.path.join(target, subject)
    elif subject:
        raise ValueError("--subject nécessite --level")
    return target


def _iter_tex_files(target):
    if os.path.isfile(target):
        if target.endswith(".tex"):
            yield target
        return
    for root, dirs, files in os.walk(target):
        dirs.sort()
        for file in sorted(files):
            if file.endswith(".tex"):
                yield os.path.join(root, file)


def run_linter(base_dir=None, bank_root=None):
    """Analyse un dossier (récursivement) ou un fichier .tex unique.

    ``base_dir`` absent : banque active (:func:`core.paths.bank_root`).
    ``bank_root`` : racine explicite de la banque pour valider les tags ``% niveaux:``
    (déduite automatiquement de chaque fichier si absente).
    Note : la détection des ID dupliqués ne couvre que la cible analysée ;
    ``scripts/linter.py --banque <racine>`` reste l'analyse globale de référence.
    """
    if base_dir is None:
        from core.paths import bank_root as default_bank_root

        base_dir = os.fspath(default_bank_root())
        if bank_root is None:
            bank_root = base_dir
    all_errors = {}
    all_warnings = {}
    global_ids = {}

    exit_code = 0
    total_files = 0
    total_questions = 0

    if not os.path.exists(base_dir):
        print(f"{RED}Cible introuvable : {base_dir}{RESET}")
        return 1

    for filepath in _iter_tex_files(base_dir):
        total_files += 1
        errors, warnings, ids = check_file(filepath, bank_root=bank_root)

        total_questions += len(ids)

        for q_id in ids:
            if q_id in global_ids:
                errors.append(f"CRITICAL: Duplicate Question ID '{q_id}' already exists in {global_ids[q_id]}")
            else:
                global_ids[q_id] = filepath

        if errors:
            all_errors[filepath] = errors
            exit_code = 1
        if warnings:
            all_warnings[filepath] = warnings

    # Output report
    print("\n--- AMC-QCM Linter Report ---")
    print(f"Scanned {total_files} files, {total_questions} questions.\n")

    if all_errors:
        print(f"{RED}CRITICAL ERRORS FOUND:{RESET}")
        for file, errs in all_errors.items():
            print(f"  [{file}]")
            for e in errs:
                print(f"    - {e}")
        print("")

    if all_warnings:
        print(f"{YELLOW}WARNINGS:{RESET}")
        for file, warns in all_warnings.items():
            print(f"  [{file}]")
            for w in warns:
                print(f"    - {w}")
        print("")

    if exit_code == 0:
        print(f"{GREEN}Linter passed successfully!{RESET}\n")
    else:
        print(f"{RED}Linter failed. Please fix critical errors before building.{RESET}\n")

    return exit_code
