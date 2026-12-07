"""Non-régression des corrections de l'audit du 07/12/2026."""

from __future__ import annotations

import csv
import io
import os
import pickle
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import compiler, latex_engine, session_store
from core.grader import Grader

SHORT_TEX = r"""
\element{calculs}{
  \begin{question}{calc-01}
    Combien vaut $2+2$ ?
    \reponsecourte{4}
  \end{question}}
"""


# --------------------------------------------------------------------------- grader


def test_export_pronote_csv_returns_output_path(tmp_path):
    students = tmp_path / "students.csv"
    with open(students, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["id", "nom", "prenom"])
        w.writerow(["101", "DUPONT", "Alice"])
    out = tmp_path / "pronote.csv"
    assert Grader().export_pronote_csv({}, str(students), str(out)) == str(out)
    assert out.is_file()


# --------------------------------------------------------------------------- latex_engine


def test_short_catalogue_second_pass_failure_without_log(tmp_path, monkeypatch):
    bank = tmp_path / "src" / "questions" / "2nde" / "maths"
    bank.mkdir(parents=True)
    (bank / "calculs.tex").write_text(SHORT_TEX, encoding="utf-8")
    (tmp_path / "core").mkdir()
    calls = []

    def fake_compile(cmd, cwd, timeout=None, env=None):
        calls.append(cmd)
        return (0, "", "") if len(calls) == 1 else (1, "sortie passe 2", "erreur passe 2")

    monkeypatch.setattr(compiler, "run_latex_compilation", fake_compile)
    monkeypatch.setattr(compiler, "link_or_copy_dir", lambda src, dst: None)
    ok, log = latex_engine.compile_short_catalogue(
        str(tmp_path), "2nde", "maths", ["calculs"], str(tmp_path / "out.pdf"), banque_dir=str(tmp_path / "src" / "questions")
    )
    assert ok is False
    assert "sortie passe 2" in log and "erreur passe 2" in log


# --------------------------------------------------------------------------- correction_service


def test_unique_scan_pdf_path_after_many_duplicates(tmp_path):
    from web.services.correction_service import _unique_scan_pdf_path

    (tmp_path / "scan.pdf").write_bytes(b"")
    for idx in range(2, 1000):
        (tmp_path / f"scan_{idx}.pdf").write_bytes(b"")
    path = _unique_scan_pdf_path(tmp_path, "scan.pdf")
    assert path.parent == tmp_path and not path.exists()
    assert path.name.startswith("scan_") and path.suffix == ".pdf"


# --------------------------------------------------------------------------- pdflatex : -no-shell-escape


@pytest.mark.parametrize(
    "cmd",
    [
        ["pdflatex", "-interaction=nonstopmode", "a.tex"],
        ["pdflatex", "-shell-escape", "a.tex"],
        ["pdflatex", "--enable-write18", "-no-shell-escape", "a.tex"],
    ],
)
def test_run_latex_compilation_always_disables_shell_escape(monkeypatch, tmp_path, cmd):
    seen = {}

    def fake_run(cmd_list, **kwargs):
        seen["cmd"] = cmd_list
        return subprocess.CompletedProcess(cmd_list, 0, "", "")

    monkeypatch.setattr(compiler, "find_pdflatex", lambda *a, **k: None)
    monkeypatch.setattr(compiler.subprocess, "run", fake_run)
    compiler.run_latex_compilation(cmd, cwd=str(tmp_path))
    args = seen["cmd"][1:]
    assert args[0] == "-no-shell-escape"
    assert args.count("-no-shell-escape") == 1
    assert not any(a.lstrip("-") in ("shell-escape", "enable-write18") for a in args)
    assert args[-1] == "a.tex"


def test_run_latex_compilation_leaves_other_commands(monkeypatch, tmp_path):
    seen = {}
    monkeypatch.setattr(
        compiler.subprocess,
        "run",
        lambda cmd_list, **kw: seen.setdefault("cmd", cmd_list) and subprocess.CompletedProcess(cmd_list, 0, "", ""),
    )
    compiler.run_latex_compilation(["make", "clean"], cwd=str(tmp_path))
    assert seen["cmd"] == ["make", "clean"]


# --------------------------------------------------------------------------- session pickle héritée


def _write_pkl(eval_dir: Path, payload) -> None:
    with open(session_store.legacy_pickle_path(str(eval_dir)), "wb") as f:
        pickle.dump(payload, f)


def test_legacy_pickle_with_numpy_still_loads(tmp_path):
    _write_pkl(tmp_path, {"scan_results": {"1": {"img": np.arange(6, dtype=np.uint8).reshape(2, 3)}}, "n": 1})
    payload = session_store._load_legacy_pickle(str(tmp_path))
    assert payload["n"] == 1
    assert payload["scan_results"]["1"]["img"].shape == (2, 3)


class _Evil:
    def __reduce__(self):
        return (os.system, ("echo pwned > /dev/null",))


def test_legacy_pickle_rejects_arbitrary_globals(tmp_path):
    _write_pkl(tmp_path, {"x": _Evil()})
    with pytest.raises(session_store.SessionStoreError, match="non autorisé"):
        session_store._load_legacy_pickle(str(tmp_path))


def test_safe_unpickler_rejects_builtins_eval():
    data = b"cbuiltins\neval\n(V1+1\ntR."
    with pytest.raises(pickle.UnpicklingError):
        session_store._SafeUnpickler(io.BytesIO(data)).load()
