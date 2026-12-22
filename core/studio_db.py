# SPDX-License-Identifier: AGPL-3.0-or-later
"""Index SQLite ``studio.db`` : architecture hybride « fichiers = source de vérité ».

Les fichiers restent la **seule source de vérité** (banque ``.tex``, ``evaluations/*/{meta,
answer_key,scores}.json``, CSV) ; ``studio.db`` n'en est qu'un **index dérivé**, reconstruit
automatiquement et supprimable sans perte (``sqlite3`` de la bibliothèque standard, aucune
dépendance externe). Emplacement : :func:`core.paths.studio_db_path` (``<workspace>/studio.db``).

Rôle 1 — index de la banque (:meth:`StudioDB.refresh_bank`)
    Chaque ``.tex`` est ré-indexé dès que sa taille, sa date de modification ou sa classification
    (arborescence) change ; les fichiers disparus sont retirés. Deux organisations coexistent
    (voir :mod:`core.bank_levels`) : ``<niveau>/<matière>/[<domaine>/…]<thème>.tex`` (historique,
    ``demo/banque`` ; ex. ``2nde/maths/automatismes/…``) et ``<matière>/[<domaine>/…]<thème>.tex``
    (niveaux portés par ``% niveaux:``). Tags normalisés
    indexés : ``% skill:`` (ou ``% competence:`` / ``% tag:``), ``% niveaux:``, ``% diff:`` (ou
    ``% difficulte:``) et ``% format:`` (ou ``% qcm-only`` / ``% short-ok``). Les générateurs
    dynamiques (``core.generators``) sont indexés aussi (``dynamic = 1``).

Rôle 2 — base d'activité & suivi (:meth:`StudioDB.sync_evaluations`)
    Synchronisation incrémentale depuis ``evaluations/`` : seule une évaluation dont un fichier
    (``meta.json``, ``answer_key.json``, ``scores.json``, ``session.json``, ``students.csv``,
    exports Pronote…) a changé est relue. Les fichiers JSON / CSV ne sont jamais modifiés.

Toute erreur SQLite est absorbée par :func:`open_db` (``None``) : les appelants retombent alors sur
la lecture directe des fichiers. ``QCM_STUDIO_DB=0`` désactive complètement l'index.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import threading
import time
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from core import bank_levels
from core.paths import studio_db_path

logger = logging.getLogger(__name__)

__all__ = [
    "DISABLE_ENV",
    "PREVIEW_TEXT_MAX",
    "SCHEMA_VERSION",
    "IndexedBlock",
    "StudioDB",
    "enabled",
    "extract_diff_tag",
    "extract_format_tag",
    "open_db",
    "preview_text",
]

SCHEMA_VERSION = 2
DISABLE_ENV = "QCM_STUDIO_DB"
PREVIEW_TEXT_MAX = 220
EVAL_SIGNATURE_FILES = (
    "meta.json",
    "answer_key.json",
    "scores.json",
    "session.json",
    "correction_session.pkl",
    "notes_pronote.csv",
    os.path.join("exports", "notes_pronote.csv"),
    "students.csv",
)

_QUESTION_HEAD_RE = re.compile(r"\\begin\{(question(?:mult)?)\}\{([^}]+)\}")
_STATEMENT_END_RE = re.compile(r"\\begin\{(?:choices|reponses)(?:horiz)?\}|\\reponsecourte\b")
_DIFF_TAG_RE = re.compile(
    r"^[ \t]*(?<!\\)%[ \t]*(?:diff|difficult[eé]|difficulty)[ \t]*:[ \t]*(?P<value>[^\n]*?)[ \t]*$",
    re.IGNORECASE | re.MULTILINE,
)
_FORMAT_TAG_RE = re.compile(
    r"^[ \t]*(?<!\\)%[ \t]*(?:format[ \t]*:[ \t]*(?P<value>[\w-]+)|(?P<flag>qcm-only|short-ok)\b)",
    re.IGNORECASE | re.MULTILINE,
)
_ELEMENT_START_RE = re.compile(r"\\element\s*\{")
# Copies rattachées à un élève (mêmes exclusions que core/student_tracker.py)
_VALID_SID = "a.sid != '' AND upper(a.sid) != 'UNMATCHED' AND upper(a.sid) NOT LIKE 'ANON%'"

_LOCKS: dict[str, threading.RLock] = {}
_LOCKS_GUARD = threading.Lock()


def enabled() -> bool:
    """Index actif sauf si ``QCM_STUDIO_DB`` vaut ``0`` / ``off`` / ``false`` / ``no``."""
    return (os.environ.get(DISABLE_ENV) or "").strip().lower() not in {"0", "off", "false", "no"}


def _lock_for(path: Path) -> threading.RLock:
    key = os.fspath(path)
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(key, threading.RLock())


# --------------------------------------------------------------------------- extraction des tags


def preview_text(block: str, head_end: int, fmt: str) -> str:
    """Aperçu texte d'une question (énoncé sans les réponses), tronqué à ``PREVIEW_TEXT_MAX``."""
    from core.latex_engine import latex_to_plain_display, resolve_qcmoucourt

    statement = _STATEMENT_END_RE.split(block[head_end:], maxsplit=1)[0]
    text = latex_to_plain_display(resolve_qcmoucourt(statement, answer_format=fmt))
    return text if len(text) <= PREVIEW_TEXT_MAX else text[: PREVIEW_TEXT_MAX - 1].rstrip() + "…"


def extract_diff_tag(text: str) -> str:
    """Valeur normalisée (minuscules) du premier ``% diff: …`` / ``% difficulte: …`` ou ``""``."""
    match = _DIFF_TAG_RE.search(text or "")
    return " ".join(match.group("value").split()).casefold() if match else ""


def extract_format_tag(text: str) -> str:
    """Valeur normalisée du premier ``% format: …`` (``short``, ``short-only``, ``qcm-only``…),
    ou ``qcm-only`` / ``short-ok`` (drapeaux historiques), sinon ``""``."""
    match = _FORMAT_TAG_RE.search(text or "")
    if not match:
        return ""
    return (match.group("value") or match.group("flag") or "").casefold()


def _header(content: str) -> str:
    first = _ELEMENT_START_RE.search(content or "")
    return content[: first.start()] if first else (content or "")


def _dumps(value: Any) -> str | None:
    return None if value is None else json.dumps(value, ensure_ascii=False)


def _loads(value: str | None) -> Any:
    return None if value is None else json.loads(value)


# --------------------------------------------------------------------------- schéma

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);

