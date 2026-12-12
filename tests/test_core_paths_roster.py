"""Tests du socle modulaire : core/paths.py et core/roster.py (dossiers temporaires uniquement)."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest

from core import paths, roster

# --------------------------------------------------------------------------- core/paths.py


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    for name in (paths.HOME_ENV_VAR, *paths.WORKSPACE_ENV_VARS):
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def test_code_root_contains_core() -> None:
    root = paths.code_root()
    assert (root / "core" / "paths.py").is_file()
    assert root == Path(paths.__file__).resolve().parent.parent


def test_workspace_defaults_to_code_root(clean_env: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # Mode historique (app/data présent) : l'espace de travail est la racine du code.
    clean_env.setenv("HOME", str(tmp_path))
    clean_env.setenv("XDG_CONFIG_HOME", str(tmp_path / ".config"))
    expected = paths.resolve_paths().workspace
    assert paths.workspace_root() == expected
    assert paths.data_dir() == expected / "data"
    assert paths.evaluations_dir() == expected / "evaluations"
    if (paths.code_root() / "data").is_dir():
        assert expected == paths.code_root()


def test_workspace_env_amc_workspace(clean_env: pytest.MonkeyPatch, tmp_path: Path) -> None:
    clean_env.setenv("AMC_WORKSPACE", str(tmp_path))
    clean_env.setenv("AMC_STUDIO_HOME", str(tmp_path / "ignored"))
    assert paths.workspace_root() == tmp_path.resolve()
    assert paths.data_dir() == tmp_path.resolve() / "data"
    assert paths.evaluations_dir() == tmp_path.resolve() / "evaluations"


def test_workspace_env_amc_studio_home(clean_env: pytest.MonkeyPatch, tmp_path: Path) -> None:
    clean_env.setenv("AMC_STUDIO_HOME", str(tmp_path))
    assert paths.workspace_root() == tmp_path.resolve()


def test_workspace_override_wins(clean_env: pytest.MonkeyPatch, tmp_path: Path) -> None:
    clean_env.setenv("AMC_WORKSPACE", str(tmp_path / "env"))
    override = tmp_path / "override"
    assert paths.workspace_root(override) == override.resolve()
    assert paths.data_dir(override) == override.resolve() / "data"


def test_questions_dir_and_templates(tmp_path: Path) -> None:
    # Alias de bank_root : jamais de repli caché sur une banque embarquée dans le code.
    assert paths.questions_dir() == paths.bank_root()
    assert paths.questions_dir(tmp_path) == paths.bank_root(tmp_path)
    assert paths.questions_dir(tmp_path) != paths.code_root() / "src" / "questions"
    (tmp_path / "src" / "questions").mkdir(parents=True)
    assert paths.questions_dir(tmp_path) == tmp_path.resolve() / "src" / "questions"
    (tmp_path / "banque").mkdir()
    assert paths.questions_dir(tmp_path) == tmp_path.resolve() / "banque"

    tpl, preamble = paths.templates(tmp_path)
    assert tpl == tmp_path.resolve() / "main.template.tex"
    assert preamble == tmp_path.resolve() / "src" / "preamble.tex"
    assert paths.templates()[0] == paths.code_root() / "main.template.tex"


def test_build_tmpdir_is_cleaned() -> None:
    with paths.build_tmpdir() as tmp:
        build = Path(tmp)
        assert build.is_dir()
        assert build.name.startswith("amc_build_")
        (build / "main.tex").write_text("x", encoding="utf-8")
    assert not build.exists()

    with paths.build_tmpdir(prefix="amc_test_") as tmp:
        assert Path(tmp).name.startswith("amc_test_")


def test_config_project_root_uses_code_root() -> None:
    from core import config

    assert Path(config.PROJECT_ROOT) == paths.code_root()


# --------------------------------------------------------------------------- core/roster.py


@pytest.mark.parametrize(
    ("nom", "prenom", "expected"),
    [
        ("dupont", "jean", ("DUPONT", "Jean")),
        ("  de la tour ", "jean-pierre", ("DE LA TOUR", "Jean-Pierre")),
        ("martin", "anne marie", ("MARTIN", "Anne Marie")),
        ("", "", ("", "")),
    ],
)
def test_format_student_name(nom: str, prenom: str, expected: tuple[str, str]) -> None:
    assert roster.format_student_name(nom, prenom) == expected


def _write(path: Path, text: str, encoding: str = "utf-8") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode(encoding))
    return path


def test_read_roster_semicolon_sorted(tmp_path: Path) -> None:
    csv_path = _write(tmp_path / "c.csv", "id;nom;prenom\n3;zola;emile\n1;albert;jean-luc\n")
    assert roster.read_roster(csv_path) == [
        {"id": "1", "nom": "ALBERT", "prenom": "Jean-Luc"},
        {"id": "3", "nom": "ZOLA", "prenom": "Emile"},
    ]


def test_read_roster_comma_and_stable_ids(tmp_path: Path) -> None:
    csv_path = _write(tmp_path / "c.csv", "nom,prenom,id\nb,b,7\na,a,\n\nc,c,abc\n")
    students = roster.read_roster(csv_path)
    # id explicite conservé, puis numérotation continue après le plus grand id rencontré
    assert [(s["nom"], s["id"]) for s in students] == [("A", "8"), ("B", "7"), ("C", "9")]
    assert all(isinstance(s["id"], str) for s in students)


def test_read_roster_cp1252_and_bom(tmp_path: Path) -> None:
    cp = _write(tmp_path / "cp.csv", "Nom;Prénom\nLÉGER;hélène\n", encoding="cp1252")
    assert roster.read_roster(cp) == [{"id": "1", "nom": "LÉGER", "prenom": "Hélène"}]
    bom = _write(tmp_path / "bom.csv", "nom;prenom\nÉtienne;zoé\n", encoding="utf-8-sig")
    assert roster.read_roster(bom) == [{"id": "1", "nom": "ÉTIENNE", "prenom": "Zoé"}]


def test_read_roster_single_column(tmp_path: Path) -> None:
    csv_path = _write(tmp_path / "p.csv", 'Élèves\n"MARTIN Anne-Sophie"\n"DE LA FONTAINE Jean Paul"\n')
    assert roster.read_roster(csv_path) == [
        {"id": "2", "nom": "DE LA FONTAINE", "prenom": "Jean Paul"},
        {"id": "1", "nom": "MARTIN", "prenom": "Anne-Sophie"},
    ]


def test_read_roster_raw_mode_keeps_file_order(tmp_path: Path) -> None:
    csv_path = _write(tmp_path / "students.csv", "id,nom,prenom\n12,zola,émile\n,sans,id\n3,albert,jean\n")
    assert roster.read_roster(csv_path, sort=False, format_names=False, keep_raw_ids=True) == [
        {"id": "12", "nom": "zola", "prenom": "émile"},
        {"id": "3", "nom": "albert", "prenom": "jean"},
    ]


def test_read_roster_missing_or_empty(tmp_path: Path) -> None:
    assert roster.read_roster(tmp_path / "absent.csv") == []
    assert roster.read_roster(_write(tmp_path / "vide.csv", "\n\n")) == []
    assert roster.read_roster(_write(tmp_path / "entete.csv", "nom;prenom\n")) == []


def test_list_classes_and_find_class_csv(tmp_path: Path) -> None:
    data = tmp_path / "data"
    for name in ("2nde-A.csv", "2nde-A_amc.csv", "2nde-A_pronote.csv", "1NSI.csv", "bad name!.csv"):
        _write(data / name, "nom;prenom\n")
    _write(data / "classes" / "TleB.csv", "nom;prenom\n")
    _write(data / "classes" / "1NSI.csv", "nom;prenom\n")
    (data / "notes.txt").write_text("x", encoding="utf-8")

    assert roster.list_classes(tmp_path) == ["1NSI", "2nde-A", "TleB"]
    assert roster.list_classes(tmp_path / "absent") == []
    assert roster.find_class_csv(tmp_path, "1NSI") == data / "1NSI.csv"
    assert roster.find_class_csv(tmp_path, "TleB") == data / "classes" / "TleB.csv"
    assert roster.find_class_csv(tmp_path, "inconnue") is None
    assert roster.find_class_csv(tmp_path, "../data/1NSI") is None


def test_classes_service_uses_roster(tmp_path: Path) -> None:
    from web.services import classes_service, conception_service

    _write(tmp_path / "data" / "2A.csv", "id;nom;prenom\n5;durand;léa\n2;bernard;paul-henri\n")
    detail = classes_service.get_class_detail(tmp_path, "2A")
    assert detail["students"] == [
        {"id": 2, "nom": "BERNARD", "prenom": "Paul-Henri"},
        {"id": 5, "nom": "DURAND", "prenom": "Léa"},
    ]
    assert conception_service.list_available_classes(tmp_path) == ["2A"]
