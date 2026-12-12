# SPDX-License-Identifier: AGPL-3.0-or-later
"""Remédiation différenciée : sélection d'exercices, groupes de besoins, lot PDF et option IA.

Tout se passe dans ``tmp_path`` (banque, évaluations et classes factices) ; les compilations
LaTeX et les appels d'IA sont remplacés par des doubles de test.
"""

from __future__ import annotations

import json
import sys
import time
import zipfile
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from fastapi.testclient import TestClient

from core import remediation_generator as rgen
from core import remediation_groups as rg
from core.session_store import save_session
from core.student_tracker import collect_class_skills_tracking
from web.app import create_app

TOKEN = "test-remediation-groups"
CLASSE = "1NSI"
FAKE_PDF = b"%PDF-1.4\n% faux PDF\n%%EOF\n"
ROSTER = "id,nom,prenom\n1,DUPONT,Alice\n2,MARTIN,Bruno\n3,CURIE,Chloe\n4,BERNARD,David\n"


def _q(qid: str, body: str, skill: str = "") -> str:
    tag = f"    % skill: {skill}\n" if skill else ""
    return (
        "\\element{THEME}{\n"
        f"  \\begin{{question}}{{{qid}}}\n{tag}    {body}\n"
        "    \\begin{choices}\n      \\correctchoice{A}\n      \\wrongchoice{B}\n    \\end{choices}\n"
        "  \\end{question}}\n"
    )


def _write_theme(path: Path, theme: str, blocks: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(b.replace("THEME", theme) for b in blocks), encoding="utf-8")


def _build_bank(base: Path) -> Path:
    bank = base / "banque"
    _write_theme(
        bank / "1ere" / "nsi" / "nsi-dict.tex",
        "nsi-dict",
        [
            _q("nsi-dict-01", "Accès à une clé.", "Dictionnaires"),
            _q("nsi-dict-02", "Ajout d'une clé.", "Dictionnaires"),
            _q("nsi-dict-03", "Parcours des clés.", "Dictionnaires"),
            _q("nsi-dict-04", "Que renvoie ce code ? \\codeSNT{nsi-dict-21}", "Dictionnaires"),
        ],
    )
    _write_theme(
        bank / "1ere" / "nsi" / "nsi-listes.tex",
        "nsi-listes",
        [
            _q("nsi-list-01", "Indice d'un élément.", "Listes"),
            _q("nsi-list-02", "Longueur d'une liste.", "Listes"),
            _q("nsi-list-03", "Ajout en fin de liste.", "Listes"),
        ],
    )
    (bank / "1ere" / "nsi" / "snippets").mkdir(parents=True, exist_ok=True)
    (bank / "1ere" / "nsi" / "snippets" / "nsi-dict-21.py").write_text("d = {'a': 1}\nprint(d['a'])\n", encoding="utf-8")
    # Même tag en SNT 2nde : ne doit JAMAIS être mélangé à une remédiation de 1ère NSI
    _write_theme(
        bank / "2nde" / "snt" / "snt-python.tex",
        "snt-python",
        [_q(f"snt-py-0{i}", f"Question SNT {i}.", "Dictionnaires") for i in range(1, 4)],
    )
    rgen.clear_bank_cache()
    return bank


def _scores(spec: dict[str, dict[str, float]]) -> dict[str, Any]:
    out = {}
    for sid, questions in spec.items():
        out[sid] = {
            "student_id": sid,
            "score": sum(questions.values()),
            "max_score": float(len(questions)),
            "questions": {qid: {"points": pts, "max": 1.0} for qid, pts in questions.items()},
        }
    return out


def _build_evaluations(base: Path) -> dict[str, Path]:
    classes_dir = base / "data" / "classes"
    classes_dir.mkdir(parents=True, exist_ok=True)
    (classes_dir / f"{CLASSE}.csv").write_text(ROSTER, encoding="utf-8")
    specs = [
        (
            "2026-11-10_ds1",
            "2026-11-10",
            _scores(
                {
                    "1": {"nsi-dict-01": 1.0, "nsi-list-01": 1.0},
                    "2": {"nsi-dict-01": 0.0, "nsi-list-01": 1.0},
                    "3": {"nsi-dict-01": 1.0, "nsi-list-01": 1.0},
                    "4": {"nsi-dict-01": 0.0, "nsi-list-01": 0.0},
                }
            ),
        ),
        (
            "2026-12-01_ds2",
            "2026-12-01",
            _scores(
                {
                    "1": {"nsi-dict-02": 1.0, "nsi-list-02-A": 1.0},
                    "2": {"nsi-dict-02": 0.0, "nsi-list-02-A": 1.0},
                    "3": {"nsi-dict-02": 1.0, "nsi-list-02-A": 0.5},
                }
            ),
        ),
    ]
    dirs = {}
    for folder, date_str, scores in specs:
        ev_dir = base / "evaluations" / CLASSE / folder
        ev_dir.mkdir(parents=True, exist_ok=True)
        (ev_dir / "meta.json").write_text(
            json.dumps({"classe": CLASSE, "subject": "nsi", "level": "1ere", "date": date_str}), encoding="utf-8"
        )
        (ev_dir / "students.csv").write_text(ROSTER, encoding="utf-8")
        qids = sorted({q for sc in scores.values() for q in sc["questions"]})
        (ev_dir / "source.tex").write_text(
            "\\def\\shortanswermode{0}\n"
            + "".join(
                _q(q, f"Énoncé de {q} avec $x = 2$.").replace("THEME", "nsi-dict" if "dict" in q else "nsi-listes")
                for q in qids
            ),
            encoding="utf-8",
        )
        save_session(str(ev_dir), {"scan_results": {}, "all_scores": scores, "answer_key": {}}, prune=True)
        dirs[folder] = ev_dir
    return dirs


@pytest.fixture
def workspace(tmp_path: Path) -> dict[str, Any]:
    bank = _build_bank(tmp_path)
    evals = _build_evaluations(tmp_path)
    return {"base": tmp_path, "bank": bank, "evals": evals}


DICT = "skill-dictionnaires"
LISTES = "skill-listes"


# --------------------------------------------------------------------------- sélection d'exercices


def test_level_and_subject_filter_never_mix_levels(workspace) -> None:
    items = rgen._select_remediation_items(
        str(workspace["base"]),
        [{"skill_id": DICT, "theme": "nsi-dict"}],
        nb_questions=10,
        subject="nsi",
        level="1ere",
        seed=1,
    )
    qids = {it["qid"] for it in items}
    assert qids and all(q.startswith("nsi-dict-") for q in qids)
    # Sans filtre de niveau l'ancien comportement mélangeait 2nde SNT et 1ère NSI
    items_snt = rgen._select_remediation_items(
        str(workspace["base"]), [{"skill_id": DICT}], nb_questions=10, subject="snt", level="2nde", seed=1
    )
    assert {it["qid"] for it in items_snt} == {"snt-py-01", "snt-py-02", "snt-py-03"}


def test_seen_questions_are_excluded(workspace) -> None:
    items = rgen._select_remediation_items(
        str(workspace["base"]),
        [{"skill_id": DICT, "theme": "nsi-dict", "qids": ["nsi-dict-02"]}],
        nb_questions=10,
        subject="nsi",
        level="1ere",
        exclude_qids=["nsi-dict-01", "nsi-dict-02-A"],
        seed=3,
    )
    qids = [it["qid"] for it in items]
    assert "nsi-dict-01" not in qids and "nsi-dict-02" not in qids
    assert sorted(qids) == ["nsi-dict-03", "nsi-dict-04"]


