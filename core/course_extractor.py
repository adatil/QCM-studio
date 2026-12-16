# SPDX-License-Identifier: AGPL-3.0-or-later
"""Extraction sécurisée de texte depuis un support de cours (PDF, TeX, Markdown, HTML, DOCX, ODT, PPTX)."""

from __future__ import annotations

import io
import re
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from core import ai_service

__all__ = [
    "ALLOWED_COURSE_EXTENSIONS",
    "MAX_COURSE_FILE_BYTES",
    "MAX_COURSE_TEXT_CHARS",
    "MAX_ZIP_UNCOMPRESSED",
    "MIN_COURSE_TEXT_CHARS",
    "CourseExtractError",
    "extract_text_from_bytes",
    "extract_text_from_course_relpath",
    "extract_text_from_raw",
    "suggest_theme_slug",
]

ALLOWED_COURSE_EXTENSIONS = frozenset({".pdf", ".tex", ".txt", ".md", ".html", ".htm", ".docx", ".odt", ".pptx"})
MAX_COURSE_FILE_BYTES = 15 * 1024 * 1024  # 15 MiB
MAX_COURSE_TEXT_CHARS = 18_000
MAX_ZIP_UNCOMPRESSED = 25 * 1024 * 1024  # 25 MiB
MIN_COURSE_TEXT_CHARS = 20

_DOC_BODY_RE = re.compile(r"\\begin\{document\}([\s\S]*?)\\end\{document\}")
_FULL_LINE_COMMENT_RE = re.compile(r"^[ \t]*%[^\n]*$", re.MULTILINE)
_BLOCK_TAGS = frozenset({"p", "div", "br", "li", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "section", "article"})
_IGNORE_TAGS = frozenset({"script", "style", "noscript"})


class CourseExtractError(ValueError):
    """Erreur d'extraction ou de validation d'un support de cours."""


def suggest_theme_slug(raw: str) -> str:
    """Dérive un identifiant de thème ASCII sûr (≤ 60 car., ne finissant pas par un chiffre)."""
    text = str(raw or "").strip()
    if text:
        suffix = Path(text).suffix.lower()
        if suffix in ALLOWED_COURSE_EXTENSIONS:
            text = Path(text).stem
    slug = ai_service.sanitize_theme_name(text)
    slug = re.sub(r"-{2,}", "-", slug).strip("-") or "questions"
    if len(slug) > 60:
        slug = slug[:60].rstrip("-")
        if not slug:
            slug = "questions"
        if slug[-1].isdigit():
            slug = f"{slug[:58].rstrip('-')}-q"
    if slug[-1].isdigit():
        slug = f"{slug}-q"
    return slug


def _truncate_clean(text: str, max_chars: int = MAX_COURSE_TEXT_CHARS) -> tuple[str, bool]:
    """Normalise les espaces/lignes vides et tronque proprement à ``max_chars``."""
    normalized = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in normalized.split("\n")]
    cleaned = "\n".join(lines)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    if len(cleaned) <= max_chars:
        return cleaned, False
    cut = cleaned[:max_chars]
    # Préférer une coupure sur une fin de paragraphe ou un espace
    para_break = cut.rfind("\n\n")
    if para_break >= int(max_chars * 0.7):
        cut = cut[:para_break]
    else:
        space_break = cut.rfind(" ")
        if space_break >= int(max_chars * 0.8):
            cut = cut[:space_break]
    return cut.rstrip(), True


def _decode_text(data: bytes) -> str:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("latin-1", errors="replace")


def _extract_pdf(data: bytes) -> str:
    import fitz

    try:
        doc = fitz.open(stream=data, filetype="pdf")
    except Exception as exc:
        raise CourseExtractError(f"PDF illisible : {exc}") from exc
    try:
        pages = [page.get_text("text") or "" for page in doc]
    finally:
        doc.close()
    text = "\n\n".join(p.strip() for p in pages if p and p.strip())
    if not text.strip():
        raise CourseExtractError(
            "Ce PDF ne contient aucun texte extractible (probablement un scan image) : "
            "utilisez l'OCR ou collez le texte du cours."
        )
    return text


