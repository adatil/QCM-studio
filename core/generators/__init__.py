# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Point d'entrée du package core.generators.
Importe tous les modules thématiques afin d'enregistrer automatiquement
l'ensemble des modèles dynamiques dans REGISTRY.
"""

from core.generators.base import (
    GeneratedQuestion,
    QuestionTemplate,
    REGISTRY,
    get_template_by_id,
    get_templates,
    is_dynamic_qid,
    register_template,
)

# Enregistrement automatique de tous les thèmes d'automatismes
from core.generators import calcul_numerique as _calcul_numerique  # noqa: F401
from core.generators import proportions_pourcentages as _proportions_pourcentages  # noqa: F401
from core.generators import evolutions_variations as _evolutions_variations  # noqa: F401
from core.generators import fonctions_representations as _fonctions_representations  # noqa: F401
from core.generators import statistiques as _statistiques  # noqa: F401
from core.generators import probabilites as _probabilites  # noqa: F401

__all__ = [
    "GeneratedQuestion",
    "QuestionTemplate",
    "REGISTRY",
    "get_template_by_id",
    "get_templates",
    "is_dynamic_qid",
    "register_template",
]