def test_nsi_snippet_gets_absolute_snippetpath(workspace) -> None:
    items = rgen._select_remediation_items(
        str(workspace["base"]),
        [{"skill_id": DICT, "theme": "nsi-dict"}],
        nb_questions=10,
        subject="nsi",
        level="1ere",
        seed=2,
    )
    by_qid = {it["qid"]: it for it in items}
    snippet_dir = str(workspace["bank"] / "1ere" / "nsi" / "snippets").replace("\\", "/")
    assert by_qid["nsi-dict-04"]["block"].startswith(f"\\renewcommand{{\\snippetpath}}{{{snippet_dir}}}")
    assert "\\renewcommand" not in by_qid["nsi-dict-03"]["block"]
    assert "[code]" in by_qid["nsi-dict-04"]["preview"]


def test_repetitions_limited_per_skill(workspace) -> None:
    items = rgen._select_remediation_items(
        str(workspace["base"]),
        [{"skill_id": DICT, "theme": "nsi-dict"}, {"skill_id": LISTES, "theme": "nsi-listes"}],
        nb_questions=4,
        subject="nsi",
        level="1ere",
        seed=5,
    )
    counts: dict[str, int] = {}
    for it in items:
        counts[it["skill_id"]] = counts.get(it["skill_id"], 0) + 1
    assert counts == {DICT: 2, LISTES: 2}


def test_dynamic_generators_respect_level_and_subject() -> None:
    assert rgen._dynamic_templates("1ere", "nsi") == []
    assert rgen._dynamic_templates("2nde", "snt") == []
    maths = rgen._dynamic_templates("2nde", "maths")
    assert maths and all("2nde" in t.levels and t.subject == "maths" for t in maths)
    assert {t.domain for t in maths} == {"automatismes"}
    # Ancien nom de « matière » : alias du domaine des maths
    assert [t.id for t in rgen._dynamic_templates("2nde", "automatismes")] == [t.id for t in maths]
    assert rgen._dynamic_templates("Terminale", "maths") == []
    tpl = maths[0]
    assert rgen._template_allowed(tpl, "2nde", "maths") is True
    assert rgen._template_allowed(tpl, "Terminale", "maths") is False
    assert rgen._template_allowed(tpl, "2nde", "nsi") is False


def test_escape_tex_handles_specials() -> None:
    out = rgen._escape_tex("Taux → CM & 50% {x}_1 #2 ≤")
    assert r"$\rightarrow$" in out and r"\&" in out and r"\%" in out
    assert r"\{x\}" in out and r"\_" in out and r"\#" in out and r"$\leq$" in out


def test_bank_index_cache_invalidated_on_change(workspace) -> None:
    root = str(workspace["bank"])
    first = rgen._index_bank(root)
    assert rgen._index_bank(root) is first  # cache
    path = workspace["bank"] / "1ere" / "nsi" / "nsi-listes.tex"
    path.write_text(path.read_text(encoding="utf-8") + _q("nsi-list-09", "Nouvelle.", "Listes").replace("THEME", "nsi-listes"),
                    encoding="utf-8")
    second = rgen._index_bank(root)
    assert second is not first
    assert "nsi-list-09" in {e["qid"] for e in second}


def _fake_compile(calls: list[list[str]]):
    def fake_run(cmd, cwd, timeout=None, env=None):
        calls.append(list(cmd))
        stem = Path(cmd[-1]).stem
        (Path(cwd) / f"{stem}.pdf").write_bytes(FAKE_PDF)
        return 0, "", ""

    return fake_run


def test_sheet_compilation_hardened_and_unique_names(workspace, monkeypatch) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr("core.compiler.run_latex_compilation", _fake_compile(calls))
    eval_dir = workspace["evals"]["2026-12-01_ds2"]
    args = (str(workspace["base"]), str(eval_dir), CLASSE, "nsi", [{"skill_id": DICT, "theme": "nsi-dict"}])
    r1 = rgen.generate_remediation_sheet(*args, nb_questions=2)
    r2 = rgen.generate_remediation_sheet(*args, nb_questions=2)
    assert r1["pdf"] != r2["pdf"]
    assert Path(r1["pdf"]).is_file() and Path(r1["corrige_pdf"]).name.endswith("_corrige.pdf")
    assert all("-no-shell-escape" in c and "-halt-on-error" in c for c in calls)


def test_sheet_compilation_error_reported(workspace, monkeypatch) -> None:
    monkeypatch.setattr("core.compiler.run_latex_compilation", lambda *a, **k: (1, "! Undefined control sequence.", ""))
    with pytest.raises(RuntimeError, match="Échec compilation"):
        rgen.generate_remediation_sheet(
            str(workspace["base"]), str(workspace["evals"]["2026-12-01_ds2"]), CLASSE, "nsi",
            [{"skill_id": DICT, "theme": "nsi-dict"}], nb_questions=2,
        )


# --------------------------------------------------------------------------- suivi & groupes


def test_skills_tracking_latest_scope_level_and_qids(workspace) -> None:
    base = str(workspace["base"])
    latest = collect_class_skills_tracking(base, CLASSE, eval_name="latest")
    assert latest["level"] == "1ere"
    assert [e["name"] for e in latest["evaluations"]] == ["2026-12-01_ds2"]
    assert [e["name"] for e in latest["available_evaluations"]] == ["2026-11-10_ds1", "2026-12-01_ds2"]
    assert latest["seen_qids"] == ["nsi-dict-02", "nsi-list-02"]
    assert latest["absent_ids"] == ["4"]
    assert latest["student_qids"]["2"]["missed"] == ["nsi-dict-02"]
    rates = latest["student_rates"]
    assert rates["2"][DICT] == 0.0 and rates["3"][LISTES] == 50.0
    dict_skill = next(s for s in latest["skills"] if s["skill_id"] == DICT)
    assert dict_skill["missed_qids"] == ["nsi-dict-02"]

    cumul = collect_class_skills_tracking(base, CLASSE)
    assert cumul["scope"] == "all" and len(cumul["evaluations"]) == 2
    assert "nsi-dict-01" in cumul["seen_qids"] and cumul["absent_ids"] == []

    one = collect_class_skills_tracking(base, CLASSE, eval_name="2026-11-10_ds1")
    assert one["seen_qids"] == ["nsi-dict-01", "nsi-list-01"]
    assert collect_class_skills_tracking(base, CLASSE, eval_name="inexistante")["skills"] == []


def test_build_need_groups_thresholds_deepening_and_catchup() -> None:
    skills = [
        {"skill_id": "a", "label": "Compétence A", "rate": 30.0},
        {"skill_id": "b", "label": "Compétence B", "rate": 60.0},
    ]
    rates = {
        "1": {"a": 90.0, "b": 80.0},  # tout acquis
        "2": {"a": 10.0, "b": 50.0},  # non acquis A
        "3": {"a": 80.0, "b": 55.0},  # fragile B
        "4": {"a": 39.9, "b": 30.0},  # non acquis B (le plus faible)
        "5": {"a": 70.0, "b": 69.9},  # fragile B
    }
    groups = rg.build_need_groups(skills, rates, roster_ids=["1", "2", "3", "4", "5", "6"])
    by_id = {g["id"]: g for g in groups}
    assert by_id["need-a"]["student_ids"] == ["2"]
    assert by_id["need-b"]["student_ids"] == ["4"]
    assert by_id["fragile-b"]["student_ids"] == ["3", "5"]
    assert by_id["deepening"]["student_ids"] == ["1"]
    assert by_id["catchup"]["student_ids"] == ["6"]
    assert by_id["need-a"]["skill_ids"][0] == "a"
    # Groupes disjoints couvrant tout l'effectif
    members = [sid for g in groups for sid in g["student_ids"]]
    assert sorted(members) == ["1", "2", "3", "4", "5", "6"]
    assert rg.mastery_status(39.9) == "non-acquis"
    assert rg.mastery_status(40.0) == "fragile"
    assert rg.mastery_status(70.0) == "acquis"
    assert rg.mastery_status(None) == "na"


