import json
import os
import shutil

import pytest

from core import detailed_solution as ds

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


SAMPLE_AB_SHORT_SOURCE = r"""
\documentclass[a5paper,10pt]{article}
\def\targetclasse{1ereSpe1}
\def\targetsubject{automatismes}
\def\twoversions{1}
\def\shortanswermode{1}

\element{MANUALfonctions-A}{%
  \begin{question}{dyn-fonc-image-A}
    % short-ok
    \qcmoucourt{Soit $f(x) = -4x - 1$. L'image de $-3$ est :}{Soit $f(x) = -4x - 1$. Calculer $f(-3)$.}
    \begin{choices}
      \correctchoice{$11$}
      \wrongchoice{$-13$}
    \end{choices}
  \end{question}}

\element{MANUALfonctions-A}{%
  \begin{question}{dyn-fonc-frac-A}
    % format:short
    Calculer $\dfrac{1}{2} + \dfrac{1}{3}$.
    \reponsecourte{$\dfrac{5}{6}$}
  \end{question}}

\element{MANUALfonctions-B}{%
  \begin{question}{dyn-fonc-image-B}
    % short-ok
    \qcmoucourt{Soit $f(x) = 4x - 1$. L'image de $-2$ est :}{Soit $f(x) = 4x - 1$. Calculer $f(-2)$.}
    \begin{choices}
      \correctchoice{$-9$}
      \wrongchoice{$7$}
    \end{choices}
  \end{question}}
"""

SAMPLE_AB_LAYOUT = """copy;page;qid;rid;is_multi;correct;x_sp;y_sp
1;1;NAMEFIELD;0;0;0;100;200
1;1;dyn-fonc-frac-A;0;2;1;100;300
1;1;dyn-fonc-image-A;0;2;1;100;400
2;2;NAMEFIELD;0;0;0;100;200
2;2;dyn-fonc-image-B;0;2;1;100;300
"""

SAMPLE_QCM_SOURCE = r"""
\documentclass[a4paper,10pt]{article}
\def\targetclasse{seconde5}
\def\targetsubject{snt}
\def\twoversions{0}
\def\shortanswermode{0}

\element{web-fixed}{%
  \begin{questionmult}{web-01}
    Quels protocoles sont utilisés sur le Web ?
    \begin{choices}
      \correctchoice{HTTP}
      \correctchoice{HTTPS}
      \wrongchoice{SMTP}
    \end{choices}
  \end{questionmult}}
"""


