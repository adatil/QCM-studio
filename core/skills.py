# SPDX-License-Identifier: AGPL-3.0-or-later
"""Résolution centralisée des compétences (tags ``% skill:`` et titres de générateurs).

Priorité pour déterminer la compétence d'une question (``qid``) :
1. Tag explicite ``% skill: <Libellé>`` (ou ``% competence:`` / ``% tag:``) dans le bloc
   ``\\begin{question}{<qid>}`` du fichier ``.tex`` — regroupe automatiquement toutes les
   questions partageant le même libellé ;
2. Pour les questions dynamiques (``dyn-*``), le titre français défini dans ``core/generators/`` ;
3. En repli pour une question statique sans tag : libellé lisible dérivé du titre du fichier
   de thème (ex. ``Évolutions et variations (auto-evol-01)``) ou de l'ID normalisé.
"""

from __future__ import annotations

import os
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from core.generators import get_template_by_id
from core.paths import bank_root
from core.short_mosaic_helpers import normalize_skill_id

_SKILL_TAG_RE = re.compile(
    r"^\s*%\s*(?:skill|comp[eé]tence|tag)\s*:\s*(.+?)\s*$",
    re.IGNORECASE | re.MULTILINE,
)
_QBLOCK_RE = re.compile(
    r"\\begin\{question(?:mult)?\}\{([^}]+)\}(.*?)\\end\{question(?:mult)?\}",
    re.DOTALL,
)
_HEADER_TITLE_RE = re.compile(r"^\s*%\s*Banque de questions\s*[—–-]\s*(.+)$", re.MULTILINE)


def slugify_skill(label: str) -> str:
    """Convertit un libellé de compétence en identifiant ASCII stable (ex. ``skill-taux-evolution``)."""
    norm = unicodedata.normalize("NFKD", str(label or ""))
    ascii_str = norm.encode("ascii", "ignore").decode("ascii").lower()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_str).strip("-")
    return f"skill-{slug}" if slug else ""


def extract_skill_tag(latex_block: str) -> str:
    """Extrait le libellé d'un commentaire ``% skill: ...`` dans un bloc LaTeX (ou ``""``)."""
    m = _SKILL_TAG_RE.search(latex_block or "")
    if not m:
        return ""
    return re.sub(r"\s+", " ", m.group(1)).strip()


def _extract_theme_title(tex_content: str, theme_slug: str) -> str:
    """Extrait un titre lisible depuis l'en-tête du ``.tex``, sinon humanise le nom de fichier."""
    m = _HEADER_TITLE_RE.search(tex_content[:600])
    if m:
        raw = m.group(1).strip()
        # Retire un éventuel "(BO du ...)" final
        raw = re.sub(r"\s*\([^)]*BO[^)]*\)\s*$", "", raw).strip()
        parts = [p.strip() for p in re.split(r"\s*[—–]\s*", raw) if p.strip()]
        if parts:
            return parts[-1]
    pretty = theme_slug.replace("-", " ").replace("_", " ").strip()
    return pretty[:1].upper() + pretty[1:] if pretty else ""


@dataclass(frozen=True)
class SkillInfo:
    skill_id: str
    label: str
    theme: str = ""
    explicit: bool = False


class SkillResolver:
    """Index des compétences construites depuis la banque ``.tex`` et ``core/generators/``."""

    def __init__(self, base_dir: str | os.PathLike[str] | None = None) -> None:
        self._by_qid: dict[str, SkillInfo] = {}
        self._by_skill_id: dict[str, str] = {}
        self._theme_titles: dict[str, str] = {}
        if base_dir is not None:
            self._scan_bank(Path(base_dir))

    def _scan_bank(self, base_dir: Path) -> None:
        q_root = bank_root(base_dir)
        if not q_root.is_dir():
            return
        for tex_path in sorted(q_root.rglob("*.tex")):
            theme_slug = tex_path.stem
            try:
                content = tex_path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            theme_title = _extract_theme_title(content, theme_slug)
            if theme_title:
                self._theme_titles[theme_slug] = theme_title
            for m in _QBLOCK_RE.finditer(content):
                qid = m.group(1).strip()
                body = m.group(2)
                tag = extract_skill_tag(body)
                if tag:
                    sid = slugify_skill(tag) or normalize_skill_id(qid)
                    info = SkillInfo(skill_id=sid, label=tag, theme=theme_slug, explicit=True)
                    self._by_qid[qid] = info
                    self._by_qid[normalize_skill_id(qid)] = info
                    self._by_skill_id[sid] = tag
                else:
                    norm = normalize_skill_id(qid)
                    if norm and norm not in self._by_qid:
                        # Numéro court si l'ID finit par -01, -12, etc.
                        m_num = re.search(r"-(\d+)$", norm)
                        suffix = f" #{int(m_num.group(1))}" if m_num else ""
                        lbl = f"{theme_title}{suffix}" if theme_title else norm
                        self._by_qid[norm] = SkillInfo(
                            skill_id=norm,
                            label=lbl,
                            theme=theme_slug,
                            explicit=False,
                        )

    def resolve(self, qid: str, theme_hint: str = "") -> SkillInfo:
        """Résout ``(skill_id, label, theme)`` pour un ``qid`` donné."""
        raw = str(qid or "").strip()
        norm = normalize_skill_id(raw)
        if not norm:
            return SkillInfo(skill_id="", label="", theme=theme_hint)

        # 1. Tag explicite % skill: trouvé dans la banque .tex
        hit = self._by_qid.get(raw) or self._by_qid.get(norm)
        if hit is not None and hit.explicit:
            return hit

        # 2. Générateur dynamique (dyn-*) → titre français officiel
        tpl = get_template_by_id(norm)
        if tpl is not None:
            return SkillInfo(
                skill_id=norm,
                label=tpl.title,
                theme=tpl.theme or theme_hint,
                explicit=True,
            )

        # 3. Question statique sans tag explicite
        if hit is not None:
            return hit

        # 4. Repli : si skill_id déjà connu (ex. slug transmis par l'UI)
        if norm in self._by_skill_id:
            return SkillInfo(skill_id=norm, label=self._by_skill_id[norm], theme=theme_hint, explicit=True)

        th_title = self._theme_titles.get(theme_hint, "")
        if th_title:
            return SkillInfo(skill_id=norm, label=f"{th_title} ({norm})", theme=theme_hint, explicit=False)
        return SkillInfo(skill_id=norm, label=norm, theme=theme_hint, explicit=False)

    def label_for_skill_id(self, skill_id: str, theme_hint: str = "") -> str:
        """Retourne le libellé lisible pour un ``skill_id`` déjà normalisé."""
        sid = str(skill_id or "").strip()
        if not sid:
            return ""
        if sid in self._by_skill_id:
            return self._by_skill_id[sid]
        return self.resolve(sid, theme_hint=theme_hint).label


def build_skill_resolver(base_dir: str | os.PathLike[str] | None = None) -> SkillResolver:
    """Construit un :class:`SkillResolver` sur ``base_dir``."""
    return SkillResolver(base_dir)