def test_build_need_groups_overflow_merges_extra_groups() -> None:
    skills = [{"skill_id": f"s{i}", "label": f"S{i}", "rate": float(i)} for i in range(5)]
    rates = {str(i): {f"s{i}": 10.0} for i in range(5)}
    groups = rg.build_need_groups(skills, rates, max_groups=2)
    assert [g["id"] for g in groups][-1] == "need-mixed"
    assert sorted(sid for g in groups for sid in g["student_ids"]) == ["0", "1", "2", "3", "4"]


def _five_skills() -> list[dict[str, Any]]:
    class_rates = (20.0, 35.0, 45.0, 55.0, 80.0)
    return [{"skill_id": k, "label": k.upper(), "rate": r} for k, r in zip("abcde", class_rates, strict=True)]


def test_student_failing_everything_goes_to_global_group() -> None:
    skills = _five_skills()
    rates = {
        "zero5": {k: 0.0 for k in "abcde"},  # 0 % partout (5 compétences)
        "zero4": {"a": 0.0, "b": 0.0, "c": 0.0, "d": 0.0},  # 0 % sur 4 compétences évaluées
        "one": {"a": 10.0, "b": 90.0, "c": 85.0, "d": 80.0, "e": 95.0},  # une seule lacune (A)
        "ok": {k: 90.0 for k in "abcde"},
    }
    groups = rg.build_need_groups(skills, rates, roster_ids=["zero5", "zero4", "one", "ok", "abs"])
    by_id = {g["id"]: g for g in groups}

    glob = by_id["need-global"]
    assert glob["kind"] == "need" and glob["name"] == "Remise à niveau globale"
    assert glob["student_ids"] == ["zero4", "zero5"]
    # Plusieurs compétences à retravailler, au moins autant que le groupe des absents
    assert len(glob["skill_ids"]) >= 4
    assert len(glob["skill_ids"]) >= len(by_id["catchup"]["skill_ids"])
    assert len(glob["skill_ids"]) <= rg.MAX_SKILLS_GLOBAL_GROUP
    # Compétences partagées par les deux élèves en premier
    assert set(glob["skill_ids"][:4]) == {"a", "b", "c", "d"}

    # L'élève qui n'a raté qu'une notion est séparé, dans un besoin ciblé
    assert by_id["need-a"]["student_ids"] == ["one"]
    assert by_id["need-a"]["skill_ids"] == ["a"]
    assert by_id["deepening"]["student_ids"] == ["ok"]
    assert by_id["catchup"]["student_ids"] == ["abs"]
    members = [sid for g in groups for sid in g["student_ids"]]
    assert sorted(members) == sorted(set(members)) == ["abs", "ok", "one", "zero4", "zero5"]


def test_global_group_thresholds_and_targeted_needs() -> None:
    skills = _five_skills()
    rates = {
        # 2 non acquis seulement → besoin ciblé (pas de remise à niveau globale)
        "two": {"a": 0.0, "b": 20.0, "c": 50.0, "d": 90.0, "e": 90.0},
        # 3 non acquis sur 5 évaluées (≥ 50 %) → remise à niveau globale
        "three": {"a": 30.0, "b": 30.0, "c": 30.0, "d": 90.0, "e": 90.0},
        # fragile uniquement → consolidation
        "frag": {"a": 50.0, "b": 75.0, "c": 80.0, "d": 90.0, "e": 90.0},
    }
    by_id = {g["id"]: g for g in rg.build_need_groups(skills, rates)}
    assert by_id["need-global"]["student_ids"] == ["three"]
    assert by_id["need-a"]["student_ids"] == ["two"]
    # Compétences fragiles / non acquises partagées ajoutées au besoin ciblé
    assert by_id["need-a"]["skill_ids"][0] == "a" and {"b", "c"} <= set(by_id["need-a"]["skill_ids"])
    assert by_id["fragile-a"]["kind"] == "fragile" and by_id["fragile-a"]["student_ids"] == ["frag"]

    # Moins de 50 % des compétences évaluées non acquises → pas de remise à niveau globale
    many = [{"skill_id": f"s{i}", "label": f"S{i}", "rate": 50.0} for i in range(8)]
    rates_many = {"x": {f"s{i}": (0.0 if i < 3 else 90.0) for i in range(8)}}
    ids = [g["id"] for g in rg.build_need_groups(many, rates_many)]
    assert "need-global" not in ids and ids[0].startswith("need-s")

    # Classe avec moins de 3 compétences évaluées → pas de remise à niveau globale
    two_skills = skills[:2]
    ids = [g["id"] for g in rg.build_need_groups(two_skills, {"y": {"a": 0.0, "b": 0.0}})]
    assert ids == ["need-a"]


def test_global_group_kept_when_max_groups_reached() -> None:
    skills = [{"skill_id": f"s{i}", "label": f"S{i}", "rate": float(i)} for i in range(6)]
    rates = {str(i): {f"s{i}": 10.0, f"s{(i + 1) % 6}": 90.0} for i in range(5)}
    rates["g"] = {f"s{i}": 0.0 for i in range(6)}
    groups = rg.build_need_groups(skills, rates, max_groups=3)
    ids = [g["id"] for g in groups]
    assert ids[0] == "need-global" and ids[-1] == "need-mixed"
    assert len(ids) == 4  # global + 2 ciblés + besoins variés
    assert sorted(sid for g in groups for sid in g["student_ids"]) == ["0", "1", "2", "3", "4", "g"]


def test_validate_and_persist_groups_ids_only(tmp_path: Path) -> None:
    known_sk, known_st = {"a", "b"}, {"1", "2"}
    good = [{"id": "custom-x", "name": "Atelier", "kind": "custom", "skill_ids": ["a"], "student_ids": ["1"]}]
    clean = rg.validate_groups(good, known_sk, known_st)
    eval_dir = tmp_path / "ev"
    path = rg.save_groups(eval_dir, "2026-12-01_ds2", clean)
    assert Path(path) == eval_dir / "exports" / "remediation" / "groups.json"
    stored = json.loads(Path(path).read_text(encoding="utf-8"))
    assert stored["scopes"]["2026-12-01_ds2"]["groups"][0]["student_ids"] == ["1"]
    assert "DUPONT" not in Path(path).read_text(encoding="utf-8")
    assert rg.load_saved_groups(eval_dir, "2026-12-01_ds2")[0]["name"] == "Atelier"
    assert rg.load_saved_groups(eval_dir, "all") is None
    assert rg.delete_saved_groups(eval_dir, "2026-12-01_ds2") is True
    assert rg.load_saved_groups(eval_dir, "2026-12-01_ds2") is None

    bad_cases = [
        [{**good[0], "skill_ids": ["zz"]}],
        [{**good[0], "student_ids": ["99"]}],
        [good[0], {**good[0], "id": "custom-y"}],  # élève dans deux groupes
        [good[0], good[0]],  # ID en double
        [{**good[0], "id": "Bad_ID"}],
        [{**good[0], "kind": "pirate"}],
        [{**good[0], "name": ""}],
    ]
    for bad in bad_cases:
        with pytest.raises(rg.GroupsValidationError):
            rg.validate_groups(bad, known_sk, known_st)


