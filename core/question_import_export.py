# SPDX-License-Identifier: AGPL-3.0-or-later
"""Import / export de questions sans LaTeX (CSV, Aiken, GIFT simplifié).

Phase 7.2 : permet aux enseignants d'importer ou d'exporter des séries de questions
depuis Calc/Excel (CSV UTF-8 protégé contre l'injection de formules) ou Moodle (Aiken/GIFT),
puis de valider chaque :class:`core.question_model.Question` via ``to_latex()``.
"""

from __future__ import annotations

import csv
import io
import re
import unicodedata
from collections.abc import Sequence

from core.question_model import Choice, Question, QuestionModelError

__all__ = [
    "CSV_COLUMNS",
    "IMPORT_FORMATS",
    "csv_template",
    "export_questions_csv",
    "parse_aiken",
    "parse_gift",
    "parse_import_payload",
    "parse_questions_csv",
    "sanitize_csv_cell",
]

CSV_COLUMNS = (
    "id",
    "theme",
    "type",
    "skill",
    "levels",
    "diff",
    "stem",
    "choice_1",
    "choice_2",
    "choice_3",
    "choice_4",
    "choice_5",
    "choice_6",
    "correct",
    "answers",
)
IMPORT_FORMATS = frozenset({"csv", "aiken", "gift"})
_FORMULA_CHARS = ("=", "+", "-", "@", "\t", "\r")
_AIKEN_CHOICE_RE = re.compile(r"^([A-Za-z])[.)]\s+(.+)$")
_AIKEN_ANS_RE = re.compile(r"^ANSWER\s*:\s*(.+)$", re.IGNORECASE)
_GIFT_TITLE_RE = re.compile(r"^::(.*?)::\s*(.*)$", re.DOTALL)


