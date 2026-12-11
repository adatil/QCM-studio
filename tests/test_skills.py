# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests unitaires de core/skills.py et des libellés de remédiation."""

from __future__ import annotations

from pathlib import Path

from core.remediation_generator import _escape_tex, _select_remediation_blocks
from core.skills import build_skill_resolver, extract_skill_tag, slugify_skill


def test_extract_skill_tag_and_slugify() -> None:
    blk = r"""\begin{question}{auto-evol-01}
      % skill: Coefficient multiplicateur
      Énoncé...
    \end{question}"""
    tag = extract_skill_tag(blk)
    assert tag == "Coefficient multiplicateur"
    assert slugify_skill(tag) == "skill-coefficient-multiplicateur"


def test_resolver_groups_explicit_tags_and_resolves_dynamic_and_fallback(tmp_path: Path) -> None:
    bank = tmp_path / "banque" / "1ere" / "maths"
    bank.mkdir(parents=True)
    (bank / "evolutions-variations.tex").write_text(
        r"""% Banque de questions — 1ère Automatismes — Évolutions et variations (BO du 12 juin 2025)

\element{evolutions-variations}{
  \begin{question}{auto-evol-01}
    % skill: Coefficient multiplicateur
    Q1
    \reponsecourte{1,05}
  \end{question}}

\element{evolutions-variations}{
  \begin{question}{auto-evol-02}
    % skill: Coefficient multiplicateur
    Q2
    \reponsecourte{0,95}
  \end{question}}

\element{evolutions-variations}{
  \begin{question}{auto-evol-03}
    Q3 sans tag explicite
    \reponsecourte{20}
  \end{question}}
""",
        encoding="utf-8",
    )

    resolver = build_skill_resolver(tmp_path)

    # 1. Deux questions statiques partageant % skill: fusionnent en une seule compétence
    s1 = resolver.resolve("auto-evol-01-A")
    s2 = resolver.resolve("auto-evol-02-B")
    assert s1.skill_id == s2.skill_id == "skill-coefficient-multiplicateur"
    assert s1.label == "Coefficient multiplicateur"
    assert s1.explicit is True

    # 2. Question dynamique → titre français officiel du générateur
    sdyn = resolver.resolve("dyn-evol-cm-taux-2-A")
    assert sdyn.skill_id == "dyn-evol-cm-taux"
    assert "Coefficient multiplicateur" in sdyn.label
    assert "Taux d'évolution" in sdyn.label

    # 3. Question statique sans tag → titre lisible du thème + numéro
    s3 = resolver.resolve("auto-evol-03-A")
    assert s3.skill_id == "auto-evol-03"
    assert s3.label == "Évolutions et variations #3"
    assert s3.explicit is False


def test_remediation_selects_by_explicit_skill_tag_and_escapes_arrow(tmp_path: Path) -> None:
    bank = tmp_path / "banque" / "1ere" / "maths"
    bank.mkdir(parents=True)
    (bank / "evolutions-variations.tex").write_text(
        r"""% Banque de questions — 1ère — Évolutions et variations
\element{evolutions-variations}{
  \begin{question}{auto-evol-01}
    % skill: Coefficient multiplicateur
    Q1
    \reponsecourte{1,05}
  \end{question}}
\element{evolutions-variations}{
  \begin{question}{auto-evol-02}
    % skill: Coefficient multiplicateur
    Q2
    \reponsecourte{0,95}
  \end{question}}
""",
        encoding="utf-8",
    )

    blocks = _select_remediation_blocks(
        str(tmp_path),
        target_skills=[
            {
                "skill_id": "skill-coefficient-multiplicateur",
                "label": "Coefficient multiplicateur",
                "theme": "evolutions-variations",
            }
        ],
        nb_questions=2,
        subject="maths",
        answer_format="short",
        seed=42,
    )
    assert len(blocks) == 2
    assert r"$\rightarrow$" in _escape_tex("Taux → CM")


def test_remediation_sheet_excludes_target_qids_by_default(tmp_path: Path, monkeypatch) -> None:
    """La fiche classe ne redonne pas à l'identique les questions déjà posées pour ces compétences."""
    import json

    from core import remediation_generator as rgen

    bank = tmp_path / "banque" / "2nde" / "maths"
    bank.mkdir(parents=True)
    blocks = "".join(
        rf"""\element{{fractions}}{{
  \begin{{question}}{{frac-0{i}}}
    % skill: Fractions
    Q{i}
    \reponsecourte{{{i}}}
  \end{{question}}}}
"""
        for i in range(1, 4)
    )
    (bank / "fractions.tex").write_text(blocks, encoding="utf-8")
    eval_dir = tmp_path / "evaluations" / "2A" / "2026-12-01_ds"
    eval_dir.mkdir(parents=True)
    (eval_dir / "meta.json").write_text(json.dumps({"level": "2nde", "subject": "maths"}), encoding="utf-8")
    rgen.clear_bank_cache()

    captured: list[str] = []

    def fake_compile(temp_dir, stem, tex_code):
        captured.append(tex_code)
        out = Path(temp_dir) / f"{stem}.pdf"
        out.write_bytes(b"%PDF-1.4\n")
        return str(out)

    monkeypatch.setattr(rgen, "_compile_tex", fake_compile)
    res = rgen.generate_remediation_sheet(
        str(tmp_path),
        str(eval_dir),
        "2A",
        "maths",
        [{"skill_id": "skill-fractions", "theme": "fractions", "qids": ["frac-01-A"]}],
        nb_questions=5,
    )
    assert res["count"] == 2
    assert "frac-01" not in captured[0] and "frac-02" in captured[0] and "frac-03" in captured[0]
