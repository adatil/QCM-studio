#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Appels communs aux CLI d'IA locales (Claude Code CLI et Antigravity `agy`).

Point unique pour : la détection des exécutables, les options de sécurité, les
délais maximaux, la gestion des erreurs et la bascule Claude → agy. Utilisé par
core/ai_service.py (génération de questions), core/short_answer_grader.py
(pré-correction des réponses courtes) et, via ce dernier, core/name_recognizer.py.

Sécurité :
- Claude : soit aucun outil (`--tools ""`, génération de texte), soit l'outil Read
  uniquement, limité aux dossiers passés via `--add-dir` (lecture d'images).
- agy : jamais `--dangerously-skip-permissions` ; `--sandbox` + mode headless
  (les outils soumis à permission sont refusés automatiquement).
- Exécution dans un dossier de travail dédié (temporaire si non fourni).
"""

import os
import re
import shutil
import subprocess
import tempfile

from core import config

DEFAULT_TIMEOUT_S = 120


class AICliError(RuntimeError):
    """Échec d'une CLI d'IA (code de retour non nul ou réponse vide)."""

    def __init__(self, message, returncode=None, engine=None):
        super().__init__(message)
        self.returncode = returncode
        self.engine = engine


class AICliTimeout(TimeoutError):
    """Délai maximal dépassé pour une CLI d'IA."""


# ---------------------------------------------------------------------------
# Détection des exécutables
# ---------------------------------------------------------------------------
def get_claude_cli_path():
    """Exécutable claude : config (paths.claude_cli / AMC_CLAUDE_CLI), sinon PATH, sinon emplacement npm usuel."""
    return (
        config.path("paths", "claude_cli")
        or shutil.which("claude")
        or os.path.expanduser("~/.npm-global/bin/claude")
    )


def get_agy_cli_path():
    """Exécutable agy : config (paths.agy_cli / AMC_AGY_CLI), sinon PATH, sinon ~/.local/bin/agy."""
    return (
        config.path("paths", "agy_cli")
        or shutil.which("agy")
        or os.path.expanduser("~/.local/bin/agy")
    )


def cli_available(path):
    return bool(path) and (os.path.exists(path) or bool(shutil.which(path)))


def claude_available():
    return cli_available(get_claude_cli_path())


def agy_available():
    return cli_available(get_agy_cli_path())


# ---------------------------------------------------------------------------
# Utilitaires
# ---------------------------------------------------------------------------
def strip_code_fences(text):
    """Retire les clôtures Markdown ```…``` (et ```latex) d'une réponse."""
    out = (text or "").strip()
    out = re.sub(r"^```(?:latex)?\s*", "", out, flags=re.MULTILINE)
    out = re.sub(r"```\s*$", "", out, flags=re.MULTILINE)
    return out.strip()


_FALLBACK_KEYWORDS = (
    "session limit", "rate limit", "limit", "quota", "limite de session", "rate", "timeout", "timed out",
)


def should_fallback_to_agy(exc):
    """Règle unique de bascule Claude → agy (délai, quota/limite, code de retour 1)."""
    if isinstance(exc, (TimeoutError, subprocess.TimeoutExpired)):
        return True
    if isinstance(exc, AICliError) and exc.returncode == 1:
        return True
    msg = str(exc).lower()
    return any(k in msg for k in _FALLBACK_KEYWORDS) or "code 1" in msg


def _run(cmd, *, engine, timeout, cwd, input_text=None):
    own_tmp = None
    if cwd is None:
        own_tmp = tempfile.mkdtemp(prefix=f"amc_{engine}_run_")
        cwd = own_tmp
    try:
        proc = subprocess.run(
            cmd,
            input=input_text,
            capture_output=True,
            text=True,
            errors="replace",
            cwd=cwd,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise AICliTimeout(f"Le délai de l'IA {engine} ({timeout}s) a expiré.") from exc
    finally:
        if own_tmp:
            shutil.rmtree(own_tmp, ignore_errors=True)
    return proc


# ---------------------------------------------------------------------------
# Exécution
# ---------------------------------------------------------------------------
def run_claude(prompt, *, timeout=DEFAULT_TIMEOUT_S, read_dirs=(), cwd=None, strip_fences=False):
    """Exécute Claude CLI en mode non interactif et renvoie la sortie texte.

    read_dirs vide : aucun outil (prompt passé par stdin, `--tools ""`).
    read_dirs non vide : outil Read uniquement, limité à ces dossiers.
    Dans les deux cas le prompt passe par stdin (jamais visible dans la liste des processus).
    """
    cli = get_claude_cli_path()
    if not cli_available(cli):
        raise FileNotFoundError(f"L'exécutable Claude CLI est introuvable : {cli}")
    if read_dirs:
        cmd = [cli, "-p", "--output-format", "text", "--allowedTools", "Read"]
        for d in read_dirs:
            cmd += ["--add-dir", d]
        proc = _run(cmd, engine="claude", timeout=timeout, cwd=cwd or read_dirs[0], input_text=prompt)
    else:
        # Prompt via stdin (évite les soucis d'arguments multi-valeurs de --tools)
        cmd = [cli, "-p", "--tools", ""]
        proc = _run(cmd, engine="claude", timeout=timeout, cwd=cwd, input_text=prompt)

    if proc.returncode != 0:
        err = (proc.stderr or "").strip() or (proc.stdout or "").strip()
        if "session limit" in err.lower():
            raise AICliError(f"Limite de session Claude CLI atteinte :\n{err}", proc.returncode, "claude")
        raise AICliError(
            f"Claude CLI a renvoyé une erreur (code {proc.returncode}) :\n{err}", proc.returncode, "claude"
        )
    out = proc.stdout or ""
    return strip_code_fences(out) if strip_fences else out.strip()


def run_agy(prompt, *, model, timeout=DEFAULT_TIMEOUT_S, read_dirs=(), cwd=None, strip_fences=False):
    """Exécute Antigravity CLI (agy) en mode headless + sandbox et renvoie la sortie texte.

    agy n'accepte pas de prompt sur stdin (``--print "texte"`` obligatoire) : le prompt reste en
    argument. Ne jamais y mettre de données d'élèves.
    """
    cli = get_agy_cli_path()
    if not cli_available(cli):
        raise FileNotFoundError(f"L'exécutable Antigravity CLI (agy) est introuvable : {cli}")
    cmd = [cli, "-p", prompt, "--model", model]
    for d in read_dirs:
        cmd += ["--add-dir", d]
    # Jamais --dangerously-skip-permissions (audit P0) : les outils soumis à
    # permission sont refusés en headless ; --sandbox isole le terminal.
    cmd += ["--disable-slash-commands", "--sandbox"]
    proc = _run(cmd, engine="agy", timeout=timeout, cwd=cwd or (read_dirs[0] if read_dirs else None))

    if proc.returncode != 0:
        err = (proc.stderr or "").strip() or (proc.stdout or "").strip()
        raise AICliError(
            f"Antigravity CLI (agy) a renvoyé une erreur (code {proc.returncode}) :\n{err}", proc.returncode, "agy"
        )
    out = strip_code_fences(proc.stdout) if strip_fences else (proc.stdout or "").strip()
    if not out:
        details = (proc.stderr or "").strip()
        msg = (
            f"Antigravity CLI (agy) n'a produit aucun texte :\n{details}"
            if details else "Antigravity CLI (agy) a renvoyé une réponse vide."
        )
        raise AICliError(msg, proc.returncode, "agy")
    return out


def run_with_fallback(prompt, *, engine="auto", agy_model, timeout=DEFAULT_TIMEOUT_S,
                      read_dirs=(), strip_fences=False, on_status=None):
    """Exécute la CLI demandée ; en mode 'auto', Claude puis bascule sur agy.

    Retourne (texte, libellé_du_moteur).
    """
    def _agy(label_suffix=""):
        out = run_agy(prompt, model=agy_model, timeout=timeout, read_dirs=read_dirs, strip_fences=strip_fences)
        return out, f"Antigravity agy ({agy_model}){label_suffix}"

    if engine == "agy":
        return _agy()
    if engine == "claude":
        return run_claude(prompt, timeout=timeout, read_dirs=read_dirs, strip_fences=strip_fences), "Claude CLI"

    if not claude_available():
        if on_status:
            on_status(f"Claude CLI absent. Génération via Antigravity agy ({agy_model})...")
        return _agy()
    try:
        return run_claude(prompt, timeout=timeout, read_dirs=read_dirs, strip_fences=strip_fences), "Claude CLI"
    except Exception as exc:
        if not should_fallback_to_agy(exc):
            raise
        if on_status:
            reason = "Délai Claude dépassé" if isinstance(exc, TimeoutError) else "Limite Claude atteinte"
            on_status(f"⚠️ {reason}. Bascule sur Antigravity agy ({agy_model})...")
        try:
            return _agy(" [Secours auto]")
        except Exception as agy_err:
            raise RuntimeError(
                f"Échec IA :\n1. Claude CLI a échoué : {exc}\n2. La bascule sur agy a également échoué : {agy_err}"
            ) from agy_err