def _decode_bytes(raw: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _slug_id(prefix: str, idx: int, used: set[str]) -> str:
    norm = unicodedata.normalize("NFKD", prefix).encode("ascii", "ignore").decode("ascii")
    clean = re.sub(r"[^A-Za-z0-9-]+", "-", norm).strip("-") or "q"
    clean = clean[:80]
    cand = f"{clean}-{idx}"
    while cand in used:
        idx += 1
        cand = f"{clean}-{idx}"
    used.add(cand)
    return cand


def sanitize_csv_cell(value: str) -> str:
    """Neutralise l'injection de formules tableur (``=``, ``+``, ``-``, ``@``, ``\\t``, ``\\r``)."""
    text = str(value or "")
    if text and text[0] in _FORMULA_CHARS:
        return "'" + text
    return text


def _unsanitize_csv_cell(value: str) -> str:
    text = str(value or "").strip()
    if len(text) >= 2 and text[0] == "'" and text[1] in _FORMULA_CHARS:
        return text[1:]
    return text


def export_questions_csv(questions: Sequence[Question]) -> str:
    """Sérialise ``questions`` en CSV UTF-8 avec BOM (séparateur ``;``), protégé anti-formules."""
    buf = io.StringIO()
    buf.write("\ufeff")
    writer = csv.writer(buf, delimiter=";", lineterminator="\n")
    writer.writerow(CSV_COLUMNS)
    for q in questions:
        choices = list(q.choices[:6])
        choice_cells = [ch.text for ch in choices] + [""] * max(0, 6 - len(choices))
        correct_idx = [str(i) for i, ch in enumerate(choices, start=1) if ch.correct]
        row = [
            q.id,
            q.theme,
            q.qtype,
            q.skill,
            ", ".join(q.levels),
            str(q.diff) if q.diff is not None else "",
            q.stem,
            *choice_cells,
            ",".join(correct_idx),
            " | ".join(q.short_answers),
        ]
        writer.writerow([sanitize_csv_cell(cell) for cell in row])
    return buf.getvalue()


def csv_template() -> str:
    """Gabarit CSV prêt à remplir (1 QCM + 1 question à réponse courte)."""
    sample = [
        Question(
            id="exemple-qcm-1",
            theme="calcul-numerique",
            qtype="qcm",
            stem="Quelle est la valeur de $2 + 3 \\times 4$ ?",
            choices=[
                Choice("14", True),
                Choice("20", False),
                Choice("10", False),
                Choice("24", False),
            ],
            skill="Priorités opératoires",
            levels=["2nde"],
            diff=1,
        ),
        Question(
            id="exemple-courte-1",
            theme="calcul-numerique",
            qtype="short",
            stem="Calculer $\\dfrac{1}{2} + \\dfrac{1}{4}$ sous forme de fraction irréductible.",
            short_answers=["3/4", "0,75"],
            skill="Additionner des fractions",
            levels=["2nde"],
            diff=2,
        ),
    ]
    return export_questions_csv(sample)


def _parse_correct_tokens(raw: str, n_choices: int) -> set[int]:
    """Interprète ``1``, ``1,3``, ``B`` ou ``A,C`` en indices 1-based valides."""
    out: set[int] = set()
    for tok in re.split(r"[,;\s]+", raw.strip()):
        if not tok:
            continue
        if tok.isdigit():
            idx = int(tok)
            if 1 <= idx <= n_choices:
                out.add(idx)
        elif len(tok) == 1 and tok.isalpha():
            idx = ord(tok.upper()) - ord("A") + 1
            if 1 <= idx <= n_choices:
                out.add(idx)
    return out


def parse_questions_csv(raw_bytes: bytes, *, default_theme: str = "") -> tuple[list[Question], list[str]]:
    """Parse un CSV (séparateur ``;`` ou ``,``) en ``(questions_valides, erreurs)``."""
    text = _decode_bytes(raw_bytes)
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        return [], ["Le fichier CSV est vide."]
    delim = ";" if lines[0].count(";") >= lines[0].count(",") else ","
    reader = csv.DictReader(io.StringIO("\n".join(lines)), delimiter=delim)
    if not reader.fieldnames:
        return [], ["En-tête CSV manquant."]
    norm_fields = {f.strip().lower(): f for f in reader.fieldnames if f}
    if "stem" not in norm_fields:
        return [], ["Colonne obligatoire 'stem' (énoncé) absente du CSV."]

    def cell(row: dict[str, str | None], col: str) -> str:
        orig = norm_fields.get(col)
        return _unsanitize_csv_cell(row.get(orig, "") if orig else "")

    questions: list[Question] = []
    errors: list[str] = []
    used_ids: set[str] = set()

    for row_num, row in enumerate(reader, start=2):
        stem = cell(row, "stem")
        if not stem:
            errors.append(f"Ligne {row_num} : énoncé vide.")
            continue
        theme = cell(row, "theme") or default_theme or "import"
        raw_id = cell(row, "id")
        qid = raw_id if raw_id else _slug_id(f"{theme}-imp", row_num - 1, used_ids)
        used_ids.add(qid)

        skill = cell(row, "skill")
        levels_raw = cell(row, "levels")
        levels = [lv.strip() for lv in re.split(r"[,;]+", levels_raw) if lv.strip()]
        diff_raw = cell(row, "diff")
        diff: int | None = None
        if diff_raw:
            if diff_raw.isdigit() and 1 <= int(diff_raw) <= 5:
                diff = int(diff_raw)
            else:
                errors.append(f"Ligne {row_num} : difficulté invalide ({diff_raw!r}, attendu 1..5).")
                continue

        raw_choices = [cell(row, f"choice_{i}") for i in range(1, 7)]
        non_empty_choices = [c for c in raw_choices if c]
        answers_raw = cell(row, "answers")
        answers = [a.strip() for a in answers_raw.split("|") if a.strip()]

        qtype = cell(row, "type").lower()
        correct_indices = _parse_correct_tokens(cell(row, "correct"), len(non_empty_choices))
        if not qtype:
            if answers and not non_empty_choices:
                qtype = "short"
            elif len(correct_indices) > 1:
                qtype = "questionmult"
            else:
                qtype = "qcm"

        choices = [
            Choice(txt, (i in correct_indices)) for i, txt in enumerate(non_empty_choices, start=1)
        ]
        try:
            q = Question(
                id=qid,
                theme=theme,
                qtype=qtype,
                stem=stem,
                choices=choices,
                short_answers=answers,
                skill=skill,
                levels=levels,
                diff=diff,
            )
            q.to_latex()
        except QuestionModelError as exc:
            errors.append(f"Ligne {row_num} ({qid}) : {exc}")
            continue
        questions.append(q)

    return questions, errors


def parse_aiken(text: str, *, theme: str, id_prefix: str = "") -> tuple[list[Question], list[str]]:
    """Parse le format Aiken (``A. …`` + ``ANSWER: B``) en questions QCM."""
    blocks = re.split(r"\r?\n\s*\r?\n", text.strip())
    questions: list[Question] = []
    errors: list[str] = []
    used_ids: set[str] = set()
    prefix = id_prefix or f"{theme}-aiken"

    for b_idx, block in enumerate(blocks, start=1):
        lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        if not lines:
            continue
        stem_lines: list[str] = []
        choices_raw: list[tuple[str, str]] = []
        answer_line: str | None = None
        for ln in lines:
            m_ans = _AIKEN_ANS_RE.match(ln)
            if m_ans:
                answer_line = m_ans.group(1).strip()
                continue
            m_ch = _AIKEN_CHOICE_RE.match(ln)
            if m_ch:
                choices_raw.append((m_ch.group(1).upper(), m_ch.group(2).strip()))
                continue
            if not choices_raw:
                stem_lines.append(ln)

        if not stem_lines or not choices_raw or answer_line is None:
            errors.append(f"Bloc Aiken #{b_idx} incomplet (énoncé, choix A./B. et ANSWER: requis).")
            continue

        correct_letters = {tok.strip().upper() for tok in re.split(r"[,;\s]+", answer_line) if tok.strip()}
        choices = [Choice(txt, letter in correct_letters) for letter, txt in choices_raw]
        qtype = "questionmult" if sum(1 for c in choices if c.correct) > 1 else "qcm"
        qid = _slug_id(prefix, b_idx, used_ids)
        try:
            q = Question(id=qid, theme=theme, qtype=qtype, stem="\n".join(stem_lines), choices=choices)
            q.to_latex()
        except QuestionModelError as exc:
            errors.append(f"Bloc Aiken #{b_idx} ({qid}) : {exc}")
            continue
        questions.append(q)

    return questions, errors


def _unescape_gift(text: str) -> str:
    return re.sub(r"\\([~=#{}:])", r"\1", text).strip()


def _split_gift_blocks(text: str) -> list[str]:
    clean_lines = [ln for ln in text.splitlines() if not ln.lstrip().startswith("//")]
    cleaned = "\n".join(clean_lines)
    return [b.strip() for b in re.split(r"\r?\n\s*\r?\n", cleaned) if b.strip()]


def parse_gift(text: str, *, theme: str, id_prefix: str = "") -> tuple[list[Question], list[str]]:
    """Parse un sous-ensemble propre du format Moodle GIFT (QCM, multiple, réponse courte, Vrai/Faux)."""
    blocks = _split_gift_blocks(text)
    questions: list[Question] = []
    errors: list[str] = []
    used_ids: set[str] = set()
    prefix = id_prefix or f"{theme}-gift"

    for b_idx, block in enumerate(blocks, start=1):
        work = block
        raw_title = ""
        m_title = _GIFT_TITLE_RE.match(work)
        if m_title:
            raw_title = _unescape_gift(m_title.group(1))
            work = m_title.group(2).strip()

        # Repérer le bloc d'accolades {...} non échappé
        brace_start = -1
        brace_end = -1
        i = 0
        while i < len(work):
            if work[i] == "\\":
                i += 2
                continue
            if work[i] == "{" and brace_start < 0:
                brace_start = i
            elif work[i] == "}" and brace_start >= 0:
                brace_end = i
                break
            i += 1

        if brace_start < 0 or brace_end < 0:
            errors.append(f"Bloc GIFT #{b_idx} : accolades {{...}} manquantes.")
            continue

        stem = _unescape_gift(work[:brace_start])
        body = work[brace_start + 1 : brace_end].strip()
        tail = _unescape_gift(work[brace_end + 1 :])
        if tail:
            stem = f"{stem} {tail}".strip()

        qid = _slug_id(raw_title or prefix, b_idx, used_ids)
        upper_body = body.upper()
        choices: list[Choice] = []
        answers: list[str] = []
        qtype = "qcm"

        if upper_body in ("T", "TRUE", "F", "FALSE"):
            is_true = upper_body in ("T", "TRUE")
            choices = [Choice("Vrai", is_true), Choice("Faux", not is_true)]
            qtype = "qcm"
        else:
            tokens = re.findall(r"([=~])((?:\\.|[^=~])*)", body)
            if not tokens:
                errors.append(f"Bloc GIFT #{b_idx} ({qid}) : aucune réponse trouvée dans {{...}}.")
                continue
            has_tilde = any(sig == "~" for sig, _ in tokens)
            if not has_tilde:
                # Réponse courte GIFT (=rep1 =rep2)
                ans_list = []
                for _sig, val in tokens:
                    clean_val = val.split("#", 1)[0]
                    clean_val = re.sub(r"^%[^%]+%", "", clean_val.strip())
                    ans_text = _unescape_gift(clean_val)
                    if ans_text:
                        ans_list.append(ans_text)
                answers = ans_list
                qtype = "short"
            else:
                ch_list: list[Choice] = []
                for sig, val in tokens:
                    clean_val = val.split("#", 1)[0].strip()
                    is_corr = sig == "="
                    m_pct = re.match(r"^%(-?\d+(?:\.\d+)?)%(.*)$", clean_val, re.DOTALL)
                    if m_pct:
                        pct = float(m_pct.group(1))
                        clean_val = m_pct.group(2)
                        is_corr = pct > 0
                    ch_text = _unescape_gift(clean_val)
                    if ch_text:
                        ch_list.append(Choice(ch_text, is_corr))
                choices = ch_list
                n_corr = sum(1 for c in choices if c.correct)
                qtype = "questionmult" if n_corr > 1 else "qcm"

        try:
            q = Question(id=qid, theme=theme, qtype=qtype, stem=stem, choices=choices, short_answers=answers)
            q.to_latex()
        except QuestionModelError as exc:
            errors.append(f"Bloc GIFT #{b_idx} ({qid}) : {exc}")
            continue
        questions.append(q)

    return questions, errors


def parse_import_payload(
    raw_bytes: bytes, fmt: str, *, theme: str, id_prefix: str = ""
) -> tuple[list[Question], list[str]]:
    """Point d'entrée unifié pour CSV, Aiken et GIFT."""
    fmt_clean = str(fmt or "").strip().lower()
    if fmt_clean not in IMPORT_FORMATS:
        return [], [f"Format d'import inconnu : {fmt!r} (attendu : csv, aiken ou gift)."]
    if fmt_clean == "csv":
        return parse_questions_csv(raw_bytes, default_theme=theme)
    text = _decode_bytes(raw_bytes)
    if fmt_clean == "aiken":
        return parse_aiken(text, theme=theme, id_prefix=id_prefix)
    return parse_gift(text, theme=theme, id_prefix=id_prefix)
