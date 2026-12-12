# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Noyau du moteur de questions générées à la volée (automatismes de maths paramétrés).
Fournit les dataclasses, le rendu LaTeX compatible AMC / qcm_engine.sty,
la génération de paires A/B distinctes et le registre global.
"""

import random
from collections.abc import Callable
from dataclasses import dataclass


@dataclass
class GeneratedQuestion:
    """Instance concrète d'une question générée à la volée."""
    statement_qcm: str
    correct_latex: str
    distractors_latex: list[str]
    statement_short: str | None = None
    short_answer_latex: str | None = None
    is_multi: bool = False
    wrap_math_choices: bool = True

    def signature(self) -> tuple[str, str]:
        """Signature unique de l'énoncé et de la réponse pour garantir des tirages distincts."""
        return (self.statement_qcm.strip(), self.correct_latex.strip())


@dataclass
class QuestionTemplate:
    """Modèle générique d'une question paramétrée (ex. automatismes de mathématiques).

    ``subject`` : matière (``"maths"``) ; ``domain`` : sous-catégorie de la matière
    (``"automatismes"``), au sens des domaines de la banque (``<niveau>/<matière>/<domaine>/``).
    """
    id: str
    levels: list[str]
    subject: str
    theme: str
    title: str
    preview_pattern: str
    generator_fn: Callable[[random.Random], GeneratedQuestion]
    supports_qcm: bool = True
    supports_short: bool = True
    domain: str = ""

    def __post_init__(self):
        if "_" in self.id:
            raise ValueError(f"ID de générateur invalide (underscore interdit) : {self.id}")
        if not self.id.startswith("dyn-"):
            raise ValueError(f"ID de générateur doit commencer par 'dyn-' : {self.id}")

    def is_compatible(self, answer_format: str = "qcm") -> bool:
        fmt = (answer_format or "qcm").strip().lower()
        if fmt == "short":
            return bool(self.supports_short)
        return bool(self.supports_qcm)

    def generate(self, rng: random.Random) -> GeneratedQuestion:
        q = self.generator_fn(rng)
        if not q.distractors_latex or len(q.distractors_latex) < 3:
            raise ValueError(
                f"Le générateur '{self.id}' doit fournir au moins 3 distracteurs distincts "
                f"(obtenu : {len(q.distractors_latex or [])})."
            )
        return q

    def generate_distinct(self, rng: random.Random, seen_signatures=None, max_tries: int = 40) -> GeneratedQuestion:
        """Génère une instance dont la signature n'est pas dans seen_signatures."""
        if seen_signatures is None:
            return self.generate(rng)
        last_q = None
        for _ in range(max_tries):
            q = self.generate(rng)
            last_q = q
            sig = q.signature()
            if sig not in seen_signatures:
                seen_signatures.add(sig)
                return q
        # Fallback si l'espace de tirage est épuisé
        if last_q is not None:
            seen_signatures.add(last_q.signature())
            return last_q
        return self.generate(rng)

    def _format_choice(self, text: str, wrap_math: bool) -> str:
        s = str(text).strip()
        if not wrap_math:
            return s
        if s.startswith("$") and s.endswith("$"):
            return s
        return f"${s}$"

    def format_latex_block(self, instance: GeneratedQuestion, qid_override: str | None = None) -> str:
        """Formate une instance concrète en bloc \\begin{question}{qid}...\\end{question} standard."""
        qid = (qid_override or self.id).strip()
        env = "questionmult" if instance.is_multi else "question"

        if instance.statement_short and instance.statement_short.strip() != instance.statement_qcm.strip():
            statement = f"\\qcmoucourt{{{instance.statement_qcm.strip()}}}{{{instance.statement_short.strip()}}}"
        else:
            statement = instance.statement_qcm.strip()

        tags = []
        if self.supports_short and not self.supports_qcm:
            tags.append("% format:short-only")
        elif self.supports_qcm and not self.supports_short:
            tags.append("% qcm-only")
        elif self.supports_short:
            tags.append("% short-ok")
        tag_line = ("\n    " + " ".join(tags)) if tags else ""

        wrap = instance.wrap_math_choices
        correct_disp = self._format_choice(instance.correct_latex, wrap)
        distractor_lines = [
            f"      \\wrongchoice{{{self._format_choice(d, wrap)}}}"
            for d in instance.distractors_latex[:3]
        ]

        if self.supports_short and not self.supports_qcm:
            short_ans = self._format_choice(instance.short_answer_latex or instance.correct_latex, wrap)
            return (
                f"  \\begin{{{env}}}{{{qid}}}{tag_line}\n"
                f"    {statement}\n"
                f"    \\reponsecourte{{{short_ans}}}\n"
                f"  \\end{{{env}}}"
            )

        choices_str = "\n".join([f"      \\correctchoice{{{correct_disp}}}"] + distractor_lines)
        return (
            f"  \\begin{{{env}}}{{{qid}}}{tag_line}\n"
            f"    {statement}\n"
            f"    \\begin{{choices}}\n"
            f"{choices_str}\n"
            f"    \\end{{choices}}\n"
            f"  \\end{{{env}}}"
        )

    def render_latex_block(self, rng: random.Random, qid_override: str | None = None, seen_signatures=None) -> str:
        inst = self.generate_distinct(rng, seen_signatures=seen_signatures)
        return self.format_latex_block(inst, qid_override=qid_override)

    def render_ab_pair(self, rng: random.Random, qid_a: str, qid_b: str, seen_signatures=None) -> tuple[str, str]:
        """Génère deux blocs LaTeX numériquement distincts pour Sujet A et Sujet B."""
        local_seen = set(seen_signatures) if seen_signatures is not None else set()
        inst_a = self.generate_distinct(rng, seen_signatures=local_seen)
        # On essaie aussi d'avoir une réponse différente entre A et B si possible
        inst_b = None
        for _ in range(30):
            cand = self.generate(rng)
            if cand.signature() not in local_seen and cand.correct_latex.strip() != inst_a.correct_latex.strip():
                inst_b = cand
                local_seen.add(cand.signature())
                break
        if inst_b is None:
            inst_b = self.generate_distinct(rng, seen_signatures=local_seen)

        if seen_signatures is not None:
            seen_signatures.update(local_seen)

        return (
            self.format_latex_block(inst_a, qid_override=qid_a),
            self.format_latex_block(inst_b, qid_override=qid_b),
        )