def _extract_tex(data: bytes) -> str:
    raw = _decode_text(data)
    m = _DOC_BODY_RE.search(raw)
    body = m.group(1) if m else raw
    return _FULL_LINE_COMMENT_RE.sub("", body)


def _extract_plain(data: bytes) -> str:
    return _decode_text(data)


class _VisibleHTMLParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._ignore_depth = 0
        self._parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in _IGNORE_TAGS:
            self._ignore_depth += 1
        elif self._ignore_depth == 0 and t in _BLOCK_TAGS:
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in _IGNORE_TAGS and self._ignore_depth > 0:
            self._ignore_depth -= 1
        elif self._ignore_depth == 0 and t in _BLOCK_TAGS:
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._ignore_depth == 0 and data:
            self._parts.append(data)

    def text(self) -> str:
        return "".join(self._parts)


def _extract_html(data: bytes) -> str:
    parser = _VisibleHTMLParser()
    parser.feed(_decode_text(data))
    parser.close()
    return parser.text()


def _read_zip_member(data: bytes, member_name: str, label: str) -> bytes:
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise CourseExtractError(f"Archive {label} invalide ou corrompue.") from exc
    with zf:
        total_uncompressed = sum(max(0, info.file_size) for info in zf.infolist())
        if total_uncompressed > MAX_ZIP_UNCOMPRESSED:
            raise CourseExtractError(f"Archive {label} trop volumineuse après décompression.")
        try:
            info = zf.getinfo(member_name)
        except KeyError as exc:
            raise CourseExtractError(f"Contenu {member_name} introuvable dans le fichier {label}.") from exc
        if info.file_size > MAX_ZIP_UNCOMPRESSED:
            raise CourseExtractError(f"Contenu {member_name} trop volumineux.")
        return zf.read(info)


def _extract_docx(data: bytes) -> str:
    xml_bytes = _read_zip_member(data, "word/document.xml", "DOCX")
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as exc:
        raise CourseExtractError(f"Document DOCX invalide : {exc}") from exc
    ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    paragraphs: list[str] = []
    for para in root.iter(f"{ns}p"):
        runs = [t.text for t in para.iter(f"{ns}t") if t.text]
        line = "".join(runs).strip()
        if line:
            paragraphs.append(line)
    return "\n\n".join(paragraphs)


def _extract_odt(data: bytes) -> str:
    xml_bytes = _read_zip_member(data, "content.xml", "ODT")
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as exc:
        raise CourseExtractError(f"Document ODT invalide : {exc}") from exc
    ns = "{urn:oasis:names:tc:opendocument:xmlns:text:1.0}"
    blocks: list[str] = []
    for elem in root.iter():
        if elem.tag in (f"{ns}p", f"{ns}h"):
            txt = "".join(elem.itertext()).strip()
            if txt:
                blocks.append(txt)
    return "\n\n".join(blocks)


def _extract_pptx(data: bytes) -> str:
    from pptx import Presentation

    if len(data) > MAX_COURSE_FILE_BYTES:
        raise CourseExtractError("Présentation PPTX trop volumineuse.")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            if sum(max(0, info.file_size) for info in zf.infolist()) > MAX_ZIP_UNCOMPRESSED:
                raise CourseExtractError("Archive PPTX trop volumineuse après décompression.")
    except zipfile.BadZipFile as exc:
        raise CourseExtractError("Présentation PPTX invalide ou corrompue.") from exc

    try:
        prs = Presentation(io.BytesIO(data))
    except Exception as exc:
        raise CourseExtractError(f"Présentation PPTX illisible : {exc}") from exc

    slides_out: list[str] = []
    for idx, slide in enumerate(prs.slides, start=1):
        chunks: list[str] = []
        for shape in slide.shapes:
            if getattr(shape, "has_text_frame", False) and shape.text_frame is not None:
                txt = shape.text_frame.text.strip()
                if txt:
                    chunks.append(txt)
            if getattr(shape, "has_table", False) and shape.table is not None:
                for row in shape.table.rows:
                    cells = [cell.text.strip() for cell in row.cells if cell.text and cell.text.strip()]
                    if cells:
                        chunks.append(" | ".join(cells))
        if chunks:
            slides_out.append(f"--- Diapositive {idx} ---\n" + "\n".join(chunks))
    return "\n\n".join(slides_out)


