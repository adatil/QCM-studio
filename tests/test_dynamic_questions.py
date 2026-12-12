#!/usr/bin/env python3
"""
Suite de tests complète pour les questions d'automatismes (domaine des maths) générées à la volée :
1. Fuzzing (100 tirages par générateur) : unicité des choix, IDs, métadonnées.
2. Mode 2 versions A/B : paires distinctes.
3. Réutilisation multiple d'un même modèle (x3) en mode simple et A/B.
4. Synchronisation de build_answer_key_from_latex.
5. Compilation pdflatex réelle (QCM + Réponses courtes, mode A/B) avec tous les générateurs.
"""

import os
import random
import shutil
import subprocess
import sys
import tempfile

import pytest

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from core.generators import REGISTRY, get_templates
from core.latex_engine import (
    build_answer_key_from_latex,
    build_monolithic_latex,
    extract_question_metadata,
)


def test_registry_count_and_ids():
    assert len(REGISTRY) >= 25, f"Attendu >= 25 générateurs, obtenu {len(REGISTRY)}"
    for qid, tpl in REGISTRY.items():
        assert qid.startswith("dyn-"), f"ID doit commencer par dyn-: {qid}"
        assert "_" not in qid, f"Underscore interdit dans {qid}"
        # Les automatismes sont un domaine des mathématiques, pas une matière.
        assert tpl.subject == "maths" and tpl.domain == "automatismes"
    print(f"[OK] {len(REGISTRY)} générateurs enregistrés sur les 6 thèmes d'automatismes.")


def test_fuzz_all_generators(n_rolls=100):
    rng = random.Random(12345)
    for qid, tpl in REGISTRY.items():
        for i in range(n_rolls):
            inst = tpl.generate(rng)
            assert inst.statement_qcm.strip(), f"{qid}: statement_qcm vide"
            assert inst.correct_latex.strip(), f"{qid}: correct_latex vide"
            assert len(inst.distractors_latex) == 3, f"{qid}: attendu 3 distracteurs, obtenu {len(inst.distractors_latex)}"
            all_choices = [inst.correct_latex.strip()] + [d.strip() for d in inst.distractors_latex]
            assert len(set(all_choices)) == 4, f"{qid} (roll {i}): choix en doublon {all_choices}"

            block = tpl.format_latex_block(inst)
            for fmt in ("qcm", "short"):
                meta = extract_question_metadata(block, theme_name=tpl.theme, answer_format=fmt)
                assert meta is not None, f"{qid}: extract_question_metadata retourne None ({fmt})"
                assert meta["qid"] == qid
                assert meta["statement_text"], f"{qid}: statement_text vide ({fmt})"
                assert meta["expected_latex"], f"{qid}: expected_latex vide ({fmt})"
                assert meta["expected_display"], f"{qid}: expected_display vide ({fmt})"
    print(f"[OK] Fuzz test réussi : {len(REGISTRY) * n_rolls} instances générées et validées.")


def test_ab_pairs_and_multi_reuse():
    rng = random.Random(2026)
    for qid, tpl in REGISTRY.items():
        b_a, b_b = tpl.render_ab_pair(rng, qid_a=f"{qid}-A", qid_b=f"{qid}-B")
        meta_a = extract_question_metadata(b_a, theme_name=tpl.theme, answer_format="short")
        meta_b = extract_question_metadata(b_b, theme_name=tpl.theme, answer_format="short")
        assert meta_a["qid"] == f"{qid}-A"
        assert meta_b["qid"] == f"{qid}-B"
        assert meta_a["statement_text"] != meta_b["statement_text"], f"{qid}: énoncés A et B identiques !"

    # Test réutilisation multiple (x3) en mode simple et en mode A/B
    tpl_path = os.path.join(BASE_DIR, "main.template.tex")
    pre_path = os.path.join(BASE_DIR, "src/preamble.tex")
    selected = [("calcul-numerique", ["dyn-calc-frac-add", "dyn-calc-frac-add", "dyn-calc-frac-add"])]

    tex_single = build_monolithic_latex(
        BASE_DIR, tpl_path, pre_path, "2nde", "maths", "demo_classe",
        selected, shuffle=0, columns=2, spacing=4, show_themes=1, fixed_selection=1,
        seed=4242, short_answer_mode=True, two_versions=False,
    )
    # Thèmes tous issus du domaine « automatismes » : épreuve d'automatismes de maths
    assert "\\providecommand{\\targetsubject}{maths}" in tex_single
    assert "\\providecommand{\\targetdomain}{automatismes}" in tex_single
    ak_single = build_answer_key_from_latex(tex_single, short_answer_mode=True)
    for k in (1, 2, 3):
        assert f"dyn-calc-frac-add-{k}" in ak_single, f"Clé manquante dyn-calc-frac-add-{k}"
    stmts_single = {ak_single[f"dyn-calc-frac-add-{k}"]["statement_text"] for k in (1, 2, 3)}
    assert len(stmts_single) == 3, f"Attendu 3 énoncés distincts en x3, obtenu {stmts_single}"

    tex_ab = build_monolithic_latex(
        BASE_DIR, tpl_path, pre_path, "2nde", "maths", "demo_classe",
        selected, shuffle=0, columns=2, spacing=4, show_themes=1, fixed_selection=1,
        seed=4242, short_answer_mode=True, two_versions=True,
    )
    ak_ab = build_answer_key_from_latex(tex_ab, short_answer_mode=True)
    for k in (1, 2, 3):
        assert f"dyn-calc-frac-add-{k}-A" in ak_ab
        assert f"dyn-calc-frac-add-{k}-B" in ak_ab
        assert ak_ab[f"dyn-calc-frac-add-{k}-A"]["statement_text"] != ak_ab[f"dyn-calc-frac-add-{k}-B"]["statement_text"]
    print("[OK] Paires A/B, réutilisation multiple (x3) et answer_key synchronisé validés.")


