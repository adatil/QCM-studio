#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Module de Service IA pour la génération automatique de questions QCM.
Conforme aux spécifications de CLAUDE.md :
- Garantie d'unicité et de non-collision des IDs (détection et renumérotation automatique).
- Encodage strict du nom de groupe LaTeX identique au fichier cible.
- Règles pédagogiques adaptées au niveau (NSI, SNT, Maths, Histoire).
- Invocation sécurisée de Claude CLI en sandbox isolé sans permissions d'outils.
- Validation sandbox pdflatex avec contrôle de présence de questions dans layout.csv.
"""

import glob
import json
import os
import re
import shutil
import tempfile
import unicodedata

from core import ai_cli, albert_client, config
from core import llm_openai_compat as llm

# Ré-exports historiques (utilisés par d'autres modules)
from core.ai_cli import get_agy_cli_path, get_claude_cli_path  # noqa: F401
from core.paths import questions_dir


def get_courses_dir():
    """Dossier des supports de cours (``paths.courses_dir`` / ``AMC_COURSES_DIR``).

    Relu à chaque appel : une modification dans Paramètres (``save_user_config``) est prise en
    compte sans redémarrage.
    """
    return config.courses_dir()


# Compatibilité : valeur figée à l'import (préférer get_courses_dir()).
TWAKE_BASE_PATH = get_courses_dir()

FRENCH_STOPWORDS = {
    "les", "des", "une", "pour", "dans", "avec", "sur", "aux", "par",
    "est", "sont", "que", "qui", "quel", "quelle", "quels", "quelles",
    "leur", "leurs", "cette", "ces", "cet", "tout", "tous", "toute", "toutes",
    "cours", "fiche", "chapitre", "partie", "theme"
}


def normalize_search_text(text):
    """Supprime accents et ponctuation pour comparaison floue."""
    if not text:
        return ""
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = re.sub(r"[^a-zA-Z0-9]+", " ", text).lower().strip()
    return text


def is_automatismes(subject="", domain=""):
    """``True`` pour le domaine « automatismes » des maths (ou l'ancienne matière homonyme)."""
    return "automatisme" in f"{subject or ''} {domain or ''}".lower()


def find_twake_courses(level="", subject="", topic="", max_results=25, domain=""):
    """
    Recherche et classe intelligemment les cours (paths.courses_dir) correspondants
    au niveau, à la matière et au sujet renseignés.
    Retourne une liste de tuples : (label_affiche, chemin_absolu, score)
    """
    base_path = get_courses_dir()
    if not os.path.isdir(base_path):
        return []

    lvl = level.lower() if level else ""
    subj = subject.lower() if subject else ""
    norm_topic = normalize_search_text(topic)
    topic_words = [
        w for w in norm_topic.split()
        if len(w) >= 3 and w not in FRENCH_STOPWORDS
    ]

    # Mots-clés pour filtrer les répertoires principaux du dossier de cours
    keywords = []
    if "nsi" in subj:
        # En NSI, cibler exclusivement les dossiers NSI pour ne pas mélanger avec la spé Maths
        keywords.extend(["nsi terminale", "nsi-2025", "nsi"])
    elif "snt" in subj:
        keywords.extend(["snt"])
    elif is_automatismes(subj, domain):
        keywords.extend(["maths specifiques-2026-2027", "premiere spécialité-2026-2027", "seconde-2026-2027", "cahier de calcul", "automatismes"])
    else:
        # Maths ou général
        if "2nde" in lvl or "seconde" in lvl:
            keywords.extend(["seconde-2026-2027", "seconde-2025", "seconde"])
        elif "1ere" in lvl or "premiere" in lvl:
            keywords.extend(["premiere spécialité-2026-2027", "premiere spécialité-2025", "premiere"])
        elif "term" in lvl:
            keywords.extend(["terminale-spe-expert", "terminale", "maths complémentaires"])

    matching_dirs = []
    for d in os.listdir(base_path):
        dp = os.path.join(base_path, d)
        if os.path.isdir(dp) and not d.startswith("."):
            dl = d.lower()
            if any(k in dl for k in keywords):
                matching_dirs.append(dp)

    if not matching_dirs:
        # Repli sur les dossiers généraux non cachés
        matching_dirs = [
            os.path.join(base_path, d)
            for d in os.listdir(base_path)
            if os.path.isdir(os.path.join(base_path, d)) and not d.startswith(".")
        ]

    # Regex d'exclusion précise pour ne pas exclure 'standards' avec 'ds'
    re_excluded = re.compile(r"(?:elea|corrige|exercice|\bds\d*\b)", re.IGNORECASE)

    candidates = []
    for td in matching_dirs:
        for root, _, files in os.walk(td):
            if any(part.startswith(".") for part in root.split(os.sep)):
                continue
            for f in files:
                ext = os.path.splitext(f)[1].lower()
                if ext in (".tex", ".pdf", ".html"):
                    fl = f.lower()
                    is_auto = "automatisme" in fl or "fascicule" in fl
                    # On cible les fichiers de cours, topos, fiches, résumés ou fascicules d'automatismes
                    is_doc = any(k in fl for k in ("cours", "resume", "topo", "fiche", "synthese", "pionnier", "repere")) or is_auto
                    if is_doc and not re_excluded.search(fl):
                        full_p = os.path.join(root, f)
                        rel_p = os.path.relpath(full_p, base_path)
                        candidates.append((rel_p, full_p))

    def compute_score(item):
        rel_p, full_p = item
        score = 0
        rl = rel_p.lower()
        norm_rel = normalize_search_text(rel_p)
        rel_tokens = set(norm_rel.split())

        # Priorité aux automatismes (domaine des maths) si demandé
        if is_automatismes(subj, domain):
            if "annexe" in rl:
                score += 1000  # Document officiel BO du dossier 1ère (référence absolue)
            if "automatisme" in rl:
                score += 250
            if "fascicule" in rl:
                score += 200

        # Priorité au niveau sélectionné
        if "1ere" in lvl or "premiere" in lvl:
            if "premiere" in rl:
                score += 200
        elif "2nde" in lvl or "seconde" in lvl:
            if "seconde" in rl:
                score += 200

        # Priorité à l'année en cours
        if "2026-2027" in rl:
            score += 100
        elif "2025-2026" in rl or "2025" in rl:
            score += 30

        # Priorité aux correspondances exactes de mots du sujet (tokens entiers)
        for w in topic_words:
            if w in rel_tokens:
                score += 150
            elif w in norm_rel:
                score += 50

        # Préférer le fichier source TeX (meilleure fidélité des maths/code) au PDF
        if full_p.endswith(".tex"):
            score += 25
        elif full_p.endswith(".html"):
            score += 20
        return score

    scored = []
    for rel_p, full_p in candidates:
        score = compute_score((rel_p, full_p))
        parts = rel_p.split(os.sep)
        year_or_level = parts[0]
        chap = parts[1] if len(parts) > 2 else ""
        filename = os.path.basename(full_p)
        if full_p.endswith(".tex"):
            badge = "📄 [TeX]"
        elif full_p.endswith(".html"):
            badge = "🌐 [HTML]"
        else:
            badge = "📕 [PDF]"
        if chap:
            label = f"{badge} [{year_or_level[:12]}] {chap} ➔ {filename}"
        else:
            label = f"{badge} {year_or_level} ➔ {filename}"
        scored.append((label, full_p, score))

    scored.sort(key=lambda x: x[2], reverse=True)
    return scored[:max_results]


def get_existing_ids(tex_path):
    """Extrait tous les IDs de questions d'un fichier .tex."""
    if not os.path.exists(tex_path):
        return set()
    with open(tex_path, encoding="utf-8", errors="ignore") as f:
        content = f.read()
    return set(re.findall(r"\\begin\{question(?:mult)?\}\{([^}]+)\}", content))


def get_all_existing_ids(base_dir):
    """Scanne tous les fichiers .tex de la banque active (:func:`bank_root`) pour collecter les IDs."""
    all_ids = set()
    for tex_file in glob.glob(os.path.join(os.fspath(questions_dir(base_dir)), "**", "*.tex"), recursive=True):
        all_ids |= get_existing_ids(tex_file)
    return all_ids


def get_next_available_id_number(target_path, theme_name):
    """Calcule le prochain numéro disponible pour les IDs du thème."""
    existing_in_file = get_existing_ids(target_path)
    max_num = 0
    clean_prefix = sanitize_theme_name(theme_name)
    pattern = rf"{re.escape(clean_prefix)}-(\d+)"
    for qid in existing_in_file:
        m = re.search(pattern, qid)
        if m:
            try:
                num = int(m.group(1))
                if num > max_num:
                    max_num = num
            except ValueError:
                pass
    return max_num + 1


def sanitize_theme_name(name):
    """Normalise un nom de thème en identifiant LaTeX ASCII propre (sans accent ni underscore, ne finissant pas par un chiffre)."""
    name = unicodedata.normalize("NFD", name)
    name = "".join(c for c in name if unicodedata.category(c) != "Mn")
    name = name.lower().replace(" ", "-").replace("_", "-")
    name = re.sub(r"[^a-z0-9\-]", "", name).strip("-")
    if not name:
        return "questions"
    # Si le nom se termine par un chiffre, ajouter un suffixe pour éviter le crash AMC 'Missing number' sur \element{...}
    if name[-1].isdigit():
        name = f"{name}-q"
    return name


def fix_foreach_in_code(text):
    """Garantit que tout \\foreach a bien son corps d'instructions entouré d'accolades { ... }."""
    p = re.compile(r"\\foreach\s+([^{]+?)\s*in\s*(\{[^}]+\})")
    result = []
    last_end = 0
    for m in p.finditer(text):
        result.append(text[last_end:m.start()])
        header = m.group(0)
        pos = m.end()
        while pos < len(text) and text[pos].isspace():
            pos += 1
        if pos < len(text) and text[pos] == "{":
            result.append(text[m.start():pos])
            last_end = pos
        else:
            stmt_start = pos
            depth = 0
            while pos < len(text):
                c = text[pos]
                if c == "\\":
                    pos += 2
                    continue
                elif c == "{":
                    depth += 1
                elif c == "}":
                    depth -= 1
                elif c == ";" and depth == 0:
                    pos += 1
                    break
                pos += 1
            stmt = text[stmt_start:pos].strip()
            result.append(f"{header} {{ {stmt} }}")
            last_end = pos
    result.append(text[last_end:])
    return "".join(result)


def sanitize_tikz_blocks(text):
    """
    Assainit les blocs tikzpicture :
    1. Supprime les lignes vides (qui créent des \\par interdits dans \\element et \\pgffor).
    2. Encapsule tout \\foreach sans accolades autour de son instruction.
    Empêche l'erreur fatale LaTeX : '! Paragraph ended before \\pgffor@next was complete'.
    """
    def clean_tikz_inner(m):
        opt = m.group(1) or ""
        body = m.group(2)
        lines = [ln for ln in body.splitlines() if ln.strip()]
        cleaned_body = "\n".join(lines)
        cleaned_body = fix_foreach_in_code(cleaned_body)
        return f"\\begin{{tikzpicture}}{opt}\n{cleaned_body}\n\\end{{tikzpicture}}"

    return re.sub(r"\\begin\{tikzpicture\}(\[[^\]]*\])?([\s\S]*?)\\end\{tikzpicture\}", clean_tikz_inner, text)


def sanitize_latex_code(latex_code):
    """
    Assainit le code LaTeX généré en remplaçant les commandes verbatim incompatibles
    avec les arguments de macros LaTeX (ex: \\element{...}{...}) par des équivalents sûrs (\\texttt),
    et en sécurisant la syntaxe TikZ (lignes vides, boucles \\foreach).
    Empêche les erreurs fatales LaTeX :
    - '! Paragraph ended before \\@xverbatim was complete'
    - '! Paragraph ended before \\pgffor@next was complete'
    """
    if not latex_code:
        return ""

    # 1. Remplacement des blocs \begin{verbatim}...\end{verbatim} et \begin{lstlisting}...\end{lstlisting}
    def replace_verbatim_block(m):
        content = m.group(2).strip()
        lines = content.splitlines()
        clean_lines = []
        for line in lines:
            stripped = line.lstrip()
            indent = len(line) - len(stripped)
            prefix = r"\mbox{\quad}" * (indent // 2) if indent > 0 else ""
            esc = stripped.replace("\\", r"\textbackslash{}")
            esc = esc.replace("_", r"\_").replace("&", r"\&").replace("%", r"\%")
            esc = esc.replace("#", r"\#").replace("$", r"\$").replace("^", r"\^{}")
            clean_lines.append(prefix + esc)
        joined = r"\\ ".join(clean_lines) if clean_lines else ""
        return r"\begin{quote}\ttfamily " + joined + r"\end{quote}"

    code = re.sub(r"\\begin\{(verbatim|lstlisting)\}([\s\S]*?)\\end\{\1\}", replace_verbatim_block, latex_code)

    # 2. Remplacement de \verb|...| ou \verb*|...| ou \lstinline|...|
    def replace_verb_inline(m):
        inner = m.group(2)
        esc = inner.replace("\\", r"\textbackslash{}")
        esc = esc.replace("_", r"\_").replace("&", r"\&").replace("%", r"\%").replace("#", r"\#")
        return r"\texttt{" + esc + "}"

    code = re.sub(r"\\(?:verb\*?|lstinline)([^a-zA-Z0-9\s])(.*?)\1", replace_verb_inline, code)

    # 3. Assainissement automatique des blocs TikZ (courbes, figures, repères)
    code = sanitize_tikz_blocks(code)

    return code


def extract_balanced_arg(text, start_pos):
    """Extrait le contenu entre accolades équilibrées à partir d'une position start_pos."""
    open_idx = text.find("{", start_pos)
    if open_idx == -1:
        return "", start_pos
    depth = 1
    idx = open_idx + 1
    n = len(text)
    while idx < n and depth > 0:
        c = text[idx]
        if c == "\\":
            idx += 2
            continue
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return text[open_idx + 1:idx], idx + 1
        idx += 1
    return text[open_idx + 1:idx], idx


def extract_choices_with_balanced_braces(body):
    """Extrait correctement les choix (correctchoice, wrongchoice, bonne, mauvaise) avec accolades imbriquées."""
    correct = []
    wrong = []
    patterns = [
        (r"\\correctchoice\b|\\bonne\b", correct),
        (r"\\wrongchoice\b|\\mauvaise\b", wrong)
    ]
    for pattern, target_list in patterns:
        for m in re.finditer(pattern, body):
            content, _ = extract_balanced_arg(body, m.end())
            if content:
                target_list.append(content.strip())
    return correct, wrong


def get_pedagogical_guidelines(level, subject, question_format="qcm", domain=""):
    """Retourne les contraintes de programme spécifiques documentées dans CLAUDE.md."""
    subj = str(subject).lower()
    guidelines = []

    if "nsi" in subj:
        guidelines.append(
            "RÈGLES NSI :\n"
            "- Les lois de De Morgan ne sont PAS au programme. Ne PAS les mentionner ni les opposer dans les distracteurs.\n"
            "- Portes logiques : symbologie US/ANSI uniquement. Pas de simple question de reconnaissance de nom de porte.\n"
            "- Programmation Python : manipulations de base uniquement. PAS d'effets de bord, PAS de slicing (ex: L[1:3]), PAS de méthode .get() sur les dictionnaires, PAS de fusion de conteneurs."
        )

    if "snt" in subj:
        guidelines.append(
            "RÈGLES SNT :\n"
            "- Pas de notions trop techniques (pas de NAT, pas d'adresses MAC complexes, pas de programmation de sockets).\n"
            "- En Python : niveau initiation très simple (pas de listes, pas de boucles complexes)."
        )

    if "histoire" in subj or subj in ("hg", "geographie"):
        guidelines.append(
            "RÈGLES HISTOIRE-GÉOGRAPHIE :\n"
            "- Éviter absolument les anachronismes absurdes (pas de technologie moderne en Antiquité).\n"
            "- Privilégier des distracteurs pédagogiques plausibles ou des contrastes historiques réels (dates proches, acteurs contemporains, repères géographiques)."
        )

    if any(k in subj for k in ("physique", "chimie", "pc")):
        guidelines.append(
            "RÈGLES PHYSIQUE-CHIMIE :\n"
            "- Toujours préciser les unités du Système International (SI) et un nombre cohérent de chiffres significatifs.\n"
            "- Soigner les notations chimiques (indices/exposants, ex. $\\text{H}_2\\text{O}$, $\\text{Fe}^{2+}$) et les grandeurs physiques.\n"
            "- Construire les distracteurs à partir d'erreurs classiques (oubli de conversion d'unité, inversion numérateur/dénominateur, facteur 10)."
        )

    if "svt" in subj:
        guidelines.append(
            "RÈGLES SVT :\n"
            "- Employer un vocabulaire scientifique rigoureux (cellule, allèle, enzyme, subduction, etc.) sans formulation finaliste.\n"
            "- Privilégier l'interprétation de protocoles expérimentaux (témoin vs expérience) et de données chiffrées."
        )

    if "ses" in subj:
        guidelines.append(
            "RÈGLES SES :\n"
            "- Distinguer rigoureusement corrélation et causalité, valeur et volume, stock et flux.\n"
            "- Appuyer les distracteurs sur des confusions économiques/sociologiques classiques."
        )

    if any(k in subj for k in ("francais", "lettre")):
        guidelines.append(
            "RÈGLES FRANÇAIS / LETTRES :\n"
            "- Orthographe, ponctuation et accords irréprochables.\n"
            "- S'appuyer sur des procédés littéraires, notions grammaticales ou citations courtes précises."
        )

    if "philo" in subj:
        guidelines.append(
            "RÈGLES PHILOSOPHIE :\n"
            "- Formuler des distinctions conceptuelles rigoureuses (être/devoir-être, légal/légitime, liberté/licence, etc.) sans caricaturer les thèses des auteurs."
        )

    if "emc" in subj:
        guidelines.append(
            "RÈGLES EMC :\n"
            "- Formulation neutre, factuelle et adossée aux principes républicains, aux institutions et aux textes officiels."
        )

    if any(k in subj for k in ("anglais", "espagnol", "allemand", "italien")):
        guidelines.append(
            "RÈGLES LANGUES VIVANTES :\n"
            "- Rédiger l'énoncé et les choix dans la langue cible (ou en français uniquement pour les questions de compréhension), avec un lexique adapté au niveau CECRL."
        )

    if is_automatismes(subj, domain):
        guidelines.append(
            "RÉFÉRENTIEL OFFICIEL DES AUTOMATISMES (BO N° 24 DU 12 JUIN 2025 - ÉPREUVE ANTICIPÉE DE MATHÉMATIQUES) :\n"
            "Ce document officiel définit strictement les 6 familles d'automatismes évaluables sans calculatrice :\n"
            "\n"
            "1. CALCUL NUMÉRIQUE ET ALGÉBRIQUE :\n"
            "- Comparer deux nombres directement ou par calcul (différence A - B ou quotient x/y si x, y > 0).\n"
            "- Opérations et comparaisons entre fractions simples (somme, produit, quotient de fractions a/b / c/d).\n"
            "- Opérations sur les puissances de 10 et puissances entières.\n"
            "- Passer d'une écriture à une autre (décimale, fractionnaire, pourcentage).\n"
            "- Estimer un ordre de grandeur et s'assurer de la vraisemblance d'un résultat.\n"
            "- Effectuer des conversions d'unités (longueurs, aires, volumes, contenances, durées, vitesses, masses).\n"
            "- Calcul littéral élémentaire :\n"
            "  * Expressions additives : -(a + b) = -a - b, -(a - b) = b - a.\n"
            "  * Multiplicatives : x = 1*x, x = x/1, (-1)*a = -a, 0 = 0x, 0/a = 0, x/a = (1/a)*x, ab/c = a*(b/c) = (a/c)*b.\n"
            "  * Fractions de fractions : 1/(1/a) = a, 1/(a/b) = b/a, (a/b)/(c/d) = (ad)/(bc).\n"
            "- Développer, factoriser, réduire une expression algébrique simple :\n"
            "  * Identités remarquables : (a + b)², (a - b)², (a + b)(a - b).\n"
            "  * Factorisation par facteur commun : ax² + bx, ax + bx.\n"
            "- Résoudre une équation : x² = a, ax + b = cx + d, a/x = b, ou inéquation du 1er degré.\n"
            "- Isoler une variable dans une égalité en comportant plusieurs (ex: Ec = 1/2 m v², U = R*I, etc.).\n"
            "- Application numérique directe d'une formule.\n"
            "- Solutions d'une équation produit nul (A(x)*B(x) = 0).\n"
            "- Signe d'une expression du 1er degré (ax+b) ou factorisée du second degré.\n"
            "\n"
            "2. PROPORTIONS ET POURCENTAGES :\n"
            "- Calculer, appliquer, exprimer une proportion sous différentes formes (décimale, fraction, pourcentage).\n"
            "- Utiliser une proportion pour calculer une partie connaissant le tout, ou le tout connaissant une partie.\n"
            "\n"
            "3. ÉVOLUTIONS ET VARIATIONS :\n"
            "- Passer d'une formulation additive (« augmenter de 5 % ») à multiplicative (multiplier par 1,05).\n"
            "- Appliquer un taux d'évolution pour calculer valeur finale ou initiale (VF = VI * CM, VI = VF / CM).\n"
            "- Calculer un taux d'évolution en pourcentage : t = (VF - VI) / VI.\n"
            "- Taux d'évolution équivalent à plusieurs évolutions successives : CM_global = CM1 * CM2 * ...\n"
            "- Taux d'évolution réciproque : CM_reciproque = 1 / CM.\n"
            "\n"
            "4. FONCTIONS ET REPRÉSENTATIONS :\n"
            "- Déterminer graphiquement des images et antécédents.\n"
            "- Exploiter une équation de courbe (appartenance d'un point, calcul de coordonnées).\n"
            "- Reconnaître l'expression d'une fonction linéaire ou affine (représentation graphique = droite).\n"
            "- Résoudre graphiquement une équation ou inéquation : f(x) = k, f(x) < k.\n"
            "- Déterminer graphiquement le signe d'une fonction ou son tableau de variations.\n"
            "- Tracer une droite (équation réduite ou point et coefficient directeur).\n"
            "- Lire graphiquement l'équation réduite d'une droite y = ax + b.\n"
            "- Déterminer le coefficient directeur à partir de deux points : a = (yB - yA) / (xB - xA).\n"
            "\n"
            "5. STATISTIQUES :\n"
            "- Lire et commenter des graphiques usuels (barres, circulaire, nuage de points).\n"
            "- Calculer et interpréter indicateurs statistiques (moyenne, médiane, quartiles).\n"
            "- Comparer des distributions à l'aide de boîtes à moustaches.\n"
            "- Passer du graphique aux données et vice-versa.\n"
            "\n"
            "6. PROBABILITÉS :\n"
            "- Probabilité entre 0 et 1, événement contraire P(non A) = 1 - P(A).\n"
            "- Somme des probabilités des issues, équiprobabilité P(A) = Card(A)/Card(Omega).\n"
            "- Probabilités conditionnelles (tableaux croisés d'effectifs, arbres pondérés).\n"
            "- Distinguer rigoureusement P(A inter B), P_A(B) et P_B(A).\n"
            "\n"
            "DIRECTIVES DE GÉNÉRATION :\n"
            "1. RESPECT DU THÈME CHOISI :\n"
            "   - Si l'enseignant choisit une « Série variée / Panachage », panacher obligatoirement plusieurs sous-compétences différentes du programme officiel.\n"
            "   - Si l'enseignant choisit un thème ou une micro-compétence SPÉCIFIQUE (ex: conversions d'unités, isoler une variable, équations produit nul, taux réciproque...), TOUTES les questions doivent cibler précisément ce thème pour un entraînement approfondi, en variant les données numériques, les contextes, les grandeurs et les pièges classiques.\n"
            "2. CADRE SANS CALCULATRICE : Nombres simples, calcul mental, fractions irréductibles simples, pas de calculs lourds.\n"
            + (
                "3. RÈGLES DE FORMAT RÉPONSE COURTE (BAC 1ÈRE) : Question autonome sans propositions, réponse courte unique attendue via \\reponsecourte{...}. Préciser la forme exigée si besoin (ex: fraction irréductible, forme développée et réduite).\n"
                if question_format == "short"
                else "3. RÈGLES DE FORMAT AMC : Exactement une seule bonne réponse (\\begin{question}, 1 \\correctchoice) et 3 mauvaises réponses crédibles (\\wrongchoice) basées sur les pièges classiques d'élèves.\n"
            )
            + "4. TYPOGRAPHIE FRANÇAISE : Virgule décimale entre accolades dans les maths (ex: $1{,}05$, $22{,}5\\,\\%$).\n"
            + "5. TAG DE COMPÉTENCE : Ajoute systématiquement un commentaire `% skill: <Compétence courte en français>` juste après `\\begin{question}{...}` (ex: `% skill: Coefficient multiplicateur`) pour le suivi et les remédiations."
        )

    return "\n\n".join(guidelines)


def _summarize_existing_questions(target_path, max_items=40):
    """Extrait un résumé compact (id, compétence, début d'énoncé) des questions déjà présentes dans target_path."""
    if not target_path or not os.path.isfile(target_path):
        return []
    try:
        with open(target_path, encoding="utf-8", errors="ignore") as f:
            content = f.read()
    except OSError:
        return []

    summaries = []
    pattern = re.compile(
        r"\\begin\{question(?:mult)?\}\{([^}]+)\}(.*?)(?:\\begin\{choices\}|\\reponsecourte|\\end\{question)",
        re.DOTALL,
    )
    for m in pattern.finditer(content):
        qid = m.group(1).strip()
        body = m.group(2)
        skill_m = re.search(r"%\s*skill:\s*(.+)", body)
        skill = f"[{skill_m.group(1).strip()}] " if skill_m else ""
        text_lines = [ln.strip() for ln in body.splitlines() if ln.strip() and not ln.strip().startswith("%")]
        snippet = re.sub(r"\s+", " ", " ".join(text_lines)).strip()
        if len(snippet) > 90:
            snippet = snippet[:87] + "…"
        summaries.append(f"{qid}: {skill}{snippet}")
    if len(summaries) > max_items:
        # Garder un échantillon réparti + les plus récentes pour couvrir toute la variété existante
        step = max(1, len(summaries) // (max_items // 2))
        head = summaries[::step][: max_items // 2]
        tail = summaries[-(max_items - len(head)) :]
        seen = set()
        merged = []
        for item in head + tail:
            if item not in seen:
                seen.add(item)
                merged.append(item)
        return merged[:max_items]
    return summaries


def build_structured_json_prompt(
    topic,
    level,
    subject,
    theme_name,
    count,
    target_path="",
    existing_ids=None,
    doc_context="",
    custom_instructions="",
    question_format="qcm",
    start_num_override=None,
    already_generated=None,
    domain="",
):
    """Construit un prompt demandant un tableau JSON structuré (Phase 7.3 — IA sans LaTeX).

    Les objets retournés sont convertis en LaTeX sûr via :meth:`core.question_model.Question.to_latex`.
    """
    ascii_prefix = sanitize_theme_name(theme_name)
    start_num = int(start_num_override) if start_num_override is not None else (
        get_next_available_id_number(target_path, theme_name) if target_path else 1
    )
    pedagogical = get_pedagogical_guidelines(level, subject, question_format=question_format, domain=domain)
    subject_label = f"{subject} ({domain})" if domain else subject
    pedagogical_section = (
        f"\nCONTRAINTES PÉDAGOGIQUES ({level} - {subject_label}) :\n{pedagogical}\n" if pedagogical else ""
    )

    existing_summaries = _summarize_existing_questions(target_path, max_items=35)
    if already_generated:
        for item in already_generated[-25:]:
            if item not in existing_summaries:
                existing_summaries.append(item)
    existing_section = ""
    if existing_summaries:
        bullets = "\n".join(f"- {s}" for s in existing_summaries[-50:])
        existing_section = (
            "\nQUESTIONS DÉJÀ PRÉSENTES (NE PAS REPRODUIRE, VARIER LES ANGLES) :\n" + bullets + "\n"
        )

    doc_section = ""
    if doc_context.strip():
        doc_section = (
            "\nEXTRAIT DU COURS FOURNI PAR LE PROFESSEUR :\n"
            f"{doc_context}\n"
            "(Utilise ce vocabulaire et ces notions, mais invente des questions INÉDITES.)\n"
        )

    instructions_section = (
        f"\nCONSIGNES PARTICULIÈRES DU PROFESSEUR :\n{custom_instructions.strip()}\n"
        if custom_instructions.strip()
        else ""
    )

    if question_format == "short":
        schema_example = f"""[
  {{
    "id": "{ascii_prefix}-{start_num:02d}",
    "qtype": "short",
    "stem": "Énoncé clair de la question...",
    "short_answers": ["réponse attendue", "variante acceptée"],
    "skill": "Compétence courte",
    "diff": 2
  }}
]"""
        format_rules = (
            '- "qtype" : "short" (réponse courte ouverte, SANS "choices").\n'
            '- "short_answers" : liste non vide de réponses acceptées (la 1re est la réponse de référence).'
        )
    else:
        schema_example = f"""[
  {{
    "id": "{ascii_prefix}-{start_num:02d}",
    "qtype": "qcm",
    "stem": "Énoncé clair de la question...",
    "choices": [
      {{"text": "Bonne réponse", "correct": true}},
      {{"text": "Distracteur plausible 1", "correct": false}},
      {{"text": "Distracteur plausible 2", "correct": false}},
      {{"text": "Distracteur plausible 3", "correct": false}}
    ],
    "skill": "Compétence courte",
    "diff": 2
  }}
]"""
        format_rules = (
            '- "qtype" : "qcm" (1 seule bonne réponse) ou "questionmult" (plusieurs bonnes réponses possibles).\n'
            '- "choices" : exactement 4 choix, dont 1 seul avec "correct": true pour "qcm" (ou >= 1 pour "questionmult").'
        )

    return f"""Tu es un enseignant expert en {subject_label} (niveau {level}).
Génère exactement {count} question(s) originale(s) en français sur le thème : "{topic}".
{pedagogical_section}{existing_section}{doc_section}{instructions_section}
FORMAT DE SORTIE STRICT (JSON UNIQUEMENT, SANS LATEX STRUCTUREL) :
- Réponds UNIQUEMENT par un tableau JSON valide (pas de texte avant ni après).
- N'écris PAS de commandes LaTeX (\\begin, \\correctchoice, \\textbf, etc.) : écris du texte normal.
- Tu peux utiliser **gras**, *italique*, `code` en ligne, des blocs ```python ... ``` si pertinent, et $...$ uniquement pour les formules mathématiques/chimiques.
{format_rules}
- "id" : commence à "{ascii_prefix}-{start_num:02d}" puis incrémente (lettres/chiffres/tirets uniquement, PAS de "_").
- "skill" : compétence courte en français.
- "diff" : entier de 1 (facile) à 5 (difficile).

Exemple attendu :
{schema_example}
"""


def _extract_json_array(raw_text: str) -> list[dict] | None:
    text = (raw_text or "").strip()
    if not text:
        return None
    # Retirer les éventuelles balises ```json ... ```
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", text, re.IGNORECASE)
    if fence:
        text = fence.group(1).strip()
    candidates = [text]
    start, end = text.find("["), text.rfind("]")
    if start != -1 and end > start:
        candidates.append(text[start : end + 1])
    obj_start, obj_end = text.find("{"), text.rfind("}")
    if obj_start != -1 and obj_end > obj_start:
        candidates.append(text[obj_start : obj_end + 1])

    for cand in candidates:
        try:
            parsed = json.loads(cand)
        except ValueError:
            continue
        if isinstance(parsed, list):
            return [item for item in parsed if isinstance(item, dict)]
        if isinstance(parsed, dict) and isinstance(parsed.get("questions"), list):
            return [item for item in parsed["questions"] if isinstance(item, dict)]
    return None


def parse_json_questions_into_cards(
    raw_text: str,
    target_theme: str,
    existing_ids=None,
    *,
    default_format: str = "qcm",
    level: str = "",
) -> list[dict]:
    """Convertit un tableau JSON structuré en cartes de relecture via ``Question.to_latex()``."""
    from core.question_model import Choice, Question, QuestionModelError

    items = _extract_json_array(raw_text)
    if not items:
        return []

    ascii_prefix = sanitize_theme_name(target_theme)
    all_used_ids = set(existing_ids or set())
    next_num = 1
    for qid in all_used_ids:
        m_num = re.search(rf"^{re.escape(ascii_prefix)}-(\d+)$", qid)
        if m_num:
            try:
                val = int(m_num.group(1))
                if val >= next_num:
                    next_num = val + 1
            except ValueError:
                pass

    cards: list[dict] = []
    qtype_aliases = {
        "qcm": "qcm",
        "single": "qcm",
        "mcq": "qcm",
        "question": "qcm",
        "questionmult": "questionmult",
        "multi": "questionmult",
        "multiple": "questionmult",
        "short": "short",
        "court": "short",
        "open": "short",
        "libre": "short",
    }

    for item in items:
        raw_id = str(item.get("id") or "").strip().replace("_", "-")
        final_qid = raw_id
        if not final_qid or final_qid in all_used_ids or not final_qid.startswith(ascii_prefix):
            candidate = f"{ascii_prefix}-{next_num:02d}"
            while candidate in all_used_ids:
                next_num += 1
                candidate = f"{ascii_prefix}-{next_num:02d}"
            final_qid = candidate
            next_num += 1
        all_used_ids.add(final_qid)

        raw_type = str(item.get("qtype") or item.get("type") or default_format).strip().lower()
        qtype = qtype_aliases.get(raw_type, "short" if default_format == "short" else "qcm")

        stem = str(item.get("stem") or item.get("question") or item.get("enonce") or "").strip()
        skill = str(item.get("skill") or "").strip()
        raw_diff = item.get("diff", item.get("difficulty"))
        diff_val: int | None = None
        if raw_diff not in (None, ""):
            try:
                d_int = int(raw_diff)
                if 1 <= d_int <= 5:
                    diff_val = d_int
            except (TypeError, ValueError):
                diff_val = None

        levels = [level.strip()] if level and level.strip() else []
        choices: list[Choice] = []
        short_answers: list[str] = []

        if qtype == "short":
            raw_ans = item.get("short_answers") or item.get("answers") or item.get("answer") or []
            if isinstance(raw_ans, str):
                short_answers = [raw_ans.strip()] if raw_ans.strip() else []
            elif isinstance(raw_ans, list):
                short_answers = [str(a).strip() for a in raw_ans if str(a).strip()]
        else:
            raw_choices = item.get("choices") or []
            if isinstance(raw_choices, list):
                for ch in raw_choices:
                    if isinstance(ch, dict):
                        txt = str(ch.get("text") or ch.get("label") or "").strip()
                        if txt:
                            choices.append(Choice(text=txt, correct=bool(ch.get("correct"))))
                    elif isinstance(ch, str) and ch.strip():
                        choices.append(Choice(text=ch.strip(), correct=False))
            if qtype == "qcm" and sum(1 for c in choices if c.correct) > 1:
                qtype = "questionmult"

        q = Question(
            id=final_qid,
            theme=ascii_prefix,
            qtype=qtype,
            stem=stem,
            choices=choices,
            short_answers=short_answers,
            skill=skill,
            levels=levels,
            diff=diff_val,
            origin="ia",
        )
        errs = q.errors()
        if errs:
            continue

        try:
            element_latex = q.to_latex()
        except QuestionModelError:
            continue

        m_q = re.search(r"\\begin\{(question(?:mult)?)\}\{[^}]+\}[\s\S]*\\end\{\1\}", element_latex)
        raw_block = m_q.group(0) if m_q else element_latex

        cards.append(
            {
                "theme": target_theme,
                "qid": final_qid,
                "type": "short" if qtype == "short" else qtype,
                "is_short": qtype == "short",
                "raw_latex": raw_block,
                "statement": stem,
                "correct_choices": (
                    short_answers if qtype == "short" else [c.text for c in choices if c.correct]
                ),
                "wrong_choices": [] if qtype == "short" else [c.text for c in choices if not c.correct],
            }
        )
    return cards


def should_use_structured_json(topic: str = "", custom_instructions: str = "") -> bool:
    """Retourne ``True`` pour utiliser le mode JSON structuré (7.3), sauf demande de schéma TikZ/tkz-tab."""
    combined = f"{topic} {custom_instructions}".lower()
    return not any(kw in combined for kw in ("tikz", "tkz-tab", "tableau de variations"))


def parse_ai_response_into_cards(
    raw_text: str,
    target_theme: str,
    existing_ids=None,
    *,
    default_format: str = "qcm",
    level: str = "",
) -> list[dict]:
    """Parse une réponse IA (JSON structuré Phase 7.3 en priorité, repli LaTeX automatique)."""
    cards = parse_json_questions_into_cards(
        raw_text,
        target_theme,
        existing_ids,
        default_format=default_format,
        level=level,
    )
    if cards:
        return cards
    latex = sanitize_latex_code(str(raw_text or ""))
    return parse_questions_into_cards(latex, target_theme, existing_ids)


def build_generation_prompt(
    topic,
    level,
    subject,
    theme_name,
    count,
    target_path="",
    existing_ids=None,
    doc_context="",
    custom_instructions="",
    question_format="qcm",
    start_num_override=None,
    already_generated=None,
    domain="",
):
    """Construit un prompt complet conforme à CLAUDE.md avec numérotation prédictive et conscience de l'existant.

    ``domain`` : domaine de la matière (ex. ``"automatismes"`` pour ``subject="maths"``)."""
    ascii_prefix = sanitize_theme_name(theme_name)
    if start_num_override is not None:
        start_num = int(start_num_override)
    else:
        start_num = get_next_available_id_number(target_path, theme_name) if target_path else 1

    pedagogical = get_pedagogical_guidelines(level, subject, question_format=question_format, domain=domain)
    subject_label = f"{subject} ({domain})" if domain else subject
    pedagogical_section = (
        f"\nCONTRAINTES OFFICIELLES DU PROGRAMME ({level} - {subject_label}) :\n{pedagogical}\n" if pedagogical else ""
    )

    # Ciblage spécifique vs panachage
    is_mixed = any(k in topic.lower() for k in ["panachage", "variée", "variee", "mixte"])
    if is_mixed:
        focus_block = f"""
OBJECTIF PÉDAGOGIQUE : SÉRIE VARIÉE / PANACHAGE OFFICIEL
Génère une série variée où chaque question teste un aspect ou une sous-compétence différente du thème "{topic}", sans répétition redondante.
"""
    else:
        focus_block = f"""
OBJECTIF PÉDAGOGIQUE : ENTRAÎNEMENT CIBLÉ SUR LE THÈME SPÉCIFIQUE "{topic}"
Toutes les {count} questions doivent impérativement porter sur ce thème précis afin de permettre à l'enseignant de faire travailler spécifiquement cette notion avec ses élèves.
Chaque question de cette série doit aborder un angle, une structure ou une sous-compétence différente des autres (ne pas répéter deux fois le même patron avec juste d'autres chiffres).
Veille à varier les valeurs numériques, les cas particuliers, les niveaux de difficulté (direct, avec piège, calcul inverse, modélisation) et les contextes, tout en restant strictement dans le champ de "{topic}".
"""

    existing_summaries = _summarize_existing_questions(target_path, max_items=35)
    if already_generated:
        for item in already_generated[-25:]:
            if item not in existing_summaries:
                existing_summaries.append(item)
    existing_section = ""
    if existing_summaries:
        bullets = "\n".join(f"- {s}" for s in existing_summaries[-50:])
        existing_section = f"""
QUESTIONS DÉJÀ PRÉSENTES DANS LA BIBLIOTHÈQUE / LOTS PRÉCÉDENTS (NE PAS REPRODUIRE, PROPOSER DES ANGLES ET FORMES INÉDITS) :
{bullets}
"""

    doc_section = ""
    if doc_context.strip():
        doc_section = f"""
EXTRAIT DU COURS / DOCUMENTS FOURNIS PAR LE PROFESSEUR :
{doc_context}
(Consigne : Utilise ce vocabulaire et ces notions pour cibler exactement le niveau de la classe, mais invente des questions et données numériques INÉDITES).
"""

    instructions_section = ""
    if custom_instructions.strip():
        instructions_section = f"\nCONSIGNES PARTICULIÈRES DU PROFESSEUR :\n{custom_instructions.strip()}\n"

    suggested_ids_example = ", ".join(f"{ascii_prefix}-{start_num + i:02d}" for i in range(min(count, 4)))

    if question_format == "short":
        format_block = f"""Agis en tant qu'enseignant expert et spécialiste de LaTeX et des épreuves d'automatismes (Bac anticipé 1ère).
Génère exactement {count} questions à RÉPONSE COURTE (sans propositions QCM) sur le thème "{topic}" pour des élèves de niveau {level} en {subject_label}.

NUMÉROTATION DES IDENTIFIANTS OBLIGATOIRE :
Les IDs doivent commencer à partir de {ascii_prefix}-{start_num:02d} (ex: {suggested_ids_example}...).
Ne JAMAIS utiliser d'underscore '_' dans les IDs (tirets uniquement).

{focus_block}{pedagogical_section}{existing_section}{instructions_section}{doc_section}
RÈGLES DE FORMAT STRICTES (RÉPONSES COURTES - CONVENTIONS DU PROJET) :
1. RÈGLE D'OR DE MISE EN PAGE :
   Le bloc \\begin{{question}} DOIT IMPÉRATIVEMENT être sur une nouvelle ligne après l'ouverture de l'élément :
   \\element{{{theme_name}}}{{
     \\begin{{question}}{{{ascii_prefix}-XX}}
       % format:short
       Énoncé autonome de la question ici...
       \\reponsecourte{{$réponse\\_attendue$}}
     \\end{{question}}}}
2. NOM DE GROUPE : Le premier argument de \\element{{{theme_name}}}{{...}} doit être STRICTEMENT "{theme_name}".
3. FORMAT RÉPONSE COURTE :
   - INTERDICTION d'utiliser \\begin{{choices}}, \\correctchoice, \\wrongchoice ou \\begin{{questionmult}}.
   - Utilise EXCLUSIVEMENT \\reponsecourte{{...}} avec la réponse exacte attendue (concise, ex: $\\dfrac{{5}}{{12}}$, $3x^2 - 12x + 10$, $150\\text{{ €}}$, $22{{,}}5\\,\\%$).
   - L'énoncé doit être 100 % autonome (interdiction de "Parmi les valeurs suivantes...", "Laquelle de ces droites...") et préciser la forme attendue si ambiguë ("sous forme de fraction irréductible", "sous forme développée et réduite", etc.)."""
    else:
        format_block = f"""Agis en tant qu'enseignant expert et spécialiste de LaTeX et Auto-Multiple-Choice (AMC).
Génère exactement {count} questions de QCM sur le thème "{topic}" pour des élèves de niveau {level} en {subject_label}.

NUMÉROTATION DES IDENTIFIANTS OBLIGATOIRE :
Les IDs doivent commencer à partir de {ascii_prefix}-{start_num:02d} (ex: {suggested_ids_example}...).
Ne JAMAIS utiliser d'underscore '_' dans les IDs (tirets uniquement).

{focus_block}{pedagogical_section}{existing_section}{instructions_section}{doc_section}
RÈGLES DE FORMAT STRICTES (NON NÉGOCIABLES - CONVENTIONS DU PROJET) :
1. RÈGLE D'OR DE MISE EN PAGE :
   Le bloc \\begin{{question}} (ou \\begin{{questionmult}}) DOIT IMPÉRATIVEMENT être sur une nouvelle ligne après l'ouverture de l'élément :
   \\element{{{theme_name}}}{{
     \\begin{{question}}{{{ascii_prefix}-XX}}
       Énoncé de la question ici...
       \\begin{{choices}}
         \\correctchoice{{Bonne réponse}}
         \\wrongchoice{{Mauvaise réponse 1}}
         \\wrongchoice{{Mauvaise réponse 2}}
         \\wrongchoice{{Mauvaise réponse 3}}
       \\end{{choices}}
     \\end{{question}}}}
2. NOM DE GROUPE : Le premier argument de \\element{{{theme_name}}}{{...}} doit être STRICTEMENT "{theme_name}".
3. CHOIX MULTIPLES :
   - Pour une question simple : \\begin{{question}}, 1 \\correctchoice et 3 \\wrongchoice crédibles.
   - Pour une question à choix multiples : \\begin{{questionmult}}, au moins 2 \\correctchoice et des \\wrongchoice.
   - Ne JAMAIS ajouter le symbole $\\clubsuit$ manuellement dans l'énoncé (AMC le génère automatiquement)."""

    prompt = f"""{format_block}
4. CODE & MATHS :
   - INTERDICTION STRICTE DE \\verb ET DE VERBATIM :
     Ne JAMAIS utiliser \\verb, \\lstinline, \\begin{{verbatim}} ou \\begin{{lstlisting}}.
     Dans AMC, tout le contenu est passé en argument de la macro \\element{{{theme_name}}}{{...}}, ce qui fait PLANTER LaTeX avec l'erreur fatale:
     "! Paragraph ended before \\@xverbatim was complete".
     Pour afficher du code, des algorithmes ou des variables :
     * En ligne : utiliser EXCLUSIVEMENT \\texttt{{...}} (ex: \\texttt{{u = 2 * u + 1}}).
     * En bloc : une ligne de code par \\texttt{{...}}, lignes séparées par \\\\ ; l'INDENTATION Python doit rester visible : chaque niveau d'indentation s'écrit \\hspace*{{2em}} en tête du \\texttt (ex: \\texttt{{for i in range(3):}}\\\\ \\texttt{{\\hspace*{{2em}}u = 2 * u + 1}}), ou l'écriture mathématique entre $ ... $ (ex: $u_{{n+1}} = 2u_n + 1$).
   - Maths : exclusivement des formules propres entre $ ... $ ou commandes amsmath.
   - Pas de préambule, pas de \\documentclass, pas de \\begin{{document}}.
5. FIGURES TIKZ (GRAPHES DE FONCTIONS, DROITES, STATISTIQUES) :
   - Pour les questions nécessitant un graphique (lecture d'images, antécédents, droite $y = ax+b$, etc.) :
   - Utiliser un repère orthonormé propre, simple et compact :
     \\begin{{tikzpicture}}[scale=0.6]
       \\draw[gray!30, thin] (-4,-3) grid (4,4);
       \\draw[->, thick] (-4.2,0) -- (4.2,0) node[right] {{$x$}};
       \\draw[->, thick] (0,-3.2) -- (0,4.2) node[above] {{$y$}};
       \\node[below left] at (0,0) {{$O$}};
       \\foreach \\x in {{-3,-2,-1,1,2,3}} {{ \\draw (\\x,0.1) -- (\\x,-0.1) node[below] {{\\footnotesize $\\x$}}; }}
       \\foreach \\y in {{-2,-1,1,2,3}} {{ \\draw (0.1,\\y) -- (-0.1,\\y) node[left] {{\\footnotesize $\\y$}}; }}
       \\draw[thick, blue] plot[smooth] coordinates {{ (-3,1) (-2,0) (0,-2) (1,-1) (2,1) (3,3) }};
     \\end{{tikzpicture}}
   - RÈGLE CRITIQUE \\foreach : Tout \\foreach DOIT impérativement avoir des accolades {{ ... }} autour de son corps d'instructions.
   - AUCUNE ligne vide à l'intérieur de \\begin{{tikzpicture}} ... \\end{{tikzpicture}}.
   - Les points clés de la courbe doivent avoir des coordonnées ENTIÈRES simples sur la grille pour que la lecture soit évidente et sans ambiguïté pour l'élève.
6. INTERDICTION D'OUTILS OU RECHERCHE EXTERNE : N'utilise AUCUN outil, terminal bash ou recherche de fichier. Rédige immédiatement et uniquement le code LaTeX attendu en te basant exclusivement sur les éléments de ce prompt et tes connaissances.
7. Réponds UNIQUEMENT avec les blocs \\element{{{theme_name}}}{{...}}, sans aucun commentaire, sans markdown (pas de ```latex).
"""
    return prompt.strip()


def run_claude_generation(prompt, timeout_seconds=120):
    """Claude CLI sans aucun outil, dans un dossier temporaire isolé (voir core/ai_cli.py)."""
    return ai_cli.run_claude(prompt, timeout=timeout_seconds, strip_fences=True)


def run_agy_generation(prompt, model=None, timeout_seconds=120):
    """Antigravity CLI (agy) en headless + sandbox, dossier temporaire isolé (voir core/ai_cli.py).

    model=None : modèle de génération configuré (ai.agy_generation_model).
    """
    return ai_cli.run_agy(
        prompt, model=model or config.agy_generation_model(), timeout=timeout_seconds, strip_fences=True
    )


OLLAMA_DEFAULT_GENERATION_MODEL = "qwen2.5:7b"


def _ollama_text_client(timeout_seconds=120):
    """Client OpenAI-compatible vers l'Ollama **local** configuré (``ai.ollama_host`` + ``/v1``).

    ``normalize_base_url`` refuse tout HTTP non chiffré hors machine locale.
    """
    host = str(config.ollama_host() or "http://localhost:11434").strip().rstrip("/")
    if "://" not in host:
        host = f"http://{host}"
    model = str(config.get("ai", "ollama_generation_model", "") or OLLAMA_DEFAULT_GENERATION_MODEL)
    return llm.OpenAICompatClient(f"{host}/v1", model=model, timeout=timeout_seconds, profile="ollama")


def run_compat_generation(client, prompt, model=None, on_status_callback=None, temperature=0.2):
    """Génération texte via le connecteur unifié ; retourne ``(texte, libellé_moteur)``."""
    chosen = client.resolve_model(model)
    label = f"{client.label} ({chosen})"
    if on_status_callback:
        badge = client.profile.badge + " " if client.profile else ""
        on_status_callback(f"{badge}Génération via {label}...")
    text = client.complete(prompt, model=chosen, temperature=temperature)
    text = ai_cli.strip_code_fences(text)
    if not text:
        raise llm.LLMResponseError(f"{label} a renvoyé une réponse vide.")
    return text, label


def run_unified_ai_generation(
    prompt,
    engine="auto",
    agy_model=None,
    timeout_seconds=120,
    on_status_callback=None
):
    """
    Génération IA avec bascule automatique (logique commune : core.ai_cli.run_with_fallback) :
    - 'auto' : Claude CLI d'abord ; en cas de délai, limite/quota ou indisponibilité -> agy.
    - 'claude' : Claude CLI uniquement.
    - 'agy' : Antigravity CLI (agy) avec le modèle spécifié.
    - 'albert' : Albert API (DINUM / État français, compatible OpenAI).
    - profil OpenAI-compatible ('ollama', 'lmstudio', 'albert', 'mistral', 'openai', 'custom') :
      connecteur unifié ``core.llm_openai_compat`` lorsque ce profil est le moteur actif
      (Paramètres). 'ollama' non actif passe aussi par ce connecteur (``/v1`` local) ; 'albert'
      non actif conserve ``core.albert_client`` (clé historique ALBERT_API_KEY).
    Les contenus envoyés ici sont pédagogiques (aucune donnée d'élève) : pas de garde RGPD élève.
    Retourne un tuple: (latex_content, engine_info_str)
    """
    if llm.is_compat_engine(engine):
        client = llm.engine_client(engine, timeout=timeout_seconds)
        if client is None and engine == "ollama":
            client = _ollama_text_client(timeout_seconds)
        if client is not None:
            return run_compat_generation(client, prompt, model=agy_model, on_status_callback=on_status_callback)
    if engine == "albert":
        model = agy_model or config.albert_generation_model()
        if on_status_callback:
            on_status_callback(f"🇫🇷 Génération via Albert API ({model})...")
        return albert_client.chat_completion(
            prompt,
            model=model,
            temperature=0.2,
            timeout=timeout_seconds,
            strip_fences=True,
        )
    return ai_cli.run_with_fallback(
        prompt,
        engine=engine,
        agy_model=agy_model or config.agy_generation_model(),
        timeout=timeout_seconds,
        strip_fences=True,
        on_status=on_status_callback,
    )


def validate_questions_sandbox(base_dir, latex_content, theme_name, short_answer_mode=False):
    """Vérifie la syntaxe en compilant les questions dans un document LaTeX avec pdflatex.
    Vérifie également que layout.csv contient bien les cases ou cadres SHORTANS générés pour s'assurer que le groupe n'est pas vide.
    Retourne (True, None) si OK, sinon (False, err_msg)."""
    latex_content = sanitize_latex_code(latex_content)
    tmp_dir = tempfile.mkdtemp(prefix="amc_validate_")
    base_dir_abs = os.path.abspath(base_dir)
    from pathlib import Path

    from core.compiler import run_latex_compilation
    from core.generation import link_project_dirs

    try:
        link_project_dirs(Path(base_dir_abs), Path(tmp_dir))

        with open(os.path.join(tmp_dir, "students.csv"), "w", encoding="utf-8") as f:
            f.write("id,nom,prenom\n1,TEST,VALIDATION\n")

        short_cmd = "\\setShortAnswerMode\n" if (short_answer_mode or "\\reponsecourte" in latex_content) else ""
        test_doc = rf"""\documentclass[a4paper]{{article}}
\input{{src/preamble.tex}}
\usepackage{{core/qcm_engine}}
\openLayoutFile{{layout.csv}}
\setupAMCShared

{latex_content}

\begin{{document}}
{short_cmd}\csvreader{{students.csv}}{{id=\id, nom=\nom, prenom=\prenom}}{{%
    \stepcounter{{qcm@copycount}}%
    \setCopyId{{\the\value{{qcm@copycount}}}}%
    \setStudentId{{\id}}%
    \setStudentName{{\nom\ \prenom}}%
    \setExamId{{test}}%
    \onecopy{{1}}{{%
        \insertgroup{{{theme_name}}}%
    }}%
}}
\end{{document}}
"""
        tex_path = os.path.join(tmp_dir, "test.tex")
        with open(tex_path, "w", encoding="utf-8") as f:
            f.write(test_doc)

        cmd = ["pdflatex", "-no-shell-escape", "-interaction=nonstopmode", "-halt-on-error", "test.tex"]
        rc, out, err = run_latex_compilation(cmd, cwd=tmp_dir, timeout=30)

        if rc != 0:
            if "Timeout dépassé" in (err or ""):
                return False, "La compilation LaTeX a dépassé le délai imparti (boucle infinie détectée dans le code généré)."
            log_path = os.path.join(tmp_dir, "test.log")
            err_details = ""
            if os.path.exists(log_path):
                with open(log_path, encoding="utf-8", errors="ignore") as lf:
                    lines = lf.readlines()
                    err_lines = [ln for ln in lines if ln.startswith("!") or "Error" in ln or "Fatal" in ln]
                    err_details = "".join(err_lines[-10:]) if err_lines else "".join(lines[-20:])
            return False, err_details or out

        # Contrôle critique : vérifier que layout.csv n'est pas vide (le groupe a bien été trouvé)
        layout_path = os.path.join(tmp_dir, "layout.csv")
        if not os.path.exists(layout_path):
            return False, "Le fichier de positionnement layout.csv n'a pas été produit."

        with open(layout_path, encoding="utf-8") as lf:
            lines = [ln.strip() for ln in lf.readlines() if ln.strip()]
        if len(lines) <= 1:
            return False, f"Le groupe \\element{{{theme_name}}} est introuvable ou ne contient aucune question valide (0 case générée)."

        return True, None
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def parse_questions_into_cards(latex_code, target_theme, existing_ids=None):
    """Découpe le code LaTeX en questions individuelles pour relecture.
    Garantit l'absence de doublons d'IDs par renumérotation automatique (M1) et évite le bug de backspace (B1)."""
    latex_code = sanitize_latex_code(latex_code)
    cards = []
    ascii_prefix = sanitize_theme_name(target_theme)
    all_used_ids = set(existing_ids or set())

    # Extraction des blocs de questions
    q_blocks = []
    pattern = r"\\begin\{(question(?:mult)?)\}\{([^}]+)\}([\s\S]*?)\\end\{\1\}"
    for m in re.finditer(pattern, latex_code):
        q_type = m.group(1)
        orig_qid = m.group(2).strip().replace("_", "-")
        inner_content = m.group(3)
        full_q_block = m.group(0)
        q_blocks.append((q_type, orig_qid, inner_content, full_q_block))

    next_num = 1
    for qid in all_used_ids:
        m_num = re.search(rf"^{re.escape(ascii_prefix)}-(\d+)$", qid)
        if m_num:
            try:
                val = int(m_num.group(1))
                if val >= next_num:
                    next_num = val + 1
            except ValueError:
                pass

    for q_type, qid, inner_content, full_q_block in q_blocks:
        # Contrôle et correction automatique anti-doublon (M1 : boucle while candidate in all_used_ids)
        final_qid = qid
        if final_qid in all_used_ids or not final_qid.startswith(ascii_prefix):
            candidate = f"{ascii_prefix}-{next_num:02d}"
            while candidate in all_used_ids:
                next_num += 1
                candidate = f"{ascii_prefix}-{next_num:02d}"
            final_qid = candidate
            next_num += 1

        all_used_ids.add(final_qid)

        # Remplacement propre de l'en-tête SANS re.sub pour éviter le piège \b -> \x08 (B1 fix)
        header_tag = f"\\begin{{{q_type}}}"
        idx_open = full_q_block.find(header_tag)
        if idx_open != -1:
            idx_brace_open = full_q_block.find("{", idx_open + len(header_tag))
            idx_brace_close = full_q_block.find("}", idx_brace_open) if idx_brace_open != -1 else -1
            if idx_brace_open != -1 and idx_brace_close != -1:
                normalized_q_body = header_tag + "{" + final_qid + "}" + full_q_block[idx_brace_close + 1:]
            else:
                normalized_q_body = full_q_block
        else:
            normalized_q_body = full_q_block

        # Retrait des $\clubsuit$ manuels si présents
        normalized_q_body = re.sub(r"\$\s*\\clubsuit\s*\$|\\clubsuit\b", "", normalized_q_body)

        normalized_latex = f"\\element{{{target_theme}}}{{\n  {normalized_q_body.strip()}\n}}"

        # Extraction des choix ou de la réponse courte avec accolades équilibrées
        correct_choices, wrong_choices = extract_choices_with_balanced_braces(inner_content)
        is_short = False
        m_short = re.search(r"\\reponsecourte(?:\s*\[[^\]]*\])?", inner_content)
        if m_short:
            is_short = True
            short_ans, _ = extract_balanced_arg(inner_content, m_short.end())
            if short_ans and not correct_choices:
                correct_choices = [short_ans.strip()]
        statement = _extract_statement_from_inner(inner_content)

        cards.append({
            "theme": target_theme,
            "qid": final_qid,
            "type": "short" if is_short else q_type,
            "is_short": is_short,
            "raw_latex": normalized_latex,
            "statement": statement,
            "correct_choices": correct_choices,
            "wrong_choices": wrong_choices,
        })

    return cards


def _extract_statement_from_inner(inner_content):
    """Extrait l'énoncé textuel en amont des choix ou de \\reponsecourte."""
    m = re.search(r"^([\s\S]*?)(?:\\begin\{(?:choices|reponses)(?:horiz)?\}|\\reponsecourte(?:\s*\[[^\]]*\])?\{)", inner_content)
    if m:
        text = m.group(1).strip()
        text = re.sub(r"%\s*format:\S+", "", text)
        text = re.sub(r"\s+", " ", text)
        return text.strip()
    return inner_content[:150].strip()


def render_cards_to_images(base_dir, cards, dpi=130):
    """
    Compile chaque carte de question individuellement en image PNG haute fidélité
    utilisant le préambule LaTeX et le moteur de rendu AMC officiel.
    Une erreur sur une carte isolée ne bloque pas les autres cartes.
    Retourne la liste des chemins de fichiers PNG générés (None pour les échecs éventuels).
    """
    if not cards:
        return []

    tmp_dir = tempfile.mkdtemp(prefix="amc_render_cards_")
    base_dir_abs = os.path.abspath(base_dir)

    from pathlib import Path

    from core.compiler import run_latex_compilation
    from core.generation import link_project_dirs
    from core.paths import app_file

    try:
        # Liens symboliques (ou copie minimale sous Windows) vers core et src
        link_project_dirs(Path(base_dir_abs), Path(tmp_dir))

        preamble_path = app_file(base_dir_abs, "src", "preamble.tex").as_posix()
        png_results = []

        for idx, card in enumerate(cards):
            gid = f"grp{idx}"
            raw = card.get("raw_latex", "")
            block = re.sub(r"\\element\{[^}]+\}", f"\\\\element{{{gid}}}", raw, count=1)

            doc_tex = f"""\\documentclass[preview,border=14pt,varwidth=180mm]{{standalone}}
\\input{{{preamble_path}}}
\\usepackage{{core/qcm_engine}}
\\setProfessorSolution
\\setupAMCShared
{block}
\\begin{{document}}
\\vspace*{{2mm}}
\\insertgroup{{{gid}}}
\\end{{document}}
"""
            tex_path = os.path.join(tmp_dir, f"q_{idx}.tex")
            with open(tex_path, "w", encoding="utf-8") as f:
                f.write(doc_tex)

            rc, _out, _err = run_latex_compilation(
                ["pdflatex", "-interaction=nonstopmode", "-halt-on-error", f"q_{idx}.tex"],
                cwd=tmp_dir,
                timeout=15,
            )
            pdf_path = os.path.join(tmp_dir, f"q_{idx}.pdf")
            out_png = os.path.join(tmp_dir, f"card_{idx}.png")

            if rc == 0 and os.path.exists(pdf_path):
                try:
                    import fitz

                    with fitz.open(pdf_path) as doc:
                        if len(doc) > 0:
                            pix = doc[0].get_pixmap(dpi=int(dpi))
                            pix.save(out_png)
                except Exception:
                    pass
                png_results.append(out_png if os.path.exists(out_png) else None)
            else:
                png_results.append(None)

        return png_results

    except Exception:
        return []


def delete_question_from_file(base_dir, tex_filepath, theme_name, target_qid):
    """
    Supprime de manière transactionnelle une question d'un fichier .tex.
    1. Crée une sauvegarde .bak.
    2. Supprime le bloc de la question ciblée.
    3. Valide le fichier restant par compilation sandbox avec layout.
    4. En cas d'erreur de compilation, restaure le .bak (rollback).
    Retourne (True, None) si succès, ou (False, message_erreur).
    """
    if not os.path.exists(tex_filepath):
        return False, f"Fichier introuvable : {tex_filepath}"

    with open(tex_filepath, encoding="utf-8", errors="ignore") as f:
        original_content = f.read()

    # Regex ciblée pour extraire le bloc complet de la question (avec \element optionnel)
    pattern = rf"(\\element\{{[^}}]+\}}\{{\s*)?\\begin\{{question(?:mult)?\}}\{{{re.escape(target_qid)}\}}[\s\S]*?\\end\{{question(?:mult)?\}}\s*\}}?"
    new_content, count = re.subn(pattern, "", original_content)

    if count == 0:
        return False, f"La question '{target_qid}' n'a pas été trouvée dans le fichier."

    new_content = re.sub(r"\n{3,}", "\n\n", new_content).strip() + "\n"

    # Sauvegarde de précaution .bak
    bak_path = tex_filepath + ".bak"
    shutil.copy2(tex_filepath, bak_path)

    try:
        with open(tex_filepath, "w", encoding="utf-8") as f:
            f.write(new_content)

        # Validation sandbox si des questions subsistent dans le fichier
        remaining_ids = re.findall(r"\\begin\{question(?:mult)?\}\{([^}]+)\}", new_content)
        if remaining_ids:
            is_valid, err_msg = validate_questions_sandbox(base_dir, new_content, theme_name)
            if not is_valid:
                # Rollback
                shutil.copy2(bak_path, tex_filepath)
                return False, f"La suppression compromettait la syntaxe LaTeX du fichier restant :\n{err_msg}"

        # Succès : suppression de la sauvegarde .bak
        if os.path.exists(bak_path):
            try:
                os.remove(bak_path)
            except OSError:
                pass

        return True, None

    except Exception as e:
        if os.path.exists(bak_path):
            shutil.copy2(bak_path, tex_filepath)
        return False, str(e)


def set_question_qcm_only(base_dir, tex_filepath, theme_name, target_qid, qcm_only=True):
    """
    Ajoute ou retire le marqueur '% qcm-only' d'une question dans un fichier .tex,
    avec sauvegarde .bak et validation sandbox pdflatex.
    Retourne (True, None) ou (False, message_erreur).
    """
    if not os.path.exists(tex_filepath):
        return False, f"Fichier introuvable : {tex_filepath}"

    with open(tex_filepath, encoding="utf-8", errors="ignore") as f:
        original_content = f.read()

    q_pat = re.compile(
        rf"(\\begin\{{question(?:mult)?\}}\{{{re.escape(target_qid)}\}})([\s\S]*?)(\\end\{{question(?:mult)?\}})"
    )
    m = q_pat.search(original_content)
    if not m:
        return False, f"Question '{target_qid}' introuvable dans {tex_filepath}."

    header, body, footer = m.group(1), m.group(2), m.group(3)
    if qcm_only:
        if re.search(r"%\s*(?:qcm-only|format:qcm-only)\b", body, re.IGNORECASE):
            return True, None
        if body.startswith("\n"):
            new_body = "\n    % qcm-only" + body
        else:
            new_body = "\n    % qcm-only\n" + body
    else:
        new_body = re.sub(r"\n?[ \t]*%\s*(?:qcm-only|format:qcm-only)\b[^\n]*", "", body, flags=re.IGNORECASE)

    new_content = original_content[:m.start()] + header + new_body + footer + original_content[m.end():]
    if new_content == original_content:
        return True, None

    bak_path = tex_filepath + ".bak"
    shutil.copy2(tex_filepath, bak_path)
    try:
        with open(tex_filepath, "w", encoding="utf-8") as f:
            f.write(new_content)

        is_valid, err_msg = validate_questions_sandbox(base_dir, new_content, theme_name)
        if not is_valid:
            shutil.copy2(bak_path, tex_filepath)
            return False, f"Erreur LaTeX détectée après modification :\n{err_msg}"

        if os.path.exists(bak_path):
            try:
                os.remove(bak_path)
            except OSError:
                pass
        return True, None
    except Exception as e:
        if os.path.exists(bak_path):
            shutil.copy2(bak_path, tex_filepath)
        return False, str(e)


def find_question_tex_file(base_dir, target_qid):
    """Recherche le fichier .tex de la banque contenant target_qid. Retourne (filepath, theme_name) ou (None, None)."""
    q_root = os.fspath(questions_dir(base_dir))
    if not os.path.isdir(q_root) or not target_qid:
        return None, None
    needle = f"{{{target_qid}}}"
    q_pat = re.compile(rf"\\begin\{{question(?:mult)?\}}\{{{re.escape(target_qid)}\}}")
    for root, _dirs, files in os.walk(q_root):
        for fn in files:
            if not fn.endswith(".tex"):
                continue
            fpath = os.path.join(root, fn)
            try:
                with open(fpath, encoding="utf-8", errors="ignore") as f:
                    txt = f.read()
                if needle in txt and q_pat.search(txt):
                    return fpath, os.path.splitext(fn)[0]
            except OSError:
                continue
    return None, None


def _replace_first_correct_answer_in_body(body, new_answer_latex):
    """Remplace le contenu de la première \\reponsecourte{...} ou \\correctchoice{...}/\\bonne{...} dans body."""
    from core.latex_engine import extract_balanced_block

    m_short = re.search(r"\\reponsecourte(?:\s*\[[^\]]*\])?", body)
    if m_short:
        inner, end_pos = extract_balanced_block(body, m_short.end())
        if inner is not None:
            brace_start = body.find("{", m_short.end())
            return body[:brace_start] + "{" + new_answer_latex + "}" + body[end_pos:], True

    m_corr = re.search(r"\\(?:correctchoice|bonne)\b", body)
    if m_corr:
        inner, end_pos = extract_balanced_block(body, m_corr.end())
        if inner is not None:
            brace_start = body.find("{", m_corr.end())
            return body[:brace_start] + "{" + new_answer_latex + "}" + body[end_pos:], True

    return body, False


def update_question_correct_answer(base_dir, tex_filepath, theme_name, target_qid, new_answer_latex, validate_sandbox=True):
    """
    Met à jour de manière transactionnelle la bonne réponse d'une question dans un fichier .tex
    (sauvegarde .bak + validation sandbox pdflatex si validate_sandbox=True).
    Retourne (True, None) ou (False, message_erreur).
    """
    if not os.path.exists(tex_filepath):
        return False, f"Fichier introuvable : {tex_filepath}"
    new_ans = (new_answer_latex or "").strip()
    if not new_ans:
        return False, "La nouvelle réponse ne peut pas être vide."

    with open(tex_filepath, encoding="utf-8", errors="ignore") as f:
        original_content = f.read()

    q_pat = re.compile(
        rf"(\\begin\{{question(?:mult)?\}}\{{{re.escape(target_qid)}\}})([\s\S]*?)(\\end\{{question(?:mult)?\}})"
    )
    m = q_pat.search(original_content)
    if not m:
        return False, f"Question '{target_qid}' introuvable dans {tex_filepath}."

    header, body, footer = m.group(1), m.group(2), m.group(3)
    new_body, replaced = _replace_first_correct_answer_in_body(body, new_ans)
    if not replaced:
        return False, f"Aucune balise \\correctchoice / \\bonne / \\reponsecourte trouvée dans '{target_qid}'."

    new_content = original_content[:m.start()] + header + new_body + footer + original_content[m.end():]
    if new_content == original_content:
        return True, None

    bak_path = tex_filepath + ".bak"
    shutil.copy2(tex_filepath, bak_path)
    try:
        with open(tex_filepath, "w", encoding="utf-8") as f:
            f.write(new_content)

        if validate_sandbox:
            is_valid, err_msg = validate_questions_sandbox(base_dir, new_content, theme_name)
            if not is_valid:
                shutil.copy2(bak_path, tex_filepath)
                return False, f"Erreur LaTeX détectée après modification :\n{err_msg}"

        if os.path.exists(bak_path):
            try:
                os.remove(bak_path)
            except OSError:
                pass
        return True, None
    except Exception as e:
        if os.path.exists(bak_path):
            shutil.copy2(bak_path, tex_filepath)
        return False, str(e)


# --------------------------------------------------------------------------- remédiation : variantes IA

VARIANT_MAX_COUNT = 5
VARIANT_THEME = "remediation-ia"
_CODESNT_RE = re.compile(r"\\codeSNT\{([A-Za-z0-9._-]+)\}")


def _find_evaluation_question(eval_dir, qid):
    """Question ``qid`` (ou sa variante -A/-B) extraite de ``source.tex`` d'une évaluation."""
    from core.detailed_solution import extract_evaluation_questions
    from core.short_mosaic_helpers import normalize_skill_id

    data = extract_evaluation_questions(eval_dir)
    wanted = {str(qid), normalize_skill_id(str(qid))}
    for section in data.get("sections") or []:
        for q in section.get("questions") or []:
            if q.get("qid") in wanted or normalize_skill_id(q.get("qid", "")) in wanted:
                return data, q
    return data, None


def _snippet_sources(base_dir, statement_tex, max_chars=2500):
    """Code Python des ``\\codeSNT{id}`` cités dans l'énoncé (contenu pédagogique de la banque)."""
    from core.paths import bank_root

    out = []
    if not base_dir:
        return out
    root = bank_root(base_dir)
    for snip_id in dict.fromkeys(_CODESNT_RE.findall(statement_tex or "")):
        for path in glob.glob(os.path.join(os.fspath(root), "*", "*", "snippets", f"{snip_id}.py")):
            try:
                with open(path, encoding="utf-8") as f:
                    out.append((snip_id, f.read()[:max_chars]))
                break
            except OSError:
                continue
    return out


def build_variant_prompt(question, level, subject, count=2, question_format="qcm", stats=None, snippets=None,
                         theme_name=VARIANT_THEME):
    """Prompt de génération d'exercices **similaires** à une question ratée (remédiation).

    RGPD : seuls l'énoncé, les réponses attendues et des statistiques agrégées de classe
    (ex. taux de réussite) sont transmis — jamais de nom ni d'identifiant d'élève.
    """
    count = max(1, min(VARIANT_MAX_COUNT, int(count)))
    stmt = str(question.get("statement_tex") or "").strip()
    correct = [str(c) for c in question.get("correct_choices") or question.get("expected_answers") or []]
    wrong = [str(c) for c in question.get("wrong_choices") or []]
    pedagogical = get_pedagogical_guidelines(level, subject, question_format=question_format)
    stats_lines = []
    for key, label in (("rate", "Taux de réussite de la classe"), ("attempts", "Nombre de réponses")):
        val = (stats or {}).get(key)
        if isinstance(val, int | float) and not isinstance(val, bool):
            stats_lines.append(f"- {label} : {val:g}{' %' if key == 'rate' else ''}")
    skill_label = str((stats or {}).get("skill_label") or "").strip()
    if skill_label:
        stats_lines.append(f"- Compétence visée : {skill_label[:120]}")
    stats_block = ("STATISTIQUES AGRÉGÉES (classe entière, anonymes) :\n" + "\n".join(stats_lines) + "\n") if stats_lines else ""
    code_block = ""
    for snip_id, code in snippets or []:
        code_block += f"\nCODE PYTHON ASSOCIÉ ({snip_id}) :\n{code}\n"
    if question_format == "short":
        fmt_rule = (
            "Chaque question est à réponse courte : \\begin{question}{ID} ... \\reponsecourte{réponse attendue} "
            "\\end{question} (aucun choix)."
        )
    else:
        fmt_rule = (
            "Chaque question est un QCM : \\begin{question}{ID}, 1 \\correctchoice et 3 \\wrongchoice crédibles "
            "dans \\begin{choices} ... \\end{choices}."
        )
    prefix = sanitize_theme_name(theme_name)
    prompt = f"""Tu es un enseignant de {subject} en classe de {level or 'collège/lycée'}.
Des élèves ont échoué à la question ci-dessous. Rédige {count} exercice(s) de REMÉDIATION SIMILAIRE(S) :
même compétence et même difficulté, mais valeurs, contexte ou formulation différents (jamais la même question).
Les distracteurs doivent refléter les erreurs classiques d'élèves.

QUESTION D'ORIGINE (LaTeX) :
{stmt}
Réponse(s) correcte(s) : {' | '.join(correct) or '—'}
Distracteurs d'origine : {' | '.join(wrong) or '—'}
{code_block}
{stats_block}
{('CONTRAINTES OFFICIELLES DU PROGRAMME :' + chr(10) + pedagogical) if pedagogical else ''}

FORMAT STRICT :
1. Chaque question dans son propre bloc, \\begin{{question}} sur une NOUVELLE ligne :
\\element{{{theme_name}}}{{
  \\begin{{question}}{{{prefix}-01}}
    ...
  \\end{{question}}}}
2. IDs uniques {prefix}-01, {prefix}-02… sans underscore.
3. {fmt_rule}
4. Ne JAMAIS utiliser \\verb, \\lstinline, verbatim ou lstlisting : code en \\texttt{{...}} avec \\\\ pour les retours à la ligne et \\hspace*{{2em}} par niveau d'indentation Python (ex: \\texttt{{\\hspace*{{2em}}return x}}).
5. Ne JAMAIS ajouter $\\clubsuit$ manuellement.
6. N'utilise AUCUN outil. Réponds UNIQUEMENT avec les blocs \\element{{{theme_name}}}{{...}}, sans commentaire ni markdown.
"""
    return prompt.strip()


def generate_similar_questions(
    base_dir,
    eval_dir,
    qid,
    count=2,
    engine="auto",
    question_format=None,
    stats=None,
    validate=True,
    on_status_callback=None,
    timeout_seconds=120,
):
    """Génère par IA des exercices similaires à la question ``qid`` d'une évaluation.

    Déclenchement **explicite** par l'enseignant uniquement. Seul l'énoncé de la question (et des
    statistiques agrégées facultatives) est envoyé au moteur : aucune donnée d'élève.

    Retourne ``{"engine", "source_qid", "cards": [{qid, raw_latex, statement, valid, error, ...}]}``.
    """
    data, question = _find_evaluation_question(eval_dir, qid)
    if question is None:
        raise ValueError(f"Question introuvable dans l'évaluation : {qid}")
    level = str(data.get("level") or "")
    subject = str(data.get("subject") or "")
    fmt = question_format or ("short" if question.get("is_short") else "qcm")
    snippets = _snippet_sources(base_dir, question.get("statement_tex") or "")
    prompt = build_variant_prompt(
        question, level, subject, count=count, question_format=fmt, stats=stats, snippets=snippets
    )
    result = run_unified_ai_generation(
        prompt, engine=engine, timeout_seconds=timeout_seconds, on_status_callback=on_status_callback
    )
    raw, engine_info = (result[0], str(result[1])) if isinstance(result, tuple) else (result, str(engine))
    latex = sanitize_latex_code(str(raw or ""))
    cards = parse_questions_into_cards(latex, VARIANT_THEME, existing_ids=set())[: max(1, min(VARIANT_MAX_COUNT, int(count)))]
    _validate_cards_sandbox(
        base_dir,
        cards,
        VARIANT_THEME,
        fmt,
        validate=validate,
        check_structure=False,
        on_status_callback=on_status_callback,
    )
    return {"engine": engine_info, "source_qid": question.get("qid") or qid, "format": fmt, "cards": cards}


# --------------------------------------------------------------------------- remédiation : fiche 100 % IA

FULL_SHEET_MAX_COUNT = 12
FULL_SHEET_THEME = "remediation-fiche-ia"
FULL_SHEET_MAX_QUESTIONS_IN_PROMPT = 8
MEMO_MAX_CHARS = 1500
_MEMO_RE = re.compile(r"%\s*MEMO-DEBUT[^\n]*\n([\s\S]*?)%\s*MEMO-FIN", re.IGNORECASE)
# Primitives d'E/S, redéfinitions et structure de document interdites dans le code produit par l'IA
_AI_FORBIDDEN_TEX_RE = re.compile(
    r"\\(?:input|include|includeonly|write|openout|openin|immediate|catcode|read|special|directlua"
    r"|usepackage|documentclass|def|gdef|edef|xdef|let|newcommand|renewcommand|providecommand"
    r"|snippetpath|codeSNT|lstinputlisting|includegraphics)(?![A-Za-z])|\\(?:begin|end)\{document\}"
)
# Environnements autorisés dans l'encadré mémo (texte simple, listes, maths)
_MEMO_ALLOWED_ENVS = frozenset({"itemize", "enumerate", "center", "align*", "pmatrix", "tabular", "array", "cases"})
_MEMO_ENV_RE = re.compile(r"\\(?:begin|end)\{([^}]*)\}")


def forbidden_tex_reason(latex):
    """Message d'erreur si ``latex`` contient une commande interdite (E/S, redéfinitions…), sinon ``None``."""
    m = _AI_FORBIDDEN_TEX_RE.search(str(latex or ""))
    return f"Commande LaTeX interdite : {m.group(0)}" if m else None


def _braces_balanced(text):
    depth = 0
    i = 0
    while i < len(text):
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth < 0:
                return False
        i += 1
    return depth == 0


def sanitize_sheet_memo(memo):
    """Nettoie l'encadré mémo produit par l'IA ; renvoie ``""`` s'il est inutilisable ou dangereux."""
    text = str(memo or "").replace("\r\n", "\n")
    text = "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith("%")).strip()
    if not text or len(text) > MEMO_MAX_CHARS:
        return ""
    if forbidden_tex_reason(text) or "\\element" in text or "\\begin{question" in text:
        return ""
    if any(env not in _MEMO_ALLOWED_ENVS for env in _MEMO_ENV_RE.findall(text)):
        return ""
    if not _braces_balanced(text) or text.count("$") % 2:
        return ""
    # Lignes vides => paragraphes (\par) : interdits dans l'argument d'une \parbox fragile
    return re.sub(r"\n\s*\n+", "\n\\\\par\n", text)


def extract_sheet_memo(raw):
    """Sépare l'encadré mémo (``% MEMO-DEBUT`` … ``% MEMO-FIN``) du reste de la réponse de l'IA."""
    raw = str(raw or "")
    m = _MEMO_RE.search(raw)
    if not m:
        return "", raw
    return sanitize_sheet_memo(m.group(1)), raw[: m.start()] + raw[m.end():]


def _fmt_rate(value):
    if isinstance(value, int | float) and not isinstance(value, bool):
        return f"{value:g} %"
    return "—"


_KIND_GOALS = {
    "need": "REMÉDIATION : les élèves n'ont PAS acquis ces compétences. Commence par des exercices très guidés "
    "et progressifs (application directe), puis consolide.",
    "fragile": "CONSOLIDATION : compétences fragiles. Exercices d'application puis de transfert, difficulté croissante.",
    "deepening": "APPROFONDISSEMENT : compétences acquises. Propose des exercices plus exigeants (transfert, "
    "mise en relation de notions), toujours dans le programme.",
    "catchup": "RATTRAPAGE : élèves absents à l'évaluation. Couvre l'essentiel de chaque compétence, du plus "
    "simple au plus complet.",
}


def build_full_sheet_prompt(
    level,
    subject,
    skills,
    missed_questions=None,
    count=6,
    question_format="short",
    group_kind="need",
    include_memo=True,
    snippets=None,
    theme_name=FULL_SHEET_THEME,
):
    """Prompt de conception **complète** d'une fiche de remédiation par l'IA pour un groupe de besoins.

    RGPD : seuls le niveau, la matière, les intitulés de compétences, des taux de réussite agrégés et
    les énoncés des questions ratées sont transmis — jamais de nom ni d'identifiant d'élève.

    ``skills`` : ``[{"label", "class_rate", "group_rate"}]`` ; ``missed_questions`` :
    ``[{"statement_tex", "correct_choices"|"expected_answers", "wrong_choices", "skill_label"}]``.
    """
    count = max(1, min(FULL_SHEET_MAX_COUNT, int(count)))
    pedagogical = get_pedagogical_guidelines(level, subject, question_format=question_format)
    skill_lines = []
    for sk in skills or []:
        label = " ".join(str(sk.get("label") or "").split())[:120]
        if not label:
            continue
        skill_lines.append(
            f"- {label} (réussite classe : {_fmt_rate(sk.get('class_rate'))} ; "
            f"réussite moyenne du groupe : {_fmt_rate(sk.get('group_rate'))})"
        )
    skills_block = "\n".join(skill_lines) or "- (compétences non précisées : reprends les notions des questions ci-dessous)"

    q_lines = []
    for i, q in enumerate((missed_questions or [])[:FULL_SHEET_MAX_QUESTIONS_IN_PROMPT], start=1):
        stmt = str(q.get("statement_tex") or "").strip()[:900]
        if not stmt:
            continue
        correct = [str(c)[:200] for c in q.get("correct_choices") or q.get("expected_answers") or []]
        wrong = [str(c)[:200] for c in q.get("wrong_choices") or []]
        skill_label = str(q.get("skill_label") or "").strip()[:120]
        q_lines.append(
            f"[Q{i}]{(' — ' + skill_label) if skill_label else ''}\n{stmt}\n"
            f"Réponse(s) attendue(s) : {' | '.join(correct) or '—'}\n"
            f"Erreurs proposées : {' | '.join(wrong) or '—'}"
        )
    questions_block = (
        "QUESTIONS DE L'ÉVALUATION RATÉES PAR CE GROUPE (à NE PAS recopier : s'en inspirer pour cibler les erreurs) :\n"
        + "\n\n".join(q_lines)
        + "\n"
        if q_lines
        else ""
    )
    code_block = "".join(f"\nCODE PYTHON ASSOCIÉ ({sid}) :\n{code}\n" for sid, code in snippets or [])

    if question_format == "short":
        fmt_rule = (
            "Chaque exercice est à réponse courte : \\begin{question}{ID} énoncé \\reponsecourte{réponse attendue} "
            "\\end{question} (aucun choix, réponse brève et non ambiguë)."
        )
    else:
        fmt_rule = (
            "Chaque exercice est un QCM : \\begin{question}{ID}, 1 \\correctchoice et 3 \\wrongchoice crédibles "
            "(erreurs classiques d'élèves) dans \\begin{choices} ... \\end{choices}."
        )
    prefix = sanitize_theme_name(theme_name)
    memo_rule = (
        "\nENCADRÉ MÉMO (facultatif, seulement s'il aide vraiment) : AVANT les exercices, un rappel de méthode de "
        "3 à 6 lignes maximum, en LaTeX simple (texte, $maths$, itemize), sans titre ni commande de mise en page, "
        "encadré EXACTEMENT ainsi :\n% MEMO-DEBUT\n...rappel...\n% MEMO-FIN\n"
        if include_memo
        else "\nN'écris AUCUN rappel de cours : uniquement les exercices.\n"
    )
    goal = _KIND_GOALS.get(str(group_kind or ""), _KIND_GOALS["need"])
    prompt = f"""Tu es un enseignant de {subject or 'la matière'} en classe de {level or 'collège/lycée'}.
Conçois ENTIÈREMENT une fiche de travail de {count} exercice(s) pour un groupe de besoins d'élèves.
{goal}
Répartis les exercices entre les compétences ci-dessous (priorité aux plus faibles), du plus simple au plus difficile.
Chaque exercice est NOUVEAU (valeurs, contexte et formulation différents des questions d'origine).

COMPÉTENCES DU GROUPE (statistiques agrégées, anonymes) :
{skills_block}

{questions_block}{code_block}
{('CONTRAINTES OFFICIELLES DU PROGRAMME :' + chr(10) + pedagogical) if pedagogical else ''}
{memo_rule}
FORMAT STRICT DES EXERCICES :
1. Chaque exercice dans son propre bloc, \\begin{{question}} sur une NOUVELLE ligne :
\\element{{{theme_name}}}{{
  \\begin{{question}}{{{prefix}-01}}
    ...
  \\end{{question}}}}
2. IDs uniques {prefix}-01, {prefix}-02… sans underscore.
3. {fmt_rule}
4. Ne JAMAIS utiliser \\verb, \\lstinline, verbatim, lstlisting ni \\codeSNT : code en \\texttt{{...}} avec \\\\ pour les retours à la ligne et \\hspace*{{2em}} par niveau d'indentation Python (ex: \\texttt{{\\hspace*{{2em}}return x}}).
5. Ne JAMAIS utiliser \\input, \\include, \\def, \\newcommand, \\usepackage ni d'image externe.
6. Ne JAMAIS ajouter $\\clubsuit$ manuellement.
7. N'utilise AUCUN outil. Réponds UNIQUEMENT avec l'encadré mémo éventuel puis les blocs \\element{{{theme_name}}}{{...}}, sans commentaire ni markdown.
"""
    return prompt.strip()


def _card_structure_error(card, question_format):
    if question_format == "short":
        if not card.get("is_short"):
            return "Format attendu : réponse courte (\\reponsecourte)."
    elif card.get("is_short"):
        return "Format attendu : QCM (\\correctchoice / \\wrongchoice)."
    elif not card.get("correct_choices"):
        return "QCM sans bonne réponse (\\correctchoice)."
    return None


def _validate_cards_sandbox(
    base_dir,
    cards,
    theme,
    fmt,
    *,
    validate=True,
    check_structure=True,
    on_status_callback=None,
):
    """Valide les cartes en 1 seule passe ``pdflatex`` si tout compile, sinon isole carte par carte."""
    candidates = []
    for card in cards:
        error = forbidden_tex_reason(card["raw_latex"])
        if error is None and check_structure:
            error = _card_structure_error(card, fmt)
        if error is not None:
            card["valid"], card["error"] = False, error
        else:
            card["valid"], card["error"] = True, None
            candidates.append(card)
    if not validate or not candidates:
        return
    short = fmt == "short"
    if len(candidates) > 1:
        if on_status_callback:
            on_status_callback(f"Validation LaTeX groupée ({len(candidates)} exercices)…")
        batch_ok, _batch_err = validate_questions_sandbox(
            base_dir,
            "\n\n".join(c["raw_latex"] for c in candidates),
            theme,
            short_answer_mode=short,
        )
        if batch_ok:
            return
    for idx, card in enumerate(candidates, start=1):
        if on_status_callback:
            on_status_callback(f"Validation LaTeX de l'exercice {idx}/{len(candidates)}…")
        ok, err = validate_questions_sandbox(base_dir, card["raw_latex"], theme, short_answer_mode=short)
        card["valid"] = bool(ok)
        card["error"] = None if ok else str(err or "Erreur LaTeX.")[-400:]


def generate_full_remediation_sheet(
    base_dir,
    level,
    subject,
    skills,
    missed_questions=None,
    count=6,
    engine="auto",
    question_format="short",
    group_kind="need",
    include_memo=True,
    snippets=None,
    validate=True,
    on_status_callback=None,
    timeout_seconds=240,
):
    """Conçoit par IA l'intégralité des exercices d'une fiche de remédiation (aucune question de la banque).

    Déclenchement **explicite** par l'enseignant uniquement. Chaque exercice passe par
    :func:`sanitize_latex_code`, :func:`parse_questions_into_cards` puis
    :func:`validate_questions_sandbox` (``pdflatex -no-shell-escape``).

    Retourne ``{"engine", "format", "memo", "prompt_chars", "cards": [{qid, raw_latex, statement, valid, error, …}]}``.
    """
    fmt = "qcm" if question_format == "qcm" else "short"
    count = max(1, min(FULL_SHEET_MAX_COUNT, int(count)))
    prompt = build_full_sheet_prompt(
        level,
        subject,
        skills,
        missed_questions=missed_questions,
        count=count,
        question_format=fmt,
        group_kind=group_kind,
        include_memo=include_memo,
        snippets=snippets,
    )
    result = run_unified_ai_generation(
        prompt, engine=engine, timeout_seconds=timeout_seconds, on_status_callback=on_status_callback
    )
    raw, engine_info = (result[0], str(result[1])) if isinstance(result, tuple) else (result, str(engine))
    memo, rest = extract_sheet_memo(str(raw or ""))
    latex = sanitize_latex_code(rest)
    cards = parse_questions_into_cards(latex, FULL_SHEET_THEME, existing_ids=set())[:count]
    _validate_cards_sandbox(
        base_dir,
        cards,
        FULL_SHEET_THEME,
        fmt,
        validate=validate,
        check_structure=True,
        on_status_callback=on_status_callback,
    )
    return {
        "engine": engine_info,
        "format": fmt,
        "memo": memo if include_memo else "",
        "prompt_chars": len(prompt),
        "cards": cards,
    }