_EXTRACTORS = {
    ".pdf": _extract_pdf,
    ".tex": _extract_tex,
    ".txt": _extract_plain,
    ".md": _extract_plain,
    ".html": _extract_html,
    ".htm": _extract_html,
    ".docx": _extract_docx,
    ".odt": _extract_odt,
    ".pptx": _extract_pptx,
}


def _finalize_result(text: str, source_name: str, max_chars: int, theme_hint: str) -> dict[str, Any]:
    original_clean, _ = _truncate_clean(text, max(len(text) + 1, max_chars))
    if len(re.sub(r"\s+", "", original_clean)) < MIN_COURSE_TEXT_CHARS:
        raise CourseExtractError(
            f"Texte extrait insuffisant (minimum {MIN_COURSE_TEXT_CHARS} caractères utiles)."
        )
    final_text, truncated = _truncate_clean(original_clean, max_chars)
    return {
        "text": final_text,
        "char_count": len(final_text),
        "original_chars": len(original_clean),
        "truncated": truncated,
        "source_name": source_name,
        "suggested_theme": suggest_theme_slug(theme_hint),
    }


def extract_text_from_bytes(
    filename: str,
    data: bytes,
    *,
    max_chars: int = MAX_COURSE_TEXT_CHARS,
) -> dict[str, Any]:
    """Extrait et nettoie le texte d'un fichier de cours fourni en mémoire."""
    clean_name = Path(str(filename or "").strip()).name
    if not clean_name:
        raise CourseExtractError("Nom de fichier manquant.")
    if not isinstance(data, (bytes, bytearray)) or not data:
        raise CourseExtractError("Fichier vide.")
    if len(data) > MAX_COURSE_FILE_BYTES:
        raise CourseExtractError(
            f"Fichier trop volumineux (maximum {MAX_COURSE_FILE_BYTES // (1024 * 1024)} Mo)."
        )
    ext = Path(clean_name).suffix.lower()
    extractor = _EXTRACTORS.get(ext)
    if extractor is None:
        raise CourseExtractError(
            f"Format non pris en charge ({ext or 'sans extension'}). "
            f"Formats acceptés : {', '.join(sorted(ALLOWED_COURSE_EXTENSIONS))}."
        )
    raw = extractor(bytes(data))
    return _finalize_result(raw, clean_name, max_chars, clean_name)


def extract_text_from_course_relpath(
    courses_root: Path,
    relpath: str,
    *,
    max_chars: int = MAX_COURSE_TEXT_CHARS,
) -> dict[str, Any]:
    """Extrait le texte d'un support du dossier de cours local (anti-traversée)."""
    root = Path(courses_root)
    if not root.is_dir():
        raise CourseExtractError("Dossier de cours local introuvable ou non configuré.")
    rel = str(relpath or "").strip()
    if not rel or rel.startswith(("/", "\\")) or ".." in Path(rel).parts:
        raise CourseExtractError("Chemin de cours invalide.")
    root_resolved = root.resolve()
    target = (root_resolved / rel).resolve()
    if not target.is_relative_to(root_resolved) or not target.is_file():
        raise CourseExtractError("Support de cours introuvable.")
    size = target.stat().st_size
    if size > MAX_COURSE_FILE_BYTES:
        raise CourseExtractError(
            f"Fichier trop volumineux (maximum {MAX_COURSE_FILE_BYTES // (1024 * 1024)} Mo)."
        )
    return extract_text_from_bytes(target.name, target.read_bytes(), max_chars=max_chars)


def extract_text_from_raw(
    raw_text: str,
    *,
    source_name: str = "Extrait collé",
    max_chars: int = MAX_COURSE_TEXT_CHARS,
) -> dict[str, Any]:
    """Nettoie et valide un extrait de cours collé manuellement."""
    if not isinstance(raw_text, str) or not raw_text.strip():
        raise CourseExtractError("Extrait de cours vide.")
    return _finalize_result(raw_text, source_name, max_chars, source_name)
