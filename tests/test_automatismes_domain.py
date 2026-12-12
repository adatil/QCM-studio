# SPDX-License-Identifier: AGPL-3.0-or-later
"""« automatismes » est un **domaine** des mathématiques, pas une matière.

Banque : ``<niveau>/maths/automatismes/<thème>.tex`` ; générateurs : ``subject="maths"``,
``domain="automatismes"`` ; ancien nom de matière accepté comme alias ; migration de la banque.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import bank_levels, studio_db  # noqa: E402
from core.generators import REGISTRY, get_templates  # noqa: E402
from core.latex_engine import build_monolithic_latex, exam_domain, write_questions_imports  # noqa: E402
from tools import migrate_automatismes_domain as migrate  # noqa: E402
from web.services import bank_service  # noqa: E402
from web.services import conception_service as svc  # noqa: E402


def _q(theme: str, qid: str, levels: str = "") -> str:
    tag = f"\n    % niveaux: {levels}" if levels else ""
    return (
        f"\\element{{{theme}}}{{\n  \\begin{{question}}{{{qid}}}{tag}\n    Combien font $2+2$ ?\n"
        "    \\begin{choices}\n      \\correctchoice{4}\n      \\wrongchoice{5}\n    \\end{choices}\n"
        "  \\end{question}}\n"
    )


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture
def base(tmp_path: Path) -> Path:
    ws = tmp_path / "ws"
    bank = ws / "banque"
    _write(bank / "2nde" / "maths" / "vecteurs.tex", _q("vecteurs", "vect-01"))
    _write(bank / "2nde" / "maths" / "automatismes" / "fractions.tex", _q("fractions", "frac-01"))
    # Question partagée depuis le domaine d'un autre niveau
    _write(
        bank / "1ere" / "maths" / "automatismes" / "pourcents.tex",
        _q("pourcents", "pct-01") + _q("pourcents", "pct-02", levels="2nde, 1ere"),
    )
    _write(bank / "2nde" / "snt" / "snt-web.tex", _q("snt-web", "snt-web-01"))
    return ws


# --------------------------------------------------------------------------- nommage / hiérarchie


def test_automatismes_is_not_a_subject() -> None:
    assert "automatismes" not in bank_levels.KNOWN_SUBJECTS
    assert bank_levels.canon_subject("automatismes") == "maths"
    assert bank_levels.canon_subject(" Automatismes ") == "maths"
    assert bank_levels.canon_subject("nsi") == "nsi" and bank_levels.canon_subject(None) == ""


def test_generators_belong_to_maths_automatismes_domain() -> None:
    assert REGISTRY and {(t.subject, t.domain) for t in REGISTRY.values()} == {("maths", "automatismes")}
    maths = get_templates(level="2nde", subject="maths")
    assert [t.id for t in get_templates(level="2nde", subject="automatismes")] == [t.id for t in maths]
    assert get_templates(subject="maths", domain="automatismes") == get_templates(subject="maths")
    assert get_templates(subject="maths", domain="geometrie") == []
    assert get_templates(subject="nsi") == []


# --------------------------------------------------------------------------- banque par niveau + domaines


def test_domain_files_are_visible_in_level_views(base: Path) -> None:
    bank = base / "banque"
    assert bank_levels.classify_bank_file(bank, bank / "2nde/maths/automatismes/fractions.tex") == {
        "layout": "level", "level_home": "2nde", "subject": "maths", "domain": "automatismes", "theme": "fractions",
    }
    assert bank_levels.level_dirs(bank) == ["1ere", "2nde"]
    assert bank_levels.theme_names(bank, "2nde", "maths") == ["fractions", "pourcents", "vecteurs"]
    assert bank_levels.theme_names(bank, "1ere", "maths") == ["pourcents"]
    shared = bank_levels.theme_entries(bank, "2nde", "maths", "pourcents")
    assert [(e.home, e.path.name) for e in shared] == [("1ere", "pourcents.tex")]
    assert "pct-02" in shared[0].block
    assert bank_levels.theme_domain(bank, "2nde", "maths", "fractions") == "automatismes"
    assert bank_levels.theme_domain(bank, "2nde", "maths", "vecteurs") == ""
    assert bank_levels.theme_domains(bank, "2nde", "maths") == {
        "fractions": "automatismes", "pourcents": "automatismes", "vecteurs": "",
    }
    assert bank_levels.native_theme_files(bank, "2nde", "maths", "fractions") == [
        bank / "2nde/maths/automatismes/fractions.tex"
    ]


def test_studio_db_mirrors_domain_visibility(base: Path) -> None:
    bank = base / "banque"
    db = studio_db.open_db(base)
    assert db is not None
    db.refresh_bank(bank)
    for level in ("2nde", "1ere"):
        for subject in ("maths", "snt"):
            assert db.theme_names(level, subject) == bank_levels.theme_names(bank, level, subject)
            for theme in ("fractions", "pourcents", "vecteurs", "snt-web"):
                got = [(e.block, e.home, e.header) for e in db.theme_entries(level, subject, theme)]
                exp = [(e.block, e.home, e.header) for e in bank_levels.theme_entries(bank, level, subject, theme)]
                assert got == exp, (level, subject, theme)
        assert db.shared_subjects(bank, level) == bank_levels.shared_subjects(bank, level)
    facets = db.bank_facets(subject="maths")
    assert {"subject": "maths", "domain": "automatismes", "theme": "fractions"} in facets["themes"]
    dyn = db.query_questions(dynamic=True, limit=1)
    assert dyn and dyn[0]["subject"] == "maths" and dyn[0]["domain"] == "automatismes"


def test_conception_lists_themes_grouped_by_domain(base: Path) -> None:
    subjects = svc.list_subjects(base, "2nde")
    assert "maths" in subjects and "automatismes" not in subjects
    themes = svc.list_themes(base, "2nde", "maths")
    by_id = {t["id"]: t for t in themes}
    assert by_id["vecteurs"]["domain"] == "" and themes[0]["id"] == "vecteurs"  # sans domaine en tête
    assert by_id["fractions"]["domain"] == "automatismes"
    assert by_id["calcul-numerique"]["domain"] == "automatismes"  # générateurs dynamiques
    assert by_id["fractions"]["domain_name"] == "Automatismes"
    assert [t["domain"] for t in themes] == sorted(t["domain"] for t in themes)


def test_new_question_targets_the_theme_domain(base: Path) -> None:
    bank = base / "banque"
    rel, path, cls = bank_service._new_file_target(bank, {"level": "2nde", "subject": "maths", "theme": "fractions"})
    assert rel == "2nde/maths/automatismes/fractions.tex" and cls["domain"] == "automatismes"
    rel, _path, cls = bank_service._new_file_target(
        bank, {"level": "2nde", "subject": "maths", "domain": "automatismes", "theme": "racines"}
    )
    assert rel == "2nde/maths/automatismes/racines.tex" and cls["subject"] == "maths"
    rel, _path, _cls = bank_service._new_file_target(bank, {"level": "2nde", "subject": "maths", "theme": "droites"})
    assert rel == "2nde/maths/droites.tex"
    with pytest.raises(bank_service.BankError):
        bank_service._new_file_target(bank, {"level": "2nde", "subject": "maths", "domain": "..", "theme": "x"})


# --------------------------------------------------------------------------- LaTeX


def test_exam_domain_is_set_only_when_all_themes_share_it(base: Path) -> None:
    tpl, pre = os.fspath(ROOT / "main.template.tex"), os.fspath(ROOT / "src" / "preamble.tex")

    def build(selected):
        return build_monolithic_latex(
            base, tpl, pre, "2nde", "maths", "classe", selected, shuffle=0, columns=1, spacing=3,
            show_themes=1, fixed_selection=1, seed=1, banque_dir=base / "banque",
        )

    auto = build([("fractions", ["frac-01"]), ("calcul-numerique", ["dyn-calc-frac-add"])])
    assert "\\providecommand{\\targetsubject}{maths}" in auto
    assert "\\providecommand{\\targetdomain}{automatismes}" in auto
    assert "% >>> SOURCE: " in auto and "maths/automatismes/fractions.tex" in auto
    mixed = build([("fractions", ["frac-01"]), ("vecteurs", ["vect-01"])])
    assert "\\providecommand{\\targetdomain}{}" in mixed
    assert exam_domain(["automatismes", "automatismes"]) == "automatismes"
    assert exam_domain(["automatismes", ""]) == "" and exam_domain([]) == ""


def test_template_titles_automatismes_from_domain() -> None:
    text = (ROOT / "main.template.tex").read_text(encoding="utf-8")
    assert "\\providecommand{\\targetdomain}{}" in text
    assert "\\ifdefstring{\\targetdomain}{automatismes}{\\Automatismestrue}{}" in text
    assert "\\ifAutomatismes{} Calculatrice interdite.\\fi" in text


def test_questions_imports_include_domains(base: Path, tmp_path: Path) -> None:
    out = write_questions_imports(base / "banque", "2nde", "maths", tmp_path)
    text = Path(out).read_text(encoding="utf-8")
    assert "maths/automatismes/fractions.tex" in text and "maths/vecteurs.tex" in text


# --------------------------------------------------------------------------- migration


def _legacy_bank(tmp_path: Path) -> tuple[Path, Path]:
    bank = tmp_path / "banque"
    _write(bank / "2nde" / "automatismes" / "fractions.tex", _q("fractions", "frac-01"))
    _write(bank / "2nde" / "maths" / "vecteurs.tex", _q("vecteurs", "vect-01"))
    _write(bank / "1ere" / "automatismes" / "stats.tex", _q("stats", "stats-01"))
    _write(bank / "automatismes" / "calcul" / "puissances.tex", _q("puissances", "pw-01", levels="2nde"))
    data = tmp_path / "data"
    _write(
        data / "classes_meta.json",
        json.dumps({"2nde7": {"level": "2nde", "subject": "automatismes"}, "s5": {"level": "2nde", "subject": "snt"}}),
    )
    return bank, data


def test_legacy_subject_root_still_readable_before_migration(tmp_path: Path) -> None:
    bank, _data = _legacy_bank(tmp_path)
    assert bank_levels.is_subject_root(bank / "automatismes")
    assert bank_levels.level_dirs(bank) == ["1ere", "2nde"]
    assert "puissances" in bank_levels.theme_names(bank, "2nde", "automatismes")


def test_migration_dry_run_changes_nothing(tmp_path: Path, capsys) -> None:
    bank, data = _legacy_bank(tmp_path)
    before = sorted(p.relative_to(bank).as_posix() for p in bank.rglob("*.tex"))
    assert migrate.main(["--banque", str(bank), "--data", str(data)]) == 0
    assert sorted(p.relative_to(bank).as_posix() for p in bank.rglob("*.tex")) == before
    assert json.loads((data / "classes_meta.json").read_text(encoding="utf-8"))["2nde7"]["subject"] == "automatismes"
    assert "SIMULATION" in capsys.readouterr().out


def test_migration_apply_moves_to_maths_domain(tmp_path: Path) -> None:
    bank, data = _legacy_bank(tmp_path)
    assert migrate.main(["--banque", str(bank), "--data", str(data), "--apply"]) == 0
    assert sorted(p.relative_to(bank).as_posix() for p in bank.rglob("*.tex")) == [
        "1ere/maths/automatismes/stats.tex",
        "2nde/maths/automatismes/fractions.tex",
        "2nde/maths/vecteurs.tex",
        "maths/automatismes/calcul/puissances.tex",
    ]
    assert not (bank / "2nde" / "automatismes").exists() and not (bank / "automatismes").exists()
    meta = json.loads((data / "classes_meta.json").read_text(encoding="utf-8"))
    assert meta == {"2nde7": {"level": "2nde", "subject": "maths"}, "s5": {"level": "2nde", "subject": "snt"}}
    assert bank_levels.theme_names(bank, "2nde", "maths") == ["fractions", "puissances", "vecteurs"]


def test_migration_refuses_conflicts(tmp_path: Path) -> None:
    bank, data = _legacy_bank(tmp_path)
    _write(bank / "2nde" / "maths" / "automatismes" / "fractions.tex", _q("fractions", "frac-99"))
    assert migrate.main(["--banque", str(bank), "--data", str(data), "--apply"]) == 1
    assert (bank / "2nde" / "automatismes" / "fractions.tex").is_file()
    assert (bank / "1ere" / "automatismes" / "stats.tex").is_file()  # rien n'a bougé


def test_search_filters_by_domain(base: Path) -> None:
    found = svc.search_questions(base, subject="maths", domain="automatismes", level="2nde")
    ids = {q["qid"] for q in found}
    assert {"frac-01", "pct-02"} <= ids and "vect-01" not in ids
    with pytest.raises(svc.ConceptionError):
        svc.search_questions(base, domain="../x")
