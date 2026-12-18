"""Banque multi-niveaux : tag ``% niveaux:`` (questions partagées entre niveaux sans duplication).

Tests 100 % synthétiques dans ``tmp_path`` (jamais data/, evaluations/ ni projets/).
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import bank_levels  # noqa: E402
from core.latex_engine import build_answer_key, build_monolithic_latex  # noqa: E402
from utils.linter import check_file, check_niveaux_tags  # noqa: E402
from web.services import conception_service as svc  # noqa: E402
from web.services.conception_service import ConceptionError  # noqa: E402

SUBJECT = "autotest"  # matière fictive : aucun générateur dynamique associé


def _q(theme: str, qid: str, extra: str = "", text: str = "Combien vaut $1+1$ ?") -> str:
    return (
        f"\\element{{{theme}}}{{\n"
        f"  \\begin{{question}}{{{qid}}}\n"
        f"{extra}"
        f"    {text}\n"
        "    \\begin{choices}\n"
        "      \\correctchoice{$2$}\n"
        "      \\wrongchoice{$3$}\n"
        "    \\end{choices}\n"
        "  \\end{question}}\n"
    )


# 1ere/autotest/calcul.tex : en-tête « 2nde, 1ere » ; une question restreinte à « 1ere, Terminale »
CALCUL_1ERE = (
    "% Automatismes partagés\n% niveaux: 2nde, 1ère\n\n"
    + _q("calcul", "share-calc-01")
    + _q("calcul", "share-calc-02", "    % niveaux: 1ere, terminale\n", "Combien vaut $2+2$ ?")
    + _q("calcul", "share-calc-03")
)
# 2nde/autotest/calcul.tex : thème natif homonyme (fusion)
CALCUL_2NDE = _q("calcul", "seconde-calc-01", text="Combien vaut $3+3$ ?")
# 1ere/autotest/stats.tex : sans tag → jamais partagé
STATS_1ERE = _q("stats", "prem-stats-01")
# 1ere/autotest/proba.tex : partagé par question uniquement (vers Terminale)
PROBA_1ERE = _q("proba", "share-proba-01", "    % niveaux: Terminale\n") + _q("proba", "prem-proba-02")


@pytest.fixture
def bank(tmp_path: Path) -> Path:
    root = tmp_path / "src" / "questions"
    (root / "1ere" / SUBJECT).mkdir(parents=True)
    (root / "2nde" / SUBJECT).mkdir(parents=True)
    (root / "Terminale" / "maths").mkdir(parents=True)  # Terminale n'a pas de dossier autotest
    (root / "1ere" / SUBJECT / "calcul.tex").write_text(CALCUL_1ERE, encoding="utf-8")
    (root / "2nde" / SUBJECT / "calcul.tex").write_text(CALCUL_2NDE, encoding="utf-8")
    (root / "1ere" / SUBJECT / "stats.tex").write_text(STATS_1ERE, encoding="utf-8")
    (root / "1ere" / SUBJECT / "proba.tex").write_text(PROBA_1ERE, encoding="utf-8")
    return tmp_path


def _ids(questions):
    return [q["id"] for q in questions]


# --------------------------------------------------------------------------- core.bank_levels


def test_parse_and_match_levels():
    assert bank_levels.parse_levels(" 2nde, 1ere ,Terminale, ") == ["2nde", "1ere", "Terminale"]
    assert bank_levels.level_matches("1ere", ["1ère"])
    assert bank_levels.level_matches("Terminale", ["terminale"])
    assert not bank_levels.level_matches("2nde", ["1ere"])
    assert not bank_levels.level_matches("2nde", None)
    assert bank_levels.header_levels(CALCUL_1ERE) == ["2nde", "1ère"]
    assert bank_levels.header_levels(CALCUL_2NDE) is None
    # Un tag placé dans une question n'est pas un tag d'en-tête
    assert bank_levels.header_levels(PROBA_1ERE) is None


def test_theme_blocks_visibility(bank):
    root = bank / "src" / "questions"

    def qids(level, theme):
        return [
            bank_levels._QUESTION_HEAD_RE.search(b).group(1)
            for b, _home in bank_levels.theme_blocks(root, level, SUBJECT, theme)
        ]

    # Niveau d'origine : tout est visible, y compris la question restreinte à 1ere/Terminale
    assert qids("1ere", "calcul") == ["share-calc-01", "share-calc-02", "share-calc-03"]
    # 2nde : natif d'abord, puis questions partagées par l'en-tête (le tag de question prime)
    assert qids("2nde", "calcul") == ["seconde-calc-01", "share-calc-01", "share-calc-03"]
    # Terminale : seul le tag de question la cible
    assert qids("Terminale", "calcul") == ["share-calc-02"]
    assert qids("Terminale", "proba") == ["share-proba-01"]
    assert qids("2nde", "stats") == []
    homes = {home for _b, home in bank_levels.theme_blocks(root, "2nde", SUBJECT, "calcul")}
    assert homes == {"2nde", "1ere"}


def test_shared_subjects_and_themes(bank):
    root = bank / "src" / "questions"
    assert bank_levels.shared_subjects(root, "Terminale") == [SUBJECT]
    assert bank_levels.shared_subjects(root, "2nde") == []  # dossier déjà présent
    assert bank_levels.theme_names(root, "Terminale", SUBJECT) == ["calcul", "proba"]
    assert bank_levels.theme_names(root, "2nde", SUBJECT) == ["calcul"]
    assert not bank_levels.subject_available(root, "Terminale", "inexistante")


# --------------------------------------------------------------------------- /conception (service)


def test_list_subjects_and_themes_include_shared(bank):
    assert SUBJECT in svc.list_subjects(bank, "Terminale")
    assert "maths" in svc.list_subjects(bank, "Terminale")
    themes = {t["id"]: t["question_count"] for t in svc.list_themes(bank, "Terminale", SUBJECT)}
    assert themes == {"calcul": 1, "proba": 1}
    themes_2nde = {t["id"]: t["question_count"] for t in svc.list_themes(bank, "2nde", SUBJECT)}
    assert themes_2nde == {"calcul": 3}
    themes_1ere = {t["id"]: t["question_count"] for t in svc.list_themes(bank, "1ere", SUBJECT)}
    assert themes_1ere == {"calcul": 3, "proba": 2, "stats": 1}


def test_list_questions_marks_shared_origin(bank):
    questions = svc.list_questions(bank, "2nde", SUBJECT, "calcul")
    assert _ids(questions) == ["seconde-calc-01", "share-calc-01", "share-calc-03"]
    origin = {q["id"]: q["shared_from"] for q in questions}
    assert origin == {"seconde-calc-01": None, "share-calc-01": "1ere", "share-calc-03": "1ere"}
    native = svc.list_questions(bank, "1ere", SUBJECT, "calcul")
    assert all(q["shared_from"] is None for q in native)
    with pytest.raises(ConceptionError):
        svc.list_questions(bank, "2nde", SUBJECT, "stats")  # non partagé → thème inconnu en 2nde
    with pytest.raises(ConceptionError):
        svc.list_themes(bank, "Terminale", "inexistante")


def test_resolve_selection_shared_and_restricted(bank):
    selection = svc.resolve_selection(
        bank,
        "2nde",
        SUBJECT,
        [{"theme": "calcul", "id": "share-calc-03"}, {"theme": "calcul", "id": "seconde-calc-01"}],
    )
    assert [qid for qid, _ in selection["calcul"]] == ["share-calc-03", "seconde-calc-01"]
    # Question restreinte à 1ere/Terminale : introuvable en 2nde
    with pytest.raises(ConceptionError):
        svc.resolve_selection(bank, "2nde", SUBJECT, [{"theme": "calcul", "id": "share-calc-02"}])
    # Terminale (sans dossier autotest) : sélection possible
    sel_t = svc.resolve_selection(bank, "Terminale", SUBJECT, [{"theme": "proba", "id": "share-proba-01"}])
    assert [qid for qid, _ in sel_t["proba"]] == ["share-proba-01"]


def test_pick_random_respects_levels_and_asked_qids(bank):
    picked = svc.pick_random_questions(bank, "2nde", SUBJECT, {"calcul": 10}, seed=1)
    assert sorted(_ids(picked)) == ["seconde-calc-01", "share-calc-01", "share-calc-03"]
    # Suivi « Déjà posée » : exclusion par qid, identique quel que soit le niveau
    picked = svc.pick_random_questions(
        bank, "2nde", SUBJECT, {"calcul": 10}, seed=1, exclude_qids={"share-calc-01"}
    )
    assert sorted(_ids(picked)) == ["seconde-calc-01", "share-calc-03"]
    picked_t = svc.pick_random_questions(bank, "Terminale", SUBJECT, {"calcul": 5, "proba": 5}, seed=3)
    assert sorted(_ids(picked_t)) == ["share-calc-02", "share-proba-01"]


def test_preview_minimal_document_uses_origin_snippets(bank):
    selection, homes = svc._resolve_selection_with_homes(
        bank,
        "2nde",
        SUBJECT,
        [{"theme": "calcul", "id": "seconde-calc-01"}, {"theme": "calcul", "id": "share-calc-01"}],
    )
    assert homes == {"seconde-calc-01": "2nde", "share-calc-01": "1ere"}
    tex = svc._build_minimal_document(
        bank.resolve(), "2nde", SUBJECT, selection, "qcm", 2, True, False, None, homes
    )
    root = (bank / "src" / "questions").resolve().as_posix()
    assert f"{root}/1ere/{SUBJECT}/snippets" in tex
    assert f"{root}/2nde/{SUBJECT}/snippets" in tex
    assert "share-calc-01" in tex and "seconde-calc-01" in tex
    assert "share-calc-03" not in tex


def test_bank_files_untouched_by_reads(bank):
    root = bank / "src" / "questions"
    before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    svc.list_themes(bank, "Terminale", SUBJECT)
    svc.list_questions(bank, "2nde", SUBJECT, "calcul")
    svc.pick_random_questions(bank, "2nde", SUBJECT, {"calcul": 2}, seed=5)
    after = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    assert before == after
    assert not (root / "Terminale" / SUBJECT).exists()  # aucun fichier dupliqué


# --------------------------------------------------------------------------- compilation (latex_engine)


def _monolithic(bank: Path, level: str, selected):
    return build_monolithic_latex(
        str(bank),
        str(ROOT / "main.template.tex"),
        str(ROOT / "src" / "preamble.tex"),
        level,
        SUBJECT,
        "Test",
        selected,
        shuffle=0,
        columns=2,
        spacing=4,
        show_themes=1,
        fixed_selection=1,
        seed=7,
        anonymous_mode=True,
        anonymous_copies=1,
        banque_dir=str(bank / "src" / "questions"),
    )


@pytest.mark.skipif(not (ROOT / "main.template.tex").is_file(), reason="gabarit absent")
def test_monolithic_latex_manual_and_random_include_shared(bank):
    root = (bank / "src" / "questions").as_posix()
    tex = _monolithic(bank, "2nde", [("calcul", ["share-calc-01", "seconde-calc-01"])])
    assert "{share-calc-01}" in tex and "{seconde-calc-01}" in tex
    assert f"{root}/1ere/{SUBJECT}/snippets" in tex  # snippets du niveau d'origine
    tex_rand = _monolithic(bank, "2nde", [("calcul", 3)])
    assert "{share-calc-01}" in tex_rand and "{share-calc-03}" in tex_rand
    assert "{share-calc-02}" not in tex_rand
    tex_t = _monolithic(bank, "Terminale", [("proba", 1)])
    assert "{share-proba-01}" in tex_t and "{prem-proba-02}" not in tex_t


def test_build_answer_key_includes_shared(bank):
    key = build_answer_key(
        str(bank), "2nde", SUBJECT, [("calcul", ["share-calc-01"])], banque_dir=str(bank / "src" / "questions")
    )
    assert list(key) == ["share-calc-01"]
    key_all = build_answer_key(str(bank), "2nde", SUBJECT, [("calcul", 5)], banque_dir=str(bank / "src" / "questions"))
    assert set(key_all) == {"seconde-calc-01", "share-calc-01", "share-calc-03"}


# --------------------------------------------------------------------------- linter


def test_linter_accepts_valid_tags(bank):
    path = bank / "src" / "questions" / "1ere" / SUBJECT / "calcul.tex"
    errors, warnings, _ids_ = check_file(str(path))
    assert not [e for e in errors if "niveaux" in e.lower()]
    assert not [w for w in warnings if "niveaux" in w.lower()]


@pytest.mark.parametrize(
    "content, expected",
    [
        ("% niveaux 2nde, 1ere\n" + _q("t", "a-01"), "format attendu"),
        ("% niveaux:\n" + _q("t", "a-01"), "liste de niveaux vide"),
        ("% niveaux: 2nde; 1ere\n" + _q("t", "a-01"), "virgules"),
        ("% niveaux: 2nde,,1ere\n" + _q("t", "a-01"), "virgule en trop"),
        ("% niveaux: 2nde, 2NDE\n" + _q("t", "a-01"), "en double"),
        ("% niveaux: 2nde, Première année!\n" + _q("t", "a-01"), "niveau invalide"),
        ("% niveaux: 2nde\n% niveaux: 1ere\n" + _q("t", "a-01"), "un seul tag"),
        (_q("t", "a-01") + "% niveaux: 2nde\n" + _q("t", "a-02"), "en-tête de fichier"),
        (_q("t", "a-01", "    % niveaux: 2nde\n    % niveaux: 1ere\n"), "par question"),
    ],
)
def test_linter_rejects_bad_tags(content, expected):
    errors, _warnings = check_niveaux_tags(content)
    assert any(expected in e for e in errors), errors


def test_linter_warns_unknown_level(bank):
    path = bank / "src" / "questions" / "1ere" / SUBJECT / "calcul.tex"
    path.write_text("% niveaux: 2nde, CM2\n" + _q("calcul", "share-calc-01"), encoding="utf-8")
    errors, warnings, _ids_ = check_file(str(path))
    assert not [e for e in errors if "niveaux" in e.lower()]
    assert any("CM2" in w for w in warnings)


def test_linter_ignores_singular_niveau_comment():
    errors, warnings = check_niveaux_tags("% Niveau : 5ème\n" + _q("t", "a-01"))
    assert errors == [] and warnings == []


def test_linter_accepts_valid_tags_in_domain_subfolder(bank):
    """Régression : les fichiers dans un sous-dossier de domaine (ex. maths/automatismes/)
    ne doivent pas générer de faux positifs « niveau inconnu dans la banque »."""
    root = bank / "src" / "questions"
    auto_dir = root / "1ere" / "maths" / "automatismes"
    auto_dir.mkdir(parents=True)
    path = auto_dir / "calcul-litteral.tex"
    path.write_text(
        "% niveaux: 2nde, 1ere, Terminale\n"
        + _q("calcul-litteral", "auto-dom-01", "    % niveaux: 2nde, 1ère, Terminale\n"),
        encoding="utf-8",
    )
    # Sans bank_root explicite (déduction depuis le chemin)
    errors, warnings, _ids_ = check_file(str(path))
    assert errors == []
    assert warnings == []
    # Avec bank_root explicite
    errors2, warnings2, _ids2_ = check_file(str(path), bank_root=str(root))
    assert errors2 == []
    assert warnings2 == []


def test_linter_warns_only_unknown_level_in_domain_subfolder(bank):
    root = bank / "src" / "questions"
    auto_dir = root / "1ere" / "maths" / "automatismes"
    auto_dir.mkdir(parents=True)
    path = auto_dir / "calcul-numerique.tex"
    path.write_text(
        "% niveaux: 2nde, 1ere, CM2\n" + _q("calcul-numerique", "auto-dom-02"),
        encoding="utf-8",
    )
    errors, warnings, _ids_ = check_file(str(path))
    assert errors == []
    assert len(warnings) == 1
    assert "CM2" in warnings[0]
    assert "2nde" not in warnings[0] and "1ere" not in warnings[0]


def test_linter_subject_first_layout(tmp_path):
    """Rangement par matière (<banque>/maths/automatismes/theme.tex)."""
    bank_dir = tmp_path / "banque"
    (bank_dir / "2nde").mkdir(parents=True)
    (bank_dir / "1ere").mkdir(parents=True)
    auto_dir = bank_dir / "maths" / "automatismes"
    auto_dir.mkdir(parents=True)
    path = auto_dir / "calcul.tex"
    path.write_text("% niveaux: 2nde, 1ere, CM2\n" + _q("calcul", "sf-01"), encoding="utf-8")
    errors, warnings, _ids_ = check_file(str(path))
    assert errors == []
    assert len(warnings) == 1
    assert "CM2" in warnings[0]

    # Banque 100 % par matière (aucun dossier de niveau) → pas de faux avertissement
    pure_bank = tmp_path / "pure_banque"
    pure_dir = pure_bank / "maths" / "automatismes"
    pure_dir.mkdir(parents=True)
    pure_path = pure_dir / "calcul.tex"
    pure_path.write_text("% niveaux: 2nde, 1ere\n" + _q("calcul", "sf-02"), encoding="utf-8")
    errors2, warnings2, _ids2_ = check_file(str(pure_path))
    assert errors2 == []
    assert warnings2 == []


def test_linter_cli_domain_subfolder_no_warnings(bank):
    """Vérifie scripts/linter.py --banque sur une banque contenant un sous-dossier de domaine."""
    import subprocess

    root = bank / "src" / "questions"
    auto_dir = root / "1ere" / "maths" / "automatismes"
    auto_dir.mkdir(parents=True)
    (auto_dir / "calcul-litteral.tex").write_text(
        "% niveaux: 2nde, 1ere, Terminale\n" + _q("calcul-litteral", "cli-dom-01"),
        encoding="utf-8",
    )
    res = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "linter.py"), "--banque", str(root)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert res.returncode == 0, res.stdout + res.stderr
    assert "WARNINGS" not in res.stdout

