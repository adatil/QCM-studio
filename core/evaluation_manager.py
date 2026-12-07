#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Gestionnaire d'évaluations et stockage propre des sujets par classe :
evaluations/<classe>/<date>_<matiere>/
"""

import os
import re
import shutil
import json
import csv
import logging
import tempfile
from datetime import datetime

from core.paths import app_file, code_root

logger = logging.getLogger(__name__)


def atomic_write_text(path, text, encoding="utf-8"):
    """Écrit `text` dans `path` de façon atomique (fichier temporaire + fsync + os.replace)."""
    directory = os.path.dirname(os.path.abspath(path))
    fd, tmp_path = tempfile.mkstemp(prefix=".tmp_", suffix=os.path.basename(path), dir=directory)
    try:
        with os.fdopen(fd, "w", encoding=encoding, newline="") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        try:
            os.remove(tmp_path)
        except OSError:
            pass
        raise


def _sanitize_path_component(value, default="inconnu"):
    """Assainit un composant de chemin (pas de '/', '\\', '..', ni caractères spéciaux)."""
    raw = str(value or "").strip()
    cleaned = "".join(c if (c.isalnum() or c in "-_") else "_" for c in raw)
    cleaned = re.sub(r"_+", "_", cleaned).strip("_-")
    return cleaned or default


def _parse_sp(val):
    """Parse une coordonnée LaTeX (sp) en entier, ou None si vide/invalide."""
    if val is None:
        return None
    s = str(val).strip()
    if not s:
        return None
    try:
        return int(s)
    except ValueError:
        return None


def get_evaluations_root(base_dir):
    root = os.path.join(base_dir, "evaluations")
    os.makedirs(root, exist_ok=True)
    return root


def create_evaluation(base_dir, classe, subject, level=None, custom_name=None):
    """Crée l'arborescence d'une nouvelle évaluation sous evaluations/<classe>/<date>_<matiere>."""
    evals_root = get_evaluations_root(base_dir)
    clean_classe = _sanitize_path_component(classe, default="classe")
    clean_subject = _sanitize_path_component(subject, default="matiere")
    class_dir = os.path.join(evals_root, clean_classe)
    os.makedirs(class_dir, exist_ok=True)

    date_str = datetime.now().strftime("%Y-%m-%d")
    base_name = f"{date_str}_{clean_subject}"
    if custom_name:
        clean_custom = _sanitize_path_component(custom_name, default=clean_subject)
        base_name = f"{date_str}_{clean_custom}"

    eval_dir = os.path.join(class_dir, base_name)
    counter = 2
    while os.path.exists(eval_dir):
        eval_dir = os.path.join(class_dir, f"{base_name}_v{counter}")
        counter += 1

    os.makedirs(eval_dir, exist_ok=True)
    os.makedirs(os.path.join(eval_dir, "scans"), exist_ok=True)
    os.makedirs(os.path.join(eval_dir, "copies_corrigees"), exist_ok=True)
    os.makedirs(os.path.join(eval_dir, "exports"), exist_ok=True)

    meta = {
        "classe": clean_classe,
        "subject": clean_subject,
        "level": level or "",
        "name": os.path.basename(eval_dir),
        "created_at": datetime.now().isoformat(),
        "date": date_str,
    }
    with open(os.path.join(eval_dir, "meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=2, ensure_ascii=False)

    return eval_dir


def archive_generation_artifacts(eval_dir, pdf_src, layout_src, tex_src, students_csv_src, meta_extra=None, answer_key=None):
    """Copie les fichiers générés dans le dossier de l'évaluation pour archivage définitif."""
    if not os.path.exists(eval_dir):
        os.makedirs(eval_dir, exist_ok=True)

    meta_file = os.path.join(eval_dir, "meta.json")
    meta = {}
    if os.path.exists(meta_file):
        try:
            with open(meta_file, "r", encoding="utf-8") as f:
                meta = json.load(f)
        except Exception as exc:
            logger.warning("Lecture meta.json (%s) impossible : %s", meta_file, exc)

    classe = meta.get("classe", "classe")
    subject = meta.get("subject", "matiere")

    # 1. Copie du PDF Sujet
    pdf_dest = os.path.join(eval_dir, f"sujet_{classe}_{subject}.pdf")
    if os.path.exists(pdf_src):
        shutil.copy2(pdf_src, pdf_dest)

    # 2. Copie et validation du Layout CSV
    layout_dest = os.path.join(eval_dir, "layout.csv")
    if os.path.exists(layout_src):
        # Validation robuste : gère champs vides/non numériques et tolère une case isolée à (0,0)
        with open(layout_src, "r", encoding="utf-8") as lf:
            reader = csv.DictReader(lf, delimiter=";")
            rows = [r for r in reader if r and any((v or "").strip() for v in r.values())]

        box_rows = [r for r in rows if (r.get("qid") or "").strip().upper() != "NAMEFIELD"]
        if box_rows:
            zero_coords = []
            malformed_rows = []
            for r in box_rows:
                x_val = _parse_sp(r.get("x_sp"))
                y_val = _parse_sp(r.get("y_sp"))
                if x_val is None or y_val is None:
                    malformed_rows.append(r)
                elif x_val == 0 or y_val == 0:
                    zero_coords.append(r)

            invalid_total = len(zero_coords) + len(malformed_rows)
            valid_total = len(box_rows) - invalid_total
            if valid_total == 0 or (invalid_total > 1 and invalid_total > len(box_rows) / 2):
                err_msg = (
                    f"Échec de l'archivage : {invalid_total}/{len(box_rows)} cases invalides "
                    f"({len(zero_coords)} à coordonnées nulles, {len(malformed_rows)} malformées) "
                    f"dans layout.csv. La compilation LaTeX a divergé."
                )
                logger.error("%s", err_msg)
                raise RuntimeError(err_msg)
            elif invalid_total > 0:
                logger.warning(
                    "layout.csv : %d/%d case(s) invalide(s) (%d à 0, %d malformée(s)), archivage poursuivi.",
                    invalid_total,
                    len(box_rows),
                    len(zero_coords),
                    len(malformed_rows),
                )
        shutil.copy2(layout_src, layout_dest)

    # 3. Copie du code LaTeX complet
    tex_dest = os.path.join(eval_dir, "source.tex")
    if os.path.exists(tex_src):
        shutil.copy2(tex_src, tex_dest)

    # 4. Copie de la liste des élèves
    students_dest = os.path.join(eval_dir, "students.csv")
    if os.path.exists(students_csv_src):
        shutil.copy2(students_csv_src, students_dest)

    # 5. Copie du style LaTeX pour reproductibilité parfaite à long terme
    engine_sty_src = os.fspath(code_root() / "core" / "qcm_engine.sty")
    if os.path.exists(engine_sty_src):
        shutil.copy2(engine_sty_src, os.path.join(eval_dir, "qcm_engine.sty"))

    if meta_extra:
        meta.update(meta_extra)

    meta["artifacts"] = {
        "pdf": os.path.basename(pdf_dest),
        "layout": "layout.csv",
        "source": "source.tex",
        "students": "students.csv",
        "qcm_engine": "qcm_engine.sty"
    }

    if answer_key is not None:
        answer_key_dest = os.path.join(eval_dir, "answer_key.json")
        with open(answer_key_dest, "w", encoding="utf-8") as akf:
            json.dump(answer_key, akf, indent=2, ensure_ascii=False)
        meta["artifacts"]["answer_key"] = "answer_key.json"

    with open(meta_file, "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=2, ensure_ascii=False)

    return get_evaluation_paths(eval_dir)


def get_evaluation_paths(eval_dir):
    """Retourne un dictionnaire contenant les chemins complets de tous les composants de l'éval."""
    meta_file = os.path.join(eval_dir, "meta.json")
    classe = "classe"
    subject = "matiere"
    if os.path.exists(meta_file):
        try:
            with open(meta_file, "r", encoding="utf-8") as f:
                data = json.load(f)
                classe = data.get("classe", classe)
                subject = data.get("subject", subject)
        except Exception as exc:
            logger.warning("Lecture meta.json (%s) impossible : %s", meta_file, exc)

    pdf_cand = os.path.join(eval_dir, f"sujet_{classe}_{subject}.pdf")
    if not os.path.exists(pdf_cand):
        # Chercher n'importe quel sujet_*.pdf
        for f in os.listdir(eval_dir):
            if f.startswith("sujet_") and f.endswith(".pdf"):
                pdf_cand = os.path.join(eval_dir, f)
                break

    exports_dir = os.path.join(eval_dir, "exports")
    return {
        "dir": eval_dir,
        "pdf": pdf_cand,
        "pdf_2up": os.path.join(eval_dir, f"sujet_{classe}_{subject}_2parPage.pdf"),
        "corrige": os.path.join(eval_dir, f"corrige_{classe}_{subject}.pdf"),
        "layout": os.path.join(eval_dir, "layout.csv"),
        "source": os.path.join(eval_dir, "source.tex"),
        "students": os.path.join(eval_dir, "students.csv"),
        "scans_dir": os.path.join(eval_dir, "scans"),
        "copies_dir": os.path.join(eval_dir, "copies_corrigees"),
        "exports_dir": exports_dir,
        "elea_dir": os.path.join(exports_dir, "elea"),
        "pronote_csv": os.path.join(exports_dir, "notes_pronote.csv"),
        "answer_key": os.path.join(eval_dir, "answer_key.json"),
        "short_grades": os.path.join(eval_dir, "short_answers_grades.json"),
        "name_associations": os.path.join(eval_dir, "name_associations.json"),
        # Session de correction (core/session_store.py) : session.json + pages/ + scores.json ;
        # correction_session.pkl = ancien format, lu en repli uniquement.
        "session_file": os.path.join(eval_dir, "session.json"),
        "scores_file": os.path.join(eval_dir, "scores.json"),
        "pages_dir": os.path.join(eval_dir, "pages"),
        "legacy_session_file": os.path.join(eval_dir, "correction_session.pkl"),
    }


def get_evaluation_status(eval_dir, paths=None):
    """Détecte rapidement l'état d'avancement d'une évaluation (sans charger la session)."""
    p = paths or get_evaluation_paths(eval_dir)

    n_scans = 0
    scans_dir = p.get("scans_dir", "")
    if scans_dir and os.path.isdir(scans_dir):
        try:
            n_scans = sum(1 for f in os.listdir(scans_dir) if f.lower().endswith(".pdf"))
        except OSError:
            n_scans = 0

    n_copies = 0
    copies_dir = p.get("copies_dir", "")
    if copies_dir and os.path.isdir(copies_dir):
        try:
            n_copies = sum(1 for f in os.listdir(copies_dir) if f.lower().endswith(".pdf"))
        except OSError:
            n_copies = 0

    from core.session_store import has_session as _has_session

    has_session = _has_session(eval_dir)
    exports_dir = p.get("exports_dir", os.path.join(eval_dir, "exports"))
    elea_dir = p.get("elea_dir", os.path.join(exports_dir, "elea"))

    has_pronote = (
        os.path.exists(p.get("pronote_csv", ""))
        or os.path.exists(os.path.join(eval_dir, "notes_pronote.csv"))
    )
    has_elea = (
        os.path.exists(os.path.join(elea_dir, "elea_notes_import.csv"))
        or os.path.exists(os.path.join(exports_dir, "elea_notes_import.csv"))
        or os.path.exists(os.path.join(eval_dir, "elea_notes_import.csv"))
    )

    if has_session or n_copies > 0:
        code = "corrected"
        copies_txt = f"{n_copies} copie{'s' if n_copies > 1 else ''}" if n_copies > 0 else "session"
        export_tags = []
        if has_pronote:
            export_tags.append("Pronote")
        if has_elea:
            export_tags.append("Éléa")
        exp_suffix = f" • 📤 {'+'.join(export_tags)}" if export_tags else ""
        label = f"✅ Corrigé ({copies_txt}){exp_suffix}"
    elif n_scans > 0:
        code = "scanned"
        label = f"📥 Scanné ({n_scans} PDF)"
    else:
        code = "created"
        label = "📝 Créé"

    return {
        "code": code,
        "label": label,
        "n_scans": n_scans,
        "n_copies": n_copies,
        "has_session": has_session,
        "has_pronote": has_pronote,
        "has_elea": has_elea,
    }


def list_evaluations(base_dir):
    """Liste l'ensemble des évaluations existantes, triées par date décroissante."""
    evals_root = get_evaluations_root(base_dir)
    results = []

    if not os.path.exists(evals_root):
        return results

    for classe in sorted(os.listdir(evals_root)):
        if classe.startswith("_") or classe.startswith("."):
            continue
        class_path = os.path.join(evals_root, classe)
        if not os.path.isdir(class_path):
            continue

        for eval_name in sorted(os.listdir(class_path)):
            eval_dir = os.path.join(class_path, eval_name)
            if not os.path.isdir(eval_dir):
                continue

            meta_file = os.path.join(eval_dir, "meta.json")
            meta = {}
            if os.path.exists(meta_file):
                try:
                    with open(meta_file, "r", encoding="utf-8") as f:
                        meta = json.load(f)
                except Exception as exc:
                    logger.warning("Lecture meta.json (%s) impossible : %s", meta_file, exc)

            paths = get_evaluation_paths(eval_dir)
            created_at = meta.get("created_at", "")
            date_str = meta.get("date", eval_name.split("_")[0] if "_" in eval_name else "")
            subject = meta.get("subject", eval_name.split("_", 1)[1] if "_" in eval_name else "")

            paper_format = str(meta.get("paper_format", "A4")).upper()
            two_versions = bool(meta.get("two_versions", False))
            tag_parts = []
            if paper_format == "A5":
                tag_parts.append("A5")
            if two_versions:
                tag_parts.append("A/B")
            tag_suffix = f" ({', '.join(tag_parts)})" if tag_parts else ""
            status_info = get_evaluation_status(eval_dir, paths)

            results.append({
                "id": f"{classe}/{eval_name}",
                "display": f"[{classe}] {eval_name}{tag_suffix}  —  {status_info['label']}",
                "classe": classe,
                "name": eval_name,
                "subject": subject,
                "date": date_str,
                "created_at": created_at,
                "paper_format": paper_format,
                "two_versions": two_versions,
                "status_code": status_info["code"],
                "status_label": status_info["label"],
                "status": status_info,
                "meta": meta,
                "dir": eval_dir,
                "paths": paths,
                "has_pdf": os.path.exists(paths["pdf"]),
                "has_layout": os.path.exists(paths["layout"]),
                "has_students": os.path.exists(paths["students"]),
            })

    # Trier les plus récents en premier
    results.sort(key=lambda x: (x.get("created_at") or x.get("name")), reverse=True)
    return results


def rename_evaluation(eval_dir, new_name):
    """Renomme le dossier d'une évaluation et met à jour meta.json."""
    if not eval_dir or not os.path.isdir(eval_dir):
        raise FileNotFoundError(f"Dossier introuvable : {eval_dir}")
    clean_new = _sanitize_path_component(new_name)
    if not clean_new or clean_new == "inconnu":
        raise ValueError("Nom d'évaluation invalide.")
    parent = os.path.dirname(eval_dir)
    dest_dir = os.path.join(parent, clean_new)
    if os.path.abspath(dest_dir) == os.path.abspath(eval_dir):
        return eval_dir
    if os.path.exists(dest_dir):
        raise FileExistsError(f"Une évaluation nommée '{clean_new}' existe déjà dans cette classe.")

    os.rename(eval_dir, dest_dir)
    meta_file = os.path.join(dest_dir, "meta.json")
    if os.path.exists(meta_file):
        try:
            with open(meta_file, "r", encoding="utf-8") as f:
                meta = json.load(f)
            meta["name"] = clean_new
            with open(meta_file, "w", encoding="utf-8") as f:
                json.dump(meta, f, indent=2, ensure_ascii=False)
        except Exception as exc:
            logger.warning("Mise à jour meta.json (%s) impossible après renommage : %s", meta_file, exc)
    return dest_dir


def archive_evaluation(eval_dir, base_dir):
    """Déplace une évaluation dans evaluations/_archives/<classe>/<nom>."""
    if not eval_dir or not os.path.isdir(eval_dir):
        raise FileNotFoundError(f"Dossier introuvable : {eval_dir}")
    classe = os.path.basename(os.path.dirname(eval_dir))
    name = os.path.basename(eval_dir)
    arch_parent = os.path.join(get_evaluations_root(base_dir), "_archives", classe)
    os.makedirs(arch_parent, exist_ok=True)
    dest = os.path.join(arch_parent, name)
    counter = 2
    while os.path.exists(dest):
        dest = os.path.join(arch_parent, f"{name}_v{counter}")
        counter += 1
    shutil.move(eval_dir, dest)
    return dest


def delete_evaluation(eval_dir):
    """Supprime définitivement le dossier d'une évaluation."""
    if not eval_dir or not os.path.isdir(eval_dir):
        raise FileNotFoundError(f"Dossier introuvable : {eval_dir}")
    shutil.rmtree(eval_dir)
    return True


def generate_absent_makeup_pdf(eval_dir, absent_students, base_dir):
    """
    Génère un sujet PDF de rattrapage pour les élèves absents d'une évaluation,
    avec de nouveaux numéros de copies (max_copy_id + 1 ...) et fusionne les
    coordonnées dans layout.csv pour permettre l'ajout direct via '➕ Ajouter un scan'.
    """
    import random
    import subprocess
    import tempfile

    if not absent_students:
        raise ValueError("Aucun élève absent fourni.")

    paths = get_evaluation_paths(eval_dir)
    source_tex = paths["source"]
    layout_csv = paths["layout"]
    if not os.path.exists(source_tex):
        raise FileNotFoundError(f"Fichier source.tex introuvable : {source_tex}")
    if not os.path.exists(layout_csv):
        raise FileNotFoundError(f"Fichier layout.csv introuvable : {layout_csv}")

    # 1. Trouver le numéro de copie maximum existant dans layout.csv
    max_copy_id = 0
    with open(layout_csv, "r", encoding="utf-8") as lf:
        reader = csv.DictReader(lf, delimiter=";")
        for r in reader:
            try:
                cid = int((r.get("copy") or "0").strip())
                if cid > max_copy_id:
                    max_copy_id = cid
            except ValueError:
                pass

    meta = {}
    meta_file = os.path.join(eval_dir, "meta.json")
    if os.path.exists(meta_file):
        try:
            with open(meta_file, "r", encoding="utf-8") as mf:
                meta = json.load(mf)
        except Exception as exc:
            logger.warning("Lecture meta.json (%s) impossible : %s", meta_file, exc)
    is_a5 = str(meta.get("paper_format", "A4")).upper() == "A5"

    with open(source_tex, "r", encoding="utf-8") as sf:
        tex_content = sf.read()

    # Patcher : nouvelle graine aléatoire, nombre de copies anonymes, et offset de copycount
    new_seed = random.randint(1000, 999999)
    tex_content = re.sub(r"\\def\\qcmseed\{\d+\}", rf"\\def\\qcmseed{{{new_seed}}}", tex_content)
    tex_content = re.sub(r"\\providecommand\{\\qcmseed\}\{\d+\}", rf"\\providecommand{{\\qcmseed}}{{{new_seed}}}", tex_content)
    tex_content = re.sub(
        r"\\def\\anonymouscopies\{\d+\}",
        rf"\\def\\anonymouscopies{{{len(absent_students)}}}",
        tex_content,
    )
    tex_content = re.sub(
        r"\\providecommand\{\\anonymouscopies\}\{\d+\}",
        rf"\\providecommand{{\\anonymouscopies}}{{{len(absent_students)}}}",
        tex_content,
    )
    if "\\begin{document}" in tex_content:
        tex_content = tex_content.replace(
            "\\begin{document}",
            f"\\begin{{document}}\n\\setcounter{{qcm@copycount}}{{{max_copy_id}}}",
            1,
        )

    temp_dir = tempfile.mkdtemp(prefix="amc_rattrapage_")
    try:
        core_tmp = os.path.join(temp_dir, "core")
        os.makedirs(core_tmp, exist_ok=True)
        sty_src = os.path.join(eval_dir, "qcm_engine.sty")
        if not os.path.exists(sty_src):
            sty_src = os.fspath(app_file(base_dir, "core", "qcm_engine.sty"))
        if os.path.exists(sty_src):
            shutil.copy2(sty_src, os.path.join(core_tmp, "qcm_engine.sty"))

        from core.compiler import link_or_copy_dir, run_latex_compilation

        src_dir = os.fspath(app_file(base_dir, "src"))
        if os.path.isdir(src_dir):
            link_or_copy_dir(src_dir, os.path.join(temp_dir, "src"))

        # Écrire students.csv avec uniquement les absents
        st_tmp = os.path.join(temp_dir, "students.csv")
        with open(st_tmp, "w", encoding="utf-8", newline="") as f:
            w = csv.writer(f)
            w.writerow(["id", "nom", "prenom"])
            for st in absent_students:
                w.writerow([st["id"], st["nom"], st["prenom"]])

        tex_tmp = os.path.join(temp_dir, "rattrapage.tex")
        with open(tex_tmp, "w", encoding="utf-8") as f:
            f.write(tex_content)

        for _ in range(2):
            rc, out, err = run_latex_compilation(
                ["pdflatex", "-interaction=nonstopmode", "rattrapage.tex"],
                cwd=temp_dir,
                timeout=120,
            )
            if rc != 0 and not os.path.exists(os.path.join(temp_dir, "rattrapage.pdf")):
                raise RuntimeError(f"Échec compilation pdflatex rattrapage :\n{(out + err)[-800:]}")

        pdf_tmp = os.path.join(temp_dir, "rattrapage.pdf")
        layout_tmp = os.path.join(temp_dir, "layout.csv")
        if not os.path.exists(pdf_tmp) or not os.path.exists(layout_tmp):
            raise RuntimeError("PDF ou layout.csv de rattrapage non généré.")

        # Fusionner les nouvelles lignes de layout.csv dans le layout.csv de l'évaluation
        with open(layout_tmp, "r", encoding="utf-8") as f:
            new_lines = [line for line in f.readlines()[1:] if line.strip()]
        if new_lines:
            # Ajout ATOMIQUE : on réécrit l'ensemble dans un fichier temporaire du même
            # dossier puis os.replace (un plantage ne laisse jamais un layout.csv tronqué).
            with open(layout_csv, "r", encoding="utf-8") as lf:
                existing = lf.read()
            if existing and not existing.endswith("\n"):
                existing += "\n"
            appended = "".join(line if line.endswith("\n") else (line + "\n") for line in new_lines)
            # Copie de sécurité de la grille précédente (récupération manuelle possible)
            shutil.copy2(layout_csv, layout_csv + ".bak")
            atomic_write_text(layout_csv, existing + appended)

        out_dir = os.path.join(paths["exports_dir"], "rattrapage")
        os.makedirs(out_dir, exist_ok=True)
        out_pdf = os.path.join(out_dir, f"sujet_rattrapage_{len(absent_students)}abs.pdf")
        shutil.copy2(pdf_tmp, out_pdf)

        out_2up = None
        if is_a5:
            from core.latex_engine import impose_a5_to_a4_landscape
            out_2up = os.path.join(out_dir, f"sujet_rattrapage_{len(absent_students)}abs_2parPage.pdf")
            impose_a5_to_a4_landscape(out_pdf, out_2up)

        return {
            "pdf": out_pdf,
            "pdf_2up": out_2up,
            "first_copy_id": max_copy_id + 1,
            "last_copy_id": max_copy_id + len(absent_students),
            "count": len(absent_students),
        }
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def _resolve_class_amc_csv(base_dir, class_name):
    """Retourne le chemin vers data/<class_name>_amc.csv (en le générant si seul .csv existe)."""
    data_dir = os.path.join(base_dir, "data")
    amc_path = os.path.join(data_dir, f"{class_name}_amc.csv")
    if os.path.exists(amc_path):
        return amc_path
    raw_path = os.path.join(data_dir, f"{class_name}.csv")
    if os.path.exists(raw_path):
        from utils.csv_helper import clean_csv
        clean_csv(raw_path, amc_path)
        if os.path.exists(amc_path):
            return amc_path
    raise FileNotFoundError(
        f"Liste d'élèves introuvable pour la classe '{class_name}' dans {data_dir}."
    )


def _count_csv_students(csv_path):
    """Compte le nombre d'élèves (lignes non vides hors en-tête) dans un fichier AMC CSV."""
    if not csv_path or not os.path.exists(csv_path):
        return 0
    try:
        with open(csv_path, "r", encoding="utf-8-sig") as f:
            reader = csv.reader(f)
            next(reader, None)
            return sum(1 for row in reader if row and any(c.strip() for c in row))
    except Exception:
        return 0


def inspect_evaluation_reuse_compatibility(base_dir, source_eval_dir, target_class):
    """Vérifie la compatibilité d'une évaluation existante pour réutilisation sur une autre classe."""
    paths = get_evaluation_paths(source_eval_dir)
    warnings = []

    # 1. Mode anonyme ?
    is_anonymous = True
    src_tex = paths.get("source", "")
    if src_tex and os.path.exists(src_tex):
        try:
            with open(src_tex, "r", encoding="utf-8", errors="ignore") as f:
                tex = f.read()
            if re.search(r"\\(?:provide|renew|def)command\{\\anonymousmode\}\{0\}", tex) or re.search(
                r"\\def\\anonymousmode\{0\}", tex
            ):
                is_anonymous = False
        except Exception as exc:
            logger.warning("Lecture source.tex (%s) impossible : %s", src_tex, exc)

    # 2. Nombre de copies dans layout.csv
    source_copies = 0
    layout_csv = paths.get("layout", "")
    if layout_csv and os.path.exists(layout_csv):
        try:
            copy_ids = set()
            with open(layout_csv, "r", encoding="utf-8") as f:
                reader = csv.DictReader(f, delimiter=";")
                for row in reader:
                    c = (row.get("copy") or "").strip()
                    if c:
                        copy_ids.add(c)
            source_copies = len(copy_ids)
        except Exception as exc:
            logger.warning("Lecture layout.csv (%s) impossible : %s", layout_csv, exc)

    # 3. Effectif de la classe cible
    target_students = 0
    try:
        amc_path = _resolve_class_amc_csv(base_dir, target_class)
        target_students = _count_csv_students(amc_path)
    except FileNotFoundError:
        warnings.append(f"Fichier d'élèves introuvable pour '{target_class}'.")

    if not is_anonymous:
        warnings.append(
            "Le sujet source a été généré en mode nominatif (noms pré-imprimés sur les copies). "
            "Les copies déjà imprimées ne sont pas réutilisables directement pour une autre classe."
        )
    if source_copies > 0 and target_students > source_copies:
        warnings.append(
            f"Le sujet source contient {source_copies} copie(s), mais la classe '{target_class}' "
            f"compte {target_students} élève(s)."
        )

    return {
        "is_anonymous": is_anonymous,
        "source_copies": source_copies,
        "target_students": target_students,
        "warnings": warnings,
    }


def duplicate_evaluation_to_class(base_dir, source_eval_dir, target_class, custom_name=None):
    """
    Duplique une évaluation (sujet PDF, layout.csv, answer_key.json dont accepted_variants,
    source.tex, qcm_engine.sty) vers une autre classe en remplaçant uniquement students.csv,
    sans copier les scans, copies corrigées ni notes de la classe source.
    """
    if not source_eval_dir or not os.path.isdir(source_eval_dir):
        raise FileNotFoundError(f"Évaluation source introuvable : {source_eval_dir}")

    src_paths = get_evaluation_paths(source_eval_dir)
    if not os.path.exists(src_paths["layout"]):
        raise FileNotFoundError(f"Fichier layout.csv introuvable dans {source_eval_dir}")

    clean_target = _sanitize_path_component(target_class, default="classe")
    target_amc_csv = _resolve_class_amc_csv(base_dir, target_class)
    compat = inspect_evaluation_reuse_compatibility(base_dir, source_eval_dir, target_class)

    # Lire meta.json source
    src_meta_file = os.path.join(source_eval_dir, "meta.json")
    src_meta = {}
    if os.path.exists(src_meta_file):
        try:
            with open(src_meta_file, "r", encoding="utf-8") as f:
                src_meta = json.load(f)
        except Exception as exc:
            logger.warning("Lecture meta.json source (%s) impossible : %s", src_meta_file, exc)

    source_class = src_meta.get("classe") or os.path.basename(os.path.dirname(source_eval_dir))
    subject = src_meta.get("subject", "matiere")
    clean_subject = _sanitize_path_component(subject, default="matiere")

    # Nom du dossier cible
    evals_root = get_evaluations_root(base_dir)
    target_class_dir = os.path.join(evals_root, clean_target)
    os.makedirs(target_class_dir, exist_ok=True)

    if custom_name:
        base_name = _sanitize_path_component(custom_name, default=os.path.basename(source_eval_dir))
    else:
        base_name = os.path.basename(source_eval_dir)

    target_eval_dir = os.path.join(target_class_dir, base_name)
    counter = 2
    while os.path.exists(target_eval_dir):
        target_eval_dir = os.path.join(target_class_dir, f"{base_name}_v{counter}")
        counter += 1

    os.makedirs(target_eval_dir, exist_ok=True)
    os.makedirs(os.path.join(target_eval_dir, "scans"), exist_ok=True)
    os.makedirs(os.path.join(target_eval_dir, "copies_corrigees"), exist_ok=True)
    os.makedirs(os.path.join(target_eval_dir, "exports"), exist_ok=True)

    # Copier les artefacts du sujet (sans scans/copies/notes)
    shutil.copy2(src_paths["layout"], os.path.join(target_eval_dir, "layout.csv"))

    artifacts = {"layout": "layout.csv", "students": "students.csv"}

    # PDF principal
    pdf_dest_name = f"sujet_{clean_target}_{clean_subject}.pdf"
    if src_paths.get("pdf") and os.path.exists(src_paths["pdf"]):
        shutil.copy2(src_paths["pdf"], os.path.join(target_eval_dir, pdf_dest_name))
        artifacts["pdf"] = pdf_dest_name

    # PDF 2-par-page (A5)
    pdf_2up_src = src_paths.get("pdf_2up", "")
    if not (pdf_2up_src and os.path.exists(pdf_2up_src)):
        for fn in os.listdir(source_eval_dir):
            if fn.endswith("_2parPage.pdf"):
                pdf_2up_src = os.path.join(source_eval_dir, fn)
                break
    if pdf_2up_src and os.path.exists(pdf_2up_src):
        shutil.copy2(
            pdf_2up_src,
            os.path.join(target_eval_dir, f"sujet_{clean_target}_{clean_subject}_2parPage.pdf"),
        )

    # Corrigé PDF éventuel
    corr_src = src_paths.get("corrige", "")
    if corr_src and os.path.exists(corr_src):
        shutil.copy2(
            corr_src,
            os.path.join(target_eval_dir, f"corrige_{clean_target}_{clean_subject}.pdf"),
        )

    # source.tex, qcm_engine.sty, answer_key.json
    if os.path.exists(src_paths["source"]):
        shutil.copy2(src_paths["source"], os.path.join(target_eval_dir, "source.tex"))
        artifacts["source"] = "source.tex"

    sty_src = os.path.join(source_eval_dir, "qcm_engine.sty")
    if os.path.exists(sty_src):
        shutil.copy2(sty_src, os.path.join(target_eval_dir, "qcm_engine.sty"))
        artifacts["qcm_engine"] = "qcm_engine.sty"

    if os.path.exists(src_paths["answer_key"]):
        shutil.copy2(src_paths["answer_key"], os.path.join(target_eval_dir, "answer_key.json"))
        artifacts["answer_key"] = "answer_key.json"

    # Liste des élèves de la classe cible
    shutil.copy2(target_amc_csv, os.path.join(target_eval_dir, "students.csv"))

    # Nouveau meta.json
    new_meta = dict(src_meta)
    new_meta["classe"] = clean_target
    new_meta["name"] = os.path.basename(target_eval_dir)
    new_meta["created_at"] = datetime.now().isoformat()
    new_meta["archived"] = False
    new_meta["cloned_from"] = f"{source_class}/{os.path.basename(source_eval_dir)}"
    new_meta["artifacts"] = artifacts

    with open(os.path.join(target_eval_dir, "meta.json"), "w", encoding="utf-8") as f:
        json.dump(new_meta, f, indent=2, ensure_ascii=False)

    return {
        "eval_dir": target_eval_dir,
        "classe": clean_target,
        "name": os.path.basename(target_eval_dir),
        "paths": get_evaluation_paths(target_eval_dir),
        "compatibility": compat,
    }
