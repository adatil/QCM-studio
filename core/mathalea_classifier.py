# SPDX-License-Identifier: AGPL-3.0-or-later
"""Classement automatique des exercices MathALÉA vers les thèmes et compétences de la banque."""

from __future__ import annotations

import re
import unicodedata
from typing import Any

from core.bank_levels import canon_level

__all__ = [
    "suggest_skill",
    "suggest_target",
]

_STOPWORDS = frozenset(
    {
        "avec",
        "calcul",
        "calculer",
        "dans",
        "deux",
        "donne",
        "entre",
        "exprimer",
        "formule",
        "grandeur",
        "lecture",
        "lire",
        "nombres",
        "partir",
        "plus",
        "pour",
        "resoudre",
        "simples",
        "tableau",
        "trouver",
        "une",
        "utiliser",
        "valeurs",
    }
)

# (famille_canonique, préfixes_codes, mots_clés_sans_accents, alias_noms_fichiers)
_TOPIC_RULES: tuple[tuple[str, tuple[str, ...], tuple[str, ...], tuple[str, ...]], ...] = (
    (
        "evolutions-variations",
        ("2a-e", "1a-e", "2f2"),
        ("taux d'evolution", "taux d evolution", "evolution", "coefficient multiplicateur", "variation"),
        ("evolutions-variations", "evolutions", "variations"),
    ),
    (
        "proportions-pourcentages",
        ("2a-p", "1a-p", "2s1"),
        ("pourcentage", "proportion", "part ", "effectif"),
        ("proportions-pourcentages", "pourcentages", "proportions"),
    ),
    (
        "probabilites",
        ("2p", "1p", "tp", "can2p"),
        ("probabilite", "arbre", "conditionnelle", "loi binomiale", "bernoulli", "intersection", "reunion"),
        ("probabilites", "proba"),
    ),
    (
        "statistiques",
        ("2s", "1s", "ts"),
        ("statistique", "moyenne", "mediane", "ecart-type", "quartile", "frequence"),
        ("statistiques", "stats"),
    ),
    (
        "second-degre",
        ("1e-e", "1gen-e", "1a-f"),
        ("second degre", "trinome", "discriminant", "parabole", "canonique"),
        ("second-degre",),
    ),
    (
        "derivation",
        ("1e-d", "1gen-d", "td"),
        ("derivee", "derivation", "tangente", "nombre derive"),
        ("derivation", "derivees"),
    ),
    (
        "suites",
        ("1e-s", "ts", "1a-s"),
        ("suite", "arithmetique", "geometrique", "terme general", "raison"),
        ("suites",),
    ),
    (
        "trigonometrie",
        ("1e-t", "2g-t"),
        ("trigonometrie", "cosinus", "sinus", "radian", "cercle trigonometrique"),
        ("trigonometrie", "trigo"),
    ),
    (
        "produit-scalaire",
        ("1e-ps",),
        ("produit scalaire", "orthogonalite"),
        ("produit-scalaire",),
    ),
    (
        "colinearite",
        ("2g",),
        ("vecteur", "colinearite", "colineaire", "determinant"),
        ("colinearite", "vecteurs"),
    ),
    (
        "fonctions-limites",
        ("tl", "tc"),
        ("limite", "asymptote", "continuite", "logarithme", "exponentielle"),
        ("fonctions-limites", "limites"),
    ),
    (
        "fonctions-representations",
        ("2f", "1f", "2a-f", "1a-f"),
        ("fonction", "affine", "lineaire", "antecedent", "image", "representation graphique", "courbe"),
        ("fonctions-representations", "fonctions"),
    ),
    (
        "calcul-litteral",
        ("2n4", "2n5", "2l", "3l", "4l", "2a-l", "1a-l"),
        ("developper", "factoriser", "identite remarquable", "equation", "inequation", "litteral"),
        ("calcul-litteral", "equations"),
    ),
    (
        "intervalles-reels",
        ("2n1", "2n2"),
        ("intervalle", "valeur absolue", "encadrement", "inegalite"),
        ("intervalles-reels", "intervalles"),
    ),
    (
        "arithmetique",
        ("2n3", "3a", "ta"),
        ("diviseur", "multiple", "premier", "pgcd", "congruence", "parite"),
        ("arithmetique",),
    ),
    (
        "algorithmique",
        ("2i", "1i", "algo"),
        ("algorithme", "python", "boucle", "instruction conditionnelle", "variable"),
        ("algorithmique", "algo"),
    ),
    (
        "calcul-numerique",
        ("2a-n", "1a-n", "2a-c", "1a-c", "can", "2n", "3c", "4c", "5c", "6c"),
        ("fraction", "puissance", "racine carree", "ecriture scientifique", "numerique", "relatif"),
        ("calcul-numerique", "relatifs"),
    ),
    (
        "geometrie",
        ("2g", "3g", "4g", "5g", "6g"),
        ("triangle", "pythagore", "thales", "parallelogramme", "aire", "volume", "espace", "angle"),
        ("geometrie", "parallelogramme", "espace"),
    ),
)


def _norm(text: str) -> str:
    ascii_txt = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode("ascii")
    return " ".join(ascii_txt.casefold().split())