@pytest.mark.skipif(shutil.which("pdflatex") is None, reason="pdflatex non installé")
def test_pdflatex_compile_all_generators():
    tpl_path = os.path.join(BASE_DIR, "main.template.tex")
    pre_path = os.path.join(BASE_DIR, "src/preamble.tex")

    themes_1ere = [
        "calcul-numerique",
        "proportions-pourcentages",
        "evolutions-variations",
        "fonctions-representations",
        "statistiques",
        "probabilites",
    ]
    selected_all = []
    for th in themes_1ere:
        ids = [t.id for t in get_templates(level="1ere", subject="maths", theme=th)]
        if ids:
            selected_all.append((th, ids))

    for short_mode in (False, True):
        mode_lbl = "Réponses courtes" if short_mode else "QCM"
        tex_code = build_monolithic_latex(
            BASE_DIR, tpl_path, pre_path, "1ere", "maths", "demo_classe",
            selected_all, shuffle=0, columns=2, spacing=3, show_themes=1, fixed_selection=1,
            seed=7777, short_answer_mode=short_mode, two_versions=True,
        )
        ak = build_answer_key_from_latex(tex_code, short_answer_mode=short_mode)
        assert len(ak) == len(REGISTRY) * 2, f"{mode_lbl}: attendu {len(REGISTRY)*2} clés A/B, obtenu {len(ak)}"

        tmp_dir = tempfile.mkdtemp(prefix="test_dyn_tex_")
        try:
            os.symlink(os.path.join(BASE_DIR, "core"), os.path.join(tmp_dir, "core"))
            os.symlink(os.path.join(BASE_DIR, "src"), os.path.join(tmp_dir, "src"))
            with open(os.path.join(tmp_dir, "students.csv"), "w", encoding="utf-8") as sf:
                sf.write("id,nom,prenom\n1,DUPONT,Alice\n2,MARTIN,Lucas\n")
            with open(os.path.join(tmp_dir, "main.tex"), "w", encoding="utf-8") as tf:
                tf.write(tex_code)

            cmd = ["pdflatex", "-interaction=nonstopmode", "-halt-on-error", "main.tex"]
            res = subprocess.run(cmd, cwd=tmp_dir, capture_output=True, text=True, errors="replace", timeout=60)
            if res.returncode != 0:
                log_p = os.path.join(tmp_dir, "main.log")
                tail = open(log_p, errors="ignore").read()[-2000:] if os.path.exists(log_p) else res.stdout[-2000:]
                raise AssertionError(f"Échec pdflatex ({mode_lbl}) :\n{tail}")
            assert os.path.exists(os.path.join(tmp_dir, "main.pdf"))
            print(f"[OK] Compilation pdflatex réussie ({mode_lbl}, 2 versions A/B, {len(REGISTRY)} générateurs).")
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    test_registry_count_and_ids()
    test_fuzz_all_generators(100)
    test_ab_pairs_and_multi_reuse()
    test_pdflatex_compile_all_generators()
    print("\n✅ Tous les tests de génération à la volée sont passés avec succès !")