CREATE TABLE IF NOT EXISTS bank_files (
    relpath TEXT PRIMARY KEY,
    mtime_ns INTEGER NOT NULL,
    size INTEGER NOT NULL,
    layout TEXT NOT NULL,
    level_home TEXT NOT NULL,
    subject TEXT NOT NULL,
    domain TEXT NOT NULL,
    theme TEXT NOT NULL,
    header_levels TEXT,
    has_levels_tag INTEGER NOT NULL,
    title TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS questions (
    id INTEGER PRIMARY KEY,
    relpath TEXT,
    block_ord INTEGER NOT NULL,
    qid TEXT,
    base_qid TEXT,
    layout TEXT NOT NULL,
    level_home TEXT NOT NULL,
    subject TEXT NOT NULL,
    domain TEXT NOT NULL,
    theme TEXT NOT NULL,
    skill_id TEXT NOT NULL DEFAULT '',
    skill_label TEXT NOT NULL DEFAULT '',
    skill_explicit INTEGER NOT NULL DEFAULT 0,
    diff TEXT NOT NULL DEFAULT '',
    answer_format TEXT NOT NULL DEFAULT '',
    dynamic INTEGER NOT NULL DEFAULT 0,
    multiple INTEGER NOT NULL DEFAULT 0,
    compatible_qcm INTEGER NOT NULL DEFAULT 0,
    compatible_short INTEGER NOT NULL DEFAULT 0,
    preview_qcm TEXT NOT NULL DEFAULT '',
    preview_short TEXT NOT NULL DEFAULT '',
    latex TEXT NOT NULL DEFAULT '',
    block TEXT NOT NULL DEFAULT '',
    own_levels TEXT,
    levels TEXT NOT NULL DEFAULT '[]',
    source_path TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ix_questions_theme ON questions(subject, theme, layout, level_home);
CREATE INDEX IF NOT EXISTS ix_questions_qid ON questions(qid);
CREATE INDEX IF NOT EXISTS ix_questions_base ON questions(base_qid);
CREATE INDEX IF NOT EXISTS ix_questions_skill ON questions(skill_id);
CREATE INDEX IF NOT EXISTS ix_questions_relpath ON questions(relpath);

CREATE TABLE IF NOT EXISTS question_levels (
    question_id INTEGER NOT NULL,
    level TEXT NOT NULL,
    level_canon TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_qlevels ON question_levels(level_canon, question_id);
CREATE INDEX IF NOT EXISTS ix_qlevels_q ON question_levels(question_id);

CREATE TABLE IF NOT EXISTS classes (name TEXT PRIMARY KEY);

CREATE TABLE IF NOT EXISTS students (
    classe TEXT NOT NULL,
    sid TEXT NOT NULL,
    nom TEXT NOT NULL DEFAULT '',
    prenom TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (classe, sid)
);

CREATE TABLE IF NOT EXISTS evaluations (
    id TEXT PRIMARY KEY,
    classe TEXT NOT NULL,
    name TEXT NOT NULL,
    subject TEXT,
    level TEXT NOT NULL DEFAULT '',
    date TEXT,
    created_at TEXT,
    dir TEXT NOT NULL,
    meta_json TEXT NOT NULL,
    paths_json TEXT NOT NULL,
    signature TEXT NOT NULL,
    scored INTEGER NOT NULL DEFAULT 0,
    synced_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_evaluations_classe ON evaluations(classe);

CREATE TABLE IF NOT EXISTS eval_results (
    eval_id TEXT NOT NULL,
    ord INTEGER NOT NULL,
    sid TEXT NOT NULL,
    nom TEXT,
    prenom TEXT,
    grade REAL,
    grade_max REAL,
    note_20 REAL,
    absent INTEGER NOT NULL,
    remarque TEXT
);
CREATE INDEX IF NOT EXISTS ix_eval_results ON eval_results(eval_id, ord);

CREATE TABLE IF NOT EXISTS eval_questions (
    eval_id TEXT NOT NULL,
    ord INTEGER NOT NULL,
    qid TEXT NOT NULL,
    base_qid TEXT NOT NULL,
    theme TEXT,
    prompt TEXT,
    ak_json TEXT
);
CREATE INDEX IF NOT EXISTS ix_eval_questions ON eval_questions(eval_id, ord);
CREATE INDEX IF NOT EXISTS ix_eval_questions_qid ON eval_questions(base_qid);

CREATE TABLE IF NOT EXISTS eval_copies (
    eval_id TEXT NOT NULL,
    ord INTEGER NOT NULL,
    copy_key TEXT NOT NULL,
    student_id TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_eval_copies ON eval_copies(eval_id, ord);

CREATE TABLE IF NOT EXISTS student_answers (
    eval_id TEXT NOT NULL,
    copy_ord INTEGER NOT NULL,
    ord INTEGER NOT NULL,
    sid TEXT NOT NULL,
    qid TEXT NOT NULL,
    base_qid TEXT NOT NULL,
    points REAL,
    max REAL,
    missing INTEGER NOT NULL,
    is_correct INTEGER
);
CREATE INDEX IF NOT EXISTS ix_student_answers ON student_answers(eval_id, copy_ord, ord);
CREATE INDEX IF NOT EXISTS ix_student_answers_sid ON student_answers(sid, base_qid);

CREATE TABLE IF NOT EXISTS skills_mastery (
    classe TEXT NOT NULL,
    sid TEXT NOT NULL,
    skill_id TEXT NOT NULL,
    skill_label TEXT NOT NULL,
    pts REAL NOT NULL,
    max REAL NOT NULL,
    attempts INTEGER NOT NULL,
    rate REAL,
    PRIMARY KEY (classe, sid, skill_id)
);
"""

_BANK_TABLES = ("bank_files", "questions", "question_levels")
_ACTIVITY_TABLES = (
    "classes",
    "students",
    "evaluations",
    "eval_results",
    "eval_questions",
    "eval_copies",
    "student_answers",
    "skills_mastery",
)
_EVAL_CHILD_TABLES = ("eval_results", "eval_questions", "eval_copies", "student_answers")
_ALL_TABLES = ("meta", *_BANK_TABLES, *_ACTIVITY_TABLES)


# --------------------------------------------------------------------------- résultats


@dataclass(frozen=True)
class IndexedBlock:
    """Bloc ``\\element`` visible pour un niveau (miroir indexé de :class:`bank_levels.ThemeEntry`)."""

    block: str
    home: str
    header: list[str] | None
    qid: str | None
    multiple: bool
    compatible_qcm: bool
    compatible_short: bool
    preview_qcm: str
    preview_short: str
    levels: list[str]
    skill_id: str
    skill_label: str
    diff: str
    answer_format: str
    source_path: str

    def compatible(self, fmt: str) -> bool:
        return self.compatible_short if fmt == "short" else self.compatible_qcm

    def preview(self, fmt: str) -> str:
        return self.preview_short if fmt == "short" else self.preview_qcm


# --------------------------------------------------------------------------- base


class StudioDB:
    """Accès à ``studio.db`` (une connexion SQLite par opération, verrou par fichier)."""

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = Path(path)
        self._lock = _lock_for(self.path)

    # ------------------------------------------------------------------ connexion & schéma

    def _raw_connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(os.fspath(self.path), timeout=30, isolation_level=None)
        conn.row_factory = sqlite3.Row
        return conn

    def _create(self, conn: sqlite3.Connection) -> None:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version != SCHEMA_VERSION:
            # Schéma absent ou obsolète : l'index étant dérivé, on le recrée entièrement.
            drops = "".join(f"DROP TABLE IF EXISTS {table};" for table in _ALL_TABLES)
            conn.executescript(
                f"BEGIN IMMEDIATE;{drops}{_SCHEMA}PRAGMA user_version = {SCHEMA_VERSION};COMMIT;"
            )

    def initialize(self) -> None:
        """Crée (ou recrée si schéma obsolète / fichier corrompu) la base."""
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            try:
                conn = self._raw_connect()
                try:
                    conn.execute("PRAGMA quick_check").fetchone()
                    self._create(conn)
                finally:
                    conn.close()
            except sqlite3.DatabaseError as exc:
                # Index dérivé : en cas de corruption, on repart d'une base vide.
                logger.warning("[studio.db] base illisible (%s) : reconstruction complète.", exc)
                for suffix in ("", "-journal", "-wal", "-shm"):
                    Path(f"{self.path}{suffix}").unlink(missing_ok=True)
                conn = self._raw_connect()
                try:
                    self._create(conn)
                finally:
                    conn.close()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = self._raw_connect()
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock, self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")

    @staticmethod
    def _get_meta(conn: sqlite3.Connection, key: str) -> str | None:
        row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row[0] if row else None

    @staticmethod
    def _set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
        conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (key, value))

    # ------------------------------------------------------------------ rôle 1 : banque

    @staticmethod
    def _scan_bank_files(bank: Path) -> dict[str, tuple[Path, os.stat_result, dict[str, str]]]:
        out: dict[str, tuple[Path, os.stat_result, dict[str, str]]] = {}
        if not bank.is_dir():
            return out
        root = bank.resolve()
        for dirpath, dirnames, filenames in os.walk(bank):
            dirnames[:] = sorted(d for d in dirnames if d != "snippets" and not d.startswith("."))
            for name in filenames:
                if not name.endswith(".tex") or name.startswith("."):
                    continue
                path = Path(dirpath) / name
                try:
                    if not path.resolve().is_relative_to(root):
                        continue
                    st = path.stat()
                except OSError:
                    continue
                cls = bank_levels.classify_bank_file(bank, path)
                if cls is None:
                    continue
                out[path.relative_to(bank).as_posix()] = (path, st, cls)
        return out

    def _index_file(
        self, conn: sqlite3.Connection, relpath: str, path: Path, st: os.stat_result, cls: dict[str, str]
    ) -> None:
        from core.latex_engine import extract_all_elements, is_question_compatible
        from core.short_mosaic_helpers import normalize_skill_id
        from core.skills import _extract_theme_title, extract_skill_tag, slugify_skill

        content = path.read_text(encoding="utf-8", errors="replace")
        theme = cls["theme"]
        header = bank_levels.header_levels(content)
        head_text = _header(content)
        file_diff = extract_diff_tag(head_text)
        title = _extract_theme_title(content, theme)
        conn.execute(
            "INSERT INTO bank_files(relpath, mtime_ns, size, layout, level_home, subject, domain, theme,"
            " header_levels, has_levels_tag, title) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                relpath,
                st.st_mtime_ns,
                st.st_size,
                cls["layout"],
                cls["level_home"],
                cls["subject"],
                cls["domain"],
                theme,
                _dumps(header),
                1 if bank_levels.NIVEAUX_TAG_RE.search(content) else 0,
                title or "",
            ),
        )
        source = os.fspath(path)
        for ordinal, block in enumerate(extract_all_elements(content, theme)):
            match = _QUESTION_HEAD_RE.search(block)
            own = bank_levels.block_levels(block)
            eff = own if own is not None else header
            if match is None:
                row = (relpath, ordinal, None, None, cls, "", "", 0, "", "", 0, 0, 0, 0, "", "", "", block, own, [], source)
            else:
                qid = match.group(2).strip()
                base = normalize_skill_id(qid) or qid
                tag = extract_skill_tag(block)
                if tag:
                    skill_id, skill_label, explicit = slugify_skill(tag) or base, tag, 1
                else:
                    num = re.search(r"-(\d+)$", base)
                    suffix = f" #{int(num.group(1))}" if num else ""
                    skill_id, skill_label, explicit = base, (f"{title}{suffix}" if title else base), 0
                comp_qcm = bool(is_question_compatible(block, "qcm"))
                comp_short = bool(is_question_compatible(block, "short"))
                fmt_tag = extract_format_tag(block) or extract_format_tag(head_text)
                if not fmt_tag:
                    fmt_tag = "both" if comp_qcm and comp_short else ("qcm" if comp_qcm else ("short" if comp_short else ""))
                row = (
                    relpath,
                    ordinal,
                    qid,
                    base,
                    cls,
                    skill_id,
                    skill_label,
                    explicit,
                    extract_diff_tag(block) or file_diff,
                    fmt_tag,
                    0,
                    1 if match.group(1) == "questionmult" else 0,
                    1 if comp_qcm else 0,
                    1 if comp_short else 0,
                    preview_text(block, match.end(), "qcm"),
                    preview_text(block, match.end(), "short"),
                    block.strip("\n"),
                    block,
                    own,
                    own or header or [],
                    source,
                )
            self._insert_question(conn, row, eff, cls)

    @staticmethod
    def _insert_question(conn: sqlite3.Connection, row: tuple, eff: list[str] | None, cls: dict[str, str]) -> None:
        (relpath, ordinal, qid, base, _cls, skill_id, skill_label, explicit, diff, fmt, dynamic, multiple,
         comp_qcm, comp_short, prev_qcm, prev_short, latex, block, own, levels, source) = row
        cur = conn.execute(
            "INSERT INTO questions(relpath, block_ord, qid, base_qid, layout, level_home, subject, domain,"
            " theme, skill_id, skill_label, skill_explicit, diff, answer_format, dynamic, multiple,"
            " compatible_qcm, compatible_short, preview_qcm, preview_short, latex, block, own_levels,"
            " levels, source_path) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                relpath, ordinal, qid, base, cls["layout"], cls["level_home"], cls["subject"],
                cls["domain"], cls["theme"], skill_id, skill_label, explicit, diff, fmt, dynamic,
                multiple, comp_qcm, comp_short, prev_qcm, prev_short, latex, block, _dumps(own),
                json.dumps(levels, ensure_ascii=False), source,
            ),
        )
        if qid is None:
            return
        visible: dict[str, str] = {}
        if cls["layout"] == "level" and cls["level_home"]:
            visible[bank_levels.canon_level(cls["level_home"])] = cls["level_home"]
        for level in eff or []:
            visible.setdefault(bank_levels.canon_level(level), level)
        conn.executemany(
            "INSERT INTO question_levels(question_id, level, level_canon) VALUES (?,?,?)",
            [(cur.lastrowid, level, canon) for canon, level in visible.items()],
        )

    @staticmethod
    def _delete_file_rows(conn: sqlite3.Connection, relpath: str) -> None:
        conn.execute(
            "DELETE FROM question_levels WHERE question_id IN (SELECT id FROM questions WHERE relpath = ?)",
            (relpath,),
        )
        conn.execute("DELETE FROM questions WHERE relpath = ?", (relpath,))
        conn.execute("DELETE FROM bank_files WHERE relpath = ?", (relpath,))

    @staticmethod
    def _generators_signature() -> tuple[str, list[Any]]:
        try:
            from core.generators import get_templates

            templates = sorted(get_templates(), key=lambda t: t.id)
        except Exception as exc:  # générateurs indisponibles : index statique seul
            logger.debug("[studio.db] générateurs ignorés : %s", exc)
            return "none", []
        import hashlib

        sig = "|".join(
            f"{t.id}:{t.subject}:{getattr(t, 'domain', '')}:{t.theme}:{','.join(t.levels)}" for t in templates
        )
        return f"{hashlib.sha1(sig.encode('utf-8')).hexdigest()[:16]}:{len(templates)}", templates

    def _index_generators(self, conn: sqlite3.Connection, templates: list[Any]) -> None:
        conn.execute(
            "DELETE FROM question_levels WHERE question_id IN (SELECT id FROM questions WHERE dynamic = 1)"
        )
        conn.execute("DELETE FROM questions WHERE dynamic = 1")
        for tpl in templates:
            try:
                levels = list(tpl.levels)
                title = str(getattr(tpl, "title", "") or tpl.id)
                pattern = str(getattr(tpl, "preview_pattern", "") or "")
                prev = f"{title} — {pattern}" if pattern else title
                prev = prev if len(prev) <= PREVIEW_TEXT_MAX else prev[: PREVIEW_TEXT_MAX - 1].rstrip() + "…"
                qcm, short = bool(tpl.is_compatible("qcm")), bool(tpl.is_compatible("short"))
                cls = {"layout": "dynamic", "level_home": "", "subject": tpl.subject,
                       "domain": getattr(tpl, "domain", "") or "", "theme": tpl.theme}
                row = (
                    None, 0, tpl.id, tpl.id, cls, tpl.id, title, 1, "",
                    "both" if qcm and short else ("qcm" if qcm else "short"), 1, 0,
                    int(qcm), int(short), prev, prev, "", "", None, levels, "",
                )
                self._insert_question(conn, row, levels, cls)
            except Exception as exc:
                logger.debug("[studio.db] générateur %s ignoré : %s", getattr(tpl, "id", "?"), exc)

    def refresh_bank(self, bank: str | os.PathLike[str]) -> dict[str, int]:
        """Met l'index de la banque à jour (incrémental) ; retourne ``{added, updated, removed}``."""
        bank = Path(bank).resolve()
        scanned = self._scan_bank_files(bank)
        stats = {"added": 0, "updated": 0, "removed": 0}
        gen_sig, templates = self._generators_signature()
        with self._transaction() as conn:
            if self._get_meta(conn, "bank_root") != os.fspath(bank):
                for table in _BANK_TABLES:
                    conn.execute(f"DELETE FROM {table}")
                self._set_meta(conn, "bank_root", os.fspath(bank))
                self._set_meta(conn, "generators", "")
            known = {
                row["relpath"]: row
                for row in conn.execute(
                    "SELECT relpath, mtime_ns, size, layout, level_home, subject, domain, theme FROM bank_files"
                )
            }
            for relpath in set(known) - set(scanned):
                self._delete_file_rows(conn, relpath)
                stats["removed"] += 1
            for relpath, (path, st, cls) in scanned.items():
                row = known.get(relpath)
                if row is not None and (
                    row["mtime_ns"] == st.st_mtime_ns
                    and row["size"] == st.st_size
                    and all(row[key] == cls[key] for key in ("layout", "level_home", "subject", "domain", "theme"))
                ):
                    continue
                if row is not None:
                    self._delete_file_rows(conn, relpath)
                try:
                    self._index_file(conn, relpath, path, st, cls)
                except OSError as exc:
                    logger.warning("[studio.db] lecture impossible %s : %s", path, exc)
                    continue
                stats["updated" if row is not None else "added"] += 1
            if self._get_meta(conn, "generators") != gen_sig:
                self._index_generators(conn, templates)
                self._set_meta(conn, "generators", gen_sig)
            self._set_meta(conn, "bank_refreshed_at", str(time.time()))
        return stats

    # -- requêtes « écran par niveau » (miroir exact de core.bank_levels) ----------------------------

    @staticmethod
    def _to_block(row: sqlite3.Row, home: str, header: list[str] | None) -> IndexedBlock:
        return IndexedBlock(
            block=row["block"],
            home=home,
            header=header,
            qid=row["qid"],
            multiple=bool(row["multiple"]),
            compatible_qcm=bool(row["compatible_qcm"]),
            compatible_short=bool(row["compatible_short"]),
            preview_qcm=row["preview_qcm"],
            preview_short=row["preview_short"],
            levels=json.loads(row["levels"]),
            skill_id=row["skill_id"],
            skill_label=row["skill_label"],
            diff=row["diff"],
            answer_format=row["answer_format"],
            source_path=row["source_path"],
        )

    _THEME_SQL = (
        "SELECT q.*, f.header_levels AS file_header, f.has_levels_tag AS file_tag FROM questions q"
        " JOIN bank_files f ON f.relpath = q.relpath WHERE q.dynamic = 0 AND q.subject = ? AND q.theme = ?"
    )

    def theme_entries(self, level: str, subject: str, theme: str) -> list[IndexedBlock]:
        """Blocs visibles pour ``level`` dans ``subject/theme`` — même ordre et même déduplication
        que :func:`core.bank_levels.theme_entries` (natif, autres niveaux, rangement par matière)."""
        with self.connect() as conn:
            rows = conn.execute(
                self._THEME_SQL
                + " ORDER BY CASE WHEN q.layout = 'level' AND q.level_home = ? THEN 0"
                " WHEN q.layout = 'level' THEN 1 ELSE 2 END, q.level_home, q.relpath, q.block_ord",
                (subject, theme, level),
            ).fetchall()
        out: list[IndexedBlock] = []
        seen: set[str] = set()
        for row in rows:
            header = _loads(row["file_header"])
            own = _loads(row["own_levels"])
            if row["layout"] == "level" and row["level_home"] == level:
                home = level
            elif row["layout"] == "level":
                if not row["file_tag"] or not bank_levels.level_matches(level, own if own is not None else header):
                    continue
                home = row["level_home"]
            else:
                if not bank_levels.level_matches(level, own if own is not None else header):
                    continue
                home = level
            qid = row["qid"]
            if qid is not None:
                if qid in seen:
                    continue
                seen.add(qid)
            out.append(self._to_block(row, home, header))
        return out

    def native_themes(self, level: str, subject: str) -> list[str]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT DISTINCT theme FROM bank_files WHERE layout = 'level'"
                " AND level_home = ? AND subject = ?",
                (level, subject),
            ).fetchall()
        return sorted(r[0] for r in rows)

    def theme_names(self, level: str, subject: str) -> list[str]:
        """Miroir de :func:`core.bank_levels.theme_names` (thèmes natifs + thèmes visibles)."""
        names = set(self.native_themes(level, subject))
        with self.connect() as conn:
            candidates = [
                r[0]
                for r in conn.execute(
                    "SELECT DISTINCT theme FROM bank_files WHERE subject = ? AND ((layout = 'level'"
                    " AND level_home != ? AND has_levels_tag = 1) OR layout = 'subject')",
                    (subject, level),
                )
            ]
        for theme in candidates:
            if theme not in names and self.theme_entries(level, subject, theme):
                names.add(theme)
        return sorted(names)

    def theme_counts(self, level: str, subject: str) -> dict[str, int]:
        """``{thème: nombre de questions visibles}`` pour ``level/subject``."""
        return {
            theme: sum(1 for entry in self.theme_entries(level, subject, theme) if entry.qid is not None)
            for theme in self.theme_names(level, subject)
        }

    def shared_subjects(self, bank: str | os.PathLike[str], level: str) -> list[str]:
        """Miroir de :func:`core.bank_levels.shared_subjects`."""
        bank = Path(bank)
        with self.connect() as conn:
            candidates = [
                r[0]
                for r in conn.execute(
                    "SELECT DISTINCT subject FROM bank_files WHERE (layout = 'level'"
                    " AND level_home != ? AND has_levels_tag = 1) OR layout = 'subject'",
                    (level,),
                )
            ]
        return sorted(
            s
            for s in candidates
            if s != "snippets" and not (bank / level / s).is_dir() and self.theme_names(level, s)
        )

    # -- requêtes multi-critères --------------------------------------------------------------------

    def _question_where(
        self,
        *,
        level: str | None = None,
        subject: str | None = None,
        theme: str | None = None,
        domain: str | None = None,
        skill: str | None = None,
        diff: str | None = None,
        answer_format: str | None = None,
        dynamic: bool | None = None,
        multiple: bool | None = None,
        text: str | None = None,
        exclude_qids: Iterable[str] | None = None,
        exclude_class: str | None = None,
        skill_explicit: bool | None = None,
    ) -> tuple[str, list[Any]]:
        where = ["q.qid IS NOT NULL"]
        params: list[Any] = []
        if level:
            where.append(
                "EXISTS (SELECT 1 FROM question_levels l WHERE l.question_id = q.id AND l.level_canon = ?)"
            )
            params.append(bank_levels.canon_level(level))
        for column, value in (("subject", subject), ("theme", theme), ("domain", domain)):
            if value is not None:
                where.append(f"q.{column} = ?")
                params.append(value)
        if skill:
            skill_pat = "%" + re.sub(r"([\\%_])", r"\\\1", str(skill).strip().lower()) + "%"
            where.append("(q.skill_id = ? OR lower(q.skill_label) LIKE ? ESCAPE '\\')")
            params += [skill, skill_pat]
        if diff:
            where.append("q.diff = ?")
            params.append(" ".join(str(diff).split()).casefold())
        if answer_format:
            fmt = str(answer_format).strip().lower()
            if fmt not in ("qcm", "short"):
                raise ValueError("Format de réponse invalide.")
            where.append(f"q.compatible_{fmt} = 1")
        if dynamic is not None:
            where.append("q.dynamic = ?")
            params.append(1 if dynamic else 0)
        if multiple is not None:
            where.append("q.multiple = ?")
            params.append(1 if multiple else 0)
        if skill_explicit is not None:
            where.append("q.skill_explicit = ?")
            params.append(1 if skill_explicit else 0)
        if text:
            where.append("(q.preview_qcm LIKE ? ESCAPE '\\' OR q.qid LIKE ? ESCAPE '\\')")
            pattern = "%" + re.sub(r"([\\%_])", r"\\\1", str(text)) + "%"
            params += [pattern, pattern]
        excluded = {str(q).strip() for q in (exclude_qids or []) if str(q).strip()}
        if excluded:
            marks = ",".join("?" * len(excluded))
            where.append(f"q.qid NOT IN ({marks}) AND q.base_qid NOT IN ({marks})")
            params += [*excluded, *excluded]
        if exclude_class:
            asked = (
                "SELECT eq.base_qid FROM eval_questions eq JOIN evaluations e ON e.id = eq.eval_id"
                " WHERE e.classe = ? UNION SELECT a.base_qid FROM student_answers a"
                f" JOIN evaluations e ON e.id = a.eval_id WHERE e.classe = ? AND a.missing = 0 AND {_VALID_SID}"
            )
            where.append(f"q.base_qid NOT IN ({asked}) AND q.qid NOT IN ({asked})")
            params += [exclude_class, exclude_class, exclude_class, exclude_class]
        return " AND ".join(where), params

    def count_questions(self, **criteria: Any) -> int:
        """Nombre total de questions correspondant aux critères (sans limite)."""
        clause, params = self._question_where(**criteria)
        with self.connect() as conn:
            row = conn.execute(f"SELECT COUNT(*) FROM questions q WHERE {clause}", params).fetchone()
        return int(row[0]) if row else 0

    def query_questions(
        self,
        *,
        level: str | None = None,
        subject: str | None = None,
        theme: str | None = None,
        domain: str | None = None,
        skill: str | None = None,
        diff: str | None = None,
        answer_format: str | None = None,
        dynamic: bool | None = None,
        multiple: bool | None = None,
        text: str | None = None,
        exclude_qids: Iterable[str] | None = None,
        exclude_class: str | None = None,
        skill_explicit: bool | None = None,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        """Recherche rapide multi-critères dans l'index (tous niveaux / rangements confondus).

        ``level`` : niveau d'origine **ou** niveau cité par ``% niveaux:`` ; ``skill`` : identifiant
        ou sous-chaîne du libellé (insensible à la casse) ; ``answer_format`` : ``qcm`` / ``short``
        (compatibilité) ; ``exclude_class`` : écarte les questions déjà posées à cette classe
        (``qid`` ou variante A/B) ; ``skill_explicit`` : ``False`` = questions **sans** tag
        ``% skill:`` (à tagger).
        """
        clause, params = self._question_where(
            level=level,
            subject=subject,
            theme=theme,
            domain=domain,
            skill=skill,
            diff=diff,
            answer_format=answer_format,
            dynamic=dynamic,
            multiple=multiple,
            text=text,
            exclude_qids=exclude_qids,
            exclude_class=exclude_class,
            skill_explicit=skill_explicit,
        )
        sql = (
            f"SELECT q.* FROM questions q WHERE {clause}"
            " ORDER BY q.dynamic, q.subject, q.theme, q.level_home, q.relpath, q.block_ord LIMIT ?"
        )
        params.append(max(1, int(limit)))
        with self.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [
            {
                "qid": r["qid"],
                "base_qid": r["base_qid"],
                "layout": r["layout"],
                "level_home": r["level_home"],
                "subject": r["subject"],
                "domain": r["domain"],
                "theme": r["theme"],
                "skill_id": r["skill_id"],
                "skill_label": r["skill_label"],
                "diff": r["diff"],
                "answer_format": r["answer_format"],
                "dynamic": bool(r["dynamic"]),
                "multiple": bool(r["multiple"]),
                "compatible_qcm": bool(r["compatible_qcm"]),
                "compatible_short": bool(r["compatible_short"]),
                "preview_text": r["preview_qcm"],
                "latex": r["latex"],
                "levels": json.loads(r["levels"]),
                "source_path": r["source_path"],
                "relpath": r["relpath"],
                "skill_explicit": bool(r["skill_explicit"]),
            }
            for r in rows
        ]

    def bank_facets(
        self,
        *,
        level: str | None = None,
        subject: str | None = None,
        theme: str | None = None,
    ) -> dict[str, Any]:
        """Valeurs disponibles pour les filtres du gestionnaire de banque (questions statiques).

        Les facettes sont contextuelles : ``subject`` filtre ``levels``, ``themes``, ``skills`` et
        ``diffs`` ; ``level`` filtre ``subjects``, ``themes``, ``skills`` et ``diffs`` ; ``theme``
        filtre ``skills`` et ``diffs``.
        """
        static = "q.dynamic = 0 AND q.qid IS NOT NULL"
        lvl_clause, lvl_params = self._question_where(subject=subject or None)
        subj_clause, subj_params = self._question_where(level=level or None)
        th_clause, th_params = self._question_where(level=level or None, subject=subject or None)
        sk_clause, sk_params = self._question_where(level=level or None, subject=subject or None, theme=theme or None)

        with self.connect() as conn:
            level_rows = conn.execute(
                "SELECT l.level, l.level_canon FROM question_levels l JOIN questions q ON q.id = l.question_id"
                f" WHERE {static} AND ({lvl_clause}) ORDER BY l.level_canon, l.level",
                lvl_params,
            ).fetchall()
            subjects = [
                r[0]
                for r in conn.execute(
                    f"SELECT DISTINCT subject FROM questions q WHERE {static} AND ({subj_clause}) ORDER BY 1",
                    subj_params,
                )
            ]
            themes = [
                {"subject": r[0], "domain": r[1], "theme": r[2]}
                for r in conn.execute(
                    f"SELECT DISTINCT subject, domain, theme FROM questions q WHERE {static} AND ({th_clause})"
                    " ORDER BY 1, 2, 3",
                    th_params,
                )
            ]
            files = [
                {
                    **{k: r[k] for k in ("relpath", "layout", "level_home", "subject", "domain", "theme")},
                    "count": int(r["count"]),
                }
                for r in conn.execute(
                    "SELECT f.relpath, f.layout, f.level_home, f.subject, f.domain, f.theme,"
                    " COUNT(q.id) AS count"
                    " FROM bank_files f"
                    " LEFT JOIN questions q"
                    "   ON q.relpath = f.relpath AND q.dynamic = 0 AND q.qid IS NOT NULL"
                    " GROUP BY f.relpath"
                    " ORDER BY f.relpath"
                )
            ]
            skills = [
                {"label": r[0], "count": r[1]}
                for r in conn.execute(
                    f"SELECT skill_label, COUNT(*) FROM questions q WHERE {static} AND skill_explicit = 1"
                    f" AND ({sk_clause}) GROUP BY lower(skill_label) ORDER BY lower(skill_label)",
                    sk_params,
                )
            ]
            diffs = [
                r[0]
                for r in conn.execute(
                    f"SELECT DISTINCT diff FROM questions q WHERE {static} AND diff != '' AND ({sk_clause}) ORDER BY 1",
                    sk_params,
                )
            ]
        levels: dict[str, str] = {}
        for row in level_rows:
            levels.setdefault(row["level_canon"], row["level"])
        return {
            "levels": sorted(levels.values(), key=bank_levels.canon_level),
            "subjects": subjects,
            "themes": themes,
            "files": files,
            "skills": skills,
            "diffs": diffs,
        }

    def bank_stats(self) -> dict[str, int]:
        with self.connect() as conn:
            files = conn.execute("SELECT COUNT(*) FROM bank_files").fetchone()[0]
            static = conn.execute("SELECT COUNT(*) FROM questions WHERE qid IS NOT NULL AND dynamic = 0").fetchone()[0]
            dyn = conn.execute("SELECT COUNT(*) FROM questions WHERE dynamic = 1").fetchone()[0]
        return {"files": files, "questions": static, "dynamic": dyn}

    # ------------------------------------------------------------------ rôle 2 : activité

    @staticmethod
    def _eval_signature(eval_dir: str) -> str:
        parts = []
        for name in EVAL_SIGNATURE_FILES:
            try:
                st = os.stat(os.path.join(eval_dir, name))
            except OSError:
                parts.append(f"{name}:-")
                continue
            parts.append(f"{name}:{st.st_mtime_ns}:{st.st_size}")
        return "|".join(parts)

    @staticmethod
    def _eval_entry(classe: str, eval_name: str, eval_dir: str) -> dict[str, Any]:
        """Champs utiles de :func:`core.evaluation_manager.list_evaluations` (mêmes règles)."""
        from core.evaluation_manager import get_evaluation_paths

        meta: dict[str, Any] = {}
        meta_file = os.path.join(eval_dir, "meta.json")
        if os.path.exists(meta_file):
            try:
                with open(meta_file, encoding="utf-8") as fh:
                    meta = json.load(fh)
            except Exception as exc:
                logger.warning("Lecture meta.json (%s) impossible : %s", meta_file, exc)
                meta = {}
        if not isinstance(meta, dict):
            raise ValueError(f"meta.json invalide : {meta_file}")
        return {
            "id": f"{classe}/{eval_name}",
            "classe": classe,
            "name": eval_name,
            "subject": meta.get("subject", eval_name.split("_", 1)[1] if "_" in eval_name else ""),
            "date": meta.get("date", eval_name.split("_")[0] if "_" in eval_name else ""),
            "created_at": meta.get("created_at", ""),
            "meta": meta,
            "dir": eval_dir,
            "paths": get_evaluation_paths(eval_dir),
        }

    @staticmethod
    def _scan_evaluations(evals_root: str) -> dict[str, tuple[str, str, str]]:
        """``{id: (classe, nom, dossier)}`` — mêmes règles de parcours que ``list_evaluations``."""
        found: dict[str, tuple[str, str, str]] = {}
        if not os.path.isdir(evals_root):
            return found
        for classe in sorted(os.listdir(evals_root)):
            if classe.startswith(("_", ".")):
                continue
            class_path = os.path.join(evals_root, classe)
            if not os.path.isdir(class_path):
                continue
            for eval_name in sorted(os.listdir(class_path)):
                eval_dir = os.path.join(class_path, eval_name)
                if os.path.isdir(eval_dir):
                    found[f"{classe}/{eval_name}"] = (classe, eval_name, eval_dir)
        return found

    @staticmethod
    def _delete_eval_rows(conn: sqlite3.Connection, eval_id: str) -> None:
        for table in _EVAL_CHILD_TABLES:
            conn.execute(f"DELETE FROM {table} WHERE eval_id = ?", (eval_id,))
        conn.execute("DELETE FROM evaluations WHERE id = ?", (eval_id,))

    def _store_evaluation(self, conn: sqlite3.Connection, ev: dict[str, Any], signature: str) -> None:
        from core.session_store import load_scores
        from core.short_mosaic_helpers import normalize_skill_id
        from core.student_tracker import _eval_records

        eval_id = ev["id"]
        records = _eval_records(ev)
        store = load_scores(ev["dir"])
        all_scores = (store or {}).get("all_scores")
        scored = isinstance(all_scores, dict) and bool(all_scores)

        ak: Any = {}
        ak_path = ev["paths"].get("answer_key", "")
        if ak_path and os.path.exists(ak_path):
            try:
                with open(ak_path, encoding="utf-8") as fh:
                    ak = json.load(fh) or {}
            except Exception:
                ak = {}

        level = str((ev.get("meta") or {}).get("level") or "")
        conn.execute(
            "INSERT INTO evaluations(id, classe, name, subject, level, date, created_at, dir, meta_json,"
            " paths_json, signature, scored, synced_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                eval_id, ev["classe"], ev["name"], _dumps(ev["subject"]), level, _dumps(ev["date"]),
                _dumps(ev["created_at"]), ev["dir"], json.dumps(ev["meta"], ensure_ascii=False),
                json.dumps(ev["paths"], ensure_ascii=False), signature, 1 if scored else 0, time.time(),
            ),
        )
        conn.execute("INSERT OR IGNORE INTO classes(name) VALUES (?)", (ev["classe"],))
        for ordinal, (sid, rec) in enumerate(records.items()):
            conn.execute(
                "INSERT INTO eval_results(eval_id, ord, sid, nom, prenom, grade, grade_max, note_20, absent,"
                " remarque) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    eval_id, ordinal, sid, rec.get("nom"), rec.get("prenom"), rec.get("grade"),
                    rec.get("grade_max"), rec.get("note_20"), 1 if rec.get("absent") else 0, rec.get("remarque"),
                ),
            )
            conn.execute(
                "INSERT INTO students(classe, sid, nom, prenom) VALUES (?,?,?,?) ON CONFLICT(classe, sid)"
                " DO UPDATE SET nom = excluded.nom, prenom = excluded.prenom"
                " WHERE excluded.nom != '' AND excluded.nom NOT LIKE 'Élève %'",
                (ev["classe"], sid, rec.get("nom") or "", rec.get("prenom") or ""),
            )
        if isinstance(ak, dict):
            for ordinal, (qid, meta) in enumerate(ak.items()):
                entry = meta if isinstance(meta, dict) else {}
                kept = {key: entry[key] for key in ("theme", "prompt", "text") if key in entry}
                prompt = str(entry.get("prompt") or entry.get("text") or "").strip()
                conn.execute(
                    "INSERT INTO eval_questions(eval_id, ord, qid, base_qid, theme, prompt, ak_json)"
                    " VALUES (?,?,?,?,?,?,?)",
                    (
                        eval_id, ordinal, str(qid), normalize_skill_id(str(qid)) or str(qid),
                        str(entry.get("theme") or ""), prompt,
                        json.dumps(kept, ensure_ascii=False) if isinstance(meta, dict) else None,
                    ),
                )
        if not scored:
            return
        for copy_ord, (copy_key, sc) in enumerate(all_scores.items()):
            raw_sid = str(sc.get("student_id") or "")
            conn.execute(
                "INSERT INTO eval_copies(eval_id, ord, copy_key, student_id) VALUES (?,?,?,?)",
                (eval_id, copy_ord, str(copy_key), raw_sid),
            )
            for q_ord, (qid, qinfo) in enumerate((sc.get("questions") or {}).items()):
                missing = bool(qinfo.get("missing"))
                points = mx = None
                if not missing:
                    points = float(qinfo.get("points", 1.0 if qinfo.get("is_correct") else 0.0))
                    mx = float(qinfo.get("max", 1.0)) or 1.0
                is_correct = qinfo.get("is_correct")
                conn.execute(
                    "INSERT INTO student_answers(eval_id, copy_ord, ord, sid, qid, base_qid, points, max,"
                    " missing, is_correct) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (
                        eval_id, copy_ord, q_ord, raw_sid.strip(), str(qid),
                        normalize_skill_id(str(qid)) or str(qid), points, mx, 1 if missing else 0,
                        None if is_correct is None else (1 if is_correct else 0),
                    ),
                )

    def sync_evaluations(self, base_dir: str | os.PathLike[str]) -> dict[str, int]:
        """Synchronise (incrémental) l'activité depuis ``<base_dir>/evaluations`` (lecture seule)."""
        evals_root = os.path.join(os.fspath(Path(base_dir).resolve()), "evaluations")
        scanned = self._scan_evaluations(evals_root)
        signatures = {eval_id: self._eval_signature(item[2]) for eval_id, item in scanned.items()}
        stats = {"added": 0, "updated": 0, "removed": 0}
        with self._lock:
            with self.connect() as conn:
                same_root = self._get_meta(conn, "evaluations_root") == evals_root
                known = (
                    {r[0]: r[1] for r in conn.execute("SELECT id, signature FROM evaluations")}
                    if same_root
                    else {}
                )
            changed = [eval_id for eval_id, sig in signatures.items() if known.get(eval_id) != sig]
            removed = [eval_id for eval_id in known if eval_id not in scanned]
            if same_root and not changed and not removed:
                return stats
            with self._transaction() as conn:
                if not same_root:
                    for table in _ACTIVITY_TABLES:
                        conn.execute(f"DELETE FROM {table}")
                    self._set_meta(conn, "evaluations_root", evals_root)
                for eval_id in removed:
                    self._delete_eval_rows(conn, eval_id)
                    stats["removed"] += 1
                for eval_id in changed:
                    classe, eval_name, eval_dir = scanned[eval_id]
                    self._delete_eval_rows(conn, eval_id)
                    self._store_evaluation(conn, self._eval_entry(classe, eval_name, eval_dir), signatures[eval_id])
                    stats["updated" if eval_id in known else "added"] += 1
                conn.execute("DELETE FROM classes WHERE name NOT IN (SELECT classe FROM evaluations)")
                conn.execute("DELETE FROM skills_mastery")
                self._set_meta(conn, "activity_synced_at", str(time.time()))
        return stats

    # -- lecture de l'activité ----------------------------------------------------------------------

    @staticmethod
    def _row_to_eval(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "classe": row["classe"],
            "name": row["name"],
            "subject": _loads(row["subject"]),
            "date": _loads(row["date"]),
            "created_at": _loads(row["created_at"]),
            "meta": json.loads(row["meta_json"]),
            "dir": row["dir"],
            "paths": json.loads(row["paths_json"]),
            "scored": bool(row["scored"]),
        }

    def evaluations(self, classe: str | None = None) -> list[dict[str, Any]]:
        """Évaluations indexées (d'une classe), triées par identifiant."""
        sql = "SELECT * FROM evaluations"
        params: tuple[Any, ...] = ()
        if classe is not None:
            sql += " WHERE classe = ?"
            params = (classe,)
        with self.connect() as conn:
            return [self._row_to_eval(r) for r in conn.execute(sql + " ORDER BY id", params)]

    def tracked_classes(self) -> list[str]:
        with self.connect() as conn:
            return sorted(r[0] for r in conn.execute("SELECT DISTINCT classe FROM evaluations") if r[0])

    def eval_records(self, eval_id: str) -> dict[str, dict[str, Any]]:
        """Notes par élève (mêmes champs que ``core.student_tracker._eval_records``)."""
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM eval_results WHERE eval_id = ? ORDER BY ord", (eval_id,)).fetchall()
        return {
            r["sid"]: {
                "id": r["sid"],
                "nom": r["nom"],
                "prenom": r["prenom"],
                "grade": r["grade"],
                "grade_max": r["grade_max"],
                "note_20": r["note_20"],
                "absent": bool(r["absent"]),
                "remarque": r["remarque"],
            }
            for r in rows
        }

    def eval_store(self, eval_id: str) -> dict[str, Any] | None:
        """Équivalent allégé de :func:`core.session_store.load_scores` (``None`` si non corrigée)."""
        with self.connect() as conn:
            scored = conn.execute("SELECT scored FROM evaluations WHERE id = ?", (eval_id,)).fetchone()
            if not scored or not scored[0]:
                return None
            copies = conn.execute(
                "SELECT ord, copy_key, student_id FROM eval_copies WHERE eval_id = ? ORDER BY ord", (eval_id,)
            ).fetchall()
            answers = conn.execute(
                "SELECT copy_ord, qid, points, max, missing FROM student_answers WHERE eval_id = ?"
                " ORDER BY copy_ord, ord",
                (eval_id,),
            ).fetchall()
        by_copy: dict[int, dict[str, Any]] = {}
        all_scores: dict[str, Any] = {}
        for c in copies:
            questions: dict[str, Any] = {}
            by_copy[c["ord"]] = questions
            all_scores[c["copy_key"]] = {"student_id": c["student_id"], "questions": questions}
        for a in answers:
            info = {"missing": True} if a["missing"] else {"points": a["points"], "max": a["max"]}
            by_copy[a["copy_ord"]][a["qid"]] = info
        return {"all_scores": all_scores, "source": "studio_db"}

    def eval_answer_key(self, eval_id: str) -> dict[str, Any]:
        """Clé de réponses réduite (``theme`` / ``prompt`` / ``text`` par question, ordre conservé)."""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT qid, ak_json FROM eval_questions WHERE eval_id = ? ORDER BY ord", (eval_id,)
            ).fetchall()
        return {r["qid"]: (json.loads(r["ak_json"]) if r["ak_json"] is not None else {}) for r in rows}

    def asked_qids(self, classe: str) -> set[str]:
        """Identifiants (bruts et normalisés) déjà posés / corrigés dans une classe."""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT eq.qid, eq.base_qid FROM eval_questions eq JOIN evaluations e ON e.id = eq.eval_id"
                " WHERE e.classe = ? UNION SELECT a.qid, a.base_qid FROM student_answers a"
                f" JOIN evaluations e ON e.id = a.eval_id WHERE e.classe = ? AND a.missing = 0 AND {_VALID_SID}",
                (classe, classe),
            ).fetchall()
        return {value for row in rows for value in row if value}

    def students(self, classe: str) -> list[dict[str, str]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT sid, nom, prenom FROM students WHERE classe = ? ORDER BY lower(nom), lower(prenom), sid",
                (classe,),
            ).fetchall()
        return [{"id": r["sid"], "nom": r["nom"], "prenom": r["prenom"]} for r in rows]

    def skills_mastery(self, classe: str) -> list[dict[str, Any]]:
        """Maîtrise par élève × compétence (agrégat matérialisé, recalculé à la demande).

        La compétence vient de l'index de la banque (``% skill:``), sinon de l'identifiant normalisé.
        """
        valid_sid = _VALID_SID
        with self._transaction() as conn:
            conn.execute("DELETE FROM skills_mastery WHERE classe = ?", (classe,))
            conn.execute(
                "INSERT INTO skills_mastery(classe, sid, skill_id, skill_label, pts, max, attempts, rate)"
                " SELECT e.classe, a.sid, COALESCE(k.skill_id, a.base_qid), COALESCE(k.skill_label, a.base_qid),"
                " SUM(a.points), SUM(a.max), COUNT(*),"
                " CASE WHEN SUM(a.max) > 0 THEN ROUND(SUM(a.points) * 100.0 / SUM(a.max), 1) END"
                " FROM student_answers a JOIN evaluations e ON e.id = a.eval_id"
                # Colonnes « nues » + MAX() (SQLite) : compétence explicite (% skill:) prioritaire
                " LEFT JOIN (SELECT base_qid, skill_id, skill_label, MAX(skill_explicit) AS explicit"
                "            FROM questions WHERE qid IS NOT NULL GROUP BY base_qid) k ON k.base_qid = a.base_qid"
                f" WHERE e.classe = ? AND a.missing = 0 AND {valid_sid}"
                " GROUP BY e.classe, a.sid, COALESCE(k.skill_id, a.base_qid)",
                (classe,),
            )
            rows = conn.execute(
                "SELECT sid, skill_id, skill_label, pts, max, attempts, rate FROM skills_mastery"
                " WHERE classe = ? ORDER BY sid, skill_id",
                (classe,),
            ).fetchall()
        return [dict(r) for r in rows]


# --------------------------------------------------------------------------- ouverture


def open_db(base_dir: str | os.PathLike[str] | None) -> StudioDB | None:
    """Base ``studio.db`` de l'espace de travail ``base_dir`` (créée au besoin), ou ``None``.

    ``None`` si l'index est désactivé (``QCM_STUDIO_DB=0``), si ``base_dir`` n'existe pas ou en cas
    d'erreur SQLite / disque : l'appelant doit alors lire directement les fichiers.
    """
    if not enabled() or base_dir is None:
        return None
    try:
        workspace = Path(base_dir).resolve()
        if not workspace.is_dir():
            return None
        db = StudioDB(studio_db_path(workspace))
        db.initialize()
        return db
    except (OSError, sqlite3.Error) as exc:
        logger.warning("[studio.db] index indisponible, lecture directe des fichiers : %s", exc)
        return None