def _make_eval_dir(tmp_path, source_tex, meta, layout_csv=None, answer_key=None):
    eval_dir = tmp_path / "eval_test"
    eval_dir.mkdir()
    (eval_dir / "source.tex").write_text(source_tex, encoding="utf-8")
    (eval_dir / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    if layout_csv is not None:
        (eval_dir / "layout.csv").write_text(layout_csv, encoding="utf-8")
    if answer_key is not None:
        (eval_dir / "answer_key.json").write_text(json.dumps(answer_key), encoding="utf-8")
    return str(eval_dir)


def test_extract_two_versions_short_mode_with_layout_order_and_answer_key(tmp_path):
    eval_dir = _make_eval_dir(
        tmp_path,
        SAMPLE_AB_SHORT_SOURCE,
        meta={"classe": "1ereSpe1", "subject": "automatismes", "level": "1ere", "date": "2026-12-04"},
        layout_csv=SAMPLE_AB_LAYOUT,
        answer_key={"dyn-fonc-image-A": {"expected_latex": "$11$ (corrigé)"}},
    )

    data = ds.extract_evaluation_questions(eval_dir)
    assert data["two_versions"] is True
    assert data["short_answer_mode"] is True
    assert [s["label"] for s in data["sections"]] == ["Sujet A", "Sujet B"]

    # Ordre respecté depuis layout.csv (copie 1 : frac puis image)
    q_a = data["sections"][0]["questions"]
    assert [q["qid"] for q in q_a] == ["dyn-fonc-frac-A", "dyn-fonc-image-A"]
    # \qcmoucourt résolu sur la variante courte
    assert "Calculer $f(-3)$." in q_a[1]["statement_tex"]
    assert "L'image de $-3$" not in q_a[1]["statement_tex"]
    # Surcharge answer_key.json prise en compte
    assert q_a[1]["expected_answers"] == ["$11$ (corrigé)"]
    # Accolades imbriquées dans \reponsecourte préservées
    assert q_a[0]["expected_answers"] == [r"$\dfrac{5}{6}$"]

    q_b = data["sections"][1]["questions"]
    assert [q["qid"] for q in q_b] == ["dyn-fonc-image-B"]


def test_extract_single_version_qcm_multi(tmp_path):
    eval_dir = _make_eval_dir(
        tmp_path,
        SAMPLE_QCM_SOURCE,
        meta={"classe": "seconde5", "subject": "snt", "level": "2nde", "date": "2026-12-04"},
    )
    data = ds.extract_evaluation_questions(eval_dir)
    assert data["two_versions"] is False
    assert data["short_answer_mode"] is False
    assert len(data["sections"]) == 1
    assert data["sections"][0]["label"] == ""
    q = data["sections"][0]["questions"][0]
    assert q["is_multi"] is True
    assert q["correct_choices"] == ["HTTP", "HTTPS"]
    assert q["wrong_choices"] == ["SMTP"]


def test_parse_detailed_solutions_response_preserves_latex_and_cleans_markdown():
    raw = r"""
Voici le corrigé :
<<<QUESTION id="dyn-fonc-frac-A">>>
<<<REPONSE>>>
$\dfrac{5}{6}$
<<<DEMARCHE>>>
On met au **même dénominateur** (ici $6$) :
\[
  \dfrac{1}{2} + \dfrac{1}{3} = \dfrac{3}{6} + \dfrac{2}{6} = \dfrac{5}{6}.
\]
<<<METHODE>>>
Pour additionner deux fractions, on utilise un dénominateur commun, jamais l'addition des dénominateurs !
<<<PIEGE_QCM>>>
<<<END_QUESTION>>>
"""
    parsed = ds.parse_detailed_solutions_response(raw)
    assert "dyn-fonc-frac-A" in parsed
    sol = parsed["dyn-fonc-frac-A"]
    assert sol["answer"] == r"$\dfrac{5}{6}$"
    assert r"\textbf{même dénominateur}" in sol["steps"]
    assert r"\dfrac{3}{6}" in sol["steps"]
    assert "dénominateur commun" in sol["tip"]
    assert sol["distractors"] == ""


def test_prompt_and_generate_detailed_solution_mocked(tmp_path, monkeypatch):
    eval_dir = _make_eval_dir(
        tmp_path,
        SAMPLE_QCM_SOURCE,
        meta={"classe": "seconde5", "subject": "snt", "level": "2nde", "date": "2026-12-04"},
    )

    captured_prompt = {}

    def _fake_ai(prompt, engine="auto", agy_model=None, timeout_seconds=180, on_status_callback=None):
        captured_prompt["text"] = prompt
        captured_prompt["engine"] = engine
        return (
            """<<<QUESTION id="web-01">>>
<<<REPONSE>>>
HTTP et HTTPS
<<<DEMARCHE>>>
HTTP et HTTPS sont les protocoles de transfert hypertexte utilisés entre le navigateur et le serveur Web.
<<<METHODE>>>
Retenir que le S de HTTPS signifie \\textbf{Secure} (chiffrement TLS).
<<<PIEGE_QCM>>>
SMTP sert à l'envoi des courriels, pas au Web.
<<<END_QUESTION>>>""",
            "MockAI",
        )

    monkeypatch.setattr(ds, "run_unified_ai_generation", _fake_ai)

    res = ds.generate_detailed_solution_tex(
        eval_dir,
        engine="albert",
        detail_level="approfondi",
        include_tips=True,
        explain_distractors=True,
        custom_instructions="Insister sur la sécurité.",
    )

    assert captured_prompt["engine"] == "albert"
    assert "APPROFONDI" in captured_prompt["text"]
    assert "Insister sur la sécurité." in captured_prompt["text"]
    assert "SMTP" in captured_prompt["text"]
    assert res["missing_qids"] == []
    assert r"{\bfseries HTTP}" in res["tex_code"]
    assert "Autres propositions :" in res["tex_code"]
    assert "Méthode / Point de vigilance :" in res["tex_code"]


@pytest.mark.skipif(shutil.which("pdflatex") is None, reason="pdflatex non installé")
def test_compile_detailed_solution_tex_real_pdflatex(tmp_path):
    eval_dir = _make_eval_dir(
        tmp_path,
        SAMPLE_AB_SHORT_SOURCE,
        meta={"classe": "1ereSpe1", "subject": "automatismes", "level": "1ere", "date": "2026-12-04"},
        layout_csv=SAMPLE_AB_LAYOUT,
    )
    eval_data = ds.extract_evaluation_questions(eval_dir)
    solutions = {
        "dyn-fonc-frac-A": {
            "answer": r"$\dfrac{5}{6}$",
            "steps": r"On réduit au même dénominateur : $\dfrac{1}{2}+\dfrac{1}{3}=\dfrac{3}{6}+\dfrac{2}{6}=\dfrac{5}{6}$.",
            "tip": "Toujours mettre au même dénominateur avant d'additionner.",
            "distractors": "",
        },
        "dyn-fonc-image-A": {
            "answer": "$11$",
            "steps": r"$f(-3) = -4 \times (-3) - 1 = 12 - 1 = 11$.",
            "tip": "Produit de deux négatifs = positif.",
            "distractors": "",
        },
        "dyn-fonc-image-B": {
            "answer": "$-9$",
            "steps": r"$f(-2) = 4 \times (-2) - 1 = -8 - 1 = -9$.",
            "tip": "",
            "distractors": "",
        },
    }
    tex_code = ds.build_detailed_solution_tex(eval_data, solutions)
    assert "Sujet A" in tex_code
    assert r"\newpage" in tex_code
    assert "Sujet B" in tex_code

    # Utiliser un faux base_dir temporaire avec lien vers src/ pour ne rien écrire à la racine du dépôt
    fake_base = tmp_path / "base"
    fake_base.mkdir()
    os.symlink(os.path.join(PROJECT_ROOT, "src"), fake_base / "src")

    out = ds.compile_detailed_solution_tex(str(fake_base), tex_code, eval_dir, "1ereSpe1", "automatismes")
    assert os.path.exists(out["pdf_path"])
    assert os.path.getsize(out["pdf_path"]) > 1000
    assert os.path.exists(out["eval_pdf_path"])
    assert os.path.exists(out["eval_tex_path"])


def test_parse_deepseek_two_chevrons_and_bare_aligned():
    raw = r"""
<<<QUESTION id="evol-taux-01">>
<<<RÉPONSE>>>
$+130\,\%$
<<<DÉMARCHE>>
\begin{aligned}
t &= (2{,}3 - 1) \times 100 \\
  &= 130
\end{aligned}

Déjà encadré :
\[
\begin{aligned}
x &= 1
\end{aligned}
\]
<<<MÉTHODE>>>
\textbf{À retenir :} Un CM $C$ donne $t = (C - 1) \times 100$.
<<<PIÈGE_QCM>>>
"""
    parsed = ds.parse_detailed_solutions_response(raw)
    assert "evol-taux-01" in parsed
    sol = parsed["evol-taux-01"]
    assert sol["answer"] == r"$+130\,\%$"
    assert sol["steps"].startswith("\\[\n\\begin{aligned}")
    # Le second aligned ne doit pas être doublement encadré
    assert r"\[\n\[" not in sol["steps"]
    assert sol["steps"].count(r"\[") == 2
    assert sol["tip"].startswith("Un CM $C$")


def test_generate_raises_when_zero_solutions_parsed(tmp_path, monkeypatch):
    eval_dir = _make_eval_dir(
        tmp_path,
        SAMPLE_QCM_SOURCE,
        meta={"classe": "seconde5", "subject": "snt", "level": "2nde", "date": "2026-12-04"},
    )
    monkeypatch.setattr(ds, "run_unified_ai_generation", lambda *a, **kw: ("Réponse hors format", "MockAI"))
    with pytest.raises(RuntimeError, match="aucune question n'a pu être extraite"):
        ds.generate_detailed_solution_tex(eval_dir, engine="albert")


def test_parallel_batching_merges_all_questions(tmp_path, monkeypatch):
    eval_dir = _make_eval_dir(
        tmp_path,
        SAMPLE_AB_SHORT_SOURCE,
        meta={"classe": "1ereSpe1", "subject": "automatismes", "level": "1ere", "date": "2026-12-04"},
        layout_csv=SAMPLE_AB_LAYOUT,
    )
    calls = []
    statuses = []

    def _fake_ai(prompt, engine="auto", agy_model=None, timeout_seconds=180, on_status_callback=None):
        calls.append(prompt)
        blocks = []
        for qid in ("dyn-fonc-frac-A", "dyn-fonc-image-A", "dyn-fonc-image-B"):
            if f"ID={qid}" in prompt:
                blocks.append(
                    f'<<<QUESTION id="{qid}">>>\n<<<REPONSE>>>\nOK\n<<<DEMARCHE>>>\nÉtape pour {qid}.\n<<<METHODE>>>\n<<<PIEGE_QCM>>>\n<<<END_QUESTION>>>'
                )
        return "\n".join(blocks), "MockParallel"

    monkeypatch.setattr(ds, "run_unified_ai_generation", _fake_ai)

    res = ds.generate_detailed_solution_tex(
        eval_dir,
        engine="albert",
        batch_size=2,
        max_workers=2,
        on_status_callback=statuses.append,
    )
    assert len(calls) == 2
    assert res["missing_qids"] == []
    assert set(res["solutions"].keys()) == {"dyn-fonc-frac-A", "dyn-fonc-image-A", "dyn-fonc-image-B"}
    assert any("lot 2/2 terminé" in s for s in statuses)


def test_retry_recovers_timed_out_batch(tmp_path, monkeypatch):
    eval_dir = _make_eval_dir(
        tmp_path,
        SAMPLE_AB_SHORT_SOURCE,
        meta={"classe": "1ereSpe1", "subject": "automatismes", "level": "1ere", "date": "2026-12-04"},
        layout_csv=SAMPLE_AB_LAYOUT,
    )
    failed_once = {"done": False}
    models_seen = []

    def _fake_ai(prompt, engine="auto", agy_model=None, timeout_seconds=180, on_status_callback=None):
        models_seen.append(agy_model)
        if "ID=dyn-fonc-image-B" in prompt and not failed_once["done"]:
            failed_once["done"] = True
            raise RuntimeError("Le délai de l'API Albert a expiré")
        blocks = []
        for qid in ("dyn-fonc-frac-A", "dyn-fonc-image-A", "dyn-fonc-image-B"):
            if f"ID={qid}" in prompt:
                blocks.append(
                    f'<<<QUESTION id="{qid}">>>\n<<<REPONSE>>>\nOK\n<<<DEMARCHE>>>\nDémarche {qid}.\n<<<METHODE>>>\n<<<PIEGE_QCM>>>\n<<<END_QUESTION>>>'
                )
        return "\n".join(blocks), f"Albert ({agy_model})"

    monkeypatch.setattr(ds, "run_unified_ai_generation", _fake_ai)

    res = ds.generate_detailed_solution_tex(eval_dir, engine="albert", batch_size=2, max_workers=2)
    assert res["missing_qids"] == []
    assert set(res["solutions"].keys()) == {"dyn-fonc-frac-A", "dyn-fonc-image-A", "dyn-fonc-image-B"}
    # Le rattrapage doit basculer vers le modèle alternatif Albert (openweight-large)
    assert "openweight-large" in models_seen


def test_strip_tip_prefix_never_leaves_orphan_brace():
    assert (
        ds._clean_ai_latex_fragment(r"\textbf{Méthode / À retenir :} Utiliser le CM.", strip_tip_prefix=True)
        == "Utiliser le CM."
    )
    assert (
        ds._clean_ai_latex_fragment(r"\textbf{Méthode générale :} Faire un schéma.", strip_tip_prefix=True)
        == r"\textbf{Méthode générale :} Faire un schéma."
    )
    assert (
        ds._clean_ai_latex_fragment("Piège fréquent : ne pas additionner les taux.", strip_tip_prefix=True)
        == "ne pas additionner les taux."
    )


def test_detect_tex_def_handles_providecommand_and_def():
    tex = r"""
    \providecommand{\twoversions}{1}
    \providecommand{\shortanswermode}{1}
    \newcommand{\targetclasse}{1ereSpe1}
    """
    assert ds._detect_tex_def(tex, "twoversions", "0") == "1"
    assert ds._detect_tex_def(tex, "shortanswermode", "0") == "1"
    assert ds._detect_tex_def(tex, "targetclasse", "") == "1ereSpe1"
    assert ds._detect_tex_def(r"\def\twoversions{1}", "twoversions", "0") == "1"


def test_balance_inline_math_recovers_unclosed_dollar():
    assert ds._balance_inline_math(r"$P \times 1{,}44") == r"$P \times 1{,}44$"
    assert ds._balance_inline_math(r"$P \times 1{,}44$") == r"$P \times 1{,}44$"
    assert ds._balance_inline_math(r"Coût : 5 \$") == r"Coût : 5 \$"