# Registre global : {template.id: QuestionTemplate}
REGISTRY = {}


def register_template(template: QuestionTemplate) -> QuestionTemplate:
    if template.id in REGISTRY:
        raise ValueError(f"Doublon d'ID de générateur : {template.id}")
    REGISTRY[template.id] = template
    return template


def is_dynamic_qid(qid: str) -> bool:
    return isinstance(qid, str) and qid.strip().startswith("dyn-")


def get_template_by_id(qid: str) -> QuestionTemplate | None:
    return REGISTRY.get((qid or "").strip())


def get_templates(
    level: str | None = None,
    subject: str | None = None,
    theme: str | None = None,
    answer_format: str | None = None,
    domain: str | None = None,
) -> list[QuestionTemplate]:
    """Retourne les modèles dynamiques correspondant aux filtres donnés.

    ``subject`` accepte l'ancien nom de matière ``"automatismes"`` (≡ ``maths`` + domaine
    ``automatismes``) ; ``domain`` restreint à un domaine de la matière."""
    from core.bank_levels import SUBJECT_ALIASES  # import tardif (évite un cycle)

    alias = SUBJECT_ALIASES.get((subject or "").strip().casefold())
    if alias:
        subject, domain = alias[0], domain or alias[1]
    out = []
    for tpl in REGISTRY.values():
        if level and level not in tpl.levels:
            continue
        if subject and tpl.subject != subject:
            continue
        if domain and tpl.domain != domain:
            continue
        if theme and tpl.theme != theme:
            continue
        if answer_format and not tpl.is_compatible(answer_format):
            continue
        out.append(tpl)
    return out