def test_generate_lot_with_fake_compile(workspace, monkeypatch) -> None:
    monkeypatch.setattr("core.compiler.run_latex_compilation", _fake_compile([]))
    eval_dir = workspace["evals"]["2026-12-01_ds2"]
    manifest = rgen.generate_remediation_lot(
        str(workspace["base"]),
        str(eval_dir),
        CLASSE,
        "nsi",
        [
            {"id": "need-dict", "name": "Non acquis — Dictionnaires", "kind": "need",
             "skills": [{"skill_id": DICT, "theme": "nsi-dict"}], "member_labels": ["MARTIN Bruno"]},
            {"id": "vide", "name": "Vide", "kind": "custom", "skills": [{"skill_id": "inconnue"}]},
        ],
        nb_questions=3,
        exclude_qids=["nsi-dict-02"],
        scope_label="Évaluation 2026-12-01_ds2",
    )
    lot_dir = eval_dir / "exports" / "remediation" / manifest["lot_id"]
    first, second = manifest["groups"]
    assert first["count"] == 3 and (lot_dir / first["files"]["fiche"]).is_file()
    assert (lot_dir / first["files"]["corrige"]).is_file()
    assert second["count"] == 0 and second["warning"]
    with zipfile.ZipFile(lot_dir / "lot.zip") as zf:
        names = set(zf.namelist())
    assert {first["files"]["fiche"], first["files"]["corrige"], "recapitulatif_enseignant.pdf"} <= names
    saved = (lot_dir / "manifest.json").read_text(encoding="utf-8")
    assert "MARTIN" not in saved


# --------------------------------------------------------------------------- option IA


def test_variant_prompt_contains_no_student_data(workspace, monkeypatch) -> None:
    from core import ai_service

    prompts: list[str] = []

    def fake_ai(prompt, engine="auto", agy_model=None, timeout_seconds=120, on_status_callback=None):
        prompts.append(prompt)
        return (
            "\\element{remediation-ia}{\n  \\begin{question}{remediation-ia-01}\n    Variante ?\n"
            "    \\begin{choices}\n      \\correctchoice{1}\n      \\wrongchoice{2}\n    \\end{choices}\n"
            "  \\end{question}}\n",
            "fake",
        )

    monkeypatch.setattr(ai_service, "run_unified_ai_generation", fake_ai)
    result = ai_service.generate_similar_questions(
        str(workspace["base"]),
        str(workspace["evals"]["2026-12-01_ds2"]),
        "nsi-dict-02",
        count=1,
        engine="ollama",
        stats={"rate": 33.3, "attempts": 3, "skill_label": "Dictionnaires"},
        validate=False,
    )
    assert len(result["cards"]) == 1 and result["cards"][0]["valid"] is True
    prompt = prompts[0]
    assert "nsi-dict-02" in prompt and "33.3 %" in prompt
    for forbidden in ("DUPONT", "MARTIN", "CURIE", "BERNARD", "Alice", "Bruno"):
        assert forbidden not in prompt
    with pytest.raises(ValueError):
        ai_service.generate_similar_questions(
            str(workspace["base"]), str(workspace["evals"]["2026-12-01_ds2"]), "absente-99", validate=False
        )


def test_variant_prompt_includes_snippet_code(workspace) -> None:
    from core import ai_service

    q = {"statement_tex": "Que renvoie \\codeSNT{nsi-dict-21} ?", "correct_choices": ["1"], "wrong_choices": ["a"]}
    snippets = ai_service._snippet_sources(str(workspace["base"]), q["statement_tex"])
    assert snippets and "print(d['a'])" in snippets[0][1]
    prompt = ai_service.build_variant_prompt(q, "1ere", "nsi", count=2, snippets=snippets)
    assert "print(d['a'])" in prompt and "De Morgan" in prompt


# --------------------------------------------------------------------------- API Web


@pytest.fixture
def web(workspace) -> dict[str, Any]:
    app = create_app(
        base_dir=workspace["base"],
        session_token=TOKEN,
        allow_testserver=True,
        preview_dir=workspace["base"] / "_previews",
    )
    return {**workspace, "client": TestClient(app), "headers": {"X-AMC-Token": TOKEN}, "app": app}


def _url(suffix: str) -> str:
    return f"/api/suivi/classes/{CLASSE}/remediation{suffix}"