def _words(text: str) -> set[str]:
    return {
        w
        for w in re.findall(r"[a-z0-9]{4,}", _norm(text))
        if w not in _STOPWORDS and not w.isdigit()
    }


def _slug_short(text: str) -> str:
    slug = re.sub(r"[^a-z0-9-]+", "-", _norm(text)).strip("-")
    if len(slug) > 32:
        cut = slug[:32]
        last_dash = cut.rfind("-")
        slug = cut[:last_dash] if last_dash >= 12 else cut
    slug = slug.strip("-") or "mathalea"
    if slug[-1].isdigit():
        slug = f"{slug}-ma"
    return slug


def _detect_family(ref: str, theme_code: str, theme_label: str, titre: str) -> str:
    ref_low = _norm(ref)
    code_low = _norm(theme_code)
    hay = f"{_norm(theme_label)} {_norm(titre)}"
    for family, _prefixes, keywords, _aliases in _TOPIC_RULES:
        if any(kw in hay for kw in keywords):
            return family
    for family, prefixes, _keywords, _aliases in _TOPIC_RULES:
        if any(ref_low.startswith(p) or code_low.startswith(p) for p in prefixes):
            return family
    return ""


def _is_automatisme(ref: str, theme_code: str) -> bool:
    r = _norm(ref)
    c = _norm(theme_code)
    return r.startswith(("2a-", "1a-", "can")) or c.startswith(("2a-", "1a-", "can")) or "flash" in r


def suggest_skill(exercise: dict[str, Any], existing_skills: list[str] | None = None) -> str:
    """Propose une compétence ``% skill:`` (réutilise une compétence proche si existante)."""
    titre = " ".join(str(exercise.get("titre") or "").split()).strip()
    theme_label = " ".join(str(exercise.get("theme_label") or "").split()).strip()
    ex_words = _words(f"{titre} {theme_label}")
    ex_norm = _norm(f"{titre} {theme_label}")

    best_skill = ""
    best_score = 0
    for raw_sk in existing_skills or []:
        sk = " ".join(str(raw_sk or "").split()).strip()
        if not sk:
            continue
        sk_norm = _norm(sk)
        if sk_norm and sk_norm in ex_norm:
            score = len(_words(sk)) + 3
        else:
            shared = ex_words & _words(sk)
            score = len(shared) if len(shared) >= 2 else 0
        if score > best_score:
            best_score = score
            best_skill = sk

    if best_skill:
        return best_skill[:120]
    fallback = titre or theme_label or str(exercise.get("ref") or "").strip()
    return fallback[:90]


def suggest_target(
    exercise: dict[str, Any],
    bank_files: list[dict[str, Any]],
    existing_skills: list[str] | None = None,
) -> dict[str, Any]:
    """Propose le meilleur fichier cible de la banque (ou un nouveau nom propre) et une compétence."""
    ref = str(exercise.get("ref") or "").strip()
    titre = str(exercise.get("titre") or "").strip()
    theme_code = str(exercise.get("theme_code") or "").strip()
    theme_label = str(exercise.get("theme_label") or "").strip()
    bank_level = str(exercise.get("bank_level") or "2nde").strip() or "2nde"

    family = _detect_family(ref, theme_code, theme_label, titre)
    is_auto = _is_automatisme(ref, theme_code)
    ex_words = _words(f"{theme_label} {titre}")
    skill = suggest_skill(exercise, existing_skills)

    aliases: tuple[str, ...] = ()
    for fam, _p, _kw, al in _TOPIC_RULES:
        if fam == family:
            aliases = al
            break

    best_entry: dict[str, Any] | None = None
    best_total = -1
    best_topic_score = 0

    for f in bank_files or []:
        subj = str(f.get("subject") or "").strip()
        if "math" not in _norm(subj):
            continue
        f_theme = _norm(str(f.get("theme") or ""))
        if not f_theme:
            continue

        topic_score = 0
        if family and f_theme == family:
            topic_score = 60
        elif aliases and any(al in f_theme for al in aliases):
            topic_score = 45
        else:
            shared = ex_words & _words(f_theme.replace("-", " "))
            topic_score = min(45, 15 * len(shared))

        if topic_score < 30:
            continue

        score = topic_score
        f_level = str(f.get("level_home") or "").strip()
        if f_level and canon_level(f_level) == canon_level(bank_level):
            score += 40
        elif str(f.get("layout") or "") == "by_subject":
            score += 25

        f_domain = _norm(str(f.get("domain") or ""))
        if is_auto and f_domain == "automatismes":
            score += 15

        if score > best_total:
            best_total = score
            best_topic_score = topic_score
            best_entry = f

    if best_entry is not None and best_topic_score >= 30:
        return {
            "matched": True,
            "relpath": str(best_entry["relpath"]),
            "level": str(best_entry.get("level_home") or bank_level),
            "subject": str(best_entry.get("subject") or "maths"),
            "theme": str(best_entry.get("theme") or ""),
            "skill": skill,
            "family": family,
        }

    new_theme = family or _slug_short(theme_label or ref or "mathalea")
    return {
        "matched": False,
        "relpath": "",
        "level": bank_level,
        "subject": "maths",
        "theme": new_theme,
        "skill": skill,
        "family": family,
    }
