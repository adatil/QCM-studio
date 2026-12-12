# SPDX-License-Identifier: AGPL-3.0-or-later
"""Index SQLite ``studio.db`` (core/studio_db.py) : banque + activité, parité stricte avec les fichiers.

Tous les tests travaillent dans des dossiers temporaires (``tmp_path``) : aucune donnée réelle
(``data/``, ``evaluations/``…) n'est lue ni modifiée, et aucun ``studio.db`` n'est créé dans le dépôt.
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np
import pytest

from core import bank_levels, studio_db
from core import student_tracker as tracker
from core.paths import STUDIO_DB_FILENAME, code_root, studio_db_path
from core.session_store import save_session
from web.services import conception_service as svc

REPO = Path(__file__).resolve().parent.parent

# --------------------------------------------------------------------------- banque factice

CALC_TEX = r"""% Banque de questions — Calcul littéral
% niveaux: 2nde, 1ere
% diff: 2
\element{calcul}{
  \begin{question}{calc-01}
    % skill: Développer une expression
    Développer $(x+1)^2$.
    \begin{choices}
      \correctchoice{$x^2+2x+1$}
      \wrongchoice{$x^2+1$}
    \end{choices}
  \end{question}}

\element{calcul}{
  \begin{question}{calc-02}
    % niveaux: 2nde
    % diff: 3
    % format:short
    Factoriser $x^2-1$.
    \reponsecourte{$(x-1)(x+1)$}
  \end{question}}

\element{calcul}{
  \begin{questionmult}{calc-03}
    % skill: Développer une expression
    Cocher les égalités vraies.
    \begin{choices}
      \correctchoice{$2(x+1)=2x+2$}
      \wrongchoice{$2(x+1)=2x+1$}
    \end{choices}
  \end{questionmult}}
"""

NATIVE_1ERE_TEX = r"""\element{calcul}{
  \begin{question}{calc-1ere-01}
    Dériver $x^2$.
    \begin{choices}
      \correctchoice{$2x$}
      \wrongchoice{$x$}
    \end{choices}
  \end{question}}

\element{calcul}{
  \begin{question}{calc-01}
    Doublon d'identifiant : la version native du niveau l'emporte.
    \begin{choices}
      \correctchoice{oui}
      \wrongchoice{non}
    \end{choices}
  \end{question}}
"""

FRACTIONS_TEX = r"""\element{fractions}{
  \begin{question}{frac-01}
    Calculer $\frac12+\frac13$.
    \begin{choices}
      \correctchoice{$\frac56$}
      \wrongchoice{$\frac25$}
    \end{choices}
  \end{question}}
"""

# Organisation par matière / domaine (niveaux portés par les tags)
SUBJECT_FIRST_TEX = r"""% niveaux: Terminale, 1ère
\element{suites}{
  \begin{question}{suites-01}
    % skill: Suites arithmétiques
    % diff: 1
    Une suite arithmétique de raison 2 et de premier terme 1 vaut au rang 3 :
    \begin{choices}
      \correctchoice{7}
      \wrongchoice{6}
    \end{choices}
  \end{question}}

\element{suites}{
  \begin{question}{suites-02}
    % niveaux: Terminale
    Limite de $1/n$ :
    \begin{choices}
      \correctchoice{0}
      \wrongchoice{1}
    \end{choices}
  \end{question}}
"""

DOMAIN_TEX = r"""% niveaux: 2nde
\element{probas}{
  \begin{question}{proba-01}
    Probabilité d'obtenir pile :
    \begin{choices}
      \correctchoice{$\frac12$}
      \wrongchoice{$\frac13$}
    \end{choices}
  \end{question}}