def _wait_job(client: TestClient, headers: dict[str, str], job_id: str, timeout: float = 20.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        data = client.get(f"/api/jobs/{job_id}", headers=headers).json()
        if data["status"] in ("done", "error", "cancelled"):
            return data
        time.sleep(0.05)
    raise AssertionError("tâche non terminée")


def test_groups_endpoints_require_token(web) -> None:
    client = web["client"]
    assert client.get(_url("/groupes")).status_code == 403
    assert client.post(_url("/lot"), json={}).status_code == 403
    assert client.post(_url("/ia"), json={"qid": "x"}).status_code == 403


def test_groups_default_to_latest_evaluation(web) -> None:
    r = web["client"].get(_url("/groupes"), headers=web["headers"])
    assert r.status_code == 200
    data = r.json()
    assert data["scope"] == "latest" and data["eval_name"] == "2026-12-01_ds2"
    assert data["level"] == "1ere" and data["customized"] is False
    assert [e["name"] for e in data["evaluations"]] == ["2026-12-01_ds2", "2026-11-10_ds1"]
    by_kind = {g["id"]: g for g in data["groups"]}
    assert by_kind[f"need-{DICT}"]["student_ids"] == ["2"]
    assert by_kind[f"fragile-{LISTES}"]["student_ids"] == ["3"]
    assert by_kind["deepening"]["student_ids"] == ["1"]
    assert by_kind["catchup"]["student_ids"] == ["4"]
    assert by_kind["catchup"]["members"][0]["display_name"] == "BERNARD David"

    cumul = web["client"].get(_url("/groupes?eval=all"), headers=web["headers"]).json()
    assert cumul["scope"] == "all" and not any(g["id"] == "catchup" for g in cumul["groups"])
    assert web["client"].get(_url("/groupes?eval=2099-01-01_x"), headers=web["headers"]).status_code == 404
    assert web["client"].get(_url("/groupes?eval=../x"), headers=web["headers"]).status_code == 400


def test_groups_customization_saved_without_names(web) -> None:
    client, headers = web["client"], web["headers"]
    body = {
        "eval": "latest",
        "groups": [
            {"id": "custom-a", "name": "Atelier dictionnaires", "kind": "custom",
             "skill_ids": [DICT], "student_ids": ["2", "4"]},
        ],
    }
    r = client.put(_url("/groupes"), headers=headers, json=body)
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["customized"] is True and data["groups"][0]["name"] == "Atelier dictionnaires"
    path = web["evals"]["2026-12-01_ds2"] / "exports" / "remediation" / "groups.json"
    raw = path.read_text(encoding="utf-8")
    assert "custom-a" in raw and "MARTIN" not in raw and "BERNARD" not in raw

    dup = {**body, "groups": [body["groups"][0], {**body["groups"][0], "id": "custom-b"}]}
    assert client.put(_url("/groupes"), headers=headers, json=dup).status_code == 400
    unknown = {**body, "groups": [{**body["groups"][0], "student_ids": ["999"]}]}
    assert client.put(_url("/groupes"), headers=headers, json=unknown).status_code == 400

    reset = client.delete(_url("/groupes"), headers=headers).json()
    assert reset["customized"] is False


def test_preview_excludes_questions_already_asked(web) -> None:
    r = web["client"].post(
        _url("/apercu"), headers=web["headers"], json={"skill_ids": [DICT], "nb_questions": 6}
    )
    assert r.status_code == 200, r.text
    qids = [it["qid"] for it in r.json()["items"]]
    assert "nsi-dict-02" not in qids and qids
    assert all(q.startswith("nsi-dict-") for q in qids)
    bad = web["client"].post(_url("/apercu"), headers=web["headers"], json={"skill_ids": ["inconnue"]})
    assert bad.status_code == 404


def test_lot_endpoint_generates_and_downloads(web, monkeypatch) -> None:
    monkeypatch.setattr("core.compiler.run_latex_compilation", _fake_compile([]))
    client, headers = web["client"], web["headers"]
    r = client.post(_url("/lot"), headers=headers, json={"nb_questions": 2, "answer_format": "qcm"})
    assert r.status_code == 202, r.text
    job = _wait_job(client, headers, r.json()["job_id"])
    assert job["status"] == "done", job
    result = web["app"].state.job_manager.get(r.json()["job_id"]).result
    assert result["zip_url"].endswith("/lot.zip")
    fiche_urls = [g["fiche_url"] for g in result["groups"] if g["fiche_url"]]
    assert fiche_urls
    pdf = client.get(fiche_urls[0], headers=headers)
    assert pdf.status_code == 200 and pdf.headers["content-type"] == "application/pdf"
    z = client.get(result["zip_url"], headers=headers)
    assert z.status_code == 200 and z.headers["content-type"] == "application/zip"
    assert client.get(result["recap_url"], headers=headers).status_code == 200

    lot_id = result["lot_id"]
    for bad in (f"{lot_id}/..%2Fmeta.json", f"{lot_id}/manifest.json", "lot-x/lot.zip", f"{lot_id}/absent.pdf"):
        assert client.get(_url(f"/lots/{bad}"), headers=headers).status_code in (400, 404)


def test_lot_endpoint_validation(web) -> None:
    client, headers = web["client"], web["headers"]
    assert client.post(_url("/lot"), headers=headers, json={"nb_questions": 99}).status_code == 400
    assert client.post(_url("/lot"), headers=headers, json={"answer_format": "docx"}).status_code == 400
    assert client.post(_url("/lot"), headers=headers, json={"group_ids": ["inexistant"]}).status_code == 400
    assert client.post(_url("/lot"), headers=headers, json={"eval": "2099-01-01_x"}).status_code == 404


def test_ai_variant_endpoint_mocked_and_rgpd_guards(web, monkeypatch) -> None:
    from core import ai_service

    client, headers = web["client"], web["headers"]
    seen: dict[str, Any] = {}

    def fake_similar(base_dir, eval_dir, qid, count=2, engine="auto", question_format=None, stats=None, **_kw):
        seen.update({"qid": qid, "engine": engine, "stats": stats, "eval_dir": eval_dir})
        return {
            "engine": "fake",
            "source_qid": qid,
            "format": "qcm",
            "cards": [
                {"qid": "remediation-ia-01", "raw_latex": "\\element{remediation-ia}{X}", "statement": "Variante 1",
                 "valid": True, "error": None},
            ],
        }

    monkeypatch.setattr(ai_service, "generate_similar_questions", fake_similar)

    # Moteur distant sans confirmation explicite → refus
    r = client.post(_url("/ia"), headers=headers, json={"qid": "nsi-dict-02", "engine": "claude"})
    assert r.status_code == 400 and "Confirmation" in r.json()["detail"]
    assert client.post(_url("/ia"), headers=headers, json={"qid": "nsi-dict-02", "engine": "pirate"}).status_code == 400
    assert client.post(_url("/ia"), headers=headers, json={"qid": "nsi-zzz-99"}).status_code == 404

    r = client.post(_url("/ia"), headers=headers, json={"qid": "nsi-dict-02", "engine": "ollama", "count": 1})
    assert r.status_code == 202, r.text
    job = _wait_job(client, headers, r.json()["job_id"])
    assert job["status"] == "done", job
    assert seen["qid"] == "nsi-dict-02" and seen["engine"] == "ollama"
    assert set(seen["stats"]) == {"rate", "attempts", "skill_label"}  # agrégats uniquement
    assert Path(seen["eval_dir"]).name == "2026-12-01_ds2"

    data = client.get(_url("/groupes"), headers=headers).json()
    assert len(data["ai_variants"]) == 1 and data["ai_variants"][0]["valid"] is True
    vid = data["ai_variants"][0]["id"]
    stored = (web["evals"]["2026-12-01_ds2"] / "exports" / "remediation" / "ai_variants.json").read_text(encoding="utf-8")
    assert "MARTIN" not in stored and "Bruno" not in stored

    # La variante peut être affectée à un groupe puis intégrée au lot
    groups = [{k: g[k] for k in ("id", "name", "kind", "skill_ids", "student_ids")} for g in data["groups"]]
    groups[0]["ai_variant_ids"] = [vid]
    assert client.put(_url("/groupes"), headers=headers, json={"groups": groups}).status_code == 200
    plan_groups = __import__("web.services.tracking_service", fromlist=["x"]).prepare_remediation_lot(
        web["base"], CLASSE, None, None
    )["groups"]
    assert plan_groups[0]["extra_blocks"] == ["\\element{remediation-ia}{X}"]

    # Verrou « local uniquement » : tout moteur distant est refusé (403)
    web["app"].state.privacy_state.lock_local_only()
    r = client.post(_url("/ia"), headers=headers, json={"qid": "nsi-dict-02", "engine": "claude", "consent": True})
    assert r.status_code == 403


def test_suivi_page_has_groups_tab_and_strict_csp(web) -> None:
    import re

    resp = web["client"].get("/suivi", headers=web["headers"])
    assert resp.status_code == 200
    html = resp.text
    assert "Groupes de besoins" in html and "Générer le lot PDF" in html and "canShowGroups" in html
    assert "<style" not in html.lower()
    assert not re.search(r"\sstyle\s*=", html, re.IGNORECASE)
    assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html, re.IGNORECASE)
    assert not re.search(r"\son[a-z]+\s*=", html, re.IGNORECASE)
    assert "DUPONT" not in html


# --------------------------------------------------------------------------- fiche 100 % IA

NAMES = ("DUPONT", "MARTIN", "CURIE", "BERNARD", "Alice", "Bruno", "Chloe", "David")
_AI_SHEET_MEMO = "% MEMO-DEBUT\nPour lire une valeur : on écrit $d[k]$ avec la clé $k$.\n% MEMO-FIN\n"


def _ai_qcm(n: int, body: str = "") -> str:
    return (
        "\\element{remediation-fiche-ia}{\n"
        f"  \\begin{{question}}{{remediation-fiche-ia-0{n}}}\n"
        f"    {body or f'Exercice IA numéro {n} ?'}\n"
        "    \\begin{choices}\n      \\correctchoice{1}\n      \\wrongchoice{2}\n    \\end{choices}\n"
        "  \\end{question}}\n"
    )


