# SPDX-License-Identifier: AGPL-3.0-or-later
import json
import os
import re
import shutil
import subprocess
from pathlib import Path


def _env_timeout(var, default):
    """Délai (s) configurable par variable d'environnement, avec repli sûr."""
    try:
        val = int(os.environ.get(var, default))
        return val if val > 0 else default
    except (TypeError, ValueError):
        return default


# Délais maximaux des outils externes (configurables sans toucher au code)
MAKE_TIMEOUT_S = _env_timeout("AMC_MAKE_TIMEOUT", 300)        # make prepare / catalogue
PDFLATEX_TIMEOUT_S = _env_timeout("AMC_PDFLATEX_TIMEOUT", 180)  # une passe pdflatex isolée
PREVIEW_TIMEOUT_S = _env_timeout("AMC_PREVIEW_TIMEOUT", 60)     # aperçus de la loupe (PyMuPDF)


def subprocess_hidden_kwargs() -> dict:
    """Options ``subprocess`` pour masquer la fenêtre console sur Windows."""
    if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {}


def link_or_copy_dir(src, dst) -> None:
    """Crée un lien symbolique vers ``src`` en ``dst``, avec repli par copie (Windows sans droits admin)."""
    src_p = Path(src)
    dst_p = Path(dst)
    if not src_p.is_dir():
        return
    try:
        os.symlink(src_p, dst_p, target_is_directory=True)
    except (OSError, NotImplementedError):
        shutil.copytree(src_p, dst_p, dirs_exist_ok=True)


def _embedded_pdflatex_candidates(app_dir: Path | None = None) -> list[Path]:
    """Chemins possibles d'un TinyTeX embarqué dans un pack portable."""
    from core.paths import code_root

    root = Path(app_dir).resolve() if app_dir is not None else code_root()
    exe_names = ("pdflatex.exe", "pdflatex") if os.name == "nt" else ("pdflatex", "pdflatex.exe")
    out: list[Path] = []
    for base in (root, root.parent):
        tiny = base / "tinytex" / "bin"
        if not tiny.is_dir():
            continue
        for sub in ("windows", "win32"):
            for exe in exe_names:
                cand = tiny / sub / exe
                if cand.is_file():
                    out.append(cand)
        for child in sorted(tiny.iterdir()):
            if not child.is_dir() or child.name in ("windows", "win32"):
                continue
            for exe in exe_names:
                cand = child / exe
                if cand.is_file():
                    out.append(cand)
    return out


def _latex_user_prefs() -> tuple[bool, str]:
    """Lit ``prefer_system_latex`` et ``pdflatex_path`` depuis ``config.json`` (silencieux si absent)."""
    from core.paths import resolve_paths

    cfg = resolve_paths().config_file
    if not cfg.is_file():
        return False, ""
    try:
        data = json.loads(cfg.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False, ""
    if not isinstance(data, dict):
        return False, ""
    prefer_sys = bool(data.get("prefer_system_latex", False))
    custom = data.get("pdflatex_path")
    return prefer_sys, custom.strip() if isinstance(custom, str) else ""


def find_pdflatex(prefer_system: bool | None = None, app_dir: Path | None = None) -> str | None:
    """Résout le binaire ``pdflatex`` (personnalisé > TinyTeX embarqué ou système selon préférence)."""
    cfg_prefer, custom_path = _latex_user_prefs()
    if custom_path and Path(custom_path).is_file():
        return custom_path
    use_sys = cfg_prefer if prefer_system is None else bool(prefer_system)
    sys_exe = shutil.which("pdflatex")
    embedded = _embedded_pdflatex_candidates(app_dir)
    if use_sys:
        if sys_exe:
            return sys_exe
        return str(embedded[0]) if embedded else None
    if embedded:
        return str(embedded[0])
    return sys_exe


def build_latex_env(
    base_env: dict[str, str] | None = None,
    texinputs: list[str | Path] | None = None,
    pdflatex_exe: str | None = None,
) -> dict[str, str]:
    """Construit l'environnement d'exécution LaTeX (``PATH`` + ``TEXINPUTS`` avec ``os.pathsep``)."""
    env = dict(base_env if base_env is not None else os.environ)
    if pdflatex_exe:
        exe_path = Path(pdflatex_exe)
        if exe_path.is_absolute():
            bin_dir = str(exe_path.parent)
            cur_path = env.get("PATH", "")
            parts = cur_path.split(os.pathsep) if cur_path else []
            if bin_dir not in parts:
                env["PATH"] = f"{bin_dir}{os.pathsep}{cur_path}" if cur_path else bin_dir
    if texinputs:
        entries = [Path(p).as_posix() if isinstance(p, Path) else str(p) for p in texinputs]
        existing = env.get("TEXINPUTS", "")
        joined = os.pathsep.join(entries) + os.pathsep
        env["TEXINPUTS"] = f"{joined}{existing}" if existing else joined
    return env

def extract_latex_errors(log_content):
    """Extrait les blocs d'erreur pertinents du log LaTeX."""
    errors = []
    lines = log_content.splitlines()
    i = 0
    while i < len(lines):
        if lines[i].startswith("!"):
            block = [lines[i]]
            i += 1
            while i < len(lines) and not lines[i].startswith("!"):
                stripped = lines[i].strip()
                if stripped:
                    block.append(lines[i])
                if re.match(r"^l\.\d+", lines[i]):
                    i += 1
                    break
                i += 1
            errors.append("\n".join(block))
        else:
            i += 1
    return errors

def enforce_no_shell_escape(args):
    """Retire toute option ``shell-escape`` / ``enable-write18`` et place ``-no-shell-escape`` en tête."""
    blocked = {"shell-escape", "no-shell-escape", "shell-restricted", "enable-write18", "disable-write18"}
    kept = [a for a in args if str(a).lstrip("-") not in blocked]
    return ["-no-shell-escape", *kept]


def run_latex_compilation(cmd, cwd, timeout=None, env=None):
    """Exécute pdflatex ou un make et renvoie le code de retour, stdout et stderr.

    timeout : délai maximal en secondes (défaut MAKE_TIMEOUT_S = 300 s,
    modifiable via la variable d'environnement AMC_MAKE_TIMEOUT).

    Sécurité : ``-no-shell-escape`` est toujours imposé à pdflatex (questions générées par IA,
    LaTeX édité par l'utilisateur) ; un ``-shell-escape`` explicite est refusé.
    """
    if timeout is None:
        timeout = MAKE_TIMEOUT_S
    cmd_list = list(cmd)
    resolved_exe = None
    if cmd_list and cmd_list[0] == "pdflatex":
        cmd_list = [cmd_list[0], *enforce_no_shell_escape(cmd_list[1:])]
        resolved_exe = find_pdflatex()
        if resolved_exe:
            cmd_list[0] = resolved_exe
    run_env = build_latex_env(env, pdflatex_exe=resolved_exe) if (env is not None or resolved_exe) else None
    try:
        res = subprocess.run(
            cmd_list,
            capture_output=True,
            text=True,
            cwd=cwd,
            env=run_env,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            **subprocess_hidden_kwargs(),
        )
        return res.returncode, res.stdout, res.stderr
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout if isinstance(exc.stdout, str) else (exc.stdout.decode("utf-8", errors="replace") if exc.stdout else "")
        err = exc.stderr if isinstance(exc.stderr, str) else (exc.stderr.decode("utf-8", errors="replace") if exc.stderr else "")
        timeout_msg = f"Timeout dépassé ({timeout}s) lors de la compilation LaTeX."
        err = f"{err}\n{timeout_msg}".strip() if err else timeout_msg
        return -1, out, err