"""


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    base = tmp_path / "espace"
    bank = base / "banque"
    _write(bank / "2nde" / "maths" / "calcul.tex", CALC_TEX)
    _write(bank / "2nde" / "maths" / "fractions.tex", FRACTIONS_TEX)
    _write(bank / "2nde" / "maths" / "snippets" / "ignore.tex", FRACTIONS_TEX)
    _write(bank / "1ere" / "maths" / "calcul.tex", NATIVE_1ERE_TEX)
    (bank / "Terminale").mkdir()
    return base


@pytest.fixture
def mixed_workspace(workspace: Path) -> Path:
    bank = workspace / "banque"
    _write(bank / "mathematiques" / "suites.tex", SUBJECT_FIRST_TEX)
    _write(bank / "mathematiques" / "probabilites" / "probas.tex", DOMAIN_TEX)
    return workspace


def _db(base: Path) -> studio_db.StudioDB:
    db = studio_db.open_db(base)
    assert db is not None
    return db


def _entries_signature(entries) -> list[tuple]:
    return [(e.block, e.home, e.header) for e in entries]


# --------------------------------------------------------------------------- emplacement & ouverture


def test_db_path_in_workspace_and_never_in_repo(tmp_path: Path) -> None:
    assert studio_db_path(tmp_path) == tmp_path.resolve() / STUDIO_DB_FILENAME
    legacy = studio_db_path(code_root())
    assert not legacy.is_relative_to(code_root())
    assert legacy.name.startswith("studio-") and legacy.suffix == ".db"


def test_open_db_creates_schema_in_tmp(workspace: Path) -> None:
    db = _db(workspace)
    assert db.path == workspace.resolve() / "studio.db"
    with sqlite3.connect(db.path) as conn:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        version = conn.execute("PRAGMA user_version").fetchone()[0]
    assert {"questions", "bank_files", "classes", "students", "evaluations", "eval_questions",
            "student_answers", "skills_mastery"} <= tables
    assert version == studio_db.SCHEMA_VERSION


def test_open_db_disabled_or_missing_workspace(tmp_path: Path, monkeypatch) -> None:
    assert studio_db.open_db(tmp_path / "absent") is None
    assert studio_db.open_db(None) is None
    monkeypatch.setenv(studio_db.DISABLE_ENV, "0")
    assert studio_db.open_db(tmp_path) is None
    assert not (tmp_path / "studio.db").exists()


def test_corrupted_db_is_rebuilt(workspace: Path) -> None:
    (workspace / "studio.db").write_bytes(b"ceci n'est pas une base SQLite" * 100)
    db = _db(workspace)
    stats = db.refresh_bank(workspace / "banque")
    assert stats["added"] == 3
    assert db.bank_stats()["questions"] == 6


def test_outdated_schema_is_recreated(workspace: Path) -> None:
    db = _db(workspace)
    db.refresh_bank(workspace / "banque")
    with sqlite3.connect(db.path) as conn:
        conn.execute("PRAGMA user_version = 0")
    db = _db(workspace)
    assert db.bank_stats()["files"] == 0  # index vidé puis…
    assert db.refresh_bank(workspace / "banque")["added"] == 3  # …reconstruit


# --------------------------------------------------------------------------- rôle 1 : index banque


def test_refresh_bank_is_incremental(workspace: Path) -> None:
    bank = workspace / "banque"
    db = _db(workspace)
    assert db.refresh_bank(bank) == {"added": 3, "updated": 0, "removed": 0}
    assert db.refresh_bank(bank) == {"added": 0, "updated": 0, "removed": 0}

    calc = bank / "2nde" / "maths" / "calcul.tex"
    calc.write_text(CALC_TEX.replace("Factoriser", "Factoriser complètement"), encoding="utf-8")
    assert db.refresh_bank(bank) == {"added": 0, "updated": 1, "removed": 0}
    assert "complètement" in db.query_questions(theme="calcul", subject="maths", level="2nde")[1]["preview_text"]

    (bank / "2nde" / "maths" / "fractions.tex").unlink()
    assert db.refresh_bank(bank) == {"added": 0, "updated": 0, "removed": 1}
    assert not db.query_questions(theme="fractions")


def test_index_columns_and_tags(workspace: Path) -> None:
    db = _db(workspace)
    db.refresh_bank(workspace / "banque")
    rows = {r["qid"]: r for r in db.query_questions(subject="maths", dynamic=False)}
    assert set(rows) == {"calc-01", "calc-02", "calc-03", "frac-01", "calc-1ere-01"}

    c1 = rows["calc-01"]
    assert c1["level_home"] == "2nde" and c1["layout"] == "level" and c1["theme"] == "calcul"
    assert c1["skill_id"] == "skill-developper-une-expression"
    assert c1["skill_label"] == "Développer une expression"
    assert c1["diff"] == "2"  # tag d'en-tête
    assert c1["levels"] == ["2nde", "1ere"]
    assert c1["answer_format"] in {"qcm", "both"}
    assert c1["multiple"] is False and c1["dynamic"] is False
    assert c1["source_path"].endswith("2nde/maths/calcul.tex")

    c2 = rows["calc-02"]
    assert c2["diff"] == "3" and c2["answer_format"] == "short"  # tags de la question prioritaires
    assert c2["levels"] == ["2nde"] and c2["compatible_short"] is True
    assert rows["calc-03"]["multiple"] is True
    # Sans tag skill : identifiant normalisé, libellé dérivé du titre du thème
    assert rows["frac-01"]["skill_id"] == "frac-01"
    # Les snippets ne sont jamais indexés
    assert all("snippets" not in r["source_path"] for r in rows.values())


def test_query_questions_multi_criteria(workspace: Path) -> None:
    db = _db(workspace)
    db.refresh_bank(workspace / "banque")
    ids = lambda **kw: [r["qid"] for r in db.query_questions(dynamic=False, **kw)]  # noqa: E731

    # Niveau : origine OU tag « % niveaux: » (calc-01 et calc-03 partagées en 1ère, pas calc-02)
    assert ids(level="1ère", subject="maths") == ["calc-1ere-01", "calc-01", "calc-01", "calc-03"]
    assert ids(level="2nde", theme="calcul") == ["calc-01", "calc-02", "calc-03"]
    assert ids(skill="Développer une expression") == ["calc-01", "calc-03"]
    assert ids(skill="skill-developper-une-expression", multiple=True) == ["calc-03"]
    assert ids(diff="3") == ["calc-02"]
    assert "calc-03" not in ids(answer_format="short")
    assert ids(text="Factoriser") == ["calc-02"]
    assert ids(theme="calcul", level="2nde", exclude_qids=["calc-01-A"]) == ["calc-01", "calc-02", "calc-03"]
    assert ids(theme="calcul", level="2nde", exclude_qids=["calc-01"]) == ["calc-02", "calc-03"]
    with pytest.raises(ValueError):
        db.query_questions(answer_format="pdf")


def test_dynamic_generators_are_indexed(workspace: Path) -> None:
    db = _db(workspace)
    db.refresh_bank(workspace / "banque")
    dyn = db.query_questions(dynamic=True, limit=5)
    assert dyn and all(r["qid"].startswith("dyn-") and r["dynamic"] for r in dyn)
    assert db.bank_stats()["dynamic"] >= len(dyn)


def test_theme_entries_parity_with_files(mixed_workspace: Path) -> None:
    bank = mixed_workspace / "banque"
    db = _db(mixed_workspace)
    db.refresh_bank(bank)
    for level in ("2nde", "1ere", "Terminale", "1ère"):
        for subject in ("maths", "mathematiques"):
            for theme in ("calcul", "fractions", "suites", "probas", "absent"):
                expected = bank_levels.theme_entries(bank, level, subject, theme)
                got = db.theme_entries(level, subject, theme)
                assert _entries_signature(got) == _entries_signature(expected), (level, subject, theme)
            assert db.theme_names(level, subject) == bank_levels.theme_names(bank, level, subject)
        assert db.shared_subjects(bank, level) == bank_levels.shared_subjects(bank, level)


def test_native_duplicate_qid_wins_in_index(workspace: Path) -> None:
    db = _db(workspace)
    db.refresh_bank(workspace / "banque")
    entries = db.theme_entries("1ere", "maths", "calcul")
    assert [(e.qid, e.home) for e in entries] == [("calc-1ere-01", "1ere"), ("calc-01", "1ere"), ("calc-03", "2nde")]


# --------------------------------------------------------------------------- organisation par matière


def test_classification_of_bank_paths(mixed_workspace: Path) -> None:
    bank = mixed_workspace / "banque"
    assert bank_levels.is_level_name("1ère") and bank_levels.is_level_name("Terminale")
    assert bank_levels.is_level_name("3eme") and not bank_levels.is_level_name("maths")
    assert bank_levels.is_subject_root(bank / "mathematiques")
    assert not bank_levels.is_subject_root(bank / "2nde")
    assert bank_levels.level_dirs(bank) == ["1ere", "2nde", "Terminale"]
    cls = bank_levels.classify_bank_file(bank, bank / "mathematiques" / "probabilites" / "probas.tex")
    assert cls == {"layout": "subject", "level_home": "", "subject": "mathematiques",
                   "domain": "probabilites", "theme": "probas"}
    assert bank_levels.classify_bank_file(bank, bank / "2nde" / "maths" / "calcul.tex")["layout"] == "level"
    assert bank_levels.subject_first_levels(bank) == ["1ere", "2nde", "Terminale"]


def test_subject_first_bank_in_conception(mixed_workspace: Path) -> None:
    base = mixed_workspace
    assert svc.list_levels(base) == ["1ere", "2nde", "Terminale"]  # « mathematiques » n'est pas un niveau
    assert "mathematiques" in svc.list_subjects(base, "Terminale")
    themes = {t["id"]: t["question_count"] for t in svc.list_themes(base, "Terminale", "mathematiques")}
    assert themes == {"suites": 2}
    themes_1ere = {t["id"]: t["question_count"] for t in svc.list_themes(base, "1ere", "mathematiques")}
    assert themes_1ere == {"suites": 1}
    qs = svc.list_questions(base, "1ere", "mathematiques", "suites")
    assert [q["id"] for q in qs] == ["suites-01"]
    assert qs[0]["shared_from"] is None and qs[0]["levels"] == ["Terminale", "1ère"]
    # Domaine (sous-dossier) : visible dans le thème homonyme du niveau tagué
    assert [q["id"] for q in svc.list_questions(base, "2nde", "mathematiques", "probas")] == ["proba-01"]
    # Génération : le moteur LaTeX passe par bank_levels.theme_blocks
    assert [b for b, _h in bank_levels.theme_blocks(base / "banque", "Terminale", "mathematiques", "suites")]
    selection = svc.resolve_selection(base, "Terminale", "mathematiques", [{"theme": "suites", "id": "suites-02"}])
    assert list(selection) == ["suites"]


def test_reclassification_triggers_reindex(workspace: Path) -> None:
    bank = workspace / "banque"
    _write(bank / "geom" / "angles" / "angles.tex", DOMAIN_TEX.replace("probas", "angles"))
    db = _db(workspace)
    db.refresh_bank(bank)
    # « geom » sans .tex direct ni nom connu : arborescence historique (niveau « geom »)
    assert db.query_questions(theme="angles")[0]["layout"] == "level"
    _write(bank / "geom" / "intro.tex", "% niveaux: 2nde\n")
    stats = db.refresh_bank(bank)
    assert stats["updated"] == 1 and stats["added"] == 1
    row = db.query_questions(theme="angles")[0]
    assert row["layout"] == "subject" and row["subject"] == "geom" and row["domain"] == "angles"


# --------------------------------------------------------------------------- conception : parité DB / fichiers


def _conception_snapshot(base: Path) -> dict:
    out: dict = {"levels": svc.list_levels(base)}
    for level in out["levels"]:
        for subject in svc.list_subjects(base, level):
            out[(level, subject)] = svc.list_themes(base, level, subject)
            for theme in out[(level, subject)]:
                for fmt in ("qcm", "short"):
                    out[(level, subject, theme["id"], fmt)] = svc.list_questions(base, level, subject, theme["id"], fmt)
    return out


def test_conception_identical_with_and_without_index(mixed_workspace: Path, monkeypatch) -> None:
    with_index = _conception_snapshot(mixed_workspace)
    assert (mixed_workspace / "studio.db").is_file()
    monkeypatch.setenv(studio_db.DISABLE_ENV, "0")
    without_index = _conception_snapshot(mixed_workspace)
    assert with_index == without_index


def test_conception_falls_back_when_index_breaks(workspace: Path, monkeypatch) -> None:
    expected = svc.list_questions(workspace, "2nde", "maths", "calcul")

    def boom(self, *args, **kwargs):
        raise sqlite3.OperationalError("disque plein")

    monkeypatch.setattr(studio_db.StudioDB, "theme_entries", boom)
    assert svc.list_questions(workspace, "2nde", "maths", "calcul") == expected
    monkeypatch.setattr(studio_db.StudioDB, "refresh_bank", boom)
    assert svc.list_questions(workspace, "2nde", "maths", "calcul") == expected
    with pytest.raises(svc.ConceptionError):
        svc.list_questions(workspace, "2nde", "maths", "inconnu")


def test_list_questions_sees_new_file_immediately(workspace: Path) -> None:
    assert [q["id"] for q in svc.list_questions(workspace, "2nde", "maths", "fractions")] == ["frac-01"]
    block = FRACTIONS_TEX.replace("frac-01", "frac-02")
    svc.save_generated_question(workspace, "2nde", "maths", "fractions", block.strip())
    assert [q["id"] for q in svc.list_questions(workspace, "2nde", "maths", "fractions")] == ["frac-01", "frac-02"]


# --------------------------------------------------------------------------- rôle 2 : activité


ANSWER_KEY = {
    "calc-01": {"qid": "calc-01", "theme": "calcul", "prompt": "Développer", "correct": ["A"]},
    "frac-01": {"qid": "frac-01", "theme": "fractions", "text": "Somme de fractions", "correct": ["A"]},
}


def _scores(points: dict[str, dict[str, float]]) -> dict:
    out = {}
    for sid, qs in points.items():
        total = sum(qs.values())
        out[sid] = {
            "student_id": sid,
            "grade": total * 10,
            "grade_max": 20.0,
            "note_20": total * 10,
            "questions": {q: {"points": p, "max": 1.0} for q, p in qs.items()},
        }
    out["copie-x"] = {"student_id": "UNMATCHED", "grade": 0, "grade_max": 20, "questions": {"calc-01": {"points": 1}}}
    return out


def _make_eval(base: Path, classe: str, folder: str, date: str, scores: dict | None, ak: dict | None = None) -> Path:
    roster = "id,nom,prenom\n1,DUPONT,Alice\n2,MARTIN,Bruno\n3,CURIE,Chloé\n"
    _write(base / "data" / "classes" / f"{classe}.csv", roster)
    ev = base / "evaluations" / classe / folder
    _write(ev / "meta.json", json.dumps({"classe": classe, "subject": "maths", "date": date, "level": "2nde"}))
    _write(ev / "students.csv", roster)
    _write(ev / "answer_key.json", json.dumps(ak if ak is not None else ANSWER_KEY))
    if scores is not None:
        save_session(str(ev), {"scan_results": {}, "all_scores": scores}, prune=True)
    return ev


@pytest.fixture
def activity(workspace: Path) -> Path:
    _make_eval(workspace, "2A", "2026-10-01_ds1", "2026-10-01",
               _scores({"1": {"calc-01": 1, "frac-01": 1}, "2": {"calc-01": 1, "frac-01": 0}}))
    _make_eval(workspace, "2A", "2026-11-01_ds2", "2026-11-01",
               _scores({"1": {"calc-01-A": 1, "frac-01": 0}, "3": {"calc-01-B": 0, "frac-01": 1}}))
    _make_eval(workspace, "2A", "2026-12-01_ds3", "2026-12-01", None,
               {"calc-02": {"theme": "calcul", "prompt": "Factoriser"}})
    _make_eval(workspace, "2B", "2026-11-15_ds1", "2026-11-15", _scores({"1": {"frac-01": 1}}),
               {"frac-01": ANSWER_KEY["frac-01"]})
    return workspace


def _all_tracking(base: Path, classe: str) -> dict:
    skills = tracker.collect_class_skills_tracking(str(base), classe)
    latest = tracker.collect_class_skills_tracking(str(base), classe, eval_name="latest")
    return {
        "classes": tracker.list_tracked_classes(str(base)),
        "tracking": tracker.collect_class_tracking(str(base), classe),
        "tracking_maths": tracker.collect_class_tracking(str(base), classe, subject_filter="maths"),
        "skills": {k: v for k, v in skills.items() if k != "matrix"},
        "matrix": skills["matrix"],
        "latest": {k: v for k, v in latest.items() if k != "matrix"},
        "questions": tracker.collect_class_questions_tracking(str(base), classe),
        "scored": [(ev["name"], sorted(st["all_scores"])) for ev, st in tracker.list_scored_evaluations(str(base), classe)],
    }


def _assert_same_tracking(a: dict, b: dict) -> None:
    matrix_a, matrix_b = a.pop("matrix"), b.pop("matrix")
    assert np.array_equal(matrix_a, matrix_b, equal_nan=True)
    assert a == b


def test_tracking_parity_db_vs_files(activity: Path, monkeypatch) -> None:
    via_db = _all_tracking(activity, "2A")
    assert (activity / "studio.db").is_file()
    monkeypatch.setenv(studio_db.DISABLE_ENV, "0")
    via_files = _all_tracking(activity, "2A")
    _assert_same_tracking(via_db, via_files)
    assert via_db["classes"] == ["2A", "2B"]
    assert [e["name"] for e in via_db["tracking"]["evaluations"]] == ["2026-10-01_ds1", "2026-11-01_ds2"]
    assert {q["qid"] for q in via_db["questions"]["questions"]} == {"calc-01", "frac-01", "calc-02"}


def test_tracking_uses_index_without_rereading_json(activity: Path, monkeypatch) -> None:
    tracker.collect_class_tracking(str(activity), "2A")  # synchronisation initiale
    expected = _all_tracking(activity, "2A")

    def forbidden(*args, **kwargs):
        raise AssertionError("les JSON ne doivent pas être relus quand rien n'a changé")

    monkeypatch.setattr(tracker, "load_scores", forbidden)
    monkeypatch.setattr(tracker, "list_evaluations", forbidden)
    monkeypatch.setattr("core.session_store.load_scores", forbidden)
    _assert_same_tracking(_all_tracking(activity, "2A"), expected)


def test_sync_is_incremental(activity: Path) -> None:
    db = _db(activity)
    assert db.sync_evaluations(activity) == {"added": 4, "updated": 0, "removed": 0}
    assert db.sync_evaluations(activity) == {"added": 0, "updated": 0, "removed": 0}

    ev = activity / "evaluations" / "2A" / "2026-12-01_ds3"
    save_session(str(ev), {"scan_results": {}, "all_scores": _scores({"2": {"calc-02": 1}})}, prune=True)
    assert db.sync_evaluations(activity) == {"added": 0, "updated": 1, "removed": 0}
    assert db.eval_store("2A/2026-12-01_ds3")["all_scores"]["2"]["questions"] == {"calc-02": {"points": 1.0, "max": 1.0}}

    import shutil

    shutil.rmtree(activity / "evaluations" / "2B")
    assert db.sync_evaluations(activity) == {"added": 0, "updated": 0, "removed": 1}
    assert db.tracked_classes() == ["2A"]


def test_tracking_reflects_changes_after_sync(activity: Path) -> None:
    before = tracker.collect_class_tracking(str(activity), "2A")
    assert len(before["evaluations"]) == 2
    ev = activity / "evaluations" / "2A" / "2026-12-01_ds3"
    save_session(str(ev), {"scan_results": {}, "all_scores": _scores({"2": {"calc-02": 1}})}, prune=True)
    after = tracker.collect_class_tracking(str(activity), "2A")
    assert [e["name"] for e in after["evaluations"]][-1] == "2026-12-01_ds3"


def test_evaluation_files_are_never_modified(activity: Path) -> None:
    def snapshot() -> dict[str, tuple[int, int]]:
        root = activity / "evaluations"
        return {
            os.fspath(p.relative_to(root)): (p.stat().st_mtime_ns, p.stat().st_size)
            for p in root.rglob("*")
            if p.is_file()
        }

    before = snapshot()
    _all_tracking(activity, "2A")
    svc.asked_qids(activity, "2A")
    assert snapshot() == before


def test_activity_tables_content(activity: Path) -> None:
    db = _db(activity)
    db.sync_evaluations(activity)
    evals = db.evaluations("2A")
    assert [e["name"] for e in evals] == ["2026-10-01_ds1", "2026-11-01_ds2", "2026-12-01_ds3"]
    assert [e["scored"] for e in evals] == [True, True, False]
    assert evals[0]["meta"]["level"] == "2nde"
    records = db.eval_records("2A/2026-10-01_ds1")
    assert records["1"]["note_20"] == 20.0 and records["3"]["absent"] is True
    assert db.eval_answer_key("2A/2026-10-01_ds1") == {
        "calc-01": {"theme": "calcul", "prompt": "Développer"},
        "frac-01": {"theme": "fractions", "text": "Somme de fractions"},
    }
    assert [s["id"] for s in db.students("2A")] == ["3", "1", "2"]  # CURIE, DUPONT, MARTIN


def test_asked_qids_and_exclusion(activity: Path) -> None:
    asked = svc.asked_qids(activity, "2A")
    assert {"calc-01", "calc-01-A", "calc-01-B", "frac-01", "calc-02"} <= asked
    # La copie « UNMATCHED » (calc-01) n'est rattachée à aucun élève : ignorée, comme dans le suivi
    assert svc.asked_qids(activity, "2B") == {"frac-01"}

    db = _db(activity)
    db.refresh_bank(activity / "banque")
    db.sync_evaluations(activity)
    remaining = [r["qid"] for r in db.query_questions(level="2nde", subject="maths", exclude_class="2A")]
    assert "calc-01" not in remaining and "calc-02" not in remaining and "frac-01" not in remaining
    assert "calc-03" in remaining

    picked = svc.pick_random_questions(
        activity, "2nde", "maths", {"calcul": 3, "fractions": 1}, bank_source="static", seed=1, exclude_class="2A"
    )
    assert [q["id"] for q in picked] == ["calc-03"]


def test_asked_qids_fallback_without_index(activity: Path, monkeypatch) -> None:
    with_index = svc.asked_qids(activity, "2A")
    monkeypatch.setenv(studio_db.DISABLE_ENV, "off")
    assert svc.asked_qids(activity, "2A") == with_index


def test_tracker_falls_back_when_sync_fails(activity: Path, monkeypatch) -> None:
    monkeypatch.setenv(studio_db.DISABLE_ENV, "0")
    expected = _all_tracking(activity, "2A")
    monkeypatch.delenv(studio_db.DISABLE_ENV)

    def boom(self, base_dir):
        raise sqlite3.OperationalError("base verrouillée")

    monkeypatch.setattr(studio_db.StudioDB, "sync_evaluations", boom)
    _assert_same_tracking(_all_tracking(activity, "2A"), expected)


def test_tracker_falls_back_when_query_fails(activity: Path, monkeypatch) -> None:
    expected = _all_tracking(activity, "2A")

    def boom(self, eval_id):
        raise sqlite3.DatabaseError("page corrompue")

    monkeypatch.setattr(studio_db.StudioDB, "eval_store", boom)
    _assert_same_tracking(_all_tracking(activity, "2A"), expected)


def test_skills_mastery_aggregate(activity: Path) -> None:
    db = _db(activity)
    db.refresh_bank(activity / "banque")
    db.sync_evaluations(activity)
    rows = {(r["sid"], r["skill_id"]): r for r in db.skills_mastery("2A")}
    dev = rows[("1", "skill-developper-une-expression")]  # calc-01 + calc-01-A : 2/2
    assert (dev["pts"], dev["max"], dev["attempts"], dev["rate"]) == (2.0, 2.0, 2, 100.0)
    assert dev["skill_label"] == "Développer une expression"
    assert rows[("3", "skill-developper-une-expression")]["rate"] == 0.0
    assert not any(sid == "UNMATCHED" for sid, _ in rows)


def test_workspace_change_resets_activity(activity: Path, tmp_path: Path) -> None:
    db = _db(activity)
    db.sync_evaluations(activity)
    other = tmp_path / "autre"
    _make_eval(other, "1B", "2026-09-01_ds", "2026-09-01", _scores({"1": {"frac-01": 1}}))
    db.sync_evaluations(other)  # même fichier de base, autre racine evaluations/ : réinitialisation
    assert db.tracked_classes() == ["1B"]


# --------------------------------------------------------------------------- recherche (service + API)


def test_search_questions_service(activity: Path) -> None:
    found = svc.search_questions(activity, level="2nde", subject="maths", skill="Développer une expression")
    assert [q["qid"] for q in found] == ["calc-01", "calc-03"]
    assert [q["qid"] for q in svc.search_questions(activity, theme="calcul", exclude_class="2A")] == [
        "calc-1ere-01",  # jamais posée à la 2A
        "calc-03",
    ]
    assert [q["qid"] for q in svc.search_questions(activity, level="2nde", theme="calcul", exclude_class="2A")] == [
        "calc-03"
    ]
    with pytest.raises(svc.ConceptionError):
        svc.search_questions(activity, level="../etc")
    with pytest.raises(svc.ConceptionError):
        svc.search_questions(activity, limit=0)


def test_search_questions_api(activity: Path, tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from web import security
    from web.app import create_app

    token = "jeton-studio-db"
    app = create_app(base_dir=activity, session_token=token, allow_testserver=True, preview_dir=tmp_path / "apercus")
    with TestClient(app, headers={security.TOKEN_HEADER: token}) as client:
        resp = client.get("/api/conception/recherche", params={"subject": "maths", "diff": "3"})
        assert resp.status_code == 200
        assert [q["qid"] for q in resp.json()["questions"]] == ["calc-02"]
        resp = client.post(
            "/api/conception/tirage",
            json={"level": "2nde", "subject": "maths", "theme_counts": {"calcul": 3}, "bank_source": "static",
                  "exclude_class": "2A"},
        )
        assert resp.status_code == 200
        assert [q["id"] for q in resp.json()["questions"]] == ["calc-03"]
        assert client.get("/api/conception/recherche", params={"level": "a/b"}).status_code == 400


def test_repository_untouched() -> None:
    assert not (REPO / STUDIO_DB_FILENAME).exists()