def _ai_short(n: int) -> str:
    return (
        "\\element{remediation-fiche-ia}{\n"
        f"  \\begin{{question}}{{remediation-fiche-ia-0{n}}}\n"
        f"    Exercice court {n} ?\n    \\reponsecourte{{{n}}}\n"
        "  \\end{question}}\n"
    )


def _capture_compile(texts: list[str], fail_if: str | None = None):
    def fake_run(cmd, cwd, timeout=None, env=None):
        tex = (Path(cwd) / cmd[-1]).read_text(encoding="utf-8")
        texts.append(tex)
        if fail_if and fail_if in tex:
            return 1, "! LaTeX Error: mémo invalide.", ""
        (Path(cwd) / f"{Path(cmd[-1]).stem}.pdf").write_bytes(FAKE_PDF)
        return 0, "", ""

    return fake_run


def test_full_sheet_prompt_is_rgpd_safe_and_cards_validated(workspace, monkeypatch) -> None:
    from core import ai_service

    prompts: list[str] = []
    sandboxed: list[str] = []

    def fake_ai(prompt, engine="auto", agy_model=None, timeout_seconds=120, on_status_callback=None):
        prompts.append(prompt)
        dangerous = _ai_qcm(3, "Lis \\input{/etc/passwd} puis réponds.")
        return _AI_SHEET_MEMO + _ai_qcm(1) + _ai_short(2) + dangerous + _ai_qcm(4) + _ai_qcm(5), "fake-engine"

    def fake_sandbox(base_dir, latex, theme, short_answer_mode=False):
        sandboxed.append(latex)
        return True, None

    monkeypatch.setattr(ai_service, "run_unified_ai_generation", fake_ai)
    monkeypatch.setattr(ai_service, "validate_questions_sandbox", fake_sandbox)
    result = ai_service.generate_full_remediation_sheet(
        str(workspace["base"]),
        "1ere",
        "nsi",
        [{"label": "Dictionnaires", "class_rate": 33.3, "group_rate": 0.0}],
        missed_questions=[{"statement_tex": "Que vaut d['a'] ?", "correct_choices": ["1"], "wrong_choices": ["a"],
                           "skill_label": "Dictionnaires"}],
        count=4,
        engine="ollama",
        question_format="qcm",
        group_kind="need",
    )
    prompt = prompts[0]
    assert "Dictionnaires" in prompt and "33.3 %" in prompt and "0 %" in prompt
    assert "Que vaut d['a'] ?" in prompt and "1ere" in prompt and "REMÉDIATION" in prompt
    assert "MEMO-DEBUT" in prompt and "De Morgan" in prompt
    for forbidden in NAMES:
        assert forbidden not in prompt
    assert result["engine"] == "fake-engine" and result["format"] == "qcm"
    assert "$d[k]$" in result["memo"]
    cards = result["cards"]
    assert len(cards) == 4  # plafonné à ``count``
    by_n = {c["qid"]: c for c in cards}
    assert by_n["remediation-fiche-ia-01"]["valid"] is True
    assert by_n["remediation-fiche-ia-02"]["valid"] is False and "QCM" in by_n["remediation-fiche-ia-02"]["error"]
    assert by_n["remediation-fiche-ia-03"]["valid"] is False and "interdite" in by_n["remediation-fiche-ia-03"]["error"]
    # Les 2 exercices structurellement sûrs sont validés en 1 seule passe pdflatex
    assert len(sandboxed) == 1
    assert "remediation-fiche-ia-01" in sandboxed[0] and "remediation-fiche-ia-04" in sandboxed[0]
    assert all("\\input" not in s for s in sandboxed)


def test_sheet_memo_sanitizer_rejects_unsafe_content() -> None:
    from core import ai_service

    assert ai_service.sanitize_sheet_memo("Rappel : $a^2$.") == "Rappel : $a^2$."
    assert "\\par" in ai_service.sanitize_sheet_memo("Ligne 1.\n\nLigne 2.")
    for bad in (
        "\\input{/etc/passwd}",
        "\\immediate\\write18{ls}",
        "\\begin{verbatim}x\\end{verbatim}",
        "Accolade {non fermée",
        "Dollar $ seul",
        "x" * (ai_service.MEMO_MAX_CHARS + 1),
    ):
        assert ai_service.sanitize_sheet_memo(bad) == "", bad
    memo, rest = ai_service.extract_sheet_memo("% MEMO-DEBUT\nMéthode.\n% MEMO-FIN\n\\element{x}{y}")
    assert memo == "Méthode." and "MEMO" not in rest and "\\element{x}{y}" in rest
    assert ai_service.forbidden_tex_reason("\\codeSNT{x}") and ai_service.forbidden_tex_reason("ok $x$") is None


def test_lot_ai_only_group_never_uses_bank_and_drops_bad_memo(workspace, monkeypatch) -> None:
    texts: list[str] = []
    monkeypatch.setattr("core.compiler.run_latex_compilation", _capture_compile(texts, fail_if="BOUM"))
    eval_dir = workspace["evals"]["2026-12-01_ds2"]
    base_group = {
        "id": "need-dict",
        "name": "Non acquis — Dictionnaires",
        "kind": "need",
        "skills": [{"skill_id": DICT, "theme": "nsi-dict"}],
        "member_labels": ["MARTIN Bruno"],
        "ai_only": True,
        "extra_blocks": [_ai_qcm(1), _ai_qcm(2)],
    }
    manifest = rgen.generate_remediation_lot(
        str(workspace["base"]), str(eval_dir), CLASSE, "nsi",
        [{**base_group, "memo": "Pour lire une valeur : $d[k]$."}],
        nb_questions=6,
    )
    entry = manifest["groups"][0]
    assert entry["source"] == "ai" and entry["count"] == 2 and entry["has_memo"] is True
    sheet_tex = [t for t in texts if "Exercice IA numéro 1" in t]
    assert len(sheet_tex) == 2  # fiche + corrigé
    for tex in sheet_tex:
        assert "Mémo / méthode" in tex and "Fiche d'entraînement" in tex and "conçue par IA" not in tex
        # Aucune question de la banque ni des générateurs
        assert "nsi-dict-0" not in tex and "Accès à une clé" not in tex and "Parcours des clés" not in tex

    # Mémo non compilable : la fiche est quand même produite, sans l'encadré
    texts.clear()
    manifest = rgen.generate_remediation_lot(
        str(workspace["base"]), str(eval_dir), CLASSE, "nsi", [{**base_group, "memo": "BOUM"}], nb_questions=6
    )
    entry = manifest["groups"][0]
    assert entry["memo_dropped"] is True and entry["has_memo"] is False and entry["files"]["fiche"]

    # Fiche IA sans exercice valide : avertissement explicite, pas de repli sur la banque
    with pytest.raises(RuntimeError, match="Aucune fiche"):
        rgen.generate_remediation_lot(
            str(workspace["base"]), str(eval_dir), CLASSE, "nsi", [{**base_group, "extra_blocks": []}], nb_questions=6
        )


def _ai_lot_body(**extra: Any) -> dict[str, Any]:
    body = {"source": "ai", "engine": "ollama", "nb_questions": 2, "answer_format": "qcm",
            "group_ids": [f"need-{DICT}"]}
    body.update(extra)
    return body


def test_full_ai_sheet_endpoint_generates_group_sheet(web, monkeypatch) -> None:
    from core import ai_service

    client, headers = web["client"], web["headers"]
    prompts: list[str] = []
    texts: list[str] = []

    def fake_ai(prompt, engine="auto", agy_model=None, timeout_seconds=120, on_status_callback=None):
        prompts.append(prompt)
        return _AI_SHEET_MEMO + _ai_qcm(1) + _ai_qcm(2), "fake-engine"

    monkeypatch.setattr(ai_service, "run_unified_ai_generation", fake_ai)
    monkeypatch.setattr(ai_service, "validate_questions_sandbox", lambda *a, **k: (True, None))
    monkeypatch.setattr("core.compiler.run_latex_compilation", _capture_compile(texts))
    selected: list[Any] = []
    monkeypatch.setattr(rgen, "_select_remediation_items", lambda *a, **k: selected.append(a) or [])

    r = client.post(_url("/lot"), headers=headers, json=_ai_lot_body())
    assert r.status_code == 202, r.text
    job = _wait_job(client, headers, r.json()["job_id"])
    assert job["status"] == "done", job
    result = web["app"].state.job_manager.get(r.json()["job_id"]).result
    assert result["source"] == "ai" and result["engine"] == "fake-engine"
    (grp,) = result["groups"]
    assert grp["id"] == f"need-{DICT}" and grp["source"] == "ai" and grp["count"] == 2 and grp["has_memo"]
    assert [e["valid"] for e in grp["exercises"]] == [True, True]
    assert client.get(grp["fiche_url"], headers=headers).status_code == 200
    assert client.get(grp["corrige_url"], headers=headers).status_code == 200
    assert selected == []  # jamais de pioche dans la banque / les générateurs

    # RGPD : niveau, matière, compétences, énoncé raté et taux agrégés uniquement
    prompt = prompts[0]
    assert len(prompts) == 1
    assert "Énoncé de nsi-dict-02" in prompt and "1ere" in prompt and "nsi" in prompt
    for forbidden in NAMES:
        assert forbidden not in prompt
    sheet_tex = [t for t in texts if "Exercice IA numéro 1" in t]
    assert len(sheet_tex) == 2 and all("Accès à une clé" not in t for t in sheet_tex)

    remed = web["evals"]["2026-12-01_ds2"] / "exports" / "remediation"
    stored = (remed / "ai_sheets.json").read_text(encoding="utf-8") + (remed / "ai_variants.json").read_text(
        encoding="utf-8"
    )
    for forbidden in NAMES:
        assert forbidden not in stored

    data = client.get(_url("/groupes"), headers=headers).json()
    sheet = next(g for g in data["groups"] if g["id"] == f"need-{DICT}")["ai_sheet"]
    assert sheet["valid_count"] == 2 and sheet["fiche_url"] == grp["fiche_url"] and sheet["has_memo"]
    variants = [v for v in data["ai_variants"] if v["origin"] == "sheet"]
    assert len(variants) == 2

    # Un exercice IA validé peut être enregistré dans la banque (thème préfixé, ID sans underscore)
    vid = variants[0]["id"]
    r = client.post(_url("/ia/banque"), headers=headers, json={"variant_id": vid, "theme": "nsi-remediation"})
    assert r.status_code == 200, r.text
    saved = r.json()
    assert saved["level"] == "1ere" and saved["subject"] == "nsi" and "_" not in saved["qid"]
    bank_file = web["bank"] / "1ere" / "nsi" / "nsi-remediation.tex"
    content = bank_file.read_text(encoding="utf-8")
    assert "\\element{nsi-remediation}" in content and f"{{{saved['qid']}}}" in content
    again = client.post(_url("/ia/banque"), headers=headers, json={"variant_id": vid, "theme": "nsi-remediation"})
    assert again.status_code == 400
    bad = client.post(_url("/ia/banque"), headers=headers, json={"variant_id": vid, "theme": "Bad_Theme"})
    assert bad.status_code == 400


def test_full_ai_lot_for_all_groups(web, monkeypatch) -> None:
    from core import ai_service

    client, headers = web["client"], web["headers"]
    calls: list[str] = []

    def fake_ai(prompt, engine="auto", agy_model=None, timeout_seconds=120, on_status_callback=None):
        calls.append(prompt)
        return _ai_short(1) + _ai_short(2), "fake-engine"

    monkeypatch.setattr(ai_service, "run_unified_ai_generation", fake_ai)
    monkeypatch.setattr(ai_service, "validate_questions_sandbox", lambda *a, **k: (True, None))
    monkeypatch.setattr("core.compiler.run_latex_compilation", _capture_compile([]))
    r = client.post(_url("/lot"), headers=headers,
                    json=_ai_lot_body(group_ids=None, answer_format="short", include_memo=False))
    assert r.status_code == 202, r.text
    job = _wait_job(client, headers, r.json()["job_id"])
    assert job["status"] == "done", job
    result = web["app"].state.job_manager.get(r.json()["job_id"]).result
    groups_with_skills = [g for g in client.get(_url("/groupes"), headers=headers).json()["groups"] if g["skill_ids"]]
    assert len(calls) == len(groups_with_skills) == len(result["groups"])
    assert all(g["source"] == "ai" and g["fiche_url"] and not g["has_memo"] for g in result["groups"])
    assert all("MEMO-DEBUT" not in p for p in calls)
    assert result["zip_url"].endswith("/lot.zip")


def test_full_ai_sheet_rgpd_guards(web, monkeypatch) -> None:
    from core import ai_service

    client, headers = web["client"], web["headers"]
    called: list[str] = []
    monkeypatch.setattr(ai_service, "run_unified_ai_generation", lambda prompt, **k: called.append(prompt))

    # Moteur en ligne sans case de confirmation → refus explicite
    r = client.post(_url("/lot"), headers=headers, json=_ai_lot_body(engine="claude"))
    assert r.status_code == 400 and "Confirmation" in r.json()["detail"]
    assert client.post(_url("/lot"), headers=headers, json=_ai_lot_body(engine="pirate")).status_code == 400
    assert client.post(_url("/lot"), headers=headers, json=_ai_lot_body(nb_questions=13)).status_code == 400
    assert client.post(_url("/lot"), headers=headers, json=_ai_lot_body(source="web")).status_code == 400
    assert client.post(_url("/lot"), headers=headers, json=_ai_lot_body(group_ids=["inexistant"])).status_code == 400

    # Verrou « local uniquement » : moteur distant refusé (403) même avec confirmation
    web["app"].state.privacy_state.lock_local_only()
    r = client.post(_url("/lot"), headers=headers, json=_ai_lot_body(engine="claude", consent=True))
    assert r.status_code == 403
    assert called == []  # aucun appel d'IA déclenché
    assert client.post(_url("/ia/banque"), json={"variant_id": "v-x", "theme": "nsi-x"}).status_code == 403


def test_full_ai_sheet_ui_is_csp_compatible(web) -> None:
    import re

    html = web["client"].get("/suivi", headers=web["headers"]).text
    for marker in ("Fiche 100 % IA", "generateGroupSheet", "sheetConsent", "lotSource", "saveVariantToBank"):
        assert marker in html
    assert "<style" not in html.lower()
    assert not re.search(r"\sstyle\s*=", html, re.IGNORECASE)
    assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html, re.IGNORECASE)
    assert not re.search(r"\son[a-z]+\s*=", html, re.IGNORECASE)
    js = (Path(__file__).resolve().parent.parent / "web" / "static" / "js" / "tracking.js").read_text(encoding="utf-8")
    assert "generateGroupSheet" in js and 'source: "ai"' in js
    for forbidden in ("eval(", "new Function", "innerHTML", ".style.", "setAttribute(\"style\""):
        assert forbidden not in js, forbidden


def test_remediation_unwraps_element_wrapper_in_tex_and_pdf(tmp_path: Path) -> None:
    import shutil

    import pymupdf

    from core.remediation_generator import (
        _build_remediation_tex,
        _unwrap_element_block,
        generate_remediation_lot,
    )

    wrapped = (
        "\\element{remediation-ia}{\n"
        "  \\begin{question}{rem-ia-01}\n"
        "    Calculer la valeur de $2 + 3$.\n"
        "    \\reponsecourte{5}\n"
        "  \\end{question}\n"
        "}"
    )
    unwrapped = _unwrap_element_block(wrapped)
    assert not unwrapped.startswith("\\element{")
    assert "\\begin{question}{rem-ia-01}" in unwrapped and "\\reponsecourte{5}" in unwrapped

    tex = _build_remediation_tex(
        [wrapped],
        classe="2nde",
        subject="maths",
        skills_labels=["Calcul"],
        answer_format="short",
        memo="Penser à additionner.",
    )
    assert "\\element{" not in tex
    assert "Calculer la valeur de $2 + 3$." in tex

    if not shutil.which("pdflatex"):
        return
    base = Path(__file__).resolve().parent.parent
    eval_dir = tmp_path / "evaluations" / "2nde" / "Eval_Test"
    eval_dir.mkdir(parents=True)
    lot = generate_remediation_lot(
        str(base),
        str(eval_dir),
        "2nde",
        "maths",
        [{
            "id": "g1",
            "name": "Groupe IA",
            "skills": [{"skill_id": "calcul", "label": "Calcul"}],
            "extra_blocks": [wrapped],
            "ai_only": True,
            "memo": "Penser à additionner.",
        }],
        answer_format="short",
    )
    pdf_path = eval_dir / "exports" / "remediation" / lot["lot_id"] / lot["groups"][0]["files"]["fiche"]
    with pymupdf.open(pdf_path) as doc:
        text = "\n".join(page.get_text() for page in doc)
    assert "Penser à additionner." in text
    assert "Calculer la valeur de" in text


def test_build_remediation_elea_zip_matches_students_to_group_pdfs(tmp_path: Path) -> None:
    import zipfile

    from core.remediation_generator import build_remediation_elea_zip

    pdf_a = tmp_path / "groupe_a.pdf"
    corr_a = tmp_path / "groupe_a_corrige.pdf"
    pdf_b = tmp_path / "groupe_b.pdf"
    pdf_a.write_bytes(b"%PDF-GROUP-A")
    corr_a.write_bytes(b"%PDF-CORR-A")
    pdf_b.write_bytes(b"%PDF-GROUP-B")

    worksheet = tmp_path / "elea.csv"
    worksheet.write_text(
        "Identifiant;Nom complet;Adresse de courriel;Note\n"
        "Participant 101;Alice Dupont;alice.dupont@ecole.fr;\n"
        "Participant 202;Martin Bob;;\n",
        encoding="utf-8-sig",
    )
    out_zip = tmp_path / "feedback.zip"
    res = build_remediation_elea_zip(
        str(worksheet),
        [
            {"nom": "DUPONT", "prenom": "Alice", "email": "alice.dupont@ecole.fr", "pdf_path": str(pdf_a), "corrige_path": str(corr_a)},
            {"nom": "MARTIN", "prenom": "Bob", "email": "", "pdf_path": str(pdf_b)},
        ],
        str(out_zip),
    )
    assert res == {"elea_total": 2, "matched_count": 2, "pdfs_added": 3}
    with zipfile.ZipFile(out_zip) as zf:
        names = sorted(zf.namelist())
        assert names == [
            "Alice Dupont_101_assignsubmission_file_fiche_entrainement.pdf",
            "Alice Dupont_101_assignsubmission_file_fiche_entrainement_corrige.pdf",
            "Martin Bob_202_assignsubmission_file_fiche_entrainement.pdf",
        ]
        assert zf.read(names[0]) == b"%PDF-GROUP-A"
        assert zf.read(names[1]) == b"%PDF-CORR-A"
        assert zf.read(names[2]) == b"%PDF-GROUP-B"


def test_remediation_elea_config_and_sync_job(web, monkeypatch) -> None:
    from core import elea_client

    client, headers = web["client"], web["headers"]
    cfg = client.get(_url("/elea/config"), headers=headers)
    assert cfg.status_code == 200
    assert "Entraînement" in cfg.json()["suggested_title"]

    # Générer d'abord un lot
    monkeypatch.setattr("core.compiler.run_latex_compilation", _capture_compile([]))
    lot_resp = client.post(_url("/lot"), headers=headers, json={"nb_questions": 2, "answer_format": "short"})
    assert lot_resp.status_code == 202
    lot_job = _wait_job(client, headers, lot_resp.json()["job_id"])
    assert lot_job["status"] == "done"
    lot_id = web["app"].state.job_manager.get(lot_resp.json()["job_id"]).result["lot_id"]

    # Validation URL / titre
    bad_url = client.post(
        _url("/elea/sync"),
        headers=headers,
        json={"lot_id": lot_id, "target_url": "https://elea.example.fr/login/index.php", "create_title": "Test"},
    )
    assert bad_url.status_code == 400
    no_title = client.post(
        _url("/elea/sync"),
        headers=headers,
        json={"lot_id": lot_id, "target_url": "https://elea.example.fr/course/view.php?id=12", "create_title": ""},
    )
    assert no_title.status_code == 400

    captured: dict[str, Any] = {}

    def fake_sync(target_url, profile_dir, out_dir, build_bundle_fn, create_title=None, section=None,
                  max_grade=20.0, upload_grades=True, status_cb=None):
        captured["upload_grades"] = upload_grades
        captured["create_title"] = create_title
        ws = Path(out_dir) / "ws.csv"
        ws.parent.mkdir(parents=True, exist_ok=True)
        ws.write_text("Identifiant,Nom complet\nParticipant 77,Alice Dupont\n", encoding="utf-8")
        out_zip = str(Path(out_dir) / "elea_feedback.zip")
        bundle = build_bundle_fn(str(ws), str(Path(out_dir) / "unused.csv"), out_zip)
        return {
            "assign_url": "https://elea.example.fr/mod/assign/view.php?id=99",
            "bundle": bundle,
            "zip_summary": "1 fichier envoyé",
        }

    monkeypatch.setattr(elea_client, "sync_to_elea", fake_sync)
    sync_resp = client.post(
        _url("/elea/sync"),
        headers=headers,
        json={
            "lot_id": lot_id,
            "target_url": "https://elea.example.fr/course/view.php?id=12",
            "create_title": "Entraînement 1NSI",
            "section": "Remédiation",
        },
    )
    assert sync_resp.status_code == 202, sync_resp.text
    job = _wait_job(client, headers, sync_resp.json()["job_id"])
    assert job["status"] == "done", job
    assert captured["upload_grades"] is False
    assert captured["create_title"] == "Entraînement 1NSI"
    res = web["app"].state.job_manager.get(sync_resp.json()["job_id"]).result
    assert res["assign_url"].endswith("id=99") and res["pdfs_added"] == 2

    html = client.get("/suivi", headers=headers).text
    assert "Diffuser sur Éléa" in html and "launchRemElea" in html
    js = (Path(__file__).resolve().parent.parent / "web" / "static" / "js" / "tracking.js").read_text(encoding="utf-8")
    assert "openRemElea" in js and "/elea/sync" in js
